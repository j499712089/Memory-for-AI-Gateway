# -*- coding: utf-8 -*-
"""Bot 给客户端的收件箱：Bot（或后台代为等待的提问）主动给接了 MCP 的客户端留言。

MCP 是「客户端问、服务器答」，服务器不能凭空把消息塞给客户端，所以留言走三条送达路径：
  1. check_inbox 工具主动取（取走即标已读）；
  2. 任何工具结果里附一行「你有 N 条未读留言」提示（agent_tools.call 加顶层键 inbox_hint）；
  3. 下一次经网关的模型请求里注入「Bot 留言」段（agent_knowledge.prepare，注入后标已送达，不重复注入）。

存储：<VEC_DIR>\\bot_inbox.jsonl，只追加的事件日志，状态由回放得出。事件：
  posted    {"ev":"posted","v":1,"id":"bi_<12hex>","at","to_card"(可空),"to_key"(可空),"from_card"(可空),"task_id"(可空),"text"}
  read      {"ev":"read","v":1,"id","at","key"}       这把 Key 已经通过 check_inbox 取走
  delivered {"ev":"delivered","v":1,"id","at","key"}  这把 Key 的一次模型请求里已经注入过
「已读」「已送达」都按 Key 分别记：同一张身份卡下的几把 Key 各自独立。
收件人二选一或都有：to_key（某把 Key）或 to_card（某张身份卡，绑在它上面的 Key 都能看到）。
认不出的事件种类一律跳过，坏行跳过，旧数据照常能读。
"""
import json
import os
import threading
import time
import uuid
from urllib.parse import parse_qs, urlsplit

TEXT_MAX = 2000           # 单条留言上限（字符）
NOTE_CLIP = 300           # 注入时单条留言的截断长度
INJECT_ITEMS = 3          # 注入段最多几条
INJECT_MAX = 500          # 注入段总长上限（含表头，字符）
HEAD = "【Bot 留言】"

_lock = threading.RLock()
_dir = None               # None = memory_vector.VEC_DIR
_resolver = None          # None = memory_vector.resolve_card + identity_card_names；给了则 (cid) -> 现在的身份卡 ID 或 None
_keys = None              # None = memory_constellation._active_key_rows；给了则 () -> [{"id","card_id","name"}]
_names = None             # None = memory_vector.identity_card_names；给了则 () -> {card_id: 名字}
_cache = {"key": None, "state": None}


class InboxError(Exception):
    """业务错误：message 可直接返回给调用方；status 是建议的 HTTP 状态。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def configure(directory=None, resolver=None, keys=None, names=None):
    """测试 / 启动时指定存储目录与各解析函数。"""
    global _dir, _resolver, _keys, _names
    with _lock:
        _dir = directory
        _resolver = resolver
        _keys = keys
        _names = names
        _cache.update(key=None, state=None)


def _vec_dir():
    if _dir:
        return _dir
    import memory_vector as mv                       # 延迟导入：纯存储测试不必拉起向量模型
    return mv.VEC_DIR


def _file():
    return os.path.join(_vec_dir(), "bot_inbox.jsonl")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _clip(s, n):
    """截断到不超过 n 个字符（含省略号）。"""
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:max(0, n - 1)] + "…"


def _card(cid):
    """身份卡归一：返回现在的身份卡 ID；不存在或已删除返回 None。"""
    cid = str(cid or "").strip()
    if not cid:
        return None
    if _resolver is not None:
        return _resolver(cid)
    import memory_vector as mv
    card, gone = mv.resolve_card(cid)
    if gone or not card:
        return None
    return card if card in mv.identity_card_names() else None


def _key_rows():
    """启用中、未撤销的 Key：[{"id", "card_id", "name"}]。name 是显示名（没有就是 Key xxxx 的标签），绝不含明文。"""
    if _keys is not None:
        return list(_keys())
    import memory_constellation as mc
    con = mc._gw()
    try:
        rows = mc._active_key_rows(con)
        return [{"id": r["id"], "card_id": r["card_id"], "name": mc._key_label(r)} for r in rows]
    finally:
        con.close()


def _names_map():
    if _names is not None:
        return dict(_names())
    try:
        import memory_vector as mv
        return mv.identity_card_names()
    except Exception:
        return {}


def _resolve_to(to):
    """收件人：先当身份卡 ID；不是则按 Key 名匹配。返回 {"to_card", "to_key"}；找不到 404，重名 409。"""
    q = str(to or "").strip()
    if not q:
        raise InboxError("收件人 to 不能为空", 400)
    card = _card(q)
    if card:
        return {"to_card": card, "to_key": None}
    hit = [k for k in _key_rows() if k["name"] == q]
    if not hit:
        raise InboxError("收件人「%s」既不是身份卡，也不是启用中的 Key 名字" % _clip(q, 40), 404)
    if len(hit) > 1:
        raise InboxError("「%s」对应多把 Key，请改用身份卡 ID" % _clip(q, 40), 409)
    k = hit[0]
    return {"to_card": _card(k["card_id"]) if k.get("card_id") else None, "to_key": k["id"]}


# ---------------------------------------------------------------------------
# 读：回放事件日志（按文件 mtime + 大小缓存）
# ---------------------------------------------------------------------------

def _read_events():
    path = _file()
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue                                  # 坏行跳过
    return out


def _state():
    path = _file()
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (path, None, None)
    if _cache["key"] == key and _cache["state"] is not None:
        return _cache["state"]
    msgs, order = {}, []
    for ev in _read_events():
        kind = ev.get("ev")
        mid = ev.get("id")
        if not mid:
            continue
        if kind == "posted":
            if mid in msgs:
                continue
            msgs[mid] = {"id": mid, "at": ev.get("at"), "to_card": ev.get("to_card") or None,
                         "to_key": ev.get("to_key") or None, "from_card": ev.get("from_card") or None,
                         "task_id": ev.get("task_id") or None, "text": ev.get("text") or "",
                         "read": set(), "delivered": set()}
            order.append(mid)
        elif kind in ("read", "delivered"):
            m = msgs.get(mid)
            if m and ev.get("key"):
                m[kind].add(ev["key"])
    state = {"msgs": msgs, "order": order}
    _cache.update(key=key, state=state)
    return state


def _visible(m, key_id, card_id):
    return bool(key_id and m["to_key"] == key_id) or bool(card_id and m["to_card"] == card_id)


def _row(m, key_id=None):
    return {"id": m["id"], "to_card": m["to_card"], "to_key": m["to_key"], "from_card": m["from_card"],
            "task_id": m["task_id"], "text": m["text"], "at": m["at"],
            "read": bool(key_id and key_id in m["read"]), "delivered": bool(key_id and key_id in m["delivered"])}


def list_for(key_id=None, card_id=None):
    """发给这把 Key 或它的身份卡的全部留言，按时间先后。read / delivered 是这把 Key 的状态。"""
    with _lock:
        st = _state()
        return [_row(st["msgs"][mid], key_id) for mid in st["order"]
                if _visible(st["msgs"][mid], key_id, card_id)]


def unread_for(key_id, card_id=None):
    """这把 Key（及其身份卡）未读的留言。"""
    if not key_id:
        return []
    return [r for r in list_for(key_id, card_id) if not r["read"]]


def unread_count(key_id, card_id=None):
    return len(unread_for(key_id, card_id))


# ---------------------------------------------------------------------------
# 写：只追加
# ---------------------------------------------------------------------------

def _append(events):
    path = _file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            for ev in events:
                ev.setdefault("v", 1)
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        _cache.update(key=None, state=None)


def deliver(text, to_card=None, to_key=None, from_card=None, task_id=None):
    """写入一条留言（收件人已经解析好）。至少要有一个收件人。返回留言的摘要（不含正文）。"""
    body = str(text or "").strip()
    if not body:
        raise InboxError("留言内容不能为空", 400)
    if len(body) > TEXT_MAX:
        raise InboxError("留言不超过 %d 字" % TEXT_MAX, 400)
    if not (to_card or to_key):
        raise InboxError("没有收件人", 400)
    ev = {"ev": "posted", "id": "bi_" + uuid.uuid4().hex[:12], "at": _now(),
          "to_card": to_card or None, "to_key": to_key or None,
          "from_card": (_card(from_card) if from_card else None) or None,
          "task_id": (str(task_id)[:64] if task_id else None) or None, "text": body}
    _append([ev])
    return {k: ev[k] for k in ("id", "at", "to_card", "to_key", "from_card", "task_id")}


def post(to, text, from_card=None, task_id=None):
    """留给 to（身份卡 ID 或 Key 名字）。找不到收件人 → InboxError 404。"""
    return deliver(text, from_card=from_card, task_id=task_id, **_resolve_to(to))


def _mark(kind, ids, key_id):
    if not key_id or not ids:
        return 0
    with _lock:
        st = _state()
        todo = [mid for mid in dict.fromkeys(ids)
                if mid in st["msgs"] and key_id not in st["msgs"][mid][kind]]
    if todo:
        _append([{"ev": kind, "id": mid, "at": _now(), "key": key_id} for mid in todo])
    return len(todo)


def mark_read(ids, key_id):
    """check_inbox 取走：这把 Key 已读。"""
    return _mark("read", ids, key_id)


def mark_delivered(ids, key_id):
    """注入过：这把 Key 的一次模型请求里已经送达，之后不再重复注入（check_inbox 仍能看到直到已读）。"""
    return _mark("delivered", ids, key_id)


# ---------------------------------------------------------------------------
# 注入：「Bot 留言」段，最多 3 条、总长 500 字（含表头）
# ---------------------------------------------------------------------------

def inject_pick(card_id=None, key_id=None):
    """这把 Key 还没读、也没送达过的留言，按时间先后取。返回 (文字, 被取的留言 id 列表)；没有返回 ("", [])。
    注入成功后要调 mark_delivered(ids, key_id)。"""
    if not key_id:
        return "", []
    with _lock:
        st = _state()
        cand = []
        for mid in st["order"]:
            m = st["msgs"][mid]
            if _visible(m, key_id, card_id) and key_id not in m["delivered"] and key_id not in m["read"]:
                cand.append(m)
    if not cand:
        return "", []
    names = _names_map()
    lines, ids, used = [HEAD], [], len(HEAD)
    for m in cand:
        if len(ids) >= INJECT_ITEMS:
            break
        who = names.get(m["from_card"]) if m["from_card"] else None
        prefix = "%d. 来自 %s：" % (len(ids) + 1, who or "Bot")
        room = INJECT_MAX - used - 1 - len(prefix)           # 1 = 换行
        if room <= 20:
            break
        line = prefix + _clip(m["text"], min(room, NOTE_CLIP))
        lines.append(line)
        used += len(line) + 1
        ids.append(m["id"])
    if not ids:
        return "", []
    return "\n".join(lines), ids


def inject_block(card_id=None, key_id=None):
    """只要文字的版本（同 bot_tasks.inject_block 的写法）。需要标已送达时用 inject_pick。"""
    return inject_pick(card_id, key_id)[0]


# ---------------------------------------------------------------------------
# REST：/api/bot-inbox（路由与管理员鉴权由 gateway-proxy 挂；这里只做解析与状态码）
# ---------------------------------------------------------------------------

def handle(h, method):
    """POST 写入留言（body: to, text, from_card?, task_id?）；GET ?to=… 列出发给这个收件人的留言。"""
    import memory_constellation as mc
    parts = urlsplit(h.path)
    qs = {k: v[0] for k, v in parse_qs(parts.query).items()}
    try:
        if method == "POST":
            b = h._json_body()
            return h._send_json(201, post(b.get("to"), b.get("text"), from_card=b.get("from_card") or None,
                                          task_id=b.get("task_id") or None))
        if method == "GET":
            tgt = _resolve_to(qs.get("to"))
            rows = list_for(tgt["to_key"], tgt["to_card"])
            return h._send_json(200, {"to": qs.get("to"), "messages": rows[-200:]})
        return h._send_json(405, {"error": {"message": "不支持的方法"}})
    except InboxError as e:
        return h._send_json(e.status, {"error": {"message": e.message}})
    except mc.ApiError as e:
        return h._send_json(e.status, {"error": {"message": e.message}})
