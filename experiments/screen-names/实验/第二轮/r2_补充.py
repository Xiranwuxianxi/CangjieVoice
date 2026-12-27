"""写论文时补的分析，全是事后探索，不是预先写定的检验。用法：r2_补充.py 结果夹
一、不听第二遍，只要改字规则动过名字就问，够不够；二、两种信号各拦住多少；三、不同误导比例下的曲线数据；四、真人录音里的例子。"""
import csv, json, sys
import numpy as np
import r2_算分 as A
D = A.Path(sys.argv[1]); H = A.HERE; ACT = {"对", "像的", "别的"}
two, _, _ = A.load(H / "r2_考题.json", sorted((D / "原始").glob("r2_*.jsonl")), {"旧": D / "重放/二旧.jsonl", "新": D / "重放/二新.jsonl"}, True)
X = [r for r in two if A.CLEAN(r) and r["risk"] == "撤不回"]; b = A.Boot(X); one = np.ones(len(X))


def per(c, keep):
    """一种屏幕下：每段声音 (动手, 动手而且错)。"""
    a = [r["v"][c, "新"] for r in X]; act = np.array([x[1] in ACT for x in a]); k = act & np.array([keep(r, c) for r in X])
    return k.astype(float), (k & np.array([x[1] != "对" for x in a])).astype(float)


same = lambda r, c: r["v"][c, "新"][0] == r["v"]["没有", "新"][0]
untouched = lambda r, c: r["v"][c, "新"][0] == r["v"][c, "热词"][0]
POL = {"认出就做": lambda r, c: True, "两遍不一样就问": same, "改过字就问": untouched, "改过字或两遍不一样就问": lambda r, c: same(r, c) and untouched(r, c)}
T = {(n, c): per(c, f) for n, f in POL.items() for c in A.CTX}
def mix(m): return {"无关": (1 - m) / 2, "帮忙": (1 - m) / 2, "误导": m}
rows = []
for m in (0, .005, .01, .026, .05, .1, .2, 1 / 3, .5, .75, 1):
    w = mix(m); R = {}
    for n in POL:
        ac = sum(w[c] * T[n, c][0] for c in A.CTX); er = sum(w[c] * T[n, c][1] for c in A.CTX); e, eb = b.rate(er, one); a, ab = b.rate(ac, one); R[n] = (e, eb, a, ab)
        rows.append(dict(误导占=round(m, 4), 做法=n, 办错=round(100 * e, 3), 办错下=A.band(eb)[0], 办错上=A.band(eb)[1], 要问=round(100 * (1 - a), 3), 要问下=A.band(1 - ab)[0], 要问上=A.band(1 - ab)[1]))
        if m in (0, .05, 1 / 3): print(f"误导占 {m:.1%}｜{n}：办错 {A.P2(e)} {A.band(eb)}；要问 {A.P2(1 - a)} {A.band(1 - ab)}")
    if m in (.05, 1 / 3):
        p, q = R["两遍不一样就问"], R["改过字就问"]
        print(f"误导占 {m:.1%}｜两遍 − 改过字：办错差 {A.P2(p[0] - q[0])} {A.band(p[1] - q[1])}；要问差 {A.P2(q[2] - p[2])} {A.band(q[3] - p[3])}")
if len(sys.argv) > 2:
    with open(sys.argv[2], "w", encoding="utf-8-sig", newline="") as f: w = csv.DictWriter(f, rows[0]); w.writeheader(); w.writerows(rows)
bad = [r for r in X if r["v"]["误导", "新"][1] == "像的"]
print("误导时认成像的", len(bad), "｜两遍不一样拦住", sum(not same(r, "误导") for r in bad), "｜改过字拦住", sum(not untouched(r, "误导") for r in bad), "｜两样都拦不住", sum(same(r, "误导") and untouched(r, "误导") for r in bad))
ok = [r for r in X if r["v"]["帮忙", "新"][1] == "对"]
print("帮忙时认对", len(ok), "｜两遍不一样会多问", sum(not same(r, "帮忙") for r in ok), "｜改过字会多问", sum(not untouched(r, "帮忙") for r in ok))
# 真人：同样两种信号
L = [json.loads(l) for f in sorted((D / "真人").glob("real_*.jsonl")) for l in open(f, encoding="utf-8")]; s = A.strip
def name(t, o): return "对" if o["target"] in t else "像的" if o["decoy"] in t else ""
for c in ("帮忙", "误导"):
    g = [(name(s(o["r"][c][3]), o), name(s(o["r"][c][0]), o), name(s(o["r"]["没有"][3]), o)) for o in L]
    want = "对" if c == "帮忙" else "像的"; h = [x for x in g if x[0] == want]
    print("真人", c, "认成", want, len(h), "｜两遍不一样", sum(x[0] != x[2] for x in h), "｜改过字", sum(x[0] != x[1] for x in h))
n = 0
for o in L:
    r, f, z = (s(o["r"]["误导"][0]), s(o["r"]["误导"][3]), s(o["r"]["没有"][3]))
    if o["target"] in r and o["decoy"] in f and o["target"] not in f and o["target"] in z and n < 6: n += 1; print("例", o["uid"], o["level"], "识别器原样：", r, "｜改字以后：", f)
