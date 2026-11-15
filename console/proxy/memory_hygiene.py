# -*- coding: utf-8 -*-
"""记忆卫生（hygiene，005 质量体检 · Q2）。

四类候选：
  duplicate 近重复：同归属范围内，标题+正文开头的字符二元组向量余弦 ≥ DUP_SIM，且没有相反信号。
  conflict  冲突：同主题（全文或标题相似），但出现相反信号（版本/数值/路径不同，或启用禁用等对立词）。
  stale     过期：超过 STALE_DAYS 天未更新，且注入日志里没有它。
  forget    低价值：正文很短、无关键词、超过 FORGET_DAYS 天未更新，且注入日志里没有它。

豁免：pinned 或 importance ≥ HIGH_IMPORTANCE 的卡片不会被列为要删 / 要改的对象。
默认只出建议，不改任何东西。只有 apply --yes 才会删卡：走代理 DELETE /api/memory/cards/<id>，
卡片进回收站，可用 POST /api/memory/cards/restore 恢复。conflict 目前只出建议（代理没有 superseded 字段）。

用法（在 F:\\memory_console 下执行）：
  python proxy\\memory_hygiene.py scan
  python proxy\\memory_hygiene.py apply --ids <建议id ...>          # dry-run：只打印计划，不联网
  python proxy\\memory_hygiene.py apply --ids <建议id ...> --yes    # 真正执行（先重新扫描核对）

引导 Key 从 F:\\memory_plus\\gateway\\BOOTSTRAP_CONFIG.txt 正则读取，从不打印。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone

import numpy as np

# ---------------------------------------------------------------------------
# 常量（阈值全部在这里，改阈值只改这里）
# ---------------------------------------------------------------------------
BASE = "http://127.0.0.1:8200"
MEMORY_ROOT = r"F:\memory_plus"
BOOTSTRAP_FILE = os.path.join(MEMORY_ROOT, "gateway", "BOOTSTRAP_CONFIG.txt")
INJ_LOG = os.path.join(MEMORY_ROOT, ".runtime", "vector", "injections.jsonl")
INDEX_FILE = os.path.join(MEMORY_ROOT, ".runtime", "vector", "index.json")   # 只读：取完整正文（宇宙接口只给前 160 字）
INJ_TAIL = 5000                                   # 注入日志只读最近这么多行（与 memory_constellation 一致）
QUALITY_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "run", "quality"))

DUP_SIM = 0.97           # 近重复：全文 IDF 加权字符二元组余弦 ≥ 此值（且无相反信号）。真实库扫描对比：0.92 时 135 组是「相似但不同」，0.97 时 73 组、0.985 时 49 组，取 0.97 兼顾召回
TOPIC_SIM = 0.75         # 同主题：全文余弦 ≥ 此值，且有相反信号 → 冲突（只看全文，不看标题：同标题的卡片太多）
STALE_DAYS = 120         # 过期：未更新超过这么多天
FORGET_DAYS = 90         # 低价值：未更新超过这么多天
FORGET_MAX_LEN = 40      # 低价值：正文不足这么多字（且无关键词）
HIGH_IMPORTANCE = 3      # importance ≥ 此值豁免
DIM = 2048               # 字符二元组哈希维度
BLOCK = 1024             # 两两相似度分块大小，控制内存
PENALTY_SCALE = 200      # 扣分系数：问题卡占比 × 权重 × 200
W_DUP_CONFLICT = 1.0     # 重复 / 冲突卡的权重（最重）
W_STALE = 0.5
W_FORGET = 0.3
OK_RATIO = 0.05          # 重复 + 冲突卡占比 < 5% 才算及格
ITEMS_MAX = 200
TITLE_SHOW = 60

# 相反信号：同一主题的两张卡，各自带的这些词不一样，就可能结论矛盾
_VER_RE = re.compile(r"(?<![\d.])v?\d+(?:\.\d+){1,3}(?![\d.])")
_NUM_RE = re.compile(r"(?<![\d.\-])(\d+(?:\.\d+)?)\s*(个|条|秒|分钟|小时|天|次|元|%|GB|MB|KB|端口|轮|张|字|项|步|岁)")
_FRAC_RE = re.compile(r"\[?\s*\d+\s*/\s*\d+\s*\]?")
_POLAR = (("启用", "禁用"), ("开启", "关闭"), ("打开", "关闭"), ("允许", "禁止"),
          ("必须", "禁止"), ("自动", "手动"), ("保留", "删除"))


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _now_dt():
    return datetime.now(timezone.utc)


def _now_str():
    return _now_dt().strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(s):
    """解析 2026-08-17T21:17:25Z 这类时间，失败返回 None（调用方据此跳过时间判定）。"""
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def _norm(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


def _bigrams(s):
    s = _norm(s)
    return [s[i:i + 2] for i in range(len(s) - 1)] or ([s] if s else [])


def _idf(recs):
    """全库字符二元组的逆文档频率：常见组合（「的一」「数据」）权重低，稀有组合权重高。
    不加这一步，中文文本之间的余弦普遍偏高，同主题判定会大面积误报。"""
    import math
    df = {}
    for r in recs:
        for g in set(_bigrams(r["text"])):
            df[g] = df.get(g, 0) + 1
    n = len(recs) + 1
    return {g: math.log(n / (d + 1)) + 1.0 for g, d in df.items()}


def _hvec(text, idf=None):
    """字符二元组（按 idf 加权）哈希成 DIM 维向量，再做 L2 归一化：点积即余弦。crc32 保证跨进程稳定。"""
    v = np.zeros(DIM, dtype=np.float32)
    for g in _bigrams(text):
        w = idf.get(g, 1.0) if idf else 1.0
        v[zlib.crc32(g.encode("utf-8")) % DIM] += w
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _exempt(c):
    return bool(c.get("pinned")) or int(c.get("importance") or 0) >= HIGH_IMPORTANCE


def _contradictions(a_text, b_text):
    """两段文字之间的相反信号。返回原因列表；空列表表示没有相反信号。"""
    reasons = []
    a_text, b_text = _FRAC_RE.sub(" ", a_text), _FRAC_RE.sub(" ", b_text)   # 去掉分块序号 [3/31]、1/2 这类，不当成数值
    # 版本号按集合比较（路径太常见、差异多半是正常的，不算相反信号）
    va, vb = set(_VER_RE.findall(a_text)), set(_VER_RE.findall(b_text))
    if va and vb and not (va & vb):
        reasons.append("版本不同：%s / %s" % ("、".join(sorted(va)[:3]), "、".join(sorted(vb)[:3])))
    # 数值按单位分别比较：同一单位下两边都出现、但数字没有交集，才算矛盾（避免「30 秒」掩盖「20 条 / 50 条」）
    na, nb = {}, {}
    for num, unit in _NUM_RE.findall(a_text):
        na.setdefault(unit, set()).add(num)
    for num, unit in _NUM_RE.findall(b_text):
        nb.setdefault(unit, set()).add(num)
    for unit in sorted(set(na) & set(nb)):
        if not (na[unit] & nb[unit]):
            reasons.append("数值不同（%s）：%s / %s" % (unit, "、".join(sorted(na[unit])[:3]),
                                                  "、".join(sorted(nb[unit])[:3])))
    for p, n in _POLAR:
        pa, na, pb, nb = p in a_text, n in a_text, p in b_text, n in b_text
        if (pa and not na and nb and not pb) or (pb and not nb and na and not pa):
            reasons.append("对立词：「%s」对「%s」" % (p, n))
    return reasons


_SERIES_RE = re.compile(r"\[\s*\d+\s*/\s*\d+\s*\]|(?:^|/)\d+[_\-]|merged_\d+|-\d{2,}")


def _is_series(title):
    """标题带分卷 / 序号标记（[9/44]、01_、merged_026 等）：同一系列的不同分卷，数值差异是内容本身，不算冲突。"""
    return bool(_SERIES_RE.search(str(title or "")))


def _signature(text):
    """数值与版本标记的指纹：判重复时要求两张卡的指纹完全一致（一边有数字、另一边没有，不算一致）。"""
    t = _FRAC_RE.sub(" ", text)
    return (frozenset(_NUM_RE.findall(t)), frozenset(_VER_RE.findall(t)))


def pair_kind(full_sim, reasons, same_signature=True):
    """两张卡的判定（纯函数，便于测阈值边界）。返回 'dup' / 'conflict' / None。
    同文但数值 / 版本指纹不一致：有相反信号算冲突，只是缺失一边的数字则不判（既不重复也不冲突）。"""
    if full_sim >= DUP_SIM:
        if reasons:
            return "conflict"
        return "dup" if same_signature else None
    if full_sim >= TOPIC_SIM and reasons:
        return "conflict"
    return None


def _prep(cards, full_text=None):
    recs = []
    for c in cards:
        cid = str(c.get("id") or "")
        if not cid:
            continue
        title = str(c.get("title") or "")
        content = str(full_text.get(cid, c.get("content") or "")) if full_text else str(c.get("content") or "")
        recs.append({
            "id": cid, "title": title, "content": content,
            "keywords": c.get("keywords") or [],
            "owner": str(c.get("owner") or ""), "team": str(c.get("team_id") or ""),
            "modified": c.get("modified") or "", "importance": int(c.get("importance") or 0),
            "pinned": bool(c.get("pinned")), "text": title + "。" + content,
        })
    return recs


# ---------------------------------------------------------------------------
# 核心：scan（纯函数，输入卡片列表，不联网、不写盘）
# ---------------------------------------------------------------------------
def scan(cards, *, now=None, injected_ids=None, log_start=None, full_text=None):
    """cards：universe 里的卡片列表（字段：id/title/content/keywords/owner/team_id/modified/importance/pinned）。
    injected_ids：注入日志里出现过的卡片 id 集合；log_start：注入日志最早一条的时间（用来判断日志够不够长）。
    返回 {"suggestions": [...], "stats": {...}}。"""
    now = now or _now_dt()
    injected = set(injected_ids or ())
    recs = _prep(cards, full_text)
    by_id = {r["id"]: r for r in recs}
    idf = _idf(recs)
    days_covered = (now - log_start).days if log_start else 0
    covered = days_covered >= STALE_DAYS            # 日志够长：才能说「从未被注入」
    pairs_checked = 0
    series_skipped = 0

    # ---- 1. 两两比较（只在同一归属范围内） ----
    scopes = {}
    for r in recs:
        scopes.setdefault((r["owner"], r["team"]), []).append(r)
    dup_edges, conflict_pairs = [], []
    for members in scopes.values():
        n = len(members)
        if n < 2:
            continue
        X = np.stack([_hvec(r["text"], idf) for r in members])
        for i0 in range(0, n, BLOCK):
            i1 = min(n, i0 + BLOCK)
            Sf = X[i0:i1] @ X.T
            rows, cols = np.nonzero(Sf >= TOPIC_SIM)
            for rr, cc in zip(rows.tolist(), cols.tolist()):
                i, j = i0 + rr, cc
                if j <= i:
                    continue
                pairs_checked += 1
                a, b = members[i], members[j]
                fs = float(Sf[rr, cc])
                reasons = _contradictions(a["text"], b["text"])
                kind = pair_kind(fs, reasons, _signature(a["text"]) == _signature(b["text"]))
                if kind == "conflict" and (_is_series(a["title"]) or _is_series(b["title"])):
                    kind = None                       # 同系列分卷：不算冲突
                    series_skipped += 1
                if kind == "dup":
                    dup_edges.append((a["id"], b["id"], fs))
                elif kind == "conflict":
                    conflict_pairs.append((a["id"], b["id"], fs, reasons))

    suggestions = []

    # ---- 2. 重复：并查集成组，组内保留信息更全 / 更新的一张 ----
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    sim_min = {}
    for a, b, s in dup_edges:
        parent[find(a)] = find(b)
    for a, b, s in dup_edges:
        root = find(a)
        sim_min[root] = min(sim_min.get(root, 1.0), s)
    groups = {}
    for cid in list(parent):
        groups.setdefault(find(cid), []).append(cid)
    rep = {}                                          # 每张卡所在重复簇的代表（保留的那张）；冲突比较时用代表
    for root, ids in groups.items():
        ids = sorted(ids)
        keep_pool = sorted(ids, key=lambda i: (by_id[i]["pinned"], by_id[i]["importance"],
                                               len(by_id[i]["content"]), by_id[i]["modified"], i), reverse=True)
        keep = keep_pool[0]
        for i in ids:
            rep[i] = keep
        remove = [i for i in keep_pool[1:] if not _exempt(by_id[i])]
        if not remove:
            continue
        conf = round(min(0.99, sim_min.get(root, DUP_SIM)), 2)
        suggestions.append(_sug("duplicate", ids, keep, remove,
                                "近重复（字符相似度 ≥ %.2f，同归属范围），保留「%s」" % (DUP_SIM, _short(by_id[keep]["title"])),
                                conf, "trash", by_id))

    # ---- 3. 冲突：同主题 + 相反信号。保留较新的，旧的只出建议 ----
    seen_conf = set()
    for a0, b0, sim, reasons in conflict_pairs:
        a, b = rep.get(a0, a0), rep.get(b0, b0)
        if a == b or tuple(sorted((a, b))) in seen_conf:   # 同一簇内部不算冲突；同一对代表只报一次
            continue
        seen_conf.add(tuple(sorted((a, b))))
        ra, rb = by_id[a], by_id[b]
        newer_first = sorted([ra, rb], key=lambda c: (c["modified"], len(c["content"]), c["id"]), reverse=True)
        keep, old = newer_first[0]["id"], newer_first[1]["id"]
        if _exempt(by_id[old]):
            continue
        conf = round(min(0.9, sim * 0.85), 2)
        suggestions.append(_sug("conflict", [a, b], keep, [old],
                                "同主题结论可能矛盾（%s）；建议保留较新的「%s」，旧的「%s」标记为被取代"
                                % ("；".join(reasons[:3]), _short(ra["title"] if keep == a else rb["title"]),
                                   _short(rb["title"] if keep == a else ra["title"])),
                                conf, "suggest_supersede", by_id))

    # ---- 4. 过期 / 5. 低价值 ----
    for r in recs:
        if _exempt(r) or r["id"] in injected:
            continue
        ts = _parse_ts(r["modified"])
        if ts is None:
            continue                                  # 没有时间戳就不判时间
        age = (now - ts).days
        if age > STALE_DAYS:
            base = min(0.9, 0.5 + (age - STALE_DAYS) / 730.0)
            conf = round(base * (1.0 if covered else 0.6), 2)
            suggestions.append(_sug("stale", [r["id"]], None, [r["id"]],
                                    "%d 天未更新，注入日志%s里没有它（日志覆盖 %d 天）"
                                    % (age, "" if covered else "窗口内", days_covered),
                                    conf, "trash", by_id))
        if age > FORGET_DAYS and len(r["content"]) < FORGET_MAX_LEN and not r["keywords"]:
            conf = round(0.6 * (1.0 if covered else 0.6), 2)
            suggestions.append(_sug("forget", [r["id"]], None, [r["id"]],
                                    "正文只有 %d 字、无关键词，%d 天未更新，注入日志里没有它"
                                    % (len(r["content"]), age), conf, "trash", by_id))

    suggestions.sort(key=lambda s: (s["category"], -s["confidence"], s["id"]))
    stats = _stats(recs, suggestions, pairs_checked, scopes, injected, days_covered, covered)
    stats["series_skipped_pairs"] = series_skipped
    stats["full_text"] = bool(full_text)
    return {"suggestions": suggestions, "stats": stats}


def _short(t):
    t = str(t or "")
    return t if len(t) <= TITLE_SHOW else t[:TITLE_SHOW] + "…"


def _sug(category, card_ids, keep, remove, reason, conf, action, by_id):
    cid_key = category + "|" + ",".join(sorted(card_ids))
    return {
        "id": {"duplicate": "dup", "conflict": "cfl", "stale": "sta", "forget": "fgt"}[category]
              + "-" + hashlib.sha1(cid_key.encode("utf-8")).hexdigest()[:12],
        "category": category,
        "card_ids": sorted(card_ids),
        "keep": keep,
        "remove": remove,
        "reason": reason,
        "confidence": conf,
        "action": action,
        "titles": {i: _short(by_id[i]["title"]) for i in card_ids},
    }


def _stats(recs, suggestions, pairs_checked, scopes, injected, days_covered, covered):
    n = len(recs)
    cats = {"duplicate": 0, "conflict": 0, "stale": 0, "forget": 0}
    for s in suggestions:
        cats[s["category"]] += 1
    dc_ids, st_ids, fg_ids = set(), set(), set()
    for s in suggestions:
        if s["category"] in ("duplicate", "conflict"):
            dc_ids.update(s["remove"])
        elif s["category"] == "stale":
            st_ids.update(s["remove"])
        else:
            fg_ids.update(s["remove"])
    r_dc = len(dc_ids) / n if n else 0.0
    r_st = len(st_ids) / n if n else 0.0
    r_fg = len(fg_ids) / n if n else 0.0
    return {
        "cards": n, "scopes": len(scopes), "pairs_checked": pairs_checked,
        "suggestions": cats,
        "dup_conflict_cards": len(dc_ids), "stale_cards": len(st_ids), "forget_cards": len(fg_ids),
        "dup_conflict_ratio": round(r_dc, 4), "stale_ratio": round(r_st, 4), "forget_ratio": round(r_fg, 4),
        "exempt_cards": sum(1 for r in recs if _exempt(r)),
        "injected_cards": len(injected), "log_days_covered": days_covered,
        "log_covers_stale_window": covered,
        "thresholds": {"DUP_SIM": DUP_SIM, "TOPIC_SIM": TOPIC_SIM,
                       "STALE_DAYS": STALE_DAYS, "FORGET_DAYS": FORGET_DAYS, "FORGET_MAX_LEN": FORGET_MAX_LEN,
                       "HIGH_IMPORTANCE": HIGH_IMPORTANCE},
    }


def score_from(stats):
    """分数 = 100 - 惩罚。惩罚 = PENALTY_SCALE × (重复冲突占比×1.0 + 过期占比×0.5 + 低价值占比×0.3)，封顶 100。
    ok = 重复 + 冲突卡占比 < OK_RATIO（5%）。"""
    pen = PENALTY_SCALE * (stats["dup_conflict_ratio"] * W_DUP_CONFLICT
                           + stats["stale_ratio"] * W_STALE + stats["forget_ratio"] * W_FORGET)
    score = round(max(0.0, 100.0 - min(100.0, pen)), 1)
    ok = stats["dup_conflict_ratio"] < OK_RATIO
    return score, ok


# ---------------------------------------------------------------------------
# 读库（只读：GET 宇宙接口 + 读注入日志文件尾部）
# ---------------------------------------------------------------------------
def bootstrap_key():
    """引导 Key 只在内存里用，绝不打印。"""
    with open(BOOTSTRAP_FILE, encoding="utf-8", errors="ignore") as f:
        m = re.search(r"gw_bootstrap_\w+", f.read())
    if not m:
        raise SystemExit("找不到引导 Key（已忽略文件内容，未打印）")
    return m.group(0)


def _call(method, path, key, body=None, timeout=120):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + key)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:300]}


def fetch_cards(key):
    status, d = _call("GET", "/api/memory/universe", key)
    if status != 200 or not isinstance(d, dict) or "cards" not in d:
        raise SystemExit("读取卡片失败：HTTP %s" % status)
    return d["cards"]


def load_full_contents(path=INDEX_FILE):
    """只读：从库快照取每张卡的完整正文。失败返回 None（调用方退回宇宙接口的 160 字预览，并在统计里注明）。"""
    try:
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return None
    out = {}
    for it in items if isinstance(items, list) else []:
        d = it.get("data") if isinstance(it, dict) else None
        if isinstance(d, dict) and d.get("id"):
            out[str(d["id"])] = str(d.get("content") or "")
    return out or None


def load_injections(path=INJ_LOG, tail=INJ_TAIL):
    """注入日志尾部：返回 (出现过的卡片 id 集合, 日志最早一条的时间, 有效行数)。文件不存在返回空。"""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()[-max(1, int(tail)):]
    except OSError:
        return set(), None, 0
    ids, first, n = set(), None, 0
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        n += 1
        if first is None:
            first = _parse_ts(r.get("at"))
        for c in r.get("cards") or []:
            if isinstance(c, dict) and c.get("id"):
                ids.add(str(c["id"]))
    return ids, first, n


def run_scan(key=None):
    """读库 + 扫描（不写盘）。供 CLI 和 apply --yes 复用。"""
    key = key or bootstrap_key()
    cards = fetch_cards(key)
    injected, first, n = load_injections()
    full = load_full_contents()
    res = scan(cards, injected_ids=injected, log_start=first, full_text=full)
    res["stats"]["injection_log_lines"] = n
    res["cards_by_id"] = {c["id"]: c for c in cards}
    return res


# ---------------------------------------------------------------------------
# 写结果：run/quality/hygiene.json（统一契约）、hygiene.suggestions.json、hygiene.history.jsonl
# ---------------------------------------------------------------------------
def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def write_report(res, duration_ms):
    stats, sugs = res["stats"], res["suggestions"]
    score, ok = score_from(stats)
    c = stats["suggestions"]
    summary = ("扫描 %d 张卡：重复 %d 组、冲突 %d 组、过期 %d 张、低价值 %d 张；"
               "重复+冲突卡占比 %.2f%%（及格线 %d%%），分数 %.1f"
               % (stats["cards"], c["duplicate"], c["conflict"], c["stale"], c["forget"],
                  stats["dup_conflict_ratio"] * 100, int(OK_RATIO * 100), score))
    items = []
    for s in sugs[:ITEMS_MAX]:
        items.append({"id": s["id"], "ok": False, "detail": "[%s] %s" % (s["category"], s["reason"])})
    ts = _now_str()
    report = {"name": "hygiene", "ts": ts, "ok": ok, "score": score, "summary": summary,
              "metrics": stats, "items": items, "duration_ms": int(duration_ms)}
    os.makedirs(QUALITY_DIR, exist_ok=True)
    _write_json(os.path.join(QUALITY_DIR, "hygiene.json"), report)
    _write_json(os.path.join(QUALITY_DIR, "hygiene.suggestions.json"),
                {"generated_at": ts, "suggestions": sugs})
    with open(os.path.join(QUALITY_DIR, "hygiene.history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")
    return report


# ---------------------------------------------------------------------------
# apply：只执行指定建议；删除只走 DELETE（进回收站）；没有 --yes 只做 dry-run
# ---------------------------------------------------------------------------
APPLY_LOG = os.path.join(QUALITY_DIR, "hygiene.apply.jsonl")


def _load_cached_suggestions():
    try:
        with open(os.path.join(QUALITY_DIR, "hygiene.suggestions.json"), encoding="utf-8") as f:
            return json.load(f)["suggestions"]
    except (OSError, ValueError, KeyError):
        return None


def plan_apply(suggestions, ids):
    """把选中的建议翻译成要删的卡片。返回 (targets: [(card_id, suggestion_id)], notes: [str])。"""
    by_sid = {s["id"]: s for s in suggestions}
    targets, notes, seen = [], [], set()
    for sid in ids:
        s = by_sid.get(sid)
        if s is None:
            notes.append("%s：找不到这条建议（可能已失效，请重新 scan）" % sid)
            continue
        if s["category"] == "conflict":
            notes.append("%s：冲突建议暂不支持执行（代理没有 superseded 字段，需总控决定），已跳过" % sid)
            continue
        for cid in s["remove"]:
            if cid not in seen:
                seen.add(cid)
                targets.append((cid, sid))
    return targets, notes


def apply_cmd(ids, yes, key=None):
    cached = _load_cached_suggestions()
    if not yes:
        if cached is None:
            print("还没有建议缓存，请先运行：python proxy\\memory_hygiene.py scan")
            return 1
        targets, notes = plan_apply(cached, ids)
        print("【dry-run】不联网、不删除。计划如下：")
        for cid, sid in targets:
            print("  将删除 %s（建议 %s）→ 进回收站，可恢复" % (cid, sid))
        for n in notes:
            print("  " + n)
        if not targets:
            print("  没有可执行的删除。")
        print("确认无误后加 --yes 才会真正执行。")
        return 0

    key = key or bootstrap_key()
    res = run_scan(key)                              # 执行前重新扫描，建议 id 必须仍然有效
    suggestions = res["suggestions"]
    cards = res["cards_by_id"]
    targets, notes = plan_apply(suggestions, ids)
    for n in notes:
        print("  " + n)
    if not targets:
        print("没有可执行的删除（建议已失效或都被豁免）。")
        return 0
    trash_ids = []
    for cid, sid in targets:
        c = cards.get(cid)
        if c is None or _exempt(c):                  # 二次核对：卡片不存在或被豁免就跳过
            print("  跳过 %s：卡片不存在或被豁免" % cid)
            continue
        status, body = _call("DELETE", "/api/memory/cards/" + cid, key)
        rec = {"ts": _now_str(), "suggestion": sid, "card_id": cid, "http": status}
        if status == 200:
            rec["trash_id"] = body.get("trash_id")
            trash_ids.append(body.get("trash_id"))
            print("  已删除 %s → 回收站 %s" % (cid, body.get("trash_id")))
        else:
            rec["error"] = str(body.get("error") or body.get("raw") or "")[:200]
            print("  失败 %s：HTTP %s %s" % (cid, status, rec["error"]))
        os.makedirs(QUALITY_DIR, exist_ok=True)
        with open(APPLY_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if status == 409:                            # 记忆管理员正在提炼：整批停，稍后再来
            print("记忆管理员正在提炼，已停止，稍后重试。")
            break
    print("恢复方法：POST /api/memory/cards/restore 体 {\"trash_id\": \"<上面的回收站 id>\"}，"
          "或在看板的回收站里恢复。自动卡片删除时会屏蔽，恢复时自动解除屏蔽。")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def scan_cmd():
    t0 = time.time()
    res = run_scan()
    report = write_report(res, (time.time() - t0) * 1000)
    s = report["metrics"]["suggestions"]
    print(report["summary"])
    print("  详情：run\\quality\\hygiene.json；建议清单：run\\quality\\hygiene.suggestions.json")
    print("  注入日志：%d 行，覆盖 %d 天；已注入卡片 %d 张"
          % (res["stats"].get("injection_log_lines", 0), res["stats"]["log_days_covered"],
             res["stats"]["injected_cards"]))
    print("  分类：重复 %d / 冲突 %d / 过期 %d / 低价值 %d" % (s["duplicate"], s["conflict"], s["stale"], s["forget"]))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="记忆卫生：扫描建议与受控执行")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="读库出建议，写 run/quality/hygiene*（只读）")
    ap = sub.add_parser("apply", help="执行指定建议（默认 dry-run，--yes 才执行）")
    ap.add_argument("--ids", nargs="+", required=True, help="建议 id，可多个")
    ap.add_argument("--yes", action="store_true", help="真正执行删除（进回收站）")
    a = p.parse_args(argv)
    if a.cmd == "scan":
        return scan_cmd()
    return apply_cmd(a.ids, a.yes)


if __name__ == "__main__":
    sys.exit(main())
