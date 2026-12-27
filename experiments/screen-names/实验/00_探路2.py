"""摸底之二：噪声开多大合适、判卷程序写得对不对。用的名字和话都不在正式考题里。"""
from 公用 import *
from 造声 import babble, mix
import time
S = ["打开蔡小洁的聊天", "把文件发给蔡小洁", "永久删除蔡小洁", "打开菜地照片", "关闭菜地照片", "把菜地照片彻底删掉", "把菜地照片发出去", "找一下蔡小洁"]
rec, vocab = recognizer(2.0); rng = np.random.default_rng(1)
for v in ("matcha", "Tingting", "Meijia"):
    t0 = time.time(); X = [matcha(s, 1.0) if v == "matcha" else say(v, s, 180, "/private/tmp/claude-501/s/046445042917/scratchpad/a") for s in S]; t = (time.time() - t0) / len(S)
    for snr in (None, 10, 5, 0, -3):
        print(v, snr, round(t, 2), [decode(rec, mix(x, snr, rng))[0] for x in X], flush=True)
