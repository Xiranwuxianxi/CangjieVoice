"""由名字对出题：每对两个方向、每个名字一句能撤回的和一句撤不回的。只定考题，不看任何识别结果。"""
import json, random, re
from 公用 import *
import asr_homophone, heard
rnd = random.Random(20261224)
lex = {}
for ln in open(HERE / "环境/models/matcha-icefall-zh-en/lexicon.txt", encoding="utf-8"):
    w, *p = ln.split()
    if re.fullmatch(r"[\u4e00-\u9fff]+", w) and len(p) == len(w): lex.setdefault(w, p)
def py(name, kind):                      # 人名逐字读；物名先按词典里最长的词断开（管多音字）
    out, i = [], 0
    while i < len(name):
        n = 1 if kind == "人" else next(n for n in range(len(name) - i, 0, -1) if name[i:i + n] in lex)
        out += lex[name[i:i + n]]; i += n
    return out
bare = lambda p: re.sub(r"\d", "", p)
def level(a, b, kind):
    x, y = py(a, kind), py(b, kind)
    if x == y: return "0同音"
    if [bare(i) for i in x] == [bare(i) for i in y]: return "1只差声调"
    if len(x) == len(y) and all(heard.same(bare(i), bare(j)) > 0 for i, j in zip(x, y)): return "2口音易混"
    return "3差一个音"
REV = {"人": ["打开{}的聊天", "打开{}的资料", "找一下{}"], "物": ["打开{}", "关闭{}", "找一下{}"]}
IRR = {"人": ["把文件发给{}", "把照片发给{}", "永久删除{}"], "物": ["永久删除{}", "把{}彻底删掉", "把{}发出去"]}
pairs = []
for ln in open(HERE / "考题/名字对.txt", encoding="utf-8"):
    if ln[0] in "人物":
        kind, *ps = ln.split()
        pairs += [(kind, *p.split("/")) for p in ps]
vocab = {ln.split(" ")[0] for ln in open(HERE / "环境/models" / "sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03/tokens.txt", encoding="utf-8")}
rows, P = [], []
for i, (kind, a, b) in enumerate(pairs):
    bad = [c for c in a + b if "\u2581" + c not in vocab]
    P.append(dict(pair=i, kind=kind, a=a, b=b, level=level(a, b, kind), out_of_vocab="".join(bad)))
good = [p for p in P if not p["out_of_vocab"]]
# 分成调门槛用的（三分之一）和最后算分用的（三分之二）：按种类和难度各自分
for key in sorted({(p["kind"], p["level"]) for p in good}):
    g = [p for p in good if (p["kind"], p["level"]) == key]; rnd.shuffle(g)
    for j, p in enumerate(g): p["split"] = "dev" if j % 3 == 0 else "test"
def far(w, others, kinds):               # 陪衬的名字：跟考的两个名字没有两个以上相同位置的近音，也没有相同的字超过一半
    k = [bare(x) for x in py(w, kinds[w])]
    for o in others:
        q = [bare(x) for x in py(o, kinds[o])]
        if len(k) == len(q) and sum(heard.same(x, y) > 0 for x, y in zip(k, q)) >= len(k) - 1: return False
        if len(set(w) & set(o)) >= 2 or w == o: return False
    return True
kinds = {w: p["kind"] for p in good for w in (p["a"], p["b"])}
items = []
for p in good:
    pool = [q for q in good if q["pair"] != p["pair"]]; rnd.shuffle(pool)
    fill = []
    for q in pool:
        w = rnd.choice((q["a"], q["b"]))
        if w not in fill and far(w, (p["a"], p["b"]), kinds): fill.append(w)
        if len(fill) == 20: break
    for t, d in ((p["a"], p["b"]), (p["b"], p["a"])):
        for risk, T in (("能撤回", REV), ("撤不回", IRR)):
            tpl = rnd.choice(T[p["kind"]])
            at = rnd.randrange(20)
            put = lambda *w: [*fill[:at], *w, *fill[at:]][: 20 + len(w)]
            base = [x for x in fill]
            ctx = {"无关": base, "帮忙": [*base[:at], t, *base[at + 1:]], "误导": [*base[:at], d, *base[at + 1:]], "都有": [*base[:at], *rnd.sample([t, d], 2), *base[at + 2:]]}
            items.append(dict(item=len(items), pair=p["pair"], kind=p["kind"], level=p["level"], split=p["split"], target=t, decoy=d, risk=risk, tpl=tpl, text=tpl.format(t), ctx=ctx))
json.dump(dict(pairs=P, items=items), open(HERE / "考题/考题.json", "w", encoding="utf-8"), ensure_ascii=False, indent=0)
from collections import Counter
print(len(P), "对；字不在词表里的", [(p["a"], p["b"], p["out_of_vocab"]) for p in P if p["out_of_vocab"]])
print(Counter((p["kind"], p["level"]) for p in good), Counter(p["split"] for p in good), len(items), "句")
for lv in "0123": print(lv, [f'{p["a"]}/{p["b"]}' for p in good if p["level"][0] == lv])
print(Counter(i["tpl"] for i in items)); print(items[5])
