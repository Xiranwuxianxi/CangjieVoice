"""不认人，只听声音像不像隔着房间放出来的：音量、低音高音、混响、起伏。在 tune 上学，在 test 上报。voice_simple.py CLIPS"""
import collections, json, sys
import numpy as np
from voice_score import pc, eer

SR, H = 16000, 160
rng = np.random.default_rng(11)


def feats(x):
    n = max(1, (len(x) - 512) // H + 1)
    idx = np.arange(512)[None] + H * np.arange(n)[:, None]
    x = np.pad(x, (0, max(0, 512 - len(x))))
    fr = x[idx] * np.hanning(512)
    P = np.abs(np.fft.rfft(fr)) ** 2 + 1e-10
    f = np.fft.rfftfreq(512, 1 / SR)
    tot = P.sum(1)
    loud = P[tot >= np.quantile(tot, 0.5)].mean(0)
    band = lambda a, b: np.log10(loud[(f >= a) & (f < b)].sum() / loud.sum() + 1e-6)
    db = 10 * np.log10(tot)
    d = np.diff(db)
    B = np.stack([10 * np.log10(P[:, (f >= a) & (f < b)].sum(1)) for a, b in ((300, 800), (800, 2000), (2000, 4000))])
    dB = np.diff(B, axis=1) if n > 1 else np.zeros((3, 1))
    flat = np.exp(np.log(P[:, 5:]).mean(1)) / P[:, 5:].mean(1)
    # 去掉声道之后剩下的脉冲尖不尖：有混响就钝了
    k = []
    for i in range(0, n, 4):
        w = fr[i]
        r = np.correlate(w, w, "full")[511:524]
        if r[0] < 1e-7:
            continue
        R = r[np.abs(np.arange(12)[:, None] - np.arange(12)[None])] + np.eye(12) * r[0] * 1e-3
        a = np.linalg.solve(R, r[1:13])
        e = np.convolve(w, np.r_[1, -a])[12:500]
        k.append(np.mean(e ** 4) / (np.mean(e ** 2) ** 2 + 1e-20))
    return [10 * np.log10(np.mean(x ** 2) + 1e-10), db.max() - np.quantile(db, 0.05), band(0, 200), band(200, 400), band(4000, 6000), band(6000, 8000),
            np.quantile(d, 0.05) if n > 2 else 0, np.quantile(d, 0.95) if n > 2 else 0, *np.quantile(dB, 0.05, axis=1), *np.quantile(dB, 0.95, axis=1),
            np.std(db), np.median(flat), np.log(np.median(k)) if k else 0]


SETS = {"level only": [0], "low+high tones": [2, 3, 4, 5], "echo": [6, 7, 8, 9, 10, 11, 12, 13, 14, 16], "all but level": list(range(1, 17)), "all": list(range(17))}


def fit(X, y):
    m, s = X.mean(0), X.std(0) + 1e-6
    Z = np.c_[(X - m) / s, np.ones(len(X))]
    w = np.zeros(Z.shape[1])
    for _ in range(30):
        p = 1 / (1 + np.exp(-Z @ w))
        W = p * (1 - p) + 1e-6
        w -= np.linalg.solve(Z.T @ (Z * W[:, None]) + np.eye(len(w)), Z.T @ (p - y) + w)
    return lambda X: np.c_[(X - m) / s, np.ones(len(X))] @ w


def main(clips):
    d, M = dict(np.load(clips + ".npz")), json.load(open(clips + ".json"))      # dict：不然每取一段都把整个文件重读一遍
    use = [i for i, q in enumerate(M) if q["cond"] in ("near", "tv", "far", "other", "close", "1m", "3m", "5m") and q["bin"] != "e"]
    F = {}
    for i in use:
        x = d["w"][d["off"][i]:d["off"][i + 1]].astype(np.float32) / 32768
        if M[i]["cond"] in ("near", "other"):      # 人离麦克风远近、嗓门大小都不一样：±5 dB
            x = x * 10 ** (rng.normal(0, 5) / 20)
        F[i] = feats(x)
    get = lambda **k: np.array([F[i] for i in use if all(M[i][a] == b for a, b in k.items())]).reshape(-1, 17)
    print("== without knowing whose voice it is: owner close to the mic vs a voice from a loudspeaker (simulated). fitted on tune people, 3d + AISHELL")
    for b in ("0.5", "0.8", "1.5", "3"):
        tr = lambda c, h="tune": np.concatenate([get(set=s, half=h, cond=c, bin=b) for s in ("3d", "aishell")])
        A, B, At, Bt = tr("near"), tr("tv"), tr("near", "test"), tr("tv", "test")
        oth, far = get(set="3d", half="test", cond="other", bin=b), get(set="3d", half="test", cond="far", bin=b)
        for nm, c in SETS.items():
            f = fit(np.r_[A, B][:, c], np.r_[np.ones(len(A)), np.zeros(len(B))])
            th = np.quantile(f(A[:, c]), 0.01)
            a, t, o, r = (f(q[:, c]) for q in (At, Bt, oth, far))
            print(f"  {b}s {nm:>15}: EER {100 * eer(a, t):.1f} owner lost {pc(int((a < th).sum()), len(a))} loudspeaker stopped {pc(int((t < th).sum()), len(t))} | real other mic owner lost {pc(int((o < th).sum()), len(o))} | real person 1.5-4 m away stopped {pc(int((r < th).sum()), len(r))}")
    x = {k: get(set="himia", half="test", cond=k) for k in ("close", "1m", "3m", "5m")}
    y = {k: get(set="himia", half="tune", cond=k) for k in x}
    if len(x["close"]):
        for k in ("1m", "3m", "5m"):
            if len(y[k]) and len(x[k]):
                f = fit(np.r_[y["close"], y[k]][:, 1:], np.r_[np.ones(len(y["close"])), np.zeros(len(y[k]))])
                th = np.quantile(f(y["close"][:, 1:]), 0.01)
                a, t = f(x["close"][:, 1:]), f(x[k][:, 1:])
                print(f"  HI-MIA real close mic vs {k} array (different mics too): EER {100 * eer(a, t):.1f} stopped {pc(int((t < th).sum()), len(t))} lost {pc(int((a < th).sum()), len(a))}")
    tv = [i for i in use if M[i]["cond"] == "tv"]
    low = sum(np.sqrt(np.mean((d["w"][d["off"][i]:d["off"][i + 1]] / 32768.0) ** 2)) < 0.012 for i in tv)
    print(f"  server.py today: loudness under 0.012 AND one single English word. loudspeaker clips under 0.012: {pc(low, len(tv))}; Mandarin ones it stops: 0")


main(sys.argv[1])
