# -*- coding: utf-8 -*-
"""团队管理回归：编辑 / 删除（记忆进回收站或转公共）/ 合并 / 恢复，默认团队受保护。

覆盖：
- PUT /api/identity-admin/teams/<id>（改名、描述）
- GET /api/identity-admin/teams/<id>/impact（身份卡、卡片记忆、团队公共记忆计数）
- 默认团队不能删除、不能作为来源合并
- 合并 A→B：身份卡挪到 B、A 归档、A 的团队公共记忆算 B 的；恢复后全部回到 A
- 删除 A（public）：身份卡归档、卡片记忆转公共、团队公共记忆转全局公共；恢复后复原
- 删除 A（trash）：记忆进回收站；恢复后回来

用法：服务在运行时 python verify_teams.py
自己建两个「回归测试」团队，结束时归档（网关没有硬删接口，也不该硬删）。
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8200"
KEY = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                encoding="utf-8", errors="ignore").read()).group(0)   # 引导 Key 不写进代码库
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
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("OK " if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name)


def make(body):
    """向量模型还在加载（503）或记忆管理员在提炼（409）时等一会儿再建。"""
    for _ in range(60):
        s, r = call("POST", "/api/memory/cards", body)
        if s not in (503, 409):
            return s, r
        time.sleep(5)
    return s, r


def card(cid):
    return call("GET", "/api/memory/cards/" + cid)[1]


def team_status(tid):
    s, r = call("GET", "/api/identity-admin/teams/%s/impact" % tid)
    return r["team"]["status"] if s == 200 else None


def ident(cid):
    return call("GET", "/api/identity-cards/" + cid)[1]


def main():
    tag = str(int(time.time()))[-6:]
    s, ta = call("POST", "/api/teams", {"name": "回归测试团队A" + tag, "slug": "regress-a-" + tag})
    s2, tb = call("POST", "/api/teams", {"name": "回归测试团队B" + tag, "slug": "regress-b-" + tag})
    check("建两个测试团队", s in (200, 201) and s2 in (200, 201), "%s %s" % (s, s2))
    A, B = ta["id"], tb["id"]
    s, a1 = call("POST", "/api/teams/%s/identity-cards" % A,
                 {"name": "回归卡A1", "role": "测试", "allowed_tools": [], "visibility": "team"})
    check("A 下建身份卡", s in (200, 201), str(s))
    a1 = a1["id"]
    s, priv = make({"title": "回归团队私有" + tag, "content": "只属于 A1 的记忆",
                                                  "kind": "fact", "owner": a1})
    s2, pub = make({"title": "回归团队公共" + tag, "content": "A 团队公共记忆",
                                                  "kind": "fact", "team": A})
    check("建私有 / 团队公共记忆", s in (200, 201) and s2 in (200, 201), "%s %s" % (s, s2))
    priv, pub = priv["id"], pub["id"]
    check("团队公共记忆归 A", card(pub).get("team_id") == A and not card(pub).get("owner"))

    # 编辑
    s, r = call("PUT", "/api/identity-admin/teams/" + A, {"description": "回归描述"})
    check("编辑团队描述", s == 200 and r.get("description") == "回归描述", str(s))
    s, _ = call("PUT", "/api/identity-admin/teams/" + A, {"name": " "})
    check("空团队名被拒", s == 400, str(s))
    s, _ = call("PUT", "/api/identity-admin/teams/" + A, {"name": "x"}, key=None)
    check("无 Key 被拒", s == 401, str(s))

    # 盘点
    s, imp = call("GET", "/api/identity-admin/teams/%s/impact" % A)
    check("盘点计数", s == 200 and len(imp["cards"]) == 1 and imp["card_memories"] == 1
          and imp["team_memories"] == 1, json.dumps({k: imp.get(k) for k in ("card_memories", "team_memories")}))

    # 默认团队保护
    s, _ = call("POST", "/api/identity-admin/teams/delete", {"team_id": "team-default-001"})
    check("默认团队不能删", s == 409, str(s))
    s, _ = call("POST", "/api/identity-admin/teams/merge/plan", {"source": "team-default-001", "target": A})
    check("默认团队不能被合并走", s == 409, str(s))

    # 合并 A → B
    s, plan = call("POST", "/api/identity-admin/teams/merge/plan", {"source": A, "target": B})
    check("合并预览", s == 200 and len(plan["cards"]) == 1 and plan["team_memories"] == 1, str(s))
    s, m = call("POST", "/api/identity-admin/teams/merge", {"source": A, "target": B})
    check("合并执行", s == 200 and m["stats"]["cards"] == 1, str(m)[:200])
    check("身份卡挪到 B", ident(a1).get("team_id") == B)
    check("A 已归档", team_status(A) == "archived")
    check("团队公共记忆算 B 的", card(pub).get("team_name") == tb["name"], str(card(pub).get("team_name")))
    s, imp_b = call("GET", "/api/identity-admin/teams/%s/impact" % B)
    check("B 的盘点包含合并来的", imp_b["team_memories"] == 1 and len(imp_b["cards"]) == 1)
    s, _ = call("POST", "/api/identity-admin/teams/restore", {"rid": m["rid"]})
    check("恢复合并", s == 200, str(s))
    check("身份卡回到 A", ident(a1).get("team_id") == A and team_status(A) == "active")
    check("团队公共记忆回到 A", card(pub).get("team_name") == ta["name"])
    s, _ = call("POST", "/api/identity-admin/teams/restore", {"rid": m["rid"]})
    check("重复恢复被拒", s == 409, str(s))

    # 删除 A（转公共）
    s, d = call("POST", "/api/identity-admin/teams/delete", {"team_id": A, "memories": "public"})
    check("删除团队（转公共）", s == 200 and d["cards"] == 1, str(d)[:200])
    check("身份卡归档", ident(a1).get("status") == "archived")
    check("私有记忆转公共", not card(priv).get("owner"), str(card(priv).get("owner")))
    check("团队公共记忆转全局公共", card(pub).get("team_name") is None, str(card(pub).get("team_name")))
    s, _ = call("POST", "/api/identity-admin/teams/delete", {"team_id": A})
    check("重复删除被拒", s == 409, str(s))
    s, _ = call("POST", "/api/identity-admin/teams/restore", {"rid": d["rid"]})
    check("恢复删除", s == 200, str(s))
    check("身份卡与记忆复原", ident(a1).get("status") == "active" and card(priv).get("owner") == a1
          and card(pub).get("team_name") == ta["name"])

    # 删除 A（回收站）
    s, d = call("POST", "/api/identity-admin/teams/delete", {"team_id": A, "memories": "trash"})
    check("删除团队（回收站）", s == 200, str(s))
    check("记忆进回收站", call("GET", "/api/memory/cards/" + priv)[0] == 404
          and call("GET", "/api/memory/cards/" + pub)[0] == 404)
    s, _ = call("POST", "/api/identity-admin/teams/restore", {"rid": d["rid"]})
    check("从回收站恢复", s == 200 and card(priv).get("owner") == a1 and card(pub).get("id") == pub, str(s))

    # 收尾：两个测试团队连记忆归档进回收站
    for tid in (A, B):
        for _ in range(30):                     # 后台重建原话索引时会短暂 409，等一下再收尾
            s, r = call("POST", "/api/identity-admin/teams/delete", {"team_id": tid, "memories": "trash"})
            if s != 409 or "已经删除" in str(r):
                break
            time.sleep(3)
        check("收尾归档测试团队", s == 200 or "已经删除" in str(r), "%s %s" % (s, str(r)[:120]))
    print("\n%d failure(s)" % len(failures))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
