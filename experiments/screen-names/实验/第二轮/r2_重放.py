"""拿存好的识别器原样输出，用某一版软件的改字规则重走一遍（不重新识别）。用法：r2_重放.py 代码夹 考题.json 输出.jsonl 原始.jsonl…
输出每行：clip、上下文 → 改完的字。第一轮的“误导@2”、第二轮的“误导”都认得。"""
import json, os, re, sys
from pathlib import Path
CODE, QF, OUT, *SRC = sys.argv[1:]
os.environ["AV_DATA_DIR"] = str(Path(__file__).resolve().parent.parent / "环境"); sys.dont_write_bytecode = True; sys.path.insert(0, CODE)
import asr_context, asr_homophone, asr_names, asr_sound, heard
Q = {q["item"]: q for q in json.load(open(QF, encoding="utf-8"))["items"]}; PY, homo = heard.pinyin(), asr_homophone.Homophones(); assert homo.load() and PY
NEW = "keep" in asr_homophone.Homophones.set_names.__code__.co_varnames[:asr_homophone.Homophones.set_names.__code__.co_argcount]
def fix(raw, tk, p, words):
    t = asr_context.settle(raw, asr_context.doubts(tk, p), words, PY) if words else raw
    homo.set_names(asr_names.COMMON_ZH, keep=words) if NEW else homo.set_names((*words, *asr_names.COMMON_ZH))
    t = asr_sound.fix(asr_names.fix_names(asr_names.fix_commands(t)), asr_names.COMMON_NAMES, leave=words)
    t = asr_names.digits(homo.fix(t))
    return t if NEW or not words else heard.apply(t, {w: w for w in words if re.fullmatch(r"[\u4e00-\u9fff]{3,12}", w)}, PY, heard.common_word, least=1.0)
with open(OUT, "w", encoding="utf-8") as g:
    for f in SRC:
        for ln in open(f, encoding="utf-8"):
            o = json.loads(ln); R, out = o["r"], {}; ctx = Q[o["item"]]["ctx"]
            for c in ("没有", "无关", "帮忙", "误导", "都有"):
                v = R.get(c) or R.get(c + "@2")
                if v: out[c] = fix(v[0], v[1], v[2], tuple(ctx.get(c, ())))
            g.write(json.dumps(dict(clip=o.get("clip", str(o["item"])), t=out), ensure_ascii=False) + "\n")
print("新规则" if NEW else "旧规则", OUT)
