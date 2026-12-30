<div align="center">
<img src="app/src-tauri/icons/128x128.png" width="88" alt="CangjieVoice icon">

# CangjieVoice

**A voice assistant that lives on your computer. You talk, it does the work.**

**English** | [简体中文](README.zh-CN.md)

[What it can do](#what-it-can-do) · [Install](#install) · [Quick commands](#quick-commands) · [Why it is fast](#why-it-is-fast) · [Architecture](docs/ARCHITECTURE.md)
</div>

You say “给小雨发消息，今晚吃啥” ("message Xiaoyu: what's for dinner tonight?"). It opens QQ, finds Xiaoyu, types the message and sends it. It says "sent" only after it sees the message appear on screen.

It is a **standalone desktop app** that stays on your desktop, a bit like Jarvis in the films. There is no key to press and no wake word: just talk. It acts on requests meant for the computer and stays quiet while you chat with someone or narrate a screen recording. You can cut in while it is speaking, and if you change your mind mid-sentence it stops at once and starts over. Listening and speaking both run on your own computer, with no graphics card needed. For looking at the screen and working out what to do, it uses a vision-capable model that you configure yourself.

> **Language:** the assistant listens and replies in Chinese, and its interface is in Chinese. It copes with English words mixed into Chinese speech, but it is not built for all-English conversation. This page shows commands in Chinese with their English meaning.

![The floating window: the expanded panel on the left, the four states on the right](docs/img/window.png)

<sub>Interface mock-up with sample conversations. Normally only a small ring like the ones on the right sits on your desktop; it expands when you hover over it. The ticks move with your voice, and the panel lists each step it has done and how many seconds it took. The four states, top to bottom: listening, thinking, speaking, muted.</sub>

## What it can do

| | Things you can say |
|---|---|
| **Open and switch** | “打开 B 站” (open Bilibili), “切到我的队伍那个标签” (switch to the "my team" tab), “把重复的标签页关掉” (close duplicate tabs), “打开 E 盘的毕业论文” (open the thesis on drive E) |
| **Search** | “在淘宝搜机械键盘” (search Taobao for mechanical keyboards), “百度一下天气预报” (look up the weather forecast on Baidu), “搜索 python.org” (search for python.org) |
| **Forms** | “名字叫夕阳，邮箱是 abc 艾特 qq 点 com” (the name is Xiyang, e-mail abc at qq dot com), then “重写” (write it again), “不对，是李雷” (no, it's Li Lei), “跳过” (skip), “提交” (submit) |
| **Longer jobs in one go** | “把这张表填完” (finish this form), “把下载里的图片按月份分好” (sort the pictures in Downloads by month). It helps to say where to stop |
| **Video and music** | “倍速调到 1.5” (set speed to 1.5×), “跳到第十六分钟” (jump to minute 16), “把弹幕关了” (turn off the scrolling comments), “下一首” (next song) |
| **Messages** | “给小雨发消息，今晚吃啥” (message Xiaoyu: what's for dinner tonight?), “跟第一个好友说我到了” (tell the first contact I've arrived) |
| **Word, Excel, PowerPoint** | “标题改成黑体二号” (set the heading to Heiti, size 22 pt), “按总分从高到低排” (sort by total score, high to low), “给每页加上页码” (add page numbers) |
| **The computer itself** | “把当前窗口最小化” (minimise this window), “声音小一点” (turn it down a bit), “十分钟后提醒我关火” (remind me to turn off the stove in ten minutes) |
| **Running other agents** | “让 Claude 去查一下显卡行情” (have Claude look up graphics card prices), “安排几个 agent，帮我做一份露营攻略” (get a few agents to put together a camping guide) |
| **Chat and ideas** | “帮我想个答辩开场白” (help me with an opening line for my thesis defence), “桌面上那份论文写到哪了” (how far along is the paper on my desktop?) |

The full list, and how far each kind has been verified, is in [Everyday actions](docs/EVERYDAY.md).

It keeps to a few rules:

- **If it didn't work, it says so.** It looks at the screen again after acting. If it can't see the result, it doesn't say "done".
- **It asks only when unsure, and offers choices.** "There's Wang Wei (王伟) and Wang Wei (王薇). Which one?", never just "I didn't catch that".
- **Saying it is agreeing to it.** It does not keep asking. Before something that cannot be undone (sending, posting, paying, permanent deletion), it checks once more and counts down 3 seconds; say “停” (stop) and it won't do it. You can change the seconds in the settings. It asks first before paying, shutting down or restarting, emptying the recycle bin, force-quitting a program or turning off Wi-Fi. Closing, deleting and sending get one short question (“要关掉微信吗？”, close WeChat?) only when something is off: people talking nearby, other sound playing, a word it did not hear well. You always type passwords and verification codes yourself.
- **It gives way when you touch the mouse.** Once you stop, it looks at the screen again and carries on. During a long job in one window it has its own pointer, so you can keep working in another window.
- **It minds its own business.** A small model on your computer (about 1–2 ms per sentence) decides whether you were asking the computer to do something. If not, nothing is sent anywhere and it says nothing. To ask it a question, start with “电脑” (computer): “电脑，明天天气怎么样”.
- **Forms are filled in with care.** It reads each box back to check, then asks for the next one. If an answer does not fit the box, it asks you and does not type it anyway. It submits only when you say “提交” (submit), then tells you what the page answered. You type passwords yourself; it puts the cursor in the box.
- **You can stop it at any time.** Say “停” (stop), or press Esc twice within 0.6 seconds.

## Compared with Skydive and Freefall

All three let you talk and have the computer do the work, in different ways. This is taken from their own pages on 24 December 2026:

| | OpenAI Skydive | Freefall | CangjieVoice |
|---|---|---|---|
| Price | ChatGPT Pro (from $100 a month) or a Business Premium seat | Free and open source, you pay for the model | Free and open source, you pay for the model |
| How long you can use it | About 5 hours a week on the $100 plan if you use the allowance for nothing else; it is shared with ChatGPT Work and Codex, and waiting while it listens counts too | Depends on the model you connect | Depends on the model you connect; the app itself sets no limit |
| Systems | Mac, Windows | Mac; Windows and Linux in preview | Windows 10 (version 2004 or later) and 11, Mac with Apple silicon; not used on a real Linux machine yet |
| Model | OpenAI's own | Your choice, including one on your computer | Your choice, including local Ollama |
| Where your speech is recognised | Sound goes straight to OpenAI's model | Online by default, on-device optional | On-device by default, CPU only, recordings are not uploaded |
| Your mouse while it works | It pauses when you move | Background mode leaves it alone | In long jobs it has its own pointer and yours stays put; a few things need the real mouse, and it waits until your hands are still |
| Several people, or a video playing | Not stated | Judges whether speech is meant for it | Can learn voices, and then others have to call it by name; speech from a video is still sometimes taken as an order |
| Public benchmark results | Yes | Results on its own tasks | None |

This one suits you if you speak Chinese, want to choose the model, and do not want recordings sent anywhere. During a long job in one window it has a pointer of its own, so you can carry on in other windows with yours. That is still new: a few actions borrow the real mouse, and Linux with Wayland cannot do it yet. If you speak another language, ours is not the right choice for now. Tasks that need arithmetic or comparing and choosing are still unreliable here. For more detail, where the others are stronger, and sources, see [Compared with the other three](docs/COMPARE.md#compared-with-the-other-three).

## Why it is fast

Many voice setups put a voice layer on top of an agent. You say something, the agent decides whether to call a tool, calls it, waits for the result, then thinks about the next step. Every step takes that detour, so even “往下翻一点” (scroll down a bit) takes several seconds.

CangjieVoice skips the detour. It is its own brain, and it doesn't ask a model when it doesn't have to:

```mermaid
flowchart LR
    A[You speak] --> B[On-device recognition]
    B --> C{Known action?}
    C -->|Yes| D[Done locally]
    C -->|No| E[Vision model looks at the screen]
    E --> F[Acts while it is still thinking]
    D --> G[Checks the result, then tells you]
    F --> G
```

| Kind of task | Route | How long |
|---|---|---|
| Volume, windows, tabs, scrolling, shortcuts, in-site search, forms | Done locally, no model | Recognition starts about 0.3 s after you stop talking and takes 0.1–0.25 s, then it acts |
| QQ and WeChat messages | Reads the screen locally and follows fixed, checked steps; chat content is not sent to the model | 2–4 s |
| Interfaces it hasn't seen | Sends the screen to the vision model | 2–4 s per look; median about 5 s over 49 everyday requests |

The figures for messaging and for the 49 everyday requests come from simulated interfaces, not real software. In a log of one full day of real use, the median of 262 responses was 3.7 s. The slowest tenth took more than 16 s, mostly tasks that meant searching step by step through unfamiliar web pages.

For why it is built this way, with measurements before and after, see [Why this architecture](docs/COMPARE.md).

**When the model stalls, another one answers.** A hosted model that usually replies in a second sometimes hangs for ten or more. After about twice the usual wait, the same question also goes to a second vision model from the same provider, and whichever replies first is used. The backup is found and tested automatically with the same key. This costs an extra request only when the first one is late.

## Install

It runs on **Windows 11**, on **64-bit Windows 10** (version 2004 or later) and on **Macs with Apple silicon** (macOS 14 or later; tried on one M1 with macOS 26.5). This version's Windows installer went from install to uninstall on cloud machines with Windows Server 2022 and 2025; it has not been tried on a real Windows 10 PC, so please tell us if something goes wrong. On Linux (Debian and Ubuntu) it installs and opens, but listening, speaking and controlling the computer have not been tried on a real machine; see [Cross-platform](docs/ADVANCED.md#cross-platform).

### Download an installer

Each published version has three installers on the [releases page](https://github.com/Xiranwuxianxi/CangjieVoice/releases). **You need only the one for your computer.** Python is inside, so you need no developer tools; skip the “Source code” files.

| System | File | How to install |
|---|---|---|
| Mac (Apple silicon) | `CangjieVoice-macOS-arm64.dmg` | Open it, drag the icon to Applications, then open it from there. macOS stops the first launch; follow the steps below |
| Windows (64-bit) | `CangjieVoice-Windows-x64-setup.exe` | Double-click it; no administrator rights needed. If Edge says it "isn't commonly downloaded", choose … › Keep on that line, then the small arrow next to Delete › Keep anyway. If you see "Windows protected your PC", choose More info › Run anyway |
| Debian / Ubuntu (x86_64) | `CangjieVoice-Linux-x64.deb` | Double-click it and choose Install in the software centre, or run `sudo apt install ./CangjieVoice-Linux-x64.deb`. Ubuntu 22.04 or later |

The warnings appear because the installers are not signed with a paid developer certificate. Each appears only once.

**The first launch on a Mac, click by click:**

1. At “‘CangjieVoice’ Not Opened”, click **Done**. Do not click Move to Trash, or you will have to drag it over again.
2. Open System Settings › Privacy & Security and scroll to the bottom.
3. Next to “‘CangjieVoice’ was blocked to protect your Mac”, click **Open Anyway**.
4. In the window that appears, click Open Anyway once more and enter your password or use Touch ID.

![The four steps of the first launch on a Mac](docs/img/mac-first-open.png)

**Once it opens**, a guide window appears at once and takes you through the rest. The speech models (270 MB) download in the background while you connect a model. There is nothing to choose or press: if the official address cannot be reached or is too slow, it moves on to a mirror by itself. Losing the network or shutting down does no harm: what was downloaded is kept. The mirrors are run by others, so every file is checked after download, and one that does not match is never used. If none of the addresses works, that page lets you pick one and try again.

**No key yet?** Click 「先不接，先用起来」 (start without one). Opening apps, volume, windows, reminders and the time all work; understanding the screen and chatting need a model.

**Uninstalling.** On Windows, use Settings › Apps; it asks whether to delete your settings and the speech models too. On a Mac, drag the app from Applications to the Trash; on Linux, use the software centre or `sudo apt remove cangjievoice`. Both of these keep your settings and speech models, in `~/Library/Application Support/AgentVoice` on a Mac and in `~/.local/share/agentvoice` and `~/.config/agentvoice` on Linux. Delete those folders if you no longer need them.

**The three permissions on a Mac.** The first time, you switch on Microphone, Accessibility and Screen Recording yourself. Apple requires this, and no app can click them for you. The guide takes you to each page in turn and reopens the app when all three are on. Whether you have to do it again after an update depends on whether the installer was signed with the same fixed certificate: if it was, the permissions stay; if not, every update asks again. The release notes of each version say which kind it is.

**Updates.** A version from the releases page looks for newer ones by itself: once after it starts, then every six hours. Choose what happens on the settings page under 「软件更新」 (Updates), where you can also check at any time:

- **提醒我** (remind me, the default): downloads the new version, then asks. It is installed only when you click.
- **自动更新** (automatic): downloads it, waits until nobody has used the app for ten minutes, then replaces itself and reopens. This works on Windows. On a Mac it needs a fixed signing certificate, because otherwise every update resets the permissions; on Linux installing needs your password. In both cases it still asks first.
- **不检查** (never check): does not look by itself.

Only published releases count. Commits, drafts and pre-releases do not. Settings, keys and history are kept. A copy you built yourself does not update.

**Publishing a version (for maintainers).** Create a release with a tag like `v1.2.3` and publish it. [GitHub builds the installers](.github/workflows/release.yml): each one goes through a new user's steps on a GitHub machine: install, open without a network, resume the download, load the speech models, then update from an older copy. On Windows and Linux it is also uninstalled. All three are attached to the release only if every one passes, and the notes then start with which file to download (the text is in [packaging/release-notes.md](packaging/release-notes.md)). GitHub sometimes has no Mac free and cancels that part after 15 minutes; click Re-run failed jobs. To try a build first, open the Actions page, choose Installers and click Run workflow; nothing is published. To keep Mac users from having to allow permissions again after each update, store one fixed code-signing certificate in the repository secrets: `MAC_CERT_P12` (base64) and `MAC_CERT_PASSWORD`.

The rest of this section is for installing from source.

### Mac

Build the app and disk image with one command (needs [Rust](https://rustup.rs) and the Xcode command line tools):

```bash
./packaging/macos/build.sh
```

Open `dist/CangjieVoice-macOS-arm64.dmg` and drag the app to Applications. Python is inside; the speech models (270 MB) download themselves on first launch. A guide window then asks for two things: permissions and an API key (a vision model is picked and tested for you).

The app is not signed with an Apple developer certificate, so macOS blocks the first launch. Allow it once with [the four steps above](#download-an-installer).

A small ring stays on the desktop. When you turn listening off it turns gray, and one click turns listening back on. If you would rather not see it, switch on 「关掉收音时把圆环藏起来」 (hide the ring when listening is off) on the settings page, and call it back with the shortcut or the icon. For the first minute after you turn listening on, it also answers “你好” (hello) and “听得到吗” (can you hear me). On a Mac, **⌃⌥Space** turns listening off and on; hold it to say one sentence while listening is off. The menu bar microphone does the same. On Windows it is **Ctrl+Alt+Space**, and the icon at the right of the taskbar can also switch listening, open the settings and quit. When listening is off, the microphone is really released. In WeChat and QQ it fills in the message and leaves pressing Send to you.

### Windows

To build the installer yourself, install the tools below plus [NSIS](https://nsis.sourceforge.io) and run `./packaging/windows/build.sh` in Git Bash. To run from source, follow these steps.

### 1. What you need

- Python 3.12 or later (check with `python --version`)
- [Git](https://git-scm.com) (it includes Git Bash, which the download script needs)
- [Node.js](https://nodejs.org) and [Rust](https://rustup.rs), to build the floating window
- 16 GB of memory and about 3 GB of free disk space (the speech models are a 1.8 GB download and take 1.1 GB once unpacked). No graphics card needed

### 2. Download and install

```powershell
git clone https://github.com/Xiranwuxianxi/CangjieVoice.git
cd CangjieVoice
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
& "C:\Program Files\Git\bin\bash.exe" scripts/download_models.sh
```

### 3. Build the floating window

```powershell
cd app
npm install
npx tauri build --no-bundle
```

If it says your Rust version is too old, run `$env:CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS="fallback"` first and build again.

The program is `app\src-tauri\target\release\cangjievoice.exe`. Double-click it to start; the voice service starts with it. Don't move it out of that folder. If you want it on your desktop, make a shortcut.

### 4. Set up a model that can see images

This step decides how smart and how fast it is. Click the gear on the floating window, or open `http://127.0.0.1:8765/settings`, and fill in three things under 「模型」 (Model):

| Field | What it is |
|---|---|
| Base URL | The address of the model service. OpenAI-compatible, Anthropic and Gemini interfaces all work |
| API Key | Your own key, stored only in a configuration file on this computer |
| 型号 (model name) | **Must be a multimodal model that accepts images.** Not a speech model, and not a text-only one |

**This is the only model you fill in.** It looks at the screen and decides what to do. Hearing you, noticing when you have finished and speaking the reply are done by a few small models on your own computer. They come with the app, never go online, use no tokens and need no setup.

**When you click Save, the model you entered gets a question about a picture.** If it cannot answer, the page says "此模型不可用，请更换多模态模型" (this model cannot be used, please choose a multimodal one) and nothing is saved. A wrong key, a network problem or a model that does not exist is reported as what it is.

When choosing a model, **fast matters more than big**. It acts as soon as it has looked at the screen, so the time to the first token is time you spend waiting. Pick a model with a name like "flash" or "mini" that supports image input and streaming, and turn off extended thinking. If the name says it is a large model (max, pro and the like), the settings page mentions it, but never changes it for you. The author uses `deepseek-v4.1-flash-1214` day to day, with a first token in about 1.5 s. Note that some presets (Bailian, DeepSeek official and Ollama) fill in a text-only model. Click 「看看有哪些」 (see what there is) and choose one that can see images. Then click 「保存」 (Save).

Finally, check that 「语音大脑模式」 (voice brain mode) is set to **极速直连模式** (Direct mode), which is the default. Now just talk.

## Quick commands

| You want to | Say or do |
|---|---|
| Stop it | “停” (stop) |
| Change your mind | Just say the new thing; no need to wait for it to finish |
| Tell it that it got something wrong | “不是这个” (not this one) or “没打开” (it didn't open). It tries another way and won't click the same spot again |
| Undo the last step | “撤销删除” (undo delete), “撤销移动” (undo move), “撤销整理” (undo tidying): files go back where they were |
| Write a message without sending it | “给小雨发微信说我到楼下了，先别发我看一眼” (tell Xiaoyu I'm downstairs, don't send yet, let me look), then “发吧” (send it), “把楼下改成楼上” (change "downstairs" to "upstairs") or “算了” (never mind) |
| Give it a name | “以后你就叫小鱼” (your name is Xiaoyu from now on); “改回原来的名字” (go back to your old name) undoes it |
| The model's quota runs out | It says so, and when the quota comes back if it knows; simple things such as opening apps, volume and forms still work. After topping up, say “再试试” (try again) |
| Make it remember something | “记住我的导师姓周” (remember that my supervisor's surname is Zhou). To undo it, say “忘掉……” (forget …) |
| Turn listening off | Say “别听了” (stop listening) or “你自己静音” (mute yourself), or call it first: “电脑，你先休息吧” (computer, take a rest). Clicking the ring works too. To have it turn off by itself when nobody uses it, pick 10 minutes, 30 minutes or 1 hour under 「多久没叫它，就自己关掉收音」 (turn listening off when not called for) on the settings page. By default it keeps listening |
| Hush it | “跟你没关系” (nothing to do with you) or “你别吵” (be quiet, you). It says one line and stays quiet; listening stays on |
| Turn listening back on | Once it is off it cannot hear you, so calling it does nothing: click the ring or press Ctrl+Alt+Space (⌃⌥Space on a Mac). If you chose to hide the ring, press the shortcut or click the menu bar microphone or taskbar icon; on Linux, open the app again |
| Ask a question | “电脑，……” (computer, …). To have it answer every sentence, change 「什么话才理」 on the settings page |
| Type instead of talking | Expand the panel and click the keyboard icon |
| Quit it | “把你自己关掉” (close yourself), “自我关闭” (self-close) |

Does it keep mishearing a name or a technical term? You can teach it, and it also learns by itself:

- **Teach it by saying it once**: “记住，图鸭是图画的图、鸭子的鸭” (remember, 图鸭 is the 图 of 图画 and the 鸭 of 鸭子). “双人旁的徐” (the xu with the 彳 radical), “弓长张” and “拼写是 T A B B I T” (spelled T A B B I T) work too. If it heard you clearly, it reads the word back and saves it. If not, it opens the text box in the floating window with what it heard already filled in: fix the character and press Return. You can also say just “教你一个词” (let me teach you a word) and type it. To undo it, say “忘掉刚才那个词” (forget that last word).
- **Add many at once**: 「一次加一批词」 (add a batch of words) on the settings page takes pasted text or a text file, one word per line. It shows what was taken, what was not, and why.
- **More words for what you do**: six groups: office, teaching, programming, video making, health and medicine, investing. Turn them on in settings; they are off by default.
- When the characters are wrong but the sound is right, it looks for something on screen that sounds the same: "青茶山爱抚" is the tab called "青茶山IF". If you don't object, it remembers, and recognizes the name directly next time.
- When nothing matches, it opens the typing box and asks you to write the name. Write it once: it remembers, then finishes what you asked for without you repeating it.
- It picks up your accent from the words you corrected. If two or more words show that you say h as f, it treats those two sounds as close from then on.
- It also remembers names of people, companies and works that you typed, and prefers them when something sounds similar. Names spelled in pinyin and web addresses are kept as soon as you have typed them once.
- If it mishears a word and you then type it correctly, it keeps the misheard form too. The next time it hears that, it uses the right word.
- A name you say is also kept if it stands on its own on screen, letter for letter, and the request worked. Ordinary words are not kept, and everyday speech is not rewritten to match a kept word.
- Learned names stay in the local config. See, edit or delete them on the settings page under 「语音热词/人名纠偏」 (hotwords and name correction), or say "忘掉青茶山IF这个名字" (forget the name …). To add your own, write one word per line, or `wrong=right` for one it keeps mishearing, or run `av hotword add <wrong> <right>`.
- Over time it notes your personality and habits, such as "impatient: conclusion first", and adjusts how it talks and works. See, edit, delete or switch this off under 「它记住的你」 (what it remembers about you) on the settings page.
- After a few days it can tell what you usually do. Say "老样子" (the usual) or "打开平时那个" (open the one I normally use) and it does what you do most often. If it is not sure, it offers two or three to pick from; if it guessed wrong, say "不对" (that's wrong) and it remembers. "忘掉我的习惯" (forget my habits) clears it.
- Several people on one computer, or videos playing nearby: each person says one sentence to it, “记住我的声音，我是小王” (remember my voice, I am Xiao Wang), or enrols under 「听谁的」 (whose orders count) on the settings page, where you choose whose orders count. Someone it does not know has to call it by name; “停” (stop) counts from anyone; when it cannot tell who spoke, everything works as if nobody had enrolled. Off by default; the first enrolment downloads 28 MB by itself.

## Where your data goes

- **Sound**: recognised on your computer only. It is not uploaded and no recording is kept.
- **What the computer is playing**: while a video plays, its sound is compared with the microphone, so words in the video are not taken for yours. That sound is never saved or sent. You can turn this off under 「声音和鼠标」 (sound and mouse) on the settings page. On a Mac (macOS 14.2 or later) it is off until you turn it on there; the system then asks once whether system audio may be recorded, and a purple dot shows in the menu bar while it is.
- **Voiceprints**: none by default. Only when someone enrols, by saying so or on the settings page, is a list of numbers kept for them in `voices/` on your computer. It is not a recording, is not sent anywhere, and can be deleted one person at a time. It helps tell who is speaking. It is not a lock: a recording can fool it.
- **Text and screenshots**: when it has to think or look at the screen, your words, a screenshot taken at that moment and the text read from the screen go to **the model service you configured**, and to nobody else. Anything it can handle locally is not sent.
- **Chat apps**: “给某某发消息” (message so-and-so) runs locally, and chat content is not sent to the model. If you ask it to “看看妈妈发了什么” (see what Mum sent), it has to look at the screen, so a screenshot is sent.
- **What it remembers about you**: stored on your computer in `memory.json`. When you talk to it or have it do something, these entries are sent along to the model service you configured. What you usually do is kept next to it in `habits.json`: only names, times and which app was in front. The model is sent only the few names you open most, where you usually search and whether you watch videos full screen, never who you message.
- **Tokens used**: only daily numbers are kept, on your computer in `tokens.json`, with none of your words. Say “今天花了多少 token” (how many tokens today) and it answers right away; 「花了多少」 (tokens used) on the settings page shows today, the last 7 days and this month, what they went on and which model, and lets you clear them. Work handed to agents such as Claude Code is not included.
- **Conversation history**: stored on your computer in `history/`, for 30 days by default. Passwords, codes, card numbers and ID numbers you say out loud are written as "…". Keys are stored in a local configuration file, and the settings page only shows them masked.

## What still needs work

- Sending messages in QQ and WeChat has been tested in 18 situations with simulated windows, but not systematically with real accounts.
- Telling requests from chatter is a judgement and will sometimes be wrong. On made-up sentences it was not trained on, it missed 16 of 111 real requests (14%) and reacted to 9 of 94 harmless remarks; on a harder set it missed 60 of 330 (18%). There are no figures for real conversations yet.
- Without a model, it often misses a wording it has never seen the first time, and you have to say it another way. Normally such sentences go to the model. See [How it scored](docs/ARCHITECTURE.md#how-it-scored).
- The Mac version is new. Opening apps, windows, typing and clicking were tried on one Mac; Office, browsers and chat apps have not been checked systematically there.
- In unfamiliar software it relies on the model to look and click, so it won't succeed every time.
- Forms were tried on 12 practice pages, where all 57 everyday sentences came out right. Real websites have not been checked systematically. Right after it asks what to put in a notes box, something you say to a person nearby may get typed in.
- Longer jobs with many steps are not steady yet: it may stop early or need another word from you to carry on.
- It stops to ask before paying, with two checks and a countdown on top. These go by the text on buttons, so they are not a watertight block. Don't let it handle large payments.
- English words inside Chinese sentences are sometimes misheard.
- It only sees the main display, not additional monitors.
- The floating window doesn't appear in your screenshots or screen recordings. This is deliberate: otherwise it would block the model's view.

Resource use: about 1.1 GB of memory for the voice service and 230 MB for the floating window. CPU use is close to 0 when nobody is speaking (older version, measured on an i5-13500H with 16 GB of memory). The current version runs the same models differently, with identical text output: on a 4-core Windows cloud machine, recognition and speech together went from 877 MB to 604 MB, one sentence from 170 ms to 87 ms, and CPU time to about a fifth.

## Can I connect it to Claude Code or Codex?

Yes, but it is **not recommended**. Going through an agent adds round after round of tool calls. The delay is clearly longer, and it is far less pleasant than using the app directly.

If what you want is to talk to a coding agent, run `python install.py` to register it, then switch to 「外部 Agent 模式」 (External Agent mode). The agent is then the brain, and no API key is needed. Tell the agent “启动 CangjieVoice” (start CangjieVoice) and you can talk straight away, without a separate “开始语音” (start voice). Only optional features such as the short instant acknowledgements (`smart_ack`) use a model. Details are in [Advanced](docs/ADVANCED.md).

## Change it, learn from it

- [Architecture](docs/ARCHITECTURE.md): how one sentence travels through the whole system, why each part is designed that way, and a reading path
- [Behavior rules](docs/BEHAVIOR.md): the rules it has to follow, each one watched by a test; start here when it misbehaves
- [Everyday actions](docs/EVERYDAY.md): what it can do, how far each action is verified, and how to add a new one
- [Advanced](docs/ADVANCED.md): use with agents, command line, cross-platform
- [Icon history](docs/icon-history/README.md): what each icon looked like and why it changed, including the drafts that weren't used

Run the tests. They need no microphone, model, internet access or keys, and never touch your real mouse or keyboard (on a Mac: `.venv/bin/python -m unittest discover -s tests`):

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
```

## License

Copyright 2026 Xiranya

The code in this project is open source under the [Apache License 2.0](LICENSE). You may use, modify, distribute and sell it. When you distribute it, keep the copyright and license notices and mark the files you changed.

The speech models and third-party dependencies are **not covered** by this license; each follows its author's own terms. The download script fetches these models:

| Model | Used for | Terms |
|---|---|---|
| X-ASR zipformer | Speech recognition | Apache-2.0, see the [upstream project](https://github.com/Gilgamesh-J/X-ASR) |
| SenseVoice | Speech recognition (fallback) | [FunASR model license](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE); you must credit the source and author and keep the model name |
| Kokoro v1.1 | Speech synthesis (fallback) | Apache-2.0 |
| matcha-icefall-zh-en | Speech synthesis (default) | Not stated in the model package; check the [model page](https://modelscope.cn/models/dengcunqin/matcha_tts_zh_en_20251010) before commercial use |
| matcha-icefall-zh-baker | Speech synthesis (fallback) | Training data is **for non-commercial use only** |
| CAM++ zh-cn (3D-Speaker) | Telling voices apart; downloaded only once somebody enrols | [Apache 2.0](https://github.com/modelscope/3D-Speaker/blob/main/LICENSE) |
| PP-OCRv6 tiny (PaddlePaddle) | Reading the text on the screen; downloaded on Linux only, 6.3 MB | [Apache 2.0](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE) |
