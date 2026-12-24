"""HI-MIA 的成绩：近处说一声“你好米雅”登记，再认隔着 1/3/5 米说的同一句。voice_himia_score.py himia.npz vec.npz"""
import json, sys
import numpy as np
H, J = np.load(sys.argv[1]), json.load(open(sys.argv[1].replace(".npz", ".json")))
V, M = np.load(sys.argv[2]), json.load(open(sys.argv[2].replace(".npz", ".json")))
unit = lambda v: v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)      # noqa: E731
at = {n: i for i, n in enumerate(J["names"])}
get = lambda k: at.get(k, at.get(k + "_00", at.get(k + "_01")))      # noqa: E731
T = [l.split() for l in J["trials"].splitlines() if len(l.split()) == 3]
P = [(get(a), get(b), c == "target") for a, b, c in T]
P = [p for p in P if None not in p]
I, K, Y = (np.array(x) for x in zip(*P))
print("trials", len(P), "same person", int(Y.sum()), "test phrase seconds", np.round(np.quantile(H["sec"][K], [.1, .5, .9]), 2))
pick = [i for i, m in enumerate(M) if m["set"] == "aishell" and m["half"] == "tune" and m["cond"] in ("near", "e15") and m["bin"] in ("e", "1.5", "3")]
for key, nm in (("a", "CAM++"), ("b", "ERes2Net")):
    E = unit(H[key].astype(np.float32))
    for how, mu in (("cosine", 0), ("centre (AISHELL)", unit(V[key][pick]).mean(0)), ("centre (this set's own mean)", E.mean(0))):
        X = unit(E - mu)
        s = (X[I] * X[K]).sum(1)
        q = np.sort(s)
        fr, fa = np.searchsorted(np.sort(s[Y]), q) / Y.sum(), 1 - np.searchsorted(np.sort(s[~Y]), q) / (~Y).sum()
        i = np.argmin(abs(fr - fa))
        print(f"{nm:9} {how:28} EER {50 * (fr[i] + fa[i]):.1f}%  same person: median {np.median(s[Y]):.2f} 1% {np.quantile(s[Y], .01):.2f} 5% {np.quantile(s[Y], .05):.2f}; others median {np.median(s[~Y]):.2f} 99.5% {np.quantile(s[~Y], .995):.2f}")
