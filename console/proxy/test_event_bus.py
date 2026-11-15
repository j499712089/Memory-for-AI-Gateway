# -*- coding: utf-8 -*-
"""实时事件流单测（Round 2：契约 §7 + 附录 A）。合成数据；不读任何数据库、不发网络请求、不真正启动客户端程序、不起后台线程。
假时钟用于心跳计时；不睡眠。

运行（cwd = F:\\memory_console\\proxy）：
  python -I -m unittest discover -s . -p test_event_bus.py -v
（python -I 不把当前目录放进 sys.path，所以用 discover -s . 让 unittest 把目录加入路径；本文件自己也会插入所在目录。）
"""
import importlib.util
import io
import itertools
import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import bot_tasks as bt  # noqa: E402
import event_bus as eb  # noqa: E402
import memory_events as me  # noqa: E402

_spec = importlib.util.spec_from_file_location("gateway_proxy_usse_r2", _HERE / "gateway-proxy.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)

SYNTH_BOOT = "SYNTH-BOOT-KEY"          # 合成值，不是真实引导 Key
WHITELIST = {"event_id", "stage", "layer", "status", "team_id", "card_id", "at", "kind", "record_id", "namespace", "source"}


def _reset():
    eb._reset_for_tests()


class _Halt(Exception):
    """测试用：队列取空时终止流（不是 OSError，不会被处理函数吞掉）。"""


class _FakeSub(queue.Queue):
    overflow = False

    def get(self, block=True, timeout=None):
        try:
            return queue.Queue.get(self, block=False)     # 不能调 get_nowait：它会回调本方法
        except queue.Empty:
            raise _Halt()


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _schedule_get(clock, schedule):
    """假 get：schedule 为 [(时刻, 事件)]；超时则把假时钟推进到截止时刻并抛 queue.Empty。"""
    pending = list(schedule)

    def get(timeout):
        deadline = clock.t + timeout
        if pending and pending[0][0] <= deadline:
            t, ev = pending.pop(0)
            clock.t = max(clock.t, t)
            return ev
        clock.t = deadline
        raise queue.Empty()
    return get


def _raw_event(eid, kind="tool_call", team=None, card=None):
    return {"id": eid, "epoch": eb.EPOCH, "at": "2026-11-05T10:00:00Z", "kind": kind,
            "team_id": team, "card_id": card, "payload": {}}


class _Stub(gp.ProxyHandler):
    """不走 socket：只调用方法。JSON 响应收进 self.sent；SSE 的状态码与头收进 self.out_headers；正文收进 self.wfile。"""

    def __init__(self, path, headers=None, client=("127.0.0.1", 50000)):
        self.path = path
        self.headers = dict(headers or {})
        self.client_address = client
        self.sent = []
        self.out_headers = {}
        self.code = None
        self.wfile = io.BytesIO()
        self.connection = _FakeConn()
        self.close_connection = False

    def _send_json(self, code, obj):
        self.sent.append((code, obj))

    def send_response(self, code, message=None):
        self.code = code

    def send_header(self, keyword, value):
        self.out_headers[keyword] = value

    def end_headers(self):
        pass


class _FakeConn:
    def __init__(self):
        self.timeout = None

    def settimeout(self, t):
        self.timeout = t


class _RouteStub(gp.ProxyHandler):
    """只记录 do_GET / do_POST 把请求分发给了哪个处理函数。"""

    def __init__(self, path):
        self.path = path
        self.headers = {}
        self.routed = []

    def _local(self, fn, *args):
        self.routed.append(fn.__name__)

    def _client_bootstrap(self):
        self.routed.append("_client_bootstrap")

    def _memory_tools(self, method):
        self.routed.append("_memory_tools:" + method)

    def _forward(self, method):
        self.routed.append("_forward:" + method)


class _FakeProc:
    def __init__(self, pid, alive=True):
        self.pid = pid
        self._alive = alive

    def poll(self):
        return None if self._alive else 0


# ---------------------------------------------------------------------------
class EpochCursorTest(unittest.TestCase):
    """附录 A.1：epoch 与游标的全部分支。"""

    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_epoch_shape_and_event_carries_it(self):
        self.assertRegex(eb.EPOCH, r"^\d+-[0-9a-f]{4}$")
        ev = eb.publish("tool_call", {"tool": "x"})
        self.assertEqual(ev["epoch"], eb.EPOCH)
        self.assertEqual(set(ev), {"id", "epoch", "at", "kind", "team_id", "card_id", "payload"})

    def test_frame_id_is_epoch_colon_id(self):
        ev = eb.publish("tool_call", {"tool": "x"})
        self.assertTrue(eb.format_sse(ev).startswith("id: %s:1\n" % eb.EPOCH))

    def test_parse_cursor_forms(self):
        self.assertEqual(eb.parse_cursor("ep-1:5"), ("ep-1", 5))
        self.assertEqual(eb.parse_cursor(" 1762400000-3f2a:7 "), ("1762400000-3f2a", 7))
        self.assertEqual(eb.parse_cursor("1234"), (None, 1234))          # 旧格式：无 epoch
        self.assertIsNone(eb.parse_cursor(None))
        self.assertIsNone(eb.parse_cursor(""))
        self.assertEqual(eb.parse_cursor("ep:x"), ("ep", None))
        self.assertEqual(eb.parse_cursor("ep:-3"), ("ep", None))

    def test_no_cursor_no_replay(self):
        eb.publish("tool_call", {"i": 1})
        self.assertEqual(eb.replay(None), [])
        self.assertEqual(eb.replay(""), [])

    def test_matching_epoch_replays_after_id(self):
        for i in range(1, 6):
            eb.publish("tool_call", {"i": i})
        out = eb.replay("%s:2" % eb.EPOCH)
        self.assertEqual([e["id"] for e in out], [3, 4, 5])
        self.assertTrue(all(e["kind"] == "tool_call" for e in out))

    def test_matching_epoch_at_head_is_empty(self):
        for i in range(1, 4):
            eb.publish("tool_call", {"i": i})
        self.assertEqual(eb.replay("%s:3" % eb.EPOCH), [])

    def test_matching_epoch_cursor_ahead_is_empty(self):
        eb.publish("tool_call", {"i": 1})
        self.assertEqual(eb.replay("%s:999" % eb.EPOCH), [])

    def test_gap_inside_epoch_hint_then_ring(self):
        for i in range(eb.RING_MAX + 105):
            eb.publish("tool_call", {"i": i})
        out = eb.replay("%s:50" % eb.EPOCH)
        self.assertEqual(out[0]["kind"], "snapshot_hint")
        self.assertEqual(out[0]["payload"], {"reason": "gap"})
        self.assertEqual(out[0]["id"], eb.RING_MAX + 105)                  # hint 的 id = 当前最新
        self.assertEqual([e["id"] for e in out[1:3]], [106, 107])
        self.assertEqual(len(out) - 1, eb.RING_MAX)

    def test_plain_number_cursor_is_restart_with_full_ring(self):
        for i in range(3):
            eb.publish("tool_call", {"i": i})
        out = eb.replay("999999")
        self.assertEqual(out[0]["kind"], "snapshot_hint")
        self.assertEqual(out[0]["payload"], {"reason": "restart"})
        self.assertEqual(out[0]["id"], 3)
        self.assertEqual([e["id"] for e in out[1:]], [1, 2, 3])

    def test_wrong_epoch_is_restart_even_if_id_in_range(self):
        for i in range(5):
            eb.publish("tool_call", {"i": i})
        out = eb.replay("old-epoch-0000:4")                                 # id 在范围内，但 epoch 不同
        self.assertEqual(out[0]["payload"], {"reason": "restart"})
        self.assertEqual([e["id"] for e in out[1:]], [1, 2, 3, 4, 5])

    def test_garbage_cursor_is_restart(self):
        eb.publish("tool_call", {"i": 1})
        out = eb.replay("not-a-cursor")
        self.assertEqual(out[0]["payload"], {"reason": "restart"})

    def test_restart_hint_frame_carries_epoch_and_hint_id(self):
        eb.publish("tool_call", {"i": 1})
        frame = eb.format_sse(eb.replay("1")[0])
        self.assertTrue(frame.startswith("id: %s:1\nevent: snapshot_hint\n" % eb.EPOCH))
        self.assertIn('"reason":"restart"', frame)

    def test_recent_without_epoch_is_reset_from_oldest(self):
        for i in range(10):
            eb.publish("tool_call", {"i": i})
        r = eb.recent("4", "3")
        self.assertTrue(r["reset"])
        self.assertEqual([e["id"] for e in r["events"]], [1, 2, 3])
        self.assertEqual(r["epoch"], eb.EPOCH)

    def test_recent_wrong_epoch_is_reset(self):
        for i in range(10):
            eb.publish("tool_call", {"i": i})
        r = eb.recent("4", "3", epoch="other-0000")
        self.assertTrue(r["reset"])
        self.assertEqual([e["id"] for e in r["events"]], [1, 2, 3])

    def test_recent_matching_epoch_pages_forward(self):
        for i in range(10):
            eb.publish("tool_call", {"i": i})
        r = eb.recent("4", "3", epoch=eb.EPOCH)
        self.assertFalse(r["reset"])
        self.assertEqual([e["id"] for e in r["events"]], [5, 6, 7])
        self.assertEqual((r["last_id"], r["oldest_id"]), (10, 1))
        self.assertEqual(r["events"][-1]["id"], 7)                         # 客户端游标取末条 id

    def test_recent_bad_limit_defaults(self):
        for i in range(3):
            eb.publish("tool_call", {"i": i})
        r = eb.recent("abc", "x", epoch=eb.EPOCH)
        self.assertEqual([e["id"] for e in r["events"]], [1, 2, 3])


class RingTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_ring_is_bounded_and_ids_monotonic(self):
        for i in range(eb.RING_MAX + 105):
            eb.publish("tool_call", {"tool": "t%d" % i})
        r = eb.recent(None, 200, epoch=eb.EPOCH)
        self.assertEqual(r["last_id"], eb.RING_MAX + 105)
        self.assertEqual(r["oldest_id"], 106)
        self.assertEqual(r["events"][0]["id"], 106)


class SubscribeTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_subscriber_gets_in_order_then_unsubscribe_stops(self):
        q = eb.subscribe()
        for i in range(3):
            eb.publish("tool_call", {"i": i})
        self.assertEqual([q.get(timeout=0.01)["id"] for _ in range(3)], [1, 2, 3])
        eb.unsubscribe(q)
        eb.publish("tool_call", {"i": 9})
        self.assertTrue(q.empty())

    def test_overflow_detaches_subscriber_and_flags_it(self):
        with patch.object(eb, "SUB_MAX", 3):
            q = eb.subscribe()
        for i in range(5):
            eb.publish("tool_call", {"i": i})
        self.assertTrue(q.overflow)
        self.assertNotIn(q, eb._subs)

    def test_overflowed_stream_ends_without_frames(self):
        q = eb.subscribe()
        q.overflow = True
        self.assertEqual(list(eb.stream_frames(q, None, get=lambda t: None)), [])


class FormatSSETest(unittest.TestCase):
    def test_frame_has_id_event_data_and_single_line_json(self):
        ev = {"id": 7, "epoch": "e-0001", "at": "2026-11-05T12:00:00Z", "kind": "tool_call", "team_id": None,
              "card_id": "card-1", "payload": {"tool": "x", "card_name": "合成卡\n换行"}}
        frame = eb.format_sse(ev)
        lines = frame.split("\n")
        self.assertEqual(lines[0], "id: e-0001:7")
        self.assertEqual(lines[1], "event: tool_call")
        self.assertTrue(lines[2].startswith("data: "))
        self.assertEqual(lines[3:], ["", ""])
        data = lines[2][len("data: "):]
        self.assertEqual(json.loads(data), ev)
        self.assertIn("合成卡", data)
        self.assertNotIn("\n", data)


# ---------------------------------------------------------------------------
class HeartbeatTest(unittest.TestCase):
    """心跳计时（假时钟）：自上一帧起静默 15 秒才 ping；事件帧与 ping 都重新计时；被去重的旧事件不计入。"""

    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_pings_every_15s_when_idle(self):
        clock, times = _Clock(), []
        gen = eb.stream_frames(None, None, get=_schedule_get(clock, []), clock=clock)
        for _ in range(3):
            self.assertEqual(next(gen), ": ping\n\n")
            times.append(clock.t)
        self.assertEqual(times, [15.0, 30.0, 45.0])

    def test_event_frame_resets_the_timer(self):
        clock, times = _Clock(), []
        gen = eb.stream_frames(None, None, get=_schedule_get(clock, [(10.0, _raw_event(9001))]), clock=clock)
        frame = next(gen)
        self.assertIn("id: %s:9001\n" % eb.EPOCH, frame)
        self.assertEqual(clock.t, 10.0)
        self.assertEqual(next(gen), ": ping\n\n")
        times.append(clock.t)
        self.assertEqual(times, [25.0], "事件在第 10 秒发出，心跳应在第 25 秒")

    def test_deduplicated_event_does_not_reset_timer(self):
        for i in range(5):
            eb.publish("tool_call", {"i": i})
        clock, times = _Clock(), []
        dup = _raw_event(3)                                  # id 3 已在游标之前，会被去重
        gen = eb.stream_frames(None, "%s:5" % eb.EPOCH, get=_schedule_get(clock, [(5.0, dup)]), clock=clock)
        self.assertEqual(next(gen), ": ping\n\n")
        times.append(clock.t)
        self.assertEqual(times, [15.0], "被去重的事件不算帧，心跳仍按 15 秒")

    def test_replay_frames_come_before_live_and_no_duplicates(self):
        for i in range(3):
            eb.publish("tool_call", {"i": i})
        clock = _Clock()
        overlap = _raw_event(2)
        gen = eb.stream_frames(None, "%s:1" % eb.EPOCH, get=_schedule_get(clock, [(1.0, overlap), (2.0, _raw_event(4))]),
                               clock=clock)
        frames = [next(gen), next(gen), next(gen)]
        self.assertIn("id: %s:2\n" % eb.EPOCH, frames[0])
        self.assertIn("id: %s:3\n" % eb.EPOCH, frames[1])
        self.assertIn("id: %s:4\n" % eb.EPOCH, frames[2])
        self.assertEqual(sum("id: %s:2\n" % eb.EPOCH in f for f in frames), 1)


class StreamLimitTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_eight_streams_then_refused_and_release_frees_a_slot(self):
        got = [eb.acquire_stream() for _ in range(9)]
        self.assertEqual(got, [True] * eb.MAX_STREAMS + [False])
        eb.release_stream()
        self.assertTrue(eb.acquire_stream())


class LiveDiffTest(unittest.TestCase):
    """附录 A.2：request_* / tool_call 的顶层 card_id = identity_card_id；tool_call 先 identity 再日志 card_id。"""

    def test_first_snapshot_only_seeds(self):
        d = eb.LiveDiffer()
        snap = {"active": [{"turn_id": "t1", "team_id": "T1", "identity_card_id": "card-A", "query": "机密SECRET"}],
                "recent_tool_calls": [{"at": "2026-11-05T10:00:00Z", "tool": "old", "key_id": "k1", "ok": True, "ms": 5}]}
        self.assertEqual(d.step(snap), [])
        self.assertTrue(d.seeded)

    def test_started_and_finished_payloads_whitelisted_and_card_rule(self):
        d = eb.LiveDiffer()
        d.step({"active": []})
        item = {"turn_id": "t9", "team_id": "T9", "team_name": "合成团队", "created_at": "2026-11-05T10:00:00Z",
                "elapsed_s": 1.5, "identity_card_id": "card-Z", "card_name": "合成卡", "key_name": "合成钥",
                "model": "m1", "route": "codebuddy", "channel": "default", "query": "机密SECRET",
                "status": "running", "last_heartbeat_event": "心跳SECRET"}
        out = d.step({"active": [item]})
        kind, payload, team, card = out[0]
        self.assertEqual(kind, "request_started")
        self.assertEqual(set(payload), {"turn_id", "team_name", "card_name", "key_name", "model", "route", "channel", "created_at"})
        self.assertEqual((team, card), ("T9", "card-Z"))
        self.assertNotIn("SECRET", json.dumps(payload, ensure_ascii=False))
        self.assertEqual(d.step({"active": []}), [("request_finished", {"turn_id": "t9", "elapsed_s": 1.5}, "T9", "card-Z")])

    def test_tool_call_card_prefers_identity_then_log_card(self):
        d = eb.LiveDiffer()
        d.step({"recent_tool_calls": []})
        rows = [
            {"at": "2026-11-05T10:00:02Z", "tool": "a", "key_id": "k", "ok": True, "ms": 2, "team_id": "T1",
             "identity_card_id": "card-X", "card_id": "card-Y"},
            {"at": "2026-11-05T10:00:03Z", "tool": "b", "key_id": "k", "ok": True, "ms": 3, "team_id": "T1",
             "identity_card_id": None, "card_id": "card-Y"},
        ]
        out = d.step({"recent_tool_calls": rows})
        cards = {payload["tool"]: card for _, payload, _, card in out}
        self.assertEqual(cards, {"a": "card-X", "b": "card-Y"})

    def test_tool_call_payload_whitelisted_no_args_or_error(self):
        d = eb.LiveDiffer()
        a = {"at": "2026-11-05T10:00:01Z", "tool": "search", "key_id": "k1", "card_name": "合成卡", "team_id": "T1",
             "identity_card_id": "card-A", "ok": True, "ms": 10, "args": {"q": "机密参数SECRET"}, "error": "报错SECRET"}
        b = dict(a, at="2026-11-05T10:00:02Z", tool="write", ok=False, ms=20)
        c = dict(a, at="2026-11-05T10:00:03Z", tool="read", ms=30)
        d.step({"recent_tool_calls": [a]})
        out = d.step({"recent_tool_calls": [c, b, a]})
        self.assertEqual([p["tool"] for _, p, _, _ in out], ["write", "read"])
        for kind, payload, team, card in out:
            self.assertEqual(kind, "tool_call")
            self.assertEqual(set(payload), {"tool", "card_name", "ok", "ms"})
            self.assertEqual((team, card), ("T1", "card-A"))
        self.assertNotIn("SECRET", json.dumps(out, ensure_ascii=False))
        self.assertEqual(d.step({"recent_tool_calls": [c, b, a]}), [])

    def test_same_second_same_tool_different_duration_not_merged(self):
        d = eb.LiveDiffer()
        d.step({"recent_tool_calls": []})
        same = {"at": "2026-11-05T10:00:05Z", "tool": "t", "key_id": "k", "ok": True}
        out = d.step({"recent_tool_calls": [dict(same, ms=10), dict(same, ms=11)]})
        self.assertEqual(len(out), 2, "F-10：同一秒同工具不同耗时不能被合并")

    def test_malformed_snapshots_are_safe(self):
        d = eb.LiveDiffer()
        self.assertEqual(d.step(None), [])
        self.assertEqual(d.step({"active": "x", "recent_tool_calls": 5}), [])
        self.assertEqual(d.step({"active": [None, {"turn_id": 7}]}), [])


class MemoryWhitelistTest(unittest.TestCase):
    """附录 A.3：memory_event payload 白名单；对照 memory_events 的真实输出形状。"""

    def test_whitelist_equals_contract(self):
        self.assertEqual(set(eb._MEM_KEYS), WHITELIST)

    def test_native_job_event_shape_is_whitelisted(self):
        ev = me._event("native", "jobs", "job-1", "2026-11-05T10:00:00Z", "l1_refine", "L1", "success", "T1",
                       agent_id="agent-9", actor="memory-librarian",
                       evidence={"queue": "classify", "state": "success", "retry_count": 0, "scope": "job_state_only"},
                       job_id="job-1", asset_id="asset-1", card_id="card-A")
        payload = eb._mem_payload(ev)
        self.assertLessEqual(set(payload), WHITELIST)
        for k in ("event_id", "stage", "layer", "status", "team_id", "at", "namespace", "source", "record_id"):
            self.assertIn(k, payload)
        for k in ("summary", "label", "evidence", "actor", "agent_id", "job_id", "asset_id"):
            self.assertNotIn(k, payload, k)

    def test_knowledge_profile_event_card_and_team_rule(self):
        ev = me._event("knowledge", "profiles", "card:card-A", "2026-11-05T10:00:00Z", "l3_updated", "L3", "success", "T1",
                       actor="user", evidence={"scope": "effective_profile_metadata", "method": "user", "inputs": 3},
                       card_id="card-A")
        d = eb.MemDiffer()
        d.step({"events": []})
        ev["event_id"] = "e-profile-1"
        out = d.step({"events": [ev]})
        self.assertEqual(len(out), 1)
        kind, payload, team, card = out[0]
        self.assertEqual(kind, "memory_event")
        self.assertEqual((team, card), ("T1", "card-A"))
        self.assertLessEqual(set(payload), WHITELIST)
        self.assertNotIn("inputs", payload)
        self.assertNotIn("scope", payload)
        self.assertNotIn("summary", json.dumps(payload))

    def test_non_string_values_dropped_and_no_text_fields(self):
        ev = {"event_id": "e9", "at": "x", "stage": "s", "layer": "L1", "status": "ok", "namespace": "native",
              "source": "jobs", "title": "正文SECRET", "reason": "原因SECRET", "nested": {"a": 1}, "record_id": ["bad"]}
        payload = eb._mem_payload(ev)
        self.assertNotIn("title", payload)
        self.assertNotIn("reason", payload)
        self.assertNotIn("nested", payload)
        self.assertNotIn("record_id", payload)
        self.assertNotIn("SECRET", json.dumps(payload, ensure_ascii=False))


class SourceLoopTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_slow_memory_call_backs_off_to_120s_then_resumes_30s(self):
        clock = _Clock()
        calls = []

        def mem():
            calls.append(clock.t)
            if len(calls) == 1:
                clock.t += 11.0
            return {"events": []}

        eb.source_loop(lambda: {"active": []}, mem, _Stop(clock, 200), live_every=2.0, clock=clock, sink=lambda *a, **k: None)
        self.assertEqual(calls[:3], [0.0, 131.0, 161.0])

    def test_live_error_is_isolated_and_logged_by_type_only(self):
        clock = _Clock()
        emitted = []

        def sink(kind, payload, team_id=None, card_id=None):
            emitted.append((kind, payload))

        def live():
            raise RuntimeError("SYNTH-SECRET-IN-MSG")

        seq = iter([{"events": []}, {"events": [{"event_id": "e1", "at": "x", "layer": "L1", "summary": "摘要SECRET",
                                                  "evidence": {"record_id": "r"}}]}])
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            eb.source_loop(live, lambda: next(seq, {"events": []}), _Stop(clock, 40), live_every=2.0, mem_every=2.0,
                           clock=clock, sink=sink)
        text = err.getvalue()
        self.assertEqual([k for k, _ in emitted], ["memory_event"])
        self.assertNotIn("summary", emitted[0][1])
        self.assertIn("RuntimeError", text)
        self.assertNotIn("SYNTH-SECRET-IN-MSG", text)
        self.assertEqual(text.count("数据源出错"), 1)


class _Stop:
    def __init__(self, clock, n):
        self.clock, self.left = clock, n

    def is_set(self):
        return self.left <= 0

    def wait(self, timeout=None):
        self.left -= 1
        self.clock.t += float(timeout or 0)
        return False


class TaskHookTest(unittest.TestCase):
    """附录 A.2 的任务规则与附录 A.3 的正文不外发。"""

    def setUp(self):
        _reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        owners = {"card-A": "T1", "card-B": "T2"}
        bt.configure(directory=self.tmp.name,
                     resolver=lambda cid: (cid if cid in owners else None, False),
                     team_resolver=lambda c: owners.get(c),
                     lead_resolver=lambda t: None)
        bt.publish_hook = eb.task_hook

    def tearDown(self):
        bt.configure(directory=None, resolver=None, team_resolver=None, lead_resolver=None)
        _reset()

    def _events(self):
        return eb.recent(None, 200, epoch=eb.EPOCH)["events"]

    def test_create_publishes_title_never_body(self):
        bt.create({"title": "合成标题", "body": "机密正文ABC", "team_id": "T-SYN", "priority": "high"})
        ev = self._events()
        self.assertEqual([e["kind"] for e in ev], ["task_created"])
        self.assertEqual((ev[0]["team_id"], ev[0]["card_id"]), ("T-SYN", None))
        self.assertEqual(set(ev[0]["payload"]), {"task_id", "title", "status", "priority", "by"})
        self.assertNotIn("机密正文ABC", json.dumps(ev, ensure_ascii=False))

    def test_assign_then_status_then_comment_card_and_team_rules(self):
        t = bt.create({"title": "任务X", "team_id": "T1"})
        bt.assign(t["id"], "card-A", "user")
        bt.set_status(t["id"], "in_progress", "user")
        bt.comment(t["id"], "评论正文SECRET", "user", mentions=[])
        ev = self._events()
        self.assertEqual([e["kind"] for e in ev], ["task_created", "task_updated", "task_updated", "task_comment"])
        assigned = ev[1]
        self.assertEqual(assigned["payload"]["fields"]["card_id"], "card-A")
        self.assertEqual((assigned["team_id"], assigned["card_id"]), ("T1", "card-A"))
        status = ev[2]
        self.assertEqual(status["payload"]["fields"], {"status": "in_progress"})
        self.assertEqual((status["team_id"], status["card_id"]), ("T1", "card-A"), "未改负责人：取当前负责人")
        comment = ev[3]
        self.assertEqual((comment["team_id"], comment["card_id"]), ("T1", "card-A"))
        self.assertEqual(comment["payload"], {"task_id": t["id"], "by": "user", "mentions": []})
        self.assertNotIn("SECRET", json.dumps(ev, ensure_ascii=False))

    def test_unassign_gives_null_card_and_keeps_fields_card_id(self):
        t = bt.create({"title": "任务Y", "team_id": "T1"})
        bt.assign(t["id"], "card-A", "user")
        bt.update(t["id"], {"card_id": None}, actor="user")
        last = self._events()[-1]
        self.assertEqual(last["payload"]["fields"], {"card_id": None})
        self.assertIsNone(last["card_id"])

    def test_reassign_to_other_team_follows_fields(self):
        t = bt.create({"title": "任务Z", "team_id": "T1"})
        bt.assign(t["id"], "card-B", "user")
        last = self._events()[-1]
        self.assertEqual((last["team_id"], last["card_id"]), ("T2", "card-B"))

    def test_hook_failure_never_breaks_the_write(self):
        bt.publish_hook = lambda ev: 1 / 0
        t = bt.create({"title": "照常写入"})
        self.assertEqual(bt.get_task(t["id"])["title"], "照常写入")
        self.assertEqual(self._events(), [])

    def test_unknown_kinds_and_missing_ids_ignored(self):
        self.assertIsNone(eb.task_hook({"ev": "message", "id": "bt_x"}))
        self.assertIsNone(eb.task_hook({"ev": "created"}))

    def test_direct_fields_card_wins_over_state(self):
        eb.task_hook({"ev": "updated", "id": "bt_nowhere", "by": "card-A",
                      "fields": {"card_id": "card-B", "team_id": "T2", "reason": "R", "cancelled": True}})
        ev = self._events()[0]
        self.assertEqual(ev["payload"]["fields"], {"card_id": "card-B", "team_id": "T2", "cancelled": True})
        self.assertEqual((ev["team_id"], ev["card_id"]), ("T2", "card-B"))
        self.assertNotIn("reason", ev["payload"]["fields"])


class StartTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def test_start_hooks_board_marks_startup_once(self):
        eb.configure(live_fn=lambda: {"active": []}, memory_fn=lambda: {"events": []})
        with patch.object(eb, "source_loop", lambda *a, **k: None):
            th = eb.start()
            again = eb.start()
        th.join(timeout=2)
        self.assertIsNone(again)
        self.assertIs(bt.publish_hook, eb.task_hook)
        ev = eb.recent(None, 200, epoch=eb.EPOCH)["events"]
        self.assertEqual([(e["kind"], e["payload"]) for e in ev], [("snapshot_hint", {"reason": "startup"})])


class StreamHandlerTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def tearDown(self):
        _reset()

    def _run(self, path, headers, preload=()):
        fake = _FakeSub()
        for e in preload:
            fake.put(e)
        h = _Stub(path, headers)
        with patch.object(eb, "subscribe", lambda: fake):
            with self.assertRaises(_Halt):
                h._events_stream()
        return h, h.wfile.getvalue().decode("utf-8")

    def test_headers_and_timeout_and_replay_dedupe(self):
        for i in range(3):
            eb.publish("tool_call", {"i": i})
        h, body = self._run("/api/events/stream", {"Last-Event-ID": "%s:1" % eb.EPOCH},
                            preload=[_raw_event(2), _raw_event(4)])
        self.assertEqual(h.code, 200)
        self.assertEqual(h.out_headers["Content-Type"], "text/event-stream; charset=utf-8")
        self.assertEqual(h.out_headers["Cache-Control"], "no-store")
        self.assertEqual(h.out_headers["X-Accel-Buffering"], "no")
        self.assertEqual(h.out_headers["Connection"], "close")
        self.assertEqual(h.connection.timeout, 45)
        self.assertTrue(h.close_connection)
        self.assertEqual(body.count("id: %s:2\n" % eb.EPOCH), 1)
        self.assertIn("id: %s:3\n" % eb.EPOCH, body)
        self.assertIn("id: %s:4\n" % eb.EPOCH, body)
        self.assertEqual(eb._streams, 0)
        self.assertEqual(eb._subs, set())

    def test_query_after_cursor_is_accepted(self):
        for i in range(2):
            eb.publish("tool_call", {"i": i})
        _, body = self._run("/api/events/stream?after=%s:1" % eb.EPOCH, {})
        self.assertIn("id: %s:2\n" % eb.EPOCH, body)
        self.assertNotIn("id: %s:1\n" % eb.EPOCH, body)

    def test_no_cursor_no_history(self):
        eb.publish("tool_call", {"i": 0})
        _, body = self._run("/api/events/stream", {})
        self.assertEqual(body, "")

    def test_restart_cursor_gets_hint_with_fresh_id_and_full_ring(self):
        for i in range(3):
            eb.publish("tool_call", {"i": i})
        _, body = self._run("/api/events/stream", {"Last-Event-ID": "1234"})
        self.assertTrue(body.startswith("id: %s:3\nevent: snapshot_hint\n" % eb.EPOCH))
        self.assertIn('"reason":"restart"', body)
        self.assertIn("id: %s:1\nevent: tool_call\n" % eb.EPOCH, body)

    def test_ninth_stream_gets_429_and_no_subscription(self):
        for _ in range(eb.MAX_STREAMS):
            self.assertTrue(eb.acquire_stream())
        h = _Stub("/api/events/stream", {})
        h._events_stream()
        self.assertEqual(h.sent, [(429, {"error": {"message": "事件流连接数已满"}})])
        self.assertEqual(eb._subs, set())
        self.assertEqual(eb._streams, eb.MAX_STREAMS)

    def test_client_gone_releases_slot_and_subscription(self):
        h = _Stub("/api/events/stream", {})
        with patch.object(eb, "stream_frames", side_effect=BrokenPipeError()):
            h._events_stream()
        self.assertEqual(eb._streams, 0)
        self.assertEqual(eb._subs, set())

    def test_write_timeout_after_45s_releases_slot(self):
        """45 秒写超时：桩 socket 的 write 抛 socket.timeout（OSError 子类）→ 流位与订阅都释放，异常不外抛。"""

        class _TimeoutWriter(io.BytesIO):
            def write(self, data):
                raise socket.timeout("synthetic 45s write timeout")

        eb.publish("tool_call", {"i": 0})
        h = _Stub("/api/events/stream", {"Last-Event-ID": "%s:0" % eb.EPOCH})
        h.wfile = _TimeoutWriter()
        h._events_stream()
        self.assertEqual(h.connection.timeout, 45)
        self.assertEqual(eb._streams, 0, "写超时后流位必须释放")
        self.assertEqual(eb._subs, set(), "写超时后订阅必须摘除")

    def test_recent_endpoint_carries_epoch_and_reset(self):
        for i in range(5):
            eb.publish("tool_call", {"i": i})
        h = _Stub("/api/events/recent?after=2&limit=2&epoch=%s" % eb.EPOCH)
        h._events_recent()
        code, body = h.sent[-1]
        self.assertEqual(code, 200)
        self.assertEqual([e["id"] for e in body["events"]], [3, 4])
        self.assertEqual((body["last_id"], body["oldest_id"]), (5, 1))
        self.assertEqual(body["epoch"], eb.EPOCH)
        self.assertFalse(body["reset"])
        self.assertIn("server_now", body)

    def test_recent_endpoint_without_epoch_resets(self):
        for i in range(5):
            eb.publish("tool_call", {"i": i})
        h = _Stub("/api/events/recent?after=2&limit=2")
        h._events_recent()
        body = h.sent[-1][1]
        self.assertTrue(body["reset"])
        self.assertEqual([e["id"] for e in body["events"]], [1, 2])


class RouteTest(unittest.TestCase):
    def _get(self, path):
        h = _RouteStub(path)
        h.do_GET()
        return h.routed

    def test_new_get_routes_and_old_ones_untouched(self):
        self.assertEqual(self._get("/api/events/stream"), ["_events_stream"])
        self.assertEqual(self._get("/api/events/recent?after=3"), ["_events_recent"])
        self.assertEqual(self._get("/api/client/bootstrap"), ["_client_bootstrap"])
        self.assertEqual(self._get("/api/client/status"), ["_client_status"])
        self.assertEqual(self._get("/memory-mcp"), ["_memory_tools:GET"])

    def test_launch_is_post_only(self):
        h = _RouteStub("/api/client/launch")
        h.do_POST()
        self.assertEqual(h.routed, ["_client_launch"])
        self.assertEqual(self._get("/api/client/launch"), ["_forward:GET"])


class BootstrapGateTest(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(gp, "bootstrap_key", lambda: SYNTH_BOOT), patch.object(gp, "_probe", lambda url: True)):
            p.start()
            self.addCleanup(p.stop)

    def test_local_peer_with_header_gets_key(self):
        h = _Stub("/api/client/bootstrap", {"X-MG-Client": "bot-office/1"}, ("127.0.0.1", 1))
        h._client_bootstrap()
        self.assertEqual(h.sent[-1], (200, {"key": SYNTH_BOOT, "proxy": "http://127.0.0.1:8200", "gateway_ok": True}))

    def test_ipv6_loopback_with_header_gets_key(self):
        h = _Stub("/api/client/bootstrap", {"X-MG-Client": "bot-office/1"}, ("::1", 1, 0, 0))
        h._client_bootstrap()
        self.assertEqual(h.sent[-1][0], 200)

    def test_lan_peer_is_refused_even_with_header(self):
        h = _Stub("/api/client/bootstrap", {"X-MG-Client": "bot-office/1"}, ("192.168.1.20", 5))
        h._client_bootstrap()
        self.assertEqual(h.sent, [(403, {"error": {"message": "仅限本机客户端"}})])
        self.assertNotIn(SYNTH_BOOT, json.dumps(h.sent, ensure_ascii=False))

    def test_missing_or_wrong_header_is_refused(self):
        for headers in ({}, {"X-MG-Client": "bot-office/2"}):
            h = _Stub("/api/client/bootstrap", headers, ("127.0.0.1", 1))
            h._client_bootstrap()
            self.assertEqual(h.sent[-1][0], 403)
            self.assertNotIn(SYNTH_BOOT, json.dumps(h.sent, ensure_ascii=False))

    def test_forwarded_headers_refused_each_one(self):
        """附录 A.4：X-Forwarded-For / X-Real-IP / Forwarded / Via 任一头存在即 403（即使对端是回环）。"""
        for name in ("X-Forwarded-For", "X-Real-IP", "Forwarded", "Via"):
            h = _Stub("/api/client/bootstrap", {"X-MG-Client": "bot-office/1", name: "203.0.113.9"}, ("127.0.0.1", 1))
            h._client_bootstrap()
            self.assertEqual(h.sent[-1][0], 403, name)
            self.assertNotIn(SYNTH_BOOT, json.dumps(h.sent, ensure_ascii=False))

    def test_empty_key_is_503_not_an_empty_string(self):
        h = _Stub("/api/client/bootstrap", {"X-MG-Client": "bot-office/1"}, ("127.0.0.1", 1))
        with patch.object(gp, "bootstrap_key", lambda: ""):
            h._client_bootstrap()
        self.assertEqual(h.sent[-1][0], 503)


class ClientExeAndTasklistTest(unittest.TestCase):
    """F-8：默认路径 / 环境变量覆盖（不跳过）；tasklist 输出解析（固定字节，不调用真 tasklist）。"""

    def test_default_exe_path(self):
        p = gp._client_exe_path({})
        self.assertEqual(p, os.path.join(gp.CONSOLE_DIR, "client-unity", "Build", "MgBotOffice.exe"))

    def test_env_override_and_empty_falls_back(self):
        self.assertEqual(gp._client_exe_path({"MG_CLIENT_EXE": r"D:\x\y.exe"}), r"D:\x\y.exe")
        self.assertEqual(gp._client_exe_path({"MG_CLIENT_EXE": ""}), gp._client_exe_path({}))

    def test_tasklist_parse_gbk_csv_and_info_line(self):
        raw = ('"MgBotOffice.exe","4321","Console","1","12,345 K"\r\n'
               '"mgbotoffice.exe","99","Console","1","1 K"\r\n'
               '"other.exe","7","Console","1","1 K"\r\n').encode("gbk")
        self.assertEqual(gp._tasklist_pids(raw, "MgBotOffice.exe"), [4321, 99])

    def test_tasklist_no_match_message_is_empty(self):
        raw = "信息: 没有运行的任务匹配指定的标准。\r\n".encode("gbk")
        self.assertEqual(gp._tasklist_pids(raw, "MgBotOffice.exe"), [])
        self.assertEqual(gp._tasklist_pids(b"", "MgBotOffice.exe"), [])

    def test_client_pids_runs_tasklist_with_list_args_and_caches(self):
        gp._CLIENT.update(pids=[], at=0.0)
        out = '"MgBotOffice.exe","555","Console","1","1 K"\r\n'.encode("gbk")
        fake = MagicMock(stdout=out)
        with patch.object(gp, "CLIENT_EXE", r"C:\synthetic\MgBotOffice.exe"), \
                patch("subprocess.run", return_value=fake) as run:
            self.assertEqual(gp._client_pids(), [555])
            self.assertEqual(gp._client_pids(), [555])
        self.assertEqual(run.call_count, 1, "5 秒内命中缓存")
        args = run.call_args[0][0]
        self.assertIsInstance(args, list)
        self.assertEqual(args[:2], ["tasklist", "/FI"])
        self.assertEqual(args[2], "IMAGENAME eq MgBotOffice.exe")
        gp._CLIENT.update(pids=[], at=0.0)

    def test_client_pids_rejects_odd_exe_name_without_running_tasklist(self):
        gp._CLIENT.update(pids=[], at=0.0)
        with patch.object(gp, "CLIENT_EXE", r"C:\synthetic\bad name;x.exe"), patch("subprocess.run") as run:
            self.assertEqual(gp._client_pids(), [])
        run.assert_not_called()
        gp._CLIENT.update(pids=[], at=0.0)

    def test_client_pids_survives_tasklist_failure(self):
        gp._CLIENT.update(pids=[], at=0.0)
        with patch.object(gp, "CLIENT_EXE", r"C:\synthetic\MgBotOffice.exe"), \
                patch("subprocess.run", side_effect=subprocess.TimeoutExpired("tasklist", 8)):
            self.assertEqual(gp._client_pids(), [])
        gp._CLIENT.update(pids=[], at=0.0)


class ClientStatusLaunchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        gp._CLIENT.update(proc=None, pids=[], at=0.0)
        self.addCleanup(gp._CLIENT.update, proc=None, pids=[], at=0.0)

    def _exe(self, version=None, name="MgBotOffice.exe"):
        d = Path(self.tmp.name) / "Build"
        d.mkdir(parents=True, exist_ok=True)
        exe = d / name
        exe.write_bytes(b"")
        if version is not None:
            (d / "version.txt").write_text(version, encoding="utf-8")
        return str(exe)

    def test_status_not_installed_does_not_query_processes(self):
        missing = str(Path(self.tmp.name) / "nope.exe")
        with patch.object(gp, "CLIENT_EXE", missing), patch.object(gp, "_client_pids", MagicMock(side_effect=AssertionError)):
            h = _Stub("/api/client/status")
            h._client_status()
        self.assertEqual(h.sent, [(200, {"installed": False, "exe": missing, "running": False, "version": None})])

    def test_status_installed_running_with_version_first_line(self):
        exe = self._exe("1.2.3\n更多说明\n")
        with patch.object(gp, "CLIENT_EXE", exe), patch.object(gp, "_client_pids", lambda force=False: [4321]):
            h = _Stub("/api/client/status")
            h._client_status()
        self.assertEqual(h.sent, [(200, {"installed": True, "exe": exe, "running": True, "version": "1.2.3"})])

    def test_status_running_by_our_own_handle(self):
        exe = self._exe()
        gp._CLIENT["proc"] = _FakeProc(4000, alive=True)
        with patch.object(gp, "CLIENT_EXE", exe), patch.object(gp, "_client_pids", lambda force=False: []):
            h = _Stub("/api/client/status")
            h._client_status()
        self.assertEqual(h.sent[-1][1]["running"], True)
        self.assertIsNone(h.sent[-1][1]["version"])

    def test_launch_missing_exe_is_404_and_spawns_nothing(self):
        missing = str(Path(self.tmp.name) / "nope.exe")
        with patch.object(gp, "CLIENT_EXE", missing), patch("subprocess.Popen") as popen:
            h = _Stub("/api/client/launch")
            h._client_launch()
        self.assertEqual(h.sent, [(404, {"error": {"message": "客户端程序未安装"}})])
        popen.assert_not_called()

    def test_launch_refuses_odd_name_before_spawning(self):
        exe = self._exe(name="Mg Bot.exe")
        with patch.object(gp, "CLIENT_EXE", exe), patch("subprocess.Popen") as popen:
            h = _Stub("/api/client/launch")
            h._client_launch()
        self.assertEqual(h.sent[-1][0], 500)
        popen.assert_not_called()

    def test_launch_reports_already_running_pid_without_spawning(self):
        exe = self._exe()
        with patch.object(gp, "CLIENT_EXE", exe), patch.object(gp, "_client_pids", lambda force=False: [999]), \
                patch("subprocess.Popen") as popen:
            h = _Stub("/api/client/launch")
            h._client_launch()
        self.assertEqual(h.sent, [(200, {"ok": True, "already_running": True, "pid": 999})])
        popen.assert_not_called()

    def test_launch_spawns_via_explorer_once_and_polls_real_pid(self):      # F-BUILD-5：explorer 代启，pid 靠轮询
        exe = self._exe()
        fake = MagicMock()
        fake.pid = 1111                                  # explorer 代启器的句柄：不应被当成客户端
        fake.poll.return_value = None
        seq = [[], [4321], [4321]]                       # 启动前查：无；代启后轮询：4321；第二次 launch 启动前查：4321
        with patch.object(gp, "CLIENT_EXE", exe), patch.object(gp, "_client_pids", side_effect=lambda force=False: seq.pop(0)), \
                patch("subprocess.Popen", return_value=fake) as popen:
            h = _Stub("/api/client/launch")
            h._client_launch()
            self.assertEqual(h.sent[-1], (200, {"ok": True, "already_running": False, "pid": 4321}))
            self.assertEqual(popen.call_count, 1)
            args, kwargs = popen.call_args
            self.assertEqual(os.path.basename(args[0][0]).lower(), "explorer.exe")
            self.assertEqual(args[0][1], exe)
            self.assertIsNone(gp._CLIENT["proc"])
            self.assertEqual(kwargs["creationflags"], subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertTrue(kwargs["close_fds"])
            h2 = _Stub("/api/client/launch")
            h2._client_launch()
            self.assertEqual(h2.sent[-1], (200, {"ok": True, "already_running": True, "pid": 4321}))
            self.assertEqual(popen.call_count, 1)



class LaunchFreshProcessTableTest(unittest.TestCase):
    """R3-F-1：launch 强制刷新进程表（忽略 5 秒缓存），且查询与 Popen 在同一把锁内。tasklist 用桩输出，不调用真命令。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name) / "Build"
        d.mkdir(parents=True)
        self.exe = str(d / "MgBotOffice.exe")
        Path(self.exe).write_bytes(b"")                       # 合成占位，永远不执行
        gp._CLIENT.update(proc=None, pids=[], at=0.0)
        self.addCleanup(gp._CLIENT.update, proc=None, pids=[], at=0.0)

    @staticmethod
    def _tl(pids):
        out = "".join('"MgBotOffice.exe","%d","Console","1","1 K"\r\n' % p for p in pids)
        return MagicMock(stdout=out.encode("gbk"))

    def test_stale_empty_cache_does_not_hide_external_instance(self):
        gp._CLIENT.update(pids=[], at=time.time())           # 5 秒缓存里是"没有"
        with patch.object(gp, "CLIENT_EXE", self.exe), patch("subprocess.run", return_value=self._tl([777])) as run, \
                patch("subprocess.Popen") as popen:
            h = _Stub("/api/client/launch")
            h._client_launch()
        self.assertEqual(h.sent[-1], (200, {"ok": True, "already_running": True, "pid": 777}))
        popen.assert_not_called()
        self.assertEqual(run.call_count, 1, "launch 必须真正查一次进程表，不能用缓存")

    def test_tasklist_empty_then_external_start_is_seen(self):
        fake = MagicMock()
        fake.pid = 4321
        fake.poll.return_value = None
        seq = [self._tl([]), self._tl([777]), self._tl([777])]   # 启动前查：无；代启后轮询：777；第二次启动前查：777
        with patch.object(gp, "CLIENT_EXE", self.exe), patch("subprocess.run", side_effect=seq), \
                patch("subprocess.Popen", return_value=fake) as popen:
            h1 = _Stub("/api/client/launch")
            h1._client_launch()
            self.assertEqual(h1.sent[-1], (200, {"ok": True, "already_running": False, "pid": 777}))
            gp._CLIENT["proc"] = None                         # 我们的句柄已失效，外部又启动了一个实例
            h2 = _Stub("/api/client/launch")
            h2._client_launch()
        self.assertEqual(h2.sent[-1], (200, {"ok": True, "already_running": True, "pid": 777}))
        self.assertEqual(popen.call_count, 1, "外部已启动时不得再启一个实例")

    def test_status_still_uses_cache(self):
        gp._CLIENT.update(pids=[], at=time.time())
        with patch.object(gp, "CLIENT_EXE", self.exe), patch("subprocess.run") as run:
            self.assertEqual(gp._client_pids(), [])
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
