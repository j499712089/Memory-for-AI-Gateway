# -*- coding: utf-8 -*-
"""身份卡权限（档位 + 跨范围授权）回归：默认行为不变、配置后生效、越权被拒绝、跨团队 / 跨卡授权生效、日志记录正确。

覆盖：
- 管理接口 GET / PUT /api/identity-admin/permissions/<身份卡id>（鉴权、默认值、校验、覆盖式更新）
- 默认档（write，没配置过）：能 save_memory；看不到别的身份卡 / 别的团队的私有记忆
- 档位 read：save_memory 被拒绝，错误信息里说明档位
- 授权 scope=card level=read：被授权的卡能搜到对方的私有记忆，没被授权的搜不到
- 授权 scope=team level=manage：能 edit_memory 改别团队的记忆；只有 read 授权时被拒绝
- delete_memory 进回收站（不是硬删）
- tool_calls.jsonl 里有 permission_level 和 access_via

用法：服务在运行时 python verify_permissions.py
只动本脚本自己建的记忆和自己改的权限配置，结束时清理 / 复原。
"""
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8200"
KEY = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                encoding="utf-8", errors="ignore").read()).group(0)   # 引导 Key 不写进代码库
DB = r"F:\memory_plus\.runtime\memory-gateway.db"
VEC = r"F:\memory_plus\.runtime\vector"
TRASH_FILE = os.path.join(VEC, "card_trash.json")
TOKEN = "AmethystBeacon.rotateSeed"        # 标识符：BM25 精确命中，不受语义相似度门槛影响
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


def _tool(key, name, args):
    """按 MCP 调一个工具，返回 (结果, 是否出错)。"""
    s, d, _ = call("POST", "/memory-mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": name, "arguments": args}}, key=key,
                   headers={"Accept": "application/json, text/event-stream"})
    r = (d or {}).get("result") or {} if isinstance(d, dict) else {}
    return r.get("structuredContent") or {}, bool(r.get("isError"))


def _keys_by_card():
    """每张身份卡一把可用的明文 Key（不落盘、不打印，只在内存里当请求头用）。"""
    con = sqlite3.connect(DB)
    rows = con.execute("SELECT m.identity_card_id, k.team_id, m.plaintext FROM api_key_meta m "
                       "JOIN api_keys k ON k.id = m.key_id WHERE m.identity_card_id IS NOT NULL "
                       "AND m.plaintext IS NOT NULL AND k.enabled = 1 AND k.revoked_at IS NULL").fetchall()
    con.close()
    out = {}
    for cid, team, key in rows:
        out.setdefault(cid, (key, team))
    return out


def _card_team(card_id):
    con = sqlite3.connect(DB)
    try:
        r = con.execute("SELECT team_id FROM identity_cards WHERE id=?", (card_id,)).fetchone()
        return r[0] if r else None
    finally:
        con.close()


def _wait_ready(timeout=240):
    """刚重启时向量模型还在加载、记忆管理员可能正在提炼，这时候新建卡片会 503 / 409。等它就绪。"""
    import time
    for _ in range(timeout // 3):
        s, d, _ = call("GET", "/api/memory/vector/status")
        if s == 200 and isinstance(d, dict) and (d.get("model") or {}).get("state") == "ready" \
                and not (d.get("librarian") or {}).get("running"):
            return True, (d.get("model") or {}).get("state")
        time.sleep(3)
    return False, (d.get("model") or {}).get("state") if isinstance(d, dict) else "?"


def _mem(title, content, owner):
    s, d, _ = call("POST", "/api/memory/cards",
                   {"title": title, "content": content, "kind": "fact", "owner": owner})
    return (d.get("id") if isinstance(d, dict) else None), s


def _purge(card_id):
    """测试记忆：删掉 + 把回收记录也拿掉，不留垃圾数据。"""
    if not card_id:
        return
    call("DELETE", "/api/memory/cards/" + card_id)
    _purge_trash(lambda x: (x.get("card") or (x.get("item") or {}).get("data") or {}).get("id") == card_id)


def _purge_trash(pred):
    if not os.path.exists(TRASH_FILE):
        return
    t = json.load(open(TRASH_FILE, encoding="utf-8"))
    json.dump([x for x in t if not pred(x)], open(TRASH_FILE, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def perm(card_id, body):
    return call("PUT", "/api/identity-admin/permissions/" + card_id, body)


def main():
    keys = _keys_by_card()
    teams = {}
    for cid, (_, team) in keys.items():
        teams.setdefault(team, []).append(cid)
    home = max(teams, key=lambda t: len(teams[t])) if teams else None
    mine = teams.get(home) or []
    other_team = next((t for t in teams if t != home), None)
    check("有两张同团队的身份卡 Key（A / B）", len(mine) >= 2, "团队 %s 共 %d 张" % (home, len(mine)))
    check("有另一个团队的身份卡 Key（C，用于跨团队测试）", other_team is not None, str(other_team))
    if len(mine) < 2 or not other_team:
        print("\n结论: 环境不满足（需要同团队 2 张 + 另一团队 1 张绑定身份卡的可用 Key）")
        failures.append("测试环境不足")
        return
    A, B = mine[0], mine[1]
    C = teams[other_team][0]
    ka, kb, kc = keys[A][0], keys[B][0], keys[C][0]
    team_x = _card_team(C)
    print("A=%s\nB=%s\nC=%s（团队 %s）\n" % (A, B, C, team_x))

    # ---- 管理接口：鉴权与默认值 ----
    s, _, _ = call("GET", "/api/identity-admin/permissions/" + A, key=None)
    check("权限接口需管理员鉴权", s == 401, "HTTP %s" % s)
    s, _, _ = call("GET", "/api/identity-admin/permissions/idc_not_exist")
    check("不存在的身份卡 404", s == 404, "HTTP %s" % s)
    call("PUT", "/api/identity-admin/permissions/" + A, {"reset": True})      # 从干净状态开始
    s, d, _ = call("GET", "/api/identity-admin/permissions/" + A)
    check("没配置过：默认档位 write、无授权、configured=false",
          s == 200 and d.get("level") == "write" and d.get("grants") == [] and d.get("configured") is False,
          str({k: d.get(k) for k in ("level", "configured", "grants")}) if isinstance(d, dict) else str(d))
    check("返回里带身份卡与团队名字（看板可直接显示）", isinstance(d, dict) and d.get("card_name") and d.get("team_name"),
          "%s / %s" % (d.get("card_name"), d.get("team_name")) if isinstance(d, dict) else "")

    ready, state = _wait_ready()
    check("向量模型就绪、记忆管理员空闲（下面要新建测试记忆）", ready, "model=%s" % state)
    if not ready:
        print("\n结论: 环境没就绪（向量模型 / 记忆管理员），稍后重跑")
        return

    mem_b = mem_x = saved = None
    try:
        # B（A 的同团队另一张卡）和 C（另一个团队）各一条私有记忆
        mem_b, s1 = _mem("回归测试：紫水晶航标的轮换口令",
                         "紫水晶航标用 %s 轮换种子，每 29 天换一次，只有 B 卡负责。" % TOKEN, B)
        mem_x, s2 = _mem("回归测试：青铜浮标的轮换口令",
                         "青铜浮标也用 %s 轮换种子，由另一个团队维护。" % TOKEN, C)
        check("建好两条测试私有记忆（B 名下 / 另一团队名下）", s1 == 201 and s2 == 201 and mem_b and mem_x,
              "HTTP %s / %s" % (s1, s2))

        found = lambda key, mid: any(r["id"] == mid for r in (_tool(key, "search_memory", {"query": TOKEN})[0]
                                                              .get("results") or []))
        # ---- 默认行为不变 ----
        out, err = _tool(kb, "search_memory", {"query": TOKEN})
        check("B 能搜到自己名下的记忆（基线）", not err and any(r["id"] == mem_b for r in out.get("results") or []),
              str([r["title"] for r in out.get("results") or []])[:120])
        check("默认档：A 搜不到同团队另一张卡的私有记忆（现状不变）", not found(ka, mem_b))
        check("默认档：A 搜不到别的团队的私有记忆（现状不变）", not found(ka, mem_x))
        out, err = _tool(ka, "get_memory", {"id": mem_b})
        check("默认档：A 也读不到（get_memory 拒绝）", err, str(out)[:100])

        title = "回归测试：权限默认档也能存经验"
        out, err = _tool(ka, "save_memory", {"title": title, "kind": "lesson",
                                             "content": "没配置过权限的身份卡默认是 write 档，应该照样能把经验存进记忆库。"})
        saved = out.get("id") if out.get("saved") else None
        check("默认档（没配置过）能 save_memory（回归）", not err and saved, str(out)[:140])

        # ---- 档位 read：不能写 ----
        s, d, _ = perm(A, {"level": "read"})
        check("配成 read 档", s == 200 and d.get("level") == "read" and d.get("configured") is True, "HTTP %s" % s)
        out, err = _tool(ka, "save_memory", {"title": "回归测试：read 档不该存得进去",
                                             "content": "read 档位的身份卡调用 save_memory 应该被拒绝，不该产生新卡片。"})
        msg = out.get("error") or ""
        check("read 档 save_memory 被拒绝，且错误信息提到档位", err and "read" in msg, msg[:140])
        out, err = _tool(ka, "search_memory", {"query": TOKEN})
        check("read 档照样能查", not err and isinstance(out.get("results"), list))
        s, _, _ = perm(A, {"level": "bogus"})
        check("非法档位 400", s == 400, "HTTP %s" % s)

        # ---- 跨卡授权（scope=card, level=read）----
        s, d, _ = perm(A, {"level": "write", "grants": [{"scope": "card", "target": B, "level": "read"}]})
        g = (d.get("grants") or [{}])[0] if isinstance(d, dict) else {}
        check("给 A 加一条对 B 的 card 级 read 授权", s == 200 and d.get("level") == "write"
              and len(d["grants"]) == 1 and g.get("target") == B and g.get("target_name") and g.get("exists"),
              str(g)[:160])
        check("被授权后 A 能搜到 B 的私有记忆", found(ka, mem_b))
        out, err = _tool(ka, "get_memory", {"id": mem_b})
        check("被授权后 A 能读 B 的记忆全文", not err and out.get("id") == mem_b, str(out)[:100])
        check("没被授权的 C 搜不到 B 的私有记忆", not found(kc, mem_b))
        check("read 级授权不等于能改：A 改 B 的记忆被拒绝",
              _tool(ka, "edit_memory", {"id": mem_b, "title": "回归测试：不该改成这样"})[1])
        check("A 删 B 的记忆也被拒绝", _tool(ka, "delete_memory", {"id": mem_b})[1])
        check("A 仍然搜不到别团队的记忆（授权只开了 B 这一张卡）", not found(ka, mem_x))

        # ---- 跨团队授权（scope=team）----
        out, err = _tool(ka, "edit_memory", {"id": mem_x, "title": "回归测试：没授权不该改得动"})
        check("没有团队授权时 A 改不了别团队的记忆", err, (out.get("error") or "")[:120])
        s, d, _ = perm(A, {"grants": [{"scope": "card", "target": B, "level": "read"},
                                      {"scope": "team", "target": team_x, "level": "read"}]})
        check("再加一条对团队 X 的 read 授权（grants 覆盖式更新）", s == 200 and len(d.get("grants") or []) == 2,
              str([(x["scope"], x["level"]) for x in d.get("grants") or []]))
        check("team 级 read 授权：A 能搜到别团队的记忆", found(ka, mem_x))
        out, err = _tool(ka, "edit_memory", {"id": mem_x, "title": "回归测试：read 授权不该改得动"})
        check("team 级只有 read 时改写被拒绝，错误信息提到 manage", err and "manage" in (out.get("error") or ""),
              (out.get("error") or "")[:140])
        s, d, _ = perm(A, {"grants": [{"scope": "team", "target": team_x, "level": "manage"}]})
        check("把团队 X 的授权升到 manage（覆盖掉之前的两条）", s == 200 and len(d.get("grants") or []) == 1
              and d["grants"][0]["level"] == "manage", str(d.get("grants"))[:160])
        new_title = "回归测试：青铜浮标口令（已被跨团队 manage 改写）"
        out, err = _tool(ka, "edit_memory", {"id": mem_x, "title": new_title})
        check("有 team 级 manage 授权：A 能 edit_memory 改别团队的记忆",
              not err and out.get("edited") and out.get("access_via") == "grant:team:" + team_x, str(out)[:170])
        out, err = _tool(ka, "get_memory", {"id": mem_x})
        check("改写真的生效了", not err and out.get("title") == new_title, str(out.get("title"))[:80])
        check("授权被覆盖后 A 又搜不到 B 的记忆了（覆盖式更新生效）", not found(ka, mem_b))

        # ---- delete_memory 进回收站，不是硬删 ----
        s, d, _ = call("POST", "/memory-api/tools/call", {"name": "delete_memory", "arguments": {"id": mem_x}}, key=ka)
        tid = d.get("trash_id") if isinstance(d, dict) else None
        check("REST 入口也能调新工具：delete_memory", s == 200 and tid, "HTTP %s · %s" % (s, str(d)[:120]))
        _, tl, _ = call("GET", "/api/memory/cards/trash")
        in_trash = [x for x in (tl.get("items") or tl.get("trash") or []) if x.get("trash_id") == tid] \
            if isinstance(tl, dict) else []
        check("删除的记忆在回收站里（不是硬删）", bool(in_trash) and _tool(ka, "get_memory", {"id": mem_x})[1],
              "trash_id=%s" % tid)
        if tid:
            s, _, _ = call("POST", "/api/memory/cards/restore", {"trash_id": tid})
            check("回收站能把它恢复回来", s == 200, "HTTP %s" % s)

        # ---- 自己名下的记忆不需要额外授权 ----
        if saved:
            out, err = _tool(ka, "edit_memory", {"id": saved, "content": "自己名下的记忆，write 档也能直接改写，不用额外授权。"})
            check("自己名下的记忆：直接可以 edit_memory（access_via=own）",
                  not err and out.get("edited") and out.get("access_via") == "own", str(out)[:150])
            saved = out.get("id") or saved

        # ---- 授权校验 ----
        s, _, _ = perm(A, {"grants": [{"scope": "team", "target": "team-not-exist", "level": "read"}]})
        check("授权指向不存在的团队 400", s == 400, "HTTP %s" % s)
        s, _, _ = perm(A, {"grants": [{"scope": "card", "target": "idc_not_exist", "level": "read"}]})
        check("授权指向不存在的身份卡 400", s == 400, "HTTP %s" % s)
        s, _, _ = perm(A, {"grants": [{"scope": "card", "target": A, "level": "manage"}]})
        check("给自己授权 400（自己名下本来就能管）", s == 400, "HTTP %s" % s)
        s, _, _ = perm(A, {"grants": [{"scope": "bogus", "target": B, "level": "read"}]})
        check("非法 scope 400", s == 400, "HTTP %s" % s)
        s, d, _ = call("GET", "/api/identity-admin/permissions/" + A)
        check("校验失败不会改坏已有配置", s == 200 and len(d.get("grants") or []) == 1
              and d["grants"][0]["scope"] == "team", str(d.get("grants"))[:140])

        # ---- 调用日志 ----
        s, d, _ = call("GET", "/api/agent/tool-calls?limit=40")
        items = d.get("items") or [] if isinstance(d, dict) else []
        check("工具调用日志里有 permission_level 和 access_via",
              s == 200 and items and all("permission_level" in i and "access_via" in i for i in items[:10]),
              str({k: items[0].get(k) for k in ("tool", "permission_level", "access_via")}) if items else "无记录")
        via = [i for i in items if str(i.get("access_via") or "").startswith("grant:team:" + team_x)]
        check("靠跨团队授权通过的调用，日志记下了 grant:team:<id>", bool(via),
              str([(i["tool"], i["access_via"]) for i in via[:3]]))
        own = [i for i in items if i.get("tool") == "save_memory" and i.get("access_via") == "own"]
        check("只动自己范围的调用记为 own", bool(own), str([(i["tool"], i["permission_level"]) for i in own[:3]]))
        lvl = [i for i in items if i.get("tool") == "save_memory" and i.get("permission_level") == "read"]
        check("被拒绝的 read 档调用也记下了档位", bool(lvl), "%d 条" % len(lvl))
    finally:
        for m in (mem_b, mem_x, saved):
            _purge(m)
        _purge_trash(lambda x: str((x.get("card") or (x.get("item") or {}).get("data") or {})
                                   .get("title", "")).startswith("回归测试"))
        s, d, _ = call("PUT", "/api/identity-admin/permissions/" + A, {"reset": True})
        check("清理：A 的权限配置复原为默认（沿用默认档）",
              s == 200 and d.get("configured") is False and d.get("level") == "write", str(d)[:120])

    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (len(failures), ", ".join(failures))))


if __name__ == "__main__":
    main()
    sys.exit(1 if failures else 0)
