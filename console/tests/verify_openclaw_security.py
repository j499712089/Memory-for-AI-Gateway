#!/usr/bin/env python3
"""Standalone security regression checks for the OpenClaw hierarchy reader.

Run from the repository root:

    python tests/verify_openclaw_security.py

The script is self-contained: it builds all fixtures under a throw-away temp directory and
redirects every home/environment variable *before* importing ``local_agents`` so the product
code can never fall back to a real OpenClaw/Claude/Codex profile. It exits non-zero when any
check fails.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="oc_security_")
STATE = os.path.join(TMP, "state")
HOME = os.path.join(TMP, "home")
OUTSIDE = os.path.join(TMP, "outside")

os.environ["OPENCLAW_STATE_DIR"] = STATE
for name in (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "DSH_HOME",
    "GEMINI_CLI_HOME",
    "KIMI_CODE_HOME",
    "HERMES_HOME",
    "WORKBUDDY_CONFIG_DIR",
):
    os.environ[name] = os.path.join(HOME, name.lower())

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "proxy"))

import local_agents as la

CHECKS = []


def check(name, fn):
    try:
        detail = fn()
        CHECKS.append((True, name, detail))
    except AssertionError as exc:
        CHECKS.append((False, name, str(exc)))
    except Exception as exc:  # noqa: BLE001 - report unexpected failures as check failures
        CHECKS.append((False, name, "%s: %s" % (type(exc).__name__, exc)))


def make_store(path, sessions, secret=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE session_windows (session_id TEXT, display_name TEXT, "
            "status TEXT, started_at TEXT, ended_at TEXT, transcript_updated_at TEXT, "
            "model TEXT, updated_at TEXT, created_at TEXT)"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE session_transcript_fts USING fts5("
            "message_id, role, timestamp, text, session_id)"
        )
        for index, session in enumerate(sessions):
            sid = session["session_id"]
            conn.execute(
                "INSERT INTO session_windows VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    session.get("display_name", sid),
                    "done",
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T01:00:00Z",
                    "2026-01-0%dT01:00:00Z" % (index % 9 + 1),
                    "model",
                    "2026-01-01T01:00:00Z",
                    "2026-01-01T00:00:00Z",
                ),
            )
            for number, text in enumerate(session["messages"]):
                conn.execute(
                    "INSERT INTO session_transcript_fts VALUES (?,?,?,?,?)",
                    (
                        "m%d" % number,
                        "user",
                        "2026-01-01T00:0%d:00Z" % number,
                        text,
                        sid,
                    ),
                )
        if secret:
            conn.execute(
                "INSERT INTO session_transcript_fts VALUES (?,?,?,?,?)",
                (
                    "msecret",
                    "user",
                    "2026-01-01T00:09:00Z",
                    "api_key=sk-LIVE-SECRET-abc123",
                    sessions[0]["session_id"],
                ),
            )
        conn.commit()
    finally:
        conn.close()


def make_broken_fts_store(path):
    """Store with a transcript table that exists but cannot be queried: the reader must
    surface a per-conversation error instead of returning an empty, healthy conversation."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE session_windows (session_id TEXT, display_name TEXT, "
            "status TEXT, started_at TEXT, ended_at TEXT, transcript_updated_at TEXT, "
            "model TEXT, updated_at TEXT, created_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE session_transcript_fts (message_id TEXT, role TEXT, timestamp TEXT)"
        )
        conn.execute(
            "INSERT INTO session_windows VALUES ('bad-1','Bad','done','2026-01-01T00:00:00Z',"
            "'2026-01-01T01:00:00Z','2026-01-01T01:00:00Z','model',"
            "'2026-01-01T01:00:00Z','2026-01-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()


def write_jsonl(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "message",
                    "message": {"role": "user", "content": text},
                    "timestamp": "2026-01-01T00:00:00Z",
                }
            )
            + "\n"
        )


def agent_of(response, native_id):
    for agent in response["agents"]:
        if agent["native_agent_id"] == native_id:
            return agent
    raise AssertionError("agent %r missing from response" % native_id)


def build_fixtures():
    os.makedirs(os.path.join(STATE, "agents"), exist_ok=True)
    make_store(
        os.path.join(STATE, "agents", "alpha", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "alpha-1", "messages": ["alpha:hello", "alpha:second"]}],
    )
    make_store(
        os.path.join(STATE, "agents", "empty", "agent", "openclaw-agent.sqlite"), []
    )
    write_jsonl(
        os.path.join(STATE, "agents", "empty", "sessions", "legacy.jsonl"),
        "empty:legacy:visible",
    )
    broken_path = os.path.join(
        STATE, "agents", "broken", "agent", "openclaw-agent.sqlite"
    )
    os.makedirs(os.path.dirname(broken_path), exist_ok=True)
    with open(broken_path, "wb") as stream:
        stream.write(b"this is not a sqlite database" * 32)
    make_store(
        os.path.join(OUTSIDE, "openclaw-agent.sqlite"),
        [{"session_id": "outside-1", "messages": ["outside:read:yes"]}],
    )
    make_store(
        os.path.join(STATE, "agents", "big", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "big-%d" % i, "messages": ["big:%d" % i]} for i in range(300)],
    )
    big_text = "x" * 900
    make_store(
        os.path.join(STATE, "agents", "huge", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "huge-1", "messages": [big_text] * 12}],
    )
    make_store(
        os.path.join(STATE, "agents", "secret", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "secret-1", "messages": ["secret:first"]}],
        secret=True,
    )
    # canonical store readable, but a second candidate (agentDir) points outside: the agent
    # must not report a clean "ok" while carrying errors.
    make_store(
        os.path.join(STATE, "agents", "partial", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "partial-1", "messages": ["partial:visible"]}],
    )
    make_broken_fts_store(
        os.path.join(STATE, "agents", "badsql", "agent", "openclaw-agent.sqlite")
    )
    for extra in ("big2", "big3"):
        make_store(
            os.path.join(STATE, "agents", extra, "agent", "openclaw-agent.sqlite"),
            [{"session_id": "%s-%d" % (extra, i), "messages": ["%s:%d" % (extra, i)]}
             for i in range(300)],
        )
    make_store(
        os.path.join(STATE, "agents", "ia", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "ia-1", "messages": ["ia:only"]}],
    )
    make_store(
        os.path.join(STATE, "agents", "ib", "agent", "openclaw-agent.sqlite"),
        [{"session_id": "ib-1", "messages": ["ib:only"]}],
    )
    with open(os.path.join(STATE, "openclaw.json"), "w", encoding="utf-8") as stream:
        json.dump(
            {
                "agents": {
                    "entries": {
                        "alpha": {"name": "Alpha"},
                        "empty": {"name": "Empty"},
                        "broken": {"name": "Broken"},
                        "badsql": {"name": "BadSql"},
                        "partial": {"name": "Partial", "agentDir": OUTSIDE},
                        "alias": {"name": "Alias", "agentDir": OUTSIDE},
                        "scalar": {"name": "Scalar", "agentDir": 42},
                        "../../outside_key": {"name": "Traversal"},
                    }
                }
            },
            stream,
        )


build_fixtures()


def test_state_root_isolated():
    assert os.path.normcase(
        la._home("OPENCLAW_STATE_DIR", ".openclaw")
    ) == os.path.normcase(STATE)
    root, _ = la._openclaw_config()
    assert os.path.normcase(root) == os.path.normcase(STATE), root
    payload = json.dumps(la.scan_openclaw_hierarchy())
    for leaked in ("outside:read:yes", "sk-LIVE-SECRET-abc123"):
        assert leaked not in payload


def test_absolute_agent_dir_rejected():
    response = la.scan_openclaw_hierarchy(agent_id="alias")
    agent = agent_of(response, "alias")
    codes = [error.get("code") for error in agent["errors"]]
    assert "store_path_outside_agent_root" in codes, codes
    assert agent["conversations"] == [], agent["conversations"]


def test_traversal_key_rejected():
    response = la.scan_openclaw_hierarchy()
    agent = agent_of(response, "../../outside_key")
    assert agent["status"] == "error"
    assert agent["errors"][0]["code"] == "invalid_native_agent_id", agent["errors"]
    assert agent["conversations"] == []


def test_junction_rejected():
    link = os.path.join(STATE, "agents", "junction")
    target = os.path.join(OUTSIDE, "..", "outside")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, target], capture_output=True, text=True
    )
    if result.returncode != 0:
        return "skipped (junction creation unavailable: %s)" % (
            result.stderr.strip()[:80],
        )
    try:
        response = la.scan_openclaw_hierarchy(agent_id="junction")
        agent = agent_of(response, "junction")
        codes = [error.get("code") for error in agent["errors"]]
        assert any(code in codes for code in (
            "agent_root_reparse_rejected", "store_reparse_point_rejected")), codes
        assert all(
            c["source"]["kind"] != "openclaw_sqlite" for c in agent["conversations"]
        )
    finally:
        os.rmdir(link)
    return "junction rejected"


def test_empty_store_does_not_hide_jsonl():
    response = la.scan_openclaw_hierarchy(agent_id="empty")
    agent = agent_of(response, "empty")
    kinds = [conversation["source"]["kind"] for conversation in agent["conversations"]]
    assert kinds == ["openclaw_jsonl"], kinds
    assert "sqlite_store_empty" in agent["issues"], agent.get("issues")


def test_broken_store_isolated():
    response = la.scan_openclaw_hierarchy()
    broken = agent_of(response, "broken")
    codes = [error.get("code") for error in broken["errors"]]
    assert broken["status"] == "error", broken["status"]
    assert "sqlite_read_error" in codes, codes
    assert agent_of(response, "alpha")["status"] == "ok"
    assert response["status"] == "partial", response["status"]


def test_scalar_agent_dir_does_not_crash():
    response = la.scan_openclaw_hierarchy()
    scalar = agent_of(response, "scalar")
    codes = [error.get("code") for error in scalar["errors"]]
    assert "invalid_agent_dir" in codes, codes
    assert agent_of(response, "alpha")["status"] == "ok"


def test_conversation_limit_and_time_bound():
    started = time.monotonic()
    response = la.scan_openclaw_hierarchy(agent_id="big", limit=3)
    elapsed = time.monotonic() - started
    agent = agent_of(response, "big")
    assert len(agent["conversations"]) == 3, len(agent["conversations"])
    assert "conversation_limit_reached" in agent["issues"], agent.get("issues")
    assert elapsed < 5.0, elapsed


def test_byte_budget_applied():
    response = la.scan_openclaw_hierarchy(agent_id="huge", max_bytes=4096)
    agent = agent_of(response, "huge")
    conversation = agent["conversations"][0]
    assert "byte_limit_reached" in conversation["issues"], conversation["issues"]
    assert conversation["status"] == "partial", conversation["status"]
    used = sum(
        len(message["text"].encode("utf-8")) for message in conversation["messages"]
    )
    assert used <= 4096, used


def test_malformed_config_does_not_crash():
    saved = os.environ["OPENCLAW_STATE_DIR"]
    try:
        for index, payload in enumerate((123, {"agents": []}, {"agents": {"entries": []}}, "x")):
            bad_state = os.path.join(TMP, "badcfg_%d" % index)
            os.makedirs(os.path.join(bad_state, "agents"), exist_ok=True)
            with open(os.path.join(bad_state, "openclaw.json"), "w", encoding="utf-8") as stream:
                json.dump(payload, stream)
            os.environ["OPENCLAW_STATE_DIR"] = bad_state
            response = la.scan_openclaw_hierarchy()
            assert response["source"] == "openclaw", response
            assert response["agents"] == [], response["agents"]
    finally:
        os.environ["OPENCLAW_STATE_DIR"] = saved
    return "malformed configs treated as absent"


def test_sessions_junction_rejected():
    agent_dir = os.path.join(STATE, "agents", "sesslink")
    os.makedirs(agent_dir, exist_ok=True)
    target = os.path.join(OUTSIDE, "sessions_target")
    write_jsonl(os.path.join(target, "secret.jsonl"), "outside:sessions:leak")
    link = os.path.join(agent_dir, "sessions")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, target], capture_output=True, text=True
    )
    if result.returncode != 0:
        return "skipped (junction creation unavailable: %s)" % result.stderr.strip()[:80]
    try:
        response = la.scan_openclaw_hierarchy(agent_id="sesslink")
        agent = agent_of(response, "sesslink")
        codes = [error.get("code") for error in agent["errors"]]
        assert "sessions_directory_reparse_rejected" in codes, codes
        assert "outside:sessions:leak" not in json.dumps(response)
        assert agent["conversations"] == [], agent["conversations"]
    finally:
        os.rmdir(link)
    return "sessions junction rejected"


def test_broken_transcript_not_silent():
    response = la.scan_openclaw_hierarchy(agent_id="badsql")
    agent = agent_of(response, "badsql")
    assert agent["conversations"], agent
    conversation = agent["conversations"][0]
    assert conversation["status"] == "error", conversation["status"]
    assert "message_read_error" in conversation["issues"], conversation["issues"]
    assert any(error.get("code") == "message_read_error" for error in agent["errors"]), (
        agent["errors"]
    )


def test_candidate_reject_marks_partial():
    response = la.scan_openclaw_hierarchy(agent_id="partial")
    agent = agent_of(response, "partial")
    assert agent["conversations"], agent
    codes = [error.get("code") for error in agent["errors"]]
    assert "store_path_outside_agent_root" in codes, codes
    assert agent["status"] == "partial", agent["status"]


def test_request_budget_bounded():
    response = la.scan_openclaw_hierarchy(limit=200)
    total = sum(len(agent["conversations"]) for agent in response["agents"])
    assert total <= la._OPENCLAW_MAX_TOTAL_CONVERSATIONS, total
    assert (
        response["limits"]["conversations_per_request"]
        == la._OPENCLAW_MAX_TOTAL_CONVERSATIONS
    ), response["limits"]
    assert any(
        "conversation_budget_exhausted" in agent.get("issues", [])
        for agent in response["agents"]
    ), "request-level conversation budget did not engage"


def test_read_only_source():
    path = os.path.join(STATE, "agents", "alpha", "agent", "openclaw-agent.sqlite")
    with open(path, "rb") as stream:
        before = hashlib.sha256(stream.read()).hexdigest()
    before_files = sorted(os.listdir(os.path.dirname(path)))
    la.scan_openclaw_hierarchy(agent_id="alpha")
    with open(path, "rb") as stream:
        after = hashlib.sha256(stream.read()).hexdigest()
    assert before == after
    assert sorted(os.listdir(os.path.dirname(path))) == before_files, (
        "side files created"
    )


def test_secret_redacted():
    response = la.scan_openclaw_hierarchy(agent_id="secret")
    payload = json.dumps(response)
    assert "sk-LIVE-SECRET-abc123" not in payload
    assert "***" in payload


def test_identity_isolation():
    response = la.scan_openclaw_hierarchy()
    for native_id, expected in (("ia", "ia:only"), ("ib", "ib:only")):
        agent = agent_of(response, native_id)
        texts = [
            message["text"]
            for conversation in agent["conversations"]
            for message in conversation["messages"]
        ]
        assert texts == [expected], (native_id, texts)


def test_route_static_contract():
    with open(
        os.path.join(REPO_ROOT, "proxy", "gateway-proxy.py"), "r", encoding="utf-8"
    ) as stream:
        gateway = stream.read()
    assert '"/api/agent/openclaw-hierarchy"' in gateway
    assert "self._local(self._agent_live" in gateway
    local_block = gateway.split("def _local(", 1)[1].split("\ndef ", 1)[0]
    assert "_require_admin" in local_block, "route must stay admin-gated"


def test_flat_scanner_unchanged():
    with open(
        os.path.join(REPO_ROOT, "proxy", "local_agents.py"), "r", encoding="utf-8"
    ) as stream:
        source = stream.read()
    assert "scan_openclaw_hierarchy" in source
    # The flat cross-client scanner must not call the OpenClaw-only sqlite/candidate helpers.
    flat = source.split("def scan_hierarchy(", 1)
    if len(flat) > 1:
        body = flat[1].split("\ndef ", 1)[0]
        for marker in (
            "_openclaw_sqlite_candidates",
            "_openclaw_read_sqlite",
            "_openclaw_jsonl_fallback",
        ):
            assert marker not in body, marker


def test_jsonl_enumeration_bounded():
    sessions = os.path.join(STATE, "agents", "manyjsonl", "sessions")
    os.makedirs(sessions, exist_ok=True)
    for index in range(2100):
        with open(os.path.join(sessions, "c%04d.jsonl" % index), "w", encoding="utf-8") as stream:
            stream.write('{"type":"message","message":{"role":"user","content":"x"}}\n')
    try:
        response = la.scan_openclaw_hierarchy(agent_id="manyjsonl", limit=200, messages=2)
        agent = agent_of(response, "manyjsonl")
        assert "directory_entries_truncated" in agent.get("issues", []), agent.get("issues")
        assert agent["status"] == "partial", agent["status"]
        assert len(agent["conversations"]) <= 200, len(agent["conversations"])
    finally:
        shutil.rmtree(os.path.join(STATE, "agents", "manyjsonl"), ignore_errors=True)
    return "2100 directory entries -> bounded"


def test_sqlite_never_opened_by_path():
    store = os.path.join(STATE, "agents", "alpha", "agent", "openclaw-agent.sqlite")
    targets = []
    real_connect = sqlite3.connect

    def spy(database, *args, **kwargs):
        targets.append(database)
        return real_connect(database, *args, **kwargs)

    sqlite3.connect = spy
    try:
        response = la.scan_openclaw_hierarchy(agent_id="alpha")
    finally:
        sqlite3.connect = real_connect
    agent = agent_of(response, "alpha")
    assert agent["status"] == "ok", (agent["status"], agent["errors"])
    assert targets, "sqlite was never opened"
    for target in targets:
        assert target == ":memory:", target
    assert os.path.normcase(store) not in [os.path.normcase(str(t)) for t in targets]
    return "sqlite opened from verified bytes only"


def test_sqlite_identity_mismatch_rejected():
    import builtins

    store = os.path.join(STATE, "agents", "alpha", "agent", "openclaw-agent.sqlite")
    other = os.path.join(TMP, "swap.bin")
    with open(other, "wb") as stream:
        stream.write(b"not the verified file")
    real_open = builtins.open

    def swapped(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.fspath(file) == store and "b" in mode:
            return real_open(other, mode, *args, **kwargs)
        return real_open(file, mode, *args, **kwargs)

    builtins.open = swapped
    try:
        result = la._openclaw_read_sqlite(store, 5, 5, 4096)
    finally:
        builtins.open = real_open
    assert result["errors"], result
    assert result["errors"][0]["code"] == "store_changed_during_read", result["errors"]
    assert result["sessions"] == []
    return "handle identity mismatch rejected"


def test_sqlite_store_size_cap():
    store = os.path.join(STATE, "agents", "alpha", "agent", "openclaw-agent.sqlite")
    original = la._OPENCLAW_MAX_STORE_BYTES
    la._OPENCLAW_MAX_STORE_BYTES = 16
    try:
        result = la._openclaw_read_sqlite(store, 5, 5, 4096)
    finally:
        la._OPENCLAW_MAX_STORE_BYTES = original
    assert result["errors"], result
    assert result["errors"][0]["code"] == "sqlite_store_too_large", result["errors"]
    assert result["sessions"] == []
    return "oversize store fails closed"


for name, fn in [
    ("state root isolated before import", test_state_root_isolated),
    ("absolute agentDir rejected", test_absolute_agent_dir_rejected),
    ("config-key traversal rejected", test_traversal_key_rejected),
    ("junction reparse rejected", test_junction_rejected),
    ("empty store falls back to legacy JSONL", test_empty_store_does_not_hide_jsonl),
    ("broken store isolated", test_broken_store_isolated),
    ("scalar agentDir does not crash", test_scalar_agent_dir_does_not_crash),
    ("conversation limit bounded", test_conversation_limit_and_time_bound),
    ("byte budget applied to sqlite", test_byte_budget_applied),
    ("malformed config does not crash", test_malformed_config_does_not_crash),
    ("sessions junction rejected", test_sessions_junction_rejected),
    ("broken transcript is not silent", test_broken_transcript_not_silent),
    ("rejected candidate forces partial", test_candidate_reject_marks_partial),
    ("request-level budget bounded", test_request_budget_bounded),
    ("sqlite source is read-only", test_read_only_source),
    ("secrets redacted", test_secret_redacted),
    ("no cross-agent identity bleed", test_identity_isolation),
    ("route stays admin-gated", test_route_static_contract),
    ("flat scanner untouched", test_flat_scanner_unchanged),
    ("JSONL directory scan bounded", test_jsonl_enumeration_bounded),
    ("sqlite never opened by path", test_sqlite_never_opened_by_path),
    ("sqlite identity mismatch rejected", test_sqlite_identity_mismatch_rejected),
    ("sqlite store size cap fails closed", test_sqlite_store_size_cap),
]:
    check(name, fn)

failed = [item for item in CHECKS if not item[0]]
for ok, name, detail in CHECKS:
    print("%s %-42s %s" % ("PASS" if ok else "FAIL", name, detail))
print(
    "\nSUMMARY checks=%d pass=%d fail=%d"
    % (len(CHECKS), len(CHECKS) - len(failed), len(failed))
)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)
