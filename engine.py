"""AgentVoice 语音引擎：VAD + ASR + TTS，纯 CPU（sherpa-onnx）。

被 bench.py（实测）和 talk.py（实时对话原型）共用。
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import sherpa_onnx

ROOT = Path(__file__).resolve().parent
M = ROOT / "models"
SR = 16000  # ASR / VAD 采样率


def _min_silence(default: float = 0.32) -> float:
    """说完后静音多久算一句结束（秒）。环境变量 AV_MIN_SILENCE 可覆盖（限制在 0.1–2.0）；默认 0.32（原 0.4），断句更快。"""
    try:
        v = float(os.environ.get("AV_MIN_SILENCE", "") or default)
    except ValueError:
        return default
    return min(2.0, max(0.1, v))


MIN_SILENCE = _min_silence()


def _p(*parts) -> str:
    p = M.joinpath(*parts)
    if not p.exists():
        raise FileNotFoundError(p)
    return str(p)


def make_vad(min_silence: float = MIN_SILENCE) -> sherpa_onnx.VoiceActivityDetector:
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = _p("silero_vad.onnx")
    cfg.silero_vad.threshold = 0.5
    cfg.silero_vad.min_silence_duration = min_silence  # 说完后静音多久算一句结束
    cfg.silero_vad.min_speech_duration = 0.25
    cfg.silero_vad.max_speech_duration = 20
    cfg.sample_rate = SR
    cfg.num_threads = 1
    return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)


def make_asr(threads: int = 2) -> sherpa_onnx.OfflineRecognizer:
    d = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=_p(d, "model.int8.onnx"),
        tokens=_p(d, "tokens.txt"),
        num_threads=threads,
        use_itn=True,  # 输出带标点、数字
        language=os.environ.get("AV_ASR_LANG", "zh"),  # auto 会把杂音识别成日文/韩文，固定中文更稳（仍能识别夹杂的英文）
    )


def transcribe(rec, samples: np.ndarray, sr: int = SR) -> str:
    s = rec.create_stream()
    s.accept_waveform(sr, samples)
    rec.decode_stream(s)
    return s.result.text.strip()


# ---------------- TTS ----------------
def _fsts(d: str) -> str:
    return ",".join(str(f) for f in sorted((M / d).glob("*.fst")) if "heteronym" not in f.name)


TTS_NAMES = ["matcha", "melo", "kokoro", "kokoro-int8"]


def make_tts(name: str = "matcha", threads: int = 2) -> sherpa_onnx.OfflineTts:
    if name in ("kokoro", "kokoro-int8"):
        d, f = ("kokoro-multi-lang-v1_1", "model.onnx") if name == "kokoro" else ("kokoro-int8-multi-lang-v1_1", "model.int8.onnx")
        model = sherpa_onnx.OfflineTtsModelConfig(
            kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                model=_p(d, f),
                voices=_p(d, "voices.bin"),
                tokens=_p(d, "tokens.txt"),
                data_dir=_p(d, "espeak-ng-data"),
                dict_dir=_p(d, "dict"),
                lexicon=_p(d, "lexicon-us-en.txt") + "," + _p(d, "lexicon-zh.txt"),
            ),
            num_threads=threads,
        )
    elif name == "melo":
        d = "vits-melo-tts-zh_en"
        model = sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=_p(d, "model.onnx"),  # 包里的 model.int8.onnx 是 git-lfs 指针，不可用
                lexicon=_p(d, "lexicon.txt"),
                tokens=_p(d, "tokens.txt"),
                dict_dir=_p(d, "dict"),
            ),
            num_threads=threads,
        )
    elif name == "matcha":
        d = "matcha-icefall-zh-baker"
        model = sherpa_onnx.OfflineTtsModelConfig(
            matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                acoustic_model=_p(d, "model-steps-3.onnx"),
                vocoder=_p("vocos-22khz-univ.onnx"),
                lexicon=_p(d, "lexicon.txt"),
                tokens=_p(d, "tokens.txt"),
                dict_dir=_p(d, "dict"),
            ),
            num_threads=threads,
        )
    else:
        raise ValueError(name)
    cfg = sherpa_onnx.OfflineTtsConfig(model=model, rule_fsts=_fsts(d), max_num_sentences=1)
    return sherpa_onnx.OfflineTts(cfg)


# kokoro v1.1 中文女声 zf_001 的 sid（见模型包说明，默认取一个中文音色）
_K = int(os.environ.get("AV_KOKORO_SID", "50"))
DEFAULT_SID = {"kokoro": _K, "kokoro-int8": _K, "melo": 0, "matcha": 0}
