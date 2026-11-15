# -*- coding: utf-8 -*-
"""关系图 / 记忆资产 / 卡片来源链 / 完整对话记录 四个新接口的回归。

覆盖：
- GET /api/memory/relation-graph：鉴权、没有 layer:* 节点、团队与身份卡数跟直接查库一致、
  某张身份卡的 memory_count 跟现场过滤 index.json 对账、Key 节点不泄露明文、按团队过滤
- GET /api/memory/assets：鉴权、total 跟 /api/memory/vector/status 的条目数一致、
  树上各项 + 公共 + unassigned 之和等于 total、按团队过滤
- GET /api/memory/cards/<id>：三种来源（l1 提炼 / 对话提炼 / agent 存的）的来源链字段、
  first_seen 写一次之后不变、inject_count 与 used_by 跟 injections.jsonl 对账、404
- GET /api/memory/conversation：鉴权、参数校验、两种协议的工具名都解析出来、
  user_text_full 比旧的 request_text() 完整、自动继续识别、reply_source 三态、分页
另外确认 /api/memory/graph 的行为没被改动（仍然有 layer:* 行星、仍然是 nodes/links/label 形状）。

用法：服务在运行时 python verify_relation.py
"""
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8200"
KEY = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                encoding="utf-8", errors="ignore").read()).group(0)   # 引导 Key 不写进代码库
DB = r"F:\memory_plus\.runtime\memory-gateway.db"
VEC = r"F:\memory_plus\.runtime\vector"
INDEX = os.path.join(VEC, "index.json")
INJ = os.path.join(VEC, "injections.jsonl")
CARD_META = os.path.join(VEC, "card_meta.json")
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
            return r.status, (json.loads(raw) if raw[:1] in ("{", "[") else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw}


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("OK " if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name)


def _db(sql, *args):
    """只读查网关库，用来和接口返回对账。"""
    con = sqlite3.connect("file:%s?mode=ro" % DB.replace("\\", "/"), uri=True)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _index():
    with open(INDEX, encoding="utf-8") as f:
        return json.load(f)


def _meta():
    try:
        with open(CARD_META, encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        return {}


def _owner(d, meta):
    """和 memory_vector.owner_of 同一套规则（人工改过的归属优先），用来独立对账。
    这里不跟合并/删除别名链（card_alias.json 为空时等价；不为空时跳过对账并说明）。"""
    m = meta.get(d["id"], {})
    return (m.get("owner") or None) if "owner" in m else (d.get("card_id") or None)


def _inj_lines():
    try:
        with open(INJ, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f.readlines()[-5000:] if ln.strip()]
    except (OSError, ValueError):
        return []


def _plaintext_keys():
    """库里所有 Key 明文，用来确认接口响应里一个都不出现。"""
    try:
        return [r[0] for r in _db("SELECT plaintext FROM api_key_meta WHERE plaintext IS NOT NULL")
                if r[0]]
    except sqlite3.Error:
        return []


# ---------------------------------------------------------------------------
# 任务 1：关系图
# ---------------------------------------------------------------------------

def relation_graph():
    s, _ = call("GET", "/api/memory/relation-graph", key=None)
    check("关系图需管理员鉴权", s == 401, "HTTP %s" % s)

    s, g = call("GET", "/api/memory/relation-graph")
    ok_shape = s == 200 and isinstance(g.get("nodes"), list) and isinstance(g.get("links"), list)
    check("关系图返回 nodes/links", ok_shape, "HTTP %s" % s)
    if not ok_shape:
        return None

    bad = [n["id"] for n in g["nodes"] if str(n.get("id", "")).startswith("layer:")]
    check("关系图里没有 layer:* 节点", not bad, "多出来的: %s" % bad)
    types = {n["type"] for n in g["nodes"]}
    check("节点类型只有 team/card/agent/public", types <= {"team", "card", "agent", "public"},
          str(sorted(types)))

    n_team = len([n for n in g["nodes"] if n["type"] == "team"])
    n_card = len([n for n in g["nodes"] if n["type"] == "card"])
    n_key = len([n for n in g["nodes"] if n["type"] == "agent"])
    db_team = _db("SELECT count(*) FROM teams WHERE status='active'")[0][0]
    # 身份卡：启用中，且所属团队也是启用中的（关系图只画活跃团队这一棵树）
    db_card = _db("SELECT count(*) FROM identity_cards c JOIN teams t ON t.id=c.team_id "
                  "WHERE c.status='active' AND t.status='active'")[0][0]
    db_key = _db("SELECT count(*) FROM api_keys k JOIN teams t ON t.id=k.team_id "
                 "WHERE k.enabled=1 AND k.revoked_at IS NULL AND t.status='active'")[0][0]
    check("团队数与直接查库一致", n_team == db_team, "接口 %s / 库 %s" % (n_team, db_team))
    check("身份卡数与直接查库一致", n_card == db_card, "接口 %s / 库 %s" % (n_card, db_card))
    check("Key 数与直接查库一致（启用中、未撤销）", n_key == db_key,
          "接口 %s / 库 %s" % (n_key, db_key))
    check("有且只有一个公共桶", len([n for n in g["nodes"] if n["type"] == "public"]) == 1)

    # 身份卡的 memory_count 跟现场过滤 index.json 对账：挑一张真的有记忆的
    idx, meta = _index(), _meta()
    alias_clean = not json.load(open(os.path.join(VEC, "card_alias.json"), encoding="utf-8")) \
        if os.path.exists(os.path.join(VEC, "card_alias.json")) else True
    own = {}
    for it in idx:
        o = _owner(it["data"], meta)
        if o:
            own[o] = own.get(o, 0) + 1
    cards = {n["id"][5:]: n for n in g["nodes"] if n["type"] == "card"}
    withmem = [c for c in cards if own.get(c)]
    if not alias_clean:
        check("身份卡 memory_count 对账（跳过：存在身份卡合并/删除别名）", True, "card_alias.json 非空")
    elif withmem:
        cid = withmem[0]
        check("某张有记忆的身份卡 memory_count 与 index.json 一致",
              cards[cid]["memory_count"] == own[cid],
              "%s: 接口 %s / 现场 %s" % (cards[cid]["name"], cards[cid]["memory_count"], own[cid]))
    else:
        check("没有身份卡私有记忆，改为校验公共桶", True, "全部记忆都是公共的")

    pub = next(n for n in g["nodes"] if n["type"] == "public")
    live = sum(1 for it in idx if not _owner(it["data"], meta) and not it["data"].get("team_id"))
    if alias_clean:
        check("公共桶（team_id 与 card_id 都空）与 index.json 一致", pub["memory_count"] == live,
              "接口 %s / 现场 %s" % (pub["memory_count"], live))

    # 卡片 / Key 节点的必有字段
    ok = all(all(k in n for k in ("name", "team_id", "key_count", "memory_count"))
             for n in g["nodes"] if n["type"] == "card")
    check("身份卡节点含 key_count / memory_count", ok)
    keys = [n for n in g["nodes"] if n["type"] == "agent"]
    ok = all(all(k in n for k in ("name", "card_id", "team_id", "saved_count",
                                  "injected_count", "granularity")) for n in keys)
    check("Key 节点含 saved_count / injected_count / granularity", ok)
    check("saved_count 标明统计粒度", all(n["granularity"] in ("key", "card") for n in keys),
          str({n["granularity"] for n in keys}))
    # key_count 与实际 card→key 连线数一致
    per = {}
    for n in keys:
        if n["card_id"]:
            per[n["card_id"]] = per.get(n["card_id"], 0) + 1
    check("身份卡 key_count 等于绑在它上面的 Key 数",
          all(cards[c]["key_count"] == per.get(c, 0) for c in cards),
          str({cards[c]["name"]: (cards[c]["key_count"], per.get(c, 0)) for c in cards}))

    raw = json.dumps(g, ensure_ascii=False)
    plains = [p for p in _plaintext_keys() if p and p in raw]
    check("关系图不含任何 Key 明文", not plains, "泄露 %d 条" % len(plains))
    check("Key 节点名不是明文密钥",
          all(not str(n["name"]).startswith(("sk-", "gw_")) for n in keys))

    # 注入次数跟日志对账
    by_key = {}
    for r in _inj_lines():
        if r.get("key_id"):
            by_key[r["key_id"]] = by_key.get(r["key_id"], 0) + 1
    check("Key 的 injected_count 跟 injections.jsonl 一致",
          all(n["injected_count"] == by_key.get(n["key_id"], 0) for n in keys),
          "日志里有 %d 把 Key 的记录" % len(by_key))

    # 连线端点都在节点里
    ids = {n["id"] for n in g["nodes"]}
    dangling = [l for l in g["links"] if l["source"] not in ids or l["target"] not in ids]
    check("连线两端都是存在的节点", not dangling, "悬空 %d 条" % len(dangling))
    check("连线方向只有 team→card / card→key / team→key",
          all(l["source"].startswith(("team:", "card:")) for l in g["links"]))

    # 按团队过滤
    tid = next((n["team_id"] for n in g["nodes"] if n["type"] == "team"), None)
    if tid:
        s, one = call("GET", "/api/memory/relation-graph?" + urllib.parse.urlencode({"team_id": tid}))
        tn = [n for n in one.get("nodes", []) if n["type"] == "team"]
        others = [n for n in one.get("nodes", []) if n.get("team_id") and n["team_id"] != tid]
        check("按 team_id 过滤只剩这个团队", s == 200 and len(tn) == 1 and not others,
              "团队 %d 个 / 串味 %d 个" % (len(tn), len(others)))
        check("过滤后仍没有 layer:* 节点",
              not [n for n in one.get("nodes", []) if str(n["id"]).startswith("layer:")])
    s, one = call("GET", "/api/memory/relation-graph?team_id=team-does-not-exist")
    check("不存在的 team_id 返回空树而不是报错",
          s == 200 and not [n for n in one.get("nodes", []) if n["type"] == "team"], "HTTP %s" % s)
    return g


# ---------------------------------------------------------------------------
# 任务 2：记忆资产
# ---------------------------------------------------------------------------

def assets():
    s, _ = call("GET", "/api/memory/assets", key=None)
    check("资产接口需管理员鉴权", s == 401, "HTTP %s" % s)

    s, a = call("GET", "/api/memory/assets")
    shape = s == 200 and isinstance(a.get("teams"), list) and isinstance(a.get("public"), dict) \
        and isinstance(a.get("total"), int)
    check("资产返回 teams/public/total", shape, "HTTP %s" % s)
    if not shape:
        return
    ok = all(isinstance(t.get("cards"), list) and "public_count" in t and "name" in t
             for t in a["teams"])
    check("每个团队有 cards 列表与 public_count", ok)
    ok = all(all(k in c for k in ("id", "name", "role", "memory_count"))
             for t in a["teams"] for c in t["cards"])
    check("每张身份卡有 id/name/role/memory_count", ok)

    s2, st = call("GET", "/api/memory/vector/status")
    entries = ((st.get("store") or {}).get("entries")) if isinstance(st, dict) else None
    check("total 与 /api/memory/vector/status 的条目总数一致", a["total"] == entries,
          "assets %s / status %s" % (a["total"], entries))

    tree = sum(c["memory_count"] for t in a["teams"] for c in t["cards"]) \
        + sum(t["public_count"] for t in a["teams"])
    total_parts = tree + a["public"]["memory_count"] + a["unassigned"]["memory_count"]
    check("树 + 公共 + unassigned 之和等于 total（不多不少）", total_parts == a["total"],
          "%s vs %s（树 %s / 公共 %s / 未归属 %s）"
          % (total_parts, a["total"], tree, a["public"]["memory_count"],
             a["unassigned"]["memory_count"]))
    check("团队数与关系图/库一致",
          len(a["teams"]) == _db("SELECT count(*) FROM teams WHERE status='active'")[0][0],
          "%d 个团队" % len(a["teams"]))
    check("team.memory_count 等于它名下身份卡加团队公共",
          all(t["memory_count"] == t["public_count"] + sum(c["memory_count"] for c in t["cards"])
              for t in a["teams"]))

    if a["teams"]:
        tid = a["teams"][0]["id"]
        s, one = call("GET", "/api/memory/assets?" + urllib.parse.urlencode({"team_id": tid}))
        check("资产按 team_id 过滤", s == 200 and len(one.get("teams", [])) == 1
              and one["teams"][0]["id"] == tid and one["total"] == a["total"],
              "total 仍是全库 %s" % one.get("total"))
    raw = json.dumps(a, ensure_ascii=False)
    check("资产接口不含 Key 明文", not [p for p in _plaintext_keys() if p and p in raw])


# ---------------------------------------------------------------------------
# 任务 3：卡片详情来源链
# ---------------------------------------------------------------------------

def _agent_key():
    """一把绑了身份卡、有明文的 agent Key（默认团队），用来造一张 agent 存的卡片。"""
    try:
        rows = _db("SELECT m.plaintext FROM api_key_meta m JOIN api_keys k ON k.id = m.key_id "
                   "WHERE m.identity_card_id IS NOT NULL AND m.plaintext IS NOT NULL "
                   "AND k.enabled=1 AND k.revoked_at IS NULL AND k.team_id='team-default-001'")
    except sqlite3.Error:
        return None
    return rows[0][0] if rows else None


def _purge_card(cid):
    """测试自己造的卡片：走屏蔽/回收站删掉，再把回收站里这一条测试记录清掉（同 verify_agent.py）。"""
    s, d = call("DELETE", "/api/memory/cards/" + cid)
    tid = d.get("trash_id") if isinstance(d, dict) else None
    tf = os.path.join(VEC, "card_trash.json")
    if tid and os.path.exists(tf):
        with open(tf, encoding="utf-8") as f:
            t = json.load(f)
        with open(tf, "w", encoding="utf-8") as f:
            json.dump([x for x in t if x.get("trash_id") != tid], f, ensure_ascii=False, indent=1)
    return s


def card_detail():
    s, _ = call("GET", "/api/memory/cards/whatever", key=None)
    check("卡片详情需管理员鉴权", s == 401, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/cards/does-not-exist-xxxx")
    check("不存在的卡片 404", s == 404, "HTTP %s" % s)

    idx = _index()
    need = ("source_kind", "source_kind_human", "distilled_by", "team_name", "card_name",
            "first_seen", "inject_count", "used_by")
    # (抽样标签, 期望的 source_kind, 怎么认)。五种来源的 source_kind 只有
    # layer / conv / user / agent / merge，l1~l4 都归 layer。
    picks = []
    for label, kind, pred in (("l1", "layer", lambda d: d.get("layer") == "l1"),
                              ("conv", "conv", lambda d: d.get("layer") == "conv")):
        hit = next((it["data"]["id"] for it in idx if pred(it["data"])), None)
        if hit:
            picks.append((label, kind, hit))
    check("向量库里有 l1 提炼与对话提炼两种来源的卡片可抽样", len(picks) == 2,
          "抽到 %s" % [p[0] for p in picks])

    inj = _inj_lines()
    by_card, card_keys = {}, {}
    for r in inj:
        nm = r.get("key_name") or (("Key " + str(r.get("key_id"))[:8]) if r.get("key_id") else None)
        for c in r.get("cards") or []:
            cid = c.get("id") if isinstance(c, dict) else None
            if not cid:
                continue
            by_card[cid] = by_card.get(cid, 0) + 1
            if nm and nm not in card_keys.setdefault(cid, []):
                card_keys[cid].append(nm)

    for want, kind, cid in picks:
        s, d = call("GET", "/api/memory/cards/" + cid)
        miss = [k for k in need if k not in d] if isinstance(d, dict) else need
        check("卡片详情含全部来源链字段（%s）" % want, s == 200 and not miss, "缺 %s" % miss)
        if s != 200:
            continue
        check("来源判定正确（%s）" % want, d["source_kind"] == kind,
              "期望 %s，得到 %s · %s" % (kind, d["source_kind"], d["source_kind_human"]))
        check("source_kind_human 是人话（%s）" % want,
              isinstance(d["source_kind_human"], str) and len(d["source_kind_human"]) >= 4,
              d["source_kind_human"])
        check("distilled_by 原样给出（%s）" % want, d["distilled_by"] is not None,
              str(d["distilled_by"]))
        check("inject_count 跟 injections.jsonl 一致（%s）" % want,
              d["inject_count"] == by_card.get(cid, 0),
              "接口 %s / 现场 %s" % (d["inject_count"], by_card.get(cid, 0)))
        check("used_by 跟 injections.jsonl 一致（%s）" % want,
              sorted(d["used_by"]) == sorted(card_keys.get(cid, [])),
              "接口 %s / 现场 %s" % (d["used_by"], card_keys.get(cid, [])))
        check("used_by 里没有明文密钥（%s）" % want,
              not [p for p in _plaintext_keys() if p and p in json.dumps(d, ensure_ascii=False)])
        # first_seen 第一次查会写进 card_meta.json，之后永不覆盖
        first = d["first_seen"]
        check("first_seen 已写入 card_meta.json（%s）" % want,
              bool(first) and (_meta().get(cid) or {}).get("first_seen") == first, str(first))
        s, again = call("GET", "/api/memory/cards/" + cid)
        check("再查一次 first_seen 不被覆盖（%s）" % want, again.get("first_seen") == first,
              "%s → %s" % (first, again.get("first_seen")))
        check("first_seen 没有被写进 index.json（%s）" % want,
              all("first_seen" not in it["data"] for it in _index()))

    # agent 存的卡片：用一把 agent Key 调 save_memory 造一张，查完删掉
    ak = _agent_key()
    if not ak:
        check("有可用的 agent Key 来造 agent 来源的卡片", False, "库里没有带明文且绑卡的 Key")
        return
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "save_memory", "arguments": {
                "title": "回归测试：关系图接口来源链",
                "content": "verify_relation.py 造的测试卡片，查完会删除（走回收站）。",
                "kind": "procedure"}}}
    s, d = call("POST", "/memory-mcp", body, key=ak,
                headers={"Accept": "application/json, text/event-stream"})
    res = (d or {}).get("result") or {} if isinstance(d, dict) else {}
    cid = (res.get("structuredContent") or {}).get("id")
    check("agent 通过 save_memory 存下一张卡片", bool(cid) and not res.get("isError"),
          str(res.get("structuredContent") or d)[:140])
    if not cid:
        return
    try:
        s, d = call("GET", "/api/memory/cards/" + cid)
        check("agent 存的卡片来源判定为 agent", s == 200 and d.get("source_kind") == "agent",
              "%s · %s" % (d.get("source_kind"), d.get("source_kind_human")))
        check("agent 卡片的 source_kind_human 说清是谁存的",
              "agent" in (d.get("source_kind_human") or ""), d.get("source_kind_human"))
        check("agent 卡片给出归属身份卡名与团队名",
              d.get("card_name") and d.get("team_name"),
              "card=%s team=%s" % (d.get("card_name"), d.get("team_name")))
        check("agent 卡片 first_seen 有值", bool(d.get("first_seen")), str(d.get("first_seen")))
        check("刚存的卡片还没被注入过", d.get("inject_count") == 0 and d.get("used_by") == [],
              "%s / %s" % (d.get("inject_count"), d.get("used_by")))
    finally:
        _purge_card(cid)


# ---------------------------------------------------------------------------
# 任务 4：完整对话记录
# ---------------------------------------------------------------------------

def _conv_ids(limit=120):
    """够测的会话：先放有 l0 回复的（测 reply_source=l0），再按时间倒序补齐。"""
    with_reply = [r[0] for r in _db(
        "SELECT conversation_id FROM turn_ledger WHERE conversation_id IS NOT NULL "
        "AND l0_reply_path IS NOT NULL GROUP BY conversation_id "
        "ORDER BY max(created_at) DESC LIMIT 20")]
    rest = [r[0] for r in _db(
        "SELECT conversation_id FROM turn_ledger WHERE conversation_id IS NOT NULL "
        "AND l0_request_path IS NOT NULL GROUP BY conversation_id "
        "ORDER BY max(created_at) DESC LIMIT ?", limit)]
    return list(dict.fromkeys(with_reply + rest))


def conversation():
    s, _ = call("GET", "/api/memory/conversation?id=conv:x", key=None)
    check("对话记录需管理员鉴权", s == 401, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/conversation?id=team:abc")
    check("id 不是 conv:* 时 400", s == 400, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/conversation?id=conv:no-such-conversation")
    check("不存在的会话 404", s == 404, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/conversation")
    check("缺 id 时 400", s == 400, "HTTP %s" % s)

    ids = _conv_ids()
    check("库里有可测试的会话", bool(ids), "%d 条" % len(ids))
    if not ids:
        return

    # 遍历最近的会话，分别找到：带工具调用的、认出自动继续的、回复可用的
    seen = {"tools": None, "auto": None, "reply": None, "openai": None, "anthropic": None}
    for cid in ids:
        s, d = call("GET", "/api/memory/conversation?" + urllib.parse.urlencode(
            {"id": "conv:" + cid, "limit": 5}))
        if s != 200:
            check("会话 %s 能取到" % cid[:16], False, "HTTP %s" % s)
            break
        for rd in d.get("rounds", []):
            st = rd.get("stats") or {}
            if st.get("tool_calls") and not seen["tools"]:
                seen["tools"] = (cid, rd)
            if rd.get("is_auto_continuation") and not seen["auto"]:
                seen["auto"] = (cid, rd)
            if rd.get("reply") and not seen["reply"]:
                seen["reply"] = (cid, rd)
            if st.get("protocol") == "openai" and not seen["openai"]:
                seen["openai"] = (cid, rd)
            if st.get("protocol") == "anthropic" and not seen["anthropic"]:
                seen["anthropic"] = (cid, rd)
        if all(seen.values()):
            break

    missing = [k for k, v in seen.items() if not v]
    check("扫到的样本覆盖工具调用 / 自动继续 / 回复 / 两种协议", not missing,
          "没扫到: %s（共扫 %d 条会话）" % (missing, len(ids)))

    base = (seen["tools"] or seen["openai"] or (ids[0], None))[0]
    s, d = call("GET", "/api/memory/conversation?id=conv:" + base)
    shape = s == 200 and isinstance(d.get("rounds"), list) and "turn_count" in d
    check("对话记录返回 rounds + turn_count", shape, "HTTP %s" % s)
    if shape and d["rounds"]:
        rd = d["rounds"][0]
        need = ("seq", "created_at", "status", "turns", "user_text_full", "reply", "reply_source")
        check("每一轮含 seq/created_at/status/turns/user_text_full/reply/reply_source",
              not [k for k in need if k not in rd],
              "缺 %s" % [k for k in need if k not in rd])
        ok = all(all(k in t for k in ("role", "text_summary", "tool_calls", "tool_results"))
                 for t in rd["turns"])
        check("每条消息含 role/text_summary/tool_calls/tool_results", ok)
        check("reply_source 是三态之一", rd["reply_source"] in ("l0", "proxy_capture", "unavailable"),
              rd["reply_source"])
        check("回复取不到时给出人话原因",
              rd["reply_source"] != "unavailable" or bool(rd.get("reply_reason")),
              (rd.get("reply_reason") or "")[:48])
        check("单条消息摘要不超过上限（2000 字 + 截断号）",
              all(len(t["text_summary"]) <= 2001 for t in rd["turns"]))
        check("不把原始请求整个塞进响应",
              len(json.dumps(d, ensure_ascii=False)) < max(200000, 2 * (rd.get("request_bytes") or 0)),
              "响应 %d 字 / 原始请求 %s 字" % (len(json.dumps(d, ensure_ascii=False)),
                                             rd.get("request_bytes")))

    if seen["tools"]:
        cid, rd = seen["tools"]
        names = [c["name"] for t in rd["turns"] for c in t["tool_calls"]]
        rnames = [x["name"] for t in rd["turns"] for x in t["tool_results"]]
        check("工具调用解析出工具名", bool(names) and all(n and n != "?" for n in names),
              "%d 个: %s" % (len(names), names[:4]))
        check("工具结果也对上了工具名（靠 tool_call_id / tool_use_id 回查）",
              not rnames or sum(1 for n in rnames if n != "?") >= len(rnames) * 0.8,
              "%d 个，未知 %d 个" % (len(rnames), sum(1 for n in rnames if n == "?")))
        check("有 tool 角色或 tool_result 的消息",
              any(t["role"] == "tool" or t["tool_results"] for t in rd["turns"]))
    else:
        check("找到一轮带工具调用的会话", False, "最近 %d 条会话里没有" % len(ids))

    for proto in ("openai", "anthropic"):
        if seen[proto]:
            cid, rd = seen[proto]
            n = sum(len(t["tool_calls"]) + len(t["tool_results"]) for t in rd["turns"])
            check("认识 %s 风格的协议" % proto, rd["stats"]["protocol"] == proto,
                  "%s：%d 条消息 / %d 个工具项" % (cid[:16], rd["stats"]["messages"], n))
        else:
            check("最近的会话里有 %s 风格的样本" % proto, True,
                  "（没有，跳过；解析分支已由另一种协议的样本覆盖）")

    if seen["auto"]:
        cid, rd = seen["auto"]
        check("识别出自动继续类消息", rd["is_auto_continuation"] and rd["continuation_pattern"],
              "%s · 模式 %s" % (cid[:16], rd["continuation_pattern"]))
        check("自动继续带的前情摘要放进 continuation_context",
              bool(rd.get("continuation_context")),
              "%d 字" % len(rd.get("continuation_context") or ""))
        check("user_text_full 比旧的会话详情完整（能看到自动继续原文）",
              len(rd["user_text_full"]) > 0, "%d 字" % len(rd["user_text_full"]))
        # 和旧接口对比：旧的只给最后一条用户消息的 1500 字裁剪版，前情摘要完全看不到
        s, old = call("GET", "/api/memory/node?id=conv:" + cid)
        oldreq = (old.get("turns") or [{}])[0].get("request", "") if isinstance(old, dict) else ""
        gain = len(rd["user_text_full"]) + len(rd.get("continuation_context") or "")
        check("新接口拿到的内容比 /api/memory/node 多", gain > len(oldreq),
              "新 %d 字（含前情摘要） / 旧 %d 字" % (gain, len(oldreq)))
    else:
        check("找到一轮自动继续的会话", True, "（最近会话里没有自动继续消息，跳过）")

    if seen["reply"]:
        cid, rd = seen["reply"]
        check("能取到回复（l0 或代理补记）", rd["reply_source"] in ("l0", "proxy_capture"),
              "%s · 来源 %s · %d 字" % (cid[:16], rd["reply_source"], len(rd["reply"])))
    else:
        check("有一轮能取到回复", True, "（最近会话全都是直连 8096 没记到回复，跳过）")

    # 分页与参数
    s, d = call("GET", "/api/memory/conversation?id=conv:%s&limit=1&offset=0" % base)
    check("limit=1 只返回一轮", s == 200 and d.get("shown") == 1, "shown=%s" % d.get("shown"))
    s, d2 = call("GET", "/api/memory/conversation?id=conv:%s&limit=1&offset=999" % base)
    check("offset 越界返回空 rounds 而不是报错", s == 200 and d2.get("rounds") == [],
          "HTTP %s" % s)
    check("turn_count 是整条会话的轮数，不受分页影响",
          d.get("turn_count") == d2.get("turn_count"))
    s, _ = call("GET", "/api/memory/conversation?id=conv:%s&limit=abc" % base)
    check("limit 非整数 400", s == 400, "HTTP %s" % s)
    s, d3 = call("GET", "/api/memory/conversation?id=conv:%s&limit=999" % base)
    check("limit 被夹在上限内", s == 200 and d3.get("limit") <= 50, "limit=%s" % d3.get("limit"))
    s, d4 = call("GET", "/api/memory/conversation?id=conv:%s&msg_limit=2" % base)
    check("msg_limit 限制每轮列出的消息数", s == 200 and all(
        len(r["turns"]) <= 2 for r in d4.get("rounds", [])))
    raw = json.dumps(d, ensure_ascii=False)
    check("对话记录不含 Key 明文", not [p for p in _plaintext_keys() if p and p in raw])


# ---------------------------------------------------------------------------
# 老接口没被动过
# ---------------------------------------------------------------------------

def graph_untouched():
    s, g = call("GET", "/api/memory/graph")
    ok = s == 200 and isinstance(g.get("nodes"), list) and isinstance(g.get("links"), list)
    check("/api/memory/graph 仍然可用", ok, "HTTP %s" % s)
    if not ok:
        return
    check("/api/memory/graph 的 layer:* 行星还在（它的行为没被改动）",
          any(str(n["id"]).startswith("layer:") for n in g["nodes"]),
          "layer 节点 %d 个" % len([n for n in g["nodes"] if str(n["id"]).startswith("layer:")]))
    check("/api/memory/graph 节点仍然是 label/type/degree 形状",
          all("label" in n and "type" in n and "degree" in n for n in g["nodes"]))
    check("/api/memory/graph 仍带 limit / team_id / built_at",
          all(k in g for k in ("limit", "team_id", "built_at")))
    s, lib = call("GET", "/api/memory/library?limit=5")
    check("依赖 graph 的 /api/memory/library 仍正常", s == 200 and "items" in lib, "HTTP %s" % s)


def main():
    print("== 任务 1：关系图 ==")
    relation_graph()
    print("\n== 任务 2：记忆资产 ==")
    assets()
    print("\n== 任务 3：卡片详情来源链 ==")
    card_detail()
    print("\n== 任务 4：完整对话记录 ==")
    conversation()
    print("\n== 老接口回归 ==")
    graph_untouched()
    print("\n结论: %s" % ("全部通过" if not failures
                        else "失败 %d 项: %s" % (len(failures), ", ".join(failures))))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
