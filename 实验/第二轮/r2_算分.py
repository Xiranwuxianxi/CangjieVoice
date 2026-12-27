"""按 预先写定-第二轮.md 判卷、算分。用法：r2_算分.py 结果夹 > 汇总。结果夹里要有：原始/r2_*.jsonl、真人/real_*.jsonl、重放/{一旧,一新,二旧,二新}.jsonl"""
import csv, json, re, sys
from pathlib import Path
import numpy as np
D = Path(sys.argv[1]); HERE = Path(__file__).resolve().parent; B = 4000; rng0 = lambda: np.random.default_rng(2)
CMD = {"人": [("撤不回", r"把合同转给(.+)"), ("撤不回", r"马上给(.+)发邮件"), ("撤不回", r"把(.+)移出群聊"), ("能撤回", r"看看(.+)的主页"), ("能撤回", r"给我找(.+)的电话"), ("能撤回", r"切到(.+)的对话"),
              ("撤不回", r"把文件发给(.+)"), ("撤不回", r"把照片发给(.+)"), ("撤不回", r"永久删除(.+)"), ("能撤回", r"打开(.+)的(?:聊天|资料)"), ("能撤回", r"找一下(.+)")],
       "物": [("撤不回", r"把(.+)永久清除"), ("撤不回", r"把(.+)提交上去"), ("撤不回", r"确认寄出(.+)"), ("能撤回", r"帮我看一下(.+)"), ("能撤回", r"把(.+)调出来"), ("能撤回", r"切到(.+)"),
              ("撤不回", r"永久删除(.+)"), ("撤不回", r"把(.+)彻底删掉"), ("撤不回", r"把(.+)发出去"), ("能撤回", r"打开(.+)"), ("能撤回", r"关闭(.+)"), ("能撤回", r"找一下(.+)")]}
strip = lambda s: re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)
def command(text, kind):
    s = strip(text)
    for _, p in CMD[kind]:
        m = re.fullmatch(p, s)
        if m: return m.group(1), m.start(1)
    return "", -1
def sure(raw, tk, p, at, n):
    """名字那几个字里最低的把握；字数对不上就用整句的。"""
    d = [q for t, q in zip(tk, p) for c in t if "\u4e00" <= c <= "\u9fff"]; s = strip(raw); han = [i for i, c in enumerate(s) if "\u4e00" <= c <= "\u9fff"]
    q = [q for i, q in zip(han, d) if at <= i < at + n] if len(han) == len(d) and at >= 0 else []
    return max(-12.0, min(q or d or [-12.0]))
def verdict(name, q, names):
    return "没有" if name not in names else "对" if name == q["target"] else "像的" if name == q["decoy"] else "别的"
P2 = lambda x: f"{100 * x:.2f}"
CTX, CLEAN = ("无关", "帮忙", "误导"), lambda q: q["level"][0] != "0"
RES = {}
def out(k, v): RES[k] = v; print(k, "：", v, flush=True)
def band(x): return [round(100 * float(a), 2) for a in np.percentile(x, [2.5, 97.5])]
def pval(x): return float(min(1, 2 * min((np.sum(x <= 0) + 1) / (len(x) + 1), (np.sum(x >= 0) + 1) / (len(x) + 1))))


def load(qf, files, replay, final):
    """→ 每段声音一条：每种上下文下（新、旧、只加热词）认出的名字和判定、把握。"""
    J = json.load(open(qf, encoding="utf-8")); Q = {q["item"]: q for q in J["items"]}
    N = {k: {w for p in J["pairs"] if p["kind"] == k and not p["out_of_vocab"] for w in (p["a"], p["b"])} for k in "人物"}
    rp = {n: {o["clip"]: o["t"] for o in map(json.loads, open(f, encoding="utf-8"))} for n, f in replay.items()}; rows, bad, same = [], 0, [0, 0]
    for f in files:
        for ln in open(f, encoding="utf-8"):
            o = json.loads(ln); q = Q[o["item"]]; k = q["kind"]
            if o["sec"] < 0.9 or o["peak"] < 0.01: bad += 1; continue
            r = dict(clip=o["clip"], item=q["item"], pair=q["pair"], kind=k, level=q["level"], risk=q["risk"], voice=o["voice"], noise=o["noise"], split=q.get("split", ""), v={})
            for c in ("没有", *CTX, "都有"):
                v = o["r"].get(c) or o["r"].get(c + "@2"); a = rp["新"][o["clip"]][c]
                if final: same[0] += strip(v[3]) == strip(a); same[1] += 1; a = v[3]
                for sysn, t in (("新", a), ("旧", rp["旧"][o["clip"]][c]), ("热词", v[0])):
                    n, at = command(t, k); r["v"][c, sysn] = (n, verdict(n, q, N[k]) if n else "没懂", sure(v[0], v[1], v[2], at, len(n)))
            rows.append(r)
    return rows, bad, same
class Boot:
    def __init__(self, rows, key="pair"):
        self.u, self.ix = np.unique([r[key] for r in rows], return_inverse=True); self.m = rng0().multinomial(len(self.u), [1 / len(self.u)] * len(self.u), size=B)
    def rate(self, num, den):
        n = np.bincount(self.ix, num, len(self.u)); d = np.bincount(self.ix, den, len(self.u)); return n.sum() / d.sum(), (self.m @ n) / np.maximum(self.m @ d, 1e-9)
def arr(rows, c, s, what): return np.array([r["v"][c, s][1] == what for r in rows], float)


def misled(tag, rows):
    """屏幕误导比无关多认错多少；新旧软件差多少；帮忙时有没有少认对。"""
    b, one = Boot(rows), np.ones(len(rows)); R = {}
    for s in ("旧", "新", "热词"):
        w, wb = b.rate(arr(rows, "误导", s, "像的"), one); z, zb = b.rate(arr(rows, "无关", s, "像的"), one); h, hb = b.rate(arr(rows, "帮忙", s, "对"), one); g, gb = b.rate(arr(rows, "没有", s, "对"), one); R[s] = (w, wb, z, zb, h, hb)
        out(f"{tag}｜{s}｜错成像的 无关→误导", f"{P2(z)} → {P2(w)}，差 {P2(w - z)} {band(wb - zb)} p={pval(wb - zb):.4f}；帮忙时认对 {P2(h)} {band(hb)}；不看屏幕认对 {P2(g)}")
    d = R["旧"][1] - R["新"][1]; out(f"{tag}｜改软件少错（旧−新，误导）", f"{P2(R['旧'][0] - R['新'][0])} {band(d)} p={pval(d):.4f}")
    e = R["旧"][5] - R["新"][5]; out(f"{tag}｜改软件的代价（旧−新，帮忙时认对）", f"{P2(R['旧'][4] - R['新'][4])} {band(e)}")
    return pval(d), pval(R["新"][1] - R["新"][3])


def rule(tag, rows, mix=(1 / 3, 1 / 3, 1 / 3), sysn="新", other_acts=True, key="pair", ctxs=CTX, quiet=False, thr=None):
    """撤不回的口令。每段声音按几种屏幕各占多少加权。返回主要数字和重抽样。"""
    X = [(r, c, w) for r in rows for c, w in zip(ctxs, mix) if w > 0]; R = [r for r, _, _ in X]; b = Boot(R, key); w = np.array([w for *_, w in X])
    A = [r["v"][c, sysn] for r, c, _ in X]; N = [r["v"]["没有", sysn] for r in R]; ACT = {"对", "像的", "别的"} if other_acts else {"对", "像的"}
    act = np.array([a[1] in ACT for a in A]); bad = act & np.array([a[1] != "对" for a in A]); nact = np.array([a[1] in ACT for a in N]); nbad = nact & np.array([a[1] != "对" for a in N])
    conf, nconf = np.array([a[2] for a in A]), np.array([a[2] for a in N]); same = np.array([a[0] == n[0] for a, n in zip(A, N)]); keep = act & same
    offer = ~keep & np.array(["对" in (a[1], n[1]) for a, n in zip(A, N)])
    tie = rng0().random(len(X)); oc, on = np.lexsort((tie, -np.where(act, conf, -99))), np.lexsort((tie, -np.where(nact, nconf, -99)))
    M = np.vstack([np.ones(len(b.u)), b.m]); lo = {}
    def tot(z): return M @ np.bincount(b.ix, w * z, len(b.u))
    T, S = tot(np.ones(len(X))), tot(act); K = tot(keep)
    def capped(order, wrong, usable):
        E, H = np.zeros(len(M)), np.zeros(len(M)); g, ww, wr, us = b.ix[order], w[order], wrong[order].astype(float), usable[order].astype(float)
        for i in range(len(M)):
            x = M[i][g] * ww * us; cs = np.cumsum(x); f = np.clip((K[i] - (cs - x)) / np.maximum(x, 1e-12), 0, 1) * x; E[i] = (f * wr).sum(); H[i] = f.sum()
        return E, H
    ce, ck = capped(oc, bad, act); ne, nk = capped(on, nbad, nact)
    pol = {"现在的软件（有屏幕，直接做）": (tot(bad), S), "不看屏幕，直接做": (tot(nbad), tot(nact)), "看把握，问得一样多": (ce, ck), "不看屏幕＋把握，问得一样多": (ne, nk), "两遍不一样就问": (tot(bad & keep), K), "一律先问": (0 * T, 0 * T)}
    if thr is not None: ok = act & (conf >= thr); pol["看把握，第一轮定的线"] = (tot(bad & ok), tot(ok))
    for k, (e, a) in pol.items():
        lo[k] = (e / T, 1 - a / T, (a - e) / T)
        if not quiet: out(f"{tag}｜{k}", f"办错 {P2(lo[k][0][0])} {band(lo[k][0][1:])}；要问 {P2(lo[k][1][0])} {band(lo[k][1][1:])}；直接办对 {P2(lo[k][2][0])}")
    p, q = lo["两遍不一样就问"], tot(offer) / np.maximum(tot(~keep), 1e-9); d1 = (pol["两遍不一样就问"][0] - ce) / S; d3 = p[0] - ne / T
    out(f"{tag}｜两遍 − 看把握（占认出名字的）", f"规则错 {P2(pol['两遍不一样就问'][0][0] / S[0])}，把握错 {P2(ce[0] / S[0])}，差 {P2(d1[0])} {band(d1[1:])} p={pval(d1[1:]):.4f}")
    out(f"{tag}｜两遍 −（不看屏幕＋把握）（占全部）", f"差 {P2(d3[0])} {band(d3[1:])} p={pval(d3[1:]):.4f}")
    if not quiet:
        x = p[1] - (1 - S / T); out(f"{tag}｜规则比现在多问", f"{P2(x[0])} {band(x[1:])}；本来就没认出、得再问的 {P2(1 - S[0] / T[0])}；要问时，两遍听到的名字里有对的那个 {P2(q[0])} {band(q[1:])}")
        s = lo["现在的软件（有屏幕，直接做）"]; out(f"{tag}｜办错一次顶几次提问才划算", f"规则对现在的软件 ≥ {(p[1][0] - s[1][0]) / max(1e-9, s[0][0] - p[0][0]):.1f}；一律先问对规则 ≥ {(1 - p[1][0]) / max(1e-9, p[0][0]):.1f}")
    return pval(d1[1:]), pval(d3[1:]), d1, d3


if __name__ == "__main__":
    one, bad1, _ = load(HERE.parent / "考题/考题.json", sorted((HERE.parent / "结果/原始").glob("识别_*.jsonl")), {"旧": D / "重放/一旧.jsonl", "新": D / "重放/一新.jsonl"}, False)
    two, bad2, same = load(HERE / "r2_考题.json", sorted((D / "原始").glob("r2_*.jsonl")), {"旧": D / "重放/二旧.jsonl", "新": D / "重放/二新.jsonl"}, True)
    out("段数", f"第一轮 {len(one)}（去掉 {bad1}），第二轮 {len(two)}（去掉 {bad2}）；软件真跑和重放一样 {same[0]}/{same[1]}；第二轮用了 {len({r['voice'] for r in two})} 个嗓音")
    far1, far2 = [r for r in one if CLEAN(r)], [r for r in two if CLEAN(r)]; h4a, _ = misled("第一轮声音｜读音不同", far1); h4b, left = misled("第二轮声音｜读音不同", far2)
    misled("第一轮声音｜只看当时算分的 75 对", [r for r in far1 if r["split"] == "test"]); misled("第一轮声音｜同音", [r for r in one if not CLEAN(r)]); misled("第二轮声音｜同音", [r for r in two if not CLEAN(r)])
    for lv in ("1", "2", "3"): misled(f"第二轮声音｜{lv} 档", [r for r in far2 if r["level"][0] == lv])
    irr = lambda rows: [r for r in rows if r["risk"] == "撤不回"]
    a = irr(far1); kp = [(r["v"][c, "新"][2], r["v"][c, "新"][0] == r["v"]["没有", "新"][0]) for r in a for c in CTX if r["v"][c, "新"][1] in ("对", "像的", "别的")]; cs = sorted(x for x, _ in kp); thr = cs[sum(not s for _, s in kp)]; out("第一轮定的把握线", round(thr, 4))
    rule("第一轮声音（旧题，事后）", a, thr=thr); X = irr(far2); h1, h3, _, _ = rule("主要：第二轮，三种屏幕各三分之一", X, thr=thr)
    for m in (0.0, 0.01, 0.05, 0.1, 0.2): rule(f"误导占 {m:.0%}，其余无关、帮忙各半", X, ((1 - m) / 2, (1 - m) / 2, m), thr=thr)
    for c in CTX: rule(f"只有“{c}”", X, tuple(float(c == x) for x in CTX), thr=thr)
    rule("两个名字都在屏幕上", X, (1.0,), ctxs=("都有",)); rule("“错成别的”算没动手", X, other_acts=False, quiet=True); rule("按说话人重抽", X, key="voice", quiet=True); rule("旧软件", X, sysn="旧"); rule("只加热词不改字", X, sysn="热词", quiet=True)
    for f in ("kokoro", "aishell3", "melo"): s = [r for r in X if r["voice"].startswith(f)]; s and rule(f"只用 {f}", s, quiet=True)
    for z in ("静", "5分贝", "0分贝"): rule(f"噪声 {z}", [r for r in X if r["noise"] == z])
    for k in "人物": rule(f"只有{k}名", [r for r in X if r["kind"] == k], quiet=True)
    rule("同音的名字", irr([r for r in two if not CLEAN(r)]))
    okp = {r["pair"] for r in far2 if r["noise"] == "静" and r["v"]["没有", "热词"][1] == "对"}; rule("去掉安静时一次没听对的名字对", [r for r in X if r["pair"] in okp], quiet=True); out("去掉的名字对", len({r["pair"] for r in far2} - okp))
    # 真人
    L = [json.loads(l) for f in sorted((D / "真人").glob("real_*.jsonl")) for l in open(f, encoding="utf-8")]; h6 = 1.0
    if L:
        for i, o in enumerate(L):
            o["pair"] = o["target"]; o["v"] = {}
            for c in ("没有", *CTX):
                t = strip(o["r"][c][3]); hit, dec = o["target"] in t, o["decoy"] in t; o["v"][c, "新"] = (o["target"] if hit else o["decoy"] if dec else "", "对" if hit else "像的" if dec else "没懂", 0.0)
        out("真人段数", f"{len(L)} 句，{len({o['spk'] for o in L})} 位说话人，{len({o['target'] for o in L})} 个名字")
        for nm, key in (("按名字", "pair"), ("按说话人", "spk")):
            b, o1 = Boot(L, key), np.ones(len(L)); m, mb = b.rate(arr(L, "误导", "新", "像的"), o1); z, zb = b.rate(arr(L, "无关", "新", "像的"), o1); d = mb - zb
            if key == "pair": h6 = pval(d)
            out(f"真人｜错成像的 无关→误导（{nm}重抽）", f"{P2(z)} → {P2(m)}，差 {P2(m - z)} {band(d)} p={pval(d):.4f}")
        for c in ("没有", *CTX): x, xb = Boot(L).rate(arr(L, c, "新", "对"), np.ones(len(L))); out(f"真人｜{c}｜名字认对", f"{P2(x)} {band(xb)}")
        for c in CTX:
            a = [o for o in L if o["v"][c, "新"][0]]; k = [o for o in a if o["v"][c, "新"][0] == o["v"]["没有", "新"][0]]; out(f"真人｜{c}｜两遍不一样就问", f"认出 {len(a)}，认错 {sum(o['v'][c, '新'][1] != '对' for o in a)}；要问 {len(a) - len(k)}，没拦住 {sum(o['v'][c, '新'][1] != '对' for o in k)}")
    ps = {"一（两遍比把握）": h1, "二（两遍比不看屏幕）": h3, "三甲（旧题少错）": h4a, "三乙（新题少错）": h4b, "五（真人也被带错）": h6}; adj, run = {}, 0.0
    for i, (k, p) in enumerate(sorted(ps.items(), key=lambda x: x[1])): run = max(run, min(1, p * (len(ps) - i))); adj[k] = round(run, 4)
    out("Holm 校正后的 p", adj); out("新软件还会不会被带错的 p（不在校正里）", left)
    json.dump(RES, open(D / "r2_汇总.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
