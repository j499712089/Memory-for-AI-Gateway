# -*- coding: utf-8 -*-
"""
离线验证 005 Q8：知识卡质量评分 score_card 与提炼提示词的字段兼容性。
不调用任何 LLM，不写任何文件。运行：python tests/verify_card_quality.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PROXY = os.path.join(os.path.dirname(HERE), "proxy")
if PROXY not in sys.path:
    sys.path.insert(0, PROXY)

import card_quality as cq  # noqa: E402

GOOD = {
    "title": "Worker 租约 30s、轮询 500ms，超时后任务回队",
    "kind": "procedure",
    "content": ("Worker 领取任务后持有 30 秒租约；租约到期未完成则任务回队重新分派。"
                "因为轮询过快会压垮 SQLite，所以每 500 毫秒轮询一次。"
                "调整：改 worker.toml 中 lease_seconds=30、poll_ms=500。"),
}
LOGBOOK = {
    "title": "关于 Worker 超时的讨论",
    "kind": "fact",
    "content": "用户问 Worker 超时怎么办，助手回答可以把超时调到 90 秒，然后用户说好的，接着助手又解释了一遍。",
}
FRAGMENT = {"title": "好的记住了", "kind": "fact", "content": "好的，记住了。"}
DANGLING = {"title": "这种做法的注意事项", "kind": "lesson", "content": "如上所述，这个做法同样适用于那个场景，需要注意。"}
COPY = {
    "title": "会话 · 帮我看下这个报错",
    "kind": "lesson",
    "content": "# 报错信息\n```\nTraceback (most recent call last):\n  File \"app.py\", line 12\n```\n"
               "用户：帮我看下\n助手：好的\n用户：又报错了\n助手：再试一次",
}
EMPTY = {"title": "x", "kind": "fact", "content": ""}
PREF = {"title": "用户偏好：回答用中文，代码注释用中文", "kind": "preference",
        "content": "用户希望所有回答和代码注释都用中文，英文术语保留原文。"}
LONG_RAW = {"title": "第三章 原文", "kind": "fact",
            "content": "\n".join(["# 第三章", "这一章讲的是很长的原文内容，" * 3, "正文段落继续展开叙述。"] * 8)}


class ScoreCardTests(unittest.TestCase):
    def test_ordering(self):
        s = {k: cq.score_card(v)["score"] for k, v in
             {"good": GOOD, "logbook": LOGBOOK, "fragment": FRAGMENT,
              "dangling": DANGLING, "copy": COPY, "empty": EMPTY}.items()}
        self.assertGreaterEqual(s["good"], 70, s)
        self.assertGreater(s["good"], max(s["logbook"], s["fragment"], s["dangling"], s["copy"]), s)
        self.assertLess(s["logbook"], cq.LOW_LINE, s)
        self.assertLess(s["fragment"], cq.LOW_LINE, s)
        self.assertLess(s["dangling"], cq.LOW_LINE, s)
        self.assertLess(s["copy"], cq.LOW_LINE, s)
        self.assertEqual(s["empty"], 0.0)

    def test_tags_match_defects(self):
        self.assertIn("logbook", cq.score_card(LOGBOOK)["tags"])
        self.assertIn("dialog_ref", cq.score_card(LOGBOOK)["tags"])
        self.assertIn("fragment", cq.score_card(FRAGMENT)["tags"])
        self.assertIn("dangling", cq.score_card(DANGLING)["tags"])
        self.assertIn("copy", cq.score_card(COPY)["tags"])
        self.assertIn("too_long", cq.score_card(LONG_RAW)["tags"])
        self.assertIn("density_low", cq.score_card(FRAGMENT)["tags"])

    def test_good_card_has_few_reasons(self):
        r = cq.score_card(GOOD)
        self.assertNotIn("dangling", r["tags"])
        self.assertNotIn("logbook", r["tags"])
        self.assertNotIn("copy", r["tags"])
        self.assertNotIn("no_action", r["tags"])
        self.assertNotIn("no_reason", r["tags"])

    def test_preference_not_penalized_for_missing_steps(self):
        r = cq.score_card(PREF)
        self.assertGreaterEqual(r["score"], 60, r)
        self.assertNotIn("no_action", r["tags"])
        self.assertNotIn("no_reason", r["tags"])

    def test_dimensions_sum_to_total_or_less(self):
        for card in (GOOD, LOGBOOK, FRAGMENT, DANGLING, COPY, PREF):
            r = cq.score_card(card)
            self.assertLessEqual(r["score"], 100.0)
            self.assertGreaterEqual(r["score"], 0.0)
            self.assertLessEqual(sum(r["dims"].values()), 100.0 + 0.6)
            self.assertEqual(set(r["dims"]), set(cq._DIM_MAX))

    def test_reasons_are_chinese_strings(self):
        r = cq.score_card(COPY)
        self.assertTrue(r["reasons"])
        for line in r["reasons"]:
            self.assertIsInstance(line, str)
            self.assertTrue(line)

    def test_empty_and_none_inputs(self):
        self.assertEqual(cq.score_card({})["score"], 0.0)
        self.assertEqual(cq.score_card(None)["score"], 0.0)


class PromptCompatTests(unittest.TestCase):
    """提炼提示词的字段说明必须与 memory_vector.distill_llm / _json_items 的解析保持兼容。"""
    REQUIRED = ["kind", "title", "content", "keywords", "owner", "[]", "card:<编号>"]

    def test_candidate_prompt_has_all_fields(self):
        for key in self.REQUIRED:
            self.assertIn(key, cq.NEW_CONV_SYSTEM, key)
        for kind in ("fact", "decision", "lesson", "procedure", "constraint", "preference"):
            self.assertIn(kind, cq.NEW_CONV_SYSTEM)

    def test_live_prompt_has_all_fields(self):
        import memory_vector as mv
        for key in self.REQUIRED:
            self.assertIn(key, mv._LLM_CONV_SYSTEM, key)

    def test_distill_parses_candidate_output(self):
        import memory_vector as mv
        orig_chat, orig_sys = mv.chat, mv._LLM_CONV_SYSTEM
        canned = ('[{"kind":"procedure","title":"Worker 租约 30s",'
                  '"content":"Worker 持有 30 秒租约，到期未完成则回队。因为轮询过快会压垮 SQLite。",'
                  '"keywords":["Worker","租约","SQLite"],"owner":"public"}]')
        seen = {}

        def fake_chat(channel, messages, max_tokens=1200, timeout=None, info=None):
            seen["system"] = messages[0]["content"]
            return canned
        mv.chat = fake_chat
        mv._LLM_CONV_SYSTEM = cq.NEW_CONV_SYSTEM
        try:
            src = {"layer": "conv", "title": "会话 · 测试", "modified": "2026-11-14", "body": "用户：x\n助手：y",
                   "source_id": "conv:test", "team_id": None, "card_id": None}
            out = mv.distill_llm(src, {"name": "fake"}, roster=None)
        finally:
            mv.chat, mv._LLM_CONV_SYSTEM = orig_chat, orig_sys
        self.assertEqual(len(out), 1)
        e = out[0]
        self.assertEqual(e["kind"], "procedure")
        self.assertEqual(e["title"], "Worker 租约 30s")
        self.assertTrue(e["content"])
        self.assertEqual(e["keywords"], ["Worker", "租约", "SQLite"])
        self.assertIn("owner", cq.NEW_CONV_SYSTEM)
        self.assertIn("owner", seen.get("system", ""))

    def test_empty_array_is_valid_output(self):
        import memory_vector as mv
        self.assertEqual(mv._json_items("[]"), [])
        orig_chat, orig_sys = mv.chat, mv._LLM_CONV_SYSTEM
        mv.chat = lambda *a, **k: "[]"
        mv._LLM_CONV_SYSTEM = cq.NEW_CONV_SYSTEM
        try:
            out = mv.distill_llm({"layer": "conv", "title": "t", "modified": "", "body": "b", "source_id": "s",
                                  "team_id": None, "card_id": None}, {"name": "fake"}, roster=None)
        finally:
            mv.chat, mv._LLM_CONV_SYSTEM = orig_chat, orig_sys
        self.assertEqual(out, [])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    res = unittest.TextTestRunner(verbosity=1).run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
