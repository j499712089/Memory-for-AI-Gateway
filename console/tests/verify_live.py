# -*- coding: utf-8 -*-
"""验证作战地图 / 作战项目两个新接口：
  GET /api/agent/live             —— 正在进行中的请求（turn_ledger recording_state='open'）
  GET /api/agent/client-sessions  —— 最近经过网关的请求，按客户端路由分组（injections.jsonl）

另外顺手确认：记忆管理员的提炼参数是否都能通过现有的
  GET/PATCH /api/memory/vector/config 读写（PATCH 后会改回原值）。
"""
import json
import re
import urllib.error
import urllib.request

PROXY = "http://127.0.0.1:8200"
ROUTES = ("claude-code", "codebuddy", "codex", "dsh", "direct")

_boot = open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
             encoding="utf-8", errors="ignore").read()
KEY = re.search(r"gw_bootstrap_\w+", _boot).group(0)


def call(method, path, body=None, auth=True):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body else None
    req = urllib.request.Request(PROXY + path, data=data, method=method)
    if auth:
        req.add_header("Authorization", "Bearer " + KEY)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return 0, {"error": {"message": str(e)}}


def safe(s, n=50):
    """日志里的 query 可能带坏字节（代理用 errors='replace' 解过），打印前清一遍，别让控制台编码炸掉。"""
    t = str(s if s is not None else "-")
    return t.encode("ascii", "backslashreplace").decode("ascii")[:n]


ok = True


def need(cond, label):
    global ok
    ok &= bool(cond)
    print("    %s %s" % ("OK  " if cond else "FAIL", label))


# ---------------------------------------------------------------------------
print("[0] 鉴权：没带 Key 必须 401")
for p in ("/api/agent/live", "/api/agent/client-sessions"):
    st, _ = call("GET", p, auth=False)
    need(st == 401, "%s 未鉴权 -> HTTP %s" % (p, st))

# ---------------------------------------------------------------------------
print("[1] GET /api/agent/live 形状")
st, d = call("GET", "/api/agent/live")
print("    HTTP %s" % st)
need(st == 200 and isinstance(d, dict), "返回 200 且是 JSON 对象")
d = d or {}
for f in ("now", "active", "matched_count", "unmatched_count", "recent_tool_calls",
          "summary", "precision", "thresholds", "note"):
    need(f in d, "含字段 %s" % f)
need(isinstance(d.get("active"), list), "active 是数组")
need(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", d.get("now") or ""), "now 是 ISO UTC：%s" % d.get("now"))
sm = d.get("summary") or {}
for f in ("active_count", "stale_count", "teams_active"):
    need(isinstance(sm.get(f), int), "summary.%s 是整数 = %s" % (f, sm.get(f)))
need(sm.get("active_count") == len(d.get("active") or []), "summary.active_count 与 active 长度一致")
need(d.get("matched_count", -1) + d.get("unmatched_count", -1) == len(d.get("active") or []),
     "matched_count + unmatched_count == active 长度（%s + %s）" % (d.get("matched_count"), d.get("unmatched_count")))
print("    进行中 %s 条（stale %s），关联上 %s / 未关联 %s，工具调用 %s 条"
      % (sm.get("active_count"), sm.get("stale_count"), d.get("matched_count"),
         d.get("unmatched_count"), len(d.get("recent_tool_calls") or [])))

print("[2] active 每条的字段与取值")
if not (d.get("active") or []):
    print("    （此刻没有进行中的请求：active 为空数组，只校验了外层形状。"
          "这是正常状态，不是失败——有下游 agent 在跑时这里才有行）")
for a in (d.get("active") or [])[:5]:
    for f in ("turn_id", "team_id", "team_name", "elapsed_s", "last_heartbeat_at", "status",
              "route", "channel", "key_name", "card_name", "model", "query", "matched"):
        need(f in a, "字段 %s" % f)
    need(a.get("status") in ("running", "stale"), "status=%s" % a.get("status"))
    need(isinstance(a.get("elapsed_s"), int) and a["elapsed_s"] >= 0, "elapsed_s=%s" % a.get("elapsed_s"))
    need(isinstance(a.get("matched"), bool), "matched 是布尔")
    if not a.get("matched"):      # 对不上就必须留空，不许编造
        need(all(a.get(f) is None for f in ("route", "channel", "key_name", "card_name", "model", "query")),
             "matched=false 时 route/channel/key_name/card_name/model/query 全为 null")
    else:
        need(a.get("route") in ROUTES, "matched=true 时 route 合法：%s" % a.get("route"))
    print("    turn=%s status=%s elapsed=%ss hb=%s route=%s matched=%s"
          % (safe(a.get("turn_id"), 24), a.get("status"), a.get("elapsed_s"),
             a.get("last_heartbeat_at"), a.get("route"), a.get("matched")))

print("[3] live 的阈值参数可调")
st, d2 = call("GET", "/api/agent/live?limit=5&stale_after_s=10&match_window_s=0&tool_calls=3")
th = (d2 or {}).get("thresholds") or {}
need(st == 200 and th.get("stale_after_s") == 10 and th.get("match_window_s") == 0 and th.get("limit") == 5,
     "阈值回显 stale_after_s=%s match_window_s=%s limit=%s" % (th.get("stale_after_s"),
                                                              th.get("match_window_s"), th.get("limit")))
# 阈值有上下限兜底，别让前端传个 0 或者天文数字进来
st, cl = call("GET", "/api/agent/live?limit=9999&stale_after_s=1")
th2 = (cl or {}).get("thresholds") or {}
need(st == 200 and th2.get("limit") == 200 and th2.get("stale_after_s") == 5,
     "越界阈值被收敛：limit 9999->%s，stale_after_s 1->%s" % (th2.get("limit"), th2.get("stale_after_s")))
need(len((d2 or {}).get("recent_tool_calls") or []) <= 3, "tool_calls=3 时事件流不超过 3 条")
need((d2 or {}).get("matched_count") == 0, "match_window_s=0 时一条都不该关联上")
st, bad = call("GET", "/api/agent/live?limit=abc")
need(st == 400, "limit=abc -> HTTP %s（参数错误应 400）" % st)

# ---------------------------------------------------------------------------
print("[4] GET /api/agent/client-sessions 形状")
st, c = call("GET", "/api/agent/client-sessions")
print("    HTTP %s" % st)
need(st == 200 and isinstance(c, dict), "返回 200 且是 JSON 对象")
c = c or {}
for f in ("clients", "sessions", "window_hours", "total", "offset", "limit", "precision", "note"):
    need(f in c, "含字段 %s" % f)
need(c.get("window_hours") == 168, "默认窗口 168 小时 = %s" % c.get("window_hours"))
need(isinstance(c.get("total"), int) and c["total"] >= len(c.get("sessions") or []),
     "total(%s) >= 本页条数(%s)" % (c.get("total"), len(c.get("sessions") or [])))
need("/api/agent/live" in (c.get("note") or ""), "note 里指明了与 /api/agent/live 的分工")

print("[5] clients 分组")
need(isinstance(c.get("clients"), list), "clients 是数组")
for g in c.get("clients") or []:
    for f in ("route", "channel", "label_hint", "requests_in_window", "sessions_estimate",
              "last_seen_at", "recent_minutes_active"):
        need(f in g, "分组字段 %s" % f)
    need(g.get("route") in ROUTES, "route 合法：%s" % g.get("route"))
    need(g.get("requests_in_window", 0) >= 1, "requests_in_window=%s" % g.get("requests_in_window"))
    need(1 <= g.get("sessions_estimate", 0) <= g.get("requests_in_window", 0),
         "1 <= sessions_estimate(%s) <= requests_in_window(%s)"
         % (g.get("sessions_estimate"), g.get("requests_in_window")))
    print("    %-26s 请求 %-4s 会话估算 %-3s 最近活跃 %-3s 最后一次 %s"
          % (g.get("label_hint"), g.get("requests_in_window"), g.get("sessions_estimate"),
             g.get("recent_minutes_active"), g.get("last_seen_at")))
need(sum(g.get("requests_in_window", 0) for g in c.get("clients") or []) == c.get("total"),
     "各分组请求数之和 == total（未过滤时）")

print("[6] sessions 列表字段")
for s in (c.get("sessions") or [])[:3]:
    for f in ("at", "route", "channel", "key_name", "team_name", "card_name", "model",
              "query", "status", "chars", "ms"):
        need(f in s, "明细字段 %s" % f)
    print("    %s %-22s %-12s %s" % (s.get("at"), safe(s.get("route"), 22),
                                     safe(s.get("key_name"), 12), safe(s.get("query"), 40)))
need(all("key_id" not in s for s in (c.get("sessions") or [])), "明细不回传 key_id")
blob = json.dumps(c, ensure_ascii=False) + json.dumps(d, ensure_ascii=False)
need("gw_bootstrap_" not in blob and KEY not in blob, "响应里不含任何 Key 明文")

print("[7] 分页与路由过滤")
st, p1 = call("GET", "/api/agent/client-sessions?limit=1&offset=0")
st2, p2 = call("GET", "/api/agent/client-sessions?limit=1&offset=1")
need(st == 200 and st2 == 200, "两页都 200")
if (p1 or {}).get("total", 0) >= 2:
    need(len(p1["sessions"]) == 1 and len(p2["sessions"]) == 1, "每页 1 条")
    need(p1["sessions"][0] != p2["sessions"][0], "offset=0 与 offset=1 不是同一条")
    need(p1["total"] == p2["total"], "total 与分页无关 = %s" % p1["total"])
for r in ROUTES:
    st, f = call("GET", "/api/agent/client-sessions?route=" + r)
    n = (f or {}).get("total")
    need(st == 200 and all(s.get("route") == r for s in (f or {}).get("sessions") or []),
         "route=%s -> HTTP %s，%s 条，全部命中该路由" % (r, st, n))
st, bad = call("GET", "/api/agent/client-sessions?route=nope")
need(st == 400, "route=nope -> HTTP %s（非法路由应 400）" % st)
st, w = call("GET", "/api/agent/client-sessions?hours=1")
need(st == 200 and (w or {}).get("window_hours") == 1
     and (w or {}).get("total", 0) <= c.get("total", 0), "hours=1 的窗口更小：%s 条" % (w or {}).get("total"))

print("[8] 没碰现有接口的返回形状（抽查三个）")
for path, field in (("/api/agent/injections?limit=3", "items"),
                    ("/api/agent/tool-calls?limit=3", "items"),
                    ("/api/agent/packs", "packs")):
    st, o = call("GET", path)
    need(st == 200 and field in (o or {}), "%s -> HTTP %s，仍有 %s" % (path, st, field))

# ---------------------------------------------------------------------------
print("[9] 任务 3：记忆管理员提炼参数的现成读写接口")
st, vs = call("GET", "/api/memory/vector/status")
cfg = (vs or {}).get("config") or {}
need(st == 200 and bool(cfg), "GET /api/memory/vector/status 带回 config")
for f in ("channel_id", "model", "conv_refine", "conv_min_chars", "conv_settle_min"):
    need(f in cfg, "config 里能读到 %s = %r" % (f, cfg.get(f)))

orig_min = cfg.get("conv_min_chars")
probe = 123 if orig_min != 123 else 124
st, after = call("PATCH", "/api/memory/vector/config", {"conv_min_chars": probe})
need(st == 200 and (after or {}).get("conv_min_chars") == probe,
     "PATCH conv_min_chars=%s -> HTTP %s，返回 %s" % (probe, st, (after or {}).get("conv_min_chars")))
_, vs2 = call("GET", "/api/memory/vector/status")
need(((vs2 or {}).get("config") or {}).get("conv_min_chars") == probe, "GET 回读确认生效")

# conv_settle_min：DEFAULT_CONFIG 里有、提炼逻辑会读，但 set_config 没有写分支 —— 这里把现状钉下来
st, st_after = call("PATCH", "/api/memory/vector/config", {"conv_settle_min": 99})
got = (st_after or {}).get("conv_settle_min")
print("    PATCH conv_settle_min=99 -> HTTP %s，回读 %r" % (st, got))
if got == 99:
    print("    OK   conv_settle_min 可写（已可配置）")
else:
    print("    注意 conv_settle_min 被静默忽略（仍为 %r）：set_config() 没有它的写分支，"
          "前端要能调这个参数需要后端补一行。见报告。" % got)
need(st == 200, "PATCH conv_settle_min 本身不报错 -> HTTP %s" % st)

st, back = call("PATCH", "/api/memory/vector/config", {"conv_min_chars": orig_min})
need(st == 200 and (back or {}).get("conv_min_chars") == orig_min,
     "conv_min_chars 已改回原值 %s" % orig_min)

print("\n结论: %s" % ("全部通过" if ok else "存在失败项"))
raise SystemExit(0 if ok else 1)
