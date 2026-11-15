# -*- coding: utf-8 -*-
"""团队队长：用户在看板里指定谁是团队队长；队长凭自己的 Key 能给本团队成员建专用 Key、把客户端接到记忆网关。

- 一个团队最多一位队长，必须是这个团队里启用的身份卡。队长只是「这张身份卡多了几项团队管理权限」，
  不改变身份：队长的 SOUL、记忆归属都还是他自己那张卡的。
- 队长能做什么（只限本团队、只限启用的成员卡）：
    team_roster          看本团队的成员、各自有没有一键接入 Key、本机客户端的接入状态
    team_create_key      给某个成员建（或复用）一把一键接入专用 Key——不返回 Key 明文
    team_connect_client  把本机客户端（Codex / OpenClaw / WorkBuddy / CodeBuddy）的 Base URL 和 Key 换成某个成员的；
                         默认只预览，apply=true 才真写（写之前每个文件都先备份）
  Key 明文从不返回给队长（Key 经过模型的上下文就等于泄漏）：队长要的是「接好」，不是「拿到 Key」。
  需要手动改文件接入的，在看板「密钥」页（管理员）复制 Key。
- 其他团队的卡、已归档的卡、非队长调用，一律拒绝。每次动作记一行到 team_actions.jsonl（不含 Key）。

存储：.runtime/vector/team_leads.json  {"<团队id>": {"card_id": "...", "at": "...", "by": "admin"}}
"""
import hashlib
import json
import os
import sqlite3
import threading
import time

import card_admin
import client_connect as ccx
import memory_constellation as mc
import memory_vector as mv

LEAD_FILE = os.path.join(mv.VEC_DIR, "team_leads.json")
ACTION_LOG = os.path.join(mv.VEC_DIR, "team_actions.jsonl")
_lock = threading.RLock()


class LeadError(Exception):
    pass


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _load():
    d = mv._jload(LEAD_FILE, {})
    return d if isinstance(d, dict) else {}


def _card_row(con, card_id, active_only=True):
    r = con.execute("SELECT c.id, c.team_id, c.name, c.role, c.status, t.name AS team_name, t.status AS team_status "
                    "FROM identity_cards c JOIN teams t ON t.id=c.team_id WHERE c.id=?", (card_id,)).fetchone()
    if r and active_only and (r["status"] != "active" or r["team_status"] != "active"):
        return None
    return r


# ---------------------------------------------------------------------------
# 谁是队长
# ---------------------------------------------------------------------------

def lead_of(team_id):
    """这个团队现在的队长（卡必须还在、启用、仍属于这个团队）；没有返回 None。"""
    rec = _load().get(team_id)
    if not rec:
        return None
    con = mc._gw()
    try:
        r = _card_row(con, rec.get("card_id"))
    finally:
        con.close()
    if not r or r["team_id"] != team_id:
        return None
    return {"card_id": r["id"], "name": r["name"], "role": r["role"], "at": rec.get("at")}


def all_leads():
    out = {}
    for tid in list(_load()):
        lead = lead_of(tid)
        if lead:
            out[tid] = lead
    return out


def set_lead(team_id, card_id, by="admin"):
    """指定队长；card_id 为空 = 取消。换队长直接替换（一个团队只有一位）。"""
    team_id = str(team_id or "").strip()
    con = mc._gw()
    try:
        t = con.execute("SELECT id, name, status FROM teams WHERE id=?", (team_id,)).fetchone()
        if not t or t["status"] != "active":
            raise mc.ApiError(404, "团队不存在或已归档")
        if card_id:
            r = _card_row(con, str(card_id))
            if not r:
                raise mc.ApiError(404, "身份卡不存在或已归档")
            if r["team_id"] != team_id:
                raise mc.ApiError(400, "队长必须是这个团队里的身份卡")
    finally:
        con.close()
    with _lock:
        d = _load()
        prev = (d.get(team_id) or {}).get("card_id")
        if card_id:
            d[team_id] = {"card_id": str(card_id), "at": _now(), "by": by}
        else:
            d.pop(team_id, None)
        mv._jsave(LEAD_FILE, d)
    _log({"team_id": team_id, "action": "set_lead" if card_id else "clear_lead", "card_id": card_id or None,
          "previous": prev, "by": by, "ok": True})
    return {"team_id": team_id, "team": t["name"], "lead": lead_of(team_id), "previous_card_id": prev}


def is_lead(me):
    """me：agent_tools.caller() 的结果（Key → 身份卡）"""
    if not me or not me.get("card_id") or not me.get("team_id"):
        return False
    lead = lead_of(me["team_id"])
    return bool(lead and lead["card_id"] == me["card_id"])


# ---------------------------------------------------------------------------
# 专用 Key：每张卡一把「一键接入」Key，有就复用，没有就建（明文只存在代理附表，不返回）
# ---------------------------------------------------------------------------

def _meta_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS api_key_meta (
        key_id TEXT PRIMARY KEY, display_name TEXT, plaintext TEXT, identity_card_id TEXT, created_at TEXT)""")
    if "identity_card_id" not in {r[1] for r in con.execute("PRAGMA table_info(api_key_meta)")}:
        con.execute("ALTER TABLE api_key_meta ADD COLUMN identity_card_id TEXT")


def connect_key(card, create, key_id=None):
    """(明文, key_id) 或 None。card 要有 id / team_id / name。"""
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    con.row_factory = sqlite3.Row
    _meta_table(con)
    try:
        native_card = "identity_card_id" in {r[1] for r in con.execute("PRAGMA table_info(api_keys)")}
        binding = (" AND (k.identity_card_id IS NULL OR k.identity_card_id='' OR k.identity_card_id=m.identity_card_id)"
                   if native_card else "")
        exact = " AND k.id=?" if key_id else ""
        row = con.execute(
            "SELECT k.id, k.key_hash, m.plaintext FROM api_keys k JOIN api_key_meta m ON m.key_id = k.id "
            "WHERE m.identity_card_id=? AND k.team_id=? AND k.enabled=1 AND k.revoked_at IS NULL "
            "AND (k.expires_at IS NULL OR k.expires_at='' OR julianday(k.expires_at)>julianday('now')) "
            "AND m.plaintext IS NOT NULL AND m.plaintext<>'' AND m.display_name LIKE '%一键接入%'" + binding + exact +
            " ORDER BY k.created_at DESC LIMIT 1",
            (card["id"], card["team_id"]) + ((key_id,) if key_id else ())).fetchone()
        if row and hashlib.sha256(row["plaintext"].encode("utf-8")).hexdigest() == row["key_hash"]:
            return row["plaintext"], row["id"]
        if not create:
            return None
        payload = card_admin._gw("POST", "/api/api-keys", {"team_id": card["team_id"]})
        plain, kid = payload.get("key"), payload.get("id")
        if not plain or not kid:
            return None
        con.execute("INSERT INTO api_key_meta(key_id, display_name, plaintext, created_at, identity_card_id) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(key_id) DO UPDATE SET display_name=excluded.display_name, plaintext=excluded.plaintext, "
                    "identity_card_id=excluded.identity_card_id",
                    (kid, "%s · 一键接入" % card["name"], plain, payload.get("created_at"), card["id"]))
        con.commit()
        return plain, kid
    finally:
        con.close()


def _key_state(card):
    """这张卡有没有可复用的一键接入 Key（不返回明文）"""
    try:
        got = connect_key(card, create=False)
    except sqlite3.Error:
        got = None
    return {"has_key": bool(got), "key_id": got[1] if got else None}


# ---------------------------------------------------------------------------
# 接入：管理员（看板）和队长共用一个入口
# ---------------------------------------------------------------------------

def connect_for_card(card_id, client, scope="gateway", apply=False, actor="admin", team_id=None):
    """把本机客户端的 Base URL 和 Key 换成这张身份卡的。apply=False 只预览（不建 Key、不写文件）。
    team_id 不为空时，卡必须属于这个团队（队长路径）。"""
    if client not in ccx.SWAP_CLIENTS:
        raise mc.ApiError(400, "「%s」不支持只换地址和 Key；支持：%s" % (client, "、".join(ccx.SWAP_CLIENTS)))
    if scope not in ccx.SWAP_SCOPES:
        raise mc.ApiError(400, "scope 只能是 gateway（只换已经走网关的条目）或 all（所有模型都改成走网关）")
    con = mc._gw()
    try:
        card = _card_row(con, str(card_id or ""))
    finally:
        con.close()
    if not card:
        raise mc.ApiError(404, "身份卡不存在，或它（所在团队）已归档")
    if team_id and card["team_id"] != team_id:
        raise mc.ApiError(403, "只能给本团队的成员接入")
    got = connect_key(card, create=bool(apply))
    if apply and not got:
        raise mc.ApiError(502, "给身份卡建 Key 失败，网关没响应")
    ctx = {"card_id": card["id"], "card": card["name"], "key": got[0] if got else "<将生成的专用 Key>", "key_id": got[1] if got else None}
    try:
        out = ccx.swap(client, ctx, scope) if apply else ccx.swap_plan(client, ctx, scope)
    except ValueError as e:
        _log({"team_id": card["team_id"], "action": "connect", "client": client, "card_id": card["id"], "by": actor, "apply": bool(apply), "ok": False, "error": str(e)[:200]})
        raise mc.ApiError(400, str(e))
    _log({"team_id": card["team_id"], "action": "connect", "client": client, "card_id": card["id"], "scope": scope,
          "by": actor, "apply": bool(apply), "ok": True, "key_id": ctx["key_id"]})
    out["applied"] = bool(apply)
    return out


# ---------------------------------------------------------------------------
# 队长的三个工具（MCP / REST 都走这里）
# ---------------------------------------------------------------------------

LEAD_TOOLS = [
    {"name": "team_roster",
     "description": "【队长专用】看你这个团队的成员：每张身份卡的名称、角色、有没有一键接入 Key，以及本机各客户端现在接的是哪张卡。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "team_create_key",
     "description": "【队长专用】给本团队某个成员建（或复用）一把一键接入专用 Key。只返回 key_id，不返回 Key 明文；"
                    "要把它配到客户端，用 team_connect_client。",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string", "description": "成员的身份卡 id（team_roster 里有）；不写就是你自己"}}}},
    {"name": "team_connect_client",
     "description": "【队长专用】把本机客户端的 Base URL 和 Key 换成本团队某个成员的（只改这两项，其余配置不动）。"
                    "支持 codex、openclaw、workbuddy、codebuddy。默认只预览，确认后 apply=true 才真写（写前每个文件先备份）。"
                    "scope=gateway 只换已经走网关的条目；scope=all 把配置里所有模型都改成走网关。",
     "inputSchema": {"type": "object", "properties": {
         "client": {"type": "string", "enum": list(ccx.SWAP_CLIENTS)},
         "card_id": {"type": "string", "description": "接到哪个成员的身份卡；不写就是你自己"},
         "scope": {"type": "string", "enum": list(ccx.SWAP_SCOPES), "description": "默认 gateway"},
         "apply": {"type": "boolean", "description": "默认 false = 只预览；true = 写入"}},
         "required": ["client"]}},
]
LEAD_NAMES = {t["name"] for t in LEAD_TOOLS}


def _need_lead(me):
    if not is_lead(me):
        raise LeadError("只有团队队长能用这个工具。你这张身份卡不是所在团队的队长——需要的话让主人在看板里把你设为队长。")


def t_team_roster(me, a):
    _need_lead(me)
    con = mc._gw()
    try:
        rows = con.execute("SELECT id, name, role, status FROM identity_cards WHERE team_id=? AND status='active' ORDER BY created_at",
                           (me["team_id"],)).fetchall()
        team = con.execute("SELECT name FROM teams WHERE id=?", (me["team_id"],)).fetchone()
    finally:
        con.close()
    members = []
    for r in rows:
        ks = _key_state({"id": r["id"], "team_id": me["team_id"], "name": r["name"]})
        members.append({"card_id": r["id"], "name": r["name"], "role": r["role"], "is_lead": r["id"] == me["card_id"], **ks})
    clients = [{"client": c["id"], "name": c["name"], "installed": c["installed"], "swap": c["swap"],
                "linked_card": (c["link"] or {}).get("card"), "linked_card_id": (c["link"] or {}).get("card_id"),
                "mode": (c["link"] or {}).get("mode")}
               for c in ccx.list_clients()["clients"] if c["supported"] and c["swap"]]
    return {"team": team["name"] if team else None, "team_id": me["team_id"], "you": me["card_id"], "members": members, "clients": clients}


def t_team_create_key(me, a):
    _need_lead(me)
    card_id = str(a.get("card_id") or me["card_id"])
    con = mc._gw()
    try:
        card = _card_row(con, card_id)
    finally:
        con.close()
    if not card or card["team_id"] != me["team_id"]:
        raise LeadError("只能给本团队、启用的成员卡建 Key")
    before = connect_key(card, create=False)
    got = connect_key(card, create=True)
    if not got:
        raise LeadError("建 Key 失败，网关没响应")
    _log({"team_id": me["team_id"], "action": "create_key", "card_id": card["id"], "by": me["card_id"], "key_id": got[1], "ok": True})
    return {"card_id": card["id"], "card": card["name"], "key_id": got[1], "created": before is None,
            "note": "Key 明文不返回。把它配到客户端用 team_connect_client；手动改文件的话，主人在看板「密钥」页能复制。"}


def t_team_connect_client(me, a):
    _need_lead(me)
    try:
        return connect_for_card(a.get("card_id") or me["card_id"], str(a.get("client") or ""), str(a.get("scope") or "gateway"),
                                apply=bool(a.get("apply")), actor=me["card_id"], team_id=me["team_id"])
    except mc.ApiError as e:
        raise LeadError(e.message)


LEAD_IMPL = {"team_roster": t_team_roster, "team_create_key": t_team_create_key, "team_connect_client": t_team_connect_client}


# ---------------------------------------------------------------------------
# 记录（不含 Key）
# ---------------------------------------------------------------------------

def _log(entry):
    entry = dict(entry, at=_now())
    try:
        with _lock:
            os.makedirs(mv.VEC_DIR, exist_ok=True)
            with open(ACTION_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def recent(limit=100):
    try:
        with open(ACTION_LOG, encoding="utf-8") as f:
            lines = f.readlines()[-max(1, min(500, int(limit))):]
    except OSError:
        return {"items": []}
    items = []
    for ln in reversed(lines):
        try:
            items.append(json.loads(ln))
        except ValueError:
            pass
    return {"items": items}
