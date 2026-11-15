# -*- coding: utf-8 -*-
"""作战地图 / 作战项目两个看板视图的数据源：谁在跑、哪些客户端在用。

两个接口分工完全不同，不要混着看：

  /api/agent/live            —— 真正「正在进行中」的请求。
                                数据源是网关库 turn_ledger 里 recording_state='open'
                                且 completed_at 为空的行（网关一收到请求就开行，收完才补 completed_at）。
                                这是唯一能看到「此刻在跑」的地方。

  /api/agent/client-sessions —— 「最近经过网关的请求」，按客户端路由分组。
                                数据源是代理自己的 injections.jsonl。
                                这个文件只在请求**转发完成后**才追加一行（见 gateway-proxy._llm_forward
                                的 finally），所以它天然是「最近活跃过」而不是「正在进行中」。
                                但它是唯一记了路由前缀（claude-code / codebuddy / codex / dsh）
                                和通道名的地方——网关库里没有这个信息。

哪些数字精确、哪些是估算，每个接口的响应里都带了 precision 字段，前端可以直接展示给人看。
本模块对网关库只读（file:...?mode=ro），不写任何数据。

2026-11-05 性能与身份卡维度（只追加字段，已有字段与语义不变）：
  - 进行中查询改走 idx_ledger_final 索引（原来整表扫描，网关库大、WAL 长时冷读要十几秒）；
  - 网关库用一个长连接只读查询，不再每次请求都重开；
  - /api/agent/live 的快照做单飞 + 1 秒复用：浏览器同时发出的几百个请求只查一次库，
    等不到新结果时先给上一份快照（响应里 cache.served='stale' 标明）；
  - injections.jsonl 按文件大小和修改时间缓存解析结果，没变就不重读；
  - 新增 identity_card_id（在飞：matched 的 key_id → api_key_meta.identity_card_id；
    最近调用：日志里的 card_id）、by_card（每张身份卡：在飞数、最近心跳、最近请求、最近活动）。
    身份卡 ID 经 card_alias 合并 / 删除记录解析；取不到就是 null，不猜。
"""
import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone

import agent_knowledge as ak
import agent_tools as at
import memory_constellation as mc
import memory_vector as mv

INJ_LOG = ak.INJ_LOG

# 下游客户端的 4 个路由前缀（和看板前端的 CLIENTS 常量、gateway-proxy.CLIENT_PREFIX 保持一致）
ROUTES = ("claude-code", "codebuddy", "codex", "dsh")
# 网关默认入口 /v1/messages 没有路由前缀，归到这个伪路由，和 4 个真路由区分开
DIRECT_ROUTE = "direct"
DIRECT_CHANNEL = "-"
_ROUTE_RE = re.compile(r"^/(claude-code|codebuddy|codex|dsh)/([A-Za-z0-9_.\-]+)/v1/")

STALE_AFTER_S = 120      # 超过这么久没动静就标 stale（疑似卡死）
MATCH_WINDOW_S = 300     # turn 与 injections 记录的「时间接近」窗口（±5 分钟）
SESSION_GAP_MIN = 30     # 同一把 Key 的两次请求间隔超过这么久，算两段会话
ACTIVE_MINUTES = 5       # 「大概在跑」判定窗口
TAIL_LINES = 4000        # injections.jsonl 每次读最后多少行
QUERY_CAP = 200

LIVE_TTL_S = 1.0         # 同一参数的 live 快照在这么久内直接复用
LIVE_WAIT_S = 1.5        # 别人正在算时最多等这么久，超时就给上一份快照（标 stale）
LIVE_BUSY_S = 10.0       # 连上一份快照都没有时最多等这么久，超过就返回 503
DB_REOPEN_S = 300        # 网关库长连接每隔这么久重开一次，跟上库文件的整体替换

# 进行中 = recording_state='open' 且 completed_at 为空。
# 不能直接写 completed_at IS NULL：那会整表扫描 turn_ledger（网关库几百 MB，冷读十几秒）。
# 这里按 idx_ledger_final(final_status, recording_state) 分两段查，两段合起来覆盖 final_status
# 的全部取值（CHECK 约束只有这五个值或 NULL），语义与整表条件完全一致。
_LEDGER_COLS = ("SELECT turn_id, request_id, conversation_id, session_id, team_id, turn_seq, "
                "final_status, recording_state, created_at FROM turn_ledger ")
OPEN_TURNS_SQL = (
    _LEDGER_COLS + "WHERE final_status IN ('complete','partial','error','cancelled','missing') "
    "AND recording_state='open' AND completed_at IS NULL "
    "UNION ALL " + _LEDGER_COLS + "WHERE final_status IS NULL "
    "AND recording_state='open' AND completed_at IS NULL "
    "ORDER BY created_at DESC LIMIT ?"
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _now_dt():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _parse_ts(s):
    """容忍两种时间戳：网关（Go）写的 RFC3339 带 7 位小数（2026-10-24T14:06:11.0781633Z），
    代理自己写的秒级（2026-10-23T10:16:12Z）。认不出来返回 None，不抛异常。"""
    if not isinstance(s, str) or not s.strip():
        return None
    t = s.strip()
    if t.endswith("Z") or t.endswith("z"):
        t = t[:-1] + "+00:00"
    if "." in t:
        head, _, tail = t.partition(".")
        digits = ""
        for ch in tail:
            if not ch.isdigit():
                break
            digits += ch
        # fromisoformat 只认 3 位或 6 位小数，统一补 / 截成 6 位
        t = head + "." + digits[:6].ljust(6, "0") + tail[len(digits):]
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ro(check_same_thread=True):
    """网关库只读连接：URI 模式 ro，连接本身就不允许写。"""
    uri = "file:" + mc.GATEWAY_DB.replace("\\", "/").replace("?", "%3f").replace("#", "%23") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10, check_same_thread=check_same_thread)
    con.row_factory = sqlite3.Row
    return con


_DB = {"con": None, "opened_at": 0.0}


def _gw_con():
    """网关库的长连接（只读）。查询本身只要几十毫秒，每次重开的冷启动成本比查询还贵。
    只在 _BUILD 锁内使用，所以同一时刻只有一个线程碰它。"""
    now = time.monotonic()
    if _DB["con"] is None or now - _DB["opened_at"] > DB_REOPEN_S:
        _drop_con()
        _DB["con"] = _ro(check_same_thread=False)
        _DB["opened_at"] = now
    return _DB["con"]


def _drop_con():
    con = _DB.get("con")
    _DB["con"] = None
    if con is not None:
        try:
            con.close()
        except sqlite3.Error:
            pass


def _tail_jsonl(path, lines=TAIL_LINES):
    """倒着读日志文件最后几千行，按文件顺序（旧→新）返回解析出来的 dict。
    写法沿用 agent_knowledge.recent() / agent_tools.recent()：文件不大（代理自己限制在 4MB 内）。"""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.readlines()[-max(1, int(lines)):]
    except OSError:
        return []
    out = []
    for ln in raw:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def route_of(path):
    """从 injections.jsonl 的 path 里解析出 (路由, 通道)。
    /codebuddy/default/v1/chat/completions → ('codebuddy', 'default')
    /v1/messages（网关默认入口，没有前缀） → ('direct', '-')"""
    m = _ROUTE_RE.match(path or "")
    if m:
        return m.group(1), m.group(2)
    if (path or "").startswith("/v1/"):
        return DIRECT_ROUTE, DIRECT_CHANNEL
    return None, None


_INJ = {"sig": None, "items": [], "bad": 0}


def _injections_all():
    """injections.jsonl 的解析结果，按文件大小 + 修改时间缓存：文件没变就不重读、不重解析。
    返回 (记录列表按时间升序, 时间戳没解析出来被丢掉的条数)。调用方不修改这些记录。"""
    try:
        st = os.stat(INJ_LOG)
        sig = (st.st_size, st.st_mtime_ns)
    except OSError:
        sig = None
    if sig != _INJ["sig"]:
        items, bad = [], 0
        if sig is not None:
            for d in _tail_jsonl(INJ_LOG):
                dt = _parse_ts(d.get("at"))
                if dt is None:
                    bad += 1
                    continue
                r, c = route_of(d.get("path"))
                items.append(dict(d, _dt=dt, _route=r, _channel=c, _ts=dt.timestamp()))
            items.sort(key=lambda x: x["_ts"])
        _INJ.update(sig=sig, items=items, bad=bad)
    return _INJ["items"], _INJ["bad"]


def _injections(hours=None):
    """读 injections.jsonl，补上解析好的 (_dt, _route, _channel, _ts)。按时间升序。
    返回 (记录列表, 时间戳没解析出来被丢掉的条数)。"""
    items, bad = _injections_all()
    if hours:
        cutoff = _now_dt().timestamp() - float(hours) * 3600
        items = [d for d in items if d["_ts"] >= cutoff]
    return items, bad


def _card_of(raw_card_id):
    """原始身份卡 ID → 现在的身份卡（顺着 card_alias 的合并 / 删除记录走）。删除了或取不到就是 None。"""
    if not raw_card_id or not isinstance(raw_card_id, str):
        return None
    try:
        cid, _gone = mv.resolve_card(raw_card_id)
    except Exception:
        return None
    return cid or None


def _max_dt(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a if a >= b else b


# ---------------------------------------------------------------------------
# 任务 1：进行中请求的实时快照（作战地图）
# ---------------------------------------------------------------------------

def _live_compute(limit, stale_after_s, match_window_s, tool_calls):
    """真正去查一次（调用方必须持有 _BUILD 锁）。参数已在 live_snapshot 里规范化。

    精确的部分（都来自网关库 turn_ledger / turn_events / teams）：
      turn_id、team_id、team_name、created_at、elapsed_s、last_heartbeat_at、status。

    估算 / 尽力而为的部分（来自 injections.jsonl，**不保证精确**）：
      route、channel、key_name、card_name、model、query、identity_card_id。
      网关库里不存路由前缀，injections.jsonl 里又没有 conversation_id，两边没有公共 id 可以对上，
      只能按 team_id 相同 + 时间接近（默认 ±300 秒）挑最近的一条。更麻烦的是 injections.jsonl
      只在请求**转发完成后**才落盘，所以正在进行中的这一次通常还没写进去，匹配到的往往是
      同一个客户端**上一次**已完成的请求——route / channel / key_name / card_name 基本可信
      （同一个客户端连着发），query / model 可能是上一轮的。每条都带 matched / match_delta_s，
      响应里也有 matched_count / unmatched_count，让前端能标出可信度。对不上就全部留空，不编造。
      identity_card_id：匹配到的那条记录的 key_id → api_key_meta.identity_card_id（再过 card_alias）。
      没有匹配、或这把 Key 没有绑定身份卡，就是 null。
    """
    now = _now_dt()
    con = _gw_con()
    try:
        rows = [dict(r) for r in con.execute(OPEN_TURNS_SQL, (limit,))]
        teams = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM teams")}
        # 心跳：turn_events 里这条 turn 的最后一个事件（delta_checkpoint 等只有时间戳没有正文）。
        # 小数位数不固定，字符串 max() 不完全可靠，取回来在 Python 里按时间比。
        hb = {}
        ids = [r["turn_id"] for r in rows if r.get("turn_id")]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            q = ("SELECT turn_id, event_type, created_at FROM turn_events WHERE turn_id IN (%s)"
                 % ",".join("?" * len(chunk)))
            for r in con.execute(q, chunk):
                dt = _parse_ts(r["created_at"])
                if dt is None:
                    continue
                cur = hb.get(r["turn_id"])
                if cur is None or dt > cur[0]:
                    hb[r["turn_id"]] = (dt, r["event_type"])
        key_card = {r["key_id"]: r["identity_card_id"] for r in con.execute(
            "SELECT key_id, identity_card_id FROM api_key_meta WHERE identity_card_id IS NOT NULL")}
    except sqlite3.Error:
        _drop_con()
        raise

    injs, _bad = _injections_all()
    by_team = {}
    for d in injs:
        by_team.setdefault(d.get("team_id"), []).append(d)

    # 按身份卡汇总：cid -> {active, req（最近请求）, beat（最近心跳）, act（最近活动）}
    per_card = {}

    def _slot(cid):
        return per_card.setdefault(cid, {"active": 0, "req": None, "beat": None, "act": None})

    active, matched_count, stale_count, unresolved = [], 0, 0, 0
    for r in rows:
        created = _parse_ts(r.get("created_at"))
        elapsed = int((now - created).total_seconds()) if created else None
        beat = hb.get(r["turn_id"])
        beat_dt, beat_type = beat if beat else (None, None)
        quiet = (now - beat_dt).total_seconds() if beat_dt else None
        stale = bool(elapsed is not None and elapsed > stale_after_s
                     and (quiet is None or quiet > stale_after_s))
        if stale:
            stale_count += 1

        item = {"turn_id": r.get("turn_id"), "request_id": r.get("request_id"),
                "conversation_id": r.get("conversation_id"), "session_id": r.get("session_id"),
                "team_id": r.get("team_id"), "team_name": teams.get(r.get("team_id")),
                "turn_seq": r.get("turn_seq"), "created_at": r.get("created_at"),
                "elapsed_s": elapsed, "last_heartbeat_at": _iso(beat_dt),
                "last_heartbeat_event": beat_type,
                "heartbeat_quiet_s": int(quiet) if quiet is not None else None,
                "status": "stale" if stale else "running",
                # 以下 6 个字段来自尽力关联，对不上就是 None
                "route": None, "channel": None, "key_name": None, "card_name": None,
                "model": None, "query": None, "matched": False, "match_delta_s": None,
                # 身份卡：由匹配到的那条 injections 记录的 key_id 经 api_key_meta 得到（尽力关联）
                "identity_card_id": None, "identity_card_source": None}

        best, best_gap = None, None
        if created is not None and match_window_s:
            for d in by_team.get(r.get("team_id")) or []:
                gap = abs(d["_ts"] - created.timestamp())
                if gap > match_window_s:
                    continue
                # 距离一样近时偏向「不晚于这条 turn 开始时间」的那条（同一个客户端刚跑完的上一轮）
                rank = (round(gap, 3), 0 if d["_ts"] <= created.timestamp() else 1)
                if best_gap is None or rank < best_gap:
                    best, best_gap = d, rank
        if best is not None:
            matched_count += 1
            item.update(route=best.get("_route"), channel=best.get("_channel"),
                        key_name=best.get("key_name"), card_name=best.get("card_name"),
                        model=best.get("model"), query=mc._clip(best.get("query") or "", QUERY_CAP) or None,
                        matched=True, match_delta_s=round(best["_ts"] - created.timestamp(), 1))
            raw_card = key_card.get(best.get("key_id")) if best.get("key_id") else None
            card = _card_of(raw_card)
            if card:
                item.update(identity_card_id=card, identity_card_source="api_key_meta")
        card = item["identity_card_id"]
        if card:
            s = _slot(card)
            s["active"] += 1
            s["req"] = _max_dt(s["req"], created)
            s["beat"] = _max_dt(s["beat"], beat_dt)
            s["act"] = _max_dt(s["act"], _max_dt(beat_dt, created))
        else:
            unresolved += 1
        active.append(item)

    # 身份卡维度的其余来源：injections（每条记录直接带 card_id）与最近工具调用（日志直接带 card_id）
    for d in injs:
        card = _card_of(d.get("card_id"))
        if card:
            s = _slot(card)
            s["req"] = _max_dt(s["req"], d["_dt"])
            s["act"] = _max_dt(s["act"], d["_dt"])

    tool_items = (at.recent(max(1, min(200, int(tool_calls))))).get("items", [])
    for it in tool_items:
        card = _card_of(it.get("card_id"))
        it["identity_card_id"] = card
        if card:
            t = _parse_ts(it.get("at"))
            if t is not None:
                s = _slot(card)
                s["act"] = _max_dt(s["act"], t)

    by_card = [{"identity_card_id": cid, "active_count": s["active"],
                "last_request_at": _iso(s["req"]), "last_heartbeat_at": _iso(s["beat"]),
                "last_activity_at": _iso(s["act"])}
               for cid, s in per_card.items()]
    by_card.sort(key=lambda x: x["last_activity_at"] or "", reverse=True)

    return {
        "now": _iso(now),
        "active": active,
        "matched_count": matched_count,
        "unmatched_count": len(active) - matched_count,
        "recent_tool_calls": tool_items,
        "by_card": by_card,
        "unresolved_active_count": unresolved,
        "summary": {"active_count": len(active), "stale_count": stale_count,
                    "teams_active": len({r.get("team_id") for r in rows if r.get("team_id")})},
        "thresholds": {"stale_after_s": stale_after_s, "match_window_s": match_window_s,
                       "limit": limit},
        "precision": {
            "exact": ["turn_id", "team_id", "team_name", "created_at", "elapsed_s",
                      "last_heartbeat_at", "status"],
            "best_effort": ["route", "channel", "key_name", "card_name", "model", "query",
                            "identity_card_id"],
            "match_rule": "同 team_id + |injections.at - turn.created_at| <= %ds，取最近的一条；"
                          "平手时偏向不晚于 turn 开始时间的那条" % match_window_s,
            "caveat": "injections.jsonl 只在请求转发完成后才落盘，正在进行中的这次通常还没写进去，"
                      "所以关联上的往往是同一客户端上一次已完成的请求：route/channel/key_name/card_name "
                      "基本可信，query/model 可能是上一轮的。matched=false 表示这条完全没关联上。"
                      "identity_card_id 只在关联上且这把 Key 绑定了身份卡时有值（来源 identity_card_source）。",
            "by_card": "按身份卡汇总：active_count 与 last_heartbeat_at 来自上面的在飞（尽力关联，"
                       "identity_card_id 为 null 的不计入）；last_request_at 取在飞的开始时间与 injections 记录的 "
                       "最近时间；last_activity_at 再加上最近工具调用（日志直接记了 card_id）。只列窗口内有记录的卡，"
                       "没列出来不代表没用过。",
        },
        "note": "这里是真正「正在进行中」的请求（turn_ledger.recording_state='open'）；"
                "要看各客户端最近活跃情况请用 /api/agent/client-sessions",
    }


_BUILD = threading.Lock()     # 同一时刻只允许一次查库；其余请求复用结果
_CACHE = {}                   # 参数元组 -> (monotonic 时刻, 快照)


def _served(payload, mode, at_m, error=None):
    cache = {"served": mode, "age_ms": int((time.monotonic() - at_m) * 1000), "ttl_s": LIVE_TTL_S}
    if error:
        cache["error"] = error
    return dict(payload, cache=cache)


def live_snapshot(limit=50, stale_after_s=STALE_AFTER_S, match_window_s=MATCH_WINDOW_S,
                  tool_calls=30):
    """此刻正在进行中的请求 + 最近的工具调用事件流 + 按身份卡的汇总。

    同一参数的快照在 LIVE_TTL_S 秒内复用；别的请求正在查时最多等 LIVE_WAIT_S 秒，
    等不到就先给上一份（cache.served='stale'）。没有任何上一份时最多等 LIVE_BUSY_S 秒，再超时返回 503。
    网关库读出错时同样先给上一份（cache.error 说明原因），没有上一份才返回 503。
    """
    limit = max(1, min(200, int(limit)))
    stale_after_s = max(5, min(86400, int(stale_after_s)))
    match_window_s = max(0, min(3600, int(match_window_s)))
    tool_calls = max(1, min(200, int(tool_calls)))
    key = (limit, stale_after_s, match_window_s, tool_calls)

    def _fresh(hit):
        return hit is not None and time.monotonic() - hit[0] < LIVE_TTL_S

    hit = _CACHE.get(key)
    if _fresh(hit):
        return _served(hit[1], "cache", hit[0])
    if not _BUILD.acquire(timeout=LIVE_WAIT_S):
        if hit is not None:
            return _served(hit[1], "stale", hit[0])
        if not _BUILD.acquire(timeout=LIVE_BUSY_S):
            raise mc.ApiError(503, "作战地图实时数据源正忙，请稍后再试")
    try:
        hit = _CACHE.get(key)
        if _fresh(hit):
            return _served(hit[1], "cache", hit[0])
        try:
            payload = _live_compute(limit, stale_after_s, match_window_s, tool_calls)
        except sqlite3.Error as e:
            if hit is not None:
                return _served(hit[1], "stale", hit[0], error=str(e)[:200])
            raise mc.ApiError(503, "网关库暂时读不到，稍后再试：%s" % str(e)[:120])
        done = time.monotonic()
        _CACHE[key] = (done, payload)
        return _served(payload, "computed", done)
    finally:
        _BUILD.release()


# ---------------------------------------------------------------------------
# 任务 2：按客户端分组的会话面板（作战项目）
# ---------------------------------------------------------------------------

def _sessions_estimate(recs, gap_min):
    """粗略会话归并。injections.jsonl 没有 conversation_id，只能按身份 + 时间间隔猜：
    同一个 (key_id, team_id) 的请求按时间排好，相邻两次间隔超过 gap_min 分钟就当成新开了一段会话。

    已知局限（这是估算值，不是精确值）：
      - 同一个 agent 挂机超过 gap_min 分钟再继续，会被算成两段；
      - 两个 agent 共用同一把 Key 同时在跑，会被算成一段；
      - 没有 key_id 的记录（极少，比如 Key 解析失败）按 'anon' 合在一起算。
    """
    gap = max(1, int(gap_min)) * 60
    groups = {}
    for d in recs:
        groups.setdefault((d.get("key_id") or "anon", d.get("team_id") or "-"), []).append(d["_ts"])
    n = 0
    for ts in groups.values():
        ts.sort()
        n += 1
        for a, b in zip(ts, ts[1:]):
            if b - a > gap:
                n += 1
    return n


def client_sessions(route=None, hours=168, limit=100, offset=0,
                    active_minutes=ACTIVE_MINUTES, session_gap_min=SESSION_GAP_MIN):
    """按客户端路由 + 通道分组统计最近经过网关的请求，外加一个分页的明细列表。

    数据源只有 injections.jsonl —— 它是唯一记了路由前缀和通道名的地方（网关库 turn_ledger
    里没有这个信息）。因为这个文件在请求**完成后**才写，所以本接口回答的是「最近谁在用」，
    回答不了「此刻谁在跑」；后者看 /api/agent/live。

    精确的部分：requests_in_window、last_seen_at、recent_minutes_active、total
                （都是对窗口内日志行的直接计数，口径就是「日志里有几行」）。
    估算的部分：sessions_estimate（见 _sessions_estimate 的归并算法和局限）。
    """
    hours = max(1, min(24 * 365, int(hours)))
    limit = max(1, min(500, int(limit)))
    offset = max(0, int(offset))
    active_minutes = max(1, min(1440, int(active_minutes)))
    session_gap_min = max(1, min(1440, int(session_gap_min)))
    if route:
        route = str(route).strip()
        if route not in ROUTES + (DIRECT_ROUTE,):
            raise mc.ApiError(400, "route 只能是 " + " / ".join(ROUTES + (DIRECT_ROUTE,)))

    recs, bad = _injections(hours=hours)
    now = _now_dt()
    active_since = now.timestamp() - active_minutes * 60

    groups = {}
    for d in recs:
        groups.setdefault((d.get("_route"), d.get("_channel")), []).append(d)

    clients = []
    for (r, c), items in groups.items():
        clients.append({
            "route": r, "channel": c,
            "label_hint": "%s/%s" % (r or "unknown", c or "-"),
            "requests_in_window": len(items),
            "sessions_estimate": _sessions_estimate(items, session_gap_min),
            "last_seen_at": _iso(max(x["_dt"] for x in items)),
            "recent_minutes_active": sum(1 for x in items if x["_ts"] >= active_since),
            "teams": sorted({x.get("team_name") or x.get("team_id") or "-" for x in items}),
            "ok_requests": sum(1 for x in items if x.get("status") == 200),
        })
    clients.sort(key=lambda x: (x["last_seen_at"] or ""), reverse=True)

    picked = [d for d in recs if route is None or d.get("_route") == route]
    picked.sort(key=lambda x: x["_ts"], reverse=True)
    sessions = [{
        "at": d.get("at"), "route": d.get("_route"), "channel": d.get("_channel"),
        "key_name": d.get("key_name"), "team_name": d.get("team_name"),
        "card_name": d.get("card_name"), "model": d.get("model"),
        "query": mc._clip(d.get("query") or "", QUERY_CAP), "status": d.get("status"),
        "chars": d.get("chars"), "ms": d.get("ms"), "protocol": d.get("protocol"),
        "skipped": d.get("skipped"), "path": d.get("path"),
    } for d in picked[offset:offset + limit]]

    return {
        "clients": clients,
        "sessions": sessions,
        "window_hours": hours,
        "total": len(picked),
        "offset": offset,
        "limit": limit,
        "route": route,
        "source": os.path.basename(INJ_LOG),
        "dropped_unparsable": bad,
        "thresholds": {"active_window_minutes": active_minutes,
                       "session_gap_minutes": session_gap_min,
                       "tail_lines": TAIL_LINES},
        "precision": {
            "exact": ["requests_in_window", "recent_minutes_active", "last_seen_at", "total",
                      "ok_requests"],
            "estimated": ["sessions_estimate"],
            "sessions_rule": "没有 conversation_id，按 (key_id, team_id) 分组后相邻请求间隔 > %d 分钟"
                             "就切一段。挂机久了再继续会多算，多个 agent 共用一把 Key 会少算。"
                             % session_gap_min,
            "caveat": "recent_minutes_active 是「最近 %d 分钟内完成过请求的条数」，不是正在进行中的数量——"
                      "injections.jsonl 在请求完成后才写。只读最后 %d 行日志，窗口再长也看不到更早的。"
                      % (active_minutes, TAIL_LINES),
        },
        "note": "这里统计的是「最近经过网关的请求」，不是「正在运行的会话」；"
                "真正进行中的请求看 /api/agent/live",
    }


# ---------------------------------------------------------------------------
# 预热：代理启动后后台把 /api/agent/live 的两组常用参数算一遍（网关库页、injections 解析缓存都热起来），
# 之后每 WARM_EVERY_S 秒再算一次，缓存不冷。预热失败只记一行，不影响服务。
# ---------------------------------------------------------------------------
WARM_EVERY_S = 20
WARM_FIRST_DELAY_S = 2
# 看板实际请求的两组参数（作战地图 limit=50&tool_calls=20，Bot 集群 limit=200&tool_calls=200）
WARM_KEYS = ((50, STALE_AFTER_S, MATCH_WINDOW_S, 20), (200, STALE_AFTER_S, MATCH_WINDOW_S, 200))
WARM_STATE = {"runs": 0, "last_ms": None, "last_error": None, "last_at": None}


def warm_once():
    """算一遍 WARM_KEYS；返回耗时（毫秒）。单组失败不影响另一组。"""
    t0 = time.perf_counter()
    for limit, stale_s, window_s, calls in WARM_KEYS:
        try:
            live_snapshot(limit=limit, stale_after_s=stale_s, match_window_s=window_s, tool_calls=calls)
        except Exception as e:                       # 预热失败不能影响服务
            WARM_STATE["last_error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    ms = (time.perf_counter() - t0) * 1000
    WARM_STATE.update(runs=WARM_STATE["runs"] + 1, last_ms=round(ms, 1), last_at=time.time())
    return ms


def warm_loop():
    """daemon 线程入口：启动后稍等一下（让 HTTP 先起来），然后周期性预热。"""
    time.sleep(WARM_FIRST_DELAY_S)
    while True:
        try:
            warm_once()
        except Exception as e:                       # 最外层兜底：线程不能死
            WARM_STATE["last_error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
        time.sleep(WARM_EVERY_S)
