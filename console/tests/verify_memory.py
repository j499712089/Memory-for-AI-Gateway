# -*- coding: utf-8 -*-
"""记忆星图接口最小回归：鉴权 → 统计 → 星图 → 详情 → 搜索 → 记忆星/连线增删改 → 清理。

用法：先启动 gateway.exe 与 gateway-proxy.py，再 python verify_memory.py
测试数据全部在结束时删除；中途失败也会尽量清理。
"""
import json
import re
import sys
import urllib.error
import urllib.parse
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
        with urllib.request.urlopen(req, timeout=60) as r:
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


def main():
    s, _ = call("GET", "/api/memory/stats", key=None)
    check("无令牌被拒", s == 401, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/stats", key="gw_not_a_real_key")
    check("错误令牌被拒", s == 401, "HTTP %s" % s)
    s, _ = call("POST", "/api/upstream-channels", {"name": "x"}, key=None)
    check("通道写接口也需鉴权", s == 401, "HTTP %s" % s)

    s, st = call("GET", "/api/memory/stats")
    check("统计", s == 200 and st.get("turns", 0) > 0,
          "会话=%s 轮次=%s L1=%s L2=%s 待提炼=%s" % (
              st.get("conversations"), st.get("turns"), st.get("l1_notes"),
              st.get("l2_notes"), st.get("pending_refine_jobs")))
    check("14 天趋势", len(st.get("turns_14d") or []) == 14)

    s, g = call("GET", "/api/memory/graph?limit=120")
    nodes = {n["id"]: n for n in g.get("nodes", [])}
    check("星图", s == 200 and len(nodes) > 0,
          "节点=%d 连线=%d" % (len(nodes), len(g.get("links", []))))
    dangling = [l for l in g.get("links", []) if l["source"] not in nodes or l["target"] not in nodes]
    check("连线两端都存在", not dangling, "悬空=%d" % len(dangling))

    conv = next((n for n in nodes.values() if n["type"] == "conv"), None)
    team = next((n for n in nodes.values() if n["type"] == "team"), None)
    l1 = next((n for n in nodes.values() if n["type"] == "l1"), None)
    if not (conv and team and l1):
        check("样本节点齐全", False)
        return

    s, d = call("GET", "/api/memory/node?id=" + urllib.parse.quote(conv["id"]))
    check("会话详情含轮次", s == 200 and d.get("turn_count", 0) >= 1 and d.get("turns"),
          "轮次=%s" % d.get("turn_count"))
    s, d = call("GET", "/api/memory/node?id=" + urllib.parse.quote(l1["id"]))
    check("L1 详情含正文", s == 200 and bool(d.get("body")))
    s, _ = call("GET", "/api/memory/node?id=conv:does-not-exist")
    check("不存在节点 404", s == 404, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/node?id=../../etc")
    check("非法 id 400", s == 400, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/node?id=" + urllib.parse.quote("l1:..\\..\\.runtime\\x"))
    check("路径穿越被拒", s == 404, "HTTP %s" % s)

    word = (l1.get("label") or "").split()[0][:12] if l1.get("label") else "E2E"
    s, r = call("GET", "/api/memory/search?q=" + urllib.parse.quote(word))
    check("搜索命中", s == 200 and r.get("count", 0) > 0, "词=%r 命中=%s" % (word, r.get("count")))
    s, _ = call("GET", "/api/memory/search?q=")
    check("空搜索词 400", s == 400, "HTTP %s" % s)

    note_id = link_id = None
    try:
        s, r = call("POST", "/api/memory/notes", {"title": "", "content": "x"})
        check("空标题被拒", s == 400, "HTTP %s" % s)
        s, r = call("POST", "/api/memory/notes", {"title": "x", "link_to": ["conv:nope"]})
        check("连向不存在节点被拒", s == 400, "HTTP %s" % s)

        s, r = call("POST", "/api/memory/notes", {
            "title": "回归测试记忆星", "content": "verify_memory 自动创建，结束即删",
            "team_id": team["team_id"], "link_to": [conv["id"]]})
        note_id = r.get("id")
        check("新建记忆星", s == 201 and note_id and len(r.get("links", [])) == 1, str(r))

        s, r = call("PATCH", "/api/memory/notes/" + note_id.split(":", 1)[1],
                    {"content": "已修改"})
        s2, d = call("GET", "/api/memory/node?id=" + urllib.parse.quote(note_id))
        check("修改记忆星", s == 200 and d.get("content") == "已修改")

        s, r = call("POST", "/api/memory/links", {"source": note_id, "target": l1["id"],
                                                   "label": "测试连线"})
        link_id = r.get("id")
        check("手动连线", s == 201 and link_id, str(r))
        s, _ = call("POST", "/api/memory/links", {"source": l1["id"], "target": note_id})
        check("重复连线 409（反向也算重复）", s == 409, "HTTP %s" % s)
        s, _ = call("POST", "/api/memory/links", {"source": note_id, "target": note_id})
        check("自连被拒", s == 400, "HTTP %s" % s)

        s, g = call("GET", "/api/memory/graph?limit=120")
        has = any(l.get("id") == link_id for l in g.get("links", []))
        check("星图里出现新连线", has)

        s, _ = call("DELETE", "/api/memory/links/" + link_id)
        check("删除连线", s == 200)
        link_id = None
    finally:
        if link_id:
            call("DELETE", "/api/memory/links/" + link_id)
        if note_id:
            s, r = call("DELETE", "/api/memory/notes/" + note_id.split(":", 1)[1])
            check("删除记忆星（连带连线）", s == 200 and r.get("links_removed") == 1, str(r))
            s, _ = call("GET", "/api/memory/node?id=" + urllib.parse.quote(note_id))
            check("删除后 404", s == 404)

    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (
        len(failures), ", ".join(failures))))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main() or (1 if failures else 0))
