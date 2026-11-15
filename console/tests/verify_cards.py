# -*- coding: utf-8 -*-
"""记忆卡片 / 3D 记忆宇宙回归：宇宙数据结构、新建、改写自动卡片（转为用户卡片）、恢复原版、
重要度/收藏不触发转换、手动连线、删除与撤销、增量提炼不覆盖用户卡片与屏蔽名单、参数校验。

用法：先启动 gateway.exe 与 gateway-proxy.py，再 python verify_cards.py
只动自己新建的卡片；对真实自动卡片的改写最后都会「恢复原版」。结束时清掉本脚本留下的回收记录。
"""
import json
import re
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8200"
KEY = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                encoding="utf-8", errors="ignore").read()).group(0)   # 引导 Key 不写进代码库
TRASH = r"F:\memory_plus\.runtime\vector\card_trash.json"
failures = []


def call(method, path, body=None, key=KEY):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if key:
        req.add_header("Authorization", "Bearer " + key)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw}


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("OK " if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name)


def uni():
    s, u = call("GET", "/api/memory/universe")
    return {c["id"]: c for c in u.get("cards", [])}, u


def main():
    s, _ = call("GET", "/api/memory/universe", key=None)
    check("宇宙接口需鉴权", s == 401, "HTTP %s" % s)
    s, _ = call("POST", "/api/memory/cards", {"title": "x", "content": "y"}, key=None)
    check("卡片写接口需鉴权", s == 401, "HTTP %s" % s)

    cards, u = uni()
    ids = set(cards)
    check("宇宙有卡片与连线", cards and u["links"], "卡片 %d / 连线 %d" % (len(cards), len(u["links"])))
    check("连线两端都存在", all(l["a"] in ids and l["b"] in ids for l in u["links"]))
    linked = {x for l in u["links"] for x in (l["a"], l["b"])}
    check("没有孤星", ids <= linked, "孤星 %d" % len(ids - linked))
    auto = next(c for c in cards.values() if not c["edited"])
    trash_before = {t["trash_id"] for t in json.load(open(TRASH, encoding="utf-8"))} if os.path.exists(TRASH) else set()
    edited_before = {i for i, c in uni()[0].items() if c["edited"]}   # 手工建的卡片本来就算「编辑过」，只比较本次新增的

    made, detached = [], None
    try:
        for bad, why in (({"title": "", "content": "x"}, "空标题"), ({"title": "x", "content": ""}, "空内容"),
                         ({"title": "x", "content": "y", "kind": "bogus"}, "未知类型"),
                         ({"title": "x" * 61, "content": "y"}, "标题过长")):
            s, _ = call("POST", "/api/memory/cards", bad)
            check("新建校验：" + why, s == 400, "HTTP %s" % s)

        s, r = call("POST", "/api/memory/cards", {"title": "回归测试：worker 租约", "kind": "lesson",
                                                   "content": "worker 领取任务后写 lease_until，30 秒租约过期会被回收。",
                                                   "keywords": ["回归", "租约"]})
        made.append(r.get("id"))
        cards, u = uni()
        c = cards.get(r.get("id"), {})
        check("新建卡片", s == 201 and c.get("edited") and c.get("kind") == "lesson", str(r))
        nb = [l for l in u["links"] if r.get("id") in (l["a"], l["b"]) and l["kind"] == "semantic"]
        check("新卡片自动和相关记忆连线", len(nb) >= 1, "语义连线 %d" % len(nb))
        s, rr = call("GET", "/api/memory/rag?q=" + urllib.request.quote("租约过期回收") + "&k=5")
        check("新卡片立即可被语义检索", any(x["id"] == r.get("id") for x in rr.get("results", [])))

        s, r2 = call("PATCH", "/api/memory/cards/" + auto["id"], {"importance": 3, "pinned": True})
        cards, _ = uni()
        check("重要度/收藏不触发转换", s == 200 and not r2.get("detached") and cards[auto["id"]]["importance"] == 3
              and cards[auto["id"]]["pinned"], str(r2))
        call("PATCH", "/api/memory/cards/" + auto["id"], {"importance": 0, "pinned": False})

        s, r3 = call("PATCH", "/api/memory/cards/" + auto["id"], {"content": auto["content"] + "（回归测试改写）"})
        detached = r3.get("id")
        cards, _ = uni()
        check("改写自动卡片 → 转为用户卡片", s == 200 and r3.get("detached") and detached in cards
              and auto["id"] not in cards and cards[detached]["revertible"]
              and cards[detached]["source_id"] == auto["source_id"], str(r3))

        before = len(cards)
        s, _ = call("POST", "/api/memory/vector/build", {"mode": "rule"})
        for _ in range(60):
            time.sleep(1)
            s, st = call("GET", "/api/memory/vector/status")
            if not st["librarian"]["running"]:
                break
        cards, _ = uni()
        lr = st["librarian"]["last_run"] or {}
        check("重新提炼不覆盖用户卡片，也不复活被改写的原卡片",
              detached in cards and auto["id"] not in cards and made[0] in cards)
        check("被改写的原文不会被重复提炼（不多出重复卡片）",
              len(cards) == before and lr.get("changed") == 0, "前 %d / 后 %d，改动 %s" % (before, len(cards), lr.get("changed")))

        s, r4 = call("POST", "/api/memory/cards/" + detached + "/revert")
        cards, _ = uni()
        check("恢复自动提炼原版", s == 200 and r4.get("id") == auto["id"] and auto["id"] in cards
              and detached not in cards and cards[auto["id"]]["content"] == auto["content"], str(r4))
        detached = None
        s, _ = call("POST", "/api/memory/cards/" + made[0] + "/revert")
        check("非改写卡片不能恢复原版", s == 400, "HTTP %s" % s)

        s, lk = call("POST", "/api/memory/cards/links", {"a": made[0], "b": auto["id"], "label": "回归"})
        s2, _ = call("POST", "/api/memory/cards/links", {"a": auto["id"], "b": made[0]})
        _, u = uni()
        check("手动连线", s == 201 and any(l.get("id") == lk.get("id") and l["kind"] == "manual" for l in u["links"]))
        check("重复连线 409", s2 == 409, "HTTP %s" % s2)
        s, _ = call("DELETE", "/api/memory/cards/links/" + lk.get("id", "x"))
        check("删除连线", s == 200, "HTTP %s" % s)

        s, d = call("DELETE", "/api/memory/cards/" + made[0])
        cards, _ = uni()
        check("删除卡片", s == 200 and made[0] not in cards, str(d))
        s, rs = call("POST", "/api/memory/cards/restore", {"trash_id": d.get("trash_id")})
        cards, _ = uni()
        check("撤销删除", s == 200 and rs.get("id") == made[0] and made[0] in cards, str(rs))
        s, _ = call("PATCH", "/api/memory/cards/nope", {"title": "x"})
        check("改不存在的卡片 404", s == 404, "HTTP %s" % s)
    finally:
        if detached:
            call("POST", "/api/memory/cards/" + detached + "/revert")
        for cid in made:
            if cid:
                call("DELETE", "/api/memory/cards/" + cid)
        # 清掉本次测试留下的回收记录（只删本脚本运行期间新增的）
        if os.path.exists(TRASH):
            t = json.load(open(TRASH, encoding="utf-8"))
            json.dump([x for x in t if x["trash_id"] in trash_before], open(TRASH, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
        cards, _ = uni()
        check("清理后卡片恢复原样", {i for i, c in cards.items() if c["edited"]} <= edited_before and auto["id"] in cards,
              "共 %d 张" % len(cards))

    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (len(failures), ", ".join(failures))))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main() or (1 if failures else 0))
