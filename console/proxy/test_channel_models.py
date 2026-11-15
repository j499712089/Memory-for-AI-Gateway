# -*- coding: utf-8 -*-
"""上游通道多模型单测：模型清单整理、按模型选通道、/v1/models 并集、通道增改的 models 字段、拉取上游模型列表。

全部用临时目录里的临时库和假上游：不碰线上网关库、不发真实网络请求、不写 DPAPI 密钥。

运行（cwd = F:\\memory_console\\proxy）：
  python -I -m unittest discover -s . -p test_channel_models.py -v
"""
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

_spec = importlib.util.spec_from_file_location("gateway_proxy_channel_models", _HERE / "gateway-proxy.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)

SCHEMA = """
CREATE TABLE teams(id TEXT PRIMARY KEY, status TEXT);
CREATE TABLE upstream_channels(
  id TEXT PRIMARY KEY, team_id TEXT, name TEXT NOT NULL, protocol TEXT NOT NULL, base_url TEXT NOT NULL,
  model TEXT NOT NULL, api_key_ref TEXT NOT NULL, capabilities_json TEXT NOT NULL DEFAULT '{}',
  priority INTEGER NOT NULL DEFAULT 100, enabled INTEGER NOT NULL DEFAULT 1, failover_channel_id TEXT,
  source TEXT NOT NULL DEFAULT 'models.json', created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '');
CREATE TABLE channel_aliases(id TEXT PRIMARY KEY, team_id TEXT, alias_name TEXT, protocol TEXT,
  target_channel_id TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE api_keys(key_hash TEXT, team_id TEXT, scopes TEXT, enabled INTEGER, revoked_at TEXT, expires_at TEXT);
"""
TOKEN = "unit-test-token"          # 合成值，不是真实 Key


def make_db(path, channels=(), teams=("t1",)):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for t in teams:
        con.execute("INSERT INTO teams VALUES(?,?)", (t, "active"))
    con.execute("INSERT INTO api_keys VALUES(?,?,?,1,NULL,NULL)",
                (hashlib.sha256(TOKEN.encode()).hexdigest(), teams[0], '["gateway"]'))
    for i, c in enumerate(channels):
        con.execute("INSERT INTO upstream_channels(id,team_id,name,protocol,base_url,model,api_key_ref,"
                    "capabilities_json,priority,enabled,source,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (c.get("id", "ch%d" % i), c.get("team", teams[0]), c["name"], c.get("proto", "chat_completions"),
                     c.get("base", "https://up.example.com/v1"), c["model"], c.get("ref", "ref%d" % i),
                     c.get("caps", "{}"), c.get("pri", 10), c.get("enabled", 1), c.get("source", "panel"),
                     "2026-01-%02d" % (i + 1)))
    con.commit()
    con.close()


class Stub(gp.ProxyHandler):
    """不走 socket：请求体放 rfile，响应收进 self.sent。"""

    def __init__(self, path, body=None, auth=None):
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        self.path = path
        self.headers = {"Content-Length": str(len(raw))}
        if auth:
            self.headers["Authorization"] = "Bearer " + auth
        self.rfile = io.BytesIO(raw)
        self.sent = []

    def _send_json(self, code, obj):
        self.sent.append((code, obj))


class FakeResp:
    def __init__(self, payload):
        self.raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")

    def read(self, n=-1):
        return self.raw if n is None or n < 0 else self.raw[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """按顺序返回预设的响应（字典=JSON，Exception=抛出），并记下每次的请求。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return FakeResp(r)


# ---------------------------------------------------------------- 清单整理
class ModelListHelpers(unittest.TestCase):
    def test_clean_strips_dedupes_keeps_order(self):
        self.assertEqual(gp.clean_model_list([" a ", "b", "a", "", "  ", "c"]), ["a", "b", "c"])
        self.assertEqual(gp.clean_model_list(None), [])

    def test_clean_rejects_bad_input(self):
        for bad in ("gpt-5", {"a": 1}, [1, 2], ["ok", None], ["a\nb"], ["x" * 201]):
            with self.assertRaises(ValueError):
                gp.clean_model_list(bad)
        with self.assertRaises(ValueError):
            gp.clean_model_list(["m%d" % i for i in range(501)])
        self.assertEqual(len(gp.clean_model_list(["m%d" % i for i in range(500)])), 500)

    def test_merge_keeps_other_keys_and_survives_garbage(self):
        merged = json.loads(gp.merge_models_into_caps('{"supportsImages": true, "models": ["old"]}', ["a", "b"]))
        self.assertEqual(merged, {"supportsImages": True, "models": ["a", "b"]})
        for junk in ("", None, "not json", "[1,2]", "42"):
            self.assertEqual(json.loads(gp.merge_models_into_caps(junk, ["x"])), {"models": ["x"]})

    def test_saved_models_and_channel_ids(self):
        self.assertEqual(gp.saved_models('{"models":["b","c"]}'), ["b", "c"])
        for junk in ('{}', '', None, 'oops', '{"models": "x"}', '{"models": [1]}'):
            self.assertEqual(gp.saved_models(junk), [])
        # 默认模型一定在前面，清单里重复的不再出现
        self.assertEqual(gp.channel_model_ids("a", '{"models":["b","a","c"]}'), ["a", "b", "c"])
        self.assertEqual(gp.channel_model_ids("", '{"models":["b"]}'), ["b"])
        self.assertEqual(gp.channel_model_ids("a", "{}"), ["a"])


# ---------------------------------------------------------------- 按模型选通道
class PickChannel(unittest.TestCase):
    ROWS = [("fast", "m-fast", '{"models":["m-mini","m-flash"]}'),
            ("big", "m-big", '{"models":["m-flash","M-Pro"]}'),
            ("default", "m-def", "{}")]

    def test_matches_saved_list_not_just_default(self):
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, "m-mini"), "fast")
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, "m-big"), "big")
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, "m-def"), "default")

    def test_same_model_in_two_channels_goes_to_higher_priority(self):
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, "m-flash"), "fast")          # rows 已按优先级排好

    def test_default_model_match_beats_an_earlier_channels_list(self):
        # 老规则不能被清单抢走：大浪（优先级高）的清单里也有 gpt-6-astra，但「自媒体」的默认模型就是它 → 仍走自媒体
        rows = [("dalang", "gpt-6.1-sol", '{"models":["gpt-6-astra","gpt-6.1-sol"]}'),
                ("zmt", "gpt-6-astra", "{}")]
        self.assertEqual(gp.pick_channel_for_model(rows, "gpt-6-astra"), "zmt")
        self.assertEqual(gp.pick_channel_for_model(rows, "gpt-6.1-sol"), "dalang")
        # 两条都把它当默认模型 → 按优先级
        self.assertEqual(gp.pick_channel_for_model([("p", "m", "{}"), ("q", "m", "{}")], "m"), "p")

    def test_list_ties_break_by_priority_then_name_not_by_row_order(self):
        # 全局通道镜像到各团队的先后不同，行顺序（按建的时间）会不一样；同一个模型在哪个团队都该走同一条通道
        a = ("zeta", "d1", '{"models":["shared"]}', 10)
        b = ("alpha", "d2", '{"models":["shared"]}', 10)
        c = ("mid", "d3", '{"models":["shared"]}', 5)
        self.assertEqual(gp.pick_channel_for_model([a, b], "shared"), "alpha")
        self.assertEqual(gp.pick_channel_for_model([b, a], "shared"), "alpha")
        self.assertEqual(gp.pick_channel_for_model([a, b, c], "shared"), "mid")            # 优先级数字小的先
        self.assertEqual(gp.pick_channel_for_model([c, b, a], "shared"), "mid")
        # 大小写那一档同理
        d = ("zeta", "d1", '{"models":["Shared-X"]}', 10)
        e = ("alpha", "d2", '{"models":["SHARED-x"]}', 10)
        self.assertEqual(gp.pick_channel_for_model([d, e], "shared-x"), "alpha")
        self.assertEqual(gp.pick_channel_for_model([e, d], "shared-x"), "alpha")

    def test_case_insensitive_second_pass(self):
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, "m-pro"), "big")
        # 大小写完全一致的优先于忽略大小写的
        rows = [("a", "x", '{"models":["GPT-5"]}'), ("b", "x", '{"models":["gpt-5"]}')]
        self.assertEqual(gp.pick_channel_for_model(rows, "gpt-5"), "b")

    def test_falls_back_to_default_name_then_first(self):
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, "never-heard"), "default")
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, ""), "default")
        self.assertEqual(gp.pick_channel_for_model(self.ROWS, None), "default")
        rows = [("one", "m1", "{}"), ("two", "m2", "{}")]
        self.assertEqual(gp.pick_channel_for_model(rows, "zzz"), "one")

    def test_legacy_rows_behave_exactly_like_before(self):
        rows = [("one", "m1", "{}"), ("two", "m2", "{}"), ("default", "m3", "{}")]
        self.assertEqual(gp.pick_channel_for_model(rows, "m2"), "two")
        self.assertEqual(gp.pick_channel_for_model(rows, "other"), "default")

    def test_empty(self):
        self.assertIsNone(gp.pick_channel_for_model([], "m"))


class UnifiedRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "gw.db")
        make_db(self.db, [
            {"name": "ds", "model": "deepseek-flash", "caps": '{"models":["deepseek-v4-pro"]}', "pri": 10},
            {"name": "gpt 5", "model": "gpt-6", "caps": '{"models":["gpt-6.1-sol"]}', "pri": 20},
            {"name": "off", "model": "disabled-m", "caps": '{"models":["off-m"]}', "pri": 1, "enabled": 0},
            {"name": "resp", "model": "r1", "proto": "responses", "pri": 10},
        ])
        p = patch.object(gp, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)

    def test_routes_by_saved_model(self):
        new, pick = gp.unified_route("/v1/chat/completions", "t1", "deepseek-v4-pro")
        self.assertEqual((new, pick), ("/codebuddy/ds/v1/chat/completions", "ds"))
        new, pick = gp.unified_route("/v1/chat/completions?x=1", "t1", "gpt-6.1-sol")
        self.assertEqual((new, pick), ("/codebuddy/gpt%205/v1/chat/completions?x=1", "gpt 5"))

    def test_disabled_channel_never_picked_and_protocol_isolated(self):
        self.assertEqual(gp.unified_route("/v1/chat/completions", "t1", "off-m")[1], "ds")     # 停用的不算，兜底第一条
        self.assertEqual(gp.unified_route("/v1/responses", "t1", "deepseek-flash")[1], "resp")
        self.assertEqual(gp.unified_route("/v1/messages", "t1", "x"), (False, "anthropic_messages"))

    def test_not_unified_path_or_no_team(self):
        self.assertEqual(gp.unified_route("/codex/x/v1/responses", "t1", "m"), (None, None))
        self.assertEqual(gp.unified_route("/v1/chat/completions", "", "m"), (None, None))


# ---------------------------------------------------------------- 增改通道的 models 字段
class ChannelWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "gw.db")
        make_db(self.db, [{"id": "c1", "name": "ds", "model": "m1", "caps": '{"supportsImages":true,"models":["old"]}'}],
                teams=("t1", "t2"))
        for p in (patch.object(gp, "DB_PATH", self.db),
                  patch.object(gp, "SECRETS_DIR", self.tmp.name),
                  patch.object(gp, "store_secret", return_value="ref-new")):
            p.start()
            self.addCleanup(p.stop)

    def caps(self, cid="c1"):
        con = sqlite3.connect(self.db)
        try:
            return json.loads(con.execute("SELECT capabilities_json FROM upstream_channels WHERE id=?", (cid,)).fetchone()[0])
        finally:
            con.close()

    def test_patch_models_merges_and_keeps_other_keys(self):
        h = Stub("/api/upstream-channels/c1", {"models": ["m1", "m2", "m2", " m3 "]})
        h._channel_write("PATCH")
        self.assertEqual(h.sent[0][0], 200)
        self.assertEqual(self.caps(), {"supportsImages": True, "models": ["m1", "m2", "m3"]})

    def test_patch_without_models_leaves_list_alone(self):
        h = Stub("/api/upstream-channels/c1", {"model": "m9", "priority": 3})
        h._channel_write("PATCH")
        self.assertEqual(h.sent[0][0], 200)
        self.assertEqual(self.caps()["models"], ["old"])

    def test_patch_empty_list_clears(self):
        Stub("/api/upstream-channels/c1", {"models": []})._channel_write("PATCH")
        self.assertEqual(self.caps(), {"supportsImages": True, "models": []})

    def test_bad_models_rejected_before_anything_is_written(self):
        for bad in ("gpt-5", [1], ["a\tb"]):
            h = Stub("/api/upstream-channels/c1", {"models": bad})
            h._channel_write("PATCH")
            self.assertEqual(h.sent[0][0], 400, bad)
        self.assertEqual(self.caps()["models"], ["old"])
        h = Stub("/api/upstream-channels", {"name": "n", "protocol": "chat_completions", "base_url": "https://a.b/v1",
                                          "model": "m", "api_key": "k", "models": "oops"})
        with patch.object(gp, "store_secret") as ss:
            h._channel_write("POST")
        self.assertEqual(h.sent[0][0], 400)
        ss.assert_not_called()                                       # 校验失败时不能留下孤儿密钥文件

    def test_post_with_models_and_mirrors_follow(self):
        h = Stub("/api/upstream-channels", {"name": "new", "protocol": "chat_completions", "base_url": "https://a.b/v1/",
                                          "model": "m", "api_key": "k", "models": ["m", "n"], "team_id": "t1"})
        h._channel_write("POST")
        code, out = h.sent[0]
        self.assertEqual(code, 201)
        self.assertEqual(self.caps(out["id"]), {"models": ["m", "n"]})
        con = sqlite3.connect(self.db)
        mirror = con.execute("SELECT capabilities_json FROM upstream_channels WHERE source=?",
                             (gp.MIRROR_PREFIX + out["id"],)).fetchone()
        con.close()
        self.assertIsNotNone(mirror)                                  # t2 里有镜像，而且带着同一份清单
        self.assertEqual(json.loads(mirror[0]), {"models": ["m", "n"]})

    def test_list_returns_models_and_hides_mirrors(self):
        Stub("/api/upstream-channels/c1", {"models": ["m1", "m2"]})._channel_write("PATCH")
        h = Stub("/api/upstream-channels")
        h._channels_list()
        code, out = h.sent[0]
        self.assertEqual(code, 200)
        self.assertEqual([c["id"] for c in out["channels"]], ["c1"])
        self.assertEqual(out["channels"][0]["models"], ["m1", "m2"])
        self.assertNotIn('"api_key"', json.dumps(out))          # 只有 api_key_ref/has_key，永远没有密钥本身


# ---------------------------------------------------------------- /v1/models
class ModelsEndpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "gw.db")
        make_db(self.db, [
            {"name": "A", "model": "a1", "caps": '{"models":["a2","a3"]}', "pri": 5},
            {"name": "B", "model": "b1", "caps": "{}", "pri": 10},
            {"name": "C", "model": "c1", "caps": '{"models":["c2"]}', "pri": 20, "enabled": 0},
        ])
        p = patch.object(gp, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)

    def ids(self, path):
        h = Stub(path, auth=TOKEN)
        h._models()
        code, out = h.sent[0]
        return code, [m["id"] for m in out["data"]] if code == 200 else out

    def test_unified_entry_lists_union_of_enabled_channels(self):
        code, ids = self.ids("/v1/models")
        self.assertEqual((code, ids), (200, ["a1", "a2", "a3", "b1"]))          # 停用的 C 不出现；没清单的 B 贡献默认模型

    def test_named_channel_with_list_answers_locally(self):
        with patch("urllib.request.build_opener", side_effect=AssertionError("不该去问上游")):
            code, ids = self.ids("/codebuddy/A/v1/models")
        self.assertEqual((code, ids), (200, ["a1", "a2", "a3"]))

    def test_named_channel_without_list_still_asks_upstream(self):
        opener = FakeOpener({"data": [{"id": "live-1"}, {"id": "live-2"}]})
        with patch.object(gp, "read_secret", return_value="sk-test"), \
                patch("urllib.request.build_opener", return_value=opener):
            code, ids = self.ids("/codebuddy/B/v1/models")
        self.assertEqual((code, ids), (200, ["live-1", "live-2"]))
        self.assertEqual(opener.requests[0].full_url, "https://up.example.com/v1/models")

    def test_no_lists_anywhere_keeps_old_live_behaviour(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE upstream_channels SET capabilities_json='{}'")
        con.commit()
        con.close()
        opener = FakeOpener({"data": [{"id": "live-x"}]})
        with patch.object(gp, "read_secret", return_value="sk-test"), \
                patch("urllib.request.build_opener", return_value=opener):
            code, ids = self.ids("/v1/models")
        self.assertEqual((code, ids), (200, ["live-x"]))

    def test_requires_valid_key(self):
        h = Stub("/v1/models", auth="wrong")
        h._models()
        self.assertEqual(h.sent[0][0], 401)


# ---------------------------------------------------------------- 拉上游模型列表
def http_error(code, body=b"{}"):
    return urllib.error.HTTPError("https://up.example.com/v1/models", code, "x", {}, io.BytesIO(body))


class FetchUpstreamModels(unittest.TestCase):
    def test_openai_style_list_sorted_deduped(self):
        op = FakeOpener({"object": "list", "data": [{"id": "b"}, {"id": "a"}, {"id": "b"}, {"name": "models/c"}, {"x": 1}, 5]})
        r = gp.fetch_upstream_models("https://up.example.com/v1/", "sk-secret", "chat_completions", opener=op)
        self.assertEqual((r["ok"], r["models"], r["count"]), (True, ["a", "b", "c"], 3))
        self.assertNotIn("partial", r)
        req = op.requests[0]
        self.assertEqual(req.full_url, "https://up.example.com/v1/models")
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-secret")
        self.assertIsNone(req.get_header("X-api-key"))
        self.assertIn("Mozilla", req.get_header("User-agent"))

    def test_bare_list_and_models_key(self):
        self.assertEqual(gp.fetch_upstream_models("https://u.x/v1", "k", opener=FakeOpener(["m1", "m2"]))["models"], ["m1", "m2"])
        self.assertEqual(gp.fetch_upstream_models("https://u.x/v1", "k", opener=FakeOpener({"models": [{"id": "m"}]}))["models"], ["m"])

    def test_base_url_already_ending_in_models(self):
        op = FakeOpener({"data": []})
        gp.fetch_upstream_models("https://u.x/v1/models", "k", opener=op)
        self.assertEqual(op.requests[0].full_url, "https://u.x/v1/models")

    def test_http_error_is_reported_and_key_is_masked(self):
        op = FakeOpener(http_error(401, b'{"error":"bad key sk-secret"}'))
        r = gp.fetch_upstream_models("https://u.x/v1", "sk-secret", opener=op)
        self.assertEqual((r["ok"], r["status"], r["models"]), (False, 401, []))
        self.assertIn("401", r["message"])
        self.assertNotIn("sk-secret", r["message"])

    def test_connection_failure_and_bad_payloads(self):
        r = gp.fetch_upstream_models("https://u.x/v1", "sk-secret", opener=FakeOpener(OSError("boom sk-secret")))
        self.assertFalse(r["ok"])
        self.assertNotIn("sk-secret", r["message"])
        self.assertFalse(gp.fetch_upstream_models("https://u.x/v1", "k", opener=FakeOpener(b"<html>login</html>"))["ok"])
        self.assertFalse(gp.fetch_upstream_models("https://u.x/v1", "k", opener=FakeOpener({"data": "nope"}))["ok"])

    def test_rejects_unsafe_base_urls(self):
        for bad in ("", "ftp://u.x", "file:///etc/passwd", "https://user:pw@u.x/v1", "not a url"):
            r = gp.fetch_upstream_models(bad, "k", opener=FakeOpener(AssertionError("不该发请求")))
            self.assertFalse(r["ok"], bad)

    def test_anthropic_root_url_headers_and_pagination(self):
        op = FakeOpener({"data": [{"id": "claude-a"}], "has_more": True, "last_id": "claude-a"},
                        {"data": [{"id": "claude-b"}], "has_more": False})
        r = gp.fetch_upstream_models("https://api.anthropic.com", "sk-ant", "anthropic_messages", opener=op)
        self.assertEqual((r["ok"], r["models"]), (True, ["claude-a", "claude-b"]))
        self.assertEqual(op.requests[0].full_url, "https://api.anthropic.com/v1/models")
        self.assertEqual(op.requests[1].full_url, "https://api.anthropic.com/v1/models?after_id=claude-a")
        self.assertEqual(op.requests[0].get_header("X-api-key"), "sk-ant")
        self.assertEqual(op.requests[0].get_header("Anthropic-version"), "2023-06-01")

    def test_unsupported_pagination_is_flagged_partial_not_hidden(self):
        r = gp.fetch_upstream_models("https://u.x/v1", "k", opener=FakeOpener({"data": [{"id": "m1"}], "has_more": True}))
        self.assertEqual((r["ok"], r["models"], r.get("partial")), (True, ["m1"], True))
        self.assertIn("不完整", r["message"])

    def test_redirect_only_within_same_host(self):
        h = gp._SameHostRedirect()
        req = urllib.request.Request("http://u.x/v1/models")
        self.assertIsNone(h.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal"))
        self.assertIsNotNone(h.redirect_request(req, None, 301, "Moved", {}, "https://u.x/v1/models"))


if __name__ == "__main__":
    unittest.main()
