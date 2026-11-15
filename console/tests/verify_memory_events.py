"""Verify metadata normalization with fake connections; never create/write a DB.
Run: python -B tests/verify_memory_events.py
"""
import importlib.util
import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("memory_events", Path(__file__).resolve().parents[1] / "proxy" / "memory_events.py")
me = importlib.util.module_from_spec(spec)
spec.loader.exec_module(me)
AT = "2026-10-26T07:00:00Z"
SECRET = "DO_NOT_EXPOSE_secret_or_plain_dialogue"


class Connection:
    def __init__(self):
        self.queries = []
        self.closed = False

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if sql.startswith("PRAGMA"):
            return []
        if "FROM turn_events" in sql:
            return [dict(id="event-1", created_at=AT, team_id="team-1", agent_id="client-agent-1", turn_id="turn-1",
                         conversation_id="conv-1", session_id="sess-1", event_type="inbound_persisted", status="ok")]
        if "FROM jobs" in sql:
            return [dict(id="job-1", queue="l1_refine", status="done", team_id="team-1", agent_id=None, asset_id=None,
                         retry_count=0, created_at=AT, started_at=AT, finished_at=AT, retired=0)]
        if "FROM assets" in sql:
            return [dict(id="asset-1", team_id="team-1", identity_card_id=None, asset_type="l2", status="approved", version=2, updated_at=AT)]
        if "FROM identity_cards" in sql:
            return [dict(id="card-1", team_id="team-1")]
        raise AssertionError(sql)

    def close(self):
        self.closed = True


def vector():
    return SimpleNamespace(_lock=threading.RLock(),
        _store={"index": [{"data": dict(id="entry-1", source_id="conv:opaque", team_id="team-1", card_id="card-1", content=SECRET)}]},
        _build={"running": False},
        _read_state=lambda: {"sources": {"conv:opaque": dict(at=AT, entries=["entry-1"], title=SECRET)}})


def profiles():
    return SimpleNamespace(_load=lambda: {
        "team:team-1": dict(auto=SECRET, auto_at=AT, inputs=1),
        "card:card-1": dict(auto=SECRET, auto_at="2026-10-26T08:00:00Z", user=SECRET, user_at=AT, inputs=1)})


class ActivityCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class ActivityConnection:
    def __init__(self):
        self.queries = []
        self.closed = False

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if sql.startswith("PRAGMA"):
            return ActivityCursor(None)
        if "FROM turn_ledger" in sql:
            return ActivityCursor((3, 2, 4, 1))
        if "FROM turn_events" in sql:
            return ActivityCursor((7,))
        raise AssertionError(sql)

    def close(self):
        self.closed = True


class ActivityTests(unittest.TestCase):
    NOW = me.datetime.fromisoformat("2026-10-26T07:00:00+00:00")

    def run_activity(self, **kwargs):
        con = ActivityConnection()
        with patch.object(me.sqlite3, "connect", return_value=con) as connect:
            result = me.activity_snapshot(now=self.NOW, **kwargs)
        self.assertTrue(connect.call_args.kwargs["uri"])
        self.assertIn("?mode=ro", connect.call_args.args[0])
        self.assertTrue(con.closed)
        for sql, _ in con.queries:
            self.assertTrue(sql.startswith(("SELECT ", "PRAGMA query_only=ON")))
            self.assertNotRegex(sql, r"(?i)select\s+(?!sum\(|count\()")
            self.assertNotRegex(sql, r"(?i)(body|payload|plaintext|secret|content|request_json|response_json)")
        return result, con

    def test_activity_uses_ledger_semantics_and_returns_only_aggregates(self):
        result, con = self.run_activity()
        self.assertEqual(result, {"window_s": 60, "requests": 3, "inbound_rpm": 3.0,
                                  "finished": 2, "finish_rpm": 2.0, "concurrency": 4,
                                  "stale": 1, "event_rpm": 7.0, "warnings": []})
        ledger_sql = next(sql for sql, _ in con.queries if "FROM turn_ledger" in sql)
        self.assertIn("recording_state='open' AND completed_at IS NULL", ledger_sql)
        self.assertIn("created_at>=?", ledger_sql)
        self.assertIn("completed_at>=?", ledger_sql)
        self.assertIn("created_at<?", ledger_sql)
        self.assertNotIn(SECRET, json.dumps(result))

    def test_window_rate_normalization_and_optional_events(self):
        result, con = self.run_activity(window_s=120, include_event_rate=False)
        self.assertEqual(result["inbound_rpm"], 1.5)
        self.assertEqual(result["finish_rpm"], 1.0)
        self.assertIsNone(result["event_rpm"])
        self.assertFalse(any("FROM turn_events" in sql for sql, _ in con.queries))
        self.assertEqual(self.run_activity(window_s=0)[0]["window_s"], 1)
        self.assertEqual(self.run_activity(window_s=99999)[0]["window_s"], 3600)

    def test_activity_failure_is_safe_and_raw_error_is_not_returned(self):
        with patch.object(me.sqlite3, "connect", side_effect=me.sqlite3.OperationalError(SECRET)):
            result = me.activity_snapshot(now=self.NOW)
        self.assertEqual(result["warnings"], ["gateway_activity_unavailable"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_event_rate_failure_does_not_fail_core_aggregates(self):
        class NoEvents(ActivityConnection):
            def execute(self, sql, params=()):
                if "FROM turn_events" in sql:
                    raise me.sqlite3.OperationalError(SECRET)
                return super().execute(sql, params)
        with patch.object(me.sqlite3, "connect", return_value=NoEvents()):
            result = me.activity_snapshot(now=self.NOW)
        self.assertEqual(result["requests"], 3)
        self.assertIsNone(result["event_rpm"])
        self.assertEqual(result["warnings"], ["turn_events_unavailable"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_naive_clock_rejected(self):
        with self.assertRaises(ValueError):
            me.activity_snapshot(now=me.datetime(2026, 10, 26))


class EventTests(unittest.TestCase):
    def run_snapshot(self, **kwargs):
        con = Connection()
        with patch.object(me.sqlite3, "connect", return_value=con) as connect:
            result = me.snapshot(vector=vector(), profiles=profiles(), **kwargs)
        self.assertTrue(connect.call_args.kwargs["uri"])
        self.assertIn("?mode=ro", connect.call_args.args[0])
        self.assertTrue(con.closed)
        for sql, _ in con.queries:
            self.assertTrue(sql.startswith(("SELECT ", "PRAGMA query_only=ON")))
            self.assertNotIn("body_json", sql)
            self.assertNotIn("payload_json", sql)
            self.assertNotIn("plaintext", sql)
        return result

    def test_namespaces_evidence_and_no_plaintext(self):
        result = self.run_snapshot()
        self.assertTrue(result["history"])
        self.assertNotIn(SECRET, json.dumps(result))
        events = result["events"]
        self.assertEqual(len(events), 7)
        self.assertEqual({e["namespace"] for e in events}, {"native", "knowledge"})
        job = next(e for e in events if e["source"] == "jobs")
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["evidence"]["scope"], "job_state_only")
        l0 = next(e for e in events if e["stage"] == "l0_persisted")
        self.assertEqual(l0["agent_id"], "client-agent-1")
        self.assertEqual(l0["status"], "success")
        self.assertTrue(all(e["team_id"] == "team-1" for e in events))

    def test_stability_baseline_and_overlap(self):
        a, b = self.run_snapshot(), self.run_snapshot(after=AT)
        self.assertFalse(b["history"])
        self.assertEqual([e["event_id"] for e in a["events"]], [e["event_id"] for e in b["events"]])
        self.assertEqual(self.run_snapshot(after="2026-10-26T09:00:00Z")["events"], [])

    def test_effective_override_hides_newer_auto(self):
        result = self.run_snapshot()
        event = next(e for e in result["events"] if e["namespace"] == "knowledge" and e["layer"] == "L3")
        self.assertEqual(event["at"], "2026-10-26T07:00:00.000000Z")
        self.assertEqual(event["actor"], "user")

    def test_limits_and_team_filter(self):
        self.assertEqual(len(self.run_snapshot(limit=2)["events"]), 2)
        self.assertTrue(self.run_snapshot(limit=2)["truncated"])
        self.assertEqual(self.run_snapshot(team_id="other-team")["events"], [])
        with self.assertRaises(ValueError):
            me.snapshot(team_id="invalid filter!")
        with self.assertRaises(ValueError):
            me.snapshot(after="yesterday")

    def test_failure_returns_safe_warning(self):
        with patch.object(me.sqlite3, "connect", side_effect=me.sqlite3.OperationalError(SECRET)):
            result = me.snapshot()
        self.assertEqual(result["events"], [])
        self.assertEqual(result["warnings"], ["gateway_metadata_unavailable"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_missing_card_entries_are_not_updates(self):
        v = vector()
        v._store["index"] = []
        self.assertEqual(me._knowledge(v, None, {}, []), [])

    def test_no_global_team_guess(self):
        v = vector()
        v._build.update(running=True, started_at=AT)
        event = next(e for e in me._knowledge(v, None, {}, []) if e["stage"] == "classify")
        self.assertIsNone(event["team_id"])
        self.assertIsNone(event["agent_id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
