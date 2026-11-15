# -*- coding: utf-8 -*-
"""Q6 统一上下文预算：从注入日志统计截断率与预算利用率，写 run/quality/budget.json（统一报告契约）。

用法：python proxy/agent_knowledge_budget.py [--n 500]
- 读 agent_knowledge.INJ_LOG（代理的注入日志，最近 N 条，默认 500）。
- 新条目带 budget 字段（allocate 的明细）：按真实的 want / given 统计截断字数。
- 旧条目没有 budget 字段：按块长度近似——假定预算为服务端上限 8000，块长 ≥ 95% 的记为可能截断，
  并在 summary 注明「估计」。旧条目不统计各段截断字数。
- 评分 score = 100 * (1 - 截断注入占比) * 利用率因子。利用率因子 = clamp(1 - 0.5*|利用率均值 - 0.6|, 0.5, 1)：
  利用率在 60% 附近最理想；太低说明预算给多了（块里几乎没有内容，浪费上下文），太高说明几乎必截。
  偏离 0.1 扣 5%，最低 0.5。
- ok = 截断注入占比 < 10%。
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
QUAL_DIR = os.path.join(ROOT, "run", "quality")
LEGACY_TOTAL = 8000          # 旧日志没有预算字段时假定的预算（服务端上限）
LEGACY_CUT_RATIO = .95       # 旧日志：块长 ≥ 这个比例 × 预算，记为可能截断
UTIL_IDEAL = .6              # 利用率理想值
UTIL_TOL = .1                # 每偏离这么多扣一档
UTIL_STEP = .05              # 每档扣多少
OK_LIMIT = .10               # 截断注入占比低于它才算 ok
ITEMS_MAX = 200


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_entries(path, n):
    """读日志最后 n 行（不存在返回空列表）。坏行跳过。"""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()[-max(1, int(n)):]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


def _one(e):
    """把一条注入日志解析成统一结构；没有注入（chars 为空或 0）返回 None。"""
    chars = e.get("chars") or 0
    if not chars:
        return None
    b = e.get("budget")
    if isinstance(b, dict) and b.get("sections") is not None:
        secs = b.get("sections") or []
        total = b.get("total")
        used = int(b.get("used") or 0)
        cut = sum(max(0, int(s.get("want", 0)) - int(s.get("given", 0))) for s in secs)
        return {"est": False, "total": total, "used": used, "cut": cut, "secs": secs,
                "truncated": any(s.get("truncated") for s in secs), "at": e.get("at")}
    # 旧条目：只有块长，按近似估计
    est_cut = chars >= LEGACY_CUT_RATIO * LEGACY_TOTAL
    return {"est": True, "total": LEGACY_TOTAL, "used": chars, "cut": 0, "secs": [],
            "truncated": est_cut, "at": e.get("at")}


def compute(entries):
    """纯计算：返回 (metrics, 逐条明细)。不读写文件。"""
    rows = [r for r in (_one(e) for e in entries) if r]
    n = len(rows)
    with_budget = [r for r in rows if r["total"]]
    legacy = [r for r in rows if r["est"]]
    trunc = [r for r in rows if r["truncated"]]
    trunc_ratio = (len(trunc) / n) if n else 0.0
    utils = [min(1.0, r["used"] / r["total"]) for r in with_budget if r["total"] > 0]
    util_mean = (sum(utils) / len(utils)) if utils else 0.0
    util_factor = max(.5, min(1.0, 1 - UTIL_STEP * abs(util_mean - UTIL_IDEAL) / UTIL_TOL))
    cut_by = {}
    for r in with_budget:
        for s in r["secs"]:
            cut_by.setdefault(s["name"], []).append(max(0, int(s.get("want", 0)) - int(s.get("given", 0))))
    cut_avg = {k: round(sum(v) / len(v), 1) for k, v in cut_by.items()}
    cut_avg_all = round(sum(r["cut"] for r in with_budget) / len(with_budget), 1) if with_budget else 0.0
    score = round(100 * (1 - trunc_ratio) * util_factor, 1) if n else 0.0
    metrics = {"injections": n, "with_budget": len(with_budget), "legacy_estimated": len(legacy),
               "truncated": len(trunc), "trunc_ratio": round(trunc_ratio, 4),
               "util_mean": round(util_mean, 4), "util_factor": round(util_factor, 4),
               "cut_avg_chars": cut_avg_all, "cut_avg_by_section": cut_avg}
    return metrics, rows


def build_report(entries, log_path, n, duration_ms=0):
    """按统一报告契约组装 budget 对象（ts / ok / score / summary / metrics / items）。"""
    metrics, rows = compute(entries)
    if not metrics["injections"]:
        summary = "最近 %d 条日志里没有注入记录，无法评估预算" % len(entries)
        return {"name": "budget", "ts": _now(), "ok": False, "score": 0.0, "summary": summary,
                "metrics": metrics, "items": [], "duration_ms": duration_ms}
    tr = metrics["trunc_ratio"]
    ok = tr < OK_LIMIT
    score = round(100 * (1 - tr) * metrics["util_factor"], 1)
    est_note = "（其中 %d 条为旧日志，按块长估计）" % metrics["legacy_estimated"] if metrics["legacy_estimated"] else ""
    summary = ("最近 %d 条注入中 %d 条被截断（%.1f%%），利用率均值 %.0f%%，平均截断 %.0f 字，评分 %.1f%s"
               % (metrics["injections"], metrics["truncated"], tr * 100, metrics["util_mean"] * 100,
                  metrics["cut_avg_chars"], score, est_note))
    items = []
    for r in reversed(rows):                     # 最近的在前；失败项优先
        if r["truncated"]:
            detail = "截断" + ("（估计）" if r["est"] else "：" + "、".join(
                "%s少%d字" % (s["name"], max(0, int(s.get("want", 0)) - int(s.get("given", 0))))
                for s in r["secs"] if s.get("truncated")))
            items.append({"id": r.get("at"), "ok": False, "detail": detail})
    for r in reversed(rows):
        if len(items) >= ITEMS_MAX:
            break
        if not r["truncated"]:
            items.append({"id": r.get("at"), "ok": True,
                          "detail": "未截断，利用率 %.0f%%" % (min(1.0, r["used"] / r["total"]) * 100
                                                           if r["total"] else 0)})
    return {"name": "budget", "ts": _now(), "ok": ok,
            "score": score,
            "summary": summary, "metrics": metrics, "items": items[:ITEMS_MAX],
            "duration_ms": duration_ms}


def write(report, outdir=QUAL_DIR):
    """写 budget.json（最近一次）并追加 budget.history.jsonl（每次一行）。"""
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "budget.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, "budget.history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8")      # Windows 控制台默认编码会把中文打成乱码
    except (AttributeError, ValueError):
        pass
    n = 500
    if "--n" in argv:
        n = int(argv[argv.index("--n") + 1])
    t0 = time.time()
    sys.path.insert(0, HERE)
    import agent_knowledge as ak          # 只为拿到注入日志的路径，与代理写的是同一个文件
    entries = load_entries(ak.INJ_LOG, n)
    report = build_report(entries, ak.INJ_LOG, n, duration_ms=int((time.time() - t0) * 1000))
    write(report)
    m = report["metrics"]
    print("%s | ok=%s score=%s | %s" % (ak.INJ_LOG, report["ok"], report["score"], report["summary"]))
    print("截断率 %.1f%%  利用率均值 %.1f%%  截断段平均字数 %s" % (m["trunc_ratio"] * 100, m["util_mean"] * 100,
                                                     m["cut_avg_by_section"] or "（旧日志无分段数据）"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
