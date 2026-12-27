"""噪声：几个人同时说话的嗡嗡声（用别的句子合成后叠在一起）加一点粉红噪声。"""
from 公用 import *
_b = None
def babble():
    global _b
    f = HERE / "声音/嗡嗡声.wav"
    if _b is None:
        if not f.exists():
            words = ["今天下午的天气好像还不错，我们出去走一走吧", "这个菜有点咸，下次少放一点酱油", "他昨天说要去看电影，结果又没去成", "楼下新开了一家面馆，味道挺好的", "你记得把窗户关上，外面风大", "小区门口那条路又在修了，绕着走吧"]
            n = 40 * SR; out = np.zeros(n, np.float32); rng = np.random.default_rng(7)
            for i, s in enumerate(words):
                x = say(("Tingting", "Meijia")[i % 2], s, 150 + 15 * i, "/private/tmp/claude-501/s/046445042917/scratchpad/b") if i % 3 else matcha(s, 0.9 + 0.05 * i)
                k = [0.85, 1.12, 0.94, 1.2, 0.8, 1.05][i]; x = np.interp(np.arange(0, len(x) - 1, k), np.arange(len(x)), x)
                x = np.tile(x / (np.std(x) + 1e-9), n // len(x) + 2); out += x[int(rng.integers(len(s) * 500)):][:n]
            save_wav(f, out / np.abs(out).max() * 0.9)
        _b = load_wav(f)
    return _b
def mix(x, snr, rng):
    """snr=None：不加噪声。按说话声的平均功率算信噪比。"""
    x = np.concatenate([np.zeros(3200, np.float32), x, np.zeros(3200, np.float32)])
    if snr is not None:
        b = babble(); at = int(rng.integers(len(b) - len(x))); b = b[at:at + len(x)]
        w = np.fft.rfft(rng.standard_normal(len(x))); w /= np.sqrt(np.maximum(np.arange(len(w)), 1)); p = np.fft.irfft(w, len(x))
        n = b / (b.std() + 1e-9) + 0.5 * p / (p.std() + 1e-9)
        x = x + n / n.std() * np.sqrt((x[np.abs(x) > 1e-4] ** 2).mean() / 10 ** (snr / 10))
    return (x / max(1.0, np.abs(x).max() / 0.95)).astype(np.float32)
