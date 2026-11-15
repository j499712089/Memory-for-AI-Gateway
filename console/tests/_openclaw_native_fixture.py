"""给 verify_openclaw_native_nodes.mjs 造数据：临时 OpenClaw 目录 + 一个 Claude 会话，
用真实的 local_agents.scan() 产出 /api/agent/local-sessions 的 JSON，写到 argv[1]。全程不碰真实数据。"""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
out = sys.argv[1]
td = tempfile.mkdtemp(prefix="mg_oc_fx_")
root = Path(td)
home, state = root / "home", root / "openclaw"
home.mkdir()
state.mkdir()
os.environ.update({"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(root / "ad"), "LOCALAPPDATA": str(root / "lc"),
                   "CLAUDE_CONFIG_DIR": str(home / ".claude"), "CODEX_HOME": str(home / ".codex"), "OPENCLAW_STATE_DIR": str(state),
                   "DSH_HOME": str(home / ".dsh"), "GEMINI_CLI_HOME": str(home / ".gemini"), "KIMI_CODE_HOME": str(home / ".kimi-code"),
                   "HERMES_HOME": str(home / ".hermes"), "WORKBUDDY_CONFIG_DIR": str(home / ".workbuddy")})
spec = importlib.util.spec_from_file_location("la_fx", REPO / "proxy" / "local_agents.py")
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)

now_ms = int(time.time() * 1000)
DDL = ["CREATE TABLE session_windows (session_id TEXT PRIMARY KEY, display_name TEXT, status TEXT, started_at INTEGER, ended_at INTEGER, "
       "transcript_updated_at INTEGER, model TEXT, updated_at INTEGER, created_at INTEGER)",
       "CREATE TABLE session_transcript_fts (text TEXT, session_id TEXT, message_id TEXT, role TEXT, timestamp INTEGER)"]


def store(agent, sessions):
    p = state / "agents" / agent / "agent" / "openclaw-agent.sqlite"
    p.parent.mkdir(parents=True)
    c = sqlite3.connect(p)
    c.execute("PRAGMA journal_mode=WAL")            # 真实库是 WAL 模式
    for d in DDL:
        c.execute(d)
    for sid, name, age_s, msgs in sessions:
        c.execute("INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?)",
                  (sid, name, None, now_ms - 900_000, None, now_ms - age_s * 1000, "fx-model", now_ms, now_ms))
        for i, (role, text) in enumerate(msgs):
            c.execute("INSERT INTO session_transcript_fts VALUES (?,?,?,?,?)", (text, sid, "%s-%d" % (sid, i), role, now_ms - 800_000 + i * 1000))
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()


(state / "openclaw.json").write_text(json.dumps({"agents": {"entries": {
    "alpha": {"name": "阿尔法"}, "beta": {"name": "贝塔"}, "broken": {"name": "坏库"}, "idle": {"name": "没动静"}}}}, ensure_ascii=False), encoding="utf-8")
# 两个 Agent 都有叫「同名会话」、会话号都是 shared 的会话
store("alpha", [("shared", "同名会话", 60, [("user", "ALPHA 的问题"), ("assistant", "ALPHA 的回答")]),
                ("alpha-2", "阿尔法的另一段", 600, [("user", "ALPHA 第二段的问题")])])
store("beta", [("shared", "同名会话", 90, [("user", "BETA 的问题"), ("assistant", "BETA 的回答")]),
               ("beta-2", "贝塔的另一段", 700, [("user", "BETA 第二段的问题")]),
               ("beta-3", "贝塔的第三段", 800, [("user", "BETA 第三段的问题")])])
bad = state / "agents" / "broken" / "agent" / "openclaw-agent.sqlite"
bad.parent.mkdir(parents=True)
bad.write_bytes(b"not a sqlite database")
store("idle", [("old", "很久以前的会话", 60 * 3600 * 24 * 40, [("user", "IDLE 很久以前的问题")])])     # 40 天前：不在时间窗里
now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
cj = home / ".claude" / "projects" / "p1" / "c1.jsonl"
cj.parent.mkdir(parents=True)
cj.write_text(json.dumps({"type": "user", "timestamp": now_iso, "message": {"role": "user", "content": "CLAUDE 的问题"}, "sessionId": "c1"}) + "\n", encoding="utf-8")

data = la.scan(hours=72, limit=80, events=60, force=True)
Path(out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
print("fixture ok:", sorted(a["id"] for a in data["agents"] if a["sessions"] or a["id"].startswith("openclaw:")))
