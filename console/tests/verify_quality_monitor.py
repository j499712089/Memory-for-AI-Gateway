# -*- coding: utf-8 -*-
"""记忆体检面板（005-memory-quality）离线 + HTTP 验证。

离线用例：所有路径都 monkeypatch 到临时目录，结束时清理（try/finally），不写真实 run/quality。
HTTP 用例：需要控制台代理在 127.0.0.1:8200 上运行且已加载 /api/quality/* 路由；
           路由没加载（代理未重启）或代理不可达时跳过并说明。

用法：python tests/verify_quality_monitor.py      （退出码 0 = 全部通过或仅跳过）
"""
import contextlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE_DIR = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(CONSOLE_DIR, "proxy"))
import quality_monitor as qm  # noqa: E402

BOOTSTRAP_FILE = r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt"
PROXY_BASE = os.environ.get("MG_CONSOLE_URL", "http://127.0.0.1:8200")
RESULTS = []


@contextlib.contextmanager
def patched(**kwargs):
    """临时替换 qm 模块属性，退出时还原。"""
    old = {k: getattr(qm, k) for k in kwargs}
    try:
        for k, v in kwargs.items():
            setattr(qm, k, v)
        yield
    finally:
        for k, v in old.items():
            setattr(qm, k, v)


def reset_states():
    with qm._state_lock:
        for n in qm.CHECKS:
            qm._states[n].update(state="idle", started_at=None, finished_at=None,
                                 returncode=None, error=None, tail="")
        qm._threads.clear()


def record(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("[%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- 离线：summary ----------
def test_summary_offline():
    tmp = tempfile.mkdtemp(prefix="qm-sum-")
    try:
        qdir = os.path.join(tmp, "quality")
        os.makedirs(qdir)
        now = datetime.now(timezone.utc)
        # 三项有报告（分数 80 / 60 / 90），一项有报告但没分数，两项缺失
        reports = {
            "recall": {"score": 80.0, "ok": True},
            "hygiene": {"score": 60.0, "ok": False},
            "pipeline": {"score": 90.0, "ok": True},
            "budget": {"score": None, "ok": True},
        }
        for name, extra in reports.items():
            rec = dict(name=name, ts=iso(now - timedelta(hours=1)), summary="测试 " + name,
                       metrics={}, items=[{"id": "a", "ok": True, "detail": "x"},
                                          {"id": "b", "ok": False, "detail": "失败项"}],
                       duration_ms=1, **extra)
            with open(os.path.join(qdir, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False)
            with open(os.path.join(qdir, name + ".history.jsonl"), "w", encoding="utf-8") as f:
                for i in range(40):   # 写 40 条，应只返回最近 30 条
                    f.write(json.dumps({"ts": iso(now - timedelta(hours=40 - i)), "score": float(i), "ok": True},
                                       ensure_ascii=False) + "\n")
        with patched(QUALITY_DIR=qdir):
            s = qm.summary()
        # 总分 = (80 + 60 + 90) / 3 = 76.7（budget 分数为 None 不计入）
        record("summary.overall", s["overall"] == 76.7, "overall=%s" % s["overall"])
        record("summary.ok", s["ok"] is False, "ok=%s（hygiene 未及格，应为 False）" % s["ok"])
        miss = set(s["missing"])
        record("summary.missing", miss == {"consistency", "permission", "budget"}, "missing=%s" % sorted(miss))
        record("summary.history_30", len(s["checks"]["recall"]["history"]) == 30,
               "history=%d" % len(s["checks"]["recall"]["history"]))
        items = s["checks"]["hygiene"]["items"]
        record("summary.items_fail_first", items and items[0]["ok"] is False, "first_ok=%s" % (items[0]["ok"] if items else None))
        record("summary.absent_present_flag", s["checks"]["consistency"]["present"] is False, "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_summary_all_ok_passes():
    tmp = tempfile.mkdtemp(prefix="qm-sum2-")
    try:
        qdir = os.path.join(tmp, "quality")
        os.makedirs(qdir)
        now = datetime.now(timezone.utc)
        for name in qm.CHECKS:
            with open(os.path.join(qdir, name + ".json"), "w", encoding="utf-8") as f:
                json.dump({"name": name, "ts": iso(now), "ok": True, "score": 85.0, "summary": "", "items": []}, f)
        with patched(QUALITY_DIR=qdir):
            s = qm.summary()
        record("summary.all_pass", s["ok"] is True and s["overall"] == 85.0 and s["missing"] == [],
               "overall=%s ok=%s" % (s["overall"], s["ok"]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- 离线：pipeline_check ----------
def _make_db(path, rows):
    if os.path.exists(path):
        os.remove(path)          # 同一个临时库会被重建多次，先删再建
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, queue TEXT, status TEXT, created_at TEXT, finished_at TEXT)")
    for i, (q, st, created, fin) in enumerate(rows):
        con.execute("INSERT INTO jobs VALUES (?,?,?,?,?)", ("j%d" % i, q, st, created, fin))
    con.commit()
    con.close()


def test_pipeline_structure_and_score():
    tmp = tempfile.mkdtemp(prefix="qm-pipe-")
    try:
        db = os.path.join(tmp, "gw.db")
        qdir = os.path.join(tmp, "quality")
        now = datetime(2026, 11, 14, 12, 0, 0, tzinfo=timezone.utc)
        old = iso(now - timedelta(days=3))
        rows = [("buffer_replay", "pending", old, None)] * 10
        rows += [("l1_refine", "done", iso(now - timedelta(hours=2)), iso(now - timedelta(hours=2)))]
        rows += [("l1_refine", "dead_letter", old, None)]
        _make_db(db, rows)
        # 积压 10：扣 0.5；提炼 2 小时前成功：不扣停滞；分数应为 99.5，ok = pending<50 且 24h 内成功 = True
        with patched(QUALITY_DIR=qdir):
            rec = qm.pipeline_check(db_path=db, log_path=os.path.join(tmp, "none.jsonl"), now=now,
                                    refine_probe=lambda: {"source": "x", "last_success_at": None, "error": None})
        required = {"name", "ts", "ok", "score", "summary", "metrics", "items", "duration_ms"}
        record("pipeline.keys", required <= set(rec), "keys_missing=%s" % sorted(required - set(rec)))
        record("pipeline.score", rec["score"] == 99.5 and rec["ok"] is True,
               "score=%s ok=%s" % (rec["score"], rec["ok"]))
        record("pipeline.metrics", rec["metrics"]["pending_total"] == 10 and rec["metrics"]["dead_letters"] == 1,
               "pending=%s dead=%s" % (rec["metrics"]["pending_total"], rec["metrics"]["dead_letters"]))
        ok_files = os.path.exists(os.path.join(qdir, "pipeline.json")) and \
            os.path.exists(os.path.join(qdir, "pipeline.history.jsonl"))
        record("pipeline.report_files", ok_files, "pipeline.json / history 写入临时目录")
        # 积压 60 + 无任何提炼成功 -> 扣 3 + 40，分数 57，ok False
        _make_db(db, [("buffer_replay", "pending", old, None)] * 60)
        with patched(QUALITY_DIR=qdir):
            rec3 = qm.pipeline_check(db_path=db, log_path=os.path.join(tmp, "none.jsonl"), now=now,
                                     refine_probe=lambda: {"source": "x", "last_success_at": None, "error": None})
        record("pipeline.no_refine_penalty", rec3["score"] == 57.0 and rec3["ok"] is False,
               "score=%s ok=%s" % (rec3["score"], rec3["ok"]))
        with open(os.path.join(qdir, "pipeline.history.jsonl"), encoding="utf-8") as f:
            n_hist = len(f.read().splitlines())
        record("pipeline.history_appends", n_hist >= 2, "history_lines=%d" % n_hist)
        record("pipeline.reconcile_missing_ok", rec3["metrics"]["reconcile_log_exists"] is False,
               "销账器日志不存在时明确标注")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_pipeline_missing_db_scores_zero():
    tmp = tempfile.mkdtemp(prefix="qm-nodb-")
    try:
        with patched(QUALITY_DIR=os.path.join(tmp, "q")):
            rec = qm.pipeline_check(db_path=os.path.join(tmp, "absent.db"), log_path=os.path.join(tmp, "x.jsonl"),
                                    refine_probe=lambda: {"source": "x", "last_success_at": None})
        record("pipeline.missing_db", rec["score"] == 0.0 and rec["ok"] is False
               and not os.path.exists(os.path.join(tmp, "absent.db")),
               "score=%s 且不会创建数据库文件" % rec["score"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- 离线：run 的并发保护与错误 ----------
def test_run_concurrency_guard():
    tmp = tempfile.mkdtemp(prefix="qm-run-")
    try:
        reset_states()

        def slow_check(**_kw):
            time.sleep(1.0)
            return {"summary": "slow"}

        with patched(QUALITY_DIR=os.path.join(tmp, "q"), pipeline_check=slow_check):
            r1 = qm.run("pipeline")
            r2 = qm.run("pipeline")
            record("run.first_started", r1.get("started") is True and r1.get("status") == 202, "status=%s" % r1.get("status"))
            record("run.second_409", r2.get("status") == 409 and r2.get("started") is False, "status=%s" % r2.get("status"))
            t = qm._threads.get("pipeline")
            if t:
                t.join(10)
            st = qm.status()["checks"]["pipeline"]
            record("run.finished_state", st["state"] == "done", "state=%s" % st["state"])
            r3 = qm.run("pipeline")
            record("run.after_done_can_start", r3.get("started") is True, "status=%s" % r3.get("status"))
            qm._threads.get("pipeline") and qm._threads["pipeline"].join(10)
    finally:
        reset_states()
        shutil.rmtree(tmp, ignore_errors=True)


def test_run_missing_script_and_unknown():
    tmp = tempfile.mkdtemp(prefix="qm-miss-")
    try:
        reset_states()
        with patched(CONSOLE_DIR=tmp):          # 临时目录里没有任何检查脚本
            r = qm.run("recall")
            record("run.missing_script_422", r.get("status") == 422 and "文件不存在" in r.get("error", ""),
                   "status=%s" % r.get("status"))
            record("run.missing_script_state_idle", qm.status()["checks"]["recall"]["state"] == "idle",
                   "失败不进入 running 状态")
        r2 = qm.run("no_such_check")
        record("run.unknown_404", r2.get("status") == 404, "status=%s" % r2.get("status"))
    finally:
        reset_states()
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- HTTP（需要代理已加载 /api/quality/*）----------
def _bootstrap_key():
    try:
        txt = open(BOOTSTRAP_FILE, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""
    m = re.search(r"gw_bootstrap_\w+", txt)   # 只在内存里使用，不打印
    return m.group(0) if m else ""


def _get(path, key=None, method="GET"):
    req = urllib.request.Request(PROXY_BASE + path, method=method, data=(b"{}" if method == "POST" else None))
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def test_http_routes():
    """代理没加载新路由（或不可达）时跳过并说明，不算失败。"""
    try:
        code, body = _get("/api/quality/summary")
    except Exception as e:
        print("[SKIP] http.routes 代理不可达（%s），需要在总控重启代理后再跑" % e)
        return
    key = _bootstrap_key()
    if not key:
        print("[SKIP] http.routes 读不到引导 Key（BOOTSTRAP_CONFIG.txt），跳过 HTTP 用例")
        return
    code, body = _get("/api/quality/summary", key)
    if code != 200 or '"checks"' not in body:
        print("[SKIP] http.routes 代理尚未加载 /api/quality/*（返回 %s），需要总控重启代理后再跑" % code)
        return
    code_noauth, _ = _get("/api/quality/summary")
    record("http.requires_admin", code_noauth == 401, "无 Key 返回 %s" % code_noauth)
    data = json.loads(body)
    record("http.summary_shape", set(data) >= {"overall", "ok", "checks", "missing"}, "keys ok")
    code, body = _get("/api/quality/status", key)
    record("http.status_200", code == 200, "status=%s" % code)
    code, body = _get("/api/quality/run/no_such_check", key, method="POST")
    record("http.run_unknown_404", code == 404, "status=%s" % code)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows 控制台默认编码会把中文打成乱码
    except (AttributeError, ValueError):
        pass
    tests = [
        test_summary_offline,
        test_summary_all_ok_passes,
        test_pipeline_structure_and_score,
        test_pipeline_missing_db_scores_zero,
        test_run_concurrency_guard,
        test_run_missing_script_and_unknown,
        test_http_routes,
    ]
    for t in tests:
        try:
            t()
        except Exception as e:  # 单个用例崩溃记为失败，继续跑其它
            record(t.__name__, False, "异常：%s: %s" % (type(e).__name__, e))
    failed = [r for r in RESULTS if not r[1]]
    print("\n%d 项通过，%d 项失败" % (len(RESULTS) - len(failed), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
