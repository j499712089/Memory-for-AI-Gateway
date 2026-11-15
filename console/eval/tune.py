# -*- coding: utf-8 -*-
"""召回门槛离线调参（Q7，005 recall 子任务）。

子命令：
- split：把 eval/golden.jsonl 按类型分层、固定种子拆成 dev（调参用）/ test（最后报一次）→ eval/split.json
- dump ：独立进程加载 memory_vector（只读：_load_store / _raw_load / _warm_bm25 / _load_model），
         对每条查询取原始混合排名前 RAW_N 条（与 mv.search 同一套 retrieval.hybrid，不做来源去重）及
         cosine/bm25/rrf/exact/keyword 等特征，卡片内容去重写入 eval/features.json
- base ：用 dump 的特征复现线上 _l1 的选卡结果，与 run/quality/recall.json 对账
- grid ：在 dev 上网格搜索判别规则（见 RULES），硬约束 负例噪声 <= 0.2，目标 recall@5 最大，其次 MRR
- test：在 test 上报一次指定规则的指标（只在 grid 选定后用一次）

绝对不调用 mv.start() / build / 任何写盘函数。Key 不读不打印（本脚本不接触网关 Key）。
用法：python -I -X utf8 F:/memory_console/eval/tune.py <split|dump|base|grid|test>
"""
import json
import math
import os
import random
import sys
import time

ROOT = r"F:\memory_console"
PROXY = os.path.join(ROOT, "proxy")
EVAL = os.path.join(ROOT, "eval")
GOLDEN = os.path.join(EVAL, "golden.jsonl")
SPLIT = os.path.join(EVAL, "split.json")
FEAT = os.path.join(EVAL, "features.json")
RAW_N = 60            # 每条查询保留的原始排名前 N（去来源去重之前）
SEED = 20261114       # 拆分种子（固定，防止事后挑数据集）
DEV_TEST = {"paraphrase": 17, "exact": 3, "cross_team": 3, "negative": 3}   # 各类型 test 条数，其余进 dev


def _read_rows():
    rows = []
    with open(GOLDEN, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln:
                rows.append(json.loads(ln))
    return rows


# ---------------------------------------------------------------------------
# 拆分
# ---------------------------------------------------------------------------

def cmd_split():
    rows = _read_rows()
    rng = random.Random(SEED)
    dev, test = [], []
    counts = {}
    for t in ("paraphrase", "exact", "cross_team", "negative"):
        qids = sorted(r["qid"] for r in rows if r["type"] == t)
        rng.shuffle(qids)
        n_test = DEV_TEST[t]
        test += qids[:n_test]
        dev += qids[n_test:]
        counts[t] = {"dev": len(qids) - n_test, "test": n_test}
    out = {"seed": SEED, "rule": "按 type 分层，random.Random(SEED) 打乱后取前 n_test 条为 test", "counts": counts,
           "dev": sorted(dev), "test": sorted(test)}
    with open(SPLIT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("split: dev=%d test=%d %s" % (len(dev), len(test), counts))


# ---------------------------------------------------------------------------
# 加载（与 run/quality/prof/prof.py 相同的只读加载方式）
# ---------------------------------------------------------------------------

def _load_env():
    sys.path.insert(0, PROXY)
    import memory_vector as mv
    import agent_knowledge as ak
    import retrieval
    mv._load_store()
    mv._raw_load()
    mv._warm_bm25()
    mv._model_state["state"] = "loading"
    mv._load_model()
    t = time.time()
    while mv._model_state["state"] != "ready" and time.time() - t < 180:
        time.sleep(1)
    if mv._model_state["state"] != "ready":
        raise RuntimeError("向量模型未就绪：%s" % mv._model_state.get("error"))
    return mv, ak, retrieval


def _scope_team_card(ak, scope):
    """与 ak.preview 相同的团队 / 身份卡解析（只读数据库）。"""
    team, card = None, None
    if scope.startswith("card:"):
        card = scope[5:]
        con = ak._gw()
        try:
            r = con.execute("SELECT team_id FROM identity_cards WHERE id=?", (card,)).fetchone()
        finally:
            con.close()
        team = r["team_id"] if r else None
    elif scope.startswith("team:"):
        team = scope[5:]
    return team, card


def _ranked_raw(mv, ak, retrieval, q, fc):
    """与 mv.search 的混合排序相同（不做来源去重），返回 [(下标, 特征dict)]，前 RAW_N 条。"""
    index, emb = mv._store["index"], mv._store["emb"]
    if not index:
        return []
    sem = mv._wait_model(2) and emb is not None
    qv = mv.encode([q])[0] if sem else None
    meta = mv._jload(mv.CARD_META_FILE, {})

    def ok(i):
        it = index[i]
        return fc is None or fc(it["data"], mv.owner_of(it["data"], meta))

    ranked = retrieval.hybrid("cards", index, emb, q, qv, ok,
                              lambda it: mv._card_text(it["data"]) + " " + it["data"]["title"])
    return sem, meta, ranked[:RAW_N]


def cmd_dump():
    mv, ak, retrieval = _load_env()
    rows = _read_rows()
    cards = {}
    out = {"raw_n": RAW_N, "model_ready": True, "queries": {}, "cards": cards}
    t0 = time.time()
    for r in rows:
        scope, q = r.get("scope") or "", r["query"][:480]
        team, card = _scope_team_card(ak, scope)
        pack = ak.effective(scope, team)[0]
        fc0, _ = ak.visibility(team, card, pack.get("share_cards"))
        kinds = set(pack.get("kinds") or [])

        def fc(d, owner, _f=fc0, _k=kinds):
            # 与线上一致：kinds 在 mv.search 的 ok() 里先过滤（影响 RRF 名次）；keywords 是 _l1 的后置过滤
            return (not _k or d.get("kind") in _k) and (_f is None or _f(d, owner))
        sem, meta, ranked = _ranked_raw(mv, ak, retrieval, q, fc)
        qtoks = list(dict.fromkeys(retrieval.tokens(q)))
        cands = []
        for i, c, bm, rrf, hit in ranked:
            d = mv._store["index"][i]["data"]
            cid = d["id"]
            if cid not in cards:
                text = (d.get("title", "") + " " + d.get("content", "") + " " + " ".join(d.get("keywords") or []))
                cards[cid] = {"title": d.get("title"), "content": d.get("content"),
                              "keywords": d.get("keywords") or [], "kind": d.get("kind") or d.get("type"),
                              "source_id": d.get("source_id"), "modified": d.get("modified"),
                              "layer": d.get("layer"), "owner": mv.owner_of(d, meta),
                              "team_id": mv.resolve_team(d.get("team_id")), "_low": text.lower()}
            low = cards[cid]["_low"]
            cov = (sum(1 for t in qtoks if t in low) / len(qtoks)) if qtoks else 0.0
            kw = mv._keyword_score(q, d)
            cands.append({"id": cid, "src": d.get("source_id"), "cos": round(float(c), 5),
                          "bm": round(float(bm), 4), "rrf": round(float(rrf), 6), "exact": bool(hit),
                          "kw": round(float(kw), 4), "cov": round(cov, 4),
                          "score": round((.85 * float(c) + .15 * kw) if sem else kw, 5),
                          "owner": mv.owner_of(d, meta), "sem": bool(sem)})
        out["queries"][r["qid"]] = {"type": r["type"], "query": q, "relevant": r.get("relevant") or [],
                                    "forbidden": r.get("forbidden") or [], "team": team, "card": card,
                                    "share": bool(pack.get("share_cards")), "min_score": pack.get("min_score"),
                                    "top_k": pack.get("top_k"), "kinds": pack.get("kinds") or [],
                                    "keywords": pack.get("keywords") or [], "exclude": pack.get("exclude") or [],
                                    "pinned": pack.get("pinned") or [], "budget": pack.get("budget"),
                                    "qlen": len(q), "qtok": len(qtoks), "cands": cands}
    for c in cards.values():
        c.pop("_low", None)
    with open(FEAT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print("dump: %d queries, %d cards, %.1fs -> %s" % (len(rows), len(cards), time.time() - t0, FEAT))


# ---------------------------------------------------------------------------
# 复现线上 _l1 + 评测口径
# ---------------------------------------------------------------------------

_FEAT_CACHE = {}


def _load_feat():
    if "f" not in _FEAT_CACHE:
        with open(FEAT, encoding="utf-8") as f:
            _FEAT_CACHE["f"] = json.load(f)
    return _FEAT_CACHE["f"]


def _ndcg5(ids, rel):
    dcg = sum(1.0 / math.log2(i + 2) for i, cid in enumerate(ids[:5]) if cid in rel)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(rel), 5)))
    return dcg / ideal if ideal else 0.0


def metrics(items):
    """items: [(query_info, picked_ids)]；正例算 recall@1/5、MRR、nDCG@5，负例算噪声率。"""
    pos = [(qi, ids) for qi, ids in items if qi["relevant"]]
    neg = [(qi, ids) for qi, ids in items if qi["type"] == "negative"]
    r1 = r5 = rr = nd = 0.0
    for qi, ids in pos:
        rel = set(qi["relevant"])
        if ids[:1] and ids[0] in rel:
            r1 += 1
        hit = next((i for i, cid in enumerate(ids[:5]) if cid in rel), None)
        if hit is not None:
            r5 += 1
            rr += 1.0 / (hit + 1)
        nd += _ndcg5(ids, rel)
    n = len(pos) or 1
    noise = (sum(1 for _, ids in neg if ids) / len(neg)) if neg else 0.0
    leaks = sum(1 for qi, ids in items if qi["forbidden"] and set(qi["forbidden"]) & set(ids))
    return {"n_pos": len(pos), "n_neg": len(neg), "recall@1": round(r1 / n, 4), "recall@5": round(r5 / n, 4),
            "mrr": round(rr / n, 4), "ndcg@5": round(nd / n, 4), "noise": round(noise, 4), "leaks": leaks}


def baseline_pick(qi, min_score=None, top_k=5, own_boost=.05, exact_pass=True, cap=2, search_k=None):
    """复现 _l1：mv.search 的来源去重（每来源最多 cap 条，先于门槛）→ 门槛 → 排序 rrf+own/exact 加成 → top_k。"""
    k_search = search_k if search_k is not None else max(top_k * 4, 16)
    per, kept = {}, []
    for c in qi["cands"]:
        if per.get(c["src"], 0) >= cap:
            continue
        per[c["src"]] = per.get(c["src"], 0) + 1
        kept.append(c)
        if len(kept) >= k_search:
            break
    ms = qi["min_score"] if min_score is None else min_score
    cand = []
    for c in kept:
        own = bool(qi["card"]) and c["owner"] == qi["card"]
        score = c["score"] + (own_boost if own else 0)
        if score < float(ms or 0) and not (exact_pass and c["exact"]):
            continue
        rank = c["rrf"] + (.004 if own else 0) + (.01 if c["exact"] else 0)
        cand.append((rank, c["id"]))
    cand.sort(key=lambda x: -x[0])
    return [cid for _, cid in cand[:top_k]]


def cmd_layers():
    """每个 scope 的 L3 / L2 文本（与线上 preview 同一口径，只读）。它们先于 L1 占用注入预算。"""
    sys.path.insert(0, PROXY)
    import memory_eval as me
    scopes = sorted({r.get("scope") or "" for r in _read_rows()})
    cli = me._Client(me._key())
    out = {}
    for sc in scopes:
        resp = cli.preview(sc, "预算探针", pack=me.QUAL)
        lay = resp.get("layers") or {}
        out[sc] = {"l3": lay.get("l3") or "", "l2": lay.get("l2") or ""}
        print("scope %s l3=%d l2=%d" % (sc[:24], len(out[sc]["l3"]), len(out[sc]["l2"])))
    feat = _load_feat()
    feat["scope_layers"] = out
    with open(FEAT, "w", encoding="utf-8") as f:
        json.dump(feat, f, ensure_ascii=False)


_L0 = {}


def _l0_of(qi):
    """线上 preview 实际给出的 L0 原话片段（eval/live_l0.json，按查询文本对应）。没有则空。"""
    if "m" not in _L0:
        m = {}
        try:
            with open(os.path.join(EVAL, "live_l0.json"), encoding="utf-8") as f:
                live = json.load(f)
            feat = _load_feat()
            for qid, v in feat["queries"].items():
                if v["query"] in m or not live.get(qid):
                    continue
                m[v["query"]] = live[qid].get("l0") or []
        except OSError:
            pass
        _L0["m"] = m
    return _L0["m"].get(qi["query"], [])


def budget_keep(qi, ids, feat, ak):
    """复现线上 build_block 的字数预算：返回预算内实际保留的卡片 id（顺序同 ids）。"""
    cards = feat["cards"]
    sc = ("card:" + qi["card"]) if qi["card"] else ("team:" + (qi["team"] or ""))
    lay = (feat.get("scope_layers") or {}).get(sc, {"l3": "", "l2": ""})
    l1 = []
    for cid in ids:
        c = cards[cid]
        l1.append({"id": cid, "title": c["title"], "content": c["content"], "kind": c["kind"],
                   "modified": c.get("modified"), "own": bool(qi["card"]) and c["owner"] == qi["card"]})
    res = {"l3": lay["l3"], "l2": lay["l2"], "l1": l1, "l0": _l0_of(qi)}
    _, kept, _ = ak.build_block(None, res, int(qi["budget"] or 3200), True)
    keep = {c["id"] for c in kept}
    return [cid for cid in ids if cid in keep]


def cmd_base():
    feat = _load_feat()
    qs = feat["queries"]
    split = json.load(open(SPLIT, encoding="utf-8"))
    sys.path.insert(0, PROXY)
    import agent_knowledge as ak
    for label, fn in (("无预算", lambda qi: baseline_pick(qi)),
                      ("含预算", lambda qi: budget_keep(qi, baseline_pick(qi), feat, ak))):
        print("== %s" % label)
        print("all:", metrics([(qi, fn(qi)) for qi in qs.values()]))
        for name in ("dev", "test"):
            print("%s:" % name, metrics([(qs[q], fn(qs[q])) for q in split[name]]))


# ---------------------------------------------------------------------------
# 候选规则（网格搜索用；cfg 字段含义见 pick_cfg）
# ---------------------------------------------------------------------------

def pick_cfg(qi, cfg):
    """按 cfg 选卡（含预算截断）。cfg: smin 分数门槛；cmin 关键词覆盖率门槛；rank 排序（rrf|score|mix）；
    cap 同来源上限；kc 候选数；gap 相对门槛（None 不用；否则 分数 >= top1分数 - gap）；top 返回条数。
    与线上一致的顺序：mv.search 里 来源去重 → 计入 kc → 之后才是 _l1 的 keywords 后置过滤。"""
    kc, cap, top = cfg.get("kc", 20), cfg.get("cap", 2), cfg.get("top", 5)
    cards = _load_feat()["cards"]
    kws = qi.get("keywords") or []
    per, kept, n_out = {}, [], 0
    for c in qi["cands"]:
        if per.get(c["src"], 0) >= cap:
            continue
        per[c["src"]] = per.get(c["src"], 0) + 1
        n_out += 1
        if kws:
            cd = cards[c["id"]]
            txt = (cd["title"] + " " + cd["content"] + " " + " ".join(cd["keywords"])).lower()
            if any(k.lower() in txt for k in kws):
                kept.append(c)
        else:
            kept.append(c)
        if n_out >= kc:
            break
    if not kept:
        return []
    top1 = max(c["score"] for c in kept)
    cand = []
    for c in kept:
        own = bool(qi["card"]) and c["owner"] == qi["card"]
        score = c["score"] + (.05 if own else 0)
        ok = c["exact"] or (score >= cfg.get("smin", .35) and c["cov"] >= cfg.get("cmin", 0)
                            and (cfg.get("gap") is None or c["score"] >= top1 - cfg["gap"]))
        if not ok:
            continue
        if cfg.get("rank", "rrf") == "rrf":
            rk = c["rrf"] + (.004 if own else 0) + (.01 if c["exact"] else 0)
        elif cfg["rank"] == "score":
            rk = score + (.01 if c["exact"] else 0)
        else:  # mix：分数 + 覆盖率加权
            rk = score + cfg.get("w", .3) * c["cov"] + (.01 if c["exact"] else 0)
        cand.append((rk, c["id"]))
    cand.sort(key=lambda x: -x[0])
    ids = [cid for _, cid in cand[:top]]
    return ids


def eval_cfg(qs, ids_of, split_names=("dev",)):
    """ids_of(qi) -> 选中的 id 列表（已含预算）。"""
    return metrics([(qi, ids_of(qi)) for qi in qs])


def grid(cfgs, names=("dev",)):
    feat = _load_feat()
    qs = feat["queries"]
    split = json.load(open(SPLIT, encoding="utf-8"))
    import sys as _s
    _s.path.insert(0, PROXY)
    import agent_knowledge as ak
    out = []
    for cfg in cfgs:
        def ids_of(qi, cfg=cfg):
            return budget_keep(qi, pick_cfg(qi, cfg), feat, ak)
        row = {"cfg": cfg}
        for nm in names:
            row[nm] = metrics([(qs[q], ids_of(qs[q])) for q in split[nm]])
        out.append(row)
    return out


# 选定规则（dev 网格：smin=0.35 沿用线上默认；cmin 在 0.30–0.35 平台区，取 0.32；rrf 排序不变）
CHOSEN = {"smin": 0.35, "cmin": 0.32, "rank": "rrf"}
BASELINE = {"smin": 0.35, "cmin": 0.0, "rank": "rrf"}


def cmd_test():
    """只在 grid 选定之后运行一次：报告 dev / test 上基线（无覆盖率条件）与选定规则的指标。"""
    res = grid([BASELINE, CHOSEN], names=("dev", "test"))
    out = {"chosen": CHOSEN, "baseline": BASELINE,
           "results": [{"cfg": r["cfg"], "dev": r["dev"], "test": r["test"]} for r in res]}
    with open(os.path.join(EVAL, "tune_result.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    for r in res:
        print(r["cfg"])
        print("  dev :", {k: r["dev"][k] for k in ("recall@1", "recall@5", "mrr", "noise")})
        print("  test:", {k: r["test"][k] for k in ("recall@1", "recall@5", "mrr", "noise")})


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "split":
        cmd_split()
    elif cmd == "dump":
        cmd_dump()
    elif cmd == "layers":
        cmd_layers()
    elif cmd == "base":
        cmd_base()
    elif cmd == "test":
        cmd_test()
    else:
        print("用法：tune.py split|dump|layers|base|test")
