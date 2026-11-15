"""一键接入（参考 CC-Switch）：把本机的 agent 客户端直接切到记忆网关（8200 入口），用一张身份卡的 Key。

直接写客户端自己的全局配置：选好模型 = 这个客户端以后默认就走记忆网关、用这张身份卡；没有别名、没有前缀，
提供方统一叫 memory-gateway，模型名就是模型 ID（Kimi 按它自己的规矩写成「提供方/模型」）。
写任何文件前先备份成 <文件>.mg-backup-<时间>；写完立刻重新解析，解析失败就不写。断开时删掉加的那几项，并把默认改回原来的。
唯一例外：Claude Code——用户明确要求日常的 claude 不切到网关，所以不碰 ~/.claude/settings.json，只加一个 mg-claude 启动命令。

每个客户端改的配置（路径都在用户目录下）：
  Claude Code     单独写 ~/.memory-gateway/clients/mg-claude-code.settings.json（env：ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_MODEL），
                  启动命令 mg-claude = claude --settings <这个文件>（PowerShell 配置文件里一段带标记的代码块）
  Codex           ~/.codex/config.toml 加 [model_providers.memory-gateway]（wire_api = "responses"、experimental_bearer_token），顶层 model_provider / model 改成它
  Kimi Code       ~/.kimi-code/config.toml（旧版 ~/.kimi）加 [providers.memory-gateway] 和 [models."memory-gateway/<模型>"]，default_model 改成它
  Hermes Agent    %LOCALAPPDATA%/hermes/config.yaml（旧版 ~/.hermes）的 model 段改成 provider custom + 网关地址 + Key
  OpenClaw        ~/.openclaw/openclaw.json 加 models.providers.memory-gateway，agents.defaults.model.primary = memory-gateway/<模型>
  CodeBuddy Code  ~/.codebuddy/models.json 加一条 {id: <模型>, name: <模型>, url, apiKey}，~/.codebuddy/settings.json 的 model = <模型>
  WorkBuddy       ~/.workbuddy/models.json 同上，~/.workbuddy/settings.json 的 model = custom-local:<模型>
  DeepSeek Harness ~/.dsh/settings.yaml 加 llm-pi-ai.providers.memory-gateway（apiKeyEnv MEMORY_GATEWAY_API_KEY），Key 写进 ~/.dsh/.credentials.yaml，
                  agent-default-model 改成它
  Gemini CLI / Antigravity / Claude 桌面版：不支持（原因见 UNSUPPORTED）
CodeBuddy / WorkBuddy 已经有同 ID 的模型时先换成走网关的，断开时从第一次接入时的备份原样还原。
"""
import json
import glob
import os
import re
import shutil
import threading
import time
import tomllib

import yaml

ENTRY = "http://127.0.0.1:8200"
_lock = threading.RLock()
PID = "memory-gateway"          # 加进客户端的提供方名字
TAGP = "mg"                     # 带标记代码块的标签 / Claude Code 启动命令 mg-claude（不是给模型取的别名）
DSH_ENV = "MEMORY_GATEWAY_API_KEY"


def home():
    return os.environ.get("MG_CLIENT_HOME") or os.path.expanduser("~")


def _p(*a):
    return os.path.join(home(), *a)


def state_path():
    return os.environ.get("MG_CLIENT_STATE") or r"F:\memory_plus\.runtime\client_links.json"


# ---------------------------------------------------------------------------
# 客户端清单
# ---------------------------------------------------------------------------

CLIENTS = [
    {"id": "claude-code", "name": "Claude Code", "protos": ["anthropic_messages"], "detect": [".claude"], "default": False},
    {"id": "codex", "name": "Codex", "protos": ["responses"], "detect": [".codex"], "default": True},
    {"id": "kimi", "name": "Kimi Code", "protos": ["chat_completions", "anthropic_messages"], "detect": [".kimi-code", ".kimi"], "default": True},
    {"id": "hermes", "name": "Hermes Agent", "protos": ["chat_completions"], "detect": ["AppData/Local/hermes", ".hermes"], "default": True},
    {"id": "openclaw", "name": "OpenClaw", "protos": ["chat_completions", "anthropic_messages"], "detect": [".openclaw/openclaw.json"], "default": True},
    {"id": "codebuddy", "name": "CodeBuddy Code", "protos": ["chat_completions"], "detect": [".codebuddy"], "default": True},
    {"id": "workbuddy", "name": "WorkBuddy", "protos": ["chat_completions"], "detect": [".workbuddy"], "default": True},
    {"id": "dsh", "name": "DeepSeek Harness", "protos": ["chat_completions"], "detect": [".dsh"], "default": True},
    {"id": "gemini", "name": "Gemini CLI", "protos": [], "detect": [".gemini/settings.json"]},
    {"id": "antigravity", "name": "Antigravity", "protos": [], "detect": [".gemini/antigravity-cli", ".gemini/antigravity"]},
    {"id": "claude-desktop", "name": "Claude 桌面版", "protos": [], "detect": ["AppData/Roaming/Claude"]},
]
BY_ID = {c["id"]: c for c in CLIENTS}
UNSUPPORTED = {
    "gemini": "Gemini CLI 只会说 Gemini 协议；记忆网关目前只接 Anthropic Messages / OpenAI Chat / Responses 三种协议，接不上",
    "antigravity": "Antigravity 用 Google 账号登录直连 Gemini，不能改成别的接口地址",
    "claude-desktop": "Claude 桌面版只能用 Claude 官方账号登录，不能改接口地址（它的 MCP 工具可以接，见下方第 4 步）",
}
HOW = {     # 接入后这个客户端会怎样（页面上直接写出来）
    "claude-code": "不改全局设置（日常的 claude 照旧）：加一个 mg-claude 启动命令走网关",
    "codex": "全局：默认提供方 = memory-gateway，默认模型 = 所选模型",
    "kimi": "全局：default_model = memory-gateway/所选模型",
    "hermes": "全局：model 段改成走网关",
    "openclaw": "全局：默认模型 = memory-gateway/所选模型",
    "codebuddy": "全局：默认模型 = 所选模型（名字就是模型 ID）",
    "workbuddy": "全局：默认模型 = 所选模型（名字就是模型 ID）",
    "dsh": "全局：默认模型 = memory-gateway / 所选模型",
}
FILES = {   # 页面上「会改哪些文件」
    "claude-code": ["~/.memory-gateway/clients/mg-claude-code.settings.json", "PowerShell 配置文件（mg-claude 启动命令）"],
    "codex": ["~/.codex/config.toml"],
    "kimi": ["~/.kimi-code/config.toml"],
    "hermes": ["%LOCALAPPDATA%/hermes/config.yaml"],
    "openclaw": ["~/.openclaw/openclaw.json"],
    "codebuddy": ["~/.codebuddy/models.json", "~/.codebuddy/settings.json"],
    "workbuddy": ["~/.workbuddy/models.json", "~/.workbuddy/settings.json"],
    "dsh": ["~/.dsh/settings.yaml", "~/.dsh/.credentials.yaml"],
}


def base_url(cid, proto, channel):
    """统一入口：所有客户端都写同一个 Base URL，身份卡由 Key 决定，通道由请求里的模型自动选（见 gateway-proxy.unified_route）。
    Anthropic 系客户端自己拼 /v1/messages，所以只给根地址；OpenAI / Responses 系给到 /v1。"""
    return ENTRY if proto == "anthropic_messages" else ENTRY + "/v1"


def _installed(c):
    return any(os.path.exists(_p(*d.split("/"))) for d in c["detect"])


# ---------------------------------------------------------------------------
# 状态、备份、写文件
# ---------------------------------------------------------------------------

def load_state():
    try:
        with open(state_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"links": {}}


def save_state(st):
    os.makedirs(os.path.dirname(state_path()), exist_ok=True)
    tmp = state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, state_path())


def _read(path, default=""):
    # utf-8-sig：用户的 config.toml 常带 BOM（PowerShell 写的），不去掉 tomllib 会在第 1 行报错；写回时 _commit 按原文件补回
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except FileNotFoundError:
        return default


def _had_bom(path):
    try:
        with open(path, "rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def _check(path, text):
    """写完要能重新解析，否则不写。"""
    if path.endswith(".toml"):
        tomllib.loads(text)
    elif path.endswith(".json"):
        json.loads(text)
    elif path.endswith((".yaml", ".yml")):
        yaml.safe_load(text)


def _commit(writes):
    """先全部校验，再逐个备份 + 原子替换；返回 {路径: 备份路径}。"""
    for path, text in writes.items():
        _check(path, text)
    stamp, backups = time.strftime("%Y%m%d-%H%M%S"), {}
    bom = {path: _had_bom(path) for path in writes}
    for path, text in writes.items():
        if os.path.exists(path):
            bk = "%s.mg-backup-%s" % (path, stamp)
            if not os.path.exists(bk):
                shutil.copy2(path, bk)
            backups[path] = bk
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".mg-tmp"
        with open(tmp, "w", encoding="utf-8-sig" if bom[path] else "utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    return backups


def _mark(prefix):
    return "# >>> memory-gateway:%s（记忆网关看板「接入」页写入；在那里断开会删掉这一段）>>>" % prefix, "# <<< memory-gateway:%s <<<" % prefix


def _strip_block(text, prefix):
    a, b = _mark(prefix)
    return re.sub(r"\n*" + re.escape(a) + r".*?" + re.escape(b) + r"\n?", "\n", text, flags=re.S).rstrip("\n") + ("\n" if text.strip() else "")


def _add_block(text, prefix, body):
    a, b = _mark(prefix)
    text = _strip_block(text, prefix)
    return (text.rstrip("\n") + "\n\n" if text.strip() else "") + a + "\n" + body.rstrip("\n") + "\n" + b + "\n"


def _tq(s):
    return json.dumps(s, ensure_ascii=False)     # TOML 基本字符串和 JSON 字符串转义一致


def _toml_top(text):
    """顶层区（第一个 [表] 之前）的行号范围。"""
    lines = text.split("\n")
    end = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("[")), len(lines))
    return lines, end


def _toml_get(text, key):
    lines, end = _toml_top(text)
    for ln in lines[:end]:
        m = re.match(r"\s*%s\s*=\s*(.+?)\s*$" % re.escape(key), ln)
        if m:
            return m.group(1)
    return None


def _toml_set(text, key, raw):
    """顶层 key = raw（raw 是原样的 TOML 值；None = 删掉这一行）。"""
    lines, end = _toml_top(text)
    for i in range(end):
        if re.match(r"\s*%s\s*=" % re.escape(key), lines[i]):
            if raw is None:
                del lines[i]
            else:
                lines[i] = "%s = %s" % (key, raw)
            return "\n".join(lines)
    if raw is not None:
        lines.insert(0, "%s = %s" % (key, raw))
    return "\n".join(lines)


def _jload(path, default):
    t = _read(path, None)
    return json.loads(t) if t and t.strip() else default


def _jdump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def _yload(path):
    t = _read(path, None)
    return (yaml.safe_load(t) if t and t.strip() else None) or {}


def _ydump(obj):
    return yaml.safe_dump(obj, allow_unicode=True, sort_keys=False, default_flow_style=False)


# ---------------------------------------------------------------------------
# 每个客户端：算出要写的文件内容（不落盘）
# ctx：prefix key model proto base display card；rec：之前的记录（断开 / 重接时用）
# 返回 (writes{路径: 新内容}, 说明[...], 启动命令 or None, prev{恢复默认用})
# ---------------------------------------------------------------------------

def _claude(ctx, on, rec):
    path = _p(".memory-gateway", "clients", "%s-claude-code.settings.json" % (ctx or rec).get("prefix", TAGP))
    if not on:
        return {}, ["删除 %s" % path], None, {}, [path]
    body = {"env": {"ANTHROPIC_BASE_URL": ctx["base"], "ANTHROPIC_AUTH_TOKEN": ctx["key"], "ANTHROPIC_MODEL": ctx["model"]}}
    return ({path: _jdump(body)}, ["写 %s：ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_MODEL（不改 ~/.claude/settings.json）" % path],
            "claude --settings '%s'" % path.replace("'", "''"), {}, [])


def _restore_top(text, rec, keys):
    """之前接入时改过的顶层键：现在的值还是我们写的，就改回原来的值"""
    if rec:
        for k in keys:
            if _toml_get(text, k) == (rec.get("set") or {}).get(k):
                text = _toml_set(text, k, (rec.get("prev") or {}).get(k))
    return text


def _codex(ctx, on, rec):
    path = _p(".codex", "config.toml")
    text = _restore_top(_strip_block(_read(path), (ctx or rec).get("prefix", TAGP)), rec, ("model_provider", "model"))
    if not on:
        return {path: text}, ["删掉 [model_providers.%s]" % PID, "顶层 model_provider / model 改回原来的"], None, {}, []
    if any(n == "model_providers." + PID for n, _, _ in _tables(text.split(chr(10)))):
        raise ValueError("config.toml 里已经有手写的 [model_providers.%s]：用「只换地址和 Key」直接换里面的 Key，不用再加一份" % PID)
    body = ("[model_providers.%s]\nname = %s\nbase_url = %s\nwire_api = \"responses\"\nexperimental_bearer_token = %s\n"
            % (PID, _tq("记忆网关 · " + ctx["card"]), _tq(ctx["base"]), _tq(ctx["key"])))
    text = _add_block(text, TAGP, body)
    prev = {k: _toml_get(text, k) for k in ("model_provider", "model")}
    sets = {"model_provider": _tq(PID), "model": _tq(ctx["model"])}
    for k, v in sets.items():
        text = _toml_set(text, k, v)
    return ({path: text}, ["加 [model_providers.%s]（base_url、wire_api = responses、experimental_bearer_token）" % PID,
                           "全局：顶层 model_provider = %s、model = %s" % (PID, ctx["model"])], None, {"prev": prev, "set": sets}, [])


def _kimi_path():
    return _p(".kimi-code", "config.toml") if os.path.isdir(_p(".kimi-code")) else _p(".kimi", "config.toml")


def _kimi(ctx, on, rec):
    path = _kimi_path()
    text = _restore_top(_strip_block(_read(path), (ctx or rec).get("prefix", TAGP)), rec, ("default_model",))
    if not on:
        return {path: text}, ["删掉 [providers.%s] 和它的模型" % PID, "default_model 改回原来的"], None, {}, []
    key = "%s/%s" % (PID, ctx["model"])
    typ = "anthropic" if ctx["proto"] == "anthropic_messages" else "openai_legacy"
    body = ("[providers.%s]\ntype = %s\nbase_url = %s\napi_key = %s\n\n[models.%s]\nprovider = %s\nmodel = %s\nmax_context_size = 200000\n"
            % (PID, _tq(typ), _tq(ctx["base"]), _tq(ctx["key"]), _tq(key), _tq(PID), _tq(ctx["model"])))
    text = _add_block(text, TAGP, body)
    prev, sets = {"default_model": _toml_get(text, "default_model")}, {"default_model": _tq(key)}
    text = _toml_set(text, "default_model", sets["default_model"])
    return ({path: text}, ["加 [providers.%s]（type = %s）和 [models.\"%s\"]" % (PID, typ, key), "全局：default_model = %s" % key],
            None, {"prev": prev, "set": sets}, [])


def _hermes_path():
    p = _p("AppData", "Local", "hermes", "config.yaml")
    return p if os.path.exists(p) else _p(".hermes", "config.yaml")


def _hermes(ctx, on, rec):
    path = _hermes_path()
    cfg, desc = _yload(path), []
    ours = lambda v: isinstance(v, dict) and str(v.get("base_url", "")).startswith(ENTRY + "/")
    al = cfg.get("model_aliases") if isinstance(cfg.get("model_aliases"), dict) else None
    if al is not None:                                # 旧版接入留下的别名一并清掉
        for k in [k for k, v in al.items() if ours(v)]:
            del al[k]
        if not al:
            cfg.pop("model_aliases", None)
    if rec and ours(cfg.get("model")):
        pm = (rec.get("prev") or {}).get("model")
        if pm is None:
            cfg.pop("model", None)
        else:
            cfg["model"] = pm
        desc.append("model 段改回原来的")
    if not on:
        return {path: _ydump(cfg)}, ["model 段不再走网关"] + desc, None, {}, []
    prev = {"model": cfg.get("model")}
    cfg["model"] = {"default": ctx["model"], "provider": "custom", "base_url": ctx["base"], "api_key": ctx["key"], "model": ctx["model"]}
    return {path: _ydump(cfg)}, ["全局：model 段改成走网关（provider custom、base_url、api_key、模型 %s）" % ctx["model"]], None, {"prev": prev, "set": {}}, []


def _openclaw(ctx, on, rec):
    path = _p(".openclaw", "openclaw.json")
    cfg, desc = _jload(path, {}), []
    old = "%s-gateway" % (rec or {}).get("prefix", TAGP)          # 旧版接入用的提供方名
    provs = cfg.setdefault("models", {}).setdefault("providers", {})
    dm = cfg.setdefault("agents", {}).setdefault("defaults", {}).setdefault("models", {})
    mdl = cfg["agents"]["defaults"].setdefault("model", {})
    for pid in (PID, old):
        provs.pop(pid, None)
        for k in [k for k in dm if k.startswith(pid + "/")]:
            del dm[k]
    if rec and str(mdl.get("primary", "")).startswith((PID + "/", old + "/")):
        pp = (rec.get("prev") or {}).get("primary")
        if pp is None:
            mdl.pop("primary", None)
        else:
            mdl["primary"] = pp
        desc.append("agents.defaults.model.primary 改回原来的")
    if not on:
        return {path: _jdump(cfg)}, ["删掉 models.providers.%s" % PID] + desc, None, {}, []
    api = "anthropic-messages" if ctx["proto"] == "anthropic_messages" else "openai-completions"
    provs[PID] = {"api": api, "apiKey": ctx["key"], "baseUrl": ctx["base"], "request": {"allowPrivateNetwork": True},
                  "models": [{"id": ctx["model"], "name": ctx["model"]}]}
    ref = "%s/%s" % (PID, ctx["model"])
    dm[ref] = {}
    prev = {"primary": mdl.get("primary")}
    mdl["primary"] = ref
    return {path: _jdump(cfg)}, ["加 models.providers.%s（api %s）" % (PID, api), "全局：agents.defaults.model.primary = %s" % ref], None, {"prev": prev, "set": {}}, []


def _buddy(cid):
    """WorkBuddy / CodeBuddy：模型名就是模型 ID，不支持别名——直接加一条 id = 模型 的记录（按 url 是网关入口认出是我们加的）。
    已经有同 ID 的模型（指向别处）时先把它换成走网关的，断开时从第一次接入时的备份里原样还原到原位置。"""
    def fn(ctx, on, rec):
        root = ".codebuddy" if cid == "codebuddy" else ".workbuddy"
        path, spath = _p(root, "models.json"), _p(root, "settings.json")
        raw = _jload(path, {"models": []} if cid == "codebuddy" else [])
        lst = raw.get("models", []) if isinstance(raw, dict) else raw
        ours = lambda m: isinstance(m, dict) and str(m.get("url", "")).startswith(ENTRY + "/")
        lst[:] = [m for m in lst if not ours(m)]
        desc, prev = [], {}
        rp = ((rec or {}).get("prev") or {}).get("replaced")
        if rp and not any(isinstance(m, dict) and m.get("id") == rp for m in lst):
            orig = _jload(((rec or {}).get("orig_backups") or {}).get(path, ""), None)
            olst = (orig.get("models", []) if isinstance(orig, dict) else orig) or []
            ix = next((i for i, m in enumerate(olst) if isinstance(m, dict) and m.get("id") == rp), None)
            if ix is not None:
                lst.insert(min(ix, len(lst)), olst[ix])
                desc.append("从备份还原原来的同名模型 %s" % rp)
        tag = (lambda i: i) if cid == "codebuddy" else (lambda i: "custom-local:" + i)
        sett = _jload(spath, {}) if (rec and rec.get("default")) or (ctx and ctx["default"]) else None
        if rec and rec.get("default") and sett is not None and sett.get("model") == (rec.get("set") or {}).get("model"):
            pm = (rec.get("prev") or {}).get("model")
            if pm is None:
                sett.pop("model", None)
            else:
                sett["model"] = pm
            desc.append("settings.json 的 model 改回原来的")
        if on:
            mid = ctx["model"]
            ix = next((i for i, m in enumerate(lst) if isinstance(m, dict) and m.get("id") == mid), None)
            ent = {"id": mid, "name": mid, "vendor": "Custom", "url": ctx["base"], "apiKey": ctx["key"],
                   "supportsToolCall": True, "supportsImages": True, "supportsReasoning": True, "useCustomProtocol": False}
            pv = {}
            if ix is not None:
                lst[ix] = ent; pv["replaced"] = mid
                desc.insert(0, "models.json 里已经有模型 %s：换成走网关的（断开时从备份原样还原）" % mid)
            else:
                lst.append(ent)
                desc.insert(0, "models.json 加一条模型 %s（不支持别名：名字就是模型 ID）" % mid)
            if ctx["default"]:
                pv["model"] = sett.get("model")
                sett["model"] = tag(mid)
                desc.append("设为默认：settings.json 的 model = %s" % tag(mid))
            prev = {"prev": pv, "set": {"model": tag(mid)} if ctx["default"] else {}}
        else:
            desc.insert(0, "models.json 删掉指向记忆网关的那条")
        writes = {path: _jdump(raw if isinstance(raw, dict) else lst)}
        if sett is not None:
            writes[spath] = _jdump(sett)
        return writes, desc, None, prev, []
    return fn


def _dsh(ctx, on, rec):
    path, cpath = _p(".dsh", "settings.yaml"), _p(".dsh", ".credentials.yaml")
    old = "%s-gateway" % (rec or {}).get("prefix", TAGP)
    cfg, cred, desc = _yload(path), _yload(cpath), []
    provs = cfg.setdefault("llm-pi-ai", {}).setdefault("providers", {}) if on or isinstance(cfg.get("llm-pi-ai"), dict) else {}
    for pid in (PID, old):
        provs.pop(pid, None)
    cred.pop(DSH_ENV, None)
    dm = cfg.get("agent-default-model") if isinstance(cfg.get("agent-default-model"), dict) else None
    if rec and dm and dm.get("provider") in (PID, old):
        pa = (rec.get("prev") or {}).get("agent")
        if pa is None:
            cfg.pop("agent-default-model", None)
        else:
            cfg["agent-default-model"] = pa
        desc.append("agent-default-model 改回原来的")
    if not on:
        w = {path: _ydump(cfg)}
        if os.path.exists(cpath):
            w[cpath] = _ydump(cred)
        return w, ["删掉 llm-pi-ai.providers.%s 和 .credentials.yaml 里的 %s" % (PID, DSH_ENV)] + desc, None, {}, []
    provs[PID] = {"apiKeyEnv": DSH_ENV, "api": "openai-completions", "baseURL": ctx["base"], "models": [{"id": ctx["model"]}]}
    cred[DSH_ENV] = ctx["key"]
    prev = {"agent": cfg.get("agent-default-model")}
    cfg["agent-default-model"] = {"provider": PID, "model": ctx["model"]}
    return ({path: _ydump(cfg), cpath: _ydump(cred)},
            ["加 llm-pi-ai.providers.%s（api openai-completions、apiKeyEnv %s），Key 写进 .credentials.yaml" % (PID, DSH_ENV),
             "全局：agent-default-model = %s / %s" % (PID, ctx["model"])], None, {"prev": prev, "set": {}}, [])


APPLY = {"claude-code": _claude, "codex": _codex, "kimi": _kimi, "hermes": _hermes, "openclaw": _openclaw,
         "codebuddy": _buddy("codebuddy"), "workbuddy": _buddy("workbuddy"), "dsh": _dsh}
LAUNCH = {"claude-code": "claude", "codex": "codex", "kimi": "kimi", "hermes": "hermes", "dsh": "dsh"}   # 旧版接入可能留下的启动命令也认


# ---------------------------------------------------------------------------
# 「只换地址和 Key」模式（swap）
#
# 客户端的配置里已经有走网关的条目时，不加提供方、不改默认模型，只把这些条目的 Base URL 和 Key 换成这张身份卡的：
#   Codex      ~/.codex/config.toml    [model_providers.*] 里 base_url 指向网关的：base_url / experimental_bearer_token
#                                      （[mcp_servers.*] 里指向网关、带 Authorization 的：换成同一把 Key，身份才一致）
#   OpenClaw   ~/.openclaw/openclaw.json   models.providers.*：baseUrl / apiKey
#   WorkBuddy  ~/.workbuddy/models.json    每个模型条目：url / apiKey
#   CodeBuddy  ~/.codebuddy/models.json    同上
# scope = "gateway"（默认）只动已经走网关的条目；scope = "all" 把配置里**所有**模型都改成走网关（OpenClaw 只动 OpenAI / Anthropic 协议的提供方）。
# 断开：按第一次接入时的备份，把改过的那几个字段原样改回去（其余内容保持你现在的样子）。
# ---------------------------------------------------------------------------

GW_HOSTS = ("http://127.0.0.1:8200", "http://localhost:8200")
SWAP_CLIENTS = ("codex", "openclaw", "workbuddy", "codebuddy")
SWAP_SCOPES = ("gateway", "all")


def _is_gw(url):
    u = str(url or "").strip().rstrip("/")
    return any(u == h or u.startswith(h + "/") for h in GW_HOSTS)


_TBL = re.compile(r"^\s*\[(?!\[)\s*([^\[\]=]+?)\s*\]\s*(?:#.*)?$")


def _tables(lines):
    """[(表名, 表头行号, 下一个表头行号)]"""
    idx = [i for i, ln in enumerate(lines) if ln.lstrip().startswith("[")]
    out = []
    for n, i in enumerate(idx):
        m = _TBL.match(lines[i])
        if m:
            out.append((m.group(1).replace('"', "").replace("'", "").strip(), i, idx[n + 1] if n + 1 < len(idx) else len(lines)))
    return out


def _kv(lines, a, b, key):
    for i in range(a + 1, b):
        m = re.match(r"^\s*%s\s*=\s*(.*?)\s*$" % re.escape(key), lines[i])
        if m:
            return i, m.group(1)
    return None, None


def _unq(raw):
    raw = (raw or "").strip()
    return raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'" else raw


def _put_line(lines, a, b, key, newline):
    """表里的 key：有就换成 newline 这一行；没有就加在表的最后一个非空行后面；newline = None 表示删掉。返回新的表尾行号。"""
    i, _ = _kv(lines, a, b, key)
    if i is not None:
        if newline is None:
            del lines[i]
            return b - 1
        lines[i] = newline
        return b
    if newline is None:
        return b
    last = b - 1
    while last > a and not lines[last].strip():
        last -= 1
    lines.insert(last + 1, newline)
    return b + 1


def _swap_codex(key, text, scope):
    lines, items, desc = text.split("\n"), [], []
    for name, a, b in reversed(_tables(lines)):          # 从后往前改：插入行不会挪动前面还没处理的表
        parts = name.split(".")
        if len(parts) != 2:
            continue
        _, bu = _kv(lines, a, b, "base_url") if parts[0] == "model_providers" else (None, None)
        _, uu = _kv(lines, a, b, "url") if parts[0] == "mcp_servers" else (None, None)
        if parts[0] == "model_providers" and _is_gw(_unq(bu)):
            b = _put_line(lines, a, b, "base_url", 'base_url = %s' % _tq(ENTRY + "/v1"))
            _put_line(lines, a, b, "experimental_bearer_token", 'experimental_bearer_token = %s' % _tq(key))
            items.append({"table": name, "fields": ["base_url", "experimental_bearer_token"]})
            desc.append("[%s]：base_url = %s/v1，experimental_bearer_token 换成这张身份卡的 Key" % (name, ENTRY))
        elif parts[0] == "mcp_servers" and _is_gw(_unq(uu)):
            hi, hraw = _kv(lines, a, b, "http_headers")
            if hraw and re.search(r"Authorization", hraw, re.I):
                lines[hi] = re.sub(r"(Bearer\s+)[^\"'\s}]+", lambda m: m.group(1) + key, lines[hi])
                items.append({"table": name, "fields": ["http_headers"]})
                desc.append("[%s]：Authorization 里的 Key 换成同一把（MCP 记忆工具和对话用同一个身份）" % name)
    items.reverse(); desc.reverse()
    return "\n".join(lines), desc, items


def _revert_codex(cur, orig, items):
    lines, ol = cur.split("\n"), orig.split("\n")
    otabs = {n: (a, b) for n, a, b in _tables(ol)}
    for it in items:
        tabs = {n: (a, b) for n, a, b in _tables(lines)}
        if it["table"] not in tabs or it["table"] not in otabs:
            continue
        for f in it["fields"]:
            oi, _ = _kv(ol, otabs[it["table"]][0], otabs[it["table"]][1], f)
            a, b = tabs[it["table"]]
            _put_line(lines, a, b, f, ol[oi] if oi is not None else None)
            tabs = {n: (a, b) for n, a, b in _tables(lines)}
    return "\n".join(lines)


def _swap_openclaw(key, text, scope):
    cfg = json.loads(text)
    provs = (cfg.get("models") or {}).get("providers") or {}
    items, desc = [], []
    for pid, p in provs.items():
        if not isinstance(p, dict):
            continue
        api = p.get("api") or "openai-completions"
        if not (_is_gw(p.get("baseUrl")) or (scope == "all" and api in ("openai-completions", "openai-responses", "anthropic-messages"))):
            continue
        want = ENTRY if api == "anthropic-messages" else ENTRY + "/v1"
        p["baseUrl"], p["apiKey"] = want, key
        items.append({"provider": pid, "fields": ["baseUrl", "apiKey"]})
        desc.append("models.providers.%s：baseUrl = %s，apiKey 换成这张身份卡的 Key" % (pid, want))
    return _jdump(cfg), desc, items


def _revert_openclaw(cur, orig, items):
    cfg, oc = json.loads(cur), json.loads(orig)
    provs = (cfg.get("models") or {}).get("providers") or {}
    oprovs = (oc.get("models") or {}).get("providers") or {}
    for it in items:
        p, o = provs.get(it["provider"]), oprovs.get(it["provider"])
        if not isinstance(p, dict) or not isinstance(o, dict):
            continue
        for f in it["fields"]:
            if f in o:
                p[f] = o[f]
            else:
                p.pop(f, None)
    return _jdump(cfg)


def _swap_buddy(key, text, scope):
    raw = json.loads(text)
    lst = raw.get("models", []) if isinstance(raw, dict) else raw
    want, items, desc = ENTRY + "/v1", [], []
    for m in lst:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        if not (_is_gw(m.get("url")) or scope == "all"):
            continue
        fields = ["url", "apiKey"]
        m["url"], m["apiKey"] = want, key
        if m.get("vendor") != "Custom":                  # 厂商专用的地址规则（DeepSeek / Kimi 订阅…）不适用于网关
            m["vendor"] = "Custom"; fields.append("vendor")
        items.append({"id": m["id"], "fields": fields})
    if items:
        desc.append("%d 个模型条目：url = %s，apiKey 换成这张身份卡的 Key（%s）" % (len(items), want, "、".join(i["id"] for i in items)))
    return _jdump(raw), desc, items


def _revert_buddy(cur, orig, items):
    raw, oraw = json.loads(cur), json.loads(orig)
    lst = raw.get("models", []) if isinstance(raw, dict) else raw
    olst = oraw.get("models", []) if isinstance(oraw, dict) else oraw
    omap = {m.get("id"): m for m in olst if isinstance(m, dict)}
    for it in items:
        m = next((x for x in lst if isinstance(x, dict) and x.get("id") == it["id"]), None)
        o = omap.get(it["id"])
        if not m or not o:
            continue
        for f in it["fields"]:
            if f in o:
                m[f] = o[f]
            else:
                m.pop(f, None)
    return _jdump(raw)


def _swap_path(cid):
    return {"codex": _p(".codex", "config.toml"), "openclaw": _p(".openclaw", "openclaw.json"),
            "workbuddy": _p(".workbuddy", "models.json"), "codebuddy": _p(".codebuddy", "models.json")}[cid]


_SWAP = {"codex": (_swap_codex, _revert_codex), "openclaw": (_swap_openclaw, _revert_openclaw),
         "workbuddy": (_swap_buddy, _revert_buddy), "codebuddy": (_swap_buddy, _revert_buddy)}


def _swap_compute(cid, key, scope):
    if cid not in _SWAP:
        raise ValueError("%s 暂不支持「只换地址和 Key」，请用完整接入" % (BY_ID.get(cid, {}).get("name") or cid))
    if scope not in SWAP_SCOPES:
        raise ValueError("scope 只能是 gateway / all")
    path = _swap_path(cid)
    text = _read(path, None)
    if text is None:
        raise ValueError("没找到 %s" % path)
    new, desc, items = _SWAP[cid][0](key, text, scope)
    if not items:
        raise ValueError("%s 里没有走记忆网关的条目可换；要把所有模型都改成走网关请选「全部模型」，或用完整接入" % path)
    return path, text, new, desc, items


def swap_plan(cid, ctx, scope="gateway"):
    identity = _identity(ctx)
    path, old, new, desc, items = _swap_compute(cid, ctx["key"], scope)
    return {"client": cid, "mode": "swap", "scope": scope, **identity, "files": [path], "changes": [x.replace(ctx["key"], _mask(ctx["key"])) for x in desc],
            "swapped": len(items), "unchanged": new == old, "launcher": None}


def swap(cid, ctx, scope="gateway"):
    identity = _identity(ctx, connecting=True)
    with _lock:
        st = load_state()
        rec = st["links"].get(cid)
        if rec and rec.get("mode") != "swap":
            disconnect(cid)                                  # 之前是完整接入：先按它自己的办法还原，再只换地址和 Key
            st = load_state(); rec = None
        path, old, new, desc, items = _swap_compute(cid, ctx["key"], scope)
        backups = _commit({path: new}) if new != old else {}
        orig = dict(backups); orig.update((rec or {}).get("orig_backups") or {})
        merged = {}
        for it in ((rec or {}).get("swap") or []) + items:   # 多次换 Key：改过的条目累计，断开时一起还原
            k = json.dumps({a: b for a, b in it.items() if a != "fields"}, sort_keys=True)
            merged[k] = {**it, "fields": sorted(set(it["fields"]) | set((merged.get(k) or {}).get("fields", [])))}
        st["links"][cid] = {"prefix": TAGP, "mode": "swap", "scope": scope, "card_id": ctx.get("card_id"), "card": ctx["card"], "key_id": ctx.get("key_id"),
                            "channel": None, "proto": None, "model": None, "default": False, "prev": {}, "set": {}, "launch": None, "launcher": None,
                            "files": [path], "backups": backups, "orig_backups": orig, "swap": list(merged.values()), "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        save_state(st)
    return {"client": cid, "mode": "swap", "scope": scope, **identity, "files": [path], "changes": [x.replace(ctx["key"], _mask(ctx["key"])) for x in desc],
            "swapped": len(items), "launcher": None, "backups": backups}


def _disconnect_swap(cid, rec):
    path = _swap_path(cid)
    bk = (rec.get("orig_backups") or {}).get(path)
    if not bk or not os.path.exists(bk):
        raise ValueError("找不到第一次接入时的备份（%s），不能自动还原；请手动改回原来的地址和 Key" % (bk or path))
    cur = _read(path, None)
    if cur is None:
        raise ValueError("没找到 %s" % path)
    new = _SWAP[cid][1](cur, _read(bk, ""), rec.get("swap") or [])
    backups = _commit({path: new}) if new != cur else {}
    st = load_state()
    st["links"].pop(cid, None)
    save_state(st)
    return {"client": cid, "mode": "swap", "files": [path], "changes": ["按备份把 %d 处改过的地址 / Key 还原" % len(rec.get("swap") or [])], "backups": backups}


# ---------------------------------------------------------------------------
# PowerShell 启动命令
# ---------------------------------------------------------------------------

def _ps_profiles():
    docs = [os.path.join(home(), "Documents")]
    od = os.path.join(home(), "OneDrive", "Documents")
    if os.path.isdir(od):
        docs.append(od)
    out = []
    for d in docs:
        for sub in ("PowerShell", "WindowsPowerShell"):
            if os.path.isdir(os.path.join(d, sub)) or sub == "PowerShell":
                out.append(os.path.join(d, sub, "Microsoft.PowerShell_profile.ps1"))
    return out


def _ps_writes(links, prefix):
    lines = ["function global:%s-%s { %s @args }" % (prefix, LAUNCH[cid], r["launch"])
             for cid, r in sorted(links.items()) if r.get("prefix") == prefix and r.get("launch")]
    writes = {}
    for path in _ps_profiles():
        cur = _read(path)
        new = _add_block(cur, prefix, "\n".join(lines)) if lines else _strip_block(cur, prefix)
        if new != cur and (lines or os.path.exists(path)):
            writes[path] = new
    return writes, ["%s-%s" % (prefix, LAUNCH[cid]) for cid, r in sorted(links.items()) if r.get("prefix") == prefix and r.get("launch")]


# ---------------------------------------------------------------------------
# 对外：列出 / 预览 / 接入 / 断开
# ---------------------------------------------------------------------------

def _mask(k):
    return (k[:5] + "••••" + k[-4:]) if k and len(k) > 10 else "••••"


def _unsupported_reason(cid):
    if cid == 'dsh' and (os.path.isfile(_p('.dsh', 'cordis.patch.yml')) or
            glob.glob(_p('.dsh', 'profiles', '*', 'cordis.patch.yml'))):
        return '检测到现代 DSH profile/cordis.patch.yml；当前适配器仅支持旧版 settings.yaml，暂不支持自动接入，未修改配置'
    return UNSUPPORTED.get(cid)


def list_clients():
    st = load_state()
    out = []
    for c in CLIENTS:
        r = st["links"].get(c["id"])
        out.append({"id": c["id"], "name": c["name"], "installed": _installed(c), "supported": c["id"] in APPLY and not _unsupported_reason(c["id"]),
                    "why": _unsupported_reason(c["id"]), "protos": c["protos"], "global": bool(c.get("default")), "how": HOW.get(c["id"]),
                    "files": FILES.get(c["id"], []), "swap": c["id"] in _SWAP,
                    "link": None if not r else {k: r.get(k) for k in ("prefix", "mode", "scope", "card_id", "card", "key_id", "channel", "proto", "model", "default", "launcher", "files", "at")}})
    return {"clients": out, "entry": ENTRY}


def _run(cid, ctx, on):
    """算出这次要写的全部文件（含 PowerShell 启动命令），不落盘。"""
    st = load_state()
    rec = st["links"].get(cid)
    if rec and on and rec.get("prefix") != ctx["prefix"]:
        rec = None             # 换前缀时 connect 已经先断开了旧的；预览里只是提示一句
    writes, desc, launch, prev, deletes = APPLY[cid](ctx if on else None, on, rec)
    links = dict(st["links"])
    if on:
        links[cid] = {"prefix": ctx["prefix"], "launch": launch}
    else:
        links.pop(cid, None)
    for p in {ctx["prefix"] if on else None, (rec or {}).get("prefix")} - {None}:
        pw, names = _ps_writes(links, p)
        writes.update(pw)
    if launch:
        desc.append("PowerShell 启动命令：%s-%s（新开一个 PowerShell 窗口生效）" % (ctx["prefix"], LAUNCH[cid]))
    return st, rec, writes, desc, launch, prev, deletes


def _norm(cid, ctx):
    """前缀固定（只做代码块标记）；能全局写的都直接改成默认，Claude Code 永远不改全局"""
    ctx["prefix"] = TAGP
    ctx["default"] = bool(BY_ID[cid].get("default"))
    return ctx


def _identity(ctx, connecting=False):
    """Identity is resolved by the API; never infer it from a client or model.

    A preview may have no key_id yet. Actual writes require the dedicated key.
    Card existence, team scope and key ownership must be checked by the caller.
    """
    for field, message in (("card_id", "先选一张身份卡"), ("card", "身份卡名称不能为空")):
        if not isinstance(ctx.get(field), str) or not ctx[field].strip():
            raise ValueError(message)
    kid = ctx.get("key_id")
    if kid is not None and (not isinstance(kid, str) or not kid.strip()):
        raise ValueError("专用 Key 标识无效")
    if connecting and not kid:
        raise ValueError("先为所选身份卡生成或复用专用 Key")
    if not isinstance(ctx.get("key"), str) or not ctx["key"].strip():
        raise ValueError("缺少身份卡专用 Key")
    return {"card_id": ctx["card_id"], "card": ctx["card"], "key_id": kid,
            "key_action": "bound" if connecting else ("reuse" if kid else "create")}


def plan(cid, ctx):
    if cid not in APPLY or _unsupported_reason(cid):
        raise ValueError(_unsupported_reason(cid) or "不认识的客户端")
    identity = _identity(ctx)
    ctx = _norm(cid, dict(ctx))
    _, _, writes, desc, launch, _, deletes = _run(cid, ctx, True)
    old = load_state()["links"].get(cid)
    if old and old.get("prefix") != ctx["prefix"]:
        desc = ["先撤掉旧版接入加的那几项"] + desc
    return {"client": cid, **identity, "files": sorted(writes) + deletes, "changes": [x.replace(ctx["key"], _mask(ctx["key"])) for x in desc],
            "launcher": "%s-%s" % (ctx["prefix"], LAUNCH[cid]) if launch else None}


def connect(cid, ctx):
    if cid not in APPLY or _unsupported_reason(cid):
        raise ValueError(_unsupported_reason(cid) or "不认识的客户端")
    identity = _identity(ctx, connecting=True)
    ctx = _norm(cid, dict(ctx))
    with _lock:
        old = load_state()["links"].get(cid)
        if old and (old.get("prefix") != ctx["prefix"] or old.get("mode") == "swap"):
            disconnect(cid)
        st, rec, writes, desc, launch, prev, deletes = _run(cid, ctx, True)
        backups = _commit(writes)
        orig = dict(backups); orig.update((rec or {}).get("orig_backups") or {})
        for path in deletes:
            if os.path.exists(path) and path not in writes:
                os.remove(path)
        st["links"][cid] = {"prefix": ctx["prefix"], "card_id": ctx.get("card_id"), "card": ctx["card"], "key_id": ctx.get("key_id"),
                            "channel": ctx.get("channel"), "proto": ctx["proto"], "model": ctx["model"], "default": bool(ctx.get("default")),
                            "prev": prev.get("prev", {}), "set": prev.get("set", {}), "launch": launch,
                            "launcher": "%s-%s" % (ctx["prefix"], LAUNCH[cid]) if launch else None,
                            "files": sorted(writes), "backups": backups, "orig_backups": orig, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        save_state(st)
    return {"client": cid, **identity, "files": sorted(writes), "changes": [x.replace(ctx["key"], _mask(ctx["key"])) for x in desc],
            "launcher": st["links"][cid]["launcher"], "backups": backups}


def disconnect(cid):
    with _lock:
        st = load_state()
        rec = st["links"].get(cid)
        if not rec:
            return {"client": cid, "files": [], "changes": ["本来就没接入"]}
        if rec.get("mode") == "swap":
            return _disconnect_swap(cid, rec)
        writes, desc, _, _, deletes = APPLY[cid](None, False, rec)
        links = dict(st["links"]); links.pop(cid)
        pw, _ = _ps_writes(links, rec["prefix"])
        writes.update(pw)
        if rec.get("launch"):
            desc.append("删掉启动命令 %s-%s" % (rec["prefix"], LAUNCH[cid]))
        backups = _commit(writes)
        for path in deletes:
            if os.path.exists(path):
                os.remove(path)
        st["links"].pop(cid)
        save_state(st)
    return {"client": cid, "files": sorted(writes) + deletes, "changes": desc, "backups": backups}
