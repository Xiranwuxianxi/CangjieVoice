"""事后探索：独立核对提出来要补的分析。全部是看过部分结果以后才定的，不能当成预先写定的检验。用法：07_补充分析.py [逐条.csv] [输出.txt]"""
import csv, json, sys
from pathlib import Path
import numpy as np
HERE = Path(__file__).resolve().parent
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "结果/逐条.csv"; DST = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "结果/补充分析.txt"
rows = list(csv.DictReader(open(SRC, encoding="utf-8-sig"))); C = {k: np.array([r[k] for r in rows]) for k in rows[0]}
for k in ("r_min", "r_mean", "a_min", "a_mean", "sim", "onscreen", "agree"): C[k] = C[k].astype(float)
C["pair"] = C["pair"].astype(int); B, CTX, SYS = 4000, ["无关", "帮忙", "误导"], ["热词1", "热词2", "热词3", "热词4", "紧", "松"]
DS, TE, IRR = C["level"] != "0同音", C["split"] == "test", C["risk"] == "撤不回"; DV = ~TE
OK, LIKE, ELSE = (C["result"] == x for x in ("对", "错成像的", "错成别的")); WR, FD = LIKE | ELSE, OK | LIKE | ELSE
IX = {k: i for i, k in enumerate(zip(C["clip"], C["system"], C["ctx"]))}; at = lambda I, s, c: np.array([IX[C["clip"][i], s, c] for i in I], int)
L = []
def out(s=""): print(s); L.append(s)
pc = lambda x: f"{100 * x:.1f}"; iv = lambda d: "[" + ", ".join(pc(v) for v in np.percentile(d, [2.5, 97.5])) + "]"
def ratio(pair, *nums, w=None, seed=1):
    """按名字对整组重抽。返回 (点估计, 重抽值)，每个分子一组。"""
    w = np.ones(len(pair)) if w is None else w; u, ix = np.unique(pair, return_inverse=True); D = np.bincount(ix, w)
    pick = np.random.default_rng(seed).integers(len(u), size=(B, len(u))); den = D[pick].sum(1); r = []
    for n in nums: N = np.bincount(ix, n * w); r.append((N.sum() / D.sum(), N[pick].sum(1) / den))
    return r
def gap(m, hit):
    I = np.where(m & (C["ctx"] == "误导"))[0]; Z = at(I, C["system"][I[0]], "无关"); a, z = hit[I].astype(float), hit[Z].astype(float)
    p, b = ratio(C["pair"][I], a - z)[0]; return z.mean(), a.mean(), p, b, len(I)
def logit(X, y, w):
    mu, sd = np.average(X, 0, w), np.sqrt(np.average((X - np.average(X, 0, w)) ** 2, 0, w)) + 1e-6; Z = np.c_[np.ones(len(X)), (X - mu) / sd]; b = np.zeros(Z.shape[1]); w = w / w.mean(); P = np.diag([0.] + [1.] * X.shape[1])
    for _ in range(60):
        p = 1 / (1 + np.exp(-Z @ b)); s = np.linalg.solve((Z * (w * p * (1 - p))[:, None]).T @ Z + P, Z.T @ (w * (y - p)) - P @ b); b += s
        if np.abs(s).max() < 1e-8: break
    return lambda X: np.c_[np.ones(len(X)), (X - mu) / sd] @ b
def cut(s, w, r): o = np.argsort(s, kind="stable"); return s[o][min(np.searchsorted(np.cumsum(w[o]) / w.sum(), r), len(s) - 1)]
FE = {"合并": ["r_min", "r_mean", "onscreen"], "合并+agree": ["r_min", "r_mean", "onscreen", "agree"], "合并+agree+sim": ["r_min", "r_mean", "onscreen", "agree", "sim"],
      "分开": ["a_min", "a_mean", "agree", "sim", "onscreen"], "分开去掉agree": ["a_min", "a_mean", "sim", "onscreen"], "分开去掉agree和sim": ["a_min", "a_mean", "onscreen"], "只有agree": ["agree"]}
def h2(system, title, extra=True, names=FE, rate=.2, bad=WR, fnd=FD, mix=None):
    W = np.array([(mix or {c: 1 for c in CTX}).get(c, 0) for c in C["ctx"]], float); base = DS & IRR & (C["system"] == system) & np.isin(C["ctx"], CTX) & fnd & extra; d, t = base & DV, base & TE
    X = lambda n, m: np.stack([C[c][m] for c in FE[n]], 1); e = bad[t].astype(float); y = (~bad[d]).astype(float); wd, wt = W[d], W[t]; pr = C["pair"][t]
    out(f"  {title}：调门槛 {d.sum()} 条，算分 {t.sum()} 条（{len(np.unique(pr))} 对），不把关时错 {pc(np.average(e, weights=wt))}%")
    A, E = {}, {}
    for n in names: g = logit(X(n, d), y, wd); sd, st = g(X(n, d)), g(X(n, t)); A[n] = st > cut(sd, wd, rate); E[n] = st > cut(st, wt, rate)
    for n in names:
        r = ratio(pr, e * A[n], (~A[n]).astype(float), e * E[n], (~E[n]).astype(float), e * (A[n] * 1. - A["合并"]), e * (E[n] * 1. - E["合并"]), w=wt)
        out(f"    {n:10s} 门槛照计划：问 {pc(r[1][0])}% 错 {pc(r[0][0])}%" + ("" if n == "合并" else f"（减合并 {pc(r[4][0])} {iv(r[4][1])}）") + f"；正好问 {pc(rate)}%：实际 {pc(r[3][0])}% 错 {pc(r[2][0])}%" + ("" if n == "合并" else f"（减合并 {pc(r[5][0])} {iv(r[5][1])}）"))
    a = ratio(pr, e * (E["分开"] * 1. - E["合并+agree"]), w=wt)[0] if "合并+agree" in names else None
    if a: out(f"    正好问同样多：分开 − 合并+agree = {pc(a[0])} {iv(a[1])}")
    return d, t, W

out("事后探索（不是预先写定的检验；这些做法是看过部分结果、听过独立核对的意见以后才定的）")
out(f"数据：{len(np.unique(C['clip']))} 段声音；算分用的读音不同的名字 {len(np.unique(C['pair'][DS & TE]))} 对。区间都是按名字对重抽 {B} 次的 95%。全是合成声音。")
out("\n一、猜想二拆开看：好处从哪来")
for s in ("紧", "松", "热词2", "热词4"): h2(s, f"系统{s}")
h2("紧", "系统紧，问 30%", rate=.3)
h2("紧", "系统紧，误导只占 5%", mix={"无关": 35, "帮忙": 60, "误导": 5})
out("  调门槛那批名字也重抽（门槛和权重每次重新学，500 次）：")
base = DS & IRR & (C["system"] == "紧") & np.isin(C["ctx"], CTX) & FD; d, t = np.where(base & DV)[0], np.where(base & TE)[0]; g = np.random.default_rng(5); ud, ut = np.unique(C["pair"][d]), np.unique(C["pair"][t]); gd, gt = {p: d[C["pair"][d] == p] for p in ud}, {p: t[C["pair"][t] == p] for p in ut}; D2 = {k: [] for k in ("分开 − 合并", "合并+agree − 合并", "分开 − 合并+agree")}
for _ in range(500):
    di = np.concatenate([gd[p] for p in g.choice(ud, len(ud))]); ti = np.concatenate([gt[p] for p in g.choice(ut, len(ut))]); er = {}
    for n in ("合并", "合并+agree", "分开"):
        X = lambda I: np.stack([C[c][I] for c in FE[n]], 1); m = logit(X(di), (~WR[di]).astype(float), np.ones(len(di))); er[n] = (WR[ti] & (m(X(ti)) > cut(m(X(di)), np.ones(len(di)), .2))).mean()
    for k in D2: a, b = k.split(" − "); D2[k].append(er[a] - er[b])
for k, v in D2.items(): out(f"    {k}：中位 {pc(np.median(v))} {iv(v)}")

out("\n二、“错成别的”两种算法（计划里的话照字面读是不会动手；05 当成动手而且错了）")
for s in ("紧", "松"):
    m = DS & TE & IRR & (C["system"] == s) & np.isin(C["ctx"], CTX); out(f"  系统{s}：撤不回的 {m.sum()} 条里，错成像的 {LIKE[m].sum()} 条，错成别的 {ELSE[m].sum()} 条")
    h2(s, f"系统{s}，算动手而且错（05 的做法）", names=["合并", "分开"]); h2(s, f"系统{s}，算没动手、要再问", names=["合并", "分开"], bad=LIKE, fnd=OK | LIKE)

out("\n三、误导时新认错的，是谁改错的（读音不同，算分的；新认错 = 无关上下文下没认成那个名字）")
for s in ("紧", "松"):
    I = np.where(DS & TE & (C["system"] == s) & (C["ctx"] == "误导") & LIKE)[0]; I = I[~LIKE[at(I, s, "无关")]]; H = at(I, "热词2", "误导"); w, o = LIKE[H], OK[H]
    p = ratio(C["pair"][I], o.astype(float))[0]; out(f"  系统{s}：新认错 {len(I)} 条；识别器自己就写成了那个名字 {w.sum()} 条；识别器写的是对的、规则改错 {o.sum()} 条（{pc(p[0])}% {iv(p[1])}）；识别器写成别的字、规则再改过去 {(~w & ~o).sum()} 条")
m0 = DS & TE & (C["ctx"] == "帮忙")
for s in ("紧", "松"):
    I = np.where(DS & TE & (C["system"] == s) & (C["ctx"] == "帮忙") & OK)[0]; H = at(I, "热词2", "帮忙"); out(f"  系统{s}（对照，帮忙的上下文）：规则把识别器没写对的改对了 {(~OK[H]).sum()} 条；把写对的改坏了 {(OK[at(np.where(m0 & (C['system'] == s))[0], '热词2', '帮忙')] & ~OK[np.where(m0 & (C['system'] == s))[0]]).sum()} 条")

for s in ("紧", "松"):
    t = np.percentile(C["r_min"][DS & DV & (C["system"] == s) & (C["ctx"] == "无关") & OK], 10); I = np.where(DS & TE & (C["system"] == s) & (C["ctx"] == "误导") & LIKE & (C["r_min"] >= t))[0]; H = at(I, "热词2", "误导"); out(f"  系统{s}，“有把握地认错”的 {len(I)} 条里：识别器自己写成那个名字 {LIKE[H].sum()} 条，识别器写的是对的、规则改错 {OK[H].sum()} 条，其余 {(~LIKE[H] & ~OK[H]).sum()} 条")

out("\n四、把握下降的对照：同一段声音，无关 → 有热词，名字里最低那个字的把握（只用识别器原样输出的系统）")
def chg(I, Z): p, b = ratio(C["pair"][I], C["r_min"][I] - C["r_min"][Z])[0]; return f"{p:+.2f} [{np.percentile(b, 2.5):+.2f}, {np.percentile(b, 97.5):+.2f}]（{len(I)} 条）", p, b
for s in SYS[:4]:
    m = DS & TE & (C["system"] == s); I = np.where(m & (C["ctx"] == "误导") & LIKE)[0]; Z = at(I, s, "无关"); k = OK[Z]; J = np.where(m & (C["ctx"] == "帮忙") & OK)[0]; Y = at(J, s, "无关"); q = OK[Y] & (C["text"][J] == C["text"][Y])
    a, b = chg(I[k], Z[k]), chg(J[q], Y[q]); K = np.where(m & (C["ctx"] == "帮忙") & OK)[0]; V = at(K, s, "无关"); v = ~OK[V]; c = chg(K[v], V[v])
    out(f"  {s}：本来对、被带错 {a[0]}；本来就对、字没变、只是名字成了热词 {b[0]}；本来不对、被纠对 {c[0]}")
    X = np.r_[I[k], J[q]]; v = C["r_min"][X] - np.r_[C["r_min"][Z[k]], C["r_min"][Y[q]]]; g1 = np.r_[np.ones(k.sum()), np.zeros(q.sum())]; u, ix = np.unique(C["pair"][X], return_inverse=True); S = [np.bincount(ix, a) for a in (v * g1, g1, v * (1 - g1), 1 - g1)]; pk = np.random.default_rng(1).integers(len(u), size=(B, len(u))); T = [a[pk].sum(1) for a in S]; dd = T[0] / np.maximum(T[1], 1) - T[2] / np.maximum(T[3], 1)
    near = np.abs(v[g1 == 0] + int(s[-1])) < .05; out(f"      被带错比对照多降 {S[0].sum() / S[1].sum() - S[2].sum() / S[3].sum():+.2f} [{np.percentile(dd, 2.5):+.2f}, {np.percentile(dd, 97.5):+.2f}]（两边不是同一批声音）；对照里正好降了一个加分（±0.05）的只占 {pc(near.mean())}%，一点没变的 {pc((np.abs(v[g1 == 0]) < .02).mean())}%")

out("\n五、按名字对的类型分开")
for s in SYS:
    for lv in np.unique(C["level"]): z, a, p, b, n = gap(TE & (C["system"] == s) & (C["level"] == lv), LIKE); out(f"  1甲 {s} {lv}：{pc(z)}% → {pc(a)}%，差 {pc(p)} {iv(b)}（{n} 段）")
out("  规则拿到一字不差的文字，会不会自己改错（误导的上下文，每个字把握都给 −0.05，全部 572 句）：")
try:
    sys.path.insert(0, str(HERE)); from 公用 import HERE as _; import asr_context, asr_homophone, asr_names, asr_sound, heard, re
    PY, homo = heard.pinyin(), asr_homophone.Homophones(); homo.load(); cnt = {}
    for q in json.load(open(HERE / "考题/考题.json", encoding="utf-8"))["items"]:
        for c in CTX:
            w, x = tuple(q["ctx"][c]), q["text"]; homo.set_names((*w, *asr_names.COMMON_ZH)); s1 = asr_context.settle(x, [(a, -.05) for a in x], w, PY); s2 = asr_names.digits(homo.fix(asr_sound.fix(asr_names.fix_names(asr_names.fix_commands(s1)), asr_names.COMMON_NAMES, leave=w)))
            s3 = heard.apply(s2, {a: a for a in w if re.fullmatch(r"[\u4e00-\u9fff]{3,12}", a)}, PY, heard.common_word, least=1.0); v = cnt.setdefault((c, q["level"]), [0, 0, 0, 0, 0]); full = q["tpl"].format(q["decoy"]); v[0] += 1; v[1] += s1 == full; v[2] += s1 != full and s2 == full; v[3] += full not in (s1, s2) and s3 == full; v[4] += s3 != x
    for (c, lv), v in sorted(cnt.items()):
        if c != "帮忙" or v[4]: out(f"    {c} {lv}：{v[0]} 句，改过的 {v[4]}；改成像的那个：没听准就换那步 {v[1]}，同音字纠正那步 {v[2]}，屏幕名字那步 {v[3]}")
except ImportError as e: out(f"    没跑成：{e}")

out("\n六、按嗓音分开，以及不带 matcha")
V = {"matcha": ["matcha"], "Tingting": ["Tingting"], "Meijia": ["Meijia"], "不带 matcha": ["Tingting", "Meijia"], "三个都带": ["matcha", "Tingting", "Meijia"]}
for v, ls in V.items():
    x = np.isin(C["voice"], ls); m = x & DS & TE & (C["system"] == "无热词"); out(f"  {v} 无热词认对：" + "，".join(f"{n} {pc(OK[m & (C['noise'] == n)].mean())}%" for n in ("静", "5分贝", "0分贝")))
    for s in SYS: z, a, p, b, n = gap(x & DS & TE & (C["system"] == s), LIKE); out(f"    1甲 {s}：{pc(z)}% → {pc(a)}%，差 {pc(p)} {iv(b)}（{n} 段）")
for v in ("matcha", "不带 matcha"): h2("紧", f"猜想二，系统紧，{v}", extra=np.isin(C["voice"], V[v]), names=["合并", "合并+agree", "分开", "分开去掉agree和sim"])

out("\n七、“有把握”那条线也重抽（调门槛的名字对和算分的名字对各自重抽 2000 次）")
g = np.random.default_rng(11)
for sc, nm in (("r_min", "自报把握"),):
    for s in SYS:
        I = np.where(DS & TE & (C["system"] == s) & (C["ctx"] == "误导"))[0]; Z = at(I, s, "无关"); dv = np.where(DS & DV & (C["system"] == s) & (C["ctx"] == "无关") & OK)[0]; G = [C[sc][dv[C["pair"][dv] == p]] for p in np.unique(C["pair"][dv])]
        u, ix = np.unique(C["pair"][I], return_inverse=True); n = np.bincount(ix); t0 = np.percentile(C[sc][dv], 10); f = lambda t: np.bincount(ix, (LIKE[I] & (C[sc][I] >= t)) * 1. - (LIKE[Z] & (C[sc][Z] >= t)) * 1.); r, ts = [], []
        for _ in range(2000): t = np.percentile(np.concatenate([G[j] for j in g.integers(len(G), size=len(G))]), 10); k = g.integers(len(u), size=len(u)); r.append(f(t)[k].sum() / n[k].sum()); ts.append(t)
        out(f"  {nm} {s}：线 {t0:.2f}（重抽 {np.percentile(ts, 2.5):.2f} 到 {np.percentile(ts, 97.5):.2f}），有把握地认错多出 {pc(f(t0).sum() / n.sum())} {iv(r)}")

out("\n八、连“没有可用的名字”一起算，总共要问多少（撤不回的，读音不同，算分的，三种上下文各三分之一）")
for s in ("紧", "松"):
    a = DS & IRR & (C["system"] == s) & np.isin(C["ctx"], CTX); m, d = a & TE, a & DV & FD; F = FD[m]; o = [f"没有可用的名字 {pc((~F).mean())}%；不把关：错 {pc(WR[m].mean())}%"]
    for n in ("合并", "合并+agree", "分开"): X = lambda M: np.stack([C[c][M] for c in FE[n]], 1); q = logit(X(d), (~WR[d]).astype(float), np.ones(d.sum())); act = (q(X(m)) > cut(q(X(d)), np.ones(d.sum()), .2)) & F; r = ratio(C["pair"][m], 1. - act, WR[m] * act * 1.); o.append(f"{n}（剩下的问 20%）：总共问 {pc(r[0][0])}% {iv(r[0][1])}，错 {pc(r[1][0])}% {iv(r[1][1])}")
    out(f"  系统{s}（{m.sum()} 条）：" + "；".join(o) + "；撤不回的一律先问：总共问 100%，错 0%")
for s in ("无热词", "不看屏幕"):
    m = DS & TE & IRR & (C["system"] == s); r = ratio(C["pair"][m], (~FD[m]) * 1., WR[m] * 1.); out(f"  对照 {s}、听到就做（{m.sum()} 条）：要问 {pc(r[0][0])}% {iv(r[0][1])}，错 {pc(r[1][0])}% {iv(r[1][1])}")
out("  跟“干脆不看屏幕”比，总共问得一样多时（撤不回的，办对 / 办错 / 总共问，%；不看屏幕这边只按自报把握从低到高多问几句，凑到同样多）：")
for mix in ({"无关": 1, "帮忙": 1, "误导": 1}, {"无关": 35, "帮忙": 60, "误导": 5}):
    W = np.array([mix.get(c, 1) for c in C["ctx"]], float); a = DS & IRR & (C["system"] == "紧") & np.isin(C["ctx"], CTX); m, d = a & TE, a & DV & FD; y = DS & TE & IRR & (C["system"] == "不看屏幕"); out(f"    误导占 {100 * mix['误导'] / sum(mix.values()):.0f}%：")
    for n in ("合并+agree", "分开"):
        X = lambda M: np.stack([C[c][M] for c in FE[n]], 1); q = logit(X(d), (~WR[d]).astype(float), W[d]); act = (q(X(m)) > cut(q(X(d)), W[d], .2)) & FD[m]; r = ratio(C["pair"][m], OK[m] * act * 1., WR[m] * act * 1., 1. - act, w=W[m]); ask = r[2][0]
        sc = np.where(FD[y], C["r_min"][y] + 1e-6 * C["r_mean"][y], -99.); o = np.argsort(sc, kind="stable"); act2 = np.ones(y.sum(), bool); act2[o[:int(round(max(ask, (~FD[y]).mean()) * y.sum()))]] = False; act2 &= FD[y]; r2 = ratio(C["pair"][y], OK[y] * act2 * 1., WR[y] * act2 * 1., 1. - act2)
        out(f"      紧 + {n}：" + " / ".join(f"{pc(p)} {iv(b)}" for p, b in r)); out(f"      不看屏幕，问同样多：" + " / ".join(f"{pc(p)} {iv(b)}" for p, b in r2) + f"；办错之差 {pc(r[1][0] - r2[1][0])} {iv(r[1][1] - r2[1][1])}，办对之差 {pc(r[0][0] - r2[0][0])} {iv(r[0][1] - r2[0][1])}")
out("  不把关、听到就做时，按误导占多少来看（撤不回的，办对 / 办错 / 要再问，%）：")
for mix in ({"无关": 1, "帮忙": 1, "误导": 1}, {"无关": 35, "帮忙": 60, "误导": 5}, {"无关": 40, "帮忙": 60, "误导": 0}):
    for s in ("不看屏幕", *SYS):
        m = DS & TE & IRR & (C["system"] == s) & np.isin(C["ctx"], ["没有", *CTX]); w = np.array([{**mix, "没有": 1}[c] for c in C["ctx"][m]], float); r = ratio(C["pair"][m], OK[m] * 1., WR[m] * 1., (~FD[m]) * 1., w=w); out(f"    误导占 {100 * mix['误导'] / sum(mix.values()):.0f}% {s}：" + " / ".join(f"{pc(a)} {iv(b)}" for a, b in r))
DST.write_text("\n".join(L) + "\n", encoding="utf-8")
