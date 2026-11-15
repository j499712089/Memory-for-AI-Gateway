# -*- coding: utf-8 -*-
"""
记忆星图后端：把网关的 SQLite + 记忆系统 Markdown 组装成"星图"。

只读网关库（memory-gateway.db）与记忆目录；用户自建的记忆星（note）、
手动连线（link）和星标注（meta：收藏/隐藏/重要度/标签/批注）写到独立的
memory-constellation.db，不碰网关的表结构，也不改 L1~L4 的 Markdown——
L4 准则要求记忆写入必须走网关的 SQLite 事务层，面板只做旁路标注。

节点 id 约定：
  team:<id>  card:<id>  chan:<id>  conv:<conversation_id>
  l1:<相对路径去扩展>  l2:…  l3:…  l4:…（子目录用 / 分隔）
  note:<id>  layer:<l1|l2|l3|l4>
"""
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

MEMORY_ROOT = r"F:\memory_plus"
GATEWAY_DB = os.path.join(MEMORY_ROOT, ".runtime", "memory-gateway.db")
STAR_DB = os.path.join(MEMORY_ROOT, ".runtime", "memory-constellation.db")
SECRETS_DIR = os.path.join(MEMORY_ROOT, ".runtime", "secrets")
_LAYER_NAMES_DIR = {"l1": "L1_任务纪要", "l2": "L2_知识经验", "l3": "L3_团队身份", "l4": "L4_长期准则"}
# 每层两个目录，按优先级：worker（vault 固定为 F:\memory_plus）写在根目录，是正在运行的布局；
# 记忆系统/ 下是一次未提交的目录重组留下的副本。同一相对路径两边都有时只认根目录那份。
LAYER_DIR_SETS = {k: (os.path.join(MEMORY_ROOT, v), os.path.join(MEMORY_ROOT, "记忆系统", v))
                  for k, v in _LAYER_NAMES_DIR.items()}
LAYER_DIRS = {k: v[0] for k, v in LAYER_DIR_SETS.items()}
# L0 路径在库里是相对路径；新数据在根目录，旧数据在 记忆系统/ 下
L0_BASES = (MEMORY_ROOT, os.path.join(MEMORY_ROOT, "记忆系统"))
L0_DIRS = (os.path.join(MEMORY_ROOT, "L0_原始记录"),
           os.path.join(MEMORY_ROOT, "记忆系统", "L0_原始记录"))
L3_DIR = LAYER_DIRS["l3"]
L4_DIR = LAYER_DIRS["l4"]

LAYERS = ("l1", "l2", "l3", "l4")
NODE_PREFIXES = ("team", "card", "chan", "conv", "note", "layer") + LAYERS
LAYER_NAMES = {"l1": "L1 任务纪要", "l2": "L2 知识经验",
               "l3": "L3 团队身份", "l4": "L4 长期准则"}
MAX_TITLE = 120
MAX_CONTENT = 20000
MAX_LABEL = 60
MAX_TAG = 24
MAX_TAGS = 12
MAX_COMMENT = 2000
MAX_BULK = 500
GRAPH_TTL = 10      # 秒；新会话/新纪要文件最多延迟这么久出现在星图里

_lock = threading.Lock()
_md_cache = {}     # path -> (mtime, parsed)
_l0_cache = {}     # path -> (mtime, raw)
_text_cache = {}   # (path, kind) -> (mtime, 提取后的纯文本)
_graph_cache = {}  # (team_id, limit) -> (version, built_at, data)
_version = [0]     # 任何写操作 +1，令星图缓存失效

# 层级 key：相对路径去 .md，允许中文与子目录，但每段都不能是 . 或 ..
_KEY = re.compile(r"[\w.\-]+(?:/[\w.\-]+)*")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _bump():
    with _lock:
        _version[0] += 1


STALE_MAX = 600     # 秒；过期缓存最多再顶这么久（期间后台重算），更旧的老实同步重算
_stats_cache = {}   # "v" -> (version, built_at, data)
_bg_running = set()


def _refresh_bg(key, fn):
    """后台重算一份缓存；同一份同时只跑一个。"""
    with _lock:
        if key in _bg_running:
            return
        _bg_running.add(key)

    def run():
        try:
            fn()
        except Exception as e:
            print("[constellation] 后台刷新 %r 失败：%r" % (key, e), flush=True)
        finally:
            with _lock:
                _bg_running.discard(key)
    threading.Thread(target=run, name="mc-refresh", daemon=True).start()


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------

def _gw():
    con = sqlite3.connect(GATEWAY_DB, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _star():
    con = sqlite3.connect(STAR_DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("""CREATE TABLE IF NOT EXISTS star_notes (
        id TEXT PRIMARY KEY,
        team_id TEXT,
        title TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS star_links (
        id TEXT PRIMARY KEY,
        source TEXT NOT NULL,
        target TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        UNIQUE(source, target))""")
    con.execute("""CREATE TABLE IF NOT EXISTS star_meta (
        node_id TEXT PRIMARY KEY,
        pinned INTEGER NOT NULL DEFAULT 0,
        hidden INTEGER NOT NULL DEFAULT 0,
        importance INTEGER NOT NULL DEFAULT 0,
        tags TEXT NOT NULL DEFAULT '[]',
        comment TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL)""")
    return con


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# 文件解析
# ---------------------------------------------------------------------------

_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)
_HEADING = re.compile(r"^#\s+(.+)$", re.M)


def _parse_md(path):
    mtime = os.path.getmtime(path)
    hit = _md_cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    meta, body = {}, text
    m = _FRONT.match(text)
    if m:
        body = text[m.end():]
        for line in m.group(1).splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            v = v.strip()
            try:
                meta[k.strip()] = json.loads(v)
            except ValueError:
                meta[k.strip()] = v.strip('"')
    srcs = meta.get("source_event_ids")
    # L3/L4 的 frontmatter 没有 title，退回正文第一个一级标题
    h = _HEADING.search(body)
    modified = meta.get("modified")
    if not modified:
        modified = datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    parsed = {
        "title": str(meta.get("title") or (h.group(1).strip() if h else "")
                     or os.path.basename(path)),
        "modified": modified,
        "status": meta.get("status"),
        "visibility": meta.get("visibility"),
        "source_event_ids": srcs if isinstance(srcs, list) else [],
        "body": body.strip(),
    }
    _md_cache[path] = (mtime, parsed)
    return parsed


def _layer_files(layer):
    """层的所有 .md（含子目录），返回 [(key, 绝对路径)]，key 用 / 分隔。
    先根目录后 记忆系统/；相对路径相同的只取第一份，所以 key 与目录无关、保持稳定。"""
    out, seen = [], set()
    for d in LAYER_DIR_SETS[layer]:
        if not os.path.isdir(d):
            continue
        for root, dirs, files in os.walk(d):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            for name in sorted(files):
                if not name.endswith(".md"):
                    continue
                p = os.path.join(root, name)
                key = os.path.relpath(p, d)[:-3].replace(os.sep, "/")
                if _KEY.fullmatch(key) and key not in seen:
                    seen.add(key)
                    out.append((key, p))
    out.sort(key=lambda x: x[0])
    return out


def _layer_path(layer, key):
    """key → 文件绝对路径（同样根目录优先）；任何越出层目录的写法都返回 None。"""
    if layer not in LAYER_DIR_SETS or not key or not _KEY.fullmatch(key):
        return None
    if any(seg in (".", "..") for seg in key.split("/")):
        return None
    for d in LAYER_DIR_SETS[layer]:
        base = os.path.realpath(d)
        p = os.path.realpath(os.path.join(base, *key.split("/")) + ".md")
        if os.path.commonpath([p, base]) == base and os.path.isfile(p):
            return p
    return None


def _count_files(*dirs):
    n = 0
    for d in dirs:
        if os.path.isdir(d):
            for _, _, files in os.walk(d):
                n += len(files)
    return n


_l0_path_memo = {}      # 相对路径 → 已校验过的绝对路径（搜索要扫全部 L0，逐条 realpath 太慢：2.6 万条约 15 秒）
_l0_root_real = []      # 记忆根目录的 realpath，只算一次


def _resolve_l0(rel):
    """库里的相对路径 → 绝对路径；拒绝越出记忆根目录的路径。
    已校验过的路径记在 _l0_path_memo 里，再次只查一次文件是否还在。"""
    if not rel:
        return None
    p = _l0_path_memo.get(rel)
    if p and os.path.isfile(p):
        return p
    if not _l0_root_real:
        _l0_root_real.append(os.path.realpath(MEMORY_ROOT))
    root = _l0_root_real[0]
    for base in L0_BASES:
        p = os.path.realpath(os.path.join(base, rel))
        if os.path.commonpath([p, root]) == root and os.path.isfile(p):
            if len(_l0_path_memo) > 200000:
                _l0_path_memo.clear()
            _l0_path_memo[rel] = p
            return p
    _l0_path_memo.pop(rel, None)
    return None


def _read_l0(rel):
    p = _resolve_l0(rel)
    if not p:
        return None
    mtime = os.path.getmtime(p)
    hit = _l0_cache.get(p)
    if hit and hit[0] == mtime:
        return hit[1]
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read(400000)
    _l0_cache[p] = (mtime, raw)
    if len(_l0_cache) > 300:              # 每次最多留 300 份原文，扫全库时不至于把进程撑到几 GB
        _l0_cache.pop(next(iter(_l0_cache)))
    return raw


def _l0_text(rel, kind):
    """L0 文件提取后的纯文本（请求取最后一条用户消息，回复拼接全文），按 mtime 缓存。
    搜索每次都要扫全部 L0，缓存提取结果而不是原文，避免反复 json 解析。"""
    p = _resolve_l0(rel)
    if not p:
        return ""
    mtime = os.path.getmtime(p)
    hit = _text_cache.get((p, kind))
    if hit and hit[0] == mtime:
        return hit[1]
    raw = _read_l0(rel)
    text = request_text(raw) if kind == "req" else reply_text(raw)
    _text_cache[(p, kind)] = (mtime, text)
    return text


def _blocks_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                t = b.get("text") or b.get("input_text") or ""
                if isinstance(t, str) and t:
                    parts.append(t)
            elif isinstance(b, str):
                parts.append(b)
        return "\n".join(parts)
    return ""


def _load_json(raw):
    try:
        return json.loads(raw)
    except ValueError:
        first = raw.split("\n", 1)[0]
        try:
            return json.loads(first)
        except ValueError:
            return None


_INJECTED = re.compile(
    r"<(system-reminder|memory-gateway-knowledge|memory-gateway-skill|command-[\w-]+|local-command-[\w-]+)\b[^>]*>[\s\S]*?</\1>")


_SUMMARY = re.compile(r"<conversation_history_summary>[\s\S]*?</conversation_history_summary>")
_TAG = re.compile(r"</?[A-Za-z_][\w-]*(?:\s[^<>]*)?>")


def strip_injected(text):
    """客户端会把 <system-reminder>、历史摘要等注入块塞进用户消息，预览时去掉；
    <user_query> 之类的包裹标签只拆壳、保留正文。"""
    raw = (text or "").strip()
    return _TAG.sub("", _SUMMARY.sub("", _INJECTED.sub("", raw))).strip()


def headline(text, n=28):
    """取第一行有内容的文字作为星星标签；编码损坏（U+FFFD）的行跳过。"""
    for line in (text or "").splitlines():
        line = line.replace("�", "").strip(" #>*-`\t?")
        if len(re.sub(r"[\W_]", "", line)) >= 2:
            return _clip(line, n)
    return ""


def request_text(raw):
    """请求体里最后一条真正的用户消息（兼容 chat / anthropic / responses 三种协议）。
    整条都是注入内容（如只有 <system-reminder>）的消息跳过，继续往前找。"""
    if not raw:
        return ""
    obj = _load_json(raw)
    if not isinstance(obj, dict):
        return ""
    msgs = obj.get("messages")
    if not isinstance(msgs, list):
        inp = obj.get("input")
        if isinstance(inp, str):
            return strip_injected(inp)
        msgs = inp if isinstance(inp, list) else []
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role", "user") == "user":
            text = strip_injected(_blocks_text(m.get("content")))
            if text:
                return text
    return ""


def reply_text(raw):
    """回复文本：先按完整 JSON 解析，不行再按 SSE 流拼接增量。"""
    if not raw:
        return ""
    obj = _load_json(raw) if raw.lstrip().startswith("{") else None
    if isinstance(obj, dict) and "choices" not in obj and "content" not in obj \
            and "output" not in obj and "output_text" not in obj:
        obj = None
    if isinstance(obj, dict):
        ch = obj.get("choices")
        if isinstance(ch, list) and ch:
            msg = ch[0].get("message") or {}
            return _blocks_text(msg.get("content"))
        if "content" in obj:
            return _blocks_text(obj.get("content"))
        if isinstance(obj.get("output_text"), str):
            return obj["output_text"]
        parts = []
        for item in obj.get("output") or []:
            if isinstance(item, dict):
                parts.append(_blocks_text(item.get("content")))
        return "\n".join(p for p in parts if p)

    parts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            ev = json.loads(data)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        ch = ev.get("choices")
        if isinstance(ch, list) and ch:
            d = (ch[0] or {}).get("delta") or {}
            if isinstance(d.get("content"), str):
                parts.append(d["content"])
            continue
        if ev.get("type") == "content_block_delta":
            t = (ev.get("delta") or {}).get("text")
            if isinstance(t, str):
                parts.append(t)
        elif ev.get("type") == "response.output_text.delta":
            if isinstance(ev.get("delta"), str):
                parts.append(ev["delta"])
    return "".join(parts)


def _clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------

def stats():
    """带缓存的统计：10 秒内直接给；过期但没人改过，先给旧的、后台重算（冷盘时数文件 + 查大库要十几秒）。"""
    hit = _stats_cache.get("v")
    if hit and hit[0] == _version[0]:
        age = time.time() - hit[1]
        if age < GRAPH_TTL:
            return hit[2]
        if age < STALE_MAX:
            _refresh_bg(("stats",), _stats_fill)
            return hit[2]
    return _stats_fill()


def _stats_fill():
    ver = _version[0]
    data = _stats_build()
    _stats_cache["v"] = (ver, time.time(), data)
    return data


def _stats_build():
    con = _gw()
    try:
        q = lambda sql, *a: con.execute(sql, a).fetchone()[0]
        today = datetime.now(timezone.utc).date()
        start = today - timedelta(days=13)
        rows = con.execute(
            "SELECT substr(created_at,1,10) d, count(*) n FROM turn_ledger "
            "WHERE created_at >= ? GROUP BY d", (start.isoformat(),)).fetchall()
        by_day = {r["d"]: r["n"] for r in rows}
        days = [(start + timedelta(days=i)).isoformat() for i in range(14)]
        series = [{"date": d, "turns": by_day.get(d, 0)} for d in days]
        out = {
            "teams": q("SELECT count(*) FROM teams WHERE status='active'"),
            "teams_total": q("SELECT count(*) FROM teams"),
            "identity_cards": q("SELECT count(*) FROM identity_cards"),
            "channels": q("SELECT count(*) FROM upstream_channels"),
            "conversations": q("SELECT count(DISTINCT conversation_id) FROM turn_ledger"),
            "turns": q("SELECT count(*) FROM turn_ledger"),
            "sessions": q("SELECT count(*) FROM sessions"),
            "last_turn_at": q("SELECT max(created_at) FROM turn_ledger"),
            "assets_indexed": q("SELECT count(*) FROM assets"),
            "pending_refine_jobs": q(
                "SELECT count(*) FROM jobs WHERE queue='l1_refine' AND status='pending'"),
            "dead_letters": q("SELECT count(*) FROM dead_letters"),
            "turns_14d": series,
            "turns_this_week": sum(x["turns"] for x in series[7:]),
            "turns_last_week": sum(x["turns"] for x in series[:7]),
        }
    finally:
        con.close()
    out["l0_files"] = _count_files(*L0_DIRS)
    out["l1_notes"] = len(_layer_files("l1"))
    out["l2_notes"] = len(_layer_files("l2"))
    out["l3_files"] = len(_layer_files("l3"))
    out["l4_files"] = len(_layer_files("l4"))
    s = _star()
    try:
        out["user_notes"] = s.execute("SELECT count(*) FROM star_notes").fetchone()[0]
        out["user_links"] = s.execute("SELECT count(*) FROM star_links").fetchone()[0]
        out["pinned"] = s.execute("SELECT count(*) FROM star_meta WHERE pinned=1").fetchone()[0]
        out["hidden"] = s.execute("SELECT count(*) FROM star_meta WHERE hidden=1").fetchone()[0]
        out["tagged"] = s.execute("SELECT count(*) FROM star_meta WHERE tags != '[]'").fetchone()[0]
    finally:
        s.close()
    return out


# ---------------------------------------------------------------------------
# 星标注（meta）
# ---------------------------------------------------------------------------

def _meta_row(r):
    try:
        tags = json.loads(r["tags"] or "[]")
    except ValueError:
        tags = []
    return {"pinned": bool(r["pinned"]), "hidden": bool(r["hidden"]),
            "importance": int(r["importance"] or 0), "tags": tags,
            "comment": r["comment"] or "", "updated_at": r["updated_at"]}


def _all_meta():
    s = _star()
    try:
        return {r["node_id"]: _meta_row(r) for r in s.execute("SELECT * FROM star_meta")}
    finally:
        s.close()


def _empty_meta():
    return {"pinned": False, "hidden": False, "importance": 0, "tags": [],
            "comment": "", "updated_at": None}


def _clean_tags(v):
    if not isinstance(v, list):
        raise ApiError(400, "tags 必须是字符串数组")
    out = []
    for t in v:
        t = str(t or "").strip().lstrip("#")
        if not t:
            continue
        if len(t) > MAX_TAG:
            raise ApiError(400, "单个标签最多 %d 字" % MAX_TAG)
        if t not in out:
            out.append(t)
    if len(out) > MAX_TAGS:
        raise ApiError(400, "每颗星最多 %d 个标签" % MAX_TAGS)
    return out


def update_meta(body):
    """PATCH /api/memory/meta —— 单个（id）或批量（ids）改收藏/隐藏/重要度/标签/批注。

    tags 整体替换；add_tags / remove_tags 用于批量增删，不影响其它标签。
    """
    ids = body.get("ids")
    if ids is None:
        ids = [body.get("id")] if body.get("id") else []
    if not isinstance(ids, list) or not ids:
        raise ApiError(400, "需要 id 或 ids")
    if len(ids) > MAX_BULK:
        raise ApiError(400, "一次最多处理 %d 颗星" % MAX_BULK)
    for nid in ids:
        if not isinstance(nid, str) or not node_exists(nid):
            raise ApiError(400, "节点不存在: %s" % nid)

    sets = {}
    if "pinned" in body:
        sets["pinned"] = 1 if body["pinned"] else 0
    if "hidden" in body:
        sets["hidden"] = 1 if body["hidden"] else 0
    if "importance" in body:
        try:
            imp = int(body["importance"])
        except (TypeError, ValueError):
            raise ApiError(400, "importance 必须是 0~5 的整数")
        if not 0 <= imp <= 5:
            raise ApiError(400, "importance 必须是 0~5 的整数")
        sets["importance"] = imp
    if "comment" in body:
        c = str(body.get("comment") or "")
        if len(c) > MAX_COMMENT:
            raise ApiError(400, "批注最多 %d 字" % MAX_COMMENT)
        sets["comment"] = c
    replace = _clean_tags(body["tags"]) if "tags" in body else None
    add = _clean_tags(body.get("add_tags") or [])
    remove = set(_clean_tags(body.get("remove_tags") or []))
    if not sets and replace is None and not add and not remove:
        raise ApiError(400, "没有可更新的字段")

    ts = _now()
    with _lock:
        s = _star()
        try:
            for nid in ids:
                row = s.execute("SELECT * FROM star_meta WHERE node_id=?", (nid,)).fetchone()
                cur = _meta_row(row) if row else _empty_meta()
                tags = list(replace) if replace is not None else list(cur["tags"])
                for t in add:
                    if t not in tags:
                        tags.append(t)
                tags = [t for t in tags if t not in remove]
                if len(tags) > MAX_TAGS:
                    raise ApiError(400, "每颗星最多 %d 个标签" % MAX_TAGS)
                vals = {
                    "pinned": sets.get("pinned", 1 if cur["pinned"] else 0),
                    "hidden": sets.get("hidden", 1 if cur["hidden"] else 0),
                    "importance": sets.get("importance", cur["importance"]),
                    "comment": sets.get("comment", cur["comment"]),
                    "tags": json.dumps(tags, ensure_ascii=False),
                }
                s.execute(
                    "INSERT INTO star_meta(node_id, pinned, hidden, importance, tags, comment, "
                    "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET "
                    "pinned=excluded.pinned, hidden=excluded.hidden, "
                    "importance=excluded.importance, tags=excluded.tags, "
                    "comment=excluded.comment, updated_at=excluded.updated_at",
                    (nid, vals["pinned"], vals["hidden"], vals["importance"], vals["tags"],
                     vals["comment"], ts))
            s.commit()
        finally:
            s.close()
    _bump()
    return {"updated": len(ids), "ids": ids}


def tags():
    counts = {}
    for m in _all_meta().values():
        for t in m["tags"]:
            counts[t] = counts.get(t, 0) + 1
    return {"tags": [{"tag": t, "count": n}
                     for t, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]}


# ---------------------------------------------------------------------------
# 星图
# ---------------------------------------------------------------------------

def _event_conversations(con, event_ids):
    """事件 id → conversation_id，分批查询避免 SQLite 参数上限。"""
    out = {}
    ids = list(set(event_ids))
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        rows = con.execute(
            "SELECT id, conversation_id FROM turn_events WHERE id IN (%s)"
            % ",".join("?" * len(chunk)), chunk).fetchall()
        for r in rows:
            out[r["id"]] = r["conversation_id"]
    return out


def _conversation_rows(con, team_id=None, limit=None):
    sql = ("SELECT conversation_id, team_id, count(*) turns, min(created_at) first_at, "
           "max(created_at) last_at, sum(CASE WHEN final_status='complete' THEN 1 ELSE 0 END) ok "
           "FROM turn_ledger WHERE conversation_id IS NOT NULL")
    args = []
    if team_id:
        sql += " AND team_id=?"
        args.append(team_id)
    sql += " GROUP BY conversation_id ORDER BY last_at DESC"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    return con.execute(sql, args).fetchall()


def _conversation_channels(con):
    """会话 → 上游通道。sessions 与 turn_ledger 的关联键不统一，三种都试。"""
    rows = con.execute("""
        SELECT DISTINCT t.conversation_id cid, s.upstream_channel_id ch
        FROM turn_ledger t JOIN sessions s
          ON s.conversation_id = t.conversation_id
          OR s.id = t.session_id
          OR s.conversation_id = t.request_id
        WHERE s.upstream_channel_id IS NOT NULL""").fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["cid"], set()).add(r["ch"])
    return out


def _first_prompt(con, conversation_id):
    r = con.execute(
        "SELECT l0_request_path FROM turn_ledger WHERE conversation_id=? "
        "ORDER BY turn_seq, created_at LIMIT 1", (conversation_id,)).fetchone()
    return _l0_text(r["l0_request_path"], "req") if r else ""


def graph(team_id=None, limit=200):
    """带缓存的星图。写操作会令缓存立即失效；纯新增文件最多延迟 GRAPH_TTL 秒。
    返回的结构是共享的，调用方只读，不要原地修改。"""
    limit = max(10, min(int(limit or 200), 1000))
    key = (team_id or None, limit)
    hit = _graph_cache.get(key)
    if hit and hit[0] == _version[0]:
        age = time.time() - hit[1]
        if age < GRAPH_TTL:
            return hit[2]
        if age < STALE_MAX:              # 过期但没人改过：先给旧的，后台重建（磁盘缓存凉了时整建要十几秒）
            _refresh_bg(("graph",) + key, lambda: _graph_fill(key, team_id, limit))
            return hit[2]
    return _graph_fill(key, team_id, limit)


def _graph_fill(key, team_id, limit):
    ver = _version[0]
    data = _build_graph(team_id, limit)
    _graph_cache[key] = (ver, time.time(), data)
    return data


def _build_graph(team_id, limit):
    nodes, links = {}, []

    def add_link(s, t, kind, **extra):
        if s in nodes and t in nodes and s != t:
            links.append(dict(source=s, target=t, kind=kind, **extra))

    con = _gw()
    try:
        teams = con.execute("SELECT id, name, slug, status FROM teams").fetchall()
        # 归档团队（测试团队、重复建的团队）的会话/身份卡/通道打 archived 标，前端默认隐藏
        archived = {t["id"] for t in teams if t["status"] != "active"}
        for t in teams:
            if team_id and t["id"] != team_id:
                continue
            # 早期用 GBK 终端建的团队，名字已存成 U+FFFD 乱码、无法还原，退回 slug 显示
            name = t["name"] or ""
            label = name if name and "�" not in name else "%s（名称乱码）" % t["slug"] \
                if name else t["slug"]
            nodes["team:" + t["id"]] = dict(
                id="team:" + t["id"], type="team", label=label,
                status=t["status"], team_id=t["id"], archived=t["id"] in archived)

        for c in con.execute("SELECT id, team_id, name, role, status FROM identity_cards"):
            if team_id and c["team_id"] != team_id:
                continue
            nid = "card:" + c["id"]
            nodes[nid] = dict(id=nid, type="card", label=c["name"], role=c["role"],
                              status=c["status"], team_id=c["team_id"],
                              archived=c["team_id"] in archived)
            add_link("team:" + c["team_id"], nid, "member")

        for ch in con.execute("SELECT id, team_id, name, model, enabled FROM upstream_channels"):
            if team_id and ch["team_id"] != team_id:
                continue
            nid = "chan:" + ch["id"]
            nodes[nid] = dict(id=nid, type="chan", label=ch["name"], model=ch["model"],
                              status="active" if ch["enabled"] else "disabled",
                              team_id=ch["team_id"], archived=ch["team_id"] in archived)
            add_link("team:" + ch["team_id"], nid, "owns")

        layer_files = {layer: _layer_files(layer) for layer in LAYERS}
        all_events = []
        parsed = {}
        for layer, files in layer_files.items():
            for key, path in files:
                p = _parse_md(path)
                parsed[(layer, key)] = p
                all_events.extend(p["source_event_ids"])
        ev_conv = _event_conversations(con, all_events)

        # 最近 N 个会话 + 所有被纪要引用过的会话，否则纪要与会话之间的连线会被截断
        convs = list(_conversation_rows(con, team_id, limit))
        seen = {r["conversation_id"] for r in convs}
        wanted = set(ev_conv.values()) - seen
        if wanted:
            for r in _conversation_rows(con, team_id):
                if r["conversation_id"] in wanted:
                    convs.append(r)
        conv_chans = _conversation_channels(con)
        for r in convs:
            nid = "conv:" + r["conversation_id"]
            nodes[nid] = dict(
                id=nid, type="conv", label=headline(_first_prompt(con, r["conversation_id"]))
                or "会话 " + (r["first_at"] or "")[5:16].replace("T", " "), team_id=r["team_id"], turns=r["turns"],
                ok=r["ok"], time=r["last_at"], first=r["first_at"],
                archived=r["team_id"] in archived)
            add_link("team:" + r["team_id"], nid, "dialog")
            for ch in conv_chans.get(r["conversation_id"], ()):
                add_link(nid, "chan:" + ch, "routed")
    finally:
        con.close()

    # 源事件已被清理的纪要挂到"层级行星"上，而不是散落成孤星
    if not team_id:
        for layer, name in LAYER_NAMES.items():
            nodes["layer:" + layer] = dict(id="layer:" + layer, type="layer", label=name,
                                          layer=layer, count=len(layer_files[layer]))
    orphans = []
    for (layer, key), p in parsed.items():
        convs_of = {ev_conv[e] for e in p["source_event_ids"] if e in ev_conv}
        targets = ["conv:" + c for c in convs_of if "conv:" + c in nodes]
        if not targets:
            if team_id:
                continue
            orphans.append((layer, key))
        nid = "%s:%s" % (layer, key)
        if layer in ("l1", "l2") and p["body"]:
            label = _clip(p["body"].splitlines()[-1], 28) or p["title"]
        else:
            label = _clip(p["title"], 28)
        nodes[nid] = dict(id=nid, type=layer, label=label, title=p["title"],
                          time=p["modified"], status=p["status"],
                          archived=bool(targets) and all(nodes[t].get("archived") for t in targets))
        for t in targets:
            add_link(t, nid, "refined" if layer == "l1" else "insight")
    for (layer, key) in parsed:
        if layer == "l2" and ("l1:" + key) in nodes:
            add_link("l1:" + key, "l2:" + key, "promoted")
    for (layer, key) in orphans:
        # L2 若已有对应 L1，经 promoted 连到 L1 即可，不再重复挂行星
        if layer == "l2" and ("l1:" + key) in nodes:
            continue
        add_link("layer:" + layer, "%s:%s" % (layer, key), "archive")
    if not team_id:
        # 层级行星串成 L1 → L2 → L3 → L4 的提炼链，星图上能看出记忆的沉淀方向
        for a, b in zip(LAYERS, LAYERS[1:]):
            add_link("layer:" + a, "layer:" + b, "distill")

    s = _star()
    try:
        for n in s.execute("SELECT * FROM star_notes"):
            if team_id and n["team_id"] and n["team_id"] != team_id:
                continue
            nid = "note:" + n["id"]
            nodes[nid] = dict(id=nid, type="note", label=n["title"], team_id=n["team_id"],
                              time=n["updated_at"])
            if n["team_id"]:
                add_link("team:" + n["team_id"], nid, "owns")
        for l in s.execute("SELECT * FROM star_links"):
            add_link(l["source"], l["target"], "manual", id=l["id"], label=l["label"])
        for r in s.execute("SELECT * FROM star_meta"):
            n = nodes.get(r["node_id"])
            if n is None:
                continue
            m = _meta_row(r)
            if m["pinned"]:
                n["pinned"] = True
            if m["hidden"]:
                n["hidden"] = True
            if m["importance"]:
                n["importance"] = m["importance"]
            if m["tags"]:
                n["tags"] = m["tags"]
            if m["comment"]:
                n["has_comment"] = True
    finally:
        s.close()

    degree = {}
    for l in links:
        degree[l["source"]] = degree.get(l["source"], 0) + 1
        degree[l["target"]] = degree.get(l["target"], 0) + 1
    for n in nodes.values():
        n["degree"] = degree.get(n["id"], 0)
    return {"nodes": list(nodes.values()), "links": links,
            "limit": limit, "team_id": team_id, "built_at": _now()}


# ---------------------------------------------------------------------------
# 记忆库（分页列表）
# ---------------------------------------------------------------------------

_SORTS = {
    "time": lambda n: n.get("time") or "",
    "title": lambda n: (n.get("title") or n.get("label") or "").lower(),
    "degree": lambda n: n.get("degree", 0),
    "importance": lambda n: (n.get("importance", 0), n.get("time") or ""),
}


def library(params):
    """GET /api/memory/library —— 星图节点的表格视图：筛选、排序、分页。"""
    types = [t for t in (params.get("type") or "").split(",") if t]
    bad = [t for t in types if t not in NODE_PREFIXES or t == "layer"]
    if bad:
        raise ApiError(400, "未知类型: " + ",".join(bad))
    sort = params.get("sort") or "time"
    if sort not in _SORTS:
        raise ApiError(400, "sort 只能是 " + "/".join(_SORTS))
    desc = (params.get("order") or "desc") != "asc"
    try:
        offset = max(0, int(params.get("offset") or 0))
        limit = max(1, min(int(params.get("limit") or 50), 200))
    except ValueError:
        raise ApiError(400, "offset/limit 必须是整数")
    q = (params.get("q") or "").strip().lower()
    tag = (params.get("tag") or "").strip()
    pinned = params.get("pinned") == "1"
    hidden = params.get("hidden") or "0"   # 0 排除隐藏 / 1 只看隐藏 / all 全部
    with_archived = params.get("archived") == "all"   # 默认排除归档团队（测试）数据

    g = graph(params.get("team_id") or None, 1000)
    items = []
    for n in g["nodes"]:
        if n["type"] == "layer":
            continue
        if types and n["type"] not in types:
            continue
        if hidden == "0" and n.get("hidden"):
            continue
        if not with_archived and n.get("archived"):
            continue
        if hidden == "1" and not n.get("hidden"):
            continue
        if pinned and not n.get("pinned"):
            continue
        if tag and tag not in (n.get("tags") or []):
            continue
        if q and q not in ((n.get("label") or "") + " " + (n.get("title") or "")
                           + " " + " ".join(n.get("tags") or [])).lower():
            continue
        items.append(n)
    counts = {}
    for n in items:
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    items.sort(key=_SORTS[sort], reverse=desc)
    # 收藏永远排在最前，便于把重要记忆钉在列表顶部
    items.sort(key=lambda n: not n.get("pinned"))
    page = [dict(n) for n in items[offset:offset + limit]]
    return {"total": len(items), "offset": offset, "limit": limit,
            "by_type": counts, "items": page}


# ---------------------------------------------------------------------------
# 时间轴
# ---------------------------------------------------------------------------

def _day(v):
    return (v or "")[:10]


def timeline():
    """全部历史按天聚合：对话轮次、会话数、各层纪要产出、自建记忆星。"""
    con = _gw()
    try:
        rows = con.execute(
            "SELECT substr(created_at,1,10) d, count(*) turns, "
            "count(DISTINCT conversation_id) convs FROM turn_ledger GROUP BY d").fetchall()
        days = {r["d"]: {"turns": r["turns"], "convs": r["convs"]} for r in rows if r["d"]}
    finally:
        con.close()

    def bump(d, k):
        if d:
            days.setdefault(d, {}).setdefault(k, 0)
            days[d][k] += 1

    for layer in LAYERS:
        for key, path in _layer_files(layer):
            bump(_day(_parse_md(path)["modified"]), layer)
    s = _star()
    try:
        for r in s.execute("SELECT created_at FROM star_notes"):
            bump(_day(r["created_at"]), "notes")
    finally:
        s.close()

    today = datetime.now(timezone.utc).date()
    valid = sorted(d for d in days if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d))
    if not valid:
        return {"first": None, "last": None, "days": []}
    first = max(date.fromisoformat(valid[0]), today - timedelta(days=365))
    last = max(date.fromisoformat(valid[-1]), today)
    out = []
    keys = ("turns", "convs", "l1", "l2", "l3", "l4", "notes")
    d = first
    while d <= last:
        row = days.get(d.isoformat(), {})
        out.append(dict({"date": d.isoformat()}, **{k: row.get(k, 0) for k in keys}))
        d += timedelta(days=1)
    totals = {k: sum(x[k] for x in out) for k in keys}
    return {"first": first.isoformat(), "last": last.isoformat(), "days": out,
            "totals": totals}


def day_detail(d):
    if not d or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        raise ApiError(400, "date 格式应为 YYYY-MM-DD")
    con = _gw()
    try:
        rows = con.execute(
            "SELECT conversation_id, team_id, count(*) turns, min(created_at) first_at, "
            "max(created_at) last_at FROM turn_ledger WHERE substr(created_at,1,10)=? "
            "GROUP BY conversation_id ORDER BY first_at", (d,)).fetchall()
        convs = [{"id": "conv:" + r["conversation_id"], "type": "conv",
                  "label": headline(_first_prompt(con, r["conversation_id"]), 60)
                  or r["conversation_id"][:8], "team_id": r["team_id"],
                  "turns": r["turns"], "time": r["first_at"]} for r in rows]
    finally:
        con.close()
    mems = []
    for layer in LAYERS:
        for key, path in _layer_files(layer):
            p = _parse_md(path)
            if _day(p["modified"]) == d:
                mems.append({"id": "%s:%s" % (layer, key), "type": layer,
                             "label": p["title"], "time": p["modified"]})
    s = _star()
    try:
        for r in s.execute("SELECT id, title, created_at FROM star_notes "
                           "WHERE substr(created_at,1,10)=?", (d,)):
            mems.append({"id": "note:" + r["id"], "type": "note", "label": r["title"],
                         "time": r["created_at"]})
    finally:
        s.close()
    mems.sort(key=lambda x: x["time"] or "")
    return {"date": d, "conversations": convs, "memories": mems}


# ---------------------------------------------------------------------------
# 提炼管线健康度
# ---------------------------------------------------------------------------

def _parse_ts(v):
    """网关写的时间戳小数位长短不一（如 .9155859Z），fromisoformat 只认到微秒。"""
    m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?", v or "")
    if not m:
        return None
    frac = (m.group(2) or "0")[:6].ljust(6, "0")
    return datetime.fromisoformat(m.group(1) + "." + frac).replace(tzinfo=timezone.utc)


def pipeline():
    con = _gw()
    try:
        queues = {}
        # 人工退役的任务（dead_letter_reason 以 retired: 开头）单独计数，不算真正的死信
        for r in con.execute("SELECT queue, CASE WHEN status='dead_letter' AND "
                             "dead_letter_reason LIKE 'retired:%' THEN 'retired' ELSE status END status, "
                             "count(*) n, min(created_at) oldest, max(finished_at) last_done "
                             "FROM jobs GROUP BY 1, 2"):
            q = queues.setdefault(r["queue"], {"queue": r["queue"], "pending": 0,
                                               "processing": 0, "done": 0, "failed": 0,
                                               "dead_letter": 0, "retired": 0, "oldest_pending": None,
                                               "last_finished": None})
            q[r["status"]] = r["n"]
            if r["status"] == "pending":
                q["oldest_pending"] = r["oldest"]
            if r["last_done"] and (q["last_finished"] or "") < r["last_done"]:
                q["last_finished"] = r["last_done"]
        dead = [dict(r) for r in con.execute(
            "SELECT id, queue, reason, retries, enqueued_at, dead_at FROM dead_letters "
            "ORDER BY dead_at DESC LIMIT 50")]
        last_finished = con.execute(
            "SELECT max(finished_at) FROM jobs WHERE status='done'").fetchone()[0]
        assets = con.execute("SELECT count(*) FROM assets").fetchone()[0]
        recent = [dict(r) for r in con.execute(
            "SELECT conversation_id, final_status, created_at, completed_at FROM turn_ledger "
            "ORDER BY created_at DESC LIMIT 12")]
    finally:
        con.close()
    pending = sum(q["pending"] for q in queues.values())
    stalled = False
    if pending:
        oldest = _parse_ts(min(q["oldest_pending"] for q in queues.values()
                               if q["oldest_pending"]))
        # 有积压且最老的任务挂了一小时以上，基本可以断定 worker 没在跑
        stalled = bool(oldest) and datetime.now(timezone.utc) - oldest > timedelta(hours=1)
    return {"queues": sorted(queues.values(), key=lambda q: (-q["pending"], q["queue"])),
            "pending_total": pending, "stalled": stalled,
            "last_finished_at": last_finished, "assets_indexed": assets,
            "dead_letters": dead, "recent_turns": recent}


# ---------------------------------------------------------------------------
# 节点详情
# ---------------------------------------------------------------------------

def _split_id(node_id):
    if not node_id or ":" not in node_id:
        raise ApiError(400, "节点 id 格式应为 类型:编号")
    kind, key = node_id.split(":", 1)
    if kind not in NODE_PREFIXES or not key:
        raise ApiError(400, "未知节点类型: " + kind)
    return kind, key


def _manual_links(node_id):
    s = _star()
    try:
        rows = s.execute("SELECT * FROM star_links WHERE source=? OR target=?",
                         (node_id, node_id)).fetchall()
        return [dict(r) for r in rows]
    finally:
        s.close()


def _node_meta(node_id):
    s = _star()
    try:
        r = s.execute("SELECT * FROM star_meta WHERE node_id=?", (node_id,)).fetchone()
        return _meta_row(r) if r else _empty_meta()
    finally:
        s.close()


def node_exists(node_id):
    try:
        kind, key = _split_id(node_id)
    except ApiError:
        return False
    if kind == "layer":
        return key in LAYER_NAMES
    if kind in LAYERS:
        return _layer_path(kind, key) is not None
    if kind == "note":
        s = _star()
        try:
            return s.execute("SELECT 1 FROM star_notes WHERE id=?", (key,)).fetchone() is not None
        finally:
            s.close()
    sql = {"team": "SELECT 1 FROM teams WHERE id=?",
           "card": "SELECT 1 FROM identity_cards WHERE id=?",
           "chan": "SELECT 1 FROM upstream_channels WHERE id=?",
           "conv": "SELECT 1 FROM turn_ledger WHERE conversation_id=? LIMIT 1"}[kind]
    con = _gw()
    try:
        return con.execute(sql, (key,)).fetchone() is not None
    finally:
        con.close()


def node_detail(node_id):
    """返回值里 id 恒为带前缀的节点 id，key 为库里的原始 id。
    （团队/身份卡/通道/记忆星的行本身有 id 列，直接 update 会把节点 id 覆盖成原始 id。）"""
    out = _node_detail(node_id)
    out["key"] = node_id.split(":", 1)[1]
    out["id"] = node_id
    return out


def _node_detail(node_id):
    kind, key = _split_id(node_id)
    if not node_exists(node_id):
        raise ApiError(404, "节点不存在: " + node_id)
    out = {"id": node_id, "type": kind, "manual_links": _manual_links(node_id),
           "meta": _node_meta(node_id)}

    if kind == "layer":
        files = _layer_files(key)
        out.update(title=LAYER_NAMES[key], count=len(files),
                   directory=LAYER_DIRS[key],
                   recent=[{"id": "%s:%s" % (key, k), "title": _parse_md(p)["title"],
                            "modified": _parse_md(p)["modified"]}
                           for k, p in sorted(files, key=lambda x: os.path.getmtime(x[1]),
                                              reverse=True)[:12]])
        return out

    if kind in LAYERS:
        path = _layer_path(kind, key)
        p = _parse_md(path)
        out.update(title=p["title"], modified=p["modified"], status=p["status"],
                   visibility=p["visibility"], body=_clip(p["body"], MAX_CONTENT),
                   source_event_ids=p["source_event_ids"],
                   path=os.path.relpath(path, MEMORY_ROOT))
        # 同名的上/下层纪要（L1 ⇄ L2）一并给出，便于对照提炼前后
        sib = {"l1": "l2", "l2": "l1"}.get(kind)
        if sib and _layer_path(sib, key):
            out["sibling"] = "%s:%s" % (sib, key)
        return out

    if kind == "note":
        s = _star()
        try:
            out.update(dict(s.execute("SELECT * FROM star_notes WHERE id=?", (key,)).fetchone()))
        finally:
            s.close()
        return out

    con = _gw()
    try:
        if kind == "team":
            out.update(dict(con.execute(
                "SELECT id, name, slug, description, status, created_at FROM teams WHERE id=?",
                (key,)).fetchone()))
            out["cards"] = con.execute("SELECT count(*) FROM identity_cards WHERE team_id=?",
                                       (key,)).fetchone()[0]
            out["conversations"] = con.execute(
                "SELECT count(DISTINCT conversation_id) FROM turn_ledger WHERE team_id=?",
                (key,)).fetchone()[0]
            out["turns"] = con.execute("SELECT count(*) FROM turn_ledger WHERE team_id=?",
                                       (key,)).fetchone()[0]
        elif kind == "card":
            r = dict(con.execute(
                "SELECT id, team_id, name, role, responsibilities, boundaries, allowed_tools, "
                "style, visibility, version, status, created_at, updated_at "
                "FROM identity_cards WHERE id=?", (key,)).fetchone())
            out.update(r)
        elif kind == "chan":
            r = con.execute(
                "SELECT id, team_id, name, protocol, base_url, model, api_key_ref, priority, "
                "enabled, source, updated_at FROM upstream_channels WHERE id=?", (key,)).fetchone()
            d = dict(r)
            ref = d.pop("api_key_ref") or ""
            d["has_key"] = bool(ref) and os.path.isfile(os.path.join(SECRETS_DIR, ref))
            d["enabled"] = bool(d["enabled"])
            out.update(d)
        elif kind == "conv":
            rows = con.execute(
                "SELECT turn_id, turn_seq, team_id, final_status, created_at, completed_at, "
                "l0_request_path, l0_reply_path FROM turn_ledger WHERE conversation_id=? "
                "ORDER BY turn_seq, created_at", (key,)).fetchall()
            turns = []
            for r in rows[-40:]:
                turns.append({
                    "turn_id": r["turn_id"], "seq": r["turn_seq"], "status": r["final_status"],
                    "created_at": r["created_at"], "completed_at": r["completed_at"],
                    "request": _clip(_l0_text(r["l0_request_path"], "req"), 1500),
                    "reply": _clip(_l0_text(r["l0_reply_path"], "rep"), 1500),
                })
            out.update(conversation_id=key, team_id=rows[0]["team_id"] if rows else None,
                       turn_count=len(rows), shown=len(turns), turns=turns,
                       first_at=rows[0]["created_at"] if rows else None,
                       last_at=rows[-1]["created_at"] if rows else None)
    finally:
        con.close()
    return out


# ---------------------------------------------------------------------------
# 搜索
# ---------------------------------------------------------------------------

def _snippet(text, q, width=60):
    low = text.lower()
    i = low.find(q)
    if i < 0:
        return _clip(text, width * 2)
    a = max(0, i - width)
    return ("…" if a else "") + text[a:i + len(q) + width].replace("\n", " ") + \
        ("…" if i + len(q) + width < len(text) else "")


def search(q, team_id=None, limit=200):
    q = (q or "").strip().lower()
    if not q:
        raise ApiError(400, "缺少搜索词 q")
    if len(q) > 200:
        raise ApiError(400, "搜索词过长")
    hits = []

    def hit(nid, text, where, label=""):
        hits.append({"id": nid, "where": where, "snippet": _snippet(text, q),
                     "label": _clip(label, 40)})

    for layer in LAYERS:
        for key, path in _layer_files(layer):
            p = _parse_md(path)
            text = p["title"] + "\n" + p["body"]
            if q in text.lower():
                hit("%s:%s" % (layer, key), p["body"] or p["title"], layer.upper(), p["title"])

    s = _star()
    try:
        for n in s.execute("SELECT * FROM star_notes"):
            if team_id and n["team_id"] and n["team_id"] != team_id:
                continue
            text = n["title"] + "\n" + n["content"]
            if q in text.lower():
                hit("note:" + n["id"], text, "记忆星", n["title"])
        # 标签与批注也可搜
        for r in s.execute("SELECT * FROM star_meta"):
            m = _meta_row(r)
            text = " ".join("#" + t for t in m["tags"]) + "\n" + m["comment"]
            if q in text.lower() and not any(h["id"] == r["node_id"] for h in hits) \
                    and node_exists(r["node_id"]):
                hit(r["node_id"], text, "标注")
    finally:
        s.close()

    con = _gw()
    try:
        for kind, sql in (("team", "SELECT id, name AS t, id AS team_id FROM teams"),
                          ("card", "SELECT id, name || ' ' || coalesce(role,'') || ' ' || "
                                   "coalesce(responsibilities,'') AS t, team_id FROM identity_cards"),
                          ("chan", "SELECT id, name || ' ' || coalesce(model,'') AS t, team_id "
                                   "FROM upstream_channels")):
            for r in con.execute(sql):
                if team_id and r["team_id"] != team_id:
                    continue
                if q in (r["t"] or "").lower():
                    hit("%s:%s" % (kind, r["id"]), r["t"], kind, r["t"])
        sql = ("SELECT conversation_id, l0_request_path, l0_reply_path FROM turn_ledger")
        args = ()
        if team_id:
            sql += " WHERE team_id=?"
            args = (team_id,)
        seen = set()
        for r in con.execute(sql, args):
            cid = r["conversation_id"]
            if cid in seen or len(hits) >= limit:
                continue
            for path, kind in ((r["l0_request_path"], "req"), (r["l0_reply_path"], "rep")):
                text = _l0_text(path, kind)
                if text and q in text.lower():
                    seen.add(cid)
                    hit("conv:" + cid, text, "L0")
                    break
    finally:
        con.close()
    return {"q": q, "count": len(hits[:limit]), "hits": hits[:limit]}


# ---------------------------------------------------------------------------
# 记忆星 / 连线 写操作
# ---------------------------------------------------------------------------

def _team_ok(team_id):
    if not team_id:
        return True
    con = _gw()
    try:
        return con.execute("SELECT 1 FROM teams WHERE id=?", (team_id,)).fetchone() is not None
    finally:
        con.close()


def _clean_note(body, partial):
    out = {}
    if "title" in body or not partial:
        title = str(body.get("title") or "").strip()
        if not title:
            raise ApiError(400, "标题不能为空")
        if len(title) > MAX_TITLE:
            raise ApiError(400, "标题最多 %d 字" % MAX_TITLE)
        out["title"] = title
    if "content" in body or not partial:
        content = str(body.get("content") or "")
        if len(content) > MAX_CONTENT:
            raise ApiError(400, "内容最多 %d 字" % MAX_CONTENT)
        out["content"] = content
    if "team_id" in body:
        tid = body.get("team_id") or None
        if not _team_ok(tid):
            raise ApiError(400, "团队不存在: %s" % tid)
        out["team_id"] = tid
    return out


def create_note(body):
    fields = _clean_note(body, partial=False)
    link_to = body.get("link_to") or []
    if not isinstance(link_to, list):
        raise ApiError(400, "link_to 必须是节点 id 数组")
    for t in link_to:
        if not node_exists(t):
            raise ApiError(400, "要连接的节点不存在: %s" % t)
    tag_list = _clean_tags(body.get("tags") or [])
    nid, ts = uuid.uuid4().hex, _now()
    with _lock:
        s = _star()
        try:
            s.execute("INSERT INTO star_notes(id, team_id, title, content, created_at, updated_at) "
                      "VALUES(?,?,?,?,?,?)", (nid, fields.get("team_id"), fields["title"],
                                              fields["content"], ts, ts))
            created = []
            for t in link_to:
                lid = uuid.uuid4().hex
                a, b = sorted(("note:" + nid, t))
                s.execute("INSERT OR IGNORE INTO star_links(id, source, target, label, created_at) "
                          "VALUES(?,?,?,?,?)", (lid, a, b, "", ts))
                created.append(lid)
            if tag_list:
                s.execute("INSERT INTO star_meta(node_id, tags, updated_at) VALUES(?,?,?)",
                          ("note:" + nid, json.dumps(tag_list, ensure_ascii=False), ts))
            s.commit()
        finally:
            s.close()
    _bump()
    return {"id": "note:" + nid, "links": created}


def update_note(key, body):
    fields = _clean_note(body, partial=True)
    if not fields:
        raise ApiError(400, "没有可更新的字段")
    fields["updated_at"] = _now()
    with _lock:
        s = _star()
        try:
            cur = s.execute("UPDATE star_notes SET %s WHERE id=?" %
                            ", ".join(k + "=?" for k in fields),
                            list(fields.values()) + [key])
            s.commit()
            if cur.rowcount == 0:
                raise ApiError(404, "记忆星不存在")
        finally:
            s.close()
    _bump()
    return {"id": "note:" + key, "updated": True}


def delete_note(key):
    nid = "note:" + key
    with _lock:
        s = _star()
        try:
            cur = s.execute("DELETE FROM star_notes WHERE id=?", (key,))
            if cur.rowcount == 0:
                raise ApiError(404, "记忆星不存在")
            n = s.execute("DELETE FROM star_links WHERE source=? OR target=?", (nid, nid)).rowcount
            s.execute("DELETE FROM star_meta WHERE node_id=?", (nid,))
            s.commit()
        finally:
            s.close()
    _bump()
    return {"deleted": nid, "links_removed": n}


def create_link(body):
    src, dst = body.get("source"), body.get("target")
    label = str(body.get("label") or "").strip()
    if not src or not dst:
        raise ApiError(400, "需要 source 和 target")
    if src == dst:
        raise ApiError(400, "不能连接到自己")
    if len(label) > MAX_LABEL:
        raise ApiError(400, "连线标签最多 %d 字" % MAX_LABEL)
    for n in (src, dst):
        if not node_exists(n):
            raise ApiError(400, "节点不存在: %s" % n)
    a, b = sorted((src, dst))   # 无向连线，规范化顺序以便去重
    with _lock:
        s = _star()
        try:
            if s.execute("SELECT 1 FROM star_links WHERE source=? AND target=?",
                         (a, b)).fetchone():
                raise ApiError(409, "这两颗星已经连过线了")
            lid = uuid.uuid4().hex
            s.execute("INSERT INTO star_links(id, source, target, label, created_at) "
                      "VALUES(?,?,?,?,?)", (lid, a, b, label, _now()))
            s.commit()
        finally:
            s.close()
    _bump()
    return {"id": lid, "source": a, "target": b, "label": label}


def update_link(lid, body):
    label = str(body.get("label") or "").strip()
    if len(label) > MAX_LABEL:
        raise ApiError(400, "连线标签最多 %d 字" % MAX_LABEL)
    with _lock:
        s = _star()
        try:
            cur = s.execute("UPDATE star_links SET label=? WHERE id=?", (label, lid))
            s.commit()
            if cur.rowcount == 0:
                raise ApiError(404, "连线不存在")
        finally:
            s.close()
    _bump()
    return {"id": lid, "label": label}


def delete_link(lid):
    with _lock:
        s = _star()
        try:
            cur = s.execute("DELETE FROM star_links WHERE id=?", (lid,))
            s.commit()
            if cur.rowcount == 0:
                raise ApiError(404, "连线不存在")
        finally:
            s.close()
    _bump()
    return {"deleted": lid}


# ---------------------------------------------------------------------------
# 无效记忆清理：机器命名 + 无中文 + 正文极短的测试回声，移入回收区（可恢复）
# ---------------------------------------------------------------------------
# 回收区放在 vault 的 .trash 下：Obsidian 自己的回收站约定，点号目录不进图谱。
# 只移动文件、不删除；网关库里没有指向这些 Markdown 的资产行（assets 为空），移走不破坏一致性。
TRASH_ROOT = os.path.join(MEMORY_ROOT, ".trash")
_MACHINE_NAME = re.compile(r"conversation-[0-9a-f]{16}")
_INSIGHT_HEAD = re.compile(r"^#\s*Conversation insight [0-9a-f]+\s*")
_CJK = re.compile(r"[一-鿿]")
_BATCH = re.compile(r"记忆清理-\d{8}-\d{6}")
JUNK_MAX_BODY = 200
JUNK_RULE_TEXT = ("L1/L2 中机器命名（conversation-<16位哈希>.md）、正文不含中文且不超过 %d 字的纪要"
                  % JUNK_MAX_BODY)
_JUNK_RULES = (
    (re.compile(r"E2E|unique-[0-9a-f]{6,}|single msg"), "E2E 回归测试回声"),
    (re.compile(r"REDACTED"), "密钥脱敏测试"),
    (re.compile(r"stream|sub\d+ turn\d+|\bV1\b"), "流式/协议测试"),
    (re.compile(r"Reply with (exactly )?OK", re.I), "探活回复"),
)


def _junk_reason(layer, key, path):
    """只认 L1/L2 根目录下的 conversation-<16位哈希>.md；有中文或正文较长的一律不动。"""
    if layer not in ("l1", "l2") or not _MACHINE_NAME.fullmatch(key):
        return None, ""
    raw = _INSIGHT_HEAD.sub("", _parse_md(path)["body"]).strip()
    body = strip_injected(raw)
    if not body:
        return "仅客户端注入内容（无用户文字）", _clip(raw, 80)
    # Multica 运行时把用户消息包在长长的提示词里；用户消息本身只是一句探活时也算噪声
    if "for a Multica workspace" in body:
        m = re.search(r"User message:\s*(.*?)\s*(?:To include a file|##|$)", body, re.S)
        if m and len(m.group(1).strip()) <= 20:
            return "Multica 连通性测试", m.group(1).strip()
        return None, body
    if len(body) > JUNK_MAX_BODY or _CJK.search(body):
        return None, body
    for rx, why in _JUNK_RULES:
        if rx.search(body):
            return why, body
    return "机器命名、无中文、正文过短", body


def cleanup_scan():
    items = []
    for layer in ("l1", "l2"):
        for key, path in _layer_files(layer):
            why, body = _junk_reason(layer, key, path)
            if why:
                items.append({"id": "%s:%s" % (layer, key), "layer": layer, "reason": why,
                              "path": os.path.relpath(path, MEMORY_ROOT), "preview": _clip(body, 80)})
    by = {}
    for it in items:
        by[it["reason"]] = by.get(it["reason"], 0) + 1
    return {"count": len(items), "by_reason": by, "items": items, "batches": cleanup_batches(),
            "rule": JUNK_RULE_TEXT}


def cleanup_batches():
    out = []
    if not os.path.isdir(TRASH_ROOT):
        return out
    for name in sorted(os.listdir(TRASH_ROOT), reverse=True):
        mf = os.path.join(TRASH_ROOT, name, "manifest.json")
        if not _BATCH.fullmatch(name) or not os.path.isfile(mf):
            continue
        try:
            with open(mf, encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        out.append({"batch": name, "created_at": m.get("created_at"), "count": len(m.get("items", [])),
                    "restored": bool(m.get("restored_at")), "restored_at": m.get("restored_at")})
    return out


def cleanup_apply(body):
    """POST /api/memory/cleanup —— {ids:[...]} 或 {all:true}。每个 id 都重新判定，不是垃圾的拒绝。"""
    scan = {it["id"]: it for it in cleanup_scan()["items"]}
    if body.get("all"):
        ids = list(scan)
    else:
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids:
            raise ApiError(400, "需要 ids 或 all:true")
        bad = [i for i in ids if i not in scan]
        if bad:
            raise ApiError(400, "这些不符合清理规则，拒绝移动: %s" % ", ".join(map(str, bad[:5])))
    if not ids:
        return {"moved": 0, "batch": None}
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    batch = "记忆清理-" + ts
    root = os.path.join(TRASH_ROOT, batch)
    moved = []
    with _lock:
        for nid in ids:
            it = scan[nid]
            src = os.path.join(MEMORY_ROOT, it["path"])
            dst = os.path.join(root, it["path"])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            _md_cache.pop(src, None)
            moved.append({"id": nid, "from": it["path"], "reason": it["reason"], "preview": it["preview"]})
        with open(os.path.join(root, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"batch": batch, "created_at": _now(), "rule": JUNK_RULE_TEXT,
                       "items": moved}, f, ensure_ascii=False, indent=1)
    _bump()
    return {"moved": len(moved), "batch": batch}


def cleanup_restore(body):
    batch = str(body.get("batch") or "")
    if not _BATCH.fullmatch(batch):
        raise ApiError(400, "批次名不正确")
    root = os.path.join(TRASH_ROOT, batch)
    mf = os.path.join(root, "manifest.json")
    if not os.path.isfile(mf):
        raise ApiError(404, "回收批次不存在")
    with open(mf, encoding="utf-8") as f:
        m = json.load(f)
    restored, conflicts = 0, []
    with _lock:
        for it in m.get("items", []):
            rel = it.get("from") or ""
            src, dst = os.path.join(root, rel), os.path.join(MEMORY_ROOT, rel)
            base = os.path.realpath(MEMORY_ROOT)
            if os.path.commonpath([os.path.realpath(dst), base]) != base or not os.path.isfile(src):
                continue
            if os.path.exists(dst):
                conflicts.append(rel)
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            restored += 1
        m["restored_at"] = _now()
        with open(mf, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=1)
    _bump()
    return {"restored": restored, "conflicts": conflicts}


# ---------------------------------------------------------------------------
# 备份 / 恢复（只涉及面板自建的数据：记忆星、手动连线、星标注）
# ---------------------------------------------------------------------------

def export_user_data():
    s = _star()
    try:
        return {
            "format": "memory-constellation-backup", "version": 1, "exported_at": _now(),
            "notes": [dict(r) for r in s.execute("SELECT * FROM star_notes ORDER BY created_at")],
            "links": [dict(r) for r in s.execute("SELECT * FROM star_links ORDER BY created_at")],
            "meta": [dict(r) for r in s.execute("SELECT * FROM star_meta ORDER BY node_id")],
        }
    finally:
        s.close()


def import_user_data(body):
    """合并导入：已存在的记忆星/连线跳过，标注按 node_id 覆盖。指向已不存在节点的连线跳过。"""
    if body.get("format") != "memory-constellation-backup":
        raise ApiError(400, "不是记忆星图备份文件")
    notes, links, meta = body.get("notes") or [], body.get("links") or [], body.get("meta") or []
    if not all(isinstance(x, list) for x in (notes, links, meta)):
        raise ApiError(400, "备份文件结构不正确")
    res = {"notes": 0, "links": 0, "meta": 0, "skipped": 0}
    with _lock:
        s = _star()
        try:
            for n in notes:
                try:
                    f = _clean_note(n, partial=False)
                except ApiError:
                    res["skipped"] += 1
                    continue
                nid = str(n.get("id") or "")
                if not re.fullmatch(r"[0-9a-f]{32}", nid):
                    res["skipped"] += 1
                    continue
                cur = s.execute(
                    "INSERT OR IGNORE INTO star_notes(id, team_id, title, content, created_at, "
                    "updated_at) VALUES(?,?,?,?,?,?)",
                    (nid, f.get("team_id"), f["title"], f["content"],
                     n.get("created_at") or _now(), n.get("updated_at") or _now()))
                res["notes"] += cur.rowcount
            s.commit()
        finally:
            s.close()
    # 记忆星先落库，连线与标注才能通过存在性校验
    with _lock:
        s = _star()
        try:
            for l in links:
                src, dst = l.get("source"), l.get("target")
                if not (isinstance(src, str) and isinstance(dst, str)) or src == dst \
                        or not node_exists(src) or not node_exists(dst):
                    res["skipped"] += 1
                    continue
                a, b = sorted((src, dst))
                cur = s.execute(
                    "INSERT OR IGNORE INTO star_links(id, source, target, label, created_at) "
                    "VALUES(?,?,?,?,?)", (uuid.uuid4().hex, a, b,
                                          str(l.get("label") or "")[:MAX_LABEL],
                                          l.get("created_at") or _now()))
                res["links"] += cur.rowcount
            for m in meta:
                nid = m.get("node_id")
                if not isinstance(nid, str) or not node_exists(nid):
                    res["skipped"] += 1
                    continue
                try:
                    tg = _clean_tags(json.loads(m.get("tags") or "[]")
                                     if isinstance(m.get("tags"), str) else m.get("tags") or [])
                    imp = max(0, min(int(m.get("importance") or 0), 5))
                except (ApiError, ValueError, TypeError):
                    res["skipped"] += 1
                    continue
                s.execute(
                    "INSERT INTO star_meta(node_id, pinned, hidden, importance, tags, comment, "
                    "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET "
                    "pinned=excluded.pinned, hidden=excluded.hidden, "
                    "importance=excluded.importance, tags=excluded.tags, "
                    "comment=excluded.comment, updated_at=excluded.updated_at",
                    (nid, 1 if m.get("pinned") else 0, 1 if m.get("hidden") else 0, imp,
                     json.dumps(tg, ensure_ascii=False),
                     str(m.get("comment") or "")[:MAX_COMMENT], m.get("updated_at") or _now()))
                res["meta"] += 1
            s.commit()
        finally:
            s.close()
    _bump()
    return res


# ---------------------------------------------------------------------------
# 关系图 / 记忆资产 / 完整对话记录（只读，全部是新增接口；graph() 的行为一点没动）
#
# 关系图只画「团队 → 身份卡 → Key(agent)」三层加一个公共记忆桶，刻意不再有
# layer:l1..l4 行星——那是 graph() 里的旧画法，这里不要。
# ---------------------------------------------------------------------------

INJ_LOG = os.path.join(MEMORY_ROOT, ".runtime", "vector", "injections.jsonl")
INJ_TAIL = 5000          # 注入日志只读最近这么多行（文件本身也只保留几千行）


def _inj_stats(tail=INJ_TAIL):
    """现场扫注入日志：每把 Key 注入过几次、每张记忆卡片被注入过几次、被哪些 Key 用过。
    读法同 agent_knowledge.recent()：只读文件尾部若干行，不建索引、不落盘。"""
    out = {"by_key": {}, "by_card": {}, "card_keys": {}, "lines": 0, "log_exists": False}
    try:
        with open(INJ_LOG, encoding="utf-8") as f:
            lines = f.readlines()[-max(1, int(tail)):]
        out["log_exists"] = True
    except OSError:
        return out
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        out["lines"] += 1
        kid = r.get("key_id")
        if kid:
            out["by_key"][kid] = out["by_key"].get(kid, 0) + 1
        name = r.get("key_name") or (("Key " + str(kid)[:8]) if kid else None)
        for c in r.get("cards") or []:
            cid = c.get("id") if isinstance(c, dict) else None
            if not cid:
                continue
            out["by_card"][cid] = out["by_card"].get(cid, 0) + 1
            if name and name not in out["card_keys"].setdefault(cid, []):
                out["card_keys"][cid].append(name)
    return out


def _memory_counts():
    """向量库现场统计归属：(每张身份卡的卡片数, 每个团队的公共卡片数, 全局公共卡片数, 总数,
    每个 source_id 的卡片数)。归属一律走 memory_vector.owner_of（人工改过的归属优先，
    身份卡合并/删除后顺着 resolve_card 找到现在的归属）。"""
    import memory_vector as mv          # 延迟导入：mv 依赖本模块，顶层 import 会成环
    meta = mv._jload(mv.CARD_META_FILE, {})
    with mv._lock:
        index = list(mv._store["index"])
    by_card, by_team_public, by_source = {}, {}, {}
    public = 0
    for it in index:
        d = it["data"]
        sid = d.get("source_id") or ""
        by_source[sid] = by_source.get(sid, 0) + 1
        owner = mv.owner_of(d, meta)
        if owner:
            by_card[owner] = by_card.get(owner, 0) + 1
        elif mv.resolve_team(d.get("team_id")):
            t = mv.resolve_team(d.get("team_id"))
            by_team_public[t] = by_team_public.get(t, 0) + 1
        else:
            public += 1
    return by_card, by_team_public, public, len(index), by_source


def _active_key_rows(con):
    """启用中、未撤销的 Key。绑哪张身份卡以代理附表 api_key_meta 为准，没有再看网关自己的列。
    只取 id / 显示名 / 绑卡，绝不读 plaintext——明文不允许出现在任何响应里。"""
    cols = {r[1] for r in con.execute("PRAGMA table_info(api_key_meta)")}
    meta_card = "m.identity_card_id" if "identity_card_id" in cols else "NULL"
    meta_name = "m.display_name" if "display_name" in cols else "NULL"
    kcols = {r[1] for r in con.execute("PRAGMA table_info(api_keys)")}
    own_card = "k.identity_card_id" if "identity_card_id" in kcols else "NULL"
    return con.execute(
        "SELECT k.id id, k.team_id team_id, COALESCE(%s, %s) card_id, %s display_name "
        "FROM api_keys k LEFT JOIN api_key_meta m ON m.key_id = k.id "
        "WHERE k.enabled = 1 AND k.revoked_at IS NULL" % (meta_card, own_card, meta_name)
    ).fetchall()


def _key_label(row):
    """Key 在图上的名字：管理员起的显示名，没有就用 id 前 8 位——永远不是明文密钥。"""
    return (row["display_name"] or "").strip() or ("Key " + str(row["id"])[:8])


def relation_graph(team_id=None):
    """GET /api/memory/relation-graph —— 只读关系图：团队 → 身份卡 → Key(agent) + 公共桶。
    只统计 status='active' 的团队与身份卡、enabled=1 且未撤销的 Key；不含 layer 节点。"""
    team_id = (team_id or "").strip() or None
    nodes, links = [], []
    inj = _inj_stats()
    by_card, by_team_public, public_count, total, by_source = _memory_counts()

    con = _gw()
    try:
        teams, slugs = {}, {}
        for t in con.execute("SELECT id, name, slug FROM teams WHERE status='active'"):
            if team_id and t["id"] != team_id:
                continue
            slugs[t["id"]] = t["slug"] or ""
            name = t["name"] or ""
            teams[t["id"]] = name if name and "�" not in name else (t["slug"] or t["id"])
        cards = {}
        for c in con.execute("SELECT id, team_id, name, role FROM identity_cards "
                             "WHERE status='active'"):
            if c["team_id"] not in teams:
                continue
            cards[c["id"]] = dict(team_id=c["team_id"], name=c["name"] or c["id"],
                                  role=c["role"] or "", keys=0)
        keys = [r for r in _active_key_rows(con) if r["team_id"] in teams]
    finally:
        con.close()

    for k in keys:
        if k["card_id"] in cards:
            cards[k["card_id"]]["keys"] += 1

    for tid, name in teams.items():
        nodes.append({"id": "team:" + tid, "type": "team", "name": name, "team_id": tid, "slug": slugs.get(tid, ""),
                      "memory_count": by_team_public.get(tid, 0)})
    for cid, c in cards.items():
        nodes.append({"id": "card:" + cid, "type": "card", "name": c["name"], "role": c["role"],
                      "team_id": c["team_id"], "key_count": c["keys"],
                      "memory_count": by_card.get(cid, 0)})
        links.append({"source": "team:" + c["team_id"], "target": "card:" + cid,
                      "kind": "member", "weight": by_card.get(cid, 0)})
    for k in keys:
        cid = k["card_id"] if k["card_id"] in cards else None
        # agent 存的卡片 source_id 是 "agent:<身份卡id>"（没绑卡时是 "agent:<团队id>"）。
        # 日志分不出同一张身份卡下是哪把 Key 存的，所以存卡数只精确到身份卡：granularity="card"
        saved = by_source.get("agent:" + (cid or k["team_id"]), 0)
        nid = "key:" + k["id"]
        shots = inj["by_key"].get(k["id"], 0)
        nodes.append({"id": nid, "type": "agent", "name": _key_label(k), "key_id": k["id"],
                      "card_id": cid, "team_id": k["team_id"], "saved_count": saved,
                      "granularity": "card", "injected_count": shots})
        if cid:
            links.append({"source": "card:" + cid, "target": nid, "kind": "binds",
                          "weight": shots})
        else:
            # 没绑身份卡的 Key 不让它飘着，直接挂在团队上（前端可按 kind 区分）
            links.append({"source": "team:" + k["team_id"], "target": nid, "kind": "unbound",
                          "weight": shots})
    nodes.append({"id": "public", "type": "public", "name": "公共记忆",
                  "memory_count": public_count})

    return {"nodes": nodes, "links": links, "team_id": team_id,
            "counts": {"teams": len(teams), "cards": len(cards), "keys": len(keys),
                       "public": public_count, "memory_total": total},
            "injections": {"scanned_lines": inj["lines"], "log_exists": inj["log_exists"]},
            "built_at": _now()}


def memory_assets(team_id=None):
    """GET /api/memory/assets —— 团队 → 身份卡 两级树 + 顶层公共桶。
    total 恒等于向量库条目总数；树上各项加 public 加 unassigned 之和也等于 total（便于对账）。"""
    team_id = (team_id or "").strip() or None
    by_card, by_team_public, public_count, total, _ = _memory_counts()

    con = _gw()
    try:
        trows = [t for t in con.execute(
            "SELECT id, name, slug FROM teams WHERE status='active' ORDER BY name")
            if not team_id or t["id"] == team_id]
        crows = list(con.execute(
            "SELECT id, team_id, name, role FROM identity_cards WHERE status='active' "
            "ORDER BY name"))
    finally:
        con.close()

    teams, accounted = [], public_count
    for t in trows:
        name = t["name"] or ""
        cs = []
        for c in crows:
            if c["team_id"] != t["id"]:
                continue
            n = by_card.get(c["id"], 0)
            accounted += n
            cs.append({"id": c["id"], "name": c["name"] or c["id"], "role": c["role"] or "",
                       "memory_count": n})
        tp = by_team_public.get(t["id"], 0)
        accounted += tp
        teams.append({"id": t["id"],
                      "name": name if name and "�" not in name else (t["slug"] or t["id"]),
                      "cards": cs, "public_count": tp,
                      "memory_count": tp + sum(c["memory_count"] for c in cs)})
    out = {"teams": teams, "public": {"memory_count": public_count}, "total": total}
    if team_id:
        out["team_id"] = team_id
        out["accounted"] = accounted
    else:
        # 归属指向已停用/已不存在的身份卡或团队的卡片：不丢、不并进公共，单独一项说清楚
        out["unassigned"] = {
            "memory_count": max(0, total - accounted),
            "note": "归属指向已停用或已不存在的身份卡/团队的卡片，未并入上面任何一项"}
        out["accounted"] = accounted
    return out


# ---------------------------------------------------------------------------
# 完整对话记录
#
# 旧的会话详情（_node_detail 的 conv 分支）只给 request_text()，也就是「最后一条用户
# 消息」的 1500 字裁剪版。WorkBuddy 这类客户端被压缩上下文后，最后一条用户消息往往只是
# 「Please continue …」，几十条工具调用和十几 KB 的前情摘要全看不见。
# 这里新写一套完整解析：两种协议都认，逐条消息给摘要 + 工具名，另给够长的最后一条用户消息。
# memory_vector._turns_from_request 保持原样（提炼流程依赖它「只要 user/assistant 文本」的行为）。
# ---------------------------------------------------------------------------

MSG_TEXT_CAP = 2000         # 单条消息摘要上限
MSG_TOOL_CAP = 800          # 单条工具参数 / 结果摘要上限
USER_FULL_CAP = 8000        # 最后一条用户消息给到这么长
CONT_CTX_CAP = 8000         # 自动继续带的前情摘要给到这么长
MSG_PER_ROUND = 200         # 一轮最多列这么多条消息

_SUMMARY_BLOCK = re.compile(
    r"<conversation_history_summary>([\s\S]*?)</conversation_history_summary>", re.I)
_COMPACT_BLOCK = re.compile(
    r"<system-reminder[^>]*compact-summary[^>]*>([\s\S]*?)</system-reminder>", re.I)

# 「自动继续」的几种常见写法。除了客户端原模原样的模板句，其余只在消息本身很短
# （去壳后不超过 AUTO_CONT_MAX 字）时才认，否则「继续写第二章……」这种真用户指令会被误判。
# 匹配不上就老老实实当普通用户消息处理。
AUTO_CONT_MAX = 400
_AUTO_CONT_PATTERNS = (
    ("claude-compact", re.compile(
        r"please\s+continue\s+with\s+the\s+conversation\s+based\s+on\s+the\s+summariz", re.I)),
    ("please-continue", re.compile(
        r"^\s*(?:please\s+)?continue(?:\s+(?:from|with|the)\b[^\n]{0,80})?[\s.!]*$", re.I)),
    ("resume", re.compile(
        r"^\s*(?:resume|carry\s+on|go\s+on|keep\s+going)\b[^\n]{0,80}$", re.I)),
    ("zh-context-continue", re.compile(
        r"(?:根据|基于|按照)以上(?:总结(?:的)?)?(?:上下文|内容|摘要|对话)?(?:继续|接着)")),
    ("zh-continue", re.compile(
        r"^\s*(?:请)?继续(?:上面|上文|刚才|之前)?的?(?:对话|工作|任务|内容)?[\s。.!！~]*$")),
)


def _detect_auto_continuation(text):
    """命中的模式名；没命中返回 None（按普通用户消息处理）。"""
    raw = (text or "").strip()
    if not raw:
        return None
    for name, rx in _AUTO_CONT_PATTERNS:
        if name == "claude-compact":
            if rx.search(raw):            # 客户端模板句，长度不限
                return name
            continue
        if len(raw) <= AUTO_CONT_MAX and rx.search(raw):
            return name
    return None


def _continuation_context(msgs):
    """自动继续带的前情摘要：从后往前找 <conversation_history_summary> 或
    <system-reminder ... compact-summary> 块。"""
    for m in reversed(msgs):
        if not isinstance(m, dict) or m.get("role") not in ("user", "system"):
            continue
        raw = _blocks_text(m.get("content")) or ""
        for rx in (_SUMMARY_BLOCK, _COMPACT_BLOCK):
            hit = rx.search(raw)
            if hit and hit.group(1).strip():
                return _clip(_TAG.sub("", hit.group(1)).strip(), CONT_CTX_CAP)
    return None


def _tool_name_map(msgs):
    """tool_call_id / tool_use_id → 工具名。OpenAI 的 role=tool 消息和 Anthropic 的
    tool_result 块都只带 id，名字要回头到发起那条助手消息里找。"""
    out = {}
    for m in msgs:
        if not isinstance(m, dict):
            continue
        for tc in m.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("id"):
                out[tc["id"]] = (tc.get("function") or {}).get("name") or tc.get("name") or "?"
        c = m.get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id"):
                    out[b["id"]] = b.get("name") or "?"
    return out


def _summarize(text, cap):
    text = text or ""
    return (text, False) if len(text) <= cap else (text[:cap] + "…", True)


def _as_text(v):
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    if isinstance(v, list):
        return _blocks_text(v) or json.dumps(v, ensure_ascii=False)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def turns_full(raw, msg_limit=MSG_PER_ROUND):
    """一次请求体 → 完整消息列表。OpenAI 风格（messages / assistant.tool_calls / role=tool）
    与 Anthropic 风格（content 数组里的 tool_use / tool_result / text 块）都认。
    返回 (消息列表, 统计)。系统提示词不展开（动辄几十 KB），只记字数。"""
    empty = {"messages": 0, "shown": 0, "system_chars": 0, "tool_calls": 0,
             "tool_results": 0, "protocol": "unknown", "parsed": False,
             "msg_limit": msg_limit}
    obj = _load_json(raw)
    if not isinstance(obj, dict):
        return [], empty
    msgs = obj.get("messages")
    if not isinstance(msgs, list):
        inp = obj.get("input")
        msgs = [{"role": "user", "content": inp}] if isinstance(inp, str) else \
            (inp if isinstance(inp, list) else [])
    sys_chars = len(_as_text(obj.get("system")))
    names = _tool_name_map(msgs)
    proto = set()
    out, n_calls, n_res = [], 0, 0
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role") or "user"
        if role in ("system", "developer"):
            sys_chars += len(_as_text(m.get("content")))
            continue
        calls, results, texts = [], [], []
        for tc in m.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            proto.add("openai")
            fn = tc.get("function") or {}
            s, cut = _summarize(_as_text(fn.get("arguments") if "arguments" in fn
                                         else tc.get("input")), MSG_TOOL_CAP)
            calls.append({"name": fn.get("name") or tc.get("name") or "?",
                          "args_summary": s, "truncated": cut})
        c = m.get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, str):
                    texts.append(b)
                    continue
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "tool_use":
                    proto.add("anthropic")
                    s, cut = _summarize(_as_text(b.get("input")), MSG_TOOL_CAP)
                    calls.append({"name": b.get("name") or "?", "args_summary": s,
                                  "truncated": cut})
                elif bt == "tool_result":
                    proto.add("anthropic")
                    s, cut = _summarize(_as_text(b.get("content")), MSG_TOOL_CAP)
                    results.append({"name": names.get(b.get("tool_use_id")) or "?",
                                    "result_summary": s, "truncated": cut,
                                    "is_error": bool(b.get("is_error"))})
                elif bt in ("thinking", "redacted_thinking"):
                    continue                        # 思考内容不展开
                else:
                    t = b.get("text") or b.get("input_text") or ""
                    if isinstance(t, str) and t:
                        texts.append(t)
        elif isinstance(c, str) and c:
            texts.append(c)
        if role == "tool":                          # OpenAI 风格：整条消息就是一个工具结果
            proto.add("openai")
            s, cut = _summarize("\n".join(texts), MSG_TOOL_CAP)
            results.append({"name": names.get(m.get("tool_call_id")) or "?",
                            "result_summary": s, "truncated": cut, "is_error": False})
            texts = []
        body = "\n".join(t for t in texts if t)
        shown = strip_injected(body)
        s, cut = _summarize(shown or body, MSG_TEXT_CAP)
        n_calls += len(calls)
        n_res += len(results)
        out.append({"role": role, "text_summary": s, "truncated": cut, "chars": len(body),
                    "injected_only": bool(body) and not shown,
                    "tool_calls": calls, "tool_results": results})
    cap = max(1, min(int(msg_limit or MSG_PER_ROUND), 500))
    shown = out[-cap:] if len(out) > cap else out
    return shown, {"messages": len(out), "shown": len(shown), "system_chars": sys_chars,
                   "tool_calls": n_calls, "tool_results": n_res,
                   "protocol": "+".join(sorted(proto)) or "plain", "parsed": True,
                   "msg_limit": cap}


def _last_user_full(msgs):
    """最后一条真正的用户消息，完整给（只按 USER_FULL_CAP 截）。
    整条都是注入内容的跳过，继续往前找；实在只有注入内容就退回原文，免得什么都看不到。"""
    for m in reversed(msgs):
        if not isinstance(m, dict) or (m.get("role") or "user") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                       for b in c):
            continue                       # Anthropic 把工具结果也塞在 user 角色里，不算用户发言
        body = _blocks_text(c)
        shown = strip_injected(body)
        if shown:
            return _summarize(shown, USER_FULL_CAP) + (False,)
        if body:
            return _summarize(body, USER_FULL_CAP) + (True,)
    return "", False, False


def _round_reply(row, raw, team_id):
    """回复：先 L0，再代理补记的流式回复，都没有就说清楚为什么没有。"""
    import memory_vector as mv
    if row["l0_reply_path"]:
        t = _l0_text(row["l0_reply_path"], "rep")
        if (t or "").strip():
            return t, "l0", None
    try:
        turns = mv._turns_from_request(raw or "")
        first = next((t for role, t in turns if role == "user"), None)
        if first and team_id:
            captured, _ = mv._captured_replies()
            hit = captured.get((team_id, mv._sha(first)[:16], len(turns)))
            if (hit or "").strip():
                return hit, "proxy_capture", None
    except Exception:
        pass
    return None, "unavailable", (
        "网关只落请求、不落流式回复；这一轮也没被代理补记到——"
        "通常是客户端直连了 8096，没走 8200 这个入口。")


def conversation(node_id, limit=20, offset=0, msg_limit=MSG_PER_ROUND):
    """GET /api/memory/conversation?id=conv:<会话id> —— 一条会话的完整记录。
    每一轮都重新解析 l0_request_path 指向的原始请求，给出逐条消息摘要、工具名、
    完整的最后一条用户消息、自动继续识别和回复。外层数组叫 rounds（每轮里面才是 turns）。"""
    kind, key = _split_id(node_id or "")
    if kind != "conv":
        raise ApiError(400, "id 必须是 conv:<会话id>")
    try:
        limit = max(1, min(int(limit or 20), 50))
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        raise ApiError(400, "offset/limit 必须是整数")

    con = _gw()
    try:
        rows = con.execute(
            "SELECT turn_id, turn_seq, team_id, final_status, created_at, completed_at, "
            "l0_request_path, l0_reply_path FROM turn_ledger WHERE conversation_id=? "
            "ORDER BY turn_seq, created_at", (key,)).fetchall()
        if not rows:
            raise ApiError(404, "会话不存在: " + node_id)
        team_id = rows[0]["team_id"]
        tr = con.execute("SELECT name, slug FROM teams WHERE id=?", (team_id,)).fetchone()
        team_name = None
        if tr:
            team_name = tr["name"] if tr["name"] and "�" not in tr["name"] else tr["slug"]
    finally:
        con.close()

    out = []
    for r in rows[offset:offset + limit]:
        raw = _read_l0(r["l0_request_path"]) if r["l0_request_path"] else None
        obj = _load_json(raw) if raw else None
        msgs = (obj.get("messages") if isinstance(obj, dict) else None) or []
        if not isinstance(msgs, list):
            msgs = []
        turns, st = turns_full(raw, msg_limit) if raw else ([], dict(
            messages=0, shown=0, system_chars=0, tool_calls=0, tool_results=0,
            protocol="unknown", parsed=False, msg_limit=msg_limit))
        full, full_cut, inj_only = _last_user_full(msgs)
        pat = _detect_auto_continuation(full)
        reply, src, why = _round_reply(r, raw, team_id)
        rd = {"seq": r["turn_seq"], "turn_id": r["turn_id"], "status": r["final_status"],
              "created_at": r["created_at"], "completed_at": r["completed_at"],
              "model": obj.get("model") if isinstance(obj, dict) else None,
              "turns": turns, "stats": st,
              "user_text_full": full, "user_text_truncated": full_cut,
              "user_text_injected_only": inj_only,
              "is_auto_continuation": bool(pat), "continuation_pattern": pat,
              "continuation_context": _continuation_context(msgs) if pat else None,
              "reply": reply, "reply_source": src,
              "request_bytes": len(raw) if raw else 0,
              "l0_missing": bool(r["l0_request_path"]) and raw is None}
        if why:
            rd["reply_reason"] = why
        out.append(rd)
    return {"id": node_id, "conversation_id": key, "team_id": team_id, "team_name": team_name,
            "turn_count": len(rows), "offset": offset, "limit": limit, "shown": len(out),
            "first_at": rows[0]["created_at"], "last_at": rows[-1]["created_at"],
            "rounds": out}
