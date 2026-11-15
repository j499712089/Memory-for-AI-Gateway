# -*- coding: utf-8 -*-
"""记忆星图 v2 接口回归：L3/L4 与子目录纪要、星标注（单个/批量/标签）、记忆库分页筛选、
时间轴、单日详情、管线健康、连线改名、备份导出/导入往返、通道别名增删、搜索缓存。

用法：先启动 gateway.exe 与 gateway-proxy.py，再 python verify_memory_v2.py
只在自己创建的测试记忆星上做标注；所有测试数据结束时删除，中途失败也会尽量清理。
"""
import json
import re
import os
import shutil
import sys
import time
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


def q(s):
    return urllib.parse.quote(s, safe="")


def main():
    for path in ("/api/memory/library", "/api/memory/timeline", "/api/memory/pipeline",
                 "/api/memory/export", "/api/memory/tags"):
        s, _ = call("GET", path, key=None)
        check("无令牌被拒 " + path, s == 401, "HTTP %s" % s)
    s, _ = call("PATCH", "/api/memory/meta", {"id": "layer:l1", "pinned": True}, key=None)
    check("标注写接口需鉴权", s == 401, "HTTP %s" % s)
    s, _ = call("POST", "/api/channel-aliases", {}, key=None)
    check("别名写接口需鉴权", s == 401, "HTTP %s" % s)

    # ---- 层级扩展 ----
    s, g = call("GET", "/api/memory/graph?limit=200")
    nodes = {n["id"]: n for n in g.get("nodes", [])}
    types = {n["type"] for n in nodes.values()}
    check("星图含 L3/L4 节点", {"l3", "l4"} <= types, str(sorted(types)))
    check("四颗层级行星", all(("layer:" + l) in nodes for l in ("l1", "l2", "l3", "l4")))
    check("层级提炼链连线", sum(1 for l in g["links"] if l["kind"] == "distill") == 3)
    nested = next((n for n in nodes.values() if n["type"] == "l1" and "/" in n["id"]), None)
    check("子目录纪要入图", nested is not None, nested["id"] if nested else "")
    if nested:
        s, d = call("GET", "/api/memory/node?id=" + q(nested["id"]))
        check("子目录纪要详情", s == 200 and d.get("body") and d.get("path"), str(d.get("path")))
    for kind in ("team", "card", "chan"):
        smp = next((n for n in nodes.values() if n["type"] == kind), None)
        if smp:
            s, d = call("GET", "/api/memory/node?id=" + q(smp["id"]))
            check("详情 id 保留节点前缀 " + kind, s == 200 and d.get("id") == smp["id"]
                  and d.get("key") == smp["id"].split(":", 1)[1], "%s / %s" % (d.get("id"), d.get("key")))
    l4 = next(n for n in nodes.values() if n["type"] == "l4")
    s, d = call("GET", "/api/memory/node?id=" + q(l4["id"]))
    check("L4 详情（标题取自正文标题）", s == 200 and d.get("title") and "meta" in d,
          str(d.get("title")))
    for bad in ("l1:原子事实/../../.runtime/x", "l1:../L2_知识经验/x", "l1:/etc/passwd",
                "l4:./x", "l2:a//b"):
        s, _ = call("GET", "/api/memory/node?id=" + q(bad))
        check("越界 key 被拒 " + bad, s in (400, 404), "HTTP %s" % s)

    # ---- 只读聚合 ----
    s, t = call("GET", "/api/memory/timeline")
    days = t.get("days") or []
    check("时间轴", s == 200 and days and t["totals"]["turns"] > 0,
          "天数=%d 轮次=%s" % (len(days), t.get("totals", {}).get("turns")))
    busiest = max(days, key=lambda x: x["turns"]) if days else {}
    s, dd = call("GET", "/api/memory/day?date=" + busiest.get("date", ""))
    check("单日详情", s == 200 and len(dd.get("conversations", [])) > 0,
          "%s 会话=%d 记忆=%d" % (busiest.get("date"), len(dd.get("conversations", [])),
                               len(dd.get("memories", []))))
    s, _ = call("GET", "/api/memory/day?date=2026-13-99x")
    check("非法日期 400", s == 400, "HTTP %s" % s)
    s, p = call("GET", "/api/memory/pipeline")
    check("管线健康", s == 200 and p.get("queues") and "stalled" in p,
          "积压=%s 停滞=%s 死信=%d" % (p.get("pending_total"), p.get("stalled"),
                                  len(p.get("dead_letters", []))))

    s, lib = call("GET", "/api/memory/library?type=conv&archived=all&sort=title&order=asc&limit=10&offset=5")
    items = lib.get("items", [])
    check("记忆库分页", s == 200 and len(items) == 10 and lib["total"] > 10
          and all(i["type"] == "conv" for i in items), "共 %s" % lib.get("total"))
    s, lib0 = call("GET", "/api/memory/library?type=conv")
    # 库的 total 来自星图节点（graph 最多取 1000 个），会话多了以后两边都会顶到 1000，
    # 所以不能再用「默认 < 含归档」判断；核心是：默认结果不含归档项，且不会多于含归档的总数
    check("记忆库默认排除归档团队", lib0.get("total", 0) <= lib["total"]
          and not any(i.get("archived") for i in lib0.get("items", [])),
          "默认 %s / 含归档 %s（星图节点上限 1000，二者都可能顶到上限）" % (lib0.get("total"), lib["total"]))
    s, g2 = call("GET", "/api/memory/graph?limit=200")
    arch = [n for n in g2.get("nodes", []) if n.get("archived")]
    check("星图节点带 archived 标", arch and all(n["type"] != "layer" for n in arch), "归档节点 %d" % len(arch))

    # 清理：放一个自己造的测试回声文件，扫描 → 移入回收区 → 恢复 → 删掉自己造的文件与批次
    junk_rel = os.path.join("记忆系统", "L1_任务纪要", "conversation-00000000deadbeef.md")
    junk = os.path.join(r"F:\memory_plus", junk_rel)
    with open(junk, "w", encoding="utf-8") as f:
        f.write('---\ntitle: "Conversation insight 00000000deadbeef"\n---\n\n'
                '# Conversation insight 00000000deadbeef\n\nE2E-MODE-echo verify-cleanup unique-0123456789\n')
    batch = None
    try:
        s, sc = call("GET", "/api/memory/cleanup")
        jid = "l1:conversation-00000000deadbeef"
        check("清理扫描命中测试回声", s == 200 and any(i["id"] == jid for i in sc.get("items", [])))
        keep = next((n["id"] for n in g2["nodes"] if n["type"] == "l1"), None)
        s, _ = call("POST", "/api/memory/cleanup", {"ids": [keep]})
        check("非垃圾纪要拒绝移动", s == 400, "HTTP %s" % s)
        s, r = call("POST", "/api/memory/cleanup", {"ids": [jid]})
        batch = r.get("batch")
        check("移入回收区", s == 200 and r.get("moved") == 1 and not os.path.exists(junk), str(r))
        s, r = call("POST", "/api/memory/cleanup/restore", {"batch": batch})
        check("从回收区恢复", s == 200 and r.get("restored") == 1 and os.path.exists(junk), str(r))
        s, _ = call("POST", "/api/memory/cleanup/restore", {"batch": "../x"})
        check("非法批次名 400", s == 400, "HTTP %s" % s)
    finally:
        if os.path.exists(junk):
            os.remove(junk)
        if batch:
            shutil.rmtree(os.path.join(r"F:\memory_plus", ".trash", batch), ignore_errors=True)
    titles = [(i.get("title") or i.get("label") or "").lower() for i in items]
    check("记忆库排序", titles == sorted(titles))
    s, _ = call("GET", "/api/memory/library?type=bogus")
    check("记忆库未知类型 400", s == 400, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/library?sort=bogus")
    check("记忆库未知排序 400", s == 400, "HTTP %s" % s)

    # 搜索第二次应命中文本缓存
    t0 = time.time()
    call("GET", "/api/memory/search?q=" + q("worker"))
    t1 = time.time()
    s, r = call("GET", "/api/memory/search?q=" + q("worker"))
    t2 = time.time()
    check("搜索（热缓存）", s == 200 and r.get("count", 0) > 0 and (t2 - t1) < 1.5,
          "冷 %.2fs / 热 %.2fs 命中=%s" % (t1 - t0, t2 - t1, r.get("count")))

    notes, link_id, alias_id = [], None, None
    try:
        # ---- 星标注 ----
        for i in range(2):
            s, r = call("POST", "/api/memory/notes", {
                "title": "v2 回归测试星 %d" % i, "content": "verify_memory_v2 自动创建，结束即删",
                "tags": ["回归测试"]})
            notes.append(r.get("id"))
        check("新建带标签的记忆星", all(notes), str(notes))
        a, b = notes

        s, r = call("PATCH", "/api/memory/meta", {"id": a, "pinned": True, "importance": 4,
                                                  "comment": "回归批注"})
        s2, d = call("GET", "/api/memory/node?id=" + q(a))
        m = d.get("meta", {})
        check("记忆星详情 id 带前缀", d.get("id") == a and d.get("key") == a.split(":")[1], str(d.get("id")))
        check("单个标注", s == 200 and m.get("pinned") and m.get("importance") == 4
              and m.get("comment") == "回归批注" and m.get("tags") == ["回归测试"], str(m))

        s, r = call("PATCH", "/api/memory/meta", {"ids": [a, b], "add_tags": ["v2", "批量"]})
        s, r2 = call("PATCH", "/api/memory/meta", {"ids": [a, b], "remove_tags": ["批量"]})
        s3, d = call("GET", "/api/memory/node?id=" + q(b))
        check("批量增删标签", s == 200 and d["meta"]["tags"] == ["回归测试", "v2"],
              str(d["meta"]["tags"]))
        s, tg = call("GET", "/api/memory/tags")
        hit = {x["tag"]: x["count"] for x in tg.get("tags", [])}
        check("标签统计", hit.get("v2") == 2 and hit.get("回归测试") == 2, str(hit))

        for bad, why in (({"id": a, "importance": 9}, "重要度越界"),
                         ({"id": a, "tags": "x"}, "tags 非数组"),
                         ({"id": a, "tags": ["x" * 40]}, "标签过长"),
                         ({"id": "conv:nope", "pinned": True}, "不存在节点"),
                         ({"id": a}, "无字段")):
            s, _ = call("PATCH", "/api/memory/meta", bad)
            check("标注校验：" + why, s == 400, "HTTP %s" % s)

        s, g = call("GET", "/api/memory/graph?limit=50")
        gn = {n["id"]: n for n in g["nodes"]}
        check("星图节点带标注", gn.get(a, {}).get("pinned") and gn[a].get("importance") == 4
              and "v2" in gn[a].get("tags", []))

        s, lib = call("GET", "/api/memory/library?type=note&tag=v2&sort=time")
        check("记忆库按标签筛选", lib.get("total") == 2 and lib["items"][0]["id"] == a,
              "收藏置顶，首条=%s" % (lib.get("items") or [{}])[0].get("id"))
        call("PATCH", "/api/memory/meta", {"id": b, "hidden": True})
        s, lib = call("GET", "/api/memory/library?type=note&tag=v2")
        s2, lib_h = call("GET", "/api/memory/library?type=note&tag=v2&hidden=1")
        check("隐藏星默认不在记忆库", lib.get("total") == 1 and lib_h.get("total") == 1
              and lib_h["items"][0]["id"] == b)
        s, lib = call("GET", "/api/memory/library?q=" + q("回归批注"))
        s, sr = call("GET", "/api/memory/search?q=" + q("回归批注"))
        check("批注可搜索", any(h["id"] == a for h in sr.get("hits", [])))

        # ---- 连线改名 ----
        s, r = call("POST", "/api/memory/links", {"source": a, "target": b, "label": "旧名"})
        link_id = r.get("id")
        s, r = call("PATCH", "/api/memory/links/" + link_id, {"label": "新名"})
        s2, g = call("GET", "/api/memory/graph?limit=50")
        lk = next((l for l in g["links"] if l.get("id") == link_id), {})
        check("连线改名", s == 200 and lk.get("label") == "新名", str(lk.get("label")))
        s, _ = call("PATCH", "/api/memory/links/nope", {"label": "x"})
        check("改不存在的连线 404", s == 404, "HTTP %s" % s)

        # ---- 备份往返：导出 → 删掉 a → 导入 → a 与标注、连线恢复 ----
        s, bk = call("GET", "/api/memory/export")
        check("导出备份", s == 200 and bk.get("format") == "memory-constellation-backup"
              and any(n["id"] == a.split(":")[1] for n in bk.get("notes", [])))
        call("DELETE", "/api/memory/notes/" + a.split(":")[1])
        link_id = None
        mine = {"format": bk["format"], "version": 1,
                "notes": [n for n in bk["notes"] if "note:" + n["id"] in notes],
                "links": [l for l in bk["links"] if l["source"] in notes and l["target"] in notes],
                "meta": [m for m in bk["meta"] if m["node_id"] in notes]}
        s, r = call("POST", "/api/memory/import", mine)
        s2, d = call("GET", "/api/memory/node?id=" + q(a))
        check("导入恢复记忆星+标注+连线",
              s == 200 and r.get("notes") == 1 and r.get("links") == 1 and s2 == 200
              and d["meta"]["pinned"] and d["meta"]["importance"] == 4
              and len(d.get("manual_links", [])) == 1, str(r))
        s, r = call("POST", "/api/memory/import", mine)
        check("重复导入幂等", s == 200 and r.get("notes") == 0 and r.get("links") == 0, str(r))
        s, _ = call("POST", "/api/memory/import", {"notes": []})
        check("非备份文件被拒", s == 400, "HTTP %s" % s)

        # ---- 通道别名 ----
        s, ch = call("GET", "/api/upstream-channels")
        chans = ch.get("channels", [])
        cc = next((c for c in chans if c["protocol"] == "chat_completions"), None)
        if cc:
            base = {"team_id": cc["team_id"], "alias_name": "zz-verify-alias",
                    "protocol": "chat_completions", "target_channel_id": cc["id"]}
            s, _ = call("POST", "/api/channel-aliases", dict(base, protocol="responses"))
            check("别名协议不一致被拒", s == 400, "HTTP %s" % s)
            s, _ = call("POST", "/api/channel-aliases", dict(base, alias_name="bad name/x"))
            check("别名非法字符被拒", s == 400, "HTTP %s" % s)
            other = next((t for t in {c["team_id"] for c in chans} if t != cc["team_id"]), None)
            if other:
                s, _ = call("POST", "/api/channel-aliases", dict(base, team_id=other))
                check("别名跨团队被拒", s == 400, "HTTP %s" % s)
            s, r = call("POST", "/api/channel-aliases", base)
            alias_id = r.get("id")
            check("新建别名", s == 201 and alias_id, str(r))
            s, _ = call("POST", "/api/channel-aliases", base)
            check("重复别名 409", s == 409, "HTTP %s" % s)
            s, ch = call("GET", "/api/upstream-channels")
            check("别名出现在列表", any(x.get("id") == alias_id for x in ch.get("aliases", [])))
            s, _ = call("DELETE", "/api/channel-aliases/" + alias_id)
            check("删除别名", s == 200, "HTTP %s" % s)
            alias_id = None
            s, _ = call("DELETE", "/api/channel-aliases/does-not-exist")
            check("删不存在别名 404", s == 404, "HTTP %s" % s)
        else:
            check("找到 chat_completions 通道做别名测试", False)
    finally:
        if alias_id:
            call("DELETE", "/api/channel-aliases/" + alias_id)
        if link_id:
            call("DELETE", "/api/memory/links/" + link_id)
        for n in notes:
            if n:
                call("DELETE", "/api/memory/notes/" + n.split(":", 1)[1])
        s, tg = call("GET", "/api/memory/tags")
        check("清理后无测试标签残留",
              not any(x["tag"] in ("v2", "回归测试", "批量") for x in tg.get("tags", [])))

    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (
        len(failures), ", ".join(failures))))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main() or (1 if failures else 0))
