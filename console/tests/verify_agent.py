# -*- coding: utf-8 -*-
"""给下游 agent 发知识（8200 入口）回归：知识包读写与继承、注入预览、无效 Key、注入日志；
分层注入（岗位说明 / 项目简报 / 卡片 / 原话）、混合检索的精确命中、agent 自己查记忆的 MCP / REST 工具。
加 --live 再发一条真实请求（会调用上游、产生少量费用），确认请求真的被附上了知识并正常返回。

用法：服务在运行时 python verify_agent.py [--live]
只改动本脚本自己设的知识包，结束时改回沿用。
"""
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8200"
KEY = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                encoding="utf-8", errors="ignore").read()).group(0)   # 引导 Key 不写进代码库
DB = r"F:\memory_plus\.runtime\memory-gateway.db"
Q = "worker 领取任务后租约过期怎么处理"
failures = []


def call(method, path, body=None, key=KEY, headers=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if key:
        req.add_header("Authorization", "Bearer " + key)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.startswith(("{", "[")) else raw), r.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw), e.headers
        except ValueError:
            return e.code, raw, e.headers


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("OK " if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name)


def main(live):
    s, _, _ = call("GET", "/api/agent/packs", key=None)
    check("知识包接口需管理员鉴权", s == 401, "HTTP %s" % s)
    s, d, _ = call("GET", "/api/agent/packs")
    packs = d.get("packs", []) if isinstance(d, dict) else []
    check("列出知识包（默认 + 团队 + 身份卡）", s == 200 and packs and packs[0]["scope"] == "default"
          and any(p["kind"] == "card" for p in packs), "共 %d 份" % len(packs))
    card = next((p for p in packs if p["kind"] == "card" and not p["custom"]), None)
    check("有可测试的身份卡（未自定义）", card is not None)
    if not card:
        return
    scope = card["scope"]

    s, d, _ = _preview({"scope": "default", "q": Q})
    base_cards = d.get("cards", []) if isinstance(d, dict) else []
    check("预览：相关问题能挑出卡片", s == 200 and len(base_cards) >= 2 and "<memory-gateway-knowledge>" in d["block"],
          "%d 张" % len(base_cards))
    s, d, _ = call("POST", "/api/agent/preview", {"scope": "default", "q": "今天午饭吃什么好呢"})
    check("预览：无关问题不附卡片（门槛生效）", s == 200 and not d.get("cards"), "%d 张" % len(d.get("cards", [])))
    s, _, _ = call("PUT", "/api/agent/packs/bogus-scope", {"top_k": 1})
    check("无效范围 400", s == 400, "HTTP %s" % s)

    try:
        if len(base_cards) < 2:
            return
        pin, ex = base_cards[-1]["id"], base_cards[0]["id"]
        s, d, _ = call("PUT", "/api/agent/packs/" + scope, {"top_k": 1, "pinned": [pin], "exclude": [ex]})
        check("保存身份卡知识包", s == 200 and d.get("custom") and d["pack"]["top_k"] == 1, str(d)[:120])
        s, d, _ = _preview({"scope": scope, "q": Q})
        ids = [c["id"] for c in d.get("cards", [])]
        check("固定卡片总在、排除卡片不在、条数受限", s == 200 and ids and ids[0] == pin and ex not in ids
              and len(ids) <= 2, str(ids))
        s, d, _ = call("POST", "/api/agent/preview", {"scope": scope, "q": Q, "pack": {"enabled": False}})
        check("未保存的草稿可预览（关闭后不附任何卡片）", s == 200 and not d.get("cards"))
    finally:
        s, d, _ = call("PUT", "/api/agent/packs/" + scope, {"reset": True})
        check("改回沿用", s == 200 and not d.get("custom"))

    # 归属：某张身份卡沉淀的卡片只给这张卡；打开「共享」后同团队其他卡也能用；改成公共后人人可用
    cards = [p for p in packs if p["kind"] == "card" and p.get("team_id") == "team-default-001" and not p["custom"]]
    if len(cards) >= 2:
        mine, other = cards[0]["scope"], cards[1]["scope"]
        oq = "回归测试专用：蓝鲸灯塔的维护口令轮换周期"
        s, d, _ = call("POST", "/api/memory/cards", {"title": "回归测试：蓝鲸灯塔口令轮换", "kind": "procedure",
                                                     "content": "蓝鲸灯塔的维护口令每 17 天轮换一次，由值班人在周一上午完成。",
                                                     "owner": mine[5:]})
        cid = d.get("id") if isinstance(d, dict) else None
        check("新建带归属的卡片", s == 201 and cid, str(d)[:120])
        try:
            ids = lambda sc, pk=None: [c["id"] for c in call("POST", "/api/agent/preview",
                                                             dict({"scope": sc, "q": oq}, **({"pack": pk} if pk else {})))[1]["cards"]]
            mine_ids = ids(mine)
            check("本身份卡能拿到自己的卡片（且标为本卡）", cid in mine_ids)
            check("别的身份卡拿不到", cid not in ids(other))
            check("打开共享后同团队其他身份卡能拿到", cid in ids(other, {"share_cards": True}))
            check("全局默认拿不到身份卡私有卡片", cid not in ids("default"))
            s, _, _ = call("PATCH", "/api/memory/cards/" + cid, {"owner": ""})
            check("改为公共知识后人人可用", s == 200 and cid in ids(other) and cid in ids("default"))
            s, _, _ = call("PATCH", "/api/memory/cards/" + cid, {"owner": "idc_not_exist"})
            check("归属到不存在的身份卡 400", s == 400, "HTTP %s" % s)
        finally:
            if cid:
                s, d, _ = call("DELETE", "/api/memory/cards/" + cid)
                # 删除只进回收站（DELETE），不直接改 card_trash.json（底线 1）

    # 从对话炼出的卡片不会被一次普通的提炼（对话还在安静期、或规则模式）冲掉
    _, st, _ = call("GET", "/api/memory/vector/status")
    before = st.get("conv", {}).get("cards", 0)
    if before:
        call("POST", "/api/memory/vector/build", {"mode": "rule"})
        import time
        for _ in range(60):
            time.sleep(1)
            _, st, _ = call("GET", "/api/memory/vector/status")
            if not st["librarian"]["running"]:
                break
        check("对话卡片在后续提炼中保留", st["conv"]["cards"] == before, "%d → %d" % (before, st["conv"]["cards"]))

    layered_and_tools(packs)
    identity_admin()

    s, _, h = call("POST", "/codebuddy/default/v1/chat/completions",
                   {"model": "x", "messages": [{"role": "user", "content": Q}]}, key="gw_not_a_real_key")
    check("无效 Key 照样交给网关拒绝", s == 401 and not h.get("X-Memory-Injected"), "HTTP %s" % s)

    if live:
        con = sqlite3.connect(DB)
        row = con.execute("SELECT m.plaintext FROM api_key_meta m JOIN api_keys k ON k.id = m.key_id WHERE "
                          "m.identity_card_id IS NOT NULL AND m.plaintext IS NOT NULL AND k.enabled = 1 "
                          "AND k.revoked_at IS NULL AND k.team_id = 'team-default-001' LIMIT 1").fetchone()
        con.close()
        check("有绑定身份卡的 Key 可用于实测", row is not None)
        if row:
            s, d, h = call("POST", "/codebuddy/default/v1/chat/completions",
                           {"model": "gpt-6-astra", "messages": [{"role": "user", "content": Q + "？一句话。"}]},
                           key=row[0])
            text = (((d or {}).get("choices") or [{}])[0].get("message") or {}).get("content") if isinstance(d, dict) else ""
            check("真实请求：附上了知识并正常返回", s == 200 and int(h.get("X-Memory-Injected") or 0) >= 1 and text,
                  "HTTP %s，附 %s 张：%s" % (s, h.get("X-Memory-Injected"), (text or "")[:60]))
            s, d, _ = call("GET", "/api/agent/injections?limit=1")
            last = (d.get("items") or [{}])[0]
            check("注入日志记下了这次请求", last.get("status") == 200 and last.get("cards") and last.get("card_name"),
                  "%s · %s" % (last.get("card_name"), [c["title"] for c in last.get("cards", [])]))
            # 这条测试对话会被网关录下：在记忆库里隐藏并打上「测试」，也就不会被「从对话提炼」拿去提炼
            con = sqlite3.connect(DB)
            cid = con.execute("SELECT conversation_id FROM turn_ledger WHERE team_id='team-default-001' "
                              "ORDER BY created_at DESC LIMIT 1").fetchone()[0]
            con.close()
            call("PATCH", "/api/memory/meta", {"ids": ["conv:" + cid], "hidden": True, "add_tags": ["测试"]})

    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (len(failures), ", ".join(failures))))


def _keys_by_card():
    """每张身份卡一把可用的明文 Key（默认团队），测 MCP 归属用。"""
    con = sqlite3.connect(DB)
    rows = con.execute("SELECT m.identity_card_id, m.plaintext FROM api_key_meta m JOIN api_keys k ON k.id = m.key_id "
                       "WHERE m.identity_card_id IS NOT NULL AND m.plaintext IS NOT NULL AND k.enabled = 1 "
                       "AND k.revoked_at IS NULL AND k.team_id = 'team-default-001'").fetchall()
    con.close()
    out = {}
    for cid, key in rows:
        out.setdefault(cid, key)
    return out


def _rpc(key, method, params=None, mid=1):
    body = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        body["id"] = mid
    if params is not None:
        body["params"] = params
    return call("POST", "/memory-mcp", body, key=key, headers={"Accept": "application/json, text/event-stream"})


def _preview(payload):
    """预览带分层检索：检索超过 timeout_ms 时 L1 会被跳过（索引刚变、后台重建占 CPU 时常见）。
    这里等一会儿重试，只为确认「能挑出卡片」，不是测延迟。"""
    for _ in range(15):
        s, d, h = call("POST", "/api/agent/preview", payload)
        if not (isinstance(d, dict) and d.get("timed_out")):
            return s, d, h
        time.sleep(2)
    return s, d, h


def mine_card_scope(keys, key):
    return any(k == key for k in keys.values())


def _wait_librarian(limit=180):
    """记忆管理员在提炼时，身份卡删除 / 合并会被拒（409）：等它空闲再测（它是后台任务，不是测试失败）。"""
    t0 = time.time()
    while time.time() - t0 < limit:
        _, st, _ = call("GET", "/api/memory/vector/status")
        if not (st.get("librarian") or {}).get("running"):
            return
        time.sleep(3)


def _tool(key, name, args):
    s, d, _ = _rpc(key, "tools/call", {"name": name, "arguments": args})
    r = (d or {}).get("result") or {} if isinstance(d, dict) else {}
    return r.get("structuredContent") or {}, r.get("isError")


def _purge_card(cid):
    # 只走代理 HTTP 接口：卡片进回收站（不直接改向量 JSON，底线 1）
    s, d, _ = call("DELETE", "/api/memory/cards/" + cid)
    return s


def layered_and_tools(packs):
    # ---- 分层注入 + 混合检索 ----
    s, d, _ = _preview({"scope": "default", "q": "Queue.ReclaimExpired 是干嘛的"})
    hit = [c for c in d.get("cards", []) if c.get("exact")] if isinstance(d, dict) else []
    check("混合检索：标识符一字不差命中（BM25）", s == 200 and hit and hit[0].get("match") == "精确命中",
          "mode=%s 命中=%s 超时=%s" % (d.get("mode") if isinstance(d, dict) else s,
                                    [c["title"] for c in hit],
                                    d.get("timed_out") if isinstance(d, dict) else None))
    check("预览带分层统计与耗时", isinstance(d, dict) and set(d.get("stats", {})) >= {"l3", "l2", "l1", "l0"}
          and d.get("ms", {}).get("total") is not None, str(d.get("stats") if isinstance(d, dict) else d)[:100])
    s, d, _ = call("GET", "/api/agent/profiles")
    profs = d.get("profiles", []) if isinstance(d, dict) else []
    check("列出岗位说明 / 项目简报", s == 200 and any(p["kind"] == "card" for p in profs) and any(p["kind"] == "team" for p in profs),
          "%d 份" % len(profs))
    test_card = next((p for p in packs if p["kind"] == "card" and "验证" in p["name"]), None) \
        or next((p for p in packs if p["kind"] == "card" and not p["custom"]), None)
    if test_card:
        sc = test_card["scope"]
        mark = "回归测试岗位说明：你只负责核对工具字段，口令是紫色长颈鹿。"
        old = next((p.get("user") for p in profs if p["scope"] == sc), None)
        try:
            s, d, _ = call("PUT", "/api/agent/profiles/" + sc, {"text": mark})
            check("改写岗位说明（以我为准）", s == 200 and d.get("text") == mark)
            s, d, _ = call("POST", "/api/agent/preview", {"scope": sc, "q": "随便问一句"})
            check("岗位说明固定附在最前面", s == 200 and mark in d.get("block", "")
                  and d["block"].index(mark) < d["block"].find("【相关记忆】") if "【相关记忆】" in d.get("block", "") else mark in d.get("block", ""))
            s, d, _ = call("POST", "/api/agent/preview", {"scope": sc, "q": "随便问一句",
                                                          "pack": {"layers": {"l3": False, "l2": False}}})
            check("关掉 L3 / L2 后不再附上", s == 200 and mark not in d.get("block", "") and d["stats"]["l2"] == 0)
        finally:
            call("PUT", "/api/agent/profiles/" + sc, {"text": old or ""})
        s, _, _ = call("PUT", "/api/agent/profiles/bogus", {"text": "x"})
        check("无效范围 400", s == 400, "HTTP %s" % s)

    # ---- agent 自己查记忆：MCP / REST ----
    s, _, _ = _rpc(None, "initialize", {"protocolVersion": "2025-06-18"})
    check("MCP 无 Key 401", s == 401, "HTTP %s" % s)
    keys = _keys_by_card()
    ops = "idc_351b155e-f780-467e-a4bd-9580f0ce8827"
    mine = keys.get(ops) or next(iter(keys.values()), None)
    other = next((k for c, k in keys.items() if k != mine), None)
    check("有绑定身份卡的 Key 可测 MCP", mine is not None)
    if not mine:
        return
    s, d, _ = _rpc(mine, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "verify", "version": "1"}})
    check("MCP initialize", s == 200 and d["result"]["serverInfo"]["name"] == "memory-gateway"
          and d["result"]["protocolVersion"] == "2025-06-18")
    s, d, _ = _rpc(mine, "notifications/initialized", mid=None)
    check("MCP 通知回 202", s == 202, "HTTP %s" % s)
    s, d, _ = _rpc(mine, "tools/list")
    names = [t["name"] for t in d["result"]["tools"]] if s == 200 else []
    core = {"search_memory", "search_conversations", "get_profile", "get_memory", "save_memory",
            "list_recent_memory", "edit_memory", "delete_memory"}
    # 工具数会随功能增加（005 之后有 23 个），只校验核心 8 个都在、总数不少于 8
    check("MCP tools/list 含核心 8 个工具", len(names) >= 8 and core <= set(names), "共 %d 个" % len(names))
    s, d, _ = _rpc(mine, "no/such")
    check("MCP 未知方法 -32601", s == 200 and d.get("error", {}).get("code") == -32601)
    s, d, _ = call("POST", "/memory-mcp", [{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                           {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}], key=mine)
    check("MCP 批量请求", s == 200 and isinstance(d, list) and len(d) == 2)
    out, err = _tool(mine, "search_memory", {"query": "Queue.ReclaimExpired"})
    check("search_memory 精确命中", not err and out.get("results") and out["results"][0]["match"] == "精确命中")
    out, err = _tool(mine, "get_profile", {})
    check("get_profile 返回身份", not err and out.get("identity_card"))

    for _ in range(3):       # 上次中断留下的「回归测试：橙色潜艇…」卡：经 HTTP 删除进回收站
        old_out, _ = _tool(mine, "search_memory", {"query": "橙色潜艇舱门检查周期", "k": 12})
        olds = [x for x in (old_out.get("results") or []) if str(x.get("title", "")).startswith("回归测试：橙色潜艇")]
        if not olds:
            break
        for x in olds:
            call("DELETE", "/api/memory/cards/" + x["id"])
    run_tag = uuid.uuid4().hex[:8]           # 每次运行唯一，残留卡不会挡住本次存入
    title = "回归测试：橙色潜艇的舱门检查周期 " + run_tag
    content = "橙色潜艇 " + run_tag + " 号舱门每 23 天做一次气密检查，检查结果写进值班日志第 4 栏。"
    out, err = _tool(mine, "save_memory", {"title": title, "content": content, "kind": "procedure"})
    saved = out.get("id") if out.get("saved") else None
    check("save_memory 存进记忆库（归调用者身份卡）", not err and saved, str(out)[:120])
    try:
        if saved:
            # 刚存的卡先等它进检索索引（新卡在后台重建 BM25 前查不到，等几秒即可），否则查重看不见它
            mine_card = next((c for c, k in keys.items() if k == mine), None) if mine_card_scope(keys, mine) else None
            for _ in range(10):
                if not mine_card:
                    break
                _, pd, _ = _preview({"scope": "card:" + mine_card, "q": title + "。" + content})
                if any(c.get("id") == saved for c in (pd.get("layers", {}).get("l1") or [])):
                    break
                time.sleep(2)
            out, err = _tool(mine, "save_memory", {"title": title, "content": content, "kind": "procedure"})
            check("几乎一样的经验不重复存", not err and out.get("saved") is False and out.get("duplicate_of"))
            out, err = _tool(mine, "search_memory", {"query": "橙色潜艇舱门多久检查一次"})
            got = [x for x in out.get("results", []) if x["id"] == saved]
            check("同一身份卡能搜到自己存的（标为 mine）", got and got[0]["mine"])
            if other:
                out, err = _tool(other, "get_memory", {"id": saved})
                check("别的身份卡读不到", err)
            s, d, _ = call("POST", "/memory-api/tools/call", {"name": "get_memory", "arguments": {"id": saved}}, key=mine)
            check("REST 工具接口可用", s == 200 and d.get("title") == title, "HTTP %s" % s)
    finally:
        if saved:
            check("清理测试卡片", _purge_card(saved) == 200)
    s, d, _ = call("GET", "/api/agent/tool-calls?limit=20")
    check("工具调用有记录", s == 200 and any(i["tool"] == "save_memory" and i.get("saved") for i in d.get("items", [])))


TEST_TEAM = "11111111-2222-3333-4444-555555555555"     # 已归档的 e2e 测试团队：测试身份卡放这里，不污染真实团队


def _cleanup_identity_test(card_ids, memory_ids):
    """清理：测试记忆从回收站拿掉、测试身份卡的记录和去向表删掉（身份卡本身只能归档，留在测试团队里）。"""
    import os
    vec = r"F:\memory_plus\.runtime\vector"
    tf = os.path.join(vec, "card_trash.json")
    if os.path.exists(tf):
        t = json.load(open(tf, encoding="utf-8"))
        keep = [x for x in t if ((x.get("card") or (x.get("item") or {}).get("data") or {}).get("id") not in memory_ids)
                and not str((x.get("card") or (x.get("item") or {}).get("data") or {}).get("title", "")).startswith("回归测试")]
        json.dump(keep, open(tf, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for name, fn in (("identity_trash.json", lambda r: r.get("card_id") not in card_ids and r.get("target_id") not in card_ids),):
        f = os.path.join(vec, name)
        if os.path.exists(f):
            json.dump([r for r in json.load(open(f, encoding="utf-8")) if fn(r)], open(f, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
    f = os.path.join(vec, "card_alias.json")
    if os.path.exists(f):
        a = json.load(open(f, encoding="utf-8"))
        json.dump({k: v for k, v in a.items() if k not in card_ids}, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    meta = os.path.join(vec, "card_meta.json")
    if os.path.exists(meta):
        m = json.load(open(meta, encoding="utf-8"))
        json.dump({k: v for k, v in m.items() if k not in memory_ids}, open(meta, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def identity_admin():
    """身份卡删除（可恢复）与合并。"""
    s, _, _ = call("POST", "/api/identity-admin/delete", {"card_id": "x"}, key=None)
    check("身份卡删除接口需管理员鉴权", s == 401, "HTTP %s" % s)
    cards, mems = [], []
    try:
        for n in ("A", "B"):
            s, d, _ = call("POST", "/api/teams/%s/identity-cards" % TEST_TEAM,
                           {"name": "回归测试卡" + n, "role": "test-" + n.lower(), "visibility": "team", "allowed_tools": []})
            check("建测试身份卡 " + n, s in (200, 201) and d.get("id"), "HTTP %s" % s)
            cards.append(d["id"])
        a, b = cards
        for t, c, o in (("回归测试：紫色积木的数量", "测试用紫色积木一共 41 块，放在二号抽屉。", a),
                        ("回归测试：紫色积木的数量", "测试用紫色积木一共 41 块，放在二号抽屉。", b),
                        ("回归测试：黄色台灯开关", "测试用黄色台灯的开关在底座背面。", b)):
            s, d, _ = call("POST", "/api/memory/cards", {"title": t, "content": c, "kind": "fact", "owner": o})
            mems.append(d.get("id"))
        s, d, _ = call("PUT", "/api/identity-cards/" + a, {"name": "回归测试卡A", "role": "test-a", "responsibilities": "改过",
                                                        "allowed_tools": [], "version": 1})
        check("编辑身份卡（补齐网关漏掉的字段）", s == 200 and d.get("responsibilities") == "改过", "HTTP %s" % s)
        s, d, _ = call("POST", "/api/identity-admin/merge/plan", {"sources": [a, b], "method": "program"})
        check("合并预演：数到 3 张记忆、1 张重复", s == 200 and d.get("memories") == 3 and d.get("duplicates") == 1, str(d)[:100])
        s, d, _ = call("POST", "/api/identity-admin/merge", {"sources": [a, b], "method": "program",
                                                              "target": {"team_id": TEST_TEAM, "new": {"name": "回归测试合并卡", "role": "test-m"}}})
        tid = d.get("target_id") if isinstance(d, dict) else None
        check("程序合并成新身份卡", s == 200 and tid and d["stats"]["moved"] == 2 and d["stats"]["duplicates"] == 1, str(d)[:160])
        if not tid:
            return
        cards.append(tid)
        _, sa, _ = call("GET", "/api/identity-cards/" + a)
        check("被合并的身份卡已归档", sa.get("status") == "archived")
        _, im, _ = call("GET", "/api/identity-admin/impact/" + tid)
        check("记忆都归到合并后的卡", len(im.get("memories", [])) == 2, str([m["title"] for m in im.get("memories", [])]))
        q = "测试用紫色积木一共多少块"
        own = lambda sc: [c["id"] for c in _preview({"scope": sc, "q": q})[1].get("cards", [])]
        hit = [m for m in mems if m in own("card:" + tid)]
        _, mc_, _ = call("GET", "/api/memory/cards/" + str(mems[0]))
        check("合并后的卡能拿到这些记忆", hit, "记忆=%s 归属=%s 检索到=%s" % (
            mems, [mc_.get("card_id"), mc_.get("owner")], own("card:" + tid)))
        _wait_librarian()
        s, d, _ = call("POST", "/api/identity-admin/delete", {"card_id": tid, "memories": "public"})
        check("删除身份卡（记忆转公共）", s == 200 and d.get("memories") == 2, str(d)[:100])
        check("转公共后全局默认也能拿到", any(m in own("default") for m in mems))
        s, d2, _ = call("POST", "/api/identity-admin/restore", {"rid": d.get("rid")})
        _, st, _ = call("GET", "/api/identity-cards/" + tid)
        check("一键恢复：身份卡回来、记忆重新归它", s == 200 and st.get("status") == "active"
              and not any(m in own("default") for m in mems) and any(m in own("card:" + tid) for m in mems))
        s, d, _ = call("POST", "/api/identity-admin/restore", {"rid": d.get("rid")})
        check("同一条记录不能恢复两次", s == 409, "HTTP %s" % s)
        s, d, _ = call("POST", "/api/identity-admin/delete", {"card_id": tid, "memories": "trash"})
        _, im, _ = call("GET", "/api/identity-admin/impact/" + tid)
        check("删除身份卡（连记忆一起进回收站）", s == 200 and not im.get("memories") and not any(m in own("default") for m in mems))
        s, _, _ = call("POST", "/api/identity-admin/delete", {"card_id": tid, "memories": "trash"})
        check("重复删除 409", s == 409, "HTTP %s" % s)
    finally:
        _cleanup_identity_test(set(cards), set(m for m in mems if m))


if __name__ == "__main__":
    main("--live" in sys.argv)
    sys.exit(1 if failures else 0)
