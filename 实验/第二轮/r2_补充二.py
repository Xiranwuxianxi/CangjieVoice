"""核对论文初稿以后再补的分析，全是事后探索。用法：r2_补充二.py 结果夹
一、有没有重用第一轮的差别字；二、误导很少时，直接用屏幕、不看屏幕、两遍，谁好；三、不把关时错多少；四、按平时近音的种类加权；五、第一轮“差一个音”和改过规则以后的“有把握地认错”；六、单字名比例的影响。"""
import json, sys
import numpy as np
import r2_算分 as A
D = A.Path(sys.argv[1]); H = A.HERE; ACT = {"对", "像的", "别的"}
Q1, Q2 = json.load(open(H.parent / "考题/考题.json", encoding="utf-8")), json.load(open(H / "r2_考题.json", encoding="utf-8"))
dif = lambda p: {frozenset(x) for x in zip(p["a"], p["b"]) if x[0] != x[1]} if len(p["a"]) == len(p["b"]) else set()
old = set().union(*map(dif, Q1["pairs"])); hit = [(p["kind"], p["a"], p["b"]) for p in Q2["pairs"] if dif(p) & old]; print("一、重用了第一轮差别字的名字对", len(hit), hit)
two, _, _ = A.load(H / "r2_考题.json", sorted((D / "原始").glob("r2_*.jsonl")), {"旧": D / "重放/二旧.jsonl", "新": D / "重放/二新.jsonl"}, True)
X = [r for r in two if A.CLEAN(r) and r["risk"] == "撤不回"]; b = A.Boot(X); one = np.ones(len(X)); same = lambda r, c: r["v"][c, "新"][0] == r["v"]["没有", "新"][0]
def eo(c, two_pass=False):
    a = [r["v"][c, "新"] for r in X]; act = np.array([x[1] in ACT and (not two_pass or same(r, c)) for r, x in zip(X, a)]); return (act & np.array([x[1] != "对" for x in a])).astype(float), act.astype(float)
S = {c: eo(c) for c in A.CTX}; P = {c: eo(c, True) for c in A.CTX}; N = eo("没有")
def go(tag, w):
    for n, T in (("直接用屏幕", S), ("两遍", P)):
        e = sum(w[c] * T[c][0] for c in A.CTX) - N[0]; q = N[1] - sum(w[c] * T[c][1] for c in A.CTX)
        (x, xb), (y, yb) = b.rate(e, one), b.rate(q, one); print(f"  {tag}｜{n} − 不看屏幕（都不看把握）：办错差 {A.P2(x)} {A.band(xb)}；要问差 {A.P2(y)} {A.band(yb)}")
print("二、误导少的时候")
for m in (0, .005, .01, .026, .05, .1): go(f"误导占 {m:.1%}", {"无关": (1 - m) / 2, "帮忙": (1 - m) / 2, "误导": m})
print("三、各三分之一，不把关时，认出名字的里头错多少")
for s in ("新", "热词", "旧"):
    a = [r["v"][c, s][1] for r in X for c in A.CTX]; k = [x for x in a if x in ACT]; print("  ", s, f"{100 * sum(x != '对' for x in k) / len(k):.2f}%", len(k))
print("四、误导时，各种近音办错多少（直接做 / 两遍 / 不看屏幕）")
K = {}
for lv in ("1", "2", "3"):
    g = [i for i, r in enumerate(X) if r["level"][0] == lv]; K[lv] = [100 * v[g].mean() for v in (S["误导"][0], P["误导"][0], N[0])]; print("  ", lv, [round(x, 2) for x in K[lv]])
F = json.load(open(D / "常见吗.json", encoding="utf-8"))
for k in ("人名字频抽样|单字名0.2|20个|说的不在屏幕上", "人名字频抽样|单字名0.2|150个|说的不在屏幕上", "公开仓库的文件夹|10个|说的不在屏幕上"):
    f = [F[k].get(f"不在-{i}", 0) for i in (1, 2, 3)]; t = sum(f); m = t / F[k]["不在屏幕上"]; act = sum(x / t * K[l][0] for x, l in zip(f, "123")); tw = sum(x / t * K[l][1] for x, l in zip(f, "123"))
    print("  ", k, f"近音 {100 * m:.2f}%，种类 {f}；误导屏幕上办错 直接做 {act:.2f}% 两遍 {tw:.2f}%（等分时 {np.mean([K[l][0] for l in '123']):.2f}% / {np.mean([K[l][1] for l in '123']):.2f}%）")
print("五、第一轮")
o1, _, _ = A.load(H.parent / "考题/考题.json", sorted((H.parent / "结果/原始").glob("识别_*.jsonl")), {"旧": D / "重放/一旧.jsonl", "新": D / "重放/一新.jsonl"}, False)
T1 = [r for r in o1 if A.CLEAN(r) and r["split"] == "test"]
for lv in ("1", "2", "3"):
    g = [r for r in T1 if r["level"][0] == lv]; print("  ", lv, len(g), {s: [round(100 * np.mean([r["v"][c, s][1] == "像的" for r in g]), 1) for c in ("无关", "误导")] for s in ("热词", "旧", "新")})
print("六、单字名 10% / 20% / 40% 时，屏幕上有近音的比例")
for n in (10, 20, 50, 150): print("  ", n, [round(100 * (1 - F[f"人名字频抽样|单字名{s}|{n}个|说的不在屏幕上"]["不在-没有像的"] / F[f"人名字频抽样|单字名{s}|{n}个|说的不在屏幕上"]["不在屏幕上"]), 2) for s in (0.1, 0.2, 0.4)])
print("七、去掉那 6 对以后，主要比较")
bad = {frozenset(x[1:]) for x in hit}; drop = {p["pair"] for p in Q2["pairs"] if frozenset((p["a"], p["b"])) in bad}; A.rule("去掉重用差别字的 6 对", [r for r in X if r["pair"] not in drop], quiet=True)
print("八、直接用屏幕和不看屏幕，办错一样多时误导占多少")
z = lambda c: b.rate(S[c][0] - N[0], one); (u, ub), (h, hb), (m, mb) = z("无关"), z("帮忙"), z("误导"); f = lambda u, h, m: -(u + h) / 2 / (m - (u + h) / 2); print(f"  {A.P2(f(u, h, m))}% {A.band(f(ub, hb, mb))}")
print("九、第一轮 75 对，“有把握地认错”：改规则之前和之后（线：开发用的名字对，无关屏幕上认对的，最低一成以外；试两种取法）")
for nm, base in (("开发集", [r for r in o1 if A.CLEAN(r) and r["split"] == "dev"]), ("算分集", T1)):
    for s in ("旧", "新"):
        th = np.quantile([r["v"]["无关", s][2] for r in base if r["v"]["无关", s][1] == "对"], 0.1); c = [r for r in T1 if r["v"]["误导", s][1] == "像的" and r["v"]["误导", s][2] >= th]
        print("  ", nm, s, "线", round(float(th), 3), "有把握地认错", len(c), "其中识别器写对了", sum(r["v"]["误导", "热词"][1] == "对" for r in c))
