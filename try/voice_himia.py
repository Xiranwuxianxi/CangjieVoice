"""HI-MIA（Apache-2.0）测试集：真录的“你好，米雅”，近处麦克风登记，隔着 1 / 3 / 5 米的阵列（只取一路）来认。只存声纹，出一个文件。
voice_himia.py 模型A 模型B 输出.npz"""
import collections, io, json, os, re, subprocess, sys, tarfile, types
from multiprocessing import Pool
from pathlib import Path
import numpy as np
import soundfile as sf
import soxr
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.modules.setdefault("sounddevice", types.ModuleType("sounddevice"))      # 云端没有声卡
import voices

RUN = []


def begin():
    RUN.extend(voices._open(Path(p), 0) for p in sys.argv[1:3])


def one(a):
    k, raw = a
    x, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
    x = x[:, 0] if sr == 16000 else soxr.resample(x[:, 0], sr, 16000).astype(np.float32)
    y, s = voices.speech(x)
    y = y[-voices.LONGEST * 16000:]
    return k, sr, s, [f(y) for f in RUN] if len(y) >= 4000 else None


if __name__ == "__main__":
    p = subprocess.Popen(["curl", "-sSf", "--retry", "3", "https://openslr.elda.org/resources/85/test.tar.gz"], stdout=subprocess.PIPE)
    text, rates, names, sec, A, B = {}, collections.Counter(), [], [], [], []

    def clips():
        with tarfile.open(fileobj=p.stdout, mode="r|gz") as t:
            for m in t:
                n = os.path.basename(m.name)
                if n.endswith(".wav") and ("_" not in n or re.search(r"_0?[01]\.wav$", n)):
                    yield n[:-4], t.extractfile(m).read()
                elif not n.endswith(".wav") and m.isfile():
                    text[n] = t.extractfile(m).read().decode("utf-8", "replace")
    with Pool(4, begin) as pool:
        for k, sr, s, e in pool.imap_unordered(one, clips(), 16):
            rates[sr] += 1
            if e is not None:
                names.append(k); sec.append(s); A.append(e[0]); B.append(e[1])
    print("rates", rates, "files", len(names), names[:6], {k: len(v) for k, v in text.items()})
    print(text.get("Readme.txt", "")[:1500])
    np.savez(sys.argv[3], sec=np.array(sec, np.float32), a=np.array(A, np.float16), b=np.array(B, np.float16))
    json.dump({"names": names, "trials": text.get("trials_mic", ""), "scp": text.get("wav.scp", "")[:3000]}, open(sys.argv[3].replace(".npz", ".json"), "w"))
