# -*- coding: utf-8 -*-
"""给下游 agent 发知识：按 API Key → 团队 / 身份卡 → 知识包，从记忆卡片里挑相关的几张，注入到请求的系统提示词。

下游把 base URL 指向看板代理（:8200）而不是网关（:8096）：代理先注入知识，再原样转给网关录制、转发上游。
- 知识包（packs.json）：每张身份卡 / 每个团队 / 全局默认各一份——要哪些类型、必须包含哪些卡片、排除哪些、
  关键词过滤、检索条数与相关度门槛、注入字数上限。
- 注入块用 <memory-gateway-knowledge> 包起来：记忆管理员从会话提炼时会把它剥掉，不会把知识再炼回知识库。
- 每次注入记一行到 injections.jsonl，看板「接入」页能看到哪个 Key 在什么问题上拿到了哪些卡片。
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as _fwait
from datetime import datetime, timezone

import memory_constellation as mc
import memory_vector as mv
import layers
import bot_inbox as bi
import bot_tasks as bt
import skill_registry as sr

PACKS_FILE = os.path.join(mv.VEC_DIR, "packs.json")
INJ_LOG = os.path.join(mv.VEC_DIR, "injections.jsonl")
TAG = "memory-gateway-knowledge"
SKILL_TAG = "memory-gateway-skill"
SKILL_ROUTE = True          # 技能路由总开关：下游提问命中技能关键词时注入技能说明
SKILL_BUDGET = 1600         # 注入的技能正文长度上限（字）
LAYERS = ("l3", "l2", "l1", "l0")
DEFAULT_PACK = {"enabled": True, "kinds": [], "keywords": [], "pinned": [], "exclude": [],
                "top_k": 5, "min_score": .35, "budget": 3200, "share_cards": False,
                "layers": {"l3": True, "l2": True, "l1": True, "l0": True}, "l0_max": 2,
                "timeout_ms": 3000, "tools_hint": True}   # 005：1500→3000，检索平时 40ms，只在提炼占满 CPU 时兜底，宁可慢一点也别注入空
OWN_BOOST = .05          # 本身份卡自己沉淀的经验，相关度加一点，同等相关时排在前面
# 关键词覆盖率门槛（005 Q7）：问题里的词（去停用词后的去重切词）有不到 COV_MIN 比例出现在卡片标题 / 正文 / 关键词里，
# 就算向量「意思上像」也不注入。选定：eval/tune.py 网格在 dev（60 条）上搜 smin × cmin，smin=.35（沿用默认）下 cmin 在 .30–.35 为平台区，取 .32。
# 真实路径（eval/cmp_inproc.py，ak.preview 含预算与 L0，只读）：dev recall@5 .50→.58、MRR .477→.557、负例噪声 .857→0；
# test（26 条，规则选定后只看一次）recall@5 .429→.714、MRR .373→.683、噪声 .667→0；全 86 条 recall@5 .479→.620。
COV_MIN = .32
CAP_L3, CAP_L2, CAP_L0 = 700, 700, 900     # 各层字数上限（总上限是知识包的 budget）
# 单张 L1 卡正文字数上限（None=不限）。批量导入卡正文中位约 1500 字，一张吃掉半个 3200 预算。
# 来源：eval/cmp_clip.py dev（60 条，进程内 ak.preview）：不限 R@5 .58 / 900 .60 / 600 .62 / 400 .66（MRR .59），噪声均为 0；取 400。
CARD_CLIP = 400
L0_WEAK_COS = .5         # 记忆卡片不够好（少于 2 张或最相关的也不到这个相似度）才去翻原话
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ak-retrieve")
_lock = threading.RLock()
_key_cache = {}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gw():
    con = sqlite3.connect(mc.GATEWAY_DB, timeout=10)
    con.row_factory = sqlite3.Row
    return con


# ---------------------------------------------------------------------------
# Key → 团队 / 身份卡（网关库里存的是 sha256(key)）
# ---------------------------------------------------------------------------

def token_from_headers(headers):
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (headers.get("X-Api-Key") or "").strip()


def resolve_headers(headers):
    """Authorization 和 X-Api-Key 都可能带 Key：哪个是网关认识的就用哪个。
    比如 Claude Code 的 settings.json 里还留着上游的 ANTHROPIC_AUTH_TOKEN 时，它会同时发 Bearer <上游密钥>
    和 x-api-key <网关 Key>。返回 (身份信息, 用上的 Key)。"""
    auth = headers.get("Authorization") or ""
    cands = [auth[7:].strip() if auth.lower().startswith("bearer ") else "", (headers.get("X-Api-Key") or "").strip()]
    for t in cands:
        info = resolve_key(t) if t else None
        if info:
            return info, t
    return None, None


def resolve_key(token):
    if not token:
        return None
    hit = _key_cache.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    h = hashlib.sha256(token.encode("utf-8")).hexdigest()
    con = _gw()
    try:
        r = con.execute("SELECT id, team_id, identity_card_id, enabled, revoked_at FROM api_keys WHERE key_hash=?",
                        (h,)).fetchone()
        info = None
        if r and r["enabled"] and not r["revoked_at"]:
            info = dict(r)
            # 身份卡绑定可能记在代理的附表 api_key_meta（看板「密钥」页改绑走这里），优先用它
            try:
                m = con.execute("SELECT display_name, identity_card_id FROM api_key_meta WHERE key_id=?",
                                (r["id"],)).fetchone()
            except sqlite3.Error:
                m = None
            if m:
                info["key_name"] = m["display_name"]
                if m["identity_card_id"]:
                    info["identity_card_id"] = m["identity_card_id"]
            t = con.execute("SELECT name, status FROM teams WHERE id=?", (r["team_id"],)).fetchone()
            info["team_name"], info["team_status"] = (t["name"], t["status"]) if t else (None, None)
            if info.get("identity_card_id"):
                c = con.execute("SELECT name, role, responsibilities, boundaries, status FROM identity_cards "
                                "WHERE id=?", (info["identity_card_id"],)).fetchone()
                if c and c["status"] == "active":
                    info.update(card_name=c["name"], card_role=c["role"], responsibilities=c["responsibilities"],
                                boundaries=c["boundaries"])
                else:
                    info["identity_card_id"] = None
    finally:
        con.close()
    _key_cache[token] = (time.time() + 30, info)
    return info


# ---------------------------------------------------------------------------
# 知识包
# ---------------------------------------------------------------------------

def _load_packs():
    try:
        with open(PACKS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _clean_pack(body):
    p = {}
    if "enabled" in body:
        p["enabled"] = bool(body["enabled"])
    if "share_cards" in body:
        p["share_cards"] = bool(body["share_cards"])
    if "kinds" in body:
        kinds = [k for k in (body.get("kinds") or []) if k in mv.KINDS]
        p["kinds"] = kinds
    for f in ("keywords", "pinned", "exclude"):
        if f in body:
            vals = [str(x).strip() for x in (body.get(f) or []) if str(x).strip()]
            if len(vals) > 50:
                raise mc.ApiError(400, "%s 最多 50 项" % f)
            p[f] = [v[:60] for v in vals]
    if "top_k" in body:
        p["top_k"] = max(0, min(12, int(body["top_k"])))
    if "min_score" in body:
        p["min_score"] = max(0.0, min(1.0, float(body["min_score"])))
    if "budget" in body:
        p["budget"] = max(300, min(8000, int(body["budget"])))
    if "layers" in body:
        lv = body.get("layers") or {}
        p["layers"] = {k: bool(lv.get(k, True)) for k in LAYERS}
    if "l0_max" in body:
        p["l0_max"] = max(0, min(6, int(body["l0_max"])))
    if "timeout_ms" in body:
        p["timeout_ms"] = max(200, min(10000, int(body["timeout_ms"])))
    if "tools_hint" in body:
        p["tools_hint"] = bool(body["tools_hint"])
    return p


def _merge(p):
    out = dict(DEFAULT_PACK, **p)
    out["layers"] = dict(DEFAULT_PACK["layers"], **(p.get("layers") or {}))
    return out


def get_pack(scope):
    packs = _load_packs()
    return _merge(packs.get(scope, {})), scope in packs


def effective(scope, team_id=None):
    """没自定义的身份卡沿用所在团队的知识包，团队没自定义就用全局默认。返回 (知识包, 实际来源)。"""
    packs = _load_packs()
    chain = [scope]
    if scope.startswith("card:") and team_id:
        chain.append("team:" + team_id)
    chain.append("default")
    for s in chain:
        if s in packs:
            return _merge(packs[s]), s
    return _merge({}), "default"


def set_pack(scope, body):
    if not re.fullmatch(r"default|(card|team):[\w.\-]{1,80}", scope or ""):
        raise mc.ApiError(400, "无效的知识包范围")
    with _lock:
        packs = _load_packs()
        if body.get("reset"):
            packs.pop(scope, None)
        else:
            packs[scope] = dict(packs.get(scope, {}), **_clean_pack(body))
        os.makedirs(mv.VEC_DIR, exist_ok=True)
        tmp = PACKS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(packs, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PACKS_FILE)
    return dict(scope=scope, pack=get_pack(scope)[0], custom=scope in packs)


def list_packs():
    """看板用：全局默认 + 每个活跃团队 + 每张身份卡，各自的知识包和绑定了几把 Key。"""
    packs = _load_packs()
    con = _gw()
    try:
        teams = [dict(r) for r in con.execute("SELECT id, name FROM teams WHERE status='active' ORDER BY name")]
        cards = [dict(r) for r in con.execute(
            "SELECT c.id, c.team_id, c.name, c.role FROM identity_cards c JOIN teams t ON t.id = c.team_id "
            "WHERE t.status='active' AND c.status='active' ORDER BY c.team_id, c.name")]
        keys = {}
        try:
            rows = con.execute(
                "SELECT COALESCE(m.identity_card_id, k.identity_card_id) cid, count(*) n FROM api_keys k "
                "LEFT JOIN api_key_meta m ON m.key_id = k.id WHERE k.enabled=1 AND k.revoked_at IS NULL "
                "AND COALESCE(m.identity_card_id, k.identity_card_id) IS NOT NULL GROUP BY cid").fetchall()
        except sqlite3.Error:
            rows = con.execute("SELECT identity_card_id cid, count(*) n FROM api_keys WHERE enabled=1 AND "
                               "revoked_at IS NULL AND identity_card_id IS NOT NULL GROUP BY cid").fetchall()
        for r in rows:
            keys[r["cid"]] = r["n"]
    finally:
        con.close()
    out = [{"scope": "default", "name": "全局默认", "kind": "default", "custom": "default" in packs,
            "pack": get_pack("default")[0], "from": "default"}]
    for t in teams:
        s = "team:" + t["id"]
        pk, frm = effective(s)
        out.append({"scope": s, "name": t["name"], "kind": "team", "team_id": t["id"], "custom": s in packs,
                    "pack": pk, "from": frm})
    for c in cards:
        s = "card:" + c["id"]
        pk, frm = effective(s, c["team_id"])
        out.append({"scope": s, "name": c["name"], "role": c["role"], "kind": "card", "team_id": c["team_id"],
                    "keys": keys.get(c["id"], 0), "custom": s in packs, "pack": pk, "from": frm})
    return {"packs": out, "kinds": mv.KINDS}


# ---------------------------------------------------------------------------
# 挑卡片 + 拼注入块
# ---------------------------------------------------------------------------

def _matches_keywords(c, kws):
    text = (c.get("title", "") + " " + c.get("content", "") + " " + " ".join(c.get("keywords") or [])).lower()
    return any(k.lower() in text for k in kws)


_card_team_cache = {"at": 0, "map": {}}


def _card_team(card_id):
    """身份卡属于哪个团队（共享判断用；卡片自己可能没记团队，比如你手动归属的卡片）。缓存 60 秒。"""
    if time.time() - _card_team_cache["at"] > 60:
        con = _gw()
        try:
            _card_team_cache["map"] = {r["id"]: r["team_id"] for r in con.execute("SELECT id, team_id FROM identity_cards")}
        finally:
            con.close()
        _card_team_cache["at"] = time.time()
    return _card_team_cache["map"].get(card_id)


def visibility(team_id, card_id, share=False):
    """归属规则（卡片和原话通用）。返回 (卡片过滤, 原话过滤)：
    - 从对话提炼的卡片：全体可用（归属按职责定，只决定优先推给谁）；
    - 公共知识（没绑身份卡的）：无团队或同团队的都可用；
    - 某张身份卡沉淀的：只给这张身份卡；知识包打开「共享同团队其他身份卡的经验」时，同团队其他身份卡也能用。"""
    def allowed(owner, item_team):
        if owner:
            return (bool(card_id) and owner == card_id) or bool(share and team_id and _card_team(owner) == team_id)
        return not item_team or not team_id or item_team == team_id

    def raw_ok(it):
        owner, gone = mv.resolve_card(it.get("card_id"))      # 原话索引还没重建时，也按合并 / 删除后的归属算
        return not gone and allowed(owner, mv.resolve_team(it.get("team_id")))

    # 从对话（L0）提炼出的卡片：所有团队、所有身份卡都能用；归属只用来给它的主人加权（OWN_BOOST）
    return (lambda d, owner: d.get("layer") == "conv" or allowed(owner, mv.resolve_team(d.get("team_id"))), raw_ok)


def _cov_min(pack):
    """覆盖率门槛只在默认 min_score（.35）下启用；用户自定义过 min_score 就只按用户的门槛过（尊重用户设置）。
    UNGATED 诊断通道 min_score=0，因此也不会被覆盖率门槛误伤。"""
    if float(pack.get("min_score") or 0) != float(DEFAULT_PACK["min_score"]):
        return 0.0
    return COV_MIN


def _l1(query, pack, team_id, card_id):
    """L1 记忆卡片：混合检索（BM25 + 向量 + RRF）。过门槛 = 相关度够，或问题里的文件名 / 报错码一字不差命中。"""
    picked, seen = [], set(pack.get("exclude") or [])
    for cid in pack.get("pinned") or []:
        c = mv.card_by_id(cid)
        if c and cid not in seen:
            seen.add(cid)
            picked.append(dict(c, score=None, pinned=True, match="固定"))
    k = int(pack.get("top_k") or 0)
    mode = None
    if query and k > 0:
        fc, _ = visibility(team_id, card_id, pack.get("share_cards"))
        try:
            r = mv.search(query[:480], k=max(k * 4, 16), kinds=set(pack["kinds"]) if pack.get("kinds") else None,
                          wait=2, filt=fc)
            res, mode = r["results"], r["mode"]
        except mc.ApiError:
            res = []
        cand = []
        cov_min = _cov_min(pack)
        for c in res:
            if c.get("reference") and not pack.get("include_reference"):
                continue                  # 005：参考原文（已提炼成知识卡的导入原文）默认不进自动注入
            own = bool(card_id) and c.get("card_id") == card_id
            score = c["score"] + (OWN_BOOST if own else 0)
            if c["id"] in seen or (score < float(pack.get("min_score") or 0) and not c.get("exact")):
                continue
            if cov_min and not c.get("exact") and c.get("cov", 1.0) < cov_min:
                continue
            if pack.get("keywords") and not _matches_keywords(c, pack["keywords"]):
                continue
            rank = c["rrf"] + (.004 if own else 0) + (.01 if c.get("exact") else 0)
            cand.append(dict(c, score=round(score, 4), pinned=False, own=own, _rank=rank))
        cand.sort(key=lambda c: -c["_rank"])
        for c in cand[:k]:
            c.pop("_rank", None)
            seen.add(c["id"])
            picked.append(c)
    return picked, mode


def select_cards(query, pack, team_id, card_id=None):
    """兼容旧接口：只要 L1 卡片。"""
    return _l1(query, pack, team_id, card_id)[0]


def _l0(query, pack, team_id, card_id, thread=None):
    """L0 原话：过去对话里的一问一答原文（卡片没覆盖到的细节）。当前这段对话本身不算。"""
    n = int(pack.get("l0_max") or 0)
    if not query or n <= 0:
        return []
    _, fr = visibility(team_id, card_id, pack.get("share_cards"))
    gate = max(.35, float(pack.get("min_score") or 0))
    out = []
    for it in mv.search_raw(query[:480], k=n * 3, filt=fr, wait=2, exclude_thread=thread):
        if it["cosine"] >= gate or it["exact"]:
            out.append(dict(it, own=bool(card_id) and it.get("card_id") == card_id))
        if len(out) >= n:
            break
    return out


def assemble(info, query, pack, team_id, card_id, thread=None):
    """分层组装：L3 岗位说明 + L2 项目简报（固定在前，稳定、利于上游缓存）→ L1 相关记忆卡片 → L0 相关原话。
    检索有总时限（timeout_ms）：超时就只带 L3 / L2，不让 agent 等。"""
    t0 = time.time()
    lv = pack.get("layers") or DEFAULT_PACK["layers"]
    res = {"l3": "", "l2": "", "l1": [], "l0": [], "timed_out": False, "mode": None, "ms": {}}
    if lv.get("l3") and card_id:
        res["l3"] = layers.text_for("card:" + card_id)
    if lv.get("l2") and team_id:
        res["l2"] = layers.text_for("team:" + team_id)
    res["ms"]["l3l2"] = int((time.time() - t0) * 1000)
    futs = {}
    if lv.get("l1") and query:
        futs["l1"] = _pool.submit(_l1, query, pack, team_id, card_id)
    if lv.get("l0") and query:
        futs["l0"] = _pool.submit(_l0, query, pack, team_id, card_id, thread)
    if futs:
        timeout = int(pack.get("timeout_ms") or 3000) / 1000.0
        done, _ = _fwait(list(futs.values()), timeout=timeout)
        for name, f in futs.items():
            if f in done and not f.exception():
                if name == "l1":
                    res["l1"], res["mode"] = f.result()
                else:
                    res["l0"] = f.result()
            elif f not in done:
                res["timed_out"] = True
                res.setdefault("late", []).append(name)
    # L0 只在卡片不够用时补：少于 2 张，或最相关的那张也不太像
    found = [c for c in res["l1"] if not c.get("pinned")]
    best = max([c.get("cosine") or 0 for c in found] or [0])
    res["l0_candidates"] = len(res["l0"])
    res["l0_used"] = bool(res["l0"]) and (len(found) < 2 or best < L0_WEAK_COS)
    if not res["l0_used"]:
        res["l0"] = []
    res["ms"]["total"] = int((time.time() - t0) * 1000)
    return res


# ---------------------------------------------------------------------------
# 统一预算（Q6）：注入块的总字数 = 知识包的 budget，由 allocate 按优先级分给各段
# ---------------------------------------------------------------------------

TOOLS_HINT = ("如果你能调用 memory-gateway 工具（search_memory / search_conversations / save_memory），"
              "需要更多背景时可以自己查；学到值得长期记住的经验可以 save_memory。")
HDR_L3, HDR_L2 = "【你的岗位】", "【项目简报】"
HDR_L1, HDR_L0 = "【相关记忆】", "【相关原话】（过去对话的原文片段，卡片里没写到的细节可以参考）"
MIN_L3, MIN_L2 = 300, 200     # 预算不足时，岗位说明 / 项目简报至少保留的字数（超过才截）


def allocate(budget, sections):
    """统一预算分配（纯函数，不改输入）。
    sections：按优先级从高到低排好的列表，每段 {"name", "want", "min"(可省), "max"(可省)}：
      want 这段想要的字数；min 必须保证的字数（不超过 want）；max 单段上限。
    规则：1）按优先级先给每段 min，预算不够时靠后的段拿到的 min 变少；
          2）再按优先级把剩余预算补到各段 want（不超过 max）。前面的段没用满的份额自然留给后面的段；
          3）want 为 0 的段拿 0，份额全部让给下一段。
    返回 {name: {"want", "given", "truncated"}}，顺序与输入一致；同样的输入结果完全相同。"""
    remaining = max(0, int(budget))
    plan = []
    for s in sections:
        want = max(0, int(s.get("want") or 0))
        cap = want if s.get("max") is None else min(want, max(0, int(s["max"])))
        mn = min(max(0, int(s.get("min") or 0)), cap)
        g = min(mn, remaining)
        remaining -= g
        plan.append([s["name"], want, cap, g])
    for item in plan:
        extra = min(item[2] - item[3], remaining)
        if extra > 0:
            item[3] += extra
            remaining -= extra
    return {name: {"want": want, "given": g, "truncated": g < want} for name, want, _cap, g in plan}


def _clip_to(s, n):
    """截到正好 n 个字（截断时末尾的「…」也算在 n 里）；n<=0 返回空串。"""
    if n <= 0:
        return ""
    return s if len(s) <= n else s[:n - 1] + "…"


def build_block(info, res, budget, tools_hint=False, fixed_extra=0):
    """把分层结果拼成注入块；res 也可以是旧式的卡片列表。返回 (文字, 用上的卡片, 各层统计)。
    统计里 budget 是本次预算明细：每段 want（想要）/ given（实际给了）/ truncated（有没有被截）。
    fixed_extra：调用方还要拼在块后面、这里不截的字数（待办 / 留言段），先从预算里扣掉。
    预算充足（各段 want 之和不超过可用预算）时，输出与改动前逐字一致。"""
    if isinstance(res, list):
        res = {"l3": "", "l2": "", "l1": res, "l0": []}
    head = ["<%s>" % TAG,
            "以下内容由团队知识库（Memory Gateway）按你的身份自动附上，来自团队过去的工作沉淀，供你参考；"
            "与用户最新的明确指令冲突时，以用户为准。"]
    fixed = max(0, int(fixed_extra or 0))
    overhead = sum(len(x) for x in head) + (len(TOOLS_HINT) if tools_hint else 0)
    pool = max(0, int(budget) - overhead - fixed)     # 各段真正可分的字数
    # 1) 先量出每段「想要」的字数
    l3_raw = mc._clip(res.get("l3") or "", CAP_L3)
    ident = ""
    if not l3_raw and info and info.get("card_name"):
        ident = "你的身份：%s" % info["card_name"]
        if info.get("card_role"):
            ident += "（%s）" % info["card_role"]
        if info.get("responsibilities"):
            ident += "；职责：%s" % mc._clip(info["responsibilities"], 120)
        if info.get("boundaries"):
            ident += "；边界：%s" % mc._clip(info["boundaries"], 120)
    l2_raw = mc._clip(res.get("l2") or "", CAP_L2)
    lines = []
    for c in res.get("l1") or []:
        kind = mv.KINDS.get(c.get("kind") or c.get("type"), c.get("kind_name") or "")
        tags = (["你过去积累的"] if c.get("own") else []) + ([c["modified"][:10]] if c.get("modified") else [])
        line = "[%d] %s · %s%s：%s" % (len(lines) + 1, kind, c["title"],
                                       "（%s）" % " · ".join(tags) if tags else "", mc._clip(c["content"], CARD_CLIP) if CARD_CLIP else c["content"])
        lines.append((c, line))
    l0 = res.get("l0") or []
    snips = [(it, "(%s%s) %s" % (it.get("day") or "", " · 你的对话" if it.get("own") else "",
                                 mc._clip(it["text"], 360))) for it in l0]
    reserve = min(CAP_L0, 380 * len(l0)) if l0 else 0     # 给原话留位置，卡片先用剩下的
    want3 = (len(HDR_L3) + len(l3_raw)) if l3_raw else len(ident)
    want2 = (len(HDR_L2) + len(l2_raw)) if l2_raw else 0
    want1 = sum(len(line) for _, line in lines)
    want0 = sum(len(line) for _, line in snips)
    # 2) 按优先级分配：岗位 > 简报 > 卡片 > 原话（原话的预留位置先扣掉，卡片不能挤掉它）
    plan = allocate(pool, [
        {"name": "l3", "want": want3, "min": want3 if ident else min(want3, MIN_L3)},
        {"name": "l2", "want": want2, "min": min(want2, MIN_L2)},
        {"name": "l1", "want": want1, "min": len(lines[0][1]) if lines else 0},
        {"name": "l0", "want": max(want0, reserve), "min": reserve},
    ])
    # 3) 按分到的字数往块里填；用实际字数计算，没用完的留给下一段
    body, used = [], {"l3": 0, "l2": 0, "l1": 0, "l0": 0}
    l3_len = l2_len = 0
    if l3_raw:
        l3 = _clip_to(l3_raw, plan["l3"]["given"] - len(HDR_L3))
        if l3:
            body += [HDR_L3, l3]
            used["l3"], l3_len = len(HDR_L3) + len(l3), len(l3)
    elif ident:
        body.append(ident)
        used["l3"], l3_len = len(ident), len(ident)
    if l2_raw:
        l2 = _clip_to(l2_raw, plan["l2"]["given"] - len(HDR_L2))
        if l2:
            body += [HDR_L2, l2]
            used["l2"], l2_len = len(HDR_L2) + len(l2), len(l2)
    kept = []
    for c, line in lines:
        if used["l1"] + len(line) > plan["l1"]["given"] and kept:
            break
        if not kept:
            body.append(HDR_L1)
        used["l1"] += len(line)
        kept.append(c)
        body.append(line)
    snip_used = []
    cap0 = pool - used["l3"] - used["l2"] - used["l1"]
    for it, line in snips:
        if used["l0"] + len(line) > cap0:
            break
        if not snip_used:
            body.append(HDR_L0)
        used["l0"] += len(line)
        snip_used.append(it)
        body.append(line)
    secs = [{"name": "l3", "want": want3, "given": used["l3"]},
            {"name": "l2", "want": want2, "given": used["l2"]},
            {"name": "tasks", "want": fixed, "given": fixed},
            {"name": "l1", "want": want1, "given": used["l1"]},
            {"name": "l0", "want": want0, "given": used["l0"]}]
    for s in secs:
        s["truncated"] = s["given"] < s["want"]
    rec = {"total": int(budget), "overhead": overhead, "fixed": fixed,
           "used": overhead + fixed + sum(used.values()),
           "cut": sum(max(0, s["want"] - s["given"]) for s in secs), "sections": secs}
    if not body:
        return "", [], {"l3": 0, "l2": 0, "l1": 0, "l0": 0, "budget": rec}
    if tools_hint:
        body.append(TOOLS_HINT)
    text = "\n".join(head + body + ["</%s>" % TAG])
    stats = {"l3": l3_len, "l2": l2_len, "l1": len(kept), "l0": len(snip_used),
             "chars": len(text), "budget": rec}
    return text, kept, dict(stats, l0_items=snip_used)


# ---------------------------------------------------------------------------
# 按协议注入（追加在系统提示词末尾：原有指令在前，也不破坏客户端的提示词缓存前缀）
# ---------------------------------------------------------------------------

def protocol_of(path):
    if path.endswith("/messages"):
        return "anthropic_messages"
    if path.endswith("/responses"):
        return "responses"
    return "chat_completions"


def inject(protocol, body, block):
    if protocol == "anthropic_messages":
        sys_ = body.get("system")
        if isinstance(sys_, list):
            body["system"] = sys_ + [{"type": "text", "text": block}]
        elif isinstance(sys_, str) and sys_.strip():
            body["system"] = sys_ + "\n\n" + block
        else:
            body["system"] = block
    elif protocol == "responses":
        ins = body.get("instructions")
        body["instructions"] = (ins + "\n\n" + block) if isinstance(ins, str) and ins.strip() else block
    else:
        msgs = body.get("messages")
        if not isinstance(msgs, list):
            return False
        if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") in ("system", "developer"):
            c = msgs[0].get("content")
            if isinstance(c, list):
                msgs[0]["content"] = c + [{"type": "text", "text": block}]
            else:
                msgs[0]["content"] = ((c + "\n\n") if isinstance(c, str) and c.strip() else "") + block
        else:
            msgs.insert(0, {"role": "system", "content": block})
    return True


def _query_of(text):
    query = mc.request_text(text)
    turns = mv._turns_from_request(text)
    users = [t for role, t in turns if role == "user"]
    if len(query) < 20 and len(users) >= 2:
        # 「继续」「那第二个呢」这类短话检索不到东西：带上前一句用户消息一起检索
        query = users[-2][-300:] + "\n" + query
    thread = mv.h16(users[0]) if users else None
    return query, thread


def _task_text(card_id):
    """Bot 办公室分配给这张身份卡的待办段（bot_tasks.inject_block），总长有上限；出错不挡知识注入。"""
    try:
        return bt.inject_block(card_id) if card_id else ""
    except Exception:
        return ""


def _inbox_pick(info):
    """Bot 留言段（bot_inbox.inject_pick）：这把 Key 还没读、也没送达过的留言，最多 3 条、总长 500 字。
    和待办段在同一处注入；出错不挡注入。返回 (文字, 留言 id 列表)。"""
    try:
        return bi.inject_pick(info.get("identity_card_id"), info.get("id"))
    except Exception:
        return "", []


def _mark_delivered(info, ids):
    """注入成功后才标已送达（之后这把 Key 不再重复注入这些留言）；出错不影响请求。"""
    if not ids:
        return
    try:
        bi.mark_delivered(ids, info.get("id"))
    except Exception:
        pass


def _only_tasks(protocol, body, raw, entry, tasks, done=None):
    """知识包关闭或没有相关卡片时，待办段仍然要送达。注入成功后调用 done()。"""
    if not tasks or not inject(protocol, body, tasks):
        return raw, entry
    entry["tasks_chars"] = len(tasks)
    entry["budget"] = {"total": None, "overhead": 0, "fixed": len(tasks), "used": len(tasks), "cut": 0,
                       "sections": [{"name": "tasks", "want": len(tasks), "given": len(tasks), "truncated": False}]}
    if done:
        done()
    return json.dumps(body, ensure_ascii=False).encode("utf-8"), entry


def prepare(path, headers, raw):
    """代理收到下游 LLM 请求时调用：返回 (新请求体 bytes, 日志条目)。不注入时原样返回。"""
    t0 = time.time()
    protocol = protocol_of(path)
    entry = {"at": _now(), "path": path, "protocol": protocol, "cards": [], "chars": 0}
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return raw, None
    if not isinstance(body, dict):
        return raw, None
    entry["model"] = body.get("model")
    entry["stream"] = bool(body.get("stream"))
    info, token = resolve_headers(headers)
    if not info:
        return raw, None                                   # 无效 Key：让网关去拒绝
    entry["_auth"] = token                                 # 只给代理改请求头用，记日志前会去掉
    entry.update(key_id=info["id"], key_name=info.get("key_name"), team_id=info["team_id"],
                 team_name=info.get("team_name"), card_id=info.get("identity_card_id"),
                 card_name=info.get("card_name"))
    if (headers.get("X-Memory-Inject") or "").lower() in ("off", "0", "false"):
        entry["skipped"] = "请求头关闭"
        return raw, entry
    scope = "card:" + info["identity_card_id"] if info.get("identity_card_id") else "team:" + info["team_id"]
    pack, scope = effective(scope, info["team_id"])
    entry["scope"] = scope
    tasks = _task_text(info.get("identity_card_id"))           # 待办段与知识包开关无关，关了也要送达
    inbox, inbox_ids = _inbox_pick(info)                      # Bot 留言段：和待办段同处注入，注入成功后才标已送达
    if inbox:
        tasks = (tasks + "\n" + inbox) if tasks else inbox
        entry["inbox_chars"] = len(inbox)
    done = (lambda: _mark_delivered(info, inbox_ids)) if inbox_ids else None
    query, thread = _query_of(raw.decode("utf-8", "replace"))
    entry["query"] = mc._clip(query, 160)
    # 技能路由：提问命中本机公共技能库的关键词 → 注入该技能的说明（独立于知识包开关）
    skill_block, skill_hits = "", []
    if SKILL_ROUTE:
        try:
            skill_block, skill_hits = sr.skill_block_for(query, budget=SKILL_BUDGET, top=1)
        except Exception:
            skill_block, skill_hits = "", []
        if skill_hits:
            entry["skills"] = [{"name": h["name"], "score": h["score"]} for h in skill_hits]
    if not pack.get("enabled"):
        entry["skipped"] = "知识包已关闭"
        extra = (skill_block + "\n" + tasks) if (skill_block and tasks) else (skill_block or tasks)
        return _only_tasks(protocol, body, raw, entry, extra, done)
    res = assemble(info, query, pack, info["team_id"], info.get("identity_card_id"), thread)
    block, kept, st = build_block(info, res, int(pack.get("budget") or 3200), pack.get("tools_hint"),
                                 fixed_extra=len(tasks))
    entry["ms"] = int((time.time() - t0) * 1000)
    entry["layers"] = {k: st.get(k, 0) for k in LAYERS}
    entry["retrieval_ms"] = res["ms"].get("total")
    entry["mode"] = res.get("mode")
    if res.get("timed_out"):
        entry["timed_out"] = res.get("late")
    if skill_block:
        block = (block + "\n" + skill_block) if block else skill_block
    if tasks:
        block = (block + "\n" + tasks) if block else tasks
    if not block:
        entry["skipped"] = "没有相关卡片"
        return raw, entry
    if not inject(protocol, body, block):
        entry["skipped"] = "请求格式不支持"
        return raw, entry
    if done:
        done()
    entry["cards"] = [{"id": c["id"], "title": c["title"], "score": c.get("score"), "pinned": c.get("pinned"),
                       "own": bool(c.get("own")), "match": c.get("match")} for c in kept]
    entry["raw"] = [{"id": it["id"], "title": it.get("title"), "day": it.get("day"), "cosine": it.get("cosine")}
                    for it in st.get("l0_items") or []]
    entry["chars"] = len(block)
    entry["budget"] = st.get("budget")                      # 预算明细（Q6）：每段 want / given / truncated
    return json.dumps(body, ensure_ascii=False).encode("utf-8"), entry


def preview(scope, query, team_id=None, pack=None):
    """看板「试一试」：不发给上游，只看这句话会附上什么（分层）。pack 可传编辑中、还没保存的设置。"""
    info = None
    if scope.startswith("card:"):
        con = _gw()
        try:
            r = con.execute("SELECT id identity_card_id, team_id, name card_name, role card_role, responsibilities, "
                            "boundaries FROM identity_cards WHERE id=?", (scope[5:],)).fetchone()
        finally:
            con.close()
        info = dict(r) if r else None
        team_id = team_id or (info and info["team_id"])
    elif scope.startswith("team:"):
        team_id = scope[5:]
    base = effective(scope, team_id)[0]
    if pack:
        extra = _clean_pack(pack)
        pack = dict(base, **extra)
        pack["layers"] = dict(base["layers"], **extra.get("layers", {}))
    else:
        pack = base
    card_id = scope[5:] if scope.startswith("card:") else None
    if pack.get("enabled"):
        res = assemble(info, query, pack, team_id, card_id)
    else:
        res = {"l3": "", "l2": "", "l1": [], "l0": [], "ms": {}, "timed_out": False, "mode": None}
    block, kept, st = build_block(info, res, int(pack.get("budget") or 3200), pack.get("tools_hint"))
    return {"scope": scope, "pack": pack, "block": block, "cards": kept, "chars": len(block),
            "layers": {"l3": res.get("l3") or "", "l2": res.get("l2") or "",
                       "l1": kept, "l0": st.get("l0_items") or [],
                       "l0_candidates": res.get("l0_candidates", 0), "l0_used": res.get("l0_used")},
            "stats": {k: st.get(k, 0) for k in LAYERS}, "ms": res.get("ms"), "mode": res.get("mode"),
            "timed_out": res.get("late") if res.get("timed_out") else None}


# ---------------------------------------------------------------------------
# 注入日志
# ---------------------------------------------------------------------------

def log(entry):
    if not entry:
        return
    with _lock:
        os.makedirs(mv.VEC_DIR, exist_ok=True)
        with open(INJ_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        try:
            if os.path.getsize(INJ_LOG) > 4 * 1024 * 1024:
                with open(INJ_LOG, encoding="utf-8") as f:
                    lines = f.readlines()[-3000:]
                with open(INJ_LOG, "w", encoding="utf-8") as f:
                    f.writelines(lines)
        except OSError:
            pass


def recent(limit=100):
    try:
        with open(INJ_LOG, encoding="utf-8") as f:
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
