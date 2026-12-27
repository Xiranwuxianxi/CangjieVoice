"""把“没听准就换成屏幕上的词”每一次换字都列出来：换掉的字把握多低、声调一不一样、换对还是换错。只看调规则用的那一半说话人。"""
import json, os, random, sys
from pathlib import Path
E = Path(__file__).resolve().parent.parent; CODE = sys.argv[1]
os.environ["AV_DATA_DIR"] = str(E / "环境"); sys.dont_write_bytecode = True; sys.path.insert(0, CODE)
import asr_context as A, heard
PY = heard.pinyin(); TONE = {}
for ln in open(E / "环境/models/matcha-icefall-zh-en/lexicon.txt", encoding="utf-8"):
    w, *p = ln.split() or [""]
    if len(w) == 1 and len(p) == 1 and p[0][-1].isdigit(): TONE.setdefault(w, p[0][-1])
half = lambda S: set(random.Random(1).sample(sorted(S), len(S) // 2))
real = [json.loads(l) for f in sorted((E / "结果-第二轮/真人").glob("real_*.jsonl")) for l in open(f, encoding="utf-8")]
RQ = {q["item"]: q for q in json.load(open(E / "结果-第二轮/真人/real.json", encoding="utf-8"))["items"]}
syn = [json.loads(l) for f in sorted((E / "结果-第二轮/原始").glob("r2_*.jsonl")) for l in open(f, encoding="utf-8")]
SQ = {q["item"]: q for q in json.load(open(E / "第二轮/r2_考题.json", encoding="utf-8"))["items"]}
for o in real: o["who"] = o["spk"]
for o in syn: o["who"] = o["voice"]
if __name__ == "__main__":
    from collections import Counter
    for tag, R, Q in (("真人", real, RQ), ("合成", syn, SQ)):
        tune = half({o["who"] for o in R}); print(tag, "调规则用", len(tune), "人")
        for c in ("误导", "帮忙"):
            H = Counter()
            for o in R:
                q = Q[o["item"]]
                if o["who"] not in tune or q["level"][0] == "0": continue
                raw, tk, p = o["r"][c][:3]; d = A.doubts(tk, p); out = A.settle(raw, d, tuple(q["ctx"][c]), PY)
                if out == raw: continue
                a, b = [x for x in raw if A._HAN.match(x)], [x for x in out if A._HAN.match(x)]
                diff = [(x, y, z) for x, y, (_, z) in zip(a, b, d) if x != y]; low = min(z for *_, z in diff); top = max(z for *_, z in diff)
                same = all(TONE.get(x) == TONE.get(y) for x, y, _ in diff); snd = all(PY.get(x) == PY.get(y) for x, y, _ in diff)
                w = q["target"] if c == "帮忙" else q["decoy"]; kind = "换成" + ("真说的" if c == "帮忙" else "像的") if w in out and w not in raw else "别处"
                H[("同音" if same and snd else "同音节不同调" if snd else "口音近", kind, "原来写对" if q["target"] in raw else "原来不对", "≤-3" if low <= -3 else "≤-2" if low <= -2 else "≤-1" if low <= -1 else "≤-.5")] += 1
            print(tag, c); [print("  ", *k, v) for k, v in sorted(H.items())]
