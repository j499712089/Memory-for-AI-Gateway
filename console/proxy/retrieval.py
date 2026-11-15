# -*- coding: utf-8 -*-
"""混合检索：关键词精确搜（BM25）+ 按意思搜（向量）+ RRF 合并排名。

- BM25：像搜索引擎一样按词打分——词越稀有、在这张卡片里出现得越集中，分越高。英文 / 文件名 / 报错码按整词，
  也拆开 _ . - / 的各段；中文按相邻两字切。适合文件名、函数名、报错码这类必须一字不差的东西。
- 向量：按意思找（「任务卡住了」能找到「租约过期」）。
- RRF：两份排名各按名次给分（1 / (60 + 名次)）再相加，两边都靠前的最可信；不需要把两种分数硬凑到同一个尺度。
- 精确命中：问题里有文件名、报错码、函数名这类「标识符」，卡片里一字不差出现了，就算语义相似度不高也让它过门槛。
"""
import math
import re
import threading

import numpy as np

K_RRF = 60
_STOP = set("的了和与是在并及或把被将对为也而就都这那吗呢吧啊么") | {
    "我们", "你们", "他们", "以及", "可以", "需要", "进行", "使用", "一个", "什么", "怎么", "如何", "为什么", "这个", "那个",
    "the", "a", "an", "of", "to", "in", "is", "and", "or", "for", "on", "with", "how", "what"}
_ASCII = re.compile(r"[a-z0-9][a-z0-9_.\-/\\:]*[a-z0-9]|[a-z0-9]")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-/\\:]{2,}[A-Za-z0-9]")


def tokens(text):
    t = (text or "").lower()
    out = []
    for w in _ASCII.findall(t):
        out.append(w)
        parts = [p for p in re.split(r"[_.\-/\\:]+", w) if len(p) >= 2]
        if len(parts) > 1:
            out += parts
    for run in _CJK.findall(t):
        out += [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
    return [x for x in out if x not in _STOP]


def exact_terms(query):
    """问题里像标识符的词：带数字、带 _ . - / \\ :、或驼峰（ReclaimExpired、proxy.log、ERR_401、F:\\x\\y）。"""
    out = []
    for w in _IDENT.findall(query or ""):
        if re.search(r"\d|[_.\-/\\:]", w) or re.search(r"[a-z][A-Z]", w):
            out.append(w.lower())
    return list(dict.fromkeys(out))


class BM25:
    def __init__(self, docs, k1=1.2, b=.75):
        self.k1, self.b = k1, b
        self.n = len(docs)
        self.len = np.array([len(d) for d in docs], dtype="float32")
        self.avg = float(self.len.mean()) if self.n else 1.0
        self.post = {}                       # 词 → [(文档号, 词频)]
        for i, d in enumerate(docs):
            tf = {}
            for w in d:
                tf[w] = tf.get(w, 0) + 1
            for w, c in tf.items():
                self.post.setdefault(w, []).append((i, c))
        self.idf = {w: math.log(1 + (self.n - len(p) + .5) / (len(p) + .5)) for w, p in self.post.items()}

    def scores(self, qtoks):
        s = np.zeros(self.n, dtype="float32")
        for w in set(qtoks):
            p = self.post.get(w)
            if not p:
                continue
            idf = self.idf[w]
            for i, tf in p:
                s[i] += idf * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
        return s


_cache = {}                  # 名字 → (列表对象, BM25, 小写原文)：最近一次建好的索引
_stale = {}                  # 名字 → (新列表对象, 新→旧下标, 小写原文)：重建期间的对照表
_building = {}               # 名字 → 正在后台重建的那份列表对象
_cache_lock = threading.Lock()
_build_lock = threading.Lock()   # 同一时刻只让一个线程做整库重建（纯 Python，很吃 CPU）


def _build(name, index, text_of):
    texts = [text_of(it) for it in index]
    bm = BM25([tokens(t) for t in texts])
    low = [t.lower() for t in texts]
    with _cache_lock:
        _cache[name] = (index, bm, low)
        _stale.pop(name, None)
    return bm, low


def _rebuild_bg(name, index, text_of):
    try:
        with _build_lock:
            with _cache_lock:
                hit = _cache.get(name)
                if hit and hit[0] is index:
                    return
            _build(name, index, text_of)
    except Exception as e:
        print("[retrieval] 后台重建 %s 索引失败：%r" % (name, e), flush=True)
    finally:
        with _cache_lock:
            if _building.get(name) is index:
                _building.pop(name, None)


def warm(name, index, text_of):
    """后台预建索引（代理启动时调用），第一次搜索不用等整库重建。"""
    if not index:
        return
    with _cache_lock:
        hit = _cache.get(name)
        if (hit and hit[0] is index) or _building.get(name) is index:
            return
        _building[name] = index
    threading.Thread(target=_rebuild_bg, args=(name, index, text_of), name="bm25-" + name, daemon=True).start()


def bm25_for(name, index, text_of):
    """按「同一份列表对象」缓存索引，返回 (BM25, 小写原文, 对照表)。对照表为 None 表示索引就是这份列表的。
    整库重建实测：1.7 万张卡片、2000 万字要 8 秒左右，所以卡片库一变（换成新列表）不再让这次搜索等着：
    先用旧索引顶着（对照表把新下标映射回旧下标；刚加进来的卡片关键词分暂时记 0，按意思照样搜得到），
    同时后台重建，建好后自动换上。只有第一次（完全没有旧索引）才同步建。"""
    with _cache_lock:
        hit = _cache.get(name)
        if hit and hit[0] is index:
            return hit[1], hit[2], None
        st = _stale.get(name)
        if hit and st and st[0] is index:
            return hit[1], st[2], st[1]
    if not hit:
        with _build_lock:
            with _cache_lock:
                hit = _cache.get(name)
            if not (hit and hit[0] is index):
                bm, low = _build(name, index, text_of)
                return bm, low, None
            return hit[1], hit[2], None
    old_index, bm, old_low = hit
    pos = {id(it): j for j, it in enumerate(old_index)}
    remap = np.fromiter((pos.get(id(it), -1) for it in index), dtype="int64", count=len(index))
    if int((remap >= 0).sum()) * 2 < len(index):     # 大半是新条目（整库重读 / 重建）：旧索引顶不了班，老实同步建
        with _build_lock:
            with _cache_lock:
                cur = _cache.get(name)
            if cur and cur[0] is index:
                return cur[1], cur[2], None
            bm, low = _build(name, index, text_of)
            return bm, low, None
    low = [old_low[j] if j >= 0 else text_of(index[i]).lower() for i, j in enumerate(remap.tolist())]
    with _cache_lock:
        cur = _cache.get(name)
        if cur and cur[0] is index:              # 这期间后台已经建好了
            return cur[1], cur[2], None
        if cur is not hit:                       # 旧索引被换过了，对照表作废，下次再算
            return bm25_for(name, index, text_of)
        _stale[name] = (index, remap, low)
        kick = _building.get(name) is not index
        if kick:
            _building[name] = index
    if kick:
        threading.Thread(target=_rebuild_bg, args=(name, index, text_of), name="bm25-" + name, daemon=True).start()
    return bm, low, remap


def hybrid(name, index, emb, query, qv, ok, text_of):
    """返回按 RRF 排好序的 [(下标, 余弦, bm25, rrf, 精确命中)]；ok(i) 决定这一条能不能参与（类型、归属等过滤）。
    qv 为 None（向量模型没就绪 / 超时）时只用 BM25。"""
    if not index:
        return []
    bm, low, remap = bm25_for(name, index, text_of)
    b = bm.scores(tokens(query))
    if remap is not None:                        # 旧索引顶班：把分数搬到新下标上
        b = np.where(remap >= 0, b[np.maximum(remap, 0)], 0).astype("float32") if len(b) else np.zeros(len(index), "float32")
    cos = (emb @ qv) if (qv is not None and emb is not None and len(emb) == len(index)) else None
    allowed = [i for i in range(len(index)) if ok(i)]
    if not allowed:
        return []
    exact = exact_terms(query)
    rank_v = {}
    if cos is not None:
        for r, i in enumerate(sorted(allowed, key=lambda i: -cos[i])):
            rank_v[i] = r + 1
    rank_b = {}
    for r, i in enumerate(sorted((i for i in allowed if b[i] > 0), key=lambda i: -b[i])):
        rank_b[i] = r + 1
    out = []
    for i in allowed:
        if cos is None and i not in rank_b:
            continue
        rrf = (1 / (K_RRF + rank_v[i]) if i in rank_v else 0) + (1 / (K_RRF + rank_b[i]) if i in rank_b else 0)
        hit = bool(exact) and any(e in low[i] for e in exact)
        out.append((i, float(cos[i]) if cos is not None else 0.0, float(b[i]), rrf, hit))
    out.sort(key=lambda x: (-x[3], -x[1]))
    return out
