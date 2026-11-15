# -*- coding: utf-8 -*-
"""
Memory Gateway 同源代理服务器

解决 CORS 问题的根本方案：
  - 页面和 API 都从 http://127.0.0.1:8200 提供
  - 浏览器看到的全是同源请求，不触发 CORS 检查
  - /api/* 和 /health 转发到 Gateway (8096)
  - 其他路径提供本地静态文件

用法: python gateway-proxy.py
"""
import http.server
import socketserver
import urllib.request
import urllib.error
import ctypes
import hashlib
import hmac
import json
import sqlite3
import os
import re
import sys
import threading
import time
import uuid
from ctypes import wintypes
from datetime import datetime, timezone
from urllib.parse import urlsplit, parse_qs, unquote, urlencode, quote

import http.client
import socket

import agent_knowledge as ak
import agent_live as al
import local_agents as la
import agent_tools as at
import card_admin
import client_connect as ccx
import team_lead as tl
import layers
import memory_constellation as mc
import memory_vector as mv
import memory_events as me
import memory_doctor as md
import memory_chat as mchat
import skill_registry as sr
import bot_tasks as bt
import bot_inbox as bi
import bot_runtime_pass as brp   # 003 Bot 运行时透传
import event_bus as eb
import job_reconciler as jr
import quality_monitor as qm   # 005 记忆体检面板：/api/quality/* 与定时体检

PROXY_PORT = 8200
LISTEN_HOST = os.environ.get("MG_LISTEN_HOST", "0.0.0.0")  # 局域网访问：默认 0.0.0.0；仅本机时设 MG_LISTEN_HOST=127.0.0.1
GATEWAY = "http://127.0.0.1:8096"
CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(CONSOLE_DIR, "web")      # 只对外提供看板页面和前端依赖，不暴露代码/日志/备份
RUN_DIR = os.path.join(CONSOLE_DIR, "run")         # 守护进程的状态文件与控制标志
BOOTSTRAP_FILE = r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt"
TASK_NAME = "MemoryGatewaySupervisor"
HOME_PAGE = "/memory-gateway-dashboard.html"
DB_PATH = r"F:\memory_plus\.runtime\memory-gateway.db"
SECRETS_DIR = r"F:\memory_plus\.runtime\secrets"

# 下游 agent 的 LLM 入口：/<客户端>/<通道或别名>/v1/<协议>，以及网关默认的 /v1/messages。
# 代理先按 Key 的身份卡注入知识，再转给网关（网关负责录制与转发上游）。
LLM_PATH = re.compile(r"^(?:/(?:codebuddy|claude-code|codex|dsh)/[^/]+)?/v1/"
                      r"(?:chat/completions|messages|responses)$")
CLIENT_PREFIX = re.compile(r"^/(?:codebuddy|claude-code|codex|dsh)/[A-Za-z0-9_.\-]+/v1/")
MODELS_PATH = re.compile(r"^/(?:(?:codebuddy|claude-code|codex|dsh)/[A-Za-z0-9_.\-]+/)?v1/models$")
MODELS_PROTOCOLS = {"codebuddy": "chat_completions", "dsh": "chat_completions",
                    "claude-code": "anthropic_messages", "codex": "responses"}
# 统一入口：所有下游只配一个 Base URL（http://127.0.0.1:8200，OpenAI 系用 .../v1），身份卡由 API Key 决定。
# /v1/<协议> 按路径定协议、按请求里的 model 选通道，改写成网关认识的 /<客户端>/<通道>/v1/<协议>。
UNIFIED = {"chat/completions": ("codebuddy", "chat_completions"), "messages": ("claude-code", "anthropic_messages"),
           "responses": ("codex", "responses")}


# ---------------------------------------------------------------------------
# 通道多模型（和 NEWAPI 渠道同一个语义：一条通道 = 一个上游地址 + 一把 Key + 一份可用模型清单）
#   清单存在 upstream_channels.capabilities_json 的 "models" 键里（不改库结构、闭源网关不受影响、
#   全局通道镜像到各团队时本来就会带上这一列）。通道行里的 model 仍是「默认模型」：
#   下游没写模型时兜底、记忆管理员默认用它，同时一定算在这条通道的可用模型里。
#   铁律（来自 NEWAPI 的教训）：绝不拿上游 /models 的返回直接覆盖清单——上游列表常常不全；
#   页面上只做「勾选、追加、手动添加」，保存的是用户确认过的那份。
# ---------------------------------------------------------------------------
MAX_CHANNEL_MODELS = 500
MAX_MODEL_ID_LEN = 200


def clean_model_list(value):
    """校验并整理模型清单：必须是字符串列表，去掉首尾空白、去重、保持原顺序。不合法抛 ValueError。"""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("models 必须是字符串列表")
    out, seen = [], set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("models 里只能放字符串")
        mid = item.strip()
        if not mid:
            continue
        if len(mid) > MAX_MODEL_ID_LEN or any(ord(ch) < 32 or ord(ch) == 127 for ch in mid):
            raise ValueError("模型名不合法：%s" % mid[:40])
        if mid not in seen:
            seen.add(mid)
            out.append(mid)
    if len(out) > MAX_CHANNEL_MODELS:
        raise ValueError("一条通道最多保存 %d 个模型" % MAX_CHANNEL_MODELS)
    return out


def _caps_dict(caps_json):
    """capabilities_json → dict；空、坏掉或不是对象一律当 {}（不抛错：老数据里什么都可能有）。"""
    if isinstance(caps_json, dict):
        return dict(caps_json)
    try:
        data = json.loads(caps_json) if caps_json else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def saved_models(caps_json):
    """通道里保存的模型清单（不含默认模型）；读不出来就是空列表。"""
    try:
        return clean_model_list(_caps_dict(caps_json).get("models"))
    except ValueError:
        return []


def channel_model_ids(default_model, caps_json):
    """这条通道能用的全部模型：默认模型在前，后面是保存的清单，去重保序。"""
    out, seen = [], set()
    for mid in [default_model or ""] + saved_models(caps_json):
        mid = mid.strip() if isinstance(mid, str) else ""
        if mid and mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def merge_models_into_caps(caps_json, models):
    """把模型清单写进 capabilities_json（保留里面别的键），返回新的 JSON 文本。"""
    caps = _caps_dict(caps_json)
    caps["models"] = clean_model_list(models)
    return json.dumps(caps, ensure_ascii=False, separators=(",", ":"))


def pick_channel_for_model(rows, model):
    """rows = [(通道名, 默认模型, capabilities_json[, 优先级])]，已按优先级排好。返回选中的通道名；rows 为空返回 None。

    顺序（每一档都按优先级从高到低找第一条）：
      1. 默认模型正好就是这个模型的通道——这是老规则，给通道配了清单之后也必须先看它：
         比如「自媒体」通道的默认模型是 gpt-6-astra，哪怕「大浪」通道的清单里也有 gpt-6-astra，也还是走「自媒体」；
      2. 模型名在通道清单里的通道；
      3. 忽略大小写后一致的（默认模型或清单里）；
      4. 名叫 default 的通道；
      5. 优先级最高的那条（下游写的模型原样转给上游，由上游决定认不认）。"""
    if not rows:
        return None
    model = (model or "").strip()
    if model:
        for r in rows:
            if (r[1] or "").strip() == model:
                return r[0]
        # 第 2、3 档：优先级数字小的先；优先级相同按通道名排——不看建通道的先后，
        # 因为全局通道镜像到每个团队的时间不一样，按建的先后会让同一个模型在不同团队走到不同通道
        sets = [((r[3] if len(r) > 3 else i), r[0], channel_model_ids(r[1], r[2])) for i, r in enumerate(rows)]
        for hit in (lambda ids: model in ids, lambda ids: any(x.lower() == model.lower() for x in ids)):
            found = sorted((pri, name) for pri, name, ids in sets if hit(ids))
            if found:
                return found[0][1]
    return next((r[0] for r in rows if r[0] == "default"), None) or rows[0][0]


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """拉模型列表时带着 Key：只允许跳到同一个主机（比如 http→https）；跳去别的主机就拒绝，免得 Key 被带过去。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).hostname != urlsplit(req.full_url).hostname:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Cloudflare 会按 UA 拦截默认的 Python-urllib（Error 1010），必须伪装浏览器
_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")


def fetch_upstream_models(base_url, api_key, protocol="chat_completions", opener=None):
    """用「上游地址 + Key」向上游要模型列表（OpenAI 与多数中转站的 GET <base>/models 约定）。

    返回 {"ok", "count", "models"(去重排序), "message"?, "status"?, "partial"?}；上游拒绝或连不上时 ok=False 并如实带上原话，
    绝不编造列表。Key 只在请求头里出现，错误信息里出现的 Key 会被打码。支持 Anthropic 的 has_more/after_id 翻页；
    其它翻页方式拿到第一页后停下并标 partial，让页面提醒「可能不全」。限制：不跟随跨主机重定向、总共读 4MB、25 秒、最多 20 页。
    """
    scrub = lambda s: str(s).replace(api_key, "***") if api_key else str(s)
    base = (base_url or "").strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return {"ok": False, "models": [], "count": 0, "message": "上游地址不合法（需要 http/https 地址，且不带账号密码）"}
    if protocol == "anthropic_messages" and not parts.path:
        base += "/v1"                      # Anthropic 原生只填根地址，模型端点在 /v1 下
    models_url = base if base.endswith("/models") else base + "/models"
    opener = opener or urllib.request.build_opener(_SameHostRedirect)
    models, seen, cursors, partial = [], set(), set(), False
    page_url = models_url
    deadline, remaining = time.monotonic() + 25, 4 * 1024 * 1024
    for _ in range(20):
        timeout = deadline - time.monotonic()
        if timeout <= 0 or remaining <= 0:
            partial = True
            break
        req = urllib.request.Request(page_url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", _BROWSER_UA)
        req.add_header("Authorization", "Bearer " + api_key)
        if protocol == "anthropic_messages":
            req.add_header("X-Api-Key", api_key)
            req.add_header("Anthropic-Version", "2023-06-01")
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(remaining + 1)
        except urllib.error.HTTPError as e:
            detail = scrub(e.read().decode("utf-8", "replace")[:200])
            return {"ok": False, "status": e.code, "models": [], "count": 0, "message": "上游返回 %s：%s" % (e.code, detail)}
        except Exception as e:
            return {"ok": False, "models": [], "count": 0, "message": "无法连接 %s：%s" % (scrub(page_url), scrub(e))}
        remaining -= len(raw)
        if remaining < 0:
            return {"ok": False, "models": [], "count": 0, "message": "上游返回的模型列表太大（超过 4MB），已放弃"}
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {"ok": False, "models": [], "count": 0, "message": "上游返回的不是 JSON（可能地址不对，或需要登录页）"}
        items = (data.get("data") or data.get("models")) if isinstance(data, dict) else data
        if not isinstance(items, list):
            return {"ok": False, "models": [], "count": 0, "message": "上游返回的格式不是模型列表"}
        for it in items:
            mid = (it.get("id") or it.get("name")) if isinstance(it, dict) else it
            if not isinstance(mid, str):
                continue
            mid = mid.strip()
            if mid.startswith("models/"):          # Gemini 风格 models/gemini-xxx
                mid = mid[len("models/"):]
            if mid and mid not in seen:
                seen.add(mid)
                models.append(mid)
        if not (isinstance(data, dict) and (data.get("has_more") or data.get("next_page"))):
            break
        cursor = data.get("last_id")
        if protocol != "anthropic_messages" or not isinstance(cursor, str) or not cursor or cursor in cursors:
            partial = True
            break
        cursors.add(cursor)
        page_url = models_url + "?" + urlencode({"after_id": cursor})
    else:
        partial = True
    models.sort()
    out = {"ok": True, "count": len(models), "models": models}
    if partial:
        out["partial"] = True
        out["message"] = "上游列表分页没拿全，下面的可能不完整；缺的模型可以手动添加"
    return out


def unified_route(path, team_id, model):
    """/v1/chat/completions 之类的统一路径 → (改写后的路径, 选中的通道名)；不是统一路径或选不出通道时返回 (None, None)。"""
    route, _, query = path.partition("?")
    m = re.fullmatch(r"/v1/(chat/completions|messages|responses)", route)
    if not m or not team_id:
        return None, None
    client, proto = UNIFIED[m.group(1)]
    con = sqlite3.connect("file:" + DB_PATH.replace("\\", "/") + "?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT name, model, capabilities_json, priority FROM upstream_channels "
                           "WHERE team_id=? AND protocol=? AND enabled=1 "
                           "ORDER BY priority, created_at", (team_id, proto)).fetchall()
    finally:
        con.close()
    if not rows:
        return False, proto                  # 统一路径，但这个团队没有这个协议的通道
    pick = pick_channel_for_model(rows, model)
    return "/%s/%s/v1/%s" % (client, quote(pick, safe=""), m.group(1)) + ("?" + query if query else ""), pick
_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
        "transfer-encoding", "upgrade", "host", "content-length", "accept-encoding"}

# 需要转发到 Gateway 的路径前缀
API_PREFIXES = ("/api/", "/health", "/v1/", "/mcp/")

# 客户端（Unity 看板 exe）：路径可用环境变量 MG_CLIENT_EXE 覆盖（契约 §6）；_CLIENT 记 Popen 句柄与 tasklist 缓存
def _client_exe_path(env=None):
    """MG_CLIENT_EXE 非空则用之，否则用 CONSOLE_DIR 下的默认路径（只读环境变量，不接受请求参数）。"""
    v = (os.environ if env is None else env).get("MG_CLIENT_EXE")
    return v or os.path.join(CONSOLE_DIR, "client-unity", "Build", "MgBotOffice.exe")


CLIENT_EXE = _client_exe_path()
_CLIENT = {"proc": None, "pids": [], "at": 0.0}
_CLIENT_POLL_SECS, _CLIENT_POLL_STEP = 8.0, 0.5                 # F-BUILD-5：launch 代启后轮询进程表取真实 pid 的上限与间隔（秒）
_client_lock = threading.Lock()
_CLIENT_NAME_OK = re.compile(r"[A-Za-z0-9._\-]+")               # F-7：映像名只允许这些字符（拼进 tasklist 过滤条件）
_FWD_HEADERS = ("X-Forwarded-For", "X-Real-IP", "Forwarded", "Via")   # 附录 A.4：经转发的引导请求一律拒绝


def _tasklist_pids(raw, name):
    """解析 tasklist /FI "IMAGENAME eq …" /NH /FO CSV 的输出（控制台 GBK）：映像名与 name 相同（忽略大小写）的 PID 列表。
    "INFO: No tasks …" 之类提示行不是多列 CSV，自然跳过。"""
    import csv
    import io
    text = raw.decode("gbk", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    pids = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) > 1 and row[0].strip().lower() == name.lower() and row[1].strip().isdigit():
            pids.append(int(row[1]))
    return pids


def _client_pids(force=False):
    """本机客户端进程 PID（tasklist 按映像名过滤，缓存 5 秒；文件名含不允许字符或 tasklist 失败都按没有处理）。"""
    import subprocess
    if not force and time.time() - _CLIENT["at"] < 5:       # force=True：忽略缓存，直接查进程表（R3-F-1）
        return _CLIENT["pids"]
    name, pids = os.path.basename(CLIENT_EXE), []
    if _CLIENT_NAME_OK.fullmatch(name):
        try:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq " + name, "/NH", "/FO", "CSV"],
                                 capture_output=True, timeout=8, creationflags=0x08000000).stdout
            pids = _tasklist_pids(out or b"", name)
        except (OSError, subprocess.SubprocessError):
            pids = []
    _CLIENT.update(pids=pids, at=time.time())
    return pids

# ---------------------------------------------------------------------------
# DPAPI：网关（Go）用 crypt32.CryptProtectData 加密上游密钥，
# 按 api_key_ref 作文件名存在 SECRETS_DIR。这里用同一组 Win32 API 写入，
# 网关即可正常解密，无需改动网关。
# ---------------------------------------------------------------------------
_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
_crypt32.CryptProtectData.restype = wintypes.BOOL

_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR),
    ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
_crypt32.CryptUnprotectData.restype = wintypes.BOOL


def _blob_bytes(blob):
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        _kernel32.LocalFree(blob.pbData)


def dpapi_encrypt(plaintext):
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _DATA_BLOB()
    if not _crypt32.CryptProtectData(ctypes.byref(src), None, None, None, None,
                                     _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    return _blob_bytes(out)


def dpapi_decrypt(ciphertext):
    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    src = _DATA_BLOB(len(ciphertext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _DATA_BLOB()
    if not _crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None,
                                       _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    return _blob_bytes(out).decode("utf-8")


def store_secret(plaintext):
    """写入密钥，返回 api_key_ref（文件名）。"""
    os.makedirs(SECRETS_DIR, exist_ok=True)
    ref = uuid.uuid4().hex
    with open(os.path.join(SECRETS_DIR, ref), "wb") as f:
        f.write(dpapi_encrypt(plaintext))
    return ref


def read_secret(ref):
    """读回明文；失败返回 None（不抛，避免影响列表接口）。"""
    if not ref:
        return None
    try:
        with open(os.path.join(SECRETS_DIR, ref), "rb") as f:
            return dpapi_decrypt(f.read())
    except Exception:
        return None


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# 鉴权：代理自己处理的接口（通道、记忆星图）直接读写 SQLite，不经过网关的鉴权。
# 响应头带 Access-Control-Allow-Origin: *，若不校验，任意网页都能改本机配置。
# 这里把 Bearer 令牌交给网关的管理接口验证，结果缓存一分钟。
# ---------------------------------------------------------------------------
_AUTH_TTL = 60
_auth_cache = {}
_auth_lock = threading.Lock()


def token_is_admin(auth_header):
    """管理员判定（005 修复越权）：只认引导 Key，或 api_keys 里 scopes 含 "admin" 且启用未吊销的 Key。
    旧逻辑把「网关 /api/teams 返回 200」当管理员，而网关对任何身份卡 Key 都返回 200，等于人人是管理员。"""
    if not auth_header or not auth_header.startswith("Bearer "):
        return False
    token = auth_header[7:].strip()
    if not token:
        return False
    now = time.time()
    with _auth_lock:
        exp = _auth_cache.get(auth_header)
        if exp and exp > now:
            return True
    ok = False
    boot = bootstrap_key()
    if boot and hmac.compare_digest(token.encode("utf-8"), boot.encode("utf-8")):
        ok = True
    else:
        try:
            h = hashlib.sha256(token.encode("utf-8")).hexdigest()
            con = sqlite3.connect("file:%s?mode=ro" % DB_PATH.replace("\\", "/"), uri=True, timeout=5)
            try:
                r = con.execute("SELECT scopes, enabled, revoked_at, expires_at FROM api_keys WHERE key_hash=?",
                                (h,)).fetchone()
            finally:
                con.close()
            if r and r[1] and not r[2]:
                try:
                    scopes = json.loads(r[0] or "[]")
                except ValueError:
                    scopes = []
                ok = "admin" in scopes
        except Exception:
            ok = False
    if ok:
        with _auth_lock:
            _auth_cache[auth_header] = now + _AUTH_TTL
    return ok


def _mask_key(pt):
    """令牌脱敏：前 6 后 4，中间用 •；没有明文返回 None。"""
    if not pt:
        return None
    if len(pt) <= 12:
        return "••••"
    return pt[:6] + "••••" + pt[-4:]


class ProxyHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def end_headers(self):
        # 看板的 JS / CSS / HTML 改得很勤：要求浏览器每次先问一下，免得一直跑旧的三维脚本或旧页面
        if self.command == "GET" and self.path.split("?")[0].endswith((".js", ".mjs", ".css", ".html")):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        sys.stdout.write("[proxy] %s\n" % (fmt % args))
        sys.stdout.flush()

    def _is_api(self):
        return any(self.path.startswith(p) for p in API_PREFIXES)

    def _send_cors(self):
        """面板以 file:// 打开时 Origin 为 null，必须显式放行，
        否则 PATCH/DELETE 的预检会被浏览器拦掉。"""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods",
                         "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers",
                         "Content-Type, Authorization, X-Team-Id, "
                         "X-Api-Key, Anthropic-Version, Mcp-Protocol-Version, Mcp-Session-Id")
        self.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _forward(self, method):
        """把请求原样转发给 Gateway，再把响应原样返回浏览器。
        005：/api/ 下的网关管理接口（团队、身份卡等）要管理员 Key——网关自己对任何身份卡 Key 都放行。"""
        if self.path.startswith("/api/") and not self._require_admin():
            return
        target = GATEWAY + self.path

        body = None
        length = self.headers.get("Content-Length")
        if length:
            body = self.rfile.read(int(length))

        req = urllib.request.Request(target, data=body, method=method)

        # 转发关键请求头（跳过 Host / 连接类头）
        for name in ("Content-Type", "Authorization", "X-Team-Id",
                     "X-Api-Key", "Accept", "Anthropic-Version"):
            val = self.headers.get(name)
            if val:
                req.add_header(name, val)

        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
                self.send_response(resp.status)
                ctype = resp.headers.get("Content-Type", "application/json")
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self._send_cors()
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type",
                             e.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(data)))
            self._send_cors()
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            msg = ('{"error":{"type":"proxy_error","message":"%s"}}'
                   % str(e).replace('"', "'")).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self._send_cors()
            self.end_headers()
            self.wfile.write(msg)

    def _send_json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # 只给浏览器压缩：Node 自带 fetch（undici）收 gzip 时遇到我们这种「发完即关连接」会内部断言崩溃，脚本 / 测试走原文
        gz = (len(data) > 65536 and "gzip" in (self.headers.get("Accept-Encoding") or "")
              and "Mozilla" in (self.headers.get("User-Agent") or ""))
        if gz:                                        # 大响应压缩：记忆宇宙等几 MB 的 JSON 压到几分之一
            import gzip
            data = gzip.compress(data, 5)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if gz:
            self.send_header("Content-Encoding", "gzip"); self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self._send_cors()
        self.end_headers()
        self.wfile.write(data)

    def _gateway_call(self, method, path, body=None):
        """调 Gateway，返回 (status, parsed_json)。"""
        req = urllib.request.Request(GATEWAY + path, data=body, method=method)
        for name in ("Authorization", "X-Team-Id", "X-Api-Key", "Accept"):
            val = self.headers.get(name)
            if val:
                req.add_header(name, val)
        if body is not None:
            # body 已被重新序列化，长度必须按新字节数算，不能沿用原始 Content-Length
            req.add_header("Content-Type", "application/json; charset=utf-8")
            req.add_header("Content-Length", str(len(body)))
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                # Gateway 偶发返回 GBK 编码的中文，严格 utf-8 会抛异常
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = raw.decode("gbk", "replace")
                return resp.status, json.loads(text)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"error": {"message": raw}}

    def _keys_list(self):
        """GET /api/api-keys —— 从库里补 identity_card_id 与卡片信息。"""
        try:
            status, payload = self._gateway_call("GET", self.path)
            if status != 200:
                return self._send_json(status, payload)
            keys = payload.get("api_keys") or []
            if keys:
                con = sqlite3.connect(DB_PATH)
                con.row_factory = sqlite3.Row
                self._ensure_meta_table(con)
                cur = con.cursor()
                for k in keys:
                    # 绑卡以附表为准（Gateway 的 api_keys 表未必有该列）
                    cur.execute(
                        "SELECT m.identity_card_id AS cid, ic.name AS nm, ic.role AS rl, "
                        "m.display_name AS dn, m.plaintext AS pt "
                        "FROM api_key_meta m "
                        "LEFT JOIN identity_cards ic ON m.identity_card_id = ic.id "
                        "WHERE m.key_id = ?",
                        (k.get("id"),))
                    row = cur.fetchone()
                    if row and row["cid"]:
                        k["identity_card_id"] = row["cid"]
                        k["identity_card_name"] = row["nm"]
                        k["identity_card"] = {"name": row["nm"], "role": row["rl"]}
                    else:
                        k["identity_card_id"] = None
                        k["identity_card_name"] = None
                    k["name"] = (row["dn"] if row else None) or ""
                    # 列表不返回明文（见 proxy-4fix 证据第 2 节）：只给脱敏值 + 是否有明文可取。
                    # 明文走 POST /api/api-keys/{id}/reveal（管理员）；代理内部一键接入直接读附表，不经过这里。
                    pt = (row["pt"] if row else None) or None
                    k.pop("key", None)
                    k["key_masked"] = _mask_key(pt)
                    k["has_plaintext"] = bool(pt)
                    k["protected"] = bool(k.get("id")) and k.get("id") == protected_key_id()
                con.close()
            return self._send_json(200, payload)
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _key_reveal(self):
        """POST /api/api-keys/{id}/reveal —— 取单把密钥的明文（管理员；POST；只回这一把；不进日志）。

        列表里没有明文；历史密钥只有哈希，返回 404。一键接入等代理内部流程直接读附表，不走这个接口。
        """
        key_id = unquote(self.path.split("?")[0].split("/")[3])
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            self._ensure_meta_table(con)
            row = con.execute("SELECT plaintext FROM api_key_meta WHERE key_id = ?", (key_id,)).fetchone()
        finally:
            con.close()
        pt = (row["plaintext"] if row else None) or None
        if not pt:
            return self._send_json(404, {"error": {"type": "not_found",
                "message": "这把令牌没有保存明文（历史令牌只有哈希，无法再显示）"}})
        return self._send_json(200, {"id": key_id, "key": pt})

    def _channels_list(self):
        """GET /api/upstream-channels —— 后端 501，通道只在 SQLite，这里直读。

        永不回传密钥明文；has_key 表示本机能否解析出该密钥。
        """
        try:
            con = sqlite3.connect(DB_PATH)
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT id, team_id, name, protocol, base_url, model, api_key_ref, "
                "priority, enabled, failover_channel_id, source, capabilities_json "
                "FROM upstream_channels ORDER BY team_id, priority").fetchall()
            rows = [r for r in rows if not (r["source"] or "").startswith(MIRROR_PREFIX)]   # 镜像不显示
            aliases = con.execute(
                "SELECT id, team_id, alias_name, protocol, target_channel_id "
                "FROM channel_aliases ORDER BY team_id, alias_name, protocol").fetchall()
            mtarget = dict(con.execute("SELECT id, substr(source, 8) FROM upstream_channels WHERE source LIKE 'mirror:%'").fetchall())
            con.close()

            channels = []
            for r in rows:
                ref = r["api_key_ref"] or ""
                # 密钥可能来自 SECRET_<ref> 环境变量，或 SECRETS_DIR 下的 DPAPI 文件
                has_key = bool(os.environ.get("SECRET_" + ref)) or \
                    (bool(ref) and os.path.isfile(os.path.join(SECRETS_DIR, ref)))
                channels.append({
                    "id": r["id"], "team_id": r["team_id"], "name": r["name"],
                    "protocol": r["protocol"], "base_url": r["base_url"],
                    "model": r["model"], "api_key_ref": ref,
                    "models": saved_models(r["capabilities_json"]),      # 通道清单（不含默认模型）；没配过就是空
                    "priority": r["priority"], "enabled": bool(r["enabled"]),
                    "failover_channel_id": r["failover_channel_id"],
                    "source": r["source"],
                    "has_key": has_key,
                })
            return self._send_json(200, {
                "channels": channels,
                # 指向镜像的别名，显示成指向它的主通道
                "aliases": [dict(a, target_channel_id=mtarget.get(a["target_channel_id"], a["target_channel_id"])) for a in aliases],
                "global": True,
            })
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _channel_write(self, method):
        """POST /api/upstream-channels        —— 新建通道
        PATCH /api/upstream-channels/{id}     —— 修改通道（含换密钥）

        api_key 只在请求里出现一次：立即 DPAPI 加密落盘，库里只留 api_key_ref。
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gbk", "replace")
            body = json.loads(text or "{}")

            api_key = body.pop("api_key", None)
            models_in = body.pop("models", None)       # 通道可用模型清单；不传 = 不动现有清单
            if models_in is not None:
                try:
                    models_in = clean_model_list(models_in)
                except ValueError as e:
                    return self._send_json(400, {"error": {"message": str(e)}})
            con = sqlite3.connect(DB_PATH)
            con.row_factory = sqlite3.Row

            if method == "POST":
                required = ("name", "protocol", "base_url", "model")
                missing = [f for f in required if not body.get(f)]
                if missing:
                    con.close()
                    return self._send_json(400, {"error": {
                        "message": "缺少必填字段: " + ", ".join(missing)}})
                if not api_key:
                    con.close()
                    return self._send_json(400, {"error": {
                        "message": "新建通道必须提供 api_key"}})

                caps = body.get("capabilities_json") or "{}"
                if models_in is not None:
                    caps = merge_models_into_caps(caps, models_in)
                ref = store_secret(api_key)
                cid = str(uuid.uuid4())
                ts = now_iso()
                con.execute(
                    "INSERT INTO upstream_channels(id, team_id, name, protocol, "
                    "base_url, model, api_key_ref, capabilities_json, priority, "
                    "enabled, failover_channel_id, source, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cid, body.get("team_id") or "team-default-001",
                     body["name"], body["protocol"], body["base_url"].rstrip("/"),
                     body["model"], ref, caps,
                     int(body.get("priority", 10)),
                     1 if body.get("enabled", True) else 0,
                     body.get("failover_channel_id"), "panel", ts, ts))
                con.commit()
                con.close()
                sync_global_channels()
                return self._send_json(201, {"id": cid, "api_key_ref": ref,
                                             "has_key": True})

            # PATCH：按 id 局部更新
            cid = self.path.rstrip("/").split("/")[-1]
            row = con.execute("SELECT api_key_ref, capabilities_json FROM upstream_channels WHERE id=?",
                              (cid,)).fetchone()
            if not row:
                con.close()
                return self._send_json(404, {"error": {"message": "通道不存在"}})
            if models_in is not None:        # 把清单合进 capabilities_json，别的键原样保留
                body["capabilities_json"] = merge_models_into_caps(
                    body["capabilities_json"] if "capabilities_json" in body else row["capabilities_json"], models_in)

            sets, vals = [], []
            for col in ("name", "protocol", "base_url", "model", "team_id",
                        "capabilities_json", "failover_channel_id"):
                if col in body:
                    v = body[col]
                    if col == "base_url" and isinstance(v, str):
                        v = v.rstrip("/")
                    sets.append(col + "=?")
                    vals.append(v)
            if "priority" in body:
                sets.append("priority=?")
                vals.append(int(body["priority"]))
            if "enabled" in body:
                sets.append("enabled=?")
                vals.append(1 if body["enabled"] else 0)

            new_ref = None
            if api_key:
                new_ref = store_secret(api_key)
                sets.append("api_key_ref=?")
                vals.append(new_ref)

            if not sets:
                con.close()
                return self._send_json(400, {"error": {"message": "没有可更新的字段"}})

            sets.append("updated_at=?")
            vals.append(now_iso())
            vals.append(cid)
            con.execute("UPDATE upstream_channels SET " + ", ".join(sets) +
                        " WHERE id=?", vals)
            con.commit()
            con.close()
            sync_global_channels()        # 镜像跟着换（含新密钥），之后再删旧密钥文件

            # 换了密钥就清掉旧文件，避免 secrets 目录堆积废弃凭证
            if new_ref and row["api_key_ref"] and row["api_key_ref"] != new_ref:
                old = os.path.join(SECRETS_DIR, row["api_key_ref"])
                if os.path.isfile(old):
                    try:
                        os.remove(old)
                    except OSError:
                        pass

            resp = {"id": cid, "updated": True}
            if new_ref:
                resp["api_key_ref"] = new_ref
                resp["has_key"] = True
            return self._send_json(200, resp)
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _channel_delete(self):
        """DELETE /api/upstream-channels/{id} —— 删通道并清理其密钥文件。"""
        try:
            cid = self.path.rstrip("/").split("/")[-1]
            con = sqlite3.connect(DB_PATH)
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT api_key_ref FROM upstream_channels WHERE id=?",
                              (cid,)).fetchone()
            if not row:
                con.close()
                return self._send_json(404, {"error": {"message": "通道不存在"}})
            con.execute("DELETE FROM upstream_channels WHERE id=?", (cid,))
            con.execute("DELETE FROM channel_aliases WHERE target_channel_id=?", (cid,))
            con.commit()
            con.close()
            sync_global_channels()        # 删掉它在各团队的镜像（镜像共用这把密钥，之后才删密钥文件）

            if row["api_key_ref"]:
                p = os.path.join(SECRETS_DIR, row["api_key_ref"])
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            return self._send_json(200, {"deleted": cid})
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _models(self):
        """OpenAI-compatible discovery; authenticate locally, never forward a client key upstream."""
        def fail(status, kind, message):
            return self._send_json(status, {"error": {"type": kind, "message": message}})

        try:
            # Do not use the knowledge-injection key cache: revocation must be immediate.
            auth = self.headers.get("Authorization") or ""
            tokens = [auth[7:].strip() if auth.lower().startswith("bearer ") else "",
                      (self.headers.get("X-Api-Key") or "").strip()]
            if not any(tokens):
                return fail(401, "authentication_error", "需要有效的网关 API Key")
            con = sqlite3.connect("file:" + DB_PATH.replace("\\", "/") + "?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                me = None
                for token in filter(None, tokens):
                    me = con.execute(
                        "SELECT k.team_id, k.scopes FROM api_keys k JOIN teams t ON t.id=k.team_id "
                        "WHERE k.key_hash=? AND k.enabled=1 AND k.revoked_at IS NULL AND t.status='active' "
                        "AND (k.expires_at IS NULL OR k.expires_at='' OR julianday(k.expires_at)>julianday('now'))",
                        (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
                    if me:
                        break
                if not me:
                    return fail(401, "authentication_error", "需要有效的网关 API Key")
                try:
                    scopes = json.loads(me["scopes"])
                except (TypeError, ValueError):
                    scopes = []
                if not isinstance(scopes, list) or not any(s in ("gateway", "admin", "*") for s in scopes):
                    return fail(403, "permission_error", "API Key 没有 gateway 权限")
                parts = urlsplit(self.path)
                segments = parts.path.strip("/").split("/")
                client, name = (segments[0], segments[1]) if len(segments) == 4 else ("codebuddy", "default")
                proto = parse_qs(parts.query).get("protocol", [MODELS_PROTOCOLS[client]])[0]
                if proto not in self._ALIAS_PROTOCOLS:
                    return fail(400, "invalid_request_error", "不支持的 protocol")
                union_list = None
                if len(segments) != 4:
                    # 统一入口（不指定通道名）：只要有通道配了模型清单，就返回本团队所有启用通道的模型并集
                    # （和请求路由同一套口径：下游看到什么模型，就能走到哪条通道）；没有任何清单时走下面的老逻辑。
                    all_rows = con.execute(
                        "SELECT name, model, capabilities_json FROM upstream_channels "
                        "WHERE team_id=? AND protocol=? AND enabled=1 ORDER BY priority, name",
                        (me["team_id"], proto)).fetchall()
                    if any(saved_models(r["capabilities_json"]) for r in all_rows):
                        union_list, seen_ids = [], set()
                        for r in all_rows:
                            for mid in channel_model_ids(r["model"], r["capabilities_json"]):
                                if mid not in seen_ids:
                                    seen_ids.add(mid)
                                    union_list.append({"id": mid, "object": "model", "created": 0, "owned_by": r["name"]})
                alias = con.execute("SELECT target_channel_id FROM channel_aliases WHERE team_id=? AND alias_name=? AND protocol=?",
                                    (me["team_id"], name, proto)).fetchone()
                base = ("SELECT base_url, api_key_ref, protocol, name, model, capabilities_json "
                        "FROM upstream_channels WHERE team_id=? AND protocol=? AND enabled=1 ")
                params = (me["team_id"], proto)
                if alias:
                    ch = con.execute(base + "AND id=?", params + (alias[0],)).fetchone()
                else:
                    ch = con.execute(base + "AND name=? ORDER BY priority, id LIMIT 1", params + (name,)).fetchone()
                    if not ch and name == "default":
                        ch = con.execute(base + "ORDER BY priority, id LIMIT 1", params).fetchone()
            finally:
                con.close()
            if union_list is not None:
                return self._send_json(200, {"object": "list", "data": union_list})
            if not ch:
                return fail(404, "not_found_error", "没有可用的匹配通道")
            if saved_models(ch["capabilities_json"]):
                # 指定了通道且它配了清单：直接给这条通道的清单（不用再去问上游，也不会漏出清单之外的模型）
                return self._send_json(200, {"object": "list", "data": [
                    {"id": mid, "object": "model", "created": 0, "owned_by": ch["name"]}
                    for mid in channel_model_ids(ch["model"], ch["capabilities_json"])]})
            secret = read_secret(ch["api_key_ref"])
            if not secret:
                return fail(502, "upstream_error", "上游凭证不可用")
            base_url = (ch["base_url"] or "").rstrip("/")
            upstream = urlsplit(base_url)
            if (upstream.scheme not in ("http", "https") or not upstream.hostname
                    or upstream.username or upstream.password or upstream.query or upstream.fragment):
                return fail(502, "upstream_error", "上游地址不可用")
            # Native Anthropic clients store a root URL; their models endpoint still lives under /v1.
            if proto == "anthropic_messages" and not upstream.path:
                base_url += "/v1"
            models_url = base_url + ("" if base_url.endswith("/models") else "/models")
            # Reject redirects rather than leaking stored credentials to another host.
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    return None
            try:
                opener = urllib.request.build_opener(NoRedirect)
                models, seen, cursors = [], set(), set()
                page_url = models_url
                deadline, remaining = time.monotonic() + 25, 4 * 1024 * 1024
                for _ in range(20):
                    timeout = deadline - time.monotonic()
                    if timeout <= 0 or remaining <= 0:
                        raise ValueError("model discovery limit exceeded")
                    req = urllib.request.Request(page_url)
                    req.add_header("Accept", "application/json")
                    req.add_header("User-Agent", "Mozilla/5.0 MemoryGateway")
                    if proto == "anthropic_messages":
                        req.add_header("X-Api-Key", secret)
                        req.add_header("Anthropic-Version", "2023-06-01")
                    else:
                        req.add_header("Authorization", "Bearer " + secret)
                    with opener.open(req, timeout=timeout) as resp:
                        raw = resp.read(remaining + 1)
                    remaining -= len(raw)
                    if remaining < 0:
                        raise ValueError("model list too large")
                    data = json.loads(raw.decode("utf-8"))
                    items = data.get("data") if isinstance(data, dict) else data
                    if not isinstance(items, list):
                        raise ValueError("invalid model list")
                    for item in items:
                        mid = item.get("id") if isinstance(item, dict) else item
                        if not isinstance(mid, str) or not mid or mid in seen:
                            continue
                        seen.add(mid)
                        models.append({"id": mid, "object": "model", "created": 0, "owned_by": "upstream"})
                    if not isinstance(data, dict) or not (data.get("has_more") or data.get("next_page")):
                        return self._send_json(200, {"object": "list", "data": models})
                    # Anthropic uses after_id; other pagination formats fail explicitly, never return a partial list.
                    cursor = data.get("last_id")
                    if proto != "anthropic_messages" or not isinstance(cursor, str) or not cursor or cursor in cursors:
                        raise ValueError("unsupported model pagination")
                    cursors.add(cursor)
                    page_url = models_url + "?" + urlencode({"after_id": cursor})
                raise ValueError("too many model pages")
            except Exception:
                return fail(502, "upstream_error", "上游模型发现失败")
        except Exception:
            return fail(503, "service_unavailable", "模型发现暂不可用")

    def _channel_models(self):
        """POST /api/upstream-channels/fetch-models —— 用 base_url + api_key 拉模型列表。

        既支持"新建时先探测"（直接传 api_key），
        也支持"已有通道复用密钥"（只传 channel_id）。
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8", "replace") or "{}")

            base_url = (body.get("base_url") or "").rstrip("/")
            api_key = body.get("api_key")
            cid = body.get("channel_id")
            protocol = body.get("protocol")

            if cid and not (base_url and api_key and protocol):
                con = sqlite3.connect(DB_PATH)
                con.row_factory = sqlite3.Row
                row = con.execute(
                    "SELECT base_url, api_key_ref, protocol FROM upstream_channels WHERE id=?",
                    (cid,)).fetchone()
                con.close()
                if row:
                    base_url = base_url or (row["base_url"] or "").rstrip("/")
                    api_key = api_key or read_secret(row["api_key_ref"])
                    protocol = protocol or row["protocol"]

            if not base_url:
                return self._send_json(400, {"error": {"message": "缺少 base_url"}})
            if not api_key:
                return self._send_json(400, {"error": {
                    "message": "缺少 api_key（该通道的密钥也无法解析）"}})

            result = fetch_upstream_models(base_url, api_key, protocol or "chat_completions")
            return self._send_json(200, result)
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    _ALIAS_PROTOCOLS = ("anthropic_messages", "chat_completions", "responses")

    def _alias_create(self):
        """POST /api/channel-aliases —— 给通道起路径别名（/codebuddy/<别名>/v1/...）。

        网关按 (team_id, alias_name, protocol) 查 channel_aliases 选通道，优先于通道名，
        所以别名只能指向同团队、同协议的通道，否则请求会被转给不兼容的上游。
        """
        try:
            body = self._json_body()
            team_id = (body.get("team_id") or "").strip()
            name = (body.get("alias_name") or "").strip()
            proto = body.get("protocol")
            target = body.get("target_channel_id")
            if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", name):
                return self._send_json(400, {"error": {
                    "message": "别名只能用字母、数字、_ . -（1~64 位），它会出现在请求路径里"}})
            if proto not in self._ALIAS_PROTOCOLS:
                return self._send_json(400, {"error": {
                    "message": "protocol 必须是 " + " / ".join(self._ALIAS_PROTOCOLS)}})
            con = sqlite3.connect(DB_PATH)
            con.row_factory = sqlite3.Row
            try:
                ch = con.execute("SELECT id, team_id, protocol, source FROM upstream_channels WHERE id=?",
                                 (target,)).fetchone()
                if not ch:
                    return self._send_json(400, {"error": {"message": "目标通道不存在"}})
                if ch["team_id"] != team_id:
                    # 通道是全局的：指向这个团队里的那份镜像
                    master = ch["source"][len(MIRROR_PREFIX):] if (ch["source"] or "").startswith(MIRROR_PREFIX) else ch["id"]
                    target = mirror_id(master, team_id)
                    if not con.execute("SELECT 1 FROM upstream_channels WHERE id=?", (target,)).fetchone():
                        return self._send_json(400, {"error": {
                            "message": "这个团队有自己的同名通道，别名请直接指向它"}})
                if ch["protocol"] != proto:
                    return self._send_json(400, {"error": {
                        "message": "协议不一致：目标通道是 %s" % ch["protocol"]}})
                if con.execute("SELECT 1 FROM channel_aliases WHERE team_id=? AND "
                               "alias_name=? AND protocol=?",
                               (team_id, name, proto)).fetchone():
                    return self._send_json(409, {"error": {
                        "message": "该团队在 %s 协议下已有同名别名" % proto}})
                aid, ts = str(uuid.uuid4()), now_iso()
                con.execute("INSERT INTO channel_aliases(id, team_id, alias_name, protocol, "
                            "target_channel_id, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                            (aid, team_id, name, proto, target, ts, ts))
                con.commit()
            finally:
                con.close()
            return self._send_json(201, {"id": aid, "team_id": team_id, "alias_name": name,
                                         "protocol": proto, "target_channel_id": target})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _alias_delete(self):
        try:
            aid = self.path.rstrip("/").split("/")[-1]
            con = sqlite3.connect(DB_PATH)
            try:
                n = con.execute("DELETE FROM channel_aliases WHERE id=?", (aid,)).rowcount
                con.commit()
            finally:
                con.close()
            if not n:
                return self._send_json(404, {"error": {"message": "别名不存在"}})
            return self._send_json(200, {"deleted": aid})
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _ensure_meta_table(self, con):
        """代理自己的附表：存名称与明文。网关只存 key_hash，明文一丢就不可恢复。

        注意：明文落盘等同于把凭证以可读形式保存在本机，仅适合本地单机场景。
        """
        con.execute("""CREATE TABLE IF NOT EXISTS api_key_meta (
            key_id TEXT PRIMARY KEY,
            display_name TEXT,
            plaintext TEXT,
            identity_card_id TEXT,
            created_at TEXT
        )""")
        # 早期版本的附表没有 identity_card_id，补列以兼容既有数据
        cols = {r[1] for r in con.execute("PRAGMA table_info(api_key_meta)")}
        if "identity_card_id" not in cols:
            con.execute("ALTER TABLE api_key_meta ADD COLUMN identity_card_id TEXT")

    def _keys_write(self, method):
        """POST/PUT/PATCH /api/api-keys —— 摘掉 Gateway 不认的字段，成功后落库。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            # 浏览器发 UTF-8；命令行工具（如 Windows curl）可能发 GBK 中文
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gbk", "replace")
            req_obj = json.loads(text or "{}")
            has_card = "identity_card_id" in req_obj
            card_id = req_obj.pop("identity_card_id", None)
            name = req_obj.pop("name", None)

            # 改名/改绑是代理本地能力，Gateway 没有对应路由。
            # 若剩余字段为空，说明这是纯元数据编辑，直接落库，不要转发。
            meta_only = method in ("PATCH", "PUT") and not req_obj
            target = self.path.split("?")[0].rstrip("/").split("/")[-1] if method in ("PATCH", "PUT") else ""
            if (target and target == protected_key_id() and not meta_only
                    and any(f in req_obj for f in ("enabled", "revoked", "revoked_at", "expires_at", "scopes", "status", "team_id"))):
                return self._send_json(403, {"error": {"type": "forbidden", "message": PROTECTED_KEY_MSG}})
            if (method in ("PATCH", "PUT") and target and set(req_obj) == {"enabled"}
                    and isinstance(req_obj["enabled"], bool)):
                # 005：停用 / 启用 Key。网关没有这个路由（原先转发得 404，停用不生效），代理直接改 api_keys.enabled
                if target == protected_key_id():
                    return self._send_json(403, {"error": {"type": "forbidden", "message": PROTECTED_KEY_MSG}})
                con = sqlite3.connect(DB_PATH)
                try:
                    n = con.execute("UPDATE api_keys SET enabled=? WHERE id=?",
                                    (1 if req_obj["enabled"] else 0, target)).rowcount
                    con.commit()
                finally:
                    con.close()
                if not n:
                    return self._send_json(404, {"error": {"type": "not_found", "message": "没有这把 Key"}})
                ak._key_cache.clear()                     # 身份解析缓存立刻失效，停用即时生效
                with _auth_lock:
                    _auth_cache.clear()
                return self._send_json(200, {"id": target, "enabled": req_obj["enabled"]})
            if meta_only:
                key_id = self.path.rstrip("/").split("/")[-1]
                con = sqlite3.connect(DB_PATH)
                self._ensure_meta_table(con)
                if name is not None:
                    con.execute(
                        "INSERT INTO api_key_meta(key_id, display_name) VALUES(?,?) "
                        "ON CONFLICT(key_id) DO UPDATE SET display_name=excluded.display_name",
                        (key_id, name))
                if has_card:
                    con.execute(
                        "INSERT INTO api_key_meta(key_id, identity_card_id) VALUES(?,?) "
                        "ON CONFLICT(key_id) DO UPDATE SET "
                        "identity_card_id=excluded.identity_card_id",
                        (key_id, card_id or None))
                con.commit()
                con.close()
                return self._send_json(200, {"id": key_id, "name": name,
                                             "identity_card_id": card_id or None})

            status, payload = self._gateway_call(
                method, self.path,
                json.dumps(req_obj, ensure_ascii=False).encode("utf-8"))
            if status not in (200, 201):
                return self._send_json(status, payload)

            key_id = payload.get("id") or self.path.rstrip("/").split("/")[-1]
            if key_id:
                con = sqlite3.connect(DB_PATH)
                self._ensure_meta_table(con)
                if has_card:
                    con.execute(
                        "INSERT INTO api_key_meta(key_id, identity_card_id) VALUES(?,?) "
                        "ON CONFLICT(key_id) DO UPDATE SET "
                        "identity_card_id=excluded.identity_card_id",
                        (key_id, card_id or None))
                    payload["identity_card_id"] = card_id or None
                # 生成时返回的明文只此一次，落到附表供后续复制
                plain = payload.get("key")
                if plain:
                    con.execute(
                        "INSERT INTO api_key_meta(key_id, display_name, plaintext, created_at) "
                        "VALUES(?,?,?,?) ON CONFLICT(key_id) DO UPDATE SET "
                        "display_name=COALESCE(excluded.display_name, display_name), "
                        "plaintext=COALESCE(excluded.plaintext, plaintext)",
                        (key_id, name, plain, payload.get("created_at")))
                elif name is not None:
                    con.execute(
                        "INSERT INTO api_key_meta(key_id, display_name) VALUES(?,?) "
                        "ON CONFLICT(key_id) DO UPDATE SET display_name=excluded.display_name",
                        (key_id, name))
                con.commit()
                con.close()
                if name is not None:
                    payload["name"] = name
            return self._send_json(status, payload)
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def _keys_delete(self):
        """DELETE /api/api-keys/{id} —— 网关删除成功后清掉附表残留。"""
        try:
            key_id = self.path.split("?")[0].rstrip("/").split("/")[-1]
            if key_id and key_id == protected_key_id():
                return self._send_json(403, {"error": {"type": "forbidden", "message": PROTECTED_KEY_MSG}})
            status, payload = self._gateway_call("DELETE", self.path)
            if status in (200, 204):
                con = sqlite3.connect(DB_PATH)
                self._ensure_meta_table(con)
                con.execute("DELETE FROM api_key_meta WHERE key_id = ?", (key_id,))
                con.commit()
                con.close()
            return self._send_json(status, payload or {"deleted": key_id})
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    # ------------------------------------------------------------------
    # 记忆星图
    # ------------------------------------------------------------------
    def _require_admin(self):
        """代理本地接口的统一门禁；未通过时已写好 401 响应。"""
        if token_is_admin(self.headers.get("Authorization")):
            return True
        self._send_json(401, {"error": {
            "type": "authentication_error",
            "message": "需要有效的管理员 API Key（Authorization: Bearer ...）"}})
        return False

    def _json_body(self, max_bytes=1024 * 1024):
        length = int(self.headers.get("Content-Length") or 0)
        if length > max_bytes:
            raise mc.ApiError(413, "请求体过大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", "replace")
        try:
            body = json.loads(text or "{}")
        except ValueError:
            raise mc.ApiError(400, "请求体不是合法 JSON")
        if not isinstance(body, dict):
            raise mc.ApiError(400, "请求体必须是 JSON 对象")
        return body

    def _memory(self, method):
        """/api/memory/* —— 统计、星图、详情、搜索、记忆库、时间轴、管线、
        星标注、记忆星与连线的增删改、备份导入导出。"""
        if not self._require_admin():
            return
        parts = urlsplit(self.path)
        qs = {k: v[0] for k, v in parse_qs(parts.query).items()}
        seg = [unquote(s) for s in parts.path.split("/")[3:] if s]
        try:
            head = seg[0] if seg else ""
            if method == "GET" and len(seg) == 1:
                if head == "stats":
                    return self._send_json(200, mc.stats())
                if head == "graph":
                    return self._send_json(200, mc.graph(qs.get("team_id") or None,
                                                         qs.get("limit") or 200))
                if head == "node":
                    return self._send_json(200, mc.node_detail(qs.get("id")))
                if head == "search":
                    return self._send_json(200, mc.search(qs.get("q"),
                                                          qs.get("team_id") or None))
                if head == "library":
                    return self._send_json(200, mc.library(qs))
                if head == "tags":
                    return self._send_json(200, mc.tags())
                if head == "timeline":
                    return self._send_json(200, mc.timeline())
                if head == "day":
                    return self._send_json(200, mc.day_detail(qs.get("date")))
                if head == "events":
                    return self._send_json(200, me.snapshot(limit=qs.get("limit") or 80,
                        team_id=qs.get("team_id") or None, after=qs.get("after") or None,
                        vector=mv, profiles=layers))
                if head == "activity":
                    return self._send_json(200, me.activity_snapshot(window_s=qs.get("window_s") or 60))
                if head == "pipeline":
                    return self._send_json(200, mc.pipeline())
                if head == "export":
                    return self._send_json(200, mc.export_user_data())
                # 新增只读接口。relation-graph 与 graph 完全独立：graph 的行为一点没动，
                # 它被 Sky 画布在所有页面加载时调用，不能碰。
                if head == "relation-graph":
                    return self._send_json(200, mc.relation_graph(qs.get("team_id")))
                if head == "assets":
                    return self._send_json(200, mc.memory_assets(qs.get("team_id")))
                if head == "conversation":
                    return self._send_json(200, mc.conversation(
                        qs.get("id"), qs.get("limit"), qs.get("offset"),
                        qs.get("msg_limit") or mc.MSG_PER_ROUND))
            if head == "vector":
                sub = seg[1] if len(seg) > 1 else ""
                if method == "GET" and sub == "status":
                    return self._send_json(200, mv.status())
                if method == "GET" and sub == "entries":
                    return self._send_json(200, mv.entries(qs))
                if method == "POST" and sub == "build":
                    body = self._json_body()
                    return self._send_json(202, mv.build_async(
                        body.get("mode") or mv.get_config()["mode"], bool(body.get("full")),
                        conv_now=bool(body.get("conv_now"))))
                if method in ("PATCH", "PUT") and sub == "config":
                    return self._send_json(200, mv.set_config(self._json_body()))
                if method == "POST" and sub == "reassign":      # 已有的对话卡片按启动文件里的职责重定归属
                    return self._send_json(200, mv.reassign_conv_owners())
                if method == "GET" and sub == "soul":           # 记忆管理员启动文件（团队 / 身份卡职责花名册）
                    return self._send_json(200, {"text": mv.librarian_roster()[0], "file": mv.SOUL_FILE})
                if method == "GET" and sub == "route-channels":   # 模型路由：全部团队的上游通道（不含密钥）
                    return self._send_json(200, mv.route_channels())
                if method == "POST" and sub == "route-models":    # 模型路由：拉某条通道的模型列表
                    return self._send_json(200, mv.route_models(self._json_body()))
                if method == "POST" and sub == "route-test":      # 模型路由：试调一条路由（直连上游，不记录）
                    return self._send_json(200, mv.route_test(self._json_body()))
            if head == "skills":
                sub = seg[1] if len(seg) > 1 else ""
                if method == "GET" and len(seg) == 1:
                    q = qs.get("q") or ""
                    if q:
                        return self._send_json(200, {"matches": sr.match(q, top=10)})
                    skills = sr.list_skills()
                    return self._send_json(200, {"total": len(skills), "skills": skills, "stats": sr.stats()})
                if method == "GET" and sub == "body" and len(seg) == 2:
                    d = qs.get("d") or ""
                    if not d:
                        return self._send_json(400, {"error": {"message": "缺少技能目录参数 d"}})
                    return self._send_json(200, sr.get_skill(d))
                if method == "POST" and sub == "reload" and len(seg) == 2:
                    return self._send_json(200, {"reloaded": sr.reload()})
            if head == "chat":
                sub = seg[1] if len(seg) > 1 else ""
                if method == "GET" and sub == "meta" and len(seg) == 2:
                    return self._send_json(200, mchat.meta())
                if method == "GET" and sub == "sessions" and len(seg) == 2:
                    return self._send_json(200, mchat.list_sessions())
                if method == "GET" and sub == "session" and len(seg) == 2:
                    return self._send_json(200, mchat.get_session(qs.get("s") or ""))
                if method == "POST" and sub == "rename" and len(seg) == 2:
                    body = self._json_body()
                    r = mchat.rename_session(str(body.get("id") or ""), str(body.get("title") or ""))
                    if r is None:
                        return self._send_json(404, {"error": {"message": "会话不存在"}})
                    return self._send_json(200, {"title": r})
                if method == "DELETE" and sub == "session" and len(seg) == 2:
                    if mchat.delete_session(str(qs.get("s") or "")):
                        return self._send_json(200, {"deleted": True})
                    return self._send_json(404, {"error": {"message": "会话不存在"}})
                if method == "GET" and sub == "tasks" and len(seg) == 2:
                    return self._send_json(200, mchat.tasks())
                if method == "POST" and sub == "stream" and len(seg) == 2:
                    return self._chat_stream()
                if method == "POST" and not sub and len(seg) == 1:
                    body = self._json_body()
                    return self._send_json(200, mchat.chat(
                        str(body.get("sid") or ""), str(body.get("q") or ""),
                        str(body.get("mode") or "rag")))
            if head == "doctor":
                sub = seg[1] if len(seg) > 1 else ""
                if method == "GET" and not sub:
                    return self._send_json(200, md.doctor_report())
                if method == "POST" and sub == "check" and len(seg) == 2:
                    report = md.doctor_check()
                    md.add_proposals(report.get("proposals") or [])
                    return self._send_json(200, report)
                if method == "GET" and sub == "proposals" and len(seg) == 2:
                    return self._send_json(200, md.proposals())
                if method == "POST" and sub == "decide" and len(seg) == 2:
                    body = self._json_body()
                    pid = str(body.get("id") or "")
                    approve = bool(body.get("approve"))
                    r = md.decide(pid, approve)
                    if r is None:
                        return self._send_json(404, {"error": {"message": "建议不存在或已处理: " + pid}})
                    return self._send_json(200, r)
                if method == "GET" and sub == "scout" and len(seg) == 2:
                    return self._send_json(200, md.scout_report())
                if method == "POST" and sub == "scout" and len(seg) == 2:
                    return self._send_json(200, md.run_scout())
            if head == "universe" and method == "GET" and len(seg) == 1:
                d = mv.universe()          # 卡片与连线按库版本缓存，ver 也随之缓存，没变化时这里只要几毫秒
                uq = parse_qs(urlsplit(self.path).query)
                if uq.get("ver", [""])[0] == d["ver"]:
                    return self._send_json(200, {"unchanged": True, "ver": d["ver"]})     # 没变化：不重传几 MB
                if uq.get("compact", [""])[0] == "1":                                     # 看板用瘦身版（体积约六成）；脚本 / 测试不带参数照旧
                    d = mv.universe_compact(d)
                return self._send_json(200, d)
            if head == "cards":
                sub = seg[1] if len(seg) > 1 else ""
                if method == "POST" and not sub:
                    return self._send_json(201, mv.create_card(self._json_body()))
                if method == "GET" and sub == "trash" and len(seg) == 2:
                    return self._send_json(200, mv.trash_list())
                if method == "POST" and sub == "restore" and len(seg) == 2:
                    return self._send_json(200, mv.restore_card(str(self._json_body().get("trash_id") or "")))
                if sub == "links":
                    if method == "POST" and len(seg) == 2:
                        return self._send_json(201, mv.create_link(self._json_body()))
                    if method == "DELETE" and len(seg) == 3:
                        return self._send_json(200, mv.delete_link(seg[2]))
                if sub and len(seg) == 2:
                    if method == "GET":        # 新增：卡片详情 + 来源链（原有方法行为不变）
                        return self._send_json(200, mv.card_detail(sub))
                    if method in ("PATCH", "PUT"):
                        return self._send_json(200, mv.update_card(sub, self._json_body()))
                    if method == "DELETE":
                        return self._send_json(200, mv.delete_card(sub))
                if sub and len(seg) == 3 and seg[2] == "revert" and method == "POST":
                    return self._send_json(200, mv.revert_card(sub))
            if head == "rag" and method == "GET" and len(seg) == 1:
                kinds = [k for k in (qs.get("kind") or "").split(",") if k] or None
                layer_filter = [k for k in (qs.get("layer") or "").split(",") if k] or None
                try:
                    k = max(1, min(int(qs.get("k") or 8), 30))
                except ValueError:
                    k = 8
                return self._send_json(200, mv.search(qs.get("q"), k, kinds, layer_filter))
            if head == "ask" and method == "POST" and len(seg) == 1:
                body = self._json_body()
                return self._send_json(200, mv.ask(str(body.get("q") or "").strip()))
            if head == "cleanup":
                if method == "GET" and len(seg) == 1:
                    return self._send_json(200, mc.cleanup_scan())
                if method == "POST" and len(seg) == 1:
                    return self._send_json(200, mc.cleanup_apply(self._json_body()))
                if method == "POST" and seg[1:] == ["restore"]:
                    return self._send_json(200, mc.cleanup_restore(self._json_body()))
            if head == "meta" and method in ("PATCH", "PUT") and len(seg) == 1:
                return self._send_json(200, mc.update_meta(self._json_body()))
            if head == "import" and method == "POST" and len(seg) == 1:
                return self._send_json(200, mc.import_user_data(
                    self._json_body(16 * 1024 * 1024)))
            if head == "notes":
                if method == "POST" and len(seg) == 1:
                    return self._send_json(201, mc.create_note(self._json_body()))
                if method in ("PATCH", "PUT") and len(seg) == 2:
                    return self._send_json(200, mc.update_note(seg[1], self._json_body()))
                if method == "DELETE" and len(seg) == 2:
                    return self._send_json(200, mc.delete_note(seg[1]))
            if head == "links":
                if method == "POST" and len(seg) == 1:
                    return self._send_json(201, mc.create_link(self._json_body()))
                if method in ("PATCH", "PUT") and len(seg) == 2:
                    return self._send_json(200, mc.update_link(seg[1], self._json_body()))
                if method == "DELETE" and len(seg) == 2:
                    return self._send_json(200, mc.delete_link(seg[1]))
            return self._send_json(404, {"error": {"message": "未知的记忆接口: " + parts.path}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})
        except Exception as e:
            return self._send_json(500, {"error": {"message": "记忆接口内部错误: %s" % e}})

    def _local(self, fn, *args):
        """代理本地实现的接口先过门禁再执行。"""
        if self._require_admin():
            return fn(*args)

    def do_GET(self):
        if brp.matches(self.path):                       # 003 Bot 运行时透传
            return self._local(brp.handle, self, "GET")
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", HOME_PAGE)
            self.end_headers()
            return
        route = self.path.split("?")[0].rstrip("/")
        if route == "/api/events/stream":
            return self._local(self._events_stream)
        if route == "/api/events/recent":
            return self._local(self._events_recent)
        if route == "/api/client/bootstrap":
            return self._client_bootstrap()
        if route == "/api/client/status":
            return self._local(self._client_status)
        if route == "/memory-mcp" or route.startswith("/memory-api/"):
            return self._memory_tools("GET")
        if route in ("/api/agent/live", "/api/agent/client-sessions", "/api/agent/local-sessions",
                     "/api/agent/openclaw-hierarchy"):
            return self._local(self._agent_live, "GET")
        if route.startswith("/api/agent/"):
            return self._local(self._agent_api, "GET")
        if route.startswith("/api/identity-admin/"):
            return self._local(self._identity_admin, "GET")
        if route.startswith("/api/quality/"):
            return self._local(qm.handle, self, "GET", route)   # 005 记忆体检（管理员 Key）
        if route == "/api/bot-inbox":
            return self._local(bi.handle, self, "GET")
        if route == "/api/bot-tasks" or route.startswith("/api/bot-tasks/"):
            return self._local(self._bot_tasks, "GET")
        if route == "/api/bot-projects" or route.startswith("/api/bot-projects/"):
            return self._local(self._bot_projects, "GET")
        if route.startswith("/api/docs/"):
            return self._local(self._doc, route.rsplit("/", 1)[-1])
        if MODELS_PATH.fullmatch(route):
            return self._models()
        if CLIENT_PREFIX.match(route):
            return self._forward("GET")
        if route == HOME_PAGE:
            return self._home_page()
        if route == "/api/system/ping":
            return self._send_json(200, {"ok": True, "pid": os.getpid()})
        if route == "/api/system/health":
            return self._local(lambda: self._send_json(200, system_health()))
        if route == "/api/system/lan":
            return self._local(lambda: self._send_json(200, lan_info()))
        if self.path.startswith("/api/memory/"):
            return self._memory("GET")
        if self.path.startswith("/api/api-keys"):
            return self._local(self._keys_list)              # 005：密钥列表要管理员
        if self.path.split("?")[0].rstrip("/") == "/api/upstream-channels":
            return self._local(self._channels_list)
        if self._is_api():
            return self._forward("GET")
        return super().do_GET()

    def _llm_forward(self):
        """下游 agent 的 LLM 请求：注入知识 → 转给网关 → 流式回传（SSE 边收边发，不缓冲）。"""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        entry, original = None, raw
        try:
            raw, entry = ak.prepare(self.path.split("?")[0], self.headers, raw)
        except Exception as e:                       # 注入出任何问题都不能挡住请求本身
            entry = {"at": ak._now(), "path": self.path, "error": "注入失败：%s" % e}
        headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
        headers["Content-Length"] = str(len(raw))
        token = entry.pop("_auth", None) if entry else None
        if token:      # 只把网关认识的那把 Key 交给网关（客户端同时带的上游密钥不往下传）
            headers = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "x-api-key")}
            headers["Authorization"] = "Bearer " + token
            headers["x-api-key"] = token
        path = self.path
        if entry and entry.get("team_id"):
            try:
                new, chan = unified_route(path, entry["team_id"], entry.get("model"))
            except Exception:
                new, chan = None, None
            if new:
                path = new
                entry["unified"] = chan
            elif new is False:
                return self._send_json(404, {"error": {"type": "not_found_error", "message":
                    "还没有 %s 协议的可用通道，先去看板「通道」页新建一条（通道对所有团队通用）" % chan}})
        conn = http.client.HTTPConnection("127.0.0.1", 8096, timeout=900)
        status, captured = None, []
        try:
            conn.request("POST", path, body=raw, headers=headers)
            resp = conn.getresponse()
            status = resp.status
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in _HOP:
                    self.send_header(k, v)
            if entry and entry.get("cards"):
                self.send_header("X-Memory-Injected", str(len(entry["cards"])))
            if entry and entry.get("unified"):
                self.send_header("X-Memory-Channel", quote(entry["unified"]))     # 统一入口选中的通道（便于排查）
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if sum(map(len, captured)) < 2_000_000:
                    captured.append(chunk)
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass                                     # 下游自己断开
        except Exception as e:
            if status is None:
                return self._send_json(502, {"error": {"type": "proxy_error", "message": "网关不可达：%s" % e}})
        finally:
            conn.close()
            self.close_connection = True
            if entry is not None:
                entry["status"] = status
                ak.log(entry)
                if status == 200 and entry.get("team_id"):
                    try:      # 记下回复文字，供「从对话提炼」用（网关不落流式回复）
                        mv.capture_reply(entry["team_id"], original.decode("utf-8", "replace"),
                                         mc.reply_text(b"".join(captured).decode("utf-8", "replace")),
                                         card_id=entry.get("card_id"))
                    except Exception:
                        pass

    def _agent_api(self, method):
        """/api/agent/* —— 知识包、注入预览、注入日志（管理员）。"""
        parts = urlsplit(self.path)
        seg = [unquote(x) for x in parts.path.split("/")[3:] if x]
        qs = {k: v[0] for k, v in parse_qs(parts.query).items()}
        try:
            if method == "GET" and seg == ["packs"]:
                return self._send_json(200, ak.list_packs())
            if method in ("PUT", "PATCH") and len(seg) == 2 and seg[0] == "packs":
                return self._send_json(200, ak.set_pack(seg[1], self._json_body()))
            if method == "POST" and seg == ["preview"]:
                body = self._json_body()
                q = (body.get("q") or "").strip()
                if not q:
                    raise mc.ApiError(400, "写一句话试试")
                return self._send_json(200, ak.preview(body.get("scope") or "default", q, pack=body.get("pack")))
            if method == "GET" and seg == ["injections"]:
                return self._send_json(200, ak.recent(qs.get("limit") or 100))
            if method == "GET" and seg == ["tool-calls"]:
                return self._send_json(200, at.recent(qs.get("limit") or 100))
            if method == "GET" and seg == ["profiles"]:
                return self._send_json(200, layers.list_all())
            if method in ("PUT", "PATCH") and len(seg) == 2 and seg[0] == "profiles":
                return self._send_json(200, layers.set_user(seg[1], self._json_body().get("text")))
            if method == "POST" and len(seg) == 3 and seg[0] == "profiles" and seg[2] == "regenerate":
                r = layers.refresh(force=seg[1])
                return self._send_json(200, dict(layers.describe(seg[1]), **r, error=layers.status()["last_error"]))
            if method == "POST" and seg == ["profiles", "refresh"]:
                threading.Thread(target=layers.refresh, daemon=True).start()
                return self._send_json(202, {"ok": True})
            if method == "GET" and seg == ["team-actions"]:
                return self._send_json(200, tl.recent(qs.get("limit") or 100))
            if seg and seg[0] == "clients":
                try:
                    return self._clients(method, seg[1:])
                except (ValueError, TypeError, mc.ApiError):
                    raise
                except Exception as e:      # 客户端配置文件本身坏了 / 被占用：只报类型，不回显文件内容（里面可能有密钥）
                    return self._send_json(500, {"error": {"message": "改客户端配置失败（%s），原文件没动或已从备份还原" % type(e).__name__}})
            return self._send_json(404, {"error": {"message": "未知接口"}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})
        except (ValueError, TypeError) as e:
            return self._send_json(400, {"error": {"message": "参数错误：%s" % e}})

    def _clients(self, method, seg):
        """/api/agent/clients —— 一键接入本机客户端（写客户端自己的配置文件，见 client_connect.py；管理员）。

        GET                 列出本机客户端、能不能接、接了没有、会改哪些文件
        POST plan           预览：会改哪些文件、加哪几项（不写文件、不建 Key）
        POST prepare        仅按 card_id 建 / 复用专用 Key，返回标识，不返回明文、不改客户端
        POST connect        用准备好的 key_id 接入（同卡、同团队、启用且未撤销）
        POST swap           只换地址和 Key：{client, card_id, scope: gateway|all, apply: false=预览 / true=写入}
        POST disconnect     断开：只删接入时加的那几项，默认改回原来的（swap 接入的按备份把改过的字段还原）
        """
        if method == "GET" and not seg:
            return self._send_json(200, ccx.list_clients())
        body = self._json_body() if method == "POST" else {}
        cid = body.get("client") or ""
        if method == "POST" and seg == ["disconnect"]:
            return self._send_json(200, ccx.disconnect(cid))
        if method != "POST" or seg not in (["prepare"], ["plan"], ["connect"], ["swap"]):
            return self._send_json(404, {"error": {"message": "未知接口"}})
        if seg == ["swap"]:
            return self._send_json(200, tl.connect_for_card(body.get("card_id"), cid, str(body.get("scope") or "gateway"),
                                                            apply=bool(body.get("apply")), actor="admin"))
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            card = con.execute("SELECT c.id, c.team_id, c.name FROM identity_cards c JOIN teams t ON t.id=c.team_id "
                               "WHERE c.id=? AND c.status='active' AND t.status='active'", (body.get("card_id"),)).fetchone()
            ch = con.execute("SELECT id, team_id, name, protocol FROM upstream_channels WHERE id=? AND enabled=1",
                             (body.get("channel_id"),)).fetchone() if seg != ["prepare"] else None
        finally:
            con.close()
        if not card:
            return self._send_json(400, {"error": {"message": "先选一张启用团队里的有效身份卡"}})
        if seg == ["prepare"]:
            got = self._connect_key(card, create=True)
            if not got:
                return self._send_json(502, {"error": {"message": "给身份卡建 Key 失败，网关没响应"}})
            return self._send_json(200, {"ok": True, "card": card["name"], "card_id": card["id"], "key_id": got[1]})
        if cid not in ccx.APPLY:
            return self._send_json(400, {"error": {"message": ccx.UNSUPPORTED.get(cid) or "不认识的客户端"}})
        if ch and ch["team_id"] != card["team_id"]:
            # 通道是全局的：身份卡所在团队里有同名同协议的通道（自己的或镜像）就能用
            ok = None
            try:
                sync_global_channels()
                c2 = sqlite3.connect(DB_PATH)
                try:
                    ok = c2.execute("SELECT 1 FROM upstream_channels WHERE team_id=? AND name=? AND protocol=? AND enabled=1",
                                    (card["team_id"], ch["name"], ch["protocol"])).fetchone()
                finally:
                    c2.close()
            except Exception as e:
                print("[proxy] connect 跨团队通道检查失败：%r" % e, flush=True)
            if not ok:
                ch = None
        if not ch:
            return self._send_json(400, {"error": {"message": "这条线路不可用（通道停用或已删除）"}})
        if ch["protocol"] not in ccx.BY_ID[cid]["protos"]:
            return self._send_json(400, {"error": {"message": "%s 接不了 %s 协议的线路" % (ccx.BY_ID[cid]["name"], ch["protocol"])}})
        model = (body.get("model") or "").strip()
        if not model or not re.fullmatch(r"[A-Za-z0-9_.:\-]{1,80}", model):
            return self._send_json(400, {"error": {"message": "模型名只能用字母、数字、. _ - :"}})
        ctx = {"model": model, "proto": ch["protocol"], "base": ccx.base_url(cid, ch["protocol"], ch["name"]),
               "card": card["name"], "card_id": card["id"], "channel": ch["name"], "key": "<将生成的专用 Key>", "key_id": None}
        key_id = body.get("key_id")
        if key_id is not None and (not isinstance(key_id, str) or not key_id.strip()):
            return self._send_json(400, {"error": {"message": "key_id 无效，请重新准备身份卡"}})
        if seg == ["connect"] and not key_id:
            return self._send_json(400, {"error": {"message": "请先准备身份卡并传入 key_id"}})
        got = self._connect_key(card, create=False, key_id=key_id)
        if key_id and not got:
            return self._send_json(400, {"error": {"message": "Key 不属于所选身份卡或已不可用，请重新准备"}})
        if got:
            ctx["key"], ctx["key_id"] = got
        if seg == ["plan"]:
            return self._send_json(200, ccx.plan(cid, ctx))
        return self._send_json(200, ccx.connect(cid, ctx))

    def _connect_key(self, card, create, key_id=None):
        """这张身份卡的「一键接入」专用 Key：有就复用，没有就建（明文只从附表取，不进日志；队长路径共用 team_lead.connect_key）。"""
        return tl.connect_key(card, create, key_id)

    def _agent_live(self, method):
        """/api/agent/live 与 /api/agent/client-sessions —— 作战地图 / 作战项目两个视图的数据（管理员）。

        两者分工见 agent_live.py 顶部：live 是「真正进行中」（网关库 turn_ledger），
        client-sessions 是「最近经过网关的请求」按客户端分组（代理的 injections.jsonl）。
        """
        parts = urlsplit(self.path)
        seg = [unquote(x) for x in parts.path.split("/")[3:] if x]
        qs = {k: v[0] for k, v in parse_qs(parts.query).items()}
        try:
            if method == "GET" and seg == ["live"]:
                return self._send_json(200, al.live_snapshot(
                    limit=qs.get("limit") or 50,
                    stale_after_s=qs.get("stale_after_s") or al.STALE_AFTER_S,
                    match_window_s=qs.get("match_window_s") or al.MATCH_WINDOW_S,
                    tool_calls=qs.get("tool_calls") or 30))
            if method == "GET" and seg == ["client-sessions"]:
                return self._send_json(200, al.client_sessions(
                    route=qs.get("route") or None,
                    hours=qs.get("hours") or 168,
                    limit=qs.get("limit") or 100,
                    offset=qs.get("offset") or 0,
                    active_minutes=qs.get("active_minutes") or al.ACTIVE_MINUTES,
                    session_gap_min=qs.get("session_gap_min") or al.SESSION_GAP_MIN))
            if method == "GET" and seg == ["local-sessions"]:      # 本机各 agent 自己的会话文件（只读，见 local_agents.py）
                forced = qs.get("refresh") == "1"
                return self._send_json(200, la.scan(hours=qs.get("hours") or 72, limit=qs.get("limit") or 80,
                                                    events=qs.get("events") or 60, force=forced, cached=not forced))
            if method == "GET" and seg == ["openclaw-hierarchy"]:
                return self._send_json(200, la.scan_openclaw_hierarchy(
                    agent_id=qs.get("agent_id"), limit=qs.get("limit") or 20,
                    messages=qs.get("messages") or 20, max_bytes=qs.get("max_bytes") or 524288))
            return self._send_json(404, {"error": {"message": "未知接口"}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})
        except (ValueError, TypeError) as e:
            return self._send_json(400, {"error": {"message": "参数错误：%s" % e}})
        except Exception as e:
            return self._send_json(500, {"error": {"message": "实时快照接口内部错误：%s" % e}})

    def _memory_tools(self, method):
        """agent 主动查记忆：/memory-mcp（MCP，JSON-RPC）和 /memory-api/tools（REST）。用调用者自己的 Key 鉴权。"""
        route = self.path.split("?")[0].rstrip("/")
        if route == "/memory-mcp" and method != "POST":
            self.send_response(405)                      # 不提供服务端推送流（Streamable HTTP 允许）
            self.send_header("Allow", "POST")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        me = at.caller(self.headers)
        if not me:
            return self._send_json(401, {"error": {"type": "authentication_error",
                                                   "message": "需要一个有效的 API Key（Authorization: Bearer <Key>）"}})
        try:
            if route == "/memory-mcp":
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    payload = json.loads((self.rfile.read(length) if length else b"").decode("utf-8") or "null")
                except (ValueError, UnicodeDecodeError):
                    return self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                                 "error": {"code": -32700, "message": "Parse error"}})
                code, out = at.handle_rpc(me, payload)
                if out is None:
                    self.send_response(code)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._send_json(code, out)
            if route == "/memory-api/tools" and method == "GET":
                return self._send_json(200, {"tools": at.tools_for(me), "instructions": at.INSTRUCTIONS,
                                             "you": {"team": me.get("team_name"), "identity_card": me.get("card_name")}})
            if route == "/memory-api/tools/call" and method == "POST":
                body = self._json_body()
                out, is_err = at.call(me, body.get("name"), body.get("arguments") or {})
                return self._send_json(400 if is_err else 200, out)
            return self._send_json(404, {"error": {"message": "未知接口"}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})

    def _chat_stream(self):
        """POST /api/memory/chat/stream —— SSE：逐块推送 {"type":"delta"/"done"} 对话增量。"""
        body = self._json_body()
        sid = str(body.get("sid") or "")
        q = str(body.get("q") or "")
        mode = str(body.get("mode") or "rag")
        self.close_connection = True
        self.connection.settimeout(120)                    # LLM 流式 + 检索可能数十秒，写阻塞上限放宽
        self.send_response(200)
        for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                     ("X-Accel-Buffering", "no"), ("Connection", "close")):
            self.send_header(k, v)
        self.end_headers()
        try:
            for ev in mchat.chat_stream(sid, q, mode):
                data = json.dumps(ev, ensure_ascii=False)
                self.wfile.write(("data: " + data + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except OSError:
            pass                                       # 下游断开 / 写超时

    def _events_stream(self):
        """GET /api/events/stream —— SSE（契约 §7 + 附录 A）：按游标重放（Last-Event-ID 头或 ?after=，形如 "<epoch>:<n>"），
        再实时推送；心跳与帧生成见 event_bus.stream_frames；最多 8 条；写阻塞超过 45 秒即断开释放。"""
        if not eb.acquire_stream():
            return self._send_json(429, {"error": {"message": "事件流连接数已满"}})
        sub = None
        try:
            qs = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            cursor = self.headers.get("Last-Event-ID") or qs.get("after")
            self.close_connection = True
            self.connection.settimeout(45)                         # 客户端不读了：写阻塞超过 45 秒即断开（socket.timeout 是 OSError）
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("X-Accel-Buffering", "no"), ("Connection", "close")):
                self.send_header(k, v)
            self.end_headers()
            sub = eb.subscribe()                                   # 先订阅，再由 stream_frames 取快照，保证不漏
            for chunk in eb.stream_frames(sub, cursor):
                self.wfile.write(chunk.encode("utf-8", "replace"))
                self.wfile.flush()
        except OSError:
            pass                                                   # 下游断开 / 写超时（BrokenPipe、ConnectionReset、socket.timeout）
        finally:
            if sub is not None:
                eb.unsubscribe(sub)
            eb.release_stream()

    def _events_recent(self):
        """GET /api/events/recent?after=&limit=&epoch= —— 轮询回退（附录 A.1：epoch 缺失或不同 → reset，从环内最旧开始）。"""
        qs = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        return self._send_json(200, eb.recent(qs.get("after"), qs.get("limit", 200), qs.get("epoch")))

    def _client_bootstrap(self):
        """GET /api/client/bootstrap —— 本机客户端取引导 Key：不要 Bearer；只认对端 127.0.0.1 / ::1 且带 X-MG-Client: bot-office/1；
        带 X-Forwarded-For / X-Real-IP / Forwarded / Via 任一头即拒绝（附录 A.4，不接受经转发的请求）。"""
        local = (self.client_address or ("",))[0] in ("127.0.0.1", "::1")
        forwarded = any(self.headers.get(h) is not None for h in _FWD_HEADERS)
        if not local or forwarded or self.headers.get("X-MG-Client") != "bot-office/1":
            return self._send_json(403, {"error": {"message": "仅限本机客户端"}})
        key = bootstrap_key()
        if not key:
            return self._send_json(503, {"error": {"message": "引导密钥不可用"}})
        return self._send_json(200, {"key": key, "proxy": "http://127.0.0.1:%d" % PROXY_PORT,
                                     "gateway_ok": _probe(GATEWAY + "/api/health")})

    def _client_status(self):
        """GET /api/client/status —— 是否已安装、是否在跑（Popen 句柄或进程表）、版本（同目录 version.txt 首行）。"""
        exe, version = CLIENT_EXE, None
        try:
            with open(os.path.join(os.path.dirname(exe), "version.txt"), encoding="utf-8", errors="replace") as f:
                version = f.readline().strip() or None
        except OSError:
            pass
        installed = os.path.isfile(exe)
        proc = _CLIENT["proc"]
        running = installed and ((proc is not None and proc.poll() is None) or bool(_client_pids()))
        return self._send_json(200, {"installed": installed, "exe": exe, "running": running, "version": version})

    def _client_launch(self):
        """POST /api/client/launch —— 启动客户端 exe（Popen，不等待）；已在跑则报告 already_running；未安装 404。"""
        import subprocess
        if not os.path.isfile(CLIENT_EXE):
            return self._send_json(404, {"error": {"message": "客户端程序未安装"}})
        if not _CLIENT_NAME_OK.fullmatch(os.path.basename(CLIENT_EXE)):
            return self._send_json(500, {"error": {"message": "客户端文件名含不允许的字符（只能用字母、数字、. _ -）"}})
        with _client_lock:                                          # R3-F-1：强制刷新进程表与 Popen 同锁（查询最长 8 秒）
            proc = _CLIENT["proc"]
            if proc is not None and proc.poll() is None:
                return self._send_json(200, {"ok": True, "already_running": True, "pid": proc.pid})
            pids = _client_pids(force=True)
            if pids:
                return self._send_json(200, {"ok": True, "already_running": True, "pid": pids[0]})
            try:
                # F-BUILD-5：不再用本（提权）代理直接 Popen——子进程会继承提权令牌，非提权 shell 杀不掉、UIPI 也拦输入。
                # 改由 explorer.exe 代启（以桌面用户令牌运行目标）；explorer 立即退出，返回的不是客户端句柄，见下方轮询。
                # 用绝对路径而非裸名：裸名会先在 cwd（客户端 Build 目录）里找 explorer.exe。
                launcher = subprocess.Popen([os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "explorer.exe"), CLIENT_EXE],
                                            cwd=os.path.dirname(CLIENT_EXE), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                                        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            except OSError as e:
                return self._send_json(500, {"error": {"message": "启动客户端失败（%s）" % type(e).__name__}})
            _CLIENT.update(proc=None, at=0.0)                      # 下次状态查询重新查进程表（代启拿不到客户端句柄，proc 置空）
            deadline = time.time() + _CLIENT_POLL_SECS             # F-BUILD-5：轮询进程表拿真实 pid，最多 _CLIENT_POLL_SECS 秒
            while True:
                pids = _client_pids(force=True)
                if pids:
                    return self._send_json(200, {"ok": True, "already_running": False, "pid": pids[0]})
                if time.time() >= deadline:
                    return self._send_json(202, {"ok": True, "pending": True})     # 拿不到：客户端可能仍在启动，前端稍后看 status
                time.sleep(_CLIENT_POLL_STEP)

    def _bot_tasks(self, method):
        """/api/bot-tasks —— 团队任务看板（管理员）。权限与审计在 bot_tasks.py；这里只做路由与状态码。"""
        parts = urlsplit(self.path)
        seg = [unquote(x) for x in parts.path.split("/")[3:] if x]
        qs = {k: v[0] for k, v in parse_qs(parts.query).items()}
        try:
            if method == "GET" and not seg:
                rows = bt.list_tasks(qs.get("card") or None, qs.get("status") or None, qs.get("team") or None,
                                     include_cancelled=qs.get("cancelled") == "1", project=qs.get("project") or None)
                return self._send_json(200, {"tasks": rows, "inject": bt.inject_enabled(),
                                             "auto_run": bt.auto_run_enabled(), "statuses": list(bt.STATUSES)})
            if method == "GET" and len(seg) == 1:
                t = bt.get_task(seg[0])
                if not t:
                    return self._send_json(404, {"error": {"message": "没有这个任务"}})
                return self._send_json(200, t)
            if method == "POST" and not seg:
                return self._send_json(201, bt.create(self._json_body(), actor="user"))
            if method == "PATCH" and seg == ["config"]:
                b = self._json_body()
                if "inject" in b:
                    bt.set_inject(bool(b.get("inject")))
                if "auto_run" in b:
                    bt.set_auto_run(bool(b.get("auto_run")))
                return self._send_json(200, {"inject": bt.inject_enabled(), "auto_run": bt.auto_run_enabled()})
            if method == "PATCH" and len(seg) == 1:
                return self._send_json(200, bt.update(seg[0], self._json_body(), actor="user"))
            if method == "POST" and len(seg) == 2 and seg[1] in ("claim", "assign", "comments", "review"):
                b = self._json_body()
                if seg[1] == "claim" or seg[1] == "assign":
                    if not b.get("card_id"):
                        raise bt.TaskError("请选一个身份卡（负责人）")
                    return self._send_json(200, bt.assign(seg[0], str(b.get("card_id")), "user"))
                if seg[1] == "review":
                    return self._send_json(200, bt.review(seg[0], b.get("by_card"), b.get("verdict"), b.get("comment")))
                return self._send_json(201, bt.comment(seg[0], b.get("text") or b.get("body"), "user",
                                                       mentions=b.get("mentions") or [],
                                                       kind=b.get("kind") or None, by_card=b.get("by_card") or None))
            return self._send_json(404, {"error": {"message": "没有这个接口"}})
        except bt.TaskError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})

    def _bot_projects(self, method):
        """/api/bot-projects —— 团队任务项目（管理员）。校验与事件在 bot_tasks.py；这里只做路由与状态码。"""
        parts = urlsplit(self.path)
        seg = [unquote(x) for x in parts.path.split("/")[3:] if x]
        qs = {k: v[0] for k, v in parse_qs(parts.query).items()}
        try:
            if method == "GET" and not seg:
                return self._send_json(200, {"projects": bt.list_projects(include_archived=qs.get("archived") == "1")})
            if method == "POST" and not seg:
                return self._send_json(201, bt.create_project(self._json_body(), actor="user"))
            if method == "PATCH" and len(seg) == 1:
                return self._send_json(200, bt.update_project(seg[0], self._json_body(), actor="user"))
            return self._send_json(404, {"error": {"message": "没有这个接口"}})
        except bt.TaskError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})

    def _identity_admin(self, method):
        """/api/identity-admin/* —— 身份卡删除（可恢复）与合并（管理员）。"""
        parts = urlsplit(self.path)
        seg = [unquote(x) for x in parts.path.split("/")[3:] if x]
        try:
            if method == "GET" and len(seg) == 2 and seg[0] == "impact":
                return self._send_json(200, card_admin.impact(seg[1]))
            if method == "GET" and seg == ["records"]:
                return self._send_json(200, card_admin.records())
            # 权限档位与跨范围授权（只影响 agent 主动调工具，见 permissions.py 顶部说明）
            if len(seg) == 2 and seg[0] == "permissions":
                if method == "GET":
                    return self._send_json(200, card_admin.permissions_view(seg[1]))
                if method == "PUT":
                    return self._send_json(200, card_admin.permissions_set(seg[1], self._json_body()))
            if method == "POST" and seg == ["delete"]:
                b = self._json_body()
                return self._send_json(200, card_admin.delete(str(b.get("card_id") or ""), b.get("memories") or "trash"))
            if method == "POST" and seg == ["restore"]:
                return self._send_json(200, card_admin.restore(str(self._json_body().get("rid") or "")))
            if method == "POST" and seg == ["merge", "plan"]:
                b = self._json_body()
                return self._send_json(200, card_admin.plan([str(x) for x in b.get("sources") or []],
                                                            b.get("target_id"), b.get("method") or "program"))
            if method == "POST" and seg == ["merge"]:
                return self._send_json(200, card_admin.merge(self._json_body()))
            if method == "GET" and seg == ["leads"]:
                return self._send_json(200, {"leads": tl.all_leads()})
            # 团队：编辑 / 删除 / 恢复 / 合并（默认团队受保护）
            if seg and seg[0] == "teams":
                if len(seg) == 3 and seg[2] == "lead":
                    if method == "GET":
                        return self._send_json(200, {"team_id": seg[1], "lead": tl.lead_of(seg[1])})
                    if method == "PUT":
                        return self._send_json(200, tl.set_lead(seg[1], self._json_body().get("card_id")))
                if method == "GET" and len(seg) == 3 and seg[2] == "impact":
                    return self._send_json(200, card_admin.team_impact(seg[1]))
                if method == "PUT" and len(seg) == 2:
                    return self._send_json(200, card_admin.update_team(seg[1], self._json_body()))
                if method == "POST" and seg[1:] == ["delete"]:
                    b = self._json_body()
                    return self._send_json(200, card_admin.team_delete(str(b.get("team_id") or ""),
                                                                       b.get("memories") or "trash"))
                if method == "POST" and seg[1:] == ["restore"]:
                    return self._send_json(200, card_admin.team_restore(str(self._json_body().get("rid") or "")))
                if method == "POST" and seg[1:] == ["merge", "plan"]:
                    b = self._json_body()
                    return self._send_json(200, card_admin.team_merge_plan(b.get("source"), b.get("target")))
                if method == "POST" and seg[1:] == ["merge"]:
                    return self._send_json(200, card_admin.team_merge(self._json_body()))
            return self._send_json(404, {"error": {"message": "未知接口"}})
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})

    def _card_update(self):
        """编辑身份卡：补齐网关漏掉的字段，状态单独写（见 card_admin.update）。"""
        try:
            card_id = unquote(self.path.split("?")[0].rstrip("/").rsplit("/", 1)[-1])
            return self._send_json(200, card_admin.update(card_id, self._json_body()))
        except mc.ApiError as e:
            return self._send_json(e.status, {"error": {"message": e.message}})

    def _doc(self, name):
        """GET /api/docs/<quickstart|ops> —— 看板「指南」页直接读记忆根目录下的文档，改文件页面就跟着变。"""
        files = {"quickstart": "快速上手.md", "ops": "运维手册.md"}
        if name not in files:
            return self._send_json(404, {"error": {"message": "没有这份文档"}})
        path = os.path.join(mc.MEMORY_ROOT, files[name])
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            return self._send_json(404, {"error": {"message": "读不到 %s：%s" % (path, e)}})
        return self._send_json(200, {"name": name, "path": path, "markdown": text,
                                     "modified": datetime.fromtimestamp(os.path.getmtime(path), timezone.utc)
                                     .strftime("%Y-%m-%dT%H:%M:%SZ")})

    def _home_page(self):
        """看板页面里的引导 Key 不进代码库：发页面时从 BOOTSTRAP_CONFIG.txt 读出来填进占位符。"""
        try:
            html = open(os.path.join(STATIC_DIR, HOME_PAGE.lstrip("/")), encoding="utf-8").read()
        except OSError:
            return self.send_error(404)
        data = html.replace("__BOOTSTRAP_KEY__", bootstrap_key()).encode("utf-8")
        # 页面近 1MB：给浏览器压到五分之一左右（局域网 / 手机打开快得多）；脚本 / 测试照旧拿原文，理由同 _send_json
        gz = ("gzip" in (self.headers.get("Accept-Encoding") or "")
              and "Mozilla" in (self.headers.get("User-Agent") or ""))
        if gz:
            import gzip
            data = gzip.compress(data, 5)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if gz:
            self.send_header("Content-Encoding", "gzip"); self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _system_restart(self, name):
        """POST /api/system/restart/<gateway|worker|proxy> —— 交给守护进程重启（写标志文件）。"""
        if name not in ("gateway", "worker", "proxy"):
            return self._send_json(400, {"error": {"message": "未知服务: %s" % name}})
        if not supervisor_alive(read_status()):
            return self._send_json(409, {"error": {"message": "守护进程没在运行，没人执行重启：先运行计划任务 MemoryGatewaySupervisor"}})
        open(os.path.join(RUN_DIR, "restart-%s.flag" % name), "w").close()
        return self._send_json(202, {"ok": True, "service": name})

    def _mcp_memory_search(self):
        """POST /api/mcp/memory/search —— 先交给网关（鉴权、团队范围不变），再把语义检索结果并进来。

        网关按资产表（SQLite）检索，资产为空时永远返回空列表；这里用向量库补上，
        同时给出网关的 results 形状和 src/memory/embedding_client.py 期望的 candidates。
        """
        try:
            body_raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"
            status, payload = self._gateway_call("POST", self.path, body_raw)
            if status != 200 or not isinstance(payload, dict):
                return self._send_json(status, payload)
            try:
                req = json.loads(body_raw.decode("utf-8", "replace") or "{}")
            except ValueError:
                req = {}
            q = str(req.get("query") or "").strip()
            if q:
                try:
                    items, mode = mv.memory_search_items(q, int(req.get("limit") or 10))
                    payload["results"] = items + list(payload.get("results") or [])
                    payload["candidates"] = items
                    payload["retrieval"] = mode
                except mc.ApiError as e:
                    payload["retrieval"] = "unavailable: " + e.message
            return self._send_json(200, payload)
        except Exception as e:
            return self._send_json(502, {"error": {"message": str(e)}})

    def do_POST(self):
        if brp.matches(self.path):                       # 003 Bot 运行时透传
            return self._local(brp.handle, self, "POST")
        if LLM_PATH.match(self.path.split("?")[0]):
            return self._llm_forward()
        if self.path.split("?")[0].rstrip("/") == "/memory-mcp" or self.path.startswith("/memory-api/"):
            return self._memory_tools("POST")
        if self.path.split("?")[0].rstrip("/") == "/api/client/launch":
            return self._local(self._client_launch)
        if self.path.startswith("/api/agent/"):
            return self._local(self._agent_api, "POST")
        if self.path.startswith("/api/identity-admin/"):
            return self._local(self._identity_admin, "POST")
        if self.path.split("?")[0].rstrip("/").startswith("/api/quality/"):
            return self._local(qm.handle, self, "POST", self.path.split("?")[0])   # 005 记忆体检：手动运行某项（管理员 Key）
        if self.path.split("?")[0].rstrip("/") == "/api/bot-inbox":
            return self._local(bi.handle, self, "POST")
        if self.path.split("?")[0].rstrip("/").startswith("/api/bot-tasks"):
            return self._local(self._bot_tasks, "POST")
        if self.path.split("?")[0].rstrip("/").startswith("/api/bot-projects"):
            return self._local(self._bot_projects, "POST")
        if self.path.startswith("/api/system/restart/"):
            return self._local(self._system_restart, unquote(self.path.rsplit("/", 1)[-1]))
        if self.path.startswith("/api/memory/"):
            return self._memory("POST")
        if self.path.split("?")[0].rstrip("/") == "/api/mcp/memory/search":
            return self._mcp_memory_search()
        if self.path.rstrip("/") == "/api/api-keys":
            return self._local(self._keys_write, "POST")     # 005：建 Key 要管理员（原先任何身份卡 Key 都能给别的团队建 Key）
        m = re.match(r"/api/api-keys/([^/?]+)/", self.path)
        if m and m.group(1) == protected_key_id():
            return self._send_json(403, {"error": {"type": "forbidden", "message": PROTECTED_KEY_MSG}})
        if re.fullmatch(r"/api/api-keys/[^/?]+/reveal/?", self.path.split("?")[0]):
            return self._local(self._key_reveal)
        if self.path.rstrip("/") == "/api/upstream-channels/fetch-models":
            return self._local(self._channel_models)
        if self.path.rstrip("/") == "/api/upstream-channels":
            return self._local(self._channel_write, "POST")
        if self.path.rstrip("/") == "/api/channel-aliases":
            return self._local(self._alias_create)
        return self._forward("POST")

    def do_PUT(self):
        if brp.matches(self.path):                       # 003 Bot 运行时透传
            return self._local(brp.handle, self, "PUT")
        if re.fullmatch(r"/api/identity-cards/[^/?]+", self.path.split("?")[0]):
            return self._local(self._card_update)
        if self.path.startswith("/api/identity-admin/"):
            return self._local(self._identity_admin, "PUT")
        if self.path.startswith("/api/agent/"):
            return self._local(self._agent_api, "PUT")
        if self.path.startswith("/api/memory/"):
            return self._memory("PUT")
        if self.path.startswith("/api/api-keys/"):
            return self._local(self._keys_write, "PUT")
        if self.path.startswith("/api/upstream-channels/"):
            return self._local(self._channel_write, "PATCH")
        return self._forward("PUT")

    def do_PATCH(self):
        if brp.matches(self.path):                       # 003 Bot 运行时透传
            return self._local(brp.handle, self, "PATCH")
        if self.path.split("?")[0].startswith("/api/bot-tasks"):
            return self._local(self._bot_tasks, "PATCH")
        if self.path.split("?")[0].startswith("/api/bot-projects"):
            return self._local(self._bot_projects, "PATCH")
        if self.path.startswith("/api/agent/"):
            return self._local(self._agent_api, "PATCH")
        if self.path.startswith("/api/memory/"):
            return self._memory("PATCH")
        if self.path.startswith("/api/api-keys/"):
            return self._local(self._keys_write, "PATCH")
        if self.path.startswith("/api/upstream-channels/"):
            return self._local(self._channel_write, "PATCH")
        return self._forward("PATCH")

    def do_DELETE(self):
        if brp.matches(self.path):                       # 003 Bot 运行时透传
            return self._local(brp.handle, self, "DELETE")
        if self.path.split("?")[0].rstrip("/") == "/memory-mcp":
            return self._memory_tools("DELETE")
        if self.path.startswith("/api/memory/"):
            return self._memory("DELETE")
        if self.path.startswith("/api/api-keys/"):
            return self._local(self._keys_delete)            # 005：删 Key 要管理员
        if self.path.startswith("/api/upstream-channels/"):
            return self._local(self._channel_delete)
        if self.path.startswith("/api/channel-aliases/"):
            return self._local(self._alias_delete)
        return self._forward("DELETE")


# ---------------------------------------------------------------------------
# 服务健康：守护进程每 5 秒写 run/status.json；这里再补上自启注册、向量模型等检查
# ---------------------------------------------------------------------------
_bootstrap_cache = {"key": None}
_task_cache = {"at": 0, "value": None}


_protected_cache = {"id": None}


def protected_key_id():
    """看板自己在用的管理员密钥（引导密钥）在网关库里的 id。
    删掉或停用它，看板和所有管理接口都会被锁在外面，而且没有别的管理员密钥能再建新的，所以代理拦下这类操作。"""
    if _protected_cache["id"] is None:
        k = bootstrap_key()
        if not k:
            return ""
        try:
            con = sqlite3.connect(DB_PATH, timeout=5)
            row = con.execute("SELECT id FROM api_keys WHERE lower(key_hash) = ?",
                              (hashlib.sha256(k.encode("utf-8")).hexdigest(),)).fetchone()
            con.close()
        except sqlite3.Error:
            return ""
        if not row:
            return ""
        _protected_cache["id"] = row[0]
    return _protected_cache["id"]


PROTECTED_KEY_MSG = "这是看板自己在用的管理员密钥（引导密钥）。删掉或停用它，看板和所有管理接口都会被锁在外面，所以不允许。"


def bootstrap_key():
    if _bootstrap_cache["key"] is None:
        try:
            txt = open(BOOTSTRAP_FILE, encoding="utf-8", errors="ignore").read()
            m = re.search(r"gw_bootstrap_\w+", txt)
            _bootstrap_cache["key"] = m.group(0) if m else ""
        except OSError:
            _bootstrap_cache["key"] = ""
    return _bootstrap_cache["key"]


def read_status():
    try:
        with open(os.path.join(RUN_DIR, "status.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def supervisor_alive(st):
    if not st or st.get("supervisor", {}).get("state") != "running":
        return False
    try:
        upd = datetime.strptime(st["supervisor"]["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, ValueError):
        return False
    return (datetime.now(timezone.utc) - upd).total_seconds() < 30


def autostart_state():
    """开机自启两层：启动文件夹脚本（免管理员）+ 计划任务（守护自身崩溃也能拉起）；schtasks 较慢，缓存 60 秒。"""
    if time.time() - _task_cache["at"] < 60:
        return _task_cache["value"]
    import csv
    import io
    import subprocess
    try:
        out = subprocess.run(["schtasks", "/query", "/tn", TASK_NAME, "/v", "/fo", "CSV"], capture_output=True,
                             timeout=8, creationflags=0x08000000)
        text = out.stdout.decode("gbk", "replace") if out.stdout else ""
        if out.returncode != 0 or not text.strip():
            value = {"registered": False}
        else:
            rows = list(csv.reader(io.StringIO(text)))
            row = dict(zip(rows[0], rows[1])) if len(rows) > 1 else {}
            pick = lambda *names: next((row[n] for n in names if n in row), None)
            value = {"registered": True, "status": pick("状态", "Status"),
                     "last_run": pick("上次运行时间", "Last Run Time"), "last_result": pick("上次结果", "Last Result")}
    except Exception as e:
        value = {"registered": None, "error": str(e)}
    startup = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup",
                           "MemoryGatewaySupervisor.vbs")
    value = dict(value, task=value.get("registered"), startup_entry=os.path.exists(startup))
    value["registered"] = bool(value["task"] or value["startup_entry"])
    _task_cache.update(at=time.time(), value=value)
    return value


_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def _pid_alive(pid):
    h = _kernel32.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        return bool(_kernel32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(h)


def _supervisor_watch():
    """守护进程互保（不需要管理员的计划任务）：守护进程托管着本代理；它若意外退出（状态还写着 running、
    进程已经没了），由本代理把它重新拉起。新守护会接管端口、重启全部服务——包括本代理自己。
    用户用 stop.bat 正常停止时状态是 stopped，不会被拉起。"""
    import subprocess
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    script = os.path.join(CONSOLE_DIR, "supervisor", "supervisor.py")
    last_try = 0.0
    while True:
        time.sleep(20)
        try:
            st = read_status()
            if not st or st.get("supervisor", {}).get("state") != "running" or supervisor_alive(st):
                continue
            pid = st["supervisor"].get("pid")
            if pid and _pid_alive(pid):
                continue
            if time.time() - last_try < 120:
                continue
            last_try = time.time()
            # 先拉起再记日志：守护进程一死，本进程的输出管道也断了（见 _SafeStream）
            flags = 0x00000008 | 0x00000200 | 0x01000000    # DETACHED_PROCESS | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB
            try:
                subprocess.Popen([pyw, script, "run"], cwd=CONSOLE_DIR, creationflags=flags, close_fds=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                subprocess.Popen([pyw, script, "run"], cwd=CONSOLE_DIR, creationflags=flags & ~0x01000000,
                                 close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            print("[proxy] 守护进程 PID %s 已退出，已重新拉起" % pid, flush=True)
        except Exception as e:
            print("[proxy] 守护互保检查出错：%r" % e, flush=True)


class _SafeStream:
    """输出由守护进程经管道收进日志；守护进程意外退出时管道断开，写入会抛错——
    http.server 每个请求都要写访问日志，不吞掉的话所有请求都会变成空响应。断了就静默丢弃。"""

    def __init__(self, stream):
        self._s = stream
        self._dead = False

    def write(self, data):
        if not self._dead:
            try:
                return self._s.write(data)
            except (OSError, ValueError):
                self._dead = True
        return len(data)

    def flush(self):
        if not self._dead:
            try:
                self._s.flush()
            except (OSError, ValueError):
                self._dead = True

    def __getattr__(self, name):
        return getattr(self._s, name)


def _probe(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status < 400
    except Exception:
        return False


def lan_ips():
    """返回 (primary, all_ips)。
    - primary：UDP connect 到公共地址（不真正发包）拿到的默认路由出口 IP —— 即「对外」那张网卡的局域网 IP，最该给局域网设备用。
    - all_ips：主机名解析出的全部 IPv4（排除回环与常见虚拟网卡段），覆盖多网卡。
    虚拟网卡段（WSL/Hyper-V/vEthernet/Docker/APIPA）单独排除，避免误导。"""
    primary = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                primary = ip
        finally:
            s.close()
    except Exception:
        pass

    def _virtual(ip):
        # 169.254.* = APIPA 自动私有地址（没拿到 DHCP，通常不可用）
        if ip.startswith("169.254."):
            return True
        # 172.16~172.31 里常见的虚拟网段（WSL/Hyper-V/Docker 默认用 172.x）
        if ip.startswith(("172.17.", "172.18.", "172.19.", "172.20.", "172.21.", "172.22.",
                          "172.23.", "172.24.", "172.25.", "172.26.", "172.27.", "172.28.",
                          "172.29.", "172.30.", "172.31.")):
            return True
        return False

    all_ips = set()
    if primary:
        all_ips.add(primary)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not _virtual(ip):
                all_ips.add(ip)
    except Exception:
        pass
    return primary, sorted(all_ips)


def lan_info():
    """局域网接入信息：主 IP + 全部 IP + 每个 IP 对应的看板/API 访问地址。"""
    primary, ips = lan_ips()
    lan_open = LISTEN_HOST in ("0.0.0.0", "::", "")
    urls = [{"ip": ip,
             "primary": ip == primary,
             "dashboard": "http://%s:%d%s" % (ip, PROXY_PORT, HOME_PAGE),
             "root": "http://%s:%d/" % (ip, PROXY_PORT),
             "api": "http://%s:%d/api" % (ip, PROXY_PORT)} for ip in ips]
    return {"checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hostname": socket.gethostname(),
            "listen_host": LISTEN_HOST, "lan_open": lan_open,
            "proxy_port": PROXY_PORT, "gateway_port": 8096,
            "primary_ip": primary, "ips": ips, "urls": urls}


def system_health():
    st = read_status()
    sup_ok = supervisor_alive(st)
    if sup_ok:
        services = st.get("services", [])
    else:
        # 没有守护时直接探测端口，至少告诉用户哪些在跑
        services = [
            {"name": "gateway", "label": "网关", "state": "up" if _probe(GATEWAY + "/api/health") else "down", "port": 8096},
            {"name": "worker", "label": "提炼 worker", "state": "unknown", "port": None},
            {"name": "proxy", "label": "看板代理", "state": "up", "port": PROXY_PORT, "pid": os.getpid()},
        ]
    vec = mv.status()
    model = vec.get("model", {})
    auto = autostart_state() or {}
    states = [x.get("state") for x in services]
    if "down" in states or "restarting" in states:
        overall = "crit"
    elif not sup_ok or not auto.get("registered") or "degraded" in states or "starting" in states \
            or "missing" in states or model.get("state") == "error":
        overall = "warn"
    else:
        overall = "good"
    return {"overall": overall, "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "supervisor": dict((st or {}).get("supervisor", {}), alive=sup_ok),
            "services": services, "autostart": auto,
            "vector": {"state": model.get("state"), "error": model.get("error"),
                       "entries": vec.get("store", {}).get("entries")},
            "logs_dir": os.path.join(RUN_DIR, "logs")}


# ---------------------------------------------------------------------------
# 全局通道：通道建一次，所有活跃团队都能用，不用逐个团队绑定。
# 网关（gateway.exe，闭源）只在 API Key 所属团队里按名字找通道，所以代理给每个活跃团队写一份「镜像」：
#   镜像行 source = "mirror:<主通道 id>"，id 由（主通道, 团队）确定，共用主通道的密钥文件；
#   团队自己有同名同协议的通道时不写镜像（团队自己的优先）。
# 主通道新建 / 修改 / 删除后、启动时、以及每 60 秒（接住新建的团队）都会对齐一次；页面只显示主通道。
# ---------------------------------------------------------------------------
MIRROR_PREFIX = "mirror:"
_MIRROR_NS = uuid.UUID("6f1c2d4e-9a3b-4c5d-8e7f-0123456789ab")
_MIRROR_COLS = ("name", "protocol", "base_url", "model", "api_key_ref", "capabilities_json", "priority", "enabled")
_mirror_lock = threading.Lock()


def mirror_id(master_id, team_id):
    return str(uuid.uuid5(_MIRROR_NS, "%s|%s" % (master_id, team_id)))


def is_mirror(row):
    return (row["source"] or "").startswith(MIRROR_PREFIX)


def sync_global_channels():
    """把每条主通道镜像到所有活跃团队；多余的镜像（主通道没了、团队归档了、团队有了自己的同名通道）删掉。"""
    with _mirror_lock:
        con = sqlite3.connect(DB_PATH, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            teams = [r["id"] for r in con.execute("SELECT id FROM teams WHERE status='active'")]
            active = set(teams)
            rows = con.execute("SELECT * FROM upstream_channels").fetchall()
            masters = [r for r in rows if not is_mirror(r) and r["team_id"] in active]
            mirrors = {r["id"]: r for r in rows if is_mirror(r)}
            own = {(r["team_id"], r["name"], r["protocol"]) for r in rows if not is_mirror(r)}
            want, ts, changed = set(), now_iso(), 0
            for m in masters:
                for t in teams:
                    if t == m["team_id"] or (t, m["name"], m["protocol"]) in own:
                        continue
                    mid = mirror_id(m["id"], t)
                    want.add(mid)
                    vals = tuple(m[c] for c in _MIRROR_COLS)
                    cur = mirrors.get(mid)
                    if cur is None:
                        con.execute("INSERT INTO upstream_channels(id, team_id, " + ", ".join(_MIRROR_COLS) +
                                    ", failover_channel_id, source, created_at, updated_at) VALUES(?,?," +
                                    ",".join("?" * len(_MIRROR_COLS)) + ",NULL,?,?,?)",
                                    (mid, t) + vals + (MIRROR_PREFIX + m["id"], ts, ts))
                        changed += 1
                    elif tuple(cur[c] for c in _MIRROR_COLS) != vals or cur["team_id"] != t:
                        con.execute("UPDATE upstream_channels SET team_id=?, " + ", ".join(c + "=?" for c in _MIRROR_COLS) +
                                    ", updated_at=? WHERE id=?", (t,) + vals + (ts, mid))
                        changed += 1
            for mid in mirrors:
                if mid not in want:
                    con.execute("DELETE FROM channel_aliases WHERE target_channel_id=?", (mid,))
                    con.execute("DELETE FROM upstream_channels WHERE id=?", (mid,))
                    changed += 1
            if changed:
                con.commit()
            return changed
        finally:
            con.close()


def _global_channel_loop():
    while True:
        try:
            sync_global_channels()
        except Exception as e:
            print("  [全局通道] 对齐失败：%s" % e)
        time.sleep(60)



class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    # 默认积压只有 5：浏览器一次几十个并发请求时会被拒连（见 proxy-4fix-evidence 第 3 节）
    request_queue_size = 128


if __name__ == "__main__":
    sys.stdout = _SafeStream(sys.stdout)
    sys.stderr = _SafeStream(sys.stderr)
    os.chdir(STATIC_DIR)
    print("=" * 56)
    print("  Memory Gateway 同源代理已启动")
    print("=" * 56)
    print("  打开这个地址:  http://%s:%d%s" % (LISTEN_HOST, PROXY_PORT, HOME_PAGE))
    print("  API 转发至:    %s" % GATEWAY)
    print("  静态文件目录:  %s" % STATIC_DIR)
    print("=" * 56)
    print("  按 Ctrl+C 停止")
    print()
    # 向量模型冷启动约 10 秒，放后台线程；加载完成后按配置做一次增量提炼
    mv.configure(read_secret, DB_PATH)
    card_admin.gateway_key = bootstrap_key
    mv.start()
    md.start()          # 记忆管理员自主循环：写 SOUL.md + 每小时体检 + 优化建议（改前先审批）
    threading.Thread(target=_global_channel_loop, name="global-channels", daemon=True).start()
    threading.Thread(target=lambda: (mc.graph(None, 200), mc.graph(None, 1000), mc.stats()), name="graph-warmup", daemon=True).start()   # 预热星图：首次构建要 20 秒左右
    threading.Thread(target=_supervisor_watch, daemon=True).start()
    threading.Thread(target=al.warm_loop, name="live-warm", daemon=True).start()   # 预热 /api/agent/live（不阻塞启动）
    bt.auto_run_hook = bt.runtime_auto_run      # 分配后自动开工 / 卡片 @ 通知：调运行时（见 bot_tasks）
    bt.mention_hook = bt.runtime_mentions
    eb.configure(live_fn=lambda: al.live_snapshot(limit=200, tool_calls=200), memory_fn=lambda: me.snapshot(limit=50, vector=mv, profiles=layers))
    eb.start()                                                                  # 实时事件流：环形缓冲 + 数据源线程 + 看板钩子
    jr.start()                                                                  # 提炼管线销账器（004）：每 10 分钟销账 / 退役 buffer_replay 与 git_commit；MG_JOB_RECONCILE=0 关闭
    qm.start()                                                                  # 005 记忆体检：每 6 小时自动跑 pipeline/hygiene/recall/budget；MG_QUALITY_AUTO=0 关闭
    print("  向量库:        %s（模型后台加载中）" % mv.VEC_DIR)
    with Server((LISTEN_HOST, PROXY_PORT), ProxyHandler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[proxy] 已停止")
