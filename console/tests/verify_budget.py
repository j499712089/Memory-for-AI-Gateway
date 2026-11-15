# -*- coding: utf-8 -*-
"""Q6 统一上下文预算离线单测（不需要代理在跑，不连网关、不写库）。

覆盖：
1. allocate：预算充足 / 不足 / min 之和超预算 / 某段为空让给下一段 / 用不完的往下让 / 顺序稳定 / max 上限；
2. build_block：预算充足时，输出与改动前的代码（run/quality/budget_baseline_agent_knowledge.py.txt）逐字一致；
3. build_block：预算不足时各段被截、总字数不超预算；待办段（fixed_extra）先扣、不截；原话有预留位置；
4. 统计入口 agent_knowledge_budget：截断率 / 旧日志估计 / 空日志 / 写文件契约（写到临时目录）。

用法：python tests/verify_budget.py     （失败时退出码 1）
"""
import json
import os
import shutil
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(ROOT, "proxy"))

import agent_knowledge as ak  # noqa: E402
import agent_knowledge_budget as akb  # noqa: E402

BASELINE = os.path.join(ROOT, "run", "quality", "budget_baseline_agent_knowledge.py.txt")
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))


def legacy_module():
    """改动前的 agent_knowledge.py（快照），用来比对充足预算下的输出。"""
    mod = types.ModuleType("legacy_agent_knowledge")
    src = open(BASELINE, encoding="utf-8").read()
    exec(compile(src, BASELINE, "exec"), mod.__dict__)
    return mod


def card(i, n, own=False, modified=None):
    return {"id": "card%02d" % i, "title": "卡片%d" % i, "content": ("要点%d。" % i) * n, "kind": "decision",
            "own": own, "modified": modified, "cosine": .6}


def snip(i, n, own=False):
    return {"id": "raw%02d" % i, "title": "原话%d" % i, "day": "2026-11-0%d" % (i + 1),
            "text": ("对话片段%d。" % i) * n, "own": own}


# ---------------------------------------------------------------------------
# 1. allocate
# ---------------------------------------------------------------------------
def test_allocate():
    A = ak.allocate
    r = A(1000, [{"name": "a", "want": 100}, {"name": "b", "want": 200}, {"name": "c", "want": 300}])
    check("allocate 预算充足：各段都给足 want", all(not v["truncated"] and v["given"] == v["want"] for v in r.values()), r)

    r = A(300, [{"name": "a", "want": 200}, {"name": "b", "want": 200}])
    check("allocate 预算不足：靠前的先满足，靠后的被截",
          r["a"]["given"] == 200 and not r["a"]["truncated"] and r["b"]["given"] == 100 and r["b"]["truncated"], r)

    r = A(100, [{"name": "a", "want": 60, "min": 60}, {"name": "b", "want": 60, "min": 60}])
    check("allocate min 之和超预算：不超总预算，靠前的先拿满 min",
          r["a"]["given"] == 60 and r["b"]["given"] == 40 and sum(v["given"] for v in r.values()) == 100, r)

    r = A(300, [{"name": "a", "want": 0}, {"name": "b", "want": 500}])
    check("allocate 空段（want=0）的份额让给下一段", r["a"]["given"] == 0 and not r["a"]["truncated"]
          and r["b"]["given"] == 300, r)

    r = A(350, [{"name": "a", "want": 100}, {"name": "b", "want": 300}])
    check("allocate 前段用不满的份额，留给后段（用不完的往下让）",
          r["a"]["given"] == 100 and r["b"]["given"] == 250, r)

    r = A(1000, [{"name": "a", "want": 500, "max": 200}, {"name": "b", "want": 100}])
    check("allocate max 单段上限生效，且算作截断", r["a"]["given"] == 200 and r["a"]["truncated"]
          and r["b"]["given"] == 100, r)

    r = A(1000, [{"name": "a", "want": 50, "min": 300}])
    check("allocate min 不超过 want", r["a"]["given"] == 50 and not r["a"]["truncated"], r)

    secs = [{"name": "x", "want": 120, "min": 30}, {"name": "y", "want": 80, "min": 10},
            {"name": "z", "want": 400}]
    r1, r2 = A(250, secs), A(250, secs)
    check("allocate 同样输入结果完全相同", r1 == r2, (r1, r2))
    check("allocate 返回顺序与输入一致", list(r1.keys()) == ["x", "y", "z"], list(r1.keys()))
    check("allocate 不改输入", secs[0] == {"name": "x", "want": 120, "min": 30}, secs[0])


# ---------------------------------------------------------------------------
# 2. build_block：充足预算下与改动前一致
# ---------------------------------------------------------------------------
def fixtures():
    info_card = {"card_name": "研究员", "card_role": "调研", "responsibilities": "查资料", "boundaries": "不发消息"}
    long_l3 = "岗位说明。" * 200                     # 超过 700 字，会截到 701
    return [
        ("A 岗位+简报+卡片+原话", {"id": "k1", "card_name": "研究员"}, {
            "l3": long_l3, "l2": "项目简报。" * 60, "l1": [card(i, 12, own=i % 2 == 0,
                                                              modified="2026-11-0%d" % (i + 1)) for i in range(4)],
            "l0": [snip(i, 8, own=i == 0) for i in range(3)], "timed_out": False}, 8000, False),
        ("B 无岗位文字，身份回退，带工具提示", info_card, {
            "l3": "", "l2": "短简报", "l1": [card(i, 6) for i in range(2)],
            "l0": [snip(0, 5)], "timed_out": False}, 3200, True),
        ("C 无原话，只有卡片", {"id": "k3"}, {
            "l3": "岗位。", "l2": "", "l1": [card(i, 10) for i in range(6)], "l0": [], "timed_out": False}, 3200, False),
        ("D 只有旧式卡片列表", None, [card(i, 4) for i in range(3)], 3200, False),
    ]


def test_build_block_equal_when_ample(legacy):
    for name, info, res, budget, hint in fixtures():
        t_new, k_new, s_new = ak.build_block(info, res, budget, hint)
        t_old, k_old, s_old = legacy.build_block(info, res, budget, hint)
        check("充足预算输出逐字一致：" + name, t_new == t_old, "\nNEW:" + t_new[:300] + "\nOLD:" + t_old[:300])
        check("充足预算保留卡片一致：" + name, [c["id"] for c in k_new] == [c["id"] for c in k_old])
        check("充足预算统计字段一致：" + name,
              {k: s_new.get(k) for k in ("l3", "l2", "l1", "l0", "chars")}
              == {k: s_old.get(k) for k in ("l3", "l2", "l1", "l0", "chars")}, (s_new, s_old))
        check("充足预算原话一致：" + name, [x["id"] for x in s_new.get("l0_items", [])]
              == [x["id"] for x in s_old.get("l0_items", [])])
        bud = s_new["budget"]
        check("充足预算下没有截断：" + name, not any(s["truncated"] for s in bud["sections"]), bud)


# ---------------------------------------------------------------------------
# 3. build_block：预算不足
# ---------------------------------------------------------------------------
def test_build_block_short():
    res = {"l3": "岗位。" * 150, "l2": "简报。" * 100, "l1": [card(i, 20) for i in range(5)],
           "l0": [snip(i, 10) for i in range(2)], "timed_out": False}
    text, kept, st = ak.build_block({"id": "k"}, res, 900, False)
    bud = st["budget"]
    secs = {s["name"]: s for s in bud["sections"]}
    check("预算不足：卡片段被截（given<want）", secs["l1"]["truncated"] and 0 < len(kept) < 5, secs["l1"])
    check("预算不足：总字数不超预算（允许首张卡片例外）", bud["used"] <= 900, bud)
    check("预算不足：岗位段仍保底（min 300 字内）", 0 < secs["l3"]["given"] <= 900, secs["l3"])
    check("预算不足：块仍是完整标签结构",
          text.startswith("<memory-gateway-knowledge>") and text.endswith("</memory-gateway-knowledge>"))


def test_fixed_extra_and_reserve():
    res = {"l3": "", "l2": "", "l1": [card(i, 30) for i in range(6)],
           "l0": [snip(0, 5)], "timed_out": False}
    _, k0, s0 = ak.build_block(None, res, 1200, False, fixed_extra=0)
    _, k1, s1 = ak.build_block(None, res, 1200, False, fixed_extra=500)
    tasks = [s for s in s1["budget"]["sections"] if s["name"] == "tasks"][0]
    check("待办/留言段先扣预算、不截", tasks["given"] == 500 and not tasks["truncated"] and s1["budget"]["fixed"] == 500,
          tasks)
    check("待办/留言多占预算后，卡片变少", len(k1) < len(k0), (len(k0), len(k1)))

    res2 = {"l3": "", "l2": "", "l1": [card(i, 30) for i in range(8)],
            "l0": [snip(0, 2)], "timed_out": False}
    _, k2, s2 = ak.build_block(None, res2, 1500, False)
    check("原话有预留位置：卡片很多时原话仍能放进来", len(s2["l0_items"]) == 1, s2["budget"])


# ---------------------------------------------------------------------------
# 4. 统计入口
# ---------------------------------------------------------------------------
def test_stats():
    new_ok = {"at": "2026-11-14T01:00:00Z", "chars": 1500,
              "budget": {"total": 3200, "used": 1500, "cut": 0,
                         "sections": [{"name": "l1", "want": 800, "given": 800, "truncated": False}]}}
    new_cut = {"at": "2026-11-14T01:01:00Z", "chars": 3100,
               "budget": {"total": 3200, "used": 3100, "cut": 400,
                          "sections": [{"name": "l1", "want": 1000, "given": 600, "truncated": True},
                                       {"name": "l0", "want": 300, "given": 200, "truncated": True}]}}
    legacy_cut = {"at": "2026-11-13T00:00:00Z", "chars": 7900}
    legacy_ok = {"at": "2026-11-13T00:00:01Z", "chars": 2000}
    skipped = {"at": "2026-11-13T00:00:02Z", "skipped": "没有相关卡片"}
    m, rows = akb.compute([new_ok, new_cut, legacy_cut, legacy_ok, skipped])
    check("统计：跳过未注入的条目", m["injections"] == 4, m)
    check("统计：截断注入数（新数据 1 条 + 旧数据估计 1 条）", m["truncated"] == 2, m)
    check("统计：旧日志计入估计数", m["legacy_estimated"] == 2, m)
    check("统计：分段平均截断字数只算有预算明细的",
          m["cut_avg_by_section"] == {"l1": 200.0, "l0": 100.0}, m["cut_avg_by_section"])

    rep = akb.build_report([new_ok, new_cut], "x", 10)
    check("报告：截断占比 50%% 时 ok=False", rep["ok"] is False and abs(rep["metrics"]["trunc_ratio"] - .5) < 1e-9, rep)
    check("报告：有截断项排在前面", rep["items"] and rep["items"][0]["ok"] is False, rep["items"][:2])
    rep_legacy = akb.build_report([legacy_ok, legacy_ok], "x", 10)
    check("报告：全部未截断时 ok=True 且分数不为 0",
          rep_legacy["ok"] is True and rep_legacy["score"] > 0, rep_legacy)
    check("报告：无注入记录时 ok=False 且 score=0", akb.build_report([skipped], "x", 10)["score"] == 0.0)
    check("报告：摘要写明旧日志是估计", "估计" in akb.build_report([legacy_cut, legacy_ok], "x", 10)["summary"])

    tmp = tempfile.mkdtemp(prefix="budget_test_")
    try:
        akb.write(rep, tmp)
        akb.write(rep_legacy, tmp)
        j = json.load(open(os.path.join(tmp, "budget.json"), encoding="utf-8"))
        hist = [json.loads(x) for x in open(os.path.join(tmp, "budget.history.jsonl"), encoding="utf-8")]
        need = {"name", "ts", "ok", "score", "summary", "metrics", "items", "duration_ms"}
        check("写文件：budget.json 满足统一契约字段", need <= set(j) and j["name"] == "budget", j.keys())
        check("写文件：history 每次追加一行", len(hist) == 2 and hist[0]["name"] == "budget")
        check("写文件：items 不超过 200 条", len(j["items"]) <= 200)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    legacy = legacy_module()
    test_allocate()
    test_build_block_equal_when_ample(legacy)
    test_build_block_short()
    test_fixed_extra_and_reserve()
    test_stats()
    failed = [n for n, ok in results if not ok]
    print("\n%d 项，通过 %d，失败 %d" % (len(results), len(results) - len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
