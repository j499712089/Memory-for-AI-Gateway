# -*- coding: utf-8 -*-
"""agent_live 单测（合成数据库，不读网关库，不写任何真实文件）。

覆盖：
  - 进行中查询与原整表条件（recording_state='open' AND completed_at IS NULL）结果一致，且走 idx_ledger_final 索引；
  - identity_card_id：api_key_meta 映射、card_alias 合并 / 删除解析、取不到为 null；
  - by_card 汇总：在飞数、最近心跳、最近请求、最近活动；
  - 快照缓存：TTL 内复用、别人占着时先给上一份（stale）；
  - injections.jsonl 解析缓存：文件变了才重读。
"""
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_live as al  # noqa: E402
import memory_constellation as mc  # noqa: E402
import memory_vector as mv  # noqa: E402
import agent_tools as at  # noqa: E402


def _ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _gw_ts(dt):
    # 网关（Go）写的 RFC3339 带 7 位小数
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "1234567Z"


class LiveSyntheticTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db = root / "gw.db"
        self.inj = root / "injections.jsonl"
        self.calls = root / "tool_calls.jsonl"
        self.alias = root / "card_alias.json"
        self.base = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=2)
        self._make_db()
        self.inj.write_text("", encoding="utf-8")
        self.calls.write_text("", encoding="utf-8")
        self.alias.write_text(json.dumps({
            "idc_merged": {"to": "idc_C2", "deleted": False, "at": _ts(self.base)},
            "idc_gone": {"to": None, "deleted": True, "at": _ts(self.base)},
        }), encoding="utf-8")
        self._patches = [
            patch.object(mc, "GATEWAY_DB", str(self.db)),
            patch.object(al, "INJ_LOG", str(self.inj)),
            patch.object(at, "CALL_LOG", str(self.calls)),
            patch.object(mv, "CARD_ALIAS_FILE", str(self.alias)),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        mv._alias_cache.update(mtime=None, map={})
        self._reset_caches()
        self.addCleanup(self._reset_caches)

    def _reset_caches(self):
        al._CACHE.clear()
        al._INJ.update(sig=None, items=[], bad=0)
        al._drop_con()
        al.LIVE_TTL_S = 1.0
        al.LIVE_WAIT_S = 1.5
        al.LIVE_BUSY_S = 10.0

    def _make_db(self):
        con = sqlite3.connect(str(self.db))
        try:
            self._fill_db(con)
        finally:
            con.close()

    def _fill_db(self, con):
        con.executescript("""
            CREATE TABLE teams (id TEXT PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE turn_ledger (
                turn_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                session_id TEXT, team_id TEXT, turn_seq INTEGER NOT NULL, final_status TEXT,
                recording_state TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL,
                completed_at TEXT, UNIQUE (conversation_id, turn_seq));
            CREATE INDEX idx_ledger_final ON turn_ledger(final_status, recording_state);
            CREATE TABLE turn_events (id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, event_type TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE INDEX idx_turn_events_turn ON turn_events(turn_id);
            CREATE TABLE api_key_meta (key_id TEXT PRIMARY KEY, display_name TEXT, identity_card_id TEXT);
        """)
        con.executemany("INSERT INTO teams VALUES (?,?)", [("T1", "团队一"), ("T2", "团队二")])
        b = self.base
        rows = [
            # turn_id, team, final_status, recording_state, created, completed
            ("X1", "T1", None, "open", b - timedelta(seconds=10), None),              # 进行中，final 为空
            ("X2", "T2", "partial", "open", b - timedelta(seconds=15), None),        # 进行中，final 有值
            ("X3", "T1", None, "open", b - timedelta(seconds=20), b),           # 已完成（completed 有值）
            ("X4", "T1", "complete", "complete", b - timedelta(seconds=25), None),    # 状态已完成
            ("X5", "T2", "error", "open", b - timedelta(seconds=30), None),          # 进行中，error
        ]
        for i, (tid, team, fin, rec, created, done) in enumerate(rows):
            con.execute("INSERT INTO turn_ledger (turn_id, request_id, conversation_id, session_id, team_id, "
                        "turn_seq, final_status, recording_state, created_at, completed_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (tid, "req-" + tid, "conv-" + tid, "sess-" + tid, team, i + 1, fin, rec,
                         _gw_ts(created), _ts(done) if done else None))
        con.execute("INSERT INTO turn_events VALUES ('e1','X1','delta_checkpoint',?)", (_gw_ts(b - timedelta(seconds=5)),))
        con.execute("INSERT INTO turn_events VALUES ('e2','X1','response_started',?)", (_gw_ts(b - timedelta(seconds=9)),))
        con.execute("INSERT INTO api_key_meta VALUES ('K1','key one','idc_C1')")
        con.execute("INSERT INTO api_key_meta VALUES ('K2','key two','idc_merged')")   # 别名合并到 C2
        con.execute("INSERT INTO api_key_meta VALUES ('K3','key three','idc_gone')")   # 已删除，解析为 null
        con.execute("INSERT INTO api_key_meta VALUES ('K4','key four',NULL)")          # 没绑定身份卡
        con.commit()

    def _inj(self, at_dt, team, key_id, card_id):
        rec = {"at": _ts(at_dt), "path": "/claude-code/default/v1/messages", "team_id": team,
               "team_name": "团队", "key_id": key_id, "key_name": "k", "card_id": card_id,
               "card_name": "卡", "model": "m", "query": "q", "status": 200, "chars": 1}
        with open(self.inj, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _call(self, at_dt, card_id):
        rec = {"at": _ts(at_dt), "tool": "save_memory", "key_id": "K1", "card_id": card_id,
               "team_id": "T1", "args": {}, "ok": True, "permission_level": "write"}
        with open(self.calls, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ 查询

    def test_open_query_matches_full_table_predicate(self):
        con = al._ro()
        try:
            want = [r[0] for r in con.execute(
                "SELECT turn_id FROM turn_ledger WHERE recording_state='open' AND completed_at IS NULL "
                "ORDER BY created_at DESC LIMIT 200")]
            got = [r[0] for r in con.execute(al.OPEN_TURNS_SQL, (200,))]
            plan = [tuple(r)[3] for r in con.execute("EXPLAIN QUERY PLAN " + al.OPEN_TURNS_SQL, (200,))]
        finally:
            con.close()
        self.assertEqual(want, got)
        self.assertEqual(sorted(got), ["X1", "X2", "X5"])
        self.assertTrue(all("idx_ledger_final" in p for p in plan if "SEARCH" in p), plan)
        self.assertFalse(any(p == "SCAN turn_ledger" for p in plan), plan)

    # ------------------------------------------------------------------ 身份卡

    def test_identity_card_mapping_and_null_when_unknown(self):
        self._inj(self.base - timedelta(seconds=12), "T1", "K1", "idc_C1")   # 与 X1 对上（同团队、时间近）
        self._inj(self.base - timedelta(seconds=40), "T1", "K2", "idc_merged")
        data = al.live_snapshot(limit=50, tool_calls=30)
        by_id = {i["turn_id"]: i for i in data["active"]}
        self.assertEqual(set(by_id), {"X1", "X2", "X5"})
        self.assertEqual(by_id["X1"]["identity_card_id"], "idc_C1")
        self.assertEqual(by_id["X1"]["identity_card_source"], "api_key_meta")
        self.assertIsNone(by_id["X2"]["identity_card_id"])      # 团队 T2 没有 injections 记录，不猜
        self.assertIsNone(by_id["X2"]["identity_card_source"])
        self.assertEqual(data["unresolved_active_count"], 2)

    def test_alias_merge_and_deleted_card_resolve(self):
        # 同团队两条记录：一条 K2（合并到 C2），一条 K3（已删除）。X1 最近的那条决定归属。
        self._inj(self.base - timedelta(seconds=10), "T1", "K3", "idc_gone")
        data = al.live_snapshot(limit=50, tool_calls=30)
        x1 = [i for i in data["active"] if i["turn_id"] == "X1"][0]
        self.assertIsNone(x1["identity_card_id"])               # 删除的卡 → null
        self.assertEqual(x1["card_name"], "卡")                  # 原有字段照旧

        # 换成只有合并卡的那条记录（它离 X1 更近，且 K2 绑定到已合并的旧卡 idc_merged）
        self.inj.write_text("", encoding="utf-8")
        self._inj(self.base - timedelta(seconds=9), "T1", "K2", "idc_merged")
        al._CACHE.clear()
        data = al.live_snapshot(limit=50, tool_calls=30)
        x1 = [i for i in data["active"] if i["turn_id"] == "X1"][0]
        self.assertEqual(x1["identity_card_id"], "idc_C2")       # K2 绑定 idc_merged，经别名解析为 C2

    def test_key_without_card_is_null(self):
        self._inj(self.base - timedelta(seconds=12), "T1", "K4", "idc_C9")
        data = al.live_snapshot(limit=50, tool_calls=30)
        x1 = [i for i in data["active"] if i["turn_id"] == "X1"][0]
        self.assertIsNone(x1["identity_card_id"])

    def test_tool_calls_carry_identity_card_id(self):
        self._call(self.base - timedelta(seconds=30), "idc_merged")
        self._call(self.base - timedelta(seconds=20), "idc_gone")
        data = al.live_snapshot(limit=50, tool_calls=30)
        calls = {c["card_id"]: c for c in data["recent_tool_calls"]}
        self.assertEqual(calls["idc_merged"]["identity_card_id"], "idc_C2")
        self.assertIsNone(calls["idc_gone"]["identity_card_id"])
        self.assertEqual(calls["idc_gone"]["card_id"], "idc_gone")   # 原字段不变

    # ------------------------------------------------------------------ by_card

    def test_by_card_summary(self):
        self._inj(self.base - timedelta(seconds=12), "T1", "K1", "idc_C1")
        self._inj(self.base - timedelta(seconds=3), "T1", "K2", "idc_merged")   # 记录的是 C2 的一次请求
        self._call(self.base - timedelta(seconds=1), "idc_C1")
        data = al.live_snapshot(limit=50, tool_calls=30)
        cards = {c["identity_card_id"]: c for c in data["by_card"]}
        self.assertEqual(set(cards), {"idc_C1", "idc_C2"})
        c1 = cards["idc_C1"]
        self.assertEqual(c1["active_count"], 1)
        self.assertEqual(c1["last_heartbeat_at"], _ts(self.base - timedelta(seconds=5)))   # X1 最近心跳
        self.assertEqual(c1["last_request_at"], _ts(self.base - timedelta(seconds=10)))    # X1 开始时间
        self.assertEqual(c1["last_activity_at"], _ts(self.base - timedelta(seconds=1)))    # 工具调用更近
        c2 = cards["idc_C2"]
        self.assertEqual(c2["active_count"], 0)
        self.assertIsNone(c2["last_heartbeat_at"])
        self.assertEqual(c2["last_request_at"], _ts(self.base - timedelta(seconds=3)))
        # 已有字段照旧
        self.assertEqual(data["summary"]["active_count"], 3)

    def test_by_card_empty_when_nothing_matched(self):
        data = al.live_snapshot(limit=50, tool_calls=30)
        self.assertEqual(data["by_card"], [])
        self.assertEqual(data["unresolved_active_count"], 3)

    # ------------------------------------------------------------------ 缓存

    def test_second_call_within_ttl_is_served_from_cache(self):
        first = al.live_snapshot(limit=50, tool_calls=30)
        self.assertEqual(first["cache"]["served"], "computed")
        second = al.live_snapshot(limit=50, tool_calls=30)
        self.assertEqual(second["cache"]["served"], "cache")
        self.assertEqual(first["active"], second["active"])

    def test_busy_builder_returns_previous_snapshot_as_stale(self):
        al.LIVE_TTL_S = 0.05
        al.LIVE_WAIT_S = 0.05
        first = al.live_snapshot(limit=50, tool_calls=30)
        self.assertEqual(first["cache"]["served"], "computed")
        import time as _t
        _t.sleep(0.1)                       # 缓存过期
        holder_ready = threading.Event()
        release = threading.Event()

        def hold():
            al._BUILD.acquire()
            holder_ready.set()
            release.wait(5)
            al._BUILD.release()

        th = threading.Thread(target=hold, daemon=True)
        th.start()
        holder_ready.wait(5)
        try:
            stale = al.live_snapshot(limit=50, tool_calls=30)
        finally:
            release.set()
            th.join(5)
        self.assertEqual(stale["cache"]["served"], "stale")
        self.assertEqual(stale["active"], first["active"])

    def test_db_error_without_previous_snapshot_is_503(self):
        with patch.object(al, "_live_compute", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(mc.ApiError) as cm:
                al.live_snapshot(limit=50, tool_calls=30)
        self.assertEqual(cm.exception.status, 503)

    def test_db_error_with_previous_snapshot_serves_stale(self):
        al.LIVE_TTL_S = 0.01
        first = al.live_snapshot(limit=50, tool_calls=30)
        import time as _t
        _t.sleep(0.05)
        with patch.object(al, "_live_compute", side_effect=sqlite3.OperationalError("database is locked")):
            data = al.live_snapshot(limit=50, tool_calls=30)
        self.assertEqual(data["cache"]["served"], "stale")
        self.assertIn("locked", data["cache"]["error"])
        self.assertEqual(data["active"], first["active"])

    # ------------------------------------------------------------------ injections 解析缓存

    def test_injections_reparsed_only_when_file_changes(self):
        self._inj(self.base, "T1", "K1", "idc_C1")
        items, _ = al._injections()
        self.assertEqual(len(items), 1)
        with patch.object(al, "_tail_jsonl", wraps=al._tail_jsonl) as spy:
            al._injections()
            self.assertEqual(spy.call_count, 0)              # 没变就不重读
            self._inj(self.base + timedelta(seconds=1), "T1", "K1", "idc_C1")
            items, _ = al._injections()
            self.assertEqual(spy.call_count, 1)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["_route"], "claude-code")


if __name__ == "__main__":
    unittest.main()
