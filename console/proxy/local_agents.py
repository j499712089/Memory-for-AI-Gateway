# -*- coding: utf-8 -*-
"""本机 agent 会话：直接读各个 agent 自己的会话文件（只读），看到「电脑上此刻谁在跑、跑的什么模型、在干什么」。

思路参考 magpie（internal/sessions）：每个 agent 把会话按行追加到自己的 jsonl 里，
所以不必经过网关也能知道它们的状态——文件刚被追加 = 正在跑。

支持（目录可用环境变量覆盖）：
  Claude Code     ${CLAUDE_CONFIG_DIR:-~/.claude}/projects/<项目>/<会话>.jsonl
  Codex           ${CODEX_HOME:-~/.codex}/sessions/YYYY/MM/DD/rollout-*.jsonl
  WorkBuddy       ${WORKBUDDY_CONFIG_DIR:-~/.workbuddy}/projects/**/<会话>.jsonl
  CodeBuddy Code  ~/.codebuddy/projects/**/<会话>.jsonl（和 WorkBuddy 同一种格式）
  OpenClaw        ${OPENCLAW_STATE_DIR:-~/.openclaw}/agents/<子 agent>/sessions/<会话>.jsonl（跳过 *.trajectory.jsonl）
  Gemini · Antigravity  ${ANTIGRAVITY_CLI_DIR:-~/.gemini/antigravity-cli}/conversation_summaries.db（只读打开，读会话摘要表）
  Kimi Code       ${KIMI_CODE_HOME:-~/.kimi-code}/sessions/wd_<目录>/session_<id>/agents/<代理>/wire.jsonl（旧版 ~/.kimi 已迁移过来）；
                  工作目录在同一个会话目录的 state.json
  Hermes          ${HERMES_HOME:-%LOCALAPPDATA%/hermes}/state.db（只读打开：sessions + messages 两张表；~/.hermes 里只有配置）
  DeepSeek Harness  ~/.dsh/sessions/<工作目录>/<会话>/session.jsonl.zstd（zstd 压缩的 jsonl，用 Python 3.14 自带的 compression.zstd 解）
  Gemini CLI      ~/.gemini/tmp/<项目>/chats/session-*.json（整份 JSON；没存过会话的只认安装）
  只认安装、没有会话记录的：Claude 桌面版（%APPDATA%/Claude）
  每个 agent 还记一个 last_seen：它最近一次会话的时间（不受时间窗限制），看板据此显示「最近一次用是什么时候」

只读：每个文件只读开头 64KB（标题、起始时间、工作目录）和结尾 256KB（最近的提问、工具、模型、用量），
按 (路径, 修改时间, 大小) 缓存，没变的文件不重读。片段一律截短并抹掉像密钥的字符串。
状态按文件最后修改时间：90 秒内 = running，15 分钟内 = active，6 小时内 = idle，更早 = done。
"""
import json
import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import closing
from datetime import datetime, timezone

try:                                              # Python 3.14 起自带；没有就跳过 DeepSeek Harness 的会话
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

HEAD, TAIL = 64 * 1024, 256 * 1024
RUNNING_S, ACTIVE_S, IDLE_S = 90, 15 * 60, 6 * 3600
_SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{12,}|gw_[A-Za-z0-9_\-]{12,}|AKIA[0-9A-Z]{12,}|(?i:(?:api[_-]?key|token|password)\s*[:=]\s*)\S{6,})")
_TAGS = re.compile(r"<(system-reminder|user_info|environment_context|user_instructions|command-[a-z-]+|local-command-[a-z-]+|task-notification)[^>]*>.*?</\1>", re.S)
_lock = threading.Lock()
_cache = {}

# HTTP polling uses a stale-while-revalidate snapshot. Direct callers keep the
# synchronous scan semantics unless they explicitly pass cached=True.
_snapshot_lock = threading.Lock()
_snapshot = None
_snapshot_key = None
_snapshot_refreshing = False
_snapshot_at = 0.0
_SNAPSHOT_TTL = 2.0


def _empty_snapshot(hours, limit, events, *, force=False, ready=False):
    """Return a schema-compatible response while the first scan warms in background."""
    now = datetime.now(timezone.utc)
    hour_keys = [(now.timestamp() - i * 3600) for i in range(max(1, min(24, int(hours) * 24)))]
    return {
        "now": _iso(now), "hours": int(hours), "hour_keys": hour_keys,
        "agents": [], "routes": [], "sessions": [], "relations": [], "events": [],
        "summary": {"sessions": 0, "total_sessions": 0, "running": 0, "active": 0,
                    "bytes": 0, "total_bytes": 0, "parsed_sessions": 0,
                    "returned_sessions": 0, "details_complete": True,
                    "parsed_complete": True, "parsed_running": 0,
                    "parsed_active": 0, "models": 0, "tool_calls": 0},
        "scan": {"trigger": "request", "automatic_interval_s": None,
                 "forced": bool(force), "ready": bool(ready),
                 "warming": not bool(ready), "detail_limit_per_agent": max(int(limit), 120),
                 "counts_basis": "discovered_nonempty_sessions",
                 "detail_metrics": ["models", "tool_calls", "subagents", "heat", "routes", "events"]},
        "note": "本机会话扫描正在后台预热；自动轮询先返回轻量快照。"
    }


def _home(env, default):
    return os.environ.get(env) or os.path.join(os.path.expanduser("~"), default)


def _local(*parts):
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local"), *parts)


def _agents():
    home = os.path.expanduser("~")
    kimi = os.environ.get("KIMI_CODE_HOME") or os.path.join(home, ".kimi-code")
    hermes = os.environ.get("HERMES_HOME") or (_local("hermes") if os.path.isdir(_local("hermes")) else os.path.join(home, ".hermes"))
    return [
        ("claude-code", "Claude Code", os.path.join(_home("CLAUDE_CONFIG_DIR", ".claude"), "projects"), "claude"),
        ("codex", "Codex", os.path.join(_home("CODEX_HOME", ".codex"), "sessions"), "codex"),
        ("workbuddy", "WorkBuddy", os.path.join(_home("WORKBUDDY_CONFIG_DIR", ".workbuddy"), "projects"), "buddy"),
        ("codebuddy", "CodeBuddy Code", os.path.join(home, ".codebuddy", "projects"), "buddy"),
        *_openclaw_rows(),
        ("antigravity", "Gemini · Antigravity", os.path.join(os.environ.get("ANTIGRAVITY_CLI_DIR") or
                                                              os.path.join(home, ".gemini", "antigravity-cli"),
                                                              "conversation_summaries.db"), "agy"),
        ("kimi", "Kimi Code", os.path.join(kimi, "sessions") if os.path.isdir(kimi) else os.path.join(home, ".kimi"), "kimi"),
        ("hermes", "Hermes", os.path.join(hermes, "state.db"), "hermes"),
        ("dsh", "DeepSeek Harness", os.path.join(os.environ.get("DSH_HOME") or os.path.join(home, ".dsh"), "sessions"), "dsh"),
        ("gemini-cli", "Gemini CLI", os.path.join(os.environ.get("GEMINI_CLI_HOME") or os.path.join(home, ".gemini"), "tmp"), "gemini"),
        ("claude-desktop", "Claude 桌面版", os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "Claude"), "none"),
    ]


def _installed(root, kind):
    if kind == "hermes":                          # 没开过会话库也算装了：配置目录在就行
        return os.path.isfile(root) or os.path.isdir(os.path.dirname(root)) or (not os.environ.get("HERMES_HOME") and os.path.isdir(os.path.join(os.path.expanduser("~"), ".hermes")))
    if kind == "gemini":
        return os.path.isfile(os.path.join(os.path.dirname(root), "settings.json"))
    return os.path.isfile(root) if kind == "agy" else os.path.isdir(root)


def _want(kind, dp, f):
    """这个文件是不是这个 agent 的会话记录"""
    if kind == "kimi":
        return f == "wire.jsonl"
    if kind == "dsh":
        return re.fullmatch(r"session(?:\.v[1-9][0-9]*)?\.jsonl(?:\.zstd)?", f) is not None
    if kind == "gemini":
        return f.endswith(".json") and os.path.basename(dp) == "chats"
    return f.endswith(".jsonl") and not f.endswith(".trajectory.jsonl")


def _clip(s, n=160):
    s = _SECRET.sub("***", re.sub(r"\s+", " ", _TAGS.sub(" ", str(s or ""))).strip())
    return s if len(s) <= n else s[:n - 1] + "…"


def _iso(ts):
    if ts is None:
        return None
    try:
        if isinstance(ts, (int, float)):
            return datetime.fromtimestamp(ts / 1000 if ts > 1e11 else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OSError, OverflowError):
        return None


def _lines(path, size):
    """开头和结尾两段，去掉被截断的半行；文件小于两段之和就整个读。"""
    with open(path, "rb") as f:
        if size <= HEAD + TAIL:
            data = f.read()
            return data.splitlines(), []
        head = f.read(HEAD)
        f.seek(size - TAIL)
        tail = f.read()
    return head.splitlines()[:-1], tail.splitlines()[1:]


def _js(b):
    try:
        return json.loads(b)
    except (ValueError, UnicodeDecodeError):
        return None


def _text_blocks(content, kinds=("text", "input_text")):
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        if isinstance(b, dict) and b.get("type") in kinds:
            out.append(b.get("text") or "")
    return "\n".join(out)


def _real_prompt(t):
    t = _TAGS.sub(" ", t or "").strip()
    if not t or t.startswith(("# AGENTS.md", "<", "Caveat:", "This session is being continued", "Base directory for this skill",
                              "Use the TaskOutput tool", "[Request interrupted")):
        return ""
    t = re.sub(r"^@scene:.*$", "", t, flags=re.M).strip()
    return t


# ---------------------------------------------------------------------------
# 工具调用里挖出：读写了哪些文件、对记忆网关做了什么、派出了哪些子代理（作战地图的「支脉」）
# ---------------------------------------------------------------------------

_FILE_KEYS = ("file_path", "path", "notebook_path", "filePath", "target_file", "file", "filename")
_PATCH_RE = re.compile(r"\*\*\* (?:Update|Add|Delete) File: (.+)")
# 工具事件附一句「干了什么」：命令 / 文件 / 搜索词，作战地图外圈的代码流用；疑似密钥一律打码
_BRIEF_KEYS = ("command", "cmd", "file_path", "path", "notebook_path", "filePath", "target_file", "pattern", "query", "url", "description", "prompt")
_SECRET_RE = re.compile(r"(?i)(bearer\s+\S+|(?:sk|ak|pk|rk|key)-[A-Za-z0-9_\-]{8,}|[A-Za-z0-9_\-]{32,}|((?:api[_-]?key|token|secret|password|passwd|auth)[\"']?\s*[:=]\s*)[\"']?[^\s\"',;]+)")


def _redact(t):
    return _SECRET_RE.sub(lambda m: (m.group(2) or "") + "••••", t)


def _tool_brief(name, args):
    name = name or ""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            m = _PATCH_RE.search(args)
            return name + (" · " + os.path.basename(m.group(1).strip()) if m else "")
    if not isinstance(args, dict):
        return name
    for k in _BRIEF_KEYS:
        v = args.get(k)
        if isinstance(v, list):
            v = " ".join(str(x) for x in v)
        if isinstance(v, str) and v.strip():
            v = " ".join(v.split())
            if k in _FILE_KEYS and ("/" in v or "\\" in v):
                v = "/".join(x for x in v.replace("\\", "/").split("/")[-2:] if x)
            return name + " · " + _clip(_redact(v), 90)
    return name


def _gateway_configs():
    """Return availability evidence only; never return config values or read credentials.

    A configured MCP is not a heartbeat or proof of a successful request. Session
    tool evidence is tracked separately, so unrelated sessions do not inherit it.
    """
    home = os.path.expanduser("~")
    hermes = os.environ.get("HERMES_HOME") or (_local("hermes") if os.path.isdir(_local("hermes")) else os.path.join(home, ".hermes"))
    paths = {
        "dsh": [(os.path.join(_home("DSH_HOME", ".dsh"), "settings.yaml"), "yaml")] + [
            (os.path.join(_home("DSH_HOME", ".dsh"), "profiles", profile, "cordis.patch.yml"), "dsh-profile")
            for profile in ("desktop", "web", "headless", "acp", "sdk", "sdk-minimal")
        ],
        "claude-code": [(os.path.join(home, ".claude.json"), "json"),
                        (os.path.join(_home("CLAUDE_CONFIG_DIR", ".claude"), "settings.json"), "json")],
        "codex": [(os.path.join(_home("CODEX_HOME", ".codex"), "config.toml"), "toml")],
        "workbuddy": [(os.path.join(_home("WORKBUDDY_CONFIG_DIR", ".workbuddy"), ".mcp.json"), "json"),
                      (os.path.join(_home("WORKBUDDY_CONFIG_DIR", ".workbuddy"), "settings.json"), "json")],
        "codebuddy": [(os.path.join(home, ".codebuddy", ".mcp.json"), "json"),
                      (os.path.join(home, ".codebuddy", "settings.json"), "json")],
        "gemini-cli": [(os.path.join(_home("GEMINI_CLI_HOME", ".gemini"), "settings.json"), "json")],
        "claude-desktop": [(os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"),
                                          "Claude", "claude_desktop_config.json"), "json")],
        "kimi": [(os.path.join(_home("KIMI_CODE_HOME", ".kimi-code"), "config.toml"), "toml")],
        "hermes": [(os.path.join(hermes, "config.yaml"), "yaml")],
        "openclaw": [(os.path.join(_home("OPENCLAW_STATE_DIR", ".openclaw"), "openclaw.json"), "json")],
    }

    def enabled(value):
        return isinstance(value, dict) and value.get("enabled") is not False and value.get("disabled") is not True

    def gateway(name, value):
        if not enabled(value):
            return False
        if re.fullmatch(r"memory[-_]gateway", str(name), re.I):
            return True
        # Aliased HTTP servers must point at this gateway's MCP endpoint.
        transport = value.get("transport")
        url = value.get("url") or (transport.get("url") if isinstance(transport, dict) else None)
        if isinstance(url, str):
            from urllib.parse import urlsplit
            try:
                parsed = urlsplit(url)
                return (parsed.hostname in ("localhost", "127.0.0.1", "::1") and parsed.port == 8200
                        and parsed.path.rstrip("/") == "/memory-mcp")
            except ValueError:
                pass
        return False

    def configured(data):
        if not isinstance(data, dict):
            return False
        # Inspect only MCP containers, never provider credentials or arbitrary text.
        for key in ("mcpServers", "mcp_servers", "mcp"):
            container = data.get(key)
            if not isinstance(container, dict) or container.get("enabled") is False:
                continue
            servers = container.get("servers", container)
            if isinstance(servers, dict) and any(gateway(name, value) for name, value in servers.items()):
                return True
        return False

    def configured_profile(data):
        if not isinstance(data, list):
            return False
        # Cordis patches insert plugins through a top-level `insert` list.
        # Only visit these schema-defined entries, never arbitrary config text.
        plugins = {}
        for patch in data:
            if not isinstance(patch, dict):
                continue
            inserted = patch.get("insert")
            entries = inserted if isinstance(inserted, list) and enabled(patch) else [patch]
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                identity = entry.get("id")
                key = identity if isinstance(identity, str) else ("anonymous", len(plugins))
                previous = plugins.get(key, {})
                current = {**previous, **entry}
                if isinstance(previous.get("config"), dict) and isinstance(entry.get("config"), dict):
                    current["config"] = {**previous["config"], **entry["config"]}
                plugins[key] = current
        return any(
            enabled(entry) and entry.get("name") == "@deepseek-ai/dsh-mcp-client"
            and isinstance(entry.get("config"), dict)
            and gateway(entry["config"].get("serverName"), entry["config"])
            for entry in plugins.values()
        )

    result = set()
    for agent, candidates in paths.items():
        for path, fmt in candidates:
            try:
                if os.path.getsize(path) > 1024 * 1024:
                    continue
                with open(path, "r", encoding="utf-8-sig") as file:
                    text = file.read(1024 * 1024 + 1)
                if fmt == "dsh-profile":
                    import yaml

                    class ProfileLoader(yaml.SafeLoader):
                        pass

                    # DSH expressions can occur in unrelated headers/env fields.
                    # Treat them as unavailable values; never execute JavaScript.
                    ProfileLoader.add_constructor("tag:yaml.org,2002:js", lambda loader, node: None)
                    data = yaml.load(text, Loader=ProfileLoader)
                    if configured_profile(data):
                        result.add(agent)
                        break
                    continue
                elif fmt == "yaml":
                    import yaml
                    data = yaml.safe_load(text)
                elif fmt == "toml":
                    import tomllib
                    data = tomllib.loads(text)
                else:
                    data = json.loads(text)
                if configured(data):
                    result.add(agent)
                    break
            except (OSError, ValueError, ImportError):
                continue
            except Exception:  # Malformed YAML or unsupported config must not break discovery.
                continue
    return result


def _tool_detail(s, name, args):
    name = name or ""
    # Namespace evidence is independent of arguments (including missing/malformed ones).
    if re.match(r"^(?:functions\.)?(?:mcp__memory[-_]gateway__|mcp[.:/]memory[-_]gateway[.:/]|memory[-_]gateway[.:/])", name, re.I):
        s["gateway_connected"] = True
        s["gateway_evidence"] = ["tool_call"]
    if isinstance(args, str):
        txt = args
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
        for m in _PATCH_RE.findall(txt):             # Codex 的 apply_patch 是纯文本
            s["_files"].append(m.strip())
    if not isinstance(args, dict):
        return
    for k in _FILE_KEYS:
        v = args.get(k)
        if isinstance(v, str) and 2 < len(v) < 400 and ("/" in v or "\\" in v or "." in v):
            s["_files"].append(v)
            break
    ln = name.lower()
    if "memory" in ln and any(x in ln for x in ("save", "search", "get", "edit", "delete", "profile", "conversation")):
        op = next(x for x in ("save", "search", "get", "edit", "delete", "profile", "conversation") if x in ln)
        s["_mem"].append({"op": op, "text": _clip(args.get("title") or args.get("query") or args.get("q") or args.get("id") or "", 60)})
    if name in ("Task", "Agent", "spawn_agent", "task", "dispatch_agent"):
        txt = next((v for v in (args.get("description"), args.get("prompt"), args.get("message"), args.get("subagent_type"))
                    if isinstance(v, str) and v.strip() and not (" " not in v.strip() and len(v) > 40)), "子代理")   # 跳过加密 / base64 串
        s["_spawn"].append(_clip(txt, 60))


# ---------------------------------------------------------------------------
# 三种格式
# ---------------------------------------------------------------------------

def _parse_claude(objs, s):
    for o in objs:
        t = o.get("type")
        ts = o.get("timestamp")
        if t in ("custom-title", "summary", "ai-title"):
            s["title"] = o.get("customTitle") or o.get("summary") or o.get("aiTitle") or s["title"]
        if o.get("cwd"):
            s["cwd"] = o["cwd"]
        if o.get("isSidechain"):
            s["subagent"] = True
        m = o.get("message") or {}
        if t == "user":
            c = m.get("content")
            if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                continue
            p = _real_prompt(_text_blocks(c))
            if p:
                s["prompts"] += 1
                s["last_prompt"] = p
                s["first_prompt"] = s["first_prompt"] or p
                s["_ev"].append((ts, "prompt", p))
        elif t == "assistant":
            if m.get("model") and m["model"] != "<synthetic>":
                s["model"] = m["model"]
            u = m.get("usage") or {}
            if u.get("input_tokens") is not None:
                s["ctx_tokens"] = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
            for b in m.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    s["tools"].append(b.get("name"))
                    s["_ev"].append((ts, "tool", _tool_brief(b.get("name"), b.get("input"))))
                    _tool_detail(s, b.get("name"), b.get("input"))
                elif isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip():
                    s["_ev"].append((ts, "reply", b["text"]))
            s["replies"] += 1
        if ts:
            s["_ts"].append(ts)


def _parse_codex(objs, s):
    for o in objs:
        t, p, ts = o.get("type"), o.get("payload") or {}, o.get("timestamp")
        if t == "session_meta":
            s["cwd"] = p.get("cwd") or s["cwd"]
            s["sid"] = p.get("id") or s["sid"]
            src = p.get("source")
            if p.get("forked_from_id") or (isinstance(src, dict) and src.get("subagent")):
                s["subagent"] = True
        elif t == "turn_context":
            s["model"] = p.get("model") or s["model"]
        elif t == "response_item":
            pt = p.get("type")
            if pt == "message" and p.get("role") == "user":
                q = _real_prompt(_text_blocks(p.get("content")))
                if q:
                    s["prompts"] += 1
                    s["last_prompt"] = q
                    s["first_prompt"] = s["first_prompt"] or q
                    s["_ev"].append((ts, "prompt", q))
            elif pt == "message" and p.get("role") == "assistant":
                s["replies"] += 1
                txt = _text_blocks(p.get("content"), ("output_text", "text"))
                if txt.strip():
                    s["_ev"].append((ts, "reply", txt))
            elif pt in ("function_call", "custom_tool_call", "local_shell_call", "web_search_call"):
                name = p.get("name") or pt.replace("_call", "")
                s["tools"].append(name)
                a = p.get("arguments") if p.get("arguments") is not None else p.get("input")
                s["_ev"].append((ts, "tool", _tool_brief(name, a)))
                _tool_detail(s, name, a)
        elif t == "event_msg" and p.get("type") == "token_count":
            info = p.get("info") or {}
            last = info.get("last_token_usage") or {}
            if last.get("input_tokens") is not None:
                s["ctx_tokens"] = last.get("input_tokens")
        if ts:
            s["_ts"].append(ts)


def _parse_buddy(objs, s):
    for o in objs:
        t, ts = o.get("type"), o.get("timestamp")
        if t in ("ai-title", "custom-title"):
            s["title"] = o.get("title") or o.get("customTitle") or o.get("aiTitle") or s["title"]
        if o.get("cwd"):
            s["cwd"] = o["cwd"]
        pd = o.get("providerData")
        pd = pd if isinstance(pd, dict) else {}          # 客户端对大字段会写成 '[trimmed]' 之类字符串占位，非 dict 一律按空处理
        if pd.get("model"):
            s["model"] = pd.get("requestModelName") or pd["model"]
        ru = pd.get("rawUsage") or pd.get("usage") or {}
        if not isinstance(ru, dict):
            ru = {}
        if ru.get("prompt_tokens") or ru.get("inputTokens"):
            s["ctx_tokens"] = ru.get("prompt_tokens") or ru.get("inputTokens")
        if t == "message" and o.get("role") == "user":
            q = _real_prompt(_text_blocks(o.get("content")))
            if q:
                s["prompts"] += 1
                s["last_prompt"] = q
                s["first_prompt"] = s["first_prompt"] or q
                s["_ev"].append((ts, "prompt", q))
        elif t == "message" and o.get("role") == "assistant":
            s["replies"] += 1
            txt = _text_blocks(o.get("content"), ("output_text", "text"))
            if txt.strip():
                s["_ev"].append((ts, "reply", txt))
        elif t == "function_call":
            s["tools"].append(o.get("name"))
            s["_ev"].append((ts, "tool", _tool_brief(o.get("name"), o.get("arguments"))))
            _tool_detail(s, o.get("name"), o.get("arguments"))
        if ts:
            s["_ts"].append(ts)


def _parse_openclaw(objs, s):
    for o in objs:
        t, ts = o.get("type"), o.get("timestamp")
        if t == "session":
            s["cwd"] = o.get("cwd") or s["cwd"]
        elif t == "model_change":
            s["model"] = o.get("modelId") or s["model"]
        elif t == "message":
            m = o.get("message") or {}
            role = m.get("role")
            if role == "user":
                q = _real_prompt(_text_blocks(m.get("content")))
                if q:
                    s["prompts"] += 1
                    s["last_prompt"] = q
                    s["first_prompt"] = s["first_prompt"] or q
                    s["_ev"].append((ts, "prompt", q))
            elif role == "assistant":
                s["replies"] += 1
                if m.get("model"):
                    s["model"] = m["model"]
                u = m.get("usage") or {}
                if u.get("input") or u.get("input_tokens"):
                    s["ctx_tokens"] = u.get("input") or u.get("input_tokens")
                for b in m.get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "toolCall":
                        s["tools"].append(b.get("name"))
                        a = b.get("partialArgs") if isinstance(b.get("partialArgs"), str) else b.get("arguments")
                        s["_ev"].append((ts, "tool", _tool_brief(b.get("name"), a)))
                        _tool_detail(s, b.get("name"), a)
                    elif b.get("type") == "text" and (b.get("text") or "").strip():
                        s["_ev"].append((ts, "reply", b["text"]))
        if ts:
            s["_ts"].append(ts)


def _prompt(s, ts, q):
    q = _real_prompt(q)
    if q:
        s["prompts"] += 1
        s["last_prompt"] = q
        s["first_prompt"] = s["first_prompt"] or q
        s["_ev"].append((ts, "prompt", q))


def _tool(s, ts, name, args):
    s["tools"].append(name)
    s["_ev"].append((ts, "tool", _tool_brief(name, args)))
    _tool_detail(s, name, args)


def _parse_kimi(objs, s):
    """Kimi Code 的 wire.jsonl：turn.prompt = 提问；context.append_loop_event 里 tool.call = 工具、content.part = 回复片段"""
    for o in objs:
        t, ts = o.get("type"), o.get("time")
        if t == "profile.bind":
            s["model"] = o.get("modelAlias") or o.get("model") or s["model"]
        elif t == "turn.prompt":
            _prompt(s, ts, _text_blocks(o.get("input")))
        elif t == "turn.ended":
            s["replies"] += 1
        elif t == "context.append_loop_event":
            e = o.get("event") or {}
            et = e.get("type")
            if et == "tool.call":
                _tool(s, ts, e.get("name"), e.get("args"))
            elif et == "content.part":
                part = e.get("part") or {}
                if part.get("type") == "text" and (part.get("text") or "").strip():
                    s["_ev"].append((ts, "reply", part["text"]))
            elif et == "step.end":
                u = e.get("usage") or {}
                if u.get("inputOther") is not None:
                    s["ctx_tokens"] = (u.get("inputOther") or 0) + (u.get("inputCacheRead") or 0) + (u.get("inputCacheCreation") or 0)
        if ts:
            s["_ts"].append(ts)


_GOAL = re.compile(r'^\s*<goal_round>\s*Objective:\s*"?(?:#\s*)?')


def _parse_dsh(objs, s):
    """DeepSeek Harness：session（工作目录）、request/header（模型）、user/message、assistant/message、tool/call"""
    for o in objs:
        t, ts, d = o.get("type"), o.get("time"), o.get("data") or {}
        if t == "session":
            s["cwd"] = o.get("cwd") or s["cwd"]
            if o.get("delegationDepth"):
                s["subagent"] = True
        elif t == "request/header":
            cfg = (d.get("header") or {}).get("config") or {}
            s["model"] = cfg.get("model") or s["model"]
        elif t == "user/message":
            _prompt(s, ts, _GOAL.sub("", _text_blocks(d.get("content"))))
        elif t == "assistant/message":
            s["replies"] += 1
            msg = d.get("message") if isinstance(d.get("message"), dict) else {}
            src = msg.get("source") if isinstance(msg.get("source"), dict) else {}
            replay = src.get("replayState") if isinstance(src.get("replayState"), dict) else {}
            response = replay.get("response") if isinstance(replay.get("response"), dict) else {}
            model = response.get("responseModel") or response.get("model") or src.get("model")
            if isinstance(model, str) and model.strip():
                s["model"] = model
            # DSH input excludes cache tokens. Keep the latest known input
            # context, not output tokens or a cumulative session total.
            usage = d.get("usage")
            if isinstance(usage, dict):
                counts = [usage.get(k) for k in ("inputTokens", "cacheReadTokens", "cacheWriteTokens")]
                if any(v is not None for v in counts) and all(
                    v is None or (type(v) is int and v >= 0) for v in counts
                ):
                    s["ctx_tokens"] = sum(v for v in counts if v is not None)
            txt = _text_blocks(msg.get("content"), ("text",))
            if txt.strip():
                s["_ev"].append((ts, "reply", txt))
        elif t == "tool/call":
            _tool(s, ts, d.get("name"), d.get("arguments"))
        if ts:
            s["_ts"].append(ts)


def _parse_gemini(objs, s):
    """Gemini CLI 的 chats/session-*.json：messages[] 里 type = user / gemini，gemini 的 toolCalls[] 是工具"""
    for o in objs:
        t, ts = o.get("type"), o.get("timestamp")
        if o.get("_meta"):
            s["sid"] = o.get("sessionId") or s["sid"]
            continue
        c = o.get("content")
        txt = c if isinstance(c, str) else _text_blocks(c) if isinstance(c, list) else ""
        if t == "user":
            _prompt(s, ts, txt)
        elif t in ("gemini", "model", "assistant"):
            s["replies"] += 1
            s["model"] = o.get("model") or s["model"]
            # Gemini prompt input already includes cached tokens.
            tokens = o.get("tokens")
            if isinstance(tokens, dict):
                count = tokens.get("input")
                if type(count) is int and count >= 0:
                    s["ctx_tokens"] = count
            for tc in o.get("toolCalls") or []:
                if isinstance(tc, dict):
                    _tool(s, ts, tc.get("name"), tc.get("args"))
            if txt.strip():
                s["_ev"].append((ts, "reply", txt))
        if ts:
            s["_ts"].append(ts)


def _parse_hermes(objs, s):
    """Hermes 的 messages 表（按 id 升序）：user = 提问；assistant 的 tool_calls（OpenAI 格式）= 工具，content = 回复"""
    for o in objs:
        role, ts = o.get("role"), o.get("timestamp")
        if role == "user":
            _prompt(s, ts, o.get("content") or "")
        elif role == "assistant":
            s["replies"] += 1
            try:
                calls = json.loads(o.get("tool_calls") or "[]")
            except ValueError:
                calls = []
            for c in calls if isinstance(calls, list) else []:
                f = c.get("function") or c if isinstance(c, dict) else {}
                _tool(s, ts, f.get("name"), f.get("arguments"))
            if (o.get("content") or "").strip():
                s["_ev"].append((ts, "reply", o["content"]))
        if ts:
            s["_ts"].append(ts)


PARSERS = {"claude": _parse_claude, "codex": _parse_codex, "buddy": _parse_buddy, "openclaw": _parse_openclaw,
           "kimi": _parse_kimi, "dsh": _parse_dsh, "gemini": _parse_gemini, "hermes": _parse_hermes}


def _agy_time(v):
    """Antigravity 的时间形如 '2026-10-24 21:25:41.4571355+00:00'：小数超过 6 位，先截短再解析。"""
    if not v:
        return None
    v = re.sub(r"(\.\d{6})\d+", r"\1", str(v).replace(" ", "T", 1))
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _db_revision(db):
    """Identify a database and its committed WAL changes without opening it."""
    path = os.path.normcase(os.path.realpath(db))
    st = os.stat(path)
    try:
        wal = os.stat(path + "-wal")
        wal_revision = (wal.st_mtime_ns, wal.st_size)
    except FileNotFoundError:
        wal_revision = None
    return (path, st.st_mtime_ns, st.st_size, wal_revision)


_agy_cache = {"key": None, "rows": []}


def _agy_rows(db):
    """会话摘要表整张读出来（只读打开），库文件和 WAL 没变就用缓存。"""
    try:
        key = _db_revision(db)
    except OSError:
        return []
    if _agy_cache["key"] == key:
        return _agy_cache["rows"]
    rows = []
    try:
        with closing(sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=2)) as con:
            con.row_factory = sqlite3.Row
            for r in con.execute("SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, status,"
                                 " agent_name, parent_conversation_id, nesting_depth, last_user_input_time FROM conversation_summaries"):
                rows.append(dict(r))
    except sqlite3.Error:
        return []
    _agy_cache.update(key=key, rows=rows)
    return rows


_hm_cache = {"key": None, "rows": [], "recs": {}}


def _hermes_sessions(db, name, since):
    """Hermes 的 state.db（只读）：最近 since 之后有消息的会话，每个会话读最后 300 条消息走同一套解析；库没变就用缓存。"""
    try:
        key = _db_revision(db)
    except OSError:
        return [], None
    if _hm_cache["key"] != key:
        rows = []
        try:
            with closing(sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=2)) as con:
                con.row_factory = sqlite3.Row
                rows = [dict(r) for r in con.execute(
                    "SELECT s.id, s.source, s.model, s.title, s.started_at, s.parent_session_id, s.tool_call_count,"
                    " (SELECT MAX(timestamp) FROM messages m WHERE m.session_id = s.id) AS last_t,"
                    " (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS n FROM sessions s")]
        except sqlite3.Error:
            return [], None
        # Existing messages, titles and models may change without altering
        # a session's message count or last timestamp.
        _hm_cache.update(key=key, rows=rows, recs={})
    rows = _hm_cache["rows"]
    last_seen = max([r["last_t"] or r["started_at"] or 0 for r in rows] or [0]) or None
    out = []
    for r in rows:
        t = r["last_t"] or r["started_at"]
        if not t or t < since or not r["n"]:
            continue
        ck = (r["id"], r["last_t"], r["n"])
        rec = _hm_cache["recs"].get(r["id"])
        if not rec or rec[0] != ck:
            try:
                with closing(sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=2)) as con:
                    con.row_factory = sqlite3.Row
                    msgs = [dict(m) for m in con.execute("SELECT role, content, tool_calls, tool_name, timestamp FROM messages WHERE session_id = ?"
                                                         " ORDER BY id DESC LIMIT 300", (r["id"],))][::-1]
            except sqlite3.Error:
                continue
            s = _new("hermes", name, r["id"])
            s["model"] = r["model"] or ""
            s["title"] = r["title"] or ""
            s["subagent"] = bool(r["parent_session_id"])
            _parse_hermes(msgs, s)
            rec = (ck, _finish(s, name, 0))
            _hm_cache["recs"][r["id"]] = rec
        out.append((t, rec[1]))
    return out, last_seen


def _agy_session(r, name):
    cwd = ""
    try:
        ws = json.loads(r.get("workspace_uris") or "[]")
        if ws:
            cwd = re.sub(r"^file:/+", "", str(ws[0])).replace("%20", " ")
    except ValueError:
        pass
    prev = _clip(r.get("preview") or "", 160)
    tlast = _iso(_agy_time(r.get("last_user_input_time")) or _agy_time(r.get("last_modified_time")))
    return {"agent": "antigravity", "agent_name": name, "sid": r.get("conversation_id") or "", "cwd": cwd,
            "title": _clip(r.get("title") or prev or "Antigravity · " + (r.get("conversation_id") or "")[:8], 60),
            "model": "", "prompts": 1 if prev else 0, "replies": 0, "first_prompt": prev, "last_prompt": prev,
            "ctx_tokens": None, "subagent": bool(r.get("parent_conversation_id")) or (r.get("nesting_depth") or 0) > 0,
            "started_at": None, "bytes": 0, "last_tool": None, "tools_recent": [], "tool_calls": int(r.get("step_count") or 0),
            "project": os.path.basename(cwd.rstrip("\\/")) if cwd else "",
            "events": [(tlast, "prompt", prev)] if prev and tlast else [],
            "hours": [tlast[:13]] if tlast else [], "files": [], "mem_ops": [], "spawns": [],
            "agy_status": (r.get("status") or "").replace("CASCADE_RUN_STATUS_", "").lower()}


def _new(agent, name, sid, path=""):
    return {"agent": agent, "agent_name": name, "sid": sid, "title": "",
            "cwd": "", "model": "", "prompts": 0, "replies": 0, "tools": [], "first_prompt": "", "last_prompt": "",
            "ctx_tokens": None, "subagent": "subagents" in path.replace("\\", "/").split("/"), "_ev": [], "_ts": [],
            "_files": [], "_mem": [], "_spawn": []}


def _finish(s, name, nbytes):
    ts = [x for x in (_iso(t) for t in s.pop("_ts")) if x]
    fl, seen = [], set()
    for f in reversed(s.pop("_files")):                # 最近用到的在前，去重，最多 12 个
        k = f.replace("\\", "/").lower().rstrip("/")
        if k in seen:
            continue
        seen.add(k)
        parts = [x for x in f.replace("\\", "/").split("/") if x]
        fl.append({"n": _clip(parts[-1] if parts else f, 48), "d": _clip(parts[-2] if len(parts) > 1 else "", 30), "_k": k})
        if len(fl) >= 12:
            break
    mem, spawns = s.pop("_mem")[-8:], s.pop("_spawn")[-5:]
    ev = [(_iso(t), k, _clip(x, 140)) for t, k, x in s.pop("_ev")]
    rec = dict(s, started_at=min(ts) if ts else None, bytes=nbytes,
               title=_clip(s["title"] or s["first_prompt"] or s["last_prompt"]
                           or ("%s 子代理 · %s" % (name, os.path.basename((s["cwd"] or "").rstrip("\\/")) or s["sid"][:8]) if s["subagent"]
                               else "%s · %s" % (name, s["sid"][:8])), 60),
               first_prompt=_clip(s["first_prompt"]), last_prompt=_clip(s["last_prompt"]),
               last_tool=next((t for t in reversed(s["tools"]) if t), None),
               tools_recent=[t for t in s["tools"] if t][-6:], tool_calls=len(s["tools"]),
               project=os.path.basename((s["cwd"] or "").rstrip("\\/")) or "",
               events=[e for e in ev if e[0]][-12:], hours=sorted({t[:13] for t in ts})[-48:],
               files=fl, mem_ops=mem, spawns=spawns)
    rec.pop("tools")
    return rec


_ZMAGIC = b"\x28\xb5\x2f\xfd"


def _zframes(buf, start, need):
    """从 start（必须是帧头）往后一帧一帧解压，凑够 need 字节就停。
    session.v4 每写一行就追加一帧，几万帧；整份 decompress 会反复拷贝剩余数据，几十 MB 要好几分钟。
    这里按帧头切片单独解压；切到压缩数据里碰巧出现的假帧头时，往后多并一段再试。"""
    out, n, seg, cut = [], 0, start, buf.find(_ZMAGIC, start + 1)
    while seg < len(buf) and n < need:
        end = cut if cut != -1 else len(buf)
        try:
            d = _zstd.ZstdDecompressor()
            chunk = d.decompress(buf[seg:end])
            ok = d.eof
        except _zstd.ZstdError:
            ok = False
        if ok:
            out.append(chunk); n += len(chunk); seg = end
        elif end >= len(buf):
            break                                      # 最后一帧还没写完
        cut = buf.find(_ZMAGIC, end + 1) if end < len(buf) else -1
    return b"".join(out)


def _zlines(path, size):
    """DeepSeek Harness：只取解压后的开头 64KB 和结尾 256KB；大文件不整份解压"""
    if not _zstd:
        raise OSError("no zstd")
    with open(path, "rb") as f:
        buf = f.read()
    if len(buf) <= 2 * 1024 * 1024:
        try:
            data = _zstd.decompress(buf)
        except _zstd.ZstdError:
            data = _zframes(buf, 0, 1 << 62)
        if len(data) <= HEAD + TAIL:
            return data.splitlines(), []
        return data[:HEAD].splitlines()[:-1], data[-TAIL:].splitlines()[1:]
    head = _zframes(buf, 0, HEAD)
    tail, back = b"", TAIL * 2
    while len(tail) < TAIL and back < len(buf) * 2:
        i = buf.find(_ZMAGIC, max(1, len(buf) - back))
        while i != -1:                                 # 找到第一个真帧头：从它开始能完整解出一帧
            t = _zframes(buf, i, 1 << 62)
            if t:
                tail = t
                break
            i = buf.find(_ZMAGIC, i + 1)
        back *= 2
    return head[:HEAD].splitlines()[:-1], tail[-TAIL:].splitlines()[1:]


def _read(agent, name, kind, path, st):
    key = (path, st.st_mtime_ns, st.st_size)
    hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    parts = path.replace("\\", "/").split("/")
    sid = os.path.splitext(os.path.basename(path))[0]
    if kind == "kimi" and len(parts) >= 4:            # …/session_<id>/agents/<代理>/wire.jsonl
        sid = parts[-4] + ("" if parts[-2] == "main" else ":" + parts[-2])
    elif kind == "dsh" and len(parts) >= 2:           # …/<会话>/session.jsonl.zstd
        sid = parts[-2]
    s = _new(agent, name, sid, path)
    try:
        if kind == "gemini":
            with open(path, "rb") as f:
                doc = _js(f.read()) or {}
            objs = [dict(_meta=True, sessionId=doc.get("sessionId"))] + [m for m in doc.get("messages") or [] if isinstance(m, dict)]
        else:
            head, tail = _zlines(path, st.st_size) if kind == "dsh" and path.endswith(".zstd") else _lines(path, st.st_size)
            objs = [o for o in (_js(b) for b in head + tail) if isinstance(o, dict)]
    except OSError:
        return None
    if kind == "kimi":
        s["subagent"] = parts[-2] != "main" if len(parts) >= 2 else False
        try:
            with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(path))), "state.json"), "rb") as f:
                stj = _js(f.read()) or {}
            s["cwd"] = stj.get("cwd") or ""
        except OSError:
            pass
    PARSERS[kind](objs, s)
    rec = _finish(s, name, st.st_size)
    _cache[path] = (key, rec)
    return rec


def _scan_sync(hours=72, limit=80, events=60, force=False):
    """本机所有 agent 最近 hours 小时内动过的会话。"""
    hours = max(1, min(24 * 30, int(hours)))
    limit = max(1, min(300, int(limit)))
    now = time.time()
    since = now - hours * 3600
    if force:
        with _lock:
            _cache.clear()
            _agy_cache.update(key=None, rows=[])
            _hm_cache.update(key=None, rows=[], recs={})
        with _oc_lock:
            _oc_cache.clear()
    files = []
    agy = []
    inventory = {}
    oc_read = {}                                      # OpenClaw 原生 Agent → 读取状态（ok / partial / error / empty）

    def discovered(agent, mt, size=0):
        counts = inventory.setdefault(agent, {"total_sessions": 0, "sessions": 0, "running": 0,
                                               "active": 0, "total_bytes": 0, "bytes": 0})
        counts["total_sessions"] += 1
        counts["total_bytes"] += size
        if mt and mt >= since:
            counts["sessions"] += 1
            counts["bytes"] += size
            counts["running"] += now - mt < RUNNING_S
            counts["active"] += now - mt < ACTIVE_S
    seen_at = {}                                      # 每个 agent 最近一次会话的时间（不受时间窗限制）
    for agent, name, root, kind in _agents():
        if kind == "agy":
            for r in (_agy_rows(root) if os.path.isfile(root) else []):
                t = _agy_time(r.get("last_modified_time"))
                discovered(agent, t)
                if t:
                    seen_at[agent] = max(seen_at.get(agent, 0), t)
                if t and t >= since:
                    agy.append((t, _agy_session(r, name)))
            continue
        if kind == "hermes":
            if os.path.isfile(root):
                with _lock:
                    rows, ls = _hermes_sessions(root, name, since)
                    for r in _hm_cache["rows"]:
                        if r["n"]:
                            discovered(agent, r["last_t"] or r["started_at"])
                if ls:
                    seen_at[agent] = ls
                agy.extend((t, dict(r, agy_status="")) for t, r in rows)
            continue
        if kind == "openclaw" and agent.startswith(OPENCLAW_NS):
            root = _openclaw_scan_native(agent, name, root, since, now, hours, limit, discovered, seen_at, agy, oc_read)
        if kind == "none" or not root or not os.path.isdir(root):
            continue
        for dp, _dn, fn in os.walk(root):
            if kind == "dsh":
                candidates = []
                for filename in fn:
                    if not _want(kind, dp, filename):
                        continue
                    try:
                        stat = os.stat(os.path.join(dp, filename))
                    except OSError:
                        continue
                    version = re.search(r"\.v([1-9][0-9]*)\.jsonl", filename)
                    candidates.append((int(version.group(1)) if version else 0,
                                       stat.st_mtime_ns, filename))
                fn = [max(candidates)[2]] if candidates else []
            for f in fn:
                if _want(kind, dp, f):
                    p = os.path.join(dp, f)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if st.st_size > 0:
                        discovered(agent, st.st_mtime, st.st_size)
                        seen_at[agent] = max(seen_at.get(agent, 0), st.st_mtime)
                    if st.st_mtime >= since and st.st_size > 0:
                        files.append((st.st_mtime, agent, name, kind, p, st))
    files.sort(reverse=True)
    with _lock:
        sessions = []
        # Counts use every discovered file; detail work has an independent per-agent budget.
        parsed_by_agent = {}
        for mt, agent, name, kind, p, st in files:
            if parsed_by_agent.get(agent, 0) >= max(limit, 120):
                continue
            parsed_by_agent[agent] = parsed_by_agent.get(agent, 0) + 1
            r = _read(agent, name, kind, p, st)
            if not r:
                continue
            age = now - mt
            state = "running" if age < RUNNING_S else "active" if age < ACTIVE_S else "idle" if age < IDLE_S else "done"
            sessions.append(dict(r, last_at=_iso(mt), age_s=int(age), state=state))
        for mt, r in agy:
            age = now - mt
            state = ("running" if age < RUNNING_S or r["agy_status"] == "running" else "active" if age < ACTIVE_S
                     else "idle" if age < IDLE_S else "done")
            sessions.append(dict(r, last_at=_iso(mt), age_s=int(age), state=state))
        sessions.sort(key=lambda x: x["age_s"])
    # Re-evaluate config on every scan, independently of cached session files.
    configured_gateways = _gateway_configs()
    for session in sessions:
        evidence = set(session.get("gateway_evidence") or [])
        if session["agent"] in configured_gateways:
            evidence.add("mcp_config")
        session["gateway_connected"] = bool(evidence)
        session["gateway_evidence"] = sorted(evidence)
    # 汇总：每个 agent、agent → 模型的路由、24 小时活动矩阵、事件流
    agents, routes = {}, {}
    hour_keys = [datetime.fromtimestamp(now - i * 3600, timezone.utc).strftime("%Y-%m-%dT%H") for i in range(23, -1, -1)]
    for a, name, _r, _k in _agents():
        agents[a] = {"id": a, "name": name, "parsed_sessions": 0, "subagents": 0,
                     "heat": [0] * 24, "installed": _installed(_r, _k) or a in seen_at, "history": _k != "none",
                     "gateway_connected": a in configured_gateways,
                     "gateway_evidence": ["mcp_config"] if a in configured_gateways else [],
                     "last_seen": _iso(seen_at[a]) if seen_at.get(a) else None,
                     **inventory.get(a, {"total_sessions": 0, "sessions": 0, "running": 0,
                                         "active": 0, "total_bytes": 0, "bytes": 0})}
        if a in oc_read:                              # 原生 Agent：读取状态如实带上，不装成「没有」
            st = oc_read[a]
            if st["status"] == "error" and agents[a]["total_sessions"] > 0:
                st["status"] = "partial"              # 会话库读不了，但旧版 jsonl 读到了一部分
            agents[a].update(native_agent_id=a[len(OPENCLAW_NS):], configured=st["configured"], read_status=st["status"],
                             read_errors=sorted(set(st["errors"]))[:6])
    for s in sessions:
        A = agents[s["agent"]]
        A["gateway_evidence"] = sorted(set(A["gateway_evidence"]) | set(s["gateway_evidence"]))
        A["gateway_connected"] = bool(A["gateway_evidence"])
        A["parsed_sessions"] += 1
        A["subagents"] += bool(s["subagent"])
        for h in s["hours"]:
            if h in hour_keys:
                A["heat"][hour_keys.index(h)] += 1
        m = s["model"] or "未知模型"
        k = (s["agent"], m)
        R = routes.setdefault(k, {"agent": s["agent"], "model": m, "sessions": 0, "running": 0, "active": 0})
        R["sessions"] += 1
        R["running"] += s["state"] == "running"
        R["active"] += s["state"] in ("running", "active")
    evs = []
    for s in sessions:
        for at, kind, text in s["events"]:
            evs.append({"at": at, "kind": kind, "text": text, "agent": s["agent"], "sid": s["sid"], "title": s["title"]})
    evs.sort(key=lambda e: e["at"], reverse=True)
    # 关联：两个会话动过同一个文件（强），或不同 agent 在同一个项目目录里（弱）——作战地图上画成跨支脉的连线
    keyOf = lambda x: x["agent"] + ":" + x["sid"]
    # Round-robin client samples; each bucket is already newest first.
    buckets = {}
    for session in sessions:
        buckets.setdefault(session["agent"], []).append(session)
    top = []
    for index in range(max((len(rows) for rows in buckets.values()), default=0)):
        for rows in buckets.values():
            if index < len(rows) and len(top) < limit:
                top.append(rows[index])
        if len(top) >= limit:
            break
    top.sort(key=lambda session: session["age_s"])
    byFile, byProj = {}, {}
    for x in top:
        for f in x.get("files") or []:
            byFile.setdefault(f["_k"], []).append((x, f["n"]))
        if x.get("cwd"):
            byProj.setdefault(x["cwd"].replace("\\", "/").lower().rstrip("/"), []).append(x)
    rel, seenP = [], set()
    for k, lst in byFile.items():
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                a, b = lst[i][0], lst[j][0]
                if a is b or keyOf(a) == keyOf(b):
                    continue
                pk = tuple(sorted((keyOf(a), keyOf(b))))
                if pk in seenP:
                    continue
                seenP.add(pk)
                rel.append({"a": pk[0], "b": pk[1], "kind": "file", "label": lst[i][1], "cross": a["agent"] != b["agent"],
                            "_t": min(a["age_s"], b["age_s"])})
    for k, lst in byProj.items():
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                a, b = lst[i], lst[j]
                if a["agent"] == b["agent"]:
                    continue
                pk = tuple(sorted((keyOf(a), keyOf(b))))
                if pk in seenP:
                    continue
                seenP.add(pk)
                rel.append({"a": pk[0], "b": pk[1], "kind": "project", "label": a.get("project") or "", "cross": True,
                            "_t": min(a["age_s"], b["age_s"])})
    rel.sort(key=lambda r: (not r["cross"], r["kind"] != "file", r["_t"]))
    relations = [{k: v for k, v in r.items() if k != "_t"} for r in rel[:90]]
    for x in sessions:
        x["files"] = [{k: v for k, v in f.items() if k != "_k"} for f in x.get("files") or []]
    out_sessions = [dict({k: v for k, v in s.items() if k not in ("events", "hours")},
                         act24=[int(h in set(s["hours"])) for h in hour_keys])   # 这个会话 24 小时里哪几个小时有动静（迷你折线用）
                    for s in top]
    return {"now": _iso(now), "hours": hours, "hour_keys": hour_keys, "agents": list(agents.values()),
            "routes": sorted(routes.values(), key=lambda r: (-r["running"], -r["active"], -r["sessions"])),
            "sessions": out_sessions, "relations": relations, "events": evs[:max(1, min(200, int(events)))],
            "summary": {**{k: sum(a[k] for a in agents.values()) for k in
                            ("sessions", "total_sessions", "running", "active", "bytes", "total_bytes")},
                         "parsed_sessions": len(sessions), "returned_sessions": len(out_sessions),
                         "details_complete": len(out_sessions) == sum(a["sessions"] for a in agents.values()),
                          "parsed_complete": len(sessions) == sum(a["sessions"] for a in agents.values()),
                         "parsed_running": sum(s["state"] == "running" for s in sessions),
                        "parsed_active": sum(s["state"] in ("running", "active") for s in sessions),
                        "models": len({s["model"] for s in sessions if s["model"]}),
                        "tool_calls": sum(s["tool_calls"] for s in sessions)},
            "scan": {"trigger": "request", "automatic_interval_s": None, "forced": bool(force),
                     "detail_limit_per_agent": max(limit, 120), "counts_basis": "discovered_nonempty_sessions",
                     "detail_metrics": ["models", "tool_calls", "subagents", "heat", "routes", "events"]},
            "note": "会话数量与文件大小统计全部已发现记录；模型、工具、子代理和热力基于已解析样本。直接读本机各 agent 的会话文件（只读），状态按文件最后修改时间判断；片段已截短并抹掉像密钥的字符串。"}


def _openclaw_message_rows(path, size, message_limit, byte_limit):
    """Read a bounded tail of one OpenClaw JSONL file; never modify source data."""
    result = {"messages": [], "status": "ok", "issues": []}
    if size > byte_limit:
        result["status"] = "partial"
        result["issues"].append("byte_limit_reached")
    try:
        with _openclaw_open_verified(path) as stream:
            if size > byte_limit:
                stream.seek(max(0, size - byte_limit))
                data = stream.read(byte_limit)
                lines = data.splitlines()
                if lines:
                    lines = lines[1:]  # the first line may start mid-record
            else:
                data = stream.read(byte_limit + 1)
                lines = data.splitlines()
    except OSError as exc:
        return {"messages": [], "status": "error", "issues": ["read_error:%s" % type(exc).__name__]}

    found = []
    malformed = False
    malformed_content = False
    for line in lines[-10000:]:
        if not line.strip():
            continue
        obj = _js(line)
        if not isinstance(obj, dict):
            malformed = True
            continue
        if obj.get("type") != "message":
            continue
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            blocks = []
            for block in content:
                if not isinstance(block, dict):
                    malformed = True
                    malformed_content = True
                    continue
                if block.get("type") == "text":
                    if isinstance(block.get("text"), str):
                        blocks.append(block["text"])
                    else:
                        malformed = True
                        malformed_content = True
            text = "\n".join(blocks)
        else:
            malformed = True
            malformed_content = True
            continue
        text = _clip(text, 500)
        if not text:
            continue
        found.append({"role": role, "at": _iso(obj.get("timestamp")), "text": text})
    if malformed:
        result["status"] = "partial"
        result["issues"].append("malformed_jsonl_rows")
    if malformed_content:
        result["issues"].append("malformed_message_content")
    if len(found) > message_limit:
        found = found[-message_limit:]
        result["status"] = "partial"
        result["issues"].append("message_limit_reached")
    result["messages"] = found
    return result


def _openclaw_config():
    """Read openclaw.json → (state_root, agents.entries). entries is a dict keyed by native
    agent id (not an array); missing/unreadable config returns {}. Never raises."""
    root = _home("OPENCLAW_STATE_DIR", ".openclaw")
    cfg_path = os.path.join(root, "openclaw.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as stream:
            cfg = json.load(stream)
    except (OSError, ValueError):
        return root, {}
    # Malformed config of any JSON type (123, [], "x") is treated as absent instead of
    # raising AttributeError: a broken openclaw.json must not break the whole scan.
    if not isinstance(cfg, dict):
        return root, {}
    agents = cfg.get("agents")
    if not isinstance(agents, dict):
        return root, {}
    entries = agents.get("entries")
    return root, (entries if isinstance(entries, dict) else {})


_OPENCLAW_MAX_AGENTS = 100
_OPENCLAW_MAX_ENTRIES = 2000
_OPENCLAW_MAX_STORE_BYTES = 64 * 1024 * 1024
_OPENCLAW_MAX_TOTAL_CONVERSATIONS = 400
_OPENCLAW_SCAN_BUDGET_SECONDS = 5.0
_OPENCLAW_QUERY_BUDGET_SECONDS = 2.0


def _openclaw_safe_component(name):
    """A native agent id is used as exactly one path component. Reject traversal, drive/ADS
    separators and control bytes so a config key can never steer the read outside the tree."""
    if not isinstance(name, str):
        return False
    if not name or len(name) > 128 or name in (".", ".."):
        return False
    return not any(ch in name for ch in ("/", "\\", ":", "\x00"))


def _openclaw_stat_is_reparse(info):
    """True when a stat/lstat result describes a symlink or Windows reparse point."""
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) &
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _openclaw_reparse_point(path):
    """True for symlinks/junctions (Windows reparse points). Missing paths are not."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return _openclaw_stat_is_reparse(info)


def _openclaw_within_agent_root(agent_root, candidate):
    """Containment check on resolved paths: the store must live inside its own agent dir."""
    try:
        base = os.path.normcase(os.path.realpath(agent_root))
        target = os.path.normcase(os.path.realpath(candidate))
        return os.path.commonpath([base, target]) == base
    except (OSError, ValueError):
        return False


def _openclaw_lexically_within(base, candidate):
    """Lexical (not resolved) containment: a path must never *route* through a link."""
    try:
        base = os.path.normcase(os.path.abspath(base))
        target = os.path.normcase(os.path.abspath(candidate))
        return os.path.commonpath([base, target]) == base
    except (OSError, ValueError):
        return False


def _openclaw_reparse_in_chain(base, target):
    """Return the first symlink/junction from ``base`` down to ``target`` (None when clean).

    Both endpoints are compared lexically: callers use this to reject a store or store
    directory whose *ancestry* contains a reparse point (a check on the leaf alone would
    still follow an agent/sessions directory junction)."""
    try:
        base = os.path.normpath(os.path.abspath(base))
        target = os.path.normpath(os.path.abspath(target))
    except (OSError, ValueError):
        return target
    if _openclaw_reparse_point(base):
        return base
    try:
        relative = os.path.relpath(target, base)
    except ValueError:
        return target
    if relative == os.curdir:
        return None
    if relative == os.pardir or relative.startswith(os.pardir + os.sep) or os.path.isabs(relative):
        return target
    current = base
    for part in relative.split(os.sep):
        current = os.path.join(current, part)
        if _openclaw_reparse_point(current):
            return current
    return None


def _openclaw_open_verified(path):
    """Open a regular file read-only with a fail-closed identity check.

    ``os.lstat`` refuses links/junctions, then the opened stream's handle must expose the
    same ``(st_dev, st_ino)`` pair; a swap between check and open is therefore rejected
    instead of silently reading the replacement target, covering the JSONL race."""
    before = os.lstat(path)
    if _openclaw_stat_is_reparse(before):
        raise OSError("reparse point rejected: %s" % path)
    stream = open(path, "rb")
    try:
        after = os.fstat(stream.fileno())
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            raise OSError("source changed during read: %s" % path)
        if _openclaw_stat_is_reparse(after):
            raise OSError("reparse point rejected: %s" % path)
        return stream
    except BaseException:
        stream.close()
        raise


def _openclaw_sqlite_candidates(root, native_id, entry, errors):
    """Ordered candidate sqlite paths for one agent, containment-checked.

    Only stores that belong to this agent are accepted: the canonical
    ``agents/<id>/agent/openclaw-agent.sqlite`` and an optional ``agentDir`` whose lexical
    and resolved paths both stay inside ``agents/<id>/``. Every ancestor from the state
    root down to the store is checked for reparse points (not just the leaf), so a
    junctioned ``agent``/``sessions`` directory cannot steer the read."""
    agents_root = os.path.join(root, "agents")
    agent_root = os.path.join(agents_root, native_id)
    seen, paths = set(), []
    candidates = [os.path.join(agent_root, "agent", "openclaw-agent.sqlite")]
    if isinstance(entry, dict) and entry.get("agentDir") is not None:
        agent_dir = entry.get("agentDir")
        if not isinstance(agent_dir, str) or not agent_dir.strip():
            errors.append({"code": "invalid_agent_dir"})
        else:
            candidates.append(os.path.join(agent_dir, "openclaw-agent.sqlite"))
    for cand in candidates:
        try:
            key = os.path.normcase(os.path.normpath(cand))
            if key in seen:
                continue
            seen.add(key)
            if not (
                _openclaw_lexically_within(agent_root, cand)
                and _openclaw_within_agent_root(agent_root, cand)
            ):
                errors.append({"code": "store_path_outside_agent_root"})
                continue
            if _openclaw_reparse_in_chain(root, cand) is not None:
                errors.append({"code": "store_reparse_point_rejected"})
                continue
        except (OSError, ValueError, TypeError):
            errors.append({"code": "store_path_rejected"})
            continue
        paths.append(cand)
    return paths


def _openclaw_sqlite_empty_result(code, exc):
    return {"sessions": [], "by_session": {}, "total": 0, "truncated": False,
            "byte_limited": set(), "message_limited": set(), "session_errors": {},
            "errors": [{"code": code, "error_type": type(exc).__name__}]}


def _openclaw_read_sqlite(path, limit, messages, max_bytes, window_after_ms=None):
    """Read one OpenClaw agent store read-only, without letting sqlite resolve the path.

    The store is opened through ``_openclaw_open_verified`` — a handle whose ``(st_dev,
    st_ino)`` identity and non-reparse status are checked with ``fstat`` — and its bytes are
    loaded into a private in-memory database via ``Connection.deserialize``. sqlite never
    opens the source path itself, so a leaf/parent swap between the containment check and
    the read cannot redirect what is read: there is no second path resolution to race.
    Stores larger than ``_OPENCLAW_MAX_STORE_BYTES`` are refused (``sqlite_store_too_large``)
    rather than read unbounded, and a runtime without ``deserialize`` fails closed.

    Work is bounded three ways: sessions use ``LIMIT limit+1``, each transcript query uses
    ``LIMIT messages+1`` and ``substr(text, 1, 500)`` (the reader clips to 500 chars anyway),
    and a progress handler aborts a runaway query after a wall-clock budget."""
    try:
        stream = _openclaw_open_verified(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        code = ("store_reparse_point_rejected" if "reparse point" in str(exc)
                else "store_changed_during_read")
        return _openclaw_sqlite_empty_result(code, exc)
    try:
        if os.fstat(stream.fileno()).st_size > _OPENCLAW_MAX_STORE_BYTES:    # 太大：不白读，直接拒绝（和下面的读取上限同一个错误码）
            return _openclaw_sqlite_empty_result("sqlite_store_too_large",
                                                 OSError("store exceeds verified read cap"))
        data = stream.read(_OPENCLAW_MAX_STORE_BYTES + 1)
    except OSError as exc:
        return _openclaw_sqlite_empty_result("store_changed_during_read", exc)
    finally:
        try:
            stream.close()
        except OSError:
            pass
    if len(data) > _OPENCLAW_MAX_STORE_BYTES:
        return _openclaw_sqlite_empty_result("sqlite_store_too_large",
                                             OSError("store exceeds verified read cap"))
    # 真实的 OpenClaw 库是 WAL 模式（文件头 18/19 字节 = 2）。内存副本旁边没有 -wal / -shm，直接 deserialize
    # 会在第一次查询时报 "unable to open database file"。只改内存副本的这两个字节（源文件一个字节都不动），
    # 当作回滚日志库来读；-wal 里还没合并的新数据读不到，用 wal_pending 如实上报，不装成完整。
    wal_pending = False
    if len(data) > 20 and data[:16] == b"SQLite format 3\x00" and data[18] == 2 and data[19] == 2:
        data = bytearray(data)
        data[18] = data[19] = 1
        data = bytes(data)
        try:
            wal_pending = os.stat(path + "-wal").st_size > 0
        except OSError:
            wal_pending = False
    deadline = time.monotonic() + _OPENCLAW_QUERY_BUDGET_SECONDS
    conn = None
    try:
        conn = sqlite3.connect(":memory:")
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2000)
        try:
            conn.deserialize(data)
        except AttributeError as exc:
            return _openclaw_sqlite_empty_result("sqlite_read_unsupported", exc)
        except sqlite3.Error as exc:
            return _openclaw_sqlite_empty_result("sqlite_read_error", exc)
        conn.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "session_windows" not in tables:
            return None
        try:
            rows = conn.execute(
                "SELECT session_id, display_name, status, started_at, ended_at, transcript_updated_at, model, "
                "COALESCE(transcript_updated_at, updated_at, created_at) "
                "FROM session_windows "
                "ORDER BY COALESCE(transcript_updated_at, updated_at, created_at) DESC LIMIT ?",
                (limit + 1,)).fetchall()
        except sqlite3.Error as exc:
            return _openclaw_sqlite_empty_result("sqlite_read_error", exc)
        truncated = len(rows) > limit
        sessions = [{"session_id": row[0], "display_name": row[1], "native_status": row[2],
                     "started_at": _iso(row[3]), "ended_at": _iso(row[4]),
                     "transcript_updated_at": _iso(row[5]), "model": row[6],
                     "last_activity_at": _iso(row[7]), "_last_ms": row[7]}
                    for row in rows[:limit]]
        try:
            row_count = conn.execute("SELECT COUNT(*) FROM session_windows").fetchone()[0]
        except sqlite3.Error:
            row_count = len(sessions)
        by_session, byte_limited, message_limited = {}, set(), set()
        session_errors = {}
        if "session_transcript_fts" in tables and sessions:
            for session in sessions:
                sid = session["session_id"]
                if window_after_ms is not None and not (isinstance(session["_last_ms"], (int, float))
                                                        and session["_last_ms"] >= window_after_ms):
                    by_session[sid] = []        # 窗口外：只计数，不读正文
                    continue
                try:
                    found = conn.execute(
                        "SELECT message_id, role, timestamp, substr(text, 1, 500) "
                        "FROM session_transcript_fts "
                        "WHERE session_id = ? ORDER BY timestamp DESC LIMIT ?",
                        (sid, messages + 1)).fetchall()
                except sqlite3.Error:
                    # A broken/slow transcript must not look like an empty, healthy
                    # conversation: record a per-session error and keep the status honest.
                    session_errors.setdefault(sid, []).append("message_read_error")
                    by_session[sid] = []
                    continue
                if len(found) > messages:
                    message_limited.add(sid)
                    found = found[:messages]
                used, kept = 0, []
                for mid, role, ts, text in reversed(found):
                    if role not in ("user", "assistant"):
                        continue
                    clipped = _clip(text, 500)
                    size = len(clipped.encode("utf-8"))
                    if used + size > max_bytes:
                        byte_limited.add(sid)
                        break
                    kept.append({"message_id": mid, "role": role, "at": _iso(ts), "text": clipped})
                    used += size
                by_session[sid] = kept
        return {"sessions": sessions, "by_session": by_session, "row_count": row_count, "wal_pending": wal_pending,
                "total": len(sessions) + (1 if truncated else 0), "truncated": truncated,
                "byte_limited": byte_limited, "message_limited": message_limited,
                "session_errors": session_errors, "errors": []}
    except sqlite3.Error as exc:
        return _openclaw_sqlite_empty_result("sqlite_read_error", exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _openclaw_jsonl_fallback(agent, root, native_id, limit, messages, max_bytes, response,
                             missing_directory_status, budget=None):
    """Fill agent['conversations'] from legacy sessions/*.jsonl. Returns True when the store
    directory existed, False when it was missing (caller keeps its own status).

    The sessions directory and every ancestor below the agent directory are reparse-checked
    before scandir; files are opened through ``_openclaw_open_verified`` so a link/junction
    can never be followed here even when the sqlite path was rejected first."""
    agent_root = os.path.join(root, "agents", native_id)
    sessions_dir = os.path.join(agent_root, "sessions")
    if _openclaw_reparse_in_chain(agent_root, sessions_dir) is not None:
        agent["status"] = "error"
        agent["errors"].append({"code": "sessions_directory_reparse_rejected"})
        response["errors"].append({"scope": "agent", "native_agent_id": native_id,
                                   "code": "sessions_directory_reparse_rejected"})
        return False
    files, entries_truncated, scan_deadline_hit = [], False, False
    scan_deadline = None
    if isinstance(budget, dict):
        scan_deadline = budget.get("deadline")
    if scan_deadline is None:
        scan_deadline = time.monotonic() + _OPENCLAW_SCAN_BUDGET_SECONDS
    try:
        scanned = 0
        with os.scandir(sessions_dir) as files_iter:
            for item in files_iter:
                scanned += 1
                if scanned > _OPENCLAW_MAX_ENTRIES:
                    entries_truncated = True
                    break
                if scanned % 256 == 0 and time.monotonic() > scan_deadline:
                    scan_deadline_hit = True
                    break
                if item.name.endswith(".jsonl") and \
                        not item.name.endswith(".trajectory.jsonl"):
                    files.append(item)
        files.sort(key=lambda item: item.name.casefold(), reverse=True)
    except FileNotFoundError:
        if missing_directory_status:
            agent["status"] = "empty"
            agent.setdefault("issues", []).append("sessions_directory_missing")
        return False
    except OSError as exc:
        agent["status"] = "error"
        agent["errors"].append({"code": "sessions_directory_read_error",
                                "error_type": type(exc).__name__})
        response["errors"].append({"scope": "agent", "native_agent_id": native_id,
                                   "code": "sessions_directory_read_error",
                                   "error_type": type(exc).__name__})
        return True
    if entries_truncated or scan_deadline_hit:
        agent["status"] = "partial"
        agent.setdefault("issues", []).append(
            "request_budget_exhausted" if scan_deadline_hit else "directory_entries_truncated")
    if len(files) > limit:
        agent["status"] = "partial"
        agent.setdefault("issues", []).append("conversation_limit_reached")
        files = files[:limit]
    for file_entry in files:
        if budget is not None and budget.get("deadline") is not None and \
                time.monotonic() > budget["deadline"]:
            agent["status"] = "partial"
            agent.setdefault("issues", []).append("request_budget_exhausted")
            break
        if budget is not None and budget.get("conversations", 0) <= 0:
            agent["status"] = "partial"
            agent.setdefault("issues", []).append("conversation_budget_exhausted")
            break
        if budget is not None:
            budget["conversations"] = budget.get("conversations", 0) - 1
        conversation_id = os.path.splitext(file_entry.name)[0]
        conversation = {"conversation_id": conversation_id,
                        "source": {"kind": "openclaw_jsonl", "native_agent_id": native_id,
                                   "conversation_id": conversation_id, "file_name": file_entry.name},
                        "status": "ok", "messages": [], "issues": []}
        try:
            file_info = file_entry.stat(follow_symlinks=False)
            if file_entry.is_symlink():
                conversation["status"] = "error"
                conversation["issues"] = ["symlink_source_rejected"]
                agent["status"] = "error"
                response["errors"].append({"scope": "conversation", "native_agent_id": native_id,
                                           "conversation_id": conversation_id,
                                           "status": "error", "issues": conversation["issues"]})
                agent["conversations"].append(conversation)
                continue
            if not file_entry.is_file(follow_symlinks=False):
                continue
            read_result = _openclaw_message_rows(file_entry.path, file_info.st_size, messages, max_bytes)
            conversation["status"] = read_result["status"]
            conversation["messages"] = read_result["messages"]
            conversation["issues"] = read_result["issues"]
        except OSError as exc:
            conversation["status"] = "error"
            conversation["issues"] = ["stat_error:%s" % type(exc).__name__]
        if conversation["status"] != "ok":
            agent["status"] = "partial" if conversation["status"] == "partial" else "error"
            response["errors"].append({"scope": "conversation", "native_agent_id": native_id,
                                       "conversation_id": conversation_id,
                                       "status": conversation["status"], "issues": conversation["issues"]})
        agent["conversations"].append(conversation)
    return True


def scan_openclaw_hierarchy(agent_id=None, limit=20, messages=20, max_bytes=524288):
    """Return an OpenClaw-native Agent→conversation→message tree, read-only.

    Agent identity comes from openclaw.json ``agents.entries`` (native id + display name) when
    present, otherwise from directory names. Conversations are read from each agent's own store
    — ``agents/<id>/agent/openclaw-agent.sqlite`` (session_windows + session_transcript_fts) —
    falling back to legacy ``agents/<id>/sessions/*.jsonl`` when no sqlite exists **or the
    sqlite store is empty/absent** (an empty store must not silently hide legacy data).
    Every store path is containment-checked against ``agents/<id>`` and reparse points are
    rejected. Native ids are source ids only, never gateway identity ids. The cross-client flat
    scanner is left unchanged.
    """
    root, entries = _openclaw_config()
    agents_root = os.path.join(root, "agents")
    limit = max(1, min(200, int(limit)))
    messages = max(1, min(100, int(messages)))
    max_bytes = max(4096, min(4 * 1024 * 1024, int(max_bytes)))
    response = {"source": "openclaw", "status": "ok", "agents": [], "unassigned": [], "errors": [],
                "limits": {"conversations_per_agent": limit, "messages_per_conversation": messages,
                           "bytes_per_conversation": max_bytes,
                           "agents_per_request": _OPENCLAW_MAX_AGENTS,
                           "conversations_per_request": _OPENCLAW_MAX_TOTAL_CONVERSATIONS,
                           "seconds_per_request": _OPENCLAW_SCAN_BUDGET_SECONDS}}
    if _openclaw_reparse_in_chain(root, agents_root) is not None:
        response["status"] = "error"
        response["errors"].append({"scope": "agents_root",
                                   "code": "agents_root_reparse_rejected"})
        return response
    try:
        rows = []
        entries_truncated = False
        with os.scandir(agents_root) as entries_iter:
            for item in entries_iter:
                if len(rows) >= _OPENCLAW_MAX_ENTRIES:
                    entries_truncated = True
                    break
                rows.append(item)
        rows.sort(key=lambda entry: entry.name.casefold())
    except FileNotFoundError:
        response["status"] = "empty"
        response["note"] = "OpenClaw agents directory is not present."
        return response
    except OSError as exc:
        response["status"] = "error"
        response["errors"].append({"scope": "agents_root", "code": "directory_read_error",
                                   "error_type": type(exc).__name__})
        return response
    if entries_truncated:
        response["status"] = "partial"
        response["errors"].append({"scope": "agents_root", "code": "directory_entries_truncated",
                                   "limit": _OPENCLAW_MAX_ENTRIES})

    selected = str(agent_id) if agent_id is not None else None
    dir_ids = []
    for item in rows:
        try:
            if item.is_dir(follow_symlinks=False):
                dir_ids.append(item.name)
        except OSError as exc:
            response["errors"].append({"scope": "agent_entry", "code": "entry_stat_error",
                                       "error_type": type(exc).__name__})
    known_ids = list(entries.keys()) + [d for d in dir_ids if d not in entries]
    if len(known_ids) > _OPENCLAW_MAX_AGENTS:
        known_ids = known_ids[:_OPENCLAW_MAX_AGENTS]
        response["status"] = "partial"
        response["errors"].append({"scope": "agents_root", "code": "agent_limit_reached",
                                   "limit": _OPENCLAW_MAX_AGENTS})
    deadline = time.monotonic() + _OPENCLAW_SCAN_BUDGET_SECONDS
    budget = {"conversations": _OPENCLAW_MAX_TOTAL_CONVERSATIONS, "deadline": deadline}
    request_limited = False

    for native_id in known_ids:
        if time.monotonic() > deadline:
            response["status"] = "partial"
            response["errors"].append({"scope": "request", "code": "request_budget_exhausted",
                                       "seconds": _OPENCLAW_SCAN_BUDGET_SECONDS})
            request_limited = True
            break
        if selected is not None and selected != native_id:
            continue
        entry = entries.get(native_id)
        if not isinstance(entry, dict):
            entry = {}
        agent = {"native_agent_id": native_id,
                 "name": entry.get("name") if isinstance(entry.get("name"), str) else native_id,
                 "assigned": bool(entry),
                 "source": {"kind": "openclaw", "native_agent_id": native_id},
                 "status": "ok", "conversations": [], "errors": []}
        try:
            if not _openclaw_safe_component(native_id):
                agent["status"] = "error"
                agent["errors"].append({"code": "invalid_native_agent_id"})
                response["errors"].append({"scope": "agent", "native_agent_id": str(native_id)[:64],
                                           "code": "invalid_native_agent_id"})
                response["agents"].append(agent)
                continue

            agent_root = os.path.join(agents_root, native_id)
            if _openclaw_reparse_in_chain(root, agent_root) is not None:
                agent["status"] = "error"
                agent["errors"].append({"code": "agent_root_reparse_rejected"})
                response["errors"].append({"scope": "agent", "native_agent_id": native_id,
                                           "code": "agent_root_reparse_rejected"})
                response["agents"].append(agent)
                continue

            # 1) sqlite store — prefer the candidate with the most rows (bounded fetch).
            chosen = None
            for cand in _openclaw_sqlite_candidates(root, native_id, entry, agent["errors"]):
                try:
                    if not os.path.isfile(cand):
                        continue
                except OSError:
                    agent["errors"].append({"code": "store_stat_error"})
                    continue
                data = _openclaw_read_sqlite(cand, limit, messages, max_bytes)
                if not data:
                    continue
                if chosen is None or data["total"] > chosen["total"]:
                    chosen = data
            if chosen is not None and chosen["total"] > 0:
                stopped = False
                for s in chosen["sessions"]:
                    if time.monotonic() > deadline or budget["conversations"] <= 0:
                        agent["status"] = "partial"
                        agent.setdefault("issues", []).append(
                            "request_budget_exhausted" if time.monotonic() > deadline
                            else "conversation_budget_exhausted")
                        request_limited = True
                        stopped = True
                        break
                    budget["conversations"] -= 1
                    sid = s["session_id"]
                    conversation = {
                        "conversation_id": sid, "display_name": s["display_name"],
                        "native_status": s["native_status"], "model": s["model"],
                        "started_at": s["started_at"], "ended_at": s["ended_at"],
                        "transcript_updated_at": s["transcript_updated_at"],
                        "source": {"kind": "openclaw_sqlite", "native_agent_id": native_id,
                                   "conversation_id": sid},
                        "status": "ok", "messages": chosen["by_session"].get(sid, []), "issues": []}
                    if sid in chosen["message_limited"]:
                        conversation["issues"].append("message_limit_reached")
                    if sid in chosen["byte_limited"]:
                        conversation["issues"].append("byte_limit_reached")
                    if sid in chosen.get("session_errors", {}):
                        conversation["status"] = "error"
                        conversation["issues"].extend(chosen["session_errors"][sid])
                        agent["errors"].append({"code": "message_read_error",
                                                "conversation_id": sid})
                    elif conversation["issues"]:
                        conversation["status"] = "partial"
                    if conversation["status"] != "ok":
                        agent["status"] = "partial" if agent["status"] == "ok" else agent["status"]
                    agent["conversations"].append(conversation)
                if chosen["truncated"]:
                    agent["status"] = "partial"
                    agent.setdefault("issues", []).append("conversation_limit_reached")
                if chosen.get("errors"):
                    agent["status"] = "error"
                    agent["errors"].extend(chosen["errors"])
                if stopped and agent["status"] == "ok":
                    agent["status"] = "partial"
                if agent["errors"] and agent["status"] == "ok":
                    # e.g. one candidate store was a reparse point while another was read:
                    # the data is usable but the agent must not report a clean "ok".
                    agent["status"] = "partial"
                response["agents"].append(agent)
                continue

            # 2) no usable sqlite rows: an empty store must not hide legacy JSONL.
            if chosen is not None:
                if chosen.get("errors"):
                    agent["status"] = "error"
                    agent["errors"].extend(chosen["errors"])
                agent.setdefault("issues", []).append("sqlite_store_empty")
            _openclaw_jsonl_fallback(agent, root, native_id, limit, messages, max_bytes, response,
                                     missing_directory_status=chosen is None, budget=budget)
            if agent["errors"] and agent["status"] in ("ok", "empty"):
                agent["status"] = "partial"
        except (OSError, ValueError, TypeError) as exc:
            agent["status"] = "error"
            agent["errors"].append({"code": "agent_read_error", "error_type": type(exc).__name__})
        response["agents"].append(agent)

    # 3) loose jsonl directly under agents/ (no agent directory) → 归属待确认
    for item in rows:
        try:
            if item.is_file(follow_symlinks=False) and item.name.endswith(".jsonl") and \
                    not item.name.endswith(".trajectory.jsonl"):
                response["unassigned"].append({"conversation_id": os.path.splitext(item.name)[0],
                                               "source": {"kind": "openclaw_jsonl", "agent_id": None,
                                                          "file_name": item.name},
                                               "status": "unassigned", "reason": "missing_agent_directory"})
        except OSError:
            continue

    if selected is not None and not response["agents"]:
        response["status"] = "unassigned"
        response["unassigned"].append({"native_agent_id": selected, "status": "unassigned",
                                       "reason": "native_agent_not_found"})
    elif response["errors"]:
        response["status"] = "partial" if response["agents"] else "error"
    elif any(agent.get("status") == "partial" for agent in response["agents"]):
        response["status"] = "partial"
    elif any(agent.get("status") == "error" for agent in response["agents"]):
        response["status"] = "partial" if response["agents"] else "error"
    elif response["unassigned"]:
        response["status"] = "partial"
    return response


# ---------------------------------------------------------------------------
# OpenClaw 原生 Agent = 普通 agent 节点
# 登记表里每个原生 Agent 一行（id = "openclaw:<原生 id>"），会话只归它自己，不会和别的 Agent 串。
# 旧版 jsonl（<agent>/sessions）走通用扫描；当前版本的 SQLite 会话库在这里读，
# 复用上面已经带安全校验的读取器（只读、不跟随链接、有大小 / 时间上限）。
# ---------------------------------------------------------------------------
OPENCLAW_NS = "openclaw:"
_oc_lock = threading.Lock()
_oc_cache = {}                                        # agent id -> (文件签名, 读取结果)；文件没变不重读


def _openclaw_native_agents():
    """[(原生 id, 显示名)]：openclaw.json 的 agents.entries + agents/ 下有会话库 / 会话目录的目录。只列名字，不读会话。
    config 里没登记、目录里也什么会话数据都没有的（残留的空目录）不算一个 Agent。"""
    root, entries = _openclaw_config()
    agents_root = os.path.join(root, "agents")
    try:
        if _openclaw_reparse_in_chain(root, agents_root) is not None:
            return []
        with os.scandir(agents_root) as it:
            dirs = sorted((e.name for e in it if e.is_dir(follow_symlinks=False)), key=str.casefold)
    except OSError:
        return []
    out, seen = [], set()
    for nid in list(entries) + dirs:
        if nid in seen or not _openclaw_safe_component(nid):
            continue
        seen.add(nid)
        if nid not in entries and not (os.path.isfile(os.path.join(agents_root, nid, "agent", "openclaw-agent.sqlite"))
                                       or os.path.isdir(os.path.join(agents_root, nid, "sessions"))):
            continue
        entry = entries.get(nid)
        nm = entry.get("name") if isinstance(entry, dict) and isinstance(entry.get("name"), str) else nid
        out.append((nid, _clip(nm, 40) or nid))
        if len(out) >= _OPENCLAW_MAX_AGENTS:
            break
    return out


def _openclaw_rows():
    """_agents() 里 OpenClaw 的那几行；一个原生 Agent 都没发现时退回单行占位（和以前一样）。"""
    agents_root = os.path.join(_home("OPENCLAW_STATE_DIR", ".openclaw"), "agents")
    natives = _openclaw_native_agents()
    if not natives:
        return [("openclaw", "OpenClaw", agents_root, "openclaw")]
    return [(OPENCLAW_NS + nid, "OpenClaw · " + (nm if nm == nid else "%s（%s）" % (nm, nid)),
             os.path.join(agents_root, nid), "openclaw") for nid, nm in natives]


def _openclaw_record(agent, name, sess, msgs):
    """SQLite 里的一段会话 → 和 jsonl 解析出来一模一样的普通会话记录。"""
    s = _new(agent, name, str(sess["session_id"]))
    if isinstance(sess.get("display_name"), str):
        s["title"] = sess["display_name"]
    s["model"] = sess.get("model") or ""
    for m in msgs:
        at, text = m.get("at"), m.get("text") or ""
        if m.get("role") == "user":
            q = _real_prompt(text)
            if q:
                s["prompts"] += 1
                s["last_prompt"] = q
                s["first_prompt"] = s["first_prompt"] or q
                s["_ev"].append((at, "prompt", q))
        elif m.get("role") == "assistant" and text.strip():
            s["replies"] += 1
            s["_ev"].append((at, "reply", text))
        if at:
            s["_ts"].append(at)
    for k in ("started_at", "transcript_updated_at"):
        if sess.get(k):
            s["_ts"].append(sess[k])
    rec = _finish(s, name, 0)
    if sess.get("started_at"):
        rec["started_at"] = sess["started_at"]
    return rec


def _openclaw_scan_native(agent, name, root, since, now, hours, limit, discovered, seen_at, agy, oc_read):
    """读一个原生 Agent 的 SQLite 会话库，登记进通用扫描；返回要交给通用 jsonl 扫描的目录（没有就 None）。
    旧版 jsonl 只在 SQLite 里没有会话（没有库 / 空库 / 读不了）时才读，避免同一段会话出现两次。"""
    native_id = agent[len(OPENCLAW_NS):]
    state_root, entries = _openclaw_config()
    entry = entries.get(native_id) if isinstance(entries.get(native_id), dict) else {}
    status = oc_read[agent] = {"status": "ok", "errors": [], "configured": native_id in entries}
    errs = status["errors"]
    if _openclaw_reparse_in_chain(state_root, root) is not None:
        status["status"] = "error"
        errs.append("agent_root_reparse_rejected")
        return None
    probe = []
    sig = []
    for cand in _openclaw_sqlite_candidates(state_root, native_id, entry, probe):
        try:
            st = os.stat(cand)
        except OSError:
            continue
        try:
            wal = os.stat(cand + "-wal")
            wal = (wal.st_mtime_ns, wal.st_size)
        except OSError:
            wal = None
        sig.append((cand, st.st_mtime_ns, st.st_size, wal))
    errs.extend(e["code"] for e in probe if e.get("code"))
    key = (tuple(sig), int(hours), int(limit))
    with _oc_lock:
        hit = _oc_cache.get(agent)
        if hit and hit[0] == key:
            chosen = hit[1]
        else:
            chosen = None
            for cand, *_ in sig:
                data = _openclaw_read_sqlite(cand, max(limit, 120), 30, 256 * 1024, window_after_ms=since * 1000)
                if data and (chosen is None or data["total"] > chosen["total"]):
                    chosen = data
            _oc_cache[agent] = (key, chosen)
    rows = 0
    if chosen is None:
        status["status"] = "empty" if not errs else "error"    # 没有 SQLite 会话库：看旧版 jsonl
        if any(w and w[1] > 0 for _c, _m, _z, w in sig):       # 有 -wal 而主文件里还读不出会话表：数据在 WAL 里，没法读
            status["status"] = "error"
            errs.append("wal_not_applied")
    elif chosen.get("errors"):
        status["status"] = "error"
        errs.extend(e.get("code") or "sqlite_read_error" for e in chosen["errors"])
    else:
        rows = chosen.get("row_count", len(chosen["sessions"]))
        last = None
        for sess in chosen["sessions"]:
            ms = sess.get("_last_ms")
            t = ms / 1000 if isinstance(ms, (int, float)) and ms > 0 else None
            discovered(agent, t)
            if t:
                seen_at[agent] = max(seen_at.get(agent, 0), t)
                last = t
            if t and t >= since:
                rec = _openclaw_record(agent, name, sess, chosen["by_session"].get(sess["session_id"], []))
                agy.append((t, dict(rec, agy_status="")))
        for _ in range(max(0, rows - len(chosen["sessions"]))):
            discovered(agent, None)
        if chosen.get("truncated") and last and last >= since:
            status["status"] = "partial"
            errs.append("conversation_limit_reached")
        if chosen.get("session_errors"):
            status["status"] = "partial"
            errs.append("message_read_error")
        if chosen.get("wal_pending"):
            status["status"] = "partial"
            errs.append("wal_not_applied")
    if rows > 0:
        return None
    sessions_dir = os.path.join(root, "sessions")
    if _openclaw_reparse_in_chain(root, sessions_dir) is not None:
        status["status"] = "error"
        errs.append("sessions_directory_reparse_rejected")
        return None
    return sessions_dir


def scan(hours=72, limit=80, events=60, force=False, cached=False):
    """Return a local-session snapshot, optionally using stale-while-revalidate."""
    global _snapshot, _snapshot_key, _snapshot_refreshing, _snapshot_at
    key = (int(hours), int(limit), int(events))
    if not cached or force:
        result = _scan_sync(hours=hours, limit=limit, events=events, force=force)
        if cached:
            with _snapshot_lock:
                _snapshot, _snapshot_key, _snapshot_at = result, key, time.monotonic()
        return result
    now_mono = time.monotonic()
    with _snapshot_lock:
        result = _snapshot if _snapshot_key == key else None
        stale = result is not None and now_mono - _snapshot_at > _SNAPSHOT_TTL
        needs_refresh = result is None or stale
        if needs_refresh and not _snapshot_refreshing:
            _snapshot_refreshing = True
        elif result is not None:
            return result
        else:
            return _empty_snapshot(hours, limit, events)
    def refresh_snapshot():
        global _snapshot, _snapshot_key, _snapshot_refreshing, _snapshot_at
        try:
            fresh = _scan_sync(hours=hours, limit=limit, events=events, force=False)
            with _snapshot_lock:
                _snapshot, _snapshot_key, _snapshot_at = fresh, key, time.monotonic()
        finally:
            with _snapshot_lock:
                _snapshot_refreshing = False

    # Let the placeholder/current snapshot leave the HTTP handler before the
    # expensive parser competes for the proxy process. The short delay is only
    # scheduling isolation; it does not change refresh deduplication or TTL.
    # Give the HTTP handler a quiet window to serialize the placeholder before
    # the CPU-heavy cold scan starts. Automatic polling will consume the fresh
    # snapshot on the next cycle; manual force refresh remains synchronous.
    warmup_timer = threading.Timer(0.5, refresh_snapshot)
    warmup_timer.daemon = True
    warmup_timer.start()
    if result is None:
        return _empty_snapshot(hours, limit, events)
    return result
