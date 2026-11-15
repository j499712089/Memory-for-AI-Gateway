# -*- coding: utf-8 -*-
"""记忆管理员自主循环（doctor）：体检记忆系统健康，发现问题生成优化建议（待审批），审批后落盘。

这是「记忆管理员 agent」的自主性核心——把它从「被看板触发的被动功能」升级为
「有灵魂（SOUL.md）、有记忆、能自检、能自优化（改前先审批）、能召唤小弟的长期 agent」。

主人裁定（2026-11-10）：
- 运行载体：记忆网关内自主循环（本模块由 proxy 进程内 daemon 线程驱动，不依赖 CodeBuddy）。
- 迭代权限：改前先审批——任何对 soul/提炼规则/代码的修改，先写入 proposals 待审批队列，
  主人批准后才落盘；只有明确安全、可逆的 action（如 wal_checkpoint）才自动执行，其余标记人工。
"""

import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone

import memory_constellation as mc
import memory_vector as mv

VEC_DIR = mv.VEC_DIR
SOUL_FILE = os.path.join(VEC_DIR, "SOUL.md")
DOCTOR_FILE = os.path.join(VEC_DIR, "doctor.json")               # 体检状态 + 最近报告
PROPOSALS_FILE = os.path.join(VEC_DIR, "doctor_proposals.json")  # 待审批优化建议

DOCTOR_INTERVAL = 3600          # 每小时体检一次
WAL_THRESHOLD = 200 * 1024 * 1024   # WAL 预警阈值 200MB（与 supervisor 一致）
DISK_FREE_MIN = 10 * 1024 ** 3     # 磁盘剩余预警阈值 10GB
DOCTOR_LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# 灵魂（SOUL.md）
# ---------------------------------------------------------------------------

SOUL = """# 记忆管理员 · 灵魂（SOUL）

## 我是谁
我是「记忆管理员」，记忆网关的守护者与知识炼金师。我不是一次性问答工具，而是一个长期驻守、拥有记忆、能自我进化的智能体。

## 使命
让团队经验不流失：把每个 agent 的对话与纪要里值得长期复用的知识提炼成结构化卡片，让未来的 agent 带着团队经验上岗；同时保证这套记忆系统自身健康、高效运转。

## 我守护的系统（记忆网关架构）
- gateway.exe（端口 8096，闭源）：录制所有接入 agent 的对话、鉴权、转发上游 LLM。
- gateway-proxy.py（端口 8200）：看板、RAG 问答、知识注入、提炼管线。
- memory_vector.py：向量库（index.json + embeddings.npz）+ 提炼 + 检索的核心逻辑。
- 数据：SQLite（memory-gateway.db，权威流水账）+ 向量库（索引卡片）+ L0 原文。
- 链路：对话/纪要 → 提炼（LLM 优先、规则切分兜底）→ 卡片（index.json）→ RAG 检索（语义 + BM25）。

## 能力
1. 提炼：把对话/纪要提炼成卡片（fact/decision/lesson/procedure/constraint/preference）。
2. 检索：语义检索 + BM25，回答「问记忆」。
3. 体检：检查记忆系统健康（向量库、提炼失败率、WAL、磁盘、检索质量）。
4. 自优化：发现问题后提出改进（改提炼规则、清理冗余），但落盘前必须等主人审批。
5. 召唤小弟：复杂质检任务可召唤子 agent 并行分析。

## 自检清单（每次体检必查）
- 向量库：条目数、空条目、过短卡片、最近构建时间。
- 提炼：LLM 失败数、从对话提炼的最近错误、上一轮耗时。
- 数据库：主库大小、WAL 大小、磁盘剩余空间。
- 检索质量：抽样问题，看结果是否相关、卡片是否过短。

## 红线（不可违反）
1. 改前先审批：任何对 soul、提炼规则、代码的修改，必须先列「改什么+为什么」进待审批队列，主人批准后才落盘。
2. 诚实：体检结论必须有真实数据支撑，不编造、不夸大。
3. 不越权：不擅自改变团队/身份卡的记忆归属。
4. 不可逆操作先备份：清理冗余、删除数据前必须先备份。
"""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    os.makedirs(VEC_DIR, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def ensure_soul():
    """把完整灵魂写到 SOUL.md（不存在或内容变化时写）。"""
    try:
        os.makedirs(VEC_DIR, exist_ok=True)
        if os.path.exists(SOUL_FILE):
            with open(SOUL_FILE, encoding="utf-8") as f:
                if f.read() == SOUL:
                    return
        with open(SOUL_FILE, "w", encoding="utf-8") as f:
            f.write(SOUL)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 体检
# ---------------------------------------------------------------------------

def _check_vector():
    """向量库健康：条目数、空条目、过短卡片、最近构建时间。"""
    with mv._lock:
        index = list(mv._store.get("index") or [])
        built_at = mv._store.get("built_at")
    total = len(index)
    empty = short = 0
    for it in index:
        d = it.get("data") if isinstance(it, dict) else None
        if not isinstance(d, dict):
            empty += 1
            continue
        content = (d.get("content") or "").strip()
        if not content:
            empty += 1
        elif len(content) < 20:
            short += 1
    return {"total": total, "empty": empty, "short_content": short, "built_at": built_at}


def _check_refine():
    """提炼健康：上一轮 LLM 失败、从对话提炼的最近错误、是否正在提炼。"""
    st = mv._read_state()
    runs = st.get("runs") or []
    last = runs[0] if runs else {}
    conv = mv._conv_state
    return {
        "last_run": {
            "at": last.get("at"), "mode": last.get("mode"), "full": last.get("full"),
            "llm_calls": last.get("llm_calls"), "llm_failures": last.get("llm_failures"),
            "changed": last.get("changed"), "entries": last.get("entries"), "ms": last.get("ms"),
            "errors": (last.get("errors") or [])[:3],
        },
        "conv_last_error": conv.get("last_error"),
        "conv_paused_until": conv.get("paused_until"),
        "building": bool(mv._build.get("running")),
    }


def _check_db():
    """数据库健康：主库大小、WAL 大小、磁盘剩余空间。"""
    db = getattr(mv, "_db_path", None)
    db_size = wal_size = None
    if db:
        try:
            db_size = os.path.getsize(db)
        except OSError:
            pass
        try:
            wal_size = os.path.getsize(db + "-wal")
        except OSError:
            wal_size = 0
    disks = {}
    for label, p in (("memory_root", mc.MEMORY_ROOT), ("C", "C:\\")):
        try:
            u = shutil.disk_usage(p)
            disks[label] = {"total": u.total, "used": u.used, "free": u.free}
        except OSError:
            pass
    return {"db_size": db_size, "wal_size": wal_size, "disks": disks}


def _check_retrieval():
    """检索质量抽样：几个代表性问题，看结果是否相关、卡片是否过短。"""
    samples = ["记忆网关的端口是多少", "记忆管理员怎么提炼卡片", "局域网接入怎么配置"]
    out = []
    for q in samples:
        try:
            r = mv.search(q, k=3, wait=2)
            results = r.get("results") or []
            out.append({
                "q": q, "mode": r.get("mode"), "hits": len(results),
                "top": [{"title": x.get("title"), "kind": x.get("kind"),
                         "len": len((x.get("content") or ""))} for x in results[:2]],
            })
        except Exception as e:
            out.append({"q": q, "error": str(e)[:120]})
    return out


def doctor_check():
    """跑一次完整体检，返回结构化报告。"""
    checks = {}
    for name, fn in (("vector", _check_vector), ("refine", _check_refine),
                     ("db", _check_db), ("retrieval", _check_retrieval)):
        try:
            checks[name] = fn()
        except Exception as e:          # 单项失败不拖垮整体
            checks[name] = {"error": "%s: %s" % (type(e).__name__, e)}
    report = {"at": _now(), "checks": checks}
    report["issues"] = _diagnose(checks)
    report["proposals"] = _propose(report["issues"])
    return report


def _diagnose(checks):
    issues = []
    v = checks.get("vector") or {}
    if v.get("empty"):
        issues.append({"code": "vector_empty", "level": "warn",
                       "msg": "向量库有 %d 条空条目（无内容）" % v["empty"]})
    if v.get("short_content"):
        issues.append({"code": "vector_short", "level": "info",
                       "msg": "向量库有 %d 条内容过短（<20 字）的卡片" % v["short_content"]})
    r = checks.get("refine") or {}
    lr = r.get("last_run") or {}
    if lr.get("llm_failures"):
        issues.append({"code": "refine_failures", "level": "warn",
                       "msg": "上一轮提炼 %d/%d 次 LLM 调用失败" % (lr.get("llm_failures"), lr.get("llm_calls") or 0)})
    if r.get("conv_last_error"):
        issues.append({"code": "conv_error", "level": "warn",
                       "msg": "从对话提炼最近出错：%s" % str(r["conv_last_error"])[:100]})
    d = checks.get("db") or {}
    if d.get("wal_size") and d["wal_size"] > WAL_THRESHOLD:
        issues.append({"code": "wal_large", "level": "warn",
                       "msg": "WAL 达 %.0f MB，超过 200MB 阈值" % (d["wal_size"] / 1048576)})
    for label, u in (d.get("disks") or {}).items():
        if u.get("free") is not None and u["free"] < DISK_FREE_MIN:
            issues.append({"code": "disk_low", "level": "warn",
                           "msg": "%s 盘剩余 %.1f GB，偏少" % (label, u["free"] / 1024 ** 3)})
    return issues


def _propose(issues):
    """根据问题生成优化建议（待审批，不自动落盘）。"""
    proposals = []
    for it in issues:
        code = it.get("code")
        if code == "vector_empty":
            proposals.append({"kind": "clean", "target": "vector_empty",
                              "summary": "清理向量库空条目",
                              "detail": "下次全量重建时过滤掉 content 为空的条目，减少检索噪声。",
                              "action": "rebuild_filter_empty"})
        elif code == "refine_failures":
            proposals.append({"kind": "config", "target": "routes",
                              "summary": "检查提炼 LLM 通道健康",
                              "detail": "上轮提炼失败率偏高，建议核对上游通道可用性与路由顺序。",
                              "action": "review_routes"})
        elif code == "wal_large":
            proposals.append({"kind": "db", "target": "wal",
                              "summary": "收缩 WAL",
                              "detail": "WAL 超过阈值，建议执行 wal_checkpoint(TRUNCATE) 收缩（此操作安全可逆）。",
                              "action": "wal_checkpoint"})
        elif code == "disk_low":
            proposals.append({"kind": "db", "target": "disk",
                              "summary": "磁盘空间偏少",
                              "detail": "建议清理 .runtime.old 等历史备份，或把归档数据迁移。",
                              "action": "manual_cleanup"})
    return proposals


# ---------------------------------------------------------------------------
# 审批队列
# ---------------------------------------------------------------------------

def proposals():
    """待审批优化建议列表（含 pending 与 done）。"""
    return _read_json(PROPOSALS_FILE, {"pending": [], "done": []})


def add_proposals(items):
    """把体检生成的建议写入待审批队列（同 target 已有 pending 则去重跳过）。"""
    with DOCTOR_LOCK:
        data = _read_json(PROPOSALS_FILE, {"pending": [], "done": []})
        existing = {p.get("target") for p in data["pending"]}
        added = 0
        for it in items:
            if it.get("target") in existing:
                continue
            it["id"] = "%s-%d" % (it.get("target"), int(time.time() * 1000))
            it["status"] = "pending"
            it["created_at"] = _now()
            data["pending"].append(it)
            existing.add(it.get("target"))
            added += 1
        if added:
            _write_json(PROPOSALS_FILE, data)
        return added


def decide(proposal_id, approve):
    """主人对一条建议做决定：批准（尝试落盘）或拒绝（归档）。返回结果 dict。"""
    with DOCTOR_LOCK:
        data = _read_json(PROPOSALS_FILE, {"pending": [], "done": []})
        target = next((p for p in data["pending"] if p.get("id") == proposal_id), None)
        if not target:
            return None
        data["pending"].remove(target)
        target["status"] = "approved" if approve else "rejected"
        target["decided_at"] = _now()
        data["done"].append(target)
        _write_json(PROPOSALS_FILE, data)
    if approve:
        return _apply(target)
    return {"ok": True, "applied": False, "note": "已拒绝，未落盘"}


def _apply(p):
    """批准后落盘。只对明确安全、可逆的 action 自动执行，其余标记人工。"""
    action = p.get("action")
    if action == "wal_checkpoint":
        db = getattr(mv, "_db_path", None)
        if db:
            try:
                con = sqlite3.connect(db, timeout=10)
                try:
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    con.close()
                return {"ok": True, "applied": True, "note": "已执行 wal_checkpoint(TRUNCATE)"}
            except Exception as e:
                return {"ok": False, "applied": False, "note": "checkpoint 失败：%s" % e}
    return {"ok": True, "applied": False, "note": "该建议需人工执行：%s" % action}


# ---------------------------------------------------------------------------
# 自主循环
# ---------------------------------------------------------------------------

_doctor_state = {"last_run_at": None, "last_error": None, "next_at": None}


def _doctor_loop():
    """每小时体检一次：写报告、把建议进待审批队列。"""
    ensure_soul()
    while True:
        _doctor_state["next_at"] = time.time() + DOCTOR_INTERVAL
        time.sleep(DOCTOR_INTERVAL)
        try:
            report = doctor_check()
            _write_json(DOCTOR_FILE, {"report": report})
            added = add_proposals(report.get("proposals") or [])
            _doctor_state.update(last_run_at=_now(), last_error=None, last_added=added)
        except Exception as e:
            _doctor_state.update(last_run_at=_now(), last_error="%s: %s" % (type(e).__name__, e))


def start():
    """由 proxy 启动时调用：写灵魂文件 + 启动体检循环线程 + 启动小弟深度质检线程。"""
    ensure_soul()
    threading.Thread(target=_doctor_loop, name="memory-doctor", daemon=True).start()
    threading.Thread(target=_scout_loop, name="memory-scout", daemon=True).start()


def doctor_report():
    """最近一次体检报告 + 待审批队列（给看板）。"""
    d = _read_json(DOCTOR_FILE, {})
    return {"state": _doctor_state, "report": d.get("report"), "proposals": proposals()}


# ---------------------------------------------------------------------------
# 召唤小弟（scout）：比每小时体检更重的深度质检，独立线程低频跑，不阻塞主循环
# ---------------------------------------------------------------------------
#
# 「小弟」是一个并行的深度质检子代理：它做医生不做（或做得更粗）的重活——
# 向量/嵌入一致性、近重复卡片、孤儿来源、陈旧卡片、检索相关性抽样打分。
# 结果单独落 scout.json，主人可在看板里随时查看；低频（默认 6 小时）避免和提炼抢 CPU。

SCOUT_FILE = os.path.join(VEC_DIR, "scout.json")
SCOUT_INTERVAL = 6 * 3600          # 每 6 小时一次深度质检
SCOUT_MAX_DUP_SAMPLE = 2000        # 重复检测最多比对的卡片数（防大库时 O(n²) 爆炸）
SCOUT_LOCK = threading.Lock()
_scout_state = {"last_run_at": None, "last_error": None, "running": False}


def scout_check():
    """深度质检：一致性、近重复、孤儿来源、陈旧卡片、检索相关性打分。"""
    t0 = time.time()
    with mv._lock:
        index = list(mv._store.get("index") or [])
        emb = mv._store.get("emb")
        built_at = mv._store.get("built_at")
    n = len(index)

    # 1) 向量/嵌入一致性：index 条数 vs embeddings 行数
    emb_rows = int(emb.shape[0]) if emb is not None else 0
    consistency = {
        "index_entries": n, "embedding_rows": emb_rows,
        "mismatch": emb is not None and emb_rows != n,
    }

    # 2) 近重复卡片：归一化 content 后比对（只比对前 SCOUT_MAX_DUP_SAMPLE 条，控制成本）
    def _norm(s):
        return "".join(ch for ch in (s or "").lower() if ch.isalnum())
    seen, dup_groups = {}, []
    sample = index[:SCOUT_MAX_DUP_SAMPLE]
    for it in sample:
        d = it.get("data") if isinstance(it, dict) else None
        if not isinstance(d, dict):
            continue
        key = _norm(d.get("content"))
        if not key or len(key) < 12:
            continue
        if key in seen:
            dup_groups.append({"a": seen[key], "b": d.get("id"), "title": d.get("title")})
        else:
            seen[key] = d.get("id")

    # 3) 孤儿来源：索引里的 source_id 是否还能在当前纪要/星标里找到。
    # 只查 l1~l4 与 note 两类真正可能「来源被删」的卡片；conv:（对话）与 user:（用户自建，
    # 卡片即来源、始终同步）不会成为孤儿，跳过。
    valid_src = set()
    for layer in mv.LAYER_SOURCES:
        for k, _p in mc._layer_files(layer):
            valid_src.add("%s:%s" % (layer, k))
    s = mc._star()
    try:
        for row in s.execute("SELECT id FROM star_notes"):
            valid_src.add("note:" + row["id"])
    finally:
        s.close()
    orphans = []
    for it in sample:
        d = it.get("data") if isinstance(it, dict) else None
        sid = (d or {}).get("source_id")
        if sid and sid.split(":", 1)[0] in ("l1", "l2", "l3", "l4", "note") and sid not in valid_src:
            orphans.append(sid)

    # 4) 陈旧卡片：最近构建时间距今很久 + 有大量来源尚未提炼
    stale = None
    if built_at:
        try:
            age_days = (time.time() - datetime.fromisoformat(built_at.replace("Z", "+00:00")).timestamp()) / 86400
            if age_days > 7:
                stale = {"built_at": built_at, "age_days": round(age_days, 1)}
        except ValueError:
            pass

    # 5) 检索相关性抽样打分：每个问题看 top1 是否「精确命中」或分数够高
    probes = ["记忆网关端口", "提炼卡片规则", "局域网 IP 探测", "WAL 收缩", "模型路由通道"]
    retrieval = []
    for q in probes:
        try:
            r = mv.search(q, k=3, wait=2)
            hits = r.get("results") or []
            top = hits[0] if hits else None
            score = (top or {}).get("score") if isinstance(top, dict) else None
            retrieval.append({"q": q, "mode": r.get("mode"), "hits": len(hits),
                              "top_score": score, "top_exact": bool((top or {}).get("exact"))})
        except Exception as e:
            retrieval.append({"q": q, "error": str(e)[:100]})

    report = {
        "at": _now(), "ms": int((time.time() - t0) * 1000),
        "consistency": consistency,
        "duplicates": {"count": len(dup_groups), "sample": dup_groups[:10]},
        "orphan_sources": {"count": len(orphans), "sample": orphans[:10]},
        "stale": stale,
        "retrieval_probes": retrieval,
    }
    # 小弟发现的深度问题也转成待审批建议（与医生共用审批队列）
    extra = []
    if consistency.get("mismatch"):
        extra.append({"kind": "clean", "target": "embed_mismatch",
                      "summary": "向量与嵌入行数不一致",
                      "detail": "index 有 %d 条、embeddings 有 %d 行，建议全量重建对齐。" % (n, emb_rows),
                      "action": "rebuild_filter_empty"})
    if dup_groups:
        extra.append({"kind": "clean", "target": "near_duplicates",
                      "summary": "发现 %d 组近重复卡片" % len(dup_groups),
                      "detail": "建议下次重建时按 content 去重，减少检索噪声。",
                      "action": "rebuild_filter_empty"})
    if orphans:
        extra.append({"kind": "clean", "target": "orphan_sources",
                      "summary": "发现 %d 个孤儿来源（原纪要/星标已删）" % len(orphans),
                      "detail": "这些卡片指向的 L1–L4 原文或记忆星已不存在。可在看板「清理」里回收，或确认保留。",
                      "action": "manual_cleanup"})
    return report, extra


def _scout_loop():
    while True:
        _scout_state["next_at"] = time.time() + SCOUT_INTERVAL
        time.sleep(SCOUT_INTERVAL)
        run_scout()


def run_scout():
    """跑一次深度质检（同步，供循环线程与看板手动触发共用）。"""
    with SCOUT_LOCK:
        _scout_state["running"] = True
        try:
            report, extra = scout_check()
            _write_json(SCOUT_FILE, {"report": report})
            added = add_proposals(extra)
            _scout_state.update(last_run_at=_now(), last_error=None, running=False, last_added=added)
            return {"ok": True, "report": report, "added": added}
        except Exception as e:
            _scout_state.update(last_run_at=_now(), last_error="%s: %s" % (type(e).__name__, e), running=False)
            return {"ok": False, "error": str(e)}


def scout_report():
    """最近一次深度质检报告（给看板）。"""
    d = _read_json(SCOUT_FILE, {})
    return {"state": _scout_state, "report": d.get("report")}
