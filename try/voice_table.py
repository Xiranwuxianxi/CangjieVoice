"""只用存好的声纹算所有表：门槛只在 tune 那半人身上定，表都是 test 那半人。voice_table.py vec.npz
比：不认声音 / CAM++ / ERes2Net / 先小后大。结果跟文字那道门合起来，看旁人的话放进来多少、真吩咐丢多少。"""
import collections, json, sys
from pathlib import Path
import numpy as np
R = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(R), str(R / "try")]
import attention, voice_answers

V, M = np.load(sys.argv[1]), json.load(open(sys.argv[1].replace(".npz", ".json")))
F0 = json.load(open(sys.argv[1].replace(".npz", ".f0.json")))
BINS = ("0.5", "0.8", "1.5", "2", "3")
SEC = {"0.5": 0.5, "0.8": 0.8, "1.5": 1.4, "2": 1.9, "3": 2.8}
CONDS = {"same mic": ("near",), "other mic": ("other",), "light noise": ("talk10", "music10"), "loud background": ("talk3", "music3"), "quiet voice": ("quiet",), "far away": ("far",)}
OF = {c: k for k, cs in CONDS.items() for c in cs}
unit = lambda v: v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)      # noqa: E731
q = lambda v, p: float(np.quantile(v, p)) if len(v) else float("nan")      # noqa: E731
pc = lambda a, b: f"{a}/{b} {100 * a / max(b, 1):.1f}%"      # noqa: E731


class Way:
    """一个模型 + 一种算分法"""

    def __init__(self, key, norm):
        self.key, self.norm = key, norm
        E = unit(V[key].astype(np.float32))
        ok = np.abs(E).sum(1) > 0
        pick = [i for i, m in enumerate(M) if m["set"] == "aishell" and m["half"] == "tune" and m["cond"] in ("near", "e15") and m["bin"] in ("e", "1.5", "3") and ok[i]]
        X = E[pick]      # 只用 AISHELL（Apache 2.0）那 40 个人的平均数和散布，不留任何一个人的
        self.mu = X.mean(0) if norm in ("centre", "centre+cohort") else 0
        self.E = unit(E - self.mu)
        self.C = None
        if "cohort" in norm:
            Y = unit(X - self.mu)
            r = np.random.default_rng(0)
            U, S, Vt = np.linalg.svd(Y - Y.mean(0), full_matrices=False)
            z = r.normal(size=(300, len(S))) * S / np.sqrt(len(Y))
            self.C = unit(Y.mean(0) + z @ Vt).astype(np.float32)      # 按平均数和散布随机造出来的 300 个“声音”，对不上任何真人
        self.ok = ok
        self.prof, self.scores = {}, {}
        by = collections.defaultdict(list)
        for i, m in enumerate(M):
            if m["cond"] == "e15" and ok[i]:
                by[m["set"], m["half"], m["spk"]].append(i)
        for st in ("3d", "aishell"):
            for h in ("tune", "test"):
                names = sorted(k[2] for k, v in by.items() if k[:2] == (st, h) and len(v) >= 6)
                P = np.stack([unit(self.E[by[st, h, n][:6]].mean(0)) for n in names])
                ids = np.array([i for i, m in enumerate(M) if m["set"] == st and m["half"] == h and (m["cond"] in OF or m["cond"] == "tv") and ok[i]])
                S = self.score(P, self.E[ids])
                self.prof[st, h] = (names, P)
                self.scores[st, h] = (ids, S, {n: k for k, n in enumerate(names)})

    def score(self, P, X):
        S = X @ P.T
        if self.C is None:
            return S
        top = lambda A: np.sort(A @ self.C.T, 1)[:, -100:]      # noqa: E731
        a, b = top(X), top(P)
        return ((S - a.mean(1)[:, None]) / a.std(1)[:, None] + (S - b.mean(1)[None]) / b.std(1)[None]) / 2

    def fit(self, lose=0.01, weak=0.05):
        """门槛：六种录法各算一样重，合起来登记的人丢 lose；weak 是文字也没把握时用的，松一点拦"""
        self.lim = {}
        for b in BINS:
            own, ali, near, gaps = collections.defaultdict(list), [], [], []
            for st in ("3d", "aishell"):
                ids, S, at = self.scores[st, "tune"]
                for i, s in zip(ids, S):
                    m = M[i]
                    if m["bin"] != b or m["spk"] not in at:
                        continue
                    o = np.delete(s, at[m["spk"]])
                    if m["cond"] in ("tv", "near"):
                        ali.append(o)
                    if m["cond"] != "tv":
                        own[OF[m["cond"]]].append(s[at[m["spk"]]])
                        gaps += [(x, x - s[at[m["spk"]]]) for x in o[o > s[at[m["spk"]]]]]
            ali = np.concatenate(ali)
            allq = np.concatenate([np.quantile(v, np.linspace(0, 1, 400)) for v in own.values() if len(v) >= 20])
            lo, wk, hi = q(allq, lose), q(allq, weak), q(ali, .995)
            g = sorted((d for x, d in gaps if x >= hi), reverse=True)
            n = int(0.003 * len(allq) * 10)
            self.lim[b] = (lo, max(wk, lo), max(hi, lo), g[n] if len(g) > n else 0.0)
        return self.lim


def judge(w, b, s):
    """s：这句对每个登记的人的分 → (kind, 谁)；weakstranger：只在文字也没把握时才算外人"""
    lo, wk, hi, gap = w.lim[b]
    o = np.argsort(-s)
    best = s[o[0]]
    if best < lo:
        return "stranger", -1
    if best >= hi and (len(s) == 1 or best - s[o[1]] >= gap):
        return "known", o[0]
    return ("weakstranger" if best < wk else "unsure"), o[0]


def homes(ways, size, alike, per=3, half="test"):
    """ways 一个：单用；两个：先小后大（小的拿不准才问大的）→ {(谁, 秒, 录法): Counter}"""
    out, asked = collections.defaultdict(collections.Counter), [0, 0]
    for st in ("3d", "aishell"):
        names, P = ways[0].prof[st, half]
        ids, _, _ = ways[0].scores[st, half]
        rows = collections.defaultdict(list)
        for r, i in enumerate(ids):
            rows[M[i]["spk"], M[i]["cond"], M[i]["bin"]].append(r)
        r = np.random.default_rng(size + 10 * alike)
        near = P @ P.T
        for rep in range(per if st == "3d" else per * 2):
            for a, nm in enumerate(names):
                if alike:      # 最像的几个人住一家
                    mem = [a] + [int(x) for x in np.argsort(-near[a]) if x != a][:size - 1]
                else:
                    mem = [a] + [int(x) for x in r.choice([x for x in range(len(names)) if x != a], size - 1, replace=False)]
                rest = [x for x in range(len(names)) if x not in mem]
                outs = [int(x) for x in r.choice(rest, 2, replace=False)]
                for who, inside in [(x, True) for x in mem] + [(x, False) for x in outs]:
                    for b in BINS:
                        for c in (list(OF) if inside else ["tv", "near"]):
                            for row in rows[names[who], c, b][rep % 2:][:1]:
                                kind, p = judge(ways[0], b, ways[0].scores[st, half][1][row][mem])
                                asked[0] += 1
                                if len(ways) > 1 and kind in ("unsure", "weakstranger"):
                                    asked[1] += 1
                                    kind, p = judge(ways[1], b, ways[1].scores[st, half][1][row][mem])
                                k = ("right" if inside and mem[p] == who else "wrong") if kind == "known" else kind
                                key = (OF[c] if inside else {"tv": "video", "near": "stranger here"}[c])
                                out[inside, b, key][k] += 1
                                out[inside, b, key]["n"] += 1
    return out, asked[1] / asked[0]


def show(title, out):
    print("\n" + title)
    for inside in (True, False):
        for c in (list(CONDS) if inside else ["video", "stranger here"]):
            print(f"  {'enrolled' if inside else 'not enrolled'}, {c}:")
            for b in BINS:
                r = out[inside, b, c]
                if r["n"]:
                    n = r["n"]
                    un = r["unsure"] + r["weakstranger"]
                    print(f"    {b}s " + (f"right {pc(r['right'], n)}  " if inside else "") + f"wrong person {pc(r['wrong'], n)}  unsure {pc(un, n)}  taken for stranger {pc(r['stranger'], n)}" + (f" (+{100 * r['weakstranger'] / n:.1f}% if the words are doubtful too)"))


# ------------------------------------------------------------ 跟文字那道门合起来
T = voice_answers.T
rows = [x.rstrip("\n").split("|") for x in (R / "tests/door_phrases.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#"]
BG = [a[1] for a in rows if a[0] == "bg"] + voice_answers.new
SAY = [a[1] for a in rows if a[0] == "say"]
CHAT = [(a[1], a[2], a[4]) for a in rows if a[0] == "chat" and a[1].startswith("仓颉")]


def cold(*_):
    return attention.Gate(clock=lambda: T[0])


def chat(said, asked):
    g = cold(); v = g.judge(said); g.took(v.text, v.sure); T[0] += 1.5; g.replied(asked, chat=True); T[0] += 4
    return g


QT = [x for x in voice_answers.QS if voice_answers.half(x) == "test"]
STATES = {
    "nothing going on": ([(cold, b) for b in BG], [(cold, s) for s in SAY]),
    "after its chat question": ([(lambda a=a, b=b: chat(a, b), t) for a, b, _ in CHAT[::2] for t in BG], [(lambda a=a, b=b: chat(a, b), c) for a, b, c in CHAT]),
    "after its task question": ([(lambda x=x: voice_answers.after(x, 4), t) for x in QT for t in voice_answers.new], [(lambda x=x: voice_answers.after(x, 4), a) for x, a in voice_answers.ans if x in QT] ),
}
sec = lambda s: len("".join(c for c in s if c.isalnum())) / 5      # noqa: E731
near_bin = lambda s: min(BINS, key=lambda b: abs(np.log(max(sec(s), .3) / float(b))))      # noqa: E731


def verdicts():
    out = {}
    for st, (bg, real) in STATES.items():
        for kind, L in (("video", bg), ("real", real)):
            c = collections.Counter()
            for make, t in L:
                v = make().judge(t)
                loose = v.ok or make().judge(t, mine=True).ok
                sure = v.ok and v.sure and v.why != "answer" or v.why == "stop"
                c[near_bin(t), "always" if v.why in ("stop", "called") else "sure" if sure else "weak" if v.ok else "ifmine" if loose else "no"] += 1
            out[st, kind] = c
    return out


def final(title, out, VD, quiet=False):
    res = {}
    if not quiet:
        print("\n" + title)
    for st in STATES:
        line = []
        for kind, conds in (("video", ["video"]), ("real", list(CONDS))):
            c = VD[st, kind]
            n = sum(c.values())
            for cond in conds:
                got = {"B": 0.0, "A": 0.0}
                for (b, how), k in c.items():
                    r = out[kind == "real", b, cond] if out else None
                    if out and not r["n"]:
                        r = out[kind == "real", "1.5", cond]
                    P = (lambda *ks: sum(r[x] for x in ks) / r["n"]) if out else (lambda *ks: 1.0)
                    known = (P("right", "wrong") if out else 0.0)
                    let = 1 - P("stranger") if out else 1.0
                    if how == "always":
                        got["A"] += k; got["B"] += k
                    elif how == "sure":
                        got["A"] += k * let; got["B"] += k * let
                    elif how == "weak":
                        got["A"] += k * let; got["B"] += k * (let - (P("weakstranger") if out else 0))
                    elif how == "ifmine":
                        got["A"] += k * known; got["B"] += k * known
                res[st, cond] = 100 * got["B"] / n if kind == "video" else 100 * (1 - got["B"] / n)
                if kind == "video":
                    line.append(f"video let in {got['B']:.0f}/{n} {100 * got['B'] / n:.1f}% (one limit for all: {100 * got['A'] / n:.1f}%)")
                else:
                    line.append(f"{cond} lost {100 * (1 - got['B'] / n):.1f}%")
                if not out and kind == "real":
                    break
        if not quiet:
            print(f"  {st}: " + "; ".join(line))
    return res


def sweep():
    """在 tune 那半人身上比几种松紧，选定了再去看 test"""
    VD = verdicts()
    base = final("", None, VD, True)
    print("video let in / real lost, in % (tune people). none:", {k[0]: round(v, 1) for k, v in base.items() if k[1] in ("video",)}, {k[0]: round(v, 1) for k, v in base.items() if k[1] == "same mic"})
    for key, nm in (("a", "CAM++"), ("b", "ERes2Net")):
        w = Way(key, "centre")
        for lose in (.002, .005, .01):
            for weak in (.002, .005, .01, .02, .03, .05):
                if weak < lose:
                    continue
                w.fit(lose, weak)
                row = []
                for size in (1, 3):
                    out, _ = homes([w], size, False, 2, "tune")
                    f = final("", out, VD, True)
                    row.append(f"{size} enrolled: " + " | ".join(f"video {f[st, 'video']:.1f} lost same {f[st, 'same mic']:.1f} loud {f[st, 'loud background']:.1f} other {f[st, 'other mic']:.1f} far {f[st, 'far away']:.1f}" for st in STATES))
                print(f"{nm} clear {100 * lose:.1f}% doubtful {100 * weak:.1f}%  " + " || ".join(row), flush=True)


if __name__ == "__main__" and "--sweep" in sys.argv:
    sweep()
elif __name__ == "__main__":
    VD = verdicts()
    print("gate verdicts", {k: dict(v) for k, v in VD.items()} if "-v" in sys.argv else {k: dict(sum((collections.Counter({h: n}) for (b, h), n in v.items()), collections.Counter())) for k, v in VD.items()})
    final("== FINAL, no voice check", None, VD)
    best = {}
    for key, nm in (("a", "CAM++"), ("b", "ERes2Net")):
        for norm in ("cosine", "centre", "cohort", "centre+cohort"):
            w = Way(key, norm); w.fit()
            out, _ = homes([w], 1, False)
            r = {b: out[False, b, "video"] for b in BINS}
            own = {b: sum((out[True, b, c] for c in CONDS), collections.Counter()) for b in BINS}
            print(f"{nm:9} {norm:14} one enrolled: video stopped " + " ".join(f"{b}s {100 * r[b]['stranger'] / r[b]['n']:.0f}%(+{100 * r[b]['weakstranger'] / r[b]['n']:.0f})" for b in BINS)
                  + " | enrolled taken for stranger, all conditions " + " ".join(f"{b}s {100 * own[b]['stranger'] / own[b]['n']:.1f}%(+{100 * own[b]['weakstranger'] / own[b]['n']:.1f})" for b in BINS)
                  + " | known " + " ".join(f"{100 * own[b]['right'] / own[b]['n']:.0f}%" for b in BINS))
            best[key, norm] = w
    norm = next((a[7:] for a in sys.argv if a.startswith("--norm=")), "centre")
    A, B = best["a", norm], best["b", norm]
    A.fit(.005, .005); B.fit(.005, .01)      # --sweep 在 tune 那半人身上选的：大声的背景里，真话多丢不超过三个百分点左右
    for w, nm in ((A, "CAM++"), (B, "ERes2Net")):
        print(nm, norm, "LIMITS (seconds, low, low when doubtful, high, gap)", [(SEC[b], *(round(x, 3) for x in w.lim[b])) for b in BINS])
    for nm, ways in (("CAM++", [A]), ("ERes2Net", [B]), ("CAM++ first, ERes2Net when unsure", [A, B])):
        for size, alike in ((1, False), (2, False), (2, True), (3, False), (3, True), (5, False), (5, True)):
            out, more = homes(ways, size, alike)
            t = f"{nm}, {size} enrolled" + (" with the most similar voices" if alike else "") + (f", second model asked {100 * more:.0f}%" if len(ways) > 1 else "")
            if "-v" in sys.argv or size in (1, 3):
                show("== " + t, out)
            else:
                s = lambda k: sum((out[True, b, c] for b in BINS for c in CONDS), collections.Counter())[k]      # noqa: E731
                print(f"\n== {t}: all lengths and conditions: right {pc(s('right'), s('n'))} wrong person {pc(s('wrong'), s('n'))} unsure {pc(s('unsure') + s('weakstranger'), s('n'))} taken for stranger {pc(s('stranger'), s('n'))}")
            final("== FINAL " + t, out, VD)
