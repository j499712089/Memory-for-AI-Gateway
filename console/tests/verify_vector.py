# -*- coding: utf-8 -*-
"""向量库 / RAG 回归：模型就绪、条目结构、语义检索（含跨语种与短中文）、MCP memory/search 语义补全、
参数与配置校验、增量提炼不重复。不调用 /ask（会消耗 LLM 额度），问答请在「管理员」页手动验证。

用法：先启动 gateway.exe 与 gateway-proxy.py，再 python verify_vector.py
"""
import json
import re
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


def rag(q, **kw):
    return call("GET", "/api/memory/rag?" + urllib.parse.urlencode(dict(q=q, **kw)))


def wait_idle():
    st = {}
    for _ in range(90):
        s, st = call("GET", "/api/memory/vector/status")
        if st.get("model", {}).get("state") in ("ready", "error") and not st["librarian"]["running"]:
            break
        time.sleep(2)
    return st


def main():
    s, _ = call("GET", "/api/memory/vector/status", key=None)
    check("状态接口需鉴权", s == 401, "HTTP %s" % s)
    s, _ = call("GET", "/api/memory/rag?q=x", key=None)
    check("检索接口需鉴权", s == 401, "HTTP %s" % s)

    st = wait_idle()
    check("模型就绪", st["model"]["state"] == "ready", "%s %s ms" % (st["model"]["state"], st["model"]["load_ms"]))
    check("向量库非空", st["store"]["entries"] > 0, "条目 %s / 来源 %s" % (st["store"]["entries"], st["store"]["sources"]))
    check("没有待提炼的改动", st["librarian"]["pending_sources"] == 0, "待提炼 %s" % st["librarian"]["pending_sources"])

    s, en = call("GET", "/api/memory/vector/entries?limit=200")
    kinds = ("fact", "decision", "lesson", "procedure", "constraint", "preference")
    ok = s == 200 and en.get("items") and all(
        e.get("title") and e.get("content") and e.get("source_id") and e.get("kind") in kinds for e in en["items"])
    check("条目结构完整", ok, "共 %s" % en.get("total"))
    src = en["items"][0]["source_id"]
    s, one = call("GET", "/api/memory/vector/entries?" + urllib.parse.urlencode({"source": src}))
    check("按来源筛选条目", one.get("total", 0) >= 1 and all(e["source_id"] == src for e in one["items"]))

    cases = [("worker 怎么领取队列任务", "l1:l1-accept-00"),
             ("how is git commit scheduled", "l1:l1-accept-005-git-scheduler"),
             ("租约过期了怎么办", "l1:l1-accept-003-startup-reclaim"),
             ("记忆写入能不能直接改 Markdown", None)]
    for q, want in cases:
        s, r = rag(q, k=3)
        res = r.get("results", [])
        top = [x["source_id"] for x in res]
        good = s == 200 and r.get("mode") in ("semantic", "hybrid") and bool(top)
        if want:
            good = good and any(t.startswith(want) for t in top)
        else:
            good = good and any(x["kind"] == "constraint" for x in res)
        check("语义检索：" + q, good, "%s ms top=%s" % (r.get("ms"), top))
    t0 = time.time()
    for _ in range(10):
        rag("worker lease")
    avg = (time.time() - t0) / 10
    check("检索平均耗时 < 80ms（含 HTTP）", avg < .08, "%.1f ms" % (avg * 1000))

    s, _ = call("GET", "/api/memory/rag?q=")
    check("空查询 400", s == 400, "HTTP %s" % s)
    s, r = rag("worker", kind="constraint")
    check("按种类过滤", s == 200 and all(x["kind"] == "constraint" for x in r["results"]))
    s, _ = call("PATCH", "/api/memory/vector/config", {"mode": "bogus"})
    check("非法提炼方式 400", s == 400, "HTTP %s" % s)

    s, r = call("POST", "/api/mcp/memory/search", {"query": "worker 租约", "team_id": "team-default-001", "limit": 5})
    cands = r.get("candidates") or []
    check("MCP memory/search 语义补全", s == 200 and r.get("retrieval") in ("semantic", "hybrid") and cands
          and cands[0].get("content") and "score" in cands[0], "条数 %s" % len(cands))
    s, _ = call("POST", "/api/mcp/memory/search", {"query": "worker"}, key="gw_not_a_real_key")
    check("MCP 检索仍由网关鉴权", s == 401, "HTTP %s" % s)

    s, _ = call("POST", "/api/memory/vector/build", {"mode": "rule"})
    check("增量提炼可启动", s == 202, "HTTP %s" % s)
    time.sleep(1)
    st = wait_idle()
    lr = st["librarian"]["last_run"] or {}
    check("无改动时增量不重复提炼", lr.get("changed") == 0 and lr.get("llm_calls") == 0,
          str({k: lr.get(k) for k in ("changed", "llm_calls", "entries")}))

    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (len(failures), ", ".join(failures))))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main() or (1 if failures else 0))
