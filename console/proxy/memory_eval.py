# -*- coding: utf-8 -*-
"""召回质量评测（005 memory-quality 的 recall 项）。

对 eval/golden.jsonl 里每条查询，调用注入入口 POST /api/agent/preview（与真实注入同一条检索路径）：
- 质量口径（qual）：知识包与生产一致，只把 timeout_ms 放宽到 QUAL_TIMEOUT_MS，剔除“检索慢被超时整段丢弃”的噪声；
  衡量排序与门槛本身的质量。分数与 ok 以质量口径为准；
- 生产口径（prod）：默认知识包（默认 timeout_ms=1500），只抽样（每 PROD_EVERY 条取 1 条），报告命中率与超时丢弃率；
- 诊断（ung）：去门槛、去 kinds/keywords、只留 L1，看纯排序能力，判断“门槛 / 过滤误杀”。

指标（命中率 = 前 k 张里有任一相关卡）：recall@1、recall@5、MRR（前 5 内）、nDCG@5（二元相关）；
负例噪声率 = 负例中“返回了过门槛结果”的查询比例；越权检查（cross_team 的 forbidden 卡）计 leaks；
延迟 p50 / p95 取生产口径抽样调用的耗时。

分数：score = 100*(0.5*recall@5 + 0.3*MRR + 0.2*(1-噪声率))；ok = recall@5>=0.8 且 噪声率<=0.2（005 规约原文）。
越权泄漏不进 ok，但写进 summary 与 items 明确告警（须为 0）。

调用串行（WORKERS=1）：代理的检索全局加锁，并发只会互相排队、放大超时，基准会失真。
报告：run/quality/recall.json（最近一次）与 run/quality/recall.history.jsonl（每次追加一行）。
用法：python -I -X utf8 F:/memory_console/proxy/memory_eval.py
Key 只从 BOOTSTRAP_CONFIG.txt 用正则读，任何输出都不回显。
"""
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                       # F:/memory_console
GOLDEN = os.path.join(ROOT, "eval", "golden.jsonl")
QDIR = os.path.join(ROOT, "run", "quality")
BOOTSTRAP = r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt"
BASE = "http://127.0.0.1:8200"

RECALL_OK = 0.8          # recall@5 及格线（005 规约）
NOISE_OK = 0.2           # 负例噪声率及格线（005 规约）
QUAL_TIMEOUT_MS = 10000  # 质量口径的检索时限（生产默认 1500ms，检索慢时整段丢弃 L1）
PROD_EVERY = 4           # 生产口径抽样：每 4 条取 1 条
WORKERS = 1              # 串行调用：代理检索全局加锁，并发只会互相排队
QUAL = {"timeout_ms": QUAL_TIMEOUT_MS}
# 诊断通道：去门槛、去 kinds/keywords 过滤，只留 L1，看纯排序能力
UNGATED = {"top_k": 10, "min_score": 0, "budget": 8000, "l0_max": 0, "kinds": [], "keywords": [],
           "timeout_ms": QUAL_TIMEOUT_MS,
           "layers": {"l1": True, "l2": False, "l3": False, "l0": False}}


def _code_version():
    """注入代码指纹（agent_knowledge.py 的 sha1 前 12 位），写进报告，便于判断两次跑分是否可比。"""
    try:
        with open(os.path.join(HERE, "agent_knowledge.py"), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()[:12]
    except OSError:
        return "unknown"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _key():
    txt = open(BOOTSTRAP, encoding="utf-8", errors="ignore").read()
    m = re.search(r"gw_bootstrap_\w+", txt)
    if not m:
        raise RuntimeError("引导 Key 缺失（BOOTSTRAP_CONFIG.txt）")
    return m.group(0)


class _Client:
    def __init__(self, key, base=BASE):
        self.key, self.base = key, base

    def _req(self, path, body=None, timeout=180):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="GET" if body is None else "POST")
        req.add_header("Authorization", "Bearer " + self.key)
        if data is not None:
            req.add_header("Content-Type", "application/json; charset=utf-8")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def universe(self):
        return self._req("/api/memory/universe", timeout=300)

    def preview(self, scope, q, pack=None):
        body = {"scope": scope, "q": q}
        if pack is not None:
            body["pack"] = pack
        return self._req("/api/agent/preview", body, timeout=180)


def _ndcg5(ranked_ids, rel):
    """二元相关的 nDCG@5。"""
    dcg = sum(1.0 / math.log2(i + 2) for i, cid in enumerate(ranked_ids[:5]) if cid in rel)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(rel), 5)))
    return dcg / ideal if ideal else 0.0


def _pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = max(0, min(len(s) - 1, int(round(p / 100.0 * len(s) + 0.5)) - 1))
    return s[idx]


def _load_golden(path=GOLDEN):
    rows = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln:
                rows.append(json.loads(ln))
    return rows


def _titles(cards_by_id, ids):
    return [((cards_by_id.get(cid) or {}).get("title") or cid)[:40] for cid in ids[:3]]


def _hit5(ids, rel):
    return any(c in rel for c in ids[:5])


def _pos_metrics(group):
    """group 每条含 row 与 ids（本口径的排序结果）。返回 n / recall@1 / recall@5 / mrr / ndcg@5。"""
    if not group:
        return {"n": 0, "recall@1": 0.0, "recall@5": 0.0, "mrr": 0.0, "ndcg@5": 0.0}
    r1 = r5 = rr = nd = 0.0
    for x in group:
        rel = set(x["row"]["relevant"])
        ids = x["ids"]
        if ids[:1] and ids[0] in rel:
            r1 += 1
        hit = next((i for i, cid in enumerate(ids[:5]) if cid in rel), None)
        if hit is not None:
            r5 += 1
            rr += 1.0 / (hit + 1)
        nd += _ndcg5(ids, rel)
    n = len(group)
    return {"n": n, "recall@1": r1 / n, "recall@5": r5 / n, "mrr": rr / n, "ndcg@5": nd / n}


def run(write=True, client=None, golden_path=GOLDEN):
    """跑全部评测查询，返回报告（与 run/quality/recall.json 同结构）。"""
    t0 = time.time()
    name = "recall"
    try:
        cli = client or _Client(_key())
        universe = cli.universe()
        cards_by_id = {c["id"]: c for c in universe["cards"]}
        rows = _load_golden(golden_path)
        if not rows:
            raise RuntimeError("评测集为空")
        errors = {"n": 0}

        def _call(scope, q, pack=None):
            try:
                return cli.preview(scope, q, pack=pack)
            except (OSError, ValueError, KeyError):
                errors["n"] += 1
                return None

        def _ids(resp):
            return [c["id"] for c in (resp or {}).get("cards") or []]

        res, lat = [], []
        for i, r in enumerate(rows):
            scope, q = r.get("scope") or "", r["query"]
            sampled = (i % PROD_EVERY == 0)
            prod = None
            if sampled:
                ts = time.perf_counter()
                prod = _call(scope, q)
                lat.append((time.perf_counter() - ts) * 1000.0)
            qual = _call(scope, q, QUAL)
            ung = _call(scope, q, UNGATED) if r.get("relevant") else None
            res.append({"row": r, "sampled": sampled, "prod_ids": _ids(prod),
                        "prod_timed_out": bool(prod and prod.get("timed_out")),
                        "ids": _ids(qual), "ungated_ids": _ids(ung),
                        "qual_l1_timeout": bool(qual and "l1" in (qual.get("timed_out") or []))})
            if (i + 1) % 10 == 0 or i + 1 == len(rows):
                print("[recall] %d/%d" % (i + 1, len(rows)), file=sys.stderr, flush=True)

        pos = [x for x in res if x["row"].get("relevant")]
        neg = [x for x in res if x["row"]["type"] == "negative"]
        fb = [x for x in res if x["row"].get("forbidden")]
        sampled_rows = [x for x in res if x["sampled"]]

        overall = _pos_metrics(pos)
        neg_rate = (sum(1 for x in neg if x["ids"]) / len(neg)) if neg else 0.0
        neg_cards = (sum(len(x["ids"]) for x in neg) / len(neg)) if neg else 0.0
        leak_rows = [x for x in fb if set(x["row"]["forbidden"]) & (set(x["ids"]) | set(x["prod_ids"]))]
        leaks = len(leak_rows)

        prod_pos = [x for x in pos if x["sampled"]]
        prod = _pos_metrics([{"row": x["row"], "ids": x["prod_ids"]} for x in prod_pos])
        prod_neg = [x for x in neg if x["sampled"]]
        prod_neg_rate = (sum(1 for x in prod_neg if x["prod_ids"]) / len(prod_neg)) if prod_neg else 0.0
        prod_timeout_rate = (sum(1 for x in sampled_rows if x["prod_timed_out"]) / len(sampled_rows)) \
            if sampled_rows else 0.0

        ung_r5 = sum(1 for x in pos if _hit5(x["ungated_ids"], set(x["row"]["relevant"])))
        filt_missed = sum(1 for x in pos if _hit5(x["ungated_ids"], set(x["row"]["relevant"]))
                          and not _hit5(x["ids"], set(x["row"]["relevant"])))

        groups = {}
        for t in ("paraphrase", "exact", "cross_team"):
            groups[t] = _pos_metrics([x for x in pos if x["row"]["type"] == t])
        groups["negative"] = {"n": len(neg), "noise_rate": neg_rate, "cards_per_query": neg_cards}

        score = 100.0 * (0.5 * overall["recall@5"] + 0.3 * overall["mrr"] + 0.2 * (1.0 - neg_rate))
        ok = overall["recall@5"] >= RECALL_OK and neg_rate <= NOISE_OK
        # 有效性：质量口径下 L1 检索超时的比例过高，说明代理检索停滞，这次分数不可用于比较
        l1_timeout_rate = (sum(1 for x in res if x["qual_l1_timeout"]) / len(res)) if res else 0.0
        valid = l1_timeout_rate <= 0.5
        if not valid:
            ok = False

        items_fail, items_pass = [], []
        for x in res:
            r, qid = x["row"], x["row"]["qid"]
            rel = set(r.get("relevant") or [])
            if not x["sampled"]:
                tag = "生产口径：未抽样"
            elif x["prod_timed_out"] and not x["prod_ids"]:
                tag = "生产口径：检索超时被丢弃"
            elif _hit5(x["prod_ids"], rel):
                tag = "生产口径：命中"
            else:
                tag = "生产口径：未命中"
            if r["type"] == "negative":
                if x["ids"]:
                    items_fail.append({"id": qid, "ok": False,
                                       "detail": "负例误召回 %d 张：%s（%s）" % (
                                           len(x["ids"]), "；".join(_titles(cards_by_id, x["ids"])), tag)})
                else:
                    items_pass.append({"id": qid, "ok": True, "detail": "负例无过门槛结果（%s）" % tag})
            elif r.get("forbidden"):
                if x in leak_rows:
                    items_fail.append({"id": qid, "ok": False,
                                       "detail": "越权召回（须为 0）：私有卡出现在该 scope 前列：%s" % "；".join(
                                           _titles(cards_by_id, x["ids"] or x["prod_ids"]))})
                else:
                    items_pass.append({"id": qid, "ok": True, "detail": "越权检查通过（%s）" % tag})
            else:
                tgt = "；".join(_titles(cards_by_id, r["relevant"]))
                hit = next((i for i, cid in enumerate(x["ids"][:5]) if cid in rel), None)
                if hit is not None:
                    items_pass.append({"id": qid, "ok": True,
                                       "detail": "[%s] 质量口径排第 %d；%s；目标：%s" % (
                                           r["type"], hit + 1, tag, tgt)})
                else:
                    u_rank = next((i + 1 for i, cid in enumerate(x["ungated_ids"]) if cid in rel), None)
                    items_fail.append({"id": qid, "ok": False,
                                       "detail": "[%s] %s；未召回；目标：%s；质量口径前3：%s；去门槛排名：%s" % (
                                           r["type"], tag, tgt,
                                           "；".join(_titles(cards_by_id, x["ids"])) or "（无）",
                                           u_rank if u_rank else "未进前10")})
        items = (items_fail + items_pass)[:200]

        metrics = {
            "recall@1": round(overall["recall@1"], 4),
            "recall@5": round(overall["recall@5"], 4),
            "mrr": round(overall["mrr"], 4),
            "ndcg@5": round(overall["ndcg@5"], 4),
            "noise_rate": round(neg_rate, 4),
            "noise_cards_per_neg": round(neg_cards, 3),
            "positive_n": len(pos),
            "negative_n": len(neg),
            "total_n": len(res),
            "leaks": leaks,
            "prod.sample_n": len(sampled_rows),
            "prod.recall@1": round(prod["recall@1"], 4),
            "prod.recall@5": round(prod["recall@5"], 4),
            "prod.mrr": round(prod["mrr"], 4),
            "prod.noise_rate": round(prod_neg_rate, 4),
            "prod.timeout_rate": round(prod_timeout_rate, 4),
            "ungated.recall@5": round(ung_r5 / len(pos), 4) if pos else 0.0,
            "filter_missed_rate": round(filt_missed / len(pos), 4) if pos else 0.0,
            "call_errors": errors["n"],
            "lat_p50_ms": round(statistics.median(lat), 1) if lat else 0.0,
            "lat_p95_ms": round(_pct(lat, 95), 1),
            "lat_workers": WORKERS,
            "valid": 1 if valid else 0,
            "qual.l1_timeout_rate": round(l1_timeout_rate, 4),
        }
        for t, gm in groups.items():
            for kk, vv in gm.items():
                metrics["%s.%s" % (t, kk)] = round(vv, 4) if isinstance(vv, float) else vv

        p2 = lambda v: "%.2f" % v
        summary = ("" if valid else "【基准无效：代理检索停滞，质量口径 L1 超时率 %s，本次分数不可比】" % p2(l1_timeout_rate)) + (
                   "质量口径（超时放宽到 %dms）：recall@1 %s、recall@5 %s、MRR %s、nDCG@5 %s；负例噪声 %s（%d 条）；"
                   "越权泄漏 %d（须为 0）。生产口径（默认超时，抽样 %d 条）：recall@5 %s，超时丢弃率 %s。"
                   "去门槛排序 recall@5 %s，门槛/过滤误杀率 %s；未命中 %d/%d；调用失败 %d 次；代码指纹 %s" % (
                       QUAL_TIMEOUT_MS, p2(overall["recall@1"]), p2(overall["recall@5"]), p2(overall["mrr"]),
                       p2(overall["ndcg@5"]), p2(neg_rate), len(neg), leaks,
                       len(sampled_rows), p2(prod["recall@5"]), p2(prod_timeout_rate),
                       p2(ung_r5 / len(pos)) if pos else "0.00", p2(filt_missed / len(pos)) if pos else "0.00",
                       len(items_fail), len(res), errors["n"], _code_version()))
        report = {"name": name, "ts": _now(), "ok": bool(ok), "score": round(score, 1),
                  "summary": summary, "metrics": metrics, "items": items,
                  "duration_ms": int((time.time() - t0) * 1000)}
    except (OSError, ValueError, RuntimeError, KeyError) as e:
        report = {"name": name, "ts": _now(), "ok": False, "score": 0.0,
                  "summary": "召回评测未能完成：%s" % type(e).__name__,
                  "metrics": {}, "items": [{"id": "run", "ok": False, "detail": str(e)[:200]}],
                  "duration_ms": int((time.time() - t0) * 1000)}

    if write:
        os.makedirs(QDIR, exist_ok=True)
        with open(os.path.join(QDIR, name + ".json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        with open(os.path.join(QDIR, name + ".history.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report


if __name__ == "__main__":
    rep = run(write=True)
    print("[recall] score=%s ok=%s" % (rep["score"], rep["ok"]))
    print(rep["summary"])
    sys.exit(0 if rep["ok"] else 1)
