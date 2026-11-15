# -*- coding: utf-8 -*-
"""Q4 跨客户端同题一致性：同一身份卡、同一问题，在四条召回路径下选中的记忆卡片 id 集合与顺序是否一致。

四条路径：
- anthropic：下游 Anthropic 协议（/v1/messages）的注入，走 agent_knowledge.prepare（真实注入函数）
- openai：下游 OpenAI 协议（/v1/chat/completions）的注入，同一函数，不同请求体
- mcp：agent 主动调 MCP search_memory（/memory-mcp，用调用者自己的 Key）
- preview：看板「试一试」接口 /api/agent/preview（只看不发，同一套检索）

不花钱的做法：
- 不向上游大模型发任何请求。注入路径只在一个隔离子进程里调 prepare()，拿到注入后的请求体和选中的卡片 id，
  子进程只做这一件事，不启动后台线程（跳过 profiles / conv-refine / universe-warm / pending-sources），
  向量模型用同步方式加载一次，检索栈和代理一致。
- Key 明文只经 stdin 传给子进程，不进命令行参数、不打印、不写文件。

另测：同一问题连续 3 次结果是否稳定；同团队另一张身份卡对团队公共记忆的召回是否一致。

产物：run/quality/consistency.json（最近一次）与 consistency.history.jsonl（追加）。
score = 一致用例占比 * 100；ok = 全部一致。
全部建的团队 / 身份卡 / Key / 记忆在 finally 里清理（删除进回收站，不硬删），清理后回读确认无残留。

用法：代理在运行时 python verify_consistency.py
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from itertools import combinations

BASE = "http://127.0.0.1:8200"
BOOT = re.search(r"gw_bootstrap_\w+", open(r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt",
                 encoding="utf-8", errors="ignore").read()).group(0)     # 引导 Key 不写进代码库、不打印
DB = r"F:\memory_plus\.runtime\memory-gateway.db"
PROXY_DIR = r"F:\memory_console\proxy"
QDIR = r"F:\memory_console\run\quality"
NAME = "consistency"

TAG = uuid.uuid4().hex[:8]                       # 本次运行的唯一标识，名字和标题里都带上
MARK = "QAMARK" + TAG                             # 唯一标识符：BM25 精确命中
QUERY = MARK + " 轮换口令 紫水晶航标"
ASSISTANT_SYS = "你是一个助手。"

CLEAN = []                                        # (类型, id) 测试建的东西，finally 里逆序清理
items, cases = [], []
state = {}                                        # 建好的团队 / 卡 / Key 等（只存 id，不存明文）


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def call(method, path, body=None, key=BOOT, headers=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if key:
        req.add_header("Authorization", "Bearer " + key)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw.startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw


def mcp(key, name, args):
    """按 MCP 调一个工具，返回 (结构化结果, 是否出错)。"""
    s, d = call("POST", "/memory-mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": name, "arguments": args}}, key=key,
                headers={"Accept": "application/json, text/event-stream"})
    r = (d.get("result") or {}) if isinstance(d, dict) else {}
    return r.get("structuredContent") or {}, bool(r.get("isError"))


def check_case(cid, ok, detail):
    items.append({"id": cid, "ok": bool(ok), "detail": detail[:300]})
    cases.append(bool(ok))
    print("[%s] %s %s" % ("OK " if ok else "FAIL", cid, detail[:160]))


def wait_idle(maxwait=900):
    """记忆管理员提炼时，代理对建卡 / 删卡返回 409；这里等它空闲（librarian 不在跑）。"""
    t0 = time.time()
    while time.time() - t0 < maxwait:
        s, d = call("GET", "/api/memory/vector/status")
        if s == 200 and isinstance(d, dict) and not (d.get("librarian") or {}).get("running"):
            return True
        time.sleep(10)
    return False


def post_busy(path, body, tries=8):
    """建卡遇到 409（记忆管理员在提炼）就等它空闲再试。返回 (状态码, 解析结果, 原始文本)。"""
    for _ in range(tries):
        s, d = call("POST", path, body)
        if s != 409:
            return s, d, d
        wait_idle()
    return s, d, d


def wait_ready(timeout=240):
    """向量模型就绪、记忆管理员空闲才能稳定建卡和检索。"""
    d = {}
    for _ in range(timeout // 3):
        s, d = call("GET", "/api/memory/vector/status")
        if s == 200 and isinstance(d, dict) and (d.get("model") or {}).get("state") == "ready" \
                and not (d.get("librarian") or {}).get("running"):
            return True
        time.sleep(3)
    return False


def run_child(jobs):
    """隔离子进程里跑注入（prepare）。stdin 传 Key 与请求，stdout 只回一行 RESULT。"""
    payload = json.dumps({"proxy_dir": PROXY_DIR, "jobs": jobs}, ensure_ascii=False).encode("utf-8")
    p = subprocess.run([sys.executable, "-I", "-c", CHILD], input=payload, capture_output=True, timeout=900)
    out = p.stdout.decode("utf-8", "replace")
    m = re.search(r"^RESULT:(.*)$", out, re.M)
    if p.returncode != 0 or not m:
        raise RuntimeError("注入子进程失败 rc=%s %s" % (p.returncode, p.stderr.decode("utf-8", "replace")[-300:]))
    return json.loads(m.group(1))


# 子进程代码：只做注入计算，不改任何数据
CHILD = r'''
import sys, json, threading
data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
sys.path.insert(0, data["proxy_dir"])
SKIP = {"profiles", "conv-refine", "universe-warm", "pending-sources"}   # 常驻后台线程一律不启动
_orig_start = threading.Thread.start
def _start(self):
    if self.name in SKIP:
        return None
    return _orig_start(self)
threading.Thread.start = _start
import memory_vector as mv
mv._load_store(); mv._raw_load(); mv._warm_bm25()
mv._load_model()                                   # 同步加载向量模型，检索与代理一致
import agent_knowledge as ak
res = []
for j in data["jobs"]:
    raw = json.dumps(j["body"], ensure_ascii=False).encode("utf-8")
    newraw, entry = ak.prepare(j["path"], dict(j["headers"]), raw)
    txt = newraw.decode("utf-8", "replace")
    e = entry or {}
    res.append({"label": j["label"], "skipped": e.get("skipped"), "mode": e.get("mode"),
                "cards": [c["id"] for c in e.get("cards", [])],
                "tag_injected": ak.TAG in txt, "marker_in_body": j["marker"] in txt})
sys.stdout.write("RESULT:" + json.dumps(res, ensure_ascii=False) + "\n")
'''


def body_anthropic(q):
    return {"model": "claude-consistency-probe", "max_tokens": 16, "system": ASSISTANT_SYS,
            "messages": [{"role": "user", "content": q}]}


def body_openai(q):
    return {"model": "gpt-consistency-probe", "max_tokens": 16,
            "messages": [{"role": "system", "content": ASSISTANT_SYS}, {"role": "user", "content": q}]}


def setup():
    """建临时团队、两张同团队身份卡、各自的 Key、测试记忆。"""
    s, t = call("POST", "/api/teams", {"name": "QA一致性团队" + TAG, "slug": "qa-cons-" + TAG})
    assert s in (200, 201), "建团队失败 %s" % s
    T = t["id"]
    CLEAN.append(("team", T))
    state["team"] = T
    cards = {}
    for label in ("A", "B"):
        s, c = call("POST", "/api/teams/%s/identity-cards" % T,
                    {"name": "QA一致性%s-%s" % (label, TAG), "role": "测试", "allowed_tools": [], "visibility": "team"})
        assert s in (200, 201), "建身份卡失败 %s" % s
        cards[label] = c["id"]
        CLEAN.append(("card", c["id"]))
    state["cards"] = cards
    keys = {}
    for label in ("A", "B"):
        s, k = call("POST", "/api/api-keys", {"team_id": T, "name": "QA一致性Key%s-%s" % (label, TAG)})
        kid = (k or {}).get("id", "")
        assert s in (200, 201) and kid, "建 Key 失败 %s" % s
        CLEAN.append(("key", kid))
        s, rv = call("POST", "/api/api-keys/%s/reveal" % kid)          # 管理员取明文，只放内存里用
        plain = (rv or {}).get("key", "") if isinstance(rv, dict) else ""
        assert plain.startswith("gw_"), "取明文失败"
        s2, _ = call("PATCH", "/api/api-keys/" + kid, {"identity_card_id": cards[label]})
        assert s2 == 200, "绑定身份卡失败 %s" % s2
        keys[label] = (kid, plain)
    state["keys"] = {l: v[0] for l, v in keys.items()}
    kA, kB = keys["A"][1], keys["B"][1]
    # 测试记忆：A 的私有两条、B 的私有一条、团队公共一条（A、B 都该能召回团队公共）
    specs = [
        ("A 私有-1", {"owner": cards["A"]}, "%s 紫水晶航标轮换口令，A 卡负责，每 29 天换一次。" % MARK),
        ("A 私有-2", {"owner": cards["A"]}, "%s 紫水晶航标备用种子记录，只在 A 卡里留底。" % MARK),
        ("B 私有", {"owner": cards["B"]}, "%s 紫水晶航标另有一套口令，只属于 B 卡。" % MARK),
        ("团队公共", {"team": T}, "%s 航标轮换的团队规范：所有成员按同一口令流程操作。" % MARK),
    ]
    mem = {}
    for name, owner, content in specs:
        body = {"title": "QA一致性 %s %s" % (name, TAG), "content": content, "kind": "fact"}
        body.update(owner)
        s, r, _ = post_busy("/api/memory/cards", body)
        assert s in (200, 201) and isinstance(r, dict) and r.get("id"), "建记忆失败 %s %s" % (name, s)
        mem[name] = r["id"]
        CLEAN.append(("mem", r["id"]))
    state["mem"] = mem
    return kA, kB


def teardown():
    """清理：先等记忆管理员空闲，再 记忆 → Key → 身份卡 → 团队（删除进回收站）。409 / 连接错误重试。"""
    errs = []
    wait_idle()
    for kind, rid in reversed(CLEAN):
        ok = False
        for _ in range(8):
            try:
                if kind == "mem":
                    s, _ = call("DELETE", "/api/memory/cards/" + rid)[:2]
                    ok = s in (200, 204, 404)
                elif kind == "key":
                    s, _ = call("DELETE", "/api/api-keys/" + rid)[:2]
                    ok = s in (200, 204, 404)
                elif kind == "card":
                    s, _ = call("POST", "/api/identity-admin/delete", {"card_id": rid, "memories": "trash"})
                    ok = s in (200, 404)
                elif kind == "team":
                    s, _ = call("POST", "/api/identity-admin/teams/delete", {"team_id": rid, "memories": "trash"})
                    ok = s in (200, 404)
                else:
                    ok = True
            except Exception as e:
                s = type(e).__name__
            if ok or s not in (0, 409):
                break
            wait_idle()
        if not ok:
            errs.append("%s:%s" % (kind, s))
    return errs


def residual():
    """清理后用只读连接回读数据库，确认本次建的团队 / 卡 / Key 不再是 active。"""
    left = []
    try:
        con = sqlite3.connect("file:" + DB.replace("\\", "/") + "?mode=ro", uri=True, timeout=10)
        try:
            ids = list(state.get("cards", {}).values())
            for cid in ids:
                r = con.execute("SELECT status FROM identity_cards WHERE id=?", (cid,)).fetchone()
                if r and r[0] == "active":
                    left.append("card:" + cid)
            for kid in state.get("keys", {}).values():
                r = con.execute("SELECT enabled, revoked_at FROM api_keys WHERE id=?", (kid,)).fetchone()
                if r and r[0] == 1 and r[1] is None:
                    left.append("key:" + kid)
            t = state.get("team")
            if t:
                r = con.execute("SELECT status FROM teams WHERE id=?", (t,)).fetchone()
                if r and r[0] == "active":
                    left.append("team:" + t)
        finally:
            con.close()
    except sqlite3.Error as e:
        left.append("db:" + type(e).__name__)
    return left


def main():
    sys.stdout.reconfigure(encoding="utf-8")          # 控制台默认 GBK，中文输出要强制 UTF-8
    t0 = time.time()
    kA = kB = None
    try:
        if not wait_ready():
            raise RuntimeError("向量模型未就绪或记忆管理员在跑，稍后重跑")
        kA, kB = setup()
        cA, cB = state["cards"]["A"], state["cards"]["B"]
        tmem = state["mem"]["团队公共"]
        def mcp_ids(key):
            out, err = mcp(key, "search_memory", {"query": QUERY, "k": 5})
            return [] if err else [r["id"] for r in out.get("results") or []]

        def preview_call():
            return call("POST", "/api/agent/preview", {"scope": "card:" + cA, "q": QUERY})

        # 0) 刚写完卡片就检索：记下首次结果，再轮询到连续两次相同（向量索引追上）后才比较
        first_mcp = mcp_ids(kA)
        s0, pv0 = preview_call()
        first_pv = [x["id"] for x in (pv0 or {}).get("cards", []) if x["id"].startswith("u_")] if s0 == 200 else None
        t_settle, prev = time.time(), None
        while True:
            cur = mcp_ids(kA)
            if (cur and cur == prev) or time.time() - t_settle > 90:
                break
            prev = cur
            time.sleep(3)
        state["settle_s"] = round(time.time() - t_settle, 1)
        settled_mcp = mcp_ids(kA)
        check_case("fresh:mcp-first-call-after-write", first_mcp == settled_mcp,
                   "写后首次=%d 条 稳定后=%d 条（等待 %ss）" % (len(first_mcp), len(settled_mcp), state["settle_s"]))
        # 1) 四条路径，同一 Key（A）、同一问题（稳定态）
        jobs = [
            {"label": "anthropic", "path": "/v1/messages", "body": body_anthropic(QUERY),
             "headers": {"Authorization": "Bearer " + kA}, "marker": MARK},
            {"label": "openai", "path": "/v1/chat/completions", "body": body_openai(QUERY),
             "headers": {"Authorization": "Bearer " + kA}, "marker": MARK},
        ]
        jobs += [dict(j, label=j["label"] + "#%d" % i) for i in (2, 3) for j in jobs[:2]]   # 稳定性各跑 3 次
        jobs.append({"label": "anthropic-B", "path": "/v1/messages", "body": body_anthropic(QUERY),
                     "headers": {"Authorization": "Bearer " + kB}, "marker": MARK})
        inj = {r["label"]: r for r in run_child(jobs)}
        legs = {"anthropic": inj["anthropic"], "openai": inj["openai"]}
        mcp_runs = [mcp_ids(kA) for _ in range(3)]
        legs_ids = {"anthropic": legs["anthropic"]["cards"], "openai": legs["openai"]["cards"],
                    "mcp": mcp_runs[0]}
        s, pv = preview_call()
        pv_all = [c["id"] for c in (pv or {}).get("cards", [])] if s == 200 else []
        # 记忆卡片 id 统一是 u_ 前缀；预览的 cards 里还混了会话原文（id 无 u_ 前缀），口径上只比卡片
        legs_ids["preview"] = [x for x in pv_all if x.startswith("u_")] if s == 200 else None
        state["preview_raw_excluded"] = len(pv_all) - len(legs_ids["preview"] or [])
        state["preview_diag"] = {"status": s, "keys": sorted((pv or {}).keys())[:12] if isinstance(pv, dict) else str(pv)[:80],
                                 "mode": (pv or {}).get("mode") if isinstance(pv, dict) else None,
                                 "n_cards": len(pv_all)}
        print("  preview 诊断:", state["preview_diag"])
        check_case("fresh:preview-first-call-after-write", first_pv == legs_ids["preview"],
                   "写后首次预览卡片=%s 稳定后=%s" % (first_pv, legs_ids["preview"]))
        # 记忆卡片 id 统一是 u_ 前缀；预览的 cards 里还混了会话原文（conv，id 无 u_ 前缀），口径上只比卡片
        pv_all = [c["id"] for c in (pv or {}).get("cards", [])] if s == 200 else []
        legs_ids["preview"] = [x for x in pv_all if x.startswith("u_")] if s == 200 else None
        state["preview_raw_excluded"] = len(pv_all) - len(legs_ids["preview"] or [])
        print("  preview 条目类型:", [(c.get("id", "")[:10], c.get("layer") or c.get("kind") or c.get("type"),
                                  sorted(c.keys())[:6]) for c in (pv or {}).get("cards", [])][:5])
        for k, v in legs_ids.items():
            print("  %-10s %s" % (k, [x[:10] for x in (v or [])]))
        # 注入是否真的注入了（标记在请求体里、标签存在）
        for lab in ("anthropic", "openai"):
            r = inj[lab]
            check_case("injected:%s" % lab, r["tag_injected"] and r["marker_in_body"] and bool(r["cards"]),
                       "skipped=%s cards=%d" % (r["skipped"], len(r["cards"])))
        # 2) 两两比较：选中的卡片 id 列表（顺序敏感）
        for a, b in combinations(legs_ids.keys(), 2):
            va, vb = legs_ids[a], legs_ids[b]
            same = va is not None and vb is not None and va == vb
            check_case("pair:%s-vs-%s" % (a, b), same,
                       "%s=%s / %s=%s" % (a, [x[:8] for x in (va or [])], b, [x[:8] for x in (vb or [])]))
        # 3) 同一问题连续 3 次稳定
        a_runs = [inj["anthropic"]["cards"], inj["anthropic#2"]["cards"], inj["anthropic#3"]["cards"]]
        o_runs = [inj["openai"]["cards"], inj["openai#2"]["cards"], inj["openai#3"]["cards"]]
        check_case("stable:anthropic-x3", all(x == a_runs[0] for x in a_runs), "3 次 %s" % [len(x) for x in a_runs])
        check_case("stable:openai-x3", all(x == o_runs[0] for x in o_runs), "3 次 %s" % [len(x) for x in o_runs])
        check_case("stable:mcp-x3", all(x == mcp_runs[0] for x in mcp_runs), "3 次 %s" % [len(x) for x in mcp_runs])
        # 4) 同团队另一张身份卡：团队公共记忆召回一致（B 的注入与 MCP 里团队公共 id 与 A 相同）
        out_b, err_b = mcp(kB, "search_memory", {"query": QUERY, "k": 5})
        b_mcp = [] if err_b else [r["id"] for r in out_b.get("results") or []]
        team_a = [x for x in legs_ids["mcp"] if x == tmem]
        team_b = [x for x in b_mcp if x == tmem]
        check_case("team-public:mcp A-vs-B", bool(team_a) and team_a == team_b,
                   "A 召回团队公共=%s  B 召回团队公共=%s" % (bool(team_a), bool(team_b)))
        b_inj = inj["anthropic-B"]["cards"]
        check_case("team-public:injection A-vs-B", (tmem in inj["anthropic"]["cards"]) == (tmem in b_inj)
                   and (tmem in b_inj),
                   "A 注入含团队公共=%s  B 注入含团队公共=%s" % (tmem in inj["anthropic"]["cards"], tmem in b_inj))
        # 5) 私有隔离：A 的注入里不能有 B 的私有记忆（一致性之外的底线，顺便核一次）
        b_priv = state["mem"]["B 私有"]
        check_case("isolation:A-injection-no-B-private", b_priv not in inj["anthropic"]["cards"]
                   and b_priv not in legs_ids["mcp"], "B 私有未出现在 A 的两条路径里")
    except Exception as e:
        check_case("run:setup-or-run", False, "%s: %s" % (type(e).__name__, str(e)[:200]))
    finally:
        errs = teardown()
        left = residual()
        check_case("cleanup:residual", not errs and not left,
                   "清理错误=%s 残留active=%s" % (errs or "无", left or "无"))
        if kA or kB:
            kA = kB = None
    total = len(cases)
    okn = sum(1 for x in cases if x)
    score = round(100.0 * okn / total, 1) if total else 0.0
    ok = total > 0 and okn == total
    rep = {"name": NAME, "ts": now(), "ok": ok, "score": score,
           "summary": "同一身份卡在四条召回路径下选中的卡片 %d/%d 个用例一致" % (okn, total),
           "metrics": {"cases": total, "consistent": okn, "queries": 1, "runs_per_path": 3,
                        "settle_s": state.get("settle_s"), "preview_diag": state.get("preview_diag"),
                        "preview_raw_excluded": state.get("preview_raw_excluded", 0)},
           "items": sorted(items, key=lambda x: x["ok"])[:200],
           "duration_ms": int((time.time() - t0) * 1000)}
    write_report(rep)
    print("\n结论: score=%s ok=%s (%s)" % (score, ok, rep["summary"]))
    return 0 if ok else 1


def write_report(rep):
    os.makedirs(QDIR, exist_ok=True)
    with open(os.path.join(QDIR, NAME + ".json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    with open(os.path.join(QDIR, NAME + ".history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rep, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    sys.exit(main())
