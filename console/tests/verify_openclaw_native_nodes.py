"""OpenClaw 原生 Agent → 普通 Agent 节点：后端回归（全部用临时数据，不碰真实 OpenClaw / 会话 / 密钥）。

正确需求（本测试要证明的）：
1. 两个原生 Agent → /api/agent/local-sessions 里两个普通 agent 记录（id = openclaw:<原生 id>），不是一个 "openclaw"
2. 两个 Agent 有同名会话（同 session_id、同标题）也不串：各自只带自己的会话，agent:sid 全局唯一
3. 真实版本的 WAL 模式 SQLite 能读（以前前任的读取器一碰 WAL 库就 "unable to open database file"），源文件一个字节不动
4. 读取失败如实上浮（read_status / read_errors），不是「没有这个 Agent」：坏库 / 超大库 / WAL 里还有没合并的数据
5. 旧版 jsonl：没有 SQLite 会话时才读；有 SQLite 会话时不重复读
6. 其它客户端（Claude）的行为不变；没有任何原生 Agent 时退回原来的单行 openclaw
7. 文件没变就不重读 SQLite（缓存）

运行：python tests/verify_openclaw_native_nodes.py
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  -> " + str(detail)[:300]))
    if not ok:
        FAILS.append(name)


def load():
    spec = importlib.util.spec_from_file_location("la_native_fixture", REPO / "proxy" / "local_agents.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


DDL = ["""CREATE TABLE session_windows (session_id TEXT PRIMARY KEY, display_name TEXT, status TEXT, started_at INTEGER,
          ended_at INTEGER, transcript_updated_at INTEGER, model TEXT, updated_at INTEGER, created_at INTEGER)""",
       """CREATE TABLE session_transcript_fts (text TEXT, session_id TEXT, message_id TEXT, role TEXT, timestamp INTEGER)"""]


def write_store(path: Path, sessions, wal=False, checkpoint=True, keep_open=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
        if not checkpoint:
            conn.execute("PRAGMA wal_autocheckpoint=0")
    for d in DDL:
        conn.execute(d)
    now_ms = int(time.time() * 1000)
    for sess in sessions:
        conn.execute("INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?)",
                     (sess["id"], sess["name"], None, now_ms - 600_000, None, now_ms - sess.get("age_s", 120) * 1000,
                      sess.get("model", "fixture-model"), now_ms, now_ms - 600_000))
        for i, (role, text) in enumerate(sess["msgs"]):
            conn.execute("INSERT INTO session_transcript_fts VALUES (?,?,?,?,?)",
                         (text, sess["id"], "%s-%d" % (sess["id"], i), role, now_ms - 500_000 + i * 1000))
    conn.commit()
    if wal and checkpoint:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    if keep_open is not None:
        keep_open.append(conn)          # 调用方负责关闭：让 -wal 里留着没合并的数据
    else:
        conn.close()


def jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def digest(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def main():
    with tempfile.TemporaryDirectory(prefix="mg_oc_native_") as td:
        root = Path(td)
        home = root / "home"
        state = root / "openclaw"
        for d in (home, state):
            d.mkdir()
        os.environ.update({
            "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(root / "appdata"), "LOCALAPPDATA": str(root / "local"),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"), "CODEX_HOME": str(home / ".codex"), "OPENCLAW_STATE_DIR": str(state),
            "DSH_HOME": str(home / ".dsh"), "GEMINI_CLI_HOME": str(home / ".gemini"), "KIMI_CODE_HOME": str(home / ".kimi-code"),
            "HERMES_HOME": str(home / ".hermes"), "WORKBUDDY_CONFIG_DIR": str(home / ".workbuddy"),
        })
        la = load()

        # ---- 没有任何原生 Agent：退回原来的单行占位（不是凭空多出节点） ----
        empty = la.scan(hours=72, force=True)
        ids = [a["id"] for a in empty["agents"]]
        check("没有原生 Agent 时退回单行 openclaw，且不带原生字段", "openclaw" in ids and not any(i.startswith("openclaw:") for i in ids), ids)

        (state / "openclaw.json").write_text(json.dumps({"agents": {"entries": {
            "alpha": {"name": "阿尔法"}, "beta": {"name": "贝塔"}, "walagent": {"name": "WAL 库"}, "legacy": {"name": "旧版"},
            "broken": {"name": "坏库"}, "pending": {"name": "WAL 未合并"}}}}, ensure_ascii=False), encoding="utf-8")
        ag = state / "agents"

        def sess(agent, sid="shared"):     # 两个 Agent 用同一个会话 id、同一个标题
            return {"id": sid, "name": "同名会话", "msgs": [("user", "%s 的问题" % agent), ("assistant", "%s 的回答" % agent)]}

        write_store(ag / "alpha" / "agent" / "openclaw-agent.sqlite", [sess("alpha")])
        write_store(ag / "beta" / "agent" / "openclaw-agent.sqlite", [sess("beta"), sess("beta", "only-beta")])
        # 旧版 jsonl 放在有 SQLite 会话的 alpha 里：不能出现第二次
        jsonl(ag / "alpha" / "sessions" / "shared.jsonl", [{"type": "message", "timestamp": "2099-01-01T00:00:00Z",
              "message": {"role": "user", "content": "SHOULD-NOT-APPEAR-alpha"}}])
        # 真实版本：WAL 模式、已合并（-wal 空）
        wal_store = ag / "walagent" / "agent" / "openclaw-agent.sqlite"
        write_store(wal_store, [sess("walagent", "wal-1")], wal=True)
        # 旧版：只有 sessions/*.jsonl，没有 SQLite
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        jsonl(ag / "legacy" / "sessions" / "old1.jsonl", [
            {"type": "session", "timestamp": now_iso, "cwd": "C:/work/legacy"},
            {"type": "message", "timestamp": now_iso, "message": {"role": "user", "content": [{"type": "text", "text": "旧版会话的问题"}]}}])
        # 坏库
        (ag / "broken" / "agent").mkdir(parents=True)
        (ag / "broken" / "agent" / "openclaw-agent.sqlite").write_bytes(b"not a sqlite database")
        # WAL 里还有没合并的新会话（连接不关，-wal 留着）
        held = []
        write_store(ag / "pending" / "agent" / "openclaw-agent.sqlite", [sess("pending", "in-main")], wal=True)
        pc = sqlite3.connect(ag / "pending" / "agent" / "openclaw-agent.sqlite")
        pc.execute("PRAGMA journal_mode=WAL")
        pc.execute("PRAGMA wal_autocheckpoint=0")
        now_ms = int(time.time() * 1000)
        pc.execute("INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?)", ("in-wal", "在 WAL 里的会话", None, now_ms, None, now_ms, "m", now_ms, now_ms))
        pc.commit()
        held.append(pc)

        # Claude 的一个会话：证明其它客户端不受影响
        jsonl(home / ".claude" / "projects" / "p1" / "c1.jsonl", [
            {"type": "user", "timestamp": now_iso, "message": {"role": "user", "content": "claude 的问题"}, "sessionId": "c1"}])

        before = {p: digest(p) for p in (ag / "alpha" / "agent" / "openclaw-agent.sqlite", ag / "beta" / "agent" / "openclaw-agent.sqlite", wal_store)}

        calls = []
        real_read = la._openclaw_read_sqlite
        la._openclaw_read_sqlite = lambda *a, **k: (calls.append(a[0]), real_read(*a, **k))[1]

        d = la.scan(hours=72, force=True)
        agents = {a["id"]: a for a in d["agents"]}
        bysess = {}
        for s in d["sessions"]:
            bysess.setdefault(s["agent"], []).append(s)

        check("1. 两个原生 Agent = 两个独立节点（带命名空间 id），不再有单个 openclaw",
              "openclaw:alpha" in agents and "openclaw:beta" in agents and "openclaw" not in agents, list(agents))
        check("1b. 显示名来自 openclaw.json，原生 id 单独带着",
              agents["openclaw:alpha"]["name"] == "OpenClaw · 阿尔法（alpha）" and agents["openclaw:alpha"]["native_agent_id"] == "alpha"
              and agents["openclaw:alpha"]["configured"] is True, agents["openclaw:alpha"])
        a_s, b_s = bysess.get("openclaw:alpha", []), bysess.get("openclaw:beta", [])
        check("2. 同名会话不串：alpha 只有自己的 1 段，beta 只有自己的 2 段",
              len(a_s) == 1 and len(b_s) == 2, (len(a_s), len(b_s)))
        check("2b. 各自的内容只含自己的数据",
              "alpha" in a_s[0]["first_prompt"] and "beta" not in json.dumps(a_s, ensure_ascii=False)
              and all("beta" in x["first_prompt"] for x in b_s) and "alpha" not in json.dumps(b_s, ensure_ascii=False))
        keys = [s["agent"] + ":" + s["sid"] for s in d["sessions"]]
        check("2c. agent:sid 全局唯一（同名会话号 shared 出现在两个 Agent 里也不撞）", len(keys) == len(set(keys)), keys)
        check("2d. 会话数各算各的", agents["openclaw:alpha"]["sessions"] == 1 and agents["openclaw:beta"]["sessions"] == 2,
              (agents["openclaw:alpha"]["sessions"], agents["openclaw:beta"]["sessions"]))
        check("3. 有 SQLite 会话的 Agent 不重复读旧版 jsonl", "SHOULD-NOT-APPEAR" not in json.dumps(d["sessions"], ensure_ascii=False)
              and agents["openclaw:alpha"]["total_sessions"] == 1)
        w_s = bysess.get("openclaw:walagent", [])
        check("4. 真实的 WAL 模式 SQLite 能读出会话", len(w_s) == 1 and w_s[0]["first_prompt"] == "walagent 的问题"
              and agents["openclaw:walagent"]["read_status"] == "ok", (w_s and w_s[0]["first_prompt"], agents["openclaw:walagent"]))
        l_s = bysess.get("openclaw:legacy", [])
        check("5. 没有 SQLite 的 Agent 读旧版 jsonl", len(l_s) == 1 and l_s[0]["first_prompt"] == "旧版会话的问题", l_s)
        br = agents["openclaw:broken"]
        check("6. 坏库如实上浮：节点在，read_status=error，不是「没有这个 Agent」",
              br["read_status"] == "error" and "sqlite_read_error" in br["read_errors"] and br["sessions"] == 0 and br["configured"], br)
        pn = agents["openclaw:pending"]
        check("7. WAL 里有没合并的数据：能读的读出来，并如实标 partial + wal_not_applied",
              pn["read_status"] == "partial" and "wal_not_applied" in pn["read_errors"] and pn["total_sessions"] >= 1, pn)
        check("8. Claude 的会话不受影响", agents["claude-code"]["sessions"] == 1 and len(bysess.get("claude-code", [])) == 1)
        check("9. 源文件一个字节不动（内容 + 修改时间）", all(digest(p) == v for p, v in before.items()))

        # 缓存：文件没变，第二次不再读 SQLite
        n1 = len(calls)
        la.scan(hours=72, force=False)
        check("10. 文件没变就不重读 SQLite（缓存）", len(calls) == n1, (n1, len(calls)))

        # 超大库：如实报错，不是空
        la._OPENCLAW_MAX_STORE_BYTES = 2048
        d2 = la.scan(hours=72, force=True)
        by2 = {a["id"]: a for a in d2["agents"]}
        big = by2["openclaw:beta"]
        check("11. 超过读取上限的库：read_status=error + sqlite_store_too_large，不装成空",
              big["read_status"] == "error" and "sqlite_store_too_large" in big["read_errors"] and big["sessions"] == 0, big)
        al = by2["openclaw:alpha"]
        check("11b. 同样读不了库、但旧版 jsonl 读到了：partial（读到一部分），错误码照样带着",
              al["read_status"] == "partial" and "sqlite_store_too_large" in al["read_errors"], al)
        for c in held:
            c.close()

        # 输出里没有路径 / 密钥（会话记录只有显示名、文本、时间）
        blob = json.dumps(d, ensure_ascii=False)
        check("12. 输出不含临时目录的绝对路径", str(root).replace("\\", "/") not in blob.replace("\\\\", "/") and str(root) not in blob)

    print("\nSUMMARY failed=%d" % len(FAILS))
    raise SystemExit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
