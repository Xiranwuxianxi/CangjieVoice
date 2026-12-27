"""同一段声音，用不同的上下文、不同的热词力度各听一遍，原样记下识别器吐出来的字和把握。用法：03_识别.py 份号/总份数（断了接着跑）"""
import json, sys, time
from 公用 import *
import asr_names
k, n = map(int, sys.argv[1].split("/")); D = HERE / "结果/原始"; D.mkdir(parents=True, exist_ok=True); f = D / f"识别_{k}.jsonl"
done = {json.loads(l)["clip"] for l in open(f, encoding="utf-8") if l.endswith("\n")} if f.exists() else set()
Q = json.load(open(HERE / "考题/考题.json", encoding="utf-8"))["items"]
rec, vocab = recognizer(2.0); COMMON = asr_names.hotwords((), vocab)      # 仓颉 Voice 一直带着的常用名单，固定 2.0
hot = lambda ws, sc: "/".join([f"{asr_names.hotword(w, vocab)} :{sc}" for w in ws] + [COMMON])
out = open(f, "a", encoding="utf-8")
for q in Q:
    if q["item"] % n != k: continue
    H = {"全无": "", "没有": COMMON, **{f"{c}@{s}": hot(q["ctx"][c], float(s)) for c in ("无关", "帮忙", "误导") for s in (1, 2, 3, 4)}, "都有@2": hot(q["ctx"]["都有"], 2.0)}
    for v in ("matcha", "Tingting", "Meijia"):
        for s in ("静", "5分贝", "0分贝"):
            clip = f"{q['item']:04d}_{v}_{s}"
            if clip in done: continue
            while not (HERE / f"声音/题/{clip}.wav").exists(): time.sleep(5)      # 声音还没造好就等
            x = load_wav(HERE / f"声音/题/{clip}.wav"); r = {}
            for c, h in H.items():
                t, tk, p, _ = decode(rec, x, h); r[c] = [t, tk, [round(a, 4) for a in p]]
            out.write(json.dumps(dict(clip=clip, item=q["item"], voice=v, noise=s, sec=round(len(x) / SR, 2), peak=round(float(np.abs(x).max()), 3), r=r), ensure_ascii=False) + "\n"); out.flush()
print("好了", k)
