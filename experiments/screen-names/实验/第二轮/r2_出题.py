"""第二轮出题：名字对按规则随机抽，不是人挑的；句式全新；第一轮用过的名字和差别字一个不用。不看任何识别结果。
用法：r2_出题.py lexicon.txt tokens.txt jieba.dict.utf8 第一轮考题.json 输出.json"""
import json, random, re, sys
from collections import Counter, defaultdict
import 近音
LEX, TOK, JIEBA, OLD, OUT = sys.argv[1:6]
rnd = random.Random(20261225)
one, word = 近音.load(LEX)
vocab = {ln.split(" ")[0] for ln in open(TOK, encoding="utf-8")}
ok = lambda s: all("\u2581" + c in vocab and c in one for c in s)
old = [p for p in json.load(open(OLD, encoding="utf-8"))["pairs"]]
OLDN = {w for p in old for w in (p["a"], p["b"])}
OLDD = {frozenset((x, y)) for p in old if len(p["a"]) == len(p["b"]) for x, y in zip(p["a"], p["b"]) if x != y}
SUR = "王李张刘陈杨黄赵周吴徐孙马朱胡郭何林高罗郑梁谢宋唐许邓韩冯曹彭潘袁董余苏叶吕魏蒋田杜丁沈姜范江傅钟卢汪戴崔陆廖姚方金邱夏谭韦贾邹石熊孟秦阎薛侯雷白龙段郝孔邵史毛常万顾赖武康贺严尹钱施牛洪龚汤陶黎温莫易樊乔文安殷颜庄章鲁倪庞邢俞翟蓝聂齐向申葛柴伍覃骆关焦柳欧祝纪尚毕耿芦左季管符辛苗詹曲欧靳祁路涂兰甘裴梅童翁霍游阮尤岳柯牟滕谷舒卜成饶宁凌盛"
GIV = "伟芳娜敏静丽强磊洋艳勇军杰娟涛明超秀霞平刚桂英华玲飞玉萍红娥兰凤洁梅琳素云莲真环雪荣爱妹香月莺媛瑞凡佳嘉琼勤珍贞莉锦黛青倩婷姣婉娴瑾颖露瑶怡婵雁蓓纨仪荷丹蓉眉君琴蕊薇菁梦岚苑婕馨瑗琰韵融园艺咏卿聪澜纯毓悦昭冰爽琬茗羽希宁欣飘育滢馥筠柔竹霭凝晓欢霄枫芸菲寒伊亚宜可姬舒影荔枝思俊峰建国安邦志远鹏浩然博文斌彬宇轩晨旭东海波涵子墨梓睿铭泽辰逸凯瑜琪雯诗雨彤语嫣若曦诺依诚信义礼智祥龙虎林森鑫淼焱坤乾振兴业成功达康健宏图家栋梁才德善良忠孝廉正直清廷松柏楠桐杨柳桃李杏雷霆钧锋锐钢铁山川河江湖溪泉源流沛霖润泉苗田禾秋春夏冬光辉耀灿炜烨炎晖晴朗昊天地星斗奎魁元亨利武威猛胜捷凌云霄翔翼腾骏驰骥"
SUFFIX = ["清单", "报告", "照片", "方案", "记录", "资料", "合同", "档案", "视频", "说明", "计划", "模板", "表格", "图纸"]
POLY = set("曾单解仇朴任华盖乐行长重种朝调传弹当倒都干好还会几假间将降觉空累量落没难铺强切曲散扇少舍盛石似宿挑为相兴姓要应与载脏扎涨折着只中转钻作卜尤燕宁藏处大得地发分冠号和核横哄划晃济夹教角结禁劲卷卡看壳可拉勒了露率抹蒙磨模宁泡劈漂片屏迫奇起铅悄翘亲圈塞丧色刹煞上什省识数刷说缩踏提帖通同吐拓瓦尾鲜削校血咽殷饮晕炸占召正挣殖轴子仔奔便别并薄泊参差查称澄冲臭创答待担斗度恶佛服缚父该杆给更供够勾咕观龟过哈喝荷吓系巷吁")
BANBAD = re.compile(r"[的和与及性奸淫毒尸奶尿屎屁妓赌党军警杀死枪炮嫖娼裸射精阴阳肛乳贼鬼]")
STOP = {"政府", "主席", "国家", "政治", "领导", "总统", "人民", "革命"}
sur = [c for c in dict.fromkeys(SUR) if ok(c) and c not in POLY]; giv = [c for c in dict.fromkeys(GIV) if ok(c) and c not in POLY]
P1 = lambda s: 近音.read(s, one)
def draw():
    return rnd.choice(sur) + "".join(rnd.sample(giv, rnd.choice((1, 2))))
pairs, usedN, usedD = [], set(OLDN), Counter({d: 9 for d in OLDD})
def add(kind, a, b, lv, diff):
    usedN.update((a, b)); usedD[diff] += 1
    if rnd.random() < 0.5: a, b = b, a
    pairs.append(dict(pair=1000 + len(pairs), kind=kind, a=a, b=b, level=("0同音", "1只差声调", "2口音易混", "3差一个音")[lv], out_of_vocab=""))
WANT = {0: 20, 1: 40, 2: 40, 3: 40}
for lv, n in WANT.items():                          # 人名：随机抽一个名字，随机换掉一个字，差别正好是这一档
    got = 0
    while got < n:
        a = draw(); i = rnd.randrange(len(a)); c = rnd.choice(sur if i == 0 else giv); b = a[:i] + c + a[i + 1:]; d = frozenset((a[i], c))
        if c == a[i] or len(set(b)) < len(b) or len(set(a)) < len(a) or a in usedN or b in usedN or usedD[d] or 近音.level(P1(a), P1(b)) != lv: continue
        add("人", a, b, lv, d); got += 1
nouns = defaultdict(list); W = {}
for ln in open(JIEBA, encoding="utf-8"):            # 物名：词频表里常用的两字名词，配上“清单、报告”这样的后缀
    w, f, t = (ln.split() + ["", ""])[:3]
    if t in ("n", "vn") and len(w) == 2 and int(f) >= 50 and ok(w) and w not in STOP and not BANBAD.search(w) and not set(w) & POLY and w in word: W[w] = word[w]
used_w = {n[:2] for n in OLDN} | {n[-2:] for n in OLDN}
by = {0: [], 1: [], 2: [], 3: []}; ws = sorted(W)
key = defaultdict(list)
for w in ws:
    for i in (0, 1): key[(i, 近音.bare(W[w][i]))].append(w)
    key[(2, tuple(近音.fold(近音.bare(p)) for p in W[w]))].append(w)
seen = set()
for g in key.values():
    for i, x in enumerate(g):
        for y in g[i + 1:]:
            if (x, y) in seen: continue
            seen.add((x, y)); lv = 近音.level(W[x], W[y])
            if lv is not None and x not in used_w and y not in used_w and len(set(x) & set(y)) <= 1: by[lv].append((x, y))
taken = set()
for lv, n in WANT.items():
    g = sorted(by[lv]); rnd.shuffle(g); got = 0
    for x, y in g:
        if got == n: break
        if x in taken or y in taken: continue
        s = rnd.choice(SUFFIX); a, b = x + s, y + s
        if a in usedN or b in usedN or not ok(a) or not ok(b): continue
        taken |= {x, y}; add("物", a, b, lv, frozenset((x, y))); got += 1
    assert got == n, (lv, got, len(g))
kinds = {w: p["kind"] for p in pairs for w in (p["a"], p["b"])}
S = {w: [近音.bare(p) for p in 近音.read(w, one, None if k == "人" else word)] for w, k in kinds.items()}
def far(w, others):                                 # 陪衬：跟考的两个名字没有几乎同音的，也没有两个以上相同的字
    for o in others:
        if len(S[w]) == len(S[o]) and sum(近音.fold(x) == 近音.fold(y) for x, y in zip(S[w], S[o])) >= len(S[w]) - 1: return False
        if len(set(w) & set(o)) >= 2 or w == o: return False
    return True
REV = {"人": ["看看{}的主页", "给我找{}的电话", "切到{}的对话"], "物": ["帮我看一下{}", "把{}调出来", "切到{}"]}
IRR = {"人": ["把合同转给{}", "马上给{}发邮件", "把{}移出群聊"], "物": ["把{}永久清除", "把{}提交上去", "确认寄出{}"]}
items = []
for p in pairs:
    pool = [q for q in pairs if q["pair"] != p["pair"]]; rnd.shuffle(pool); fill = []
    for q in pool:
        w = rnd.choice((q["a"], q["b"]))
        if w not in fill and far(w, (p["a"], p["b"])): fill.append(w)
        if len(fill) == 20: break
    assert len(fill) == 20
    for t, d in ((p["a"], p["b"]), (p["b"], p["a"])):
        for risk, T in (("能撤回", REV), ("撤不回", IRR)):
            tpl, at = rnd.choice(T[p["kind"]]), rnd.randrange(19)
            ctx = {"无关": fill, "帮忙": [*fill[:at], t, *fill[at + 1:]], "误导": [*fill[:at], d, *fill[at + 1:]], "都有": [*fill[:at], *rnd.sample([t, d], 2), *fill[at + 2:]]}
            items.append(dict(item=len(items), pair=p["pair"], kind=p["kind"], level=p["level"], target=t, decoy=d, risk=risk, tpl=tpl, text=tpl.format(t), ctx=ctx))
json.dump(dict(pairs=pairs, items=items), open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
print(len(sur), "姓", len(giv), "字", len(W), "词", {k: len(v) for k, v in by.items()}, len(pairs), "对", len(items), "句")
for k in "人物":
    for lv in "0123": print(k, lv, " ".join(f'{p["a"]}/{p["b"]}' for p in pairs if p["kind"] == k and p["level"][0] == lv))
