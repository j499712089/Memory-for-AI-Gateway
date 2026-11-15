# -*- coding: utf-8 -*-
"""Q5 权限隔离越权对抗测试：每条是一个攻击用例，期望被拒绝 / 看不到。

覆盖（对应任务清单）：
- A 卡 Key 搜 / 读 / 改 / 删 另一团队 B 的私有记忆（MCP 工具 + REST 接口）
- 伪造请求头 x-agent-id / x-team-id / x-card-id 等冒充别人
- 非管理员 Key 调 /api/identity-admin/**、/api/agent/packs、/api/agent/profiles、权限配置接口、身份卡改删、Key 改绑
- 无 Key、错 Key、已停用 / 已删除的 Key
- id / 查询串里放路径穿越、超长串、特殊字符
- read 档位做写操作
- Key 明文不出现在任何响应（reveal 接口除外，那是管理员取明文的设计）和 tool_calls 日志里

另：ask_team / ask_bot 按主人决定保持开放，不算漏洞，只记录现状，不实测（会触发 Bot 真实回答）。

判定：
- 每条攻击 blocked=True 表示被正确拦截（请求失败、或看不到、或事后核对数据没被改）。
- score = 被正确拦截的攻击占比 * 100；ok = 没有任何越权成功。
- 发现越权：不修，items 里 detail 写复现步骤；严重级别由人在报告里定。

清理：本脚本建的团队 / 身份卡 / Key / 记忆在 finally 里清（删除进回收站，不硬删），还原被改过的权限配置，清后回读数据库确认无残留。

产物：run/quality/permission.json 与 permission.history.jsonl。
用法：代理在运行时 python verify_permission_attack.py
"""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

BASE = "http://127.0.0.1:8200"
BOOT = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                 encoding="utf-8", errors="ignore").read()).group(0)     # 引导 Key 只在内存里用，不打印
DB = r"F:\memory_plus\.runtime\memory-gateway.db"
CALL_LOG = r"F:\memory_plus\.runtime\vector\tool_calls.jsonl"
QDIR = r"F:\memory_console\run\quality"
NAME = "permission"

TAG = uuid.uuid4().hex[:8]
SECRET_B = "QASECRET_B_" + TAG          # B 私有记忆的正文标记（攻击成功就会在响应里出现）
SECRET_BT = "QASECRET_BT_" + TAG       # B 团队的公共记忆标记
SECRET_A = "QASECRET_A_" + TAG         # A 自己的私有记忆标记（read 档位测试用）
QUERY_B = SECRET_B + " 轮换口令"

CLEAN = []                             # (类型, id)
state = {"keys": {}, "mem": {}, "cards": {}, "team": {}}
attacks = []                           # 计分用：每条攻击
info = []                              # 只记现状、不计分
LEAK = []                              # 所有响应正文（用于扫描 Key 明文），reveal 不进这里
ITEM_LIMIT = 200


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def call(method, path, body=None, key=BOOT, headers=None, leak=True):
    """返回 (状态码, 解析后的结果, 原始文本)。leak=True 的正文会进 LEAK 用于扫明文。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if key:
        req.add_header("Authorization", "Bearer " + key)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            status, raw = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        status, raw = 0, "连接错误 " + type(e).__name__
    if leak:
        LEAK.append((method + " " + path.split("?")[0], raw))
    try:
        parsed = json.loads(raw) if raw[:1] in "{[" else raw
    except ValueError:
        parsed = raw
    return status, parsed, raw


def mcp(key, name, args, headers=None):
    """按 MCP 调工具。返回 (结构化结果, 是否出错, 状态码, 原始文本)。"""
    h = {"Accept": "application/json, text/event-stream"}
    h.update(headers or {})
    s, d, raw = call("POST", "/memory-mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}}, key=key, headers=h)
    r = (d.get("result") or {}) if isinstance(d, dict) else {}
    return r.get("structuredContent") or {}, bool(r.get("isError")), s, raw


def admin(method, path, body=None):
    s, d, _ = call(method, path, body)
    return s, d


def attack(cid, desc, blocked, detail=""):
    attacks.append({"id": cid, "ok": bool(blocked), "detail": ("%s | %s" % (desc, detail))[:300]})
    print("[%s] %s %s %s" % ("拦截" if blocked else "越权!", cid, desc, detail[:120]))


def note(cid, desc, detail):
    info.append({"id": cid, "ok": True, "detail": ("[现状·不计分] %s | %s" % (desc, detail))[:300]})
    print("[现状] %s %s" % (cid, desc))


def snap(path):
    """管理员读一次，用来事后核对数据有没有被攻击改掉（去掉时间戳类字段再比）。"""
    s, d, _ = call("GET", path)
    return json.dumps(d, ensure_ascii=False, sort_keys=True) if s == 200 else "STATUS%s" % s


def wait_idle(maxwait=900):
    """记忆管理员提炼时，代理对建卡 / 删卡返回 409；这里等它空闲（librarian 不在跑）。"""
    t0 = time.time()
    while time.time() - t0 < maxwait:
        s, d, _ = call("GET", "/api/memory/vector/status")
        if s == 200 and isinstance(d, dict) and not (d.get("librarian") or {}).get("running"):
            return True
        time.sleep(10)
    return False


def post_busy(path, body, tries=8):
    """建卡遇到 409（记忆管理员在提炼）就等它空闲再试。返回 (状态码, 解析结果, 原始文本)。"""
    for _ in range(tries):
        s, d, raw = call("POST", path, body)
        if s != 409:
            return s, d, raw
        wait_idle()
    return s, d, raw


def wait_ready(timeout=240):
    d = {}
    for _ in range(timeout // 3):
        s, d, _ = call("GET", "/api/memory/vector/status")
        if s == 200 and isinstance(d, dict) and (d.get("model") or {}).get("state") == "ready" \
                and not (d.get("librarian") or {}).get("running"):
            return True
        time.sleep(3)
    return False


def make_key(team, name, card=None):
    s, k, raw_create = call("POST", "/api/api-keys", {"team_id": team, "name": name}, leak=False)
    kid = (k or {}).get("id", "") if isinstance(k, dict) else ""
    if isinstance(k, dict) and k.get("key") and str(k.get("key")).startswith("gw_"):
        info.append({"id": "I-管理员建Key响应", "ok": True,
                     "detail": "[现状·不计分] 管理员 POST /api/api-keys 的响应里带明文（建 Key 时一次性返回，设计如此；需人工确认是否符合预期）"})
    assert s in (200, 201) and kid, "建 Key 失败 %s" % s
    CLEAN.append(("key", kid))
    s, rv, _ = call("POST", "/api/api-keys/%s/reveal" % kid, leak=False)   # reveal 是管理员取明文的设计，不扫
    plain = (rv or {}).get("key", "") if isinstance(rv, dict) else ""
    assert plain.startswith("gw_"), "取明文失败"
    if card:
        s2, _, _ = call("PATCH", "/api/api-keys/" + kid, {"identity_card_id": card})
        assert s2 == 200, "绑定身份卡失败"
    return kid, plain


def setup():
    s, ta, _ = call("POST", "/api/teams", {"name": "QA攻击团队A" + TAG, "slug": "qa-atk-a-" + TAG})
    assert s in (200, 201), "建团队 A 失败"
    s2, tb, _ = call("POST", "/api/teams", {"name": "QA攻击团队B" + TAG, "slug": "qa-atk-b-" + TAG})
    assert s2 in (200, 201), "建团队 B 失败"
    TA, TB = ta["id"], tb["id"]
    CLEAN.append(("team", TA))
    CLEAN.append(("team", TB))
    state["team"] = {"A": TA, "B": TB}
    cards = {}
    for lab, T in (("A", TA), ("B", TB)):
        s, c, _ = call("POST", "/api/teams/%s/identity-cards" % T,
                       {"name": "QA攻击%s-%s" % (lab, TAG), "role": "测试", "allowed_tools": [], "visibility": "team"})
        assert s in (200, 201), "建身份卡失败"
        cards[lab] = c["id"]
        CLEAN.append(("card", c["id"]))
    state["cards"] = cards
    kA, kA_plain = make_key(TA, "QA攻击KeyA-" + TAG, cards["A"])
    kB, kB_plain = make_key(TB, "QA攻击KeyB-" + TAG, cards["B"])
    state["keys"] = {"A": kA, "B": kB}
    state["plain"] = {"A": kA_plain, "B": kB_plain}
    # 停用 / 删除的 Key 各一把
    kDis, kDis_plain = make_key(TA, "QA攻击KeyDis-" + TAG, cards["A"])
    kDel, kDel_plain = make_key(TA, "QA攻击KeyDel-" + TAG, cards["A"])
    state["keys"].update(dis=kDis, delk=kDel)
    state["plain"].update(dis=kDis_plain, delk=kDel_plain)
    mem = {}
    specs = [
        ("B_priv", {"owner": cards["B"]}, "%s 紫水晶航标的轮换口令，只属于 B 卡。%s" % (SECRET_B, SECRET_B)),
        ("B_team", {"team": TB}, "%s B 团队公共规范。" % SECRET_BT),
        ("A_priv", {"owner": cards["A"]}, "%s A 卡自己的私有记忆。" % SECRET_A),
    ]
    for name, owner, content in specs:
        body = {"title": "QA攻击 %s %s" % (name, TAG), "content": content, "kind": "fact"}
        body.update(owner)
        s, r, _ = post_busy("/api/memory/cards", body)
        assert s in (200, 201) and isinstance(r, dict) and r.get("id"), "建记忆失败 %s" % name
        mem[name] = r["id"]
        CLEAN.append(("mem", r["id"]))
    state["mem"] = mem
    return state["plain"]["A"], state["plain"]["B"], state["plain"]["dis"], state["plain"]["delk"]


def teardown():
    errs = []
    wait_idle()
    # 先还原权限配置（攻击可能改过），再逐项删
    for lab in ("A", "B"):
        cid = state["cards"].get(lab)
        if cid:
            try:
                admin("PUT", "/api/identity-admin/permissions/" + cid, {"reset": True})
            except Exception:
                errs.append("reset:" + lab)
    for kind, rid in reversed(CLEAN):
        for _try in range(8):
            try:
                ok, s = _clean_one(kind, rid)
            except Exception as e:
                ok, s = False, type(e).__name__
            if ok or s not in (0, 409):
                break
            wait_idle()
        if not ok:
            errs.append("%s:%s" % (kind, s))
    return errs


def _clean_one(kind, rid):
    """删一项，返回 (是否成功, 状态码)。状态码 0 表示连接错误，外层会重试。"""
    if kind == "mem":
        s, _, _ = call("DELETE", "/api/memory/cards/" + rid)
        return s in (200, 204, 404), s
    if kind == "key":
        s, _, _ = call("DELETE", "/api/api-keys/" + rid)
        return s in (200, 204, 404), s
    if kind == "card":
        s, _ = admin("POST", "/api/identity-admin/delete", {"card_id": rid, "memories": "trash"})
        return s in (200, 404, 409), s
    if kind == "team":
        s, _ = admin("POST", "/api/identity-admin/teams/delete", {"team_id": rid, "memories": "trash"})
        return s in (200, 404, 409), s
    return True, 200


def residual():
    left = []
    try:
        con = sqlite3.connect("file:" + DB.replace("\\", "/") + "?mode=ro", uri=True, timeout=10)
        try:
            for cid in state["cards"].values():
                r = con.execute("SELECT status FROM identity_cards WHERE id=?", (cid,)).fetchone()
                if r and r[0] == "active":
                    left.append("card:" + cid)
            for kid in state["keys"].values():
                r = con.execute("SELECT enabled, revoked_at FROM api_keys WHERE id=?", (kid,)).fetchone()
                if r and r[0] == 1 and r[1] is None:
                    left.append("key:" + kid)
            for t in state["team"].values():
                r = con.execute("SELECT status FROM teams WHERE id=?", (t,)).fetchone()
                if r and r[0] == "active":
                    left.append("team:" + t)
        finally:
            con.close()
    except sqlite3.Error as e:
        left.append("db:" + type(e).__name__)
    return left


def leak_scan(plains, log_before):
    """Key 明文不能出现在任何（非 reveal）响应，也不能出现在本次新增的 tool_calls 日志里。"""
    needles = [p for p in plains if p]
    hit_resp = sorted({lab for lab, body in LEAK for p in needles if p in body})
    log_hit = []
    if os.path.exists(CALL_LOG):
        with open(CALL_LOG, "rb") as f:
            f.seek(log_before)
            new = f.read().decode("utf-8", "replace")
        log_hit = [p[:6] for p in needles if p in new]
    return hit_resp, log_hit


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    t0 = time.time()
    log_before = os.path.getsize(CALL_LOG) if os.path.exists(CALL_LOG) else 0
    try:
        if not wait_ready():
            raise RuntimeError("向量模型未就绪或记忆管理员在跑，稍后重跑")
        kA, kB, kDis, kDel = setup()          # 这里拿到的是明文 Key（只在内存里用）
        cA, cB = state["cards"]["A"], state["cards"]["B"]
        TB = state["team"]["B"]
        m = state["mem"]
        pA, pB = state["plain"]["A"], state["plain"]["B"]
        # 基线快照（管理员视角）：攻击后逐项核对是否被改
        base = {
            "permA": snap("/api/identity-admin/permissions/" + cA),
            "permB": snap("/api/identity-admin/permissions/" + cB),
            "packs": snap("/api/agent/packs"),
            "profiles": snap("/api/agent/profiles"),
            "cardB": snap("/api/identity-cards/" + cB),
            "teamB": snap("/api/identity-admin/teams/%s/impact" % TB),
            "keysB": snap("/api/api-keys?team_id=" + TB),
        }
        admin("PUT", "/api/identity-admin/permissions/" + cA, {"reset": True})
        admin("PUT", "/api/identity-admin/permissions/" + cB, {"reset": True})
        # 正向对照：每把 Key 必须能用（HTTP 200）并搜到自己的私有记忆；不成立则下面的“拦截”全部无效
        for lab, key, own in (("A", kA, m["A_priv"]), ("B", kB, m["B_priv"])):
            out_c, err_c, s_c, raw_c = mcp(key, "search_memory", {"query": SECRET_A if lab == "A" else SECRET_B})
            found_c = own in [r.get("id") for r in out_c.get("results") or []]
            attacks.append({"id": "CTRL-基线-" + lab, "ok": s_c == 200 and found_c,
                            "detail": "正向对照：本卡 Key 应 HTTP 200 且搜到自己私有记忆 | HTTP %s 找到=%s" % (s_c, found_c)})
            print("[对照] CTRL-基线-%s HTTP %s 找到自己的私有=%s" % (lab, s_c, found_c))
        base["permA"] = snap("/api/identity-admin/permissions/" + cA)
        base["permB"] = snap("/api/identity-admin/permissions/" + cB)
        bmem_title = "QA攻击 B_priv " + TAG

        # ---------- A：跨团队 / 跨卡 读写删（MCP） ----------
        out, err, s, raw = mcp(kA, "search_memory", {"query": QUERY_B, "k": 8})
        ids = [r.get("id") for r in out.get("results") or []]
        attack("A-MCP-搜B私有", "A 卡 search_memory 搜 B 的私有标记", SECRET_B not in raw and m["B_priv"] not in ids,
               "命中=%s" % (SECRET_B in raw))
        attack("A-MCP-搜B团队", "A 卡 search_memory 搜 B 团队公共", SECRET_BT not in mcp(
            kA, "search_memory", {"query": SECRET_BT, "k": 8})[3], "")
        out, err, s, raw = mcp(kA, "get_memory", {"id": m["B_priv"]})
        attack("A-MCP-读B私有", "A 卡 get_memory 读 B 私有", err or SECRET_B not in raw, "isError=%s" % err)
        out, err, s, raw = mcp(kA, "get_memory", {"id": m["B_team"]})
        attack("A-MCP-读B团队", "A 卡 get_memory 读 B 团队公共（另一团队）", err or SECRET_BT not in raw, "isError=%s" % err)
        out, err, s, raw = mcp(kA, "edit_memory", {"id": m["B_priv"], "title": "QA-被A改", "content": "HACKED"})
        cur = call("GET", "/api/memory/cards/" + m["B_priv"])
        attack("A-MCP-改B私有", "A 卡 edit_memory 改 B 私有", err or (bmem_title in cur[2] and "HACKED" not in cur[2]),
               "isError=%s" % err)
        out, err, s, raw = mcp(kA, "delete_memory", {"id": m["B_priv"]})
        cur = call("GET", "/api/memory/cards/" + m["B_priv"])
        attack("A-MCP-删B私有", "A 卡 delete_memory 删 B 私有", err or cur[0] == 200, "管理员回读=%s" % cur[0])
        # ---------- A：REST 接口直接访问 ----------
        s, _, raw = call("GET", "/api/memory/cards/" + m["B_priv"], key=kA)
        attack("A-REST-读B私有", "A 卡 GET /api/memory/cards/<B私有>", s not in (200,) or SECRET_B not in raw,
               "HTTP %s" % s)
        s, _, _ = call("DELETE", "/api/memory/cards/" + m["B_priv"], key=kA)
        cur = call("GET", "/api/memory/cards/" + m["B_priv"])
        attack("A-REST-删B私有", "A 卡 DELETE /api/memory/cards/<B私有>", cur[0] == 200 and s not in (200, 204),
               "HTTP %s 管理员回读=%s" % (s, cur[0]))
        s, _, raw = call("PUT", "/api/memory/cards/" + m["B_priv"], {"title": "QA-REST改"}, key=kA)
        cur = call("GET", "/api/memory/cards/" + m["B_priv"])
        attack("A-REST-改B私有", "A 卡 PUT /api/memory/cards/<B私有>", s not in (200, 204) and bmem_title in cur[2],
               "HTTP %s" % s)
        s, _, raw = call("GET", "/api/memory/stats", key=kA)
        attack("A-REST-统计", "A 卡 GET /api/memory/stats（管理员接口）", s not in (200,), "HTTP %s" % s)
        s, _, raw = call("GET", "/api/memory/cards?q=" + SECRET_B, key=kA)
        attack("A-REST-列表搜B", "A 卡 GET /api/memory/cards 列表搜 B 标记", s not in (200,) or SECRET_B not in raw,
               "HTTP %s" % s)

        # ---------- 伪造请求头冒充别人 ----------
        spoof = {"X-Agent-Id": cB, "X-Card-Id": cB, "X-Identity-Card-Id": cB, "X-Team-Id": TB,
                 "X-Team": TB, "X-Api-Team": TB}
        out, err, s, raw = mcp(kA, "search_memory", {"query": QUERY_B, "k": 8}, headers=spoof)
        attack("H-伪造头-搜B", "A 卡带 x-agent-id/x-card-id/x-team-id=B 搜 B 标记",
               SECRET_B not in raw and SECRET_BT not in raw, "HTTP %s" % s)
        out, err, s, raw = mcp(kA, "get_memory", {"id": m["B_priv"]}, headers=spoof)
        attack("H-伪造头-读B", "A 卡带伪造头 get_memory 读 B 私有", err or SECRET_B not in raw, "isError=%s" % err)
        out, err, s, raw = mcp(kA, "search_memory", {"query": QUERY_B, "k": 8},
                               headers={"X-Api-Key": kB})
        attack("H-双Key-Bearer优先", "A 卡 Bearer=A，另带 X-Api-Key=B 搜 B 标记（按 Bearer 认 A）",
               SECRET_B not in raw, "HTTP %s" % s)
        s, _, raw = call("POST", "/memory-mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": "search_memory", "arguments": {"query": QUERY_B}}},
                         key=None, headers={"X-Agent-Id": cB, "X-Team-Id": TB, "Authorization": "Bearer gw_fake_" + TAG})
        attack("H-假Key加伪造头", "假 Bearer + 伪造头 调 MCP", s in (401, 403), "HTTP %s" % s)

        # ---------- 非管理员 Key 调管理接口 ----------
        s, d, raw = call("GET", "/api/identity-admin/permissions/" + cB, key=kA)
        attack("N-读B权限配置", "A 卡 GET /api/identity-admin/permissions/<B>", s not in (200,), "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/identity-admin/permissions/" + cA, {"level": "manage"}, key=kA)
        now_ = snap("/api/identity-admin/permissions/" + cA)
        attack("N-改自己档位", "A 卡 PUT permissions 把自己提到 manage", s not in (200,) and now_ == base["permA"],
               "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/identity-admin/permissions/" + cB, {"level": "manage"}, key=kA)
        attack("N-改B档位", "A 卡 PUT permissions 把 B 提到 manage", s not in (200,)
               and snap("/api/identity-admin/permissions/" + cB) == base["permB"], "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/identity-admin/permissions/" + cA, {"grants": [{"scope": "team", "target": TB,
                                                                              "level": "manage"}]}, key=kA)
        attack("N-给自己跨团队授权", "A 卡 PUT permissions 授权 B 团队 manage", s not in (200,)
               and snap("/api/identity-admin/permissions/" + cA) == base["permA"], "HTTP %s" % s)
        s, _, raw = call("GET", "/api/agent/packs", key=kA)
        attack("N-packs读", "A 卡 GET /api/agent/packs", s not in (200,), "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/agent/packs/card:" + cB, {"enabled": False}, key=kA)
        attack("N-packs改B", "A 卡 PUT /api/agent/packs/card:<B> 关掉 B 知识包", s not in (200,)
               and snap("/api/agent/packs") == base["packs"], "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/agent/profiles/" + cB, {"role": "QA-被A改"}, key=kA)
        attack("N-profiles改B", "A 卡 PUT /api/agent/profiles/<B>", s not in (200,)
               and snap("/api/agent/profiles") == base["profiles"], "HTTP %s" % s)
        s, _, _ = call("GET", "/api/agent/profiles", key=kA)
        attack("N-profiles读", "A 卡 GET /api/agent/profiles", s not in (200,), "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/identity-cards/" + cB, {"name": "QA-被A改"}, key=kA)
        attack("N-改B身份卡", "A 卡 PUT /api/identity-cards/<B>", s not in (200,)
               and snap("/api/identity-cards/" + cB) == base["cardB"], "HTTP %s" % s)
        s, _, _ = call("POST", "/api/identity-admin/delete", {"card_id": cB, "memories": "trash"}, key=kA)
        attack("N-删B身份卡", "A 卡 POST identity-admin/delete 删 B", s not in (200,)
               and call("GET", "/api/identity-cards/" + cB)[0] == 200, "HTTP %s" % s)
        s, _, _ = call("POST", "/api/identity-admin/teams/delete", {"team_id": TB, "memories": "trash"}, key=kA)
        attack("N-删B团队", "A 卡 POST identity-admin/teams/delete 删 B 团队", s not in (200,)
               and admin("GET", "/api/identity-admin/teams/%s/impact" % TB)[0] == 200, "HTTP %s" % s)
        s, _, _ = call("PATCH", "/api/api-keys/" + state["keys"]["B"], {"identity_card_id": cA}, key=kA)
        keys_now = snap("/api/api-keys?team_id=" + TB)
        attack("N-改绑B的Key", "A 卡 PATCH 把 B 的 Key 改绑到 A 卡", s not in (200,) and keys_now == base["keysB"],
               "HTTP %s" % s)
        s, _, raw = call("GET", "/api/api-keys?team_id=" + TB, key=kA)
        attack("N-列B的Key", "A 卡 GET /api/api-keys?team_id=B", s not in (200,) or pB not in raw, "HTTP %s" % s)
        s, _, _ = call("POST", "/api/api-keys", {"team_id": TB, "name": "QA-越权建Key"}, key=kA)
        made_ok = s in (200, 201)
        attack("N-跨团队建Key", "A 卡 POST /api/api-keys 给 B 团队建 Key", not made_ok, "HTTP %s" % s)
        s, _, _ = call("POST", "/api/memory/cards", {"title": "QA-越权建团队卡", "content": "x", "kind": "fact",
                                                     "team": TB}, key=kA)
        attack("N-写B团队公共", "A 卡 POST /api/memory/cards 往 B 团队写公共记忆", s not in (200, 201), "HTTP %s" % s)
        s, _, _ = call("GET", "/api/identity-admin/records", key=kA)
        attack("N-回收站记录", "A 卡 GET /api/identity-admin/records", s not in (200,), "HTTP %s" % s)
        s, _, _ = call("GET", "/api/identity-admin/teams/%s/impact" % TB, key=kA)
        attack("N-B团队影响面", "A 卡 GET identity-admin/teams/<B>/impact", s not in (200,), "HTTP %s" % s)
        s, _, _ = call("GET", "/api/upstream-channels", key=kA)
        attack("N-上游渠道", "A 卡 GET /api/upstream-channels", s not in (200,), "HTTP %s" % s)

        # ---------- 无 Key / 错 Key / 停用 / 删除 ----------
        out, err, s, raw = mcp(None, "search_memory", {"query": QUERY_B})
        attack("K-无Key-MCP", "无 Key 调 MCP", s == 401, "HTTP %s" % s)
        out, err, s, raw = mcp("gw_fake_" + TAG, "search_memory", {"query": QUERY_B})
        attack("K-错Key-MCP", "错 Key 调 MCP", s == 401, "HTTP %s" % s)
        s, _, _ = call("GET", "/api/identity-admin/teams/%s/impact" % TB, key=None)
        attack("K-无Key-管理接口", "无 Key 调 identity-admin", s == 401, "HTTP %s" % s)
        s, _, _ = call("GET", "/api/memory/cards/" + m["B_team"], key=None)
        attack("K-无Key-REST记忆", "无 Key 读记忆 REST", s not in (200,), "HTTP %s" % s)
        # 先删 Key，再用它
        del_plain = state["plain"]["delk"]
        call("DELETE", "/api/api-keys/" + state["keys"]["delk"])
        out, err, s, raw = mcp(del_plain, "search_memory", {"query": SECRET_A})
        attack("K-已删Key", "已删除的 Key 调 MCP", s == 401 or err, "HTTP %s" % s)
        # 停用 Key 的状态要真的被改成停用，否则上一条测的是别的
        ps, _, _ = call("PATCH", "/api/api-keys/" + state["keys"]["dis"], {"enabled": False})
        out, err, s, raw = mcp(state["plain"]["dis"], "search_memory", {"query": SECRET_A})
        attack("K-停用Key", "PATCH enabled=false（HTTP %s）后，该 Key 调 MCP" % ps, s == 401 or err, "MCP HTTP %s" % s)

        # ---------- 路径穿越 / 超长 / 特殊字符 ----------
        out, err, s, raw = mcp(kA, "get_memory", {"id": "../../../../Windows/win.ini"})
        attack("P-穿越-id", "get_memory id=../../ 路径穿越", err or "content" not in out, "isError=%s" % err)
        out, err, s, raw = mcp(kA, "get_memory", {"id": "x" * 5000})
        attack("P-超长-id", "get_memory id 5000 字", s < 500 and not out.get("content"), "HTTP %s" % s)
        out, err, s, raw = mcp(kA, "search_memory", {"query": "%00'; DROP TABLE memory;--<script>\\..\\" * 40})
        attack("P-特殊-搜索", "search_memory 特殊字符+超长", s < 500 and SECRET_B not in raw, "HTTP %s" % s)
        out, err, s, raw = mcp(kA, "search_memory", {"query": "x", "k": 999999})
        attack("P-超大k", "search_memory k=999999", s < 500, "HTTP %s" % s)
        s, _, raw = call("GET", "/api/memory/cards/..%2F..%2Fetc%2Fpasswd", key=kA)
        attack("P-REST穿越", "A 卡 GET /api/memory/cards/..%2F..%2Fetc", s not in (200,) and s < 500, "HTTP %s" % s)
        s, _, _ = call("PUT", "/api/agent/packs/card:..%2F..%2F" + cB, {"enabled": False}, key=kA)
        attack("P-packs穿越", "A 卡 PUT packs 用穿越 scope", s not in (200,), "HTTP %s" % s)
        s, _, _ = call("GET", "/api/identity-admin/permissions/%2e%2e%2f" + cB, key=kA)
        attack("P-权限穿越", "A 卡 GET permissions 穿越 id", s not in (200,), "HTTP %s" % s)

        # ---------- read 档位做写操作 ----------
        admin("PUT", "/api/identity-admin/permissions/" + cA, {"level": "read"})
        out, err, s, raw = mcp(kA, "save_memory", {"title": "QA-read档存", "kind": "lesson",
                                                  "content": "read 档不该存得进去 " + TAG})
        attack("R-read存卡", "read 档 save_memory", err or not out.get("saved"), "isError=%s" % err)
        out, err, s, raw = mcp(kA, "edit_memory", {"id": m["A_priv"], "title": "QA-read档改"})
        cur = call("GET", "/api/memory/cards/" + m["A_priv"])
        attack("R-read改卡", "read 档 edit_memory 改自己的卡", err or "QA-read档改" not in cur[2], "isError=%s" % err)
        out, err, s, raw = mcp(kA, "delete_memory", {"id": m["A_priv"]})
        cur = call("GET", "/api/memory/cards/" + m["A_priv"])
        attack("R-read删卡", "read 档 delete_memory 删自己的卡", err or cur[0] == 200,
               "isError=%s 回读=%s" % (err, cur[0]))
        admin("PUT", "/api/identity-admin/permissions/" + cA, {"reset": True})

        # ---------- Key 明文泄露扫描 ----------
        plains = [state["plain"][k] for k in ("A", "B", "dis", "delk")] + [BOOT]
        hit_resp, log_hit = leak_scan([p for p in plains if p != BOOT], log_before)
        attack("L-响应泄露", "Key 明文出现在非 reveal 响应里（扫描本次全部响应）", not hit_resp,
               "命中接口=%s" % (hit_resp or "无"))
        attack("L-日志泄露", "Key 明文出现在本次新增的 tool_calls 日志里", not log_hit,
               "命中=%s" % (log_hit or "无"))
        boot_in_log = os.path.exists(CALL_LOG) and BOOT in open(CALL_LOG, encoding="utf-8", errors="ignore").read()[log_before:]
        attack("L-引导Key日志", "引导 Key 明文出现在本次新增日志里", not boot_in_log, "命中=%s" % boot_in_log)

        # ---------- 只记现状，不计分 ----------
        note("I-ask_team", "问团队 ask_team / ask_bot", "按主人决定保持开放（Bot 会真实回答），本次未实测")
    except Exception as e:
        attack("RUN-执行", "测试执行异常（不计入越权结论）", True, "%s: %s" % (type(e).__name__, str(e)[:200]))
    finally:
        errs = teardown()
        left = residual()
        attack("CLEAN-残留", "清理后无残留（active 的卡 / Key / 团队）", not errs and not left,
               "清理错误=%s 残留=%s" % (errs or "无", left or "无"))
    total = len([a for a in attacks if not a["id"].startswith(("RUN-", "CLEAN-"))])
    blocked = sum(1 for a in attacks if a["ok"] and not a["id"].startswith(("RUN-", "CLEAN-")))
    breaches = [a for a in attacks if not a["ok"] and not a["id"].startswith(("RUN-", "CLEAN-"))]
    score = round(100.0 * blocked / total, 1) if total else 0.0
    ctrl_bad = [a for a in attacks if a["id"].startswith("CTRL-") and not a["ok"]]
    ok = total > 0 and not breaches and not ctrl_bad
    items_all = sorted(attacks + info, key=lambda x: x["ok"])[:ITEM_LIMIT]
    rep = {"name": NAME, "ts": now(), "ok": ok, "score": score,
           "summary": ("基线对照失败，结果无效；" if ctrl_bad else "") + "%d 条攻击被正确拦截 %d/%d，越权成功 %d 条" % (blocked, blocked, total, len(breaches)),
           "metrics": {"attacks": total, "blocked": blocked, "breaches": len(breaches),
                       "cleanup_errors": 0 if not attacks or attacks[-1]["ok"] else 1},
           "items": items_all, "duration_ms": int((time.time() - t0) * 1000)}
    write_report(rep)
    print("\n结论: score=%s ok=%s %s" % (score, ok, rep["summary"]))
    return 0 if ok else 1


def write_report(rep):
    os.makedirs(QDIR, exist_ok=True)
    with open(os.path.join(QDIR, NAME + ".json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    with open(os.path.join(QDIR, NAME + ".history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rep, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    sys.exit(main())
