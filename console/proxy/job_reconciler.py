# -*- coding: utf-8 -*-
"""管线销账器（004-pipeline-backlog，T1）。

背景：worker.exe 已于 2026-11-03 停用，网关仍会为每次缓冲入队 buffer_replay 任务，
但没有人把 jobs 行销账。本模块由看板代理定期运行，只做两件事：

  R1 销账：pending 的 buffer_replay，若对应 local_buffer 行 status='replayed'，
           jobs.status -> 'done'，finished_at 取 replayed_at（空则当前 UTC），worker_id='proxy-reconciler'。
  R2 退役：pending 的 buffer_replay，若对应 local_buffer 行 status in ('failed','dead')
           且任务创建超过 24 小时，jobs.status -> 'dead_letter'，写入 retired: 前缀的原因。
  R3 退役：pending 的 git_commit 创建超过 24 小时，jobs.status -> 'dead_letter'，写入 retired: 前缀的原因。

安全约定：
  - 只动 status='pending' 且 lease_token IS NULL 的行；UPDATE 的 WHERE 再次带上这两个条件。
  - 绝不删除行；绝不写 local_buffer、turn_ledger 或其它表。
  - 单个 BEGIN IMMEDIATE 事务；库忙则本轮跳过，不抛到线程外。
  - 事务先 COMMIT；只有 COMMIT 成功的改动才追加到回滚日志（一行一条 JSON，写完 fsync）。
    日志写失败时库不回滚，改为在标准输出打印 job id 与规则名，并在返回值中置 log_error=True。
  - 库不存在时返回 skipped='missing'，不创建文件（dry_run 与非 dry_run 都是）。
  - dry_run 只读（只读打开库），不写库也不写日志。
"""
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import memory_constellation as mc

CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LOG = os.path.join(CONSOLE_DIR, "run", "logs", "job-reconcile.jsonl")
WORKER_ID = "proxy-reconciler"
QUEUES = ("buffer_replay", "git_commit")
RETIRE_AGE = timedelta(hours=24)
INTERVAL_S = 600            # 每 10 分钟一轮
FIRST_DELAY_S = 60          # 代理启动后首轮前等待：重启不立即写库，备份与 dry_run 先行
LOCK_MS = 10000             # busy_timeout：10 秒
REASON_BUFFER = "retired: worker 已停用(2026-11-03)；缓冲补写失败，原始内容保留在 local_buffer"
REASON_GIT = "retired: worker 已停用(2026-11-03)；vault 定时提交不再执行"
RULE_R1 = "R1_replayed_to_done"
RULE_R2 = "R2_buffer_failed_retired"
RULE_R3 = "R3_git_commit_retired"
_CHUNK = 500                # IN (...) 每批最多这么多个 id，远低于 SQLite 变量上限

_lock = threading.Lock()


def _utc(now=None):
    """统一成带时区的 UTC 时间；None 取当前时间。"""
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso(dt):
    """写入库用的 UTC 时间文本，与网关一致（T…Z，微秒）。"""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(ts):
    """解析网关写入的时间文本（带或不带小数秒、带 Z）；解析不了返回 None。"""
    if not ts:
        return None
    s = str(ts).strip()
    if s[-1:] in ("Z", "z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _buffer_id(payload_json):
    """jobs.payload_json 里的 buffer_id；格式不对返回 None。"""
    try:
        data = json.loads(payload_json)
    except (TypeError, ValueError):
        return None
    bid = data.get("buffer_id") if isinstance(data, dict) else None
    return bid if isinstance(bid, str) and bid else None


def _buffer_map(con, ids):
    """local_buffer 中给定 id 的 (status, replayed_at)，只读。"""
    out, ids = {}, sorted(ids)
    for i in range(0, len(ids), _CHUNK):
        chunk = ids[i:i + _CHUNK]
        sql = "SELECT id, status, replayed_at FROM local_buffer WHERE id IN (%s)" % ",".join("?" * len(chunk))
        for bid, status, replayed_at in con.execute(sql, chunk):
            out[bid] = (status, replayed_at)
    return out


def _plan(con, now):
    """只读计算改动计划。返回 (plan, left_pending, leased_skipped)。"""
    cutoff = now - RETIRE_AGE
    rows = con.execute(
        "SELECT id, queue, created_at, finished_at, worker_id, dead_letter_reason, payload_json, lease_token "
        "FROM jobs WHERE status='pending' AND queue IN (?, ?) ORDER BY created_at, id", QUEUES).fetchall()
    wanted = set()
    for r in rows:
        if r[1] == "buffer_replay":
            bid = _buffer_id(r[6])
            if bid:
                wanted.add(bid)
    buf = _buffer_map(con, wanted)
    plan, left, leased = [], 0, 0
    for jid, queue, created, finished, worker, reason, payload, lease in rows:
        if lease is not None:           # 带租约的行：别的 worker 可能正在处理，一律不动
            leased += 1
            continue
        bstatus, bfin = None, None
        if queue == "buffer_replay":
            bid = _buffer_id(payload)
            if bid in buf:
                bstatus, bfin = buf[bid]
        created_at = _parse(created)
        aged = created_at is not None and created_at < cutoff
        item = {"id": jid, "queue": queue,
                "old_status": "pending", "old_finished_at": finished,
                "old_worker_id": worker, "old_dead_letter_reason": reason}
        if bstatus == "replayed":
            item.update(rule=RULE_R1, new_status="done", finished_at=bfin or _iso(now),
                        worker_id=WORKER_ID, dead_letter_reason=reason)
        elif queue == "buffer_replay" and bstatus in ("failed", "dead") and aged:
            item.update(rule=RULE_R2, new_status="dead_letter", finished_at=_iso(now),
                        worker_id=worker, dead_letter_reason=REASON_BUFFER)
        elif queue == "git_commit" and aged:
            item.update(rule=RULE_R3, new_status="dead_letter", finished_at=_iso(now),
                        worker_id=worker, dead_letter_reason=REASON_GIT)
        else:
            left += 1                   # R4：不动（buffer 仍 pending / 找不到 buffer 行 / 不足 24 小时）
            continue
        plan.append(item)
    return plan, left, leased


def _apply(con, plan):
    """逐条 UPDATE，WHERE 再次带 status='pending' AND lease_token IS NULL（R7）。返回真正改动的条目。"""
    applied = []
    for p in plan:
        if p["new_status"] == "done":
            cur = con.execute(
                "UPDATE jobs SET status='done', finished_at=?, worker_id=? "
                "WHERE id=? AND status='pending' AND lease_token IS NULL",
                (p["finished_at"], WORKER_ID, p["id"]))
        else:
            cur = con.execute(
                "UPDATE jobs SET status='dead_letter', finished_at=?, dead_letter_reason=? "
                "WHERE id=? AND status='pending' AND lease_token IS NULL",
                (p["finished_at"], p["dead_letter_reason"], p["id"]))
        if cur.rowcount == 1:
            applied.append(p)
    return applied


def _write_log(path, applied, now):
    """回滚日志：每改动一行 JSON，写完 fsync。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        for p in applied:
            rec = {"ts": _iso(now), "job_id": p["id"], "queue": p["queue"],
                   "old_status": p["old_status"], "new_status": p["new_status"], "rule": p["rule"],
                   "old_finished_at": p["old_finished_at"], "new_finished_at": p["finished_at"],
                   "old_worker_id": p["old_worker_id"], "new_worker_id": p["worker_id"],
                   "old_dead_letter_reason": p["old_dead_letter_reason"],
                   "new_dead_letter_reason": p["dead_letter_reason"]}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _is_busy(exc):
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _result(now, dry_run, plan_done, left, leased, changed_ids, skipped=None, log_error=False):
    counts = {RULE_R1: 0, RULE_R2: 0, RULE_R3: 0}
    for rule in plan_done:
        counts[rule] = counts.get(rule, 0) + 1
    return {"at": _iso(now), "dry_run": dry_run, "skipped": skipped,
            "done": counts[RULE_R1], "retired_buffer": counts[RULE_R2], "retired_git": counts[RULE_R3],
            "left_pending": left, "leased_skipped": leased, "changed_ids": changed_ids,
            "log_error": log_error}


def _db_uri(db, mode):
    """sqlite URI（file:///盘符/路径?mode=ro|rw）：由 pathlib 转义，路径里的 ? # % 等字符也安全。"""
    return Path(os.path.abspath(db)).as_uri() + "?mode=" + mode


def _print_unlogged(applied):
    """回滚日志写失败时的兜底：每条已提交改动打印一行，只含 job id 与规则名，不含 payload。"""
    for p in applied:
        print("[reconcile] 改动已提交但回滚日志写入失败：job=%s rule=%s" % (p["id"], p["rule"]), flush=True)


def reconcile_once(db_path=None, now=None, dry_run=False, log_path=None, busy_ms=LOCK_MS):
    """跑一轮销账。返回计数与改动的 job id。

    db_path 默认 memory_constellation.GATEWAY_DB；log_path 默认 run\\logs\\job-reconcile.jsonl。
    库不存在：返回 skipped='missing'，不创建文件。库忙（busy_ms 内拿不到写锁）：返回 skipped='locked'，不抛异常。
    dry_run=True：只读打开库，不写库、不写日志，返回将要改动的计数与 id。
    非 dry_run：BEGIN IMMEDIATE 事务内只做 UPDATE，COMMIT 成功后才写回滚日志；
    日志写失败时库不回滚，改为打印 job id 与规则名，并返回 log_error=True。
    """
    db = db_path or mc.GATEWAY_DB
    log = log_path or DEFAULT_LOG
    now = _utc(now)
    timeout = busy_ms / 1000.0
    if not os.path.isfile(db):
        return _result(now, dry_run, [], 0, 0, [], skipped="missing")
    with _lock:
        if dry_run:
            con = sqlite3.connect(_db_uri(db, "ro"), uri=True, timeout=timeout)
            try:
                plan, left, leased = _plan(con, now)
            except sqlite3.OperationalError as e:
                if _is_busy(e):
                    return _result(now, True, [], 0, 0, [], skipped="locked")
                raise
            finally:
                con.close()
            return _result(now, True, [p["rule"] for p in plan], left, leased, [p["id"] for p in plan])

        con = sqlite3.connect(_db_uri(db, "rw"), uri=True, timeout=timeout, isolation_level=None)
        applied, left, leased = [], 0, 0
        try:
            try:
                con.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as e:
                if _is_busy(e):
                    return _result(now, False, [], 0, 0, [], skipped="locked")
                raise
            try:
                plan, left, leased = _plan(con, now)
                applied = _apply(con, plan)
                con.execute("COMMIT")
            except sqlite3.OperationalError as e:
                _safe_rollback(con)
                if _is_busy(e):
                    return _result(now, False, [], 0, 0, [], skipped="locked")
                raise
            except BaseException:
                _safe_rollback(con)
                raise
        finally:
            con.close()
        log_error = False
        if applied:                                  # 只有 COMMIT 成功的改动才进日志
            try:
                _write_log(log, applied, now)
            except OSError:
                log_error = True
                _print_unlogged(applied)
    return _result(now, False, [p["rule"] for p in applied], left, leased,
                   [p["id"] for p in applied], log_error=log_error)


def _safe_rollback(con):
    try:
        con.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def enabled():
    """MG_JOB_RECONCILE=0 时关闭常驻销账。"""
    return os.environ.get("MG_JOB_RECONCILE", "1") != "0"


def _loop(interval, first_delay=0):
    if first_delay:
        time.sleep(first_delay)                        # 首轮前等待：代理重启不立即写库
    while True:
        try:
            r = reconcile_once()
            n = r["done"] + r["retired_buffer"] + r["retired_git"]
            if n:
                print("[reconcile] 销账 %d（done %d，退役 buffer %d / git %d，仍挂起 %d）"
                      % (n, r["done"], r["retired_buffer"], r["retired_git"], r["left_pending"]), flush=True)
            elif r.get("skipped"):
                print("[reconcile] 库忙，本轮跳过", flush=True)
        except Exception as e:                         # 任何错误都不能让代理线程退出
            print("[reconcile] 本轮失败：%s" % type(e).__name__, flush=True)
        time.sleep(interval)


def start(interval=INTERVAL_S, first_delay=FIRST_DELAY_S):
    """启动常驻守护线程：启动后先等 first_delay 秒（默认 60）再跑第一轮，之后每 interval 秒一轮。
    MG_JOB_RECONCILE=0 时不启动，返回 None。"""
    if not enabled():
        print("[reconcile] MG_JOB_RECONCILE=0，销账器未启动", flush=True)
        return None
    t = threading.Thread(target=_loop, args=(interval, first_delay), name="job-reconcile", daemon=True)
    t.start()
    return t
