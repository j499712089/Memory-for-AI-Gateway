# -*- coding: utf-8 -*-
"""L3 岗位说明 / L2 项目简报：每次给 agent 附知识时先固定带上的两段「底稿」。

- L3 岗位说明（每张身份卡一份）：你是谁、负责什么、边界、这个岗位攒下的规矩 / 经验 / 常用流程 / 偏好。
  原料 = 身份卡本身 + 归属这张卡的记忆卡片。
- L2 项目简报（每个团队一份）：项目是什么、现状、关键约定、常见坑。原料 = 这个团队能用的公共卡片。
- 原料变了才重新生成（按内容哈希）：有 LLM 通道用 LLM 写，没有就按规则拼；LLM 失败保留旧稿。
- 你可以在看板里改写，「以我为准」后自动生成不会覆盖；随时可以恢复自动稿。
存放：.runtime/vector/profiles.json
"""
import json
import os
import threading
import time

import memory_constellation as mc
import memory_vector as mv

PROFILE_FILE = os.path.join(mv.VEC_DIR, "profiles.json")
MAX_L3, MAX_L2 = 700, 700
KIND_ORDER = ["constraint", "preference", "procedure", "lesson", "decision", "fact"]
_lock = threading.RLock()
_state = {"last_refresh": None, "last_error": None, "running": False}

_L3_SYSTEM = (
    "你在为一个 AI agent 写「岗位说明」，它每次开始工作前都会先读这段话。根据身份卡信息和这个岗位过去沉淀下来的记忆，"
    "用第二人称「你」写 150~350 字，条目式，不要标题和客套：\n"
    "1. 你是谁、负责什么；2. 必须遵守的规矩和边界；3. 最重要的经验、踩过的坑、常用流程要点；4. 用户的偏好。\n"
    "只写有依据的内容，不要编造；记忆里没有的部分就不写。")
_L2_SYSTEM = (
    "你在为团队的 AI agent 写「项目简报」，它们每次开始工作前都会先读这段话。根据团队知识库里的记忆，"
    "写 150~350 字，条目式，不要标题和客套：\n"
    "1. 这是什么项目 / 系统，由哪些部分组成；2. 现在的状态；3. 关键约定和必须遵守的规则；4. 常见的坑。\n"
    "只写有依据的内容，不要编造。")


def _load():
    try:
        with open(PROFILE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(d):
    os.makedirs(mv.VEC_DIR, exist_ok=True)
    tmp = PROFILE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PROFILE_FILE)


def _gw_rows():
    con = mc._gw()
    try:
        teams = [dict(r) for r in con.execute("SELECT id, name FROM teams WHERE status='active'")]
        cards = [dict(r) for r in con.execute(
            "SELECT c.id, c.team_id, c.name, c.role, c.responsibilities, c.boundaries, c.style FROM identity_cards c "
            "JOIN teams t ON t.id = c.team_id WHERE c.status='active' AND t.status='active'")]
    finally:
        con.close()
    return teams, cards


def _items():
    with mv._lock:
        index = list(mv._store["index"])
    meta = mv._jload(mv.CARD_META_FILE, {})
    out = []
    for it in index:
        d = it["data"]
        m = meta.get(d["id"], {})
        out.append({"id": d["id"], "kind": it["type"], "title": d["title"], "content": d["content"],
                    "team_id": mv.resolve_team(d.get("team_id")), "owner": mv.owner_of(d, meta), "modified": d.get("modified") or "",
                    "weight": (m.get("importance") or 0) + (3 if m.get("pinned") else 0)})
    return out


def _rank(items):
    return sorted(items, key=lambda x: (-x["weight"], KIND_ORDER.index(x["kind"]) if x["kind"] in KIND_ORDER else 9,
                                        x["modified"]), reverse=False)


def inputs_for(scope, teams, cards, items):
    """返回 (标题行, 原料卡片)。"""
    if scope.startswith("card:"):
        c = next((x for x in cards if x["id"] == scope[5:]), None)
        if not c:
            return None, []
        head = "身份卡：%s（%s）\n职责：%s\n边界：%s\n风格：%s" % (c["name"], c["role"] or "", c["responsibilities"] or "",
                                                       c["boundaries"] or "", c["style"] or "")
        return head, _rank([x for x in items if x["owner"] == c["id"]])[:40]
    t = next((x for x in teams if x["id"] == scope[5:]), None)
    if not t:
        return None, []
    pub = [x for x in items if not x["owner"] and (not x["team_id"] or x["team_id"] == t["id"])]
    return "团队：%s" % t["name"], _rank(pub)[:60]


def _hash(head, items):
    return mv._sha(head + "\n" + "\n".join("%s|%s|%s" % (x["id"], x["title"], x["content"]) for x in items))[:20]


def _rule(scope, head, items, cards):
    """没有 LLM 时按规则拼：身份 + 按类型列出最重要的几条。"""
    lines = []
    if scope.startswith("card:"):
        c = next(x for x in cards if x["id"] == scope[5:])
        lines.append("你是「%s」%s。" % (c["name"], "（%s）" % c["role"] if c["role"] else ""))
        if c["responsibilities"]:
            lines.append("职责：%s" % c["responsibilities"])
        if c["boundaries"]:
            lines.append("边界：%s" % c["boundaries"])
    names = {"constraint": "必须遵守", "preference": "偏好", "procedure": "常用流程", "lesson": "经验", "decision": "已定决策",
             "fact": "事实"}
    for k in KIND_ORDER:
        xs = [x for x in items if x["kind"] == k][:4]
        if xs:
            lines.append("%s：%s" % (names[k], "；".join("%s——%s" % (x["title"], mc._clip(x["content"], 60)) for x in xs)))
    return mc._clip("\n".join(lines), MAX_L3)


def _llm(scope, head, items, channel):
    body = head + "\n\n记忆：\n" + "\n".join("- [%s] %s：%s" % (mv.KINDS.get(x["kind"], x["kind"]), x["title"], x["content"])
                                            for x in items)
    text = mv.chat(channel, [{"role": "system", "content": _L3_SYSTEM if scope.startswith("card:") else _L2_SYSTEM},
                             {"role": "user", "content": body[:7000]}], max_tokens=900, timeout=90)
    return mc._clip(text.strip(), MAX_L3 if scope.startswith("card:") else MAX_L2)


def refresh(force=None, use_llm=True):
    """原料变了的才重新生成；force=某个范围 时只强制重做那一份。返回 {"profiles_updated": n}。"""
    with _lock:
        if _state["running"]:
            return {"profiles_updated": 0, "profiles_note": "正在生成中"}
        _state["running"] = True
    updated, errors = 0, []
    try:
        teams, cards = _gw_rows()
        items = _items()
        scopes = ["card:" + c["id"] for c in cards] + ["team:" + t["id"] for t in teams]
        if force:
            scopes = [force] if force in scopes else []
        data = _load()
        channel = None
        if use_llm:
            try:
                channel = mv._pick_channel(mv.get_config())
            except Exception:
                channel = None
        for sc in scopes:
            head, src = inputs_for(sc, teams, cards, items)
            if head is None:
                continue
            h = _hash(head, src)
            rec = data.get(sc, {})
            fresh = rec.get("auto_hash") == h and rec.get("auto") and                 (not channel or not src or (rec.get("auto_by") or "").startswith("llm"))
            if fresh and not force:
                continue                      # 原料没变（规则稿在有 LLM 时会升级成 LLM 稿）
            if sc.startswith("team:") and not src:
                continue                      # 团队还没有任何公共知识：先不写简报
            text, by = None, "rule"
            if channel and src:
                try:
                    text, by = _llm(sc, head, src, channel), "llm:" + channel["model"]
                except Exception as e:
                    errors.append("%s：%s" % (sc, mc._clip(str(e), 100)))
                    if rec.get("auto"):
                        continue              # LLM 失败：保留旧稿，下次再试
            if not text:
                text = _rule(sc, head, src, cards)
            rec.update(auto=text, auto_hash=h, auto_at=mv._now(), auto_by=by, inputs=len(src))
            data[sc] = rec
            updated += 1
        if updated:
            _save(data)
    except Exception as e:
        errors.append(str(e))
    finally:
        _state.update(running=False, last_refresh=mv._now(), last_error="；".join(errors) or None)
    return {"profiles_updated": updated}


def text_for(scope):
    """生效的文字：你改写过就用你的，否则用自动稿。"""
    rec = _load().get(scope) or {}
    return (rec.get("user") or rec.get("auto") or "").strip()


def set_user(scope, text):
    if not (scope.startswith("card:") or scope.startswith("team:")):
        raise mc.ApiError(400, "只有身份卡（岗位说明）和团队（项目简报）可以改写")
    text = (text or "").strip() if text is not None else None
    if text is not None and len(text) > 1500:
        raise mc.ApiError(400, "最多 1500 字（会附在每次请求里，太长会占掉检索结果的位置）")
    with _lock:
        data = _load()
        rec = data.setdefault(scope, {})
        if text:
            rec.update(user=text, user_at=mv._now())
        else:
            rec.pop("user", None)
            rec.pop("user_at", None)
        _save(data)
    return describe(scope)


def describe(scope):
    rec = _load().get(scope) or {}
    return {"scope": scope, "auto": rec.get("auto"), "auto_at": rec.get("auto_at"), "auto_by": rec.get("auto_by"),
            "inputs": rec.get("inputs"), "user": rec.get("user"), "user_at": rec.get("user_at"),
            "text": (rec.get("user") or rec.get("auto") or "")}


def status():
    return dict(_state, profiles=len(_load()))


def _loop():
    """后台每 10 分钟看一眼：你在星图里改了卡片、agent 存了新经验，岗位说明 / 项目简报都会跟上。"""
    while True:
        time.sleep(600)
        try:
            if mv._model_state["state"] == "ready":
                refresh()
        except Exception:
            pass


mv.POST_BUILD_HOOKS.append(lambda: refresh())
threading.Thread(target=_loop, name="profiles", daemon=True).start()


def list_all():
    """看板用：每张身份卡的岗位说明 + 每个团队的项目简报。"""
    teams, cards = _gw_rows()
    tname = {t["id"]: t["name"] for t in teams}
    out = []
    for t in teams:
        out.append(dict(describe("team:" + t["id"]), kind="team", name=t["name"], team_id=t["id"]))
    for c in cards:
        out.append(dict(describe("card:" + c["id"]), kind="card", name=c["name"], role=c["role"],
                        team_id=c["team_id"], team_name=tname.get(c["team_id"])))
    return {"profiles": out, "status": status()}
