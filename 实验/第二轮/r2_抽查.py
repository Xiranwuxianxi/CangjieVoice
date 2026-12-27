"""抽第一轮 150 段原来的声音，用改过的软件从头真听一遍，看跟“重放改字规则”得到的字一不一样。一个进程，很轻。"""
import json, os, random, sys
from pathlib import Path
H = Path(__file__).resolve().parent; os.environ["AV_DATA_DIR"] = str(H.parent / "环境"); sys.dont_write_bytecode = True; sys.path[:0] = [sys.argv[1], str(H)]
import numpy as np, wave
import r2_跑 as R
Q = {q["item"]: q for q in json.load(open(H.parent / "考题/考题.json", encoding="utf-8"))["items"]}; new = {o["clip"]: o["t"] for o in map(json.loads, open(H.parent / "结果-第二轮/重放/一新.jsonl", encoding="utf-8"))}
asr = R.make_asr(1); n = ok = 0
for c in random.Random(5).sample(sorted(new), 150):
    with wave.open(str(H.parent / f"声音/题/{c}.wav")) as w: x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    for k in ("没有", "帮忙", "误导"):
        t = R.listen(asr, x, Q[int(c[:4])]["ctx"].get(k, ()))[3]; n += 1; ok += t == new[c][k]
        if t != new[c][k]: print(c, k, t, "|", new[c][k])
print("一样", ok, "/", n)
