# AgentVoice — 本地语音对话引擎（原型）

纯 CPU、全本地：麦克风 → 语音检测(VAD) → 识别(ASR) → agent → 合成(TTS) → 扬声器。
agent 本身（OpenAI 等）在外部，本地只负责“听”和“说”。

## 选型（2026-12-20 在本机实测后确定）

| 环节 | 模型 | 大小 | 说明 |
|---|---|---|---|
| VAD | Silero VAD | 0.6 MB | 判断有没有人在说话 |
| ASR | SenseVoice-Small int8 | 230 MB | 中英粤日韩，带标点和数字规整 |
| TTS（中文） | Matcha zh-baker + Vocos | 72+52 MB | 极快，单一女声，**不会念英文** |
| TTS（含英文的句子） | Kokoro v1.1 fp32 | 330 MB | 中英混读准，较慢 |

运行框架：sherpa-onnx 2.0.4（Python）。`--tts auto` 自动按句子分配给 Matcha / Kokoro。

## 实测结果（i5-13500H，16G，电源方案“静音办公/限制睿频”，4 线程）

| 指标 | 结果 | 目标 |
|---|---|---|
| 说完 → agent 开口（echo agent，不含 LLM 思考） | **1.14–1.37 s** | ≤ 1.5 s ✅ |
| 识别 3 秒短句 | 0.42–0.58 s | — |
| 识别准确度（真人录音 13.7s） | 字错率 3.6% | ≤ 5–8% ✅ |
| 合成首段 Matcha / Kokoro | 0.19 s / 1.8 s | ≤ 0.5 s（Kokoro ❌） |
| 合成回环字错率 Matcha / Kokoro / Melo | 3.8% / 1.2% / 2.4% | — |
| 峰值内存（auto：ASR+VAD+Matcha+Kokoro） | **1.1 GB** | ≤ 2–3 GB ✅ |
| 待机监听 CPU | ≈ 0%（整机 0.01%） | < 5% ✅ |
| 处理时 CPU 峰值 | 44% 整机，持续 < 1 s | — |

被淘汰：Kokoro int8（RTF 4.2，比实时慢 4 倍，首段 8–18 s）、Melo（首段 1.6 s，不如 Matcha 快、不如 Kokoro 准）。
原始数据见 `results/bench-*.json`，合成样音 `results/tts_*.wav`，三轮对话录音 `results/talk_3turns.wav`。

**已知问题**
- SenseVoice 对中文里夹的英文单词会写错（“Python”→“pyython”）。
- Matcha 只有一个女声，Kokoro 中文音色可用 `--sid` 换（默认 50，环境变量 `AV_KOKORO_SID`）。
- 没有回声消除：外放时用半双工（agent 说话时不听）；想随时打断请戴耳机加 `--barge-in`。
- 尚未用真实麦克风和真实 LLM 测过，以上延迟不含 agent 思考时间。

## 运行

```powershell
cd E:\Opc\AgentVoice
.venv\Scripts\python.exe talk.py --agent echo                 # 复读，测麦克风和喇叭
$env:OPENAI_API_KEY="..."; .venv\Scripts\python.exe talk.py --agent openai   # 可选 OPENAI_BASE_URL / AV_MODEL
.venv\Scripts\python.exe talk.py --agent cmd --cmd "codex exec -"            # 任意命令行 agent
.venv\Scripts\python.exe bench.py --tts matcha,kokoro --threads 4            # 重跑实测
```

`--mic N` 选麦克风（`.venv\Scripts\python.exe -m sounddevice` 列设备；本机有 UGREEN USB 麦克风）。
测试用：`--wav 录音.wav --out 回复.wav` 用文件代替麦克风/扬声器。

## 文件

- `engine.py` 模型加载与识别/合成封装
- `talk.py` 实时对话原型
- `bench.py` 实测脚本
- `models/` 模型（约 900 MB，来源 github.com/k2-fsa/sherpa-onnx releases）
