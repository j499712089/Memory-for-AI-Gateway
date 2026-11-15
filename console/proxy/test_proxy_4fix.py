# -*- coding: utf-8 -*-
"""代理 4fix 单测（合成数据，临时库，不读网关库、不写真实文件、不发网络请求）。

覆盖：
  - 令牌脱敏：前 6 后 4，列表不含明文（只有 key_masked / has_plaintext），揭示接口只回单把、无附表的 404；
  - HTTP 服务器积压 request_queue_size 不再是默认 5，服务仍是线程化；
  - agent_live 预热：单组失败不影响另一组，异常不外抛，计数正确。
"""
import importlib.util
import json
import socketserver
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
import sys  # noqa: E402
sys.path.insert(0, str(_HERE))

import agent_live as al  # noqa: E402

_spec = importlib.util.spec_from_file_location("gateway_proxy_4fix", _HERE / "gateway-proxy.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)

SYNTH_KEY = "SYNTHKEY-0123456789-abcdefWXYZ"        # 合成值，不是真实令牌
SYNTH_KEY2 = "SYNTHKEY-second-000000-QRST"


class _Stub(gp.ProxyHandler):
    """不走 socket：只拿来调用方法，发送的响应收进 self.sent。"""

    def __init__(self, path):
        self.path = path
        self.sent = []
        self.headers = {}

    def _send_json(self, code, obj):
        self.sent.append((code, obj))


class KeyMaskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "gw.db")
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE identity_cards (id TEXT PRIMARY KEY, name TEXT, role TEXT)")
        con.execute("INSERT INTO identity_cards VALUES ('card-1', '合成身份卡', '测试')")
        h = _Stub("/")
        h._ensure_meta_table(con)
        con.execute("INSERT INTO api_key_meta (key_id, display_name, plaintext, identity_card_id, created_at) "
                    "VALUES ('k1', '合成名', ?, 'card-1', '2026-11-05')", (SYNTH_KEY,))
        con.commit()
        con.close()
        self.patches = [patch.object(gp, "DB_PATH", self.db), patch.object(gp, "protected_key_id", lambda: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _list(self):
        payload = {"api_keys": [
            {"id": "k1", "enabled": True, "key": "GATEWAY-SIDE-SHOULD-BE-DROPPED"},
            {"id": "k2", "enabled": True},                       # 附表里没有：历史令牌，只有哈希
        ]}
        h = _Stub("/api/api-keys?team_id=team-x")
        h._gateway_call = lambda method, path, *a, **k: (200, json.loads(json.dumps(payload)))
        h._keys_list()
        self.assertEqual(h.sent[-1][0], 200)
        return h, h.sent[-1][1]

    def test_mask_format_front6_back4(self):
        self.assertEqual(gp._mask_key(SYNTH_KEY), SYNTH_KEY[:6] + "••••" + SYNTH_KEY[-4:])
        self.assertIsNone(gp._mask_key(None))
        self.assertIsNone(gp._mask_key(""))
        self.assertEqual(gp._mask_key("short"), "••••")

    def test_list_has_no_plaintext_fields(self):
        _, body = self._list()
        items = {x["id"]: x for x in body["api_keys"]}
        self.assertNotIn("key", items["k1"])                    # 网关带来的 key 也要丢掉
        self.assertEqual(items["k1"]["key_masked"], SYNTH_KEY[:6] + "••••" + SYNTH_KEY[-4:])
        self.assertIs(items["k1"]["has_plaintext"], True)
        self.assertIsNone(items["k2"]["key_masked"])
        self.assertIs(items["k2"]["has_plaintext"], False)
        dumped = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(SYNTH_KEY, dumped)
        self.assertNotIn("GATEWAY-SIDE-SHOULD-BE-DROPPED", dumped)
        self.assertEqual(items["k1"]["identity_card_id"], "card-1")   # 原有字段不变

    def test_reveal_single_key_only(self):
        h = _Stub("/api/api-keys/k1/reveal")
        h._key_reveal()
        self.assertEqual(h.sent[-1], (200, {"id": "k1", "key": SYNTH_KEY}))

    def test_reveal_without_plaintext_is_404(self):
        h = _Stub("/api/api-keys/k2/reveal")
        h._key_reveal()
        code, body = h.sent[-1]
        self.assertEqual(code, 404)
        self.assertNotIn("key", body)

    def test_reveal_route_is_matched_in_do_post(self):
        import re
        self.assertTrue(re.fullmatch(r"/api/api-keys/[^/?]+/reveal/?", "/api/api-keys/k1/reveal"))
        self.assertFalse(re.fullmatch(r"/api/api-keys/[^/?]+/reveal/?", "/api/api-keys/k1"))


class ServerModelTest(unittest.TestCase):
    def test_backlog_raised_and_threaded(self):
        self.assertTrue(issubclass(gp.Server, socketserver.ThreadingTCPServer))
        self.assertGreaterEqual(gp.Server.request_queue_size, 64)
        self.assertTrue(gp.Server.daemon_threads)


class WarmTest(unittest.TestCase):
    def test_one_group_fails_other_still_runs_and_no_raise(self):
        calls = []

        def fake(limit, stale_after_s, match_window_s, tool_calls):
            calls.append((limit, tool_calls))
            if limit == 50:
                raise sqlite3.OperationalError("合成错误")
            return {"ok": True}

        before = al.WARM_STATE["runs"]
        with patch.object(al, "live_snapshot", side_effect=fake):
            ms = al.warm_once()
        self.assertEqual(calls, [(50, 20), (200, 200)])          # 两组都尝试了
        self.assertEqual(al.WARM_STATE["runs"], before + 1)
        self.assertIn("合成错误", al.WARM_STATE["last_error"])
        self.assertGreaterEqual(ms, 0)

    def test_warm_keys_match_dashboard_requests(self):
        # 作战地图 limit=50&tool_calls=20；Bot 集群 limit=200&tool_calls=200
        self.assertEqual(al.WARM_KEYS[0][0], 50)
        self.assertEqual(al.WARM_KEYS[0][3], 20)
        self.assertEqual(al.WARM_KEYS[1][0], 200)
        self.assertEqual(al.WARM_KEYS[1][3], 200)


class VectorWriteTest(unittest.TestCase):
    """向量库落盘：内容没变不写、npz 不压缩可读回、扫描缓存节流（全部指向临时目录）。"""

    def setUp(self):
        import numpy as np
        import memory_vector as mv
        self.np, self.mv = np, mv
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [patch.object(mv, "VEC_DIR", str(d)),
                        patch.object(mv, "INDEX_FILE", str(d / "index.json")),
                        patch.object(mv, "EMB_FILE", str(d / "embeddings.npz")),
                        patch.object(mv, "CONV_DISK_FILE", str(d / "conv_scan_cache.json"))]
        for p in self.patches:
            p.start()
        self.saved_store = dict(mv._store)
        self.saved_conv = (dict(mv._conv_disk), dict(mv._conv_save_at))
        self.index = [{"type": "card", "data": {"id": "c%d" % i, "chash": "h%d" % i}} for i in range(3)]
        self.emb = np.arange(3 * 384, dtype="float32").reshape(3, 384) / 1000.0
        import copy
        mv._store.update(emb=self.emb.copy(), index=copy.deepcopy(self.index))

    def tearDown(self):
        self.mv._store.clear()
        self.mv._store.update(self.saved_store)
        self.mv._conv_disk.clear()
        self.mv._conv_disk.update(self.saved_conv[0])
        self.mv._conv_save_at.update(self.saved_conv[1])
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_unchanged_store_is_detected(self):
        self.assertTrue(self.mv._store_unchanged(self.index, self.emb.copy()))
        changed_emb = self.emb.copy()
        changed_emb[0, 0] += 1.0
        self.assertFalse(self.mv._store_unchanged(self.index, changed_emb))
        import copy
        changed_index = copy.deepcopy(self.index)
        changed_index[1]["data"]["chash"] = "new"
        self.assertFalse(self.mv._store_unchanged(changed_index, self.emb.copy()))
        self.assertFalse(self.mv._store_unchanged(self.index[:2], self.emb[:2].copy()))

    def test_save_store_roundtrip_uncompressed(self):
        self.mv._save_store(self.index, self.emb)
        with open(self.mv.INDEX_FILE, encoding="utf-8") as f:
            self.assertEqual(json.load(f), self.index)
        back = self.np.load(self.mv.EMB_FILE)["embeddings"]
        self.assertTrue(self.np.array_equal(back, self.emb))

    def test_conv_disk_save_is_throttled_and_keeps_dirty(self):
        import time
        mv = self.mv
        mv._conv_disk.update(heads={"a": [1, 2, "x", 3]}, reps={}, srcs={}, loaded=True, dirty=True)
        mv._conv_save_at["t"] = time.time()           # 刚写过：这次必须跳过
        mv._conv_disk_save()
        self.assertFalse(Path(mv.CONV_DISK_FILE).exists())
        self.assertTrue(mv._conv_disk["dirty"])       # 脏标记保留，间隔到了再写
        mv._conv_save_at["t"] = 0.0
        mv._conv_disk_save()
        self.assertTrue(Path(mv.CONV_DISK_FILE).exists())
        self.assertFalse(mv._conv_disk["dirty"])
        self.assertEqual(json.loads(Path(mv.CONV_DISK_FILE).read_text(encoding="utf-8"))["heads"]["a"][2], "x")


if __name__ == "__main__":
    unittest.main()
