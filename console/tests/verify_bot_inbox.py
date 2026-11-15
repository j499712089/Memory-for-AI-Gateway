# -*- coding: utf-8 -*-
"""Bot 收件箱（bot_inbox）+ 代理工具 check_inbox / 留言提示 / 提问转留言 / 注入段 的离线回归。

全部在临时目录里跑：bot_inbox 的存储目录、工具日志都指向临时目录；身份卡名字、Key 列表用合成数据；
不读写 F:\\memory_plus 与真实看板数据，不发网络请求。
用法：python verify_bot_inbox.py   （无需服务在运行；退出码 0 = 全部通过）
"""
import json
import os
import shutil
import sys
import tempfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "proxy")))
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")

import agent_tools as at  # noqa: E402
import agent_knowledge as ak  # noqa: E402
import bot_inbox as bi  # noqa: E402
import memory_vector as mv  # noqa: E402
import memory_constellation as mc  # noqa: E402

failures = []

CARDS = {"card-A": "A 卡", "card-B": "B 卡", "card-C": "C 卡"}
KEYS = [
    {"id": "key-1", "card_id": "card-A", "name": "Codex 客户端"},
    {"id": "key-2", "card_id": "card-B", "name": "Claude 客户端"},
    {"id": "key-3", "card_id": "card-A", "name": "Codex 备用"},
    {"id": "key-4", "card_id": "card-C", "name": "Cursor 客户端"},
    {"id": "key-5", "card_id": "card-C", "name": "Codex 客户端"},   # 与 key-1 重名：按名字发会 409
]


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("OK " if cond else "FAIL", name, detail))
    if not cond:
        failures.append(name)


def me_of(key):
    return {"id": key["id"], "card_id": key["card_id"], "team_id": "T1", "key_name": key["name"]}


ME1, ME2, ME3, ME4 = (me_of(KEYS[i]) for i in (0, 1, 2, 3))


class FakeH:
    """代替 gateway 的请求处理器：只提供 handle() 用到的 path / _json_body / _send_json。"""

    def __init__(self, path, body=None):
        self.path, self._body, self.sent = path, body, None

    def _json_body(self):
        if self._body is None:
            raise mc.ApiError(400, "请求体不是合法 JSON")
        return dict(self._body)

    def _send_json(self, code, obj):
        self.sent = (code, obj)
        return code


def run():
    tmp = tempfile.mkdtemp(prefix="inbox_test_")
    real_log = at._log
    real_watch = at.WATCH_ON
    try:
        bi.configure(directory=tmp, resolver=lambda cid: cid if cid in CARDS else None,
                     keys=lambda: KEYS, names=lambda: CARDS)
        at._log = lambda entry: None
        at.WATCH_ON = False
        names_patch = patch.object(mv, "identity_card_names", return_value=CARDS)
        names_patch.start()
        try:
            _tests()
        finally:
            names_patch.stop()
    finally:
        at._log = real_log
        at.WATCH_ON = real_watch
        bi.configure(directory=None, resolver=None, keys=None, names=None)
        shutil.rmtree(tmp, ignore_errors=True)


def _tests():
    path = os.path.join(bi._vec_dir(), "bot_inbox.jsonl")

    # --- 1 按身份卡发：绑在这张卡上的 Key 都能看到，别的卡看不到 ---------------------
    m1 = bi.post("card-A", "给 A 卡的第一条", from_card="card-B")
    check("身份卡收件人：记 to_card、不记 to_key", m1["to_card"] == "card-A" and m1["to_key"] is None, str(m1))
    check("身份卡收件人：来自的身份卡记下", m1["from_card"] == "card-B")
    v1 = [r["text"] for r in bi.unread_for("key-1", "card-A")]
    v3 = [r["text"] for r in bi.unread_for("key-3", "card-A")]
    v2 = [r["text"] for r in bi.unread_for("key-2", "card-B")]
    check("同卡两把 Key 都看得到", v1 == ["给 A 卡的第一条"] and v3 == ["给 A 卡的第一条"], str((v1, v3)))
    check("别的卡看不到", v2 == [], str(v2))

    # --- 2 按 Key 名发：只到这把 Key；它的身份卡记在 to_card ----------------------
    m2 = bi.post("Claude 客户端", "只给 Claude 的", from_card="card-A")
    check("Key 名收件人：to_key 是这把 Key，to_card 是它的身份卡",
          m2["to_key"] == "key-2" and m2["to_card"] == "card-B", str(m2))
    check("只有这把 Key 能看到", [r["text"] for r in bi.unread_for("key-2", "card-B")][-1:] == ["只给 Claude 的"])
    check("同卡其他 Key 看不到按 Key 名发的留言", "只给 Claude 的" not in [r["text"] for r in bi.unread_for("key-1", "card-A")])

    # --- 3 错误：找不到 404，重名 409，空收件人 400 --------------------------------
    for to, want in (("没有这个名字", 404), ("Codex 客户端", 409), ("", 400)):
        try:
            bi.post(to, "x")
            check("收件人错误码 %r" % to, False, "没有抛错")
        except bi.InboxError as e:
            check("收件人错误码 %r -> %d" % (to, want), e.status == want, "%d %s" % (e.status, e.message))
    try:
        bi.post("card-A", "   ")
        check("空留言 400", False)
    except bi.InboxError as e:
        check("空留言 400", e.status == 400)

    # --- 4 check_inbox 取走即已读；按 Key 分别记 ----------------------------------
    out, err = at.call(ME1, "check_inbox", {})
    check("check_inbox 不报错", not err, str(out)[:120])
    got = [m["text"] for m in out.get("messages", [])]
    check("check_inbox 取到两条未读（同卡 + 给 Codex 的不在这里）", got == ["给 A 卡的第一条"], str(got))
    check("取到的带 from_name", out["messages"][0]["from_name"] == "B 卡", str(out["messages"][:1]))
    out2, _ = at.call(ME1, "check_inbox", {})
    check("再取一次为空（已读）", out2.get("messages") == [], str(out2))
    check("unread_count 归零", bi.unread_count("key-1", "card-A") == 0)
    check("同卡另一把 Key 仍未读（已读按 Key 分别记）", bi.unread_count("key-3", "card-A") == 1)
    out3, _ = at.call(ME3, "check_inbox", {"mark_read": False})
    check("mark_read=false 不标已读", len(out3["messages"]) == 1 and bi.unread_count("key-3", "card-A") == 1)
    at.call(ME3, "check_inbox", {})
    check("key-3 取走后也归零", bi.unread_count("key-3", "card-A") == 0)
    out4, err4 = at.call({"id": None, "card_id": None}, "check_inbox", {})
    check("没有 Key id 的调用报错", err4 is True)

    # --- 5 工具结果提示：有未读时加顶层 inbox_hint；原有键不变 ------------------------
    bi.post("card-C", "给 C 卡的提醒")                       # key-4 与 key-5 都绑 C 卡
    out5, err5 = at.call(ME4, "my_asks", {})
    check("有未读时结果带 inbox_hint", not err5 and "inbox_hint" in out5, str(out5)[:160])
    check("提示文字是约定的一行", out5.get("inbox_hint") == "你有 1 条来自 Bot 的未读留言，调用 check_inbox 查看",
          str(out5.get("inbox_hint")))
    check("原结果键保留（asks / hint 都在）", "asks" in out5 and "hint" in out5, str(sorted(out5)))
    out6, err6 = at.call(ME4, "no_such_tool", {})
    check("出错结果也带提示且仍是错误", err6 is True and "error" in out6 and "inbox_hint" in out6, str(out6)[:160])
    at.call(ME4, "check_inbox", {})
    out7, _ = at.call(ME4, "my_asks", {})
    check("取走后结果不再带提示", "inbox_hint" not in out7, str(sorted(out7)))
    out8, _ = at.call(ME4, "check_inbox", {})
    check("check_inbox 自己不加提示", "inbox_hint" not in out8)

    # --- 6 注入段：未读也未送达才注入；注入成功标已送达后不再注入；check_inbox 仍能看到 ------
    bi.post("card-A", "注入测试留言")
    text, ids = bi.inject_pick("card-A", "key-3")
    check("注入段带表头「【Bot 留言】」", text.startswith("【Bot 留言】"), text[:40])
    check("注入段含留言正文", "注入测试留言" in text)
    check("注入段总长 ≤ 500", len(text) <= bi.INJECT_MAX, str(len(text)))
    check("注入返回留言 id", len(ids) >= 1)
    bi.mark_delivered(ids, "key-3")
    text2, ids2 = bi.inject_pick("card-A", "key-3")
    check("标已送达后不再注入", text2 == "" and ids2 == [])
    check("标已送达后 check_inbox 仍能看到（未读）",
          any(r["text"] == "注入测试留言" for r in bi.unread_for("key-3", "card-A")))
    check("同卡另一把 Key 仍会注入（送达按 Key 分别记）", bi.inject_pick("card-A", "key-1")[1] != [])

    # --- 7 注入上限：最多 3 条、总长 500 字 ----------------------------------------
    for i in range(5):
        bi.post("card-B", "长留言%d：" % i + "测" * 300)
    text, ids = bi.inject_pick("card-B", "key-2")
    lines = text.split("\n")[1:]                                  # 去掉表头
    check("注入最多 3 条", len(ids) == 3 and len(lines) == 3 and "4. " not in text, str(len(ids)))
    check("注入总长 ≤ 500（含超长截断）", len(text) <= bi.INJECT_MAX, str(len(text)))
    check("注入的每条都有来源（来自 …）", all(" 来自 " in ln and "：" in ln for ln in lines), str(lines[:1]))

    # --- 8 存储只追加 + 旧数据 / 未知事件照常能读 -----------------------------------
    before = open(path, encoding="utf-8").read()
    with open(path, "a", encoding="utf-8") as f:
        f.write("这不是 JSON\n")
        f.write(json.dumps({"ev": "future_kind", "id": "bi_x", "at": "2026-01-01T00:00:00"}) + "\n")
        f.write(json.dumps({"ev": "read", "id": "bi_nobody", "at": "2026-01-01T00:00:00", "key": "k"}) + "\n")
    after_bad = bi.unread_for("key-2", "card-B")
    check("坏行、未知事件、悬空 read 都跳过不挂", isinstance(after_bad, list) and len(after_bad) >= 1)
    n_before = bi.unread_count("key-1", "card-A")
    bi.post("card-A", "追加一条")
    now = open(path, encoding="utf-8").read()
    check("文件只追加（旧内容是前缀）", now.startswith(before + "这不是 JSON\n"))
    check("追加后未读 +1", bi.unread_count("key-1", "card-A") == n_before + 1)

    # --- 9 HTTP 入口：POST / GET ?to= / 错误码 --------------------------------------
    h = FakeH("/api/bot-inbox", {"to": "card-B", "text": "经 REST 发的", "from_card": "card-A", "task_id": "bt_1"})
    bi.handle(h, "POST")
    check("REST POST 201", h.sent and h.sent[0] == 201, str(h.sent)[:120])
    check("REST POST 回的是摘要（不含正文）", "text" not in h.sent[1] and h.sent[1]["to_card"] == "card-B")
    h = FakeH("/api/bot-inbox?to=card-B")
    bi.handle(h, "GET")
    check("REST GET ?to= 列出该收件人的留言", h.sent[0] == 200 and any(m["text"] == "经 REST 发的" for m in h.sent[1]["messages"]))
    h = FakeH("/api/bot-inbox?to=nobody-here")
    bi.handle(h, "GET")
    check("REST GET 未知收件人 404", h.sent[0] == 404)
    h = FakeH("/api/bot-inbox", {"to": "card-B", "text": ""})
    bi.handle(h, "POST")
    check("REST POST 空正文 400", h.sent[0] == 400)
    h = FakeH("/api/bot-inbox", None)
    bi.handle(h, "POST")
    check("REST POST 非法 JSON 400", h.sent[0] == 400)

    # --- 10 提问没人取：答完后 30 分钟仍没人取 → 转成留言；被取走了就不转 -----------------
    answers = [{"speaker": "A 卡", "card_id": "card-A", "content": "这是最终答复正文"}]
    with patch.object(at, "_bot_progress", lambda ask: (answers, None)):
        ask = at._ask_start(ME2, {"kind": "bot", "card_id": "card-A", "name": "A 卡", "after": 0,
                                  "busy": "bot:card-A", "target": "A 卡（T1）"})
        t0 = ask["at"]
        check("提问记下了 Key 的身份卡", ask.get("key_card") == "card-B")
        st1 = at._ask_settle(ask, now=t0)
        check("刚答完：还在等（不转）", st1 == "waiting", st1)
        check("没转之前收件箱里没有它", not any("最终答复" in r["text"] for r in bi.list_for("key-2", "card-B")))
        st2 = at._ask_settle(ask, now=t0 + 30 * 60 + 1)
        check("满 30 分钟没人取 → 转成留言", st2 == "forwarded", st2)
        check("转成的留言给提问的 Key", any("这是最终答复正文" in r["text"] and r["to_key"] == "key-2"
                                          for r in bi.list_for("key-2", "card-B")))
        check("转完从待取列表里消失", ask["ask_id"] not in at._asks)
        out, _ = at.call(ME2, "check_inbox", {})
        check("check_inbox 能取到转来的留言", any("这是最终答复正文" in m["text"] for m in out["messages"]))

        ask2 = at._ask_start(ME2, {"kind": "bot", "card_id": "card-A", "name": "A 卡", "after": 0,
                                   "busy": "bot:card-B", "target": "A 卡（T1）"})
        at._ask_settle(ask2, now=ask2["at"])
        got, err = at.call(ME2, "check_answer", {"ask_id": ask2["ask_id"], "wait_seconds": 5})
        check("答完后被 check_answer 取走", not err and got.get("status") == "done", str(got)[:120])
        st3 = at._ask_settle(ask2, now=ask2["at"] + 99999)
        check("已取走的不再转（gone）", st3 == "gone", st3)

    # --- 11 提示词与说明 -----------------------------------------------------------
    prompt = at._ask_text(ME2, "这个问题怎么办", team=False)
    check("外部咨询提示词尾部有 send_to_client 那句", "send_to_client" in prompt and "‘来自’后面的名字" in prompt)
    check("INSTRUCTIONS 提到 check_inbox", "check_inbox" in at.INSTRUCTIONS)
    check("TOOLS 与 _NAMES 含 check_inbox", "check_inbox" in at._NAMES and "check_inbox" in at._IMPL)

    # --- 12 注入段在代理侧：异常吞掉、标送达只在注入成功后 ----------------------------
    with patch.object(bi, "inject_pick", side_effect=RuntimeError("boom")):
        check("注入段出错不挡（返回空）", ak._inbox_pick({"id": "key-1", "identity_card_id": "card-A"}) == ("", []))
    with patch.object(bi, "mark_delivered", side_effect=RuntimeError("boom")):
        try:
            ak._mark_delivered({"id": "key-1"}, ["bi_nope"])
            check("标送达出错被吞掉", True)
        except Exception:
            check("标送达出错被吞掉", False)
    bi.post("card-A", "代理侧注入测试")
    info = {"id": "key-3", "identity_card_id": "card-A"}
    block, ids = ak._inbox_pick(info)
    called = []
    raw, entry = ak._only_tasks("chat_completions", {"messages": [{"role": "user", "content": "hi"}]},
                                b"{}", {}, block, done=lambda: called.append(1))
    check("注入成功后调用 done 一次", called == [1] and raw != b"{}")
    ak._mark_delivered(info, ids)
    check("代理侧标已送达后不再注入", ak._inbox_pick(info)[0] == "")
    raw2, _ = ak._only_tasks("chat_completions", {"messages": []}, b"{}", {}, "", done=lambda: called.append(2))
    check("没有可注入内容时不调用 done", called == [1] and raw2 == b"{}")


if __name__ == "__main__":
    run()
    print("\n%d failure(s)" % len(failures))
    sys.exit(1 if failures else 0)
