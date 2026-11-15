"""Synthetic OpenClaw SQLite/config regression; never opens an installed profile.

Why the store handling is explicit: the first version of this fixture created SQLite
stores with ``with sqlite3.connect(store) as conn:``. On Windows that context manager
commits the transaction but never closes the handle, so ``TemporaryDirectory.cleanup()``
raised ``PermissionError: [WinError 32]``. Every store below is opened through
``contextlib.closing`` and committed explicitly before the handle is released.

Coverage:
1. sqlite store path: two native Agents sharing conversation ids and display names stay
   isolated (no message or name bleed-through).
2. ``agents.entries`` supplies display names; directory-only Agents stay unassigned.
3. explicit top-level states: empty / partial / error / unassigned.
4. native run statuses are passed through untouched (unknown stays unknown, never guessed).
5. legacy JSONL is ignored while a sqlite store exists (documented task-167 behaviour).
6. repeat reads are stable and the source stores are byte-for-byte unchanged.
7. the cross-client flat scanner still reports Claude/Codex/OpenClaw fixtures.

Everything is synthetic inside a TemporaryDirectory. ``OPENCLAW_STATE_DIR`` and the other
client roots point there, so no installed profile, real conversation, credential, or
database is read. The script exits non-zero on any failed assertion.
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

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "proxy" / "local_agents.py"

SESSION_WINDOWS_DDL = """
CREATE TABLE session_windows (
    session_id TEXT PRIMARY KEY,
    display_name TEXT,
    status TEXT,
    started_at INTEGER,
    ended_at INTEGER,
    transcript_updated_at INTEGER,
    model TEXT,
    updated_at INTEGER,
    created_at INTEGER
)
""".strip()

FTS_DDL = """
CREATE TABLE session_transcript_fts (
    text TEXT,
    session_id TEXT,
    message_id TEXT,
    role TEXT,
    timestamp INTEGER
)
""".strip()


def load_module(path: Path):
    spec = importlib.util.spec_from_file_location("local_agents_fixture", path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def write_store(path: Path, sessions):
    """Create one synthetic OpenClaw agent store.

    ``closing`` guarantees the handle is released even if an assertion or SQL error
    fires midway; the explicit ``commit()`` is what ``with sqlite3.connect(...)`` used to
    provide but ``closing`` does not. Both are required on Windows.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(SESSION_WINDOWS_DDL)
        conn.execute(FTS_DDL)
        for session in sessions:
            conn.execute(
                "INSERT INTO session_windows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session["session_id"],
                    session["display_name"],
                    session["status"],
                    session.get("started_at", 1700000000000),
                    session.get("ended_at"),
                    session.get("transcript_updated_at", 1700000001000),
                    session.get("model", "fixture"),
                    1700000001000,
                    1700000000000,
                ),
            )
            for index, message in enumerate(session["messages"]):
                conn.execute(
                    "INSERT INTO session_transcript_fts VALUES (?, ?, ?, ?, ?)",
                    (
                        message["text"],
                        session["session_id"],
                        f"{session['session_id']}-m{index}",
                        message["role"],
                        1700000001000 + index,
                    ),
                )
        conn.commit()


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")


def digest(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def session_factory(agent_id: str):
    """Two conversations with the *same* ids/display names for every Agent."""
    sessions = []
    for sid in ("shared", "second"):
        sessions.append(
            {
                "session_id": sid,
                "display_name": f"同名对话 {sid}",
                "status": "closed",
                "messages": [
                    {"role": "user", "text": f"{agent_id}:{sid}:user"},
                    {"role": "assistant", "text": f"{agent_id}:{sid}:assistant"},
                ],
            }
        )
    return sessions


def main():
    with tempfile.TemporaryDirectory(prefix="mg_oc_sqlite_") as directory:
        root = Path(directory)
        home = root / "home"
        home.mkdir()
        state = root / "openclaw"
        state.mkdir()

        # Isolate every client root: the flat scanner and the hierarchy scanner must only
        # ever see these temporary directories, never the operator's profile.
        env = {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(root / "appdata"),
            "LOCALAPPDATA": str(root / "localappdata"),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            "CODEX_HOME": str(home / ".codex"),
            "OPENCLAW_STATE_DIR": str(state),
            "DSH_HOME": str(home / ".dsh"),
            "GEMINI_CLI_HOME": str(home / ".gemini"),
            "KIMI_CODE_HOME": str(home / ".kimi-code"),
            "HERMES_HOME": str(home / ".hermes"),
            "WORKBUDDY_CONFIG_DIR": str(home / ".workbuddy"),
        }
        os.environ.update(env)
        module = load_module(MODULE_PATH)

        (state / "openclaw.json").write_text(
            json.dumps(
                {"agents": {"entries": {"alpha": {"name": "Alpha fixture"},
                                        "beta": {"name": "Beta fixture"}}}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        stores = {}
        for agent_id in ("alpha", "beta"):
            stores[agent_id] = state / "agents" / agent_id / "agent" / "openclaw-agent.sqlite"
            write_store(stores[agent_id], session_factory(agent_id))

        # Directory-only Agent: no config entry, but a real store. Must stay "unassigned".
        stores["gamma"] = state / "agents" / "gamma" / "agent" / "openclaw-agent.sqlite"
        write_store(
            stores["gamma"],
            [{
                "session_id": "unknown-state",
                "display_name": "未知状态对话",
                "status": "waiting-for-approval",  # not part of the known vocabulary
                "messages": [{"role": "user", "text": "gamma:unknown-state:user"}],
            }],
        )

        # Broken store: bytes are not a SQLite database, the read must degrade to error.
        broken = state / "agents" / "delta" / "agent" / "openclaw-agent.sqlite"
        broken.parent.mkdir(parents=True)
        broken.write_bytes(b"this is not a sqlite database")

        # Legacy JSONL inside an Agent that already has a sqlite store: must be ignored.
        write_jsonl(
            state / "agents" / "alpha" / "sessions" / "legacy.jsonl",
            [{"type": "user", "text": "SHOULD-NOT-APPEAR-alpha"}],
        )
        # Loose JSONL at agents/ root: attributed to nobody, surfaced as unassigned.
        write_jsonl(state / "agents" / "loose.jsonl", [{"type": "user", "text": "loose"}])

        before = {agent: (digest(path), path.stat().st_mtime_ns) for agent, path in stores.items()}

        result = module.scan_openclaw_hierarchy()
        agents = {item["native_agent_id"]: item for item in result["agents"]}

        # --- 1) two Agents, identical conversation ids, strict isolation ---
        assert {"alpha", "beta", "gamma", "delta"} <= set(agents), result
        for agent_id in ("alpha", "beta"):
            agent = agents[agent_id]
            assert agent["source"] == {"kind": "openclaw", "native_agent_id": agent_id}, agent
            assert agent["name"] == {"alpha": "Alpha fixture", "beta": "Beta fixture"}[agent_id]
            assert agent["assigned"] is True, agent
            rows = {item["conversation_id"]: item for item in agent["conversations"]}
            assert set(rows) == {"shared", "second"}, agent
            for sid, row in rows.items():
                assert row["source"]["kind"] == "openclaw_sqlite", row
                assert row["source"]["native_agent_id"] == agent_id, row
                assert row["display_name"] == f"同名对话 {sid}", row
                texts = [message["text"] for message in row["messages"]]
                assert texts == [f"{agent_id}:{sid}:user", f"{agent_id}:{sid}:assistant"], row
            # Same display names on both Agents, but no message text may cross over.
            alpha_names = {item["display_name"] for item in agents["alpha"]["conversations"]}
            beta_names = {item["display_name"] for item in agents["beta"]["conversations"]}
            assert alpha_names == beta_names, (alpha_names, beta_names)
        print("PASS isolation: two Agents with identical conversation ids/names keep their own messages")

        # --- 2) directory-only Agent keeps the native id and stays unassigned ---
        gamma = agents["gamma"]
        assert gamma["assigned"] is False and gamma["name"] == "gamma", gamma
        print("PASS names: agents.entries supplies display names; directory-only Agent is unassigned")

        # --- 3) unknown native run status is passed through, not mapped or guessed ---
        unknown = agents["gamma"]["conversations"][0]
        assert unknown["native_status"] == "waiting-for-approval", unknown
        assert unknown["status"] == "ok", unknown
        print("PASS unknown-state: native status passes through untouched")

        # --- 4) broken store degrades to an explicit error, not a fake empty list ---
        delta = agents["delta"]
        assert delta["status"] == "error", delta
        assert delta["conversations"] == [], delta
        assert any(error.get("code") == "sqlite_read_error" for error in delta["errors"]), delta
        print("PASS error: unreadable sqlite store surfaces sqlite_read_error")

        # --- 5) legacy JSONL under a sqlite-backed Agent is ignored (known behaviour) ---
        assert "SHOULD-NOT-APPEAR-alpha" not in json.dumps(result, ensure_ascii=False), "legacy JSONL leaked"
        print("PASS precedence: sqlite store wins and legacy JSONL is not mixed in")

        # --- 6) top-level unassigned + partial aggregation ---
        assert result["unassigned"], result
        assert result["unassigned"][0]["reason"] == "missing_agent_directory", result["unassigned"]
        assert result["status"] == "partial", result["status"]
        print("PASS status: loose JSONL is unassigned and the response is partial")

        # --- 7) limit truncation marks the Agent partial; message limit keeps the tail ---
        limited = module.scan_openclaw_hierarchy(limit=1, messages=1)
        limited_agents = {item["native_agent_id"]: item for item in limited["agents"]}
        for agent_id in ("alpha", "beta"):
            agent = limited_agents[agent_id]
            assert agent["status"] == "partial", agent
            assert agent["issues"] == ["conversation_limit_reached"], agent
            assert len(agent["conversations"]) == 1, agent
            conversation = agent["conversations"][0]
            sid = conversation["conversation_id"]
            assert [m["text"] for m in conversation["messages"]] == [
                f"{agent_id}:{sid}:assistant"
            ], agent
        assert limited["status"] == "partial", limited["status"]
        print("PASS partial: limit truncation is explicit and message limit keeps the latest tail")

        # --- 8) global empty state ---
        empty_state = root / "empty-openclaw"
        empty_state.mkdir()
        os.environ["OPENCLAW_STATE_DIR"] = str(empty_state)
        empty = module.scan_openclaw_hierarchy()
        assert empty["status"] == "empty" and empty["agents"] == [], empty
        print("PASS empty: missing agents directory reports explicit empty state")

        # --- 9) unreadable store root: a file where the agents directory should be ---
        broken_state = root / "broken-openclaw"
        broken_state.mkdir()
        (broken_state / "agents").write_text("not a directory", encoding="utf-8")
        os.environ["OPENCLAW_STATE_DIR"] = str(broken_state)
        failed = module.scan_openclaw_hierarchy()
        assert failed["status"] == "error", failed
        assert failed["errors"][0]["code"] == "directory_read_error", failed
        print("PASS error-root: an unreadable agents root reports directory_read_error")

        # --- 10) unknown Agent selector ---
        os.environ["OPENCLAW_STATE_DIR"] = str(state)
        missing = module.scan_openclaw_hierarchy(agent_id="does-not-exist")
        assert missing["status"] == "unassigned", missing
        selector_misses = [item for item in missing["unassigned"]
                           if item.get("native_agent_id") == "does-not-exist"]
        assert selector_misses and selector_misses[0]["reason"] == "native_agent_not_found", missing
        print("PASS unknown-agent: selector miss is unassigned, not empty success")

        # --- 11) repeat read stability + source immutability ---
        first = module.scan_openclaw_hierarchy()
        second = module.scan_openclaw_hierarchy()
        assert first == second, "repeat read is not stable"
        for agent, (expected_digest, expected_mtime) in before.items():
            path = stores[agent]
            assert (digest(path), path.stat().st_mtime_ns) == (expected_digest, expected_mtime), agent
        print("PASS immutability: repeat reads are equal and stores are byte-for-byte unchanged")

        # --- 12) cross-client flat scanner regression ---
        write_jsonl(
            home / ".claude" / "projects" / "fixture-project" / "claude-session.jsonl",
            [{"type": "user", "message": {"role": "user", "content": "claude fixture"},
              "timestamp": "2026-01-01T00:00:00Z", "sessionId": "claude-session"}],
        )
        write_jsonl(
            home / ".codex" / "sessions" / "2026" / "01" / "01" / "rollout-fixture.jsonl",
            [{"type": "message", "role": "user", "content": "codex fixture",
              "timestamp": "2026-01-01T00:00:00Z"}],
        )
        flat = module.scan(hours=720, force=True)
        flat_agents = {item["id"]: item for item in flat["agents"]}
        for agent_id in ("claude-code", "codex"):
            assert agent_id in flat_agents, flat_agents.keys()
            assert flat_agents[agent_id]["total_sessions"] >= 1, flat_agents[agent_id]
        # OpenClaw 原生 Agent 现在是各自独立的普通节点（id = openclaw:<原生 id>），会话数就是自己库里的数，
        # 旧版 jsonl（alpha 的 legacy.jsonl）在有 SQLite 会话时仍然不读，所以 alpha 是 2 不是 3。
        assert "openclaw" not in flat_agents, flat_agents.keys()
        assert flat_agents["openclaw:alpha"]["total_sessions"] == 2, flat_agents["openclaw:alpha"]
        assert flat_agents["openclaw:beta"]["total_sessions"] == 2, flat_agents["openclaw:beta"]
        assert flat_agents["openclaw:gamma"]["total_sessions"] == 1, flat_agents["openclaw:gamma"]
        assert flat_agents["openclaw:delta"]["read_status"] == "error", flat_agents["openclaw:delta"]
        print("PASS cross-client: Claude/Codex unchanged; OpenClaw native Agents are separate nodes with their own counts")

    print("PASS: all synthetic OpenClaw sqlite/config checks passed")
    print("NOTE: synthetic schema coverage does not verify installed OpenClaw compatibility")


if __name__ == "__main__":
    main()
