"""登记要念几句才够；以后拿他说过的话接着学，外人会不会混进来。只用存好的声纹。voice_enrol.py vec.npz [tune|test]"""
import collections, json, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import voices

half = sys.argv[2] if len(sys.argv) > 2 else "tune"
V, M = np.load(sys.argv[1]), json.load(open(sys.argv[1].replace(".npz", ".json")))
u = voices._unit
E, SEC = u(u(V["a"].astype(np.float32)) - voices.MEAN), V["sec"]
by = collections.defaultdict(list)
for i, m in enumerate(M):
    if m["half"] == half and SEC[i] >= voices.SHORTEST:
        by[m["set"], m["spk"], m["cond"]].append(i)
who = [(st, s) for st in ("3d", "aishell") for s in sorted({k[1] for k in list(by) if k[0] == st and len(by.get((st, k[1], "e15"), ())) >= 6})]
OF = {"near": "same mic", "other": "other mic", "talk10": "light noise", "music10": "light noise", "talk3": "loud", "music3": "loud", "quiet": "quiet", "far": "far"}
LIM = [voices.limits(float(s)) for s in SEC]


def judge(i, c):
    s = float(E[i] @ c)
    return "stranger" if s < LIM[i][0] else "known" if s >= LIM[i][1] else "unsure"


def table(label, prof):
    """prof[人] = 声纹。留一半的句子专门考，学的时候没用过。"""
    r = collections.defaultdict(collections.Counter)
    g = np.random.default_rng(5)
    for a in who:
        for c, name in OF.items():
            for i in by.get((*a, c), [])[1::2]:
                r[name][judge(i, prof[a])] += 1
        pool = [b for b in who if b[0] == a[0] and b != a]
        for j in g.choice(len(pool), 8, replace=False):
            for i in by.get((*pool[j], "tv"), [])[1::2]:
                r["video"][judge(i, prof[a])] += 1
    print(label)
    for k in (*dict.fromkeys(OF.values()), "video"):
        n = sum(r[k].values())
        print(f"   {k:12s} n {n:6d}  taken for a stranger {100 * r[k]['stranger'] / n:5.1f}%  unsure {100 * r[k]['unsure'] / n:5.1f}%  known {100 * r[k]['known'] / n:5.1f}%")


def learn(first, mine, others, extra, longest, keep, anchor=True):
    """mine、others 混着来，外人的话是他的三倍。只收“听得很准、够长”的；拿来比的一直是当初登记的那几句，不是学过以后的。"""
    c0, got, bad = u(first.mean(0)), [], 0
    c = c0
    for i, his in g2.permutation([(i, 1) for i in mine] + [(i, 0) for i in others]).tolist():
        s = float(E[i] @ (c0 if anchor else c))
        if SEC[i] >= longest and s >= LIM[i][1] + extra and len(got) < keep:
            got.append(E[i]); bad += not his
            c = u(np.concatenate([first, got]).mean(0))
    return c, len(got), bad


for n in (1, 3, 6):
    table(f"== {n} sentences of about 1.5 s", {a: u(E[by[(*a, 'e15')][:n]].mean(0)) for a in who})
for n in (1, 3):
    for extra, anchor in ((0.0, True), (0.05, True), (0.1, True), (0.0, False)):
        g2, prof, got, bad, hit = np.random.default_rng(9), {}, 0, 0, 0
        for a in who:
            mine = [i for c in ("near", "other", "talk10", "quiet", "far") for i in by.get((*a, c), [])[0::2]]
            pool = [b for b in who if b[0] == a[0] and b != a]
            o = [i for j in g2.permutation(len(pool))[:40] for i in by.get((*pool[j], "tv"), [])[0::2]]
            o = list(g2.permutation(o)[:3 * len(mine)])
            prof[a], k, b = learn(E[by[(*a, "e15")][:n]], mine, o, extra, 1.0, 12, anchor)
            got += k; bad += b; hit += b > 0
        table(f"== {n} sentences, then learning (extra {extra}, compared with {'the first sentences' if anchor else 'the learned voice'}): learned {got}, from someone else {bad}, people affected {hit}/{len(who)}", prof)
