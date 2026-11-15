# -*- coding: utf-8 -*-
"""身份卡的权限档位与跨范围授权（agent 主动调 MCP / REST 工具时生效）。

- 档位（level）：read 只能查 / write 能查 + 能存自己的（**没配置过的默认档**，保证现有行为不回归）/
  manage 能查 + 能存 + 能改写删除「自己有 manage 授权的范围」里的记忆。自己名下的记忆永远可以 manage。
- 授权（grants）：显式允许这张身份卡额外查阅 / 管理「另一个团队」（scope=team）或「另一张身份卡」
  （scope=card）的私有记忆，每条单独给 read 或 manage。

重要：这里的细粒度跨范围授权**只用于 agent 主动调用 MCP / REST 工具**（agent_tools.py）。
自动附知识（agent_knowledge.py 给下游请求注入的那部分）继续只用知识包里的粗粒度开关 share_cards，
不读这个文件——被动收到的知识不因为一条授权就变多，免得下游 agent 在不知情的情况下拿到别团队的内容。

存储：F:\\memory_plus\\.runtime\\vector\\permissions.json
  {"card:<身份卡id>": {"level": "write",
                       "grants": [{"scope": "team", "target": "<团队id>", "level": "read"},
                                  {"scope": "card", "target": "<身份卡id>", "level": "read"}]}}
"""
import os
import threading

import memory_constellation as mc
import memory_vector as mv

_builtin_set = set                      # 本模块的 set() 是「写配置」，先留一份内置的备用

PERM_FILE = os.path.join(mv.VEC_DIR, "permissions.json")
LEVELS = ("read", "write", "manage")
RANK = {"read": 0, "write": 1, "manage": 2}
DEFAULT_LEVEL = "write"                 # 没配置过的身份卡：能查、能存自己的（= 改动前的行为）
MAX_GRANTS = 50
_lock = threading.RLock()


def _key(card_id):
    return "card:" + str(card_id or "").strip()


def _load():
    d = mv._jload(PERM_FILE, {})
    return d if isinstance(d, dict) else {}


def _save(d):
    mv._jsave(PERM_FILE, d)


def default():
    return {"level": DEFAULT_LEVEL, "grants": []}


def _clean_level(v):
    v = str(v or "").strip()
    if v not in LEVELS:
        raise mc.ApiError(400, "level 只能是 " + " / ".join(LEVELS))
    return v


def _clean_grants(grants):
    """整数组校验（覆盖式更新）。同一个 (scope, target) 重复时后面的生效。"""
    if not isinstance(grants, list):
        raise mc.ApiError(400, "grants 必须是数组")
    if len(grants) > MAX_GRANTS:
        raise mc.ApiError(400, "grants 最多 %d 条" % MAX_GRANTS)
    out = {}
    for g in grants:
        if not isinstance(g, dict):
            raise mc.ApiError(400, "grants 里每一条都要是对象")
        scope = str(g.get("scope") or "").strip()
        if scope not in ("team", "card"):
            raise mc.ApiError(400, "grant 的 scope 只能是 team（另一个团队）或 card（另一张身份卡）")
        target = str(g.get("target") or "").strip()
        if not target or len(target) > 80:
            raise mc.ApiError(400, "grant 的 target 不能为空")
        out[(scope, target)] = {"scope": scope, "target": target, "level": _clean_level(g.get("level"))}
    return list(out.values())


def _norm(cfg):
    """文件里存的东西可能是旧版 / 手改坏的：补默认值，丢掉不合法的授权，不报错。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    level = cfg.get("level")
    out = {"level": level if level in LEVELS else DEFAULT_LEVEL, "grants": []}
    seen = {}
    for g in (cfg.get("grants") or []) if isinstance(cfg.get("grants"), list) else []:
        if not isinstance(g, dict):
            continue
        scope, target, lv = g.get("scope"), str(g.get("target") or "").strip(), g.get("level")
        if scope in ("team", "card") and target and lv in LEVELS:
            seen[(scope, target)] = {"scope": scope, "target": target, "level": lv}
    out["grants"] = list(seen.values())
    return out


# ---------------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------------

def get(card_id):
    """这张身份卡当前有效的配置。没配置过（或没绑身份卡）返回默认值，不报错。"""
    if not card_id:
        return dict(default(), configured=False)
    cfg = _load().get(_key(card_id))
    return dict(_norm(cfg), configured=cfg is not None)


def set(card_id, level=None, grants=None):           # noqa: A001 —— 接口名按设计定的
    """部分更新：level 和 grants 哪个传了改哪个（grants 传完整数组即覆盖）。"""
    card_id = str(card_id or "").strip()
    if not card_id:
        raise mc.ApiError(400, "缺少身份卡 id")
    if level is None and grants is None:
        raise mc.ApiError(400, "没有可更新的字段（level / grants）")
    with _lock:
        all_ = _load()
        cur = _norm(all_.get(_key(card_id)))
        if level is not None:
            cur["level"] = _clean_level(level)
        if grants is not None:
            cur["grants"] = _clean_grants(grants)
        all_[_key(card_id)] = cur
        _save(all_)
    return get(card_id)


def add_grant(card_id, scope, target, level):
    cfg = get(card_id)
    grants = [g for g in cfg["grants"] if not (g["scope"] == scope and g["target"] == str(target or "").strip())]
    grants.append({"scope": scope, "target": target, "level": level})
    return set(card_id, grants=grants)


def remove_grant(card_id, scope, target):
    target = str(target or "").strip()
    cfg = get(card_id)
    grants = [g for g in cfg["grants"] if not (g["scope"] == scope and g["target"] == target)]
    if len(grants) == len(cfg["grants"]) and cfg["configured"]:
        raise mc.ApiError(404, "没有这条授权")
    return set(card_id, grants=grants)


def reset(card_id):
    """删掉自定义配置，回到默认档（write、无授权）。"""
    with _lock:
        all_ = _load()
        if all_.pop(_key(card_id), None) is not None:
            _save(all_)
    return get(card_id)


def all_configs():
    return {k: _norm(v) for k, v in _load().items()}


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------

def effective_level(card_id):
    """read / write / manage。没绑身份卡的 Key 按最低档处理：只能查，不能存、不能改。"""
    if not card_id:
        return "read"
    return get(card_id)["level"]


def at_least(level, need):
    return RANK.get(level, -1) >= RANK.get(need, 99)


def _card_team(card_id):
    """身份卡属于哪个团队（复用自动附知识那边带缓存的查询，不另开一套）。"""
    try:
        import agent_knowledge as ak
        return ak._card_team(card_id)
    except Exception:
        return None


def access_reason(card_id, target_owner_card_id, target_team_id, need_level):
    """这张身份卡能不能以 need_level 访问某条记忆；能的话靠的是什么。
    返回 "own" / "grant:team:<团队id>" / "grant:card:<身份卡id>"，不能访问返回 None。

    - 自己名下的记忆（归属就是这张身份卡）永远可以，包括 manage；
    - 否则看 grants：scope=team 命中这条记忆所属团队，或 scope=card 命中它的归属身份卡，
      且这条授权的 level ≥ need_level。
    """
    if not card_id:
        return None
    if target_owner_card_id and target_owner_card_id == card_id:
        return "own"
    cfg = get(card_id)
    owner_team = target_team_id or (_card_team(target_owner_card_id) if target_owner_card_id else None)
    for g in cfg["grants"]:
        if not at_least(g["level"], need_level):
            continue
        if g["scope"] == "card" and target_owner_card_id and g["target"] == target_owner_card_id:
            return "grant:card:" + g["target"]
        if g["scope"] == "team" and owner_team and g["target"] == owner_team:
            return "grant:team:" + g["target"]
    return None


def can_access(card_id, target_owner_card_id, target_team_id, need_level):
    return access_reason(card_id, target_owner_card_id, target_team_id, need_level) is not None


def grant_scopes(card_id, need_level="read"):
    """这张身份卡靠授权能额外看到哪些范围（给工具里的可见性过滤用）。
    返回 ({团队id: 授权标识}, {身份卡id: 授权标识})。"""
    teams, cards = {}, {}
    if not card_id:
        return teams, cards
    for g in get(card_id)["grants"]:
        if not at_least(g["level"], need_level):
            continue
        if g["scope"] == "team":
            teams[g["target"]] = "grant:team:" + g["target"]
        else:
            cards[g["target"]] = "grant:card:" + g["target"]
    return teams, cards
