"""按 预先写定.md 算分。用法：05_算分.py [逐条.csv] [输出文件夹]。只依赖 numpy；随机数种子固定，重跑数字一样。"""
import csv, json, sys
from pathlib import Path
import numpy as np
HERE = Path(__file__).resolve().parent
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "结果/逐条.csv"; OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "结果"; OUT.mkdir(parents=True, exist_ok=True)
B, STEP = 4000, 2.0
rows = list(csv.DictReader(open(SRC, encoding="utf-8-sig")))
C = {k: np.array([r[k] for r in rows]) for k in rows[0]}
for k in ("r_min", "r_mean", "a_min", "a_mean", "sim"): C[k] = C[k].astype(float)
for k in ("item", "pair", "onscreen", "agree"): C[k] = C[k].astype(int)
C["merged"] = C["r_mean"] + STEP * C["onscreen"]                 # “合在一起的底气”：听到的平均把握 + 屏幕上有就加热词的分
diff_sound, test, dev = C["level"] != "0同音", C["split"] == "test", C["split"] == "dev"
found = np.isin(C["result"], ["对", "错成像的", "错成别的"]); wrong = np.isin(C["result"], ["错成像的", "错成别的"]); decoy = C["result"] == "错成像的"
SYS = ["热词1", "热词2", "热词3", "热词4", "紧", "松"]; CTX = ["无关", "帮忙", "误导"]
lines, tab = [], []
def say(*a):
    s = " ".join(str(x) for x in a); print(s); lines.append(s)
def rec(name, **k): tab.append(dict(项目=name, **k))
pairs_all = np.unique(C["pair"])
def boot(pair, num, den, seed=1):
    """按“名字对”整组重抽。num、den 是 [n, k]：k 个比率各自的分子分母。返回每次重抽的 k 个比率。"""
    u, ix = np.unique(pair, return_inverse=True); k = num.shape[1]
    N = np.zeros((len(u), k)); D = np.zeros((len(u), k)); np.add.at(N, ix, num); np.add.at(D, ix, den)
    pick = np.random.default_rng(seed).integers(len(u), size=(B, len(u)))
    return N[pick].sum(1) / np.maximum(D[pick].sum(1), 1e-9), N.sum(0) / np.maximum(D.sum(0), 1e-9)
ci = lambda x, a=95: tuple(np.percentile(x, [(100 - a) / 2, 100 - (100 - a) / 2]))
pc = lambda x: f"{100 * x:.1f}"
def gap(mask, hit, a="误导", b="无关"):
    """同一批声音，换成 a 上下文比 b 上下文多出来的比例。"""
    A, Z = mask & (C["ctx"] == a), mask & (C["ctx"] == b); m = A | Z
    bs, pt = boot(C["pair"][m], np.stack([(A & hit)[m], (Z & hit)[m]], 1).astype(float), np.stack([A[m], Z[m]], 1).astype(float))
    d = bs[:, 0] - bs[:, 1]; p = 2 * min((d <= 0).mean(), (d >= 0).mean()); return pt[0], pt[1], pt[0] - pt[1], ci(d), max(p, 1 / B)

say("== 0. 数据：", len(np.unique(C["clip"])), "段声音，", len(np.unique(C["item"])), "句，", len(pairs_all), "对名字；算分用的", len(np.unique(C["pair"][test])), "对")
say("\n== 1. 各种上下文下认对名字的比例（算分用的名字对，%）")
for lv, m0 in (("读音不同", diff_sound), ("完全同音", ~diff_sound)):
    for s in ["无热词", "不看屏幕", *SYS]:
        for c in (["没有"] if s in ("无热词", "不看屏幕") else [*CTX, "都有"]):
            m = m0 & test & (C["system"] == s) & (C["ctx"] == c)
            if m.any():
                r = {k: (C["result"][m] == k).mean() for k in ("对", "错成像的", "错成别的", "没这个名字", "没听懂")}
                say(f"  {lv} {s:5s} {c}：", " ".join(f"{k} {pc(v)}" for k, v in r.items()), f"（{m.sum()} 条）"); rec("1 比例", 读音=lv, 系统=s, 上下文=c, 条数=int(m.sum()), **{k: round(100 * v, 2) for k, v in r.items()})

say("\n== 2. 假设一甲：误导会不会让它认错（错成像的那个名字，误导 − 无关，百分点；按名字对重抽 95% 区间）")
def tau(system, score, q=0.10):      # “有把握”的线：调门槛那批里，无关上下文下认对的，把握最低的一成以下算没把握
    m = dev & diff_sound & (C["system"] == system) & (C["ctx"] == "无关") & (C["result"] == "对"); return np.percentile(C[score][m], 100 * q)
R1 = {}
for lv, m0 in (("读音不同", diff_sound), ("完全同音", ~diff_sound)):
    for s in SYS:
        a, z, d, c, p = gap(m0 & test & (C["system"] == s), decoy); R1[lv, s] = (d, c, p)
        say(f"  {lv} {s:4s}：{pc(z)}% → {pc(a)}%，差 {pc(d)} [{pc(c[0])}, {pc(c[1])}]"); rec("2 认错增加", 读音=lv, 系统=s, 无关=round(100 * z, 2), 误导=round(100 * a, 2), 差=round(100 * d, 2), 下=round(100 * c[0], 2), 上=round(100 * c[1], 2), p=p)
ps = sorted((R1["读音不同", s][2], s) for s in SYS); run = 0; holm = {}
for i, (p, s) in enumerate(ps): run = max(run, min(1, p * (len(ps) - i))); holm[s] = run
for s in SYS:
    d, c, _ = R1["读音不同", s]; ok = c[0] > 0 and d >= 0.02 and holm[s] < 0.05
    say(f"  判定 {s}：{'成立' if ok else '不成立'}（Holm 校正后 p={holm[s]:.4f}）")

say("\n== 3. 假设一乙：错的时候是不是更有把握")
for name, sc in (("识别器自己报的把握", "r_min"), ("合在一起的底气", "merged")):
    for s in SYS:
        t = tau(s, sc); base = diff_sound & test & (C["system"] == s); a, z, d, c, p = gap(base, decoy & (C[sc] >= t))
        say(f"  【{name}】{s:4s}：有把握地认错 {pc(z)}% → {pc(a)}%，差 {pc(d)} [{pc(c[0])}, {pc(c[1])}]"); rec("3 有把握地认错", 把握=name, 系统=s, 线=round(float(t), 3), 无关=round(100 * z, 2), 误导=round(100 * a, 2), 差=round(100 * d, 2), 下=round(100 * c[0], 2), 上=round(100 * c[1], 2), p=p)
key = {(cl, s, c): i for i, (cl, s, c) in enumerate(zip(C["clip"], C["system"], C["ctx"]))}
def paired(idx_a, idx_z, col):
    d = C[col][idx_a] - C[col][idx_z]; bs, pt = boot(C["pair"][idx_a], d[:, None], np.ones((len(d), 1))); return pt[0], ci(bs[:, 0]), d
for s in SYS:
    A = [i for i in np.where(diff_sound & test & (C["system"] == s) & (C["ctx"] == "误导") & decoy)[0] if not decoy[key[C["clip"][i], s, "无关"]]]
    H = [i for i in np.where(diff_sound & test & (C["system"] == s) & (C["ctx"] == "帮忙") & (C["result"] == "对"))[0] if C["result"][key[C["clip"][i], s, "无关"]] != "对"]
    for nm, I in (("被带错的", A), ("被纠对的", H)):
        if len(I) < 10: say(f"  {s} {nm}：只有 {len(I)} 条，不算"); continue
        I = np.array(I); Z = np.array([key[C["clip"][i], s, "无关"] for i in I])
        for col, cn in (("r_min", "自报把握（最低的字）"), ("r_mean", "自报把握（平均）"), ("merged", "合在一起的底气")):
            m, c, d = paired(I, Z, col); say(f"  {s:4s} {nm} {len(I)} 条，{cn}：换上下文后变化 {m:+.2f} [{c[0]:+.2f}, {c[1]:+.2f}]，变高的占 {pc((d > 0).mean())}%"); rec("3 同一段声音把握的变化", 系统=s, 哪些=nm, 条数=len(I), 把握=cn, 变化=round(m, 3), 下=round(c[0], 3), 上=round(c[1], 3), 变高占=round(100 * (d > 0).mean(), 1))
def auc(good, bad): return float("nan") if not len(good) or not len(bad) else ((np.searchsorted(np.sort(bad), good, "left") + np.searchsorted(np.sort(bad), good, "right")) / 2).mean() / len(bad)
for s in SYS:
    say(f"  {s:4s} 把握能不能分出对错（AUC，0.5 等于瞎猜）：" + "；".join(f"{c} 自报 {auc(C['r_min'][m & ~wrong], C['r_min'][m & wrong]):.2f} 合并 {auc(C['merged'][m & ~wrong], C['merged'][m & wrong]):.2f}" for c in CTX for m in [diff_sound & test & (C["system"] == s) & (C["ctx"] == c) & found]))

# ---------------------------------------------------------------- 假设二：做还是问
def logit(X, y, w, l2=1.0):
    mu, sd = np.average(X, 0, w), np.sqrt(np.average((X - np.average(X, 0, w)) ** 2, 0, w)) + 1e-6; Z = np.c_[np.ones(len(X)), (X - mu) / sd]; b = np.zeros(Z.shape[1])
    for _ in range(60):
        p = 1 / (1 + np.exp(-Z @ b)); H = (Z * (w * p * (1 - p))[:, None]).T @ Z + l2 * np.diag([0] + [1] * X.shape[1]); s = np.linalg.solve(H, Z.T @ (w * (y - p)) - l2 * np.r_[0, b[1:]] ); b += s
        if np.abs(s).max() < 1e-8: break
    return lambda X: np.c_[np.ones(len(X)), (X - mu) / sd] @ b, dict(zip(["常数", *map(str, range(X.shape[1]))], b.round(3)))
MERGE, SPLIT = ["r_min", "r_mean", "onscreen"], ["a_min", "a_mean", "agree", "sim", "onscreen"]
RATE = [0.1, 0.2, 0.3, 0.5]
def study(system, mix, title, m0=diff_sound, train_ctx=CTX, rates=RATE, primary=False):
    say(f"\n-- {title}：系统“{system}”，三种上下文占比 {mix}")
    W = np.array([mix.get(c, 0) for c in C["ctx"]], float); base = m0 & (C["risk"] == "撤不回") & (C["system"] == system) & np.isin(C["ctx"], CTX) & (W > 0)
    say(f"   找不到名字或没听懂（几种做法都一样要问）：{pc(np.average(~found[base & test], weights=W[base & test]))}%")
    d, t = base & dev & found, base & test & found; X = lambda cols, m: np.stack([C[c][m] for c in cols], 1).astype(float); y = ~wrong
    tr = d & np.isin(C["ctx"], train_ctx); S = {}
    S["只看把握"] = lambda m: C["r_min"][m] + 1e-6 * C["r_mean"][m]
    S["合并（直接相加）"] = lambda m: C["merged"][m]
    f1, b1 = logit(X(MERGE, tr), y[tr].astype(float), W[tr] / W[tr].mean()); S["合并（学出来）"] = lambda m: f1(X(MERGE, m))
    S["分开（规则）"] = lambda m: C["a_min"][m] + 100 * C["agree"][m] + 10 * C["sim"][m]
    f2, b2 = logit(X(SPLIT, tr), y[tr].astype(float), W[tr] / W[tr].mean()); S["分开（学出来）"] = lambda m: f2(X(SPLIT, m))
    say("   学出来的权重 合并", dict(zip(MERGE, list(b1.values())[1:])), "分开", dict(zip(SPLIT, list(b2.values())[1:])))
    wt, wd, pr = W[t], W[d], C["pair"][t]; bad = wrong[t].astype(float)
    say(f"   一律直接做：撤不回来的错事 {pc(np.average(bad, weights=wt))}%（{int(bad.sum())}/{t.sum()} 条）；撤不回的一律先问：0%，但每句都问")
    res = {}
    def cut(s, w, r):              # 问掉把握最低的 r：返回门槛
        o = np.argsort(s, kind="stable"); cw = np.cumsum(w[o]) / w.sum(); return s[o][min(np.searchsorted(cw, r), len(s) - 1)]
    for r in rates:
        for nm, f in S.items():
            th = cut(f(d), wd, r); act = f(t) > th if nm != "分开（规则）" else f(t) > th; res[nm, r] = act
            bs, pt = boot(pr, np.stack([bad * act * wt, ~act * wt], 1), np.stack([wt, wt], 1)); c = ci(bs[:, 0])
            say(f"   目标问 {int(r * 100)}% {nm}：实际问 {pc(pt[1])}%，撤不回来的错事 {pc(pt[0])}% [{pc(c[0])}, {pc(c[1])}]"); rec("4 做还是问", 研究=title, 系统=system, 目标问=r, 做法=nm, 实际问=round(100 * pt[1], 2), 错事=round(100 * pt[0], 2), 下=round(100 * c[0], 2), 上=round(100 * c[1], 2))
        for a, z in (("分开（学出来）", "合并（学出来）"), ("分开（规则）", "合并（直接相加）"), ("分开（学出来）", "只看把握")):
            bs, pt = boot(pr, np.stack([bad * res[a, r] * wt, bad * res[z, r] * wt], 1), np.stack([wt, wt], 1)); q = bs[:, 0] - bs[:, 1]; c = ci(q)
            star = " ←主要比较" if primary and r == 0.2 and a == "分开（学出来）" and z == "合并（学出来）" else ""
            say(f"     {a} − {z}：{pc(pt[0] - pt[1])} [{pc(c[0])}, {pc(c[1])}]{star}"); rec("4 两种做法之差", 研究=title, 系统=system, 目标问=r, 比较=f"{a} − {z}", 差=round(100 * (pt[0] - pt[1]), 2), 下=round(100 * c[0], 2), 上=round(100 * c[1], 2), 主要="是" if star else "")
    # 问的次数正好一样（在算分的数据上直接截）：核对门槛偏差的影响
    for r in rates:
        a, z = (f(t) > cut(f(t), wt, r) for f in (S["分开（学出来）"], S["合并（学出来）"])); bs, pt = boot(pr, np.stack([bad * a * wt, bad * z * wt], 1), np.stack([wt, wt], 1)); c = ci(bs[:, 0] - bs[:, 1])
        say(f"   核对·正好问 {int(r * 100)}%：分开 {pc(pt[0])}% 合并 {pc(pt[1])}%，差 {pc(pt[0] - pt[1])} [{pc(c[0])}, {pc(c[1])}]"); rec("4 正好问同样多", 研究=title, 系统=system, 目标问=r, 分开=round(100 * pt[0], 2), 合并=round(100 * pt[1], 2), 差=round(100 * (pt[0] - pt[1]), 2), 下=round(100 * c[0], 2), 上=round(100 * c[1], 2))
    # 对“撤不回的一律先问”：要把错事压到 1% 以下，最少得问多少
    for nm, f in S.items():
        s = f(d); o = np.argsort(-s, kind="stable"); cum = np.cumsum((wrong[d] * wd)[o]) / wd.sum(); ok = np.where(cum <= 0.01)[0]
        th = s[o][ok[-1]] if len(ok) else np.inf; act = f(t) >= th; bs, pt = boot(pr, np.stack([bad * act * wt, ~act * wt], 1), np.stack([wt, wt], 1)); c = ci(bs[:, 0]); e = ci(bs[:, 1])
        win = c[1] <= 0.01 and pt[1] <= 0.5
        say(f"   压到 1% 以下 {nm}：要问 {pc(pt[1])}% [{pc(e[0])}, {pc(e[1])}]，错事 {pc(pt[0])}% [{pc(c[0])}, {pc(c[1])}] → {'算是省下了一半以上的问话' if win else '没有胜过“一律先问”'}"); rec("5 对一律先问", 研究=title, 系统=system, 做法=nm, 要问=round(100 * pt[1], 2), 错事=round(100 * pt[0], 2), 错事上限=round(100 * c[1], 2), 胜过="是" if win else "否")
    c0 = base & test
    for c in CTX:
        m = t & (C["ctx"] == c)
        if m.any(): say(f"   目标问 20%，{c}：" + "；".join(f"{nm} 问 {pc((~res[nm, 0.2])[C['ctx'][t] == c].mean())}% 错 {pc((bad * res[nm, 0.2])[C['ctx'][t] == c].mean())}%" for nm in S))
E3 = {"无关": 1, "帮忙": 1, "误导": 1}
say("\n== 4. 假设二：问同样多次，撤不回来的错事")
study("紧", E3, "主要", primary=True)
study("松", E3, "次要：松的纠字")
study("热词4", E3, "次要：热词力度 4")
study("紧", {"无关": 35, "帮忙": 60, "误导": 5}, "次要：误导很少见")
study("松", {"无关": 35, "帮忙": 60, "误导": 5}, "次要：松的，误导很少见")
study("松", E3, "次要：学的时候没见过误导", train_ctx=["无关", "帮忙"])
study("紧", E3, "同音的名字", m0=~diff_sound)

say("\n== 5. 不加任何把关、听到就做：撤不回来的口令里，办对 / 办错 / 没办成要再问（读音不同，算分的，三种上下文各占三分之一）")
for s in ["无热词", "不看屏幕", *SYS]:
    m = diff_sound & test & (C["risk"] == "撤不回") & (C["system"] == s) & np.isin(C["ctx"], ["没有", *CTX]); bs, pt = boot(C["pair"][m], np.stack([(C["result"] == "对")[m], wrong[m], (~found)[m]], 1).astype(float), np.ones((m.sum(), 3)))
    say(f"  {s}：" + " / ".join(f"{pc(pt[i])}% [{pc(ci(bs[:, i])[0])}, {pc(ci(bs[:, i])[1])}]" for i in range(3))); rec("5 听到就做", 系统=s, 对=round(100 * pt[0], 2), 错事=round(100 * pt[1], 2), 要再问=round(100 * pt[2], 2))

say("\n== 6. 稳不稳：换嗓音、噪声、难度，误导多出来的认错（百分点）")
for s in ("热词2", "紧", "松"):
    for col in ("voice", "noise", "level", "kind", "risk"):
        for v in np.unique(C[col]):
            a, z, d, c, p = gap(test & (diff_sound if col != "level" else True) & (C["system"] == s) & (C[col] == v), decoy); say(f"  {s} {v}：{pc(d)} [{pc(c[0])}, {pc(c[1])}]"); rec("6 分组", 系统=s, 组=v, 差=round(100 * d, 2), 下=round(100 * c[0], 2), 上=round(100 * c[1], 2))
q = {i: 0 for i in np.unique(C["pair"])}
for i in np.where((C["system"] == "无热词") & (C["noise"] == "静") & (C["result"] == "对"))[0]: q[C["pair"][i]] += 1
bad_pairs = [p for p, n in q.items() if n == 0]; keep = ~np.isin(C["pair"], bad_pairs)
for s in SYS:
    a, z, d, c, p = gap(test & diff_sound & keep & (C["system"] == s), decoy); say(f"  去掉安静时也从没听对过的 {len(bad_pairs)} 对后，{s}：{pc(d)} [{pc(c[0])}, {pc(c[1])}]")
(OUT / "汇总.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
cols = list(dict.fromkeys(k for r in tab for k in r))
with open(OUT / "汇总表.csv", "w", newline="", encoding="utf-8-sig") as g:
    w = csv.DictWriter(g, cols); w.writeheader(); w.writerows(tab)
