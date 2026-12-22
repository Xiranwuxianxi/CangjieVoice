# CangjieVoice — 给所有 agent 用的本地语音对话

# 常用口令速查（含“看得见的鼠标点击”）

1. **要语音 + 悬浮窗**：说“启动 CangjieVoice”，一步拉起悬浮窗、语音服务并直接进入监听。
2. **要带虚拟光标的真实点击（前台，手动授权）**：说“我授权用 drive 模式，打开虚拟光标，点击 XXX”。用户 1.5 秒内动过键鼠会自动拦截；0.6 秒内双击 Esc 急停。
3. **要不抢键鼠的后台点击（不显示鼠标移动）**：说“用 background 模式后台点击 XXX”。Windows 优先使用 UIA Pattern 后台直调及 PostMessageW，不移动真实鼠标。

纯 CPU、全本地、全机一份。麦克风一直在听（带回声消除，可随时插话），agent 通过 **MCP** 或 **`av` 命令**来“听”和“说”，桌面悬浮窗显示状态和字幕。对话记录自动落盘，agent 可用 `voice_history` 取回写进聊天正文。代码按 Windows / macOS / Linux 三端编写（目前只在 Windows 上实测，见下文“跨平台”）。

**想了解原理、学习怎么实现：看 [技术架构文档](docs/ARCHITECTURE.md)。能替你做哪些事：看 [日常操作清单](docs/EVERYDAY.md)。**

## 安装

把这个仓库的地址发给你的 agent，说“照 README 装好”，它就能按下面的步骤做。自己装也一样。

需要：

- **Python 3.12 或更高**（3.11 及以下装不上依赖，先用 `python --version` 确认）
- 语音模型要下载约 1.8 GB，整理后占约 1.1 GB 磁盘；16 GB 内存，不需要显卡
- Windows 下运行下载脚本需要 Git Bash（装 Git 时自带）
- 可选：[Node.js](https://nodejs.org) 和 [Rust](https://rustup.rs)，只用来编译悬浮窗。不编译也能语音对话，只是没有窗口

Windows（PowerShell）：

```powershell
git clone https://github.com/Xiranwuxianxi/CangjieVoice.git
cd CangjieVoice
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
& "C:\Program Files\Git\bin\bash.exe" scripts/download_models.sh   # 下载约 1.8 GB
python install.py                                                  # 注册到本机的各个 agent
```

macOS / Linux：

```sh
git clone https://github.com/Xiranwuxianxi/CangjieVoice.git
cd CangjieVoice
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
sh scripts/download_models.sh
python3 install.py
```

编译悬浮窗（可选）：在 `app` 目录运行 `npm install`，再运行 `npx tauri build --no-bundle`。如果提示 Rust 版本太低，先设置环境变量 `CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=fallback`。

装完重启 agent，对它说“启动 CangjieVoice”。

> `install.py` 只负责注册，不会替你装依赖和模型，前面几步不能跳过。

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
- **极速直连模式会思考、有记性**：要动手的马上做，要主意的想好再说；记得你告诉过它的事（存在本机 `memory.json`，说“忘掉……”就删）。这个模式下，你的话、需要时的截图、文件夹里的名字，以及你点名要它读的文件内容，会发给你自己配置的模型服务。

## 实测（i5-13500H，16G，电源方案“静音办公/限制睿频”）

| 指标 | 结果 |
|---|---|
| 说完 → 开口（不含 agent 思考） | 复读测试 1.1–1.4 s；按组成估算可到 0.6–0.8 s（等静音 0.4 + 识别 0.1–0.25 + 首段合成 0.2） |
| 真实 agent 端到端（pi + deepseek-flash） | 2.1–3.5 s，大部分是模型思考和工具调用 |
| 识别准确度 | 一段真人录音（只有一段）字错率 0%；423 句合成语音难句 94.0% 关键词全对，加噪声 84.4%，换 100 个没见过的合成嗓音 80.9%，见 `scripts/asr_eval.py` |
| 内存 | 服务约 1.1 GB；悬浮窗约 230 MB（含 WebView2 的各个进程） |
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

说一句话就能操作电脑界面。**核心定位：键鼠独立、互不干扰的后台助理**——网页任务（小红书发帖/上传、网页填表、搜索等）走纯标准库 CDP 独立后台浏览器 `desktop_web`（默认无头静默，零弹窗、零抢键鼠、`DOM.setFileInputFiles` 零弹窗直传 Arke/Explorer 文件夹素材）；本机软件优先走 `mode=background`（Windows UIA Pattern `Invoke/SetValue` 后台直调 + `PostMessageW`）；`drive` 模式内置 `GetLastInputInfo` 活跃保护（用户最近 1.5s 动过键鼠自动拦截，绝不抢鼠）。**作为 MCP 装给外部 Agent 时免配任何 API Key**：`desktop_web` / `desktop_click_element` / `desktop_upload_files` / `desktop_explorer` / `desktop_fill_form` / `desktop_type` / `desktop_act` 由宿主 Agent 直接驱动，`desktop_run` 的快通道（打开软件/网址/文件夹、滚屏、置顶窗口、快捷键、自动填表）也免 Key；未命中快通道且未配内置模型时，`desktop_run` 返回 `handoff`（前台窗口 `title`/`process` + 前 5 个 `candidates` + 建议下一步）交给宿主 Agent 接手。内置的看图规划器只在**脱离外部 Agent 独立运行**时才可选启用。和语音服务**完全解耦**：`server.py` 仍是纯语音总线，`desktop/` 只通过 `127.0.0.1:8765` 的 `/listen`、`/say` 消费它。只依赖标准库和 numpy。

### 可选内置规划器的配置

以下仅针对**脱离外部 Agent 独立运行** `python -m desktop run` / `desktop_run` 复杂看图规划的可选场景；MCP 接入外部 Agent 时都用不到。

- 环境变量（均可选）：`DEEPSEEK_API_KEY`（启用该规划器时才需要）、`DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com/v1`）、`DEEPSEEK_MODEL`（默认 `deepseek-flash`；百炼等网关设为 `deepseek-v4.1-flash-1214`，`DEEPSEEK_BASE_URL` 设为网关的 OpenAI 兼容地址）。不配 Key 时全部 MCP 工具与快通道照常可用，未命中快通道时返回 handoff 交给宿主 Agent。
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

## 测试

离线测试（不用麦克风、模型、外网和 API Key；桌面控制测试不碰真实鼠标键盘）：`.venv\Scripts\python.exe -m unittest discover -s tests -v`（macOS / Linux 用 `.venv/bin/python`）。
