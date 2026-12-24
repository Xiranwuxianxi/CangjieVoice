"""每段声音只算一次：按 voices.py 真正的做法（前面有底噪、掐头去尾、只听最后三秒）算好两个模型的声纹，存成一个文件，后面改门槛、换表格都不用再碰声音。
voice_vec.py CLIPS 模型A 模型B 输出.npz"""
import json, os, sys, types
from multiprocessing import Pool
from pathlib import Path
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.modules.setdefault("sounddevice", types.ModuleType("sounddevice"))      # 云端没有声卡
import voices

SR, CL = 16000, sys.argv[1]
M, D = json.load(open(CL + ".json")), dict(np.load(CL + ".npz"))
W, OFF, RUN = D["w"], D["off"], []


def begin():
    RUN.extend(voices._open(Path(p), 0) for p in sys.argv[2:4])


def one(a):
    k, i, how = a
    r = np.random.default_rng(i)
    x = W[OFF[i]:OFF[i + 1]] / 32768.0
    if how == "2s":
        x = x[:2 * SR]
    if how == "quiet":      # 小声：低 20 分贝，底噪不变
        x = x * 0.1 + r.normal(0, 4e-4, len(x))
    x = np.concatenate([r.normal(0, 4e-4, int(0.3 * SR)), x, r.normal(0, 4e-4, int(0.1 * SR))]).astype(np.float32)
    y, s = voices.speech(x)
    y = y[-voices.LONGEST * SR:]
    return k, s, [f(y) if len(y) >= SR // 4 else None for f in RUN]


if __name__ == "__main__":
    jobs, meta = [], []
    for i, q in enumerate(M):
        if q["cond"] in ("e09", "e09other", "efull"):
            continue
        todo = [("", q)]
        if q["bin"] == "3":
            todo.append(("2s", {**q, "bin": "2"}))
        if q["cond"] == "near":
            todo += [("quiet", {**q, "cond": "quiet"})]
        for how, m in todo:
            jobs.append((len(jobs), i, how)); meta.append(m)
    S, E = np.zeros(len(jobs), np.float32), [None, None]
    with Pool(4, begin) as p:
        for n, (k, s, es) in enumerate(p.imap_unordered(one, jobs, 64)):
            S[k] = s
            for j, e in enumerate(es):
                if e is not None:
                    if E[j] is None:
                        E[j] = np.zeros((len(jobs), len(e)), np.float32)
                    E[j][k] = e
            if n % 5000 == 0:
                print(n, "/", len(jobs), flush=True)
    np.savez(sys.argv[4], sec=S, a=E[0], b=E[1])
    json.dump(meta, open(sys.argv[4].replace(".npz", ".json"), "w"), ensure_ascii=False)
    print("done", len(jobs), E[0].shape, E[1].shape)
