"""正式实验之前的摸底：哪些嗓音能用、识别器报的把握里有没有掺进热词的加分。用的话都不在正式考题里。"""
import sys, time
from 公用 import *
import asr_names, asr_homophone
T = "/private/tmp/claude-501/s/046445042917/scratchpad/lun_wen_tmp"; Path(T).mkdir(parents=True, exist_ok=True)
S = ["打开微信", "帮我打开一下计算器", "声音调小一点", "把这个窗口关掉", "切换到浏览器", "静电容贵不贵", "北野市场在哪", "明天上午九点提醒我开会", "翻到下一页", "新建一个文件夹"]
rec, vocab = recognizer(2.0)
V = [("matcha", None)] + [("say", v) for v in ["Tingting", "Meijia", "Eddy (中文（中国大陆）)", "Flo (中文（中国大陆）)", "Reed (中文（中国大陆）)", "Rocko (中文（中国大陆）)", "Sandy (中文（中国大陆）)", "Shelley (中文（中国大陆）)", "Grandma (中文（中国大陆）)", "Grandpa (中文（中国大陆）)"]]
W = {}
for k, v in V:
    out = []
    for i, s in enumerate(S):
        x = matcha(s, 1.0) if k == "matcha" else say(v, s, 180, f"{T}/a")
        W[k if v is None else v, i] = x
        out.append(decode(rec, x)[0])
    print(v or k, round(sum(len(W[v or k, i]) for i in range(len(S))) / SR, 1), out, flush=True)
print("—— 热词加分有没有漏进把握里")
import json
for key in [("matcha", 5), ("Tingting", 5), ("matcha", 6), ("Tingting", 6), ("Tingting", 0)]:
    x = W[key]
    for hot in ["", "静 电 容", "贝 叶 斯 场", "贝 叶 斯", "微 信", "威 信"]:
        for sc in ([None] if not hot else [0.0, 1.0, 2.0, 4.0]):
            h = hot if sc is None else f"{hot} :{sc}"
            t, tk, p, ts = decode(rec, x, h); print(key, repr(h), t, [f"{a}{b:.3f}" for a, b in zip(tk, p)])
t0 = time.time()
for _ in range(20): decode(rec, W["matcha", 3], "微 信")
print("一次", (time.time() - t0) / 20)
