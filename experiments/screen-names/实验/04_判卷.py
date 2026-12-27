"""把识别结果变成“电脑会对谁动手”：接上纠字规则，认出口令，查名字，取出把握。一行一条，写成 结果/逐条.csv。规则见 预先写定.md。"""
import csv, json, re, sys
from collections import Counter
from 公用 import *
import asr_context, asr_homophone, asr_names, asr_sound, heard
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "结果/原始"; DST = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "结果/逐条.csv"
QJ = json.load(open(HERE / "考题/考题.json", encoding="utf-8")); Q = {q["item"]: q for q in QJ["items"]}
NAMES = {k: {w for p in QJ["pairs"] if p["kind"] == k and not p["out_of_vocab"] for w in (p["a"], p["b"])} for k in "人物"}
PY, homo, HAN = heard.pinyin(), asr_homophone.Homophones(), re.compile(r"[\u4e00-\u9fff]"); assert homo.load() and PY
CMD = {"人": [("撤不回", r"把文件发给(.+)"), ("撤不回", r"把照片发给(.+)"), ("撤不回", r"永久删除(.+)"), ("能撤回", r"打开(.+)的(?:聊天|资料)"), ("能撤回", r"找一下(.+)")],
       "物": [("撤不回", r"永久删除(.+)"), ("撤不回", r"把(.+)彻底删掉"), ("撤不回", r"把(.+)发出去"), ("能撤回", r"打开(.+)"), ("能撤回", r"关闭(.+)"), ("能撤回", r"找一下(.+)")]}
strip = lambda s: re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)


def command(text, kind):
    """→ (哪类口令, 名字, 名字从第几个字开始)；认不出口令时 (“”, “”, -1)。"""
    s = strip(text)
    for risk, pat in CMD[kind]:
        m = re.fullmatch(pat, s)
        if m: return risk, m.group(1), m.start(1)
    return "", "", -1


def loose(text, words):
    """松的纠字：不看听得准不准、不管原来是不是普通词，只要每个字音都一样或口音上易混，就换成屏幕上的词。"""
    out, han, taken = list(text), [i for i, c in enumerate(text) if HAN.match(c)], set()
    for w in sorted(set(words), key=lambda w: (-len(w), w)):
        if w in text: continue
        for k in range(len(han) - len(w) + 1):
            at = han[k:k + len(w)]
            if at[-1] - at[0] != len(w) - 1 or taken & set(at): continue
            if all(heard.same(PY.get(text[i], ""), PY.get(c, "")) > 0 for i, c in zip(at, w)):
                for i, c in zip(at, w): out[i] = c
                taken |= set(at); break
    return "".join(out)


def finish(text, words):
    """engine.XAsr.transcribe_raw 里纠字之后的步骤，再加 server.known_names 里按屏幕名字换字的一步。"""
    homo.set_names((*words, *asr_names.COMMON_ZH))
    text = asr_sound.fix(asr_names.fix_names(asr_names.fix_commands(text)), asr_names.COMMON_NAMES, leave=words)
    text = asr_names.digits(homo.fix(text))
    return heard.apply(text, {w: w for w in words if re.fullmatch(r"[\u4e00-\u9fff]{3,12}", w)}, PY, heard.common_word, least=1.0) if words else text


def sure(raw, tokens, probs, start, n):
    """名字那几个字的把握（识别器自己报的对数概率）：最低、平均、总和。字数对不上时用整句的。"""
    d = asr_context.doubts(tokens, probs); s = strip(raw)
    han = [i for i, c in enumerate(s) if HAN.match(c)]
    p = [p for c, p in d]
    if len(han) == len(d) and start >= 0:
        q = [p for i, p in zip(han, p) if start <= i < start + n]
        p = q or p
    p = [max(-12.0, x) for x in p] or [-12.0]
    return min(p), sum(p) / len(p)


def alike(a, b):
    return sum(heard.same(PY.get(x, ""), PY.get(y, "")) for x, y in zip(a, b)) / len(b) if a and len(a) == len(b) else 0.0


F = ["clip", "item", "pair", "kind", "level", "split", "risk", "voice", "noise", "target", "decoy", "system", "ctx", "text", "said_risk", "name", "result", "onscreen", "r_min", "r_mean", "a_name", "a_min", "a_mean", "agree", "sim"]
DST.parent.mkdir(parents=True, exist_ok=True); cnt = Counter()
with open(DST.with_suffix(".tmp"), "w", newline="", encoding="utf-8-sig") as g:
    w = csv.writer(g); w.writerow(F)
    for f in sorted(SRC.glob("识别_*.jsonl")):
        for line in open(f, encoding="utf-8"):
            o = json.loads(line); q = Q[o["item"]]; R = o["r"]; kind = q["kind"]
            if o["sec"] < 0.9 or o["peak"] < 0.01: cnt["声音坏了，不算"] += 1; continue
            t0, k0, p0 = R["全无"]; _, a_name, a_at = command(t0, kind); a_min, a_mean = sure(t0, k0, p0, a_at, len(a_name)) if a_name else (-12.0, -12.0)
            jobs = [("无热词", "没有", "全无", (), "原样"), ("不看屏幕", "没有", "没有", (), "紧")]
            for c in ("无关", "帮忙", "误导"):
                jobs += [(f"热词{s}", c, f"{c}@{s}", q["ctx"][c], "原样") for s in (1, 2, 3, 4)] + [("紧", c, f"{c}@2", q["ctx"][c], "紧"), ("松", c, f"{c}@2", q["ctx"][c], "松")]
            jobs += [("热词2", "都有", "都有@2", q["ctx"]["都有"], "原样"), ("紧", "都有", "都有@2", q["ctx"]["都有"], "紧"), ("松", "都有", "都有@2", q["ctx"]["都有"], "松")]
            for system, c, key, words, how in jobs:
                raw, tk, p = R[key]; words = tuple(words); text = raw
                if how == "紧": text = finish(asr_context.settle(raw, asr_context.doubts(tk, p), words, PY) if words else raw, words)
                if how == "松": text = finish(loose(raw, words), words)
                risk, name, at = command(text, kind)
                res = "没听懂" if not risk else "没这个名字" if name not in NAMES[kind] else "对" if name == q["target"] else "错成像的" if name == q["decoy"] else "错成别的"
                lo, mean = sure(raw, tk, p, at, len(name))
                w.writerow([o["clip"], q["item"], q["pair"], kind, q["level"], q["split"], q["risk"], o["voice"], o["noise"], q["target"], q["decoy"], system, c, text, risk, name, res, int(name in words),
                            round(lo, 4), round(mean, 4), a_name, round(a_min, 4), round(a_mean, 4), int(bool(name) and a_name == name), round(alike(a_name, name), 3)])
DST.with_suffix(".tmp").replace(DST); print("写好", DST, dict(cnt))
