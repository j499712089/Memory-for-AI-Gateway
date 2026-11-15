"""一键接入回归（CC-Switch 式全局写入）：在临时用户目录里放一套仿真的客户端配置，逐个接入 / 换模型 / 断开，核对写进去的内容和还原情况。

不碰真实的用户目录和网关库：MG_CLIENT_HOME / MG_CLIENT_STATE 都指到临时目录。
用法：python tests\\verify_client_connect.py
"""
import json
import os
import shutil
import sys
import tempfile
import tomllib

import yaml

T = tempfile.mkdtemp(prefix="mg-client-")
os.environ["MG_CLIENT_HOME"] = T
os.environ["MG_CLIENT_STATE"] = os.path.join(T, "state", "client_links.json")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "proxy"))
import client_connect as cc  # noqa: E402

FAIL = []


def ok(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAIL.append(msg)


def w(rel, text):
    p = os.path.join(T, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def r(rel):
    with open(os.path.join(T, *rel.split("/")), encoding="utf-8") as f:
        return f.read()


# ---------- 仿真配置（结构照本机真实文件，密钥全是假的） ----------
CODEX = '''model = "gpt-6.1-sol"
model_reasoning_effort = "high"
model_provider = "fai"

[model_providers.fai]
name = "FoundFutureAPI"
base_url = "https://api.example.cn/v1"
env_key = "FAI_KEY"
wire_api = "responses"

[projects.'d:\\work']
trust_level = "trusted"
'''
KIMI = '''default_model = "kimi-k2"
default_permission_mode = "auto"

[providers.kimi-for-coding]
type = "kimi"
base_url = "https://api.kimi.com/coding/v1"
api_key = "fake-kimi"

[models.kimi-k2]
provider = "kimi-for-coding"
model = "kimi-k2"
max_context_size = 262144
'''
HERMES = "hooks_auto_accept: true\n"
OPENCLAW = {"gateway": {"port": 18789}, "agents": {"defaults": {"models": {"deepseek/deepseek-v4-flash": {"alias": "DeepSeek"}},
            "model": {"primary": "deepseek/deepseek-v4-flash"}}}, "models": {"mode": "replace", "providers": {"deepseek": {
            "api": "openai-completions", "apiKey": "fake", "baseUrl": "https://api.example.cn/v1", "models": [{"id": "deepseek-v4-flash", "name": "deepseek-v4-flash"}]}}}}
CB_MODELS = {"models": [{"id": "gpt-5.6-sol", "name": "gpt-5.6-sol", "vendor": "user", "url": "http://127.0.0.1:8096/codebuddy/default/v1", "apiKey": "fake"}]}
CB_SET = {"model": "deepseek-v4-flash", "permissions": {"defaultMode": "bypassPermissions"}}
WB_MODELS = [{"id": "deepseek-v4-pro", "name": "DeepSeek-V4 Pro", "vendor": "DeepSeek", "url": "https://api.deepseek.com/chat/completions", "apiKey": "fake"}]
WB_SET = {"model": "custom-local:deepseek-v4-pro", "sandbox": {"mode": "x"}}
DSH = '''ui-theme:
  preference: dark
agent-default-model:
  provider: foundai
  model: deepseek-v4-pro
llm-pi-ai:
  providers:
    foundai:
      apiKeyEnv: FOUNDAI_API_KEY
      api: openai-completions
      baseURL: https://api.example.cn/v1
      defaultInput: [ text, image ]
      models:
        - id: deepseek-v4-pro
'''
PROFILE = "# 我自己的 PowerShell 配置\nSet-Alias ll Get-ChildItem\n"

KC, HC = ".kimi-code/config.toml", "AppData/Local/hermes/config.yaml"      # 本机真实位置：Kimi 已迁到 .kimi-code，Hermes 在 %LOCALAPPDATA%
w(".codex/config.toml", CODEX); w(KC, KIMI); w(HC, HERMES)
w(".openclaw/openclaw.json", json.dumps(OPENCLAW, ensure_ascii=False, indent=2))
w(".codebuddy/models.json", json.dumps(CB_MODELS)); w(".codebuddy/settings.json", json.dumps(CB_SET))
w(".workbuddy/models.json", json.dumps(WB_MODELS)); w(".workbuddy/settings.json", json.dumps(WB_SET))
w(".dsh/settings.yaml", DSH); w(".dsh/.credentials.yaml", "FOUNDAI_API_KEY: fake-foundai\n"); os.makedirs(os.path.join(T, ".claude"), exist_ok=True)
w("Documents/PowerShell/Microsoft.PowerShell_profile.ps1", PROFILE); os.makedirs(os.path.join(T, "Documents", "WindowsPowerShell"), exist_ok=True)
ORIG = {k: r(k) for k in (".codex/config.toml", KC, HC, ".openclaw/openclaw.json", ".codebuddy/models.json",
                          ".codebuddy/settings.json", ".workbuddy/models.json", ".workbuddy/settings.json", ".dsh/settings.yaml", ".dsh/.credentials.yaml")}

KEY = "mg-test-key-0123456789abcdef"
MODEL = "gpt-x.1"
ALL = ("claude-code", "codex", "kimi", "hermes", "openclaw", "codebuddy", "workbuddy", "dsh")


def ctx(cid, model=MODEL):
    proto = cc.BY_ID[cid]["protos"][0]
    return {"key": KEY, "model": model, "proto": proto, "base": cc.base_url(cid, proto, "default"), "card": "测试卡",
            "card_id": "card-1", "key_id": "key-1", "channel": "default"}


print("[1] 识别本机客户端")
lst = {c["id"]: c for c in cc.list_clients()["clients"]}
ok(all(lst[c]["installed"] for c in ALL), "8 个客户端都识别为已安装（Kimi 认 .kimi-code、Hermes 认 %LOCALAPPDATA%/hermes）")
ok(not lst["gemini"]["supported"] and lst["gemini"]["why"], "Gemini CLI 标为不支持并给出原因")
ok(all(lst[c]["global"] for c in ALL if c != "claude-code") and not lst["claude-code"]["global"] and "mg-claude" in lst["claude-code"]["how"],
   "除了 Claude Code 都是全局写入；Claude Code 只加 mg-claude 启动命令")

print("[2] 预览不写文件、不露 Key")
pv = cc.plan("codex", ctx("codex"))
ok(r(".codex/config.toml") == CODEX, "预览后 config.toml 没变")
ok(all(KEY not in x for x in pv["changes"]) and pv["launcher"] is None, "预览说明里 Key 已打码，Codex 不需要启动命令")

ok((pv["card_id"], pv["card"], pv["key_id"], pv["key_action"]) == ("card-1", "测试卡", "key-1", "reuse"), "预览明确返回所选卡和复用 Key 标识")
pending = ctx("codex")
pending["key_id"] = None
pending["key"] = "<将生成的专用 Key>"
pending_pv = cc.plan("codex", pending)
ok(pending_pv["key_id"] is None and pending_pv["key_action"] == "create", "未准备 Key 的预览明确标记待生成")
ok("prefix" not in pending and "default" not in pending, "预览不修改调用者上下文")


def snapshot():
    # Only walk fakehome; include backups/state to prove rejection has no side effects.
    result = {}
    for root, _, files in os.walk(T):
        for name in files:
            path = os.path.join(root, name)
            with open(path, "rb") as f:
                result[os.path.relpath(path, T)] = f.read()
    return result


print("[2a] 身份前置校验（失败不写配置、不建状态或备份）")
for operation in (cc.plan, cc.connect):
    for field in ("card_id", "card", "key") + (("key_id",) if operation is cc.connect else ()):
        for value in (None, "", "   ", 42):
            invalid = ctx("codex")
            invalid[field] = value
            before = snapshot()
            try:
                operation("codex", invalid)
            except ValueError:
                rejected = True
            else:
                rejected = False
            ok(rejected and snapshot() == before, "%s 拒绝无效 %s (%s)，fakehome 完全不变" % (operation.__name__, field, type(value).__name__))

for value in ("", "   ", 42):
    invalid = ctx("codex")
    invalid["key_id"] = value
    before = snapshot()
    try:
        cc.plan("codex", invalid)
    except ValueError:
        rejected = True
    else:
        rejected = False
    ok(rejected and snapshot() == before, "plan 拒绝无效 key_id (%s)，fakehome 完全不变" % type(value).__name__)

print("[3] 逐个接入（选好模型 = 全局切到网关）")
for cid in ALL:
    res = cc.connect(cid, ctx(cid))
    ok(res["files"] and KEY not in json.dumps(res, ensure_ascii=False), "%s：写了 %d 个文件，整个返回不露 Key" % (cid, len(res["files"])))
    ok((res["card_id"], res["card"], res["key_id"], res["key_action"]) == ("card-1", "测试卡", "key-1", "bound"), "%s：接入返回明确绑定身份卡和 Key 标识" % cid)
links = {c["id"]: c["link"] for c in cc.list_clients()["clients"]}
ok(all((links[c]["card_id"], links[c]["card"], links[c]["key_id"]) == ("card-1", "测试卡", "key-1") for c in ALL), "列出客户端显示每个已绑定卡/Key，与接入返回一致")
ok(KEY not in json.dumps(cc.list_clients(), ensure_ascii=False) and KEY not in json.dumps(cc.load_state(), ensure_ascii=False), "客户端列表和接入状态不保存/返回原始 Key")
c = tomllib.loads(r(".codex/config.toml"))
ok(c["model_providers"]["memory-gateway"]["base_url"] == "http://127.0.0.1:8200/v1" and c["model_providers"]["memory-gateway"]["experimental_bearer_token"] == KEY,
   "Codex：memory-gateway 提供方指向 8200 统一入口，带 Key")
ok(c["model_provider"] == "memory-gateway" and c["model"] == MODEL and "profiles" not in c, "Codex：顶层 model_provider / model 直接改（不加 profile、不加别名）")
ok(c["model_providers"]["fai"]["base_url"] == "https://api.example.cn/v1" and c["model_reasoning_effort"] == "high", "Codex：原有提供方和其他配置原样保留")
k = tomllib.loads(r(KC))
ok(k["providers"]["memory-gateway"]["type"] == "openai_legacy" and k["models"]["memory-gateway/" + MODEL]["model"] == MODEL, "Kimi：提供方 + 模型 memory-gateway/<模型>（Kimi 自己的命名规矩）")
ok(k["default_model"] == "memory-gateway/" + MODEL and "kimi-k2" in k["models"], "Kimi：default_model 改成它，原模型保留")
h = yaml.safe_load(r(HC))
ok(h["model"]["provider"] == "custom" and h["model"]["default"] == MODEL and h["model"]["base_url"] == "http://127.0.0.1:8200/v1" and h["hooks_auto_accept"] is True
   and "model_aliases" not in h, "Hermes：model 段改成走网关，不加别名，其他配置保留")
o = json.loads(r(".openclaw/openclaw.json"))
ok(o["models"]["providers"]["memory-gateway"]["models"][0] == {"id": MODEL, "name": MODEL} and o["agents"]["defaults"]["model"]["primary"] == "memory-gateway/" + MODEL
   and "deepseek" in o["models"]["providers"], "OpenClaw：提供方 + 默认模型，模型名就是 ID，原提供方保留")
cb = json.loads(r(".codebuddy/models.json"))["models"]
ok(any(m["id"] == MODEL and m["name"] == MODEL and m["url"].startswith(cc.ENTRY + "/") for m in cb) and len(cb) == 2
   and json.loads(r(".codebuddy/settings.json"))["model"] == MODEL, "CodeBuddy：加一条 id = 模型 ID，默认模型改成它")
wb = json.loads(r(".workbuddy/models.json"))
ok(isinstance(wb, list) and any(m["id"] == MODEL and m["name"] == MODEL for m in wb) and json.loads(r(".workbuddy/settings.json"))["model"] == "custom-local:" + MODEL,
   "WorkBuddy：数组格式保持，默认模型 = custom-local:<模型 ID>")
d = yaml.safe_load(r(".dsh/settings.yaml")); cred = yaml.safe_load(r(".dsh/.credentials.yaml"))
ok(d["llm-pi-ai"]["providers"]["memory-gateway"]["baseURL"] == "http://127.0.0.1:8200/v1" and d["agent-default-model"] == {"provider": "memory-gateway", "model": MODEL}
   and "foundai" in d["llm-pi-ai"]["providers"], "DeepSeek Harness：提供方走 8200 统一入口，默认模型改成它，原提供方保留")
ok(cred.get(cc.DSH_ENV) == KEY and cred.get("FOUNDAI_API_KEY") == "fake-foundai", "DeepSeek Harness：Key 写进 .credentials.yaml，原有的 Key 不动")
cl = json.loads(r(".memory-gateway/clients/mg-claude-code.settings.json"))
ok(cl["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8200" and cl["env"]["ANTHROPIC_AUTH_TOKEN"] == KEY and not os.path.exists(os.path.join(T, ".claude", "settings.json")),
   "Claude Code：单独的设置文件，不碰 ~/.claude/settings.json")
ps = r("Documents/PowerShell/Microsoft.PowerShell_profile.ps1")
ok("function global:mg-claude " in ps and "mg-codex" not in ps and ps.startswith(PROFILE.rstrip("\n")), "PowerShell：只有 mg-claude 一个启动命令，原有内容保留")
ok(any(f.startswith("config.toml.mg-backup-") for f in os.listdir(os.path.join(T, ".codex"))), "改之前留了备份")

print("[4] 换模型：直接切过去，不叠加；同 ID 的模型先换成走网关的，断开时原样还原")
cc.connect("codex", ctx("codex", "gpt-y.2"))
c2 = tomllib.loads(r(".codex/config.toml"))
ok(c2["model"] == "gpt-y.2" and r(".codex/config.toml").count("[model_providers.memory-gateway]") == 1, "Codex 换模型：只剩一份提供方，默认模型跟着换")
cc.disconnect("codex")
ok(tomllib.loads(r(".codex/config.toml")) == tomllib.loads(CODEX), "换过模型再断开：Codex 回到最初的样子（默认是 fai / gpt-6.1-sol）")
cc.connect("workbuddy", ctx("workbuddy", "deepseek-v4-pro"))
wb = json.loads(r(".workbuddy/models.json"))
ok(len(wb) == 1 and wb[0]["id"] == "deepseek-v4-pro" and wb[0]["url"].startswith(cc.ENTRY + "/") and wb[0]["apiKey"] == KEY, "WorkBuddy 同 ID 的那条换成走网关的（没有多出一条重名模型）")
cc.disconnect("workbuddy")
ok(json.loads(r(".workbuddy/models.json")) == WB_MODELS and json.loads(r(".workbuddy/settings.json")) == WB_SET, "WorkBuddy 断开：原来的 deepseek-v4-pro 和默认模型原样回来")
ok(not hasattr(cc, "strip_alias") and not hasattr(cc, "PREFIX_RE"), "没有前缀 / 别名机制了，代理不改写模型名")

print("[4a] 换卡 / Key：按显式上下文绑定，不串用其他客户端身份")
other = ctx("codex", "gpt-z.3")
other.update(card_id="card-2", card="另一张卡", key_id="key-2", key="mg-other-fake-key-0123456789")
cc.connect("codex", ctx("codex"))
changed = cc.connect("codex", other)
linked = {c["id"]: c["link"] for c in cc.list_clients()["clients"]}
cd = tomllib.loads(r(".codex/config.toml"))
ok((changed["card_id"], changed["card"], changed["key_id"]) == ("card-2", "另一张卡", "key-2")
   and linked["codex"]["key_id"] == "key-2" and linked["codex"]["card_id"] == "card-2", "Codex 换卡后返回和持久状态都是新绑定")
ok(cd["model_providers"]["memory-gateway"]["experimental_bearer_token"] == other["key"] and KEY not in r(".codex/config.toml"), "Codex 换卡写入新 Key，不残留上一张卡的 Key")
ok(linked["kimi"]["card_id"] == "card-1" and linked["kimi"]["key_id"] == "key-1", "换卡不影响其他客户端绑定")
ok(other["key"] not in json.dumps(changed, ensure_ascii=False) and other["key"] not in json.dumps(cc.load_state(), ensure_ascii=False), "换卡返回和状态不泄露新 Key")
cc.disconnect("codex")
linked = {c["id"]: c["link"] for c in cc.list_clients()["clients"]}
ok(linked["codex"] is None and linked["kimi"]["card_id"] == "card-1", "断开清除该客户端绑定，其他客户端不受影响")
ok(tomllib.loads(r(".codex/config.toml")) == tomllib.loads(CODEX), "多次换卡后断开仍还原最初默认提供方和模型")

print("[5] 全部断开：只删加的，默认改回去")
for cid in ALL:
    cc.disconnect(cid)
same = lambda rel, load: load(r(rel)) == load(ORIG[rel])
ok(same(".codex/config.toml", tomllib.loads) and same(KC, tomllib.loads), "Codex / Kimi 配置和原来一模一样（解析后比较）")
ok(same(HC, yaml.safe_load) and same(".dsh/settings.yaml", yaml.safe_load) and same(".dsh/.credentials.yaml", yaml.safe_load), "Hermes / DeepSeek Harness（含 .credentials.yaml）还原")
ok(all(same(x, json.loads) for x in (".openclaw/openclaw.json", ".codebuddy/models.json", ".codebuddy/settings.json", ".workbuddy/models.json", ".workbuddy/settings.json")),
   "OpenClaw / CodeBuddy / WorkBuddy 配置还原")
ok(not os.path.exists(os.path.join(T, ".memory-gateway", "clients", "mg-claude-code.settings.json")), "Claude Code 的单独设置文件删掉了")
ps = r("Documents/PowerShell/Microsoft.PowerShell_profile.ps1")
ok("memory-gateway" not in ps and ps.strip() == PROFILE.strip(), "PowerShell 配置只剩原来的内容")
ok(cc.load_state()["links"] == {}, "接入记录清空")

print('[6] 现代 DSH 配置保护')
modern = os.path.join(T, '.dsh', 'profiles', 'desktop', 'cordis.patch.yml')
os.makedirs(os.path.dirname(modern), exist_ok=True)
with open(modern, 'w', encoding='utf-8') as f:
    f.write('plugins: []\n')
modern_before = snapshot()
modern_client = next(c for c in cc.list_clients()['clients'] if c['id'] == 'dsh')
ok(not modern_client['supported'] and '现代 DSH' in modern_client['why'], '现代profile显示不支持，不误报旧适配器可用')
for action in (cc.plan, cc.connect):
    try:
        action('dsh', ctx('dsh'))
        ok(False, '现代 DSH 应拒绝旧配置写入')
    except ValueError as e:
        ok('现代 DSH' in str(e), '现代 DSH 写入前明确拒绝')
ok(snapshot() == modern_before, '现代 DSH 拒绝后所有配置保持不变')

shutil.rmtree(T, ignore_errors=True)
print("\n%s：%d 项不通过" % ("失败" if FAIL else "全部通过", len(FAIL)))
sys.exit(1 if FAIL else 0)
