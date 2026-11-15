# -*- coding: utf-8 -*-
"""记忆管理员对话台（memory chat console）。

把「问记忆」从单发 RAG 升级成持久的上下文对话窗口：
- 多轮会话持久化（chat_sessions.json），每轮带最近历史进上下文，刷新/重启不丢。
- 三种模式：问记忆（rag）/ 深度分析（deep）/ 体检诊断（doctor）。
- 结构回复：正文 + 关键点/区块 + 引用来源 + 元信息。
- 技能调用：斜杠命令或按钮触发体检/质检/清理/提炼/重建/待审批。
- 任务看板：待办/进行中/完成 三列，从待审批建议 + 提炼状态 + 清理扫描拼出来。

安全边界：只读 memory_vector / memory_doctor / memory_constellation 的既有函数，
不改写记忆库；改前先审批的约定不变（技能里的清理/重建仍走各自原有审批/确认流程）。
"""

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone

import memory_constellation as mc
import memory_doctor as md
import memory_vector as mv
import skill_registry as sr

CHAT_FILE = os.path.join(mv.VEC_DIR, "chat_sessions.json")
MAX_HISTORY = 16        # 每轮带多少条历史消息进上下文
MAX_MSGS = 200          # 单会话最多保留消息数（超出裁旧）
MAX_TEXT = 4000         # 单条消息存/带进上下文的字符上限
LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# 模式定义
# ---------------------------------------------------------------------------

MODES = {
    "rag": {
        "name": "问记忆", "desc": "语义检索记忆，依据片段作答，标注来源",
        "system": "你是团队记忆系统的检索助手。只根据给出的记忆片段回答问题，用中文，简洁、直接。"
                  "回答时引用到的句子后标注来源编号，如 [1]、[2]；片段里没有答案就直说「记忆里没有找到」，不要编造。"
                  "如果用户的问题和前面几轮相关，结合上下文回答。",
        "k": 6,
    },
    "deep": {
        "name": "深度分析", "desc": "多源检索 + 综合归纳，给出结论、依据、待确认项",
        "system": "你是团队记忆系统的深度分析助手。只根据给出的记忆片段分析，用中文。输出结构：\n"
                  "1)【结论】一两句直接回答；\n2)【依据】分点列出支撑的记忆片段（标来源编号）；\n"
                  "3)【待确认】记忆里没覆盖到、需要进一步核实的问题。\n"
                  "片段里没有答案就直说，不要编造。结合前面几轮上下文。",
        "k": 12,
    },
    "doctor": {
        "name": "体检诊断", "desc": "跑一遍记忆系统体检，输出健康报告",
        "system": "",
        "k": 0,
    },
}

# ---------------------------------------------------------------------------
# 技能（可被斜杠命令 / 按钮调用）
# ---------------------------------------------------------------------------

SKILLS = [
    {"id": "doctor", "name": "体检", "cmd": "/doctor", "desc": "跑一次记忆系统四项体检"},
    {"id": "scout", "name": "小弟质检", "cmd": "/scout", "desc": "深度质检：一致性/重复/孤儿/检索"},
    {"id": "clean", "name": "清理扫描", "cmd": "/clean", "desc": "扫描无效记忆（可移入回收区）"},
    {"id": "build", "name": "增量提炼", "cmd": "/build", "desc": "增量提炼有改动的记忆"},
    {"id": "proposals", "name": "待审批", "cmd": "/proposals", "desc": "查看待审批优化建议"},
    {"id": "skills", "name": "查技能", "cmd": "/skills", "desc": "按关键词查本机公共技能库"},
    {"id": "skill", "name": "调用技能", "cmd": "/skill", "desc": "按名称调用技能库里的一个技能（加载其规则）", "arg": True},
    {"id": "sessions", "name": "会话", "cmd": "/sessions", "desc": "列出已存的对话会话"},
    {"id": "help", "name": "帮助", "cmd": "/help", "desc": "显示可用模式与技能"},
]

_SKILL_MAP = {s["id"]: s for s in SKILLS}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read():
    try:
        with open(CHAT_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("sessions"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"sessions": []}


def _write(d):
    os.makedirs(mv.VEC_DIR, exist_ok=True)
    with open(CHAT_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(CHAT_FILE + ".tmp", CHAT_FILE)


def _clip(s, n=MAX_TEXT):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _find(d, sid):
    return next((s for s in d["sessions"] if s.get("id") == sid), None)


def _ensure_session(d, sid):
    s = _find(d, sid)
    if s:
        return s
    s = {"id": sid, "title": "新会话", "created_at": _now(), "updated_at": _now(), "messages": []}
    d["sessions"].insert(0, s)
    return s


def _trim(s):
    if len(s["messages"]) > MAX_MSGS:
        s["messages"] = s["messages"][-MAX_MSGS:]


def _suggest_title(q):
    t = _clip(q, 24).split("\n")[0]
    return t if t else "新会话"


def _history_messages(s, n=MAX_HISTORY):
    """最近 n 条消息 → LLM 的 messages 列表（纯文本，截断）。"""
    out = []
    for m in s["messages"][-n:]:
        if m.get("role") in ("user", "assistant") and m.get("text"):
            out.append({"role": m["role"], "content": _clip(m["text"], MAX_TEXT)})
    return out


def _routes():
    try:
        return mv._pick_routes(mv.get_config())
    except Exception:
        return []


def _llm(messages, max_tokens=900, timeout=60):
    """按路由顺序调 LLM，返回 (text, channel) 或 (None, None)。"""
    for channel in _routes():
        try:
            return mv.chat(channel, messages, max_tokens=max_tokens, timeout=timeout), channel
        except Exception:
            continue
    return None, None


def _source_block(x, i):
    return "[%d] (%s · %s「%s」) %s：%s" % (i + 1, x.get("kind_name"), (x.get("layer") or "").upper(),
                                            x.get("source_title"), x.get("title"), x.get("content"))


# ---------------------------------------------------------------------------
# 模式处理
# ---------------------------------------------------------------------------

def _answer_rag(s, q):
    mode = MODES["rag"]
    r = mv.search(q, k=mode["k"], wait=3)
    ctx = r["results"]
    if not ctx:
        return {"kind": "answer", "text": "记忆里没有找到相关内容。", "sources": [],
                "retrieval_mode": r.get("mode"), "used_llm": None}
    blocks = "\n\n".join(_source_block(x, i) for i, x in enumerate(ctx))
    hist = _history_messages(s)
    msgs = [{"role": "system", "content": mode["system"]}] + hist + [
        {"role": "user", "content": "记忆片段：\n%s\n\n问题：%s" % (blocks, q)}]
    text, ch = _llm(msgs)
    no_llm = text is None
    if no_llm:
        text = "没有可用的 LLM 通道，只给出检索到的记忆片段（下面来源）。"
    return {"kind": "answer", "text": text, "sources": ctx, "retrieval_mode": r.get("mode"),
            "used_llm": {"name": ch["name"], "model": ch["model"]} if ch else None,
            "no_llm": no_llm}


def _answer_deep(s, q):
    mode = MODES["deep"]
    r = mv.search(q, k=mode["k"], wait=3)
    ctx = r["results"]
    if not ctx:
        return {"kind": "answer", "text": "记忆里没有找到相关内容，无法分析。", "sources": [],
                "retrieval_mode": r.get("mode"), "used_llm": None}
    blocks = "\n\n".join(_source_block(x, i) for i, x in enumerate(ctx))
    hist = _history_messages(s)
    msgs = [{"role": "system", "content": mode["system"]}] + hist + [
        {"role": "user", "content": "记忆片段：\n%s\n\n问题：%s" % (blocks, q)}]
    text, ch = _llm(msgs, max_tokens=1200)
    if text is None:
        text = "没有可用的 LLM 通道，只能给出检索到的记忆片段（下面来源）。"
    return {"kind": "answer", "text": text, "sources": ctx, "retrieval_mode": r.get("mode"),
            "used_llm": {"name": ch["name"], "model": ch["model"]} if ch else None}


def _answer_doctor(s, q):
    """体检诊断：确定性跑体检 + 小弟报告，组装成结构区块（不依赖 LLM）。"""
    rep = md.doctor_check()
    checks = rep.get("checks") or {}
    issues = rep.get("issues") or []
    v = checks.get("vector") or {}
    d = checks.get("db") or {}
    rf = checks.get("refine") or {}
    sections = []
    sections.append({"title": "向量库",
                     "body": "%s 条 · 空条目 %s · 过短 %s · 构建于 %s" % (
                         v.get("total", "—"), v.get("empty", "—"), v.get("short_content", "—"),
                         v.get("built_at") or "—")})
    disks = " · ".join("%s 剩 %.0fGB" % (k, u["free"] / 1024 ** 3) for k, u in (d.get("disks") or {}).items()) or "—"
    sections.append({"title": "数据库", "body": "主库 %s · WAL %s · %s" % (
        _mb(d.get("db_size")), _mb(d.get("wal_size")), disks)})
    lr = rf.get("last_run") or {}
    sections.append({"title": "提炼", "body": "%s · LLM 失败 %s · 对话错误 %s" % (
        ("进行中" if rf.get("building") else (lr.get("at") or "尚未运行")),
        lr.get("llm_failures", 0), "有" if rf.get("conv_last_error") else "无")})
    scout = md.scout_report().get("report") or {}
    if scout:
        c = scout.get("consistency") or {}
        sections.append({"title": "小弟质检", "body": "一致性 %s · 近重复 %s 组 · 孤儿来源 %s 个 · 检索探针 %s 个" % (
            ("不一致，需重建" if c.get("mismatch") else "正常"),
            (scout.get("duplicates") or {}).get("count", 0),
            (scout.get("orphan_sources") or {}).get("count", 0),
            len(scout.get("retrieval_probes") or []))})
    if issues:
        text = "体检发现 %d 个问题：\n" % len(issues) + "\n".join("- %s" % i["msg"] for i in issues)
    else:
        text = "记忆系统体检正常，没有发现需要处理的问题。"
    return {"kind": "report", "text": text, "sections": sections, "issues": issues, "sources": []}


def _mb(n):
    if not n:
        return "—"
    return "%.1fMB" % (n / 1048576) if n < 1024 ** 3 else "%.2fGB" % (n / 1024 ** 3)


# ---------------------------------------------------------------------------
# 技能处理
# ---------------------------------------------------------------------------

def _run_skill(skill_id, arg):
    """执行技能，返回结构化结果 (text, sections, kind)。"""
    if skill_id == "doctor":
        rep = md.doctor_check()
        return _doctor_to_text(rep), _doctor_sections(rep), "report"
    if skill_id == "scout":
        r = md.run_scout()
        rep = r.get("report") or {}
        sec = [{"title": "深度质检", "body": "一致性 %s · 近重复 %s · 孤儿 %s · 新增建议 %s" % (
            "不一致" if (rep.get("consistency") or {}).get("mismatch") else "正常",
            (rep.get("duplicates") or {}).get("count", 0),
            (rep.get("orphan_sources") or {}).get("count", 0),
            r.get("added", 0))}]
        return ("小弟质检完成，新增 %d 条优化建议。" % r.get("added", 0)) if r.get("ok") else "质检失败：%s" % r.get("error"), sec, "report"
    if skill_id == "clean":
        d = mc.cleanup_scan()
        body = "发现 %d 条无效记忆：%s" % (d.get("count", 0),
            " · ".join("%s %s" % (k, v) for k, v in (d.get("by_reason") or {}).items()) or "无")
        return body, [{"title": "清理扫描", "body": body}], "report"
    if skill_id == "build":
        mv.build_async(mv.get_config()["mode"], False, conv_now=False)
        return "已触发增量提炼（后台运行，看「管理员」页或再次体检查看进度）。", [], "skill"
    if skill_id == "proposals":
        pend = md.proposals().get("pending", [])
        if not pend:
            return "当前没有待审批的优化建议。", [], "report"
        sec = [{"title": "待审批 %d 条" % len(pend), "body": "\n".join(
            "- %s（%s）" % (p["summary"], p.get("action") or "") for p in pend)}]
        return "有 %d 条优化建议待你审批（在「管理员」页自检面板处理）。" % len(pend), sec, "report"
    if skill_id == "skills":
        q = arg.strip()
        if not q:
            n = len(sr.list_skills())
            return "公共技能库共 %d 个技能。输入 /skills <关键词> 按关键词查（如 /skills 八字），或 /library 打开技能库管理页（导入 / 查看 / 能力列表）。" % n, [], "skill"
        hits = sr.match(q, top=5)
        if not hits:
            return "没有命中「%s」的技能，换个关键词试试（/skills 看用法）。" % q, [], "report"
        sec = [{"title": "命中 %d 个" % len(hits), "body": "\n".join(
            "- %s · %s" % (h["name"], (h.get("description") or "")[:48]) for h in hits)}]
        return "「%s」命中的技能：" % q, sec, "report"
    if skill_id == "skill":
        q = arg.strip()
        if not q:
            return "用法：/skill <技能名>，例如 /skill 八字紫微技能。会加载该技能的完整规则。", [], "skill"
        d = sr.resolve(q)
        if not d:
            return "没找到「%s」这个技能，用 /skills <关键词> 先查一下。" % q, [], "report"
        rec = sr.get_skill(d)
        head = "已调用技能「%s」" % rec["name"]
        if rec.get("description"):
            head += " · %s" % rec["description"]
        sec = [{"title": "技能规则 · %s" % rec["name"], "body": rec["body"] or "（该技能没有正文）"}]
        return head, sec, "report"
    if skill_id == "sessions":
        d = _read()
        sec = [{"title": "已存会话 %d 个" % len(d["sessions"]), "body": "\n".join(
            "- %s（%d 条消息）" % (s["title"], len(s["messages"])) for s in d["sessions"][:12])}]
        return "下面是已保存的对话会话。", sec, "report"
    if skill_id == "help":
        body = "模式：" + " · ".join("%s（%s）" % (v["name"], v["desc"]) for v in MODES.values()) + \
               "\n技能：" + " · ".join("%s %s" % (s["cmd"], s["name"]) for s in SKILLS)
        return "我是记忆管理员对话台。\n" + body, [], "skill"
    return "未知技能：%s（输入 /help 看全部）。" % skill_id, [], "error"


def _doctor_to_text(rep):
    issues = rep.get("issues") or []
    if not issues:
        return "体检正常，没有需要处理的问题。"
    return "发现 %d 个问题：\n" % len(issues) + "\n".join("- %s" % i["msg"] for i in issues)


def _doctor_sections(rep):
    checks = rep.get("checks") or {}
    v, d = checks.get("vector") or {}, checks.get("db") or {}
    return [
        {"title": "向量库", "body": "%s 条 · 空 %s · 过短 %s" % (v.get("total", "—"), v.get("empty", "—"), v.get("short_content", "—"))},
        {"title": "数据库", "body": "主库 %s · WAL %s" % (_mb(d.get("db_size")), _mb(d.get("wal_size")))},
    ]


# ---------------------------------------------------------------------------
# 核心：chat()
# ---------------------------------------------------------------------------

def list_sessions():
    d = _read()
    return [{"id": s["id"], "title": s["title"], "created_at": s["created_at"],
             "updated_at": s["updated_at"], "n": len(s["messages"])} for s in d["sessions"]]


def get_session(sid):
    s = _find(_read(), sid)
    return s if s else None


def delete_session(sid):
    with LOCK:
        d = _read()
        before = len(d["sessions"])
        d["sessions"] = [s for s in d["sessions"] if s.get("id") != sid]
        if len(d["sessions"]) != before:
            _write(d)
            return True
    return False


def rename_session(sid, title):
    with LOCK:
        d = _read()
        s = _find(d, sid)
        if not s:
            return None
        s["title"] = _clip(title, 60)
        s["updated_at"] = _now()
        _write(d)
        return s["title"]


def _finalize(body, mode, q, t0):
    """给回复体补上 mode / matched_skills / 耗时 / 时间戳。"""
    body = dict(body)
    body.setdefault("kind", "answer")
    body["mode"] = mode
    try:
        body["matched_skills"] = [{"name": h["name"], "score": h["score"]} for h in sr.match(q, top=3)]
    except Exception:
        body["matched_skills"] = []
    body["ms"] = int((time.time() - t0) * 1000)
    body["at"] = _now()
    return body


def _persist_assistant(sid, body, mode):
    """锁内把 assistant 消息（含结构区块/来源/命中技能）落盘。"""
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
        s["messages"].append({"role": "assistant", "text": _clip(body.get("text") or ""),
                              "kind": body.get("kind"), "mode": mode, "at": _now(),
                              "sources": body.get("sources") or [],
                              "sections": body.get("sections") or [],
                              "matched_skills": body.get("matched_skills") or []})
        s["updated_at"] = _now()
        _trim(s)
        _write(d)


def chat(sid, q, mode="rag"):
    """一轮对话：返回结构化回复，并持久化 user + assistant 消息。"""
    q = (q or "").strip()
    if q.startswith("/"):
        return _chat_skill(sid, q)
    t0 = time.time()
    mode = mode if mode in MODES else "rag"
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
        s["messages"].append({"role": "user", "text": _clip(q), "at": _now()})
        if s["title"] == "新会话":
            s["title"] = _suggest_title(q)
        _write(d)          # 先落盘用户消息，避免后面慢速 LLM 期间/之后重读时丢失
    try:
        if mode == "doctor":
            body = _answer_doctor(s, q)
        elif mode == "deep":
            body = _answer_deep(s, q)
        else:
            body = _answer_rag(s, q)
    except Exception as e:
        body = {"kind": "error", "text": "对话出错：%s" % e, "sources": []}
    body = _finalize(body, mode, q, t0)
    _persist_assistant(sid, body, mode)
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
    return {"session_id": sid, "session_title": s["title"], "message": body,
            "skills": SKILLS, "modes": MODES}


def meta():
    """对话台元信息：模式、技能、会话列表。"""
    return {"modes": MODES, "skills": SKILLS, "sessions": list_sessions()}


def _chat_skill(sid, cmd):
    """斜杠命令 → 技能调用，同样持久化为一轮对话。"""
    t0 = time.time()
    parts = cmd.split(None, 1)
    skill_id = (parts[0][1:] if parts else "").lower()
    arg = parts[1] if len(parts) > 1 else ""
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
        s["messages"].append({"role": "user", "text": _clip(cmd), "at": _now()})
        if s["title"] == "新会话":
            s["title"] = _clip(cmd, 24)
        _write(d)          # 先落盘用户消息，避免后面重读丢失
    if skill_id not in _SKILL_MAP:
        text, sections, kind = "未知技能：%s（输入 /help 看全部）。" % cmd, [], "error"
    else:
        try:
            text, sections, kind = _run_skill(skill_id, arg)
        except Exception as e:
            text, sections, kind = "技能执行出错：%s" % e, [], "error"
    body = {"kind": kind, "text": text, "sections": sections, "sources": []}
    body["mode"] = "skill"
    body["ms"] = int((time.time() - t0) * 1000)
    body["at"] = _now()
    body["matched_skills"] = []
    _persist_assistant(sid, body, "skill")
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
    return {"session_id": sid, "session_title": s["title"], "message": body,
            "skills": SKILLS, "modes": MODES}


# ---------------------------------------------------------------------------
# 流式对话（SSE）：rag/deep 走流式 LLM，doctor/技能为确定性一次性产出
# ---------------------------------------------------------------------------

def _retrieve(s, q, mode):
    """检索 + 组装 LLM messages。返回 (ctx, msgs, retrieval_mode)；ctx 为空表示无结果。"""
    m = MODES[mode]
    r = mv.search(q, k=m["k"], wait=3)
    ctx = r["results"]
    if not ctx:
        return ctx, None, r.get("mode")
    blocks = "\n\n".join(_source_block(x, i) for i, x in enumerate(ctx))
    hist = _history_messages(s)
    msgs = [{"role": "system", "content": m["system"]}] + hist + [
        {"role": "user", "content": "记忆片段：\n%s\n\n问题：%s" % (blocks, q)}]
    return ctx, msgs, r.get("mode")


def _stream_llm(msgs, max_tokens=900, timeout=60):
    """按路由顺序找第一个可用通道做流式调用，yield (delta, channel)；全失败 yield (None, None)。"""
    for channel in _routes():
        started = False
        try:
            for piece in mv.chat_stream(channel, msgs, max_tokens=max_tokens, timeout=timeout):
                started = True
                yield piece, channel
            return
        except Exception:
            if started:            # 已经流出过内容后中断：把已收到的当完成，不再换通道
                return
            continue
    yield None, None


def _answer_stream(s, q, mode):
    """流式回答（rag/deep）。yield {"type":"delta"/"done", ...}。"""
    ctx, msgs, rmode = _retrieve(s, q, mode)
    if not ctx:
        yield {"type": "done", "message": {"kind": "answer", "text": "记忆里没有找到相关内容。",
                                           "sources": [], "retrieval_mode": rmode, "used_llm": None}}
        return
    max_tokens = 1200 if mode == "deep" else 900
    channel, parts = None, []
    for piece, ch in _stream_llm(msgs, max_tokens=max_tokens):
        if piece is None:
            break
        channel, parts = ch, parts + [piece]
        yield {"type": "delta", "text": piece}
    if not parts:
        text, ch = _llm(msgs, max_tokens=max_tokens)     # 流式全失败：降级非流式兜底
        if text is None:
            text = "没有可用的 LLM 通道，只给出检索到的记忆片段（下面来源）。"
        else:
            channel = ch
        parts = [text]
        yield {"type": "delta", "text": text}
    body = {"kind": "answer", "text": "".join(parts), "sources": ctx, "retrieval_mode": rmode,
            "used_llm": {"name": channel["name"], "model": channel["model"]} if channel else None}
    yield {"type": "done", "message": body}


def chat_stream(sid, q, mode="rag"):
    """流式一轮对话。yield 事件 dict：{"type":"delta","text":...} 与 {"type":"done","message":...}。"""
    q = (q or "").strip()
    if q.startswith("/"):
        yield from _chat_skill_stream(sid, q)
        return
    t0 = time.time()
    mode = mode if mode in MODES else "rag"
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
        s["messages"].append({"role": "user", "text": _clip(q), "at": _now()})
        if s["title"] == "新会话":
            s["title"] = _suggest_title(q)
        _write(d)          # 先落盘用户消息
    body = None
    try:
        if mode == "doctor":
            body = _answer_doctor(s, q)
            if body.get("text"):
                yield {"type": "delta", "text": body["text"]}
            yield {"type": "done", "message": _finalize(body, mode, q, t0)}
        else:
            for ev in _answer_stream(s, q, mode):
                if ev["type"] == "delta":
                    yield ev
                else:
                    body = ev["message"]
                    yield {"type": "done", "message": _finalize(body, mode, q, t0)}
    except Exception as e:
        body = {"kind": "error", "text": "对话出错：%s" % e, "sources": []}
        yield {"type": "done", "message": _finalize(body, mode, q, t0)}
    if body is not None:
        _persist_assistant(sid, body, mode)


def _chat_skill_stream(sid, cmd):
    """斜杠命令的流式版：确定性技能，一次性产出后落盘。"""
    t0 = time.time()
    parts = cmd.split(None, 1)
    skill_id = (parts[0][1:] if parts else "").lower()
    arg = parts[1] if len(parts) > 1 else ""
    with LOCK:
        d = _read()
        s = _ensure_session(d, sid)
        s["messages"].append({"role": "user", "text": _clip(cmd), "at": _now()})
        if s["title"] == "新会话":
            s["title"] = _clip(cmd, 24)
        _write(d)
    if skill_id not in _SKILL_MAP:
        text, sections, kind = "未知技能：%s（输入 /help 看全部）。" % cmd, [], "error"
    else:
        try:
            text, sections, kind = _run_skill(skill_id, arg)
        except Exception as e:
            text, sections, kind = "技能执行出错：%s" % e, [], "error"
    body = {"kind": kind, "text": text, "sections": sections, "sources": []}
    body["mode"] = "skill"
    body["ms"] = int((time.time() - t0) * 1000)
    body["at"] = _now()
    body["matched_skills"] = []
    if text:
        yield {"type": "delta", "text": text}
    yield {"type": "done", "message": body}
    _persist_assistant(sid, body, "skill")


# ---------------------------------------------------------------------------
# 任务看板
# ---------------------------------------------------------------------------

def tasks():
    """待办/进行中/完成 三列，从建议队列 + 提炼状态 + 小弟状态拼出来。"""
    todo, doing, done = [], [], []
    props = md.proposals()
    for p in props.get("pending", []):
        todo.append({"id": p["id"], "type": "proposal", "title": p["summary"],
                     "detail": p.get("detail", ""), "action": p.get("action", ""),
                     "target": p.get("target", ""), "at": p.get("created_at")})
    st = mv.status()
    lb = st.get("librarian", {})
    if lb.get("pending_sources"):
        todo.append({"id": "refine-pending", "type": "refine", "title": "%d 份记忆待提炼" % lb["pending_sources"],
                     "detail": "有新的记忆改动还没炼成卡片", "at": None})
    if lb.get("running"):
        doing.append({"id": "build", "type": "build", "title": "提炼进行中",
                      "detail": "%s %s/%s" % (lb.get("phase") or "", lb.get("done") or 0, lb.get("total") or 0), "at": None})
    if (md.scout_report().get("state") or {}).get("running"):
        doing.append({"id": "scout", "type": "scout", "title": "小弟质检中", "detail": "深度质检后台运行", "at": None})
    for p in props.get("done", [])[-6:]:
        done.append({"id": p.get("id"), "type": "proposal", "title": p["summary"],
                     "detail": "已%s" % ("批准" if p.get("status") == "approved" else "拒绝"),
                     "at": p.get("decided_at")})
    lr = lb.get("last_run") or {}
    if lr.get("at"):
        done.append({"id": "last-build", "type": "build", "title": "上次提炼完成",
                     "detail": "改动 %s/%s · %s" % (lr.get("changed"), lr.get("sources"), lr.get("mode")), "at": lr.get("at")})
    return {"todo": todo, "doing": doing, "done": done,
            "counts": {"todo": len(todo), "doing": len(doing), "done": len(done)}}
