# -*- coding: utf-8 -*-
r"""003 Bot 运行时透传：看板 /api/bot-runtime/* → 127.0.0.1:<BOT_RUNTIME_PORT>/*（默认 8215）。

门禁沿用代理管理员 Bearer（调用方先过 _require_admin）；转发时把 Authorization 换成运行时令牌
（%USERPROFILE%\.memory-gateway\bot-runtime.token，首行），浏览器永不持有该令牌。SSE（text/event-stream）逐块转发不缓冲。
令牌与上游错误细节不进日志与响应。
"""
import http.client
import json
import os
import re
import socket
import subprocess
import threading
import time

PREFIX = "/api/bot-runtime"
_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authorization",
        "proxy-authenticate", "content-length", "authorization", "host"}


def _port():
    try:
        return int(os.environ.get("BOT_RUNTIME_PORT") or 8215)
    except ValueError:
        return 8215


def _token():
    path = os.environ.get("BOT_RUNTIME_TOKEN_FILE") or os.path.join(
        os.path.expanduser("~"), ".memory-gateway", "bot-runtime.token")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.readline().strip()
    except OSError:
        return ""


_start_lock = threading.Lock()
_last_start = [0.0]


def _alive():
    try:
        socket.create_connection(("127.0.0.1", _port()), timeout=.5).close()
        return True
    except OSError:
        return False


def _ensure_running(wait=15):
    """用到才启动：运行时没开（或被关掉了）就隐藏拉起，最多等 wait 秒它开始监听。30 秒内不重复拉。"""
    if _alive():
        return True
    with _start_lock:
        if not _alive() and time.time() - _last_start[0] > 30:
            vbs = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "bot-runtime", "start-bot-runtime.vbs")
            if not os.path.isfile(vbs):
                return False
            _last_start[0] = time.time()
            try:
                subprocess.Popen(["wscript.exe", "//B", "//Nologo", vbs], close_fds=True,
                                 creationflags=0x00000008 | 0x00000200)     # 脱离代理进程：代理重启不带走运行时
            except OSError:
                return False
            print("[bot-runtime] 运行时没开，已自动拉起", flush=True)
    end = time.time() + wait                      # 在锁外面等：别让同时进来的请求一个接一个各等满 15 秒
    while time.time() < end:
        if _alive():
            return True
        time.sleep(.4)
    return _alive()


def call(method, sub, body=None, timeout=30, headers=None):
    """代理内部调用运行时（MCP 的「问 Bot」工具用）：返回 (HTTP 状态, 解析后的 JSON 或 None)。没开会先拉起。
    headers 可加额外请求头（如 Idempotency-Key）；Authorization 只由这里写，调用方不能覆盖。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = dict(headers or {})
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    tok = _token()
    if tok:
        headers["Authorization"] = "Bearer " + tok
    for attempt in (0, 1):
        conn = http.client.HTTPConnection("127.0.0.1", _port(), timeout=timeout)
        try:
            conn.request(method, sub, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            try:
                return resp.status, json.loads(raw.decode("utf-8"))
            except ValueError:
                return resp.status, None
        except OSError:
            if attempt or not _ensure_running():
                return 502, None
        finally:
            conn.close()
    return 502, None


def matches(path):
    route = path.split("?")[0]
    return route == PREFIX or route.startswith(PREFIX + "/")


# 带图片的消息路由（私聊 / 群聊）请求体可到 12 MB（运行时侧同样放宽）；上传 POST /uploads（base64）可到 30 MB；其它路由保持 1 MB
_MESSAGE_ROUTE_RE = re.compile(r"^/(?:bots/[^/]+|rooms/[^/]+)/messages$")
_UPLOAD_ROUTE_RE = re.compile(r"^/uploads$")
# GET /uploads/<id>：上传的原始字节（需要透传下载名、缓存与 nosniff 头）；/meta 是 JSON，不在此列
_UPLOAD_FILE_RE = re.compile(r"^/uploads/[^/]+$")
_MESSAGE_BODY_MAX = 12 * 1024 * 1024
_UPLOAD_BODY_MAX = 30 * 1024 * 1024
_BODY_MAX = 1024 * 1024


def handle(h, method):
    """h = 代理 Handler（已过管理员门禁）。"""
    sub = h.path[len(PREFIX):] or "/"
    body = None
    length = int(h.headers.get("Content-Length") or 0)
    route = sub.split("?")[0]
    if _MESSAGE_ROUTE_RE.match(route):
        limit = _MESSAGE_BODY_MAX
    elif _UPLOAD_ROUTE_RE.match(route):
        limit = _UPLOAD_BODY_MAX
    else:
        limit = _BODY_MAX
    if length > limit:
        return h._send_json(413, {"error": {"message": "请求体过大"}})
    if length:
        body = h.rfile.read(length)
    headers = {k: v for k, v in h.headers.items() if k.lower() not in _HOP}
    tok = _token()
    if tok:
        headers["Authorization"] = "Bearer " + tok
    if body is not None:
        headers["Content-Length"] = str(len(body))
    sse = sub.split("?")[0].endswith("/stream")
    conn = http.client.HTTPConnection("127.0.0.1", _port(), timeout=None if sse else 30)
    try:
        conn.request(method, sub, body=body, headers=headers)
        resp = conn.getresponse()
    except OSError:
        conn.close()
        conn = None
        if _ensure_running():                          # 没开就拉起来再试一次
            conn = http.client.HTTPConnection("127.0.0.1", _port(), timeout=None if sse else 30)
            try:
                conn.request(method, sub, body=body, headers=headers)
                resp = conn.getresponse()
            except OSError:
                conn.close()
                conn = None
    if conn is None:
        return h._send_json(502, {"error": {"code": "BOT_RUNTIME_UNAVAILABLE",
                                            "message": "Bot 运行时未启动或不可达（127.0.0.1:%d）" % _port()}})
    try:
        ctype = resp.getheader("Content-Type") or ""
        if "text/event-stream" in ctype:
            h.close_connection = True
            h.send_response(resp.status)
            for k, v in (("Content-Type", ctype), ("Cache-Control", "no-store"),
                         ("X-Accel-Buffering", "no"), ("Connection", "close")):
                h.send_header(k, v)
            h.end_headers()
            while True:
                chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(1024)
                if not chunk:
                    break
                h.wfile.write(chunk)
                h.wfile.flush()
            return None
        data = resp.read()
        h.send_response(resp.status)
        h.send_header("Content-Type", ctype or "application/json; charset=utf-8")
        h.send_header("Content-Length", str(len(data)))
        if _UPLOAD_FILE_RE.match(sub.split("?")[0]):
            # 上传的原始字节：保留运行时给的缓存、下载名与 nosniff 头
            for k in ("Cache-Control", "Content-Disposition", "X-Content-Type-Options"):
                v = resp.getheader(k)
                if v:
                    h.send_header(k, v)
        else:
            h.send_header("Cache-Control", "no-store")
        h.end_headers()
        h.wfile.write(data)
        return None
    except OSError:
        return None                                   # 下游断开
    finally:
        conn.close()
