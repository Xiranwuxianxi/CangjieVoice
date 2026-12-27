"""公用：路径、合成声音、识别器。只读仓颉 Voice 的模型，自己的东西都写在本文件夹里。"""
import os, sys, subprocess, wave
from pathlib import Path
HERE = Path(__file__).resolve().parent
BASE = HERE.parent.parent
sys.dont_write_bytecode = True
os.environ["AV_DATA_DIR"] = str(HERE / "环境")          # models/ 里是指向原模型的链接，缓存写在自己这边
sys.path.insert(0, str(HERE / "代码快照"))
import numpy as np
import sherpa_onnx
SR = 16000


def save_wav(path, x):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    tmp.replace(path)


def load_wav(path):
    with wave.open(str(path)) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1, path
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def resample(x, sr):
    if sr == SR:
        return np.asarray(x, np.float32)
    n = int(len(x) * SR / sr)                             # 先低通再插值，免得混叠
    if sr > SR:
        X = np.fft.rfft(x); f = np.fft.rfftfreq(len(x), 1 / sr); X[f > 7600] = 0; x = np.fft.irfft(X, len(x))
    return np.interp(np.arange(n) * sr / SR, np.arange(len(x)), x).astype(np.float32)


def say(voice, text, rate, tmp):
    """macOS 自带嗓音，直接写进文件，不出声。"""
    import soundfile as sf
    f = f"{tmp}.aiff"
    subprocess.run(["/usr/bin/say", "-v", voice, "-r", str(rate), "-o", f, text], check=True, timeout=60)
    x, sr = sf.read(f, dtype="float32"); os.unlink(f)
    return resample(x if x.ndim == 1 else x.mean(axis=1), sr)


_tts = None
def matcha(text, speed):
    global _tts
    if _tts is None:
        import engine
        _tts = engine.make_tts("matcha-zh-en", 1)
    a = _tts.generate(text, sid=0, speed=speed)
    return resample(np.asarray(a.samples, np.float32), a.sample_rate)


def recognizer(score=2.0, threads=1):
    """和仓颉 Voice 一样的识别器设置（engine.XAsr），只有热词力度可调。"""
    import engine, asr_names
    enc, dec, join, tok, _ = (engine._p(engine.XASR_DIR, f) for f in engine.XASR_FILES)
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=enc, decoder=dec, joiner=join, tokens=tok, num_threads=threads, decoding_method="modified_beam_search",
        max_active_paths=8, modeling_unit="bpe", bpe_vocab=str(asr_names.ensure_vocab(engine.M / engine.XASR_DIR)),
        hotwords_score=score, provider="cpu")
    vocab = {ln.split(" ")[0] for ln in open(tok, encoding="utf-8")}
    return rec, vocab


def decode(rec, x, hot=""):
    s = rec.create_stream(hotwords=hot) if hot else rec.create_stream()
    s.accept_waveform(SR, np.asarray(x, np.float32)); rec.decode_stream(s); r = s.result
    return r.text.strip(), list(r.tokens), [float(p) for p in r.ys_log_probs], [float(t) for t in r.timestamps]
