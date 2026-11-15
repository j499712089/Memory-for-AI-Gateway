# -*- coding: utf-8 -*-
"""管线销账器单测（004-pipeline-backlog T1）。
合成数据：临时目录里用 gateway\\schema\\schema.sql 建临时库；日志写临时目录；从不打开 F:\\memory_plus\\.runtime 下的库，
也不写 F:\\memory_console\\run\\logs。不起任何服务、不发 HTTP。

运行（cwd = F:\\memory_console\\proxy）：
  python -m pytest test_job_reconciler.py -q
"""
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import job_reconciler as jr  # noqa: E402
import memory_constellation as mc  # noqa: E402

NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)
OLD = "2026-11-11T12:00:00.000Z"          # 48 小时前，超过 24 小时
FRESH = "2026-11-13T10:00:00.000Z"        # 2 小时前，不足 24 小时
REPLAYED_AT = "2026-11-10T08:00:00.123456Z"
OLD7 = "2026-11-11T12:00:00.7961058Z"       # 7 位小数，超过 24 小时
FRESH7 = "2026-11-13T11:00:00.1234567Z"    # 7 位小数，不足 24 小时
EXACT_CUT = "2026-11-12T12:00:00.000000Z"  # 恰好 24 小时：不退役
ODD = "not a time"
REPLAYED7 = "2026-11-10T08:00:00.1234567Z"
SCHEMA = os.path.join(mc.MEMORY_ROOT, "gateway", "schema", "schema.sql")
QUEUES_OTHER_SQL = "SELECT * FROM jobs WHERE queue NOT IN ('buffer_replay','git_commit') ORDER BY id"


def make_db(path):
    """用网关的 schema.sql 整体建临时库（只读使用 schema 文件）。"""
    with open(SCHEMA, encoding="utf-8") as f:
        ddl = f.read()
    con = sqlite3.connect(path)
    try:
        con.executescript(ddl)
        con.commit()
    finally:
        con.close()


def add_buffer(con, bid, status, replayed_at=None):
    con.execute("INSERT INTO local_buffer(id, payload_json, status, file_path, sha256, created_at, replayed_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (bid, '{"event":"e"}', status, "buf/%s.json" % bid, "0" * 64, OLD, replayed_at))


def add_job(con, jid, queue, created, status="pending", buffer_id=None, lease=None, payload=None):
    if payload is None:
        payload = json.dumps({"buffer_id": buffer_id, "request_id": "r-" + jid} if buffer_id else {"x": jid})
    con.execute("INSERT INTO jobs(id, queue, payload_json, status, lease_token, partition_key, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (jid, queue, payload, status, lease, "p-" + jid, created))


def snap(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def job_row(path, jid):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        r = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        return dict(r) if r else None
    finally:
        con.close()


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "gw.db")
        self.log = os.path.join(self.tmp.name, "logs", "job-reconcile.jsonl")
        make_db(self.db)

    def run_once(self, **kw):
        return jr.reconcile_once(db_path=self.db, now=NOW, log_path=self.log, **kw)

    def seed(self):
        con = sqlite3.connect(self.db)
        try:
            add_buffer(con, "b_rep", "replayed", REPLAYED_AT)
            add_buffer(con, "b_rep_null", "replayed", None)
            add_buffer(con, "b_fail_old", "failed")
            add_buffer(con, "b_fail_new", "failed")
            add_buffer(con, "b_dead_old", "dead")
            add_buffer(con, "b_pend_old", "pending")
            add_buffer(con, "b_lease", "replayed", REPLAYED_AT)
            # R1 销账
            add_job(con, "j_rep", "buffer_replay", OLD, buffer_id="b_rep")
            add_job(con, "j_rep_null", "buffer_replay", OLD, buffer_id="b_rep_null")
            # R2 退役（失败 / 死亡且超过 24 小时）
            add_job(con, "j_fail_old", "buffer_replay", OLD, buffer_id="b_fail_old")
            add_job(con, "j_dead_old", "buffer_replay", OLD, buffer_id="b_dead_old")
            # R4 不动
            add_job(con, "j_fail_new", "buffer_replay", FRESH, buffer_id="b_fail_new")
            add_job(con, "j_pend_old", "buffer_replay", OLD, buffer_id="b_pend_old")
            add_job(con, "j_nobuf", "buffer_replay", OLD, buffer_id="missing")
            add_job(con, "j_badpayload", "buffer_replay", OLD, payload="not json")
            add_job(con, "j_git_new", "git_commit", FRESH)
            # R3 退役 git_commit
            add_job(con, "j_git_old", "git_commit", OLD)
            # 带租约：一律不动
            add_job(con, "j_lease", "buffer_replay", OLD, buffer_id="b_lease", lease="L-1")
            add_job(con, "j_git_lease", "git_commit", OLD, lease="L-2")
            # 其它队列 / 已经 done 的：一律不动
            add_job(con, "j_other", "compensation", OLD, buffer_id="b_rep")
            add_job(con, "j_already_done", "buffer_replay", OLD, status="done", buffer_id="b_rep")
            con.commit()
        finally:
            con.close()


class ReconcileTest(_Base):
    def setUp(self):
        super().setUp()
        self.seed()

    def test_r1_replayed_buffer_marks_job_done_with_replayed_at(self):
        self.run_once()
        r = job_row(self.db, "j_rep")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["finished_at"], REPLAYED_AT)          # 取 replayed_at 原样
        self.assertEqual(r["worker_id"], "proxy-reconciler")

    def test_r1_empty_replayed_at_falls_back_to_now(self):
        self.run_once()
        r = job_row(self.db, "j_rep_null")
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["finished_at"], "2026-11-13T12:00:00.000000Z")

    def test_r2_failed_and_dead_buffer_older_than_24h_retired(self):
        self.run_once()
        for jid in ("j_fail_old", "j_dead_old"):
            r = job_row(self.db, jid)
            self.assertEqual(r["status"], "dead_letter", jid)
            self.assertTrue(r["dead_letter_reason"].startswith("retired:"), jid)
            self.assertIn("local_buffer", r["dead_letter_reason"])
            self.assertEqual(r["finished_at"], "2026-11-13T12:00:00.000000Z")

    def test_r3_git_commit_older_than_24h_retired(self):
        self.run_once()
        r = job_row(self.db, "j_git_old")
        self.assertEqual(r["status"], "dead_letter")
        self.assertEqual(r["dead_letter_reason"], jr.REASON_GIT)
        self.assertTrue(r["dead_letter_reason"].startswith("retired:"))

    def test_r4_rows_that_must_stay_pending(self):
        self.run_once()
        for jid in ("j_fail_new", "j_pend_old", "j_nobuf", "j_badpayload", "j_git_new"):
            self.assertEqual(job_row(self.db, jid)["status"], "pending", jid)

    def test_leased_rows_are_never_touched(self):
        self.run_once()
        for jid in ("j_lease", "j_git_lease"):
            r = job_row(self.db, jid)
            self.assertEqual(r["status"], "pending", jid)
            self.assertIsNotNone(r["lease_token"], jid)

    def test_counts_on_first_run(self):
        r = self.run_once()
        self.assertEqual(r["done"], 2)
        self.assertEqual(r["retired_buffer"], 2)
        self.assertEqual(r["retired_git"], 1)
        self.assertEqual(r["left_pending"], 5)
        self.assertEqual(r["leased_skipped"], 2)
        self.assertEqual(r["skipped"], None)
        self.assertFalse(r["log_error"])
        self.assertEqual(sorted(r["changed_ids"]), sorted(["j_rep", "j_rep_null", "j_fail_old", "j_dead_old", "j_git_old"]))

    def test_idempotent_second_run_changes_nothing(self):
        self.run_once()
        before = snap(self.db, "SELECT * FROM jobs ORDER BY id")
        r2 = self.run_once()
        self.assertEqual((r2["done"], r2["retired_buffer"], r2["retired_git"]), (0, 0, 0))
        self.assertEqual(r2["changed_ids"], [])
        self.assertEqual(snap(self.db, "SELECT * FROM jobs ORDER BY id"), before)

    def test_other_queues_and_local_buffer_rows_byte_identical(self):
        jobs_other_before = snap(self.db, QUEUES_OTHER_SQL)
        buf_before = snap(self.db, "SELECT * FROM local_buffer ORDER BY id")
        self.run_once()
        self.assertEqual(snap(self.db, QUEUES_OTHER_SQL), jobs_other_before)
        self.assertEqual(snap(self.db, "SELECT * FROM local_buffer ORDER BY id"), buf_before)

    def test_dry_run_writes_nothing_and_reports_would_be_changes(self):
        jobs_before = snap(self.db, "SELECT * FROM jobs ORDER BY id")
        buf_before = snap(self.db, "SELECT * FROM local_buffer ORDER BY id")
        r = self.run_once(dry_run=True)
        self.assertTrue(r["dry_run"])
        self.assertEqual((r["done"], r["retired_buffer"], r["retired_git"]), (2, 2, 1))
        self.assertEqual(r["left_pending"], 5)
        self.assertEqual(len(r["changed_ids"]), 5)
        self.assertEqual(snap(self.db, "SELECT * FROM jobs ORDER BY id"), jobs_before)
        self.assertEqual(snap(self.db, "SELECT * FROM local_buffer ORDER BY id"), buf_before)
        self.assertFalse(os.path.exists(self.log))

    def test_rollback_log_one_json_line_per_change_and_restores_state(self):
        jobs_before = snap(self.db, "SELECT * FROM jobs ORDER BY id")
        r = self.run_once()
        with open(self.log, encoding="utf-8") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 5)
        recs = [json.loads(ln) for ln in lines]
        self.assertEqual(sorted(x["job_id"] for x in recs), sorted(r["changed_ids"]))
        by_id = {x["job_id"]: x for x in recs}
        self.assertEqual(by_id["j_rep"]["rule"], jr.RULE_R1)
        self.assertEqual(by_id["j_rep"]["old_status"], "pending")
        self.assertEqual(by_id["j_rep"]["new_status"], "done")
        self.assertEqual(by_id["j_fail_old"]["rule"], jr.RULE_R2)
        self.assertEqual(by_id["j_git_old"]["rule"], jr.RULE_R3)
        for x in recs:
            for key in ("ts", "job_id", "queue", "old_status", "new_status", "rule"):
                self.assertIn(key, x)
        # 回滚：按日志把旧值写回，jobs 表应与改动前逐行一致
        con = sqlite3.connect(self.db)
        try:
            for x in recs:
                con.execute("UPDATE jobs SET status=?, finished_at=?, worker_id=?, dead_letter_reason=? WHERE id=?",
                            (x["old_status"], x["old_finished_at"], x["old_worker_id"],
                             x["old_dead_letter_reason"], x["job_id"]))
            con.commit()
        finally:
            con.close()
        self.assertEqual(snap(self.db, "SELECT * FROM jobs ORDER BY id"), jobs_before)

    def test_locked_database_skips_round_without_raising(self):
        jobs_before = snap(self.db, "SELECT * FROM jobs ORDER BY id")
        holder = sqlite3.connect(self.db, isolation_level=None)
        try:
            holder.execute("BEGIN IMMEDIATE")
            r = self.run_once(busy_ms=50)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertEqual(r["skipped"], "locked")
        self.assertEqual(r["changed_ids"], [])
        self.assertEqual(snap(self.db, "SELECT * FROM jobs ORDER BY id"), jobs_before)
        self.assertFalse(os.path.exists(self.log))


class HelpersAndStartTest(unittest.TestCase):
    def test_timestamp_formats_parse_as_utc(self):
        for ts in ("2026-11-11T12:00:00.000Z", "2026-11-11T12:00:00.123456Z", "2026-11-11T12:00:00Z"):
            dt = jr._parse(ts)
            self.assertIsNotNone(dt, ts)
            self.assertEqual(dt.utcoffset().total_seconds(), 0)
        self.assertIsNone(jr._parse("not a time"))
        self.assertIsNone(jr._parse(None))

    def test_default_log_path_is_under_console_run_dir(self):
        expected = os.path.normpath(os.path.join(str(_HERE.parent), "run", "logs", "job-reconcile.jsonl"))
        self.assertEqual(os.path.normpath(jr.DEFAULT_LOG), expected)

    def test_start_is_disabled_by_env_zero(self):
        with patch.dict(os.environ, {"MG_JOB_RECONCILE": "0"}), \
                patch.object(jr.threading, "Thread") as thread_cls:
            self.assertIsNone(jr.start())
            thread_cls.assert_not_called()


def _seed_replayed_d1(con):
    add_buffer(con, "rep", "replayed", REPLAYED_AT)
    add_job(con, "d1", "buffer_replay", OLD7, buffer_id="rep")


class EdgeCases(_Base):
    """边界、并发、日志与库路径的补充用例（来自 T2 审查的补充测试，并入仓库）。"""

    def _seed(self, fn):
        con = sqlite3.connect(self.db)
        try:
            fn(con)
            con.commit()
        finally:
            con.close()

    def test_seven_digit_created_at_old_retired_fresh_left(self):
        def s(con):
            add_buffer(con, "bf", "failed")
            add_job(con, "old_fail", "buffer_replay", OLD7, buffer_id="bf")
            add_job(con, "old_git", "git_commit", OLD7)
            add_job(con, "fresh_git", "git_commit", FRESH7)
        self._seed(s)
        r = self.run_once()
        self.assertEqual(job_row(self.db, "old_fail")["status"], "dead_letter")
        self.assertEqual(job_row(self.db, "old_git")["status"], "dead_letter")
        self.assertEqual(job_row(self.db, "fresh_git")["status"], "pending")
        self.assertEqual((r["retired_buffer"], r["retired_git"], r["left_pending"]), (1, 1, 1))

    def test_unparseable_and_empty_created_at_stay_pending(self):
        def s(con):
            add_buffer(con, "bf", "failed")
            add_job(con, "bad_fail", "buffer_replay", ODD, buffer_id="bf")
            add_job(con, "empty_fail", "buffer_replay", "", buffer_id="bf")
            add_job(con, "bad_git", "git_commit", ODD)
            add_job(con, "empty_git", "git_commit", "")
        self._seed(s)
        r = self.run_once()
        for jid in ("bad_fail", "empty_fail", "bad_git", "empty_git"):
            self.assertEqual(job_row(self.db, jid)["status"], "pending", jid)
        self.assertEqual(r["left_pending"], 4)

    def test_exactly_24h_is_not_retired(self):
        self._seed(lambda con: add_job(con, "edge_git", "git_commit", EXACT_CUT))
        self.run_once()
        self.assertEqual(job_row(self.db, "edge_git")["status"], "pending")

    def test_bad_payload_shapes_stay_pending(self):
        def s(con):
            add_buffer(con, "rep", "replayed", REPLAYED_AT)
            add_job(con, "p_list", "buffer_replay", OLD7, payload="[1,2]")
            add_job(con, "p_int", "buffer_replay", OLD7, payload='{"buffer_id": 5}')
            add_job(con, "p_empty", "buffer_replay", OLD7, payload='{"buffer_id": ""}')
            add_job(con, "p_nullid", "buffer_replay", OLD7, payload='{"buffer_id": null}')
            add_job(con, "p_nobufkey", "buffer_replay", OLD7, payload='{"request_id": "x"}')
        self._seed(s)
        r = self.run_once()
        for jid in ("p_list", "p_int", "p_empty", "p_nullid", "p_nobufkey"):
            self.assertEqual(job_row(self.db, jid)["status"], "pending", jid)
        self.assertEqual(r["done"], 0)

    def test_same_buffer_referenced_by_two_jobs_both_done(self):
        def s(con):
            add_buffer(con, "rep", "replayed", REPLAYED_AT)
            add_job(con, "d1", "buffer_replay", OLD7, buffer_id="rep")
            add_job(con, "d2", "buffer_replay", FRESH7, buffer_id="rep")
        self._seed(s)
        r = self.run_once()
        self.assertEqual(r["done"], 2)
        self.assertEqual(job_row(self.db, "d2")["status"], "done")

    def test_seven_digit_replayed_at_passes_through(self):
        def s(con):
            add_buffer(con, "rep", "replayed", REPLAYED7)
            add_job(con, "d1", "buffer_replay", OLD7, buffer_id="rep")
        self._seed(s)
        self.run_once()
        self.assertEqual(job_row(self.db, "d1")["finished_at"], REPLAYED7)

    def test_dry_run_works_while_write_lock_held(self):
        self._seed(_seed_replayed_d1)
        holder = sqlite3.connect(self.db, isolation_level=None)
        try:
            holder.execute("BEGIN IMMEDIATE")
            r = self.run_once(dry_run=True)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertIsNone(r["skipped"])
        self.assertEqual(r["done"], 1)

    def test_begin_exclusive_holder_gives_skipped_not_raise(self):
        holder = sqlite3.connect(self.db, isolation_level=None)
        try:
            holder.execute("BEGIN EXCLUSIVE")
            r = self.run_once(busy_ms=50)
        finally:
            holder.execute("ROLLBACK")
            holder.close()
        self.assertEqual(r["skipped"], "locked")

    def test_commit_failure_leaves_db_and_no_phantom_log_lines(self):
        self._seed(_seed_replayed_d1)
        before = snap(self.db, "SELECT * FROM jobs ORDER BY id")
        reader = sqlite3.connect(self.db, isolation_level=None)
        try:
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM jobs").fetchall()
            r = self.run_once(busy_ms=50)
        finally:
            reader.execute("ROLLBACK")
            reader.close()
        self.assertEqual(r["skipped"], "locked")
        self.assertEqual(snap(self.db, "SELECT * FROM jobs ORDER BY id"), before)
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                lines = [json.loads(x) for x in f if x.strip()]
            self.assertFalse(any("job_id" in x for x in lines), "no change line may remain after failed COMMIT")

    def test_log_failure_after_commit_keeps_db_and_reports(self):
        self._seed(_seed_replayed_d1)
        out = io.StringIO()
        with patch.object(jr, "_write_log", side_effect=OSError("disk full")), \
                contextlib.redirect_stdout(out):
            r = self.run_once()
        self.assertTrue(r["log_error"])
        self.assertEqual(r["changed_ids"], ["d1"])
        self.assertEqual(job_row(self.db, "d1")["status"], "done")      # COMMIT 已成功，库不回滚
        text = out.getvalue()
        self.assertIn("d1", text)
        self.assertIn(jr.RULE_R1, text)
        self.assertNotIn("request_id", text)                             # 不输出 payload
        self.assertNotIn("buffer_id", text)

    def test_missing_db_returns_skipped_and_creates_nothing(self):
        ghost = os.path.join(self.tmp.name, "ghost.db")
        for dry in (False, True):
            r = jr.reconcile_once(db_path=ghost, now=NOW, dry_run=dry, log_path=self.log)
            self.assertEqual(r["skipped"], "missing")
            self.assertFalse(os.path.exists(ghost))
        self.assertFalse(os.path.exists(self.log))

    def test_db_path_with_uri_special_characters_works(self):
        special = os.path.join(self.tmp.name, "x+y#z %20 中文.db")     # Windows 文件名不允许 ?，用 + 代替
        make_db(special)
        r1 = jr.reconcile_once(db_path=special, now=NOW, dry_run=True, log_path=self.log)
        r2 = jr.reconcile_once(db_path=special, now=NOW, log_path=self.log)
        self.assertIsNone(r1["skipped"])
        self.assertIsNone(r2["skipped"])
        self.assertEqual(r2["done"], 0)

    def test_no_delete_or_drop_in_module(self):
        with open(os.path.join(_HERE, "job_reconciler.py"), encoding="utf-8-sig") as f:
            src = f.read().upper()
        self.assertNotIn("DELETE", src)
        self.assertNotIn("DROP", src)


class StartAndLoopTest(unittest.TestCase):
    def test_start_enabled_daemon_thread(self):
        env = {k: v for k, v in os.environ.items() if k != "MG_JOB_RECONCILE"}
        with patch.dict(os.environ, env, clear=True), patch.object(jr.threading, "Thread") as tc:
            jr.start(interval=1, first_delay=0)
            self.assertTrue(tc.call_args.kwargs.get("daemon"))
            tc.return_value.start.assert_called_once()

    def test_start_default_first_delay_is_60_and_interval_600(self):
        env = {k: v for k, v in os.environ.items() if k != "MG_JOB_RECONCILE"}
        with patch.dict(os.environ, env, clear=True), patch.object(jr.threading, "Thread") as tc:
            jr.start()
        self.assertEqual(jr.FIRST_DELAY_S, 60)
        self.assertEqual(tc.call_args.kwargs["args"], (600, 60))

    def test_loop_waits_first_delay_before_first_run(self):
        class Stop(BaseException):
            pass
        order, sleeps = [], []

        def fake_once(**kw):
            order.append("run")
            return {"done": 0, "retired_buffer": 0, "retired_git": 0, "left_pending": 0, "skipped": None}

        def fake_sleep(s):
            sleeps.append(s)
            order.append(("sleep", s))
            if len(sleeps) == 2:
                raise Stop()
        with patch.object(jr, "reconcile_once", side_effect=fake_once), \
                patch.object(jr.time, "sleep", side_effect=fake_sleep):
            with self.assertRaises(Stop):
                jr._loop(7, first_delay=60)
        self.assertEqual(order, [("sleep", 60), "run", ("sleep", 7)])

    def test_loop_swallows_errors_and_prints_no_secret(self):
        class Stop(BaseException):
            pass
        calls = {"n": 0}

        def fake_once(**kw):
            calls["n"] += 1
            raise RuntimeError("payload sk-SECRET-123 leaked")

        def fake_sleep(s):
            raise Stop()
        out_buf = io.StringIO()
        with patch.object(jr, "reconcile_once", side_effect=fake_once), \
                patch.object(jr.time, "sleep", side_effect=fake_sleep), \
                contextlib.redirect_stdout(out_buf):
            with self.assertRaises(Stop):
                jr._loop(1)
        out = out_buf.getvalue()
        self.assertEqual(calls["n"], 1)
        self.assertIn("本轮失败", out)
        self.assertNotIn("SECRET", out)

    def test_loop_prints_counts_only(self):
        class Stop(BaseException):
            pass
        res = {"done": 2, "retired_buffer": 1, "retired_git": 0, "left_pending": 9, "skipped": None}
        out_buf = io.StringIO()
        with patch.object(jr, "reconcile_once", return_value=res), \
                patch.object(jr.time, "sleep", side_effect=Stop), \
                contextlib.redirect_stdout(out_buf):
            with self.assertRaises(Stop):
                jr._loop(1)
        self.assertIn("销账 3", out_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
