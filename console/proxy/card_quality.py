# -*- coding: utf-8 -*-
"""
知识卡质量评分（005 Q8「提高知识卡的知识含量和质量」）。

score_card(card)：纯函数，只看卡片本身（标题、正文），启发式打 0–100 分，并给出原因。
  七个维度（合计 100）：信息密度 25 / 可执行性 20 / 自足性 20 / 标题是结论 10 /
  长度合理 10 / 非流水账 10 / 非原文搬运 5。

命令行（只读：不改卡片、不改通道配置、不写向量库）：
  python proxy/card_quality.py scan [--judge N]
      按层抽样打分：conv 全部 + user 随机 1000 + 其余层全部；写 run/quality/cardquality.json 并追加 history。
      --judge N：用当前首选提炼通道对 N 张卡做 LLM 评审，校准启发式（每次调用批 10 张，N 最多 20）。
  python proxy/card_quality.py ab
      挑 8 个近期对话来源，旧提示（当前 memory_vector._LLM_CONV_SYSTEM）与新提示各跑一次，
      结果脱敏后存 specs/005-memory-quality/evidence/quality-ab/。LLM 调用最多 16 次。
"""
import argparse
import ctypes
import datetime as _dt
import json
import math
import os
import random
import re
import sys
import time
from ctypes import wintypes

MEMORY_ROOT = r"F:\memory_plus"
INDEX_FILE = os.path.join(MEMORY_ROOT, ".runtime", "vector", "index.json")
SECRETS_DIR = os.path.join(MEMORY_ROOT, ".runtime", "secrets")
GATEWAY_DB = os.path.join(MEMORY_ROOT, ".runtime", "memory-gateway.db")
RUN_DIR = r"F:\memory_console\run\quality"
EVIDENCE_DIR = r"F:\memory_console\specs\005-memory-quality\evidence\quality-ab"
LOW_LINE = 40            # 低分卡阈值
LOW_SHARE_OK = 0.15      # 低分卡占比低于此值才算 ok
USER_SAMPLE = 1000
SAMPLE_SEED = 20261114
JUDGE_BATCH = 10
JUDGE_MAX = 20           # scan --judge 的硬上限（2 次调用）
AB_SOURCES = 8
AB_CALL_CAP = 16         # ab 子命令的 LLM 调用硬上限

# ---------------------------------------------------------------------------
# 启发式规则
# ---------------------------------------------------------------------------
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/][^\s，。；、）)`]+"
    r"|(?:[\w.-]+[\\/])+[\w.-]+"
    r"|[\w-]+\.(?:py|js|mjs|ts|tsx|jsx|md|json|jsonl|db|exe|bat|ps1|toml|yaml|yml|txt|sh|vue|css|html|log|npz|cfg|ini)\b")
_CMD_RE = re.compile(
    r"`[^`\n]{2,}`|(?<![\w-])--[A-Za-z][\w-]*"
    r"|\b(?:python3?|pip|node|npm|npx|git|curl|pm2|nginx|docker|sqlite3|powershell|schtasks|systemctl|uvicorn)\b",
    re.I)
_IDENT_RE = re.compile(
    r"\b[A-Za-z]+_[A-Za-z0-9_]+\b|\b[a-z]+[A-Z][A-Za-z0-9]*\b|\b[A-Z][A-Za-z]*[A-Z][A-Za-z0-9]*\b"
    r"|\b[A-Z]{2,}\d*\b|\bv\d+(?:\.\d+)*\b|:\d{2,5}\b")
_DO_RE = re.compile(r"做法|步骤|方法|怎么做|如何|需要|必须|应当|应该|不要|不能|禁止|务必|然后|之后|改为|改成|设为|调整|修改|增加|减少|提高|降低|限制|保持|加上|加入"
                    r"|设置|配置|执行|运行|调用|使用|通过|优先|默认|统一|采用|开启|关闭|启用|禁用|替换|添加|删除|重启|结论")
_WHY_RE = re.compile(r"因为|由于|原因|因此|所以|导致|为了|以免|避免|否则|理由|依据|之所以|会造成|会导致")
_COND_RE = re.compile(r"当.{1,24}?时|如果|若|只有|仅在|仅当|条件|前提|适用|在.{1,16}?(?:情况|场景|环境|情形)下?"
                      r"|超过|低于|不超过|至少|至多")
_DANGLE_RE = re.compile(r"如上|上述|上面|前面提到|前文|同上|如前|刚才|上一条|上文")
_PRON_RE = re.compile(r"这个|那个|这些|那些|这种|那种|该(?:方案|问题|做法|功能|配置)|此(?:方案|做法|问题)")
_DIALOG_RE = re.compile(r"用户(?:说|问|提出|反馈|表示|询问)|助手(?:说|答|回复|建议|回答|给出|提到)"
                        r"|对话(?:中|里|内)|聊天(?:中|里)|本次会话|这次会话|刚刚")
_LOG_RE = re.compile(r"用户[：:]|助手[：:]|User:|Assistant:|问[：:]|答[：:]|Q[：:]|A[：:]"
                     r"|用户(?:问|说|提出|反馈|表示|询问)|助手(?:答|回答|说|回复)|(?:然后|接着)(?:用户|助手)"
                     r"|首先[，,].{0,40}?然后|先.{0,20}?接着|最后.{0,12}?结果")
_TOPIC_TITLE_RE = re.compile(r"^(?:关于|讨论|说明|介绍|记录|总结|会话|问题)|^会话\s*·|(?:说明|情况|问题|讨论|总结|相关内容|注意事项|概述)$")
_ASK_TITLE_RE = re.compile(r"询问|咨询|提问|用户问|用户说")
_HEAD_RE = re.compile(r"^#{1,6}\s", re.M)

_DIM_MAX = {"density": 25, "actionable": 20, "self_contained": 20, "title": 10,
            "length": 10, "non_logbook": 10, "non_copy": 5}


def _clean(s):
    return re.sub(r"\s+", "", s or "")


def score_card(card):
    """给一张卡打分。card 需要 title、content（其余字段忽略）。
    返回 {"score": 0–100 的一位小数, "dims": {维度: 得分}, "reasons": [中文原因], "tags": [机器可读标签]}。"""
    card = card or {}
    title = str(card.get("title") or "").strip()
    content = str(card.get("content") or "").strip()
    dims, reasons, tags = {}, [], []
    body = _clean(content)
    L = len(body)
    if L == 0:
        return {"score": 0.0, "dims": {k: 0.0 for k in _DIM_MAX}, "reasons": ["内容为空"], "tags": ["empty"]}

    # 1 信息密度：每 100 字里的具体数字、路径、命令、标识符
    hits = (len(_NUM_RE.findall(content)) + len(_PATH_RE.findall(content))
            + len(_CMD_RE.findall(content)) + len(_IDENT_RE.findall(content)))
    p = min(25.0, hits * 100.0 / L * 8.0)
    dims["density"] = p
    if p < 10:
        tags.append("density_low")
        reasons.append("信息密度低：具体数字、路径、命令、标识符只有 %d 处" % hits)

    # 2 可执行性：做法 / 原因 / 条件 三类表述各占一部分分
    has_do = bool(_DO_RE.search(content))
    has_why = bool(_WHY_RE.search(content))
    has_cond = bool(_COND_RE.search(content))
    is_pref = card.get("kind") == "preference"     # 偏好类本来就不写步骤和原因，不因此扣分
    dims["actionable"] = 20.0 if is_pref else 7.0 * has_do + 7.0 * has_why + 6.0 * has_cond
    if not has_do and not is_pref:
        tags.append("no_action")
        reasons.append("缺少做法或结论性动作（怎么做、该怎么配置）")
    if not has_why and not is_pref:
        tags.append("no_reason")
        reasons.append("缺少原因或依据（为什么）")
    if not has_cond:
        tags.append("no_condition")

    # 3 自足性：悬空指代、依赖对话上下文都扣分
    dang = len(_DANGLE_RE.findall(content))
    pron = len(_PRON_RE.findall(content))
    dia = len(_DIALOG_RE.findall(content))
    p = 20.0 - min(12, 4 * dang) - min(6, 2 * pron) - min(10, 5 * dia)
    dims["self_contained"] = max(0.0, p)
    if dang:
        tags.append("dangling")
        reasons.append("悬空指代（如「如上」「上述」）%d 处，脱离原文看不懂" % dang)
    if dia:
        tags.append("dialog_ref")
        reasons.append("依赖对话上下文（如「用户问」「对话中」）")

    # 4 标题：应写结论，不是话题标签
    p = 10.0
    if not title:
        p = 0.0
        tags.append("no_title")
        reasons.append("缺标题")
    else:
        tl = len(title)
        if tl < 6:
            p -= 3
        if tl > 30:
            p -= 3
        if tl > 40:
            p -= 3
        if _TOPIC_TITLE_RE.search(title):
            p -= 6
            tags.append("title_topic")
            reasons.append("标题是话题标签而不是结论（「%s」）" % title[:20])
        if _ASK_TITLE_RE.search(title):
            p -= 4
            tags.append("title_dialog")
            reasons.append("标题写成了对话描述")
    dims["title"] = max(0.0, p)

    # 5 长度：过短是碎片，过长多半是原文搬运
    if L < 25:
        p = 2.0
        tags.append("fragment")
        reasons.append("内容过短（约 %d 字），像碎片" % L)
    elif L < 40:
        p = 6.0
    elif L <= 220:
        p = 10.0
    elif L <= 400:
        p = 6.0
    else:
        p = 2.0
        tags.append("too_long")
        reasons.append("内容过长（约 %d 字），疑似原文搬运" % L)
    dims["length"] = p

    # 6 非流水账：问答 / 对话标记、「首先…然后…」式叙述
    lg = len(_LOG_RE.findall(content))
    dims["non_logbook"] = max(0.0, 10.0 - min(10, 4 * lg))
    if lg:
        tags.append("logbook")
        reasons.append("流水账式叙述（问答或对话标记 %d 处）" % lg)

    # 7 非原文搬运：标题 / 代码块 / 多行残留、重复片段
    p = 5.0
    if _HEAD_RE.search(content) or "```" in content:
        p -= 2
    if content.count("\n") >= 3:
        p -= 2
    grams = [body[i:i + 8] for i in range(max(0, L - 7))]
    if len(grams) >= 40 and len(set(grams)) / float(len(grams)) < 0.75:
        p -= 2
    dims["non_copy"] = max(0.0, p)
    if dims["non_copy"] < 5:
        tags.append("copy")
        reasons.append("疑似原文搬运或格式残留（标题、代码块、多行、重复片段）")

    # 封顶规则：各维度相加会掩盖「根本没有实质内容」的卡，这些情况直接限定总分上限
    caps = []
    if L < 25:
        caps.append((35.0, "fragment"))                       # 碎片
    if not has_do and not has_why and not is_pref:
        caps.append((45.0, "no_substance"))                   # 既无做法也无原因
    if dia or lg:
        caps.append((38.0, "dialog_or_logbook"))              # 流水账或依赖对话
    if dang:
        caps.append((45.0, "dangling"))                       # 悬空指代
    if L > 400:
        caps.append((45.0, "too_long"))                       # 疑似原文搬运（过长）
    if dims["non_copy"] < 5:
        caps.append((38.0, "copy"))                           # 格式残留或重复片段
    total = min(100.0, sum(dims.values()))
    for cap, _name in caps:
        total = min(total, cap)
    dims = {k: round(v, 1) for k, v in dims.items()}
    return {"score": round(total, 1), "dims": dims, "reasons": reasons, "tags": tags}


# ---------------------------------------------------------------------------
# 统一报告契约
# ---------------------------------------------------------------------------
def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_result(obj, name="cardquality"):
    os.makedirs(RUN_DIR, exist_ok=True)
    with open(os.path.join(RUN_DIR, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    with open(os.path.join(RUN_DIR, name + ".history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# 索引读取与抽样（只读）
# ---------------------------------------------------------------------------
def load_cards(path=INDEX_FILE):
    with open(path, encoding="utf-8") as f:
        index = json.load(f)
    return [x.get("data") or {} for x in index if isinstance(x, dict)]


def sample_cards(cards, seed=SAMPLE_SEED, user_n=USER_SAMPLE):
    """conv 全部 + user 随机抽 user_n 张 + 其余层（l1–l4 等）全部。"""
    rng = random.Random(seed)
    conv = [d for d in cards if d.get("layer") == "conv"]
    user = [d for d in cards if d.get("layer") == "user"]
    others = [d for d in cards if d.get("layer") not in ("conv", "user")]
    return conv + rng.sample(user, min(user_n, len(user))) + others


def score_cards(cards):
    out = []
    for d in cards:
        r = score_card(d)
        out.append({"id": d.get("id"), "layer": d.get("layer") or "", "kind": d.get("kind") or "",
                    "title": str(d.get("title") or ""), "score": r["score"], "reasons": r["reasons"],
                    "tags": r["tags"], "content": str(d.get("content") or "")})
    return out


def _stats(xs):
    if not xs:
        return {"n": 0, "avg": None, "low_n": 0, "low_pct": None}
    avg = sum(x["score"] for x in xs) / len(xs)
    low = sum(1 for x in xs if x["score"] < LOW_LINE)
    return {"n": len(xs), "avg": round(avg, 1), "low_n": low, "low_pct": round(100.0 * low / len(xs), 1)}


def aggregate(scored):
    from collections import Counter
    by_layer, by_lk = {}, {}
    tag_by_layer = {}
    for s in scored:
        by_layer.setdefault(s["layer"], []).append(s)
        by_lk.setdefault("%s/%s" % (s["layer"], s["kind"]), []).append(s)
        c = tag_by_layer.setdefault(s["layer"], Counter())
        c.update(s["tags"])
    hist = Counter(min(9, int(s["score"] // 10)) for s in scored)
    worst_by_group = {}
    for k, xs in by_lk.items():
        low = sorted([x for x in xs if x["score"] < LOW_LINE], key=lambda x: x["score"])
        worst_by_group[k] = {"n": len(xs), "low_n": len(low)}
    return {
        "by_layer": {k: _stats(v) for k, v in sorted(by_layer.items())},
        "by_layer_kind": {k: _stats(v) for k, v in sorted(by_lk.items())},
        "tags_by_layer": {k: dict(v.most_common(12)) for k, v in tag_by_layer.items()},
        "histogram_decile": {"%d0-%d9" % (i, i): hist.get(i, 0) for i in range(10)},
        "worst_groups": sorted(worst_by_group.items(), key=lambda kv: -kv[1]["low_n"])[:6],
    }


def _items_worst(scored, n=50):
    worst = sorted(scored, key=lambda s: s["score"])[:n]
    return [{"id": s["id"], "ok": s["score"] >= LOW_LINE, "detail": "%s 分 %.1f：%s" % (
                s["title"][:60], s["score"], "；".join(s["reasons"]) or "无明显问题"),
             "title": s["title"][:60], "score": s["score"], "layer": s["layer"], "kind": s["kind"]}
            for s in worst]


# ---------------------------------------------------------------------------
# LLM 评审（可选，只读复用通道）
# ---------------------------------------------------------------------------
_JUDGE_SYSTEM = (
    "你是知识卡质量评审员。给每张记忆卡片打 0~100 分，标准：\n"
    "①知识含量：有具体结论、做法、原因、适用条件或参数（数字、路径、命令），不是空泛总结；\n"
    "②可复用：脱离原对话，其他 AI 助手拿来就能用；\n"
    "③自足：没有「如上所述」「用户问」之类悬空指代或对话流水账；\n"
    "④标题直接写结论，不是话题标签；\n"
    "⑤不是原文搬运，也不是碎片。\n"
    "只输出 JSON 数组，不要解释或代码块标记，格式：[{\"i\":卡片序号,\"score\":分数,\"reason\":\"不超过30字\"}]"
)


def _read_secret(ref):
    """与代理 gateway-proxy.py 的 read_secret 同义（DPAPI 解密）；失败返回 None，绝不打印明文。"""
    if not ref:
        return None
    try:
        with open(os.path.join(SECRETS_DIR, ref), "rb") as f:
            raw = f.read()
        return _dpapi_decrypt(raw)
    except Exception:
        return None


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_decrypt(ciphertext):
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    src = _DATA_BLOB(len(ciphertext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
    finally:
        kernel32.LocalFree(out.pbData)


class CallBudget(object):
    """统计并限制真实 HTTP 调用次数（挂在 memory_vector._chat_post 上）。"""

    def __init__(self, cap):
        self.cap, self.used = cap, 0

    def wrap(self, mv):
        orig = mv._chat_post
        budget = self

        def counted(channel, messages, max_tokens, timeout, extra):
            if budget.used >= budget.cap:
                raise RuntimeError("LLM 调用已达上限 %d，停止" % budget.cap)
            budget.used += 1
            return orig(channel, messages, max_tokens, timeout, extra)
        mv._chat_post = counted


def _load_mv():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import memory_vector as mv
    mv.configure(_read_secret, GATEWAY_DB)
    return mv


def _judge_batch(mv, channel, cards):
    lines = []
    for i, c in enumerate(cards, 1):
        lines.append("[%d] 类型:%s\n标题:%s\n正文:%s" % (i, c.get("kind") or "", c.get("title") or "",
                                                       (c.get("content") or "")[:400]))
    raw = mv.chat(channel, [{"role": "system", "content": _JUDGE_SYSTEM},
                            {"role": "user", "content": "\n\n".join(lines)}], max_tokens=1500)
    m = re.search(r"\[[\s\S]*\]", raw or "")
    arr = json.loads(m.group(0)) if m else []
    got = {}
    for it in arr:
        if isinstance(it, dict) and str(it.get("i", "")).isdigit():
            try:
                got[int(it["i"])] = float(it.get("score"))
            except (TypeError, ValueError):
                pass
    return [got.get(i) for i in range(1, len(cards) + 1)]


def _ranks(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2.0 + 1
        i = j + 1
    return r


def _spearman(a, b):
    if len(a) < 3:
        return None
    ra, rb = _ranks(a), _ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return round(cov / (va * vb), 3) if va and vb else None


def run_judge(scored, n):
    """从抽样里随机取 n 张（n 最多 JUDGE_MAX），按 JUDGE_BATCH 分批请求 LLM，与启发式对比。"""
    n = max(0, min(n, JUDGE_MAX, len(scored)))
    if n == 0:
        return None
    mv = _load_mv()
    routes = mv._pick_routes(mv.get_config())
    if not routes:
        return {"n": 0, "error": "没有可用的提炼通道"}
    channel = routes[0]
    picked = random.Random(SAMPLE_SEED + 1).sample(scored, n)
    budget = CallBudget(math.ceil(n / JUDGE_BATCH))
    budget.wrap(mv)
    pairs, failed, id_pairs = [], 0, []
    for i in range(0, n, JUDGE_BATCH):
        chunk = picked[i:i + JUDGE_BATCH]
        try:
            vals = _judge_batch(mv, channel, chunk)
        except Exception as e:
            failed += len(chunk)
            print("评审批次失败：%s" % type(e).__name__, file=sys.stderr)
            continue
        for s, v in zip(chunk, vals):
            if v is not None:
                pairs.append((s["score"], v))
                id_pairs.append({"id": s["id"], "heuristic": s["score"], "judge": v})
            else:
                failed += 1
    h = [p[0] for p in pairs]
    j = [p[1] for p in pairs]
    return {"n": len(pairs), "failed": failed, "calls": budget.used,
            "pairs": id_pairs,
            "spearman": _spearman(h, j),
            "mean_heuristic": round(sum(h) / len(h), 1) if h else None,
            "mean_judge": round(sum(j) / len(j), 1) if j else None,
            "mae": round(sum(abs(a - b) for a, b in pairs) / len(pairs), 1) if pairs else None}


# ---------------------------------------------------------------------------
# scan 子命令
# ---------------------------------------------------------------------------
def cmd_scan(args):
    t0 = time.time()
    cards = load_cards()
    sampled = sample_cards(cards)
    scored = score_cards(sampled)
    avg = sum(s["score"] for s in scored) / len(scored) if scored else 0.0
    low_share = (sum(1 for s in scored if s["score"] < LOW_LINE) / float(len(scored))) if scored else 0.0
    metrics = {"library_total": len(cards), "sample_total": len(scored),
               "sample_rule": "conv 全部 + user 随机 %d（seed=%d）+ 其余层全部" % (USER_SAMPLE, SAMPLE_SEED),
               "low_line": LOW_LINE, "low_share_pct": round(low_share * 100, 1),
               "low_share_limit_pct": LOW_SHARE_OK * 100}
    metrics.update(aggregate(scored))
    judge = None
    if args.judge:
        judge = run_judge(scored, args.judge)
        metrics["judge"] = dict(judge or {}, ts=_now_iso())
    else:
        # 没有重新评审：沿用上一次的评审结果（带原始时间），免得重跑 scan 把它冲掉
        try:
            with open(os.path.join(RUN_DIR, "cardquality.json"), encoding="utf-8") as f:
                prev = (json.load(f).get("metrics") or {}).get("judge")
            if prev:
                metrics["judge"] = dict(prev, carried=True)
        except (OSError, ValueError):
            pass
    ok = low_share < LOW_SHARE_OK
    summary = "抽样 %d 张，平均 %.1f 分；低分卡(<40) 占 %.1f%%（线 15%%）%s" % (
        len(scored), avg, low_share * 100, "，达标" if ok else "，未达标")
    obj = {"name": "cardquality", "ts": _now_iso(), "ok": ok, "score": round(avg, 1), "summary": summary,
           "metrics": metrics, "items": _items_worst(scored, 50),
           "duration_ms": int((time.time() - t0) * 1000)}
    write_result(obj)
    print(summary)
    if judge:
        print("LLM 评审：n=%s spearman=%s mae=%s calls=%s" % (
            judge.get("n"), judge.get("spearman"), judge.get("mae"), judge.get("calls")))
    return 0


# ---------------------------------------------------------------------------
# A/B：新旧提炼提示词（ab 子命令）
# ---------------------------------------------------------------------------
NEW_CONV_SYSTEM = (
    "你是团队记忆系统的「记忆管理员」。下面是一段 AI 助手与用户的真实对话记录。只提炼「以后遇到同类问题，"
    "团队其他 AI 助手拿来就能用」的知识：可复用的结论、做法、原因、适用条件，以及具体参数（数字、文件路径、命令、版本、端口、配置项）。"
    "不要记录寒暄、一次性的问答、测试、闲聊，也不要记录对话本身的过程。\n"
    "只输出 JSON 数组，不要任何解释或代码块标记。每个条目格式：\n"
    '{"kind":"fact|decision|lesson|procedure|constraint|preference","title":"不超过30字，直接写结论"'
    '（如「Worker 租约 30 秒，轮询间隔 500 毫秒」），不要写成话题（如「关于 Worker 的讨论」）",'
    '"content":"40~200字的完整一段，按顺序写：在什么情况下 → 怎么做，或结论是什么 → 为什么 → 关键参数、命令、路径。'
    '脱离对话也能看懂，不写「如上」「这个」「用户问」「助手答」之类指代和流水账",'
    '"keywords":["3到6个关键词，尽量包含具体名词或命令"],'
    '"owner":"card:<编号>/team:<编号>/public"}\n'
    "质量要求（宁缺毋滥）：\n"
    "1. 禁止流水账：不复述「用户问了什么、助手怎么答」，不记录对话过程。\n"
    "2. 禁止空泛：「需要注意性能」「建议优化」「保持良好习惯」这类没有具体对象和参数的话不录。\n"
    "3. 禁止原文搬运：不大段照抄对话，要用自己的话概括成结论；代码或命令只保留关键的那一行。\n"
    "4. 每条只讲一件事；同一件事只写一条。\n"
    "5. 数字、路径、命令必须与对话原文一致，不编造对话里没有的内容。\n"
    "6. 没有可复用的知识就输出 []，这是正确答案，不要为了凑数硬写。提炼 0~5 条。\n"
    "每条还要正确填 owner 字段：按下面「记忆管理员启动文件」里的职责，写最相关的 card:<编号>/team:<编号>/public。"
    "对话是谁说的不等于知识归谁：和那张身份卡、那个团队的职责无关就不要绑给它。"
)

_REDACT = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{6,}"), lambda m: "sk-***"),
    (re.compile(r"gw_[A-Za-z0-9_]{6,}"), lambda m: "gw_***"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-.=]{6,}"), lambda m: "Bearer ***"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), lambda m: "<邮箱>"),
    (re.compile(r"1[3-9]\d{9}"), lambda m: "<手机号>"),
    (re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+"), lambda m: "C:\\Users\\<用户>"),
    (re.compile(r"[0-9a-f]{32,}"), lambda m: "<hex>"),
]


def redact(s):
    s = str(s or "")
    for rx, fn in _REDACT:
        s = rx.sub(fn, s)
    return s


def pick_conv_sources(mv, n=AB_SOURCES, days=14, max_per_team=2):
    """复刻记忆管理员的会话来源拼装（只读）：账本取最近的完整对话 → 首句/轮数 → 归属 → mv._conv_source。
    不走 _conversation_sources，因为那会写对话缓存文件。"""
    import memory_constellation as mc
    cfg = mv.get_config()
    min_chars = int(cfg.get("conv_min_chars", 80))
    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days)
    con = mc._gw()
    try:
        rows = con.execute(
            "SELECT t.team_id, t.conversation_id, t.l0_request_path, t.l0_reply_path, t.created_at FROM turn_ledger t "
            "JOIN teams m ON m.id = t.team_id WHERE t.final_status='complete' AND m.status='active' "
            "AND t.l0_request_path IS NOT NULL ORDER BY t.created_at DESC LIMIT 400").fetchall()
    finally:
        con.close()
    keys = ["team_id", "conversation_id", "l0_request_path", "l0_reply_path", "created_at"]
    captured, owners = mv._captured_cached()
    hidden = {k for k, m in mc._all_meta().items() if m.get("hidden")}
    picked, per_team, seen = [], {}, set()
    for row in rows:
        if len(picked) >= n:
            break
        r = dict(zip(keys, tuple(row)))
        if "conv:%s" % r["conversation_id"] in hidden:
            continue
        try:
            created = _dt.datetime.fromisoformat(str(r["created_at"]).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=_dt.timezone.utc)
            if created < cutoff:
                continue
        except ValueError:
            continue
        if per_team.get(r["team_id"], 0) >= max_per_team:
            continue
        turns = mv._turns_from_request(mv._read_l0_raw(r["l0_request_path"]))
        first = next((t for role, t in turns if role == "user"), None)
        if not first:
            continue
        fk = mv._sha(first)[:16]
        card0 = owners.get((r["team_id"], fk))
        card, gone = mv.resolve_card(card0)
        if gone:
            continue
        src = mv._conv_source(r, r["team_id"], card0, card, fk, str(r["created_at"])[:10], first, captured,
                              min_chars)
        if not src:
            continue
        bh = mv._sha(src["body"])            # 同一段对话可能被不同团队各拼一次，按正文去重
        if bh in seen:
            continue
        seen.add(bh)
        per_team[r["team_id"]] = per_team.get(r["team_id"], 0) + 1
        picked.append(src)
    return picked


def cmd_ab(args):
    t0 = time.time()
    mv = _load_mv()
    routes = mv._pick_routes(mv.get_config())
    if not routes:
        print("没有可用的提炼通道，中止", file=sys.stderr)
        return 1
    channel = routes[0]
    sources = pick_conv_sources(mv)
    if len(sources) < AB_SOURCES:
        print("只找到 %d 个合格来源（需要 %d 个）" % (len(sources), AB_SOURCES), file=sys.stderr)
    budget = CallBudget(AB_CALL_CAP)
    budget.wrap(mv)
    old_sys = mv._LLM_CONV_SYSTEM
    rows = []
    try:
        for idx, src in enumerate(sources, 1):
            rec = {"source": "S%02d" % idx, "source_hash": mv._sha(src["source_id"])[:10],
                   "title": redact(src["title"]), "body_chars": len(src["body"])}
            for label, system in (("old", old_sys), ("new", NEW_CONV_SYSTEM)):
                mv._LLM_CONV_SYSTEM = system
                err, entries, tc = None, [], time.time()
                try:
                    entries = mv.distill_llm(src, channel, roster=None, info={})
                except Exception as e:
                    err = "%s: %s" % (type(e).__name__, redact(str(e))[:160])
                finally:
                    mv._LLM_CONV_SYSTEM = old_sys
                items = []
                for e in entries or []:
                    sc = score_card(e)
                    items.append({"kind": e.get("kind"), "title": redact(e.get("title")),
                                  "content": redact(e.get("content")), "keywords": e.get("keywords") or [],
                                  "score": sc["score"], "reasons": sc["reasons"]})
                rec[label] = {"n": len(items), "items": items, "error": err,
                              "ms": int((time.time() - tc) * 1000)}
            rows.append(rec)
            print("%s: old=%d new=%d calls=%d" % (rec["source"], rec["old"]["n"], rec["new"]["n"], budget.used))
    finally:
        mv._LLM_CONV_SYSTEM = old_sys

    def summ(label):
        all_items = [it for r in rows for it in r[label]["items"]]
        sc = [it["score"] for it in all_items]
        return {"sources": len(rows), "items": len(all_items),
                "empty_sources": sum(1 for r in rows if r[label]["n"] == 0 and not r[label]["error"]),
                "errors": sum(1 for r in rows if r[label]["error"]),
                "avg_score": round(sum(sc) / len(sc), 1) if sc else None,
                "low_share_pct": round(100.0 * sum(1 for x in sc if x < LOW_LINE) / len(sc), 1) if sc else None}
    result = {"calls": budget.used, "old": summ("old"), "new": summ("new"),
              "ts": _now_iso(), "duration_ms": int((time.time() - t0) * 1000), "rows": rows,
              "note": "owner 字段未评测（不调用 librarian_roster，避免写启动文件）；来源为复刻拼装的近 14 天对话"}
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    with open(os.path.join(EVIDENCE_DIR, "ab.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    with open(os.path.join(EVIDENCE_DIR, "ab-readable.txt"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write("=== %s  来源%s  正文约 %d 字\n" % (r["source"], r["title"], r["body_chars"]))
            for label in ("old", "new"):
                f.write("--- %s 提示（%d 条，错误：%s）\n" % (label, r[label]["n"], r[label]["error"] or "无"))
                for it in r[label]["items"]:
                    f.write("  [%s|%.1f] %s\n      %s\n" % (it["kind"], it["score"], it["title"], it["content"]))
                    if it["reasons"]:
                        f.write("      原因：%s\n" % "；".join(it["reasons"]))
            f.write("\n")
    print("旧: %s" % json.dumps(result["old"], ensure_ascii=False))
    print("新: %s" % json.dumps(result["new"], ensure_ascii=False))
    return 0


NEW_CONV_SYSTEM_V2 = (
    "你是团队记忆系统的「记忆管理员」。下面是一段 AI 助手与用户的真实对话记录。只提炼「以后遇到同类问题，"
    "团队其他 AI 助手拿来就能用」的知识：可复用的结论、做法、原因、适用条件，以及具体参数。"
    "不要记录寒暄、一次性的问答、测试、闲聊，也不要记录对话本身的过程。\n"
    "只输出 JSON 数组，不要任何解释或代码块标记。每个条目格式：\n"
    '{"kind":"fact|decision|lesson|procedure|constraint|preference","title":"不超过30字，直接写结论，不写成话题",'
    '"content":"40~200字的完整一段，按顺序写：在什么情况下 → 怎么做，或结论是什么 → 为什么。",'
    '"keywords":["3到6个关键词，尽量包含具体名词或命令"],'
    '"owner":"card:<编号>/team:<编号>/public"}\n'
    "硬性要求：\n"
    "1. 关键数字、阈值、价格区间、百分比、版本号、路径、命令、端口、配置项一律原样保留，不得概括掉。"
    "例如对话里写「50%/30%/20%」「20至60元」「lease_seconds=30」，就必须照写，不能改成「一定比例」「合适价格」。\n"
    "2. 一个决策或规则一条卡，不要把几个具体决策合并成一条抽象原则。\n"
    "3. 标题直接写结论，不写「关于……的讨论」「……情况」这类话题标签。\n"
    "4. 禁止流水账（不复述问答过程）、禁止空泛话（没有具体对象和参数的建议不录）、禁止大段照抄原文。\n"
    "正例（只示范格式与详细程度，内容须来自本次对话）：\n"
    '{"kind":"decision","title":"竖版视频统一 9:16，每周固定 3 条","content":"情况：竖版短视频账号起步阶段。'
    '做法：主版统一 9:16，每周固定发 3 条，内容按 50%/30%/20% 分配给任务收益、实测故事和时效事件。'
    '原因：固定节奏便于观众形成预期，比例能让结果可对照。"}\n'
    "反例（不要这样写）：\n"
    '{"kind":"lesson","title":"内容要注意质量和节奏","content":"做内容时要注意质量，保持良好的节奏，效果会更好。"}'
    "（没有数字、没有条件、没有原因，是空话。）\n"
    "提炼 0~5 条；没有值得长期保存的知识就输出 []，这是正确答案，不要为了凑数硬写。不要编造对话里没有的内容。\n"
    "每条还要正确填 owner 字段：按下面「记忆管理员启动文件」里的职责，写最相关的 card:<编号>/team:<编号>/public。"
    "对话是谁说的不等于知识归谁：和那张身份卡、那个团队的职责无关就不要绑给它。"
)


def _nums(text):
    return set(re.findall(r"\d+(?:\.\d+)?%?", text or ""))


def cmd_ab2(args):
    """第二轮 A/B：旧提示（复用上一轮 ab.json 的同源输出，源不匹配才现跑）vs 新提示 v2。最多 14 次 LLM 调用。"""
    t0 = time.time()
    mv = _load_mv()
    routes = mv._pick_routes(mv.get_config())
    if not routes:
        print("没有可用的提炼通道，中止", file=sys.stderr)
        return 1
    channel = routes[0]
    with open(os.path.join(EVIDENCE_DIR, "ab.json"), encoding="utf-8") as f:
        prev_rows = json.load(f)["rows"]
    prev_by_hash = {r["source_hash"]: r for r in prev_rows}
    sources = pick_conv_sources(mv, n=10)
    budget = CallBudget(14)
    budget.wrap(mv)
    old_sys = mv._LLM_CONV_SYSTEM

    def run(src, system):
        mv._LLM_CONV_SYSTEM = system
        err, entries = None, []
        try:
            entries = mv.distill_llm(src, channel, roster=None, info={})
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, redact(str(e))[:160])
        finally:
            mv._LLM_CONV_SYSTEM = old_sys
        items = []
        for e in entries or []:
            sc = score_card(e)
            items.append({"kind": e.get("kind"), "title": redact(e.get("title")),
                          "content": redact(e.get("content")), "keywords": e.get("keywords") or [],
                          "score": sc["score"], "reasons": sc["reasons"]})
        return {"n": len(items), "items": items, "error": err}

    rows, reused, matched = [], 0, 0
    try:
        for idx, src in enumerate(sources, 1):
            h = mv._sha(src["source_id"])[:10]
            prev = prev_by_hash.get(h)
            rec = {"source": "T%02d" % idx, "source_hash": h, "title": redact(src["title"]),
                   "body_chars": len(src["body"]), "in_prev_run": prev is not None,
                   "prev_new_was_empty": bool(prev and prev["new"]["n"] == 0)}
            if prev:
                matched += 1
                reused += 1
                rec["old"] = prev["old"]
            else:
                rec["old"] = run(src, old_sys)
            rec["v2"] = run(src, NEW_CONV_SYSTEM_V2)
            rows.append(rec)
            print("%s: old=%d v2=%d calls=%d" % (rec["source"], rec["old"]["n"], rec["v2"]["n"], budget.used))
    finally:
        mv._LLM_CONV_SYSTEM = old_sys

    def summ(label):
        items = [it for r in rows for it in r[label]["items"]]
        sc = [it["score"] for it in items]
        return {"sources": len(rows), "items": len(items),
                "empty_sources": sum(1 for r in rows if r[label]["n"] == 0 and not r[label]["error"]),
                "errors": sum(1 for r in rows if r[label]["error"]),
                "avg_score": round(sum(sc) / len(sc), 1) if sc else None,
                "low_share_pct": round(100.0 * sum(1 for x in sc if x < LOW_LINE) / len(sc), 1) if sc else None}

    def num_recall():
        tot = keep = 0
        for r in rows:
            old_n, v2_n = set(), set()
            for it in r["old"]["items"]:
                old_n |= _nums(it["title"] + it["content"])
            for it in r["v2"]["items"]:
                v2_n |= _nums(it["title"] + it["content"])
            tot += len(old_n)
            keep += len(old_n & v2_n)
        return round(100.0 * keep / tot, 1) if tot else None

    old_s, v2_s = summ("old"), summ("v2")
    result = {"calls": budget.used, "reused_old_outputs": reused, "matched_prev_sources": matched,
              "old": old_s, "v2": v2_s, "number_recall_pct": num_recall(),
              "criteria": {"avg_score_gain_ge_3": (v2_s["avg_score"] or 0) - (old_s["avg_score"] or 0) >= 3,
                           "items_ge_90pct_old": v2_s["items"] >= 0.9 * old_s["items"],
                           "empty_sources_v2": v2_s["empty_sources"]},
              "ts": _now_iso(), "duration_ms": int((time.time() - t0) * 1000), "rows": rows,
              "note": "旧提示输出复用 ab.json（同源同模型，未重跑）；owner 未评测；"
                      "number_recall_pct 为旧提示输出中出现的数字在 v2 输出中仍出现的比例"}
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    with open(os.path.join(EVIDENCE_DIR, "ab-v2.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    with open(os.path.join(EVIDENCE_DIR, "ab-v2-readable.txt"), "w", encoding="utf-8") as f:
        for r in rows:
            f.write("=== %s  来源%s  正文约 %d 字  上轮新版为空:%s\n"
                    % (r["source"], r["title"], r["body_chars"], r["prev_new_was_empty"]))
            for label in ("old", "v2"):
                f.write("--- %s（%d 条，错误：%s）\n" % (label, r[label]["n"], r[label]["error"] or "无"))
                for it in r[label]["items"]:
                    f.write("  [%s|%.1f] %s\n      %s\n" % (it["kind"], it["score"], it["title"], it["content"]))
            f.write("\n")
    print("旧: %s" % json.dumps(old_s, ensure_ascii=False))
    print("v2: %s" % json.dumps(v2_s, ensure_ascii=False))
    print("数字保留率: %s 标准: %s" % (result["number_recall_pct"],
                                      json.dumps(result["criteria"], ensure_ascii=False)))
    return 0



def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows 控制台默认 GBK，中文会乱码
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="知识卡质量评分")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scan", help="按层抽样打分，写 run/quality/cardquality.json")
    sc.add_argument("--judge", type=int, default=0, help="LLM 评审抽检张数（0 关闭，最多 20）")
    sub.add_parser("ab", help="新旧提示词 A/B（最多 16 次 LLM 调用）")
    sub.add_parser("ab2", help="第二轮 A/B：旧 vs 新 v2（最多 14 次）")
    args = ap.parse_args(argv)
    if args.cmd == "scan":
        return cmd_scan(args)
    if args.cmd == "ab2":
        return cmd_ab2(args)
    return cmd_ab(args)


if __name__ == "__main__":
    sys.exit(main())
