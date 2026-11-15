"""「只换地址和 Key」模式回归：全部用临时目录里的合成配置（假 Key），不碰用户真实的客户端配置。"""
import importlib.util
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("client_connect_swap", Path(__file__).with_name("client_connect.py"))
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

OLD, NEW = "gw_test_old_key", "gw_test_new_key"

CODEX = '''model = "gpt-6.1-sol"
model_provider = "memory-gateway"

[mcp_servers.pricewatch]
type = "stdio"
command = "python"

[model_providers.fai]
name = "FoundFutureAPI"
base_url = "http://127.0.0.1:3425/v1"
env_key = "keep_me"
wire_api = "responses"

[model_providers.memory-gateway]
name = "Memory Gateway"
base_url = "http://127.0.0.1:8200/v1"
wire_api = "responses"
experimental_bearer_token = "%s"

[mcp_servers.memory-gateway]
url = "http://127.0.0.1:8200/memory-mcp"
http_headers = { Authorization = "Bearer %s" }

[mcp_servers.notion]
url = "http://127.0.0.1:3425/mcp/notion"
''' % (OLD, OLD)

OPENCLAW = {
    "models": {"mode": "replace", "providers": {
        "deepseek": {"api": "openai-completions", "apiKey": OLD, "baseUrl": "http://127.0.0.1:8200/v1", "models": [{"id": "a"}]},
        "kkrich": {"api": "openai-completions", "baseUrl": "http://127.0.0.1:8200/v1", "models": [{"id": "b"}]},
        "elsewhere": {"api": "openai-completions", "apiKey": "keep", "baseUrl": "https://api.example.com/v1", "models": [{"id": "c"}]},
        "gem": {"api": "google-generative-ai", "apiKey": "keep2", "baseUrl": "https://g.example.com", "models": []},
    }}}

BUDDY = [
    {"id": "ds", "name": "DS", "vendor": "DeepSeek", "url": "https://api.deepseek.com/chat/completions", "apiKey": "sk-ds", "supportsToolCall": True},
    {"id": "gw1", "name": "gw1", "vendor": "Custom", "url": "http://127.0.0.1:8200/v1", "apiKey": OLD, "supportsToolCall": True},
    {"id": "nokey", "name": "nokey", "vendor": "Custom", "url": "http://127.0.0.1:8200/v1", "supportsToolCall": True},
]


class SwapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = self.tmp.name
        os.environ["MG_CLIENT_HOME"] = self.home
        os.environ["MG_CLIENT_STATE"] = os.path.join(self.home, "state", "links.json")
        self.addCleanup(os.environ.pop, "MG_CLIENT_HOME", None)
        self.addCleanup(os.environ.pop, "MG_CLIENT_STATE", None)

    def put(self, rel, text):
        p = Path(self.home, *rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def ctx(self, key=NEW):
        return {"card_id": "idc_x", "card": "测试卡", "key_id": "k1", "key": key}

    def test_codex_swap_and_revert(self):
        p = self.put(".codex/config.toml", CODEX)
        plan = cc.swap_plan("codex", self.ctx())
        self.assertEqual(plan["swapped"], 2)
        self.assertEqual(p.read_text(encoding="utf-8"), CODEX, "预览不写文件")
        self.assertNotIn(NEW, json.dumps(plan, ensure_ascii=False), "预览里 Key 要打码")
        r = cc.swap("codex", self.ctx())
        self.assertEqual(r["swapped"], 2)
        new = p.read_text(encoding="utf-8")
        cfg = tomllib.loads(new)
        self.assertEqual(cfg["model_providers"]["memory-gateway"]["experimental_bearer_token"], NEW)
        self.assertEqual(cfg["model_providers"]["memory-gateway"]["base_url"], "http://127.0.0.1:8200/v1")
        self.assertEqual(cfg["mcp_servers"]["memory-gateway"]["http_headers"]["Authorization"], "Bearer " + NEW)
        self.assertEqual(cfg["model_providers"]["fai"]["env_key"], "keep_me", "别的提供方不动")
        self.assertEqual(cfg["model_providers"]["fai"]["base_url"], "http://127.0.0.1:3425/v1")
        self.assertEqual(cfg["mcp_servers"]["notion"]["url"], "http://127.0.0.1:3425/mcp/notion")
        self.assertEqual(cfg["model_provider"], "memory-gateway")
        self.assertNotIn(OLD, new)
        # 再换一次 Key：备份仍指向第一次接入前
        cc.swap("codex", self.ctx("gw_test_third"))
        self.assertIn("gw_test_third", p.read_text(encoding="utf-8"))
        d = cc.disconnect("codex")
        self.assertEqual(d["mode"], "swap")
        self.assertEqual(p.read_text(encoding="utf-8"), CODEX, "断开后改回第一次接入前的样子")
        self.assertEqual(cc.load_state()["links"], {})

    def test_codex_swap_keeps_bom(self):
        """用户的 config.toml 常带 UTF-8 BOM（PowerShell 写的）：能读、能换，写回后 BOM 还在，断开后字节完全一致。"""
        p = Path(self.home, ".codex", "config.toml")
        p.parent.mkdir(parents=True, exist_ok=True)
        orig = b"\xef\xbb\xbf" + CODEX.encode("utf-8")
        p.write_bytes(orig)
        r = cc.swap("codex", self.ctx())
        self.assertEqual(r["swapped"], 2)
        now = p.read_bytes()
        self.assertTrue(now.startswith(b"\xef\xbb\xbf"), "原来带 BOM，写回也要带")
        self.assertEqual(now.count(b"\xef\xbb\xbf"), 1)
        cfg = tomllib.loads(now.decode("utf-8-sig"))
        self.assertEqual(cfg["model_providers"]["memory-gateway"]["experimental_bearer_token"], NEW)
        cc.disconnect("codex")
        self.assertEqual(p.read_bytes(), orig)

    def test_codex_full_connect_refuses_hand_written_table(self):
        self.put(".codex/config.toml", CODEX)
        with self.assertRaises(ValueError):
            cc.plan("codex", dict(self.ctx(), model="m", proto="responses", base="http://127.0.0.1:8200/v1", channel="c"))

    def test_openclaw_scopes(self):
        p = self.put(".openclaw/openclaw.json", json.dumps(OPENCLAW, ensure_ascii=False, indent=2) + "\n")
        cc.swap("openclaw", self.ctx())
        provs = json.loads(p.read_text(encoding="utf-8"))["models"]["providers"]
        self.assertEqual(provs["deepseek"]["apiKey"], NEW)
        self.assertEqual(provs["kkrich"]["apiKey"], NEW, "原来没有 apiKey 的网关提供方也补上")
        self.assertEqual(provs["elsewhere"]["apiKey"], "keep", "scope=gateway 不动别处")
        cc.swap("openclaw", self.ctx(), scope="all")
        provs = json.loads(p.read_text(encoding="utf-8"))["models"]["providers"]
        self.assertEqual(provs["elsewhere"]["baseUrl"], "http://127.0.0.1:8200/v1")
        self.assertEqual(provs["elsewhere"]["apiKey"], NEW)
        self.assertEqual(provs["gem"]["apiKey"], "keep2", "非 OpenAI / Anthropic 协议的提供方不动")
        cc.disconnect("openclaw")
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), OPENCLAW)

    def test_workbuddy_all_models(self):
        p = self.put(".workbuddy/models.json", json.dumps(BUDDY, ensure_ascii=False, indent=2) + "\n")
        r = cc.swap_plan("workbuddy", self.ctx(), scope="gateway")
        self.assertEqual(r["swapped"], 2)
        cc.swap("workbuddy", self.ctx(), scope="all")
        lst = json.loads(p.read_text(encoding="utf-8"))
        self.assertTrue(all(m["url"] == "http://127.0.0.1:8200/v1" and m["apiKey"] == NEW for m in lst))
        self.assertEqual(lst[0]["vendor"], "Custom")
        self.assertEqual(lst[0]["id"], "ds")
        self.assertTrue(lst[0]["supportsToolCall"])
        cc.disconnect("workbuddy")
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), BUDDY)

    def test_no_gateway_entries_is_an_error(self):
        self.put(".workbuddy/models.json", json.dumps(BUDDY[:1]))
        with self.assertRaises(ValueError):
            cc.swap_plan("workbuddy", self.ctx())

    def test_scope_validation(self):
        self.put(".workbuddy/models.json", json.dumps(BUDDY))
        with self.assertRaises(ValueError):
            cc.swap_plan("workbuddy", self.ctx(), scope="x")
        with self.assertRaises(ValueError):
            cc.swap_plan("kimi", self.ctx())


if __name__ == "__main__":
    unittest.main()
