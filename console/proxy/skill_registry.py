# -*- coding: utf-8 -*-
"""技能注册表（skill registry）。

扫描本机「公共资源」技能库，按 名称 / 描述 提取关键词建索引，供记忆网关做「关键词 → 技能」路由：
下游用户提问命中某技能的关键词时，把该技能的说明注入到系统提示词，让上游 agent 按技能规则执行。

- 权威源：SKILLS_ROOT（D:\\01-AI任务中心\\公共资源\\SKILLS，C:\\Users\\...\\.workbuddy\\skills 是它的 Junction）。
- 索引只读 frontmatter（name/description），正文在命中时才懒加载。
- 关键词：名字 / 核心名 / 名前缀 / 引号短语 / 英文词 / 标点切出的整词 + 长词首尾双字；零依赖，容忍中文同义改写。
- 匹配按「关键词是否出现在提问里」加权打分；索引内存缓存 + TTL 重扫；线程安全。
"""

import os
import re
import threading
import time

SKILLS_ROOT = r"D:\01-AI任务中心\公共资源\SKILLS"
INDEX_TTL = 300            # 5 分钟重扫一次
BODY_SNIPPET = 1800        # 命中后注入的正文长度上限（字）

_lock = threading.Lock()
_index = None               # [{"name","dir","description","keywords":{kw:weight}, "core"}]
_loaded_at = 0.0

# 停用词：虚词/高频填充 + 常见查询废话。动作词（生成/优化/创建/剪辑…）是有效触发词，不进停用。
_STOP = {
    "的", "了", "和", "与", "或", "及", "等", "是", "在", "有", "就", "都", "也", "很", "还", "而",
    "且", "但", "不", "这", "那", "你", "我", "他", "她", "它", "我们", "你们", "他们", "一个", "这个",
    "那个", "什么", "怎么", "如何", "为", "给", "把", "被", "从", "向", "对", "用", "以", "上", "下",
    "中", "里", "外", "之", "其", "所", "者", "于", "并", "因", "果", "些", "次", "个", "条", "种",
    "会", "能", "要", "想", "可以", "需要", "应该", "进行", "使用", "相关", "问题", "内容", "功能",
    "支持", "提供", "帮助", "用户", "以及", "还有", "或者", "但是", "因为", "所以", "如果", "没有",
    "已经", "还是", "就是", "一些", "所有", "其他", "其中", "通过", "根据", "按照", "对于", "关于",
    "由于", "因此", "同时", "另外", "自己", "知道", "出来", "起来", "时候", "地方", "东西", "这样",
    "那样", "能够", "可能", "必须", "不能", "不要", "开始", "结束", "继续", "完成", "查看", "获取",
    "返回", "输出", "输入", "得到", "让它", "使得", "一下", "化一", "当我", "当我", "帮我", "帮我",
    "请问", "我想", "我要", "你给我", "麻烦", "谢谢",
}

_SPLIT = r"[\s，。；、：:！!？?（）()\[\]【】<>《》“”\"'/|\\·—…]+"


def _strip_bom(text):
    return text[1:] if text.startswith("\ufeff") else text


def _frontmatter(text):
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    name = description = ""
    if m:
        fm = m.group(1)
        nm = re.search(r"^name:\s*(.+)$", fm, re.M)
        if nm:
            name = nm.group(1).strip().strip("\"'")
        ds = re.search(r"^description:\s*(.+)$", fm, re.M)
        if ds:
            description = ds.group(1).strip().strip("\"'")
    return name, description


def _core_name(name):
    """去常见后缀的核心名：前端的神→前端，八字紫微技能→八字紫微，技能の神！→技能。"""
    core = re.sub(r"(的神|の神！|の神|之神|助手|专用|工作流|工作台|工具箱|总入口|路由器|生成技能|技能|指南|引擎|器|系统|设计|库|中心)$", "", name or "")
    return core.strip() if len(core) >= 2 and core != name else ""


def _keywords(name, description):
    """返回 {关键词: 权重}。"""
    kw = {}
    text = (name or "") + " " + (description or "")

    def add(w, wt):
        w = w.strip()
        if w and w not in _STOP and 2 <= len(w) <= 20:
            kw[w] = max(kw.get(w, 0.0), wt)

    # 名字（全名 + 核心名 + 前 2/3 字前缀）
    if name:
        add(name, 1.0)
        core = _core_name(name)
        if core:
            add(core, 0.8)
        if len(name) >= 4:
            add(name[:2], 0.5)
            add(name[:3], 0.45)
    # 引号短语
    for q in re.findall(r"[\"“]([^\"”]{2,20})[\"”]", text):
        add(q, 0.5)
    # 英文/数字词（App、Dashboard、SOUL、PDF、PPT、480P…）
    for w in re.findall(r"[A-Za-z][A-Za-z0-9+#.-]{1,}", text):
        add(w.lower(), 0.5)
    # 标点切出的整词（2~8 字）
    for tok in re.split(_SPLIT, text):
        if not tok:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]{2,8}", tok):
            add(tok, 0.5 if len(tok) >= 3 else 0.4)
        # 长词的首/尾双字（抓到「生成网页」里的「网页」）
        if re.fullmatch(r"[\u4e00-\u9fff]{5,}", tok):
            add(tok[-2:], 0.3)
            add(tok[:2], 0.25)
    return kw


# GB2312 一级字库按拼音首字母的边界码位（啊→A、芭→B、擦→C…），用于生成技能名的拼音首字母串，
# 让斜杠快捷搜索支持「/bz → 八字紫微技能」这类拼音首字检索。GBK 是 GB2312 的超集，码位一致。
_PY_BOUNDS = [
    (0xB0A1, "A"), (0xB0C5, "B"), (0xB2C1, "C"), (0xB4EE, "D"), (0xB6EA, "E"),
    (0xB7A2, "F"), (0xB8C1, "G"), (0xB9FE, "H"), (0xBBF7, "J"), (0xBFA6, "K"),
    (0xC0AC, "L"), (0xC2E8, "M"), (0xC4C3, "N"), (0xC5B6, "O"), (0xC5BE, "P"),
    (0xC6DA, "Q"), (0xC8BB, "R"), (0xC8F6, "S"), (0xCBFA, "T"), (0xCDDA, "W"),
    (0xCEF4, "X"), (0xD1B9, "Y"), (0xD4D1, "Z"),
]


def _pinyin_first(ch):
    o = ord(ch)
    if 0x4E00 <= o <= 0x9FFF:
        try:
            b = ch.encode("gbk")
            code = (b[0] << 8) | b[1]
        except (UnicodeEncodeError, UnicodeDecodeError, ValueError):
            return ""
        letter = ""
        for bc, let in _PY_BOUNDS:
            if code >= bc:
                letter = let
            else:
                break
        return letter.lower()
    if "a" <= ch <= "z":
        return ch
    if "A" <= ch <= "Z":
        return ch.lower()
    if "0" <= ch <= "9":
        return ch
    return ""


def _pinyin_initials(text):
    return "".join(_pinyin_first(c) for c in (text or ""))


def _pinyin_full(text):
    """全拼（八字紫微 → baziziwei），给 /bazi 这种搜法用。本机装了 pypinyin 才有；没装就返回空串，照旧只能搜首字母。"""
    try:
        from pypinyin import lazy_pinyin
        return "".join(lazy_pinyin(text or "")).lower()
    except Exception:
        return ""


def _scan():
    idx = []
    if not os.path.isdir(SKILLS_ROOT):
        return idx
    try:
        dirs = sorted(os.listdir(SKILLS_ROOT))
    except OSError:
        return idx
    for d in dirs:
        sk = os.path.join(SKILLS_ROOT, d, "SKILL.md")
        if not os.path.isfile(sk):
            continue
        try:
            with open(sk, encoding="utf-8") as f:
                text = _strip_bom(f.read())
        except (OSError, UnicodeDecodeError):
            continue
        name, desc = _frontmatter(text)
        if not name:
            name = d
        idx.append({"name": name, "dir": d, "description": desc,
                    "keywords": _keywords(name, desc), "core": _core_name(name),
                    "pinyin": _pinyin_initials(name), "pinyin_full": _pinyin_full(name)})
    return idx


def _ensure():
    global _index, _loaded_at
    now = time.time()
    if _index is None or now - _loaded_at > INDEX_TTL:
        with _lock:
            if _index is None or now - _loaded_at > INDEX_TTL:
                _index = _scan()
                _loaded_at = now
    return _index


def reload():
    global _index, _loaded_at
    with _lock:
        _index = _scan()
        _loaded_at = time.time()
    return len(_index)


def _top_keywords(s, n=8):
    """按权重取前 n 个命中关键词，供「能力列表」展示。"""
    return [k for k, _ in sorted((s.get("keywords") or {}).items(), key=lambda x: -x[1])[:n]]


def list_skills():
    out = []
    for s in _ensure():
        sk = os.path.join(SKILLS_ROOT, s["dir"], "SKILL.md")
        mtime = 0
        try:
            mtime = os.path.getmtime(sk)
        except OSError:
            pass
        out.append({"name": s["name"], "dir": s["dir"], "description": s["description"],
                    "core": s["core"], "n_kw": len(s["keywords"]),
                    "pinyin": s.get("pinyin", ""), "pinyin_full": s.get("pinyin_full", ""),
                    "keywords": _top_keywords(s), "path": sk, "mtime": mtime})
    return out


def stats():
    """技能库概况：来源路径 / 技能数 / 关键词索引规模 / 最近一次扫描时间。"""
    skills = _ensure()
    return {"root": SKILLS_ROOT,
            "total": len(skills),
            "n_keywords": sum(len(s["keywords"]) for s in skills),
            "loaded_at": _loaded_at}


# ---------------------------------------------------------------------------
# 匹配
# ---------------------------------------------------------------------------

def _score(s, q):
    score, why = 0.0, []
    ql = q.lower()
    name = (s.get("name") or "").lower()
    name_hit = False
    if name and name in ql:
        name_hit = True
    elif s.get("core") and s["core"].lower() in ql:
        name_hit = True
    for kw, wt in (s.get("keywords") or {}).items():
        if kw in ql:
            score += wt
            if wt >= 0.5:
                why.append(kw)
    return min(score, 2.0), why[:4], name_hit


def match(query, top=3, min_score=0.45):
    """关键词匹配：返回命中的技能。名字命中的排最前，其余按分数降序。"""
    q = (query or "").strip()
    if not q:
        return []
    hits = []
    for s in _ensure():
        sc, why, name_hit = _score(s, q)
        if sc >= min_score:
            hits.append({"name": s["name"], "dir": s["dir"], "description": s["description"],
                         "score": round(min(sc, 1.0), 2), "why": why, "name_hit": name_hit})
    hits.sort(key=lambda x: (-(1 if x["name_hit"] else 0), -x["score"]))
    return hits[:top]


def resolve(name_or_dir):
    """按目录名或技能名精确定位一个技能，返回 dir；找不到返回 None。

    优先精确匹配目录 / 名字，再退到子串匹配（查询在名字里，或名字在查询里）。
    不做关键词召回——那是「搜索」的职责，这里要的是「点谁调谁」。"""
    q = (name_or_dir or "").strip()
    if not q:
        return None
    skills = _ensure()
    for s in skills:
        if s["dir"] == q or s["name"] == q:
            return s["dir"]
    for s in skills:
        if q in s["dir"] or q in s["name"]:
            return s["dir"]
    for s in skills:
        if s["name"] and s["name"] in q:
            return s["dir"]
    return None


def load_body(d):
    """懒加载某技能 SKILL.md 正文（去掉 frontmatter）。"""
    sk = os.path.join(SKILLS_ROOT, d, "SKILL.md")
    try:
        with open(sk, encoding="utf-8") as f:
            text = _strip_bom(f.read())
    except (OSError, UnicodeDecodeError):
        return ""
    return re.sub(r"^---\s*\n.*?\n---\s*\n?", "", text, flags=re.S).strip()


def get_skill(d):
    """取单个技能的完整信息 + 正文，供「技能管理」页查看详情。"""
    rec = next((s for s in _ensure() if s["dir"] == d), None)
    sk = os.path.join(SKILLS_ROOT, d, "SKILL.md")
    body = load_body(d)
    mtime = 0
    try:
        mtime = os.path.getmtime(sk)
    except OSError:
        pass
    return {
        "name": (rec or {}).get("name") or d,
        "dir": d,
        "description": (rec or {}).get("description") or "",
        "keywords": _top_keywords(rec) if rec else [],
        "path": sk,
        "mtime": mtime,
        "body": body,
        "exists": os.path.isfile(sk),
    }


def skill_block_for(query, budget=BODY_SNIPPET, top=1):
    """命中则返回 (<memory-gateway-skill> 块, 命中列表)，否则 ("", [])。"""
    hits = match(query, top=top)
    if not hits:
        return "", []
    parts = []
    for h in hits:
        body = load_body(h["dir"])[:budget].strip()
        head = "【技能：%s】%s" % (h["name"], ("·" + h["description"]) if h.get("description") else "")
        parts.append("%s\n命中关键词：%s\n\n%s" % (head, "、".join(h["why"]), body))
    block = ("<memory-gateway-skill>\n"
             "以下是按你这次提问命中的技能说明，请遵循其中与本任务相关的规则：\n\n"
             + "\n\n---\n\n".join(parts) +
             "\n</memory-gateway-skill>")
    return block, hits
