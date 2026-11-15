# -*- coding: utf-8 -*-
"""团队任务看板（Issue 式任务卡）：管理员派发、团队成员认领、队长分配、负责人推进、评论与历史。

存储：<VEC_DIR>\\bot_tasks.jsonl，只追加的事件日志，当前状态由回放得出。事件：
  created  {"v": 2, "id", "at", "by", "team_id", "card_id"(负责人，可空), "kind", "title", "body", "priority", "due", "status", "from"}
  updated  {"id", "at", "by", "fields": {"status"|"card_id"|"team_id"|"priority"|"due"|"cancelled"|"reason": ...}}
  comment  {"id", "at", "by", "text", "mentions": [身份卡...], "kind": comment|report|review|reply}
  project_created {"id": "bp_...", "at", "by", "name", "teams": [...], "desc"}
  project_updated {"id", "at", "by", "fields": {"name"|"teams"|"desc"|"archived"}}
  created/updated 另可带 project_id、teams、reviewer_card；updated 的 fields 可带 review {round, verdict, by, at}。
  认不出的事件（ev）跳过，不影响回放。
  旧版（无 v）：created 的 card_id 是负责人；status 旧值 pending/in_progress/done/rejected 按下表映射；
           updated 的字段直接在顶层；message 视为 comment。
旧 → 新映射：pending→todo（负责人已定，即待开始），in_progress→in_progress，done→done，rejected→blocked（原因「旧版拒绝」）。
            cancelled 标记保留，列表默认不显示已取消。

身份卡一律经 resolve_card（合并卡跟到新卡）。团队归属与队长由注入的 team_resolver / lead_resolver 提供（默认读网关与 team_leads.json）。
权限（actor = "user" 管理员，或身份卡 ID）：
  认领      团队成员（含队长）认领本队、无负责人的任务；外队拒绝。
  分配      管理员；本队队长（目标必须是本队成员）。
  改状态    管理员；负责人；本队队长。
  评论      管理员；本队成员；负责人。个人任务（无团队）只有管理员、负责人、创建人的卡。
  新建      仅管理员。
越权一律拒绝并写审计（ok=false，不记正文）。
"""
import json
import os
import re
import threading
import time
import uuid
from urllib.parse import quote

STATUSES = ("backlog", "todo", "in_progress", "in_review", "done", "blocked")
OPEN_STATUSES = ("todo", "in_progress", "in_review", "blocked")
KINDS = ("task", "message")
PRIORITIES = ("low", "normal", "high")
TITLE_MAX = 80
BODY_MAX = 2000
NOTE_MAX = 300
INJECT_MAX = 600          # 注入块总长上限（字符）
INJECT_ITEMS = 5
LEGACY_STATUS = {"pending": "todo", "in_progress": "in_progress", "done": "done", "rejected": "blocked"}
COMMENT_KINDS = ("comment", "report", "review", "reply")
COMMENT_HISTORY = {"comment": "评论", "report": "汇报", "review": "审核", "reply": "回复"}
REVIEW_VERDICTS = ("approve", "rework")
REVIEW_MAX_ROUNDS = 3
PROJECT_NAME_MAX = 40
PROJECT_DESC_MAX = 300
PROJECT_EVENTS = ("project_created", "project_updated")
TASK_EVENTS = ("created", "updated", "comment", "message")

_lock = threading.RLock()
_dir = None               # None = memory_vector.VEC_DIR
_resolver = None          # None = memory_vector.resolve_card
_team_resolver = None     # None = agent_knowledge._card_team
_lead_resolver = None     # None = team_lead.lead_of(team)["card_id"]
_cache = {"key": None, "state": None}
publish_hook = None       # 写入事件后的回调（event_bus.task_hook 挂在这里）；只做转换入队，异常被吞
# 运行时回调（分配后自动开工、用户 @ 通知）。None = 不调用（未接运行时，如测试）；网关启动时接 runtime_auto_run / runtime_mentions。
auto_run_hook = None         # (task_id, card_id, idem_key) -> (http_status, payload)
mention_hook = None          # (task_id, card_ids, text) -> (http_status, payload)
background_runner = None     # None = 守护线程；测试可换成同步执行


class TaskError(Exception):
    """业务错误：message 可直接返回给调用方；status 是建议的 HTTP 状态。"""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def configure(directory=None, resolver=None, team_resolver=None, lead_resolver=None):
    """测试 / 启动时指定存储目录与各解析函数。"""
    global _dir, _resolver, _team_resolver, _lead_resolver
    with _lock:
        _dir = directory
        _resolver = resolver
        _team_resolver = team_resolver
        _lead_resolver = lead_resolver
        _cache.update(key=None, state=None)


def _vec_dir():
    if _dir:
        return _dir
    import memory_vector as mv                       # 延迟导入：纯存储测试不必拉起向量模型
    return mv.VEC_DIR


def _task_file():
    return os.path.join(_vec_dir(), "bot_tasks.jsonl")


def _audit_file():
    return os.path.join(_vec_dir(), "bot_tasks_audit.jsonl")


def _config_file():
    return os.path.join(_vec_dir(), "bot_tasks_config.json")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def resolve_card(card_id):
    """身份卡归一：返回 (现在的身份卡 或 None, 是否已删除)。"""
    cid = str(card_id or "").strip()
    if not cid:
        return None, False
    if _resolver is not None:
        return _resolver(cid)
    import memory_vector as mv
    return mv.resolve_card(cid)


def team_of(card_id):
    """身份卡所在团队（取不到 None）。"""
    if not card_id:
        return None
    if _team_resolver is not None:
        return _team_resolver(card_id)
    try:
        import agent_knowledge as ak
        return ak._card_team(card_id)
    except Exception:
        return None


def lead_of(team_id):
    """团队队长的身份卡（没有 None）。"""
    if not team_id:
        return None
    if _lead_resolver is not None:
        return _lead_resolver(team_id)
    try:
        import team_lead as tl
        lead = tl.lead_of(team_id)
        return lead["card_id"] if lead else None
    except Exception:
        return None


def role_of(actor, team_id):
    """actor 对这个团队的角色：admin / lead / member / outsider。"""
    if actor == "user":
        return "admin"
    card, _ = resolve_card(actor)
    if not card or not team_id:
        return "outsider"
    if lead_of(team_id) == card:
        return "lead"
    if team_of(card) == team_id:
        return "member"
    return "outsider"


# ---------------------------------------------------------------------------
# 读：回放事件日志（按文件 mtime + 大小缓存）
# ---------------------------------------------------------------------------

def _read_events():
    path = _task_file()
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue                                  # 坏行跳过，不让整个列表挂掉
    return out


def _map_status(raw, legacy):
    if raw is None:
        return None
    if legacy:
        return LEGACY_STATUS.get(raw, "todo")
    return raw if raw in STATUSES else None


def _norm_teams(team, extra=None):
    """协作团队数组：主团队永远在内，去重，保持顺序。"""
    out = []
    for x in ([team] if team else []) + list(extra or []):
        x = str(x or "").strip()
        if x and x not in out:
            out.append(x)
    return out


def _blank_review():
    return {"round": 0, "verdict": None, "by": None, "at": None}


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _apply_project(projects, porder, ev):
    """项目事件回放：项目不存在的改动跳过；认不出的字段忽略。"""
    kind, pid, at = ev.get("ev"), ev.get("id"), ev.get("at")
    if kind == "project_created":
        if pid not in projects:
            projects[pid] = {"id": pid, "name": str(ev.get("name") or "")[:PROJECT_NAME_MAX],
                             "desc": str(ev.get("desc") or ""), "teams": _norm_teams(None, ev.get("teams")),
                             "archived": False, "created_at": at}
            porder.append(pid)
        return
    p = projects.get(pid)
    fields = ev.get("fields") if isinstance(ev.get("fields"), dict) else {}
    if not p or not fields:
        return
    if "name" in fields and str(fields["name"] or "").strip():
        p["name"] = str(fields["name"]).strip()[:PROJECT_NAME_MAX]
    if "desc" in fields:
        p["desc"] = str(fields["desc"] or "")
    if isinstance(fields.get("teams"), list):
        p["teams"] = _norm_teams(None, fields["teams"])
    if "archived" in fields:
        p["archived"] = bool(fields["archived"])


def _state():
    path = _task_file()
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (path, None, None)
    if _cache["key"] == key and _cache["state"] is not None:
        return _cache["state"]
    tasks, order, projects, porder = {}, [], {}, []
    for ev in _read_events():
        if not isinstance(ev, dict):
            continue
        kind = ev.get("ev")
        tid = ev.get("id")
        if not tid:
            continue
        if kind in PROJECT_EVENTS:
            _apply_project(projects, porder, ev)
            continue
        if kind not in TASK_EVENTS:
            continue                                      # 不认识的事件：跳过，旧读取逻辑照常工作
        legacy = "v" not in ev
        at = ev.get("at")
        if kind == "created":
            team = ev.get("team_id") or None
            status = _map_status(ev.get("status"), legacy) or ("todo" if ev.get("card_id") else "backlog")
            # 旧记录没有 teams：协作团队 = [主团队]（主团队为空则 []）
            tasks[tid] = {"id": tid, "card_id": ev.get("card_id") or None, "team_id": team,
                          "teams": _norm_teams(team, ev.get("teams")),
                          "project_id": ev.get("project_id") or None,
                          "reviewer_card": ev.get("reviewer_card") or None, "review": _blank_review(),
                          "from": ev.get("from") or "user", "kind": ev.get("kind") or "task",
                          "title": ev.get("title") or "", "body": ev.get("body") or "",
                          "priority": ev.get("priority") or "normal", "due": ev.get("due"), "status": status,
                          "created_by": ev.get("by") or ev.get("from") or "user", "created_at": at,
                          "updated_at": at, "cancelled": False, "reason": None, "messages": [],
                          "history": [{"at": at, "by": ev.get("by") or "user", "action": "创建", "detail": status}]}
            if legacy and ev.get("status") == "rejected":
                tasks[tid]["reason"] = "旧版：已拒绝"
            order.append(tid)
            continue
        if tid not in tasks:
            continue
        t = tasks[tid]
        if kind == "updated":
            fields = ev.get("fields") if isinstance(ev.get("fields"), dict) else {
                k: ev[k] for k in ("status", "card_id", "team_id", "priority", "due", "cancelled", "reason") if k in ev}
            changed = []
            if "status" in fields:
                s = _map_status(fields["status"], legacy)
                if s:
                    t["status"] = s
                    changed.append("状态→" + s)
            if "card_id" in fields:
                t["card_id"] = fields["card_id"] or None
                changed.append("负责人→" + (fields["card_id"] or "无"))
            if "team_id" in fields:
                t["team_id"] = fields["team_id"] or None
                changed.append("团队→" + (fields["team_id"] or "无"))
            if "priority" in fields and fields["priority"] in PRIORITIES:
                t["priority"] = fields["priority"]
                changed.append("优先级→" + fields["priority"])
            if "due" in fields:
                t["due"] = fields["due"]
                changed.append("截止→" + str(fields["due"] or "无"))
            if fields.get("cancelled"):
                t["cancelled"] = True
                changed.append("已取消")
            if "reason" in fields:
                t["reason"] = fields["reason"]
            if "project_id" in fields:
                t["project_id"] = fields["project_id"] or None
                changed.append("项目→" + (fields["project_id"] or "无"))
            if isinstance(fields.get("teams"), list):
                t["teams"] = _norm_teams(t["team_id"], fields["teams"])
                changed.append("协作团队→" + ("、".join(t["teams"]) or "无"))
            if "reviewer_card" in fields:
                t["reviewer_card"] = fields["reviewer_card"] or None
                changed.append("审核人→" + (fields["reviewer_card"] or "默认队长"))
            if isinstance(fields.get("review"), dict):
                rv = fields["review"]
                verdict = rv.get("verdict") if rv.get("verdict") in REVIEW_VERDICTS else None
                t["review"] = {"round": _int(rv.get("round")), "verdict": verdict,
                               "by": rv.get("by") or None, "at": rv.get("at")}
                changed.append("审核第%d轮→%s" % (t["review"]["round"], verdict or "未定"))
            t["teams"] = _norm_teams(t["team_id"], t["teams"])        # 主团队永远在协作团队里
            if changed:
                t["history"].append({"at": at, "by": ev.get("by") or "user", "action": "；".join(changed), "detail": ""})
                t["updated_at"] = at
        elif kind in ("comment", "message"):
            ck = ev.get("kind") if ev.get("kind") in COMMENT_KINDS else "comment"
            t["messages"].append({"at": at, "by": ev.get("by") or "user", "text": ev.get("text") or "",
                                  "mentions": list(ev.get("mentions") or []), "kind": ck})
            t["history"].append({"at": at, "by": ev.get("by") or "user", "action": COMMENT_HISTORY[ck], "detail": ""})
            t["updated_at"] = at
    state = {"tasks": tasks, "order": order, "projects": projects, "porder": porder}
    _cache.update(key=key, state=state)
    return state


def _public(t):
    team = t["team_id"] or (team_of(t["card_id"]) if t["card_id"] else None)
    unclaimed = t["card_id"] is None and t["status"] in OPEN_STATUSES
    return {"id": t["id"], "card_id": _canonical(t["card_id"]), "team_id": team, "from": t["from"], "kind": t["kind"],
            "title": t["title"], "body": t["body"], "priority": t["priority"], "due": t["due"], "status": t["status"],
            "created_by": t["created_by"], "created_at": t["created_at"], "updated_at": t["updated_at"],
            "cancelled": t["cancelled"], "reason": t["reason"], "unclaimed": unclaimed,
            "project_id": t.get("project_id"), "teams": list(t.get("teams") or []),
            "reviewer_card": _canonical(t.get("reviewer_card")), "reviewer": _reviewer_of(t),
            "review": dict(t.get("review") or _blank_review()),
            "messages": [dict(m) for m in t["messages"]], "history": list(t["history"][-30:])}


def _reviewer_of(t):
    """实际审核人：指定的审核人（仍有效）；没指定则主团队队长；队长就是负责人时为 None（由用户审核）。"""
    assignee = _canonical(t["card_id"]) if t["card_id"] else None
    chosen = _canonical(t.get("reviewer_card")) if t.get("reviewer_card") else None
    if not chosen:
        team = _public_team(t)
        chosen = _canonical(lead_of(team)) if team else None
    if not chosen or chosen == assignee:
        return None
    return chosen


def _task_teams(t):
    """任务的协作团队；旧任务没有 teams 时回退到实际团队（主团队或负责人所在团队）。"""
    ts = list(t.get("teams") or [])
    pt = _public_team(t)
    if pt and pt not in ts:
        ts.append(pt)
    return ts


def _role_task(me, t):
    """已归一的身份卡 me 对任务的角色：lead（任一协作团队的队长）/ member（任一协作团队的成员）/ outsider。"""
    teams = _task_teams(t)
    if any(team and lead_of(team) == me for team in teams):
        return "lead"
    mine = team_of(me)
    if mine and mine in teams:
        return "member"
    return "outsider"


def _canonical(cid):
    if not cid:
        return None
    try:
        c, _ = resolve_card(cid)
    except Exception:
        return cid
    return c


def list_tasks(card_id=None, status=None, team_id=None, include_cancelled=False, project=None):
    """看板列表（管理员）。card_id 按负责人过滤（已归一）；team_id 按团队；project 按项目（"none" = 未归项目，None = 不筛）；按创建时间倒序。"""
    with _lock:
        st = _state()
        want_card = None
        if card_id:
            want_card, _ = resolve_card(card_id)
            if not want_card:
                return []
        want_pid = None if project == "none" else (str(project) if project else None)
        out = []
        for tid in reversed(st["order"]):
            t = st["tasks"][tid]
            if t["cancelled"] and not include_cancelled:
                continue
            if want_card and _canonical(t["card_id"]) != want_card:
                continue
            if status and t["status"] != status:
                continue
            if project is not None and (t.get("project_id") or None) != want_pid:
                continue
            pub = _public(t)
            if team_id and pub["team_id"] != team_id:
                continue
            out.append(pub)
        return out


def get_task(task_id):
    with _lock:
        t = _state()["tasks"].get(str(task_id or ""))
        return _public(t) if t else None


def owned(task_id, card_id):
    """任务是否分配给这张身份卡（负责人）。"""
    t = get_task(task_id)
    if not t or not card_id:
        return False
    mine, _ = resolve_card(card_id)
    return bool(mine) and t["card_id"] == mine


def pending_for(card_id, limit=INJECT_ITEMS):
    """这张身份卡负责的未完成任务（todo / in_progress / in_review / blocked），按优先级、时间排序。"""
    mine, _ = resolve_card(card_id)
    if not mine:
        return []
    rank = {"high": 0, "normal": 1, "low": 2}
    with _lock:
        st = _state()
        rows = [t for t in st["tasks"].values()
                if t["status"] in OPEN_STATUSES and not t["cancelled"] and _canonical(t["card_id"]) == mine]
    rows.sort(key=lambda t: (rank.get(t["priority"], 1), t["created_at"] or ""))
    return [_public(t) for t in rows[:limit]]


def team_board(card_id, limit=20):
    """本队的待认领（团队任务、无负责人、待开始）与进行中（本队任务，未完成）。调用者必须属于该团队。"""
    mine, _ = resolve_card(card_id)
    team = team_of(mine) if mine else None
    if not team:
        return {"team_id": None, "unclaimed": [], "active": []}
    with _lock:
        st = _state()
        rows = [_public(t) for t in st["tasks"].values() if not t["cancelled"] and (team in _task_teams(t))]
    unclaimed = [t for t in rows if t["card_id"] is None and t["status"] == "todo"]
    active = [t for t in rows if t["card_id"] is not None and t["status"] in OPEN_STATUSES]
    return {"team_id": team, "unclaimed": unclaimed[:limit], "active": active[:limit]}


def _public_team(t):
    return t["team_id"] or (team_of(t["card_id"]) if t["card_id"] else None)


# ---------------------------------------------------------------------------
# 写：追加事件 + 审计（越权也审计）
# ---------------------------------------------------------------------------

def _append(events):
    path = _task_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            for ev in events:
                ev.setdefault("v", 2)  # 新写入的事件一律 v2；旧记录没有 v，按旧映射读
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        _cache.update(key=None, state=None)
        for ev in (events if publish_hook is not None else ()):
            try:
                publish_hook(ev)
            except Exception:
                pass


def _audit(action, task_id, card_id, actor, ok=True, reason=None, **extra):
    """审计只记动作、ID、身份卡、主体、结果与原因，不记标题、正文、评论原文。"""
    row = {"at": _now(), "action": action, "task_id": task_id, "card_id": card_id, "actor": actor, "ok": ok}
    if reason:
        row["reason"] = reason
    row.update({k: v for k, v in extra.items() if v is not None})
    path = _audit_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _deny(action, task_id, card_id, actor, message, status=403):
    _audit(action, task_id, card_id, actor, ok=False, reason=message)
    raise TaskError(message, status)


def _clean_due(v):
    if v in (None, ""):
        return None
    s = str(v).strip()[:40]
    if not re.match(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?$", s):
        raise TaskError("截止时间格式应为 2026-11-20 或 2026-11-20T18:00")
    return s


def _need_card(cid, what="身份卡"):
    card, deleted = resolve_card(cid)
    if not card:
        raise TaskError(what + ("已删除，不能再使用" if deleted else "不存在"))
    return card


def _teams_arg(v):
    """请求里的协作团队数组：空为 []；主团队由调用方再合并。"""
    if v in (None, ""):
        return []
    if not isinstance(v, list):
        raise TaskError("teams 应为团队 ID 数组")
    return _norm_teams(None, v)


def _need_project(pid):
    """项目必须存在且未归档；空 = 未归项目。"""
    if pid in (None, ""):
        return None
    p = get_project(str(pid).strip())
    if not p:
        raise TaskError("项目不存在", 404)
    if p["archived"]:
        raise TaskError("项目已归档，不能往里加任务")
    return p["id"]


def create(body, actor="user"):
    """建任务（仅管理员）。body: title, kind, body, priority, due, card_id（负责人，可空）, team_id（可空；有负责人时取其团队）,
    teams（协作团队，可空）, project_id（可空 = 未归项目）, reviewer_card（审核人，可空 = 队长）, status（可空）。
    负责人已定、状态为待开始的任务，会在后台自动开工（见 _schedule_auto_run）。"""
    if actor != "user":
        _deny("create", None, None, actor, "只有看板管理员能新建任务")
    if not isinstance(body, dict):
        raise TaskError("请求体应为 JSON 对象")
    kind = body.get("kind") or "task"
    if kind not in KINDS:
        raise TaskError("kind 只能是 task 或 message")
    title = str(body.get("title") or "").strip()
    if not title:
        raise TaskError("标题不能为空")
    if len(title) > TITLE_MAX:
        raise TaskError("标题不超过 %d 字" % TITLE_MAX)
    text = str(body.get("body") or "").strip()
    if len(text) > BODY_MAX:
        raise TaskError("说明不超过 %d 字" % BODY_MAX)
    priority = body.get("priority") or "normal"
    if priority not in PRIORITIES:
        raise TaskError("priority 只能是 low / normal / high")
    due = _clean_due(body.get("due"))
    pid = _need_project(body.get("project_id"))
    extra = _teams_arg(body.get("teams"))
    assignee = None
    team = str(body.get("team_id") or "").strip() or None
    if body.get("card_id"):
        assignee = _need_card(body.get("card_id"))
        team = team_of(assignee) or team
    if team is None and extra:
        team = extra[0]
    reviewer = _need_card(body.get("reviewer_card"), "审核人身份卡") if body.get("reviewer_card") else None
    status = body.get("status") or ("todo" if (assignee or team) else "backlog")
    if status not in STATUSES:
        raise TaskError("status 只能是 " + " / ".join(STATUSES))
    src = str(body.get("from") or "user").strip()[:80] or "user"
    if src != "user":
        src = _need_card(src, "来源身份卡")
    tid = "bt_" + uuid.uuid4().hex[:12]
    at = _now()
    ev = {"ev": "created", "v": 2, "id": tid, "at": at, "by": "user", "team_id": team, "card_id": assignee,
          "kind": kind, "title": title, "body": text, "priority": priority, "due": due, "status": status, "from": src,
          "project_id": pid, "teams": _norm_teams(team, extra), "reviewer_card": reviewer}
    _append([ev])
    _audit("create", tid, assignee, "user", status=status, team=team, project=pid)
    if assignee and status == "todo" and kind == "task":
        _schedule_auto_run(tid, assignee, at)
    return get_task(tid)


def _task_or_404(task_id):
    t = get_task(task_id)
    if not t:
        raise TaskError("没有这个任务", 404)
    return t


def claim(task_id, actor):
    """认领：团队成员（含队长）认领本队、无负责人的任务。actor 为身份卡 ID（管理员走 assign）。"""
    t = _task_or_404(task_id)
    if actor == "user":
        _deny("claim", t["id"], None, actor, "管理员请用「分配」指定负责人")
    me = _need_card(actor, "你的身份卡")
    role = _role_task(me, t)
    if role not in ("member", "lead"):
        _deny("claim", t["id"], me, actor, "只有本队成员能认领这个任务")
    if t["card_id"] is not None:
        _deny("claim", t["id"], me, actor, "这个任务已有负责人", 409)
    _append([{"ev": "updated", "id": t["id"], "at": _now(), "by": me,
              "fields": {"card_id": me, "status": "in_progress"}}])
    _audit("claim", t["id"], me, "agent", team=t["team_id"])
    return get_task(t["id"])


def assign(task_id, target_card, actor):
    """分配负责人：管理员任意；本队队长（任一协作团队）可分给协作团队的成员。分配后待开始的任务在后台自动开工。"""
    t = _task_or_404(task_id)
    target = _need_card(target_card, "负责人身份卡")
    if actor != "user":
        me = _need_card(actor, "你的身份卡")
        if _role_task(me, t) != "lead":
            _deny("assign", t["id"], me, actor, "只有本队队长能分配任务")
        if team_of(target) not in _task_teams(t):
            _deny("assign", t["id"], me, actor, "只能分配给本队成员")
    fields = {"card_id": target}
    if team_of(target):
        fields["team_id"] = team_of(target)
    if t["status"] in ("backlog", "todo"):
        fields["status"] = "todo"
    at = _now()
    _append([{"ev": "updated", "id": t["id"], "at": at, "by": actor if actor == "user" else _canonical(actor),
              "fields": fields}])
    _audit("assign", t["id"], target, "user" if actor == "user" else "agent", team=fields.get("team_id"))
    if fields.get("status", t["status"]) == "todo" and t["kind"] == "task":
        _schedule_auto_run(t["id"], target, at)
    return get_task(t["id"])


def set_status(task_id, status, actor, note=None):
    """改状态：管理员；负责人；本队队长。阻塞（blocked）写明原因在 note 里。"""
    if status not in STATUSES:
        raise TaskError("status 只能是 " + " / ".join(STATUSES))
    t = _task_or_404(task_id)
    if actor != "user":
        me = _need_card(actor, "你的身份卡")
        if not (t["card_id"] == me or _role_task(me, t) == "lead"):
            _deny("status", t["id"], me, actor, "只有负责人或本队队长能改这个任务的状态")
    fields = {"status": status}
    if status == "blocked":
        fields["reason"] = (note or "").strip()[:NOTE_MAX] or "阻塞（未写原因）"
    else:
        fields["reason"] = None
    events = [{"ev": "updated", "id": t["id"], "at": _now(), "by": "user" if actor == "user" else _canonical(actor), "fields": fields}]
    if note and status != "blocked":
        events.append({"ev": "comment", "id": t["id"], "at": events[0]["at"], "by": events[0]["by"], "text": note.strip()[:NOTE_MAX], "mentions": []})
    _append(events)
    _audit("status", t["id"], t["card_id"], "user" if actor == "user" else "agent", status=status)
    return get_task(t["id"])


def comment(task_id, text, actor, mentions=None, kind=None, by_card=None):
    """评论（可 @ 其他身份卡）。权限：管理员；协作团队里的成员；负责人。个人任务只有管理员、负责人、创建人的卡。
    by_card（仅管理员 Key，即运行时）：代某张身份卡写，跳过成员检查，kind 可为 report / review / reply。
    管理员的普通评论带 @ 时，后台通知运行时（见 _schedule_mentions）。"""
    t = _task_or_404(task_id)
    body = str(text or "").strip()
    if not body:
        raise TaskError("评论不能为空")
    if len(body) > BODY_MAX:
        raise TaskError("评论不超过 %d 字" % BODY_MAX)
    ck = str(kind or "comment").strip()
    if ck not in COMMENT_KINDS:
        raise TaskError("kind 只能是 " + " / ".join(COMMENT_KINDS))
    if mentions is not None and not isinstance(mentions, (list, tuple)):
        raise TaskError("mentions 应为身份卡数组")
    if ck != "comment" and not by_card:
        raise TaskError("只有运行时可以写汇报、审核或回复", 403)
    me = None
    if by_card:
        if actor != "user":
            _deny("comment", t["id"], None, actor, "只有运行时可以代身份卡写评论")
        me = _need_card(by_card, "代写的身份卡")
    elif actor != "user":
        me = _need_card(actor, "你的身份卡")
        allowed = t["card_id"] == me or _role_task(me, t) in ("member", "lead")
        if not allowed:
            _deny("comment", t["id"], me, actor, "只有本队成员或负责人能评论这个任务")
    men = []
    for m in mentions or []:
        cid = _need_card(m, "被 @ 的身份卡")
        if cid not in men:
            men.append(cid)
    who = me if me else "user"
    at = _now()
    _append([{"ev": "comment", "id": t["id"], "at": at, "by": who, "text": body, "mentions": men, "kind": ck}])
    _audit("comment", t["id"], me, "user" if actor == "user" else "agent", mentions=len(men), kind=ck)
    if actor == "user" and not by_card and men:
        _schedule_mentions(t["id"], men, body)
    return get_task(t["id"])


def review(task_id, by_card, verdict, comment_text):
    """审核结论（仅运行时经管理员 Key 调用，是非负责人把任务标成 done 的唯一路径）。
    by_card 必须是实际审核人（见 _reviewer_of），且不是负责人；任务须在待审核。
    写一条 kind=review 的评论（@ 负责人）、review.round+1；approve → done；rework → in_progress
    （第三轮仍 rework → blocked，原因「审核三轮未通过」）。"""
    if verdict not in REVIEW_VERDICTS:
        raise TaskError("verdict 只能是 approve 或 rework")
    text = str(comment_text or "").strip()
    if not text:
        raise TaskError("审核意见不能为空")
    if len(text) > BODY_MAX:
        raise TaskError("审核意见不超过 %d 字" % BODY_MAX)
    with _lock:                                  # 检查与写入同一把锁：两次并发审核不会都通过
        t = _task_or_404(task_id)
        me = _need_card(by_card, "审核人身份卡")
        if t["status"] != "in_review":
            _deny("review", t["id"], me, "agent", "这张任务不在待审核", 409)
        if t["card_id"] and me == _canonical(t["card_id"]):
            _deny("review", t["id"], me, "agent", "负责人不能审核自己的任务")
        if me != _reviewer_of(t):
            _deny("review", t["id"], me, "agent", "你不是这张任务的审核人")
        rnd = _int((t.get("review") or {}).get("round")) + 1
        at = _now()
        fields = {"status": "done" if verdict == "approve" else "in_progress",
                  "reason": None,
                  "review": {"round": rnd, "verdict": verdict, "by": me, "at": at}}
        if verdict == "rework" and rnd >= REVIEW_MAX_ROUNDS:
            fields["status"] = "blocked"
            fields["reason"] = "审核三轮未通过"
        mentions = [_canonical(t["card_id"])] if (t["card_id"] and _canonical(t["card_id"])) else []
        _append([{"ev": "comment", "id": t["id"], "at": at, "by": me, "text": text, "mentions": mentions, "kind": "review"},
                 {"ev": "updated", "id": t["id"], "at": at, "by": me, "fields": fields}])
        _audit("review", t["id"], me, "agent", verdict=verdict, round=rnd)
        return get_task(t["id"])


def update(task_id, body, actor="user", owner_card=None):
    """管理员 PATCH：状态、优先级、截止、负责人、取消、项目、协作团队、审核人。owner_card 给了：按身份卡权限（同 set_status）。"""
    if not isinstance(body, dict):
        raise TaskError("请求体应为 JSON 对象")
    if owner_card is not None:
        if "status" not in body:
            raise TaskError("没有要改的内容")
        return set_status(task_id, body["status"], owner_card, note=body.get("note"))
    t = _task_or_404(task_id)
    fields = {}
    if "status" in body:
        if body["status"] not in STATUSES:
            raise TaskError("status 只能是 " + " / ".join(STATUSES))
        fields["status"] = body["status"]
    if body.get("cancel"):
        fields["cancelled"] = True
        fields["status"] = fields.get("status", "done")
    if "priority" in body:
        if body["priority"] not in PRIORITIES:
            raise TaskError("priority 只能是 low / normal / high")
        fields["priority"] = body["priority"]
    if "due" in body:
        fields["due"] = _clean_due(body["due"])
    if "card_id" in body:
        fields["card_id"] = _need_card(body["card_id"]) if body["card_id"] else None
    if "project_id" in body:
        fields["project_id"] = _need_project(body["project_id"])
    if "teams" in body:
        fields["teams"] = _norm_teams(t["team_id"], _teams_arg(body["teams"]))
    if "reviewer_card" in body:
        fields["reviewer_card"] = _need_card(body["reviewer_card"], "审核人身份卡") if body["reviewer_card"] else None
    if not fields and not str(body.get("note") or "").strip():
        raise TaskError("没有要改的内容")
    at = _now()
    events = []
    if fields:
        events.append({"ev": "updated", "id": t["id"], "at": at, "by": "user", "fields": fields})
    note = str(body.get("note") or "").strip()
    if note:
        if len(note) > NOTE_MAX:
            raise TaskError("回复不超过 %d 字" % NOTE_MAX)
        events.append({"ev": "comment", "id": t["id"], "at": at, "by": "user", "text": note, "mentions": [], "kind": "comment"})
    _append(events)
    _audit("update", t["id"], t["card_id"], "user", status=fields.get("status", t["status"]), cancel=bool(fields.get("cancelled")))
    if fields.get("card_id") and t["kind"] == "task" and fields.get("status", t["status"]) == "todo":
        _schedule_auto_run(t["id"], fields["card_id"], at)
    return get_task(t["id"])


# ---------------------------------------------------------------------------
# 项目（看板上的项目页签；只追加事件，项目归档后任务仍保留）
# ---------------------------------------------------------------------------

def _project_counts(st):
    out = {}
    for t in st["tasks"].values():
        if t["cancelled"] or not t.get("project_id"):
            continue
        row = out.setdefault(t["project_id"], {s: 0 for s in STATUSES})
        row[t["status"]] = row.get(t["status"], 0) + 1
    return out


def _project_view(p, counts):
    return {"id": p["id"], "name": p["name"], "desc": p["desc"], "teams": list(p["teams"]),
            "archived": p["archived"], "created_at": p["created_at"],
            "counts": counts.get(p["id"]) or {s: 0 for s in STATUSES}}


def list_projects(include_archived=False):
    with _lock:
        st = _state()
        counts = _project_counts(st)
        return [_project_view(st["projects"][pid], counts) for pid in st["porder"]
                if include_archived or not st["projects"][pid]["archived"]]


def get_project(pid):
    with _lock:
        st = _state()
        p = st["projects"].get(str(pid or ""))
        return _project_view(p, _project_counts(st)) if p else None


def _name_arg(v):
    s = str(v or "").strip()
    if not s:
        raise TaskError("项目名不能为空")
    if len(s) > PROJECT_NAME_MAX:
        raise TaskError("项目名不超过 %d 字" % PROJECT_NAME_MAX)
    return s


def _desc_arg(v):
    s = str(v or "").strip()
    if len(s) > PROJECT_DESC_MAX:
        raise TaskError("项目说明不超过 %d 字" % PROJECT_DESC_MAX)
    return s


def create_project(body, actor="user"):
    """新建项目（仅管理员）。body: name（1–40 字）, teams（可空）, desc（≤300 字，可空）。"""
    if actor != "user":
        _deny("project_create", None, None, actor, "只有看板管理员能新建项目")
    if not isinstance(body, dict):
        raise TaskError("请求体应为 JSON 对象")
    pid = "bp_" + uuid.uuid4().hex[:12]
    ev = {"ev": "project_created", "id": pid, "at": _now(), "by": "user", "name": _name_arg(body.get("name")),
          "teams": _teams_arg(body.get("teams")), "desc": _desc_arg(body.get("desc"))}
    _append([ev])
    _audit("project_create", pid, None, "user")
    return get_project(pid)


def update_project(pid, body, actor="user"):
    """改项目（仅管理员）：name / teams / desc / archived。"""
    if actor != "user":
        _deny("project_update", pid, None, actor, "只有看板管理员能改项目")
    if not isinstance(body, dict):
        raise TaskError("请求体应为 JSON 对象")
    if not get_project(pid):
        raise TaskError("没有这个项目", 404)
    fields = {}
    if "name" in body:
        fields["name"] = _name_arg(body["name"])
    if "desc" in body:
        fields["desc"] = _desc_arg(body["desc"])
    if "teams" in body:
        fields["teams"] = _teams_arg(body["teams"])
    if "archived" in body:
        fields["archived"] = bool(body["archived"])
    if not fields:
        raise TaskError("没有要改的内容")
    _append([{"ev": "project_updated", "id": str(pid), "at": _now(), "by": "user", "fields": fields}])
    _audit("project_update", str(pid), None, "user", fields=sorted(fields))
    return get_project(pid)


# ---------------------------------------------------------------------------
# 运行时回调：分配后自动开工、用户 @ 通知。全部在后台线程里跑，异常一律吞掉，
# 结果只以「系统」评论留在任务上，绝不影响 HTTP 响应。
# ---------------------------------------------------------------------------

def _spawn(fn, *args):
    if background_runner is not None:
        return background_runner(fn, *args)
    th = threading.Thread(target=fn, args=args, name="bt-runtime-call", daemon=True)
    th.start()
    return th


def _failure_text(status, payload):
    if isinstance(payload, BaseException):
        return _clip(type(payload).__name__, 120)
    msg = None
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        msg = payload["error"].get("message")
    return _clip(str(msg or ("HTTP %s" % status if status else "调用失败")), 120)


def _system_note(task_id, text):
    try:
        with _lock:
            if str(task_id) not in _state()["tasks"]:
                return
        _append([{"ev": "comment", "id": task_id, "at": _now(), "by": "system", "text": text[:NOTE_MAX],
                  "mentions": [], "kind": "comment"}])
    except Exception:
        pass


def _auto_run_worker(task_id, card_id, idem_key):
    try:
        status, payload = auto_run_hook(task_id, card_id, idem_key)
        if status not in (200, 201, 202):
            _system_note(task_id, "自动开工失败：" + _failure_text(status, payload))
    except Exception as e:
        _system_note(task_id, "自动开工失败：" + _failure_text(None, e))


def _mention_worker(task_id, card_ids, text):
    try:
        status, payload = mention_hook(task_id, card_ids, text)
        if status not in (200, 201, 202):
            _system_note(task_id, "@ 通知运行时失败：" + _failure_text(status, payload))
    except Exception as e:
        _system_note(task_id, "@ 通知运行时失败：" + _failure_text(None, e))


def _schedule_auto_run(task_id, card_id, at):
    """负责人已定、待开始的任务：后台调运行时开工。auto_run 关闭或没接运行时时不做。"""
    try:
        if not card_id or auto_run_hook is None or not auto_run_enabled():
            return
        key = "auto-%s-%s" % (task_id, re.sub(r"[^0-9A-Za-z]", "", str(at or "")))
        _spawn(_auto_run_worker, task_id, card_id, key)
    except Exception:
        pass


def _schedule_mentions(task_id, card_ids, text):
    try:
        if not card_ids or mention_hook is None:
            return
        _spawn(_mention_worker, task_id, list(card_ids), text)
    except Exception:
        pass


def runtime_auto_run(task_id, card_id, idem_key):
    """默认实现（网关启动时接入）：POST /bots/<card>/tasks/<task>/run，expected_state=todo，带 Idempotency-Key。"""
    import bot_runtime_pass as brp
    return brp.call("POST", "/bots/%s/tasks/%s/run" % (quote(card_id, safe=""), quote(task_id, safe="")),
                    {"expected_state": "todo"}, headers={"Idempotency-Key": idem_key})


def runtime_mentions(task_id, card_ids, text):
    """默认实现（网关启动时接入）：POST /task-mentions。"""
    import bot_runtime_pass as brp
    return brp.call("POST", "/task-mentions",
                    {"task_id": task_id, "cards": list(card_ids), "text": text, "from": "user"})


# ---------------------------------------------------------------------------
# 注入：agent 收到的「你的待办」段，总长不超过 INJECT_MAX
# ---------------------------------------------------------------------------

def _read_config():
    try:
        with open(_config_file(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_config(**kw):
    """只改传进来的键，其它开关保持原样。"""
    path = _config_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _lock:
        cur = _read_config()
        cur.update(kw)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)


def inject_enabled():
    return bool(_read_config().get("inject", True))


def auto_run_enabled():
    """分配后是否自动开工（默认开）。"""
    return bool(_read_config().get("auto_run", True))


def set_inject(on):
    _write_config(inject=bool(on))
    _audit("config", None, None, "user", inject=bool(on))


def set_auto_run(on):
    _write_config(auto_run=bool(on))
    _audit("config", None, None, "user", auto_run=bool(on))


def _clip(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def inject_block(card_id, limit=INJECT_ITEMS, max_chars=INJECT_MAX):
    """负责人是自己的未完成任务，再接本队待认领的；没有或开关关闭返回空串。"""
    if not card_id or not inject_enabled():
        return ""
    rows = list(pending_for(card_id, limit))
    if len(rows) < limit:
        mine, _ = resolve_card(card_id)
        team = team_of(mine) if mine else None
        if team:
            board = team_board(card_id, limit)
            rows += [t for t in board["unclaimed"] if t["id"] not in {r["id"] for r in rows}][: limit - len(rows)]
    if not rows:
        return ""
    head = "【你的待办任务】（管理员或队长分配给你的；本队待认领的可以用 claim_task 认领；完成后 update_task 改状态，可附一句回复）"
    lines = [head]
    used = len(head)
    for i, t in enumerate(rows[:limit], 1):
        tag = "任务" if t["kind"] == "task" else "留言"
        pri = {"high": "高", "normal": "普通", "low": "低"}.get(t["priority"], "普通")
        st = {"todo": "待开始", "in_progress": "进行中", "in_review": "待审核", "blocked": "阻塞"}.get(t["status"], t["status"])
        if t.get("unclaimed"):
            st = "待认领"
        extra = (" 截止 %s" % t["due"]) if t.get("due") else ""
        desc = _clip(t["body"], 60)
        line = "%d. [%s·%s·%s%s] %s%s" % (i, tag, pri, st, extra, _clip(t["title"], 40), ("：" + desc) if desc else "")
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    if len(lines) == 1:
        return ""
    return "\n".join(lines)
