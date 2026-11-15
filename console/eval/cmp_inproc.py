# -*- coding: utf-8 -*-
"""进程内真实路径对账（只读）：ak.preview 与线上注入同一段代码（含 L0、预算、kinds/keywords）。
COV_MIN=0 复现改动前行为；COV_MIN=.32 为新规则。结果写 eval/cmp_inproc.json。"""
import sys, json, os
EVAL = r"F:\memory_console\eval"
sys.path.insert(0, EVAL); sys.path.insert(0, r"F:\memory_console\proxy")
import tune as T
mv, ak, retrieval = T._load_env()
import memory_eval as me
rows = T._read_rows()
split = json.load(open(T.SPLIT, encoding="utf-8"))
out = {}
for label, cov in (("baseline", 0.0), ("new", .32)):
    ak.COV_MIN = cov
    ids = {}
    for r in rows:
        try:
            resp = ak.preview(r["scope"], r["query"], pack=me.QUAL)
            ids[r["qid"]] = [c["id"] for c in resp.get("cards") or []]
        except Exception as e:
            ids[r["qid"]] = None
    out[label] = ids
    print(label, "done", sum(1 for v in ids.values() if v is None), "errors", flush=True)
json.dump(out, open(os.path.join(EVAL, "cmp_inproc.json"), "w", encoding="utf-8"), ensure_ascii=False)
# 指标：与 memory_eval 同口径（正例 recall/MRR，负例噪声）
qs = T._load_feat()["queries"]
for label in ("baseline", "new"):
    items = [(qs[q], out[label][q] or []) for q in qs]
    m = T.metrics(items)
    print(label, "all", {k: m[k] for k in ("recall@1", "recall@5", "mrr", "noise")})
    for sp in ("dev", "test"):
        m = T.metrics([(qs[q], out[label][q] or []) for q in split[sp]])
        print(label, sp, {k: m[k] for k in ("recall@1", "recall@5", "mrr", "noise")})
