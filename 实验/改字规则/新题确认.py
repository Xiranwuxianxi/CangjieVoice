"""给“第二眼”那条线（-0.3 / -0.75）补一次没看过的题：新种子、新名字，这台电脑上的三个嗓音，安静和 5 分贝。只考一次，线先定死。
过关：带错的区间上限 < 0，帮对最多少 0.5。用法：新题确认.py 代码夹 k/n（听） ｜ 新题确认.py 代码夹 算"""
import json, os, random, subprocess, sys, zlib
from pathlib import Path
H = Path(__file__).resolve().parent; E = H.parent; OUT = H / "新题"; OUT.mkdir(exist_ok=True); CODE, WHAT = sys.argv[1:3]
if WHAT == "算":
    sys.argv = [sys.argv[0], CODE]; sys.path.insert(0, str(H)); src = (H / "另一半.py").read_text("utf-8"); exec(src[:src.index("other = lambda")].replace("(-.3, -1.25)", "(-.3, -.75)"))
    Q = {q["item"]: q for q in json.load(open(OUT / "考题.json", encoding="utf-8"))["items"]}; L = [json.loads(l) for f in sorted(OUT.glob("*.jsonl")) for l in open(f, encoding="utf-8")]
    for tag, hm in (("新题", False), ("新题同音", True)): table(tag, rows(L, Q, {o["who"] for o in L}, hm), True)
else:
    os.environ["AV_DATA_DIR"] = str(E / "环境"); sys.dont_write_bytecode = True; sys.path[:0] = [CODE, str(E / "第二轮")]
    import numpy as np, soundfile as sf, engine, r2_跑 as R
    k, n = map(int, WHAT.split("/")); asr = R.make_asr(1); tts = engine.make_tts("matcha-zh-en", 1); b = sf.read(E / "声音/嗡嗡声.wav", dtype="float32")[0]
    with open(OUT / f"听_{k}.jsonl", "w", encoding="utf-8") as g:
        for q in json.load(open(OUT / "考题.json", encoding="utf-8"))["items"]:
            if q["item"] % n != k: continue
            for v in ("matcha", "Tingting", "Meijia"):
                rng = np.random.default_rng(zlib.crc32(f"r3|{q['item']}|{v}".encode())); sp = int(rng.integers(3))
                if v == "matcha": a = tts.generate(q["text"], sid=0, speed=(.9, 1., 1.2)[sp]); x = R.resample(a.samples, a.sample_rate)
                else:
                    f = OUT / f"t{k}.aiff"; subprocess.run(["/usr/bin/say", "-v", v, "-r", str((150, 180, 220)[sp]), "-o", str(f), q["text"]], check=True, timeout=60); a, sr = sf.read(f, dtype="float32"); f.unlink(); x = R.resample(a, sr)
                x = R.mix(x, (None, 5)[int(rng.integers(2))], b, rng); r = {c: R.listen(asr, x, q["ctx"][c])[:3] for c in ("误导", "帮忙", "无关")}
                g.write(json.dumps(dict(item=q["item"], who=v, r=r), ensure_ascii=False) + "\n"); g.flush()
