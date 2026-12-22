# -*- coding: utf-8 -*-
"""语音识别评测：把 tests/asr_phrases.txt 用本机系统语音合成录音，再逐句识别、分类计分。

    .venv\\Scripts\\python.exe scripts/asr_eval.py --make      # 合成录音（Windows 自带中文语音，约 2 分钟，只需一次）
    .venv\\Scripts\\python.exe scripts/asr_eval.py             # 评测当前识别模型
    .venv\\Scripts\\python.exe scripts/asr_eval.py --engine local_sensevoice --bad

计分：[] 里的关键词全部听对算一句通过。比较前统一大小写、标点、空格和数字写法。
“名单内 / 名单外”是指英文名在不在 asr_names.COMMON_NAMES 里：名单外的成绩才说明没见过的词听得怎么样。
合成语音比真人清楚，这里的分数用来比较改动前后，不等于真人说话的准确率。
"""
import argparse
import json
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import asr_names  # noqa: E402

PHRASES = ROOT / "tests" / "asr_phrases.txt"
PS = r"""
param($list, $out, $part, $parts)
Add-Type -A System.Speech
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
$v = New-Object System.Speech.Synthesis.SpeechSynthesizer
$zh = $v.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'zh-CN' } | Select-Object -First 1
$v.SelectVoice($zh.VoiceInfo.Name)
$i = 0
foreach ($l in (Get-Content $list -Encoding UTF8)) {
  if ($i % $parts -eq $part) { foreach ($r in 0,3) { $v.Rate = $r; $v.SetOutputToWaveFile((Join-Path $out ('{0:d3}_{1}.wav' -f $i,$r)), $f); $v.Speak($l) } }
  $i++
}
$v.Dispose()
"""


def phrases():
    cat, out = "", []
    for ln in PHRASES.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln.startswith("# =="):
            cat = re.sub(r"（.*", "", ln[4:].strip())
        elif ln and not ln.startswith("#"):
            out.append((cat, re.sub(r"[\[\]]", "", ln), re.findall(r"\[(.+?)\]", ln)))
    return out


def norm(s: str) -> str:
    s = re.sub(r"control", "ctrl", s.lower())
    s = asr_names.digits(s.replace("第", " 第 "))
    for a, b in (("贝塔", "beta"), ("阿尔法", "alpha"), ("西格玛", "sigma"), ("德尔塔", "delta"), ("西塔", "theta"), ("兰姆达", "lambda"), ("哔哩哔哩", "bilibili")):
        s = s.replace(a, b)
    s = re.sub(r"[零一二三四五六七八九两幺]", lambda m: str(asr_names._D[m.group()]), s)
    s = re.sub(r"(\d)点(\d)", r"\1.\2", s)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff.%]|\.(?!\d)", "", s)


def load(p) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def make(out: Path, items):
    out.mkdir(parents=True, exist_ok=True)
    (out / "list.txt").write_text("\n".join(t for _, t, _ in items), encoding="utf-8")
    (out / "make.ps1").write_text(PS, encoding="utf-8-sig")
    ps = [subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(out / "make.ps1"),
                            str(out / "list.txt"), str(out), str(i), "4"]) for i in range(4)]
    if any(p.wait() for p in ps):
        raise SystemExit("合成失败：需要 Windows 自带的中文语音")


def make_local(out: Path, items, part: str, voice: str):
    """用本机的语音合成录音。matcha 是一个固定嗓音；kokoro 每句换一个说话人（100 个中文嗓音轮着来）。"""
    from talk import Voice
    out.mkdir(parents=True, exist_ok=True)
    v, (k, n) = Voice("matcha-zh-en" if voice == "matcha" else voice, 2, None), map(int, part.split("/"))
    for i, (_, text, _) in enumerate(items):
        for r, speed in ((0, 1.0), (3, 1.25)) if i % n == k else ():
            if voice == "kokoro":
                v.sid[voice] = 3 + (i * 7 + r) % 100
            x = v.say(text, speed)
            x = np.interp(np.arange(0, len(x), v.sr / 16000), np.arange(len(x)), x)
            x = np.concatenate([np.zeros(3200), x, np.zeros(3200)])
            with wave.open(str(out / f"{i:03d}_{r}.wav"), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
                w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--make", action="store_true")
    ap.add_argument("--voice", default="system", choices=["system", "matcha", "kokoro"], help="录音用哪个嗓音")
    ap.add_argument("--wav", default="")
    ap.add_argument("--engine", default="")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--noise", type=float, default=0.0, help="叠加白噪声的强度，如 0.01")
    ap.add_argument("--part", default="0/1", help="分片并行，如 0/2")
    ap.add_argument("--bad", action="store_true", help="列出没听对的句子")
    ap.add_argument("--words", default="", help="模拟屏幕上的名字：每行一个词的文件")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    items, out = phrases(), Path(a.wav or ROOT / "scratch" / ("asr_eval" if a.voice == "system" else "asr_eval_" + a.voice))
    if a.make:
        make(out, items) if a.voice == "system" else make_local(out, items, a.part, a.voice)
        print(f"已合成 {len(items)} 句 × 2 种语速 → {out}")
        return
    import engine
    rec = engine.make_asr(a.threads, a.engine or None)
    k, n = map(int, a.part.split("/"))
    known = {re.sub(r"[^a-z]", "", w.lower()) for w in asr_names.COMMON_NAMES}

    def listed(w):
        en = re.sub(r"[^a-z]", "", w.lower())
        return en in known if en else any(z in w or w in z for z in asr_names.COMMON_ZH)

    g, rows, ts = np.random.default_rng(0), [], []
    if a.words and hasattr(rec, "set_words"):
        rec.set_words(Path(a.words).read_text(encoding="utf-8").split("\n"))
    engine.transcribe(rec, np.zeros(16000, np.float32))
    for i, (cat, text, keys) in enumerate(items):
        if i % n != k:
            continue
        for r in (0, 3):
            x = load(out / f"{i:03d}_{r}.wav")
            if a.noise:
                x = x + g.normal(0, a.noise, len(x)).astype(np.float32)
            t = time.perf_counter()
            y = engine.transcribe(rec, x)
            ts.append(time.perf_counter() - t)
            miss = [w for w in keys if norm(w) not in norm(y)]
            c = cat
            if cat in ("中英混说", "难词", "怪词"):
                c += "·名单内" if all(listed(w) for w in keys) else "·名单外"
            rows.append({"cat": c, "text": text, "got": y, "ok": not miss, "miss": miss, "rate": r})
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    report(rows, ts, a.bad)


def report(rows, ts=(), bad=False):
    cats = list(dict.fromkeys(r["cat"] for r in rows))
    for c in cats:
        rs = [r for r in rows if r["cat"] == c]
        print(f"{c}：{sum(r['ok'] for r in rs)}/{len(rs)}（{100 * sum(r['ok'] for r in rs) / len(rs):.0f}%）")
        for r in rs if bad else ():
            if not r["ok"]:
                print(f"    {r['text']} → {r['got']}")
    ok = sum(r["ok"] for r in rows)
    print(f"合计：{ok}/{len(rows)}（{100 * ok / len(rows):.1f}%）")
    if len(ts):
        ts = sorted(ts)
        print(f"每句耗时：中位 {ts[len(ts) // 2] * 1e3:.0f} ms，九成在 {ts[int(len(ts) * .9)] * 1e3:.0f} ms 内")


if __name__ == "__main__":
    main()
