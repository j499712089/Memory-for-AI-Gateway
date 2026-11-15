# -*- coding: utf-8 -*-
"""团队任务看板 P1–P4 回归：项目、协作团队、审核人与审核、分配后自动开工、卡片 @ 与运行时回写入口。

全部在临时目录里跑，用合成身份卡与合成团队，不碰真实记忆库与真实身份卡；运行时回调全部换成假函数，
不发任何网络请求、不拉起运行时。后台线程在测试里换成同步执行（bt.background_runner）。

运行：python -I -m unittest discover -s F:\\memory_console\\tests -p test_bot_projects.py -v
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_PROXY = Path(__file__).resolve().parent.parent / "proxy"
sys.path.insert(0, str(_PROXY))

import bot_tasks as bt  # noqa: E402
import event_bus as eb  # noqa: E402

_spec = importlib.util.spec_from_file_location("gateway_proxy_bp_test", _PROXY / "gateway-proxy.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)

# 合成世界：T1 队长 card-L1，成员 card-A、card-E；T2 队长 card-R，成员 card-B；T3 成员 card-X；
# 合并卡 card-C -> card-A；已删除 card-D。
ALIAS = {"card-C": {"to": "card-A"}, "card-D": {"to": None, "deleted": True}}
CARDS = {"card-L1", "card-A", "card-B", "card-E", "card-R", "card-X"}
CARD_TEAM = {"card-L1": "T1", "card-A": "T1", "card-E": "T1", "card-B": "T2", "card-R": "T2", "card-X": "T3"}
LEADS = {"T1": "card-L1", "T2": "card-R"}


def fake_resolve(cid):
    seen = 0
    while cid in ALIAS and seen < 8:
        x = ALIAS[cid]
        if x.get("deleted"):
            return None, True
        cid = x["to"]
        seen += 1
    return (cid if cid in CARDS else None), False


def fake_team(card):
    return CARD_TEAM.get(card)


def fake_lead(team):
    return LEADS.get(team)


class FakeRuntime:
    """假运行时：记录调用，返回可配置的 (状态码, 载荷)。"""

    def __init__(self):
        self.auto = []
        self.mention = []
        self.auto_reply = (202, {})
        self.mention_reply = (202, {})
        self.auto_exc = None

    def auto_run(self, task_id, card_id, key):
        self.auto.append((task_id, card_id, key))
        if self.auto_exc is not None:
            raise self.auto_exc
        return self.auto_reply

    def mention_run(self, task_id, cards, text):
        self.mention.append((task_id, list(cards), text))
        return self.mention_reply


class Base(unittest.TestCase):
    """公共夹具（本类本身不含测试方法）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.rt = FakeRuntime()
        bt.configure(directory=self.dir, resolver=fake_resolve, team_resolver=fake_team, lead_resolver=fake_lead)
        bt.auto_run_hook = self.rt.auto_run
        bt.mention_hook = self.rt.mention_run
        bt.background_runner = lambda fn, *a: fn(*a)       # 同步执行后台任务，便于断言
        self.addCleanup(self._reset)

    def _reset(self):
        bt.configure(directory=None, resolver=None, team_resolver=None, lead_resolver=None)
        bt.auto_run_hook = None
        bt.mention_hook = None
        bt.background_runner = None
        bt.publish_hook = None
        self.tmp.cleanup()

    def team_task(self, title="团队任务", **kw):
        body = {"title": title, "team_id": "T1", "kind": "task", "priority": "high"}
        body.update(kw)
        return bt.create(body)

    def system_notes(self, t):
        return [m["text"] for m in t["messages"] if m["by"] == "system"]


# ---------------------------------------------------------------------------
# P1 项目
# ---------------------------------------------------------------------------

class ProjectTest(Base):
    def test_create_list_update_archive(self):
        p = bt.create_project({"name": "并行项目", "teams": ["T1", "T1", "T2"], "desc": "说明"})
        self.assertTrue(p["id"].startswith("bp_") and len(p["id"]) == 15)
        self.assertEqual(p["teams"], ["T1", "T2"], "团队去重")
        self.assertFalse(p["archived"])
        self.assertEqual(p["counts"], {"backlog": 0, "todo": 0, "in_progress": 0, "in_review": 0, "done": 0, "blocked": 0})
        self.assertEqual([x["id"] for x in bt.list_projects()], [p["id"]])
        bt.update_project(p["id"], {"name": "改名", "archived": True})
        self.assertEqual(bt.list_projects(), [], "默认不含已归档")
        rows = bt.list_projects(include_archived=True)
        self.assertEqual([(x["name"], x["archived"]) for x in rows], [("改名", True)])

    def test_project_validation_and_permissions(self):
        for bad in ({"name": ""}, {"name": "x" * 41}, {"name": "ok", "desc": "y" * 301}, {"name": "ok", "teams": "T1"}):
            with self.assertRaises(bt.TaskError, msg=str(bad)):
                bt.create_project(bad)
        with self.assertRaises(bt.TaskError) as cm:
            bt.create_project({"name": "越权"}, actor="card-L1")
        self.assertEqual(cm.exception.status, 403)
        p = bt.create_project({"name": "P"})
        with self.assertRaises(bt.TaskError) as cm:
            bt.update_project(p["id"], {"name": "越权"}, actor="card-L1")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(bt.TaskError) as cm:
            bt.update_project("bp_nosuchproject", {"name": "无"})
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(bt.TaskError):
            bt.update_project(p["id"], {})

    def test_tasks_in_project_counts_filter_and_archive_guard(self):
        p = bt.create_project({"name": "P"})
        q = bt.create_project({"name": "Q"})
        t1 = self.team_task("归 P", project_id=p["id"])
        t2 = self.team_task("未归项目")
        self.assertEqual(t1["project_id"], p["id"])
        self.assertIsNone(t2["project_id"])
        self.assertEqual(bt.get_project(p["id"])["counts"]["todo"], 1)
        self.assertEqual([x["id"] for x in bt.list_tasks(project="none")], [t2["id"]])
        self.assertEqual([x["id"] for x in bt.list_tasks(project=p["id"])], [t1["id"]])
        self.assertEqual({x["id"] for x in bt.list_tasks()}, {t1["id"], t2["id"]}, "不带参数 = 全部（旧行为）")
        moved = bt.update(t2["id"], {"project_id": q["id"]})
        self.assertEqual(moved["project_id"], q["id"])
        moved = bt.update(t2["id"], {"project_id": None})
        self.assertIsNone(moved["project_id"])
        bt.update_project(q["id"], {"archived": True})
        with self.assertRaises(bt.TaskError):
            self.team_task("进已归档", project_id=q["id"])
        with self.assertRaises(bt.TaskError) as cm:
            self.team_task("项目不存在", project_id="bp_nosuchproject")
        self.assertEqual(cm.exception.status, 404)

    def test_task_view_has_new_fields(self):
        t = self.team_task()
        for k in ("project_id", "teams", "reviewer_card", "reviewer", "review"):
            self.assertIn(k, t)
        self.assertEqual(t["review"], {"round": 0, "verdict": None, "by": None, "at": None})


# ---------------------------------------------------------------------------
# 旧数据兼容 / 回放容错
# ---------------------------------------------------------------------------

class LegacyReplayTest(Base):
    def test_old_records_and_unknown_events(self):
        rows = [
            {"ev": "created", "id": "bt_L1", "at": "2026-11-01T10:00:00", "card_id": None, "team_id": "T1",
             "from": "user", "kind": "task", "title": "旧团队任务", "body": "", "priority": "normal", "due": None,
             "status": "pending"},
            {"ev": "created", "id": "bt_L2", "at": "2026-11-01T10:01:00", "card_id": "card-A", "team_id": None,
             "from": "user", "kind": "task", "title": "旧个人任务", "body": "", "priority": "normal", "due": None,
             "status": "in_progress"},
            {"ev": "message", "id": "bt_L1", "at": "2026-11-01T12:00:00", "by": "card-E", "text": "旧评论"},
            {"ev": "mystery", "id": "bt_L1", "at": "2026-11-01T12:01:00", "x": 1},
            {"ev": "project_updated", "id": "bp_missing0000", "at": "2026-11-01T12:02:00", "by": "user",
             "fields": {"name": "无主项目"}},
            {"ev": "project_created", "id": "bp_OKproject001", "at": "2026-11-02T09:00:00", "by": "user",
             "name": "新项目", "teams": ["T2"], "desc": ""},
            {"ev": "updated", "id": "bt_L1", "at": "2026-11-02T09:01:00", "by": "user",
             "fields": {"project_id": "bp_OKproject001", "reviewer_card": None}},
        ]
        with open(os.path.join(self.dir, "bot_tasks.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.write("[1, 2]\n")            # 非对象行：跳过
            f.write("{oops\n")             # 坏 JSON：跳过
        t1 = bt.get_task("bt_L1")
        self.assertEqual(t1["teams"], ["T1"])
        self.assertEqual(t1["project_id"], "bp_OKproject001", "新事件（updated 带 project_id）照常生效")
        self.assertIsNone(t1["reviewer_card"])
        self.assertEqual(t1["reviewer"], "card-L1", "没有指定审核人：主团队队长审")
        self.assertEqual(t1["review"], {"round": 0, "verdict": None, "by": None, "at": None})
        self.assertEqual(t1["status"], "todo", "pending 仍映射为 todo")
        self.assertEqual(t1["messages"][0]["kind"], "comment")
        t2 = bt.get_task("bt_L2")
        self.assertEqual(t2["teams"], [], "没有主团队的旧任务：teams 为空")
        self.assertIsNone(t2["project_id"])
        self.assertEqual(t2["reviewer"], "card-L1", "负责人所在团队的队长审")
        self.assertEqual([p["name"] for p in bt.list_projects()], ["新项目"])
        self.assertEqual(bt.list_projects()[0]["teams"], ["T2"])


# ---------------------------------------------------------------------------
# P2 协作团队与权限
# ---------------------------------------------------------------------------

class CollabPermissionTest(Base):
    def test_collab_team_members_can_claim_comment_and_see_unclaimed(self):
        t = self.team_task("协作", teams=["T2"])
        self.assertEqual(t["teams"], ["T1", "T2"])
        self.assertIn(t["id"], [x["id"] for x in bt.team_board("card-B")["unclaimed"]], "协作团队的待认领看得到")
        bt.comment(t["id"], "我来协作", "card-B")
        c = bt.claim(t["id"], "card-B")
        self.assertEqual(c["card_id"], "card-B")
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(t["id"], "外队", "card-X")
        self.assertEqual(cm.exception.status, 403)

    def test_assign_rules_follow_task_teams(self):
        t = self.team_task("协作分配", teams=["T2"])
        bt.assign(t["id"], "card-B", "card-R")            # T2 队长分给 T2 成员
        with self.assertRaises(bt.TaskError) as cm:
            bt.assign(t["id"], "card-X", "card-R")         # T3 不在任务团队里
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(bt.TaskError) as cm:
            bt.assign(t["id"], "card-B", "card-E")         # 成员不能分配
        self.assertEqual(cm.exception.status, 403)

    def test_comment_outsider_refused_for_personal_task(self):
        personal = bt.create({"title": "个人事"})
        with self.assertRaises(bt.TaskError):
            bt.comment(personal["id"], "插一句", "card-E")


# ---------------------------------------------------------------------------
# P2 审核人
# ---------------------------------------------------------------------------

class ReviewerFieldTest(Base):
    def test_reviewer_resolution(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        self.assertEqual(t["reviewer"], "card-L1", "默认：主团队队长")
        self.assertIsNone(t["reviewer_card"])
        lead_task = bt.assign(self.team_task("队长自己干")["id"], "card-L1", "user")
        self.assertIsNone(lead_task["reviewer"], "队长就是负责人：由用户审核")
        other = bt.update(t["id"], {"reviewer_card": "card-R"})
        self.assertEqual(other["reviewer_card"], "card-R")
        self.assertEqual(other["reviewer"], "card-R")
        cleared = bt.update(t["id"], {"reviewer_card": None})
        self.assertEqual(cleared["reviewer"], "card-L1")

    def test_reviewer_card_must_exist(self):
        with self.assertRaises(bt.TaskError):
            self.team_task("审核人已删", reviewer_card="card-D")
        with self.assertRaises(bt.TaskError):
            self.team_task("审核人不存在", reviewer_card="card-nobody")


# ---------------------------------------------------------------------------
# P3 分配后自动开工
# ---------------------------------------------------------------------------

class AutoRunTest(Base):
    def test_assign_triggers_runtime_with_idempotency_key(self):
        t = self.team_task()
        bt.assign(t["id"], "card-A", "user")
        self.assertEqual(len(self.rt.auto), 1)
        tid, card, key = self.rt.auto[0]
        self.assertEqual((tid, card), (t["id"], "card-A"))
        self.assertTrue(key.startswith("auto-%s-" % t["id"]))
        self.assertNotIn(":", key, "头部值不带冒号")
        self.assertEqual(self.system_notes(bt.get_task(t["id"])), [], "成功不写系统评论")

    def test_create_with_owner_triggers_only_for_task_kind(self):
        self.team_task("带负责人", card_id="card-A")
        self.assertEqual(len(self.rt.auto), 1)
        bt.create({"title": "留言", "kind": "message", "card_id": "card-A"})
        self.assertEqual(len(self.rt.auto), 1, "留言类不自动开工")

    def test_runtime_rejection_becomes_system_note(self):
        self.rt.auto_reply = (409, {"error": {"message": "任务状态不对"}})
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        self.assertEqual(t["card_id"], "card-A", "分配本身不受影响")
        self.assertEqual(t["status"], "todo")
        self.assertEqual(self.system_notes(bt.get_task(t["id"])), ["自动开工失败：任务状态不对"])

    def test_runtime_exception_is_swallowed_and_noted(self):
        self.rt.auto_exc = RuntimeError("boom")
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        self.assertEqual(t["card_id"], "card-A")
        self.assertEqual(self.system_notes(bt.get_task(t["id"])), ["自动开工失败：RuntimeError"])

    def test_switch_off_or_no_hook_does_nothing(self):
        bt.set_auto_run(False)
        self.assertFalse(bt.auto_run_enabled())
        bt.assign(self.team_task()["id"], "card-A", "user")
        self.assertEqual(self.rt.auto, [])
        bt.set_auto_run(True)
        bt.set_inject(False)
        self.assertTrue(bt.auto_run_enabled(), "写 inject 不覆盖 auto_run")
        self.assertFalse(bt.inject_enabled())
        bt.set_inject(True)
        bt.auto_run_hook = None
        bt.assign(self.team_task("无运行时")["id"], "card-A", "user")
        self.assertEqual(len(self.rt.auto), 0)

    def test_real_background_thread_path(self):
        bt.background_runner = None                        # 用真正的守护线程
        bt.assign(self.team_task()["id"], "card-A", "user")
        deadline = time.time() + 3
        while not self.rt.auto and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.rt.auto), 1)

    def test_default_runtime_call_shape(self):
        with patch("bot_runtime_pass.call", return_value=(202, {})) as m:
            status, _ = bt.runtime_auto_run("bt_abc123", "card-A", "auto-k1")
        self.assertEqual(status, 202)
        args, kwargs = m.call_args
        self.assertEqual(args[:2], ("POST", "/bots/card-A/tasks/bt_abc123/run"))
        self.assertEqual(args[2], {"expected_state": "todo"})
        self.assertEqual(kwargs["headers"], {"Idempotency-Key": "auto-k1"})


# ---------------------------------------------------------------------------
# P4 评论（kind / by_card）、@ 通知
# ---------------------------------------------------------------------------

class CommentTest(Base):
    def test_runtime_writes_report_on_behalf_of_card(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        c = bt.comment(t["id"], "做完了", "user", mentions=["card-L1"], kind="report", by_card="card-A")
        last = c["messages"][-1]
        self.assertEqual((last["kind"], last["by"], last["mentions"]), ("report", "card-A", ["card-L1"]))
        self.assertEqual(self.rt.mention, [], "代写的评论不触发 @ 通知")

    def test_kind_rules(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(t["id"], "汇报", "user", kind="report")
        self.assertEqual(cm.exception.status, 403, "非运行时不能写汇报")
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(t["id"], "汇报", "card-A", kind="report")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(t["id"], "乱写", "user", kind="foo", by_card="card-A")
        self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(t["id"], "代写", "card-A", by_card="card-A")
        self.assertEqual(cm.exception.status, 403, "只有运行时（管理员 Key）能代写")
        with self.assertRaises(bt.TaskError):
            bt.comment(t["id"], "@ 字符串", "user", mentions="card-E")

    def test_user_mentions_call_runtime_and_failure_is_noted(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        bt.comment(t["id"], "@E 看一下", "user", mentions=["card-E"])
        self.assertEqual(self.rt.mention, [(t["id"], ["card-E"], "@E 看一下")])
        self.rt.mention_reply = (502, {"error": {"message": "运行时不可达"}})
        bt.comment(t["id"], "再 @ 一次", "user", mentions=["card-E"])
        self.assertIn("@ 通知运行时失败：运行时不可达", self.system_notes(bt.get_task(t["id"])))

    def test_mentions_without_hook_are_plain_comments(self):
        bt.mention_hook = None
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        c = bt.comment(t["id"], "@E", "user", mentions=["card-E"])
        self.assertEqual(c["messages"][-1]["mentions"], ["card-E"])
        self.assertEqual(self.rt.mention, [])


# ---------------------------------------------------------------------------
# P4 /review：唯一把非管理员任务标 done 的路径
# ---------------------------------------------------------------------------

class ReviewTest(Base):
    def _in_review(self, t_id, by="card-A"):
        bt.set_status(t_id, "in_progress", by)
        bt.set_status(t_id, "in_review", by)

    def test_approve_marks_done_and_writes_review_comment(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        self._in_review(t["id"])
        r = bt.review(t["id"], "card-L1", "approve", "通过，数据核对无误")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["review"]["round"], 1)
        self.assertEqual(r["review"]["verdict"], "approve")
        self.assertEqual(r["review"]["by"], "card-L1")
        last = r["messages"][-1]
        self.assertEqual((last["kind"], last["by"], last["mentions"]), ("review", "card-L1", ["card-A"]))
        self.assertEqual(last["text"], "通过，数据核对无误")

    def test_rework_then_third_round_blocks(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        for n in (1, 2):
            self._in_review(t["id"])
            r = bt.review(t["id"], "card-L1", "rework", "第%d轮：补数据" % n)
            self.assertEqual(r["status"], "in_progress")
            self.assertEqual(r["review"]["round"], n)
        self._in_review(t["id"])
        r = bt.review(t["id"], "card-L1", "rework", "第三轮")
        self.assertEqual(r["status"], "blocked")
        self.assertEqual(r["reason"], "审核三轮未通过")
        self.assertEqual(r["review"]["round"], 3)

    def test_who_can_review(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        self._in_review(t["id"])
        with self.assertRaises(bt.TaskError) as cm:
            bt.review(t["id"], "card-A", "approve", "自己审自己")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(bt.TaskError) as cm:
            bt.review(t["id"], "card-E", "approve", "不是审核人")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(bt.TaskError) as cm:
            bt.review(t["id"], "card-X", "approve", "外队")
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(bt.get_task(t["id"])["status"], "in_review", "被拒绝的审核不改任务")

    def test_state_and_input_checks(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        with self.assertRaises(bt.TaskError) as cm:
            bt.review(t["id"], "card-L1", "approve", "还没送审")
        self.assertEqual(cm.exception.status, 409)
        self._in_review(t["id"])
        with self.assertRaises(bt.TaskError):
            bt.review(t["id"], "card-L1", "maybe", "x")
        with self.assertRaises(bt.TaskError):
            bt.review(t["id"], "card-L1", "approve", "   ")
        with self.assertRaises(bt.TaskError):
            bt.review("bt_nosuchtask00", "card-L1", "approve", "x")

    def test_lead_own_task_has_no_reviewer(self):
        t = bt.assign(self.team_task()["id"], "card-L1", "user")
        self._in_review(t["id"], by="card-L1")
        with self.assertRaises(bt.TaskError):
            bt.review(t["id"], "card-L1", "approve", "自审")
        self.assertEqual(bt.get_task(t["id"])["status"], "in_review", "留给用户")


# ---------------------------------------------------------------------------
# 事件钩子：项目事件不能让 event_bus.task_hook 出错
# ---------------------------------------------------------------------------

class EventHookTest(Base):
    def setUp(self):
        super().setUp()
        bt.publish_hook = eb.task_hook
        self.addCleanup(eb._reset_for_tests)

    def test_task_hook_ignores_project_events(self):
        self.assertIsNone(eb.task_hook({"ev": "project_created", "id": "bp_x", "name": "P"}))
        self.assertIsNone(eb.task_hook({"ev": "project_updated", "id": "bp_x", "fields": {"name": "Q"}}))

    def test_writes_with_hook_installed_still_work(self):
        p = bt.create_project({"name": "P"})
        t = self.team_task("带钩子", project_id=p["id"])
        bt.assign(t["id"], "card-A", "user")
        bt.comment(t["id"], "评论", "card-A")
        bt.update_project(p["id"], {"name": "P2"})
        self.assertEqual(bt.get_project(p["id"])["name"], "P2")
        self.assertEqual(bt.get_task(t["id"])["card_id"], "card-A")


# ---------------------------------------------------------------------------
# 网关路由（直接调用处理方法，不起 socket）
# ---------------------------------------------------------------------------

class _Stub(gp.ProxyHandler):
    def __init__(self, path, body=None):
        self.path = path
        self.headers = {}
        self.sent = []
        self._payload = body or {}

    def _json_body(self, max_bytes=1024 * 1024):
        return json.loads(json.dumps(self._payload))

    def _send_json(self, code, obj):
        self.sent.append((code, obj))


class _Dispatch(gp.ProxyHandler):
    def __init__(self, path):
        self.path = path
        self.headers = {}
        self.calls = []

    def _local(self, fn, *args):
        self.calls.append((fn.__name__, args))
        return "ok"


class RouteTest(Base):
    def test_list_project_filter_and_single_get(self):
        p = bt.create_project({"name": "路由项目"})
        t1 = self.team_task("在项目里", project_id=p["id"])
        t2 = self.team_task("不在项目里")
        h = _Stub("/api/bot-tasks?project=none")
        h._bot_tasks("GET")
        code, body = h.sent[-1]
        self.assertEqual(code, 200)
        self.assertEqual([x["id"] for x in body["tasks"]], [t2["id"]])
        self.assertIn("auto_run", body)
        h = _Stub("/api/bot-tasks?project=%s" % p["id"])
        h._bot_tasks("GET")
        self.assertEqual([x["id"] for x in h.sent[-1][1]["tasks"]], [t1["id"]])
        h = _Stub("/api/bot-tasks/%s" % t1["id"])
        h._bot_tasks("GET")
        self.assertEqual(h.sent[-1][0], 200)
        self.assertEqual(h.sent[-1][1]["id"], t1["id"])
        h = _Stub("/api/bot-tasks/bt_nosuchtask00")
        h._bot_tasks("GET")
        self.assertEqual(h.sent[-1][0], 404)

    def test_config_patch_only_changes_given_keys(self):
        h = _Stub("/api/bot-tasks/config", {"auto_run": False})
        h._bot_tasks("PATCH")
        self.assertEqual(h.sent[-1][1], {"inject": True, "auto_run": False})
        h = _Stub("/api/bot-tasks/config", {"inject": False})
        h._bot_tasks("PATCH")
        self.assertEqual(h.sent[-1][1], {"inject": False, "auto_run": False})

    def test_comment_review_routes(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        h = _Stub("/api/bot-tasks/%s/comments" % t["id"],
                  {"text": "做完了", "by_card": "card-A", "kind": "report", "mentions": ["card-L1"]})
        h._bot_tasks("POST")
        self.assertEqual(h.sent[-1][0], 201)
        self.assertEqual(h.sent[-1][1]["messages"][-1]["kind"], "report")
        bt.set_status(t["id"], "in_progress", "card-A")
        bt.set_status(t["id"], "in_review", "card-A")
        h = _Stub("/api/bot-tasks/%s/review" % t["id"], {"by_card": "card-L1", "verdict": "approve", "comment": "ok"})
        h._bot_tasks("POST")
        self.assertEqual(h.sent[-1][0], 200)
        self.assertEqual(h.sent[-1][1]["status"], "done", "approve 是 /review 写 done 的唯一路径")
        self.assertEqual(h.sent[-1][1]["review"]["round"], 1)

    def test_review_route_maps_conflict(self):
        t = bt.assign(self.team_task()["id"], "card-A", "user")
        h = _Stub("/api/bot-tasks/%s/review" % t["id"], {"by_card": "card-L1", "verdict": "approve", "comment": "早了"})
        h._bot_tasks("POST")
        self.assertEqual(h.sent[-1][0], 409)
        self.assertIn("error", h.sent[-1][1])

    def test_projects_routes(self):
        h = _Stub("/api/bot-projects", {"name": "路由新建"})
        h._bot_projects("POST")
        self.assertEqual(h.sent[-1][0], 201)
        pid = h.sent[-1][1]["id"]
        h = _Stub("/api/bot-projects")
        h._bot_projects("GET")
        self.assertEqual([x["id"] for x in h.sent[-1][1]["projects"]], [pid])
        h = _Stub("/api/bot-projects/%s" % pid, {"archived": True})
        h._bot_projects("PATCH")
        self.assertEqual(h.sent[-1][1]["archived"], True)
        h = _Stub("/api/bot-projects?archived=1")
        h._bot_projects("GET")
        self.assertEqual(len(h.sent[-1][1]["projects"]), 1)
        h = _Stub("/api/bot-projects", {"name": ""})
        h._bot_projects("POST")
        self.assertEqual(h.sent[-1][0], 400)

    def test_dispatch_reaches_new_routes(self):
        h = _Dispatch("/api/bot-projects")
        gp.ProxyHandler.do_GET(h)
        self.assertEqual(h.calls[-1][0], "_bot_projects")
        h = _Dispatch("/api/bot-projects")
        gp.ProxyHandler.do_POST(h)
        self.assertEqual(h.calls[-1][0], "_bot_projects")
        h = _Dispatch("/api/bot-projects/bp_abc")
        gp.ProxyHandler.do_PATCH(h)
        self.assertEqual(h.calls[-1][0], "_bot_projects")
        h = _Dispatch("/api/bot-tasks/bt_abc/review")
        gp.ProxyHandler.do_POST(h)
        self.assertEqual(h.calls[-1][0], "_bot_tasks")


if __name__ == "__main__":
    unittest.main()
