# -*- coding: utf-8 -*-
"""校验召回评测（recall）：评测集格式、relevant 卡片存在性、指标范围、报告文件契约。

用法：python -I -X utf8 F:\\memory_console\\tests\\verify_eval.py
退出码 0 = 全部通过。
"""
import json
import os
import sys

ROOT = r"F:\memory_console"
sys.path.insert(0, os.path.join(ROOT, "proxy"))

import memory_eval as me  # noqa: E402

FIELDS = {"qid", "query", "relevant", "scope", "type"}
TYPES = {"paraphrase", "keyword", "exact", "negative", "cross_team"}
QDIR = os.path.join(ROOT, "run", "quality")

fails = []


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def check_golden():
    rows = me._load_golden(me.GOLDEN)
    check(len(rows) >= 80, "评测集至少 80 条（实际 %d）" % len(rows))
    qids = [r.get("qid") for r in rows]
    check(len(set(qids)) == len(qids), "qid 唯一")
    bad = [r.get("qid") for r in rows if not FIELDS <= set(r) or not isinstance(r.get("relevant"), list)]
    check(not bad, "字段齐全且 relevant 为列表（异常：%s）" % bad[:5])
    bad_t = [r.get("qid") for r in rows if r.get("type") not in TYPES]
    check(not bad_t, "type 合法（异常：%s）" % bad_t[:5])
    by = {}
    for r in rows:
        by[r["type"]] = by.get(r["type"], 0) + 1
    check(by.get("paraphrase", 0) >= 50, "换说法查询 >= 50（%d）" % by.get("paraphrase", 0))
    check(by.get("exact", 0) + by.get("keyword", 0) >= 10, "精确 / 关键词查询 >= 10（%d）" % (by.get("exact", 0) + by.get("keyword", 0)))
    check(by.get("negative", 0) >= 10, "负例 >= 10（%d）" % by.get("negative", 0))
    check(all(not r["relevant"] for r in rows if r["type"] == "negative"), "负例 relevant 为空")
    check(by.get("cross_team", 0) >= 10, "带 scope 查询 >= 10（%d）" % by.get("cross_team", 0))
    check(all(r["relevant"] for r in rows if r["type"] in ("paraphrase", "exact", "keyword")),
          "正向查询都有 relevant")
    # relevant 卡片必须在库里存在
    uni = me._Client(me._key()).universe()
    ids = {c["id"] for c in uni["cards"]}
    missing = sorted({x for r in rows for x in r["relevant"] + r.get("forbidden", []) if x not in ids})
    check(not missing, "relevant / forbidden 卡片均存在于库中（缺失：%s）" % missing[:5])
    return rows


def check_run():
    # 冒烟：只跑评测集的一小段（每类各取几条），避免与正式基准争抢代理检索
    import tempfile
    rows = me._load_golden(me.GOLDEN)
    pick = []
    for t in ("paraphrase", "exact", "negative", "cross_team"):
        pick += [r for r in rows if r["type"] == t][:2]
    fd, tmp = tempfile.mkstemp(suffix=".jsonl")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for r in pick:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    try:
        rep = me.run(write=False, golden_path=tmp)
    finally:
        os.remove(tmp)
    check(isinstance(rep, dict) and rep.get("name") == "recall" and rep.get("summary") != "召回评测未能完成",
          "run() 冒烟跑通并返回 recall 报告（%s）" % (rep.get("summary") or "")[:40])
    m = rep.get("metrics") or {}
    for k in ("recall@1", "recall@5", "mrr", "ndcg@5", "noise_rate"):
        v = m.get(k)
        check(isinstance(v, (int, float)) and 0.0 <= v <= 1.0, "指标 %s 在 0–1 之间（%s）" % (k, v))
    check(0.0 <= rep.get("score", -1) <= 100.0, "score 在 0–100 之间（%s）" % rep.get("score"))
    items = rep.get("items") or []
    check(len(items) <= 200, "items 不超过 200 条")
    check(all({"id", "ok", "detail"} <= set(it) for it in items), "items 每条含 id / ok / detail")
    return rep


def check_report_files():
    p = os.path.join(QDIR, "recall.json")
    hp = os.path.join(QDIR, "recall.history.jsonl")
    check(os.path.isfile(p), "存在 run/quality/recall.json")
    check(os.path.isfile(hp), "存在 run/quality/recall.history.jsonl")
    if not os.path.isfile(p):
        return
    rep = json.load(open(p, encoding="utf-8"))
    if (rep.get("metrics") or {}).get("valid") == 0:
        print("WARN 最近一次基准无效（代理检索停滞，见 summary）：分数不可用于比较，需待代理恢复后重跑")
    need = {"name", "ts", "ok", "score", "summary", "metrics", "items", "duration_ms"}
    check(need <= set(rep), "recall.json 含契约字段 %s" % sorted(need))
    check(rep.get("name") == "recall" and isinstance(rep.get("ok"), bool), "name=recall 且 ok 为布尔")
    check(isinstance(rep.get("score"), (int, float)) and 0 <= rep["score"] <= 100, "score 为 0–100 数字")
    check(isinstance(rep.get("ts"), str) and rep["ts"].endswith("Z"), "ts 为 UTC ISO 字符串")
    check(isinstance(rep.get("items"), list) and len(rep["items"]) <= 200, "items 为列表且不超过 200")
    if os.path.isfile(hp):
        lines = [ln for ln in open(hp, encoding="utf-8") if ln.strip()]
        last = json.loads(lines[-1]) if lines else {}
        check(bool(lines) and last.get("name") == "recall", "history 最后一行为 recall 报告")


def main():
    try:
        check_golden()
        check_run()
        check_report_files()
    except Exception as e:  # 不回显 Key：只报异常类型
        check(False, "校验过程异常：%s" % type(e).__name__)
    print("结果：%s" % ("全部通过" if not fails else "失败 %d 项" % len(fails)))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
