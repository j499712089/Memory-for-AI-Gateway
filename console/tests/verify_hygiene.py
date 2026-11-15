# -*- coding: utf-8 -*-
"""记忆卫生（memory_hygiene）离线回归：完全不连网、不读写真实库。

覆盖：四类判定（重复 / 冲突 / 过期 / 低价值）、豁免规则（pinned、高 importance）、
阈值边界（pair_kind 在 DUP_SIM / TOPIC_SIM 上下的判定）、同系列分卷不算冲突、归属范围隔离、
分数与及格线、dry-run 不调用任何网络（urlopen 被替换成会报错的桩）、apply --yes 只删指定且非豁免的卡（HTTP 全部 mock）。

用法：python tests\\verify_hygiene.py    （全部通过返回 0）
"""
import json
import os
import shutil
import sys
import tempfile
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "proxy"))
import memory_hygiene as h  # noqa: E402

NOW = h._parse_ts("2026-11-14T00:00:00Z")
LONG = "这是一段足够长的正文，用来描述数据库连接池的上限与超时设置，其余内容保持完全一致。" * 3
failures = []
passed = []


def check(name, cond, detail=""):
    if cond:
        passed.append(name)
        print("[OK  ] %s %s" % (name, detail))
    else:
        failures.append(name)
        print("[FAIL] %s %s" % (name, detail))


def card(cid, title, content, *, owner="", team=None, modified="2026-11-01T00:00:00Z",
         importance=0, pinned=False, keywords=("关键词",)):
    return {"id": cid, "title": title, "content": content, "owner": owner, "team_id": team,
            "modified": modified, "importance": importance, "pinned": pinned,
            "keywords": list(keywords)}


def by_cat(res, cat):
    return [s for s in res["suggestions"] if s["category"] == cat]


def ago(days):
    from datetime import timedelta
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
def t_duplicate_basic():
    cards = [card("a", "连接池配置", LONG, modified="2026-11-01T00:00:00Z"),
             card("b", "连接池配置", LONG, modified="2026-10-01T00:00:00Z")]
    res = h.scan(cards, now=NOW)
    d = by_cat(res, "duplicate")
    check("重复：同范围同文 → 一条重复建议", len(d) == 1, "n=%d" % len(d))
    if d:
        check("重复：保留较新的那张，旧的进回收站", d[0]["keep"] == "a" and d[0]["remove"] == ["b"],
              "keep=%s remove=%s" % (d[0]["keep"], d[0]["remove"]))
        check("重复：动作为 trash", d[0]["action"] == "trash")


def t_duplicate_scope_isolated():
    cards = [card("a", "连接池配置", LONG, owner="idc_1"), card("b", "连接池配置", LONG, owner="idc_2")]
    res = h.scan(cards, now=NOW)
    check("归属隔离：不同身份卡的相同文字不算重复", not by_cat(res, "duplicate"))
    cards = [card("a", "连接池配置", LONG, team="t1"), card("b", "连接池配置", LONG, team="t2")]
    res = h.scan(cards, now=NOW)
    check("归属隔离：不同团队的相同文字不算重复", not by_cat(res, "duplicate"))


def t_duplicate_pinned_kept():
    cards = [card("old_pin", "连接池配置", LONG, pinned=True, modified="2026-09-01T00:00:00Z"),
             card("new", "连接池配置", LONG, modified="2026-11-05T00:00:00Z")]
    res = h.scan(cards, now=NOW)
    d = by_cat(res, "duplicate")
    check("豁免：pinned 的卡优先保留，且不会被删", len(d) == 1 and d[0]["keep"] == "old_pin"
          and "old_pin" not in d[0]["remove"], "keep=%s remove=%s" % (d[0]["keep"], d[0]["remove"]) if d else "无建议")


def t_duplicate_all_exempt_no_suggestion():
    cards = [card("p1", "连接池配置", LONG, pinned=True), card("p2", "连接池配置", LONG, importance=4)]
    res = h.scan(cards, now=NOW)
    check("豁免：两张都豁免则不出重复建议", not by_cat(res, "duplicate"))


def t_conflict_numbers():
    cards = [card("n_old", "数据库连接池上限", LONG.replace("20", "20") + "上限为 20 条。", modified="2026-10-01T00:00:00Z"),
             card("n_new", "数据库连接池上限", LONG + "上限为 50 条。", modified="2026-11-05T00:00:00Z")]
    res = h.scan(cards, now=NOW)
    c = by_cat(res, "conflict")
    check("冲突：同主题 + 数值不同 → 一条冲突建议", len(c) == 1, "n=%d" % len(c))
    if c:
        check("冲突：保留较新的，旧的标记被取代（只出建议）",
              c[0]["keep"] == "n_new" and c[0]["remove"] == ["n_old"] and c[0]["action"] == "suggest_supersede")
    check("冲突：冲突建议不会进入 dup 计数", not by_cat(res, "duplicate"))


def t_conflict_series_skipped():
    cards = [card("s1", "06_金标准/网文质检 [1/3]", LONG + "共 5 条。"),
             card("s2", "06_金标准/网文质检 [2/3]", LONG + "共 9 条。")]
    res = h.scan(cards, now=NOW)
    check("同系列分卷：数值不同也不算冲突", not by_cat(res, "conflict"))
    check("同系列分卷：统计里计入跳过对数", res["stats"]["series_skipped_pairs"] >= 1)


def t_conflict_version_and_polarity():
    cards = [card("v1", "发布流程", LONG + "当前版本 v2.3.1，启用自动发布。"),
             card("v2", "发布流程", LONG + "当前版本 v3.0.0，禁用自动发布。")]
    res = h.scan(cards, now=NOW)
    c = by_cat(res, "conflict")
    check("冲突：版本与对立词同时出现 → 冲突", len(c) == 1 and "版本不同" in c[0]["reason"] and "对立词" in c[0]["reason"],
          c[0]["reason"] if c else "无")


def t_stale_rules():
    base = dict(content=LONG, keywords=("x",))
    old = card("st", "很久以前的结论", modified=ago(200), **base)
    res = h.scan([old], now=NOW)
    check("过期：200 天未更新且未被注入 → 过期建议", len(by_cat(res, "stale")) == 1)
    res = h.scan([old], now=NOW, injected_ids={"st"})
    check("过期：注入日志里出现过 → 不判过期", not by_cat(res, "stale"))
    res = h.scan([card("st2", "很久以前", pinned=True, modified=ago(200), **base)], now=NOW)
    check("过期豁免：pinned 不判过期", not by_cat(res, "stale"))
    res = h.scan([card("st3", "很久以前", importance=3, modified=ago(200), **base)], now=NOW)
    check("过期豁免：importance ≥ 3 不判过期", not by_cat(res, "stale"))
    res = h.scan([card("st4", "很久以前", importance=2, modified=ago(200), **base)], now=NOW)
    check("过期：importance 2 不豁免", len(by_cat(res, "stale")) == 1)
    res = h.scan([card("st5", "最近的", modified=ago(30), **base)], now=NOW)
    check("过期：30 天内更新的不判过期", not by_cat(res, "stale"))
    res = h.scan([card("st6", "无时间", modified="", **base)], now=NOW)
    check("过期：没有时间戳就不判时间", not by_cat(res, "stale"))


def t_stale_threshold_boundary():
    res = h.scan([card("b1", "边界", content=LONG, modified=ago(h.STALE_DAYS), keywords=("x",))], now=NOW)
    check("过期阈值边界：恰好 STALE_DAYS 天不判（要求严格超过）", not by_cat(res, "stale"))
    res = h.scan([card("b2", "边界", content=LONG, modified=ago(h.STALE_DAYS + 1), keywords=("x",))], now=NOW)
    check("过期阈值边界：超过 1 天即判", len(by_cat(res, "stale")) == 1)


def t_forget_rules():
    res = h.scan([card("f1", "短", content="短", keywords=(), modified=ago(100))], now=NOW)
    check("低价值：极短 + 无关键词 + 久未更新 → 低价值建议", len(by_cat(res, "forget")) == 1)
    res = h.scan([card("f2", "短", content="短", keywords=("有",), modified=ago(100))], now=NOW)
    check("低价值：有关键词则不判", not by_cat(res, "forget"))
    res = h.scan([card("f3", "短", content="短", keywords=(), modified=ago(30))], now=NOW)
    check("低价值：更新不到 FORGET_DAYS 不判", not by_cat(res, "forget"))
    res = h.scan([card("f4", "短", content="短", keywords=(), modified=ago(100), pinned=True)], now=NOW)
    check("低价值豁免：pinned 不判", not by_cat(res, "forget"))
    res = h.scan([card("f5", "短", content=LONG, keywords=(), modified=ago(100))], now=NOW)
    check("低价值：正文够长则不判", not by_cat(res, "forget"))


def t_pair_kind_boundaries():
    pk = h.pair_kind
    check("阈值：全文相似度恰好 DUP_SIM、无相反信号 → dup", pk(h.DUP_SIM, []) == "dup")
    check("阈值：略低于 DUP_SIM、无相反信号 → 不判", pk(h.DUP_SIM - 1e-6, []) is None)
    check("阈值：DUP_SIM 且有相反信号 → 冲突", pk(h.DUP_SIM, ["x"]) == "conflict")
    check("阈值：恰好 TOPIC_SIM 且有相反信号 → 冲突", pk(h.TOPIC_SIM, ["x"]) == "conflict")
    check("阈值：略低于 TOPIC_SIM → 不判冲突", pk(h.TOPIC_SIM - 1e-6, ["x"]) is None)
    check("阈值：TOPIC_SIM 之上但无相反信号 → 不判（不当成冲突）", pk(h.TOPIC_SIM + 0.1, []) is None)


def t_contradiction_helpers():
    check("相反信号：分卷序号 [3/31] 不当成数值", h._contradictions("共 [3/31] 卷", "共 [9/44] 卷") == [])
    check("相反信号：版本集合不同", any("版本" in r for r in h._contradictions("v1.2.3", "v2.0.0")))
    check("相反信号：版本集合有交集则不算", h._contradictions("v1.2.3 与 v2.0.0", "v2.0.0") == [])
    check("相反信号：单位不同不比较", h._contradictions("20 条", "50 秒") == [])
    check("系列判定：[n/m] 标记", h._is_series("某文 [1/4]"))
    check("系列判定：目录数字前缀", h._is_series("01_网文/某篇"))
    check("系列判定：普通标题不算", not h._is_series("数据库连接池上限"))


def t_scan_ids_stable():
    cards = [card("a", "连接池配置", LONG, modified="2026-11-01T00:00:00Z"),
             card("b", "连接池配置", LONG, modified="2026-10-01T00:00:00Z")]
    r1 = h.scan(cards, now=NOW)
    r2 = h.scan(list(reversed(cards)), now=NOW)
    check("建议 id 稳定：输入顺序不影响 id", [s["id"] for s in r1["suggestions"]] == [s["id"] for s in r2["suggestions"]])


def t_score_and_ok():
    base = {"dup_conflict_ratio": 0.0, "stale_ratio": 0.0, "forget_ratio": 0.0}
    s, ok = h.score_from(base)
    check("分数：无问题卡 → 100 分且及格", s == 100.0 and ok)
    s, ok = h.score_from(dict(base, dup_conflict_ratio=0.06))
    check("分数：重复+冲突占比 6%（≥5%）→ 不及格", not ok and s < 100)
    s, ok = h.score_from(dict(base, dup_conflict_ratio=0.049))
    check("分数：重复+冲突占比 4.9%（<5%）→ 及格", ok)
    s, ok = h.score_from(dict(base, dup_conflict_ratio=1.0, stale_ratio=1.0, forget_ratio=1.0))
    check("分数：下限封顶为 0", s == 0.0)


def t_exempt_flags_in_scan():
    cards = [card("pn", "低价值", content="短", keywords=(), pinned=True, modified=ago(200)),
             card("im", "低价值", content="短", keywords=(), importance=3, modified=ago(200))]
    res = h.scan(cards, now=NOW)
    check("豁免汇总：两张豁免卡不出任何建议", not res["suggestions"], "n=%d" % len(res["suggestions"]))


# ---------------------------------------------------------------------------
# dry-run 与 apply：全程 mock，不连网、不写真实目录
# ---------------------------------------------------------------------------
class _NoNetwork(object):
    def __init__(self):
        self.calls = []

    def __call__(self, *a, **kw):
        self.calls.append(a)
        raise AssertionError("dry-run 不应该调用网络")


def _tmp_quality():
    d = tempfile.mkdtemp(prefix="hygiene_test_")
    return d


def t_dry_run_no_network():
    tmp = _tmp_quality()
    saved = (h.QUALITY_DIR, h.APPLY_LOG)
    try:
        h.QUALITY_DIR = tmp
        h.APPLY_LOG = os.path.join(tmp, "hygiene.apply.jsonl")
        cards = [card("a", "连接池配置", LONG, modified="2026-11-01T00:00:00Z"),
                 card("b", "连接池配置", LONG, modified="2026-10-01T00:00:00Z")]
        res = h.scan(cards, now=NOW)
        with open(os.path.join(tmp, "hygiene.suggestions.json"), "w", encoding="utf-8") as f:
            json.dump({"suggestions": res["suggestions"]}, f, ensure_ascii=False)
        sid = by_cat(res, "duplicate")[0]["id"]
        guard = _NoNetwork()
        real_urlopen, real_call, real_fetch = urllib.request.urlopen, h._call, h.fetch_cards
        urllib.request.urlopen = guard
        h._call = lambda *a, **k: (_ for _ in ()).throw(AssertionError("dry-run 不应调用 _call"))
        h.fetch_cards = lambda *a, **k: (_ for _ in ()).throw(AssertionError("dry-run 不应读库"))
        try:
            rc = h.apply_cmd([sid], yes=False, key="gw_bootstrap_test")
        finally:
            urllib.request.urlopen, h._call, h.fetch_cards = real_urlopen, real_call, real_fetch
        check("dry-run：返回 0 且没有任何网络调用", rc == 0 and not guard.calls)
        check("dry-run：不写 apply 日志", not os.path.exists(h.APPLY_LOG))
    finally:
        h.QUALITY_DIR, h.APPLY_LOG = saved
        shutil.rmtree(tmp, ignore_errors=True)


def t_apply_yes_only_targets():
    tmp = _tmp_quality()
    saved = (h.QUALITY_DIR, h.APPLY_LOG)
    try:
        h.QUALITY_DIR = tmp
        h.APPLY_LOG = os.path.join(tmp, "hygiene.apply.jsonl")
        cards = [card("a", "连接池配置", LONG, modified="2026-11-01T00:00:00Z"),
                 card("b", "连接池配置", LONG, modified="2026-10-01T00:00:00Z"),
                 card("pin", "低价值", content="短", keywords=(), pinned=True, modified=ago(200)),
                 card("cf_o", "数据库连接池上限", LONG + "上限为 20 条。", modified="2026-10-01T00:00:00Z"),
                 card("cf_n", "数据库连接池上限", LONG + "上限为 50 条。", modified="2026-11-05T00:00:00Z")]
        res = h.scan(cards, now=NOW)
        dup_sid = by_cat(res, "duplicate")[0]["id"]
        cfl_sid = by_cat(res, "conflict")[0]["id"]
        by_id = {c["id"]: c for c in cards}
        calls = []

        def fake_call(method, path, key, body=None, timeout=120):
            calls.append((method, path))
            cid = path.rsplit("/", 1)[-1]
            return 200, {"deleted": cid, "trash_id": "t_" + cid}

        fake_run = {"suggestions": res["suggestions"], "cards_by_id": by_id, "stats": res["stats"]}
        real = (h.run_scan, h._call, urllib.request.urlopen)
        h.run_scan = lambda key=None: fake_run
        h._call = fake_call
        urllib.request.urlopen = _NoNetwork()          # 任何绕过 _call 的真实请求都会炸
        try:
            rc = h.apply_cmd([dup_sid, cfl_sid], yes=True, key="gw_bootstrap_test")
        finally:
            h.run_scan, h._call, urllib.request.urlopen = real
        deleted = [p for m, p in calls if m == "DELETE"]
        check("apply --yes：只删重复建议里的非豁免卡（b）", deleted == ["/api/memory/cards/b"], "calls=%s" % calls)
        check("apply --yes：冲突建议不执行", all("cf_" not in p for p in deleted))
        check("apply --yes：返回 0", rc == 0)
        with open(h.APPLY_LOG, encoding="utf-8") as f:
            logged = [json.loads(x) for x in f if x.strip()]
        check("apply --yes：记录 trash_id 且日志不含 Key", len(logged) == 1 and logged[0].get("trash_id") == "t_b"
              and "gw_bootstrap" not in json.dumps(logged, ensure_ascii=False))
    finally:
        h.QUALITY_DIR, h.APPLY_LOG = saved
        shutil.rmtree(tmp, ignore_errors=True)


def t_apply_unknown_id():
    tmp = _tmp_quality()
    saved = (h.QUALITY_DIR, h.APPLY_LOG)
    try:
        h.QUALITY_DIR = tmp
        h.APPLY_LOG = os.path.join(tmp, "hygiene.apply.jsonl")
        targets, notes = h.plan_apply([], ["dup-不存在"])
        check("apply：未知建议 id 只提示、不删除", not targets and notes and "失效" in notes[0])
    finally:
        h.QUALITY_DIR, h.APPLY_LOG = saved
        shutil.rmtree(tmp, ignore_errors=True)


def t_dup_needs_same_numbers():
    cards = [card("n0", "连接池配置", LONG),
             card("n1", "连接池配置", LONG + "上限为 20 条。")]
    res = h.scan(cards, now=NOW)
    check("重复：一边有数字、另一边没有 → 既不判重复也不判冲突", not by_cat(res, "duplicate") and not by_cat(res, "conflict"))


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("t_") and callable(v)]


def main():
    for fn in TESTS:
        try:
            fn()
        except Exception:
            failures.append(fn.__name__)
            print("[FAIL] %s 抛出异常" % fn.__name__)
            traceback.print_exc()
    print("\n通过 %d 项，失败 %d 项" % (len(passed), len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
