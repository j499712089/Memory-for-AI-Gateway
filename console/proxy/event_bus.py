# -*- coding: utf-8 -*-
"""实时事件总线（契约 §7 + 附录 A，代理侧）。

  - 环形缓冲 RING_MAX 条，id 进程内单调递增；EPOCH 为本进程启动时生成（附录 A.1），
    SSE 帧 id 为 "<epoch>:<id>"，事件对象顶层带 "epoch"；重启后 epoch 变化，旧游标即视为重启缺口；
  - 每个 SSE 订阅者一个 queue.Queue；队列满（客户端读得太慢）则摘除该订阅者，流随即结束，客户端凭游标重连；
  - 数据源线程 source_loop：实时快照每 LIVE_EVERY_S 秒 diff（request_started / request_finished / tool_call），
    记忆事件每 30 秒 diff（memory_event；单次超 10 秒则间隔退避到 120 秒）；启动时先做种子（不发历史），发一条 snapshot_hint(startup)；
  - 看板写入钩子 task_hook：bot_tasks._append 写盘后同步调用，转换为 task_created / task_updated / task_comment（不含正文）。

顶层 card_id / team_id 取值见附录 A.2。payload 白名单：只放枚举、ID、名称、计数与时间；不放 args / query / error 文本 / 评论正文 / 记忆摘要与证据。
锁序：bot_tasks._lock -> 本模块 _lock（看板写入时才会进入本模块）。本模块任何函数都不回调看板解析函数，
也不在持有本模块锁时调用数据源函数。task_hook 只读 bot_tasks._state()（纯回放，不加锁、不调解析）。
"""
import json
import queue
import secrets
import sys
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone

import bot_tasks as bt

RING_MAX = 2000
SUB_MAX = 2000
MAX_STREAMS = 8
LIVE_EVERY_S = 2.5          # 实时快照轮询间隔：Round 2 按 F-3 实测由 2.0 调到 2.5（50 MB 压力档单轮 ≈236 ms，2.0 s 时占 11.8%；4 MB 真实档占约 2%）
MEM_EVERY_S = 30.0
MEM_SLOW_S = 10.0
MEM_BACKOFF_S = 120.0
PING_EVERY_S = 15.0
SEEN_MAX = 5000
PING_FRAME = ": ping\n\n"
EPOCH = "%d-%04x" % (int(time.time()), secrets.randbits(16))      # 附录 A.1：启动 UTC 秒 + 4 位十六进制
_LIVE_START_KEYS = ("turn_id", "team_name", "card_name", "key_name", "model", "route", "channel", "created_at")
_MEM_KEYS = ("event_id", "stage", "layer", "status", "team_id", "card_id", "at", "kind", "record_id", "namespace", "source")

_lock = threading.Lock()
_ring = deque(maxlen=RING_MAX)
_last_id = 0
_subs = set()
_streams = 0
_live_fn = None
_memory_fn = None
_started = False
_ERR = {}


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _list(value):
    return value if isinstance(value, list) else []


class _Sub(queue.Queue):
    """每个订阅者一个队列。溢出（队列已满）时置 overflow 并摘除，流随即结束。"""
    overflow = False


def _make(eid, kind, payload, team_id, card_id):
    return {"id": eid, "epoch": EPOCH, "at": _now_iso(), "kind": kind,
            "team_id": team_id, "card_id": card_id, "payload": payload}


def publish(kind, payload, team_id=None, card_id=None):
    global _last_id
    with _lock:      # 锁内分配 id、入环、按序入队：订阅者看到的 id 严格递增
        _last_id += 1
        ev = _make(_last_id, kind, payload, team_id, card_id)
        _ring.append(ev)
        for q in list(_subs):
            try:
                q.put_nowait(ev)
            except queue.Full:
                q.overflow = True
                _subs.discard(q)
    return ev


def subscribe():
    q = _Sub(SUB_MAX)
    with _lock:
        _subs.add(q)
    return q


def unsubscribe(q):
    with _lock:
        _subs.discard(q)


def acquire_stream():
    global _streams
    with _lock:
        if _streams >= MAX_STREAMS:
            return False
        _streams += 1
        return True


def release_stream():
    global _streams
    with _lock:
        _streams = max(0, _streams - 1)


def parse_cursor(raw):
    """游标 "<epoch>:<n>" 或裸 "<n>"（旧格式，无 epoch）→ (epoch 或 None, n 或 None)；缺失 / 空串返回 None（不重放）。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    ep, _, num = s.rpartition(":")
    try:
        n = int(num)
    except ValueError:
        n = None
    if n is not None and n < 0:
        n = None
    return (ep or None, n)


def _hint(reason, last):
    return _make(last, "snapshot_hint", {"reason": reason}, None, None)


def _plan(raw):
    """返回 (应先于实时推送发出的事件列表, 快照时的最新 id)。调用方须先订阅、后取快照，保证不漏事件。"""
    with _lock:
        items = list(_ring)
        last = _last_id
    cur = parse_cursor(raw)
    if cur is None:
        return [], last
    ep, n = cur
    if ep != EPOCH or n is None:                        # 附录 A.1：无 epoch 或 epoch 不同 → 重启缺口，重放环内全部
        return [_hint("restart", last)] + items, last
    if n > last:
        return [], last
    oldest = items[0]["id"] if items else last + 1
    out = [_hint("gap", last)] if n + 1 < oldest else []      # 游标早于环形缓冲最旧 id
    return out + [e for e in items if e["id"] > n], last


def replay(raw):
    return _plan(raw)[0]


def format_sse(event):
    """标准 SSE 帧：id（"<epoch>:<id>"）/ event / data 三行 + 空行；data 为单行 JSON（整个事件对象，含 epoch）。"""
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return "id: %s:%d\nevent: %s\ndata: %s\n\n" % (event.get("epoch", EPOCH), event["id"], event["kind"], data)


def stream_frames(sub, raw_cursor, get=None, clock=time.monotonic, ping_every=PING_EVERY_S):
    """SSE 输出的生成器：先重放（按游标），再实时推送；自上一帧起静默 ping_every 秒才发心跳（事件帧同样计入）。

    get(timeout) 默认 sub.get；超时抛 queue.Empty。测试可注入 get 与 clock（假时钟）。
    溢出（sub.overflow）即结束，客户端凭最后收到的游标重连。
    """
    events, last = _plan(raw_cursor)
    for ev in events:
        yield format_sse(ev)
    get = get or (lambda t: sub.get(timeout=t))
    last_frame = clock()
    while True:
        if getattr(sub, "overflow", False):
            return
        wait = ping_every - (clock() - last_frame)
        if wait <= 0:
            yield PING_FRAME
            last_frame = clock()
            continue
        try:
            ev = get(wait)
        except queue.Empty:
            yield PING_FRAME
            last_frame = clock()
            continue
        if ev["id"] > last:                             # 重放与实时队列可能重叠：按 id 去重（被去重的不计入心跳计时）
            last = ev["id"]
            yield format_sse(ev)
            last_frame = clock()


def recent(after=None, limit=200, epoch=None):
    """GET /api/events/recent 的数据（附录 A.1 / A.3）：epoch 缺失或不同 → reset=true，从环内最旧开始；
    否则返回 id > after 的最早 limit 条（升序）。客户端游标取末条 id。"""
    try:
        n = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        n = 200
    with _lock:
        items = list(_ring)
        last = _last_id
    reset = epoch is None or str(epoch) != EPOCH
    cur = None if reset else parse_cursor(after)
    cut = cur[1] if (cur and cur[1] is not None) else 0
    evs = [e for e in items if e["id"] > cut][:n]
    return {"events": evs, "last_id": last, "oldest_id": items[0]["id"] if items else 0,
            "server_now": _now_iso(), "epoch": EPOCH, "reset": reset}


def _task_now(tid):
    """任务改动后的负责人与团队（看板状态的纯回放结果；只在看板写锁内调用，不调用解析函数）。"""
    try:
        t = bt._state()["tasks"].get(tid)
    except Exception:
        return None, None
    return (t.get("card_id"), t.get("team_id")) if t else (None, None)


def task_hook(ev):
    """bot_tasks._append 写盘后、看板锁内调用：只转换与入队；comment 不带正文，updated 的 fields 不含 reason。"""
    kind, tid = ev.get("ev"), ev.get("id")
    if not tid:
        return None
    by = ev.get("by") or "user"
    if kind == "created":
        return publish("task_created", {"task_id": tid, "title": str(ev.get("title") or ""), "status": ev.get("status"),
                                        "priority": ev.get("priority"), "by": by},
                       team_id=ev.get("team_id") or None, card_id=ev.get("card_id") or None)
    if kind == "updated":
        raw = ev.get("fields") if isinstance(ev.get("fields"), dict) else {}
        fields = {k: raw[k] for k in ("status", "card_id", "team_id", "priority", "due", "cancelled") if k in raw}
        cur_card, cur_team = _task_now(tid)
        card = (fields["card_id"] or None) if "card_id" in fields else cur_card
        team = (fields["team_id"] or None) if "team_id" in fields else cur_team
        return publish("task_updated", {"task_id": tid, "fields": fields, "by": by}, team_id=team, card_id=card)
    if kind == "comment":
        card, team = _task_now(tid)
        return publish("task_comment", {"task_id": tid, "by": by, "mentions": [str(m) for m in _list(ev.get("mentions"))]},
                       team_id=team, card_id=card)
    return None


class LiveDiffer:
    """实时快照 diff。首次只做种子（不发历史）。"""

    def __init__(self):
        self.seeded = False
        self.turns = {}              # turn_id -> (team_id, identity_card_id, elapsed_s)
        self.tools = OrderedDict()   # 工具调用去重键 -> True，有界

    def step(self, snap):
        out = []
        if not isinstance(snap, dict):
            return out
        now = {}
        for a in _list(snap.get("active")):
            if isinstance(a, dict) and isinstance(a.get("turn_id"), str):
                now[a["turn_id"]] = a
        if self.seeded:
            for tid, a in now.items():
                if tid not in self.turns:
                    out.append(("request_started", {k: a.get(k) for k in _LIVE_START_KEYS},
                                a.get("team_id"), a.get("identity_card_id")))
            for tid, (team, card, elapsed) in self.turns.items():
                if tid not in now:
                    out.append(("request_finished", {"turn_id": tid, "elapsed_s": elapsed}, team, card))
        self.turns = {tid: (a.get("team_id"), a.get("identity_card_id"), a.get("elapsed_s")) for tid, a in now.items()}
        tools = [t for t in _list(snap.get("recent_tool_calls")) if isinstance(t, dict)]
        # F-10：接口时间只到秒，去重键加入耗时、身份与结果等非文本字段，减少同秒同工具的误合并
        keyed = [(t, (t.get("at"), t.get("tool"), t.get("key_id"), t.get("card_id"), t.get("ms"),
                      t.get("ok"), t.get("n"), t.get("saved"))) for t in tools]
        for t, k in reversed(keyed):                  # 接口按新到旧返回，这里按时间先后发出
            if k in self.tools:
                continue
            self.tools[k] = True
            if self.seeded:
                out.append(("tool_call", {"tool": t.get("tool"), "card_name": t.get("card_name"),
                                          "ok": t.get("ok"), "ms": t.get("ms")},
                            t.get("team_id"), t.get("identity_card_id") or t.get("card_id")))
        while len(self.tools) > SEEN_MAX:
            self.tools.popitem(last=False)
        self.seeded = True
        return out


def _mem_payload(ev):
    """附录 A.3 白名单：只保留 _MEM_KEYS；record_id 取顶层或 evidence 内的 ID（均为有界标识符）。"""
    evidence = ev.get("evidence") if isinstance(ev.get("evidence"), dict) else {}
    out = {}
    for k in _MEM_KEYS:
        v = evidence.get("record_id") if (k == "record_id" and "record_id" not in ev) else ev.get(k)
        if isinstance(v, (str, int, float, bool)) and v is not None:
            out[k] = v
    return out


class MemDiffer:
    """记忆事件 diff（按 event_id 去重）。首次只做种子（不发历史）。"""

    def __init__(self):
        self.seeded = False
        self.seen = OrderedDict()

    def step(self, snap):
        out = []
        for ev in _list(snap.get("events") if isinstance(snap, dict) else None):
            eid = ev.get("event_id") if isinstance(ev, dict) else None
            if not isinstance(eid, str) or not eid or eid in self.seen:
                continue
            self.seen[eid] = True
            if self.seeded:
                out.append(("memory_event", _mem_payload(ev), ev.get("team_id"), ev.get("card_id")))
        while len(self.seen) > SEEN_MAX:
            self.seen.popitem(last=False)
        self.seeded = True
        return out


def _log_error(where, exc):
    """数据源出错：同一来源、同一异常类型每分钟最多提示一次；只写异常类名，不写消息（消息可能含敏感文本）。"""
    name = type(exc).__name__
    now = time.monotonic()
    prev = _ERR.get(where)
    if prev and prev[0] == name and now - prev[1] < 60:
        return
    _ERR[where] = (name, now)
    try:
        sys.stderr.write("[events] %s 数据源出错：%s\n" % (where, name))
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def source_loop(live_fn, memory_fn, stop_event, live_every=None, mem_every=MEM_EVERY_S,
                mem_slow=MEM_SLOW_S, mem_backoff=MEM_BACKOFF_S, clock=time.monotonic, sink=None):
    """数据源线程主循环。异常只记一行并继续；stop_event.is_set() 为真即退出（测试可注入假时钟与假停止事件）。"""
    sink = sink or publish
    live_every = LIVE_EVERY_S if live_every is None else live_every
    live, mem = LiveDiffer(), MemDiffer()
    next_mem = clock()
    while not stop_event.is_set():
        if live_fn is not None:
            try:
                for kind, payload, team, card in live.step(live_fn()):
                    sink(kind, payload, team_id=team, card_id=card)
            except Exception as e:
                _log_error("live", e)
        if memory_fn is not None and clock() >= next_mem:
            t0 = clock()
            try:
                for kind, payload, team, card in mem.step(memory_fn()):
                    sink(kind, payload, team_id=team, card_id=card)
            except Exception as e:
                _log_error("memory", e)
            took = clock() - t0
            next_mem = clock() + (mem_backoff if took > mem_slow else mem_every)
        stop_event.wait(live_every)


def configure(live_fn=None, memory_fn=None):
    global _live_fn, _memory_fn
    with _lock:
        if live_fn is not None:
            _live_fn = live_fn
        if memory_fn is not None:
            _memory_fn = memory_fn


def start():
    """代理启动时调用一次：挂看板钩子、记一条 startup 提示、起数据源线程。重复调用返回 None。"""
    global _started
    with _lock:
        if _started:
            return None
        _started = True
        live_fn, memory_fn = _live_fn, _memory_fn
    bt.publish_hook = task_hook
    publish("snapshot_hint", {"reason": "startup"})
    th = threading.Thread(target=source_loop, args=(live_fn, memory_fn, threading.Event()),
                          name="event-source", daemon=True)
    th.start()
    return th


def _reset_for_tests():
    """仅供测试：清空环、订阅、流计数与启动状态，并摘掉看板钩子。"""
    global _last_id, _streams, _live_fn, _memory_fn, _started
    with _lock:
        _ring.clear()
        _subs.clear()
        _last_id = 0
        _streams = 0
        _live_fn = _memory_fn = None
        _started = False
    _ERR.clear()
    bt.publish_hook = None
