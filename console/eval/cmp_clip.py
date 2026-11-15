# -*- coding: utf-8 -*-
"""单卡正文上限 CARD_CLIP 对比（只读，进程内 ak.preview）。
用法：cmp_clip.py dev            → 对 {不限,900,600,400} 各跑 dev，写 eval/cmp_clip_dev.json
      cmp_clip.py test <value>   → 对选定值跑 test（只在选定后运行一次），写 eval/cmp_clip_test.json"""
import sys, json, os
EVAL = r"F:\memory_console\eval"
sys.path.insert(0, EVAL); sys.path.insert(0, r"F:\memory_console\proxy")
import tune as T
mv, ak, retrieval = T._load_env()
import memory_eval as me
rows = T._read_rows()
split = json.load(open(T.SPLIT, encoding="utf-8"))
qs = T._load_feat()["queries"]
mode = sys.argv[1]
vals = [None, 900, 600, 400] if mode == "dev" else [None if sys.argv[2] == "none" else int(sys.argv[2])]
names = {"dev": split["dev"], "test": split["test"]}
res = {}
for v in vals:
    ak.CARD_CLIP = v
    ids = {}
    for r in rows:
        if r["qid"] not in names[mode]:
            continue
        try:
            resp = ak.preview(r["scope"], r["query"], pack=me.QUAL)
            ids[r["qid"]] = [c["id"] for c in resp.get("cards") or []]
        except Exception:
            ids[r["qid"]] = []
    m = T.metrics([(qs[q], ids[q]) for q in names[mode]])
    key = "none" if v is None else str(v)
    res[key] = {k: m[k] for k in ("recall@1", "recall@5", "mrr", "noise")}
    print(key, res[key], flush=True)
json.dump(res, open(os.path.join(EVAL, "cmp_clip_%s.json" % mode), "w", encoding="utf-8"), ensure_ascii=False)
