# -*- coding: utf-8 -*-
"""给词包把关：一个词现在听不对、加进去能听对、又不害别的话，才收。候选词在 tests/words/candidates.txt。

    python scripts/words_eval.py make 录音目录 --voice kokoro --set tune --part 0/8     # 合成录音（挑词用 tune，最后考试用 exam）
    python scripts/words_eval.py make 录音目录 --voice mac --set exam --texts 句子.txt   # 平常话，每行一句
    python scripts/words_eval.py hear 录音目录 --more 词表.txt --out 结果.jsonl          # 识别；--more 是要加进去的词，--own 是当成用户自己登记的

挑词和考试用的嗓音、句子都不一样，考试的成绩才算数。全是合成的声音，比真人清楚，只用来比较改动前后。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

CARRIERS = {
    ("tune", "app"): ("打开{}", "我想问一下{}怎么用"),
    ("tune", "term"): ("什么是{}", "帮我查一下{}的资料"),
    ("exam", "app"): ("帮我搜一下{}", "昨天我用{}弄了一下午"),
    ("exam", "term"): ("给我讲讲{}", "他刚才提到了{}这件事"),
}
MAC = ("Tingting", "Eddy (中文（中国大陆）)", "Flo (中文（中国大陆）)", "Reed (中文（中国大陆）)", "Shelley (中文（中国大陆）)", "Sandy (中文（中国大陆）)")


def candidates():
    """→ [(包, 类, 词)]，重复的只留第一次。"""
    out, seen, pack, kind = [], set(), "", ""
    for ln in (ROOT / "tests" / "words" / "candidates.txt").read_text(encoding="utf-8").splitlines():
        if ln.startswith("# == "):
            pack, kind = ln[5:].split()
        elif ln and ln[0] != "#":
            for w in ln.split("、"):
                if w and w.lower() not in seen:
                    seen.add(w.lower())
                    out.append((pack, kind, w))
    return out


def aloud():
    """合成器不会念的名字 → 念起来一样的写法。"""
    return dict(ln.split("=", 1) for ln in (ROOT / "tests" / "words" / "say.txt").read_text(encoding="utf-8").splitlines() if ln and ln[0] != "#")


def save(path: Path, x: np.ndarray, sr: int) -> None:
    x = np.interp(np.arange(0, len(x), sr / 16000), np.arange(len(x)), x) if sr != 16000 else x
    x = np.concatenate([np.zeros(3200), x, np.zeros(3200)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def speaker(voice: str, which: str):
    """返回 念(文字, 第几句) → (声音, 采样率)。挑词和考试用的是不同的人。"""
    if voice in ("mac", "mac-tw"):      # mac-tw：台湾口音的那几个，另一批人
        where = "zh_TW" if voice == "mac-tw" else "zh_CN"
        have = subprocess.run(["say", "-v", "?"], capture_output=True, encoding="utf-8").stdout
        names = [re.split(rf"\s{{2,}}|\s(?={where})", ln)[0].strip() for ln in have.splitlines() if where in ln]
        print("系统嗓音：", names, flush=True)
        assert names, "这台机器没有普通话嗓音"

        def say(text, i):
            if voice == "mac-tw":      # 台湾的嗓音遇到简体字不出声，先换成繁体
                from Foundation import NSString
                text = str(NSString.stringWithString_(text).stringByApplyingTransform_reverse_("Hans-Hant", False))
            tmp = Path(tempfile.gettempdir()) / f"words-say-{os.getpid()}.wav"
            subprocess.run(["say", "-v", names[i % len(names)], "-o", str(tmp), "--data-format=LEI16@16000", text], check=True)
            with wave.open(str(tmp)) as w:
                return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768, 16000
        return say
    if voice == "melo":
        import sherpa_onnx
        d = ROOT / "models" / "vits-melo-tts-zh_en"
        t = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(num_threads=4, vits=sherpa_onnx.OfflineTtsVitsModelConfig(
            model=str(d / "model.onnx"), lexicon=str(d / "lexicon.txt"), tokens=str(d / "tokens.txt"), dict_dir=str(d / "dict")))))

        def say(text, i):
            a = t.generate(text, sid=0, speed=(1.0, 1.2)[i % 2])
            return np.asarray(a.samples, np.float32), a.sample_rate
        return say
    from unittest import mock
    sys.modules.setdefault("sounddevice", mock.MagicMock())      # 只合成不出声；云端机器没有声卡
    from talk import Voice
    v = Voice("matcha-zh-en" if voice == "matcha" else voice, 4, None)

    def say(text, i):
        if voice == "kokoro":      # 100 个中文嗓音：挑词用前 60 个，考试用后 40 个
            v.sid[voice] = 3 + (i * 7) % 60 if which == "tune" else 63 + (i * 7) % 40
        return v.say(text, (1.0, 1.2)[i % 2]), v.sr
    return say


def make(a) -> None:
    if a.texts:
        rows = [{"text": t.split("|")[0].strip(), "word": t.partition("|")[2].strip(), "pack": Path(a.texts).stem} for t in Path(a.texts).read_text(encoding="utf-8").splitlines() if t.strip() and t[0] != "#"]
    else:
        only = set(Path(a.only).read_text(encoding="utf-8").split("\n")) if a.only else None
        as_said = aloud()
        rows = [{"text": c.format(f" {as_said.get(w, w)} " if w.isascii() else w).strip(), "word": w, "pack": p} for p, k, w in candidates() if only is None or w in only
                for c in CARRIERS[a.set, k]]
    out, (k, n) = Path(a.dir), map(int, a.part.split("/"))
    out.mkdir(parents=True, exist_ok=True)
    say, t0 = speaker(a.voice, a.set), time.time()
    with open(out / f"list-{a.voice}-{Path(a.texts).stem if a.texts else a.set}-{k}.jsonl", "w", encoding="utf-8") as f:
        for i, r in enumerate(rows):
            if i % n != k:
                continue
            for rep in range(a.times):
                j = i * a.times + rep
                x, sr = say(r["text"], j)
                r = {**r, "wav": f"{a.voice}-{Path(a.texts).stem if a.texts else a.set}-{j:05d}.wav", "voice": a.voice}
                save(out / r["wav"], x, sr)
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{a.voice} {a.set} {a.part}：{time.time() - t0:.0f} 秒", flush=True)


def right(word: str, got: str) -> bool:
    from asr_eval import norm
    return norm(word) in norm(got)


def hear(a) -> None:
    import engine
    rec, d = engine.make_asr(a.threads), Path(a.dir)
    read = lambda p: tuple(w for w in Path(p).read_text(encoding="utf-8").split("\n") if w.strip()) if p else ()      # noqa: E731
    more, own = read(a.more), read(a.own)
    if more:
        import wordbook
        rec.set_more(more, wordbook.command)
    if own or a.screen:      # screen：这些词正显示在屏幕上
        rec.set_words((*own, *read(a.screen)), own=own)
    rows = [json.loads(ln) for p in sorted(d.glob("list-*.jsonl")) for ln in p.read_text(encoding="utf-8").splitlines()]
    rows = [r for r in rows if (not a.packs or r["pack"] in a.packs.split(","))]
    k, n = map(int, a.part.split("/"))
    words = {w: w for w in own}
    import heard
    import settings_store
    engine.transcribe(rec, np.zeros(16000, np.float32))
    ts = []
    with open(a.out, "w", encoding="utf-8") as f:
        for r in rows[k::n]:
            with wave.open(str(d / r["wav"])) as w:
                x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
            t = time.perf_counter()
            got = engine.transcribe(rec, x)
            if words:      # 跟语音服务里的 known_names 一样
                got = heard.apply(settings_store.apply_hotwords(got, words), words, heard.pinyin(), heard.common_word)
            ms = (time.perf_counter() - t) * 1000
            ts.append(ms)
            f.write(json.dumps({**r, "got": got, "ms": round(ms, 1), **({"ok": right(r["word"], got)} if r["word"] else {})}, ensure_ascii=False) + "\n")
    ts.sort()
    print(f"{a.out}：{len(ts)} 条，每条中位 {ts[len(ts) // 2]:.0f} 毫秒", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("do", choices=["make", "hear"])
    ap.add_argument("dir")
    ap.add_argument("--voice", default="matcha", choices=["matcha", "kokoro", "melo", "mac", "mac-tw"])
    ap.add_argument("--set", default="tune", choices=["tune", "exam"])
    ap.add_argument("--texts", default="", help="念这些句子（每行一句，可以写成 句子|该听对的词），不念候选词")
    ap.add_argument("--only", default="", help="只念这些候选词")
    ap.add_argument("--times", type=int, default=1, help="每句念几遍（换人）")
    ap.add_argument("--part", default="0/1")
    ap.add_argument("--more", default="")
    ap.add_argument("--own", default="")
    ap.add_argument("--screen", help="屏幕上的词，一行一个")
    ap.add_argument("--packs", default="")
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--out", default="out.jsonl")
    a = ap.parse_args()
    {"make": make, "hear": hear}[a.do](a)
