# CangjieVoice — 给所有 agent 用的本地语音对话

# 常用口令速查（含“看得见的鼠标点击”）

1. **要语音 + 悬浮窗**：说“启动 CangjieVoice”，一步拉起悬浮窗、语音服务并直接进入监听。
2. **要带虚拟光标的真实点击（前台，手动授权）**：说“我授权用 drive 模式，打开虚拟光标，点击 XXX”。用户 1.5 秒内动过键鼠会自动拦截；0.6 秒内双击 Esc 急停。
3. **要不抢键鼠的后台点击（不显示鼠标移动）**：说“用 background 模式后台点击 XXX”。Windows 优先使用 UIA Pattern 后台直调及 PostMessageW，不移动真实鼠标。

纯 CPU、全本地、全机一份。麦克风一直在听（带回声消除，可随时插话），agent 通过 **MCP** 或 **`av` 命令**来“听”和“说”，桌面悬浮窗显示状态和字幕。对话记录自动落盘，agent 可用 `voice_history` 取回写进聊天正文。代码按 Windows / macOS / Linux 三端编写（目前只在 Windows 上实测，见下文“跨平台”）。

```
 agent（Claude Code / opencode / Codex / Gemini / pi …）
   │  MCP（stdio：av.cmd mcp / av mcp）或 skill + av 命令
   ▼
 语音服务 server.py  127.0.0.1:8765（全机一份，独立于任何 agent 运行）
   麦克风 → WebRTC 回声消除 → Silero VAD → SenseVoice 识别
   文本 → Matcha（中文）/ Kokoro（含英文）合成 → 扬声器
   │  SSE 事件流
   ▼
 悬浮窗 cangjievoice(.exe)（Tauri，3MB，置顶；负责拉起服务）
```

## 接入 agent

> **给外部 Agent 用（推荐，免配任何 Key）**：运行 `python install.py` 一键注册 `agent-voice` + `agentvoice-desktop` 两个 MCP 后，Claude Code / OpenCode / Codex / Gemini CLI 直接获得语音对话 + 语义点击 + 虚拟光标 + 文件夹读写 + 文件上传 + 自动填表，**完全不需要配置 `DEEPSEEK_API_KEY` 或任何额外模型 Key**——外部 Agent 自己就是大脑。`desktop_status` 显示 `planner.mode = "agent_native"`、`key_required = false` 即为正常。
>
> **哪些可选功能才用到模型 Key**：仅当你想开启「AI 实时短承接（`smart_ack`）」、「脱离外部 Agent 独立运行 `av chat`」或「脱离外部 Agent 用 `desktop_run` 做复杂看图规划」时，才需要在 `http://127.0.0.1:8765/settings`（或 `av settings`）可选填写你自己的任意模型 URL + Key。不填完全不影响 MCP 正常使用。

```powershell
python path\to\CangjieVoice\install.py --dry-run   # 预览会改哪些配置
python path\to\CangjieVoice\install.py             # 注册 MCP + 安装 skill（改前自动备份 *.bak-agentvoice）
python path\to\CangjieVoice\install.py --remove    # 撤销
```

macOS / Linux：`python3 /path/to/CangjieVoice/install.py`，各 agent 注册的命令是仓库里的 `av`（安装时自动 `chmod +x`）；Windows 注册 `av.cmd`。

- MCP 注册到：Claude Code（`~/.claude.json`）、opencode（`~/.config/opencode/opencode.json`）、Gemini CLI（`~/.gemini/settings.json`）、Codex（`~/.codex/config.toml`）。
- skill `agent-voice` 装到各 agent 的 skills 目录（含 pi）。
- 用法：对 agent 说“进入语音模式”。第一次调用语音工具时会自动弹出悬浮窗、启动服务（约 10 秒）。
- 一句话启动：对 Agent 说「启动 CangjieVoice」即可一步拉起悬浮窗、语音服务并直接进入对话监听，不需要先启动再另说“开始语音”。

MCP 工具：`voice_reply(text)` 说完接着听 · `voice_say(text)` 只说 · `voice_listen()` 只听 · `voice_status()` · `voice_history(limit, agent)` 取回对话记录。
命令行等价：`av reply "…"` · `av say "…"` · `av listen` · `av status` · `av start` · `av history [--limit N] [--agent 名字]`。

## 双模式切换与热词纠偏

- **极速直连模式**：本机自带极速快脑接管语音对话，0-LLM 秒通道处理寒暄、音量、单步打开/打字/填表，多步桌面任务由流式规划器逐行执行 DSL，高危动作会通过语音问“确认执行吗？”。在悬浮窗胶囊按钮或设置页选择即可，切换时会自动拉起 / 干净终止 `fast_chat.py` 受管子进程。
- **外部 Agent 模式**：默认模式，由 Claude Code / OpenCode / Codex / Gemini CLI 等外部 Agent 通过 MCP 或 `av` 命令接管对话与桌面规划。
- **语音热词/人名纠偏**：在设置页「语音热词/人名纠偏」多行输入框里每行填写 `错词=正词`（例如 `廖云=药灵`），保存后解析成字典经 `PATCH /api/settings` 立即热生效；也可用命令行 `av hotword list`、`av hotword add 廖云 药灵`、`av hotword remove 廖云` 管理。

## 行为

- **一直在听**：不用按键。但只有 agent 处于语音对话中（最近 60 秒内调用过）时，听到的话才会交给 agent；平时你对别人说话、用语音输入法，都不会被送走。排队超过 30 秒的话会丢弃。
- **随时插话**：agent 说话时你开口超过约 0.4 秒，服务会先识别这一段，确认是新内容（不是回声）就让 agent 停下，并把你的话交给它。
- **回声消除**：WebRTC AEC3（livekit 包）。另有两层兜底：识别结果和 agent 刚说的话高度重合的当回声丢弃；agent 说话时冒出的单个英文词当杂音丢弃。
- **全机一份**：悬浮窗单实例；服务独立于 agent 的进程树（Windows 经 WMI 启动，macOS / Linux 用新会话 `start_new_session`），agent 退出不会把它带走。关闭悬浮窗会同时关闭它拉起的服务（Windows `taskkill /T`，macOS / Linux 向服务所在进程组发 `SIGTERM`）。
- **对话记录（持久化）**：真正进入对话的用户发言（含打断）和 agent 回复存到 `history/YYYY-MM-DD.jsonl`（结构化）和 `history/YYYY-MM-DD.md`（按会话分节），服务启动时回载当天记录。接口 `GET /history?limit=&agent=&session=current&format=json|md`，`POST /control` 的 `new_session` / `clear_history`（只清内存视图，不删文件）。悬浮窗点“记录 ▾”展开本次会话，可复制或开新会话。`server.py --no-history` 不落盘，`--history-dir` 换目录。`history/` 已加入 `.gitignore`。MCP 工具 `voice_history` / 命令 `av history` 返回 Markdown 纪要和当天 `.md` 文件路径；服务没在运行时直接读当天的 JSONL，不会把服务拉起来。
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

## 跨平台

| | Windows | macOS | Linux |
|---|---|---|---|
| 启动命令 | `av.cmd` | `av` | `av` |
| 虚拟环境 Python | `.venv\Scripts\pythonw.exe` / `python.exe` | `.venv/bin/python3` → `.venv/bin/python` → 系统 `python3` | 同 macOS |
| 悬浮窗 | `target/release/cangjievoice.exe` | `target/release/bundle/macos/CangjieVoice.app/Contents/MacOS/cangjievoice`，否则 `target/release/cangjievoice` | `target/release/cangjievoice` |
| 悬浮窗拉起服务 | 无控制台窗口（`CREATE_NO_WINDOW`） | 独立进程组（`process_group(0)`） | 同 macOS |

- `av`（POSIX shell）依次找 `.venv/bin/python3`、`.venv/bin/python`、`.venv/Scripts/python.exe`（Windows Git Bash）、系统 `python3`。
- 悬浮窗按顺序找项目根目录：环境变量 `AGENTVOICE_HOME` → 从可执行文件所在目录往上找 `server.py`（macOS 会从 `CangjieVoice.app/Contents/MacOS/` 一路往上）→ 从当前工作目录往上找。把 `.app` 拷到 `/Applications` 时请设置 `AGENTVOICE_HOME`。
- Tauri identifier 为 `local.agentvoice.desktop`，图标含 `icon.ico` / `icon.icns` / `icon.png`。
- **未实测**：macOS / Linux 上的编译和运行（Linux 编译 Tauri 需要 webkit2gtk 等系统库）；`sounddevice` 在这两个平台需要系统的 PortAudio。

## 第二阶段：桌面 GUI 控制（`desktop/`）

说一句话就能操作电脑界面。**核心定位：键鼠独立、互不干扰的后台助理**——网页任务（小红书发帖/上传、网页填表、搜索等）走纯标准库 CDP 独立后台浏览器 `desktop_web`（默认无头静默，零弹窗、零抢键鼠、`DOM.setFileInputFiles` 零弹窗直传 Arke/Explorer 文件夹素材）；本机软件优先走 `mode=background`（Windows UIA Pattern `Invoke/SetValue` 后台直调 + `PostMessageW`）；`drive` 模式内置 `GetLastInputInfo` 活跃保护（用户最近 1.5s 动过键鼠自动拦截，绝不抢鼠）。**作为 MCP 装给外部 Agent 时免配任何 API Key**：`desktop_web` / `desktop_click_element` / `desktop_upload_files` / `desktop_explorer` / `desktop_fill_form` / `desktop_type` / `desktop_act` 由宿主 Agent 直接驱动，`desktop_run` 的快通道（打开软件/网址/文件夹、滚屏、置顶窗口、快捷键、自动填表）也免 Key；未命中快通道且未配内置模型时，`desktop_run` 返回 `handoff`（前台窗口 `title`/`process` + 前 5 个 `candidates` + 建议下一步）交给宿主 Agent 接手。下图里的流式规划器只在**脱离外部 Agent 独立运行**时才可选启用。和语音服务**完全解耦**：`server.py` 仍是纯语音总线，`desktop/` 只通过 `127.0.0.1:8765` 的 `/listen`、`/say` 消费它。只依赖标准库和 numpy。

```
 说话 ─▶ CangjieVoice /listen ─▶ CangjieVoiceBridge ─▶ DesktopRunner ─▶ 语音反馈 /say
                                                   │
   capture 截屏 + 元素表 ──▶ InstantRouter 快通道（命中：≈1 ms，零模型）
                        ├─▶ 未配内置模型（MCP 默认）：返回 handoff（当前窗口 + 候选控件）给宿主 Agent
                        └─▶ 可选内置规划器（SSE 流式）─▶ StreamGuard ─▶ LineParser（逐行 DSL）
                                                   │
                                     SafetyGate（L1 硬拒绝 / L2 必确认 / L3 快路径 / L4 高危词兜底）
                                                   │
                                     DesktopBackend.execute（dry-run / background / drive / guide）
```

| 模块 | 作用 |
|---|---|
| `protocol.py` | 平台/模式枚举、屏幕帧、元素表（密码框不交给模型）、动作与结果、norm1000 ↔ 像素映射、ChangeGate（96×60 缩略图变化门控 + 心跳） |
| `dsl.py` | 逐行 DSL 解析（`click X Y` / `click #N` / `type "…"` / `press ctrl+f` / `scroll down 5` / `open` / `say` / `done` …）；`StreamGuard` 按 offset 去重、补齐乱序分片、检测代理重试的前缀分叉 |
| `instant.py` | 中英双语零模型快通道：滚动/翻页/缩放/撤销/按键/打开应用等单步口令；多步语句交给模型；后退/刷新/标签页等只在前台是浏览器时生效 |
| `phonetic.py` | 听错字纠正：按拼音把“贝苏”对上屏幕上的“倍速”，作为提示交给规划器，也用于按名字切标签页。读音表取自 TTS 模型自带的 lexicon，没有时自动停用 |
| `safety.py` | 四级安全闸门；guide 模式拒绝一切写操作；需要确认但没有确认通道时 Fail-Closed 拒绝 |
| `deepseek.py` | 可选：DeepSeek-V4.1-Flash-1214 流式视觉规划器（`urllib.request`，零厂商 SDK）+ 确定性离线 `FakePlanner` |
| `web_bg.py` | 独立后台浏览器引擎（纯标准库 RFC 6455 WebSocket + CDP，Win/macOS/Linux）：零弹窗、零抢键鼠、持久化独立登录态、`DOM.setFileInputFiles` 绕过系统文件框直传 Arke/Explorer 素材 |
| `explorer.py` | 跨平台文件夹读取与盘点（原生支持 Arke 会话 + Windows Explorer + Finder），纯后台毫秒级拿到目录与素材清单 |
| `runner.py` | `DesktopRunner`（串联全流程、用户键鼠活跃防抢保护、焦点跟踪、多轮观察-规划、急停）与 `CangjieVoiceBridge`（语音闭环、语音确认） |
| `cli.py` / `__main__.py` | 命令行与 stdio MCP 服务器 |
| `backends/` | `base.py` 统一接口与纯 numpy 的 PNG/BMP/PPM 编解码；`windows.py`（ctypes：GDI 截屏、SendInput、PostMessageW、Win32 子控件元素表）；`macos.py`（Quartz CGEvent、CGDisplayCreateImage / `screencapture`、osascript 读 AX 元素，自动换算 Retina 比例）；`linux.py`（X11：libX11 XGetImage / `import` / `scrot` + xdotool；Wayland：`grim` / `gnome-screenshot` + ydotool）；`fake.py` 离线假后端。`create_backend(platform=None, fake=False)` 按系统选择，所有后端在任何系统上都能安全导入 |

### 可选内置规划器：DeepSeek-V4.1-Flash-1214 适配要点

以下仅针对**脱离外部 Agent 独立运行** `python -m desktop run` / `desktop_run` 复杂看图规划的可选场景；MCP 接入外部 Agent 时都用不到。

- 环境变量（均可选）：`DEEPSEEK_API_KEY`（启用该规划器时才需要）、`DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com/v1`）、`DEEPSEEK_MODEL`（默认 `deepseek-flash`；百炼等网关设为 `deepseek-v4.1-flash-1214`，`DEEPSEEK_BASE_URL` 设为网关的 OpenAI 兼容地址）。不配 Key 时全部 MCP 工具与快通道照常可用，未命中快通道时返回 handoff 交给宿主 Agent。
- payload 默认显式带 `"thinking": {"type": "disabled"}`、`"stream": true`。
- 坐标系 `coordinate_space = "norm1000"`：模型输出 0–1000 归一化坐标，与截图分辨率和 Retina 缩放无关；截图过大时先用邻域均值缩小再上传。语音直连模式用 1800（`fast_chat.py`）：在 2520×1680 屏上看图点小字，1280 只命中约三分之一，1600 约九成，1800 约 97%，首字只多约 0.2 秒。
- SSE 的 `finish_reason == "length"` 写入 `timing.truncated`，最后一行不完整的命令被丢弃（`click 640 3` 不会被当成 `click 640 300` 执行）；连接中断（既无 `finish_reason` 也无 `[DONE]`）同样处理。
- 窗口标题、控件名、历史动作结果放进带随机 nonce 的 untrusted 围栏，内容里的 `<<<`、`>>>`、`UNTRUSTED` 字样和 nonce 都被中和，无法伪造闭合；错误信息与日志里的 API Key（原文、`Bearer …`、`sk-…`、`api_key=…`）一律脱敏。
- 模型每吐出一整行就执行一条，不等整段回复结束；`done` 结束，否则在 drive/background 模式下重新截屏进入下一轮（最多 3 轮）。

### 用法

```powershell
python -m desktop doctor                                   # 诊断：后端、规划器（不显示密钥；未配时为 agent_native 免 Key）、语音总线
python -m desktop run --text "往下滚"                      # 默认 dry-run：只报告将会做什么
python -m desktop run --text "搜索 天气" --mode drive       # 真实操作鼠标键盘
python -m desktop run --voice --mode drive                 # 语音闭环：说指令 → 操作 → 念结果；说“结束桌面控制”退出
python -m desktop act "click #1" 'type "你好"' --mode drive # 直接执行 DSL（每个参数一行）
python -m desktop run --fake --text "搜索 天气" --mode drive # 离线假后端 + 假规划器
python -m desktop mcp                                      # stdio MCP：desktop_observe / desktop_run / desktop_act / desktop_status
```

- 模式：`dry-run`（默认，不碰鼠标键盘）· `background`（不抢焦点：Windows PostMessageW；Linux X11 仅 type/无修饰键 press；macOS 不支持）· `drive`（真实注入）· `guide`（只说不做）。
- 确认：命令行在交互式终端里问 `[y/N]`；`--voice` 时用语音确认（说“确认”才执行）；MCP 没有确认通道，需要确认的动作一律拒绝。L1（下载执行、提权、格式化等）任何情况都不放行。
- 看清再点：用坐标点击时模型必须抄下目标上的字，程序拿它跟用户的话比对。只差关键字的（冬季度报表 / 雪季度报表）不点，找过一轮仍没有就问用户；同音错字不算差异。
- 悬浮窗设了 `contentProtected`：不会出现在任何截图和录屏里，所以不挡规划器的视线；目标正好在它下面时，点击前会先让开再恢复。
- 急停：Windows / macOS / Linux X11 下 0.6 秒内连按两次 Esc。
- 实测（本机 Windows，2520×1680，dry-run）：截屏 + PNG 编码约 210 ms，快通道路由约 1 ms。**未实测**：可选内置规划器的真实接口调用与首字延迟（需要自备 API Key）、drive/background 模式下的真实注入、macOS 与 Linux 后端（只做了跨平台导入和纯函数的离线测试）。

## 从零搭建

```powershell
cd path\to\CangjieVoice
D:\develop\miniconda\python.exe -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
bash scripts/download_models.sh                     # 约 800 MB
cd app; npm install; $env:CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS="fallback"; npx tauri build --no-bundle
```

macOS / Linux：

```sh
cd /path/to/CangjieVoice
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
sh scripts/download_models.sh
cd app && npm install && CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=fallback npx tauri build --no-bundle
```

离线测试（不用麦克风、模型、外网和 API Key；桌面控制测试不碰真实鼠标键盘）：`.venv\Scripts\python.exe -m unittest discover -s tests -v`（macOS / Linux 用 `.venv/bin/python`）。

## 文件

| 文件 | 作用 |
|---|---|
| `server.py` | 语音服务（HTTP + SSE，麦克风/扬声器/打断/队列） |
| `engine.py` | 模型加载、识别、合成 |
| `aec.py` | 回声消除封装 |
| `talk.py` | 早期单机原型；`Player`/`Voice` 被服务复用 |
| `av.py` / `av` / `av.cmd` | 命令行与 stdio MCP 服务器（仅标准库）；`av` 给 macOS / Linux / Git Bash，`av.cmd` 给 Windows |
| `history.py` | 对话记录：JSONL + Markdown 落盘、回载、过滤 |
| `skill/agent-voice/SKILL.md` | skill 模板（安装时填入路径） |
| `install.py` | 接入各 agent（MCP + skill），按系统选 `av.cmd` / `av` |
| `tests/` | 离线测试：对话记录（`test_history.py`）、三端兼容（`test_cross_platform.py`）、桌面控制（`test_desktop.py`） |
| `desktop/` | 第二阶段桌面 GUI 控制（见上文） |
| `app/` | Tauri 悬浮窗 |
| `bench.py`、`results/` | 实测脚本与数据 |
