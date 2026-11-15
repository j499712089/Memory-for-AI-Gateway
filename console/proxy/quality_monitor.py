# -*- coding: utf-8 -*-
"""记忆质量体检面板后端（005-memory-quality，monitor-knight）。

  1. pipeline_check()：只读统计提炼管线（jobs 积压 / 死信 / 各队列最后完成 / 提炼最近成功 / 销账器日志），
     写 run/quality/pipeline.json 与 pipeline.history.jsonl。
  2. summary()：读六项检查的最新报告与各自最近 30 条历史，算总分（缺项不计并标注 missing）。
  3. run(name)：后台线程跑对应检查命令，同一项不允许并发。
  4. start()：可选每 6 小时自动跑 pipeline / hygiene / recall / budget（MG_QUALITY_AUTO=0 关闭）。
  5. handle()：/api/quality/* 路由分派。门禁（管理员 Key）由代理的 _local 负责，这里不重复鉴权。

报告契约见 specs/005-memory-quality/spec.md：<name>.json 为最近一次，<name>.history.jsonl 每次追加一行。
本模块只读其它骑士写的报告，不 import 它们的模块（它们可能尚未交付）。
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUALITY_DIR = os.path.join(CONSOLE_DIR, "run", "quality")
RECONCILE_LOG = os.path.join(CONSOLE_DIR, "run", "logs", "job-reconcile.jsonl")
GATEWAY_DB = r"F:\memory_plus\.runtime\memory-gateway.db"

CHECKS = ("recall", "hygiene", "pipeline", "consistency", "permission", "budget")
# 各项的运行命令（相对控制台目录）；pipeline 在进程内执行
COMMANDS = {
    "recall": ("proxy/memory_eval.py", []),
    "hygiene": ("proxy/memory_hygiene.py", ["scan"]),
    "consistency": ("tests/verify_consistency.py", []),
    "permission": ("tests/verify_permission_attack.py", []),
    "budget": ("proxy/agent_knowledge_budget.py", []),
}
AUTO_NAMES = ("pipeline", "hygiene", "budget")   # recall 一轮要几十分钟、会压住在线检索，只手动跑   # 定时自动跑的项
AUTO_INTERVAL_S = 6 * 3600          # 每 6 小时一轮
AUTO_FIRST_DELAY_S = 180            # 代理启动后等 3 分钟再跑第一轮，避开启动期的负载
RUN_TIMEOUT_S = 1200                # 单次子进程最长运行 20 分钟
PASS_OVERALL = 70.0                 # 总分及格线
HISTORY_KEEP = 30                   # 每项展示最近 30 次历史
ITEMS_CAP = 200                     # items 上限（契约）

_TS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$")
_io_lock = threading.Lock()         # 串行化报告文件的读写
_state_lock = threading.Lock()      # 保护 _states / _threads
_states = {n: {"state": "idle", "started_at": None, "finished_at": None,
               "returncode": None, "error": None, "tail": ""} for n in CHECKS}
_threads = {}
_auto = {"enabled": False, "interval_s": AUTO_INTERVAL_S, "last_round_at": None, "next_at": None}
_started = False


def _now_dt():
    return datetime.now(timezone.utc)


def _now_iso():
    return _now_dt().strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(s):
    """解析 ISO 时间（支持 Z、小数秒、±hh:mm 偏移）；解析不了返回 None。"""
    if not s or not isinstance(s, str):
        return None
    m = _TS_RE.match(s.strip())
    if not m:
        return None
    y, mo, d, h, mi, se, frac, tz = m.groups()
    us = int((frac or "0")[:6].ljust(6, "0"))
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(se), us, tzinfo=timezone.utc)
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        dt = dt - sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:4]))
    return dt


def _tail_jsonl(path, limit):
    """读 jsonl 文件末尾最多 limit 条有效记录（只读最后 256KB，截掉可能不完整的首行）。返回 (记录列表, 文件是否存在)。"""
    if not path or not os.path.exists(path):
        return [], False
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 256 * 1024))
        lines = f.read().decode("utf-8", "replace").splitlines()
    if size > 256 * 1024 and lines:
        lines = lines[1:]
    out = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out, True


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _write_report(rec):
    """按契约写 <name>.json（覆盖）与 <name>.history.jsonl（追加一行）。"""
    name = rec["name"]
    with _io_lock:
        os.makedirs(QUALITY_DIR, exist_ok=True)
        latest = os.path.join(QUALITY_DIR, name + ".json")
        tmp = latest + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, latest)
        with open(os.path.join(QUALITY_DIR, name + ".history.jsonl"), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _empty_queue():
    return {"counts": {}, "pending": 0, "dead_letter": 0, "last_done": None, "oldest_pending": None}


def _inproc_refine():
    """读代理进程内提炼状态（memory_vector._conv_state，只读）。找不到就返回带 error 的说明。"""
    try:
        import memory_vector as mv
    except Exception as e:  # 导入失败不影响体检其它部分
        return {"source": "memory_vector", "error": "无法导入：%s" % e, "last_success_at": None}
    # 总控补：记忆管理员每轮提炼都落盘在 librarian.json 的 runs（代理重启后进程内状态会清空，这份不会）
    lib_ok = None
    try:
        lib = json.load(open(os.path.join(mv.VEC_DIR, "librarian.json"), encoding="utf-8"))
        okr = [r.get("at") for r in lib.get("runs") or [] if r.get("at") and not r.get("errors")]
        lib_ok = max(okr) if okr else None
    except Exception:
        lib_ok = None
    cs = getattr(mv, "_conv_state", None)
    if not isinstance(cs, dict):
        return {"source": "librarian.json", "error": None if lib_ok else "未找到 _conv_state",
                "last_success_at": lib_ok}
    # last_run_at 在失败时也会更新，所以只有 last_error 为空时才算成功
    ok_at = cs.get("last_run_at") if cs.get("last_error") is None else None
    if lib_ok and (not ok_at or str(lib_ok) > str(ok_at)):
        return {"source": "librarian.json", "error": None, "last_success_at": lib_ok,
                "last_error": cs.get("last_error")}
    return {"source": "memory_vector._conv_state", "error": None, "last_success_at": ok_at,
            "last_error": cs.get("last_error")}


def pipeline_check(db_path=None, log_path=None, now=None, refine_probe=None):
    """只读统计提炼管线，计算分数，写 run/quality/pipeline.json 并返回记录。

    分数公式（100 分制，越高越好）：
      积压扣分 backlog_pen = min(50, pending_total / 20)        每 20 条扣 1 分，封顶 50
      停滞扣分 stall_pen：
          从未有提炼成功           -> 40
          距上次成功 h <= 24 小时   -> 0
          距上次成功 h > 24 小时    -> min(40, (h - 24) * 0.5)
      score = max(0, 100 - backlog_pen - stall_pen)
      数据库读不了时 score = 0（不能把读不到当成没有积压）。
    ok = 数据库可读 且 pending_total < 50 且提炼 24 小时内有成功。
    """
    t0 = time.time()
    now = now or _now_dt()
    db = db_path or GATEWAY_DB
    log = log_path or RECONCILE_LOG
    queues = {}
    db_error = None
    pending_total = 0
    dead_total = 0
    oldest_pending = None

    if not os.path.exists(db):
        db_error = "数据库不存在（只读，不创建）：%s" % db
    else:
        try:
            uri = "file:///" + os.path.abspath(db).replace("\\", "/") + "?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                for q, st, n in con.execute("SELECT queue, status, COUNT(*) FROM jobs GROUP BY queue, status"):
                    d = queues.setdefault(q, _empty_queue())
                    d["counts"][st] = n
                    if st == "pending":
                        pending_total += n
                        d["pending"] = n
                    elif st == "dead_letter":
                        dead_total += n
                        d["dead_letter"] = n
                for q, fin in con.execute("SELECT queue, MAX(finished_at) FROM jobs WHERE status='done' GROUP BY queue"):
                    queues.setdefault(q, _empty_queue())["last_done"] = fin
                for q, c in con.execute("SELECT queue, MIN(created_at) FROM jobs WHERE status='pending' GROUP BY queue"):
                    queues.setdefault(q, _empty_queue())["oldest_pending"] = c
                row = con.execute("SELECT MIN(created_at) FROM jobs WHERE status='pending'").fetchone()
                oldest_pending = row[0] if row else None
            finally:
                con.close()
        except sqlite3.Error as e:
            db_error = "读取失败：%s" % e

    # 提炼最近成功：取「jobs 里 l1_refine 最后完成」与「代理进程内对话提炼成功时间」里较新的一个
    probe = (refine_probe or _inproc_refine)() or {}
    candidates = []
    db_dt = _parse_ts(queues.get("l1_refine", {}).get("last_done"))
    if db_dt:
        candidates.append(("jobs:l1_refine", db_dt))
    in_dt = _parse_ts(probe.get("last_success_at"))
    if in_dt:
        candidates.append((probe.get("source") or "memory_vector", in_dt))
    if candidates:
        refine_source, last_success = max(candidates, key=lambda x: x[1])
    else:
        refine_source, last_success = None, None
    stall_h = None if last_success is None else (now - last_success).total_seconds() / 3600.0
    refine_ok_24h = stall_h is not None and stall_h <= 24

    # 销账器日志（可能不存在：没有改动时不会写）
    recs, log_exists = _tail_jsonl(log, 200)
    rec_last = recs[-1].get("ts") if recs else None

    # 分数
    backlog_pen = min(50.0, pending_total / 20.0)
    if last_success is None:
        stall_pen = 40.0
    elif stall_h <= 24:
        stall_pen = 0.0
    else:
        stall_pen = min(40.0, (stall_h - 24) * 0.5)
    if db_error:
        score = 0.0
    else:
        score = round(max(0.0, 100.0 - backlog_pen - stall_pen), 1)
    ok = (not db_error) and pending_total < 50 and refine_ok_24h

    # 明细：失败项优先
    items = []
    if db_error:
        items.append({"id": "db", "ok": False, "detail": db_error})
    for q, d in sorted(queues.items()):
        if d["dead_letter"]:
            items.append({"id": "dead:%s" % q, "ok": False, "detail": "死信 %d 条" % d["dead_letter"]})
        if d["pending"]:
            items.append({"id": "backlog:%s" % q, "ok": False,
                          "detail": "待处理 %d 条，最老排队于 %s" % (d["pending"], d["oldest_pending"] or "未知")})
    items.append({"id": "refine:24h", "ok": bool(refine_ok_24h),
                  "detail": ("提炼最近成功于 %s（%s）" % (last_success.strftime("%Y-%m-%d %H:%M UTC"), refine_source))
                  if last_success else "没有找到提炼成功记录（jobs 与代理内状态都没有）"})
    items.append({"id": "reconcile", "ok": True,
                  "detail": ("销账器最近一次改动 %s" % rec_last) if rec_last
                  else ("销账器日志不存在（尚无改动）" if not log_exists else "销账器日志无有效记录")})
    items.sort(key=lambda i: bool(i["ok"]))
    items = items[:ITEMS_CAP]

    if db_error:
        summary = "数据库读取失败，无法统计：%s" % db_error
    else:
        summary = "积压 %d 条（死信 %d）；提炼%s（%s）；销账器%s" % (
            pending_total, dead_total, "24 小时内有成功" if refine_ok_24h else "24 小时内无成功记录",
            refine_source or "无记录", "最近改动 %s" % rec_last if rec_last else "暂无改动记录")

    rec = {
        "name": "pipeline", "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": bool(ok), "score": score,
        "summary": summary,
        "metrics": {
            "pending_total": pending_total, "dead_letters": dead_total,
            "oldest_pending": oldest_pending,
            "last_refine_success": last_success.strftime("%Y-%m-%dT%H:%M:%SZ") if last_success else None,
            "refine_source": refine_source,
            "stall_hours": round(stall_h, 1) if stall_h is not None else None,
            "backlog_penalty": round(backlog_pen, 1), "stall_penalty": round(stall_pen, 1),
            "reconcile_last_ts": rec_last, "reconcile_log_exists": log_exists,
            "refine_probe_error": probe.get("error"),
            "db_error": db_error,
            "queues": queues,
        },
        "items": items,
        "duration_ms": int((time.time() - t0) * 1000),
    }
    _write_report(rec)
    return rec


def _tail_text(s):
    """子进程输出只留末尾 2000 字符，并抹掉像 Key 的片段。"""
    s = s or ""
    s = re.sub(r"Bearer\s+\S+", "Bearer ***", s)
    s = re.sub(r"sk-[A-Za-z0-9_\-]{6,}", "sk-***", s)
    return s[-2000:]


def summary(now=None):
    """六项最新报告 + 各自最近 30 条历史 -> 总分。缺项不计入总分，并在 missing 里标注。"""
    now = now or _now_dt()
    checks, missing, scores = {}, [], []
    all_ok = True
    for name in CHECKS:
        latest = _read_json(os.path.join(QUALITY_DIR, name + ".json"))
        hist_rows, _ = _tail_jsonl(os.path.join(QUALITY_DIR, name + ".history.jsonl"), HISTORY_KEEP)
        history = [{"ts": r.get("ts"), "score": r.get("score"), "ok": r.get("ok")} for r in hist_rows]
        if not latest:
            missing.append(name)
            checks[name] = {"name": name, "present": False, "score": None, "ok": None,
                            "summary": "尚未运行或报告缺失", "ts": None, "age_hours": None,
                            "items": [], "history": history}
            continue
        items = latest.get("items") if isinstance(latest.get("items"), list) else []
        items = sorted(items, key=lambda i: bool(i.get("ok")) if isinstance(i, dict) else True)[:ITEMS_CAP]
        score = latest.get("score")
        ok = bool(latest.get("ok"))
        ts_dt = _parse_ts(latest.get("ts"))
        age = round((now - ts_dt).total_seconds() / 3600.0, 2) if ts_dt else None
        entry = dict(latest)
        entry.update({"name": name, "present": True, "items": items, "age_hours": age, "history": history})
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            scores.append(float(score))
        else:
            missing.append(name)              # 有报告但没有分数：同样不计入总分
        all_ok = all_ok and ok
        checks[name] = entry
    overall = round(sum(scores) / len(scores), 1) if scores else None
    ok = overall is not None and overall >= PASS_OVERALL and all_ok
    return {"overall": overall, "ok": ok, "pass_line": PASS_OVERALL, "missing": missing,
            "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "checks": checks}


def status():
    """各项运行状态（子进程输出只给末尾片段）。"""
    with _state_lock:
        checks = {n: dict(s) for n, s in _states.items()}
        auto = dict(_auto)
    return {"checks": checks, "auto": auto, "generated_at": _now_iso()}


def _worker(name):
    err, rc, tail = None, None, ""
    try:
        if name == "pipeline":
            rec = pipeline_check()
            rc, tail = 0, rec.get("summary", "")
        else:
            rel, args = COMMANDS[name]
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            proc = subprocess.run([sys.executable, os.path.join(CONSOLE_DIR, rel)] + list(args),
                                  cwd=CONSOLE_DIR, capture_output=True, timeout=RUN_TIMEOUT_S, env=env)
            rc = proc.returncode
            tail = ((proc.stdout or b"") + b"\n" + (proc.stderr or b"")).decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        err = "运行超时（超过 %d 秒）" % RUN_TIMEOUT_S
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    failed = bool(err) or (rc not in (0, None))
    with _state_lock:
        _states[name].update(state="failed" if failed else "done", finished_at=_now_iso(),
                             returncode=rc, error=err, tail=_tail_text(tail))


def run(name):
    """后台启动一项检查。返回 {ok, started, status, error?, state?}。
    同一项正在运行时返回 409 与当前状态；脚本不存在时返回 422 与明确错误。"""
    if name not in CHECKS:
        return {"ok": False, "started": False, "status": 404, "error": "未知的检查项：%s" % name}
    with _state_lock:
        st = _states[name]
        if st["state"] == "running":
            return {"ok": False, "started": False, "status": 409,
                    "error": "%s 正在运行，请等待完成" % name, "state": dict(st)}
        if name != "pipeline":
            rel = COMMANDS[name][0]
            if not os.path.exists(os.path.join(CONSOLE_DIR, rel)):
                return {"ok": False, "started": False, "status": 422,
                        "error": "文件不存在：%s（该项的检查脚本尚未交付）" % rel}
        st.update(state="running", started_at=_now_iso(), finished_at=None,
                  returncode=None, error=None, tail="")
        t = threading.Thread(target=_worker, args=(name,), name="quality-" + name, daemon=True)
        _threads[name] = t
        state = dict(st)
    t.start()
    return {"ok": True, "started": True, "status": 202, "state": state}


def _auto_loop(first_delay, interval):
    time.sleep(first_delay)
    while True:
        _auto["last_round_at"] = _now_iso()
        for name in AUTO_NAMES:
            r = run(name)
            if r.get("started") or r.get("status") == 409:
                with _state_lock:
                    t = _threads.get(name)
                if t is not None:
                    t.join()
        _auto["next_at"] = (_now_dt() + timedelta(seconds=interval)).strftime("%Y-%m-%dT%H:%M:%SZ")
        time.sleep(interval)


def start():
    """代理启动时调用。MG_QUALITY_AUTO=0 时不启动定时任务，返回 None。"""
    global _started
    if os.environ.get("MG_QUALITY_AUTO", "1") == "0":
        _auto["enabled"] = False
        return None
    if _started:
        return None
    _started = True
    _auto["enabled"] = True
    th = threading.Thread(target=_auto_loop, args=(AUTO_FIRST_DELAY_S, AUTO_INTERVAL_S),
                          name="quality-auto", daemon=True)
    th.start()
    return th


def handle(h, method, route):
    """/api/quality/* 分派。调用方（代理）已经过管理员门禁。"""
    r = route.rstrip("/")
    if method == "GET" and r == "/api/quality/summary":
        return h._send_json(200, summary())
    if method == "GET" and r == "/api/quality/status":
        return h._send_json(200, status())
    if method == "POST" and r.startswith("/api/quality/run/"):
        name = unquote(r[len("/api/quality/run/"):])
        res = run(name)
        code = res.pop("status", 200)
        return h._send_json(code, res)
    return h._send_json(404, {"error": {"type": "not_found", "message": "未知的体检接口"}})
