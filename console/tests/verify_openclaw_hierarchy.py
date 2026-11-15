# -*- coding: utf-8 -*-
"""Read-only OpenClaw Agent→conversation→message hierarchy regression tests.

All source records are generated under a temporary directory; no real profile data is read.
"""
import builtins
import hashlib
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "proxy"))

TMP = tempfile.mkdtemp(prefix="mg_openclaw_hierarchy_")
ROOT = os.path.join(TMP, "openclaw")
os.environ["OPENCLAW_STATE_DIR"] = ROOT
import local_agents as la  # noqa: E402

failures = []


def check(name, condition, detail=""):
    print("[%s] %s %s" % ("OK " if condition else "FAIL", name, detail))
    if not condition:
        failures.append(name)


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def fingerprint(path):
    with open(path, "rb") as stream:
        digest = hashlib.sha256(stream.read()).hexdigest()
    stat = os.stat(path)
    return digest, stat.st_size, stat.st_mtime_ns


def main():
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    alpha = os.path.join(ROOT, "agents", "agent-alpha", "sessions", "shared.jsonl")
    beta = os.path.join(ROOT, "agents", "agent-beta", "sessions", "shared.jsonl")
    trajectory = os.path.join(ROOT, "agents", "agent-alpha", "sessions", "shared.trajectory.jsonl")
    malformed = os.path.join(ROOT, "agents", "agent-alpha", "sessions", "broken.jsonl")
    loose = os.path.join(ROOT, "agents", "loose.jsonl")

    write_jsonl(alpha, [
        {"type": "session", "sessionId": "payload-must-not-override-native-id"},
        {"type": "message", "timestamp": now, "message": {"role": "user", "content": "Alpha request"}},
        {"type": "message", "timestamp": now, "message": {"role": "assistant", "content": [{"type": "text", "text": "Alpha answer sk-abcdefghijklmnopqrstu"}]}},
    ])
    write_jsonl(beta, [
        {"type": "message", "timestamp": now, "message": {"role": "user", "content": "Beta request"}},
    ])
    write_jsonl(trajectory, [{"type": "message", "message": {"role": "user", "content": "trajectory must not appear"}}])
    os.makedirs(os.path.dirname(malformed), exist_ok=True)
    with open(malformed, "wb") as stream:
        stream.write(b'{"type":"message","message":{"role":"user","content":"kept"}}\nnot-json\n')
    write_jsonl(loose, [{"type": "message", "message": {"role": "user", "content": "no native owner"}}])
    malformed_content = os.path.join(ROOT, "agents", "agent-alpha", "sessions", "bad-content.jsonl")
    write_jsonl(malformed_content, [
        {"type": "message", "message": {"role": "user", "content": 123}},
        {"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": 42}, "bad-block"]}},
    ])

    before_alpha = fingerprint(alpha)
    before_beta = fingerprint(beta)
    result = la.scan_openclaw_hierarchy()
    agents = {agent["native_agent_id"]: agent for agent in result["agents"]}
    check("two native agents enumerated", set(agents) == {"agent-alpha", "agent-beta"}, str(list(agents)))
    alpha_rows = {row["conversation_id"]: row for row in agents["agent-alpha"]["conversations"]}
    beta_rows = {row["conversation_id"]: row for row in agents["agent-beta"]["conversations"]}
    check("same session filename isolated by agent", alpha_rows["shared"]["source"]["native_agent_id"] == "agent-alpha"
          and beta_rows["shared"]["source"]["native_agent_id"] == "agent-beta"
          and alpha_rows["shared"]["messages"][0]["text"] == "Alpha request"
          and beta_rows["shared"]["messages"][0]["text"] == "Beta request")
    check("native id derives from directory, not payload", agents["agent-alpha"]["native_agent_id"] == "agent-alpha"
          and "identity_card_id" not in json.dumps(result))
    check("trajectory excluded", "shared.trajectory" not in json.dumps(result)
          and len([r for r in agents["agent-alpha"]["conversations"] if r["conversation_id"] == "shared"]) == 1)
    check("malformed conversation reports partial", alpha_rows["broken"]["status"] == "partial"
          and "malformed_jsonl_rows" in alpha_rows["broken"]["issues"])
    bad_content = alpha_rows["bad-content"]
    check("malformed content is isolated to conversation",
          bad_content["status"] == "partial"
          and "malformed_message_content" in bad_content["issues"]
          and result["status"] == "partial")
    check("unassigned loose JSONL exposed", result["status"] == "partial" and result["unassigned"]
          and result["unassigned"][0]["status"] == "unassigned")
    truncated = la.scan_openclaw_hierarchy(agent_id="agent-alpha", limit=1)
    check("conversation truncation propagates to top-level status",
          truncated["status"] == "partial"
          and truncated["agents"][0]["status"] == "partial"
          and "conversation_limit_reached" in truncated["agents"][0]["issues"])
    check("messages bounded and secret-redacted", len(alpha_rows["shared"]["messages"]) <= 20
          and "sk-abcdefghijklmnopqrstu" not in json.dumps(result)
          and "***" in json.dumps(result))
    check("source files unchanged by scan", fingerprint(alpha) == before_alpha and fingerprint(beta) == before_beta)

    selected = la.scan_openclaw_hierarchy(agent_id="agent-beta")
    check("agent filter keeps native hierarchy", [a["native_agent_id"] for a in selected["agents"]] == ["agent-beta"])
    missing = la.scan_openclaw_hierarchy(agent_id="does-not-exist")
    check("unknown agent is explicit unassigned", missing["status"] == "unassigned" and missing["unassigned"])

    real_open = builtins.open
    denied = os.path.abspath(beta)

    def fail_one_read(file, *args, **kwargs):
        try:
            target = os.path.abspath(os.fspath(file))
        except (TypeError, ValueError):
            target = ""
        if target == denied and args and "b" in args[0]:
            raise PermissionError("fixture read denied")
        return real_open(file, *args, **kwargs)

    builtins.open = fail_one_read
    try:
        failed = la.scan_openclaw_hierarchy(agent_id="agent-beta")
    finally:
        builtins.open = real_open
    failed_conversation = failed["agents"][0]["conversations"][0]
    check("unreadable file reports error rather than disappearing", failed["status"] in ("error", "partial")
          and failed_conversation["status"] == "error"
          and any("read_error:PermissionError" in issue for issue in failed_conversation["issues"]),
          json.dumps(failed_conversation, ensure_ascii=False))

    print("\nConclusion: %s" % ("all passed" if not failures else "failed %d: %s" % (len(failures), ", ".join(failures))))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
