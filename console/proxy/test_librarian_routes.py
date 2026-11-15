# -*- coding: utf-8 -*-
"""记忆管理员「模型路由」回归测试（LIB-ROUTE-20261105）。

全部在临时目录里跑：memory_vector / memory_constellation 里所有指向 F:\\memory_plus 的落盘路径（向量库、
提炼记录、配置、网关库、星图库）都在 setUp 里换成临时目录，测完还原；线上数据一个字节都不读写。
上游用本机 http.server 假冒 OpenAI 兼容接口（/chat/completions 与 /models），按路径前缀区分不同「上游」。
运行：在 proxy 目录下 python -m unittest test_librarian_routes
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import memory_constellation as mc  # noqa: E402
import memory_vector as mv  # noqa: E402

try:
    import numpy as np
except ImportError:          # build() 本身要 numpy；没有就只跳过提炼相关的用例
    np = None

REAL_ROOT = os.path.normcase(os.path.abspath(mc.MEMORY_ROOT))
KEYS = {"ref-a": "sk-test-ALPHA-0123456789abcdef", "ref-b": "sk-test-BRAVO-0123456789abcdef",
        "ref-c": "sk-test-CHARLIE-0123456789abcd", "ref-m": "sk-test-MODELS-0123456789abcd"}


def fake_encode(texts):
    out = []
    for t in texts:
        rng = np.random.default_rng(int(hashlib.sha1(t.encode("utf-8")).hexdigest()[:8], 16))
        v = rng.standard_normal(384).astype("float32")
        out.append(v / np.linalg.norm(v))
    return np.vstack(out) if out else np.zeros((0, 384), "float32")


def distill_reply(payload):
    """假上游的默认回复：按来源标题给一条确定的条目；标题里带「空」的返回 []（让规则切分兜底）。"""
    user = next((m["content"] for m in payload["messages"] if m["role"] == "user"), "")
    m = re.search(r"「(.+?)」", user)
    title = m.group(1) if m else "无标题"
    if "空" in title:
        return "[]"
    return json.dumps([{"kind": "fact", "title": "提炼-" + title, "content": "内容-" + title,
                        "keywords": ["k1", "k2", "k3"]}], ensure_ascii=False)


class FakeUpstream:
    """按路径第一段区分上游：/<name>/v1/chat/completions、/<name>/v1/models。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls, self.gets = [], []
        self.inflight, self.max_inflight = {}, {}
        self.total, self.max_total = 0, 0
        self.behave = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj, headers=None):
                data = (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)).encode("utf-8")
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                name = self.path.split("/")[1]
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                auth = self.headers.get("Authorization") or ""
                b = outer.behave.get(name, {})
                with outer.lock:
                    outer.calls.append((name, payload, auth))
                    outer.inflight[name] = outer.inflight.get(name, 0) + 1
                    outer.max_inflight[name] = max(outer.max_inflight.get(name, 0), outer.inflight[name])
                    outer.total += 1
                    outer.max_total = max(outer.max_total, outer.total)
                    seq = b.get("statuses")
                    status = seq.pop(0) if seq else b.get("status", 200)
                try:
                    time.sleep(b.get("delay", 0))
                    if b.get("reject_extra") and ("thinking" in payload or "reasoning_effort" in payload):
                        return self._send(400, {"error": {"message": "unknown parameter: thinking"}})
                    if status != 200:
                        body = b.get("error_body", '{"error":{"message":"upstream says no"}}')
                        return self._send(status, body.replace("{AUTH}", auth))
                    reply = b.get("reply", distill_reply)
                    text = reply(payload) if callable(reply) else reply
                    return self._send(200, {"choices": [{"message": {"role": "assistant", "content": text}}]})
                finally:
                    with outer.lock:
                        outer.inflight[name] -= 1
                        outer.total -= 1

            def do_GET(self):
                name = self.path.split("/")[1]
                b = outer.behave.get(name, {})
                with outer.lock:
                    outer.gets.append((name, self.path, self.headers.get("Authorization") or ""))
                time.sleep(b.get("delay", 0))
                if b.get("redirect"):
                    return self._send(302, {}, {"Location": "http://example.invalid/steal"})
                st = b.get("models_status", 200)
                if st != 200:
                    return self._send(st, b.get("error_body", '{"error":"no"}').replace(
                        "{AUTH}", self.headers.get("Authorization") or ""))
                return self._send(200, {"object": "list", "data": b.get("models", [])})

        for _ in range(20):          # 避开 809x：那是「本机网关」的端口，会被判成不能用
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
            if not str(self.httpd.server_address[1]).startswith("809"):
                break
            self.httpd.server_close()
        self.httpd.daemon_threads = True
        self.httpd.handle_error = lambda request, client_address: None    # 客户端超时断开后写回失败：安静丢掉
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, name):
        return "http://127.0.0.1:%d/%s/v1" % (self.port, name)

    def posts(self, name=None):
        with self.lock:
            return [c for c in self.calls if name is None or c[0] == name]

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self._redirect_paths()
        self.db = self.root / ".runtime" / "memory-gateway.db"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self._make_db()
        self.up = FakeUpstream()
        self.addCleanup(self.up.stop)
        saved = (mv._secret_reader, mv._db_path, mv.BACKOFF_RANGE, dict(mv._model_state))
        self.addCleanup(self._restore_state, saved)
        mv.configure(lambda ref: KEYS.get(ref), str(self.db))
        mv.BACKOFF_RANGE = (0.05, 0.1)
        mv._store.update(emb=None, index=[], built_at=None)
        mv._build.update(running=False, done=0, total=0, phase="", started_at=None, last=None)
        mv._model_state.update(state="ready", error=None)
        mv._status_invalidate()
        mv._status_bg["busy"] = False
        mv._models_cache.clear()
        mv._extra_rejected.clear()
        self.sources = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(mv, "_pending_sources", return_value=0))

    def _restore_state(self, saved):
        mv._secret_reader, mv._db_path, mv.BACKOFF_RANGE = saved[:3]
        mv._model_state.clear()
        mv._model_state.update(saved[3])
        mv._store.update(emb=None, index=[], built_at=None)
        mv._status_invalidate()

    def _redirect_paths(self):
        """把两个模块里所有指向线上 F:\\memory_plus 的路径换到临时目录；测完还原。"""
        old = []
        for mod in (mv, mc):
            for name in dir(mod):
                v = getattr(mod, name)
                if not isinstance(v, str) or len(v) < 3 or "\n" in v:
                    continue
                p = os.path.normcase(os.path.abspath(v))
                if p == REAL_ROOT or p.startswith(REAL_ROOT + os.sep):
                    old.append((mod, name, v))
                    setattr(mod, name, str(self.root / os.path.relpath(p, REAL_ROOT)))
        self.addCleanup(lambda: [setattr(m, n, v) for m, n, v in old])
        for mod in (mv, mc):                 # 保险：再确认一遍没有漏网的线上路径
            for name in dir(mod):
                v = getattr(mod, name)
                if isinstance(v, str) and len(v) >= 3 and "\n" not in v:
                    p = os.path.normcase(os.path.abspath(v))
                    self.assertFalse(p.startswith(REAL_ROOT + os.sep) or p == REAL_ROOT, "%s 仍指向线上" % name)
        self.assertTrue(mv.VEC_DIR.startswith(str(self.root)))
        os.makedirs(mv.VEC_DIR, exist_ok=True)

    def _make_db(self):
        con = sqlite3.connect(self.db)
        con.executescript("""
            CREATE TABLE teams (id TEXT PRIMARY KEY, name TEXT, slug TEXT, description TEXT, visibility TEXT,
                                status TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE upstream_channels (id TEXT PRIMARY KEY, team_id TEXT, name TEXT, protocol TEXT,
                base_url TEXT, model TEXT, api_key_ref TEXT, capabilities_json TEXT, priority INTEGER,
                enabled INTEGER, failover_channel_id TEXT, source TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE identity_cards (id TEXT PRIMARY KEY, team_id TEXT, name TEXT, role TEXT,
                responsibilities TEXT, boundaries TEXT, status TEXT);
            INSERT INTO teams VALUES ('t1','B团队','b','','private','active','2026','2026');
            INSERT INTO teams VALUES ('t2','A团队','a','','private','active','2026','2026');
            INSERT INTO identity_cards VALUES ('card-1','t1','测试卡','dev','','','active');
        """)
        con.commit()
        con.close()

    def add_channel(self, cid, name, base_url, ref="ref-a", model="deepseek-v4-flash", team="t1",
                    protocol="chat_completions", enabled=1, source="panel"):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO upstream_channels VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cid, team, name, protocol, base_url, model, ref, "{}", 10, enabled, None, source,
                     "2026-11-01T00:00:00Z", "2026-11-01T00:00:00Z"))
        con.commit()
        con.close()

    def src(self, i, layer="l1", title=None):
        title = title or "文档%d" % i
        body = "正文 %d：这是第 %d 份纪要，用来测试提炼。" % (i, i)
        sid = ("conv:t1:team:%08d:20261101" % i) if layer == "conv" else "%s:doc%d" % (layer, i)
        return {"source_id": sid, "layer": layer, "title": title, "body": body,
                "modified": "2026-11-01T00:00:00Z", "team_id": "t1" if layer == "conv" else None,
                "card_id": None, "hash": mv._sha(title + "\n" + body)}

    def build(self, mode="llm", full=False):
        if np is None:
            self.skipTest("没有 numpy")
        with patch.object(mv, "_wait_model", return_value=True), \
                patch.object(mv, "encode", side_effect=fake_encode), \
                patch.object(mv, "_sources", side_effect=lambda conv_settle=None: [dict(s) for s in self.sources]), \
                patch.object(mv, "librarian_roster", return_value=("", {"public": (None, None)})), \
                patch.object(mv, "_raw_touch", return_value=None):
            return mv.build(mode, full=full)

    def snapshot(self):
        return [(it["type"], it["data"]["id"], it["data"]["title"], it["data"]["source_id"],
                 it["data"]["distilled_by"]) for it in mv._store["index"]]


class ConfigTest(Base):
    def test_old_config_gets_defaults(self):
        with open(mv.CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"mode": "rule", "channel_id": "ch-a", "model": "m1",
                       "routes": [{"channel_id": "ch-a", "model": "m1"}]}, f)
        cfg = mv.get_config()
        self.assertEqual(cfg["mode"], "rule")
        self.assertEqual(cfg["concurrency"], 3)
        self.assertEqual(cfg["route_strategy"], "failover")
        self.assertEqual(cfg["routes"], [{"channel_id": "ch-a", "model": "m1", "enabled": True, "reasoning": "",
                                          "vision": False, "max_parallel": 0, "timeout": 90}])
        cfg = mv.set_config({"auto_on_start": False})         # 老调用：只改一个老字段，不会把新字段弄坏
        self.assertEqual(cfg["concurrency"], 3)
        self.assertEqual(cfg["routes"][0]["timeout"], 90)
        self.assertFalse(mv.get_config()["auto_on_start"])

    def test_bad_values_in_file_fall_back(self):
        with open(mv.CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"concurrency": 99, "route_strategy": "zigzag",
                       "routes": [{"channel_id": "x", "model": "m", "timeout": 1, "reasoning": "extreme",
                                   "max_parallel": -1, "enabled": "yes"}]}, f)
        cfg = mv.get_config()
        self.assertEqual((cfg["concurrency"], cfg["route_strategy"]), (3, "failover"))
        r = cfg["routes"][0]
        self.assertEqual((r["timeout"], r["reasoning"], r["max_parallel"], r["enabled"]), (90, "", 0, True))

    def test_validation_400(self):
        bad = [{"concurrency": 0}, {"concurrency": 9}, {"concurrency": "abc"}, {"concurrency": 2.5},
               {"route_strategy": "zigzag"},
               {"routes": [{"channel_id": "a", "model": "m", "reasoning": "extreme"}]},
               {"routes": [{"channel_id": "a", "model": "m", "max_parallel": 9}]},
               {"routes": [{"channel_id": "a", "model": "m", "timeout": 5}]},
               {"routes": [{"channel_id": "a", "model": "m", "timeout": 301}]},
               {"routes": [{"channel_id": "a", "model": "m", "enabled": "yes"}]},
               {"routes": [{"channel_id": "a", "model": "m", "vision": 1}]}]
        for body in bad:
            with self.assertRaises(mc.ApiError, msg=str(body)) as cm:
                mv.set_config(body)
            self.assertEqual(cm.exception.status, 400)
            self.assertRegex(cm.exception.message, r"[一-鿿]")      # 中文原因

    def test_full_roundtrip_and_old_fields_follow_first(self):
        cfg = mv.set_config({"concurrency": 5, "route_strategy": "spread", "routes": [
            {"channel_id": "ch-a", "model": "m1", "reasoning": "high", "vision": True, "max_parallel": 2,
             "timeout": 120},
            {"channel_id": "ch-b", "model": "m2", "enabled": False}]})
        self.assertEqual((cfg["concurrency"], cfg["route_strategy"]), (5, "spread"))
        self.assertEqual((cfg["channel_id"], cfg["model"]), ("ch-a", "m1"))
        self.assertEqual(cfg["routes"][0], {"channel_id": "ch-a", "model": "m1", "enabled": True,
                                            "reasoning": "high", "vision": True, "max_parallel": 2, "timeout": 120})
        self.assertEqual(cfg["routes"][1]["enabled"], False)
        self.assertEqual(mv.get_config(), cfg)

    def test_status_shows_fields_and_skips_disabled_routes(self):
        self.add_channel("ch-a", "A", self.up.url("A"), ref="ref-a")
        self.add_channel("ch-b", "B", self.up.url("B"), ref="ref-b")
        mv.set_config({"mode": "rule", "routes": [
            {"channel_id": "ch-a", "model": "m1", "enabled": False},
            {"channel_id": "ch-b", "model": "m2", "reasoning": "low", "max_parallel": 1, "timeout": 30}]})
        st = mv.status()
        self.assertEqual(st["config"]["concurrency"], 3)
        self.assertEqual(st["config"]["routes"][0]["enabled"], False)
        self.assertEqual(st["routes"], [{"id": "ch-b", "name": "B", "model": "m2", "enabled": True,
                                         "reasoning": "low", "vision": False, "max_parallel": 1, "timeout": 30}])
        self.assertEqual(st["channel"]["id"], "ch-b")
        self.assertNotIn("sk-test", json.dumps(st, ensure_ascii=False))

    def test_all_routes_disabled_means_no_route(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        mv.set_config({"routes": [{"channel_id": "ch-a", "model": "m1", "enabled": False}]})
        self.assertEqual(mv._pick_routes(mv.get_config()), [])


class ConcurrencyTest(Base):
    def test_parallel_limit_and_same_result_as_serial(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        self.up.behave["A"] = {"delay": 0.25}
        self.sources = [self.src(i) for i in range(8)] + [self.src(8, title="空的纪要")]
        mv.set_config({"mode": "llm", "concurrency": 3, "routes": [{"channel_id": "ch-a", "model": "m1"}]})
        run = self.build()
        self.assertLessEqual(self.up.max_inflight["A"], 3)
        self.assertGreater(self.up.max_inflight["A"], 1)
        self.assertEqual((run["concurrency"], run["strategy"]), (3, "failover"))
        self.assertGreater(run["wall_ms"], 0)
        self.assertEqual((run["llm_calls"], run["llm_failures"]), (9, 0))
        self.assertEqual(mv._build["done"], 9)
        par, par_state = self.snapshot(), mv._read_state()["sources"]
        mv.set_config({"concurrency": 1})
        self.up.max_inflight.clear()
        run1 = self.build(full=True)
        self.assertEqual(self.up.max_inflight["A"], 1)
        self.assertEqual(run1["concurrency"], 1)
        self.assertEqual(self.snapshot(), par)                          # 条目、编号、顺序都一样
        self.assertEqual({k: (v["entries"], v["distilled_by"]) for k, v in mv._read_state()["sources"].items()},
                         {k: (v["entries"], v["distilled_by"]) for k, v in par_state.items()})
        self.assertEqual(par[-1][4], "rule")                            # 模型返回 [] 的纪要按规则切分兜底

    def test_max_parallel_per_route(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        self.up.behave["A"] = {"delay": 0.2}
        self.sources = [self.src(i) for i in range(4)]
        mv.set_config({"mode": "llm", "concurrency": 4,
                       "routes": [{"channel_id": "ch-a", "model": "m1", "max_parallel": 1}]})
        run = self.build()
        self.assertEqual(self.up.max_inflight["A"], 1)
        self.assertEqual(run["llm_calls"], 4)

    def test_rule_mode_never_calls_model(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        self.sources = [self.src(i) for i in range(3)]
        mv.set_config({"mode": "rule", "routes": [{"channel_id": "ch-a", "model": "m1"}]})
        run = self.build(mode="rule")
        self.assertEqual(self.up.posts(), [])
        self.assertEqual(run["llm_calls"], 0)
        self.assertEqual(run["wall_ms"], 0)
        self.assertTrue(all(x[4] == "rule" for x in self.snapshot()))


class RoutingTest(Base):
    def setUp(self):
        super().setUp()
        self.add_channel("ch-a", "A", self.up.url("A"), ref="ref-a")
        self.add_channel("ch-b", "B", self.up.url("B"), ref="ref-b")
        self.routes = [{"channel_id": "ch-a", "model": "m1"}, {"channel_id": "ch-b", "model": "m2"}]

    def test_failover_switches_on_failure(self):
        self.up.behave["A"] = {"status": 500}
        self.sources = [self.src(i) for i in range(4)]
        mv.set_config({"mode": "llm", "concurrency": 2, "routes": self.routes})
        run = self.build()
        self.assertEqual(len(self.up.posts("A")), 4)          # 500 不退避，直接换下一条
        self.assertEqual(len(self.up.posts("B")), 4)
        self.assertEqual(run["route_fail"], {"A": 4})
        self.assertEqual(run["route_ok"], {"B": 4})
        self.assertEqual((run["llm_calls"], run["llm_failures"]), (8, 4))
        self.assertTrue(all(x[4] == "llm:B" for x in self.snapshot()))

    def test_failover_uses_first_route_when_healthy(self):
        self.sources = [self.src(i) for i in range(4)]
        mv.set_config({"mode": "llm", "concurrency": 2, "routes": self.routes})
        self.build()
        self.assertEqual((len(self.up.posts("A")), len(self.up.posts("B"))), (4, 0))

    def test_spread_round_robin(self):
        self.sources = [self.src(i) for i in range(6)]
        mv.set_config({"mode": "llm", "concurrency": 2, "route_strategy": "spread", "routes": self.routes})
        run = self.build()
        self.assertEqual((len(self.up.posts("A")), len(self.up.posts("B"))), (3, 3))
        self.assertEqual(run["strategy"], "spread")

    def test_spread_falls_back_in_order(self):
        self.up.behave["A"] = {"status": 500}
        self.sources = [self.src(i) for i in range(6)]
        mv.set_config({"mode": "llm", "concurrency": 3, "route_strategy": "spread", "routes": self.routes})
        run = self.build()
        self.assertEqual((len(self.up.posts("A")), len(self.up.posts("B"))), (3, 6))
        self.assertEqual(run["route_ok"], {"B": 6})

    def test_429_backoff_then_switch(self):
        self.up.behave["A"] = {"status": 429}
        self.sources = [self.src(0)]
        mv.set_config({"mode": "llm", "routes": self.routes})
        t0 = time.time()
        run = self.build()
        self.assertGreaterEqual(time.time() - t0, 0.05)
        self.assertEqual(len(self.up.posts("A")), 2)           # 原调用 + 退避后重试 1 次
        self.assertEqual(len(self.up.posts("B")), 1)
        self.assertEqual((run["retries"], run["llm_failures"], run["llm_calls"]), (1, 2, 3))
        self.assertEqual(self.snapshot()[0][4], "llm:B")

    def test_503_retry_succeeds_on_same_route(self):
        self.up.behave["A"] = {"statuses": [503]}
        self.sources = [self.src(0)]
        mv.set_config({"mode": "llm", "routes": self.routes})
        run = self.build()
        self.assertEqual((len(self.up.posts("A")), len(self.up.posts("B"))), (2, 0))
        self.assertEqual(run["route_ok"], {"A": 1})
        self.assertEqual(self.snapshot()[0][4], "llm:A")

    def test_conv_failure_counting_unchanged(self):
        self.up.behave["A"] = {"status": 500}
        self.sources = [self.src(1, layer="conv", title="会话 · 测试")]
        mv.set_config({"mode": "llm", "routes": [{"channel_id": "ch-a", "model": "m1"}]})
        sid = self.sources[0]["source_id"]
        for n in (1, 2, 3):
            self.build()
            rec = mv._read_state()["sources"][sid]
            self.assertEqual((rec["fails"], rec["fail_hash"]), (n, self.sources[0]["hash"]))
        before = len(self.up.posts("A"))
        run = self.build()
        self.assertEqual(run.get("skipped_failing"), 1)         # 连续失败 3 次后搁置，不再白花钱
        self.assertEqual(len(self.up.posts("A")), before)


class ReasoningTest(Base):
    def test_mapping_table(self):
        f = mv._reasoning_extra
        self.assertEqual(f("deepseek-v4-flash", ""), ({}, None))
        self.assertEqual(f("deepseek-v4-flash", "high")[0], {"thinking": {"type": "enabled"}, "reasoning_effort": "high"})
        self.assertEqual(f("deepseek-flash", "off")[0], {"thinking": {"type": "disabled"}})
        self.assertEqual(f("kimi-k2.6", "off")[0], {"thinking": {"type": "disabled"}})
        self.assertEqual(f("kimi-k2.6", "medium")[0], {"thinking": {"type": "enabled"}})
        self.assertEqual(f("kimi-k3", "low")[0], {"reasoning_effort": "max"})
        self.assertEqual(f("gpt-5.1", "off")[0], {"reasoning_effort": "none"})
        self.assertEqual(f("gpt-5.1", "medium")[0], {"reasoning_effort": "medium"})
        self.assertEqual(f("o3-mini", "off"), ({"reasoning_effort": "low"}, f("o3-mini", "off")[1]))
        self.assertTrue(f("o3-mini", "off")[1])
        self.assertEqual(f("gpt-4o", "high")[0], {})
        self.assertTrue(f("gpt-4o", "high")[1])
        self.assertEqual(f("grok-4", "medium")[0], {"reasoning_effort": "high"})
        self.assertEqual(f("qwen3-32b", "medium")[0], {"reasoning_effort": "medium"})
        self.assertEqual(f("qwen3-32b", "off")[0], {})

    def test_max_level(self):
        """「最高」档：DeepSeek / Kimi K3 原样支持；其它家没有这一档的，降到 high 并给出提示，绝不把 max 直接发给不认的上游。"""
        f = mv._reasoning_extra
        self.assertIn("max", mv.REASONING_LEVELS)
        self.assertEqual(f("deepseek-flash", "max"), ({"thinking": {"type": "enabled"}, "reasoning_effort": "max"}, None))
        self.assertEqual(f("deepseek-v4-pro", "max")[0]["reasoning_effort"], "max")
        self.assertEqual(f("kimi-k3", "max"), ({"reasoning_effort": "max"}, None))
        self.assertEqual(f("kimi-k2.6", "max")[0], {"thinking": {"type": "enabled"}})
        for model in ("gpt-5.1", "o3-mini", "grok-4", "qwen3-32b", "some-unknown-model"):
            extra, hint = f(model, "max")
            self.assertEqual(extra, {"reasoning_effort": "high"}, model)
            self.assertTrue(hint and "high" in hint, model)
        self.assertEqual(f("gpt-4o", "max")[0], {})          # 不支持推理强度的模型照旧忽略
        self.assertTrue(f("gpt-4o", "max")[1])
        # 其它档位没被改动
        self.assertEqual(f("gpt-5.1", "high"), ({"reasoning_effort": "high"}, None))
        self.assertEqual(f("grok-4", "high"), ({"reasoning_effort": "high"}, None))

    def test_max_accepted_in_config_and_rejected_words_still_rejected(self):
        cfg = mv.set_config({"routes": [{"channel_id": "ch-a", "model": "m", "reasoning": "max"}]})
        self.assertEqual(cfg["routes"][0]["reasoning"], "max")
        with self.assertRaises(mc.ApiError):
            mv.set_config({"routes": [{"channel_id": "ch-a", "model": "m", "reasoning": "extreme"}]})
        self.assertEqual(mv.get_config()["routes"][0]["reasoning"], "max")       # 被拒绝的请求没有改写已存配置

    def test_params_sent_only_when_set(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        row = mv._channel_rows()[0]
        ch = mv._route_channel(row, "deepseek-v4-flash", {"reasoning": "high", "timeout": 15})
        self.assertEqual(ch["timeout"], 15)
        mv.chat(ch, [{"role": "user", "content": "hi"}])
        ch0 = mv._route_channel(row, "deepseek-v4-flash")
        mv.chat(ch0, [{"role": "user", "content": "hi"}])
        p1, p0 = self.up.posts("A")[0][1], self.up.posts("A")[1][1]
        self.assertEqual(p1["thinking"], {"type": "enabled"})
        self.assertEqual(p1["reasoning_effort"], "high")
        self.assertEqual(set(p0), {"model", "messages", "temperature", "max_tokens", "stream"})

    def test_400_strips_params_and_warns_not_fail(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        self.up.behave["A"] = {"reject_extra": True}
        self.sources = [self.src(0), self.src(1)]
        mv.set_config({"mode": "llm", "concurrency": 1,
                       "routes": [{"channel_id": "ch-a", "model": "deepseek-v4-flash", "reasoning": "high"}]})
        run = self.build()
        posts = self.up.posts("A")
        self.assertEqual(len(posts), 3)          # 第 1 份：带参 400 + 去参重试；第 2 份：记住了，直接不带参
        self.assertIn("thinking", posts[0][1])
        self.assertNotIn("thinking", posts[1][1])
        self.assertNotIn("thinking", posts[2][1])
        self.assertEqual((run["llm_failures"], run["route_ok"]), (0, {"A": 2}))
        self.assertTrue(run["warnings"] and "推理参数" in run["warnings"][0])

    def test_timeout_is_retryable_error(self):
        self.add_channel("ch-a", "A", self.up.url("A"))
        self.up.behave["A"] = {"delay": 1.5}
        ch = mv._route_channel(mv._channel_rows()[0], "m1")
        t0 = time.time()
        with self.assertRaises(mv.UpstreamError) as cm:
            mv.chat(ch, [{"role": "user", "content": "hi"}], timeout=0.5)
        self.assertLess(time.time() - t0, 1.4)
        self.assertTrue(cm.exception.timeout and cm.exception.retryable)


class EndpointTest(Base):
    def test_route_channels(self):
        self.add_channel("c-zeta", "zeta", "https://up.example.com:8443/v1", ref="ref-a", team="t1")
        self.add_channel("c-alpha", "alpha", "https://up.example.com/v1", ref="ref-a", team="t1", enabled=0)
        self.add_channel("c-resp", "resp", "https://up.example.com/v1", ref="ref-a", team="t2", protocol="responses")
        self.add_channel("c-local", "local", "http://127.0.0.1:8096/v1", ref="ref-a", team="t2")
        self.add_channel("c-nokey", "nokey", "https://up.example.com/v1", ref="ref-missing", team="t2")
        self.add_channel("c-mirror", "zeta", "https://up.example.com:8443/v1", ref="ref-a", team="t2",
                         source="mirror:c-zeta")
        out = mv.route_channels()["channels"]
        self.assertEqual([c["id"] for c in out], ["c-local", "c-nokey", "c-resp", "c-alpha", "c-zeta"])
        by = {c["id"]: c for c in out}
        z = by["c-zeta"]
        self.assertEqual((z["usable"], z["reason"], z["host"], z["team_name"], z["model"]),
                         (True, "", "up.example.com", "B团队", "deepseek-v4-flash"))
        self.assertEqual(z["mirror_ids"], ["c-mirror"])
        for cid, word in (("c-alpha", "停用"), ("c-resp", "chat_completions"), ("c-local", "本机网关"),
                          ("c-nokey", "密钥")):
            self.assertFalse(by[cid]["usable"])
            self.assertIn(word, by[cid]["reason"])
        dump = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("sk-test", dump)
        self.assertNotIn("/v1", dump)
        self.assertNotIn("8443", dump)

    def test_route_models_caps_cache_and_errors(self):
        self.add_channel("c-m", "M", self.up.url("M"), ref="ref-m")
        self.up.behave["M"] = {"models": [
            {"id": "gpt-4o"}, {"id": "qwen2.5-vl-72b"}, {"id": "deepseek-v4-flash"}, {"id": "some-random-model"},
            {"id": "text-embedding-3-small"}, {"id": "gpt-4o"},
            {"id": "router/model-x", "architecture": {"input_modalities": ["text", "image"]},
             "supported_parameters": ["reasoning", "temperature"]}]}
        r = mv.route_models({"channel_id": "c-m"})
        self.assertTrue(r["ok"])
        self.assertFalse(r["cached"])
        self.assertEqual(r["channel"], {"id": "c-m", "name": "M"})
        self.assertRegex(r["fetched_at"], r"^\d{4}-\d\d-\d\dT")
        by = {m["id"]: m for m in r["models"]}
        self.assertEqual(len(r["models"]), 6)                               # 重复的去掉
        self.assertEqual(by["router/model-x"], {"id": "router/model-x", "reasoning": True, "vision": True,
                                                "source": "upstream"})
        self.assertEqual((by["gpt-4o"]["vision"], by["gpt-4o"]["reasoning"], by["gpt-4o"]["source"]),
                         (True, False, "guess"))
        self.assertTrue(by["qwen2.5-vl-72b"]["vision"])
        self.assertTrue(by["deepseek-v4-flash"]["reasoning"])
        self.assertEqual((by["some-random-model"]["vision"], by["some-random-model"]["reasoning"]), (None, None))
        self.assertEqual((by["text-embedding-3-small"]["vision"], by["text-embedding-3-small"]["reasoning"]),
                         (False, False))
        self.assertEqual(self.up.gets[-1][2], "Bearer " + KEYS["ref-m"])
        n = len(self.up.gets)
        r2 = mv.route_models({"channel_id": "c-m"})
        self.assertTrue(r2["cached"])
        self.assertEqual(len(self.up.gets), n)                              # 10 分钟缓存
        r3 = mv.route_models({"channel_id": "c-m", "refresh": True})
        self.assertFalse(r3["cached"])
        self.assertEqual(len(self.up.gets), n + 1)

    def test_route_models_failures(self):
        self.add_channel("c-401", "M401", self.up.url("M401"), ref="ref-m")
        self.add_channel("c-redir", "MR", self.up.url("MR"), ref="ref-m")
        self.add_channel("c-slow", "MS", self.up.url("MS"), ref="ref-m")
        self.add_channel("c-off", "OFF", self.up.url("OFF"), ref="ref-m", enabled=0)
        self.up.behave["M401"] = {"models_status": 401, "error_body": '{"error":"bad key {AUTH}"}'}
        self.up.behave["MR"] = {"redirect": True}
        self.up.behave["MS"] = {"delay": 1.0}
        with patch.object(mv, "MODELS_TIMEOUT", 0.3):
            results = [mv.route_models({"channel_id": c}) for c in ("c-401", "c-redir", "c-slow", "c-off", "c-none")]
        for r in results:
            self.assertFalse(r["ok"])
            self.assertIn("手输", r["error"])
            self.assertNotIn(KEYS["ref-m"], r["error"])
        self.assertIn("401", results[0]["error"])
        self.assertIn("跳转", results[1]["error"])
        self.assertIn("秒内", results[2]["error"])
        self.assertIn("停用", results[3]["error"])
        n = len(self.up.gets)
        mv.route_models({"channel_id": "c-401"})                            # 失败不缓存
        self.assertEqual(len(self.up.gets), n + 1)
        with self.assertRaises(mc.ApiError) as cm:
            mv.route_models({})
        self.assertEqual(cm.exception.status, 400)

    def set_saved(self, cid, models):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE upstream_channels SET capabilities_json=? WHERE id=?",
                    (json.dumps({"supportsImages": True, "models": models}), cid))
        con.commit()
        con.close()

    def test_route_models_marks_saved_and_fills_unlisted(self):
        self.add_channel("c-s", "S", self.up.url("S"), ref="ref-m")
        self.up.behave["S"] = {"models": [{"id": "gpt-4o"}, {"id": "other-model"}]}
        self.set_saved("c-s", ["gpt-4o", "hidden-by-upstream", "gpt-4o"])      # 清单里有一个上游列表里没有的
        r = mv.route_models({"channel_id": "c-s"})
        by = {m["id"]: m for m in r["models"]}
        self.assertEqual(sorted(by), ["gpt-4o", "hidden-by-upstream", "other-model"])
        self.assertTrue(by["gpt-4o"]["saved"])
        self.assertEqual((by["hidden-by-upstream"]["saved"], by["hidden-by-upstream"]["source"]), (True, "saved"))
        self.assertNotIn("saved", by["other-model"])                                # 没确认的不带这个键
        # 缓存命中时也要带上清单；清单改了立刻生效（清单每次现读，不跟着 10 分钟缓存走）
        self.set_saved("c-s", ["other-model"])
        r2 = mv.route_models({"channel_id": "c-s"})
        self.assertTrue(r2["cached"])
        by2 = {m["id"]: m for m in r2["models"]}
        self.assertEqual(sorted(by2), ["gpt-4o", "other-model"])
        self.assertTrue(by2["other-model"]["saved"])
        self.assertNotIn("saved", by2["gpt-4o"])

    def test_route_models_falls_back_to_saved_when_upstream_refuses(self):
        self.add_channel("c-f", "F", self.up.url("F"), ref="ref-m")
        self.up.behave["F"] = {"models_status": 401, "error_body": '{"error":"bad key {AUTH}"}'}
        self.set_saved("c-f", ["m-a", "m-b"])
        r = mv.route_models({"channel_id": "c-f"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["from_saved"])
        self.assertEqual([m["id"] for m in r["models"]], ["m-a", "m-b"])
        self.assertIn("401", r["warning"])
        self.assertNotIn(KEYS["ref-m"], json.dumps(r, ensure_ascii=False))
        self.add_channel("c-g", "G", self.up.url("G"), ref="ref-m")             # 没存清单：还是老样子，报错
        self.up.behave["G"] = {"models_status": 401}
        self.assertFalse(mv.route_models({"channel_id": "c-g"})["ok"])

    def test_route_test_ok_and_no_files_written(self):
        self.add_channel("c-t", "T", self.up.url("T"), ref="ref-a", model="default-model")
        self.up.behave["T"] = {"reply": "OK"}
        before = sorted(os.listdir(mv.VEC_DIR))
        r = mv.route_test({"channel_id": "c-t", "model": "m1"})
        self.assertEqual((r["ok"], r["reply"]), (True, "OK"))
        self.assertIsInstance(r["ms"], int)
        self.assertNotIn("warning", r)
        p = self.up.posts("T")[0][1]
        self.assertEqual((p["model"], p["max_tokens"]), ("m1", 64))
        self.assertEqual(sorted(os.listdir(mv.VEC_DIR)), before)             # 不写任何记忆 / 对话记录
        r = mv.route_test({"channel_id": "c-t"})                            # 不填模型 = 通道默认模型
        self.assertTrue(r["ok"])
        self.assertEqual(self.up.posts("T")[-1][1]["model"], "default-model")

    def test_route_test_reasoning_fallback_warning(self):
        self.add_channel("c-t", "T", self.up.url("T"), ref="ref-a")
        self.up.behave["T"] = {"reply": "OK", "reject_extra": True}
        r = mv.route_test({"channel_id": "c-t", "model": "deepseek-v4-flash", "reasoning": "high", "timeout": 20})
        self.assertTrue(r["ok"])
        self.assertIn("推理参数", r["warning"])

    def test_route_test_failures(self):
        self.add_channel("c-t", "T", self.up.url("T"), ref="ref-a")
        self.up.behave["T"] = {"status": 401, "error_body": '{"error":{"message":"invalid key {AUTH}"}}'}
        r = mv.route_test({"channel_id": "c-t", "model": "m1"})
        self.assertFalse(r["ok"])
        self.assertIn("401", r["error"])
        self.assertNotIn(KEYS["ref-a"], r["error"])
        self.assertEqual(set(r), {"ok", "error"})
        self.assertFalse(mv.route_test({"channel_id": "c-nope", "model": "m1"})["ok"])
        for body in ({"channel_id": "c-t", "reasoning": "extreme"}, {"channel_id": "c-t", "timeout": 5},
                     {"model": "m1"}, {"channel_id": "c-t", "model": "bad model!"}):
            with self.assertRaises(mc.ApiError) as cm:
                mv.route_test(body)
            self.assertEqual(cm.exception.status, 400)


class SecretTest(Base):
    def test_key_never_in_errors(self):
        self.add_channel("ch-a", "A", self.up.url("A"), ref="ref-a")
        self.up.behave["A"] = {"status": 401, "error_body": '{"error":{"message":"key {AUTH} rejected"}}',
                               "models_status": 403}
        texts = []
        ch = mv._route_channel(mv._channel_rows()[0], "m1")
        try:
            mv.chat(ch, [{"role": "user", "content": "hi"}])
        except Exception as e:
            texts.append(str(e))
            texts.append(getattr(e, "detail", ""))
        self.sources = [self.src(0)]
        mv.set_config({"mode": "llm", "routes": [{"channel_id": "ch-a", "model": "m1"}]})
        run = self.build()
        texts += run["errors"]
        texts.append(json.dumps(mv._read_state(), ensure_ascii=False))
        texts.append(mv.route_models({"channel_id": "ch-a"})["error"])
        texts.append(mv.route_test({"channel_id": "ch-a", "model": "m1"})["error"])
        texts.append(json.dumps(mv.status(), ensure_ascii=False))
        self.assertTrue(len(texts) >= 6)
        for t in texts:
            self.assertNotIn(KEYS["ref-a"], t)
            self.assertNotIn("ALPHA-0123", t)


class StatusCacheTest(Base):
    def test_cache_hit_and_invalidation(self):
        self.add_channel("ch-a", "A", self.up.url("A"), model="m-default")
        mv.set_config({"mode": "rule", "routes": [{"channel_id": "ch-a", "model": ""}]})
        a = mv.status()
        self.assertFalse(mv._status_perf["cached"])
        self.assertEqual(a["routes"][0]["model"], "m-default")
        opened, real = [], sqlite3.connect
        with patch.object(mv.sqlite3, "connect", side_effect=lambda *x, **k: opened.append(x) or real(*x, **k)):
            b = mv.status()                                   # 命中：一次都不开网关库
            self.assertTrue(mv._status_perf["cached"])
            self.assertEqual(opened, [])
            mv.set_config({"mode": "llm", "concurrency": 2})  # 只改提炼方式 / 并发数：也不碰网关库
            c = mv.status()
            self.assertEqual(opened, [])
            self.assertEqual((c["config"]["mode"], c["config"]["concurrency"]), ("llm", 2))
        self.assertEqual(a, dict(b, config=a["config"]))
        mv.set_config({"routes": [{"channel_id": "ch-a", "model": "m2"}]})    # 改路由：立即按新配置解析
        self.assertEqual(mv.status()["routes"][0]["model"], "m2")
        self.assertIn("routes_ms", mv._status_perf)
        mv.set_config({"routes": [{"channel_id": "ch-a", "model": ""}]})
        mv.status()
        con = sqlite3.connect(self.db)                        # 通道在别处改了：超过 TTL 后由后台刷新
        con.execute("UPDATE upstream_channels SET model='m9'")
        con.commit()
        con.close()
        with patch.object(mv, "STATUS_TTL", 0.1):
            time.sleep(0.2)
            mv.status()                                       # 这次先给旧值，同时后台刷新
            self.assertTrue(mv._status_perf.get("bg_refresh"))
            for _ in range(100):
                if not mv._status_bg["busy"]:
                    break
                time.sleep(0.05)
        self.assertEqual(mv.status()["routes"][0]["model"], "m9")

    def test_status_not_blocked_by_card_write_lock(self):
        mv.status()
        held = threading.Event()

        def hold():
            with mv._lock:                      # 模拟写卡片时 _save_store 落盘几秒
                held.set()
                time.sleep(1.5)
        th = threading.Thread(target=hold)
        th.start()
        held.wait()
        t0 = time.perf_counter()
        mv.status()
        self.assertLess(time.perf_counter() - t0, 0.5)
        th.join()

    def test_speed_with_16k_entries(self):
        layers = ["l1", "l2", "conv", "user", "note"]
        mv._store["index"] = [{"type": "fact", "data": {"id": "e%05d" % i, "title": "t%d" % i, "content": "c",
                                                       "source_id": "s%05d" % (i % 15749),
                                                       "layer": layers[i % 5], "card_id": "card-1",
                                                       "modified": "2026-11-%02dT00:00:00Z" % (1 + i % 28)}}
                               for i in range(16173)]
        t0 = time.perf_counter()
        st = mv.status()
        cold = time.perf_counter() - t0
        t0 = time.perf_counter()
        mv.status()
        hit = time.perf_counter() - t0
        self.assertEqual((st["store"]["entries"], st["store"]["sources"]), (16173, 15749))
        self.assertEqual(st["conv"]["cards"], 16173 // 5 + (1 if 16173 % 5 > 2 else 0))
        self.assertLess(cold, 1.5)
        self.assertLess(hit, 0.3)


if __name__ == "__main__":
    unittest.main()
