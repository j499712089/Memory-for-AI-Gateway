"""Read-only scanner regressions; source data exists only in temporary fixtures."""
import importlib.util
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("local_agents_counts", Path(__file__).with_name("local_agents.py"))
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)
NOW = 1_800_000_000


class ScanCountsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        la._cache.clear()
        la._agy_cache.update(key=None, rows=[])
        la._hm_cache.update(key=None, rows=[], recs={})

    def session(self, agent, name, age=10, text="hello"):
        path = self.root / agent / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"type": "user", "timestamp": "2026-01-01T00:00:00Z",
                                    "message": {"content": text}}), encoding="utf-8")
        os.utime(path, (NOW - age, NOW - age))
        return path

    def scan(self, agents, configured=(), **kwargs):
        with patch.object(la, "_agents", return_value=agents), patch.object(la.time, "time", return_value=NOW), \
                patch.object(la, "_gateway_configs", return_value=set(configured)):
            return la.scan(**kwargs)

    def agent(self, ident, kind="claude"):
        return (ident, ident, str(self.root / ident), kind)

    def test_counts_and_bytes_are_independent_of_detail_cap_and_agent_order(self):
        recent = [self.session("busy", f"{i}.jsonl") for i in range(135)]
        old = self.session("busy", "old.jsonl", age=100 * 3600)
        quiet = self.session("quiet", "one.jsonl", age=30)
        result = self.scan([self.agent("busy"), self.agent("quiet")], hours=72, limit=1)
        agents = {a["id"]: a for a in result["agents"]}
        self.assertEqual(135, agents["busy"]["sessions"])
        self.assertEqual(136, agents["busy"]["total_sessions"])
        self.assertEqual(120, agents["busy"]["parsed_sessions"])
        self.assertEqual(1, agents["quiet"]["parsed_sessions"])
        self.assertEqual(sum(p.stat().st_size for p in recent), agents["busy"]["bytes"])
        self.assertEqual(sum(p.stat().st_size for p in recent + [old, quiet]), result["summary"]["total_bytes"])
        self.assertEqual(136, result["summary"]["sessions"])
        self.assertEqual(137, result["summary"]["total_sessions"])
        self.assertEqual(136, result["summary"]["running"])
        self.assertEqual(121, result["summary"]["parsed_sessions"])
        self.assertEqual(1, len(result["sessions"]))
        self.assertFalse(result["summary"]["details_complete"])

    def test_returned_details_include_quiet_agent_when_capacity_allows(self):
        for i in range(125):
            self.session("busy", f"{i}.jsonl")
        self.session("quiet", "one.jsonl", age=30)
        result = self.scan([self.agent("busy"), self.agent("quiet")], limit=2)
        self.assertEqual({"busy", "quiet"}, {row["agent"] for row in result["sessions"]})
        self.assertEqual(126, result["summary"]["sessions"])
        self.assertEqual(2, result["summary"]["returned_sessions"])

    def test_force_invalidates_stat_identical_file_and_database_caches(self):
        path = self.session("busy", "one.jsonl", text="first")
        agents = [self.agent("busy")]
        first = self.scan(agents)
        self.assertEqual("first", first["sessions"][0]["title"])
        self.session("busy", "one.jsonl", text="other")
        self.assertEqual("first", self.scan(agents)["sessions"][0]["title"])
        la._agy_cache.update(key="stale", rows=[{}])
        la._hm_cache.update(key="stale", rows=[{}], recs={"stale": True})
        forced = self.scan(agents, force=True)
        self.assertEqual("other", forced["sessions"][0]["title"])
        self.assertTrue(forced["scan"]["forced"])
        self.assertIsNone(forced["scan"]["automatic_interval_s"])
        self.assertIsNone(la._agy_cache["key"])
        self.assertEqual({}, la._hm_cache["recs"])

    def test_discovery_includes_dsh_when_decoder_unavailable(self):
        self.session("dsh", "id/session.jsonl.zstd")
        with patch.object(la, "_zstd", None):
            result = self.scan([self.agent("dsh", "dsh")])
        self.assertEqual(1, result["summary"]["sessions"])
        self.assertEqual(0, result["summary"]["parsed_sessions"])
        self.assertTrue(result["agents"][0]["installed"])
        self.assertIsNotNone(result["agents"][0]["last_seen"])

    def test_dsh_versioned_plain_logs_are_counted_once_and_newest_generation_parsed(self):
        base = self.root / "dsh" / "project" / "conversation"
        base.mkdir(parents=True)
        for name, title in [("session.jsonl", "old"), ("session.v2.jsonl", "two"),
                            ("session.v10.jsonl", "ten")]:
            p = base / name
            p.write_text(json.dumps({"type": "user/message", "time": "2026-01-01T00:00:00Z",
                                     "data": {"content": [{"type": "text", "text": title}]}}), encoding="utf-8")
            os.utime(p, (NOW - 10, NOW - 10))
        for name in ["session.v0.jsonl", "session.v01.jsonl", "session.v20.jsonl.tmp", "Session.v30.jsonl"]:
            (base / name).write_text("ignored", encoding="utf-8")
        result = self.scan([self.agent("dsh", "dsh")])
        self.assertEqual(1, result["summary"]["total_sessions"])
        self.assertEqual(1, result["summary"]["parsed_sessions"])
        self.assertEqual("ten", result["sessions"][0]["title"])
        self.assertEqual((base / "session.v10.jsonl").stat().st_size, result["summary"]["total_bytes"])
        (base / "session.v11.jsonl").touch()
        result = self.scan([self.agent("dsh", "dsh")], force=True)
        self.assertEqual(0, result["summary"]["total_sessions"])

    def test_dsh_versioned_compressed_discovery_without_decoder(self):
        self.session("dsh", "project/id/session.v4.jsonl.zstd")
        with patch.object(la, "_zstd", None):
            result = self.scan([self.agent("dsh", "dsh")])
        self.assertEqual(1, result["summary"]["total_sessions"])
        self.assertEqual(0, result["summary"]["parsed_sessions"])

    def test_empty_files_excluded_and_default_call_retained(self):
        path = self.root / "busy" / "empty.jsonl"
        path.parent.mkdir()
        path.touch()
        result = self.scan([self.agent("busy")])
        self.assertEqual(0, result["summary"]["sessions"])
        self.assertEqual(72, result["hours"])
        self.assertTrue(result["summary"]["details_complete"])


class ParserAndDatabaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        la._agy_cache.update(key=None, rows=[])
        la._hm_cache.update(key=None, rows=[], recs={})

    def parse(self, kind, messages):
        record = la._new(kind, kind, "fixture")
        getattr(la, "_parse_" + kind)(messages, record)
        return record

    def dsh_message(self, usage=None, source=None):
        return {"type": "assistant/message", "data": {
            "usage": usage, "message": {"source": source, "content": []}}}

    def test_dsh_latest_context_includes_cache_but_not_output(self):
        record = self.parse("dsh", [
            self.dsh_message({"inputTokens": 100, "cacheReadTokens": 200,
                              "cacheWriteTokens": 30, "outputTokens": 900}),
            self.dsh_message({"inputTokens": 10, "cacheReadTokens": 20,
                              "cacheWriteTokens": 3, "outputTokens": 500}),
            self.dsh_message(),
        ])
        self.assertEqual(33, record["ctx_tokens"])
        self.assertEqual(3, record["replies"])
        self.assertEqual(0, self.parse("dsh", [self.dsh_message({"inputTokens": 0})])["ctx_tokens"])
        self.assertEqual(20, self.parse("dsh", [self.dsh_message({"cacheReadTokens": 20})])["ctx_tokens"])

    def test_dsh_unknown_and_invalid_usage_stays_unknown(self):
        for usage in (None, {}, {"outputTokens": 123}, {"inputTokens": True},
                      {"inputTokens": -1}, {"inputTokens": "123"},
                      {"inputTokens": 12, "cacheReadTokens": -1}):
            with self.subTest(usage=usage):
                self.assertIsNone(self.parse("dsh", [self.dsh_message(usage)])["ctx_tokens"])
        record = self.parse("dsh", [self.dsh_message({"inputTokens": 20}),
                                     self.dsh_message({"inputTokens": False})])
        self.assertEqual(20, record["ctx_tokens"])

    def test_dsh_model_priority_and_header_fallback(self):
        header = {"type": "request/header", "data": {"header": {"config": {"model": "configured"}}}}
        for source, expected in [
            ({"model": "source"}, "source"),
            ({"model": "source", "replayState": {"response": {"model": "response"}}}, "response"),
            ({"model": "source", "replayState": {"response": {
                "model": "response", "responseModel": "served"}}}, "served"),
            (None, "configured"), ({"replayState": "invalid"}, "configured"),
        ]:
            with self.subTest(source=source):
                self.assertEqual(expected, self.parse("dsh", [header, self.dsh_message(source=source)])["model"])

    def test_gemini_latest_input_already_includes_cached_tokens(self):
        record = self.parse("gemini", [
            {"type": "gemini", "tokens": {"input": 500, "cached": 300, "output": 100}},
            {"type": "gemini", "tokens": {"input": 120, "cached": 70, "output": 900}},
            {"type": "gemini"},
        ])
        self.assertEqual(120, record["ctx_tokens"])
        for tokens in (None, {}, {"cached": 50}, {"input": True}, {"input": -1}, {"input": "10"}):
            with self.subTest(tokens=tokens):
                self.assertIsNone(self.parse("gemini", [{"type": "gemini", "tokens": tokens}])["ctx_tokens"])
        self.assertEqual(0, self.parse("gemini", [{"type": "gemini", "tokens": {"input": 0}}])["ctx_tokens"])

    def database(self, kind, name="state.db", wal=False):
        path = self.root / name
        con = sqlite3.connect(path)
        self.addCleanup(con.close)
        if wal:
            self.assertEqual("wal", con.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        if kind == "agy":
            con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, preview TEXT,"
                        " step_count INTEGER, last_modified_time TEXT, workspace_uris TEXT, status TEXT,"
                        " agent_name TEXT, parent_conversation_id TEXT, nesting_depth INTEGER, last_user_input_time TEXT)")
            con.execute("INSERT INTO conversation_summaries VALUES ('s','first','hello',1,'2026-01-01',"
                        "'[]','RUNNING','agent',NULL,0,'2026-01-01')")
        else:
            con.execute("CREATE TABLE sessions (id TEXT, source TEXT, model TEXT, title TEXT, started_at REAL,"
                        " parent_session_id TEXT, tool_call_count INTEGER)")
            con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT,"
                        " tool_calls TEXT, tool_name TEXT, timestamp REAL)")
            con.execute("INSERT INTO sessions VALUES ('s','cli','model-a','first',?,NULL,1)", (NOW - 20,))
            con.execute("INSERT INTO messages VALUES (1,'s','user','hello',NULL,NULL,?)", (NOW - 15,))
            con.execute("INSERT INTO messages VALUES (2,'s','assistant','reply',?,NULL,?)",
                        (json.dumps([{"function": {"name": "read_file", "arguments": "{}"}}]), NOW - 10))
        con.commit()
        return str(path), con

    def hermes(self, path):
        rows, _ = la._hermes_sessions(path, "Hermes", NOW - 100)
        self.assertEqual(1, len(rows))
        return rows[0][1]

    def test_antigravity_wal_commit_invalidates_cached_summary(self):
        path, con = self.database("agy", wal=True)
        self.assertEqual("first", la._agy_rows(path)[0]["title"])
        before = os.stat(path)
        con.execute("UPDATE conversation_summaries SET title='other'")
        con.commit()
        after = os.stat(path)
        self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
        self.assertEqual("other", la._agy_rows(path)[0]["title"])

    def test_hermes_metadata_refresh_without_new_messages(self):
        path, con = self.database("hermes", wal=True)
        first = self.hermes(path)
        self.assertEqual(("first", "model-a"), (first["title"], first["model"]))
        con.execute("UPDATE sessions SET title='other',model='model-b'")
        con.commit()
        updated = self.hermes(path)
        self.assertEqual(("other", "model-b"), (updated["title"], updated["model"]))
        self.assertEqual(first["replies"], updated["replies"])

    def test_hermes_existing_message_and_tool_refresh(self):
        path, con = self.database("hermes", wal=True)
        first = self.hermes(path)
        con.execute("UPDATE messages SET content='changed reply',tool_calls=? WHERE id=2",
                    (json.dumps([{"function": {"name": "write_file", "arguments": "{}"}}]),))
        con.commit()
        updated = self.hermes(path)
        self.assertNotEqual(first["events"], updated["events"])
        self.assertEqual("write_file", updated["last_tool"])
        self.assertEqual(first["replies"], updated["replies"])
        self.assertEqual(first["tool_calls"], updated["tool_calls"])

    def test_database_identity_isolates_matching_file_metadata(self):
        for kind in ("agy", "hermes"):
            with self.subTest(kind=kind):
                path, con = self.database(kind, name=kind + "-a.db")
                con.close()
                other = str(self.root / (kind + "-b.db"))
                shutil.copy2(path, other)
                with closing(sqlite3.connect(other)) as edit_con:
                    table = "conversation_summaries" if kind == "agy" else "sessions"
                    edit_con.execute("UPDATE " + table + " SET title='other'")
                    edit_con.commit()
                stat = os.stat(path)
                os.utime(other, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.assertEqual(stat.st_size, os.stat(other).st_size)
                read = (lambda p: la._agy_rows(p)[0]["title"]) if kind == "agy" else (lambda p: self.hermes(p)["title"])
                self.assertEqual("first", read(path))
                self.assertEqual("other", read(other))

    def test_antigravity_read_failure_does_not_return_another_databases_rows(self):
        path, _ = self.database("agy")
        self.assertEqual("first", la._agy_rows(path)[0]["title"])
        bad = self.root / "invalid.db"
        bad.write_bytes(b"not a sqlite database")
        self.assertEqual([], la._agy_rows(str(bad)))
        self.assertEqual([], la._agy_rows(str(self.root / "missing.db")))


class GatewayEvidenceTest(ScanCountsTest):
    def test_namespace_evidence_is_specific_and_independent_of_arguments(self):
        for name in ("mcp__memory-gateway__search_memory", "functions.mcp__memory_gateway__save_memory",
                     "memory-gateway.search_memory", "mcp:memory-gateway:search_memory"):
            with self.subTest(name=name):
                session = la._new("dsh", "DSH", "one")
                la._tool_detail(session, name, None)
                self.assertTrue(session["gateway_connected"])
                self.assertEqual(["tool_call"], session["gateway_evidence"])
        for name in ("search_memory", "mcp__memory__search_nodes", "functions.cg", "mcp__other__save_memory"):
            session = la._new("dsh", "DSH", "one")
            la._tool_detail(session, name, {})
            self.assertFalse(session.get("gateway_connected", False), name)

    def test_session_evidence_does_not_spread_to_siblings_and_config_refreshes_cache(self):
        used = self.session("dsh", "used.jsonl")
        self.session("dsh", "plain.jsonl")
        with used.open("a", encoding="utf-8") as file:
            file.write('\n' + json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:01Z",
                                          "message": {"content": [{"type": "tool_use", "name": "mcp__memory-gateway__get_profile", "input": {}}]}}))
        os.utime(used, (NOW - 10, NOW - 10))
        agents = [self.agent("dsh")]
        first = self.scan(agents)
        sessions = {s["sid"]: s for s in first["sessions"]}
        self.assertTrue(sessions["used"]["gateway_connected"])
        self.assertFalse(sessions["plain"]["gateway_connected"])
        self.assertEqual(["tool_call"], first["agents"][0]["gateway_evidence"])
        configured = self.scan(agents, configured={"dsh"})
        self.assertTrue(all(s["gateway_connected"] for s in configured["sessions"]))
        self.assertEqual(["mcp_config"], next(s for s in configured["sessions"] if s["sid"] == "plain")["gateway_evidence"])
        removed = self.scan(agents)
        self.assertFalse(next(s for s in removed["sessions"] if s["sid"] == "plain")["gateway_connected"])
        self.assertTrue(next(s for s in removed["sessions"] if s["sid"] == "used")["gateway_connected"])

    def test_safe_configuration_discovery_enabled_disabled_alias_and_redaction(self):
        env = {"DSH_HOME": str(self.root / "dsh"), "GEMINI_CLI_HOME": str(self.root / "gemini"),
               "CODEX_HOME": str(self.root / "codex"), "HERMES_HOME": str(self.root / "hermes"),
               "APPDATA": str(self.root / "roaming"), "LOCALAPPDATA": str(self.root / "local")}
        cases = [("dsh/settings.yaml", 'mcp:\n  servers:\n    memory-gateway:\n      url: http://127.0.0.1:8200/memory-mcp\n      headers:\n        Authorization: SECRET_FIXTURE_ONLY\n'),
                 ("gemini/settings.json", json.dumps({"mcpServers": {"alias": {"url": "http://localhost:8200/memory-mcp"}}})),
                 ("codex/config.toml", '[mcp_servers.memory-gateway]\nenabled = false\nurl = "http://127.0.0.1:8200/memory-mcp"\n'),
                 ("hermes/config.yaml", 'mcp_servers:\n  memory-gateway:\n    disabled: true\n')]
        for name, content in cases:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        with patch.dict(os.environ, env, clear=True), patch.object(la.os.path, "expanduser", return_value=str(self.root)):
            result = la._gateway_configs()
            self.assertEqual({"dsh", "gemini-cli"}, result)
            self.assertNotIn("SECRET_FIXTURE_ONLY", repr(result))
            (self.root / "dsh/settings.yaml").write_text("mcp: [invalid", encoding="utf-8")
            self.assertEqual({"gemini-cli"}, la._gateway_configs())
            (self.root / "gemini/settings.json").write_text(" " * (1024 * 1024 + 1), encoding="utf-8")
            self.assertEqual(set(), la._gateway_configs())

    def test_modern_dsh_profile_mcp_entries_are_read_without_evaluating_expressions(self):
        env = {"DSH_HOME": str(self.root / "dsh"), "APPDATA": str(self.root / "roaming"),
               "LOCALAPPDATA": str(self.root / "local")}
        profile = self.root / "dsh/profiles/desktop/cordis.patch.yml"
        profile.parent.mkdir(parents=True, exist_ok=True)
        header = "- id: gateway\n  name: '@deepseek-ai/dsh-mcp-client'\n  config:\n"
        valid = header + ("    serverName: memory-gateway\n    transport: streamable-http\n"
                          "    url: http://127.0.0.1:8200/memory-mcp\n    headers:\n"
                          "      Authorization: !!js process.env.SECRET_FIXTURE_ONLY\n")
        with patch.dict(os.environ, env, clear=True), patch.object(la.os.path, "expanduser", return_value=str(self.root)):
            profile.write_text(valid, encoding="utf-8")
            self.assertEqual({"dsh"}, la._gateway_configs())
            for content in (
                valid.replace("  config:", "  disabled: true\n  config:"),
                valid.replace("  config:", "  enabled: false\n  config:"),
                valid.replace("@deepseek-ai/dsh-mcp-client", "@example/unrelated-plugin"),
                valid.replace("serverName: memory-gateway", "serverName: other").replace("8200", "9000"),
                header + "    serverName: !!js process.env.SERVER_NAME\n",
                valid.replace("  config:", "  config: [broken"),
            ):
                profile.write_text(content, encoding="utf-8")
                self.assertEqual(set(), la._gateway_configs(), content.splitlines()[0])
            # Explicit endpoint aliases work; changes are re-read without session-cache invalidation.
            profile.write_text(valid.replace("serverName: memory-gateway", "serverName: gateway-alias"), encoding="utf-8")
            self.assertEqual({"dsh"}, la._gateway_configs())
            profile.write_text("[]", encoding="utf-8")
            self.assertEqual(set(), la._gateway_configs())
            web = self.root / "dsh/profiles/web/cordis.patch.yml"
            web.parent.mkdir(parents=True, exist_ok=True)
            web.write_text(valid, encoding="utf-8")
            self.assertEqual({"dsh"}, la._gateway_configs())
            self.assertNotIn("SECRET_FIXTURE_ONLY", repr(la._gateway_configs()))

    def test_dsh_insert_patches_respect_disabled_entries_and_later_overrides(self):
        env = {"DSH_HOME": str(self.root / "dsh"), "APPDATA": str(self.root / "roaming"),
               "LOCALAPPDATA": str(self.root / "local")}
        profile = self.root / "dsh/profiles/desktop/cordis.patch.yml"
        profile.parent.mkdir(parents=True, exist_ok=True)
        inserted = ("- id: mcp-container\n  insert:\n    - id: gateway\n"
                    "      name: '@deepseek-ai/dsh-mcp-client'\n      config:\n"
                    "        serverName: memory-gateway\n        transport: streamable-http\n"
                    "        url: http://127.0.0.1:8200/memory-mcp\n        headers:\n"
                    "          Authorization: !!js process.env.SECRET_FIXTURE_ONLY\n")
        with patch.dict(os.environ, env, clear=True), patch.object(la.os.path, "expanduser", return_value=str(self.root)):
            profile.write_text(inserted, encoding="utf-8")
            self.assertEqual({"dsh"}, la._gateway_configs())
            for content in (
                inserted.replace("  insert:", "  disabled: true\n  insert:"),
                inserted.replace("  insert:", "  enabled: false\n  insert:"),
                inserted.replace("      config:", "      disabled: true\n      config:"),
                inserted.replace("        serverName:", "        enabled: false\n        serverName:"),
                inserted + "- id: gateway\n  disabled: true\n",
                inserted + "- id: gateway\n  config:\n    enabled: false\n",
                inserted.replace("  insert:", "  arbitraryPayload:"),
            ):
                with self.subTest(content=content.splitlines()[-1]):
                    profile.write_text(content, encoding="utf-8")
                    self.assertEqual(set(), la._gateway_configs())
            profile.write_text(inserted + "- id: gateway\n  config:\n    transport: streamable-http\n", encoding="utf-8")
            self.assertEqual({"dsh"}, la._gateway_configs())
            self.assertNotIn("SECRET_FIXTURE_ONLY", repr(la._gateway_configs()))


if __name__ == "__main__":
    unittest.main()
