---
name: agent-voice
description: 用语音和用户实时、持续地对话（本机 CangjieVoice：一直在听，随时可插话，纯本地运行）。当用户说“启动 CangjieVoice”“打开 CangjieVoice”“启动仓颉”“启动 AgentVoice”“开启语音”“开语音”“打开语音”“语音模式”“跟我语音聊”“打电话”“用语音回答”“voice mode”，或语音对话进行中时使用。
---

# CangjieVoice 语音对话

## 常用口令速查（含“看得见的鼠标点击”）

1. **要语音 + 悬浮窗**：“启动 CangjieVoice”（一步拉起悬浮窗、语音服务并直接进入监听）。
2. **要带虚拟光标的真实点击（前台，手动授权）**：“我授权用 drive 模式，打开虚拟光标，点击 XXX”。用户 1.5 秒内动过键鼠自动拦截；0.6 秒内双击 Esc 急停。
3. **要不抢键鼠的后台点击（不显示鼠标移动）**：“用 background 模式后台点击 XXX”。Windows 优先 UIA Pattern 后台直调及 PostMessageW，不移动真实鼠标。

严禁专门多耗一轮大模型只为了调用 `voice_say("好，我看一下")`：使用桌面工具的 `ack` 参数，或同批次并行调用 `voice_say(wait=false)` 和桌面动作。后台模式优先；前台 drive 须用户明确要求展示或事先授权。

> **装给 Agent 即用，免配任何 API Key**：`python install.py` 注册 `agent-voice` + `agentvoice-desktop` 两个 MCP 后，你（宿主 Agent）就是大脑，语音对话、语义点击、虚拟光标、文件夹读写、文件上传、自动填表全部直接可用，**不需要 `DEEPSEEK_API_KEY` 或任何额外模型 Key**，也不要让用户去配。`desktop_status` 里 `planner.mode = "agent_native"` 是正常状态。只有 AI 实时短承接（smart_ack）、独立运行 `av chat`、脱离外部 Agent 用 `desktop_run` 做复杂看图规划这三项可选增强，才需要用户在 `av settings` 里自填模型 URL + Key。

本机常驻一个语音服务 CangjieVoice（全机一份，所有 agent 共用）：麦克风一直在听、带回声消除，用户随时可以说话或打断你；你的回复由它念出来。桌面上的悬浮窗显示字幕和状态。你只需要调用命令 `av`。

## 双模式与热词纠偏

- **极速直连模式**：本机极速快脑接管语音对话，0-LLM 秒通道处理寒暄、音量、单步打开/打字/填表，多步桌面任务流式逐行执行，高危操作先语音确认。悬浮窗胶囊按钮或设置页可切换，切换时自动拉起或干净终止 `fast_chat.py` 子进程。
- **外部 Agent 模式**：默认模式，由外部 Agent 通过 MCP 或 `av` 命令接管对话与桌面操作。
- **语音热词/人名纠偏**：在设置页「语音热词/人名纠偏」里每行填 `错词=正词`（如 `廖云=药灵`），保存后热生效；命令行用 `av hotword list` / `av hotword add 廖云 药灵` / `av hotword remove 廖云`。

## 两种接入方式（功能相同，任选其一）

- **有 MCP 工具时优先用**：`voice_reply(text)`、`voice_say(text, wait)`、`voice_listen()`、`voice_volume(value)`、`voice_status()`、`voice_history(limit, agent)`（来自 MCP 服务器 agent-voice）。用法与下面的命令一一对应。
  - 用户要求**单独调高/调低/静音你的声音**（不影响电脑其他软件声音）时，直接调用 `voice_volume(value)`（或 `av volume 60%` / `av volume -15%`），不要去调系统主音量。
- **没有 MCP 时用命令行 `av`**，见下文。

## 命令

按所在 shell 选写法（同一个程序）：
- bash / sh：`{{AV_SH}}`
- PowerShell / cmd：`{{AV_CMD}}`

| 命令 | 作用 | 输出 |
|---|---|---|
| `av reply "回复" --agent <名字> --timeout 110` | 说完立刻接着听，返回用户下一句 | `用户说：……` |
| `av say "内容" --agent <名字>` | 只说不听，说完才返回 | `[已说完]` 或 `[被用户打断] 用户说：……` |
| `av say "好的，马上点" --no-wait --agent <名字>` | 入队后**立即返回**、不等念完，边说边干活 | `[已排队播报，未等说完] …` |
| `av listen --agent <名字> --timeout 110` | 只听 | `用户说：……` |
| `av duck [on\|off\|duck\|mute\|pause\|status]` | 开关或切换其他软件的音频避让 | 当前避让状态 |
| `av chat` | 极速无思考流式直连（0.6s 级首字开口 + 0-LLM 秒开软件/打字/填表） | 实时语音通话 |
| `av history --limit 30 [--agent <名字>]` | 取回最近的语音对话记录（不会启动语音服务） | Markdown 记录 + 本地 `.md` 文件路径 |
| `av settings` | 在默认浏览器打开本地配置后台 `http://127.0.0.1:8765/settings` | 配置页地址 |

- 对话中有人说话、按住说话或 Agent 播报时，默认把其他软件音量压到最高 12%，结束 1.2 秒后恢复。空闲时不触发。`av duck mute` 临时静音，`av duck pause` 临时暂停（Linux 和 Windows 暂停不可用时退回静音），`av duck off` 关闭。macOS 仅支持 Music 和 Spotify。CangjieVoice 自身音量仍用 `av volume`。
- **本地配置后台**：用户要配置/更换模型 Base URL、API Key、模型名、多套方案，或调 AI 实时承接、媒体避让、音量、记录保留天数时，运行 `av settings`（悬浮窗的「设置」按钮同效）让用户在页面里填写，保存即生效、无需重启。不要让用户把密钥念出来或贴进聊天；配置文件在用户配置目录（Windows `%APPDATA%\AgentVoice\config.json`），接口只返回脱敏后的密钥。
- **AI 实时承接**：用户说完后你若超过约 0.85 秒还没开口，CangjieVoice 会自动根据用户刚说的内容先回一句 4–12 字的短承接（如“好，帮你瞅瞅内存”）；你一调用 `say` / `reply` 它就立刻让位，不会抢话，也不写进对话记录。所以不必为了防冷场去说“我想一下”这类套话；要干活时照常先发一句具体的短应答。
- `--agent` 填你自己的名字（pi、opencode、claude、codex…），悬浮窗据此显示谁在说话。
- 服务没启动时 `av` 会自动拉起悬浮窗和服务（首次约 10 秒）。
- 命令会一直阻塞到用户说完（`say --no-wait` 除外，它立即返回）。必须在前台运行，不要放到后台。
- 超时：`--timeout` 要比你的命令执行工具的超时短。工具默认 2 分钟就用 110；如果能把工具超时设到 10 分钟，就用 `--timeout 570`，静默时可以少调用几次。

## 桌面操控（MCP `agentvoice-desktop`，免配独立模型，后台免打扰优先）

> **核心铁律（键鼠独立、互不干扰，严禁用自带插件绕开）**：你是用户的**后台助理**，用户在看视频、阅读或工作时，**绝对不要抢用户的物理鼠标键盘、绝对不要主动弹窗盖住用户正在看的内容**！只在用户下达明确命令后在后台静默、精准完成任务。**严禁调用宿主 Agent 自带的浏览器插件/扩展（如 OpenCode Browse / `browse` MCP / Chrome 调试插件）去接管用户主浏览器**——所有网页、文件夹和桌面操作必须统一使用我们建立的 `agentvoice-desktop` 工具集。

接好 `agentvoice-desktop` 就能直接操控电脑，**不需要另配桌面模型或 API Key**：你负责理解任务，工具负责后台精准执行与安全闸门。

| 场景 | 首选后台无感工具（0 抢鼠标、0 抢键盘、100% 精准） |
|---|---|
| **网页操作 / 小红书发布 / 填表 / 搜索** | **`desktop_web`**（独立后台 CDP 浏览器，默认无头静默运行，完全不碰用户键鼠与主浏览器）：`open(url="小红书发布页")` → `state()` → `upload(folder="open", kind="images")`（CDP 零弹窗直接塞进 `<input type=file>`）→ `type(query="标题", text=...)` → `click(...)`。首次扫码登录或用户要求看效果时才传 `action="show"` / `visible=true` |
| **读取当前打开文件夹素材（支持 Arke & Explorer）** | `desktop_explorer(action="list_open" / "inspect")`（纯后台读取，不弹窗不抢焦点） |
| **操作本机桌面软件（不抢焦点）** | `desktop_click_element(..., mode="background")` / `desktop_fill_form(..., mode="background")`（Windows 优先走 UIA Pattern 后台直调，不动物理鼠标键盘） |
| **用户明确要求把窗口切出来看 / 必须前台点** | 仅在用户明确要求展示，或后台通道确实不支持且**先语音征得用户同意**后，才用 `mode="drive"`（或原生系统弹窗用 `desktop_upload_files`；注意：`drive` 内置用户键鼠活跃保护，用户最近 1.5 秒内动过鼠标键盘时自动拦下，绝不抢鼠） |
| **一句话口令** | `desktop_run(text, mode="background")`；未命中快通道时返回 `handoff`（当前窗口 + `candidates`），改用上面的工具接手，不需要配 Key |

- 发帖 / 发布 / 删除 / 支付 / 发送这类高危按钮，无论 `desktop_web` 还是桌面工具默认都会被安全闸门拦下：**必须先用 `voice_reply` 语音请用户确认**（或调 `desktop_web(action="show")` 让用户看一眼自己点发布）。

## 持续对话流程

1. **一步到位启动**：用户说「启动/打开/开启 CangjieVoice」「开语音」「语音模式」时，直接调用 `voice_reply("CangjieVoice 已启动，你说吧。")`（或 `av reply "CangjieVoice 已启动，你说吧。" --agent <名字>`），自动拉起悬浮窗和后台服务并立刻开听，**禁止只启动服务然后文字反问用户要不要进语音模式**（除非用户明确要求“只拉起服务先用文字”）。普通进入语音对话同理：`av reply "好的，我们语音聊，你说。" --agent <名字>`
2. 读到 `用户说：xxx` 后，正常思考，正常使用其他工具完成任务。
3. 每一轮都用 **一次** `av reply "回答"` 说出回答并拿到下一句。不要说完就停下来等文字输入。
4. 要干活时，**短应答优先用不等待的说法**：`voice_say(text="好的，马上点", wait=false)` 或 `av say "好，我去处理。" --no-wait`，
   发出后立刻开始干活（桌面操作、跑命令），不用干等几秒念完。做完再 `av reply` 汇报——它会先等排队的播报念完，顺序不会乱。
   干活期间用户说的话（包括打断那句短应答的话）会被缓存，下次 listen 时拿到。
5. `[打断] 用户说：xxx`：用户在你说话时插话了，你被打断的话他没听完，以他的新话为准。
6. `[… 秒内没有听到用户说话]`：**不要退出**，直接再 `av listen` 继续等。用户可能只是在想事情或暂时离开了。
7. 只有在用户明确说“结束语音”“退出语音模式”“挂了吧”时才结束：`av say "好的，回头聊。"`，然后回到文字模式。
8. 退出语音模式后，按下一节把对话纪要写进聊天正文。

## 会话留痕（必须做）

语音内容都在折叠的工具调用里，用户回头翻聊天记录时几乎看不到。OpenCode、Claude Code、Codex、Gemini 等所有接入的 agent 都要做到：

- **语音对话期间**：每次调用 `voice_reply` / `av reply` 时，在正文里同步写一行简短可读的文字，例如 `用户：明天的待办有哪些 → 我：列了三项，写在 todo.md`。不要只调用工具不出正文。
- **退出语音模式或完成一个阶段任务时**：调用 `voice_history`（或 `av history --limit 30 --agent <名字>`），把返回的记录整理成简短纪要（谁说了什么、做了什么决定、产出了哪些文件）写进聊天正文，并附上它给出的本地 `.md` 记录文件路径。
- 服务端会把每条进入对话的发言自动存到 CangjieVoice 目录下的 `history/日期.jsonl` 和 `history/日期.md`；正文纪要是给聊天界面留痕用的，两者都要有。
- 正文里的纪要不会被念出来，可以用 Markdown；念给用户听的话仍按下面的说话风格。

## 说话风格（会被念出来）

- **真人电话感（极速流利）**：像真人通电话一样干脆自然，闲聊或简单确认控制在 **1 句（10–30 字）**，直接先给结论、少铺垫废话；复杂内容只说 1–2 句核心要点，细节写进文件或文字正文。
- **零冷场应答**：桌面操作优先使用工具的 `ack`，或同批并行调用 `voice_say(wait=false)` 与动作，勿为应答单独增加模型轮次。
- **礼貌必回准则（重要）**：用户向你道谢（如“谢谢 / 多谢 / 不用了谢谢 / 辛苦了 / thanks”）、打招呼（“你好 / 在吗”）或道别时，**必须简短、自然、礼貌地回应**（例如“不客气，随时叫我。”“好的，有需要喊我就行。”），绝不能冷场不理人。
- **打开软件 / 文件夹 / 切窗口**：优先后台操作；仅在用户明确要求展示或已授权前台操作时使用 `desktop_run(text, mode="drive")`。
- **读取屏幕已打开文件夹 & 后台无感发布到小红书**：用户说“把我当前打开的文件夹里的内容/发布包发到小红书”时，**全程后台完成、绝不抢用户鼠标和窗口**：**第 1 步**调 `desktop_explorer(action="list_open")`（原生支持 Arke 与 Explorer，<40ms 拿齐路径和图片/视频/文案预览）；**第 2 步**调 `desktop_web(action="open", url="小红书发布页")` 在独立后台浏览器打开创作中心（若检测到未登录，语音告知用户并调 `desktop_web(action="show")` 让用户扫码一次，之后登录态永久复用）；**第 3 步**调 `desktop_web(action="upload", folder="open", kind="images")` 零弹窗直传素材，再用 `desktop_web(action="type", query="标题", text=...)` 和正文填入文案；**第 4 步**点击最终「发布」按钮前务必语音请用户确认（可按需 `desktop_web(action="show")` 让用户看一眼）。
- **绝不未经允许切前台抢焦点**：用户看视频或工作时保持后台静默执行；只有用户明确说「把 XX 放到最前面给我看」时才把对应窗口抬到前台。
- **语音打字与自动填表**：用户要求在当前输入框打字、替换、清空、切到下一项或填写表单时，优先走桌面快通道：`python -m desktop type "内容" --mode drive`（支持 `--replace`、`--enter`）或 `python -m desktop form -f 姓名=张三 -f 邮箱=a@b.com --mode drive`（自动跳过密码/验证码敏感框，MCP 下直接调 `desktop_type` / `desktop_fill_form`）。
- **虚拟鼠标点击**：桌面操作默认开启独立虚拟 AI 光标浮层（自然人手节奏：近距离轻快、远距离沉稳的贝塞尔滑行 + 点击涟漪光环 + 截屏隐身）与点完自动归位用户物理鼠标（不抢鼠标）；`desktop_click_element` / `desktop_upload_files` / `desktop_fill_form` / `desktop_act` / `desktop_run` 全部自动带光标。节奏预设（自然 / 舒缓 / 轻快 / 关闭）与主题色在 `av settings` 里改，保存即热生效；也可用 `python -m desktop cursor demo` 演示或 MCP `desktop_cursor` 临时切换。
- **同窗口双通道**：用户既可以用语音说话，也可以在悬浮窗底部直接打字发送（同一条 `av listen` / `av reply` 会话流），按同一对话上下文自然回复即可。
- 不要 Markdown、列表、表格、代码、链接、完整路径。代码和路径用一句话概括。
- 英文术语可以保留，但避免成串英文。
- 用户的话来自语音识别，可能有同音错字（如“代办”=“待办”），按意思理解。拿不准关键信息就用语音问一句。
- 别的 agent 也可能在用同一个语音服务；如果 `say` 需要排队，等它返回即可。
