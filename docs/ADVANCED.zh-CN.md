# 进阶：给别的 agent 用、命令行、跨平台

[English](ADVANCED.md) | **简体中文**

平时用不到这一篇。装好 [README](../README.zh-CN.md) 里的独立助手就够了。

## 给 Claude Code、OpenCode、Codex、Gemini CLI 当耳朵和嘴

**不推荐把它当成 agent 的语音外壳来用电脑。** 每一步都要绕一圈：agent 想一遍 → 决定调用哪个工具 → 等工具返回 → 再想一遍。说一句“往下翻一点”也要走完整圈，等得难受。想动手快，用 README 里的独立助手。

只有一种情况值得接：你正在用某个 agent 写代码，想改成说话跟它聊。这时它自己就是大脑，**免配任何 Key**；`desktop_status` 显示 `planner.mode = "agent_native"`、`key_required = false` 就是正常的。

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

接入后在悬浮窗或设置页切到「外部 Agent 模式」，听到的话就交给 agent，不再由本机的快脑处理。

## 行为

- **一直在听**：不用按键。但只有 agent 处于语音对话中（最近 60 秒内调用过）时，听到的话才会交给 agent；平时你对别人说话、用语音输入法，都不会被送走。排队超过 30 秒的话会丢弃。
- **随时插话**：agent 说话时你一开口，它先闭嘴；确认真是你在说话就停下，把你的话交给它；只是咳嗽、碰了桌子，就接着说。
- **回声消除**：WebRTC AEC3（livekit 包）。另有两层兜底：识别结果和 agent 刚说的话高度重合的当回声丢弃；agent 说话时冒出的单个英文词当杂音丢弃。
- **全机一份**：悬浮窗单实例；服务独立于 agent 的进程树（Windows 经 WMI 启动，macOS / Linux 用新会话 `start_new_session`），agent 退出不会把它带走。关闭悬浮窗会同时关闭它拉起的服务（Windows `taskkill /T`，macOS / Linux 向服务所在进程组发 `SIGTERM`）。
- **对话记录（持久化）**：真正进入对话的用户发言（含打断）和 agent 回复存到 `history/YYYY-MM-DD.jsonl`（结构化）和 `history/YYYY-MM-DD.md`（按会话分节），服务启动时回载当天记录。接口 `GET /history?limit=&agent=&session=current&format=json|md`，`POST /control` 的 `new_session` / `clear_history`（只清内存视图，不删文件）。悬浮窗点“记录 ▾”展开本次会话，可复制或开新会话。`server.py --no-history` 不落盘，`--history-dir` 换目录。`history/` 已加入 `.gitignore`。MCP 工具 `voice_history` / 命令 `av history` 返回 Markdown 纪要和当天 `.md` 文件路径；服务没在运行时直接读当天的 JSONL，不会把服务拉起来。
- **隐私**：识别全部在本机，结果只交给正在语音对话的 agent，不上传；除上面的对话记录文件外不写盘（不存录音）。
- **极速直连模式会思考、有记性**：要动手的马上做，要主意的想好再说；记得你告诉过它的事（存在本机 `memory.json`，说“忘掉……”就删）。这个模式下，你的话、需要时的截图、文件夹里的名字，以及你点名要它读的文件内容，会发给你自己配置的模型服务。

## 桌面控制命令行（`desktop/`）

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
- 实测（本机 Windows，2520×1680，dry-run）：截屏 + PNG 编码约 210 ms，快通道路由约 1 ms。**未实测**：可选内置规划器的真实接口调用与首字延迟（需要自备 API Key）、drive/background 模式下的真实注入、Linux 后端（只做了跨平台导入和纯函数的离线测试）。

## 跨平台

| | Windows | macOS | Linux |
|---|---|---|---|
| 启动命令 | `av.cmd` | `av` | `av` |
| 虚拟环境 Python | `.venv\Scripts\pythonw.exe` / `python.exe` | `.venv/bin/python3` → `.venv/bin/python` → 系统 `python3` | 同 macOS |
| 悬浮窗 | `target/release/cangjievoice.exe` | `target/release/bundle/macos/CangjieVoice.app/Contents/MacOS/cangjievoice`，否则 `target/release/cangjievoice` | `target/release/cangjievoice` |
| 悬浮窗拉起服务 | 无控制台窗口（`CREATE_NO_WINDOW`） | 独立进程组（`process_group(0)`） | 同 macOS |

- `av`（POSIX shell）依次找 `.venv/bin/python3`、`.venv/bin/python`、`.venv/Scripts/python.exe`（Windows Git Bash）、系统 `python3`。
- 悬浮窗按顺序找项目根目录：环境变量 `AGENTVOICE_HOME` → 从可执行文件所在目录往上找 `server.py`（macOS 会从 `CangjieVoice.app/Contents/MacOS/` 一路往上）→ 从当前工作目录往上找。安装包（`packaging/*/build.sh` 打出来的）什么都带在里面，不用项目目录；模型、对话记录、日志放在用户自己的文件夹：
  - macOS：`~/Library/Application Support/AgentVoice`，设置也在这里
  - Windows：`%LOCALAPPDATA%\AgentVoice`，设置在 `%APPDATA%\AgentVoice`
  - Linux：`~/.local/share/agentvoice`，设置在 `~/.config/agentvoice`
- Tauri identifier 为 `local.agentvoice.desktop`，图标含 `icon.ico` / `icon.icns` / `icon.png`。
- **Linux 只试过这些**：在 GitHub 的 Ubuntu 22.04 机器上能编译、安装、打开，语音模型能载入。麦克风、说话和操作电脑没有在真机上试过。源码编译需要 `libwebkit2gtk-4.1-dev`，`sounddevice` 需要系统的 PortAudio（`libportaudio2`）；用 `.deb` 安装会自动带上运行要的库。
