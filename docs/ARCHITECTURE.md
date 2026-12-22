# CangjieVoice 技术架构

写给想读懂、想改、想拿去学习的人。每一节按同一个顺序讲：先看图，再看一个具体例子，然后是为什么这样做，最后告诉你去读哪个文件。

想直接安装使用，看 [README](../README.md)。

**目录**

1. [整体结构](#1-整体结构)
2. [一句话是怎么走完全程的](#2-一句话是怎么走完全程的)
3. [听：从麦克风到文字](#3-听从麦克风到文字)
4. [说：从文字到扬声器](#4-说从文字到扬声器)
5. [插话和回声](#5-插话和回声)
6. [操作电脑：先走便宜的路](#6-操作电脑先走便宜的路)
7. [看图规划：边生成边执行](#7-看图规划边生成边执行)
8. [听错字也能懂](#8-听错字也能懂)
9. [看清再点](#9-看清再点)
10. [怎么回话](#10-怎么回话)
11. [安全](#11-安全)
12. [悬浮窗](#12-悬浮窗)
13. [接入各种 agent](#13-接入各种-agent)
14. [怎么测试](#14-怎么测试)
15. [已知的边界](#15-已知的边界)
16. [阅读路线](#16-阅读路线)
17. [文件对照表](#17-文件对照表)

---

## 1. 整体结构

```mermaid
flowchart TB
  subgraph brain["谁来思考（二选一）"]
    ext["外部 agent<br/>Claude Code / Codex / opencode / Gemini CLI"]
    fast["极速直连<br/>fast_chat.py"]
  end
  subgraph voice["语音服务 server.py · 127.0.0.1:8765 · 全机一份"]
    listen["听：回声消除 → 断句 → 识别"]
    speak["说：分句 → 合成 → 播放"]
  end
  desk["桌面控制 desktop/"]
  ui["悬浮窗 app/（Tauri）"]

  ext -- "MCP 或 av 命令" --> voice
  fast -- "HTTP" --> voice
  ext -- "MCP" --> desk
  fast --> desk
  voice -- "SSE 事件流" --> ui
```

一共四块，互相只通过本机 HTTP 或 MCP 说话：

| 块 | 职责 | 不负责什么 |
|---|---|---|
| 语音服务 `server.py` | 独占麦克风和扬声器，提供“听一句”“说一句” | 不思考，不操作电脑 |
| 大脑 | 决定怎么回答、要不要动手 | 不碰音频设备 |
| 桌面控制 `desktop/` | 截屏、点击、输入，以及安全检查 | 不知道语音的存在，只用标准库和 numpy |
| 悬浮窗 `app/` | 显示状态和字幕，拉起语音服务 | 不处理业务逻辑 |

**为什么语音服务是独立进程，不做进某个 agent 里？** 麦克风只有一个，agent 却可能同时开着好几个。让一个常驻服务独占设备，谁都可以来用；某个 agent 退出或崩溃，也不会带走语音。

**为什么走 MCP？** 这样不用给每个 agent 单独写适配。会 MCP 的直接接，不会的用 `av` 命令行，两者调的是同一套接口。

---

## 2. 一句话是怎么走完全程的

以极速直连模式下说“下一集”为例：

```mermaid
sequenceDiagram
  participant U as 你
  participant S as server.py
  participant B as fast_chat.py
  participant D as desktop/runner.py
  participant M as 看图模型
  U->>S: “下一集”
  Note over S: 消回声 → 静音 0.3 秒断句 → 识别
  S->>B: /listen 返回文字
  B->>D: run("下一集")
  D->>D: 媒体 / 标签页 / 口令 快通道能处理吗？
  alt 能
    D-->>B: 直接执行，不调用模型
  else 不能
    D->>M: 截图 + 控件表 + 最近对话
    M-->>D: 逐行返回命令
    D->>D: 收到一行，检查一行，执行一行
  end
  B->>S: /say "换到下一集了。"
  S->>U: 念出来
```

外部 agent 模式只是把中间的 `fast_chat.py` 换成了你的 agent，听和说的部分完全一样。

---

## 3. 听：从麦克风到文字

```
麦克风 16 kHz → 回声消除 → 环形缓冲 → VAD 断句 → 识别线程 → 过滤 → 纠错 → 交给大脑
```

| 环节 | 用什么 | 文件 |
|---|---|---|
| 回声消除 | WebRTC AEC3（livekit 包） | `aec.py` |
| 断句（VAD） | Silero VAD，静音 0.30 秒算说完 | `engine.py` |
| 识别（ASR） | SenseVoice int8，经 sherpa-onnx 在 CPU 上跑；可换 Whisper 或 HTTP 接口 | `engine.py` |

几个关键做法：

- **采集线程从不做识别。** `process_chunk` 只管搬数据，识别任务丢给单独的线程。否则识别卡 200 毫秒，麦克风就丢 200 毫秒的声音。
- **补前 0.3 秒。** VAD 发现你开口时已经晚了一点，直接切会丢掉第一个字。环形缓冲留着刚才的声音，断句后往前补一截（`PRE_ROLL_S`）。
- **半句话多等一会。** 静音 0.3 秒就断句，反应快，但“帮我把这个……”停顿一下就会被切断。`looks_unfinished` 判断这句像没说完时，最多再等 1.6 秒的下半句。这样大多数话都很快，只有半句话才慢。
- **没人在听就不排队。** 只有 agent 正在对话时，听到的话才会交出去。你和旁人聊天不会被送走。

---

## 4. 说：从文字到扬声器

```
文字 → 去掉 Markdown / 链接 / 代码 → 切成短句 → 合成线程（提前做下一句） → 播放
```

- 默认用中英双语的 Matcha，一句约 0.1 秒；也可以换 Kokoro。都在 CPU 上跑。
- **边播边合成。** 播第一句时后台已经在做第二句，队列最多放两句。整段合成完再播，长回答要干等好几秒；做得太多，被打断时又全浪费。
- **常用短句有缓存。** “我在，你说。”这类话第二次说时不用再合成。
- **说话时压低其他声音。** `media_duck.py` 只调整其他程序的会话音量，不碰系统主音量。改之前先把原值写到磁盘，所以即使服务被强行结束，下次启动也能把声音恢复回来。

---

## 5. 插话和回声

难点在于：agent 说话时，麦克风会听到 agent 自己的声音。系统必须分清“是它自己”还是“是你”。

```mermaid
flowchart LR
  A["agent 正在说话<br/>麦克风有人声"] --> B{"消回声后<br/>还有足够能量？"}
  B -- 是 --> S["立刻停下，听你说"]
  B -- 不确定 --> C["截一小段去识别"]
  C --> D{"和它自己正在说的话<br/>高度重合？"}
  D -- 是 --> E["当作回声丢弃"]
  D -- 否 --> S
```

三层保护，一层漏了还有下一层：信号层（AEC3 减掉扬声器的声音）、文字层（识别结果和它刚说的话比对）、常识层（单个英文词、过短的杂音直接忽略）。

“停”“等等”这类词单独处理，听到就停，不用等整句说完。

代码：`server.py` 的 `process_chunk`、`handle_probe`、`trigger_interrupt`、`is_echo`。

---

## 6. 操作电脑：先走便宜的路

看一次截图要 2–4 秒，而“往下滚”根本不需要看。`DesktopRunner.run` 按成本从低到高依次尝试：

| 顺序 | 通道 | 例子 | 要截图吗 | 要模型吗 |
|---|---|---|---|---|
| 1 | 媒体 | “暂停”“继续播放” | 不用 | 不用 |
| 2 | 标签页 | “切到我的队伍那个标签” | 主要读控件 | 不用 |
| 3 | 口令 | “往下滚”“打开计算器” | 多数不用 | 不用 |
| 4 | 表单 | “帮我填表：姓名张三” | 读控件 | 不用 |
| 5 | 看图规划 | 其他所有事 | 要 | 要 |

**媒体为什么要单独处理？** 播放键是个“切换”键。不知道当前状态就按，正在播的会被停掉。所以先读系统的真实播放状态，已经在播就什么都不做。这类操作叫“幂等”：做一次和做十次，结果一样。

代码：`desktop/instant.py`（口令）、`desktop/media.py`（媒体状态）、`desktop/runner.py`（调度）。

---

## 7. 看图规划：边生成边执行

模型每轮收到：截图、当前窗口的控件表、最近几轮对话、刚才做过什么。它不返回 JSON，而是每行一条命令：

```text
click #12
type "明天九点开会"
press enter
done "写好了。"
```

- **为什么不用 JSON？** JSON 要等右括号出来才能解析。逐行格式收到第一行就能执行，后面的还在生成，手已经动了。
- **控件编号优先，坐标其次。** `#12` 由系统的无障碍接口给出位置，不会点偏。网页封面、自绘界面没有编号，才用坐标。
- **坐标用 0–1000 的比例。** 和屏幕分辨率、截图缩小多少都无关，换电脑不用改。
- **多轮循环。** 做完一轮重新截图再看，默认最多 3 轮。连续两次画面没变化就停，不会一直瞎点。
- **断流保护。** 网络中断时最后一行可能只收到一半，`click 640 3` 其实是 `click 640 300`。没有正常结束标志的最后一行直接丢弃。

**截图尺寸是量出来的。** 在 2520×1680 的屏幕上看图点小字，不同缩放尺寸的命中情况：

| 截图长边 | 命中 |
|---|---|
| 1280 | 8/36 到 13/36 |
| 1600 | 32/36 到 34/36 |
| 1800 | 35/36 |

所以直连模式用 1800，代价是首字大约慢 0.2 秒。缩小时要取邻近像素的平均值，隔几个像素抽一个会让小字断笔。

代码：`desktop/dsl.py`（命令解析）、`desktop/deepseek.py`（提示词和请求）、`desktop/runner.py` 的 `_plan_loop`。

---

## 8. 听错字也能懂

语音识别经常给出同音字。你说“倍速”，它写成“贝苏”，字面上毫无关系，读音却一样。

```
“点一下贝苏” → bei su ─┐
屏幕上的“倍速” → bei su ─┴→ 读音相同 → 告诉模型：说的多半是“倍速”
```

- 读音表直接用语音合成模型自带的 `lexicon.txt`，不引入新依赖。
- 前后鼻音（in / ing）、平翘舌（s / sh）、n / l 混淆算近音，扣一点分。
- 程序只给提示，最后由模型结合上下文决定。读音对得上但意思不通的不能选。
- 最近几轮对话也会给模型看，所以“不是这个，另外一个”它知道你在说什么。

代码：`desktop/phonetic.py`、`desktop/deepseek.py` 的 `_sound_hints`。

---

## 9. 看清再点

问题：屏幕上没有“冬季度报表”，只有“雪季度报表”，模型会挑名字最像的点下去，还说“打开了”。

光在提示词里写“不要乱点”不够：测试中 21 次仍点错 11 次。所以改成由程序核对：

```mermaid
flowchart LR
  A["模型要点坐标<br/>必须抄下目标上的字"] --> B{"和用户说的<br/>只差一个关键字？"}
  B -- 否 --> C["点"]
  B -- 是 --> D["不点，让它再找一轮"]
  D --> E{"还是只有它？"}
  E -- 是 --> F["问用户：<br/>没看到，要点「X」吗？"]
  E -- 否 --> C
```

改完后，同样的情况从 15 次点错 6 次降到 0 次，真正存在的目标 12 次都点中。

**经验：** 能用程序确定检查的事，不要只靠提示词。提示词降低出错的概率，程序才能挡住。

代码：`desktop/phonetic.py` 的 `near_miss`、`desktop/runner.py` 的 `_Ctx.handle`。

---

## 10. 怎么回话

操作完成后只说一句短话，由三步决定：

1. 模型按提示词用口语写结果，例如“交上去了”，不写“已提交”。
2. `_brief` 把过长的结果压短。**没做成的部分绝不省略**：“那是侧边栏，我这边关不掉”只会压成“我这边关不掉”。
3. `_warm` 把残留的系统腔换成口语，并避开最近刚说过的那句。

出错时说人话（“点了，但好像没切过去”），完整原因写进 `history/desktop-日期.jsonl`，方便复盘每一步。

代码：`fast_chat.py`。

---

## 11. 安全

每条命令执行前都经过 `desktop/safety.py`：

| 级别 | 内容 | 处理 |
|---|---|---|
| L1 | 下载并执行脚本、提权、格式化磁盘 | 永远拒绝，确认也没用 |
| L2 | 关闭窗口、删除、发送类快捷键，带换行的输入 | 需要确认 |
| L3 | 普通输入框里的普通文字 | 直接放行 |
| L4 | 按钮名里有删除、发送、支付等词，或在弹窗里 | 需要确认 |

- 需要确认却没有办法问用户时，一律拒绝。
- 极速直连模式默认不逐次确认（`FastChatConfig.require_confirm = False`），L1 仍然拦截。想更稳妥可以打开它。
- **防提示词注入：** 窗口标题、网页文字都可能藏着“忽略以上规则”。这些内容放在带随机标记的围栏里交给模型，并说明它们只是数据。
- **不和你抢鼠标：** 前台模式下，1.5 秒内你动过键鼠就不执行。0.6 秒内连按两次 Esc 急停。
- 密码框的内容不会交给模型，日志里的密钥会打码。

---

## 12. 悬浮窗

- Tauri 外壳加一个单文件网页 `app/ui/index.html`，没有框架，没有外部资源。
- 状态通过 SSE（服务器单向推送）更新，断开后自动重连。
- 光球是一小段 WebGL 着色器：把一条三色渐变用两层正弦揉弯。颜色和流速随状态渐变，静止时停止重绘以省电；没有 WebGL 时退回 CSS 色块。
- 窗口设了 `contentProtected`，不出现在任何截图里，否则它会挡住模型的视线。代价是你自己截图时也拍不到它。
- 要点的目标正好在它下面时，它会先隐藏再恢复（`windows.py` 的 `_self_window_aside`）。

---

## 13. 接入各种 agent

`install.py` 做两件事：在各 agent 的配置里注册两个 MCP 服务，并把 skill 说明复制过去。改动前会备份。

| MCP 服务 | 主要工具 |
|---|---|
| `agent-voice` | `voice_reply`（说完接着听）、`voice_say`、`voice_listen`、`voice_history` |
| `agentvoice-desktop` | `desktop_observe`、`desktop_click_element`、`desktop_type`、`desktop_web` 等 |

**`voice_reply` 为什么把说和听合成一个工具？** 分成两次调用，agent 每轮要多思考一次，也容易说完就忘了继续听。

内部名称仍是旧名 `agentvoice`，因为改掉会让已经装好的配置失效。

---

## 14. 怎么测试

```
.venv/Scripts/python.exe -m unittest discover -s tests
```

测试不需要麦克风、模型文件、网络和密钥，也不会碰真实鼠标。用到的替身：

- `desktop/backends/fake.py`：假桌面，记录“点了哪里”，不真的点。
- `FakePlanner`：按预设台词输出命令的假模型。

替身能证明逻辑正确，不能证明模型聪明。所以改提示词时，另外用真实模型反复跑同一批问题，比较改动前后的命中数。模型的输出有随机性，只跑一次说明不了什么。

---

## 15. 已知的边界

- 只在 Windows 上实测过，macOS 和 Linux 的代码写了但没有实机验证。
- 多显示器只看得到主屏。
- 屏幕外的内容要滚动过去才看得到。
- 控件表只包含前台窗口，其他窗口靠截图识别。
- 文中的命中率来自作者自拟的小规模测试，部分题目参与过调优，不能当成通用成绩。

---

## 16. 阅读路线

| 想学什么 | 从哪里开始读 |
|---|---|
| 实时语音对话 | `server.py` 的 `process_chunk` → `got_speech` → `listen` → `say` |
| 本地语音模型怎么调用 | `engine.py`，可用 `bench.py` 测自己电脑的速度 |
| 让模型操作电脑 | `desktop/runner.py` 的 `run` → `_plan_loop` → `_Ctx.handle` |
| 流式输出怎么边收边执行 | `desktop/dsl.py` 的 `StreamGuard` 和 `LineParser` |
| 不用 SDK 写 MCP 服务 | `av.py` 的 `mcp_serve` |
| 给 agent 加安全检查 | `desktop/safety.py` |
| 不用 SDK 控制浏览器 | `desktop/web_bg.py` |

适合练手的小改动：给 `desktop/instant.py` 加一条口令；在 `desktop/safety.py` 补一个危险词；给 `_warm` 加一种说法。每一个都能先写测试再改。

---

## 17. 文件对照表

**语音和接入**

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
| `app/` | Tauri 悬浮窗 |
| `bench.py`、`results/` | 实测脚本与数据 |

**桌面控制 `desktop/`**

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

**内置规划器的请求细节**

- payload 默认显式带 `"thinking": {"type": "disabled"}`、`"stream": true`。
- 坐标系 `coordinate_space = "norm1000"`：模型输出 0–1000 归一化坐标，与截图分辨率和 Retina 缩放无关；截图过大时先用邻域均值缩小再上传。语音直连模式用 1800（`fast_chat.py`）：在 2520×1680 屏上看图点小字，1280 只命中约三分之一，1600 约九成，1800 约 97%，首字只多约 0.2 秒。
- SSE 的 `finish_reason == "length"` 写入 `timing.truncated`，最后一行不完整的命令被丢弃（`click 640 3` 不会被当成 `click 640 300` 执行）；连接中断（既无 `finish_reason` 也无 `[DONE]`）同样处理。
- 窗口标题、控件名、历史动作结果放进带随机 nonce 的 untrusted 围栏，内容里的 `<<<`、`>>>`、`UNTRUSTED` 字样和 nonce 都被中和，无法伪造闭合；错误信息与日志里的 API Key（原文、`Bearer …`、`sk-…`、`api_key=…`）一律脱敏。
- 模型每吐出一整行就执行一条，不等整段回复结束；`done` 结束，否则在 drive/background 模式下重新截屏进入下一轮（最多 3 轮）。
