"""团队任务看板回归：全部在临时目录里跑，用合成身份卡与合成团队，不碰真实记忆库与真实身份卡。

运行：python -m unittest test_bot_tasks  （cwd = F:\\memory_console\\proxy）
权限矩阵：管理员(user) / 队长 / 本队成员 / 外队成员 × 认领、分配、改状态、评论。
"""
import json
import os
import tempfile
import unittest

import bot_tasks as bt

# 合成世界：T1 队长 card-L1；成员 card-A、card-E；外队 card-B；合并卡 card-C -> card-A；已删除 card-D。
ALIAS = {"card-C": {"to": "card-A"}, "card-D": {"to": None, "deleted": True}}
CARDS = {"card-L1", "card-A", "card-B", "card-E"}
CARD_TEAM = {"card-L1": "T1", "card-A": "T1", "card-E": "T1", "card-B": "T2"}
LEADS = {"T1": "card-L1"}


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


class TeamTaskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        bt.configure(directory=self.dir, resolver=fake_resolve, team_resolver=fake_team, lead_resolver=fake_lead)

    def tearDown(self):
        bt.configure(directory=None, resolver=None, team_resolver=None, lead_resolver=None)
        self.tmp.cleanup()

    def _audit_rows(self):
        with open(os.path.join(self.dir, "bot_tasks_audit.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def _team_task(self, title="团队任务", **kw):
        body = {"title": title, "team_id": "T1", "priority": "high"}
        body.update(kw)
        return bt.create(body)

    # --- 建 / 认领 / 分配 -------------------------------------------------
    def test_admin_creates_unclaimed_team_task_shown_as_pending_claim(self):
        t = self._team_task()
        self.assertEqual(t["status"], "todo")
        self.assertIsNone(t["card_id"])
        self.assertTrue(t["unclaimed"], "无负责人的团队任务显示为待认领")
        self.assertEqual(t["team_id"], "T1")
        board = bt.team_board("card-E")
        self.assertIn(t["id"], [x["id"] for x in board["unclaimed"]])
        self.assertEqual(bt.team_board("card-B")["unclaimed"], [], "外队看不到本队待认领")

    def test_backlog_when_no_team_and_no_owner(self):
        t = bt.create({"title": "先规划"})
        self.assertEqual(t["status"], "backlog")
        self.assertEqual(bt.pending_for("card-A"), [])

    def test_member_claims_and_outsider_is_refused(self):
        t = self._team_task()
        c = bt.claim(t["id"], "card-E")
        self.assertEqual(c["card_id"], "card-E")
        self.assertEqual(c["status"], "in_progress")
        t2 = self._team_task("另一个")
        with self.assertRaises(bt.TaskError) as cm:
            bt.claim(t2["id"], "card-B")
        self.assertEqual(cm.exception.status, 403)
        self.assertFalse(bt.get_task(t2["id"])["card_id"])
        with self.assertRaises(bt.TaskError) as cm:
            bt.claim(c["id"], "card-A")
        self.assertEqual(cm.exception.status, 409, "已有负责人不能再认领")
        with self.assertRaises(bt.TaskError) as cm:
            bt.claim(t2["id"], "user")
        self.assertEqual(cm.exception.status, 403, "管理员认领要走分配")
        denied = [r for r in self._audit_rows() if r["action"] == "claim" and not r["ok"]]
        self.assertEqual(len(denied), 3, "两次外队/重复认领 + 管理员认领都审计为拒绝")

    def test_lead_assigns_member_only_and_member_cannot_assign(self):
        t = self._team_task()
        a = bt.assign(t["id"], "card-A", "card-L1")
        self.assertEqual(a["card_id"], "card-A")
        with self.assertRaises(bt.TaskError) as cm:
            bt.assign(t["id"], "card-B", "card-L1")
        self.assertEqual(cm.exception.status, 403, "队长不能分给外队")
        with self.assertRaises(bt.TaskError) as cm:
            bt.assign(t["id"], "card-E", "card-A")
        self.assertEqual(cm.exception.status, 403, "成员不能分配")
        ok = bt.assign(t["id"], "card-E", "user")
        self.assertEqual(ok["card_id"], "card-E", "管理员可以分配")

    # --- 改状态 / 评论 ---------------------------------------------------
    def test_status_only_assignee_lead_or_admin(self):
        t = bt.assign(self._team_task()["id"], "card-A", "user")
        bt.set_status(t["id"], "in_progress", "card-A")
        bt.set_status(t["id"], "in_review", "card-A")
        with self.assertRaises(bt.TaskError) as cm:
            bt.set_status(t["id"], "done", "card-E")
        self.assertEqual(cm.exception.status, 403, "本队成员但不是负责人，不能改")
        with self.assertRaises(bt.TaskError):
            bt.set_status(t["id"], "done", "card-B")
        bt.set_status(t["id"], "done", "card-L1")
        bt.set_status(t["id"], "in_review", "user")
        b = bt.set_status(t["id"], "blocked", "card-A", note="等设计稿")
        self.assertEqual(b["status"], "blocked")
        self.assertEqual(b["reason"], "等设计稿")

    def test_comment_rules_and_mentions(self):
        t = bt.assign(self._team_task()["id"], "card-A", "user")
        c = bt.comment(t["id"], "我先看看", "card-E", mentions=["card-L1"])
        self.assertEqual(c["messages"][-1]["mentions"], ["card-L1"])
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(t["id"], "外人", "card-B")
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(bt.TaskError):
            bt.comment(t["id"], "@已删卡", "card-E", mentions=["card-D"])
        personal = bt.create({"title": "个人事"})
        with self.assertRaises(bt.TaskError) as cm:
            bt.comment(personal["id"], "插一句", "card-E")
        self.assertEqual(cm.exception.status, 403, "无团队的个人任务，团队成员也不能评论")
        bt.comment(personal["id"], "管理员留言", "user")

    def test_non_admin_cannot_create(self):
        with self.assertRaises(bt.TaskError) as cm:
            bt.create({"title": "越权"}, actor="card-L1")
        self.assertEqual(cm.exception.status, 403)

    # --- 旧数据兼容 -------------------------------------------------------
    def test_legacy_records_map_to_new_statuses(self):
        rows = [
            {"ev": "created", "id": "bt_old1", "at": "2026-11-01T10:00:00", "card_id": "card-A", "from": "user",
             "kind": "task", "title": "旧待办", "body": "", "priority": "normal", "due": None, "status": "pending"},
            {"ev": "created", "id": "bt_old2", "at": "2026-11-01T10:01:00", "card_id": "card-A", "from": "user",
             "kind": "task", "title": "旧进行", "body": "", "priority": "normal", "due": None, "status": "in_progress"},
            {"ev": "created", "id": "bt_old3", "at": "2026-11-01T10:02:00", "card_id": "card-A", "from": "user",
             "kind": "task", "title": "旧完成", "body": "", "priority": "normal", "due": None, "status": "pending"},
            {"ev": "updated", "id": "bt_old3", "at": "2026-11-01T11:00:00", "status": "done"},
            {"ev": "created", "id": "bt_old4", "at": "2026-11-01T10:03:00", "card_id": "card-A", "from": "user",
             "kind": "task", "title": "旧拒绝", "body": "", "priority": "normal", "due": None, "status": "rejected"},
            {"ev": "created", "id": "bt_old5", "at": "2026-11-01T10:04:00", "card_id": "card-A", "from": "card-B",
             "kind": "message", "title": "旧留言", "body": "", "priority": "normal", "due": None, "status": "pending"},
            {"ev": "message", "id": "bt_old1", "at": "2026-11-01T12:00:00", "by": "card-B", "text": "旧回复"},
        ]
        with open(os.path.join(self.dir, "bot_tasks.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        got = {t["id"]: t for t in bt.list_tasks(include_cancelled=True)}
        self.assertEqual(got["bt_old1"]["status"], "todo", "pending -> todo（负责人已定）")
        self.assertEqual(got["bt_old1"]["card_id"], "card-A")
        self.assertEqual(got["bt_old1"]["messages"][0]["text"], "旧回复", "message 变成评论")
        self.assertEqual(got["bt_old2"]["status"], "in_progress")
        self.assertEqual(got["bt_old3"]["status"], "done", "updated 的旧 status 映射")
        self.assertEqual(got["bt_old4"]["status"], "blocked")
        self.assertEqual(got["bt_old4"]["reason"], "旧版：已拒绝")
        self.assertEqual(got["bt_old5"]["kind"], "message")
        mapping = {k: got[k]["status"] for k in ("bt_old1", "bt_old2", "bt_old3", "bt_old4")}
        with open(os.path.join(self.dir, "legacy-mapping.json"), "w", encoding="utf-8") as f:
            json.dump(mapping, f, ensure_ascii=False)

    # --- 审计 -----------------------------------------------------------
    def test_audit_has_denials_and_no_body_or_title(self):
        secret_title, secret_body, secret_note = "机密标题XYZ", "机密正文QWE", "机密评论ASD"
        t = self._team_task(secret_title, body=secret_body)
        bt.claim(t["id"], "card-E")
        with self.assertRaises(bt.TaskError):
            bt.set_status(t["id"], "done", "card-B")
        bt.comment(t["id"], secret_note, "card-E")
        rows = self._audit_rows()
        self.assertTrue(any(r["action"] == "status" and not r["ok"] for r in rows))
        with open(os.path.join(self.dir, "bot_tasks_audit.jsonl"), encoding="utf-8") as f:
            raw = f.read()
        for s in (secret_title, secret_body, secret_note):
            self.assertNotIn(s, raw)

    # --- 注入 -----------------------------------------------------------
    def test_injection_own_and_team_unclaimed_capped_and_no_outsiders(self):
        for i in range(10):
            bt.assign(self._team_task("负责%d" % i, body="很长的说明" * 30)["id"], "card-A", "user")
        bt.create({"title": "外队待认领", "team_id": "T2"})
        bt.create({"title": "本队待认领", "team_id": "T1", "body": "x"})
        text = bt.inject_block("card-A")
        self.assertTrue(text)
        self.assertLessEqual(len(text), bt.INJECT_MAX)
        self.assertNotIn("外队待认领", text)
        self.assertIn("待认领", text, "本队待认领的也会送达")
        self.assertIn("你的待办", text)
        self.assertEqual(bt.inject_block(None), "")
        bt.set_inject(False)
        self.assertEqual(bt.inject_block("card-A"), "")
        bt.set_inject(True)

    # --- 代理工具：权限按调用者身份卡 ----------------------------------------
    def test_agent_tools_follow_caller_permissions(self):
        import agent_tools as at
        real_log = at._log
        at._log = lambda entry: None
        self.addCleanup(lambda: setattr(at, "_log", real_log))
        t = self._team_task("工具测试")
        lead = {"card_id": "card-L1", "team_id": "T1", "id": "k1"}
        member = {"card_id": "card-E", "team_id": "T1", "id": "k2"}
        outsider = {"card_id": "card-B", "team_id": "T2", "id": "k3"}
        out, err = at.call(member, "team_tasks", {})
        self.assertFalse(err)
        self.assertIn(t["id"], [x["id"] for x in out["unclaimed"]])
        out, err = at.call(outsider, "team_tasks", {})
        self.assertFalse(err, "外队成员看自己队的看板")
        self.assertEqual(out["team_id"], "T2")
        self.assertNotIn(t["id"], [x["id"] for x in out["unclaimed"] + out["active"]], "外队看不到本队任务")
        out, err = at.call(member, "assign_task", {"id": t["id"], "card_id": "card-A"})
        self.assertTrue(err, "成员不能分配")
        out, err = at.call(lead, "assign_task", {"id": t["id"], "card_id": "card-E"})
        self.assertFalse(err)
        out, err = at.call(outsider, "claim_task", {"id": t["id"]})
        self.assertTrue(err)
        out, err = at.call(member, "claim_task", {"id": t["id"]})
        self.assertTrue(err, "已分配给别人，不能再认领")
        out, err = at.call(member, "update_task", {"id": t["id"], "status": "in_progress", "note": "开工"})
        self.assertFalse(err)
        out, err = at.call(lead, "update_task", {"id": t["id"], "status": "blocked", "note": "等权限"})
        self.assertFalse(err, "队长可以改状态")
        out, err = at.call(outsider, "comment_task", {"id": t["id"], "text": "插话"})
        self.assertTrue(err)
        out, err = at.call(member, "comment_task", {"id": t["id"], "text": "我来", "mentions": ["card-L1"]})
        self.assertFalse(err)
        nocard = {"card_id": None, "team_id": "T1", "id": "k4"}
        out, err = at.call(nocard, "team_tasks", {})
        self.assertTrue(err)


class LegacyStatusMapTest(unittest.TestCase):
    """旧映射常量与新状态表保持一致（防止改了一边忘了另一边）。"""

    def test_status_table(self):
        self.assertEqual(set(bt.STATUSES), {"backlog", "todo", "in_progress", "in_review", "done", "blocked"})
        self.assertEqual(bt.LEGACY_STATUS["rejected"], "blocked")
        self.assertTrue(set(bt.OPEN_STATUSES) <= set(bt.STATUSES))


if __name__ == "__main__":
    unittest.main()
