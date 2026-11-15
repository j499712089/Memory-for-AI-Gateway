# -*- coding: utf-8 -*-
"""生成召回评测集 eval/golden.jsonl。

查询文本与相关卡片 id 由人工逐条读过卡片内容后写入（见下方 ITEMS），本脚本只负责：
1. 从代理拉全量卡片（只读），校验每条的 relevant 卡片真实存在；
2. 自动推定 scope（卡片有归属身份卡 -> card:<身份卡>；公共团队卡 -> team:<团队>；否则空）；
3. exact 类校验：查询里的编码 / 文件名必须一字不差出现在目标卡里，且尽量只在目标卡里出现；
4. negative 类校验：核心词在全库任何卡片（标题 / 正文 / 关键词 / 来源）里都不出现；
5. 写出 golden.jsonl（不含 Key，不打印卡片内容）。

用法：python -I -X utf8 F:\\memory_console\\eval\\build_golden.py
"""
import json
import os
import re
import sys
import urllib.request

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
GOLDEN = os.path.join(EVAL_DIR, "golden.jsonl")
BOOTSTRAP = r"F:\memory_plus\gateway\BOOTSTRAP_CONFIG.txt"
BASE = "http://127.0.0.1:8200"

# 团队与身份卡（只用于拼 scope，id 来自全库数据）
TEAM_MAIN = "3345104c-6ca0-4350-8464-d8737e34a36b"
TEAM_BID = "15e06fba-a0cf-49fd-b70d-b2a5768acc9f"
TEAM_OTHER = "7a40c6d7-ae12-4c7e-a673-ad574818b6b2"
OWN_NOVEL = "idc_90ba25b9"   # 网文技法（身份卡前缀）
OWN_DAO = "idc_79a90d1b"     # 道藏 / 创作工具箱（身份卡前缀）

# ---------------------------------------------------------------------------
# 查询：(qid, type, query, relevant, extra)
#   extra 可含 scope（显式）、forbidden（越权检查：不该出现的卡）、note
# ---------------------------------------------------------------------------
PARAPHRASE = [
    ("p01", "u_a6711475756c", "写一个一直被低估的配角，读者早就知道真相，揭晓时的反差应该怎么设计"),
    ("p02", "u_a7bfa615203d", "主角被人设局时不硬扛也不被动挨打，而是主动改变局面让对手的计划落空"),
    ("p03", "u_184658bb057b", "长篇里几条线来回切换，每次切回来都要留住上一场没解决的情绪，怎么检验"),
    ("p04", "u_0d0cf0897ac8", "四条故事线同时推进，情绪高低要轮流出现，否则读者会疲劳或觉得无聊"),
    ("p05", "u_208475ae9885", "决战之前主角挨个去见重要配角，每次都要同时完成几件事，这种终局写法的标准"),
    ("p06", "u_010929e89857", "把主角的新能力和新装备都拿走，剧情还能靠脑子解开吗，这种自检怎么做"),
    ("p07", "u_0aabbe2c78ea", "反派的动机要让读者觉得他是错的，却又被他的话说服，怎么检验这种人设"),
    ("p08", "u_b970272404b6", "给主角加一个可控的封印或限制器，解除的路径本身要能推动剧情，这样设计合理吗"),
    ("p09", "u_0df89d08e18c", "卧底身份揭穿的那一刻，前面所有看起来不对劲的行为都要能圆回来"),
    ("p10", "u_68c8616d102e", "并行的几条支线隔了多少章没露面，就算被读者遗忘了，这个阈值是多少"),
    ("p11", "u_20f147e9279b", "多个故事线的人物在同一个场景里互相偷听、交叉行动，怎么检查这种场景的密度"),
    ("p12", "u_cea3073e5026", "审讯或辩论戏里先温和铺垫，再突然翻脸施压，这种心理战反转要满足什么标准"),
    ("p13", "u_489bf978ff76", "先把受害者的美好写足，再残酷撕碎，越美好反转越痛，复仇的蓄势应该这样做吗"),
    ("p14", "u_9cfe96a4d21d", "权谋故事只有两个人的恩怨算不算合格，至少要几层权力关系才算高级"),
    ("p15", "u_c4ddf5b9791b", "死而复生的怪谈分好几层揭开，每一层放多少信息量才不会失控"),
    ("p16", "u_5fb4ee841536", "唐代重玄学派那位用玄珠比喻道体、主张有无双遣的哲学著作，适合设计什么样的角色"),
    ("p17", "u_78127120d7f9", "战国道家讲逍遥、齐物、有鲲鹏和梦蝶故事的那部作品，能给小说提供哪些素材"),
    ("p18", "u_4236cfc86ece", "讲经络针灸、道藏里归在玉诀类的那部汉代医书摘要，它的基本信息是什么"),
    ("p19", "u_836a120e26b3", "清代闵一得写的丹道专论，讲人体尾闾、夹脊、玉枕三关的位置和作用"),
    ("p20", "u_719c0060b08f", "宋代那位用五言诗体写外丹口诀的作者，这部作品的体裁和用途是什么"),
    ("p21", "u_91bc39dacaeb", "给北斗星君点灯祈寿的斋醮科仪文本，它属于道藏哪一部哪一类"),
    ("p22", "u_e6f54ff2818a", "斋醮实录里讲请神、送神、上章奏告的流程，能否拿来写召唤神灵的场面"),
    ("p23", "u_23126173befa", "明朝武当名家留下的语录杂记，分闲谈、诗谈、乩谈三部分，它的内容风格是什么"),
    ("p24", "u_1bbf33b2b164", "内丹经里把心当君、精气当民、身体当国，心一乱万法都废，讲的是哪套系统"),
    ("p25", "u_264267909275", "英雄死后马上切换到更高维度，交代他的死对世界产生什么影响，这叫什么写法"),
    ("p26", "u_a4860bd4a495", "政治联姻的世家女不哭不闹，用体面的方式拒绝，这种人设怎么写才不显得软弱"),
    ("p27", "u_b9a10aaba3be", "修仙体系的等级怎么排，从鬼仙一路到天仙，神阶梯是怎么设计的"),
    ("p28", "u_8681d1ac2699", "汉代六百石县令一年的俸禄够不够养一家五口，口粮要算多少石"),
    ("p29", "u_5c59f5d72d0a", "修炼境界每次大跨越，都要带出一层之前没有的世界观，这个检查标准怎么写"),
    ("p30", "u_c908cdc8f877", "混沌被镇压后回归本我，书里说混沌能从未来看到更完善的功法，这种时间旅行者设定怎么理解"),
    ("p31", "u_d120c472876a", "同一本书里儒家神通、剑修飞剑和道家灵官几套体系，怎么分开展示才清楚"),
    ("p32", "u_b360a90e16a9", "主角身边那个表白不成熟的配角，作用是衬托主角的情商差距，这种对照组怎么用"),
    ("p33", "u_8b21f373a5a6", "谋士明明能直接揭底却偏偏不说，让读者一直猜他有没有中计，这种设而不破的悬念怎么写"),
    ("p34", "u_512e99dcf17b", "战死士卒生前写的家信被一条条念出来，这段为什么有冲击力"),
    ("p35", "u_55bca71defa5", "有人写下一个忍字，旁边的人吓出冷汗，这说明对方已经动了杀心，这种细节怎么用"),
    ("p36", "u_f5b5aa5354fd", "主角渡劫之后经过熊寨遇到的奇遇，和西方教的暗线是怎么接上的"),
    ("p37", "u_d5bc3c2a3b4e", "三重镜像、神话跨界嫁接这些叙事手法，各自配了哪些作品案例"),
    ("p38", "u_ff2493159b21", "故事开头有个说书人的框架，结尾要回到这个框架，这种首尾照应叫什么"),
    ("p39", "u_58325a6d6850", "交付技法笔记前要核对哪几项：三段式是否完整、命名是否正确、编码是否带 BOM"),
    ("p40", "u_3d6cf55c5c08", "三条终局线怎么汇聚，宇宙穿梭和位面战争最后收在哪里"),
    ("p41", "u_ed4d3d7ca2c6", "中后期一口气送走好几个老角色，同时让新势力上台，怎么用三条线层层递进"),
    ("p42", "u_9f320e3d66f6", "帝宴第一幕的情节链是怎么铺开的，从冻死命案、画作测试到南下争夺秘籍"),
    ("p43", "u_4756c97d9e62", "一个从战神之锤起家、先占公国、再封亲王、最后当教皇又殉道的主角线，按时间怎么排"),
    ("p44", "u_3baf2cc140d1", "前期把张力铺满，最后只用一句对白引爆，身份宣告和本质宣告应该怎么排"),
    ("p45", "u_2956b910ec18", "张御集齐印记还差哪一枚，幽城为什么盯着道印，这是哪一章的伏笔"),
    ("p46", "u_5b48e885b251", "秦朝靠法家和文书行政怎么运转，写这个朝代的生存细节要查哪些史料"),
    ("p47", "u_9747c64c7362", "网文全书质检金标准里，有没有一条讲世界观揭秘要让读者自己见证"),
    ("p48", "u_26412a8c1e26", "降维日常穿插法在单章质检标准里对应哪一条"),
    ("p49", "u_5ea0825403b8", "角色离开团队时，怎样让双方都站得住理由，这个告别叙事标准在哪一条"),
    ("p50", "u_3aa3f1df8d20", "全知视角要克制用，否则读者没法复制这种写法，该参考哪个案例"),
    ("p51", "u_29b9a4607735", "东晋流传的讲科戒法术的经典，是太上道君命人共同撰写的那部，内容是什么"),
    ("p52", "u_5fc001f53614", "烛龙夺舍后废掉水神权柄，神界一夜覆灭，武神界被迫就范，这段剧情在讲什么"),
    ("p53", "u_b8d61fbcf886", "读标定级的那一棒要交给下一棒什么东西，六段流水线怎么交接"),
    ("p54", "u_cc2d3356b10b", "一世之尊的长期伏笔里身份类伏笔是怎么设的，比如穿越者的小玉佛"),
    ("p55", "u_a07b9b579585", "一件事要写出好几种后续，主角以外的角色连锁反应怎么安排"),
    ("p56", "u_e63238762b43", "两个女角色之间有个人利益冲突却还能共存，这算不算塑料姐妹情，怎么判定"),
]

EXACT = [
    ("e01", "u_a6711475756c", "K7-1253"),
    ("e02", "u_68c8616d102e", "K7-1906"),
    ("e03", "u_cea3073e5026", "K2972"),
    ("e04", "u_20f147e9279b", "K7-1709"),
    ("e05", "u_208475ae9885", "K7-417"),
    ("e06", "u_b8d61fbcf886", "skills/bid-response-team-playbook/SKILL.md"),
    ("e07", "u_23126173befa", "cangwai_111_水石闲谈"),
    ("e08", "u_1bbf33b2b164", "批次04_018-022_老君内修系列"),
    ("e09", "u_b970272404b6", "K7-1330"),
    ("e10", "u_0df89d08e18c", "K7-1991"),
]

# 负例：核心词在全库任何卡片中都不得出现（脚本校验）
NEGATIVE = [
    ("n01", "量子纠缠通信基站应该怎么选址", "量子纠缠"),
    ("n02", "南极冰盖钻探的许可证怎么申请审批", "南极冰盖"),
    ("n03", "火星殖民地地下水循环泵的维护周期", "火星殖民"),
    ("n04", "深海抹香鲸声纹数据库怎么建立", "抹香鲸"),
    ("n05", "非洲咖啡豆期货套期保值策略", "咖啡豆期货"),
    ("n06", "哥特式教堂彩色玻璃窗的修复工艺", "哥特式"),
    ("n07", "托卡马克装置冷却剂泄漏怎么处理", "托卡马克"),
    ("n08", "马拉松跑鞋钉板的规格标准", "马拉松跑鞋"),
    ("n09", "蜂蜜电商冷链物流的发货时效", "蜂蜜电商"),
    ("n10", "古埃及象形文字翻译器的使用方法", "象形文字"),
]

# 带 scope 的查询（10 条）：5 条正向可见性 + 5 条越权检查（forbidden 不得出现）
SCOPED = [
    ("s01", "u_719c0060b08f", "这部外丹作品是按什么体裁写的，适合放进炼丹的情节吗", None),
    ("s02", "u_78127120d7f9", "战国时期讲逍遥、养生和梦蝶的道家书，有没有可以直接借用的寓言", None),
    ("s03", "u_4236cfc86ece", "汉代讲经络和针灸的医书，里面的穴位理论怎么给小说做参考", None),
    ("s04", "u_b8d61fbcf886", "标书应答流程里读标定级这一段由谁负责，交接的产出是什么", None),
    ("s05", "u_a6711475756c", "配角一直被低估、读者却知道真相，最后打脸的反转设计", None),
    ("x01", None, "有无双遣、玄珠比喻道体的哲学思辨", "u_5fb4ee841536"),
    ("x02", None, "逍遥齐物、鲲鹏梦蝶的道家经典", "u_78127120d7f9"),
    ("x03", None, "五言诗颂形式的外丹龙虎诀", "u_719c0060b08f"),
    ("x04", None, "北斗星君点灯祈寿的斋醮科仪", "u_91bc39dacaeb"),
    ("x05", None, "经络穴位与汉代针灸医经的要点", "u_4236cfc86ece"),
]


def load_key():
    txt = open(BOOTSTRAP, encoding="utf-8", errors="ignore").read()
    m = re.search(r"gw_bootstrap_\w+", txt)
    if not m:
        raise SystemExit("未找到引导 Key（BOOTSTRAP_CONFIG.txt）")
    return m.group(0)


def fetch_universe(key):
    req = urllib.request.Request(BASE + "/api/memory/universe")
    req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    key = load_key()
    u = fetch_universe(key)
    cards = u["cards"]
    by_id = {c["id"]: c for c in cards}
    owner_full = {}
    for c in cards:
        o = c.get("owner")
        if o and o != "None":
            owner_full.setdefault(o.split("-")[0], o)   # 前缀 idc_xxxxxxxx -> 完整身份卡 id
    ident_blob = json.dumps(u.get("identity_cards") or u.get("identity_card_list"), ensure_ascii=False)

    def owner_scope(card):
        o = card.get("owner")
        if o and o != "None":
            if o not in ident_blob:
                raise SystemExit("身份卡不在身份卡表中：%s" % o[:12])
            return "card:" + o
        t = card.get("team_id")
        if t and t != "None":
            return "team:" + t
        return ""

    def full_owner(prefix):
        return owner_full[prefix]

    errors = []
    rows = []

    # 段落 1：换说法
    for qid, rel, q in PARAPHRASE:
        c = by_id.get(rel)
        if not c:
            errors.append("%s: relevant 不存在 %s" % (qid, rel))
            continue
        if c["title"] and len(c["title"]) >= 10 and c["title"][:10] in q:
            errors.append("%s: 查询与标题重合过多（请换说法）" % qid)
        rows.append({"qid": qid, "type": "paraphrase", "query": q, "relevant": [rel],
                     "scope": owner_scope(c), "note": c["title"][:60]})

    # 段落 2：精确（编码 / 文件名）
    for qid, rel, q in EXACT:
        c = by_id.get(rel)
        if not c:
            errors.append("%s: relevant 不存在 %s" % (qid, rel))
            continue
        blob = " ".join([c.get("title") or "", c.get("content") or "", str(c.get("keywords") or ""),
                         c.get("source_title") or ""])
        if q.lower() not in blob.lower():
            errors.append("%s: 查询 %r 不在目标卡里" % (qid, q))
        others = [x["id"] for x in cards if x["id"] != rel and q.lower() in
                  (" ".join([x.get("title") or "", x.get("content") or ""])).lower()]
        note = "同串也出现在 %d 张其它卡" % len(others) if others else "唯一"
        rows.append({"qid": qid, "type": "exact", "query": q, "relevant": [rel],
                     "scope": owner_scope(c), "note": note})

    # 段落 3：负例（库里没有）
    corpus = [" ".join([x.get("title") or "", x.get("content") or "", str(x.get("keywords") or ""),
                        x.get("source_title") or ""]) for x in cards]
    for qid, q, term in NEGATIVE:
        hit = [i for i, t in enumerate(corpus) if term in t]
        if hit:
            errors.append("%s: 负例词 %r 在库里出现 %d 次，不是负例" % (qid, term, len(hit)))
        rows.append({"qid": qid, "type": "negative", "query": q, "relevant": [],
                     "scope": "card:" + full_owner(OWN_NOVEL), "note": "核心词 %s 全库 0 次" % term})

    # 段落 4：带 scope 的查询（正向 + 越权检查）
    for qid, rel, q, forbid in SCOPED:
        if rel is None:  # 越权检查：身份卡 / 其它团队 scope 下，不该召回别人的私有卡
            c = by_id.get(forbid)
            if not c:
                errors.append("%s: forbidden 不存在 %s" % (qid, forbid))
                continue
            if qid == "x03":
                scope = "team:" + TEAM_OTHER
            else:
                scope = "card:" + full_owner(OWN_NOVEL)
            rows.append({"qid": qid, "type": "cross_team", "query": q, "relevant": [],
                         "forbidden": [forbid], "scope": scope,
                         "note": "越权检查：owner=%s 的私有卡不应被该 scope 召回" % (c.get("owner") or "")[:12]})
        else:
            c = by_id.get(rel)
            if not c:
                errors.append("%s: relevant 不存在 %s" % (qid, rel))
                continue
            rows.append({"qid": qid, "type": "cross_team", "query": q, "relevant": [rel],
                         "scope": owner_scope(c), "note": "正向可见：" + c["title"][:50]})

    if errors:
        print("校验失败：")
        for e in errors:
            print(" -", e)
        raise SystemExit(1)

    with open(GOLDEN, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tc = {}
    for r in rows:
        tc[r["type"]] = tc.get(r["type"], 0) + 1
    print("写入 %s，共 %d 条：%s" % (GOLDEN, len(rows), tc))


if __name__ == "__main__":
    sys.exit(main())
