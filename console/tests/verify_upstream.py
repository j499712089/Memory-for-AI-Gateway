"""验证上游通道可写：拉模型列表 → 新建 → 改配置/换密钥 → 删除。"""
import json
import re
import urllib.error
import urllib.request

PROXY = "http://127.0.0.1:8200"
TEAM = "team-default-001"

_boot = open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
             encoding="utf-8", errors="ignore").read()
KEY = re.search(r"gw_bootstrap_\w+", _boot).group(0)


def call(method, path, body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body else None
    req = urllib.request.Request(PROXY + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + KEY)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw


def channels():
    _, d = call("GET", "/api/upstream-channels")
    return (d or {}).get("channels", [])


def find(cid):
    return next((c for c in channels() if c.get("id") == cid), None)


ok = True

# 复用现有通道的 base_url + 已存密钥来探测模型列表
seed = next((c for c in channels()
             if c.get("has_key") and c.get("base_url", "").startswith("https://")), None)
print("[0] 探测样本: %s (%s)" % (seed.get("name") if seed else "无",
                                seed.get("base_url") if seed else "-"))

if seed:
    st, d = call("POST", "/api/upstream-channels/fetch-models",
                 {"channel_id": seed["id"]})
    got = (d or {}).get("ok")
    models = (d or {}).get("models", [])
    print("[1] 拉模型: HTTP %s  ok=%s  数量=%d" % (st, got, len(models)))
    if models:
        print("    样例: %s" % ", ".join(models[:5]))
    else:
        print("    上游回报: %s" % (d or {}).get("message"))
    ok &= st == 200

    # 新建通道（密钥随请求一次性传入，落盘后库里只留 ref）
    st, made = call("POST", "/api/upstream-channels", {
        "team_id": TEAM, "name": "面板写入验证",
        "protocol": "chat_completions",
        "base_url": seed["base_url"],
        "model": models[0] if models else "gpt-4o-mini",
        "api_key": "sk-probe-only-not-real",
        "priority": 99, "enabled": False,
    })
    cid = (made or {}).get("id", "")
    print("[2] 新建: HTTP %s  has_key=%s" % (st, (made or {}).get("has_key")))
    ok &= st == 201 and bool(cid)

    row = find(cid) or {}
    print("[3] 回读: name=%s model=%s enabled=%s has_key=%s" % (
        row.get("name"), row.get("model"), row.get("enabled"), row.get("has_key")))
    ok &= row.get("has_key") is True
    ok &= "api_key" not in row  # 明文绝不能出现在列表响应里

    # 改 base_url + 换密钥
    old_ref = row.get("api_key_ref")
    st, upd = call("PATCH", "/api/upstream-channels/" + cid, {
        "base_url": "https://api.example.com/v1",
        "model": "changed-model",
        "api_key": "sk-rotated-key",
        "enabled": True,
    })
    row2 = find(cid) or {}
    print("[4] 改配置+换密钥: HTTP %s" % st)
    print("    base_url=%s model=%s enabled=%s" % (
        row2.get("base_url"), row2.get("model"), row2.get("enabled")))
    print("    密钥已轮换=%s" % (row2.get("api_key_ref") != old_ref))
    ok &= st == 200 and row2.get("model") == "changed-model"
    ok &= row2.get("api_key_ref") != old_ref

    st, _ = call("DELETE", "/api/upstream-channels/" + cid)
    print("[5] 删除: HTTP %s  列表中已消失=%s" % (st, find(cid) is None))
    ok &= st == 200 and find(cid) is None

print("\n结论: %s" % ("全部通过" if ok else "存在失败项"))
