# -*- coding: utf-8 -*-
"""本机 agent 会话扫描（proxy/local_agents.py）回归：用临时目录里造的三种格式会话文件，不碰真实数据。

覆盖：Claude Code / Codex / WorkBuddy 三种格式的标题、模型、最近提问、工具、状态判断、子代理识别、
     密钥打码、系统注入的提问被过滤、agent → 模型路由汇总、事件流排序；以及接口鉴权。
"""
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "proxy"))
failures = []


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("OK " if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name)


def w(path, lines, age_s=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for o in lines:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    t = time.time() - age_s
    os.utime(path, (t, t))


def main():
    tmp = tempfile.mkdtemp(prefix="mg_local_agents_")
    os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(tmp, "claude")
    os.environ["CODEX_HOME"] = os.path.join(tmp, "codex")
    os.environ["WORKBUDDY_CONFIG_DIR"] = os.path.join(tmp, "wb")
    import local_agents as la
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    w(os.path.join(tmp, "claude", "projects", "proj-a", "s1.jsonl"), [
        {"type": "custom-title", "customTitle": "回归会话甲", "sessionId": "s1"},
        {"type": "user", "timestamp": now, "cwd": "D:/work/proj-a", "message": {"role": "user", "content": "<system-reminder>x</system-reminder>帮我看看 sk-abcdefghijklmnopqrstu 这个"}},
        {"type": "assistant", "timestamp": now, "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 10, "cache_read_input_tokens": 90},
                                                            "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "C:/repo/beta/login.py"}},
                                                                        {"type": "tool_use", "name": "mcp__memory-gateway__save_memory", "input": {"title": "登录要点"}},
                                                                        {"type": "tool_use", "name": "Bash", "input": {}}]}},
        {"type": "user", "timestamp": now, "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        {"type": "user", "timestamp": now, "message": {"role": "user", "content": "Base directory for this skill: 注入的不算"}},
    ], age_s=10)
    w(os.path.join(tmp, "codex", "sessions", "2026", "10", "24", "rollout-x.jsonl"), [
        {"timestamp": now, "type": "session_meta", "payload": {"id": "cx1", "cwd": "C:/repo/beta", "forked_from_id": "p0"}},
        {"timestamp": now, "type": "turn_context", "payload": {"model": "deepseek-v4-flash"}},
        {"timestamp": now, "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions"}]}},
        {"timestamp": now, "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "修一下登录"}]}},
        {"timestamp": now, "type": "response_item", "payload": {"type": "function_call", "name": "shell"}},
        {"timestamp": now, "type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch\n*** Update File: C:/repo/beta/login.py\n@@\n"}},
        {"timestamp": now, "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 4321}}}},
    ], age_s=600)
    w(os.path.join(tmp, "wb", "projects", "p", "wb1.jsonl"), [
        {"type": "ai-title", "title": "每日归档", "timestamp": int(time.time() * 1000)},
        {"type": "message", "role": "user", "timestamp": int(time.time() * 1000), "content": [{"type": "input_text", "text": "整理今天的记录"}]},
        {"type": "function_call", "name": "read_file", "timestamp": int(time.time() * 1000), "providerData": {"model": "gpt-6-astra", "rawUsage": {"prompt_tokens": 777}}},
    ], age_s=3 * 3600)

    # OpenClaw：会话 jsonl（旁边的 *.trajectory.jsonl 不算会话）
    oc = os.path.join(tmp, "openclaw", "agents", "qq2", "sessions")
    w(os.path.join(oc, "oc1.jsonl"), [
        {"type": "session", "timestamp": now, "cwd": "D:/work/fengshui"},
        {"type": "model_change", "timestamp": now, "modelId": "deepseek-v4"},
        {"type": "message", "timestamp": now, "message": {"role": "user", "content": [{"type": "text", "text": "整理今天的风水笔记"}]}},
        {"type": "message", "timestamp": now, "message": {"role": "assistant", "model": "deepseek-v4", "content": [
            {"type": "toolCall", "name": "read", "partialArgs": "{\"path\": \"D:/work/fengshui/notes.md\"}"}]}},
    ], age_s=30)
    w(os.path.join(oc, "oc1.trajectory.jsonl"), [{"type": "x", "timestamp": now}], age_s=30)
    # Antigravity：会话摘要库
    import sqlite3
    agy = os.path.join(tmp, "agy"); os.makedirs(agy)
    con = sqlite3.connect(os.path.join(agy, "conversation_summaries.db"))
    con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, preview TEXT, step_count INT, last_modified_time TEXT,"
                " workspace_uris TEXT, status TEXT, agent_name TEXT, parent_conversation_id TEXT, nesting_depth INT, last_user_input_time TEXT)")
    t_agy = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 300)) + ".4571355+00:00"
    con.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("agy1", "视频审核报告", "看下这个视频 sk-abcdefghijklmnopqrstu", 6, t_agy, '["file:///C:/tmp/video_review_x"]',
                 "CASCADE_RUN_STATUS_IDLE", "", "", 0, t_agy))
    con.commit(); con.close()
    os.environ["OPENCLAW_STATE_DIR"] = os.path.join(tmp, "openclaw")
    os.environ["ANTIGRAVITY_CLI_DIR"] = agy
    # Kimi Code：sessions/wd_x/session_k1/agents/main/wire.jsonl + 会话目录的 state.json（工作目录）
    ms = int(time.time() * 1000)
    kd = os.path.join(tmp, "kimi-code", "sessions", "wd_proj_1", "session_k1")
    w(os.path.join(kd, "agents", "main", "wire.jsonl"), [
        {"type": "metadata", "created_at": ms}, {"type": "profile.bind", "modelAlias": "kimi-k3", "time": ms},
        {"type": "turn.prompt", "input": [{"type": "text", "text": "把首页改成深色"}], "time": ms},
        {"type": "context.append_loop_event", "event": {"type": "tool.call", "name": "Edit", "args": {"path": "C:/site/index.html"}}, "time": ms},
        {"type": "context.append_loop_event", "event": {"type": "content.part", "part": {"type": "text", "text": "改好了"}}, "time": ms},
        {"type": "context.append_loop_event", "event": {"type": "step.end", "usage": {"inputOther": 100, "inputCacheRead": 900, "inputCacheCreation": 0}}, "time": ms},
        {"type": "turn.ended", "time": ms}], age_s=20)
    with open(os.path.join(kd, "state.json"), "w", encoding="utf-8") as f:
        json.dump({"id": "session_k1", "cwd": "D:/work/site"}, f)
    os.environ["KIMI_CODE_HOME"] = os.path.join(tmp, "kimi-code")
    # Hermes：state.db 的 sessions + messages 两张表
    hd = os.path.join(tmp, "hermes"); os.makedirs(hd)
    con = sqlite3.connect(os.path.join(hd, "state.db"))
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model TEXT, title TEXT, started_at REAL, parent_session_id TEXT, tool_call_count INT)")
    con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL)")
    tn = time.time() - 7 * 60
    con.execute("INSERT INTO sessions VALUES ('h1','cli','deepseek-v4-pro','问天气',?,NULL,1)", (tn - 60,))
    con.executemany("INSERT INTO messages (session_id, role, content, tool_calls, tool_name, timestamp) VALUES (?,?,?,?,?,?)", [
        ("h1", "user", "明天北京天气", None, None, tn - 30),
        ("h1", "assistant", "", json.dumps([{"type": "function", "function": {"name": "web_search", "arguments": json.dumps({"query": "北京 天气"})}}]), None, tn - 20),
        ("h1", "tool", "{}", None, "web_search", tn - 10), ("h1", "assistant", "明天晴", None, None, tn)])
    con.commit(); con.close()
    os.environ["HERMES_HOME"] = hd
    # DeepSeek Harness：sessions/<目录>/<会话>/session.jsonl.zstd
    try:
        from compression import zstd
        dd = os.path.join(tmp, "dsh", "sessions", "--D-work--", "d1"); os.makedirs(dd)
        raw = "\n".join(json.dumps(o, ensure_ascii=False) for o in [
            {"type": "session", "id": "d1", "cwd": "D:/work/harness", "delegationDepth": 0},
            {"type": "request/header", "time": ms, "data": {"header": {"config": {"model": "deepseek-v4-pro"}}}},
            {"type": "user/message", "time": ms, "data": {"content": [{"type": "text", "text": '<goal_round>\nObjective: "# 做一个 AgentBench'}]}},
            {"type": "tool/call", "time": ms, "data": {"name": "read", "arguments": json.dumps({"path": "D:/work/harness/a.md"})}},
            {"type": "assistant/message", "time": ms, "data": {"message": {"content": [{"type": "text", "text": "开始审计"}]}}}]).encode("utf-8")
        with open(os.path.join(dd, "session.jsonl.zstd"), "wb") as f:
            f.write(zstd.compress(raw))
        os.environ["DSH_HOME"] = os.path.join(tmp, "dsh")
    except ImportError:
        print("[SKIP] 这个 Python 没有 compression.zstd，跳过 DeepSeek Harness")
    # Gemini CLI：tmp/<项目>/chats/session-*.json（整份 JSON）
    gd = os.path.join(tmp, "gemini", "tmp", "proj", "chats"); os.makedirs(gd)
    with open(os.path.join(tmp, "gemini", "settings.json"), "w") as f:
        f.write("{}")
    with open(os.path.join(gd, "session-g1.json"), "w", encoding="utf-8") as f:
        json.dump({"sessionId": "g1", "messages": [{"type": "user", "content": "解释一下这个报错", "timestamp": now},
                                                   {"type": "gemini", "content": "是路径问题", "model": "gemini-3.8-pro", "timestamp": now,
                                                    "toolCalls": [{"name": "read_file", "args": {"absolute_path": "C:/x/err.log"}}]}]}, f, ensure_ascii=False)
    os.environ["GEMINI_CLI_HOME"] = os.path.join(tmp, "gemini")
    os.environ["APPDATA"] = os.path.join(tmp, "appdata")

    d = la.scan(hours=72, limit=50)
    by = {s["agent"]: s for s in d["sessions"]}
    c, x, b = by.get("claude-code"), by.get("codex"), by.get("workbuddy")
    check("三种 agent 都扫到", c and x and b, str(list(by)))
    check("Claude 标题 / 模型 / 状态", c["title"] == "回归会话甲" and c["model"] == "claude-opus-5-5" and c["state"] == "running", str(c))
    check("Claude 提问去掉系统标签并打码", "system-reminder" not in c["last_prompt"] and "***" in c["last_prompt"] and "sk-abc" not in json.dumps(d), c["last_prompt"])
    check("注入的技能文本不算提问", c["prompts"] == 1, str(c["prompts"]))
    check("Claude 工具与上下文用量", c["last_tool"] == "Bash" and c["ctx_tokens"] == 100, "%s %s" % (c["last_tool"], c["ctx_tokens"]))
    check("Codex：模型、提问、子代理、active", x["model"] == "deepseek-v4-flash" and x["last_prompt"] == "修一下登录" and x["subagent"] and x["state"] == "active", str(x))
    check("Codex 上下文用量", x["ctx_tokens"] == 4321)
    check("WorkBuddy：标题、模型、工具、idle", b["title"] == "每日归档" and b["model"] == "gpt-6-astra" and b["last_tool"] == "read_file" and b["state"] == "idle", str(b))
    ag = {a["id"]: a for a in d["agents"]}
    check("agent 汇总", ag["claude-code"]["running"] == 1 and ag["codex"]["active"] == 1 and ag["workbuddy"]["sessions"] == 1)
    check("路由 agent → 模型", any(r["agent"] == "codex" and r["model"] == "deepseek-v4-flash" for r in d["routes"]))
    check("事件流按时间倒序", all(d["events"][i]["at"] >= d["events"][i + 1]["at"] for i in range(len(d["events"]) - 1)))
    check("会话动过的文件", any(f["n"] == "login.py" for f in c["files"]) and any(f["n"] == "login.py" for f in x["files"]), str(c["files"]))
    check("记忆网关操作", c["mem_ops"] and c["mem_ops"][-1]["op"] == "save" and c["mem_ops"][-1]["text"] == "登录要点", str(c["mem_ops"]))
    check("跨 agent 同文件关联", any(r["kind"] == "file" and r["cross"] and r["label"] == "login.py" for r in d["relations"]), str(d["relations"]))
    check("输出不含完整路径", "C:/repo" not in json.dumps(d["sessions"], ensure_ascii=False).replace(c["cwd"], "").replace(x["cwd"], ""))
    check("24 小时活动矩阵", len(ag["claude-code"]["heat"]) == 24 and sum(ag["claude-code"]["heat"]) >= 1)
    o = by.get("openclaw:qq2")                    # OpenClaw 原生 Agent：id 带命名空间，会话只归它自己
    check("OpenClaw：模型、提问、文件、running", o and o["model"] == "deepseek-v4" and o["last_prompt"] == "整理今天的风水笔记"
          and any(f["n"] == "notes.md" for f in o["files"]) and o["state"] == "running", str(o))
    check("OpenClaw 轨迹文件不算会话", sum(s["agent"] == "openclaw:qq2" for s in d["sessions"]) == 1)
    check("OpenClaw 原生 Agent 是独立节点（带命名空间 id 和显示名）", ag["openclaw:qq2"]["native_agent_id"] == "qq2" and ag["openclaw:qq2"]["name"].startswith("OpenClaw · "), str(ag.get("openclaw:qq2")))
    g = by.get("antigravity")
    check("Antigravity：标题、步数、项目、active、打码", g and g["title"] == "视频审核报告" and g["tool_calls"] == 6
          and g["project"] == "video_review_x" and g["state"] == "active" and "sk-abc" not in g["last_prompt"], str(g))
    k = by.get("kimi")
    check("Kimi Code：会话号、模型、提问、工具、工作目录、上下文", k and k["sid"] == "session_k1" and k["model"] == "kimi-k3" and k["last_prompt"] == "把首页改成深色"
          and k["last_tool"] == "Edit" and k["project"] == "site" and k["ctx_tokens"] == 1000 and k["state"] == "running", str(k))
    h = by.get("hermes")
    check("Hermes：读会话库、工具、active", h and h["title"] == "问天气" and h["model"] == "deepseek-v4-pro" and h["last_tool"] == "web_search"
          and h["state"] == "active" and h["prompts"] == 1, str(h))
    ds = by.get("dsh")
    check("DeepSeek Harness：解压、去掉 goal 外壳、工具", not os.environ.get("DSH_HOME") or (ds and ds["model"] == "deepseek-v4-pro"
          and ds["last_prompt"].startswith("做一个 AgentBench") and ds["last_tool"] == "read" and ds["project"] == "harness"), str(ds))
    gm = by.get("gemini-cli")
    check("Gemini CLI：会话 JSON", gm and gm["sid"] == "g1" and gm["model"] == "gemini-3.8-pro" and gm["last_tool"] == "read_file", str(gm))
    check("每个 agent 记最近一次时间、没装的不认", ag["kimi"]["last_seen"] and ag["hermes"]["last_seen"] and not ag["claude-desktop"]["installed"],
          str([ag[k] for k in ("kimi", "hermes", "claude-desktop")]))

    # 接口鉴权（服务在跑时）
    try:
        urllib.request.urlopen("http://127.0.0.1:8200/api/agent/local-sessions", timeout=10)
        check("无 Key 被拒", False)
    except urllib.error.HTTPError as e:
        check("无 Key 被拒", e.code == 401, str(e.code))
    except OSError:
        print("[SKIP] 服务没在运行，跳过接口鉴权检查")
    print("\n结论: %s" % ("全部通过" if not failures else "失败 %d 项: %s" % (len(failures), "、".join(failures))))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
