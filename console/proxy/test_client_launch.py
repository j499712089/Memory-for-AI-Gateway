# -*- coding: utf-8 -*-
"""客户端 launch 降权单测（U-SSE Round 4，F-BUILD-5）。
合成数据：临时目录里的空文件只让 isfile 通过，从不执行；subprocess.Popen 与 _client_pids 全部打桩；
轮询上限与间隔缩到几十毫秒。不起任何服务、不发 HTTP、不读写 harness.db 或 F:\\memory_plus。

运行（cwd = F:\\memory_console）：
  harness\\.venv\\Scripts\\python.exe -m pytest proxy\\test_client_launch.py -q
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

_spec = importlib.util.spec_from_file_location("gateway_proxy_fbuild5", _HERE / "gateway-proxy.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)


class _Stub(gp.ProxyHandler):
    """不走 socket：只调用 _client_launch / _client_status，响应收进 self.sent。"""

    def __init__(self):
        self.path = "/api/client/launch"
        self.headers = {}
        self.sent = []

    def _send_json(self, code, obj):
        self.sent.append((code, obj))


def _fake_pids(seq):
    """依次返回 seq 里的每一项；用完后一直返回空列表（即进程始终查不到）。"""
    items = list(seq)

    def fake(force=False):
        return items.pop(0) if items else []
    return fake


class ClientLaunchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.exe = os.path.join(self.tmp.name, "Build", "MgBotOffice.exe")
        os.makedirs(os.path.dirname(self.exe))
        open(self.exe, "wb").close()                    # 合成空文件：只为通过 isfile，永不执行
        for p in (patch.object(gp, "CLIENT_EXE", self.exe),
                  patch.object(gp, "_CLIENT_POLL_SECS", 0.05),
                  patch.object(gp, "_CLIENT_POLL_STEP", 0.01),
                  patch.dict(gp._CLIENT, {"proc": None, "pids": [], "at": 0.0})):
            p.start()
            self.addCleanup(p.stop)
        self.popen = patch("subprocess.Popen").start()  # 不真正启动任何进程
        self.addCleanup(patch.stopall)
        self.popen.return_value = MagicMock(pid=999)     # 代启器（explorer）的假句柄，不应被当成客户端

    def _launch_with(self, seq):
        h = _Stub()
        with patch.object(gp, "_client_pids", side_effect=_fake_pids(seq)):
            h._client_launch()
        return h

    def test_launch_uses_explorer_with_client_exe_and_does_not_keep_launcher_handle(self):
        h = self._launch_with([[], [4242]])
        self.popen.assert_called_once()
        args, kwargs = self.popen.call_args[0][0], self.popen.call_args[1]
        want = os.path.join(os.environ.get("SystemRoot", "C:\Windows"), "explorer.exe")
        self.assertEqual(args[0].lower(), want.lower())                       # (1) 首项是 SystemRoot\explorer.exe
        self.assertEqual(args[1], self.exe)                                   # (1) 第二项是客户端 exe
        self.assertEqual(kwargs.get("cwd"), os.path.dirname(self.exe))
        self.assertFalse(kwargs.get("shell", False))
        self.assertIsNone(gp._CLIENT["proc"])                                 # 代启器句柄不存进 _CLIENT
        self.assertEqual(h.sent[0][0], 200)

    def test_poll_finds_real_pid_and_returns_200_not_already_running(self):
        h = self._launch_with([[], [], [4242]])               # 前两次查不到，第三次拿到真实 pid
        self.assertEqual(h.sent, [(200, {"ok": True, "already_running": False, "pid": 4242})])   # (2)

    def test_poll_timeout_returns_202_pending(self):
        h = self._launch_with([])                             # 一直查不到
        self.assertEqual(h.sent, [(202, {"ok": True, "pending": True})])                         # (3)
        self.popen.assert_called_once()

    def test_already_running_uses_process_table_when_no_handle(self):
        h = self._launch_with([[777]])                        # 启动前已在跑：不再 Popen
        self.popen.assert_not_called()
        self.assertEqual(h.sent, [(200, {"ok": True, "already_running": True, "pid": 777})])

    def test_explorer_failure_returns_500(self):
        self.popen.side_effect = OSError("boom")
        h = self._launch_with([])
        self.assertEqual(h.sent[0][0], 500)

    def test_status_uses_process_table_when_proc_is_none(self):
        h = _Stub()
        with patch.object(gp, "_client_pids", side_effect=lambda force=False: [5]):
            h._client_status()
        code, body = h.sent[0]
        self.assertEqual(code, 200)
        self.assertTrue(body["installed"])
        self.assertTrue(body["running"])


if __name__ == "__main__":
    unittest.main()
