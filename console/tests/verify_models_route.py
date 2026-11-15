# -*- coding: utf-8 -*-
"""Isolated models/identity-route regression: no production config, keys, DB or service.

Run: python -B tests/verify_models_route.py
Only temporary SQLite files and ephemeral loopback HTTP servers are used. The
proxy's application imports, secret reader, admin checker and gateway writes are
stubbed before execution. No client configuration files are read or written.
"""
import ctypes
import hashlib
import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch


class ApiError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class DummyDLL:
    def __getattr__(self, name):
        fn = Mock(name=name)
        setattr(self, name, fn)
        return fn


def load_proxy():
    # Never import the real memory/client modules: some initialize runtime state.
    names = ("agent_knowledge", "agent_live", "local_agents", "agent_tools", "card_admin",
             "client_connect", "layers", "memory_constellation", "memory_vector", "memory_events")
    stubs = {name: types.ModuleType(name) for name in names}
    stubs["memory_constellation"].ApiError = ApiError
    source = Path(__file__).resolve().parents[1] / "proxy" / "gateway-proxy.py"
    spec = importlib.util.spec_from_file_location("models_route_test_proxy", source)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs), patch.object(ctypes, "WinDLL", create=True, side_effect=lambda *a, **k: DummyDLL()):
        spec.loader.exec_module(module)
    return module


P = load_proxy()
SCHEMA = """
CREATE TABLE teams (id TEXT PRIMARY KEY, status TEXT NOT NULL);
CREATE TABLE api_keys (id TEXT PRIMARY KEY, team_id TEXT, key_hash TEXT,
  identity_card_id TEXT, scopes TEXT DEFAULT '["gateway","mcp"]', enabled INTEGER DEFAULT 1,
  expires_at TEXT, revoked_at TEXT, created_at TEXT DEFAULT '2026-01-01');
CREATE TABLE identity_cards (id TEXT PRIMARY KEY, team_id TEXT, name TEXT, status TEXT DEFAULT 'active');
CREATE TABLE upstream_channels (id TEXT PRIMARY KEY, team_id TEXT, name TEXT,
  protocol TEXT, base_url TEXT, api_key_ref TEXT, priority INTEGER, enabled INTEGER DEFAULT 1);
CREATE TABLE channel_aliases (team_id TEXT, alias_name TEXT, protocol TEXT, target_channel_id TEXT);
CREATE TABLE api_key_meta (key_id TEXT PRIMARY KEY, display_name TEXT, plaintext TEXT,
  identity_card_id TEXT, created_at TEXT);
"""
FAKE_TOKEN = "fake-gateway-only-for-isolated-test"
OTHER_TOKEN = "fake-other-team-only-for-isolated-test"
FAKE_SECRET = "fake-upstream-only-for-isolated-test"
ADMIN = "fake-admin-only-for-isolated-test"


class Upstream(http.server.BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).requests.append((self.path, dict(self.headers)))
        if self.path.startswith("/redirect/"):
            self.send_response(302)
            self.send_header("Location", "/leak/models")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/disconnect/"):
            self.close_connection = True
            return
        status, content_type = 200, "application/json"
        if self.path.startswith("/error/"):
            status, body = 403, {"error": FAKE_SECRET}
        elif self.path.startswith("/html/"):
            content_type, body = "text/html", b"not-json"
        elif self.path.startswith("/bad/"):
            body = {"data": {"not": "an array"}}
        elif self.path.startswith("/paged/"):
            body = {"data": [{"id": "page-one"}], "has_more": True}
        elif self.path.startswith("/anthropic-paged/"):
            body = ({"data": [{"id": "page-two"}], "has_more": False} if "after_id=" in self.path
                    else {"data": [{"id": "page-one"}], "has_more": True, "last_id": "page one/+"})
        elif self.path.startswith("/anthropic-loop/"):
            body = {"data": [{"id": "loop-page"}], "has_more": True, "last_id": "same-cursor"}
        elif self.path.startswith("/large/"):
            body = b" " * (4 * 1024 * 1024 + 1)
        elif self.path.startswith("/other/"):
            body = {"data": [{"id": "other-team-model"}]}
        elif self.path.startswith("/responses/"):
            body = {"data": [{"id": "responses-model"}]}
        elif self.path.startswith("/array/"):
            body = ["array-model", {"id": "array-model"}, {"id": "object-model"}]
        elif self.path.startswith("/v1/models"):
            body = {"data": [{"id": "claude-test", "display_name": "private name"}]}
        else:
            body = {"data": [{"id": "chat-model", "object": "model", "internal": FAKE_SECRET},
                             {"id": "chat-model"}, "string-model", {"no-id": True}, None, 7]}
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass


class QuietProxy(P.ProxyHandler):
    def log_message(self, *args):
        pass


class ModelsRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        cls.upstream.daemon_threads = True
        cls.upstream_thread = threading.Thread(target=cls.upstream.serve_forever, daemon=True)
        cls.upstream_thread.start()
        cls.upstream_url = "http://127.0.0.1:%d" % cls.upstream.server_port

    @classmethod
    def tearDownClass(cls):
        cls.upstream.shutdown()
        cls.upstream.server_close()
        cls.upstream_thread.join(timeout=5)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mg-models-isolated-")
        self.addCleanup(self.temp.cleanup)
        self.db = os.path.join(self.temp.name, "test.sqlite")
        self.con = sqlite3.connect(self.db, check_same_thread=False)
        self.con.executescript(SCHEMA)
        self.con.executemany("INSERT INTO teams VALUES(?,?)", [("team-a", "active"), ("team-b", "active")])
        self.con.executemany("INSERT INTO identity_cards(id,team_id,name,status) VALUES(?,?,?,?)",
                             [("card-a", "team-a", "Card A", "active"), ("card-b", "team-a", "Card B", "active"),
                              ("card-c", "team-b", "Card C", "active"), ("card-old", "team-a", "Old", "archived")])
        self.key("key-a", FAKE_TOKEN, "team-a")
        self.key("key-b", OTHER_TOKEN, "team-b")
        self.channel("chat", "team-a", "main", "chat_completions", "/chat/v1", 20)
        self.channel("responses", "team-a", "responses", "responses", "/responses/v1", 10)
        self.channel("anthropic", "team-a", "anthropic", "anthropic_messages", "", 10)
        self.channel("other", "team-b", "main", "chat_completions", "/other/v1", 1)
        self.con.commit()
        self.addCleanup(self.con.close)
        Upstream.requests = []
        self.secret_reader = Mock(return_value=FAKE_SECRET)
        self.gateway_calls = []
        self.client_calls = []
        self.db_accesses = []

        def isolated_connect(path, *args, **kwargs):
            # Fail closed if a future route accidentally uses a production DB path.
            if path not in (self.db, "file:" + self.db.replace("\\", "/") + "?mode=ro"):
                raise AssertionError("non-isolated DB access blocked")
            self.db_accesses.append((path, kwargs))
            return sqlite3.connect(path, *args, **kwargs)

        def gateway_call(handler, method, path, body=None):
            self.gateway_calls.append((method, path))
            self.assertEqual((method, path), ("POST", "/api/api-keys"))
            team_id = json.loads(body)["team_id"]
            kid, token = "generated-%d" % len(self.gateway_calls), "fake-generated-for-test"
            self.key(kid, token, team_id)
            self.con.commit()
            return 201, {"id": kid, "key": token, "created_at": "2026-01-01"}

        def client_call(action, cid, ctx):
            self.client_calls.append((action, cid, dict(ctx)))
            return {"ok": True, "card": ctx["card"], "card_id": ctx["card_id"], "key_id": ctx["key_id"],
                    "key_action": "bound" if action == "connect" else ("reuse" if ctx["key_id"] else "create")}

        def forward(handler, method):
            return handler._send_json(200, {"forwarded": method})

        fake_ccx = types.SimpleNamespace(APPLY={"codebuddy": True}, UNSUPPORTED={},
            BY_ID={"codebuddy": {"name": "CodeBuddy", "protos": ["chat_completions"]}},
            base_url=lambda *a: "http://unused.invalid/v1",
            plan=lambda cid, ctx: client_call("plan", cid, ctx),
            connect=lambda cid, ctx: client_call("connect", cid, ctx))
        patches = [patch.object(P, "DB_PATH", self.db), patch.object(P, "STATIC_DIR", self.temp.name),
                   patch.object(P, "GATEWAY", "http://127.0.0.1:1"),
                   patch.object(P, "BOOTSTRAP_FILE", os.path.join(self.temp.name, "not-a-real-config")),
                   patch.object(P, "SECRETS_DIR", os.path.join(self.temp.name, "no-secrets")),
                   patch.object(P, "read_secret", self.secret_reader), patch.object(P, "ccx", fake_ccx),
                   patch.object(P, "sqlite3", types.SimpleNamespace(connect=isolated_connect, Row=sqlite3.Row)),
                   patch.object(P, "token_is_admin", lambda token: token == "Bearer " + ADMIN),
                   patch.object(P.ProxyHandler, "_gateway_call", gateway_call),
                   patch.object(P.ProxyHandler, "_forward", forward)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietProxy)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def key(self, kid, token, team_id, **fields):
        columns = ["id", "key_hash", "team_id"] + list(fields)
        self.con.execute("INSERT INTO api_keys(%s) VALUES(%s)" % (",".join(columns), ",".join("?" * len(columns))),
                         [kid, hashlib.sha256(token.encode()).hexdigest(), team_id] + list(fields.values()))

    def channel(self, cid, team, name, proto, path, priority=10, enabled=1):
        self.con.execute("INSERT INTO upstream_channels VALUES(?,?,?,?,?,?,?,?)",
                         (cid, team, name, proto, self.upstream_url + path, "fake-ref-" + cid, priority, enabled))

    def dedicated(self, kid="dedicated-a", card="card-a", team="team-a", **fields):
        self.key(kid, "fake-plain-" + kid, team, **fields)
        self.con.execute("INSERT INTO api_key_meta VALUES(?,?,?,?,?)",
                         (kid, "Card · 一键接入", "fake-plain-" + kid, card, "2026-01-01"))
        self.con.commit()

    def call(self, path="/codebuddy/default/v1/models", token=FAKE_TOKEN, headers=None, body=None):
        h = dict(headers or {})
        if token:
            h["Authorization"] = "Bearer " + token
        raw = json.dumps(body).encode() if body is not None else None
        if raw is not None:
            h["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            conn.request("POST" if body is not None else "GET", path, body=raw, headers=h)
            response = conn.getresponse()
            data = response.read()
            return response.status, json.loads(data), dict(response.getheaders())
        finally:
            conn.close()

    def post(self, action, body, token=ADMIN):
        return self.call("/api/agent/clients/" + action, token=token, body=body)

    def ids(self, data):
        return [item["id"] for item in data["data"]]

    def test_memory_events_admin_only_and_parameters(self):
        snapshot = Mock(return_value={"events": [], "history": True})
        with patch.object(P.me, "snapshot", snapshot, create=True):
            for token in (None, FAKE_TOKEN):
                code, _, _ = self.call('/api/memory/events', token=token)
                self.assertIn(code, (401, 403))
            snapshot.assert_not_called()
            code, data, _ = self.call('/api/memory/events?limit=5&team_id=team-a&after=2026-01-01', token=ADMIN)
            self.assertEqual(code, 200, data)
            self.assertEqual(data['events'], [])
            snapshot.assert_called_once_with(limit='5', team_id='team-a', after='2026-01-01', vector=P.mv, profiles=P.layers)

    def test_memory_activity_admin_only_and_parameters(self):
        snapshot = Mock(return_value={"window_s": 60, "concurrency": 2, "inbound_rpm": 1.0})
        with patch.object(P.me, "activity_snapshot", snapshot, create=True):
            for token in (None, FAKE_TOKEN):
                code, _, _ = self.call('/api/memory/activity?window_s=60', token=token)
                self.assertIn(code, (401, 403))
            snapshot.assert_not_called()
            code, data, _ = self.call('/api/memory/activity?window_s=30', token=ADMIN)
            self.assertEqual(code, 200, data)
            self.assertEqual(data['concurrency'], 2)
            snapshot.assert_called_once_with(window_s='30')

    def test_models_json_and_no_credential_or_metadata_leak(self):
        status, data, headers = self.call()
        self.assertEqual(status, 200)
        self.assertEqual(data["object"], "list")
        self.assertEqual(self.ids(data), ["chat-model", "string-model"])
        self.assertEqual(set(data["data"][0]), {"id", "object", "created", "owned_by"})
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(int(headers["Content-Length"]), len(json.dumps(data, ensure_ascii=False).encode()))
        self.assertNotIn(FAKE_SECRET, json.dumps(data))
        path, upstream_headers = Upstream.requests[-1]
        self.assertEqual(path, "/chat/v1/models")
        self.assertEqual(upstream_headers["Authorization"], "Bearer " + FAKE_SECRET)
        self.assertNotIn(FAKE_TOKEN, json.dumps(upstream_headers))
        self.assertNotIn("X-Team-Id", upstream_headers)
        self.assertTrue(all(kwargs.get("uri") for _, kwargs in self.db_accesses))

    def test_auth_missing_and_invalid_never_discover(self):
        for token in (None, "fake-invalid"):
            with self.subTest(token=bool(token)):
                status, data, _ = self.call(token=token)
                self.assertEqual(status, 401)
                self.assertEqual(data["error"]["type"], "authentication_error")
        self.secret_reader.assert_not_called()
        self.assertEqual(Upstream.requests, [])

    def test_auth_disabled_revoked_expired_or_inactive_team(self):
        for field, value in (("enabled", 0), ("revoked_at", "2020-01-01"),
                             ("expires_at", "2020-01-01T00:00:00Z"), ("expires_at", "invalid-date")):
            with self.subTest(field=field, value=value):
                self.con.execute("UPDATE api_keys SET %s=? WHERE id='key-a'" % field, (value,))
                self.con.commit()
                self.assertEqual(self.call()[0], 401)
                self.con.execute("UPDATE api_keys SET enabled=1, revoked_at=NULL, expires_at=NULL WHERE id='key-a'")
        self.con.execute("UPDATE teams SET status='disabled' WHERE id='team-a'")
        self.con.commit()
        self.assertEqual(self.call()[0], 401)
        self.secret_reader.assert_not_called()

    def test_scope_and_revocation_are_not_cached(self):
        self.con.execute("UPDATE api_keys SET scopes='[\"mcp\"]' WHERE id='key-a'")
        self.con.commit()
        self.assertEqual(self.call()[0], 403)
        self.con.execute("UPDATE api_keys SET scopes='[\"gateway\"]' WHERE id='key-a'")
        self.con.commit()
        self.assertEqual(self.call()[0], 200)
        self.con.execute("UPDATE api_keys SET revoked_at='2020-01-01' WHERE id='key-a'")
        self.con.commit()
        self.assertEqual(self.call()[0], 401)

    def test_x_api_key_and_dual_header_resolution(self):
        self.assertEqual(self.call(token=None, headers={"X-Api-Key": FAKE_TOKEN})[0], 200)
        self.assertEqual(self.call(token="invalid-upstream-token", headers={"X-Api-Key": FAKE_TOKEN})[0], 200)

    def test_team_scope_ignores_spoofed_team_header(self):
        status, data, _ = self.call(headers={"X-Team-Id": "team-b"})
        self.assertEqual(status, 200)
        self.assertNotIn("other-team-model", self.ids(data))
        self.assertEqual(self.ids(self.call(token=OTHER_TOKEN)[1]), ["other-team-model"])

    def test_alias_precedence_name_and_priority(self):
        self.channel("preferred", "team-a", "default", "chat_completions", "/array/v1", 1)
        self.con.execute("INSERT INTO channel_aliases VALUES('team-a','default','chat_completions','chat')")
        self.con.commit()
        self.assertEqual(self.ids(self.call()[1]), ["chat-model", "string-model"])
        self.assertEqual(self.ids(self.call("/dsh/default/v1/models")[1]), ["chat-model", "string-model"])
        self.con.execute("DELETE FROM channel_aliases")
        self.con.commit()
        self.assertEqual(self.ids(self.call()[1]), ["array-model", "object-model"])
        self.assertEqual(self.ids(self.call("/codebuddy/main/v1/models")[1]), ["chat-model", "string-model"])

    def test_no_cross_team_protocol_or_disabled_alias_fallback(self):
        for target in ("other", "responses", "disabled"):
            with self.subTest(target=target):
                self.con.execute("DELETE FROM channel_aliases")
                if target == "disabled":
                    self.channel("disabled", "team-a", "off", "chat_completions", "/chat/v1", enabled=0)
                self.con.execute("INSERT INTO channel_aliases VALUES('team-a','default','chat_completions',?)", (target,))
                self.con.commit()
                self.assertEqual(self.call()[0], 404)
        self.secret_reader.assert_not_called()
        self.assertEqual(Upstream.requests, [])

    def test_plain_trailing_query_and_protocol_defaults(self):
        for path in ("/v1/models", "/codebuddy/default/v1/models/?unused=1"):
            self.assertEqual(self.call(path)[0], 200)
        self.assertEqual(self.ids(self.call("/codex/default/v1/models")[1]), ["responses-model"])
        self.assertEqual(self.ids(self.call("/codebuddy/default/v1/models?protocol=responses")[1]), ["responses-model"])
        self.assertEqual(self.call("/codebuddy/default/v1/models?protocol=invalid")[0], 400)
        self.assertEqual(self.call("/codebuddy/missing/v1/models")[0], 404)
        status, data, _ = self.call("/claude-code/default/v1/models")
        self.assertEqual((status, self.ids(data)), (200, ["claude-test"]))
        path, headers = Upstream.requests[-1]
        self.assertEqual(path, "/v1/models")
        self.assertEqual(headers["X-Api-Key"], FAKE_SECRET)
        self.assertEqual(headers["Anthropic-Version"], "2023-06-01")
        self.assertNotIn("Authorization", headers)

    def test_anthropic_pagination_is_bounded_and_complete(self):
        self.con.execute("UPDATE upstream_channels SET base_url=? WHERE id='anthropic'", (self.upstream_url + "/anthropic-paged/v1",))
        self.con.commit()
        status, data, _ = self.call("/claude-code/default/v1/models")
        self.assertEqual((status, self.ids(data)), (200, ["page-one", "page-two"]))
        self.assertEqual(Upstream.requests[-1][0], "/anthropic-paged/v1/models?after_id=page+one%2F%2B")
        self.con.execute("UPDATE upstream_channels SET base_url=? WHERE id='anthropic'", (self.upstream_url + "/anthropic-loop/v1",))
        self.con.commit()
        self.assertEqual(self.call("/claude-code/default/v1/models")[0], 502)
        self.assertEqual(sum(r[0].startswith("/anthropic-loop/") for r in Upstream.requests), 2)

    def test_no_enabled_channel_and_missing_credentials(self):
        self.con.execute("UPDATE upstream_channels SET enabled=0 WHERE team_id='team-a'")
        self.con.commit()
        self.assertEqual(self.call()[0], 404)
        self.secret_reader.assert_not_called()
        self.con.execute("UPDATE upstream_channels SET enabled=1 WHERE id='chat'")
        self.con.commit()
        self.secret_reader.return_value = None
        self.assertEqual(self.call()[0], 502)
        self.assertEqual(Upstream.requests, [])

    def test_upstream_failures_are_json_and_redacted(self):
        for path in ("/error/v1", "/html/v1", "/bad/v1", "/disconnect/v1", "/large/v1", "/paged/v1"):
            with self.subTest(path=path):
                self.con.execute("UPDATE upstream_channels SET base_url=? WHERE id='chat'", (self.upstream_url + path,))
                self.con.commit()
                status, data, headers = self.call()
                self.assertEqual(status, 502)
                self.assertEqual(data["error"]["type"], "upstream_error")
                self.assertIn("application/json", headers["Content-Type"])
                self.assertNotIn(FAKE_SECRET, json.dumps(data))
                self.assertNotIn(self.upstream_url, json.dumps(data))

    def test_redirect_does_not_forward_upstream_credentials(self):
        self.con.execute("UPDATE upstream_channels SET base_url=? WHERE id='chat'", (self.upstream_url + "/redirect/v1",))
        self.con.commit()
        self.assertEqual(self.call()[0], 502)
        self.assertEqual([r[0] for r in Upstream.requests], ["/redirect/v1/models"])

    def test_models_suffix_and_invalid_base(self):
        self.con.execute("UPDATE upstream_channels SET base_url=? WHERE id='chat'", (self.upstream_url + "/chat/v1/models/",))
        self.con.commit()
        self.assertEqual(self.call()[0], 200)
        self.assertEqual(Upstream.requests[-1][0], "/chat/v1/models")
        for base in ("file:///tmp/fake", self.upstream_url + "?token=fake", "http://user:fake@localhost/v1"):
            self.con.execute("UPDATE upstream_channels SET base_url=? WHERE id='chat'", (base,))
            self.con.commit()
            self.assertEqual(self.call()[0], 502)

    def test_db_failure_is_generic_and_does_not_create_db(self):
        self.con.execute("DROP TABLE channel_aliases")
        self.con.commit()
        status, data, _ = self.call()
        self.assertEqual(status, 503)
        self.assertNotIn("channel_aliases", json.dumps(data))
        self.secret_reader.assert_not_called()
        absent = os.path.join(self.temp.name, "must-not-create.sqlite")
        with patch.object(P, "DB_PATH", absent), patch.object(P, "sqlite3", sqlite3):
            self.assertEqual(self.call()[0], 503)
        self.assertFalse(os.path.exists(absent))

    def test_other_prefixed_get_routes_keep_forwarding(self):
        status, data, _ = self.call("/codebuddy/default/v1/something-else")
        self.assertEqual((status, data), (200, {"forwarded": "GET"}))

    def test_prepare_is_admin_only_and_returns_identifiers_only(self):
        self.assertEqual(self.post("prepare", {"card_id": "card-a"}, token=FAKE_TOKEN)[0], 401)
        status, data, _ = self.post("prepare", {"card_id": "card-a"})
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"ok", "card_id", "card", "key_id"})
        self.assertEqual((data["card_id"], data["card"]), ("card-a", "Card A"))
        self.assertEqual(self.post("prepare", {"card_id": "card-a"})[1]["key_id"], data["key_id"])
        self.assertEqual(len(self.gateway_calls), 1)
        self.assertEqual(self.client_calls, [])
        self.assertNotIn("fake-generated", json.dumps(data))
        row = self.con.execute("SELECT identity_card_id FROM api_key_meta WHERE key_id=?", (data["key_id"],)).fetchone()
        self.assertEqual(row[0], "card-a")

    def test_prepare_rejects_archived_card_or_inactive_team(self):
        self.assertEqual(self.post("prepare", {"card_id": "card-old"})[0], 400)
        self.assertEqual(self.post("prepare", {"card_id": "missing"})[0], 400)
        self.con.execute("UPDATE teams SET status='archived' WHERE id='team-a'")
        self.con.commit()
        self.assertEqual(self.post("prepare", {"card_id": "card-a"})[0], 400)
        self.assertEqual(self.gateway_calls, [])

    def connect_body(self, key_id="dedicated-a"):
        return {"client": "codebuddy", "card_id": "card-a", "channel_id": "chat", "model": "test-model", "key_id": key_id}

    def test_connect_requires_exact_prepared_key_and_card(self):
        self.dedicated()
        self.dedicated("newer-key", card="card-a", created_at="2030-01-01")
        self.dedicated("card-b-key", card="card-b")
        body = self.connect_body()
        body.pop("key_id")
        self.assertEqual(self.post("connect", body)[0], 400)
        self.assertEqual(self.post("connect", self.connect_body("card-b-key"))[0], 400)
        status, data, _ = self.post("connect", self.connect_body())
        self.assertEqual((status, data["key_id"], data["key_action"]), (200, "dedicated-a", "bound"))
        self.assertEqual(self.client_calls[-1][2]["key"], "fake-plain-dedicated-a")
        self.assertEqual(self.gateway_calls, [])

    def test_connect_rejects_cross_team_revoked_expired_disabled_or_rebound(self):
        self.dedicated()
        for field, value, reset in (("team_id", "team-b", "team-a"), ("enabled", 0, 1),
                                    ("revoked_at", "2020-01-01", None), ("expires_at", "2020-01-01", None),
                                    ("identity_card_id", "card-b", None)):
            with self.subTest(field=field):
                self.con.execute("UPDATE api_keys SET %s=? WHERE id='dedicated-a'" % field, (value,))
                self.con.commit()
                self.assertEqual(self.post("connect", self.connect_body())[0], 400)
                self.con.execute("UPDATE api_keys SET %s=? WHERE id='dedicated-a'" % field, (reset,))
                self.con.commit()
        self.con.execute("UPDATE api_key_meta SET display_name='ordinary key' WHERE key_id='dedicated-a'")
        self.con.commit()
        self.assertEqual(self.post("connect", self.connect_body())[0], 400)
        self.con.execute("UPDATE api_key_meta SET display_name='Card · 一键接入', plaintext='fake-stale-value' WHERE key_id='dedicated-a'")
        self.con.commit()
        self.assertEqual(self.post("connect", self.connect_body())[0], 400)
        self.assertEqual(self.client_calls, [])
        self.assertEqual(self.gateway_calls, [])

    def test_plan_does_not_create_and_connect_cannot_cross_team_channel(self):
        status, data, _ = self.post("plan", {k: v for k, v in self.connect_body().items() if k != "key_id"})
        self.assertEqual((status, data["key_action"]), (200, "create"))
        self.assertEqual(self.gateway_calls, [])
        self.dedicated()
        self.assertEqual(self.post("plan", self.connect_body())[1]["key_action"], "reuse")
        self.assertEqual(self.post("plan", self.connect_body("unrelated"))[0], 400)
        body = self.connect_body()
        body["channel_id"] = "other"
        self.assertEqual(self.post("connect", body)[0], 400)

    def test_legacy_api_keys_schema_without_native_card_column(self):
        self.con.execute("ALTER TABLE api_keys DROP COLUMN identity_card_id")
        self.con.commit()
        status, prepared, _ = self.post("prepare", {"card_id": "card-a"})
        self.assertEqual(status, 200)
        self.assertEqual(self.post("prepare", {"card_id": "card-a"})[1]["key_id"], prepared["key_id"])
        self.assertEqual(self.post("connect", self.connect_body(prepared["key_id"]))[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
