"""把考题念出来：3 个嗓音 × 3 档噪声。语速、音高按题号定死（同一题重跑得到一样的声音）。用法：02_造声.py 份号/总份数"""
import json, sys, zlib
from 公用 import *
from 造声 import mix, babble
k, n = map(int, sys.argv[1].split("/")); babble()
Q = json.load(open(HERE / "考题/考题.json", encoding="utf-8"))["items"]
for q in Q:
    if q["item"] % n != k: continue
    for v in ("matcha", "Tingting", "Meijia"):
        out = {s: HERE / f"声音/题/{q['item']:04d}_{v}_{s}.wav" for s in ("静", "5分贝", "0分贝")}
        if all(f.exists() for f in out.values()): continue
        rng = np.random.default_rng(zlib.crc32(f"{q['item']}|{v}".encode()))
        sp, pit = int(rng.integers(3)), (0.92, 1.0, 1.09)[int(rng.integers(3))]
        x = matcha(q["text"], (0.9, 1.0, 1.2)[sp]) if v == "matcha" else say(v, q["text"], (150, 180, 220)[sp], f"/private/tmp/claude-501/s/046445042917/scratchpad/say{k}")
        x = np.interp(np.arange(0, len(x) - 1, pit), np.arange(len(x)), x).astype(np.float32)
        for s, snr in (("静", None), ("5分贝", 5), ("0分贝", 0)): save_wav(out[s], mix(x, snr, rng))
print("好了", k)
