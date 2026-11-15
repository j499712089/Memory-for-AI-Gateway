# -*- coding: utf-8 -*-
"""身份卡的删除与合并（网关没有删除接口，这里用「归档」实现，全程可恢复，不硬删任何东西）。

删除：网关里把身份卡改成 archived；它的记忆二选一——放进卡片回收站（可恢复），或转成公共知识。
      绑定它的 Key 解绑；它的知识包、岗位说明先收起来；记下一条「删除记录」，一键恢复全部。
      连记忆一起删时，它以前的对话也不再提炼、不进原话索引（card_alias.json 记 deleted）。
合并：把几张身份卡并成一张（已有的卡，或新建一张，可以放进已有团队或新建团队）：
      - 程序合并：记忆直接改归属到目标卡，完全重复的只留一张；
      - 记忆管理员合并：意思相近的记忆分组，交给 LLM 合成一张（原卡片进回收站），其余直接改归属；LLM 失败的组退回程序合并。
      绑定的 Key 改绑到目标卡；被合并的卡归档；以后这些卡的旧对话再提炼也算目标卡的（card_alias.json 记 to）。
记录：.runtime/vector/identity_trash.json
"""
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import memory_constellation as mc
import memory_vector as mv
import permissions

GATEWAY = "http://127.0.0.1:8096"
RECORD_FILE = os.path.join(mv.VEC_DIR, "identity_trash.json")
MERGE_COS = .82                 # 记忆管理员合并：余弦相似度到这个程度的记忆算「说的是一回事」
MAX_LLM_GROUPS = 15
gateway_key = lambda: ""        # 代理启动时换成读引导 Key 的函数
_lock = threading.RLock()


# ---------------------------------------------------------------------------
# 网关接口（用管理员引导 Key）
# ---------------------------------------------------------------------------

def _gw(method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(GATEWAY + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + gateway_key())
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(msg)
            msg = (j.get("error") or {}).get("message") or j.get("message") or msg
        except ValueError:
            pass
        raise mc.ApiError(e.code if 400 <= e.code < 500 else 502, "网关：%s" % mc._clip(str(msg), 200))
    except OSError as e:
        raise mc.ApiError(502, "网关不可达：%s" % e)


def get_card(card_id):
    return _gw("GET", "/api/identity-cards/" + urllib.request.quote(card_id, safe=""))


def _set_status(card_id, status):
    """网关的更新接口不改 status（它的 UPDATE 语句里没有这一列），只能直接写库；同时把版本号加一，
    免得别处拿着旧版本号覆盖。"""
    if status not in ("draft", "active", "archived"):
        raise mc.ApiError(400, "status 只能是 draft / active / archived")
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    try:
        n = con.execute("UPDATE identity_cards SET status=?, version=version+1, "
                        "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (status, card_id)).rowcount
        con.commit()
    finally:
        con.close()
    if not n:
        raise mc.ApiError(404, "身份卡不存在")


def update(card_id, body):
    """PUT /api/identity-cards/<id> 的代理：网关会把没传的 visibility 写成空串（违反约束，更新失败），
    这里补上原值；status 网关不认，单独写。返回更新后的身份卡。"""
    cur = get_card(card_id)
    status = body.pop("status", None)
    fields = {"name", "role", "responsibilities", "boundaries", "style", "allowed_tools", "visibility"}
    if any(k in body for k in fields):
        b = {k: cur.get(k) or "" for k in ("name", "role", "responsibilities", "boundaries", "style", "visibility")}
        tools = cur.get("allowed_tools") or []
        b["allowed_tools"] = [t.strip() for t in tools.split(",") if t.strip()] if isinstance(tools, str) else tools
        b.update({k: v for k, v in body.items() if k in fields})
        b["visibility"] = b.get("visibility") or "team"
        b["version"] = body.get("version", cur["version"])
        _gw("PUT", "/api/identity-cards/" + urllib.request.quote(card_id, safe=""), b)
    if status and status != cur.get("status"):
        _set_status(card_id, status)
    return get_card(card_id)


def _team_name(team_id):
    con = mc._gw()
    try:
        r = con.execute("SELECT name FROM teams WHERE id=?", (team_id,)).fetchone()
        return r["name"] if r else None
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 盘点：一张身份卡名下有什么
# ---------------------------------------------------------------------------

def _owned(card_ids):
    """归这些身份卡的记忆卡片（按当前归属算）。"""
    ids = set(card_ids)
    meta = mv._jload(mv.CARD_META_FILE, {})
    with mv._lock:
        index = list(mv._store["index"])
    out = []
    for i, it in enumerate(index):
        d = it["data"]
        o = mv.owner_of(d, meta)
        if o in ids:
            out.append({"id": d["id"], "kind": it["type"], "title": d["title"], "content": d["content"],
                        "keywords": d.get("keywords") or [], "owner": o, "modified": d.get("modified"),
                        "layer": d.get("layer")})
    return out


def _keys_of(card_ids):
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT k.id, m.display_name name, COALESCE(m.identity_card_id, k.identity_card_id) cid FROM api_keys k "
            "LEFT JOIN api_key_meta m ON m.key_id = k.id WHERE k.revoked_at IS NULL").fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows if r["cid"] in set(card_ids)]


def _bind_keys(key_ids, card_id):
    if not key_ids:
        return
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    try:
        for k in key_ids:
            con.execute("INSERT INTO api_key_meta(key_id, identity_card_id) VALUES(?,?) "
                        "ON CONFLICT(key_id) DO UPDATE SET identity_card_id=excluded.identity_card_id", (k, card_id))
        con.commit()
    finally:
        con.close()
    try:
        import agent_knowledge as ak
        ak._key_cache.clear()                      # Key → 身份卡的缓存立刻失效
    except Exception:
        pass


def _conv_threads(card_ids):
    ids = set(card_ids)
    try:
        _, owners = mv._captured_replies()
        return len({k for k, v in owners.items() if v in ids})
    except Exception:
        return 0


def impact(card_id):
    c = get_card(card_id)
    mem = _owned([card_id])
    import agent_knowledge as ak
    import layers
    return {"card": c, "team_name": _team_name(c.get("team_id")),
            "memories": [{k: m[k] for k in ("id", "kind", "title", "layer")} for m in mem],
            "keys": [{"id": k["id"], "name": k["name"]} for k in _keys_of([card_id])],
            "conversations": _conv_threads([card_id]),
            "has_pack": ("card:" + card_id) in ak._load_packs(),
            "has_profile": bool(layers._load().get("card:" + card_id))}


# ---------------------------------------------------------------------------
# 权限档位与跨范围授权（看板「身份卡」页配置；判定逻辑在 permissions.py）
#
# 只影响 agent 主动调用 MCP / REST 工具时的可见范围与写权限；
# 自动附知识（下游 agent 被动收到的那部分）不读这些配置，行为不变。
# ---------------------------------------------------------------------------

def _names():
    """(团队 id → 名字, 身份卡 id → (名字, 团队 id))，给授权校验和看板显示用（只读网关库）。"""
    con = mc._gw()
    try:
        teams = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM teams")}
        cards = {r["id"]: (r["name"], r["team_id"])
                 for r in con.execute("SELECT id, name, team_id FROM identity_cards")}
    finally:
        con.close()
    return teams, cards


def _grants_out(grants, teams, cards):
    """授权列表补上名字，看板不用只拿着 id 猜。"""
    out = []
    for g in grants:
        item = dict(g)
        if g["scope"] == "team":
            item["target_name"] = teams.get(g["target"])
        else:
            nm = cards.get(g["target"])
            item["target_name"] = nm[0] if nm else None
            item["target_team_id"] = nm[1] if nm else None
            item["target_team_name"] = teams.get(nm[1]) if nm else None
        item["exists"] = item.get("target_name") is not None
        out.append(item)
    return out


def permissions_view(card_id):
    """GET /api/identity-admin/permissions/<身份卡id>。没配置过也返回默认档（configured=false）。"""
    c = get_card(card_id)                      # 身份卡不存在时网关直接 404
    teams, cards = _names()
    cfg = permissions.get(card_id)
    return {"card_id": card_id, "card_name": c.get("name"), "team_id": c.get("team_id"),
            "team_name": _team_name(c.get("team_id")), "level": cfg["level"],
            "configured": cfg["configured"], "default_level": permissions.DEFAULT_LEVEL,
            "levels": list(permissions.LEVELS), "grants": _grants_out(cfg["grants"], teams, cards)}


def permissions_set(card_id, body):
    """PUT /api/identity-admin/permissions/<身份卡id>，body {level?, grants?}。
    grants 传完整数组即覆盖；每条的 target 必须是真实存在的团队 / 身份卡，否则 400。"""
    get_card(card_id)
    if body.get("reset"):
        permissions.reset(card_id)
        return permissions_view(card_id)
    level, grants = body.get("level"), body.get("grants")
    if level is None and grants is None:
        raise mc.ApiError(400, "没有可更新的字段（level / grants）")
    if grants is not None:
        clean = permissions._clean_grants(grants)
        teams, cards = _names()
        for g in clean:
            if g["scope"] == "team" and g["target"] not in teams:
                raise mc.ApiError(400, "团队不存在：%s" % g["target"])
            if g["scope"] == "card":
                if g["target"] not in cards:
                    raise mc.ApiError(400, "身份卡不存在：%s" % g["target"])
                if g["target"] == card_id:
                    raise mc.ApiError(400, "不用给自己授权：自己名下的记忆本来就能管")
        grants = clean
    permissions.set(card_id, level=level, grants=grants)
    return permissions_view(card_id)


# ---------------------------------------------------------------------------
# 记录
# ---------------------------------------------------------------------------

def _records():
    return mv._jload(RECORD_FILE, [])


def _save_records(r):
    mv._jsave(RECORD_FILE, r[-300:])


def records():
    out = []
    for r in reversed(_records()):
        out.append({k: r.get(k) for k in ("rid", "kind", "at", "card_id", "card_name", "team_id", "team_name",
                                          "memories_mode", "n_memories", "n_keys", "restored_at", "target_id",
                                          "target_name", "sources", "method", "stats")})
    return {"records": out}


def _stash_pack_profile(card_id):
    """把身份卡的知识包、岗位说明收起来（恢复时放回）。"""
    import agent_knowledge as ak
    import layers
    scope = "card:" + card_id
    with ak._lock:
        packs = ak._load_packs()
        pack = packs.pop(scope, None)
        if pack is not None:
            mv._jsave(ak.PACKS_FILE, packs)
    with layers._lock:
        prof = layers._load()
        pf = prof.pop(scope, None)
        if pf is not None:
            layers._save(prof)
    return pack, pf


def _unstash_pack_profile(card_id, pack, pf):
    import agent_knowledge as ak
    import layers
    scope = "card:" + card_id
    if pack is not None:
        with ak._lock:
            packs = ak._load_packs()
            packs.setdefault(scope, pack)
            mv._jsave(ak.PACKS_FILE, packs)
    if pf is not None:
        with layers._lock:
            prof = layers._load()
            prof.setdefault(scope, pf)
            layers._save(prof)


def _after():
    """归属变了：后台重建原话索引、更新岗位说明。"""
    def run():
        try:
            if not mv.raw_build_coalesced():   # 005：已有一轮在跑，它跑完会补一轮，这里不再整库重扫
                return
        except Exception:
            pass
        try:
            import layers
            layers.refresh()
        except Exception:
            pass
    threading.Thread(target=run, name="card-admin-after", daemon=True).start()


# ---------------------------------------------------------------------------
# 删除 / 恢复
# ---------------------------------------------------------------------------

def delete(card_id, memories="trash"):
    if memories not in ("trash", "public"):
        raise mc.ApiError(400, "memories 只能是 trash（放进回收站）或 public（转成公共知识）")
    with _lock:
        if mv._build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后再删")
        c = get_card(card_id)
        if c.get("status") == "archived":
            raise mc.ApiError(409, "这张身份卡已经删除了")
        mem = _owned([card_id])
        trash_ids, made_public = [], []
        for m in mem:
            if memories == "trash":
                trash_ids.append(mv.delete_card(m["id"])["trash_id"])
            else:
                mv.update_card(m["id"], {"owner": ""})
                made_public.append(m["id"])
        keys = _keys_of([card_id])
        _bind_keys([k["id"] for k in keys], None)
        pack, pf = _stash_pack_profile(card_id)
        mv.set_card_alias(card_id, None, deleted=(memories == "trash"))
        _set_status(card_id, "archived")
        rec = {"rid": "d_" + mv._sha(card_id + mv._now() + str(time.time()))[:10], "kind": "delete", "at": mv._now(),
               "card_id": card_id, "card_name": c.get("name"), "team_id": c.get("team_id"),
               "team_name": _team_name(c.get("team_id")), "memories_mode": memories, "n_memories": len(mem),
               "trash_ids": trash_ids, "made_public": made_public, "keys": [k["id"] for k in keys],
               "n_keys": len(keys), "pack": pack, "profile": pf}
        recs = _records()
        recs.append(rec)
        _save_records(recs)
    _after()
    return {"ok": True, "rid": rec["rid"], "memories": len(mem), "keys": len(keys), "mode": memories}


def restore(rid):
    with _lock:
        recs = _records()
        rec = next((r for r in recs if r.get("rid") == rid and r["kind"] == "delete"), None)
        if not rec:
            raise mc.ApiError(404, "没有这条删除记录")
        if rec.get("restored_at"):
            raise mc.ApiError(409, "已经恢复过了")
        card_id = rec["card_id"]
        _set_status(card_id, "active")
        mv.set_card_alias(card_id, False)
        missing = 0
        for tid in rec.get("trash_ids") or []:
            try:
                mv.restore_card(tid)
            except mc.ApiError:
                missing += 1                       # 回收站里被手动恢复 / 清掉了
        for mid in rec.get("made_public") or []:
            try:
                mv.update_card(mid, {"owner": card_id})
            except mc.ApiError:
                missing += 1
        _bind_keys(rec.get("keys") or [], card_id)
        _unstash_pack_profile(card_id, rec.get("pack"), rec.get("profile"))
        rec["restored_at"] = mv._now()
        _save_records(recs)
    _after()
    return {"ok": True, "card_id": card_id, "missing": missing}


# ---------------------------------------------------------------------------
# 合并
# ---------------------------------------------------------------------------

def _norm(t):
    return re.sub(r"[\s，。,.；;：:！!？?、\"'“”‘’（）()\[\]【】]+", "", (t or "").lower())


def _groups(mem):
    """按向量把意思相近的记忆分组（连通分量，余弦 ≥ MERGE_COS），只看同类型。"""
    import numpy as np
    if len(mem) < 2:
        return [[m] for m in mem]
    vecs = mv.encode([mv._card_text(m) for m in mem])
    sim = vecs @ vecs.T
    parent = list(range(len(mem)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(len(mem)):
        for j in range(i + 1, len(mem)):
            if sim[i, j] >= MERGE_COS and mem[i]["kind"] == mem[j]["kind"]:
                parent[find(i)] = find(j)
    g = {}
    for i in range(len(mem)):
        g.setdefault(find(i), []).append(mem[i])
    return list(g.values())


_MERGE_SYSTEM = (
    "你是团队记忆库的记忆管理员。下面几张记忆卡片说的是同一件事（来自不同身份卡，现在要合并成一张）。"
    "把它们合成一张：保留所有不重复的事实、条件、数字、路径、命令和原因；有矛盾时保留较新的说法，并注明旧说法。"
    "只输出 JSON：{\"title\": \"不超过 30 字\", \"content\": \"不超过 600 字\", \"kind\": \"类型\", \"keywords\": [\"最多 6 个\"]}。"
    "kind 只能是 fact / decision / lesson / procedure / constraint / preference。")


def _llm_merge(group, channel):
    body = "\n\n".join("[%d]（%s，更新于 %s）%s：%s" % (i + 1, mv.KINDS.get(m["kind"], m["kind"]), (m.get("modified") or "")[:10],
                                                   m["title"], m["content"]) for i, m in enumerate(group))
    text = mv.chat(channel, [{"role": "system", "content": _MERGE_SYSTEM}, {"role": "user", "content": body}],
                   max_tokens=900, timeout=90)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("模型没有返回 JSON")
    j = json.loads(m.group(0))
    kind = j.get("kind") if j.get("kind") in mv.KINDS else group[0]["kind"]
    out = {"title": mc._clip(str(j.get("title") or group[0]["title"]).strip(), mv.MAX_CARD_TITLE),
           "content": mc._clip(str(j.get("content") or "").strip(), mv.MAX_CARD_CONTENT), "kind": kind,
           "keywords": [str(x) for x in (j.get("keywords") or [])][:6]}
    if not out["content"]:
        raise ValueError("模型返回的内容为空")
    return out


def plan(sources, target_id=None, method="program"):
    """合并预演：会动多少记忆、几组会交给记忆管理员合、几张完全重复。不改任何东西。"""
    ids = list(dict.fromkeys(sources + ([target_id] if target_id else [])))
    mem = _owned(ids)
    seen, dups = {}, 0
    for m in mem:
        k = _norm(m["title"] + m["content"])
        if k in seen:
            dups += 1
        seen[k] = 1
    out = {"memories": len(mem), "duplicates": dups, "keys": len(_keys_of(sources)),
           "conversations": _conv_threads(sources)}
    if method == "librarian" and mem and mv._model_state["state"] == "ready":
        gs = [g for g in _groups(mem) if len(g) > 1]
        out["groups"] = [[{"id": m["id"], "title": m["title"]} for m in g] for g in gs[:MAX_LLM_GROUPS]]
        out["llm_groups"] = min(len(gs), MAX_LLM_GROUPS)
        out["channel"] = (mv._pick_channel(mv.get_config()) or {}).get("model")
    return out


def merge(body):
    sources = [str(x) for x in (body.get("sources") or []) if str(x).strip()]
    method = body.get("method") or "program"
    if method not in ("program", "librarian"):
        raise mc.ApiError(400, "method 只能是 program（程序合并）或 librarian（记忆管理员合并）")
    target = body.get("target") or {}
    target_id = target.get("card_id")
    sources = [s for s in dict.fromkeys(sources) if s != target_id]
    if not sources or (not target_id and len(sources) < 2):
        raise mc.ApiError(400, "至少选两张身份卡（或一张 + 一张已有的目标卡）")
    with _lock:
        if mv._build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后再合并")
        src_cards = [get_card(s) for s in sources]
        for c in src_cards:
            if c.get("status") == "archived":
                raise mc.ApiError(409, "「%s」已经删除 / 合并过了" % c.get("name"))
        channel = None
        if method == "librarian":
            if not mv._wait_model(20):
                raise mc.ApiError(503, "向量模型还没就绪，稍后再试")
            channel = mv._pick_channel(mv.get_config())
            if not channel:
                raise mc.ApiError(409, "没有可用的提炼模型：到「记忆管理员」页检查，或改用程序合并")
        # 1. 目标卡（必要时先建团队）
        created_team = None
        if target_id:
            tc = get_card(target_id)
            if tc.get("status") == "archived":
                raise mc.ApiError(409, "目标身份卡已经删除了")
        else:
            nc = target.get("new") or {}
            if not (nc.get("name") or "").strip() or not (nc.get("role") or "").strip():
                raise mc.ApiError(400, "新身份卡的名称和角色必填")
            team_id = target.get("team_id")
            if target.get("new_team"):
                nt = target["new_team"]
                name = (nt.get("name") or "").strip()
                slug = (nt.get("slug") or "").strip() or "team-" + mv._sha(name + mv._now())[:8]
                if not name:
                    raise mc.ApiError(400, "新团队要有名字")
                created_team = _gw("POST", "/api/teams", {"name": name, "slug": slug,
                                                           "description": (nt.get("description") or "").strip()})
                team_id = created_team.get("id")
            if not team_id:
                raise mc.ApiError(400, "选一个归属团队，或新建一个团队")
            tools = nc.get("allowed_tools") or []
            if isinstance(tools, str):
                tools = [t.strip() for t in tools.split(",") if t.strip()]
            tc = _gw("POST", "/api/teams/%s/identity-cards" % urllib.request.quote(team_id, safe=""), {
                "name": nc["name"].strip(), "role": nc["role"].strip(),
                "responsibilities": (nc.get("responsibilities") or "").strip(),
                "boundaries": (nc.get("boundaries") or "").strip(), "style": (nc.get("style") or "").strip(),
                "allowed_tools": tools, "visibility": "team"})
            target_id = tc["id"]
        # 2. 记忆
        mem = _owned(sources + [target_id])
        stats = {"memories": len(mem), "moved": 0, "duplicates": 0, "llm_merged_groups": 0, "llm_merged_cards": 0,
                 "llm_failed_groups": 0}
        trash_ids, errors = [], []
        groups = _groups(mem) if method == "librarian" else [[m] for m in mem]
        llm_left = MAX_LLM_GROUPS
        seen = {}
        for g in groups:
            if len(g) > 1 and llm_left > 0:
                llm_left -= 1
                try:
                    merged = _llm_merge(g, channel)
                    team = (tc.get("team_id") or None)
                    mv.create_card(merged, extra={"team_id": team, "card_id": target_id,
                                                  "source_id": "merge:" + target_id,
                                                  "source_title": "记忆管理员合并（%d 张合成 1 张）" % len(g)})
                    for m in g:
                        trash_ids.append(mv.delete_card(m["id"])["trash_id"])
                    stats["llm_merged_groups"] += 1
                    stats["llm_merged_cards"] += len(g)
                    continue
                except Exception as e:                      # 这一组退回程序合并
                    stats["llm_failed_groups"] += 1
                    errors.append(mc._clip(str(e), 120))
            for m in g:
                k = _norm(m["title"] + m["content"])
                if k in seen:                               # 一字不差的重复：只留一张
                    trash_ids.append(mv.delete_card(m["id"])["trash_id"])
                    stats["duplicates"] += 1
                    continue
                seen[k] = m["id"]
                if m["owner"] != target_id:
                    mv.update_card(m["id"], {"owner": target_id})
                    stats["moved"] += 1
        # 3. Key、知识包、归属去向、归档
        keys = _keys_of(sources)
        _bind_keys([k["id"] for k in keys], target_id)
        import agent_knowledge as ak
        stashed = {}
        for s in sources:
            pack, pf = _stash_pack_profile(s)
            stashed[s] = {"pack": pack, "profile": pf}
            if pack is not None and ("card:" + target_id) not in ak._load_packs():
                ak.set_pack("card:" + target_id, pack)     # 目标卡没有自己的知识包：沿用第一张有设置的
            mv.set_card_alias(s, target_id)
            _set_status(s, "archived")
        rec = {"rid": "m_" + mv._sha(target_id + mv._now() + str(time.time()))[:10], "kind": "merge", "at": mv._now(),
               "target_id": target_id, "target_name": tc.get("name"), "team_id": tc.get("team_id"),
               "team_name": _team_name(tc.get("team_id")), "created_team": (created_team or {}).get("id"),
               "sources": [{"id": c["id"], "name": c.get("name"), "team_id": c.get("team_id")} for c in src_cards],
               "method": method, "stats": stats, "trash_ids": trash_ids, "keys": [k["id"] for k in keys],
               "stashed": stashed, "errors": errors}
        recs = _records()
        recs.append(rec)
        _save_records(recs)
    _after()
    return {"ok": True, "rid": rec["rid"], "target_id": target_id, "target_name": tc.get("name"),
            "team_id": tc.get("team_id"), "stats": stats, "keys": len(keys), "errors": errors}


# ---------------------------------------------------------------------------
# 团队：编辑 / 删除 / 恢复 / 合并（网关只有新建团队的接口，其余直接写网关库，同样只归档不硬删）
#
# 删除团队：团队下每张身份卡按删除身份卡处理（记忆进回收站或转公共）；团队公共记忆同样二选一；
#           团队知识包、团队说明收起来；团队归档。默认团队放着管理员引导 Key，不允许删除 / 合并掉。
# 合并团队：来源团队的身份卡、Key、成员、渠道和渠道别名（目标团队没有同名的）挪到目标团队；
#           来源团队的记忆以后都算目标团队的（team_alias.json）；来源团队归档。
# ---------------------------------------------------------------------------

DEFAULT_TEAM = "team-default-001"
_NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"


def _team(team_id):
    con = mc._gw()
    try:
        r = con.execute("SELECT id, name, slug, description, status FROM teams WHERE id=?", (team_id,)).fetchone()
    finally:
        con.close()
    if not r:
        raise mc.ApiError(404, "团队不存在")
    return dict(r)


def _team_cards(team_id):
    con = mc._gw()
    try:
        return [dict(r) for r in con.execute(
            "SELECT id, name, role, status FROM identity_cards WHERE team_id=? AND status!='archived'", (team_id,))]
    finally:
        con.close()


def _team_public(team_id):
    """团队公共记忆：归属这个团队、但不属于任何身份卡。"""
    meta = mv._jload(mv.CARD_META_FILE, {})
    with mv._lock:
        index = list(mv._store["index"])
    return [{"id": it["data"]["id"], "title": it["data"]["title"], "kind": it["type"]} for it in index
            if mv.resolve_team(it["data"].get("team_id")) == team_id and not mv.owner_of(it["data"], meta)]


def _team_rows(con, team_id):
    con.row_factory = sqlite3.Row
    q = lambda sql: [dict(r) for r in con.execute(sql, (team_id,))]
    return {"keys": q("SELECT id FROM api_keys WHERE team_id=? AND revoked_at IS NULL"),
            "members": q("SELECT user_id, member_type, role FROM team_members WHERE team_id=?"),
            "channels": q("SELECT id, name FROM upstream_channels WHERE team_id=?"),
            "aliases": q("SELECT id, alias_name, protocol FROM channel_aliases WHERE team_id=?")}


def _clear_key_cache():
    try:
        import agent_knowledge as ak
        ak._key_cache.clear()
    except Exception:
        pass


def update_team(team_id, body):
    t = _team(team_id)
    sets, args = [], []
    for k in ("name", "description"):
        if k in body:
            v = str(body[k] or "").strip()
            if k == "name" and not v:
                raise mc.ApiError(400, "团队名不能为空")
            sets.append(k + "=?")
            args.append(v[:2000])
    if not sets:
        raise mc.ApiError(400, "没有可更新的字段（name / description）")
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    try:
        con.execute("UPDATE teams SET %s, updated_at=%s WHERE id=?" % (", ".join(sets), _NOW_SQL),
                    args + [team_id])
        con.commit()
    finally:
        con.close()
    return dict(_team(team_id), previous_name=t["name"])


def team_impact(team_id):
    t = _team(team_id)
    cards = _team_cards(team_id)
    con = mc._gw()
    try:
        rows = _team_rows(con, team_id)
    finally:
        con.close()
    import agent_knowledge as ak
    import layers
    return {"team": t, "protected": team_id == DEFAULT_TEAM,
            "cards": [dict(c, memories=len(_owned([c["id"]]))) for c in cards],
            "card_memories": len(_owned([c["id"] for c in cards])),
            "team_memories": len(_team_public(team_id)),
            "keys": len(rows["keys"]), "members": len(rows["members"]),
            "channels": [c["name"] for c in rows["channels"]], "aliases": len(rows["aliases"]),
            "has_pack": ("team:" + team_id) in ak._load_packs(),
            "has_profile": bool(layers._load().get("team:" + team_id))}


def _stash_scope(scope):
    import agent_knowledge as ak
    import layers
    with ak._lock:
        packs = ak._load_packs()
        pack = packs.pop(scope, None)
        if pack is not None:
            mv._jsave(ak.PACKS_FILE, packs)
    with layers._lock:
        prof = layers._load()
        pf = prof.pop(scope, None)
        if pf is not None:
            layers._save(prof)
    return pack, pf


def _unstash_scope(scope, pack, pf):
    import agent_knowledge as ak
    import layers
    if pack is not None:
        with ak._lock:
            packs = ak._load_packs()
            packs.setdefault(scope, pack)
            mv._jsave(ak.PACKS_FILE, packs)
    if pf is not None:
        with layers._lock:
            prof = layers._load()
            prof.setdefault(scope, pf)
            layers._save(prof)


def _set_team_status(team_id, status):
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    try:
        con.execute("UPDATE teams SET status=?, updated_at=%s WHERE id=?" % _NOW_SQL, (status, team_id))
        con.commit()
    finally:
        con.close()


def team_delete(team_id, memories="trash"):
    if memories not in ("trash", "public"):
        raise mc.ApiError(400, "memories 只能是 trash（放进回收站）或 public（转成公共知识）")
    if team_id == DEFAULT_TEAM:
        raise mc.ApiError(409, "默认团队放着管理员引导 Key，不能删除")
    with _lock:
        if mv._build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后再删")
        t = _team(team_id)
        if t["status"] == "archived":
            raise mc.ApiError(409, "这个团队已经删除了")
        card_rids = [delete(c["id"], memories)["rid"] for c in _team_cards(team_id)]
        pub = _team_public(team_id)
        trash_ids = []
        if memories == "trash":
            trash_ids = [mv.delete_card(m["id"])["trash_id"] for m in pub]
        else:
            mv.set_team_alias(team_id, "")          # 团队公共记忆 → 全局公共
        pack, pf = _stash_scope("team:" + team_id)
        _set_team_status(team_id, "archived")
        rec = {"rid": "td_" + mv._sha(team_id + mv._now() + str(time.time()))[:10], "kind": "team_delete",
               "at": mv._now(), "team_id": team_id, "team_name": t["name"], "memories_mode": memories,
               "n_memories": len(pub), "card_rids": card_rids, "trash_ids": trash_ids, "pack": pack,
               "profile": pf, "stats": {"cards": len(card_rids), "team_memories": len(pub)}}
        recs = _records()
        recs.append(rec)
        _save_records(recs)
    _clear_key_cache()
    _after()
    return {"ok": True, "rid": rec["rid"], "cards": len(card_rids), "team_memories": len(pub), "mode": memories}


def team_merge_plan(source_id, target_id):
    if not source_id or not target_id:
        raise mc.ApiError(400, "source 和 target 必填")
    if source_id == target_id:
        raise mc.ApiError(400, "来源和目标是同一个团队")
    if source_id == DEFAULT_TEAM:
        raise mc.ApiError(409, "默认团队放着管理员引导 Key，不能合并到别的团队")
    s, t = _team(source_id), _team(target_id)
    for x in (s, t):
        if x["status"] == "archived":
            raise mc.ApiError(409, "「%s」已经删除 / 合并过了" % x["name"])
    con = mc._gw()
    try:
        rs, rt = _team_rows(con, source_id), _team_rows(con, target_id)
    finally:
        con.close()
    t_ch = {c["name"] for c in rt["channels"]}
    t_al = {(a["alias_name"], a["protocol"]) for a in rt["aliases"]}
    return {"source": s, "target": t, "cards": _team_cards(source_id),
            "team_memories": len(_team_public(source_id)), "keys": len(rs["keys"]),
            "members": len(rs["members"]),
            "channels_move": [c["name"] for c in rs["channels"] if c["name"] not in t_ch],
            "channels_conflict": [c["name"] for c in rs["channels"] if c["name"] in t_ch],
            "aliases_move": [a["alias_name"] for a in rs["aliases"] if (a["alias_name"], a["protocol"]) not in t_al],
            "aliases_conflict": [a["alias_name"] for a in rs["aliases"]
                                 if (a["alias_name"], a["protocol"]) in t_al]}


def team_merge(body):
    source_id, target_id = body.get("source"), body.get("target")
    with _lock:
        if mv._build["running"]:
            raise mc.ApiError(409, "记忆管理员正在提炼，请稍后再合并")
        p = team_merge_plan(source_id, target_id)
        con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
        try:
            rs, rt = _team_rows(con, source_id), _team_rows(con, target_id)
            t_ch = {c["name"] for c in rt["channels"]}
            t_al = {(a["alias_name"], a["protocol"]) for a in rt["aliases"]}
            moved = {"cards": [c["id"] for c in p["cards"]], "keys": [k["id"] for k in rs["keys"]],
                     "channels": [c["id"] for c in rs["channels"] if c["name"] not in t_ch],
                     "aliases": [a["id"] for a in rs["aliases"] if (a["alias_name"], a["protocol"]) not in t_al],
                     "members": []}
            for cid in moved["cards"]:
                con.execute("UPDATE identity_cards SET team_id=?, version=version+1, updated_at=%s WHERE id=?"
                            % _NOW_SQL, (target_id, cid))
            for kid in moved["keys"]:
                con.execute("UPDATE api_keys SET team_id=? WHERE id=?", (target_id, kid))
            for chid in moved["channels"]:
                con.execute("UPDATE upstream_channels SET team_id=? WHERE id=?", (target_id, chid))
            for aid in moved["aliases"]:
                con.execute("UPDATE channel_aliases SET team_id=? WHERE id=?", (target_id, aid))
            for m in rs["members"]:
                n = con.execute("INSERT OR IGNORE INTO team_members(team_id, user_id, member_type, role) "
                                "VALUES(?,?,?,?)", (target_id, m["user_id"], m["member_type"], m["role"])).rowcount
                if n:
                    moved["members"].append(m["user_id"])
            con.execute("UPDATE teams SET status='archived', updated_at=%s WHERE id=?" % _NOW_SQL, (source_id,))
            con.commit()
        finally:
            con.close()
        mv.set_team_alias(source_id, target_id)
        import agent_knowledge as ak
        pack, pf = _stash_scope("team:" + source_id)
        adopted = False
        if pack is not None and ("team:" + target_id) not in ak._load_packs():
            ak.set_pack("team:" + target_id, pack)     # 目标团队没有自己的知识包：沿用来源团队的
            adopted = True
        stats = {"cards": len(moved["cards"]), "keys": len(moved["keys"]), "channels": len(moved["channels"]),
                 "aliases": len(moved["aliases"]), "members": len(moved["members"]),
                 "team_memories": p["team_memories"]}
        rec = {"rid": "tm_" + mv._sha(source_id + target_id + mv._now() + str(time.time()))[:10],
               "kind": "team_merge", "at": mv._now(), "team_id": source_id, "team_name": p["source"]["name"],
               "target_id": target_id, "target_name": p["target"]["name"], "moved": moved, "pack": pack,
               "profile": pf, "adopted_pack": adopted, "stats": stats}
        recs = _records()
        recs.append(rec)
        _save_records(recs)
    _clear_key_cache()
    _after()
    return {"ok": True, "rid": rec["rid"], "stats": stats,
            "conflicts": {"channels": p["channels_conflict"], "aliases": p["aliases_conflict"]}}


def team_restore(rid):
    with _lock:
        recs = _records()
        rec = next((r for r in recs if r.get("rid") == rid and r["kind"] in ("team_delete", "team_merge")), None)
        if not rec:
            raise mc.ApiError(404, "没有这条团队记录")
        if rec.get("restored_at"):
            raise mc.ApiError(409, "已经恢复过了")
        team_id = rec["team_id"]
        _set_team_status(team_id, "active")
        mv.set_team_alias(team_id, False)
        missing = 0
        if rec["kind"] == "team_delete":
            for tid in rec.get("trash_ids") or []:
                try:
                    mv.restore_card(tid)
                except mc.ApiError:
                    missing += 1
        else:
            m = rec["moved"]
            con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
            try:
                for cid in m["cards"]:
                    con.execute("UPDATE identity_cards SET team_id=?, version=version+1 WHERE id=?", (team_id, cid))
                for kid in m["keys"]:
                    con.execute("UPDATE api_keys SET team_id=? WHERE id=?", (team_id, kid))
                for chid in m["channels"]:
                    con.execute("UPDATE upstream_channels SET team_id=? WHERE id=?", (team_id, chid))
                for aid in m["aliases"]:
                    con.execute("UPDATE channel_aliases SET team_id=? WHERE id=?", (team_id, aid))
                for uid in m["members"]:
                    con.execute("DELETE FROM team_members WHERE team_id=? AND user_id=?", (rec["target_id"], uid))
                con.commit()
            finally:
                con.close()
            if rec.get("adopted_pack"):
                import agent_knowledge as ak
                ak.set_pack("team:" + rec["target_id"], {"reset": True})
        _unstash_scope("team:" + team_id, rec.get("pack"), rec.get("profile"))
        rec["restored_at"] = mv._now()
        _save_records(recs)
    if rec["kind"] == "team_delete":                # 身份卡按各自的删除记录逐张恢复
        for crid in rec.get("card_rids") or []:
            try:
                restore(crid)
            except mc.ApiError:
                missing += 1
    _clear_key_cache()
    _after()
    return {"ok": True, "team_id": team_id, "missing": missing}
