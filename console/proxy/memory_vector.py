# -*- coding: utf-8 -*-
"""
记忆向量库（RAG）：记忆管理员把 L1~L4 纪要与记忆星提炼成向量条目，用句向量模型做语义检索。

模型与存储格式沿用「恋爱之神大浪」技能：
  - 模型 sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2（384 维，中英跨语种），
    从本机 HuggingFace 缓存离线加载；SentenceTransformer 加载失败时退回 transformers + mean pooling
  - 存储 embeddings.npz（键 embeddings）+ index.json（[{type, data}]）；这里存的是已归一化向量，
    余弦相似度 = 点积

记忆管理员（librarian）按内容哈希做增量：只有新增/改动的纪要才会重新提炼与编码。
提炼优先用网关里配置的 chat_completions 通道（LLM 把纪要整理成 1~5 条结构化条目），
没有可用通道或调用失败时退回规则切分，保证离线也能建库。
只读 L1~L4 Markdown 与面板自建的记忆星，不写回原文（遵守 L4 准则）。
"""
import hashlib
import http.client
import json
import os
import random
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlsplit

import memory_constellation as mc

VEC_DIR = os.path.join(mc.MEMORY_ROOT, ".runtime", "vector")
EMB_FILE = os.path.join(VEC_DIR, "embeddings.npz")
INDEX_FILE = os.path.join(VEC_DIR, "index.json")
STATE_FILE = os.path.join(VEC_DIR, "librarian.json")
CONFIG_FILE = os.path.join(VEC_DIR, "config.json")
MODEL_NAME = "paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REPO_DIR = "models--sentence-transformers--paraphrase-multilingual-MiniLM-L12-v2"
KINDS = {"fact": "事实", "decision": "决策", "lesson": "经验", "procedure": "流程",
         "constraint": "约束", "preference": "偏好"}
LAYER_SOURCES = ("l1", "l2", "l3", "l4")
DEFAULT_CONFIG = {"mode": "auto", "channel_id": "", "model": "", "auto_on_start": True,
                  "conv_refine": False, "conv_min_chars": 80, "conv_settle_min": 30,
                  "routes": [], "concurrency": 3, "route_strategy": "failover"}
# 每条模型路由的选项与默认值（老配置里没有这些键时按默认补齐）
ROUTE_DEFAULTS = {"enabled": True, "reasoning": "", "vision": False, "max_parallel": 0, "timeout": 90}
REASONING_LEVELS = ("", "off", "low", "medium", "high", "max")
ROUTE_STRATEGIES = ("failover", "spread")
BUILD_STALE_S = 1800             # 提炼跑这么久还没推进，就当上一轮已经卡死；正常一轮约 1 分钟。

_lock = threading.RLock()
_model = None
_model_state = {"state": "idle", "error": None, "load_ms": None, "encoder": None}
_store = {"emb": None, "index": [], "built_at": None, "gen": 0}   # gen：每次写库 +1，星图缓存靠它判断失效
_build = {"running": False, "done": 0, "total": 0, "phase": "", "started_at": None, "last": None}
_secret_reader = None
_db_path = None

# 提炼过程日志：环形缓冲，status() 时随 librarian 一起下发给看板，右侧「提炼过程」窗口实时滚动显示
_build_log = []
_build_log_lock = threading.Lock()
BUILD_LOG_MAX = 200


def _blog(level, msg):
    """提炼过程日志：level 取 info / ok / warn / err，只留最近 BUILD_LOG_MAX 条。"""
    with _build_log_lock:
        _build_log.append({"t": _now(), "level": level, "msg": msg})
        if len(_build_log) > BUILD_LOG_MAX:
            del _build_log[:len(_build_log) - BUILD_LOG_MAX]


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def configure(secret_reader, db_path):
    """由代理注入：读取 DPAPI 密钥的函数、网关库路径（用于挑选 LLM 通道）。"""
    global _secret_reader, _db_path
    _secret_reader, _db_path = secret_reader, db_path


def get_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = dict(DEFAULT_CONFIG, **json.load(f))
    except (OSError, ValueError):
        cfg = dict(DEFAULT_CONFIG)
    return _normalize_config(cfg)


def _int_in(v, lo, hi):
    """宽松读整数（老配置 / 手改的文件）：不是整数或超范围返回 None。"""
    if isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi and float(v) == n else None


def _fill_route(r):
    """路由补齐默认值；读配置时用，读到坏值就退回默认，不报错。"""
    out = {"channel_id": str(r.get("channel_id") or ""), "model": str(r.get("model") or "")}
    out["enabled"] = r["enabled"] if isinstance(r.get("enabled"), bool) else ROUTE_DEFAULTS["enabled"]
    out["reasoning"] = r.get("reasoning") if r.get("reasoning") in REASONING_LEVELS else ""
    out["vision"] = r["vision"] if isinstance(r.get("vision"), bool) else ROUTE_DEFAULTS["vision"]
    mp = _int_in(r.get("max_parallel"), 0, 8)
    out["max_parallel"] = ROUTE_DEFAULTS["max_parallel"] if mp is None else mp
    to = _int_in(r.get("timeout"), 10, 300)
    out["timeout"] = ROUTE_DEFAULTS["timeout"] if to is None else to
    return out


def _normalize_config(cfg):
    cfg = dict(cfg)
    c = _int_in(cfg.get("concurrency"), 1, 8)
    cfg["concurrency"] = DEFAULT_CONFIG["concurrency"] if c is None else c
    if cfg.get("route_strategy") not in ROUTE_STRATEGIES:
        cfg["route_strategy"] = DEFAULT_CONFIG["route_strategy"]
    routes = cfg.get("routes") if isinstance(cfg.get("routes"), list) else []
    cfg["routes"] = [_fill_route(r) for r in routes if isinstance(r, dict)]
    return cfg


_MODEL_RE = re.compile(r"[\w.:/@+\-]{0,120}")


def _clean_routes(value):
    """模型路由：按顺序尝试的几条上游通道，越靠前越优先；前一条报错就换下一条。
    每条 {"channel_id": "...", "model": "..."}；channel_id 为空表示「自动挑一条能用的通道」。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise mc.ApiError(400, "routes 必须是数组")
    out = []
    for item in value[:8]:
        if not isinstance(item, dict):
            raise mc.ApiError(400, "routes 的每一项都要是对象")
        cid = str(item.get("channel_id") or "").strip()
        if len(cid) > 64 or not re.fullmatch(r"[\w\-]*", cid):
            raise mc.ApiError(400, "channel_id 只能用字母、数字和 - _")
        model = str(item.get("model") or "").strip()
        if not _MODEL_RE.fullmatch(model):
            raise mc.ApiError(400, "模型名只能用字母、数字和 . : / @ + - _")
        if not cid and not model:
            continue                      # 空行直接丢掉，不占路由位
        r = {"channel_id": cid, "model": model}
        n = len(out) + 1
        for k in ("enabled", "vision"):
            v = item.get(k, ROUTE_DEFAULTS[k])
            if v is None:
                v = ROUTE_DEFAULTS[k]
            if not isinstance(v, bool):
                raise mc.ApiError(400, "第 %d 条路由的 %s 只能是 true 或 false" % (n, k))
            r[k] = v
        rs = item.get("reasoning")
        rs = "" if rs is None else rs
        if rs not in REASONING_LEVELS:
            raise mc.ApiError(400, "第 %d 条路由的推理强度 reasoning 只能是 空 / off / low / medium / high / max" % n)
        r["reasoning"] = rs
        for k, lo, hi, what in (("max_parallel", 0, 8, "同时调用上限 max_parallel 只能是 0~8 的整数（0=不限）"),
                                ("timeout", 10, 300, "超时 timeout 只能是 10~300 的整数秒")):
            v = item.get(k)
            if v is None:
                r[k] = ROUTE_DEFAULTS[k]
                continue
            v2 = _int_in(v, lo, hi)
            if v2 is None:
                raise mc.ApiError(400, "第 %d 条路由的%s" % (n, what))
            r[k] = v2
        out.append(r)
    return out


def set_config(body):
    cfg = get_config()
    if "mode" in body:
        if body["mode"] not in ("auto", "llm", "rule"):
            raise mc.ApiError(400, "mode 只能是 auto / llm / rule")
        cfg["mode"] = body["mode"]
    if "channel_id" in body:
        cfg["channel_id"] = str(body.get("channel_id") or "")
    if "auto_on_start" in body:
        cfg["auto_on_start"] = bool(body["auto_on_start"])
    if "model" in body:
        m = str(body.get("model") or "").strip()
        if len(m) > 120 or not re.fullmatch(r"[\w.:/@+\-]*", m):
            raise mc.ApiError(400, "模型名只能用字母、数字和 . : / @ + - _")
        cfg["model"] = m
    if "conv_refine" in body:
        cfg["conv_refine"] = bool(body["conv_refine"])
    if "conv_min_chars" in body:
        cfg["conv_min_chars"] = max(10, min(2000, int(body["conv_min_chars"])))
    if "conv_settle_min" in body:
        s = _int_in(body.get("conv_settle_min"), 1, 1440)
        if s is None:
            raise mc.ApiError(400, "安静时间 conv_settle_min 只能是 1~1440 的整数分钟")
        cfg["conv_settle_min"] = s
    if "routes" in body:
        cfg["routes"] = _clean_routes(body.get("routes"))
        first = cfg["routes"][0] if cfg["routes"] else None
        if first:                          # 老字段跟着第一条路由走，旧界面/旧调用仍能读到
            cfg["channel_id"], cfg["model"] = first["channel_id"], first["model"]
    if "concurrency" in body:
        c = _int_in(body.get("concurrency"), 1, 8)
        if c is None:
            raise mc.ApiError(400, "并发数 concurrency 只能是 1~8 的整数")
        cfg["concurrency"] = c
    if "route_strategy" in body:
        if body.get("route_strategy") not in ROUTE_STRATEGIES:
            raise mc.ApiError(400, "路由策略 route_strategy 只能是 failover（按顺序，前面失败才换）或 spread（多条路由轮流分担）")
        cfg["route_strategy"] = body["route_strategy"]
    os.makedirs(VEC_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    return cfg                             # status() 的路由缓存按路由配置的内容自动失效，这里不用清


# ---------------------------------------------------------------------------
# 模型：后台加载（冷启动约 10 秒），加载完成前的请求等待或退回关键词检索
# ---------------------------------------------------------------------------

def _resolve_local_model():
    roots = []
    for env_var in ("HF_HOME", "HUGGINGFACE_HUB_CACHE", "TRANSFORMERS_CACHE"):
        value = os.environ.get(env_var)
        if value:
            roots += [os.path.join(value, "hub"), value]
    roots.append(os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub"))
    for root in roots:
        snaps = os.path.join(root, MODEL_REPO_DIR, "snapshots")
        if not os.path.isdir(snaps):
            continue
        for snap in sorted(os.listdir(snaps)):
            p = os.path.join(snaps, snap)
            if os.path.exists(os.path.join(p, "model.safetensors")) or \
                    os.path.exists(os.path.join(p, "pytorch_model.bin")):
                os.environ.setdefault("HF_HUB_OFFLINE", "1")
                os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
                return p
    return None


class _MeanPoolingEncoder:
    """SentenceTransformer 不可用时的等价实现：Transformer + mean pooling（与大浪技能相同）。"""

    def __init__(self, path):
        from transformers import AutoModel, AutoTokenizer
        import torch
        self._torch = torch
        self.tok = AutoTokenizer.from_pretrained(path)
        self.model = AutoModel.from_pretrained(path)
        self.model.eval()

    def encode(self, texts, convert_to_numpy=True, batch_size=32):
        torch = self._torch
        out = []
        for i in range(0, len(texts), batch_size):
            enc = self.tok(texts[i:i + batch_size], padding=True, truncation=True,
                           max_length=256, return_tensors="pt")
            with torch.no_grad():
                h = self.model(**enc).last_hidden_state
            m = enc["attention_mask"].unsqueeze(-1).float()
            out.append(((h * m).sum(1) / m.sum(1).clamp(min=1e-9)).numpy())
        import numpy as np
        return np.vstack(out)


def _load_model():
    global _model
    t0 = time.time()
    try:
        os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")   # Windows 上 torch 的 OpenMP 冲突
        os.environ.setdefault("OMP_NUM_THREADS", "4")
        path = _resolve_local_model()
        if not path:
            raise RuntimeError("本机 HuggingFace 缓存里没有 %s（HF_HOME=%s）"
                               % (MODEL_NAME, os.environ.get("HF_HOME")))
        try:
            from sentence_transformers import SentenceTransformer
            model, enc = SentenceTransformer(path), "sentence-transformers"
        except Exception:
            model, enc = _MeanPoolingEncoder(path), "transformers-meanpool"
        model.encode(["预热"], convert_to_numpy=True)
        with _lock:
            _model = model
            _model_state.update(state="ready", error=None, encoder=enc,
                                load_ms=int((time.time() - t0) * 1000), path=path)
    except Exception as e:
        with _lock:
            _model_state.update(state="error", error="%s: %s" % (type(e).__name__, e),
                                load_ms=int((time.time() - t0) * 1000))


def _safe(fn):
    try:
        fn()
    except Exception as e:
        print("[vector] 预热失败：%r" % e, flush=True)


def _warm_bm25():
    """启动时后台预建关键词索引：整库建一次要 8 秒左右（1.7 万张卡片），不预建的话第一次搜索 / 第一次注入要干等。"""
    try:
        import retrieval
        with _lock:
            index, raw = _store["index"], _raw["index"]
        retrieval.warm("cards", index, lambda it: _card_text(it["data"]) + " " + it["data"]["title"])
        retrieval.warm("raw", raw, lambda it: it["text"])
    except Exception as e:
        print("[vector] 关键词索引预热失败：%r" % e, flush=True)


def start(auto_build=True):
    """代理启动时调用：读入已有向量库，后台加载模型；加载好后按配置做一次增量提炼。"""
    _load_store()
    _raw_load()
    _warm_bm25()
    with _lock:
        if _model_state["state"] in ("loading", "ready"):
            return
        _model_state["state"] = "loading"

    def run():
        _load_model()
        if auto_build and _model_state["state"] == "ready" and get_config().get("auto_on_start"):
            try:
                build(get_config()["mode"], full=False)
            except Exception:
                pass
    threading.Thread(target=run, name="vector-model", daemon=True).start()
    threading.Thread(target=_conv_loop, name="conv-refine", daemon=True).start()
    threading.Thread(target=lambda: _safe(universe), name="universe-warm", daemon=True).start()   # 预热星图近邻，首次刷新不用等
    _pending_sources(0)                   # 预缓存：启动时就在后台把对话原文读一遍，之后只读新增的


POST_BUILD_HOOKS = []          # 提炼完要做的事（agent_knowledge 注册：更新岗位说明 / 项目简报）


def _run_hooks():
    out = {}
    for fn in POST_BUILD_HOOKS:
        try:
            out.update(fn() or {})
        except Exception as e:
            out["error"] = str(e)
    return out


_conv_state = {"last_run_at": None, "last_error": None, "paused_until": 0, "next_at": None}


def _conv_loop():
    """打开「从对话提炼」后每 15 分钟做一次增量提炼，把安静下来的新对话变成卡片。
    一轮里 LLM 调用全部失败（上游挂了、模型不可用）就暂停 1 小时；最近一次的结果和错误显示在管理员页。"""
    while True:
        _conv_state["next_at"] = time.time() + 900
        time.sleep(900)
        try:
            cfg = get_config()
            if not cfg.get("conv_refine") or time.time() < _conv_state["paused_until"]:
                try:
                    raw_build()
                    _run_hooks()
                except Exception as e:
                    _conv_state["last_error"] = "刷新原话索引失败：%s" % e
                continue
            if _model_state["state"] != "ready" or _build["running"]:
                continue
            r = build(cfg["mode"], full=False)
            _conv_state.update(last_run_at=_now(), last_error=None)
            if r.get("llm_calls") and r.get("llm_failures") == r.get("llm_calls"):
                _conv_state["paused_until"] = time.time() + 3600
                _conv_state["last_error"] = "提炼模型全部调用失败，暂停 1 小时后再试：%s" %                     ((r.get("errors") or ["未知错误"])[0])
        except Exception as e:
            _conv_state.update(last_run_at=_now(), last_error=str(e))


def _wait_model(timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = _model_state["state"]
        if st == "ready":
            return True
        if st in ("error", "idle"):
            return False
        time.sleep(.1)
    return False


def encode(texts):
    import numpy as np
    if not texts:
        return np.zeros((0, 384), dtype="float32")
    v = _model.encode(list(texts), convert_to_numpy=True)
    v = np.asarray(v, dtype="float32")
    if v.ndim == 1:
        v = v[None, :]
    n = np.linalg.norm(v, axis=1, keepdims=True)
    n[n == 0] = 1
    return v / n


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------

def _load_store():
    import numpy as np
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            index = json.load(f)
        emb = np.load(EMB_FILE)["embeddings"].astype("float32")
        if len(index) != len(emb):
            raise ValueError("index 与向量条数不一致")
        with _lock:
            _store.update(emb=emb, index=index, built_at=_read_state().get("built_at"), gen=_store.get("gen", 0) + 1)
    except (OSError, ValueError, KeyError):
        with _lock:
            _store.update(emb=None, index=[], built_at=None)


def _log_write(what, t0, nbytes):
    """大文件落盘的耗时与大小打一行到代理日志，用来核对写入频率和成本（proxy-4fix 证据第 1 节）。"""
    try:
        print("[vec-write] %s %.1fMB %.0fms" % (what, nbytes / 1e6, (time.perf_counter() - t0) * 1000), flush=True)
    except Exception:
        pass


def _store_unchanged(index, emb):
    """和内存里的向量库内容一致就不落盘：每 15 分钟的提炼轮里绝大多数时候什么都没变，原先每轮都重写。"""
    import numpy as np
    cur_e = _store.get("emb")
    if cur_e is None or emb is None or cur_e.shape != emb.shape:
        return False
    if len(_store.get("index") or []) != len(index):
        return False
    return bool(np.array_equal(cur_e, emb)) and _store["index"] == index


def _save_store(index, emb):
    import numpy as np
    _store["gen"] = _store.get("gen", 0) + 1
    t0 = time.perf_counter()
    os.makedirs(VEC_DIR, exist_ok=True)
    tmp_i, tmp_e = INDEX_FILE + ".tmp", EMB_FILE + ".tmp.npz"
    with open(tmp_i, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    # 不压缩：压缩 23MB 向量要多花约 0.5 秒 CPU，只省 7% 空间；np.load 两种格式都能读
    np.savez(tmp_e, embeddings=emb)
    os.replace(tmp_e, EMB_FILE)
    os.replace(tmp_i, INDEX_FILE)
    _log_write("store", t0, os.path.getsize(INDEX_FILE) + os.path.getsize(EMB_FILE))


def _read_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"sources": {}, "runs": []}


def _write_state(st):
    os.makedirs(VEC_DIR, exist_ok=True)
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


# ---------------------------------------------------------------------------
# 来源：L1~L4 纪要 + 记忆星
# ---------------------------------------------------------------------------

def _sources(conv_settle=None, wait=True):
    """wait=False：别人正在扫对话原文时立刻返回（不排队）。「待提炼数」这类只做展示的调用用它，
    否则每 20 秒一次的刷新会和提炼抢同一把扫描锁，把提炼线程饿死在上万条对话的循环里。"""
    out = []
    for layer in LAYER_SOURCES:
        for key, path in mc._layer_files(layer):
            p = mc._parse_md(path)
            body = p["body"].strip()
            if not body:
                continue
            out.append({"source_id": "%s:%s" % (layer, key), "layer": layer, "title": p["title"],
                        "body": body, "modified": p["modified"],
                        "hash": _sha(p["title"] + "\n" + body)})
    s = mc._star()
    try:
        for n in s.execute("SELECT * FROM star_notes"):
            body = (n["content"] or "").strip() or n["title"]
            out.append({"source_id": "note:" + n["id"], "layer": "note", "title": n["title"],
                        "body": body, "modified": n["updated_at"], "team_id": n["team_id"],
                        "hash": _sha(n["title"] + "\n" + body)})
    finally:
        s.close()
    cfg = get_config()
    if cfg.get("conv_refine"):
        if conv_settle is not None:
            cfg = dict(cfg, conv_settle_min=conv_settle)
        try:
            conv = _conversation_sources(cfg, wait=wait)
            if conv is None:
                return None               # 有人在扫：这次不排队，调用方自己决定要不要沿用上次结果
            out += conv
        except Exception as e:
            _conv_state["last_error"] = "读取对话失败：%s" % e
    return out


# ---------------------------------------------------------------------------
# 会话来源：网关录下的真实对话 → 记忆卡片的原料（开关在记忆管理员页，默认关）
# 客户端每次请求都带着完整历史，网关的 conversation_id 又常常一请求一个，所以按
# 「同一团队 + 同一条首句用户消息」归成一个对话线程，只取线程里最新、最完整的那次请求。
# ---------------------------------------------------------------------------

# 网关不落流式回复（L0 只有请求），代理转发时顺手把回复文字记下来，按「团队 + 首句 + 轮数」对上号
REPLY_FILE = os.path.join(VEC_DIR, "conv_replies.jsonl")


def capture_reply(team_id, raw_request, reply, card_id=None):
    turns = _turns_from_request(raw_request)
    first = next((t for role, t in turns if role == "user"), None)
    reply = mc.strip_injected(reply or "").strip()
    if not first or not reply or not team_id:
        return
    rec = {"team": team_id, "card": card_id, "first": _sha(first)[:16], "n": len(turns), "reply": reply[:6000],
           "at": _now()}
    with _lock:
        os.makedirs(VEC_DIR, exist_ok=True)
        with open(REPLY_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        try:
            if os.path.getsize(REPLY_FILE) > 8 * 1024 * 1024:
                with open(REPLY_FILE, encoding="utf-8") as f:
                    lines = f.readlines()[-3000:]
                with open(REPLY_FILE, "w", encoding="utf-8") as f:
                    f.writelines(lines)
        except OSError:
            pass


def _captured_replies():
    """返回 (回复表, 身份卡表)：回复按 (团队, 首句, 轮数) 对号；身份卡按 (团队, 首句) 记——
    网关账本里没有身份卡，只有经过 8200 入口时代理知道是哪张卡在说话。"""
    out, cards = {}, {}
    try:
        with open(REPLY_FILE, encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                    out[(r["team"], r["first"], r["n"])] = r["reply"]
                    if r.get("card"):
                        cards[(r["team"], r["first"])] = r["card"]
                except (ValueError, KeyError):
                    pass
    except OSError:
        pass
    return out, cards


_TEST_MSG = re.compile(r"^(只回复|回复|请回复|reply|say|ping|pong|test|测试|hello|hi|你好|通了|ok)", re.I)


def _turns_from_request(raw):
    obj = mc._load_json(raw)
    if not isinstance(obj, dict):
        return []
    msgs = obj.get("messages")
    if not isinstance(msgs, list):
        inp = obj.get("input")
        msgs = [{"role": "user", "content": inp}] if isinstance(inp, str) else (inp if isinstance(inp, list) else [])
    out = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        text = mc.strip_injected(mc._blocks_text(m.get("content")))
        if text:
            out.append((m["role"], text))
    return out


def _conversation_threads():
    """网关录下的对话 → 线程（同一团队 + 身份卡 + 首句 + 日期，取最长的那次请求，回复按代理抓到的补齐）。
    只看活跃团队、已完成的请求；在记忆库里隐藏的会话不算。"""
    con = mc._gw()
    try:
        rows = con.execute(
            "SELECT t.team_id, t.conversation_id, t.l0_request_path, t.l0_reply_path, t.created_at FROM turn_ledger t "
            "JOIN teams m ON m.id = t.team_id WHERE t.final_status='complete' AND m.status='active' "
            "AND t.l0_request_path IS NOT NULL ORDER BY t.created_at").fetchall()
    finally:
        con.close()
    threads = {}
    captured, owners = _captured_replies()
    hidden = {k for k, m in mc._all_meta().items() if m.get("hidden")}    # 在记忆库里隐藏的会话不提炼
    for n_row, r in enumerate(rows):
        if n_row % 40 == 39:
            time.sleep(.002)              # 005：全量扫对话很吃 CPU，定期让出 GIL，在线检索 / 注入不被拖到秒级
        if "conv:%s" % r["conversation_id"] in hidden:
            continue
        turns = _turns_from_request(mc._read_l0(r["l0_request_path"]) or "")
        first = next((t for role, t in turns if role == "user"), None)
        if not first:
            continue
        reply = mc._l0_text(r["l0_reply_path"], "rep") if r["l0_reply_path"] else ""
        if not reply.strip():
            reply = captured.get((r["team_id"], _sha(first)[:16], len(turns)), "")
        if reply.strip():
            turns = turns + [("assistant", mc.strip_injected(reply))]
        # 同一句开场白在不同日子出现（每天跑的任务）算不同的线程，各自提炼；同一天里越聊越长的取最长那次
        card0 = owners.get((r["team_id"], _sha(first)[:16]))
        card, gone = resolve_card(card0)
        if gone:
            continue                      # 身份卡连记忆一起删了：它的对话不再提炼、不进原话索引
        # 键（和来源 ID）用当时的身份卡，合并后也不变，免得旧对话被当成新对话重新提炼；归属用合并后的卡
        key = (r["team_id"], card0, _sha(first)[:16], (r["created_at"] or "")[:10])
        prev = threads.get(key)
        if not prev or len(turns) >= len(prev["turns"]):
            threads[key] = {"team_id": r["team_id"], "card_id": card, "turns": turns, "first": first,
                            "at": r["created_at"], "hash": h16(first), "day": (r["created_at"] or "")[:10]}
    return threads


def h16(text):
    return _sha(text)[:16]


# 对话来源的缓存：L0 请求文件写完就不会再变，读过一次就记下（首句、轮数），以后只读新增的；
# 每个线程最终拼好的来源（标题 + 正文 + 哈希）也按「取胜的那条请求 + 回复」缓存。
# 这样 status / 提炼每次只花一次数据库查询 + 字典查找，不再每次重读几百 MB 原文（见 perf-record/round-1.md）。
_conv_cache = {"heads": {}, "reps": {}, "srcs": {}, "cap": (None, ({}, {}))}
_conv_cache_lock = threading.Lock()

# 冷启动时 L0 请求原文要读上 GB（13k 个已完成回合），一次扫描要好几分钟；把「首句 + 轮数」
# 「回复是否存在」「线程拼好的来源」按文件 size/mtime 落到磁盘，进程重启后只 stat 一遍就够。
CONV_DISK_FILE = os.path.join(VEC_DIR, "conv_scan_cache.json")
_conv_disk = {"heads": {}, "reps": {}, "srcs": {}, "loaded": False, "dirty": False}
_conv_scan = {"done": 0, "total": 0}


def _rel_key(path):
    """扫描缓存统一用「相对记忆根目录」的路径当键。L0 原文分两处放（根目录 / 记忆系统/ 下），
    同一份原文可能哪天从一处解析到另一处；用绝对路径当键的话，换个落点就整库缓存失效，
    每次扫描都要把上万份原文重读一遍（机械硬盘上要十几分钟，期间提炼按钮一直是灰的）。"""
    if not path or not os.path.isabs(path):
        return path
    for base in (os.path.realpath(mc.MEMORY_ROOT), os.path.join(os.path.realpath(mc.MEMORY_ROOT), "记忆系统")):
        b = base + os.sep
        if path.lower().startswith(b.lower()):
            return path[len(b):]
    return path


def _conv_disk_load():
    if _conv_disk["loaded"]:
        return
    _conv_disk["loaded"] = True
    try:
        with open(CONV_DISK_FILE, encoding="utf-8") as f:
            d = json.load(f)
        for k in ("heads", "reps"):
            if isinstance(d.get(k), dict):        # 老缓存按键是绝对路径：读进来时顺手换成相对路径
                _conv_disk[k] = {_rel_key(x): v for x, v in d[k].items()}
        if isinstance(d.get("srcs"), dict):
            _conv_disk["srcs"] = d["srcs"]
    except (OSError, ValueError):
        pass


CONV_SAVE_MIN_S = 300          # 扫描缓存最多每 5 分钟落一次盘；脏标记保留，间隔到了再写（它只是缓存，丢了只是重扫）
_conv_save_at = {"t": 0.0}


def _conv_disk_save():
    if not _conv_disk["dirty"]:
        return
    if time.time() - _conv_save_at["t"] < CONV_SAVE_MIN_S:
        return
    t0 = time.perf_counter()
    tmp = CONV_DISK_FILE + ".tmp"
    try:
        os.makedirs(VEC_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"heads": _conv_disk["heads"], "reps": _conv_disk["reps"], "srcs": _conv_disk["srcs"]},
                      f, ensure_ascii=False)
        os.replace(tmp, CONV_DISK_FILE)
        _conv_disk["dirty"] = False
        _conv_new["n"] = 0
        _conv_save_at["t"] = time.time()
        _log_write("conv-scan-cache", t0, os.path.getsize(CONV_DISK_FILE))
    except OSError:
        pass


_conv_new = {"n": 0}


def _conv_touched():
    """扫库时每 300 条落一次盘：中途被杀也不必从零重扫。"""
    _conv_disk["dirty"] = True
    _conv_new["n"] += 1
    if _conv_new["n"] >= 300:
        _conv_disk_save()


def _file_sig(path):
    """库里的 L0 路径是相对 MEMORY_ROOT 的，必须按同样的规则解析后再 stat，否则永远读不到缓存。"""
    p = mc._resolve_l0(path)
    if not p:
        return None
    try:
        st = os.stat(p)
        return [st.st_size, int(st.st_mtime)]
    except OSError:
        return None


def _read_l0_raw(rel):
    """直接读 L0 原文，不进 mc 的全量缓存：一次扫描上万回合时缓存会把内存吃光。"""
    p = mc._resolve_l0(rel)
    if not p:
        return ""
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return f.read(400000)
    except OSError:
        return ""


def _request_head(path):
    """(首句, 轮数)：磁盘缓存命中就只 stat，不读原文。"""
    _conv_disk_load()
    p = mc._resolve_l0(path)
    if not p:
        return (None, 0)
    sig = _file_sig(p)
    if sig is None:
        return (None, 0)
    ent = _conv_disk["heads"].get(_rel_key(path))
    if ent and ent[0] == sig[0] and ent[1] == sig[1]:
        return (ent[2], ent[3])
    turns = _turns_from_request(_read_l0_raw(p))
    first = next((t for role, t in turns if role == "user"), None)
    _conv_disk["heads"][_rel_key(path)] = [sig[0], sig[1], first, len(turns)]
    _conv_touched()
    return (first, len(turns))


def _reply_present(path):
    """回复文件里是否有正文：同样按 size/mtime 缓存，避免把回复原文全读一遍。"""
    _conv_disk_load()
    p = mc._resolve_l0(path)
    if not p:
        return False
    sig = _file_sig(p)
    if sig is None:
        return False
    ent = _conv_disk["reps"].get(_rel_key(path))
    if ent and ent[0] == sig[0] and ent[1] == sig[1]:
        return bool(ent[2])
    has = bool((mc._l0_text(p, "rep") or "").strip())
    _conv_disk["reps"][_rel_key(path)] = [sig[0], sig[1], has]
    _conv_touched()
    return has


def _captured_cached():
    try:
        st = os.stat(REPLY_FILE)
        sig = (st.st_mtime, st.st_size)
    except OSError:
        sig = None
    if _conv_cache["cap"][0] != sig:
        _conv_cache["cap"] = (sig, _captured_replies())
    return _conv_cache["cap"][1]


def _conversation_sources(cfg, wait=True):
    if not wait:                          # 只做展示的调用：有人正在扫就返回 None，绝不排队
        if not _conv_cache_lock.acquire(blocking=False):
            return None
        try:
            return _conversation_sources_cached(cfg)
        finally:
            _conv_cache_lock.release()
    with _conv_cache_lock:
        return _conversation_sources_cached(cfg)


_conv_srcs_memo = {"key": None, "at": 0.0, "out": None, "ttl": 240}


def _ledger_sig(cfg):
    """对话账本的指纹：条数 + 最新一条时间 + 代理抓到的回复文件 + 安静期/长度阈值。
    没变化就说明这一轮不可能提炼出新东西，直接复用上一次拼好的来源，不必再扫上万条原文。"""
    con = mc._gw()
    try:
        n, mx = con.execute("SELECT COUNT(*), MAX(created_at) FROM turn_ledger "
                            "WHERE final_status='complete'").fetchone()
    finally:
        con.close()
    return (n, mx, _file_stamp(REPLY_FILE)[0], cfg.get("conv_settle_min"), cfg.get("conv_min_chars"))


def _conversation_sources_cached(cfg):
    heads, reps, srcs = _conv_cache["heads"], _conv_cache["reps"], _conv_cache["srcs"]
    sig = _ledger_sig(cfg)
    m = _conv_srcs_memo
    if m["out"] is not None and m["key"] == sig and time.time() - m["at"] < m["ttl"]:
        return m["out"]
    con = mc._gw()
    try:
        rows = con.execute(
            "SELECT t.team_id, t.conversation_id, t.l0_request_path, t.l0_reply_path, t.created_at FROM turn_ledger t "
            "JOIN teams m ON m.id = t.team_id WHERE t.final_status='complete' AND m.status='active' "
            "AND t.l0_request_path IS NOT NULL ORDER BY t.created_at").fetchall()
    finally:
        con.close()
    captured, owners = _captured_cached()
    hidden = {k for k, m in mc._all_meta().items() if m.get("hidden")}    # 在记忆库里隐藏的会话不提炼
    win = {}
    _conv_scan.update(done=0, total=len(rows))
    for r in rows:
        _conv_scan["done"] += 1
        if "conv:%s" % r["conversation_id"] in hidden:
            continue
        path = r["l0_request_path"]
        h = heads.get(path)
        if h is None:
            h = heads[path] = _request_head(path)
        first, n = h
        if not first:
            continue
        fk = _sha(first)[:16]
        rp = r["l0_reply_path"]
        has = False
        if rp:
            has = reps.get(rp)
            if has is None:
                has = reps[rp] = _reply_present(rp)
        if not has:
            has = bool(captured.get((r["team_id"], fk, n), "").strip())
        card0 = owners.get((r["team_id"], fk))
        card, gone = resolve_card(card0)
        if gone:
            continue                      # 身份卡连记忆一起删了：它的对话不再提炼
        # 同一句开场白在不同日子出现算不同的线程；同一天里越聊越长的取最长那次
        key = (r["team_id"], card0, fk, (r["created_at"] or "")[:10])
        ne = n + (1 if has else 0)
        prev = win.get(key)
        if not prev or ne >= prev[0]:
            win[key] = (ne, r, card, first)
    settle = time.time() - 60 * int(cfg.get("conv_settle_min", 30))
    min_chars = int(cfg.get("conv_min_chars", 80))
    out, keep = [], set()
    for (team, card0, h, day), (ne, r, card, first) in win.items():
        ck = (r["l0_request_path"], r["l0_reply_path"], ne, card, card0, min_chars)
        keep.add(ck)
        if ck not in srcs:
            srcs[ck] = _conv_source_cached(r, team, card0, card, h, day, first, captured, min_chars)
        src = srcs[ck]
        if not src:
            continue
        ts = mc._parse_ts(src["modified"])
        if ts and ts.timestamp() > settle:
            continue                      # 还在聊，等安静下来再提炼，免得每轮都重炼一次
        out.append(src)
    for ck in list(srcs):
        if ck not in keep:
            del srcs[ck]
    _conv_scan["done"] = _conv_scan["total"]
    _conv_disk_save()
    _conv_srcs_memo.update(key=sig, at=time.time(), out=out)
    return out


def _conv_source_cached(r, team, card0, card, h, day, first, captured, min_chars):
    """线程拼好的来源按「请求/回复文件的 size+mtime + 归属 + 长度阈值」缓存：冷启动不必重读原文。"""
    rp = r["l0_reply_path"] or ""
    if rp and _reply_present(rp):
        sig0 = _file_sig(mc._resolve_l0(r["l0_request_path"]) or "") or [0, 0]
        sig1 = _file_sig(mc._resolve_l0(rp) or "") or [0, 0]
        key = "|".join([r["l0_request_path"], str(sig0), rp, str(sig1), str(min_chars),
                        card0 or "", card or "", day, h])
        if key in _conv_disk["srcs"]:
            v = _conv_disk["srcs"][key]
            return v if isinstance(v, dict) else None
        src = _conv_source(r, team, card0, card, h, day, first, captured, min_chars)
        _conv_disk["srcs"][key] = src if src else None
        if len(_conv_disk["srcs"]) > 24000:                    # 只留最近的，别让缓存无限长
            for old in list(_conv_disk["srcs"])[:len(_conv_disk["srcs"]) - 18000]:
                _conv_disk["srcs"].pop(old, None)
        _conv_touched()
        return src
    return _conv_source(r, team, card0, card, h, day, first, captured, min_chars)


def _conv_source(r, team, card0, card, h, day, first, captured, min_chars):
    """一个线程（取胜的那条请求）拼成提炼来源；太短 / 测试消息返回 None。只在缓存没命中时读原文。"""
    turns = _turns_from_request(_read_l0_raw(r["l0_request_path"]))
    reply = mc._l0_text(r["l0_reply_path"], "rep") if r["l0_reply_path"] else ""
    if not reply.strip():
        reply = captured.get((r["team_id"], _sha(first)[:16], len(turns)), "")
    if reply.strip():
        turns = turns + [("assistant", mc.strip_injected(reply))]
    users = [x for role, x in turns if role == "user"]
    if not any(role == "assistant" for role, _ in turns):
        return None
    if sum(len(re.sub(r"\s", "", u)) for u in users) < min_chars:
        return None                       # 太短：探活、测试、寒暄
    if all(len(u) <= 30 and _TEST_MSG.search(u.strip()) for u in users):
        return None
    body = "\n\n".join(("用户：" if role == "user" else "助手：") + mc._clip(x, 1500) for role, x in turns)
    if len(body) > 6000:
        body = body[:1500] + "\n\n…（中间省略）…\n\n" + body[-4400:]
    title = "会话 · " + (mc.headline(first, 24) or "未命名")
    return {"source_id": "conv:%s:%s:%s:%s" % (team[:8], (card0 or "team")[-8:], h, day.replace("-", "")),
            "layer": "conv", "title": title, "body": body, "modified": r["created_at"], "team_id": team,
            "card_id": card, "hash": _sha(title + "\n" + body)}


# 管理员页的「待提炼数」：后台算、缓存起来；status() 只读缓存，绝不让一次 HTTP 请求去扫全部原文
_pending = {"v": 0, "at": 0.0, "busy": False}


def _pending_refresh():
    try:
        if _build["running"]:
            return                        # 提炼正在扫原文：不跟它抢，沿用上次的数
        state = _read_state()
        cur = _sources(wait=False)        # 已经有一次扫描在跑时返回 None
        if cur is None:
            return
        cur = {s["source_id"]: s["hash"] for s in cur}
        known = state.get("sources", {})
        # 不在这次列表里的对话（还在安静期、被隐藏、开关关了）卡片是保留的，不算待提炼
        _pending["v"] = sum(1 for sid, h in cur.items() if known.get(sid, {}).get("hash") != h) + \
            len([sid for sid in set(known) - set(cur) if not sid.startswith("conv:")])
    except Exception:
        pass
    finally:
        _pending.update(at=time.time(), busy=False)


def _pending_sources(max_age=180):
    """max_age：多久重算一次待提炼数。原来 20 秒一次，19k 段对话时等于常年占着扫描锁，
    提炼线程永远排不上队（表现为管理员页一直「准备 0/0」、两个提炼按钮都是灰的）。"""
    if not _pending["busy"] and time.time() - _pending["at"] > max_age:
        _pending["busy"] = True
        threading.Thread(target=_pending_refresh, name="pending-sources", daemon=True).start()
    return _pending["v"]


# ---------------------------------------------------------------------------
# L0 原话索引：对话按「一问一答」切段，混合检索用（卡片层答不上来时往下翻原话；agent 也能用工具直接搜）
# 归属规则和卡片一样：带身份卡的原话只给同一张卡，团队的只给同团队。隐藏的会话不进索引。
# ---------------------------------------------------------------------------
RAW_INDEX_FILE = os.path.join(VEC_DIR, "raw_index.json")
RAW_EMB_FILE = os.path.join(VEC_DIR, "raw_embeddings.npz")
_raw = {"index": [], "emb": None, "built_at": None}


def _raw_load():
    import numpy as np
    try:
        with open(RAW_INDEX_FILE, encoding="utf-8") as f:
            idx = json.load(f)
        emb = np.load(RAW_EMB_FILE)["emb"] if os.path.exists(RAW_EMB_FILE) else None
        if emb is not None and len(emb) == len(idx["items"]):
            _raw.update(index=idx["items"], emb=emb, built_at=idx.get("built_at"))
    except (OSError, ValueError, KeyError):
        pass


_raw_coalesce = {"running": False, "dirty": False}
_raw_coalesce_lock = threading.Lock()


def raw_build_coalesced():
    """005：多次触发合并成一次（团队 / 身份卡连续增删合并时，以前每次都整库重扫一遍对话原文）。
    正在跑就只记一笔「脏」，跑完再补跑一轮；返回 True 表示本线程负责跑。"""
    with _raw_coalesce_lock:
        if _raw_coalesce["running"]:
            _raw_coalesce["dirty"] = True
            return False
        _raw_coalesce["running"] = True
    try:
        while True:
            with _raw_coalesce_lock:
                _raw_coalesce["dirty"] = False
            raw_build()
            with _raw_coalesce_lock:
                if not _raw_coalesce["dirty"]:
                    _raw_coalesce["running"] = False
                    return True
    except Exception:
        with _raw_coalesce_lock:
            _raw_coalesce["running"] = False
        raise


def raw_build():
    """增量：段落内容没变就复用向量。几百段只要几秒；不调用 LLM，不花钱。"""
    import numpy as np
    if _model_state["state"] != "ready":
        return {"skipped": "向量模型未就绪"}
    t0 = time.time()
    chunks = []
    for t in _conversation_threads().values():
        turns = t["turns"]
        users = [x for role, x in turns if role == "user"]
        if all(len(u) <= 30 and _TEST_MSG.search(u.strip()) for u in users):
            continue
        i = 0
        while i < len(turns):
            role, text = turns[i]
            if role != "user":
                i += 1
                continue
            reply = turns[i + 1][1] if i + 1 < len(turns) and turns[i + 1][0] == "assistant" else ""
            i += 2 if reply else 1
            if len(re.sub(r"\s", "", text)) < 6 or not reply:
                continue
            body = "用户：%s\n助手：%s" % (mc._clip(text, 400), mc._clip(reply, 500))
            chunks.append({"id": _sha("%s|%s|%s|%s" % (t["team_id"], t["card_id"], t["hash"], body))[:16],
                           "team_id": t["team_id"], "card_id": t["card_id"], "thread": t["hash"], "day": t["day"],
                           "at": t["at"], "title": mc.headline(t["first"], 24) or "对话", "text": body})
    seen, uniq = set(), []
    for c in chunks:                      # 同一问一答在线程增长后会重复出现：只留一份
        if c["id"] not in seen:
            seen.add(c["id"])
            uniq.append(c)
    with _lock:
        old = {it["id"]: v for it, v in zip(_raw["index"], _raw["emb"] if _raw["emb"] is not None else [])}
    new_vecs = [old.get(c["id"]) for c in uniq]
    todo = [k for k, v in enumerate(new_vecs) if v is None]
    if todo:
        enc = encode([uniq[k]["text"] for k in todo])
        for j, k in enumerate(todo):
            new_vecs[k] = enc[j]
    emb = np.vstack(new_vecs).astype("float32") if uniq else np.zeros((0, 384), "float32")
    os.makedirs(VEC_DIR, exist_ok=True)
    np.savez(RAW_EMB_FILE + ".tmp.npz", emb=emb)
    os.replace(RAW_EMB_FILE + ".tmp.npz", RAW_EMB_FILE)
    _jsave(RAW_INDEX_FILE, {"items": uniq, "built_at": _now()})
    with _lock:
        _raw.update(index=uniq, emb=emb, built_at=_now())
    return {"chunks": len(uniq), "encoded": len(todo), "ms": int((time.time() - t0) * 1000)}


def search_raw(q, k=4, filt=None, wait=2, exclude_thread=None):
    """原话检索（同样是 BM25 + 向量 + RRF）。filt(item) 决定归属可见；exclude_thread 排除正在进行的这段对话。"""
    import retrieval
    with _lock:
        index, emb = _raw["index"], _raw["emb"]
    if not index or not (q or "").strip():
        return []
    qv = encode([q])[0] if _wait_model(wait) and emb is not None else None

    def ok(i):
        it = index[i]
        if exclude_thread and it["thread"] == exclude_thread:
            return False
        return filt is None or filt(it)

    out, per = [], {}
    for i, c, bm, rrf, hit in retrieval.hybrid("raw", index, emb, q, qv, ok, lambda it: it["text"]):
        it = index[i]
        if per.get(it["thread"], 0) >= 2:
            continue
        per[it["thread"]] = per.get(it["thread"], 0) + 1
        out.append(dict(it, cosine=round(c, 4), bm25=round(bm, 3), rrf=round(rrf, 5), exact=hit))
        if len(out) >= k:
            break
    return out


# ---------------------------------------------------------------------------
# 提炼：LLM（网关通道）优先，规则切分兜底
# ---------------------------------------------------------------------------

_KIND_RULES = (
    ("constraint", re.compile(r"必须|禁止|不得|不能|只能|严禁|务必|\bmust\b|\bnever\b", re.I)),
    ("decision", re.compile(r"决定|决策|选定|采用|改为|定为|\bdecid", re.I)),
    ("procedure", re.compile(r"步骤|流程|首先|然后|运行|执行|命令|启动|调用|配置")),
    ("lesson", re.compile(r"经验|教训|踩坑|注意|原因|修复|问题|失败|避免")),
    ("preference", re.compile(r"偏好|喜欢|习惯|倾向|更愿意")),
)
_STOP = set("的了和与是在并及或把被将对为也而就都这那") | {"我们", "你们", "他们", "以及", "可以", "需要", "进行", "使用", "一个"}
# 查询里的虚词二元组，不参与关键词打分
_STOP |= {"怎么", "么办", "了怎", "什么", "如何", "为什", "什么", "是不", "一下", "请问", "有没", "没有"}


def _guess_kind(text):
    for kind, rx in _KIND_RULES:
        if rx.search(text):
            return kind
    return "fact"


def _keywords(text, n=6):
    en = re.findall(r"[A-Za-z][A-Za-z0-9_.\-/]{2,}", text)
    zh = []
    for seg in re.split(r"[^一-鿿]+", text):
        for part in re.split(r"[的了和与是在并及或把被将对为也而就都这那]", seg):
            if 2 <= len(part) <= 6:
                zh.append(part)
    seen, out = set(), []
    counts = {}
    for w in en + zh:
        counts[w.lower()] = counts.get(w.lower(), 0) + 1
    for w in sorted(en + zh, key=lambda w: -counts[w.lower()]):
        lw = w.lower()
        if lw in seen or lw in _STOP:
            continue
        seen.add(lw)
        out.append(w)
        if len(out) >= n:
            break
    return out


def distill_rule(src):
    """按标题与段落切块，每块 ≤ 360 字；标题取所在小节标题，种类与关键词按规则推断。"""
    parts = re.split(r"^#{1,6}\s+(.+?)\s*$", src["body"], flags=re.M)
    sections = [(src["title"], parts[0])] + [(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    chunks = []
    for heading, text in sections:
        paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        buf = ""
        for p in paras:
            if buf and len(buf) + len(p) > 360:
                chunks.append((heading, buf))
                buf = ""
            buf = (buf + "\n" + p).strip()
            while len(buf) > 420:
                chunks.append((heading, buf[:360]))
                buf = buf[360:]
        if buf:
            chunks.append((heading, buf))
    if not chunks:
        chunks = [(src["title"], src["title"])]
    out = []
    for heading, text in chunks[:12]:
        title = heading if heading and heading != src["title"] else re.split(r"[。！？\n]", text)[0]
        out.append({"kind": _guess_kind(heading + text), "title": mc._clip(title.strip(" #"), 40),
                    "content": text.strip(), "keywords": _keywords(heading + " " + text)})
    return out



# ---------------------------------------------------------------------------
# 记忆管理员的启动文件（librarian_soul.md）：团队与身份卡的职责花名册。
# 从对话（L0）提炼时把它带进提示词，让管理员按「这条知识和谁的职责相关」来定归属，而不是谁的对话就归谁：
#   和某张身份卡的职责相关 → 绑给那张卡；只和某个团队整体相关 → 绑给团队；通用的 → 公共。
# 从对话提炼出的卡片所有团队、所有身份卡都能检索到（见 agent_knowledge.visibility），归属只决定优先推送给谁。
# 文件分两段：上半段每次提炼前按网关里的团队 / 身份卡自动重写；分隔线以下是你自己补充的说明，永远保留。
# ---------------------------------------------------------------------------
SOUL_FILE = os.path.join(VEC_DIR, "librarian_soul.md")
SOUL_SPLIT = "<!-- 以下是你补充的说明：自动更新不会覆盖这一段 -->"


def librarian_roster():
    """返回 (花名册文字, {归属代号: (team_id, card_id)})，并把启动文件写到磁盘。"""
    teams, cards = [], []
    try:
        con = mc._gw()
        try:
            teams = [dict(r) for r in con.execute(
                "SELECT id, name, description FROM teams WHERE status='active' ORDER BY created_at")]
            cards = [dict(r) for r in con.execute(
                "SELECT c.id, c.team_id, c.name, c.role, c.responsibilities, c.boundaries FROM identity_cards c "
                "JOIN teams t ON t.id = c.team_id WHERE c.status='active' AND t.status='active' ORDER BY c.name")]
        finally:
            con.close()
    except Exception:
        pass
    owners, lines = {"public": (None, None)}, [
        "# 记忆管理员启动文件",
        "",
        "你管理整个记忆网关的知识。下面是网关里每个团队和身份卡的职责。提炼对话时，按「这条知识和谁的职责相关」定归属：",
        "- 和某张身份卡的职责直接相关 → card:<编号>（可以是别的团队的卡，不一定是说这段话的那张）",
        "- 只和某个团队整体相关、不属于具体哪张卡 → team:<编号>",
        "- 通用的、或说不清归谁 → public（宁可公共，也不要硬绑给无关的卡或团队）",
        "所有团队和身份卡都能检索到提炼出的知识；归属只决定优先推送给谁。",
        ""]
    for t in teams:
        owners["team:" + t["id"]] = (t["id"], None)
        lines.append("## 团队「%s」 team:%s" % (t["name"], t["id"]))
        if (t.get("description") or "").strip():
            lines.append(mc._clip(t["description"].strip(), 200))
        for c in cards:
            if c["team_id"] != t["id"]:
                continue
            owners["card:" + c["id"]] = (c["team_id"], c["id"])
            desc = "；".join(x for x in (
                ("职责：" + mc._clip(c["responsibilities"].strip(), 220)) if (c.get("responsibilities") or "").strip() else "",
                ("边界：" + mc._clip(c["boundaries"].strip(), 120)) if (c.get("boundaries") or "").strip() else "") if x)
            lines.append("- 身份卡「%s」 card:%s（%s）%s" % (c["name"], c["id"], c.get("role") or "", ("：" + desc) if desc else ""))
        lines.append("")
    auto = "\n".join(lines).strip()
    user = ""
    try:
        with open(SOUL_FILE, encoding="utf-8") as f:
            old = f.read()
        if SOUL_SPLIT in old:
            user = old.split(SOUL_SPLIT, 1)[1].strip()
    except OSError:
        pass
    try:
        os.makedirs(VEC_DIR, exist_ok=True)
        with open(SOUL_FILE, "w", encoding="utf-8") as f:
            f.write(auto + "\n\n" + SOUL_SPLIT + "\n" + (user + "\n" if user else ""))
    except OSError:
        pass
    text = auto + (("\n\n## 补充说明\n" + mc._clip(user, 2000)) if user else "")
    return text, owners


def _owner_of_item(it, owners):
    o = str(it.get("owner") or "public").strip()
    return o if o in owners else "public"


_LLM_SYSTEM = (
    "你是团队记忆系统的「记忆管理员」。把一份记忆纪要提炼成向量库条目，供以后语义检索。\n"
    "只输出 JSON 数组，不要任何解释或代码块标记。每个条目格式：\n"
    '{"kind":"fact|decision|lesson|procedure|constraint|preference","title":"不超过30字的标题",'
    '"content":"40~200字，完整自成一体（结论+理由+做法/依据），保留关键名词、数字、文件名、命令","keywords":["3到6个关键词"]}\n'
    "提炼标准（宁缺毋滥）：\n"
    "1. 只录「以后还用得上」的硬信息：做过的决定及理由、踩坑及解法、可复制的流程/命令、硬性约束、关键数字/文件名/路径。\n"
    "2. content 写成完整一段，脱离原文也能看懂；一句话口号、没头没尾的碎片不要录。\n"
    "3. 信息量低的内容（寒暄、过程描述、显而易见的常识、没有具体内容的表态）直接不录。\n"
    "4. 唯一例外：某句话本身就是一条极关键的硬结论（硬性决定、精确命令、不可违反的约束），可原样录成一条，但 title 和 keywords 要标出关键点。\n"
    "提炼 1~5 条；同一件事只写一条；原文没有有效信息就输出 []。不要编造原文里没有的内容。"
)


def _channel_rows():
    """库里所有启用中的 chat_completions 通道，按「活跃团队 → 名为 default → 默认团队」排序。"""
    if not _db_path:
        return []
    con = sqlite3.connect(_db_path, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT c.id, c.team_id, c.name, c.base_url, c.model, c.api_key_ref, t.status AS tstatus "
            "FROM upstream_channels c LEFT JOIN teams t ON t.id = c.team_id "
            "WHERE c.protocol='chat_completions' AND c.enabled=1").fetchall()
    finally:
        con.close()
    rows = [dict(r) for r in rows]
    rows.sort(key=lambda r: (r["tstatus"] != "active", r["name"] != "default", r["team_id"] != "team-default-001"))
    return rows


def _is_local_gateway(base_url):
    """指向本机网关自己（127.0.0.1:809x）：提炼要直连上游，否则管理员自己的请求会被录成会话记忆。"""
    return "127.0.0.1:809" in base_url or "localhost:809" in base_url


def _route_channel(row, model, opts=None):
    """把一条通道行变成可调用的 channel 字典；解不出密钥或指向本机网关的跳过。
    opts：这条路由的选项（推理强度、超时、同时调用上限、读图标记），没给就用默认值。"""
    key = _secret_reader(row["api_key_ref"]) if _secret_reader and row["api_key_ref"] else None
    if not (key and row["base_url"].startswith(("http://", "https://")) and not _is_local_gateway(row["base_url"])):
        return None
    if not _MODEL_RE.fullmatch(model or row["model"] or ""):
        return None
    o = _fill_route(opts or {})
    # 提炼模型可以单独指定，不必跟通道的默认模型一致
    return {"id": row["id"], "name": row["name"], "model": model or row["model"],
            "base_url": row["base_url"].rstrip("/"), "key": key, "reasoning": o["reasoning"],
            "timeout": o["timeout"], "max_parallel": o["max_parallel"], "vision": o["vision"]}


def _pick_routes(cfg):
    """按配置顺序返回可用的提炼通道列表（模型路由）。前面的失败就自动用后面的。
    关掉（enabled=false）的路由不用；路由全关了就一条都不给（不再退回自动挑通道）。"""
    rows = _channel_rows()
    out, seen = [], set()

    def add(ch):
        if not ch:
            return False
        k = (ch["id"], ch["model"])
        if k in seen:
            return True                    # 同一条重复配置：算已满足，不重复排
        seen.add(k)
        out.append(ch)
        return True

    items = [r for r in (cfg.get("routes") or []) if isinstance(r, dict)]
    off = {(str(r.get("channel_id") or ""), str(r.get("model") or "").strip()) for r in items
           if r.get("enabled") is False}
    for item in items:
        if item.get("enabled") is False:
            continue
        cid, model = str(item.get("channel_id") or ""), str(item.get("model") or "").strip()
        cand = [r for r in rows if r["id"] == cid] if cid else rows
        for row in cand:
            if add(_route_channel(row, model, item)):
                break
    if items and len(off) and all(r.get("enabled") is False for r in items):
        return out
    # 兼容只有 channel_id / model 的老配置：把它当作最后一条路由（它跟着第一条路由走，那条关了就不用）
    if not out or cfg.get("channel_id"):
        cid, model = str(cfg.get("channel_id") or ""), str(cfg.get("model") or "").strip()
        if (cid, model) not in off:
            cand = [r for r in rows if r["id"] == cid] if cid else rows
            for row in cand:
                if add(_route_channel(row, model)):
                    break
    return out


def _pick_channel(cfg):
    routes = _pick_routes(cfg)
    return routes[0] if routes else None


_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")
_RETRY_HTTP = (429, 502, 503, 504)       # 这些状态和超时：先短退避重试一次，再换下一条路由
_SECRET_RE = re.compile(r"(?i)(sk-[A-Za-z0-9_\-]{6,}|gw_[A-Za-z0-9_]{6,}|bearer\s+[A-Za-z0-9_\-.=]{6,})")


class UpstreamError(Exception):
    """调上游失败。消息里已去掉密钥；status = HTTP 状态码（连不上 / 超时为 None）。"""

    def __init__(self, message, status=None, retryable=False, timeout=False, detail=""):
        super().__init__(message)
        self.status, self.retryable, self.timeout, self.detail = status, retryable, timeout, detail


def _scrub(text, key=None):
    """任何要进日志 / 报错 / 返回值的文字都先过这里：把密钥原文和像密钥的片段换成 ***。"""
    text = str(text or "")
    if key:
        text = text.replace(key, "***")
    return _SECRET_RE.sub("***", text)


def _reasoning_extra(model, level):
    """推理强度 → chat/completions 的额外参数。返回 (参数, 提示或 None)；level 为空时什么都不传。
    写法出自「接口神器」接口速查.db：DeepSeek V4 页#9957（thinking.type 开关 + reasoning_effort，low/medium 由上游映射成 high）、
    Kimi K3 页#11337（只认 reasoning_effort=max，始终推理）、Kimi K2.x 页#11336/#10909（thinking.type enabled/disabled）、
    OpenAI 页#9541（reasoning_effort none/minimal/low/medium/high）、速查表页#17（GPT 推理系 / Grok 用 reasoning_effort，
    gpt-4o 等非推理模型不注入，防中转 400）。其余模型按 OpenAI 通用写法 reasoning_effort。
    上游不认这些参数（400/422）时 chat() 会自动去掉参数重试一次。"""
    if not level:
        return {}, None
    m = (model or "").lower()
    if "deepseek" in m:
        if level == "off":
            return {"thinking": {"type": "disabled"}}, None
        return {"thinking": {"type": "enabled"}, "reasoning_effort": level}, None
    if "kimi-k3" in m or re.search(r"(^|/)k3\b", m):
        if level == "off":
            return {}, "kimi-k3 始终推理，关不掉思考，已按默认调用"
        return {"reasoning_effort": "max"}, None
    if "kimi" in m:
        return {"thinking": {"type": "disabled" if level == "off" else "enabled"}}, None
    if re.search(r"gpt-4|gpt-3\.5|chatgpt", m):
        return {}, "这个模型不支持推理强度，已忽略"
    if re.search(r"(^|[/:_-])o[134](\b|-)", m):
        if level == "off":
            return {"reasoning_effort": "low"}, "o 系列关不掉思考，已用最低档 low"
        if level == "max":
            return {"reasoning_effort": "high"}, "OpenAI 的 o 系列最高只到 high，已用 high"
        return {"reasoning_effort": level}, None
    if "gpt-5" in m or "codex" in m:
        if level == "max":
            return {"reasoning_effort": "high"}, "GPT 系列没有「最高」档，已用 high"
        return {"reasoning_effort": "none" if level == "off" else level}, None
    if "grok" in m:
        if level == "off":
            return {}, "Grok 关不掉思考，已按默认调用"
        return {"reasoning_effort": "low" if level == "low" else "high"}, ("Grok 没有「最高」档，已用 high" if level == "max" else None)
    if level == "off":
        return {}, "这个模型没有通用的关思考参数，已按默认调用"
    if level == "max":
        return {"reasoning_effort": "high"}, "这个模型没有「最高」档，已用 high"
    return {"reasoning_effort": level}, None


_extra_rejected = {}                     # (上游, 模型, 参数) → 上游最近一次拒收这些额外参数的时间
_extra_lock = threading.Lock()


def _chat_post(channel, messages, max_tokens, timeout, extra):
    payload = {"model": channel["model"], "messages": messages, "temperature": .2,
               "max_tokens": max_tokens, "stream": False}
    payload.update(extra)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(channel["base_url"] + "/chat/completions", data=body, method="POST")
    req.add_header("Authorization", "Bearer " + channel["key"])
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", _UA)
    key = channel.get("key")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(800).decode("utf-8", "replace")
        except Exception:
            detail = ""
        finally:
            e.close()
        detail = _scrub(mc._clip(re.sub(r"\s+", " ", detail), 160), key)
        raise UpstreamError("HTTP %d: %s" % (e.code, detail or _scrub(e.reason, key)), status=e.code,
                            retryable=e.code in _RETRY_HTTP, detail=detail) from None
    except (socket.timeout, TimeoutError):
        raise UpstreamError("上游 %s 秒内没有回复（超时）" % timeout, retryable=True, timeout=True) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise UpstreamError("上游 %s 秒内没有回复（超时）" % timeout, retryable=True, timeout=True) from None
        raise UpstreamError("连不上上游：%s" % _scrub(e.reason, key)) from None
    except (http.client.HTTPException, OSError) as e:
        raise UpstreamError("上游连接中断：%s" % _scrub("%s %s" % (type(e).__name__, e), key)) from None


def chat(channel, messages, max_tokens=1200, timeout=None, info=None):
    """直接调上游（不经网关，避免把管理员自己的提炼请求录成会话记忆）。
    channel 里带路由选项：reasoning 按模型映射成上游参数；timeout 没传时用路由自己的超时（默认 90 秒）。
    上游因为额外参数返回 400/422 时去掉参数重试一次（之后 10 分钟内这条上游+模型不再带这些参数）。
    info（可选 dict）：回填 warning。失败抛 UpstreamError / ValueError，消息里不含密钥。"""
    if timeout is None:
        timeout = channel.get("timeout") or ROUTE_DEFAULTS["timeout"]
    extra, hint = _reasoning_extra(channel["model"], channel.get("reasoning") or "")
    warn = [hint] if hint else []
    rk = (channel["base_url"], channel["model"], json.dumps(extra, sort_keys=True))
    if extra:
        with _extra_lock:
            t = _extra_rejected.get(rk)
        if t and time.time() - t < 600:
            extra = {}
            warn.append("上游不接受推理参数，这次按不带参数调用")
    try:
        raw = _chat_post(channel, messages, max_tokens, timeout, extra)
    except UpstreamError as e:
        if not (extra and e.status in (400, 422)):
            raise
        raw = _chat_post(channel, messages, max_tokens, timeout, {})
        with _extra_lock:
            _extra_rejected[rk] = time.time()
        warn.append("上游不接受推理参数（HTTP %d），已去掉参数重试" % e.status)
    if info is not None and warn:
        info["warning"] = "；".join(dict.fromkeys(warn))
    text = mc.reply_text(raw)
    if not text:
        # 推理型模型（deepseek-flash 等）有时把内容全写进 reasoning_content，正式回答留空
        try:
            ch0 = (json.loads(raw).get("choices") or [{}])[0]
            text = ((ch0.get("message") or {}).get("reasoning_content") or "").strip()
        except (ValueError, AttributeError, IndexError):
            text = ""
    if not text:
        raise ValueError("上游返回为空")
    return text


def _chat_post_stream(channel, messages, max_tokens, timeout, extra):
    """流式调上游（OpenAI 兼容 /chat/completions），逐块 yield 文本增量。
    上游因额外参数返回 400/422 时抛 UpstreamError（由 chat_stream 去参数重试）。"""
    payload = {"model": channel["model"], "messages": messages, "temperature": .2,
               "max_tokens": max_tokens, "stream": True}
    payload.update(extra)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(channel["base_url"] + "/chat/completions", data=body, method="POST")
    req.add_header("Authorization", "Bearer " + channel["key"])
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", _UA)
    key = channel.get("key")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            detail = e.read(800).decode("utf-8", "replace")
        except Exception:
            detail = ""
        finally:
            e.close()
        detail = _scrub(mc._clip(re.sub(r"\s+", " ", detail), 160), key)
        raise UpstreamError("HTTP %d: %s" % (e.code, detail or _scrub(e.reason, key)), status=e.code,
                            retryable=e.code in _RETRY_HTTP, detail=detail) from None
    except (socket.timeout, TimeoutError):
        raise UpstreamError("上游 %s 秒内没有回复（超时）" % timeout, retryable=True, timeout=True) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise UpstreamError("上游 %s 秒内没有回复（超时）" % timeout, retryable=True, timeout=True) from None
        raise UpstreamError("连不上上游：%s" % _scrub(e.reason, key)) from None
    except (http.client.HTTPException, OSError) as e:
        raise UpstreamError("上游连接中断：%s" % _scrub("%s %s" % (type(e).__name__, e), key)) from None
    try:
        with resp:
            while True:
                line = resp.readline()
                if not line:
                    break
                s = line.decode("utf-8", "replace").strip()
                if not s.startswith("data:"):
                    continue
                data = s[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content")
                if delta:
                    yield delta
    except (socket.timeout, TimeoutError, http.client.HTTPException, OSError) as e:
        # 已经 yield 过增量就不再报错（上游流中途断，返回已收到的部分）
        raise UpstreamError("上游连接中断：%s" % _scrub(type(e).__name__, key)) from None


def chat_stream(channel, messages, max_tokens=1200, timeout=None, info=None):
    """流式调上游，逐块 yield 文本增量。参数语义同 chat()；上游因额外参数 400/422 时去参数重试一次。"""
    if timeout is None:
        timeout = channel.get("timeout") or ROUTE_DEFAULTS["timeout"]
    extra, hint = _reasoning_extra(channel["model"], channel.get("reasoning") or "")
    warn = [hint] if hint else []
    rk = (channel["base_url"], channel["model"], json.dumps(extra, sort_keys=True))
    if extra:
        with _extra_lock:
            t = _extra_rejected.get(rk)
        if t and time.time() - t < 600:
            extra = {}
            warn.append("上游不接受推理参数，这次按不带参数调用")
    if info is not None and warn:
        info["warning"] = "；".join(dict.fromkeys(warn))
    got = False
    try:
        for piece in _chat_post_stream(channel, messages, max_tokens, timeout, extra):
            got = True
            yield piece
    except UpstreamError as e:
        if not (extra and e.status in (400, 422)):
            raise
        with _extra_lock:
            _extra_rejected[rk] = time.time()
        warn.append("上游不接受推理参数（HTTP %d），已去掉参数重试" % e.status)
        if info is not None:
            info["warning"] = "；".join(dict.fromkeys(warn))
        for piece in _chat_post_stream(channel, messages, max_tokens, timeout, {}):
            got = True
            yield piece
    if not got:
        raise ValueError("上游返回为空")


_LLM_CONV_SYSTEM = (
    "你是团队记忆系统的「记忆管理员」。下面是一段 AI 助手与用户的真实对话记录。只提炼以后对团队其他 AI 助手"
    "也有用、可以长期复用的知识：项目事实、做过的决定及理由、踩过的坑和解法、操作流程与命令、必须遵守的约束、"
    "用户偏好。不要记录寒暄、一次性的问答、测试、闲聊，也不要记录对话本身的过程。\n"
    "只输出 JSON 数组，不要任何解释或代码块标记。每个条目格式：\n"
    '{"kind":"fact|decision|lesson|procedure|constraint|preference","title":"不超过30字的标题",'
    '"content":"40~200字，完整自成一体（结论+理由+做法/依据），保留关键名词、数字、文件名、命令","keywords":["3到6个关键词"],"owner":"card:<编号>/team:<编号>/public"}\n'
    "提炼标准（宁缺毋滥）：\n"
    "1. 只录「长期复用」的知识；一句话说不清、没有具体信息量的话不录。\n"
    "2. content 写成完整一段，脱离对话也能看懂；一句话口号、没头没尾的碎片不录。\n"
    "3. 唯一例外：某句话本身就是一条极关键的硬结论（硬性决定、精确命令、不可违反的约束、关键数字），可原样录成一条，但 title 和 keywords 要标出关键点。\n"
    "提炼 0~5 条；没有值得长期保存的知识就输出 []。不要编造对话里没有的内容。\n"
    "每条还要正确填 owner 字段：按下面「记忆管理员启动文件」里的职责，写最相关的 card:<编号>/team:<编号>/public。"
    "对话是谁说的不等于知识归谁：和那张身份卡、那个团队的职责无关就不要绑给它。"
)


def _json_items(text):
    """模型返回的 JSON 数组：正常就整体解析，被截断/夹带代码块时逐对象抢救。"""
    m = re.search(r"\[[\s\S]*\]", text or "")
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    start = (text or "").find("[")
    if start < 0:
        raise ValueError("没有返回 JSON 数组")
    items = []
    for obj in re.finditer(r"\{[^{}]*\}", text[start:]):
        try:
            items.append(json.loads(obj.group(0)))
        except ValueError:
            continue
    if not items:
        raise ValueError("没有返回 JSON 数组")
    return items


def distill_llm(src, channel, roster=None, info=None):
    content = "来源：%s「%s」\n修改时间：%s\n\n%s" % (src["layer"].upper(), src["title"], src["modified"],
                                                src["body"][:6000])
    system = _LLM_CONV_SYSTEM if src["layer"] == "conv" else _LLM_SYSTEM
    if src["layer"] == "conv" and roster:
        hint = next((k for k, v in roster[1].items() if v[1] and v[1] == src.get("card_id")), None) or \
            ("team:" + src["team_id"] if src.get("team_id") else "public")
        system += "\n\n" + roster[0] + "\n\n（这段对话来自 %s，只作参考，不代表知识就归它。）" % hint
    text = chat(channel, [{"role": "system", "content": system}, {"role": "user", "content": content}],
                max_tokens=1800, info=info)
    items = _json_items(text)
    out = []
    for it in items[:5]:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()
        body = str(it.get("content") or "").strip()
        if not title or not body:
            continue
        kind = it.get("kind") if it.get("kind") in KINDS else _guess_kind(title + body)
        kw = [str(k).strip() for k in (it.get("keywords") or []) if str(k).strip()][:8]
        e = {"kind": kind, "title": mc._clip(title, 40), "content": mc._clip(body, 400),
             "keywords": kw or _keywords(title + body)}
        if src["layer"] == "conv" and roster:
            e["owner"] = _owner_of_item(it, roster[1])
        out.append(e)
    return out


# ---------------------------------------------------------------------------
# 构建（增量）
# ---------------------------------------------------------------------------

CONV_FAIL_LIMIT = 3          # 同一份对话连续提炼失败几次后先搁置，等它有新内容再试

_raw_busy = {"on": False}


def _raw_touch():
    """原话索引 + 岗位说明都要重读一遍全部对话（几分钟）：全部放到后台，不占「正在提炼」。"""
    if _raw_busy["on"]:
        return

    def work():
        _raw_busy["on"] = True
        try:
            raw_build()
        except Exception as e:                      # noqa: BLE001
            print("原话索引更新失败：%s" % e, flush=True)
        try:
            _run_hooks()
        finally:
            _raw_busy["on"] = False

    threading.Thread(target=work, name="post-build", daemon=True).start()


BACKOFF_RANGE = (0.5, 2.0)     # 429 / 502 / 503 / 504 / 超时后，同一条路由等这么几秒再试一次（只试一次）
_build_count_lock = threading.Lock()


def _build_done_inc():
    with _build_count_lock:
        _build["done"] += 1


class _Router:
    """一次提炼里的路由调度（多线程共用）：spread 策略的起始路由轮转、每条路由的同时调用上限（信号量）、
    run 里各项计数加锁更新。"""

    def __init__(self, routes, strategy, run):
        self.routes, self.strategy, self.run = routes, strategy, run
        self.lock = threading.Lock()
        self.sems = [threading.BoundedSemaphore(r["max_parallel"]) if r.get("max_parallel") else None
                     for r in routes]
        self.turn = 0

    def order(self):
        n = len(self.routes)
        if self.strategy != "spread" or n < 2:
            return list(range(n))          # failover：永远从第一条开始，前面的失败才换后面的
        with self.lock:
            start = self.turn % n
            self.turn += 1
        return [(start + i) % n for i in range(n)]

    def call(self, ms):
        with self.lock:
            self.run["llm_calls"] += 1
            self.run["llm_ms"] = self.run.get("llm_ms", 0) + ms

    def ok(self, ch, info):
        with self.lock:
            rs = self.run.setdefault("route_ok", {})
            rs[ch["name"]] = rs.get(ch["name"], 0) + 1
            if info.get("warning"):
                w = self.run.setdefault("warnings", [])
                msg = "%s: %s" % (ch["name"], info["warning"])
                if msg not in w and len(w) < 10:
                    w.append(msg)

    def fail(self, src, ch, e, retry):
        with self.lock:
            self.run["llm_failures"] += 1
            rf = self.run.setdefault("route_fail", {})
            rf[ch["name"]] = rf.get(ch["name"], 0) + 1
            if retry:
                self.run["retries"] = self.run.get("retries", 0) + 1
            if len(self.run["errors"]) < 30:      # 路由多时只留前几条，免得日志被刷爆
                self.run["errors"].append("%s @%s: %s" % (src["source_id"], ch["name"],
                                                         mc._clip(_scrub(e, ch.get("key")), 100)))


def _distill_one(src, roster, rt):
    """一份需要调模型的来源：按路由顺序试（spread 从轮转到的那条开始），前一条失败换下一条。
    限流 / 网关错误 / 超时先在同一条上短退避重试一次。返回 (条目或 None, 提炼方式)。"""
    title = (src.get("title") or "").strip() or src["source_id"]
    try:
        for i in rt.order():
            ch, sem = rt.routes[i], rt.sems[i]
            for attempt in (0, 1):
                info, retry = {}, False
                if sem:
                    sem.acquire()
                t0 = time.time()
                try:
                    entries = distill_llm(src, ch, roster, info=info)
                except Exception as e:
                    retry = attempt == 0 and bool(getattr(e, "retryable", False))
                    rt.call(int((time.time() - t0) * 1000))
                    rt.fail(src, ch, e, retry)
                else:
                    rt.call(int((time.time() - t0) * 1000))
                    rt.ok(ch, info)
                    _blog("ok", "「%s」→ %d 条（%s）" % (title[:30], len(entries or []), ch["name"]))
                    return entries, "llm:" + ch["name"]
                finally:
                    if sem:
                        sem.release()
                if not retry:
                    break
                time.sleep(random.uniform(*BACKOFF_RANGE))
        _blog("warn", "「%s」LLM 全部失败，退回规则切分" % title[:30])
        return None, "rule"
    finally:
        _build_done_inc()


def _build_age_s():
    """这一轮提炼已经跑了多少秒；读不到开始时间返回 None。"""
    started = _build.get("started_at")
    if not started:
        return None
    try:
        t = datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - t).total_seconds()


def build(mode="auto", full=False, conv_settle=None):
    import numpy as np
    with _lock:
        if _build["running"]:
            age = _build_age_s()
            if age is not None and age < BUILD_STALE_S:
                raise mc.ApiError(409, "记忆管理员正在提炼，请稍后")
            # 上一轮卡在「准备」太久（扫对话原文时被别的扫描饿死，线程还在但不会再有进展）：
            # 放行新一轮，否则这个标号会一直挂着，两个提炼按钮永远是灰的
            _build.update(running=False, phase="", last={"at": _build.get("started_at"), "mode": "abandoned",
                                                          "errors": ["上一轮超过 %d 分钟没有推进，已放弃"
                                                                     % (BUILD_STALE_S // 60)]})
        _build.update(running=True, done=0, total=0, phase="准备", started_at=_now())
    t0 = time.time()
    run = {"at": _now(), "mode": mode, "full": full, "llm_calls": 0, "llm_failures": 0, "errors": []}
    with _build_log_lock:
        _build_log.clear()
    _blog("info", "开始%s提炼 · 方式 %s" % ("全量" if full else "增量", {"auto": "自动", "llm": "只用 LLM", "rule": "只用规则"}.get(mode, mode)))
    try:
        if not _wait_model(60):
            raise mc.ApiError(503, "向量模型不可用：%s" % (_model_state.get("error") or "仍在加载"))
        _blog("info", "向量模型就绪")
        cfg = get_config()
        routes = _pick_routes(cfg) if mode in ("auto", "llm") else []
        channel = routes[0] if routes else None
        if mode == "llm" and not channel:
            raise mc.ApiError(400, "没有可用的 chat_completions 通道（需启用且本机能解出密钥）")
        run["channel"] = channel and {"id": channel["id"], "name": channel["name"], "model": channel["model"]}
        run["routes"] = [{"id": c["id"], "name": c["name"], "model": c["model"]} for c in routes]
        _blog("info", "LLM 通道 %d 条 · 策略 %s%s" % (len(routes), "spread" if cfg["route_strategy"] == "spread" else "failover",
              " · " + "、".join("%s(%s)" % (c["name"], c["model"]) for c in routes) if routes else ""))
        state = _read_state()
        old_src = state.get("sources", {})
        with _lock:
            old_index, old_emb = list(_store["index"]), _store["emb"]
        old_vec = {}
        if old_emb is not None:
            for i, it in enumerate(old_index):
                old_vec[it["data"]["id"]] = (it, old_emb[i])
        sources = _sources(conv_settle)
        roster = librarian_roster()
        suppressed_ids = set(_jload(SUPPRESS_FILE, []))
        _build.update(total=len(sources), phase="提炼")
        _blog("info", "收集到 %d 份来源" % len(sources))
        new_items, to_encode, new_src = [], [], {}
        changed = 0
        # 第一遍：按原顺序给每份来源定处理方式；要调模型的交给线程池并发提炼（同时进行 concurrency 个调用）。
        # 第二遍再按原顺序组装，条目、编号、顺序都和串行时一样；下面各分支的处理和原来的串行版一字不差。
        plan, jobs = [], []
        for k, src in enumerate(sources):
            prev = old_src.get(src["source_id"])
            # 被用户改写或删除的自动卡片（在屏蔽名单里）算「已处理」：原文没变就不该重新提炼，
            # 否则会凭空多出一张和用户版本重复的卡片，LLM 模式下还白花一次调用
            reuse = (not full and prev and prev.get("hash") == src["hash"]
                     and all(e in old_vec or e in suppressed_ids for e in prev.get("entries", [])))
            # 005：对话来源上次提炼出 0 条、且提炼它的通道已不是现在的首选通道 → 换新首选重炼一次。
            # 起因：11-09 起首选通道对对话几乎一律返回 []，空结果被当成「已处理」永不重跑。
            # 重炼后 distilled_by 变成新通道，不会反复重跑；原本 0 条，也不会产生重复卡片。
            if (reuse and src["layer"] == "conv" and routes and not prev.get("entries")
                    and str(prev.get("distilled_by") or "").startswith("llm:")
                    and prev.get("distilled_by") != "llm:%s" % routes[0].get("name")):
                reuse = False
            if reuse:
                plan.append("reuse")
            elif src["layer"] == "conv" and prev and prev.get("fail_hash") == src["hash"] \
                    and prev.get("fails", 0) >= CONV_FAIL_LIMIT and not full:
                plan.append("failing")
            elif src["layer"] == "conv" and not routes:
                plan.append("noroute")
            else:
                changed += 1
                plan.append("work")
                if routes:
                    jobs.append(k)          # 进度在调用完成时计
                continue
            _build_done_inc()
        run.update(concurrency=cfg["concurrency"], strategy=cfg["route_strategy"], wall_ms=0)
        _blog("info", "需重新提炼 %d 份 · 复用 %d 份 · 跳过 %d 份" % (changed, plan.count('reuse'),
              plan.count('failing') + plan.count('noroute')))
        results = {}
        if jobs:
            _blog("info", "并发 LLM 提炼 %d 份 · 并发 %d" % (len(jobs), cfg["concurrency"]))
            rt = _Router(routes, cfg["route_strategy"], run)
            w0 = time.time()
            with ThreadPoolExecutor(max_workers=max(1, min(cfg["concurrency"], len(jobs))),
                                    thread_name_prefix="librarian-llm") as ex:
                futs = {k: ex.submit(_distill_one, sources[k], roster, rt) for k in jobs}
            results = {k: f.result() for k, f in futs.items()}
            run["wall_ms"] = int((time.time() - w0) * 1000)
        for k, src in enumerate(sources):
            prev = old_src.get(src["source_id"])
            if plan[k] == "reuse":
                for eid in prev["entries"]:
                    if eid in old_vec:
                        new_items.append(old_vec[eid])
                new_src[src["source_id"]] = prev
            elif plan[k] == "failing":
                for eid in prev.get("entries", []):
                    if eid in old_vec:
                        new_items.append(old_vec[eid])
                new_src[src["source_id"]] = prev
                run["skipped_failing"] = run.get("skipped_failing", 0) + 1
            elif plan[k] == "noroute":
                # 对话只用 LLM 提炼（规则切分会把聊天原文切成一堆碎卡片）；没有通道就先跳过，下次再试
                if prev:
                    for eid in prev.get("entries", []):
                        if eid in old_vec:
                            new_items.append(old_vec[eid])
                    new_src[src["source_id"]] = prev
            else:
                entries, by = results[k] if k in results else (None, "rule")
                if entries is None and src["layer"] == "conv":
                    # LLM 失败：旧卡片照留，记下失败次数；原文不变时连续失败 3 次就不再白花钱重试
                    fails = (prev or {}).get("fails", 0) + 1 if (prev or {}).get("fail_hash") == src["hash"] else 1
                    for eid in (prev or {}).get("entries", []):
                        if eid in old_vec:
                            new_items.append(old_vec[eid])
                    new_src[src["source_id"]] = dict(prev or {"entries": []}, fails=fails, fail_hash=src["hash"],
                                                     hash=(prev or {}).get("hash"), title=src["title"])
                    continue
                if k not in results:
                    _build_done_inc()           # 没有可用路由、直接规则切分的来源在这里计进度
                if not entries and src["layer"] != "conv":
                    entries, by = distill_rule(src), "rule"
                entries = entries or []
                ids = []
                for idx, e in enumerate(entries):
                    team_id, card_id = src.get("team_id"), src.get("card_id")
                    extra = {}
                    if src["layer"] == "conv" and "owner" in e:
                        # 归属按职责定（见 librarian_soul.md），不按谁的对话；出处另记一份
                        team_id, card_id = roster[1].get(e.pop("owner"), (None, None))
                        extra = {"origin_team_id": src.get("team_id"), "origin_card_id": src.get("card_id")}
                    data = dict(e, id=_sha("%s|%d|%s" % (src["source_id"], idx, e["content"]))[:16],
                                source_id=src["source_id"], source_title=src["title"], layer=src["layer"],
                                modified=src["modified"], distilled_by=by, team_id=team_id,
                                card_id=card_id, **extra)
                    ids.append(data["id"])
                    to_encode.append(len(new_items))
                    new_items.append(({"type": e["kind"], "data": data}, None))
                new_src[src["source_id"]] = {"hash": src["hash"], "entries": ids, "distilled_by": by,
                                             "at": _now(), "title": src["title"]}
        # 从对话炼出的知识不会因为对话「这次没被读到」而消失：还在 30 分钟安静期、被隐藏、或关掉了
        # 「从对话提炼」，都保留上次的卡片；只有这段对话重新提炼时才替换，或你在星图里删掉
        listed = {src["source_id"] for src in sources}
        for sid, prev in old_src.items():
            if sid.startswith("conv:") and sid not in listed and sid not in new_src:
                kept = [eid for eid in prev.get("entries", []) if eid in old_vec]
                for eid in kept:
                    new_items.append(old_vec[eid])
                new_src[sid] = prev
        _build["phase"] = "编码"
        if to_encode:
            _blog("info", "编码 %d 条新条目" % len(to_encode))
            vecs = encode([_card_text(new_items[i][0]["data"]) for i in to_encode])
            for j, i in enumerate(to_encode):
                new_items[i] = (new_items[i][0], vecs[j])
            # 对话里 agent 常把注入给它的知识原样复述一遍，不同对话也常得出同一个结论：和已有卡片
            # （含别的对话卡片、你的卡片）或本轮先出的卡片几乎一样的新对话卡片不要，免得知识库自我复制
            fresh = set(to_encode)
            base = [v for k, (it, v) in enumerate(new_items) if v is not None and k not in fresh]
            base += [old_vec[c["id"]][1] for c in _jload(USER_FILE, []) if c["id"] in old_vec]
            drop = set()
            for i in to_encode:
                it, v = new_items[i]
                if it["data"].get("layer") == "conv" and base and float((np.vstack(base) @ v).max()) >= .85:
                    drop.add(i)
                else:
                    base.append(v)
            if drop:
                run["dedup"] = len(drop)
                gone = {new_items[i][0]["data"]["id"] for i in drop}
                for sid, rec in new_src.items():
                    if sid.startswith("conv:"):
                        rec["entries"] = [e for e in rec["entries"] if e not in gone]
                new_items = [x for k, x in enumerate(new_items) if k not in drop]
        # 用户删掉或改写过的自动卡片不再出现；用户自己的卡片原样保留（内容没变就复用向量）
        suppressed = set(_jload(SUPPRESS_FILE, []))
        new_items = [x for x in new_items if x[0]["data"]["id"] not in suppressed]
        for c in _jload(USER_FILE, []):
            d = _user_data(c)
            prev = old_vec.get(d["id"])
            vec = prev[1] if prev and prev[0]["data"].get("chash") == d["chash"] else encode([_card_text(d)])[0]
            new_items.append(({"type": d["kind"], "data": d}, vec))
        index = [it for it, _ in new_items]
        emb = np.vstack([v for _, v in new_items]).astype("float32") if new_items else np.zeros((0, 384), "float32")
        if _store_unchanged(index, emb):
            run["store_unchanged"] = True            # 内容没变：不重写索引与向量文件
        else:
            _save_store(index, emb)
        run.update(sources=len(sources), changed=changed, removed=len(set(old_src) - set(new_src)),
                   entries=len(index), ms=int((time.time() - t0) * 1000))
        _blog("ok", "完成 · 改动 %d/%d · 条目 %d · LLM %d 次（失败 %d）· 用时 %.1fs" % (
            changed, len(sources), len(index), run.get("llm_calls", 0), run.get("llm_failures", 0), run["ms"] / 1000))
        if run.get("dedup"):
            _blog("warn", "去重：%d 条和已有卡片几乎一样，已丢弃" % run["dedup"])
        if run.get("errors"):
            _blog("err", "有 %d 条错误（详见「上次运行」）" % len(run["errors"]))
        state = {"sources": new_src, "built_at": _now(), "runs": ([run] + state.get("runs", []))[:20]}
        _write_state(state)
        with _lock:
            _store.update(emb=emb, index=index, built_at=state["built_at"])
        _raw_touch()
        run["layers"] = "后台更新中"
        return run
    except mc.ApiError:
        raise
    except Exception as e:
        run["errors"].append("%s: %s" % (type(e).__name__, e))
        raise mc.ApiError(500, "提炼失败：%s" % e)
    finally:
        with _lock:
            _build.update(running=False, phase="", last=run)


def build_async(mode, full, conv_now=False):
    """conv_now：「现在就提炼对话」——不等 30 分钟安静期，刚聊完的对话也算。"""
    with _lock:
        if _build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后")

    def run():
        try:
            build(mode, full, conv_settle=0 if conv_now else None)
            if conv_now:
                _conv_state.update(last_run_at=_now(), last_error=None)
        except Exception as e:
            if conv_now:
                _conv_state.update(last_run_at=_now(), last_error=str(e))
    threading.Thread(target=run, name="librarian", daemon=True).start()
    time.sleep(.05)
    return {"started": True, "mode": mode, "full": full, "conv_now": conv_now}


# ---------------------------------------------------------------------------
# 检索
# ---------------------------------------------------------------------------

def _qtokens(q):
    """查询切词：英文按词，中文按相邻二字（「租约过期了」→ 租约/约过/过期/期了），
    短中文查询靠它补足小模型的语义召回。"""
    toks = re.findall(r"[a-z0-9_.\-]{2,}", q.lower())
    for run in re.findall(r"[一-鿿]+", q):
        toks += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
    return [t for t in toks if t not in _STOP]


def _keyword_score(q, d):
    text = (d["title"] + " " + d["content"] + " " + " ".join(d.get("keywords") or [])).lower()
    toks = _qtokens(q)
    if not toks:
        return 0.0
    return sum(1 for t in toks if t in text) / len(toks)


def search(q, k=8, kinds=None, layers=None, wait=20, filt=None, owner_meta=None):
    """混合检索（retrieval.py）：关键词精确搜 BM25 + 按意思搜（向量），用 RRF 合并排名；同一来源最多 2 条。
    结果按合并排名给出，每条带：score（意思为主的相关度 0.85×余弦+0.15×关键词，供门槛用）、cosine、bm25、
    rrf、exact（问题里的文件名/报错码/函数名在卡片里一字不差出现）、match（意思/关键词/两者）。
    向量模型不可用（还在加载、等不及）时只用 BM25。filt(data) 返回 False 的卡片不参与（归属、团队过滤）。"""
    import retrieval
    q = (q or "").strip()
    if not q:
        raise mc.ApiError(400, "缺少查询 q")
    if len(q) > 500:
        raise mc.ApiError(400, "查询过长")
    t0 = time.time()
    with _lock:
        index, emb = _store["index"], _store["emb"]
    if not index:
        return {"q": q, "mode": "empty", "ms": 0, "results": [],
                "message": "向量库还是空的：到「记忆管理员」页运行一次提炼"}
    sem = _wait_model(wait) and emb is not None
    qv = encode([q])[0] if sem else None
    meta = owner_meta if owner_meta is not None else _jload(CARD_META_FILE, {})

    def ok(i):
        it = index[i]
        if kinds and it["type"] not in kinds:
            return False
        if layers and it["data"].get("layer") not in layers:
            return False
        return filt is None or filt(it["data"], owner_of(it["data"], meta))

    ranked = retrieval.hybrid("cards", index, emb, q, qv, ok, lambda it: _card_text(it["data"]) + " " + it["data"]["title"])
    per_src, out = {}, []
    qtoks = list(dict.fromkeys(retrieval.tokens(q)))
    for i, c, bm, rrf, hit in ranked:
        it = index[i]
        d = it["data"]
        # 005：同来源最多 2 条只用于「一份文档切出的多张卡」；agent:/user: 来源是逐张独立存的记忆
        # （同一身份卡用 save_memory 存的全部共用 agent:<身份卡>），不能被这个上限卡成只出 2 张
        if not str(d["source_id"]).startswith(("agent:", "user:")) and per_src.get(d["source_id"], 0) >= 2:
            continue
        per_src[d["source_id"]] = per_src.get(d["source_id"], 0) + 1
        kw = _keyword_score(q, d)
        score = .85 * c + .15 * kw if sem else kw
        low = (d["title"] + " " + d["content"] + " " + " ".join(d.get("keywords") or [])).lower()
        cov = (sum(1 for t in qtoks if t in low) / len(qtoks)) if qtoks else 1.0    # 关键词覆盖率（005 Q7，agent_knowledge._l1 用）
        match = "意思+关键词" if (c >= .3 and bm > 0) else ("关键词" if bm > 0 and c < .3 else "意思")
        out.append({"score": round(score, 4), "cosine": round(c, 4), "keyword": round(kw, 3), "cov": round(cov, 6),
                    "bm25": round(bm, 3), "rrf": round(rrf, 5), "exact": hit, "match": "精确命中" if hit else match,
                    "kind": it["type"], "kind_name": KINDS.get(it["type"], it["type"]),
                    "id": d["id"], "title": d["title"], "content": d["content"],
                    "keywords": d.get("keywords") or [], "source_id": d["source_id"],
                    "source_title": d.get("source_title"), "layer": d.get("layer"),
                    "distilled_by": d.get("distilled_by"), "team_id": resolve_team(d.get("team_id")),
                    "card_id": owner_of(d, meta), "modified": d.get("modified"),
                    "reference": bool(meta.get(d["id"], {}).get("reference"))})
        if len(out) >= k:
            break
    return {"q": q, "mode": "hybrid" if sem else "keyword_fallback", "ms": round((time.time() - t0) * 1000, 1),
            "results": out, "total_entries": len(index)}


_ASK_SYSTEM = (
    "你是团队记忆系统的检索助手。只根据给出的记忆片段回答问题，用中文，简洁。\n"
    "在引用到的句子后标注来源编号，如 [1]、[2]。片段里没有答案就直说「记忆里没有找到」，不要编造。"
)


def ask(q, k=6):
    """RAG 问答：先语义检索，再用 LLM 依据片段作答；没有可用通道时只返回检索片段。"""
    t0 = time.time()
    r = search(q, k=k)
    ctx = r["results"]
    out = {"q": q, "sources": ctx, "retrieval_mode": r["mode"], "answer": None, "used_llm": None}
    if not ctx:
        out["answer"] = "记忆里没有找到相关内容。"
        out["ms"] = int((time.time() - t0) * 1000)
        return out
    routes = _pick_routes(get_config())
    if not routes:
        out["message"] = "没有可用的 LLM 通道，只返回检索到的记忆片段"
        out["ms"] = int((time.time() - t0) * 1000)
        return out
    blocks = "\n\n".join("[%d] (%s · %s「%s」) %s：%s" % (i + 1, x["kind_name"], (x["layer"] or "").upper(),
                                                       x["source_title"], x["title"], x["content"])
                         for i, x in enumerate(ctx))
    err = None
    for channel in routes:                 # 和提炼一样按路由顺序往下试：第一条 400 就换下一条
        try:
            out["answer"] = chat(channel, [{"role": "system", "content": _ASK_SYSTEM},
                                           {"role": "user", "content": "记忆片段：\n%s\n\n问题：%s" % (blocks, q)}],
                                 max_tokens=800, timeout=60).strip()
            out["used_llm"] = {"name": channel["name"], "model": channel["model"]}
            break
        except Exception as e:
            err = e
    if out["answer"] is None:
        out["message"] = "LLM 作答失败（%s），只返回检索片段" % mc._clip(str(err), 120)
    out["ms"] = int((time.time() - t0) * 1000)
    return out


def memory_search_items(q, limit=10):
    """给 /api/mcp/memory/search 用：同时给出网关的 results 形状和 embedding_client 期望的 candidates。"""
    r = search(q, k=limit, wait=5)
    items = [{"content": "%s：%s" % (x["title"], x["content"]), "score": x["score"],
              "metadata": {"source_id": x["source_id"], "title": x["source_title"], "kind": x["kind"],
                           "layer": x["layer"], "entry_id": x["id"]}} for x in r["results"]]
    return items, r["mode"]


def entries(params):
    with _lock:
        index = list(_store["index"])
    src = params.get("source")
    kind = params.get("kind")
    q = (params.get("q") or "").strip().lower()
    items = []
    for it in index:
        d = it["data"]
        if src and d["source_id"] != src:
            continue
        if kind and it["type"] != kind:
            continue
        if q and q not in (d["title"] + d["content"] + " ".join(d.get("keywords") or [])).lower():
            continue
        items.append(dict(d, kind=it["type"], kind_name=KINDS.get(it["type"], it["type"])))
    try:
        offset = max(0, int(params.get("offset") or 0))
        limit = max(1, min(int(params.get("limit") or 50), 200))
    except ValueError:
        raise mc.ApiError(400, "offset/limit 必须是整数")
    return {"total": len(items), "offset": offset, "limit": limit, "items": items[offset:offset + limit]}


# status() 提速：管理员页会反复拉 status。线上实测：网关库 925MB + WAL 434MB，每打开一次查两句就要 p50 78ms /
# p99 300ms、偶尔卡几秒，旧版每次 status 开两次库 + DPAPI 解密 + 拿 _lock（写卡片落盘时要等）。现在分块缓存：
#   条目统计      ← 条目列表换了（同一个列表对象就不算）才重算
#   提炼记录部分  ← librarian.json 的修改时间 / 大小变了才重读
#   路由解析      ← 路由相关配置（routes / channel_id / model）变了才同步重算；只改提炼方式 / 并发数不会碰网关库
#   身份卡名      ← 首次同步取
# 路由解析和身份卡名超过 STATUS_TTL 秒后由后台线程刷新（通道在别处改了，最多这么久后显示出来），请求本身不等网关库。
# 进度、模型状态、待提炼数这些会变的部分每次现取，响应结构不变。
STATUS_TTL = 20
_status_cache = {"agg": None, "state": None, "routes": None, "names": None}
_status_bg = {"busy": False}
_status_perf = {}            # 最近一次 status() 的分段耗时（毫秒）和重算了哪些块，只给排查用，不进响应


def _status_invalidate():
    """全部重算（测试 / 排查用）；平时不需要调用：各块按自己的指纹自动失效。"""
    _status_cache.update(agg=None, state=None, routes=None, names=None)


def _file_stamp(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _routes_key(cfg):
    return json.dumps([cfg.get("routes"), cfg.get("channel_id"), cfg.get("model")], sort_keys=True,
                      ensure_ascii=False)


def _route_view(c):
    """解析后的可用路由给页面看的样子：不含密钥和完整地址。"""
    return {"id": c["id"], "name": c["name"], "model": c["model"], "enabled": True,
            "reasoning": c.get("reasoning", ""), "vision": bool(c.get("vision")),
            "max_parallel": c.get("max_parallel", 0), "timeout": c.get("timeout", ROUTE_DEFAULTS["timeout"])}


def _resolve_routes(cfg):
    try:
        routes = [_route_view(c) for c in _pick_routes(cfg)]
    except Exception:
        routes = []
    return {"key": _routes_key(cfg), "at": time.time(), "routes": routes, "channel": routes[0] if routes else None}


def _status_bg_refresh():
    try:
        _status_cache["names"] = {"at": time.time(), "val": identity_card_names()}
        _status_cache["routes"] = _resolve_routes(get_config())      # 配置在这期间又变了：下次 status 按指纹重算
    finally:
        _status_bg["busy"] = False


def _status_kick():
    if _status_bg["busy"]:
        return
    _status_bg["busy"] = True
    threading.Thread(target=_status_bg_refresh, name="status-refresh", daemon=True).start()


def _index_agg(index):
    by_kind, by_layer, srcs = {}, {}, set()
    conv = []
    for it in index:
        d = it["data"]
        by_kind[it["type"]] = by_kind.get(it["type"], 0) + 1
        by_layer[d.get("layer")] = by_layer.get(d.get("layer"), 0) + 1
        srcs.add(d["source_id"])
        if d.get("layer") == "conv":
            conv.append(it)
    conv.sort(key=lambda it: it["data"].get("modified") or "", reverse=True)
    top = [{"id": it["data"]["id"], "title": it["data"]["title"], "kind": it["type"],
            "modified": it["data"].get("modified"), "card_id": it["data"].get("card_id")} for it in conv[:12]]
    return {"by_kind": by_kind, "by_layer": by_layer, "sources": len(srcs), "conv_cards": len(conv), "conv_top": top}


def _state_part():
    state = _read_state()
    failing = [{"source_id": sid, "title": rec.get("title"), "fails": rec.get("fails")}
               for sid, rec in state.get("sources", {}).items()
               if sid.startswith("conv:") and rec.get("fails", 0) >= CONV_FAIL_LIMIT]
    return {"built_at": state.get("built_at"), "last_run": (state.get("runs") or [None])[0], "failing": failing}


def status():
    perf, t0 = {}, time.perf_counter()
    # 不拿 _lock：条目列表只会被整体换掉、不会原地改，读引用就够；拿锁的话，写卡片时的落盘会把 status 卡住
    index = _store["index"]
    st = dict(_model_state)
    b = dict(_build)
    cfg = get_config()
    c, now = _status_cache, time.time()
    t = time.perf_counter()
    if c["agg"] is None or c["agg"][0] is not index:
        c["agg"] = (index, _index_agg(index))          # 存列表本身做比较（不用 id，免得地址被复用）
        perf["agg_ms"] = (time.perf_counter() - t) * 1000
    agg = c["agg"][1]
    t, stamp = time.perf_counter(), _file_stamp(STATE_FILE)
    if c["state"] is None or c["state"][0] != stamp:
        c["state"] = (stamp, _state_part())
        perf["state_ms"] = (time.perf_counter() - t) * 1000
    sp = c["state"][1]
    t, r = time.perf_counter(), c["routes"]
    if r is None or r["key"] != _routes_key(cfg):
        r = c["routes"] = _resolve_routes(cfg)
        perf["routes_ms"] = (time.perf_counter() - t) * 1000
    t, names = time.perf_counter(), c["names"]
    if names is None:
        names = c["names"] = {"at": now, "val": identity_card_names()}
        perf["names_ms"] = (time.perf_counter() - t) * 1000
    if now - r["at"] > STATUS_TTL or now - names["at"] > STATUS_TTL:
        _status_kick()
        perf["bg_refresh"] = True
    es = _file_stamp(EMB_FILE)
    t = time.perf_counter()
    pending = _pending_sources()          # 后台缓存的值，不在这里扫原文
    perf["pending_ms"] = (time.perf_counter() - t) * 1000
    recent = [dict(x, card_name=names["val"].get(x["card_id"])) for x in agg["conv_top"]]
    out = {"model": {"name": MODEL_NAME, "dims": 384, "state": st["state"], "error": st["error"],
                     "load_ms": st["load_ms"], "encoder": st["encoder"]},
           "store": {"entries": len(index), "sources": agg["sources"], "by_kind": agg["by_kind"],
                     "by_layer": agg["by_layer"], "built_at": sp["built_at"],
                     "size_kb": round((es[1] if es else 0) / 1024, 1), "dir": VEC_DIR},
           "librarian": {"running": b["running"], "done": b["done"], "total": b["total"], "phase": b["phase"],
                         "pending_sources": pending, "scan": dict(_conv_scan),
                         "started_at": b.get("started_at"), "log": list(_build_log),
                         "last_run": sp["last_run"]},
           "conv": _conv_status(index, None, {"cards": agg["conv_cards"], "recent": recent,
                                              "failing": sp["failing"]}),
           "raw": {"chunks": len(_raw["index"]), "built_at": _raw["built_at"]},
           "config": cfg, "channel": r["channel"], "routes": r["routes"], "kinds": KINDS}
    perf["total_ms"] = (time.perf_counter() - t0) * 1000
    perf["cached"] = not any(k in perf for k in ("agg_ms", "state_ms", "routes_ms", "names_ms"))
    _status_perf.clear()
    _status_perf.update({k: (round(v, 2) if isinstance(v, float) else v) for k, v in perf.items()})
    return out


def _conv_heavy(index, state):
    conv = [it for it in index if it["data"].get("layer") == "conv"]
    conv.sort(key=lambda it: it["data"].get("modified") or "", reverse=True)
    names = identity_card_names()
    recent = [{"id": it["data"]["id"], "title": it["data"]["title"], "kind": it["type"],
               "modified": it["data"].get("modified"), "card_id": it["data"].get("card_id"),
               "card_name": names.get(it["data"].get("card_id"))} for it in conv[:12]]
    failing = [{"source_id": sid, "title": rec.get("title"), "fails": rec.get("fails")}
               for sid, rec in state.get("sources", {}).items()
               if sid.startswith("conv:") and rec.get("fails", 0) >= CONV_FAIL_LIMIT]
    return {"cards": len(conv), "recent": recent, "failing": failing}


def _conv_status(index, state, heavy=None):
    """管理员页「从对话提炼」区：最近从对话提炼出的卡片、自动循环的上次结果与错误、被搁置的对话。
    heavy：status() 缓存好的卡片统计；没给就现算。"""
    h = heavy if heavy is not None else _conv_heavy(index, state)
    conv, recent, failing = h["cards"], h["recent"], h["failing"]
    nxt = _conv_state.get("next_at")
    return {"cards": conv, "recent": recent, "failing": failing, "last_run_at": _conv_state["last_run_at"],
            "last_error": _conv_state["last_error"],
            "paused_min": max(0, int((_conv_state["paused_until"] - time.time()) / 60)),
            "next_in_min": max(0, int((nxt - time.time()) / 60)) if nxt else None}


def identity_card_names():
    try:
        con = mc._gw()
        try:
            return {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM identity_cards")}
        finally:
            con.close()
    except Exception:
        return {}


def active_identity_cards():
    """归属下拉框用：活跃团队里启用中的身份卡。"""
    try:
        con = mc._gw()
        try:
            return [dict(r) for r in con.execute(
                "SELECT c.id, c.name, c.team_id, t.name team_name FROM identity_cards c JOIN teams t ON t.id = c.team_id "
                "WHERE c.status='active' AND t.status='active' ORDER BY t.name, c.name")]
        finally:
            con.close()
    except Exception:
        return []


def _active_teams():
    """记忆宇宙按团队分星系：活跃团队（没有身份卡的也算一个星系）。"""
    try:
        con = mc._gw()
        try:
            return [dict(r) for r in con.execute(
                "SELECT id, name, slug FROM teams WHERE status='active' ORDER BY created_at")]
        finally:
            con.close()
    except Exception:
        return []


CARD_ALIAS_FILE = os.path.join(VEC_DIR, "card_alias.json")
_alias_cache = {"mtime": None, "map": {}, "checked": 0.0}
_ALIAS_STAT_EVERY = 1.0      # 005：别名文件 mtime 最多每秒查一次——检索时每张卡都要解析归属，逐张 stat 曾吃掉 1.4 秒


def card_alias():
    """身份卡去向：合并后 {旧卡: {"to": 新卡}}；删除后 {旧卡: {"to": None, "deleted": 是否连记忆一起删}}。"""
    now = time.monotonic()
    if now - _alias_cache["checked"] < _ALIAS_STAT_EVERY:
        return _alias_cache["map"]
    try:
        mt = os.path.getmtime(CARD_ALIAS_FILE)
    except OSError:
        _alias_cache.update(checked=now, mtime=None, map={})
        return {}
    _alias_cache["checked"] = now
    if _alias_cache["mtime"] != mt:
        _alias_cache.update(mtime=mt, map=_jload(CARD_ALIAS_FILE, {}))
    return _alias_cache["map"]


def set_card_alias(old, to=None, deleted=False):
    with _lock:
        a = dict(_jload(CARD_ALIAS_FILE, {}))
        if old is None:
            return
        if to is False:
            a.pop(old, None)                      # 撤销
        else:
            a[old] = {"to": to, "deleted": bool(deleted), "at": _now()}
        _jsave(CARD_ALIAS_FILE, a)
        _alias_cache["checked"] = 0.0             # 本进程刚写过：下次读立刻重新看文件
        _alias_cache["mtime"] = None


def resolve_card(cid):
    """顺着合并 / 删除记录找到身份卡现在的归属。返回 (身份卡或 None, 是否已连记忆一起删除)。"""
    a = card_alias()
    for _ in range(8):
        if not cid or cid not in a:
            return cid, False
        x = a[cid]
        if x.get("deleted"):
            return None, True
        cid = x.get("to")
    return cid, False


def owner_of(d, meta=None):
    """卡片归哪张身份卡：你在星图里改过归属的以你为准，否则是提炼时记下的身份卡；None = 公共知识。
    身份卡被合并的跟到合并后的卡上；被删除（记忆转公共）的算公共。"""
    m = (meta if meta is not None else _jload(CARD_META_FILE, {})).get(d["id"], {})
    raw = m["owner"] or None if "owner" in m else d.get("card_id")
    return resolve_card(raw)[0] if raw else None


TEAM_ALIAS_FILE = os.path.join(VEC_DIR, "team_alias.json")
_team_alias_cache = {"mtime": None, "map": {}, "checked": 0.0}


def team_alias():
    """团队去向：合并后 {旧团队: {"to": 新团队}}；删除团队但记忆转公共时 {旧团队: {"to": ""}}（= 全局公共）。"""
    now = time.monotonic()
    if now - _team_alias_cache["checked"] < _ALIAS_STAT_EVERY:
        return _team_alias_cache["map"]
    try:
        mt = os.path.getmtime(TEAM_ALIAS_FILE)
    except OSError:
        _team_alias_cache.update(checked=now, mtime=None, map={})
        return {}
    _team_alias_cache["checked"] = now
    if _team_alias_cache["mtime"] != mt:
        _team_alias_cache.update(mtime=mt, map=_jload(TEAM_ALIAS_FILE, {}))
    return _team_alias_cache["map"]


def set_team_alias(old, to):
    """to=False 撤销；to="" 记忆转全局公共；否则指向新团队。"""
    if not old:
        return
    with _lock:
        a = dict(_jload(TEAM_ALIAS_FILE, {}))
        if to is False:
            a.pop(old, None)
        else:
            a[old] = {"to": to or "", "at": _now()}
        _jsave(TEAM_ALIAS_FILE, a)
        _team_alias_cache["checked"] = 0.0
        _team_alias_cache["mtime"] = None


def resolve_team(tid):
    """卡片 / 原话上记的团队，顺着合并 / 删除记录找到现在算哪个团队；None = 全局公共。"""
    a = team_alias()
    for _ in range(8):
        if not tid or tid not in a:
            return tid or None
        tid = a[tid].get("to") or None
    return tid or None


# ---------------------------------------------------------------------------
# 记忆卡片：星图里的每颗星。自动卡片由管理员从 L1~L4 提炼；用户可新建、改写、删除。
# 改写自动卡片时把它「转为用户卡片」（记下出处与原始版本），原自动卡片进屏蔽名单，
# 这样以后重新提炼也不会覆盖用户的修改；随时可以「恢复自动提炼版本」。
# L1~L4 原文始终只读（L4 准则：记忆写入不直接改 Markdown）。
# ---------------------------------------------------------------------------
USER_FILE = os.path.join(VEC_DIR, "user_cards.json")
SUPPRESS_FILE = os.path.join(VEC_DIR, "suppressed.json")
CARD_META_FILE = os.path.join(VEC_DIR, "card_meta.json")
CARD_LINKS_FILE = os.path.join(VEC_DIR, "card_links.json")
CARD_TRASH_FILE = os.path.join(VEC_DIR, "card_trash.json")
MAX_CARD_TITLE, MAX_CARD_CONTENT = 60, 2000


def _jload(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _jsave(path, obj):
    os.makedirs(VEC_DIR, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def _card_text(d):
    return "%s。%s %s" % (d["title"], d["content"], " ".join(d.get("keywords") or []))


def _user_data(c):
    d = {"id": c["id"], "kind": c["kind"], "title": c["title"], "content": c["content"],
         "keywords": c.get("keywords") or [], "layer": "user", "distilled_by": "user",
         "source_id": c.get("source_id") or ("user:" + c["id"]),
         "source_title": c.get("source_title") or "你创建的记忆",
         "origin_layer": c.get("origin_layer"), "origin_entry": c.get("origin_entry"),
         "modified": c.get("updated_at"), "created_at": c.get("created_at"), "edited": True,
         "team_id": c.get("team_id"), "card_id": c.get("card_id")}
    d["chash"] = _sha(_card_text(d) + d["kind"])
    return d


def _clean_card(body, partial):
    out = {}
    if "kind" in body or not partial:
        k = body.get("kind") or "fact"
        if k not in KINDS:
            raise mc.ApiError(400, "类型只能是 " + " / ".join(KINDS))
        out["kind"] = k
    if "title" in body or not partial:
        t = str(body.get("title") or "").strip()
        if not t:
            raise mc.ApiError(400, "标题不能为空")
        if len(t) > MAX_CARD_TITLE:
            raise mc.ApiError(400, "标题最多 %d 字" % MAX_CARD_TITLE)
        out["title"] = t
    if "content" in body or not partial:
        c = str(body.get("content") or "").strip()
        if not c:
            raise mc.ApiError(400, "内容不能为空")
        if len(c) > MAX_CARD_CONTENT:
            raise mc.ApiError(400, "内容最多 %d 字" % MAX_CARD_CONTENT)
        out["content"] = c
    if "keywords" in body:
        kw = body.get("keywords") or []
        if not isinstance(kw, list):
            raise mc.ApiError(400, "keywords 必须是字符串数组")
        kw = [str(x).strip().lstrip("#")[:24] for x in kw if str(x).strip()]
        out["keywords"] = list(dict.fromkeys(kw))[:12]
    return out


def _find(card_id):
    for i, it in enumerate(_store["index"]):
        if it["data"]["id"] == card_id:
            return i, it
    return None, None


def card_by_id(card_id):
    with _lock:
        _, it = _find(card_id)
        return dict(it["data"], kind=it["type"]) if it else None


def _store_replace(remove_ids, add_items):
    """在内存与磁盘上同时替换：移除 remove_ids，追加 add_items[(item, 向量)]。"""
    import numpy as np
    index, emb = _store["index"], _store["emb"]
    keep = [i for i, it in enumerate(index) if it["data"]["id"] not in remove_ids]
    new_index = [index[i] for i in keep] + [it for it, _ in add_items]
    parts = []
    if keep and emb is not None:
        parts.append(emb[keep])
    if add_items:
        parts.append(np.vstack([v for _, v in add_items]))
    new_emb = np.vstack(parts).astype("float32") if parts else np.zeros((0, 384), "float32")
    _save_store(new_index, new_emb)
    _store.update(index=new_index, emb=new_emb)


def _card_guard():
    if _build["running"]:
        raise mc.ApiError(409, "记忆管理员正在提炼，请稍后再改")
    if not _wait_model(20):
        raise mc.ApiError(503, "向量模型还没就绪，稍后再试")


def _clean_owner(v):
    v = str(v or "").strip()
    if v and v not in identity_card_names():
        raise mc.ApiError(400, "身份卡不存在：%s" % v)
    return v


def create_card(body, extra=None):
    """extra：内部调用补充的字段（agent 存经验时记下团队、来源）。"""
    f = _clean_card(body, partial=False)
    if body.get("owner"):
        f["card_id"] = _clean_owner(body["owner"])
    if body.get("team") and not f.get("card_id"):       # 团队公共知识：归团队、不归任何身份卡
        f["team_id"] = str(body["team"]).strip()[:80]
    for k in ("team_id", "card_id", "source_id", "source_title"):
        if extra and extra.get(k):
            f[k] = extra[k]
    with _lock:
        _card_guard()
        ts = _now()
        c = dict(f, id="u_" + _sha(ts + f["title"] + str(time.time()))[:12], created_at=ts, updated_at=ts)
        c.setdefault("keywords", _keywords(f["title"] + " " + f["content"]))
        cards = _jload(USER_FILE, [])
        cards.append(c)
        _jsave(USER_FILE, cards)
        d = _user_data(c)
        _store_replace(set(), [({"type": d["kind"], "data": d}, encode([_card_text(d)])[0])])
    return {"id": c["id"]}


def update_card(card_id, body):
    meta_keys = {k: body[k] for k in ("importance", "pinned", "owner", "reference") if k in body}
    if "reference" in meta_keys:
        meta_keys["reference"] = bool(meta_keys["reference"])   # 005：参考原文——保留可搜，但默认不进自动注入
    if "owner" in meta_keys:
        meta_keys["owner"] = _clean_owner(meta_keys["owner"])
    if "importance" in meta_keys:
        try:
            meta_keys["importance"] = max(0, min(int(meta_keys["importance"]), 5))
        except (TypeError, ValueError):
            raise mc.ApiError(400, "importance 必须是 0~5")
    if "pinned" in meta_keys:
        meta_keys["pinned"] = bool(meta_keys["pinned"])
    f = _clean_card(body, partial=True)
    if not f and not meta_keys:
        raise mc.ApiError(400, "没有可更新的字段")
    with _lock:
        i, it = _find(card_id)
        if it is None:
            raise mc.ApiError(404, "记忆卡片不存在")
        new_id, detached = card_id, False
        if f:
            _card_guard()
            ts = _now()
            if card_id.startswith("u_"):
                cards = _jload(USER_FILE, [])
                card = next((c for c in cards if c["id"] == card_id), None)
                if card is None:
                    raise mc.ApiError(404, "记忆卡片不存在")
                card.update(f, updated_at=ts)
                _jsave(USER_FILE, cards)
            else:
                # 第一次改自动卡片：转为用户卡片，原卡片屏蔽（恢复时用 origin_data 还原）
                d0 = it["data"]
                card = {"id": "u_" + _sha(ts + card_id)[:12], "kind": it["type"], "title": d0["title"],
                        "content": d0["content"], "keywords": d0.get("keywords") or [],
                        "source_id": d0["source_id"], "source_title": d0.get("source_title"),
                        "team_id": d0.get("team_id"), "card_id": d0.get("card_id"),
                        "origin_layer": d0.get("layer"), "origin_entry": card_id,
                        "origin_data": {"type": it["type"], "data": d0}, "created_at": ts, "updated_at": ts}
                card.update(f)
                cards = _jload(USER_FILE, [])
                cards.append(card)
                _jsave(USER_FILE, cards)
                sup = set(_jload(SUPPRESS_FILE, []))
                sup.add(card_id)
                _jsave(SUPPRESS_FILE, sorted(sup))
                new_id, detached = card["id"], True
                _rename_refs(card_id, new_id)
            d = _user_data(card)
            _store_replace({card_id}, [({"type": d["kind"], "data": d}, encode([_card_text(d)])[0])])
        if meta_keys:
            meta = _jload(CARD_META_FILE, {})
            meta.setdefault(new_id, {}).update(meta_keys)
            _jsave(CARD_META_FILE, meta)
    return {"id": new_id, "detached": detached}


def _rename_refs(old, new):
    meta = _jload(CARD_META_FILE, {})
    if old in meta:
        meta[new] = meta.pop(old)
        _jsave(CARD_META_FILE, meta)
    links = _jload(CARD_LINKS_FILE, [])
    changed = False
    for l in links:
        for k in ("a", "b"):
            if l[k] == old:
                l[k], changed = new, True
    if changed:
        _jsave(CARD_LINKS_FILE, links)


def delete_card(card_id):
    with _lock:
        if _build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后再改")
        i, it = _find(card_id)
        if it is None:
            raise mc.ApiError(404, "记忆卡片不存在")
        trash = _jload(CARD_TRASH_FILE, [])
        tid = "t_" + _sha(card_id + _now() + str(time.time()))[:10]
        if card_id.startswith("u_"):
            cards = _jload(USER_FILE, [])
            card = next((c for c in cards if c["id"] == card_id), None)
            _jsave(USER_FILE, [c for c in cards if c["id"] != card_id])
            trash.append({"trash_id": tid, "type": "user", "card": card, "deleted_at": _now()})
        else:
            sup = set(_jload(SUPPRESS_FILE, []))
            sup.add(card_id)
            _jsave(SUPPRESS_FILE, sorted(sup))
            trash.append({"trash_id": tid, "type": "auto", "item": it, "deleted_at": _now()})
        _jsave(CARD_TRASH_FILE, trash[-200:])
        _store_replace({card_id}, [])
    return {"deleted": card_id, "trash_id": tid}


def restore_card(trash_id):
    with _lock:
        _card_guard()
        trash = _jload(CARD_TRASH_FILE, [])
        t = next((x for x in trash if x["trash_id"] == trash_id), None)
        if not t:
            raise mc.ApiError(404, "回收记录不存在")
        if t["type"] == "user":
            cards = _jload(USER_FILE, [])
            cards.append(t["card"])
            _jsave(USER_FILE, cards)
            d = _user_data(t["card"])
            item = {"type": d["kind"], "data": d}
        else:
            sup = set(_jload(SUPPRESS_FILE, []))
            sup.discard(t["item"]["data"]["id"])
            _jsave(SUPPRESS_FILE, sorted(sup))
            item = t["item"]
        _store_replace({item["data"]["id"]}, [(item, encode([_card_text(item["data"])])[0])])
        _jsave(CARD_TRASH_FILE, [x for x in trash if x["trash_id"] != trash_id])
    return {"id": item["data"]["id"]}


def revert_card(card_id):
    """把改写过的卡片恢复成自动提炼的原始版本。"""
    with _lock:
        _card_guard()
        cards = _jload(USER_FILE, [])
        card = next((c for c in cards if c["id"] == card_id), None)
        if not card or not card.get("origin_data"):
            raise mc.ApiError(400, "这张卡片不是由自动提炼改写来的，无法恢复原版")
        _jsave(USER_FILE, [c for c in cards if c["id"] != card_id])
        orig = card["origin_data"]
        oid = orig["data"]["id"]
        sup = set(_jload(SUPPRESS_FILE, []))
        sup.discard(oid)
        _jsave(SUPPRESS_FILE, sorted(sup))
        _rename_refs(card_id, oid)
        _store_replace({card_id, oid}, [(orig, encode([_card_text(orig["data"])])[0])])
    return {"id": oid}


def trash_list():
    out = []
    for t in reversed(_jload(CARD_TRASH_FILE, [])):
        d = t["card"] if t["type"] == "user" else t["item"]["data"]
        kind = d.get("kind") or (t.get("item") or {}).get("type")
        out.append({"trash_id": t["trash_id"], "type": t["type"], "title": d.get("title"),
                    "kind": kind, "deleted_at": t["deleted_at"]})
    return {"items": out}


# ---------------------------------------------------------------------------
# 卡片详情：来源链（这张卡是怎么来的、归谁、第一次见到是什么时候、被谁用过）
#
# first_seen 写进 card_meta.json 而不是 index.json：index.json 是提炼产物，重建就重写，
# 加进去的字段会丢；card_meta.json 本来就是放人工覆盖/旁注的地方。只在第一次查到这张卡
# 没有记录时写入，之后永不覆盖；老卡片没有记录就是 null（前端自己决定怎么显示）。
# ---------------------------------------------------------------------------

SOURCE_KINDS = ("layer", "conv", "user", "agent", "merge")


def _source_chain(d, card_names):
    """五种来源，判一种出来并给一句人话。顺序要紧：agent / merge 存的卡片
    走的也是 create_card（id 以 u_ 开头、layer=user），所以先看 source_id。"""
    sid = d.get("source_id") or ""
    layer = d.get("layer") or ""
    by = d.get("distilled_by") or ""
    if sid.startswith("agent:"):
        who = sid[6:]
        name = card_names.get(who)
        return "agent", ("身份卡「%s」的 agent 存的" % name) if name else "agent 存的"
    if sid.startswith("merge:"):
        name = card_names.get(sid[6:])
        return "merge", ("合并到身份卡「%s」时生成" % name) if name else "合并身份卡时生成"
    if layer == "conv":
        return "conv", "从对话提炼"
    if layer in mc.LAYERS:
        human = {"l1": "任务纪要", "l2": "知识经验", "l3": "团队身份",
                 "l4": "长期准则"}.get(layer, layer.upper())
        return "layer", "从 %s（%s）提炼" % (layer.upper(), human)
    if layer == "user" or by == "user" or str(d.get("id") or "").startswith("u_"):
        return "user", "你手动创建"
    return "layer", "从长期纪要提炼"


def _touch_first_seen(card_id):
    """第一次查到这张卡时记下时间，之后永不覆盖。返回已记下的时间（老卡片没有就是 None）。"""
    with _lock:
        meta = _jload(CARD_META_FILE, {})
        rec = meta.get(card_id)
        if isinstance(rec, dict) and rec.get("first_seen"):
            return rec["first_seen"]
        ts = _now()
        rec = dict(rec) if isinstance(rec, dict) else {}
        rec["first_seen"] = ts
        meta[card_id] = rec
        _jsave(CARD_META_FILE, meta)
        return ts


def card_detail(card_id, touch=True):
    """GET /api/memory/cards/<id> —— 一张记忆卡片的详情 + 来源链。
    card_by_id 保持原样（agent_knowledge / agent_tools 依赖它），这里在它外面包一层。"""
    card_id = str(card_id or "").strip()
    c = card_by_id(card_id)
    if not c:
        raise mc.ApiError(404, "记忆卡片不存在: " + card_id)
    meta = _jload(CARD_META_FILE, {})
    m = meta.get(card_id) or {}
    names = identity_card_names()
    owner = owner_of(c, meta)
    kind, human = _source_chain(c, names)

    team_name = None
    tid = resolve_team(c.get("team_id"))
    if tid:
        try:
            con = mc._gw()
            try:
                r = con.execute("SELECT name, slug FROM teams WHERE id=?",
                                (tid,)).fetchone()
                if r:
                    team_name = r["name"] if r["name"] and "�" not in r["name"] else r["slug"]
            finally:
                con.close()
        except Exception:
            pass

    inj = mc._inj_stats()
    out = dict(c)
    out.update({
        "kind_name": KINDS.get(c.get("kind"), c.get("kind")),
        "source_kind": kind,
        "source_kind_human": human,
        "distilled_by": c.get("distilled_by"),
        "owner": owner,
        "card_name": names.get(owner) if owner else None,
        "team_name": team_name,
        "first_seen": _touch_first_seen(card_id) if touch else (m.get("first_seen") or None),
        "inject_count": inj["by_card"].get(card_id, 0),
        "used_by": list(inj["card_keys"].get(card_id, [])),
        "importance": m.get("importance", 0),
        "pinned": bool(m.get("pinned")),
        "owner_overridden": "owner" in m,
        "injections_scanned": inj["lines"],
    })
    return out


def create_link(body):
    a, b = body.get("a"), body.get("b")
    label = str(body.get("label") or "").strip()[:40]
    with _lock:
        ids = {it["data"]["id"] for it in _store["index"]}
        if a not in ids or b not in ids or a == b:
            raise mc.ApiError(400, "两张卡片都必须存在且不能相同")
        links = _jload(CARD_LINKS_FILE, [])
        if any({l["a"], l["b"]} == {a, b} for l in links):
            raise mc.ApiError(409, "这两条记忆已经连过线了")
        lid = "l_" + _sha(a + b + _now())[:10]
        links.append({"id": lid, "a": a, "b": b, "label": label, "created_at": _now()})
        _jsave(CARD_LINKS_FILE, links)
    return {"id": lid}


def delete_link(lid):
    with _lock:
        links = _jload(CARD_LINKS_FILE, [])
        rest = [l for l in links if l["id"] != lid]
        if len(rest) == len(links):
            raise mc.ApiError(404, "连线不存在")
        _jsave(CARD_LINKS_FILE, rest)
    return {"deleted": lid}


_uni_knn = {}
_uni_cache = {}
UNI_CLIP = 160   # 宇宙只带正文开头做预览；完整正文打开卡片时再按 id 取（16k 张卡全文约 20 MB）


def universe(k=3, min_sim=.35, floor=.2):
    """3D 记忆宇宙的数据：卡片 + 连线。
    语义连线：每张卡片连向最相近的 k 张（相似度 ≥ min_sim）；最近的那一张只要 ≥ floor 也连上，
    保证没有孤星。同一出处的卡片串成「同源」链；再加用户手动连线。"""
    import numpy as np
    with _lock:
        index, emb, gen = list(_store["index"]), _store["emb"], _store.get("gen", 0)
    mt = tuple(os.path.getmtime(f) if os.path.exists(f) else 0 for f in
               (CARD_META_FILE, CARD_LINKS_FILE, CARD_ALIAS_FILE, TEAM_ALIAS_FILE, USER_FILE, SUPPRESS_FILE))
    key = (gen, len(index), id(emb), mt, k, min_sim, floor)
    if _uni_cache.get("key") != key:
        cards, links = _universe_body(index, emb, k, min_sim, floor)
        h = hashlib.sha1(json.dumps([cards, links], ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))
        _uni_cache.update(key=key, cards=cards, links=links, hash=h.hexdigest())
    out = {"cards": _uni_cache["cards"], "links": _uni_cache["links"], "kinds": KINDS,
           "identity_cards": identity_card_names(), "identity_card_list": active_identity_cards(),
           "teams": _active_teams(), "model_state": _model_state["state"], "built_at": _store.get("built_at")}
    tail = json.dumps({x: out[x] for x in out if x not in ("cards", "links")}, ensure_ascii=False, sort_keys=True, default=str)
    out["ver"] = hashlib.sha1((_uni_cache["hash"] + tail).encode("utf-8")).hexdigest()[:16]
    return out


_UNI_COLS = ["id", "kind", "title", "content", "clip", "keywords", "layer", "origin_layer", "source_id", "source_title",
             "edited", "revertible", "modified", "importance", "pinned", "owner", "team_id"]
_uni_compact = {}


def universe_compact(d):
    """瘦身版：卡片按列存（不重复 1.7 万遍字段名）、归属和团队查表、连线用卡片下标。
    原版约 19.6 MB，瘦身后约 11.7 MB；前端 uniExpand() 还原成和原版一模一样的结构。按 ver 缓存。"""
    if _uni_compact.get("ver") == d["ver"]:
        return _uni_compact["data"]
    owners, teams, om, tm = [], [], {}, {}

    def ix(v, lst, m):
        if v not in m:
            m[v] = len(lst)
            lst.append(v)
        return m[v]
    cards = d["cards"]
    pos = {c["id"]: i for i, c in enumerate(cards)}
    rows = [[c["id"], c["kind"], c["title"], c["content"], int(c["clip"]), c["keywords"], c["layer"],
             0 if c["origin_layer"] == c["layer"] else c["origin_layer"], c["source_id"], c["source_title"],
             int(c["edited"]), int(c["revertible"]), c["modified"], c["importance"], int(c["pinned"]),
             ix(c["owner"], owners, om), ix(c["team_id"], teams, tm)] for c in cards]
    kinds, km, link_rows, link_extra = [], {}, [], []
    for l in d["links"]:
        if len(l) == 4 and l["a"] in pos and l["b"] in pos:
            link_rows.append([pos[l["a"]], pos[l["b"]], ix(l["kind"], kinds, km), l["w"]])
        else:                                # 带额外字段的（手动连线）原样带上
            link_extra.append(l)
    out = {x: d[x] for x in d if x not in ("cards", "links")}
    out.update(compact=1, cols=_UNI_COLS, rows=rows, owners=owners, team_ids=teams,
               link_kinds=kinds, link_rows=link_rows, link_extra=link_extra)
    _uni_compact.update(ver=d["ver"], data=out)
    return out


def _universe_body(index, emb, k, min_sim, floor):
    import numpy as np
    meta = _jload(CARD_META_FILE, {})
    cards = []
    for it in index:
        d = it["data"]
        m = meta.get(d["id"], {})
        cards.append({"id": d["id"], "kind": it["type"], "kind_name": KINDS.get(it["type"], it["type"]),
                      "title": d["title"], "content": (d["content"] or "")[:UNI_CLIP], "clip": len(d["content"] or "") > UNI_CLIP, "keywords": d.get("keywords") or [],
                      "layer": d.get("layer"), "origin_layer": d.get("origin_layer") or d.get("layer"),
                      "source_id": d.get("source_id"), "source_title": d.get("source_title"),
                      "edited": bool(d.get("edited")), "revertible": bool(d.get("origin_entry")),
                      "modified": d.get("modified"), "importance": m.get("importance", 0),
                      "pinned": bool(m.get("pinned")), "owner": owner_of(d, meta),
                      "team_id": resolve_team(d.get("team_id"))})
    links, seen = [], set()

    def add(a, b, kind, w, extra=None):
        key = (min(a, b), max(a, b))
        if a == b or (key in seen and kind != "manual"):
            return
        seen.add(key)
        links.append(dict({"a": cards[a]["id"], "b": cards[b]["id"], "kind": kind, "w": round(float(w), 3)},
                          **(extra or {})))

    n = len(cards)
    if n > 1 and emb is not None and len(emb) == n:
        # 语义近邻只跟向量和卡片顺序有关：向量没重建、卡片没增删就复用上次的结果（全量算一次约 4–5 秒）
        sig = (id(emb), emb.shape, k, min_sim, floor, hash(tuple(c["id"] for c in cards)))
        if _uni_knn.get("sig") != sig:
            pairs = []
            for i0 in range(0, n, 2048):         # 分块算，避免一次分配 n×n 大矩阵
                blk = emb[i0:i0 + 2048] @ emb.T
                for r in range(len(blk)):
                    blk[r, i0 + r] = -1
                top = np.argpartition(-blk, k, axis=1)[:, :k]
                for r in range(len(blk)):
                    row = blk[r]
                    order = top[r][np.argsort(-row[top[r]])]
                    for rank, j in enumerate(order):
                        s = float(row[j])
                        if s >= min_sim or (rank == 0 and s >= floor):
                            pairs.append((i0 + r, int(j), s))
            _uni_knn.update(sig=sig, pairs=pairs)
        for i, j, s in _uni_knn["pairs"]:
            add(i, j, "semantic", s)
    by_src = {}
    for i, c in enumerate(cards):
        by_src.setdefault(c["source_id"], []).append(i)
    for idxs in by_src.values():
        for a, b in zip(idxs, idxs[1:]):
            add(a, b, "source", 1.0)
    pos = {c["id"]: i for i, c in enumerate(cards)}
    for l in _jload(CARD_LINKS_FILE, []):
        if l["a"] in pos and l["b"] in pos:
            add(pos[l["a"]], pos[l["b"]], "manual", 1.0, {"id": l["id"], "label": l.get("label", "")})
    return cards, links


def reassign_conv_owners(batch=25):
    """一次性：已有的从对话提炼出的卡片，按启动文件里的职责重新定归属（每批 25 张一次调用）。
    你在星图里手动改过归属的（card_meta 里有 owner）不动；向量不变，只改归属字段。"""
    cfg = get_config()
    channel = _pick_channel(cfg)
    if not channel:
        raise mc.ApiError(400, "没有可用的 chat_completions 通道")
    roster = librarian_roster()
    meta = _jload(CARD_META_FILE, {})
    with _lock:
        if _build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后")
        todo = [it["data"] for it in _store["index"] if it["data"].get("layer") == "conv"
                and "owner" not in meta.get(it["data"]["id"], {})]
    decided, errors = {}, []
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        listing = "\n".join("%s｜%s｜%s" % (d["id"], d["title"], mc._clip(d["content"], 160)) for d in part)
        msg = [{"role": "system", "content": roster[0] + "\n\n只输出 JSON 数组，不要解释："
                '[{"id":"卡片编号","owner":"card:<编号> / team:<编号> / public"}]，每张卡片一条。'},
               {"role": "user", "content": "给下面这些记忆卡片定归属（编号｜标题｜内容）：\n" + listing}]
        try:
            text = chat(channel, msg, max_tokens=2500, timeout=180)
            for x in json.loads(re.search(r"\[[\s\S]*\]", text).group(0)):
                if isinstance(x, dict) and x.get("id"):
                    decided[str(x["id"])] = _owner_of_item(x, roster[1])
        except Exception as e:
            errors.append(mc._clip(str(e), 160))
    import numpy as np
    changed, summary = 0, {}
    with _lock:
        index, emb = list(_store["index"]), _store["emb"]
        for it in index:
            d = it["data"]
            o = decided.get(d["id"])
            if o is None:
                continue
            summary[o] = summary.get(o, 0) + 1
            team_id, card_id = roster[1][o]
            if (d.get("team_id"), d.get("card_id")) != (team_id, card_id):
                d.setdefault("origin_team_id", d.get("team_id"))
                d.setdefault("origin_card_id", d.get("card_id"))
                d["team_id"], d["card_id"] = team_id, card_id
                changed += 1
        if changed:
            _save_store(index, emb if emb is not None else np.zeros((0, 384), "float32"))
            _store.update(index=index)
    return {"cards": len(todo), "decided": len(decided), "changed": changed, "by_owner": summary, "errors": errors}


# ---------------------------------------------------------------------------
# 模型路由的选择助手（记忆管理员页）：列出所有团队的上游通道、拉某条通道的模型列表、试调一条路由。
# 都只给管理员用；返回值里绝不出现密钥和完整上游地址。
#   GET  /api/memory/vector/route-channels
#   POST /api/memory/vector/route-models   {channel_id, refresh?}
#   POST /api/memory/vector/route-test     {channel_id, model, reasoning?, timeout?}
# ---------------------------------------------------------------------------
MIRROR_PREFIX = "mirror:"        # 代理给每个团队写的通道镜像（见 gateway-proxy.py 全局通道），列表里并到主通道上
MODELS_TTL = 600                 # 模型列表缓存 10 分钟
MODELS_TIMEOUT = 25
MODELS_MAX_BYTES = 4 * 1024 * 1024
_models_cache = {}
_models_lock = threading.Lock()


def _channel_check(row, any_protocol=False):
    """这条通道能不能拿来提炼：返回 (密钥或 None, 不可用的原因或空串)。
    any_protocol=True 时不看协议（只是列模型，给 Bot 的团队路由用）。"""
    if not row["enabled"]:
        return None, "通道已停用"
    if row["protocol"] != "chat_completions" and not any_protocol:
        return None, "这是 %s 协议的通道，提炼只能用 chat_completions（OpenAI 兼容）通道" % row["protocol"]
    base = row["base_url"] or ""
    if not base.startswith(("http://", "https://")):
        return None, "上游地址不是 http(s) 开头"
    if _is_local_gateway(base):
        return None, "指向本机网关自己（127.0.0.1:809x），提炼要直连上游"
    key = None
    if _secret_reader and row["api_key_ref"]:
        try:
            key = _secret_reader(row["api_key_ref"])
        except Exception:
            key = None
    if not key:
        return None, "本机解不出这条通道的密钥，请到「通道」页重新填一次密钥"
    return key, ""


def _channel_row(cid):
    if not _db_path:
        return None
    con = sqlite3.connect(_db_path, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return con.execute("SELECT id, team_id, name, protocol, base_url, model, api_key_ref, enabled, source "
                           "FROM upstream_channels WHERE id=?", (cid,)).fetchone()
    finally:
        con.close()


def route_channels():
    """全部团队的上游通道（不按当前团队过滤），按 团队 → 名称 排序；镜像并到主通道的 mirror_ids 里。"""
    if not _db_path:
        return {"channels": []}
    con = sqlite3.connect(_db_path, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT c.id, c.team_id, c.name, c.protocol, c.base_url, c.model, c.api_key_ref, c.enabled, c.source, "
            "t.name AS team_name FROM upstream_channels c LEFT JOIN teams t ON t.id = c.team_id").fetchall()
    finally:
        con.close()
    mirrors = {}
    for r in rows:
        if (r["source"] or "").startswith(MIRROR_PREFIX):
            mirrors.setdefault(r["source"][len(MIRROR_PREFIX):], []).append(r["id"])
    out = []
    for r in rows:
        if (r["source"] or "").startswith(MIRROR_PREFIX):
            continue
        key, reason = _channel_check(r)
        out.append({"id": r["id"], "name": r["name"], "team_id": r["team_id"], "team_name": r["team_name"] or "",
                    "host": urlsplit(r["base_url"] or "").hostname or "", "model": r["model"] or "",
                    "protocol": r["protocol"], "usable": bool(key), "reason": reason,
                    "mirror_ids": sorted(mirrors.get(r["id"], []))})
    out.sort(key=lambda c: (c["team_name"], c["name"] or "", c["id"]))
    return {"channels": out}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随跳转：带着密钥被重定向到别的主机就等于把密钥送出去了。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_V_YES = re.compile(r"(?<![a-z])vl(?![a-z])|vision|4o|gpt-4\.1|gpt-5|gemini|claude|llava|pixtral|glm-4v|qvq|omni|"
                    r"kimi-k2\.[67]|kimi-k3|grok-4", re.I)
_V_NO = re.compile(r"embed|rerank|tts|whisper|moderation|dall-e|gpt-3\.5|o1-mini|o3-mini|"
                   r"deepseek-(chat|reasoner|coder)|codestral", re.I)
_R_NON = re.compile(r"non-?think|no-?think", re.I)
_R_YES = re.compile(r"think|reason|(?<![a-z0-9])r1(?![0-9])|(?<![a-z0-9])o[134](?![0-9])|-pro(?![a-z])|"
                    r"deepseek-v4|deepseek-(flash|pro)|qwq|gpt-5|grok-4|grok-3-mini|kimi-k2\.[67]|kimi-k3|"
                    r"gemini-(2\.5|3)", re.I)
_R_NO = re.compile(r"embed|rerank|tts|whisper|moderation|dall-e|gpt-image|gpt-4o|gpt-4\.1|gpt-3\.5|"
                   r"deepseek-chat|instruct", re.I)


def _guess_caps(mid):
    """按模型名猜能力：猜不准给 None，不硬猜 False。"""
    m = mid or ""
    vision = True if _V_YES.search(m) else (False if _V_NO.search(m) else None)
    if _R_NON.search(m):
        reasoning = False
    elif _R_YES.search(m):
        reasoning = True
    else:
        reasoning = False if _R_NO.search(m) else None
    return vision, reasoning


def _model_caps(item, mid):
    """上游返回里有能力字段（capabilities / modalities / input_modalities / supports_vision /
    supported_parameters / architecture）就如实用（source=upstream），没有的那项按名字猜。"""
    vis = rsn = None
    if isinstance(item, dict):
        caps = item.get("capabilities")
        if isinstance(caps, dict):
            for k in ("vision", "image_input", "images", "image", "multimodal"):
                if isinstance(caps.get(k), bool):
                    vis = caps[k]
                    break
            for k in ("reasoning", "thinking", "reasoning_effort"):
                if isinstance(caps.get(k), bool):
                    rsn = caps[k]
                    break
        elif isinstance(caps, list):
            low = [str(x).lower() for x in caps]
            vis = any("vision" in x or "image" in x for x in low)
            rsn = any("reason" in x or "think" in x for x in low)
        for k in ("supports_vision", "vision"):
            if isinstance(item.get(k), bool):
                vis = item[k]
        for k in ("supports_reasoning", "supports_thinking", "reasoning"):
            if isinstance(item.get(k), bool):
                rsn = item[k]
        arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
        mods = item.get("input_modalities") or arch.get("input_modalities") or item.get("modalities")
        if isinstance(mods, dict):
            mods = mods.get("input")
        if isinstance(mods, list):
            vis = any(str(x).lower() in ("image", "images", "vision", "image_url") for x in mods)
        elif isinstance(arch.get("modality"), str):
            vis = "image" in arch["modality"].split("->")[0]
        sp = item.get("supported_parameters")
        if isinstance(sp, list):
            rsn = any(str(x) in ("reasoning", "include_reasoning", "reasoning_effort", "thinking") for x in sp)
    gv, gr = _guess_caps(mid)
    up = vis is not None or rsn is not None
    return {"id": mid, "reasoning": rsn if rsn is not None else gr, "vision": vis if vis is not None else gv,
            "source": "upstream" if up else "guess"}


def _fetch_models(base_url, key, protocol="chat_completions"):
    base = base_url.rstrip("/")
    if protocol == "anthropic_messages" and not urllib.parse.urlsplit(base).path:
        base += "/v1"                              # Anthropic 原生只填根地址，模型端点在 /v1 下
    url = base + ("" if base.endswith("/models") else "/models")
    req = urllib.request.Request(url)
    req.add_header("Authorization", "Bearer " + key)
    if protocol == "anthropic_messages":
        req.add_header("X-Api-Key", key)
        req.add_header("Anthropic-Version", "2023-06-01")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", _UA)            # Cloudflare 会拦默认的 Python-urllib
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=MODELS_TIMEOUT) as resp:
        raw = resp.read(MODELS_MAX_BYTES + 1)
    if len(raw) > MODELS_MAX_BYTES:
        raise ValueError("too_large")
    data = json.loads(raw.decode("utf-8", "replace"))
    items = data.get("data") if isinstance(data, dict) else data
    if items is None and isinstance(data, dict):
        items = data.get("models")
    if not isinstance(items, list):
        raise ValueError("bad_list")
    out, seen = [], set()
    for it in items:
        mid = it.get("id") or it.get("name") if isinstance(it, dict) else it
        if not isinstance(mid, str) or not mid.strip() or mid in seen:
            continue
        seen.add(mid)
        out.append(_model_caps(it, mid))
    out.sort(key=lambda x: x["id"].lower())
    return out


def _models_error(e, key):
    tail = "，可以直接手输模型名"
    if isinstance(e, urllib.error.HTTPError):
        if 300 <= e.code < 400:
            return "上游要求跳转到别的地址，为了不把密钥带去别处已拒绝" + tail
        if e.code in (401, 403):
            return "上游拒绝列出模型（HTTP %d），这家可能不开放模型列表或密钥没权限%s" % (e.code, tail)
        if e.code == 404:
            return "这家上游没有模型列表接口（HTTP 404）" + tail
        return "上游列模型时出错（HTTP %d）%s" % (e.code, tail)
    if isinstance(e, (socket.timeout, TimeoutError)) or \
            (isinstance(e, urllib.error.URLError) and isinstance(e.reason, (socket.timeout, TimeoutError))):
        return "上游 %d 秒内没有返回模型列表，可以稍后点刷新重试%s" % (MODELS_TIMEOUT, tail)
    if isinstance(e, urllib.error.URLError):
        return _scrub("连不上上游：%s%s" % (e.reason, tail), key)
    if isinstance(e, ValueError) and str(e) == "too_large":
        return "上游返回的模型列表太大（超过 4MB）" + tail
    if isinstance(e, ValueError):
        return "上游返回的不是模型列表格式" + tail
    return _scrub("拉模型列表失败（%s）%s" % (type(e).__name__, tail), key)


def _clean_cid(body):
    cid = str((body or {}).get("channel_id") or "").strip()
    if not cid or len(cid) > 64 or not re.fullmatch(r"[\w\-]+", cid):
        raise mc.ApiError(400, "缺少或无效的 channel_id")
    return cid


def _channel_saved_models(cid):
    """通道里保存的可用模型清单（capabilities_json 的 models 键，用户在「上游通道」页确认过的那份，默认模型不一定在里面）。
    读不出来、格式不对一律当空清单。"""
    if not _db_path:
        return []
    con = sqlite3.connect(_db_path, timeout=10)
    try:
        row = con.execute("SELECT capabilities_json FROM upstream_channels WHERE id=?", (cid,)).fetchone()
    finally:
        con.close()
    try:
        data = json.loads(row[0]) if row and row[0] else {}
    except (TypeError, ValueError):
        return []
    items = data.get("models") if isinstance(data, dict) else None
    out, seen = [], set()
    for x in items if isinstance(items, list) else []:
        mid = x.strip() if isinstance(x, str) else ""
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def _with_saved(models, saved):
    """把通道清单合进模型列表：清单里的模型标 saved=True；上游列表里没有的（上游列表常常不全）也补进来（能力按名字猜，
    source=saved）。通道没配过清单时原样返回，格式不变。"""
    if not saved:
        return [dict(m) for m in models]
    mark, out, have = set(saved), [], set()
    for m in models:
        m = dict(m)
        have.add(m["id"])
        if m["id"] in mark:
            m["saved"] = True
        out.append(m)
    for mid in saved:
        if mid not in have:
            m = _model_caps(None, mid)
            m["source"] = "saved"
            m["saved"] = True
            out.append(m)
    out.sort(key=lambda x: x["id"].lower())
    return out


def route_models(body):
    """某条通道的模型列表（带能否读图 / 推理的标记；通道里已确认的模型带 saved=True）。
    上游不让列、超时、密钥不可用都返回 ok=false + 通俗原因；但通道里保存过清单时，上游列不出来就直接给保存的清单（带 warning）。"""
    cid = _clean_cid(body)
    refresh = bool((body or {}).get("refresh"))
    any_protocol = bool((body or {}).get("any_protocol"))   # Bot 团队路由：任何协议的通道都能列模型
    saved = _channel_saved_models(cid)
    with _models_lock:
        hit = _models_cache.get(cid)
    if hit and not refresh and time.time() - hit["at"] < MODELS_TTL:
        return {"ok": True, "channel": dict(hit["channel"]), "models": _with_saved(hit["models"], saved),
                "cached": True, "fetched_at": hit["fetched_at"]}
    row = _channel_row(cid)
    if not row:
        return {"ok": False, "error": "找不到这条通道（可能已删除），可以直接手输模型名"}
    key, reason = _channel_check(row, any_protocol)
    if not key:
        return {"ok": False, "error": reason + "，可以直接手输模型名"}
    try:
        models = _fetch_models(row["base_url"], key, row["protocol"])
    except Exception as e:
        if isinstance(e, urllib.error.HTTPError):
            e.close()
        err = _scrub(_models_error(e, key), key)
        if saved:                                   # 上游列不出来，但通道里存过清单：照样能选
            return {"ok": True, "channel": {"id": row["id"], "name": row["name"]}, "cached": False,
                    "fetched_at": _now(), "from_saved": True, "warning": err,
                    "models": _with_saved([], saved)}
        return {"ok": False, "error": err}
    rec = {"at": time.time(), "fetched_at": _now(), "channel": {"id": row["id"], "name": row["name"]},
           "models": models}
    with _models_lock:
        _models_cache[cid] = rec
    return {"ok": True, "channel": dict(rec["channel"]), "models": _with_saved(models, saved), "cached": False,
            "fetched_at": rec["fetched_at"]}


def _friendly_error(e, key=None):
    """调用失败的通俗原因（给页面看），不含密钥。"""
    st = getattr(e, "status", None)
    if getattr(e, "timeout", False):
        msg = "上游在规定时间内没有回复（超时），可以把这条路由的超时调大，或换一条路由"
    elif st in (401, 403):
        msg = "上游拒绝了（HTTP %d）：密钥无效、过期，或这把密钥没有这个模型的权限" % st
    elif st == 404:
        msg = "上游找不到这个模型或接口（HTTP 404），检查模型名有没有写错"
    elif st == 429:
        msg = "上游限流或额度用完（HTTP 429），稍后再试"
    elif st and st >= 500:
        msg = "上游服务出错（HTTP %d），稍后再试或换一条路由" % st
    elif st:
        msg = "上游不接受这次请求（HTTP %d）：%s" % (st, getattr(e, "detail", "") or "没有说明原因")
    elif isinstance(e, ValueError) and "为空" in str(e):
        msg = "上游返回了空内容（模型名可能不对，或回复被过滤）"
    else:
        msg = "调用失败：%s" % e
    return _scrub(msg, key)


def route_test(body):
    """试调一条路由：发一句很短的固定提示，直接调上游（不经网关，不写任何记忆 / 对话记录）。只在点按钮时调用。"""
    body = body or {}
    cid = _clean_cid(body)
    model = str(body.get("model") or "").strip()
    if model and not _MODEL_RE.fullmatch(model):
        raise mc.ApiError(400, "模型名只能用字母、数字和 . : / @ + - _")
    reasoning = body.get("reasoning") or ""
    if reasoning not in REASONING_LEVELS:
        raise mc.ApiError(400, "推理强度 reasoning 只能是 空 / off / low / medium / high / max")
    timeout = 60
    if body.get("timeout") is not None:
        timeout = _int_in(body.get("timeout"), 10, 300)
        if timeout is None:
            raise mc.ApiError(400, "超时 timeout 只能是 10~300 的整数秒")
    row = _channel_row(cid)
    if not row:
        return {"ok": False, "error": "找不到这条通道（可能已删除）"}
    key, reason = _channel_check(row)
    if not key:
        return {"ok": False, "error": reason}
    if not (model or row["model"]):
        return {"ok": False, "error": "没填模型名，这条通道也没有默认模型"}
    ch = {"id": row["id"], "name": row["name"], "model": model or row["model"],
          "base_url": row["base_url"].rstrip("/"), "key": key, "reasoning": reasoning, "timeout": timeout}
    info, t0 = {}, time.time()
    try:
        text = chat(ch, [{"role": "user", "content": "这是连通性测试。只回复 OK 两个字母，不要输出别的。"}],
                    max_tokens=(1500 if reasoning == "max" else 512) if reasoning in ("low", "medium", "high", "max") else 64, info=info)
    except Exception as e:
        return {"ok": False, "error": _friendly_error(e, key)}
    out = {"ok": True, "ms": int((time.time() - t0) * 1000),
           "reply": _scrub(re.sub(r"\s+", " ", text).strip()[:60], key)}
    if info.get("warning"):
        out["warning"] = info["warning"]
    return out
