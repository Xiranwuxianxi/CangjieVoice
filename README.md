# AgentVoice — 给所有 agent 用的本地语音对话

纯 CPU、全本地、全机一份。麦克风一直在听（带回声消除，可随时插话），agent 通过 **MCP** 或 **`av` 命令**来“听”和“说”，桌面悬浮窗显示状态和字幕。

```
 agent（Claude Code / opencode / Codex / Gemini / pi …）
   │  MCP（stdio：av.cmd mcp）或 skill + av 命令
   ▼
 语音服务 server.py  127.0.0.1:8765（全机一份，独立于任何 agent 运行）
   麦克风 → WebRTC 回声消除 → Silero VAD → SenseVoice 识别
   文本 → Matcha（中文）/ Kokoro（含英文）合成 → 扬声器
   │  SSE 事件流
   ▼
 悬浮窗 agentvoice.exe（Tauri，3MB，置顶；负责拉起服务）
```

## 接入 agent

```powershell
python E:\Opc\AgentVoice\install.py --dry-run   # 预览会改哪些配置
python E:\Opc\AgentVoice\install.py             # 注册 MCP + 安装 skill（改前自动备份 *.bak-agentvoice）
python E:\Opc\AgentVoice\install.py --remove    # 撤销
```

- MCP 注册到：Claude Code（`~/.claude.json`）、opencode（`~/.config/opencode/opencode.json`）、Gemini CLI（`~/.gemini/settings.json`）、Codex（`~/.codex/config.toml`）。
- skill `agent-voice` 装到各 agent 的 skills 目录（含 pi）。
- 用法：对 agent 说“进入语音模式”。第一次调用语音工具时会自动弹出悬浮窗、启动服务（约 10 秒）。

MCP 工具：`voice_reply(text)` 说完接着听 · `voice_say(text)` 只说 · `voice_listen()` 只听 · `voice_status()` · `voice_history(limit, agent)` 取回对话记录。
命令行等价：`av reply "…"` · `av say "…"` · `av listen` · `av status` · `av start` · `av history [--limit N] [--agent 名字]`。

## 行为

- **一直在听**：不用按键。但只有 agent 处于语音对话中（最近 60 秒内调用过）时，听到的话才会交给 agent；平时你对别人说话、用语音输入法，都不会被送走。排队超过 30 秒的话会丢弃。
- **随时插话**：agent 说话时你开口超过约 0.4 秒，服务会先识别这一段，确认是新内容（不是回声）就让 agent 停下，并把你的话交给它。
- **回声消除**：WebRTC AEC3（livekit 包）。另有两层兜底：识别结果和 agent 刚说的话高度重合的当回声丢弃；agent 说话时冒出的单个英文词当杂音丢弃。
- **全机一份**：悬浮窗单实例；服务通过 WMI 启动，不属于任何 agent 的进程树，agent 退出不会把它带走。关闭悬浮窗会同时关闭它拉起的服务。
- **对话记录**：真正进入对话的用户发言（含打断）和 agent 回复存到 `history/YYYY-MM-DD.jsonl`（结构化）和 `history/YYYY-MM-DD.md`（按会话分节），服务启动时回载当天记录。接口 `GET /history?limit=&agent=&session=current&format=json|md`，`POST /control` 的 `new_session` / `clear_history`（只清内存视图，不删文件）。悬浮窗点“记录 ▾”展开本次会话，可复制或开新会话。`server.py --no-history` 不落盘，`--history-dir` 换目录。`history/` 已加入 `.gitignore`。
- **隐私**：识别全部在本机，结果只交给正在语音对话的 agent，不上传；除上面的对话记录文件外不写盘（不存录音）。

## 实测（i5-13500H，16G，电源方案“静音办公/限制睿频”）

| 指标 | 结果 |
|---|---|
| 说完 → 开口（不含 agent 思考） | 复读测试 1.1–1.4 s；按组成估算可到 0.6–0.8 s（等静音 0.4 + 识别 0.1–0.25 + 首段合成 0.2） |
| 真实 agent 端到端（pi + deepseek-flash） | 2.1–3.5 s，大部分是模型思考和工具调用 |
| 识别准确度 | 真人录音字错率 3.6% |
| 内存 | 服务约 1.1 GB；悬浮窗约 25–90 MB |
| 待机 CPU | ≈ 0% |
| 回声消除（合成测试） | 纯回声能量降到 1/10，插话识别完整 |
| 回声消除（本机外放实测） | 冷启动和收敛后均无误打断 |

**尚未验证**：真人在 agent 外放说话时插话（需要你实际说一句试试）；戴耳机场景；长时间（数小时）稳定性。

## 已知问题

- 中文里夹的英文单词有时会识别错（“Python”→“pyython”）。
- Matcha 只有一个女声；Kokoro 音色可用环境变量 `AV_KOKORO_SID` 换。
- 本机 Rust 1.86 低于最新 Tauri 要求，编译时需 `CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=fallback`。

## 从零搭建

```powershell
cd E:\Opc\AgentVoice
D:\develop\miniconda\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
bash scripts/download_models.sh                     # 约 800 MB
cd app; npm install; $env:CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS="fallback"; npx tauri build --no-bundle
```

## 文件

| 文件 | 作用 |
|---|---|
| `server.py` | 语音服务（HTTP + SSE，麦克风/扬声器/打断/队列） |
| `engine.py` | 模型加载、识别、合成 |
| `aec.py` | 回声消除封装 |
| `talk.py` | 早期单机原型；`Player`/`Voice` 被服务复用 |
| `av.py` / `av` / `av.cmd` | 命令行与 stdio MCP 服务器（仅标准库） |
| `skill/agent-voice/SKILL.md` | skill 模板（安装时填入路径） |
| `install.py` | 接入各 agent（MCP + skill） |
| `app/` | Tauri 悬浮窗 |
| `bench.py`、`results/` | 实测脚本与数据 |
