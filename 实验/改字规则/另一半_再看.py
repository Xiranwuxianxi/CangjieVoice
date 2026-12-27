"""线定死以后，只在没看过的那一半说话人上算一次：改之前（-0.5、不分声调）对改之后（-0.3 / -1.25）。"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parent))
from 真规则 import *
import numpy as np, time
OLD, NEW = (-.5, -.5), (-.3, -1.25)      # 这是定死的那条；下面别的线都是看过另一半以后的第二眼
def table(tag, L, names):
    n = len(L) // 3; V = {k: [] for k in ("误导旧", "误导新", "帮忙旧", "帮忙新")}; P = []
    for row in L:
        o, q, c = row[:3]
        if c == "无关": continue
        for nm, v in (("旧", OLD), ("新", NEW)):
            t = one(row, *v); hit = q["target"] in t; V[c + nm].append(float(not hit and q["decoy"] in t) if c == "误导" else float(hit))
        if c == "误导": P.append(frozenset((q["target"], q["decoy"])) if names else q["target"])
    ids = {p: i for i, p in enumerate(dict.fromkeys(P))}; ix = np.array([ids[p] for p in P]); m = np.random.default_rng(3).multinomial(len(ids), [1 / len(ids)] * len(ids), size=4000); den = m @ np.bincount(ix, minlength=len(ids))
    A_ = {k: np.array(v) for k, v in V.items()}; r = {k: 100 * v.mean() for k, v in A_.items()}
    for c in ("误导", "帮忙"):
        d = m @ np.bincount(ix, A_[c + "新"] - A_[c + "旧"], len(ids)) / den * 100; lo, hi = np.percentile(d, [2.5, 97.5]); print(f"{tag} {n} 句 {'带错' if c == '误导' else '帮对'} {r[c + '旧']:.2f} → {r[c + '新']:.2f}，差 {r[c + '新'] - r[c + '旧']:+.2f} [{lo:+.2f}, {hi:+.2f}]", flush=True)
other = lambda R: {o["who"] for o in R} - half({o["who"] for o in R})

import 真规则
R1, S1 = rows(real, RQ, other(real)), rows(syn, SQ, other(syn))
for f in ("kokoro", "aishell3", "melo"):
    L = [x for x in S1 if x[0]["who"].startswith(f)]
    if L: table(f"定死的线｜新合成 {f}（{len({x[0]['who'] for x in L})} 个嗓音）", L, True)
OQ = {q["item"]: q for q in json.load(open(E / "考题/考题.json", encoding="utf-8"))["items"]}; old = []
for f in sorted((E / "结果/原始").glob("识别_*.jsonl")):
    for l in open(f, encoding="utf-8"): o = json.loads(l); o["who"] = o["voice"]; o["r"] = {c: o["r"][c + "@2"] for c in ("误导", "帮忙", "无关")}; old.append(o)
O1 = rows(old, OQ, {o["who"] for o in old})
for NEW in ((-.3, -.75), (-.3, -1.0), (-.5, -.75)):
    for t, L, nm in (("真人", R1, False), ("新合成", S1, True), ("第一轮合成", O1, True)): table(f"第二眼 {NEW}｜{t}", L, nm)
NEW = (-.3, -1.25)
# 平常说话，屏幕上 150 个不相干的常用词：会不会多改坏
import random as rr
J = [l.split() for l in open(Path(CODE) / "assets/jieba.dict.utf8", encoding="utf-8")]; J = [w[0] for w in J if len(w) > 2 and w[2] in ("n", "vn", "nr", "nz", "nt") and 2 <= len(w[0]) <= 4 and int(w[1]) >= 20 and A._HAN.fullmatch(w[0])]; r = rr.Random(9); C = {}; ms = {OLD: [], NEW: []}
for o in real:
    q = RQ[o["item"]]; words = tuple(r.sample(J, 150)); raw, tk, p = o["r"]["无关"][:3]; d = A.doubts(tk, p); ref = strip(q["text"])
    for nm, v in (("旧", OLD), ("新", NEW)):
        A.UNSURE, A.UNSURE_FAR = v; heard.common_word = 真规则._f; t0 = time.perf_counter(); t = A.settle(raw, d, words, PY); ms[v].append(1e3 * (time.perf_counter() - t0))
        if t != raw: x, y = ed(ref, strip(raw)), ed(ref, strip(t)); C[nm, "改好" if y < x else "改坏" if y > x else "没差"] = C.get((nm, "改好" if y < x else "改坏" if y > x else "没差"), 0) + 1
print("平常句子 × 150 个不相干的词，动过的句子：", len(real), C); print("settle 一句多久（毫秒，中位 / 95%）", {("旧", "新")[k == NEW]: [round(float(np.percentile(v, x)), 3) for x in (50, 95)] for k, v in ms.items()})
