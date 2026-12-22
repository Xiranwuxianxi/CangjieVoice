#!/bin/sh
# 下载 CangjieVoice 用到的模型（来源：github.com/k2-fsa/sherpa-onnx releases），下载约 1.8GB，整理后约 1.1GB
set -e
cd "$(dirname "$0")/../models" 2>/dev/null || { mkdir -p "$(dirname "$0")/../models"; cd "$(dirname "$0")/../models"; }
B=https://github.com/k2-fsa/sherpa-onnx/releases/download
get() { [ -e "$2" ] || { echo "下载 $1"; curl -fSL -o "$(basename "$1")" "$B/$1"; case "$1" in *.tar.bz2) tar xjf "$(basename "$1")" && rm "$(basename "$1")";; esac; }; }
get asr-models/silero_vad.onnx silero_vad.onnx
get asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2 sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17
# 默认识别模型：中英混说更准（Apache-2.0，X-ASR）。上面的 SenseVoice 留作后备，也负责日语 / 韩语 / 粤语
get asr-models/sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03.tar.bz2 sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03
get tts-models/matcha-icefall-zh-en.tar.bz2 matcha-icefall-zh-en
get vocoder-models/vocos-16khz-univ.onnx vocos-16khz-univ.onnx
get tts-models/matcha-icefall-zh-baker.tar.bz2 matcha-icefall-zh-baker
get vocoder-models/vocos-22khz-univ.onnx vocos-22khz-univ.onnx
get tts-models/kokoro-multi-lang-v1_1.tar.bz2 kokoro-multi-lang-v1_1
rm -f sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/model.onnx  # 只用 int8 版
echo "模型就绪：$(pwd)"
