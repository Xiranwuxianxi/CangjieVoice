"""事后探索，不是预先写定的检验。用法：r2_事后.py 结果夹"""
import sys, json, contextlib, io
from collections import Counter
import r2_算分 as A
D = A.Path(sys.argv[1]); H = A.HERE
two, _, _ = A.load(H / "r2_考题.json", sorted((D / "原始").glob("r2_*.jsonl")), {"旧": D / "重放/二旧.jsonl", "新": D / "重放/二新.jsonl"}, True); far = [r for r in two if A.CLEAN(r)]
one, _, _ = A.load(H.parent / "考题/考题.json", sorted((H.parent / "结果/原始").glob("识别_*.jsonl")), {"旧": D / "重放/一旧.jsonl", "新": D / "重放/一新.jsonl"}, False)
for tag, rows in (("第一轮声音", [r for r in one if A.CLEAN(r)]), ("第二轮声音", far)):
    bad = [r for r in rows if r["v"]["误导", "新"][1] == "像的"]; print(tag, "新软件误导时错成像的", len(bad), "其中识别器原样写的是", Counter(r["v"]["误导", "热词"][1] for r in bad))
    ok = [r for r in rows if r["v"]["帮忙", "新"][1] == "对"]; print(tag, "帮忙时认对", len(ok), "识别器原样写的是", Counter(r["v"]["帮忙", "热词"][1] for r in ok))
X = [r for r in far if r["risk"] == "撤不回"]
for m in (0.005, 0.026): A.rule(f"误导占 {m:.1%}（量出来的）", X, ((1 - m) / 2, (1 - m) / 2, m))
L = [json.loads(l) for f in sorted((D / "真人").glob("real_*.jsonl")) for l in open(f, encoding="utf-8")]
for key in ("level", "part"):
    for lv in sorted({o[key] for o in L}):
        g = [o for o in L if o[key] == lv]; c = Counter()
        for o in g:
            t = A.strip(o["r"]["误导"][3]); raw = A.strip(o["r"]["误导"][0]); c["软件带错"] += o["target"] not in t and o["decoy"] in t; c["识别器自己带错"] += o["target"] not in raw and o["decoy"] in raw
        print("真人", lv, len(g), {k: f"{100 * v / len(g):.1f}%" for k, v in c.items()})
c = Counter()
for o in L:
    s = A.strip; raw, fin = s(o["r"]["误导"][0]), s(o["r"]["误导"][3]); t, d = o["target"], o["decoy"]
    if t not in fin and d in fin: c["误导带错"] += 1; c["　其中识别器原样写的：" + ("对" if t in raw else "像的" if d in raw else "别的字")] += 1
    raw, fin = s(o["r"]["帮忙"][0]), s(o["r"]["帮忙"][3]); c["帮忙时识别器自己对"] += t in raw; c["帮忙时改字以后对"] += t in fin
print("真人", len(L), dict(c))
