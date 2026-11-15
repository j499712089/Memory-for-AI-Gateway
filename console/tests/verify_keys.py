"""端到端验证：API Key 明文持久可复制 + 绑定身份卡可改可存。"""
import json
import re
import urllib.request

PROXY = "http://127.0.0.1:8200"
TEAM = "team-default-001"

txt = open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt", encoding="utf-8", errors="ignore").read()
KEY = re.search(r"gw_bootstrap_\w+", txt).group(0)


def call(method, path, body=None):
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(PROXY + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + KEY)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "ignore")


def keys():
    _, d = call("GET", "/api/api-keys?team_id=" + TEAM)
    if isinstance(d, list):
        return d
    d = d or {}
    return d.get("api_keys") or d.get("keys") or []


def find(kid):
    return next((k for k in keys() if k.get("id") == kid), None)


ok = True

_, cards = call("GET", "/api/teams/%s/identity-cards" % TEAM)
cards = cards if isinstance(cards, list) else ((cards or {}).get("identity_cards") or (cards or {}).get("cards") or [])
card = cards[0] if cards else None
print("[0] 身份卡: %s" % (card.get("name") if card else "无"))

st, made = call("POST", "/api/api-keys", {"team_id": TEAM, "name": "回读验证令牌"})
kid = (made or {}).get("id", "")
print("[1] 生成: HTTP %s  id=%s" % (st, kid[:8]))
ok &= st in (200, 201) and bool(kid)

row = find(kid)
# 列表不再返回明文（proxy-4fix）：改走单把揭示接口；输出只打印长度，不打印明文
_, rv = call("POST", "/api/api-keys/%s/reveal" % kid)
plain = (rv or {}).get("key", "") if isinstance(rv, dict) else ""
print("[2] 揭示接口取明文: %s" % ("已取到（长度 %d）" % len(plain) if plain else "(空)"))
print("    刷新后仍可复制: %s" % ("YES" if plain.startswith("gw_") else "NO <-- 失败"))
ok &= plain.startswith("gw_")

if card:
    st, _ = call("PATCH", "/api/api-keys/" + kid, {"identity_card_id": card["id"]})
    row = find(kid)
    got = (row or {}).get("identity_card_id", "")
    name = (row or {}).get("identity_card_name", "")
    print("[3] 换绑: HTTP %s  回读=%s (%s)" % (st, got[:16], name or "无名"))
    ok &= st == 200 and got == card["id"]

    st, _ = call("PATCH", "/api/api-keys/" + kid, {"identity_card_id": ""})
    cleared = (find(kid) or {}).get("identity_card_id", "")
    print("[4] 解绑: HTTP %s  回读=%s" % (st, cleared or "(空)"))
    ok &= st == 200 and not cleared

st, _ = call("PATCH", "/api/api-keys/" + kid, {"name": "改名后的令牌"})
print("[5] 改名: HTTP %s  回读=%s" % (st, (find(kid) or {}).get("name")))
ok &= st == 200 and (find(kid) or {}).get("name") == "改名后的令牌"

st, _ = call("DELETE", "/api/api-keys/" + kid)
print("[6] 删除: HTTP %s  列表中已消失: %s" % (st, find(kid) is None))
ok &= st in (200, 204) and find(kid) is None


# 看板自己在用的引导密钥：列表里标成受保护，删除 / 停用 / 吊销都被代理拦下，拦完仍然能用
boot = next((k for k in keys() if k.get("protected")), None)
print("[7] 引导密钥标为受保护: %s" % ((boot or {}).get("id") or "NO <-- 失败"))
ok &= bool(boot)
if boot:
    bid = boot["id"]
    tries = [("DELETE", "/api/api-keys/" + bid, None), ("PATCH", "/api/api-keys/" + bid, {"enabled": False}),
             ("PUT", "/api/api-keys/" + bid, {"scopes": ["gateway"]}), ("POST", "/api/api-keys/" + bid + "/revoke", {})]
    for method, path, body in tries:
        st, _ = call(method, path, body)
        print("    %s %s -> HTTP %s" % (method, path.replace(bid, "<boot>"), st))
        ok &= st == 403
        if st != 403:   # 护栏失效时别把自己锁在外面：直接在库里恢复
            import sqlite3
            con = sqlite3.connect(r"F:\memory_plus\.runtime\memory-gateway.db", timeout=10)
            con.execute("UPDATE api_keys SET enabled = 1, revoked_at = NULL WHERE id = ?", (bid,))
            con.commit(); con.close()
    st, _ = call("GET", "/api/teams")
    print("[8] 拦截后引导密钥仍可用: HTTP %s" % st)
    ok &= st == 200

print("\n结论: %s" % ("全部通过" if ok else "存在失败项"))
