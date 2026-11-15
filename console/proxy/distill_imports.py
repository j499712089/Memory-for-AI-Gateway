# -*- coding: utf-8 -*-
"""
005 Q9「把批量导入的原文卡提炼成知识卡」全量执行脚本（主人决定：方案 B，全部提炼）。

每篇原文：
  1. 记忆管理员首选通道 routes[0] 调 mv.distill_llm（提示词不改，每篇 1 次调用）
  2. 提炼出 >=1 条 → 经代理 POST /api/memory/cards 新建知识卡（owner 继承原卡，无 owner 则公共；
     keywords 加 "源:<原卡id>"）；创建返回重复视为已存在，不报错
  3. 新卡全部写入成功后，PATCH /api/memory/cards/<原卡id> {"reference": true}（原卡保留可搜，不进自动注入）
  4. 提炼出 0 条 → 同样 PATCH reference=true（它本身无知识）
  5. 调用失败 → 不标 reference，记 failed，重跑会再试
  6. 写卡中途失败 → 记 partial（已建的新卡已登记，便于撤销），不标 reference，不自动重跑（避免重复建卡），交人工

进度：run/quality/distill_progress.json（done/empty/partial/failed + 新卡 id 列表），原子写入，断点续跑。
日志：run/logs/distill-imports.log（每 100 篇一行进度与预计剩余时间）。
并发 2；连续 5 次调用失败自动暂停 10 分钟。

用法：
  python proxy/distill_imports.py --dry-run                      只列计划（不调模型、不写、不读 Key）
  python proxy/distill_imports.py --limit 10                     真写（先小批量）
  python proxy/distill_imports.py --groups 网文技法库/,06_金标准/   只跑指定组
  python proxy/distill_imports.py --order priority               按优先顺序（默认）；--order as-is 按原顺序
  python proxy/distill_imports.py --undo                         撤销进度文件里所有记录：新卡进回收站，原卡 reference=false

红线：不直写 index.json / user_cards.json；不调 build/start；不改通道与提示词；不打印 Key。
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

MEMORY_ROOT = r"F:\memory_plus"
BASE = "http://127.0.0.1:8200"
BOOTSTRAP_FILE = os.path.join(MEMORY_ROOT, "gateway", "BOOTSTRAP_CONFIG.txt")
PROGRESS_FILE = r"F:\memory_console\run\quality\distill_progress.json"
LOG_FILE = r"F:\memory_console\run\logs\distill-imports.log"
SOURCE_TAG = "源:"
WORKERS = 2
FAIL_PAUSE_AT = 5          # 连续失败几次后暂停
FAIL_PAUSE_S = 600         # 暂停秒数
PROGRESS_EVERY = 100

# 优先顺序（主人指定）：有知识的组先跑，道藏 / 创作 / 小说 / 预分文本 / OPC 最后
ORDER = ["网文技法库/", "06_金标准/", "档案·", "配置·", "其它(无斜杠)", "01_网文技法总纲/",
         "04_道藏/", "创作工具箱/", "08_小说练习测试项/", "07_预分文本/", "OPC角色卡"]

_lock = threading.Lock()          # 进度文件与日志的互斥
_pause = {"until": 0.0, "fails": 0}


def group_of(title):
    t = str(title or "")
    if t.startswith("档案·"):
        return "档案·"
    if t.startswith("配置·"):
        return "配置·"
    if t.startswith("OPC |"):
        return "OPC角色卡"
    if t.startswith("【文案"):
        return "文案高赞标题库"
    m = re.match(r"^([^/]+/)", t)
    if m:
        return m.group(1)
    return "其它(无斜杠)"


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with _lock:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print(line, flush=True)


def read_bootstrap_key():
    """引导 Key 只在内存里用，绝不打印。"""
    with open(BOOTSTRAP_FILE, encoding="utf-8", errors="ignore") as f:
        m = re.search(r"gw_bootstrap_\w+", f.read())
    if not m:
        raise SystemExit("找不到引导 Key（已忽略文件内容，未打印）")
    return m.group(0)


def load_progress():
    try:
        with open(PROGRESS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"entries": {}}


def save_progress(p):
    """原子写：tmp + os.replace。调用方需持有 _lock。"""
    os.makedirs(os.path.dirname(PROGRESS_FILE), exist_ok=True)
    tmp = PROGRESS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PROGRESS_FILE)


def http(method, path, key, body=None, timeout=60):
    """返回 (状态码, 解析后的 JSON 或 {})。网络错误返回 (0, {"error": ...})。"""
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
            return e.code, {"raw": raw[:200]}
    except (urllib.error.URLError, OSError) as e:
        return 0, {"error": type(e).__name__}


def _err_text(body):
    return json.dumps(body, ensure_ascii=False)


def with_retry(fn, tries=30, wait=10):
    """代理在记忆管理员提炼中（409）、向量模型未就绪（503）或网络抖动（0）时，等一会儿再试。"""
    status, body = fn()
    for _ in range(tries):
        transient = status in (0, 503) or (
            status == 409 and ("提炼" in _err_text(body) or "就绪" in _err_text(body)))
        if not transient:
            break
        time.sleep(wait)
        status, body = fn()
    return status, body


def _merge_kw(new_kw, orig_kw, tag):
    """总控补：新卡关键词 = 提炼出的 + 原卡的（去重、保序）+ 来源标记。
    50 个知识包用关键词过滤（卡片要含包里的某个关键词才注入），新卡不继承原卡关键词就会被过滤掉。"""
    out = []
    for k in list(new_kw or []) + list(orig_kw or []) + [tag]:
        k = str(k).strip()
        if k and k not in out:
            out.append(k)
    return out[:24]


def post_card(entry, orig, key):
    body = {"title": entry["title"], "content": entry["content"], "kind": entry["kind"],
            "keywords": _merge_kw(entry.get("keywords"), orig.get("keywords"), SOURCE_TAG + str(orig.get("id")))}
    if orig.get("card_id"):
        body["owner"] = orig["card_id"]
    elif orig.get("team_id") and orig.get("team_id") not in ("None", ""):
        body["team"] = orig["team_id"]
    status, resp = with_retry(lambda: http("POST", "/api/memory/cards", key, body))
    if status in (200, 201):
        return {"id": resp.get("id"), "title": entry["title"], "dup": False}
    if status == 409 and ("重复" in _err_text(resp) or "duplicate" in _err_text(resp).lower()):
        return {"id": resp.get("id"), "title": entry["title"], "dup": True}
    raise RuntimeError("建卡失败 HTTP %s" % status)


def set_reference(card_id, flag, key):
    status, _ = with_retry(lambda: http("PATCH", "/api/memory/cards/" + card_id, key, {"reference": flag}))
    return status in (200, 201)


def pause_gate():
    while True:
        with _lock:
            wait = _pause["until"] - time.time()
        if wait <= 0:
            return
        time.sleep(min(wait, 15))


def process_one(d, g, mv, ch, key, progress):
    """处理一张原卡。返回状态字符串。结果写进 progress['entries']。"""
    oid = d.get("id")
    title = str(d.get("title") or "")
    src = {"layer": "user", "title": title, "modified": str(d.get("modified") or "")[:10],
           "body": str(d.get("content") or ""), "source_id": d.get("source_id") or "",
           "team_id": d.get("team_id") or "", "card_id": d.get("card_id") or "",
           "id": oid, "keywords": list(d.get("keywords") or [])}   # 总控补：新卡继承原卡关键词
    pause_gate()
    try:
        entries = mv.distill_llm(src, ch)
    except Exception as e:
        with _lock:
            _pause["fails"] += 1
            if _pause["fails"] >= FAIL_PAUSE_AT:
                _pause["until"] = time.time() + FAIL_PAUSE_S
                _pause["fails"] = 0
                log("连续 %d 次调用失败，暂停 %d 分钟" % (FAIL_PAUSE_AT, FAIL_PAUSE_S // 60))
            progress["entries"][oid] = {"status": "failed", "group": g, "title": title,
                                        "err": str(e)[:160], "ts": time.time()}
            save_progress(progress)
        return "failed"
    with _lock:
        _pause["fails"] = 0
    if not entries:
        ok = set_reference(oid, True, key)
        with _lock:
            progress["entries"][oid] = {"status": "empty", "group": g, "title": title, "new": [],
                                        "ref": ok, "ref_pending": not ok, "ts": time.time()}
            save_progress(progress)
        return "empty"
    created = []
    rec = {"status": "pending", "group": g, "title": title, "new": created, "ref": False,
           "ref_pending": False, "ts": time.time()}
    with _lock:
        progress["entries"][oid] = rec
        save_progress(progress)
    try:
        for e in entries:
            c = post_card(e, d, key)
            created.append(c)
            with _lock:                       # 每建一张就登记，崩溃后撤销不会漏
                save_progress(progress)
    except Exception as ex:
        rec["status"] = "partial"
        rec["err"] = str(ex)[:160]
        with _lock:
            save_progress(progress)
        return "partial"
    ok = set_reference(oid, True, key)
    rec["status"] = "done"
    rec["ref"] = ok
    rec["ref_pending"] = not ok
    with _lock:
        save_progress(progress)
    return "done"


def build_plan(cards, groups, exclude, order, limit, done_ids):
    rank = {g: i for i, g in enumerate(ORDER)}
    picked = []
    for d in cards:
        if d.get("layer") != "user":
            continue
        g = group_of(d.get("title"))
        if groups and g not in groups:
            continue
        if g in exclude or d.get("id") in done_ids:
            continue
        picked.append((g, d))
    if order == "priority":
        picked.sort(key=lambda x: rank.get(x[0], len(ORDER)))   # 稳定排序，组内保持原顺序
    if limit:
        picked = picked[:limit]
    return picked


def run_undo(key):
    progress = load_progress()
    ents = progress.get("entries", {})
    n_del = n_ref = n_fail = 0
    for oid, rec in list(ents.items()):
        for c in rec.get("new") or []:
            cid = c.get("id")
            if not cid:
                continue
            status, _ = with_retry(lambda: http("DELETE", "/api/memory/cards/" + cid, key))
            if status in (200, 204, 404):
                n_del += 1
            else:
                n_fail += 1
        if rec.get("ref") or rec.get("ref_pending"):
            if set_reference(oid, False, key):
                n_ref += 1
            else:
                n_fail += 1
        with _lock:
            ents.pop(oid, None)
            save_progress(progress)
    log("撤销完成：新卡进回收站 %d 张，原卡 reference 还原 %d 张，失败 %d 处" % (n_del, n_ref, n_fail))
    return 0 if n_fail == 0 else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="user 层原文卡 → 知识卡（全量执行）")
    ap.add_argument("--dry-run", action="store_true", help="只列计划，不调模型、不写、不读 Key")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几张（0 = 不限）")
    ap.add_argument("--groups", default="", help="逗号分隔的组名；不给则全部组")
    ap.add_argument("--exclude", default="", help="逗号分隔要跳过的组名")
    ap.add_argument("--order", default="priority", choices=["priority", "as-is"])
    ap.add_argument("--undo", action="store_true", help="撤销进度文件里的全部记录")
    args = ap.parse_args(argv)

    if args.undo:
        return run_undo(read_bootstrap_key())

    import card_quality as cq
    cards = cq.load_cards()
    progress = load_progress()
    done_ids = {k for k, v in progress.get("entries", {}).items()
                if v.get("status") in ("done", "empty", "partial")}
    groups = {g.strip() for g in args.groups.split(",") if g.strip()}
    exclude = {g.strip() for g in args.exclude.split(",") if g.strip()}
    plan = build_plan(cards, groups, exclude, args.order, args.limit, done_ids)
    by_g = Counter(g for g, _ in plan)
    print("计划：%d 张（已完成/空/部分 跳过 %d 张）" % (len(plan), len(done_ids)))
    for g, n in by_g.most_common():
        print("  %5d  %s" % (n, g))
    if args.dry_run:
        return 0

    key = read_bootstrap_key()
    mv = cq._load_mv()                  # 带 DPAPI 读密钥的接线
    routes = mv._pick_routes(mv.get_config())
    if not routes:
        log("没有可用的首选通道，中止")
        return 3
    ch = routes[0]
    # 先补做上次写完新卡但没能 PATCH 的原卡
    for oid, rec in list(progress.get("entries", {}).items()):
        if rec.get("ref_pending") and rec.get("status") in ("done", "empty"):
            if set_reference(oid, True, key):
                rec["ref"], rec["ref_pending"] = True, False
                with _lock:
                    save_progress(progress)
    total = len(plan)
    if not total:
        log("没有待处理的原卡")
        return 0
    log("开始：%d 张，并发 %d，通道 %s / %s" % (total, WORKERS, ch.get("name"), ch.get("model")))
    t0 = time.time()
    counts = Counter()
    finished = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(process_one, d, g, mv, ch, key, progress) for g, d in plan]
        for f in futs:
            try:
                st = f.result()
            except Exception as e:
                st = "crash"
                log("未预期异常：%s" % type(e).__name__)
            counts[st] += 1
            finished += 1
            if finished % PROGRESS_EVERY == 0 or finished == total:
                el = time.time() - t0
                eta = el / finished * (total - finished)
                log("进度 %d/%d  %s  预计剩余 %.1f 小时" % (finished, total, dict(counts), eta / 3600.0))
    log("结束：%s，用时 %.1f 分钟" % (dict(counts), (time.time() - t0) / 60.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
