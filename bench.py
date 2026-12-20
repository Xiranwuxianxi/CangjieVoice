"""实测：内存、识别延迟/准确度、合成首包延迟、待机 CPU、端到端估算。

用法：.venv/Scripts/python.exe bench.py [--tts kokoro|melo|both] [--threads 2]
结果写到 results/bench-<tts>.json
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import numpy as np
import psutil
import soundfile as sf

import engine

PROC = psutil.Process()
OUT = engine.ROOT / "results"
OUT.mkdir(exist_ok=True)

# 真人录音（来自本机声音克隆项目的参考音频，文本已知）
HUMAN = [
    (
        Path("D:/develop/voice-clone/refs/male-v5-13s.wav"),
        "实践出真知。深度学习、神经网络、注意机制，这些词听起来复杂，拆开来看就是在做一件事：让机器学会找规律。百分之八十七点五的用户表示满意。",
    )
]

# agent 常见回复句（不含数字，避免 ITN 格式差异影响字错率）
SENTS = [
    "好的，我已经把这个问题记下来了，稍后会通知你。",
    "这个方案的主要风险在于内存占用，我们需要先做实测。",
    "请问你想先处理哪一个任务？",
    "我刚刚检查了代码，发现有一个函数没有处理空值的情况。",
    "今天的会议改到下午了，地点还是在三楼会议室。",
    "你可以试试重新启动应用，如果还不行，再告诉我。",
    "语音识别的结果已经同步到文档里了。",
    "我们用 Python 写了一个简单的测试脚本。",
]


def rss_mb() -> float:
    return PROC.memory_info().rss / 2**20


def norm(t: str) -> str:
    t = t.lower()
    t = t.replace("百分之八十七点五", "87.5%")
    return re.sub(r"[\s，。、：；？！,.:;?!\"'“”‘’（）()\-]", "", t)


def cer(ref: str, hyp: str) -> float:
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i, rc in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hc in enumerate(h, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (rc != hc))
    return d[len(h)] / max(len(r), 1)


def load_wav(p: Path):
    a, sr = sf.read(str(p), dtype="float32", always_2d=True)
    return a.mean(axis=1), sr


def bench_tts(name: str, threads: int, rec, res: dict):
    m0 = rss_mb()
    t = time.perf_counter()
    tts = engine.make_tts(name, threads)
    res[f"tts_{name}_load_s"] = round(time.perf_counter() - t, 2)
    res[f"tts_{name}_mem_mb"] = round(rss_mb() - m0)
    sid = engine.DEFAULT_SID[name]
    tts.generate("预热。", sid=sid)

    rows = []
    for s in SENTS:
        first = {}
        t0 = time.perf_counter()

        def cb(samples, progress, _f=first, _t0=t0):
            _f.setdefault("t", time.perf_counter() - _t0)
            return 1

        audio = tts.generate(s, sid=sid, speed=1.0, callback=cb)
        total = time.perf_counter() - t0
        wav = np.array(audio.samples, dtype=np.float32)
        dur = len(wav) / audio.sample_rate
        sf.write(str(OUT / f"tts_{name}_{len(rows)}.wav"), wav, audio.sample_rate)
        hyp = engine.transcribe(rec, wav, audio.sample_rate)
        rows.append(
            dict(text=s, first_chunk_s=round(first.get("t", total), 3), total_s=round(total, 3),
                 audio_s=round(dur, 2), rtf=round(total / dur, 3), asr=hyp, cer=round(cer(s, hyp), 3))
        )
        print(f"  [{name}] 首包 {rows[-1]['first_chunk_s']:.2f}s RTF {rows[-1]['rtf']:.2f} CER {rows[-1]['cer']:.2f} | {hyp}")
    res[f"tts_{name}"] = rows
    res[f"tts_{name}_first_chunk_avg_s"] = round(np.mean([r["first_chunk_s"] for r in rows]), 3)
    res[f"tts_{name}_rtf_avg"] = round(np.mean([r["rtf"] for r in rows]), 3)
    res[f"loopback_{name}_cer_avg"] = round(np.mean([r["cer"] for r in rows]), 3)
    return tts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tts", default="matcha,melo,kokoro")
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args()
    psutil.cpu_percent(None)
    res = {"cpu": "i5-13500H", "threads": a.threads, "base_mem_mb": round(rss_mb())}

    # ---- VAD + ASR 加载 ----
    m0 = rss_mb(); t = time.perf_counter()
    vad = engine.make_vad()
    rec = engine.make_asr(a.threads)
    res["asr_vad_load_s"] = round(time.perf_counter() - t, 2)
    res["asr_vad_mem_mb"] = round(rss_mb() - m0)
    engine.transcribe(rec, np.zeros(16000, np.float32))  # 预热

    # ---- ASR：真人录音 ----
    for p, ref in HUMAN:
        if not p.exists():
            continue
        wav, sr = load_wav(p)
        t = time.perf_counter()
        hyp = engine.transcribe(rec, wav, sr)
        dt = time.perf_counter() - t
        dur = len(wav) / sr
        res["asr_human"] = dict(file=p.name, audio_s=round(dur, 2), latency_s=round(dt, 3),
                                rtf=round(dt / dur, 4), ref=ref, hyp=hyp, cer=round(cer(ref, hyp), 3))
        print(f"ASR 真人 {dur:.1f}s 音频 → {dt*1000:.0f}ms, CER {res['asr_human']['cer']:.3f}\n  {hyp}")

    # ---- ASR：典型 3 秒短句延迟（用于端到端估算）----
    n3 = np.random.default_rng(0).normal(0, 0.01, 48000).astype(np.float32)
    ts = []
    for _ in range(5):
        t = time.perf_counter(); engine.transcribe(rec, n3); ts.append(time.perf_counter() - t)
    res["asr_3s_latency_s"] = round(float(np.median(ts)), 3)

    # ---- 待机：持续监听麦克风时 VAD 的 CPU 开销 ----
    sil = np.random.default_rng(1).normal(0, 0.002, 16000 * 60).astype(np.float32)
    c0 = PROC.cpu_times(); t = time.perf_counter()
    for i in range(0, len(sil), 512):
        vad.accept_waveform(sil[i:i + 512])
    c1 = PROC.cpu_times()
    cpu_s = (c1.user - c0.user) + (c1.system - c0.system)
    res["idle_listen_cpu_pct_of_one_core"] = round(cpu_s / 60 * 100, 2)
    res["idle_listen_cpu_pct_total"] = round(cpu_s / 60 * 100 / psutil.cpu_count(), 3)
    print(f"待机监听：每 60s 音频耗 CPU {cpu_s:.2f}s（约占整机 {res['idle_listen_cpu_pct_total']}%）")

    # ---- TTS + 回环（TTS→ASR）----
    names = engine.TTS_NAMES if a.tts == "all" else a.tts.split(",")
    for n in names:
        try:
            bench_tts(n, a.threads, rec, res)
        except Exception as e:  # 一个模型失败不影响另一个
            res[f"tts_{n}_error"] = repr(e)
            print(f"TTS {n} 失败: {e!r}")

    res["total_rss_mb"] = round(rss_mb())
    for n in names:
        if f"tts_{n}_first_chunk_avg_s" in res:
            # 端到端（不含 agent 思考）：VAD 判定说完 0.4s + 识别 + 合成首句
            res[f"e2e_{n}_s"] = round(0.4 + res["asr_3s_latency_s"] + res[f"tts_{n}_first_chunk_avg_s"], 2)
    (OUT / f"bench-{a.tts.replace(',', '_')}-t{a.threads}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps({k: v for k, v in res.items() if not isinstance(v, (list, dict))}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
