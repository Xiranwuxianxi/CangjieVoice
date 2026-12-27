"""在 GitHub 的机器上：挑嗓音、造声音、用软件自己的识别代码听。只用开放许可的合成模型，不录音、不出声。
用法：r2_跑.py prepare 输出夹 ｜ r2_跑.py shard k/n 考题.json 准备夹 输出夹 ｜ r2_跑.py time 考题.json 输出夹
环境变量：AV_DATA_DIR（里面的 models/ 放软件默认装的模型）、R2_TTS（另放的合成模型，免得软件误用它们的词典）"""
import json, os, platform, sys, time, zlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
import sherpa_onnx
import engine
SR, TTS, THR = 16000, Path(os.environ.get("R2_TTS", "tts")), int(os.environ.get("R2_THREADS", "1"))
CAL = ["今天下午三点开会，请大家准时参加", "这条路一直往前走就能看到车站", "晚饭吃什么还没有想好", "图书馆周末也开门，可以去看书", "手机没电了，借我充一下", "外面下雨了，记得带伞出门",
       "他说的话我一句也没听懂", "这家店的牛肉面很好吃", "孩子们在院子里踢足球", "明天早上七点叫我起床", "电影八点开始，我们早点去", "把窗户打开，屋里有点闷"]
BAB = ["今天下午的天气好像还不错，我们出去走一走吧", "这个菜有点咸，下次少放一点酱油", "他昨天说要去看电影，结果又没去成", "楼下新开了一家面馆，味道挺好的", "你记得把窗户关上，外面风大", "小区门口那条路又在修了，绕着走吧"]
han = lambda s: "".join(c for c in s if "\u4e00" <= c <= "\u9fff")


def resample(x, sr):
    x = np.asarray(x, np.float32)
    if sr == SR: return x
    if sr > SR:
        X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / sr); X[f > 7600] = 0; x = np.fft.irfft(X, len(x))
    n = int(len(x) * SR / sr)
    return np.interp(np.arange(n) * sr / SR, np.arange(len(x)), x).astype(np.float32)


_tts = {}
def tts(name):
    if name not in _tts:
        if name == "aishell3":
            d = TTS / "vits-icefall-zh-aishell3"
            m = sherpa_onnx.OfflineTtsModelConfig(vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=str(d / "model.onnx"), lexicon=str(d / "lexicon.txt"), tokens=str(d / "tokens.txt")), num_threads=THR)
            fst = ",".join(str(f) for f in sorted(d.glob("*.fst")) if "heteronym" not in f.name)
            _tts[name] = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(model=m, rule_fsts=fst, max_num_sentences=1))
        else:
            was, engine.M = engine.M, TTS
            try: _tts[name] = engine.make_tts(name, THR)
            finally: engine.M = was
    return _tts[name]
def speak(voice, text, speed=1.0):
    fam, sid = voice.split(":")
    a = tts(fam).generate(text, sid=int(sid), speed=speed)
    return resample(a.samples, a.sample_rate)


def mix(x, snr, babble, rng):
    """前后各垫 0.2 秒；嗡嗡声加一点粉红噪声，按说话声的平均功率算信噪比（跟第一轮一样）。"""
    x = np.concatenate([np.zeros(3200, np.float32), x, np.zeros(3200, np.float32)])
    if snr is not None:
        at = int(rng.integers(len(babble) - len(x))); b = babble[at:at + len(x)]
        w = np.fft.rfft(rng.standard_normal(len(x))); w /= np.sqrt(np.maximum(np.arange(len(w)), 1)); p = np.fft.irfft(w, len(x))
        n = b / (b.std() + 1e-9) + 0.5 * p / (p.std() + 1e-9)
        x = x + n / n.std() * np.sqrt((x[np.abs(x) > 1e-4] ** 2).mean() / 10 ** (snr / 10))
    return (x / max(1.0, np.abs(x).max() / 0.95)).astype(np.float32)


class Spy:
    """识别器照常用，只是把最后那条流留下来，好看它原样吐出来的字和把握。"""
    def __init__(self, rec): self.rec, self.last = rec, None
    def create_stream(self, **k): self.last = self.rec.create_stream(**k); return self.last
    def decode_stream(self, s): self.rec.decode_stream(s)


def listen(asr, x, words):
    """words=None：什么热词都不给，也不改字。其余走软件自己的 set_words + transcribe（跟 server.transcribe 一样）。"""
    if words is None:
        t = time.perf_counter(); s = asr.rec.rec.create_stream(); s.accept_waveform(SR, x); asr.rec.rec.decode_stream(s); r = s.result; final = r.text.strip()
    else:
        asr.set_words(tuple(words)); t = time.perf_counter(); final = engine.transcribe(asr, x); r = asr.rec.last.result
    ms = (time.perf_counter() - t) * 1e3
    return [r.text.strip(), list(r.tokens), [round(float(p), 4) for p in r.ys_log_probs], final, round(ms, 1)]


def make_asr(threads=1):
    asr = engine.make_asr(threads, "local_xasr"); assert asr.name == "local_xasr"; asr.rec = Spy(asr.rec); return asr


def prepare(out):
    out.mkdir(parents=True, exist_ok=True); asr = make_asr(4); rep = {}
    pool = [f"kokoro:{i}" for i in range(3, 103)] + [f"aishell3:{i}" for i in range(174)] + ["melo:0"]
    import difflib
    for v in pool:
        sc = []
        for s in CAL:
            try: x = mix(speak(v, s), None, None, None)
            except Exception as e: print(v, e); sc = [0]; break
            h, r = han(listen(asr, x, None)[0]), han(s)
            sc.append(sum(b.size for b in difflib.SequenceMatcher(None, r, h, autojunk=False).get_matching_blocks()) / len(r))
        rep[v] = round(float(np.mean(sc)), 4)
    good = [v for v in pool if rep[v] >= 0.9]
    n = 40 * SR; b = np.zeros(n, np.float32); rng = np.random.default_rng(7); kk = [v for v in good if v.startswith("kokoro")]
    for i, s in enumerate(BAB):
        x = speak(kk[i * len(kk) // len(BAB)], s, 0.9 + 0.05 * i); x = np.tile(x / (np.std(x) + 1e-9), n // len(x) + 2); b += x[int(rng.integers(len(s) * 500)):][:n]
    np.save(out / "babble.npy", (b / np.abs(b).max() * 0.9).astype(np.float32))
    json.dump(dict(score=rep, good=good), open(out / "voices.json", "w"), indent=0)
    for f in ("kokoro", "aishell3", "melo"): print(f, sum(v.startswith(f) for v in good), "/", sum(v.startswith(f) for v in pool))


def cast(item, good):
    """每句 4 段：两个不同的 kokoro 说话人、一个 aishell3 说话人、一个 melo；哪一家没有合格的，就由 kokoro 补上。"""
    rng = np.random.default_rng(zlib.crc32(f"r2|{item}".encode())); fam = {f: [v for v in good if v.startswith(f)] for f in ("kokoro", "aishell3", "melo")}
    k = [fam["kokoro"][i] for i in rng.permutation(len(fam["kokoro"]))]; out = [k.pop(), k.pop()]
    for f in ("aishell3", "melo"): out.append(fam[f][int(rng.integers(len(fam[f])))] if fam[f] else k.pop())
    return [(v, (0.9, 1.0, 1.15)[int(rng.integers(3))]) for v in out]


def shard(kn, qf, prep, out):
    import soundfile as sf
    k, n = map(int, kn.split("/")); out.mkdir(parents=True, exist_ok=True); (out / "wav").mkdir(exist_ok=True)
    good = json.load(open(prep / "voices.json"))["good"]; bab = np.load(prep / "babble.npy"); asr = make_asr(1)
    with open(out / f"r2_{k:03d}.jsonl", "w", encoding="utf-8") as g:
        for q in json.load(open(qf, encoding="utf-8"))["items"]:
            if q["item"] % n != k: continue
            for j, (v, sp) in enumerate(cast(q["item"], good)):
                x0 = speak(v, q["text"], sp); sf.write(out / "wav" / f"{q['item']:04d}_{j}.flac", x0, SR); rng = np.random.default_rng(zlib.crc32(f"r2|{q['item']}|{j}".encode()))
                for s, snr in (("静", None), ("5分贝", 5), ("0分贝", 0)):
                    x = mix(x0, snr, bab, rng)
                    r = {c: listen(asr, x, w) for c, w in (("全无", None), ("没有", ()), *((c, q["ctx"][c]) for c in ("无关", "帮忙", "误导", "都有")))}
                    g.write(json.dumps(dict(clip=f"{q['item']:04d}_{j}_{s}", item=q["item"], voice=v, speed=sp, noise=s, sec=round(len(x) / SR, 2), peak=round(float(np.abs(x).max()), 3), r=r), ensure_ascii=False) + "\n"); g.flush()


def timing(qf, out):
    """两遍要多花多少时间。声音用软件默认带的嗓音念 150 句；只有这一个程序在跑。"""
    out.mkdir(parents=True, exist_ok=True); Q = json.load(open(qf, encoding="utf-8"))["items"]; Q = Q[:: max(1, len(Q) // 150)][:150]
    voice = engine.make_tts("matcha-zh-en", 2); X = [mix(resample((a := voice.generate(q["text"], sid=0, speed=1.0)).samples, a.sample_rate), None, None, None) for q in Q]; res = []
    for th in (2, 1):
        asr = make_asr(th)
        for q, x in list(zip(Q, X))[:5]: listen(asr, x, q["ctx"]["误导"])
        for q, x in zip(Q, X):
            one = listen(asr, x, q["ctx"]["误导"])[4]
            asr.set_words(tuple(q["ctx"]["误导"])); t = time.perf_counter(); a = engine.transcribe(asr, x); asr.set_words(()); b = engine.transcribe(asr, x); two = (time.perf_counter() - t) * 1e3
            R = asr.rec.rec; t = time.perf_counter(); s = [R.create_stream(hotwords=h) for h in (asr._hot, asr._hot)]
            for z in s: z.accept_waveform(SR, x)
            R.decode_streams(s); batch = (time.perf_counter() - t) * 1e3
            res.append(dict(threads=th, sec=round(len(x) / SR, 2), one=one, two=round(two, 1), batch=round(batch, 1)))
    json.dump(dict(machine=platform.platform(), cpu=platform.processor(), cores=os.cpu_count(), rows=res), open(out / f"time_{platform.system()}.json", "w"))
    for th in (2, 1):
        r = [x for x in res if x["threads"] == th]; print(th, "线程", {k: (round(float(np.median([x[k] for x in r])), 1), round(float(np.percentile([x[k] for x in r], 95)), 1)) for k in ("sec", "one", "two", "batch")})


a = sys.argv
if __name__ == "__main__":
    if a[1] == "prepare": prepare(Path(a[2]))
    elif a[1] == "shard": shard(a[2], a[3], Path(a[4]), Path(a[5]))
    elif a[1] == "time": timing(a[2], Path(a[3]))
