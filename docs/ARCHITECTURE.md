# CangjieVoice Architecture

**English** | [简体中文](ARCHITECTURE.zh-CN.md)

This is for people who want to understand the code, change it, or learn from it. Each section follows the same order: a diagram, a concrete example, why it is done this way, and finally which file to read.

If you just want to install and use it, see the [README](../README.md).

**Contents**

1. [Overall structure](#1-overall-structure)
2. [How one sentence travels from start to finish](#2-how-one-sentence-travels-from-start-to-finish)
3. [Listening: from microphone to text](#3-listening-from-microphone-to-text)
4. [Speaking: from text to speaker](#4-speaking-from-text-to-speaker)
5. [Barge-in and echo](#5-barge-in-and-echo)
6. [Operating the computer: cheapest path first](#6-operating-the-computer-cheapest-path-first)
7. [Vision planning: execute while generating](#7-vision-planning-execute-while-generating)
8. [Understanding misheard words](#8-understanding-misheard-words)
9. [Look carefully, then click](#9-look-carefully-then-click)
10. [How it replies](#10-how-it-replies)
11. [Safety](#11-safety)
12. [Floating window](#12-floating-window)
13. [Connecting agents](#13-connecting-agents)
14. [How to test](#14-how-to-test)
15. [Known limits](#15-known-limits)
16. [Reading guide](#16-reading-guide)
17. [File reference](#17-file-reference)

---

## 1. Overall structure

```mermaid
flowchart TB
  subgraph brain["Who does the thinking (pick one)"]
    ext["External agent<br/>Claude Code / Codex / opencode / Gemini CLI"]
    fast["Direct mode<br/>fast_chat.py"]
  end
  subgraph voice["Voice service server.py · 127.0.0.1:8765 · one per machine"]
    listen["Listen: echo cancellation → endpointing → recognition"]
    speak["Speak: split sentences → synthesize → play"]
  end
  desk["Desktop control desktop/"]
  ui["Floating window app/ (Tauri)"]

  ext -- "MCP or av command" --> voice
  fast -- "HTTP" --> voice
  ext -- "MCP" --> desk
  fast --> desk
  voice -- "SSE event stream" --> ui
```

There are four parts. They talk to each other only through local HTTP or MCP:

| Part | Responsible for | Not responsible for |
|---|---|---|
| Voice service `server.py` | Has sole use of the microphone and speaker; offers "listen to one sentence" and "say one sentence" | Does not think, does not operate the computer |
| Brain | Decides how to answer and whether to act | Does not touch audio devices |
| Desktop control `desktop/` | Screenshots, clicks, typing, and safety checks | Does not know voice exists; uses only the standard library and numpy |
| Floating window `app/` | Shows status and subtitles, starts the voice service | Does not handle business logic |

**Why is the voice service a separate process instead of part of an agent?** There is only one microphone, but several agents may be open at once. One long-running service owns the devices and anyone can use it. If an agent exits or crashes, voice does not go down with it.

**Why MCP?** It avoids writing an adapter for every agent. Agents that support MCP connect directly. Those that don't use the `av` command line. Both call the same interface.

---

## 2. How one sentence travels from start to finish

Take saying “下一集” ("next episode") in Direct mode:

```mermaid
sequenceDiagram
  participant U as You
  participant S as server.py
  participant B as fast_chat.py
  participant D as desktop/runner.py
  participant M as Vision model
  U->>S: “下一集” (next episode)
  Note over S: Cancel echo → 0.3 s of silence closes the sentence → recognize
  S->>B: /listen returns the text
  B->>D: run("下一集")
  D->>D: Can the media / tab / spoken command fast paths handle it?
  alt Yes
    D-->>B: Execute directly, no model call
  else No
    D->>M: Screenshot + element table + recent conversation
    M-->>D: Commands returned line by line
    D->>D: Receive a line, check it, execute it
  end
  B->>S: /say "换到下一集了。" (Switched to the next episode.)
  S->>U: Read aloud
```

External Agent mode only replaces `fast_chat.py` in the middle with your agent. Listening and speaking are exactly the same.

---

## 3. Listening: from microphone to text

```
Microphone 16 kHz → echo cancellation → ring buffer → VAD endpointing → recognition thread → filtering → correction → brain
```

| Stage | What it uses | File |
|---|---|---|
| Echo cancellation | WebRTC AEC3 (livekit package); while the computer plays something else, our own frequency-domain Kalman filter runs in front of it | `aec.py` `loopback.py` |
| Endpointing (VAD) | Silero VAD; 0.30 s of silence counts as finished | `engine.py` |
| Recognition (ASR) | X-ASR zipformer, Chinese-English bilingual, int8, plus hotwords, run on the CPU through sherpa-onnx; falls back to SenseVoice if not installed; can also be swapped for Whisper or an HTTP API | `engine.py` |
| Correction | Words just talked about, English names, Chinese numerals, homophones | `asr_context.py` `asr_names.py` `asr_sound.py` `asr_homophone.py` |

Key practices:

- **The capture thread never does recognition.** `process_chunk` only moves data. Recognition jobs go to a separate thread. Otherwise, a 200 ms stall in recognition would lose 200 ms of microphone audio.
- **Add back the previous 0.3 s.** By the time the VAD notices you speaking, it is already a little late, and cutting there would lose the first character. The ring buffer still holds the earlier audio, so after endpointing a short piece is added to the front (`PRE_ROLL_S`).
- **Wait longer for half a sentence.** Closing a sentence after 0.3 s of silence is responsive, but “帮我把这个……” ("help me take this...") followed by a pause would be cut off. When `looks_unfinished` judges that a sentence sounds incomplete, it waits up to 1.6 s more for the rest. Most sentences stay fast; only half sentences are slow.
- **Start recognizing at the first pause.** A second, more sensitive endpointer recognizes "the sentence so far" after 0.12 s of silence. When 0.30 s confirms you are finished, the result is already there. If you keep talking, that result is thrown away and redone; endpointing is not affected. Measured time from end of speech to text dropped from 566 ms to 472 ms.
- **Clear its memory after a silence.** The endpointing model carries state; after ten-odd seconds without speech it goes dull and misses short words entirely. While nobody speaks it is cleared every 2 s and given the last half second again (`FreshVad`); not while the assistant itself is talking.
- **Very short sounds are checked on their own.** The main endpointer needs 0.25 s of continuous speech. A sound of 0.15 to 0.25 s counts only if it is loud enough, every character is recognized with confidence, and it reads the same without hotwords (`short_word`); words that close, delete or send are never taken this way.
- **Nothing queues when nobody is listening.** What is heard is handed over only while an agent is in a conversation. Your chat with someone nearby is not sent anywhere.

### How it hears “打开 GitHub” ("open GitHub") and “切到智谱清言” ("switch to Zhipu Qingyan") correctly

The hard part is not Mandarin. It is English names, unusual product names and technical terms mixed into Chinese. There are seven steps:

1. **Hotwords.** About 460 common names (`asr_names.py`), the topic packs turned on in settings (`wordbook.py`), plus the ones you registered in settings and the ones on screen right now, are given to the recognition model. When it is unsure, it leans toward these names. Names on screen are reported by `fast_chat.ScreenWords`: it reads only when the foreground window changes, sends only to the local voice service, keeps them only in memory, and does not read password fields.
2. **English name correction.** "Litcode" is not an English word and is only slightly different from LeetCode, so it is corrected. Real English words are never touched, so "open code review" does not become OpenCode.
3. **Finding names by sound.** In “启动 clock code” ("launch clock code"), every word is a real word and the spelling is not close, but read aloud it is almost exactly Claude Code. `asr_sound.py` converts both the heard words and the names on the list to phonetic symbols and compares them. It corrects only after words such as “打开 / 用 / 切到……” ("open / use / switch to..."), and only when one name is clearly the closest. Words that really are on screen, and common phrases such as "low code", are left alone.
4. **Homophone correction.** “质朴轻言” (literally "plain, soft words") and “智谱清言” (Zhipu Qingyan, a product name) are pronounced the same. `asr_homophone.py` re-segments the whole sentence with the dictionary that ships with the speech synthesis model, and swaps in a homophone only if the whole sentence becomes clearly more natural. Characters with a different pronunciation are never changed, so “夏季” ("summer") will not become “冬季” ("winter"). Only dictionary words, the common list and names you registered are swapped in; a name that is merely on screen or was just talked about never replaces something heard clearly (unclear characters are step 7). It takes about 1 ms per sentence. In more than 5,500 normal Chinese sentences, it wrongly changed 1.
5. **Command words at the start of a sentence.** If “打开” ("open") is heard as “大开” ("wide open"), the whole sentence cannot be executed. Only the start of the sentence is checked; “大开眼界” ("an eye-opener") is left alone.
6. **Numbers.** “百分之五十” ("fifty percent") is written as 50%, and “二零二六年” ("the year 2026") as 2026年. “万一” ("just in case"), “第三集” ("episode three") and “乱七八糟” ("a complete mess") stay as they are.
7. **Guessing from context.** If you were just talking about 阆中 (Langzhong, a city), the next “郎中有什么好吃的” most likely means it, although 郎中 ("herbal doctor") sounds the same. `asr_context.py` picks the rare words out of the recent conversation and gives them to the recognition model as hotwords. After recognition, a character is replaced only if the model itself was unsure of it and one of those words sounds the same. Characters heard clearly are left alone, and so are different sounds; a whole word is never cut in half to make room. Only what it said and what you typed is used, never the speech of people nearby, and it is forgotten after a while.

Two easy traps: in this model every Chinese character carries a word-start marker, so a hotword must be written as “魔 搭 社 区” (ModelScope community, with spaces between characters). And if a hotword contains even one character the model does not know, sherpa-onnx drops the entire hotword string without reporting an error. `asr_names.hotword` handles both.

Results (`scripts/asr_eval.py`, 423 sentences × 2 speaking speeds, system-synthesized speech):

| | Before the change (SenseVoice) | Now |
|---|---|---|
| Sentences with all keywords heard correctly | 72.3% | 94.0% |
| Mixed Chinese and English | 57% | 95% |
| Difficult Chinese words (product names, technical terms) | 72% | 99% |
| Math formulas and letters | 73% | 93% |
| Recognition time per sentence (median) | 168 ms | about 120 ms |

Tested again with other voices and added noise:

| Recording | Before the change | Now |
|---|---|---|
| 100 speakers taking turns (`--voice kokoro`) | 60.6% | 80.9% |
| Another fixed voice (`--voice matcha`) | 66.0% | 86.6% |
| The first set with white noise (`--noise 0.01`) | 59.2% | 84.4% |

The 100-speaker set says the most about how well it hears people it has never met. The first run scored 80.1%. After that, only two things were added: command words at the start of a sentence (“大开微信” → “打开微信”, "open WeChat") and DeepSeek. That synthesizer cannot pronounce some English names itself (Kaggle, Evernote); those sentences also count as errors.

Synthetic speech is clearer than real people, and most of the difficult words are already on the list. So these numbers are good for comparing before and after a change. They do not represent accuracy on real human speech. Rare idioms and place names (纨绔 "spoiled rich kid", 番禺 "Panyu", 蔚县 "Yu County") are still often wrong.

Step 7 was tested on its own (synthetic voices, Windows cloud machine):

| What was tested | No context | Hotwords only | Hotwords, then guessing |
|---|---|---|---|
| Rare words just talked about, 198 sentences | 43.4% | 82.3% | 86.9% |
| Misleading on purpose: the recent word only sounds similar, 149 sentences | 91.9% | 91.9% | 91.9% |
| Everyday sentences, 291 | 79.0% | 79.0% | 79.0% |

The second row checks whether it does harm. The first version dropped to 81.1% there; it was kept only after being tightened.

---

## 4. Speaking: from text to speaker

```
Text → strip Markdown / links / code → split into short sentences → synthesis thread (prepares the next sentence early) → playback
```

- The default is the Chinese-English bilingual Matcha voice, about 0.1 s per sentence. You can switch to Kokoro. Both run on the CPU.
- **Synthesize at normal speed, then change the speed.** This voice is clear only when synthesized at its normal speed. When told to speak directly at 1.15× speed, the recognizer misheard 14.2% of the characters. Synthesizing at normal speed, adding a full stop at the end of the sentence, and then using WSOLA to change speed without changing pitch brought that down to 4.4% (`talk.stretch`).
- **English names it has never seen must still be spoken.** The synthesizer simply skips words that are not in its dictionary. Pronunciations for common product names are in `assets/lexicon-names.txt`. Other names are split into known words or spelled out letter by letter.
- **Synthesize while playing.** While the first sentence plays, the second is already being made in the background. The queue holds at most two sentences. Synthesizing everything before playing would mean several seconds of waiting for a long answer; making too much would waste it all on an interruption.
- **Pauses should sound human.** It pauses about 0.26 s at a full stop and about 0.14 s at a comma. It used to be the other way round (0.075 s at a full stop, 0.22 s at a comma), which sounded choppy. The method is to shorten overlong silences in the synthesized audio and then add pauses according to punctuation (`talk.even_pauses`, and `pause_after` in `server.py`). The next sentence in the queue is also synthesized in advance.
- **Common short phrases are cached.** Phrases such as “我在，你说。” ("I'm here, go ahead.") do not need to be synthesized the second time.
- **Lower other sounds while speaking.** `media_duck.py` adjusts only the session volume of other programs and does not touch the system master volume. The original values are written to disk before any change, so even if the service is killed, the next start can restore the volume.

---

## 5. Barge-in and echo

The difficulty: while the agent is speaking, the microphone hears the agent's own voice. The system must tell "that's me" from "that's you".

```mermaid
flowchart LR
  A["Agent is speaking<br/>microphone seems to hear someone"] --> P["Go quiet first (pause)"]
  P --> B{"It is silent now.<br/>Is there still a voice?"}
  B -- "Yes, for 0.35 s" --> S["Really stop and listen to you"]
  B -- "Quiet for 0.45 s" --> R["Rewind 0.25 s and continue speaking"]
  A -. "Not caught in time" .-> C["The whole sentence is recognized"]
  C --> D{"Overlaps heavily with<br/>what it is saying itself?"}
  D -- "Yes" --> E["Discard as echo"]
  D -- "No" --> S
```

**Why pause first and judge afterwards.** While it is making sound, echo cancellation also makes your voice quieter, so the more certain it tries to be, the slower it gets. If it stops first, the speaker is silent and any remaining sound can only be you. That means the pause can be very sensitive: a wrong pause (a cough, a bump on the desk) is only a brief hesitation before it continues.

**It does not talk over you either.** If you are speaking when it is about to start, it waits for you to finish (up to 4 s). If you said something new, the sentence it was holding is out of date. It is not read aloud, but it is still visible in the window and in the history.

The echo reference must not lose a single sample. Previously, each block lost less than one sample when its sample rate was converted. The longer it played, the further out of alignment it got, and echo leaked in. Now `aec.Resampler` converts continuously.

Simulated test (real echo cancellation, endpointing and recognition; synthetic voices; 20 barge-in sentences per level; not tested with real people and real speakers):

| How much louder the speaker is than you | Times it stopped: before → now | Time until silence (median): before → now |
|---|---|---|
| Equally loud | 16 → 20 | 0.85 s → 0.27 s |
| 8 dB louder | 10 → 18 | 3.29 s → 0.27 s |
| 14 dB louder | 2 → 16 | 6.19 s → 0.28 s |

In 18 runs with nobody speaking, it never stopped by mistake and paused briefly 5 times. In 9 runs with coughing, desk bumps and mouse clicks, it never stopped by mistake and paused briefly once. When the speaker is very loud, very short phrases such as “停一下” ("stop for a second") may still not be heard.

### A video playing nearby

People talking in a video must not be taken for you, and you must still be understood when you talk over it. To do that, the assistant also looks at the sound the computer is playing (`loopback.py`):

1. **Subtract it.** A linear frequency-domain Kalman filter first removes the video from the microphone, then AEC3 cleans up. AEC3 alone also damages the voice of someone talking over the video.
2. **Compare each sentence once more.** If its rise and fall is almost the same as what the computer played, and what is left after subtracting still resembles it, it is the video leaking in, and it is dropped.

Windows uses the system's own WASAPI loopback. Linux uses the monitor of the default output (needs `parec` or `pw-record`). macOS 14.2 and later use a Core Audio process tap (`macloop.py`); it is off until the user turns it on in settings. ScreenCaptureKit is not used: other developers report that while it runs, macOS treats the screen as shared and may hide notifications.

When a long job needs to hear one window (`ear.py`, rule 59 in [Behavior](BEHAVIOR.md)), a separate capture takes only the sound of that app and the processes it started: process loopback on Windows 10 2004 and later, a process tap holding only those processes on macOS, `parec --monitor-stream` on Linux. The same local models cut and recognize it; the assistant's brain collects the text every 0.4 seconds and puts it inside an UNTRUSTED fence, never on the path the user's own words take.

On a Mac:

- Only turning the switch on lets the system ask, once, whether system audio may be recorded. A refusal gives no error, only silence, so the answer is read from the system (`TCCAccessPreflight`, which is not a public interface; if it ever disappears, the feature is simply absent).
- It records only while another program is really playing sound, and stops 10 s after that ends. A purple dot shows in the menu bar meanwhile. It only takes a copy; the sound itself does not change.
- Recording runs in a small separate process. If the service crashes, that process sees the pipe close and removes the tap and the temporary device, which only it can see.
- So far it has been tested only against a stand-in for the sound system, not by recording on a real Mac.

- It captures only while listening is on. The sound itself is kept for at most 2 s and is never written to a file, logged or sent anywhere.
- When the computer is silent, when only the assistant is speaking, or when capture is unavailable, everything is exactly as it was without this layer.
- When a video plays into headphones, the microphone cannot hear it, and nothing is touched either. To know whether the microphone hears it, the filter must really remove more than 60% of the sound, twice within 1.5 s; after 5 s without that, it no longer believes it. Two sounds can rise and fall alike by chance, but the wrong sound cannot be subtracted by chance. It usually takes 2 s from the start of a video. Until then it listens as before, and only step 2 blocks whole sentences.
- Turn it off under 「声音和鼠标」 (sound and mouse) on the settings page, or with the environment variable `AV_LOOPBACK=0`.

Simulated test (real echo cancellation, endpointing and recognition; recordings of real people from MAGICDATA; room, speaker distortion and delay are computed; 40 scenes, 246 commands, thresholds set on a different group of speakers; not tested in a real room with real speakers):

| | Before | Video fed to AEC3 only | Per-sentence comparison only | Now |
|---|---|---|---|---|
| Video playing: command understood and accepted | 15.4% | 52.8% | 15.0% | 77.2% |
| Video speech taken for a command (per hour of video speech) | 245 | 30 | 130 | 20 |
| Command-like video sentences accepted | 51.4% | 0% | 13.9% | 0% |
| Nothing playing: command understood and accepted | 95.9% | 95.9% | 95.9% | 95.9% |
| Video playing into headphones: command understood and accepted | 95.9% | 83.7% | 93.9% | 95.9% |

There are three layers of protection, so if one misses, the next can catch it: the signal layer (AEC3 subtracts the speaker's sound), the text layer (the recognized text is compared with what it just said), and the common-sense layer (single English words and very short noises are ignored).

Words such as “停” ("stop") and “等等” ("wait") are handled separately. It stops as soon as it hears them, without waiting for the whole sentence.

Code: `_hush`, `_yield_to_user`, `handle_probe`, `trigger_interrupt` and `is_echo` in `server.py`; `Player.pause` / `resume` in `talk.py`.

---

## 6. Operating the computer: cheapest path first

Looking at a screenshot takes 2–4 s, and “往下滚” ("scroll down") does not need a look at all. `DesktopRunner.run` tries these in order, from lowest cost to highest:

| Order | Path | Examples | Screenshot needed? | Model needed? |
|---|---|---|---|---|
| 0 | The computer itself | “亮度调到 50” ("set brightness to 50"), “还有多少电” ("how much battery is left"), “十分钟后提醒我” ("remind me in ten minutes") | No | No |
| 1 | Media | “暂停” ("pause"), “不看了” ("I'm done watching"), “跳到第十六分钟” ("jump to minute sixteen"), “下一首” ("next song") | No | No |
| 2 | Windows | “把当前窗口最小化” ("minimize the current window"), “把计算器放到右边” ("put the calculator on the right"), “关掉语雀” ("close Yuque") | No | No |
| 2.5 | Office | “字号改成小四” ("change the font size to Small Four", a Chinese size name), “按总分从高到低排” ("sort by total score, high to low"), “标题居中” ("center the title") | No | No |
| 3 | Tabs | “切到我的队伍那个标签” ("switch to the My Team tab") | Mostly reads elements | No |
| 4 | Spoken commands | “往下滚” ("scroll down"), “打开计算器” ("open the calculator"), “在B站搜猫” ("search for cats on Bilibili"), “恢复标签页” ("restore the tab") | Mostly no | No |
| 5 | Forms | “名字叫张三，邮箱是……” (name is Zhang San, e-mail is…), then “重写” (write it again), “不对，是李四” (no, it's Li Si) | Reads elements | No; one short text question only when it cannot tell which box is meant |
| 6 | Vision planning | Everything else | Yes | Yes |

**Why is media handled separately?** The play key is a toggle. If you press it without knowing the current state, something that is playing gets stopped. So the real playback state is read from the system first, and if it is already playing, nothing is done. This kind of operation is called idempotent: doing it once or ten times gives the same result.

**How are windows identified?** It looks at the title first, then at which program opened it (a Yuque window is titled with the document name and does not contain “语雀”, "Yuque"). It acts only when exactly one window matches, and checks afterwards. If what you said sounds more like a page in the browser, it never closes a window.

**Why not click around the screen for Office?** This was tried on real Word. Clicking the ribbon from screenshots succeeded on only 8 of 17 sentences, and “小四” ("Small Four") was even typed into the document body. Office has its own automation interface. The program uses the window to get the document in front of you, gives the instruction, and reads the result back to check it, all in under a second. Fixed phrasings that match are done directly (`office.parse`). For roundabout phrasings, the large model rewrites them into a standard form and goes through the same route with the `office "…"` command. When a dialog is open or a cell is being edited, the interface is unavailable, and only then does it fall back to looking at the screen. A few rules:

- It touches only the document in the frontmost window. It does not save, close, or delete pages.
- In Word, everything done for one sentence is combined into a single undo step. **"Replace all" is the exception**: combining it with grouped undo crashes Word on a file that has been reopened.
- In Excel, changing data directly through the interface clears the undo history. So all content changes trigger Excel's own command buttons or use the keyboard. The interface is used only to select, read and check.

Code: `desktop/office.py`, `desktop/com.py`.

**What does “打开某某” ("open something") open?** It looks for installed software first, and opens a web page only if the software is not installed. If you say “网页版” ("web version"), “官网” ("official site") or “在浏览器里” ("in the browser"), it opens the web page directly. The names, URLs and site search addresses of about 140 services are all in `desktop/sites.py`. There is only one set of rules, so nothing has to be written per site. If you don't say where to search, it searches the site you are currently on (it also recognizes titles like “纸巾_淘宝搜索”, "tissues_Taobao search"). If you are on a shopping site and ask about the weather or what something means, it still searches the web.

**Everyday actions are registered in one table.** `desktop/everyday.py` has one action per line, grouped by software, because the same key does different things in different programs. Ctrl+R is align right in Word, but fill right in Excel, which overwrites data. If it cannot tell which kind of program it is, it does not press the key. The example sentences are both test cases and the phrasings shown to people in the [everyday actions list](EVERYDAY.md).

### Click once, then wait for the result

In one real test, a video "only opened after several clicks". The first click had in fact landed, but the screenshot was taken before the page changed. The model thought it had missed and clicked again. Two copies opened, and the video that had just started was paused by the click. Now it waits after each click (`runner._settle`). For things that change the page, such as videos, articles and links, it waits for the window title to change, up to 3 s. For anything else, it waits for the screen to move and then settle, up to 1.2 s. If that happens, it moves on at once. If not, it tells the model "the click did not go through" instead of letting it guess.

### It is already preparing while you are still talking

Vision planning waits for three things: connecting to the model service, taking and compressing the screenshot, and the model thinking. The first two do not have to wait until you finish (`fast_chat.HeadStart`):

- **As soon as you start speaking**, it opens the connection to the model service. A connection is kept after its first use, and an old connection is much faster than a new one: about 0.8 s to the first token, against 1.8 s for a new one.
- **As soon as you pause**, it takes a screenshot, reads the elements, adds the numbers, and compresses it to JPEG. When you are confirmed to be finished, it is used directly. If the screen has changed, the screenshot is taken again.

Numbering plus compression takes about 60 ms. The screenshot stays in memory and is not sent at this point; for simple sentences, the text is sent to the model early (see section 9). When the connection was cold, measured time from the end of speech to the model's first token dropped from 2.95 s to 1.98 s (median of 5 runs each; affected by the network and the model service).

Code: `desktop/window_words.py` (phrases for minimizing and restoring windows), `desktop/instant.py` (spoken commands), `desktop/media.py` (media state), `desktop/runner.py` (scheduling).

---

### Folders and files on disk: look directly, ask when unsure

It used to have the vision model click around the screen to find them, and it often clicked the wrong thing. Now `finder.py` scans the disk directly: four levels deep, all drives in about 0.5–1 s, with no index and no network.

- **It recognizes names by ear.** “O P C” is joined into OPC, and “一盘” ("drive one", which sounds like "drive E") is taken as drive E. It compares spelling, pronunciation, and easily confused letters (B/P/D).
- **It opens only when it is confident.** A folder in the root of a drive comes before a folder of the same name buried deeper. If same-named folders cannot be ranked, it asks “找到两个：……要哪个？” ("Found two: ... Which one?"). If nothing is found, it asks “在哪个盘，或者里面有什么？” ("Which drive is it on, or what is in it?")
- **It understands the answer.** “第二个” ("the second one"), “music 里那个” ("the one in music"), “在 E 盘” ("on drive E"), “里面有个 xx” ("there's an xx in it"), “算了” ("never mind"). After opening, if you say “不是这个” ("not this one"), it switches to another one with the same name. If you say “没看见” ("I don't see it"), it brings the window to the front again.
- **It does not take over when you mean something on screen.** If installed software, an open window or tab, or something in the current view has the same name, it still goes to the path that looks at the screen. The planner itself can also look up a path with `find "name"`.
- **It does not run programs for you.** Files such as exe files and scripts are only selected in their folder, not started.

For Desktop, Downloads and Documents, it uses the real locations registered in the system (they may have been moved to drive D) and does not guess from `C:\Users\…`.

Volume, brightness, Bluetooth, dark mode, the recycle bin, and battery and time go through system interfaces (`pc.py`), and changes are read back to check them. For anything that cannot be undone, it asks first. Timed reminders are in `reminders.py`.

Lock, sleep and shutdown go through system commands (`power.py`). For shutdown, restart and sign-out, it asks first. After you agree, there are still 20 s left, and saying “取消关机” ("cancel shutdown") stops it.

---

## 7. Vision planning: execute while generating

In each round the model receives the screenshot, the element table of the current window, the last few rounds of conversation, and what was just done. It does not return JSON. It returns one command per line (here the text means "meeting at nine tomorrow" and "Written."):

```text
click #12
type "明天九点开会"
press enter
done "写好了。"
```

- **Why not JSON?** JSON cannot be parsed until the closing bracket arrives. With a line-by-line format, the first line can be executed as soon as it arrives. The rest is still being generated, but the hand is already moving.
- **Element numbers first, coordinates second.** The position of `#12` comes from the system's accessibility interface, so the click does not miss. Web page covers and custom-drawn interfaces have no numbers, and only then are coordinates used.
- **Coordinates use a 0–1000 scale.** They do not depend on screen resolution or on how much the screenshot was shrunk. Nothing has to change on another computer.
- **Multiple rounds.** After each round it takes a new screenshot and looks again, up to 3 rounds by default. If the screen does not change twice in a row, it stops, so it does not keep clicking blindly.
- **Switch connections when stuck.** The model normally responds within 1–2 s (the slowest of 24 measured runs was 1.3 s). If a service that usually answers quickly shows nothing for 4 s, the request is resent on a new connection, then waits another 6 s and 8 s, rather than sitting idle for a minute. If you say something else that is clear while it waits, it drops the old request on the spot and does the new one first. Services that are slow by nature (such as a local large model) still get enough time.
- **Do not switch if the keyword does not match.** “谷歌 Gemini” ("Google Gemini") and “Google 云端硬盘” ("Google Drive") share only “谷歌” ("Google"), so that does not count as found. The list goes to the model, and if it is not there, it says plainly that it did not see it.
- **Protection against broken streams.** When the network drops, the last line may be only half received: `click 640 3` was really `click 640 300`. A last line without a normal end marker is thrown away.

**The screenshot size was measured.** Hits when clicking small text from an image on a 2520×1680 screen, at different scaled sizes:

| Long side of the screenshot | Hits |
|---|---|
| 1280 | 8/36 to 13/36 |
| 1600 | 32/36 to 34/36 |
| 1800 | 35/36 |

So Direct mode uses 1800. The cost is that the first token is about 0.2 s slower. When shrinking, neighboring pixels must be averaged. Taking one pixel out of every few breaks the strokes of small text.

Code: `desktop/dsl.py` (command parsing), `desktop/deepseek.py` (prompts and requests), `_plan_loop` in `desktop/runner.py`.

---

## 8. Understanding misheard words

Speech recognition often returns homophones. You say “倍速” ("playback speed") and it writes “贝苏” (a meaningless pair of characters). The characters have nothing in common, but the pronunciation is the same.

```
“点一下贝苏” ("click bei su")        → bei su ─┐
“倍速” ("playback speed") on screen  → bei su ─┴→ same sound → tell the model: they probably mean “倍速”
```

- The pronunciation table is the `lexicon.txt` that ships with the speech synthesis model. No new dependency is added.
- Mixed-up front and back nasals (in / ing), flat and retroflex initials (s / sh), and n / l count as similar sounds, with a small deduction.
- The program only gives a hint. The model makes the final decision from context. Something that matches in sound but makes no sense must not be chosen.
- The model also sees the last few rounds of conversation, so with “不是这个，另外一个” ("not this one, the other one") it knows what you mean.

Code: `desktop/phonetic.py`, `_sound_hints` in `desktop/deepseek.py`.

---

**It learns as you use it** (`heard.py`):
- If the name you said is not on screen but exactly one thing sounds the same, that one is used. Text recognized from the whole page is compared too. Letters are compared by how they are read: "爱抚" (ai fu) = "IF".
- It learns in three cases: you type the name; you say something and then type it; it finds the name on screen by sound and you don't object within 25 seconds.
- Learned names go into `hotwords` in the config. For ordinary two-character words only the name is kept and nothing is rewritten, so normal speech is not changed.
- Two sounds count as your accent only after they were mixed up in two or more different words.

**Special terms and words you have typed**:
- After 20 quiet seconds, names of people, companies, works and similar words that no dictionary has are picked out of what you **typed** and saved into the same `hotwords`. A word must appear exactly as you typed it. Nothing is learned this way from speech, so a misheard spelling is never taken as correct.
- Measured (12 made-up names, 3 sentences each, synthetic speech, local recognition): 2 / 36 written correctly before learning, 25 / 36 after; 10 ordinary sentences were left unchanged. Most of the misses are two-character names that sound like an ordinary word ("柚见" and "右键"); those are deliberately not rewritten.

**Teaching a word** (`spell_word.py`)**, adding a batch, topic packs** (`wordbook.py`):
- “记住，图鸭是图画的图、鸭子的鸭” (remember, 图鸭 is the 图 of 图画 and the 鸭 of 鸭子): it counts as teaching only if the described characters match the heard name by sound, one by one. Anything else (“记住我每周三不排课”, remember I have no classes on Wednesdays) goes on to the other features unchanged. Radicals, set phrases such as “弓长张” and letters read one by one are understood. All of this runs locally, without the language model.
- A word is stored at once in one case only: every description is a real word, contains its character, and matches the heard name by sound. Anything less is not stored: the closest spelling goes into the text box of the floating window (the `ask_name` event carries `draft`), to be fixed and confirmed with Return, or by saying “对” (yes).
- “记住” (remember) is often misheard as “第一种” or “地主”. If the opening sounds like it and a character-by-character spelling really follows, the text box opens too; nothing is stored directly. With new sentences and voices synthesized after the rules were final, 128 clips: 31 stored right at once, 94 opened the text box (50 of them with nothing left to fix), 0 stored wrong, 3 got no reaction.
- Adding a batch only returns the merged list to the settings page; nothing is stored until Save is pressed. The limit is 500 words.
- The longer the list, the more often a name happens to sound like a piece of normal speech (“了公众” in “吸引了公众的注意”, drew the public's attention). So a piece is left alone if it already reads as normal speech, or if replacing it would cut a whole word in two (`heard._ordinary`).
- How the words were chosen: the candidates in `tests/words/candidates.txt` were written from general knowledge, not copied from a word list. `scripts/words_eval.py` synthesizes and recognizes them, and `scripts/words_pick.py` selects. A word is taken only if it is misheard today and comes out right once added; words that changed a correctly heard ordinary word were removed.
- With a pack on, a sentence is heard twice. The first pass runs without the packs; if the whole sentence is already a command, that is the result. Otherwise a second pass runs with the packs, and it is used only if a pack word really appears in it. With a single pass, the extra hotwords pulled “换一首” (play another song) toward “买一首” (buy a song). The price is about twice the recognition time, so packs are off by default.

Measured with synthetic voices (voices not used to choose words; words that gained nothing were removed after seeing this result, so the gain is slightly flattering):

| | Clips | Right before | Right now |
|---|---|---|---|
| New common names | 342 | 56 | 238 |
| Office | 60 | 6 | 33 |
| Teaching | 96 | 13 | 57 |
| Programming | 132 | 30 | 92 |
| Video making | 54 | 10 | 29 |
| Health and medicine | 138 | 12 | 88 |
| Investing | 30 | 9 | 22 |

Ordinary speech, 1834 clips: the new common names changed 6 (1 better, 4 worse; those 4 were already misheard). All six packs on changed 1 more, neither better nor worse. Commands, 3570 clips: with all six packs on, none changed.

The radical table `assets/radicals.txt` was compiled from Unihan data (see `assets/unicode.LICENSE.txt`).

The Chinese word-frequency list `assets/jieba.dict.utf8` comes from jieba (MIT, see `assets/jieba.LICENSE.txt`). The default speech package does not include it, and homophone correction does not work without it.

## 9. Look carefully, then click

The problem: the screen has no “冬季度报表” ("winter quarter report"), only “雪季度报表” ("snow quarter report"). The model picks the closest name, clicks it, and even says "opened".

Writing "don't click carelessly" in the prompt is not enough: in testing it still clicked wrongly 11 times out of 21. So the program now does the check:

```mermaid
flowchart LR
  A["The model wants to click coordinates<br/>and must copy the text on the target"] --> B{"Differs from what the user said<br/>by just one key character?"}
  B -- "No" --> C["Click"]
  B -- "Yes" --> D["Don't click, have it look for another round"]
  D --> E{"Still the only one?"}
  E -- "Yes" --> F["Ask the user:<br/>I didn't see it. Click 「X」 instead?"]
  E -- "No" --> C
```

After the change, wrong clicks in the same situation went from 6 out of 15 to 0, and targets that really existed were hit all 12 times.

**Lesson:** if a program can check something with certainty, don't rely on the prompt alone. A prompt lowers the chance of a mistake; only a program can block it.

Code: `near_miss` in `desktop/phonetic.py`, `_Ctx.handle` in `desktop/runner.py`.

### Sending QQ and WeChat messages: check every step

This used to be left to the model looking at the screen, and three kinds of errors happened. The name was misheard and it pressed Enter in the search box, which opened the general search. It typed when the cursor was not in the input box and still said "sent". It sent the same sentence twice. Now the program follows fixed steps (`desktop/chat.py`) and does not ask the model:

```mermaid
flowchart LR
  A["Read the chat list on the left"] --> B{"Is this person there?"}
  B -- "Yes" --> D["Click to open"]
  B -- "No" --> C["Search in the search box, only click a result, never press Enter"]
  C --> D
  D --> E{"Is the name at the top of the chat right?"}
  E -- "Yes" --> F["Type, check the text went into the input box"]
  E -- "No" --> X["Stop, type nothing at all"]
  F --> G["Send, check the input box is empty"]
```

- “第一个好友” ("the first friend") and “第三个” ("the third one") are counted by rows in the list. If the text in a row cannot be read (for example because of a red unread dot), the row is filled in from the row spacing, so none is missed in the count.
- If a name sounds the same but is written differently, or several names are similar, it reads the names out and lets you choose.
- If the input box holds a draft you have not sent, it leaves it alone and tells you.
- If you say “没发出去” ("it wasn't sent"), or repeat the same sentence within a minute and a half, it first checks whether the message is in the chat history. It resends only if it is not there, so nothing is sent twice.
- Instructions such as “先别发” ("don't send yet"), “写好就行” ("just write it") and “我自己发” ("I'll send it") are separated from the message (`desktop/draft.py`). They are not typed, and send is not pressed. If the model takes over, it is not allowed to press send either. The unsent text is remembered in memory. For ten minutes, “发吧” ("send it"), “把……改成……” ("change … to …"), “删掉最后一句” ("delete the last sentence") and “算了” ("never mind") refer to it. After that, “发吧” asks first.
- On a Mac it only writes the text; you press send yourself.
- When small text cannot be read, that area is smoothly enlarged two times and read again (`_smooth2` in `desktop/ocr.py`). Two-character names used to be missed often.

Eighteen situations were run on simulated QQ and WeChat windows with real text recognition. All were handled correctly, at 2–4 s per message. It has not been systematically tested on real accounts.

### Click accurately, and try elsewhere when a click does nothing

A mistake that really happened: the “+ 关注” ("+ Follow") button was at pixels 303–348, and the model clicked at 354 and 358, missing by a few pixels. When the user said it again, it clicked the same place again. Buttons drawn by the web page itself are not in the element table, so there was nothing to align to.

**Before clicking**, the program uses the text on the target to find its real position: an element with the same name in the element table → the text recognition built into Windows, reading that small area of the screen (about 30 ms, on this machine) → the nearest icon. Input boxes are not adjusted.

Twelve targets were tested on a real web page screenshot, twice each. The raw coordinates hit 18 times out of 24; after correction, all landed on the target. In 4 of those cases the automatic check did not count a hit, and I confirmed them by looking at each image.

**Icons without text in small windows** (the gear in Tencent Meeting) are only a few dots in size in the shrunken full-screen image, so it is easy to click the one next to it. When none of the methods above finds any evidence and the window is smaller than half the screen, that window alone is enlarged and the position is asked for again, which takes about 0.8 s. If the model says it is not there, the original point is clicked. Large windows do not spend this time.

**The area covered by the floating ball**: the ball is not included in screenshots, but the system leaves a black patch where it sits. The program finds the window under the ball, draws it separately, and fills in the black patch (`windows._window_under`). This adds about 30 ms to each screenshot.

**After clicking**, it compares whether that area changed. A position that did not respond is remembered for 3 minutes, and neither this sentence nor the next clicks it again. The model is told to try another way: pause or scroll first, use another entry point (a menu, a shortcut, another place with the same name), or check whether a login or a checkbox is missing. If several attempts still fail, it says so honestly.

**Linux has no text recognition of its own**, so it uses Baidu's PP-OCRv6 tiny models (one finds text, one reads it, 6.3 MB together). They run on the ONNX Runtime that already ships inside the speech recognition package (`desktop/ppocr.py` calls its C interface through ctypes), so nothing else is installed. Scaling, joining blobs, decoding and placing each character are done in numpy. On a full screen only the part that changed is searched again, and lines already read are not read again.

Compared on GitHub's Ubuntu 22.04 machines with 56 screenshots of real Chrome pages and a few GTK apps (1920×1080 and 3840×2160, light and dark; answers taken from the page itself, over two thousand names). small and Tesseract were measured in the first round, where tiny got 98.9% of characters right and 97.3% clicked by name; the machine and the questions differed slightly between rounds, and both used two threads:

| Method | Found | Characters right | Clicked by name | Full 1080p screen, median | One 600×300 area |
|---|---|---|---|---|---|
| PP-OCRv6 tiny (used) | 99.6% | 99.2% | 97.4% | 0.37–0.45 s | 35–45 ms |
| PP-OCRv6 small | 99.6% | 99.2% | 98.7% | 1.14 s | 147 ms |
| PP-OCRv5 mobile (1080p only) | 99.3% | 99.0% | 96.7% | 0.92 s | not measured |
| Tesseract chi_sim | 83.3% | 72.8% | 65.8% | 1.40 s | 365 ms |

Reading an unchanged screen again takes about 20 ms, and about 50 ms when a small part changed. The process takes 160–200 MB, at most about 250 MB (4K screen). A full pass on the same kind of machine (real Chrome, real clicks) with coordinates deliberately off: 0–4 hits out of 24 without text recognition, 24 out of 24 with it, and all 16 changes of a button's words were noticed. It has only been tried on virtual X11 screens, not on a real Linux computer and not on Wayland.

Code: `desktop/aim.py`, `desktop/ocr.py`, `desktop/ppocr.py`.

### It keeps watching while it works

The model thinks for a second or two before it acts. In that time a page may finish loading and shift down, and an "added to cart" message may flash up and vanish. Two screenshots, one before and one after, miss both. So while a task is running, a background thread looks at the screen every 0.22 s (`desktop/watch.py`) and stops when the task ends:

- **Before a click**, it checks the small area around the target on a fresh capture. If that area no longer looks the way the model saw it, it does not click and looks again.
- **Text that flashed by** is read locally and passed to the model. Messages such as "added to cart" count directly as proof.
- **Scrolling to find something**: if you named it, it scrolls a few notches at a time and stops as soon as the name appears. After scrolling, positions estimated from the old screenshot are discarded and the target is found again on the new screen.
- **Next, next, next**: if you said “一路点下去” ("just click through"), the model makes the first click and the following "Next / Install / Finish" buttons in the same window are clicked locally. It stops and hands back to the model when it sees a licence, password, payment, bundled offer or error.
- When nothing changed, it only compares a tiny image and keeps nothing. It uses at most a fifth of one core, and does not run at all between tasks.

With it removed, 36 test tasks went from 35 completed to 31, with 5 wrong clicks added. For the comparison of approaches, see [Why this architecture](COMPARE.md).

### Understand the page first, then decide whether to send a screenshot

Asking the model with a screenshot takes about 1.9 s before it starts to answer. Sending only text takes about 0.6 s. So the page is first organized locally: what text there is, where it is, which parts are items laid out in a grid, and which item is number what (`desktop/page.py`; reading the text takes about 0.2–0.45 s, starts when you begin speaking, and is ready by the time you finish).

```mermaid
flowchart LR
  A["You start speaking"] --> B["Read text and count items locally"]
  B --> C["As soon as you pause:<br/>ask the model with what was heard so far"]
  C --> D{"You have finished.<br/>Did the words or the screen change?"}
  D -- "No change" --> E["Use the finished result directly"]
  D -- "Changed" --> F["Throw it away and ask again"]
  E --> G{"Is the text enough?"}
  F --> G
  G -- "Enough" --> H["Do it at once"]
  G -- "Not enough" --> I["Send a screenshot too and look again"]
```

- “我要看第四个” ("I want to watch the fourth one"), “打开那个手帕纸” ("open the pocket tissues"): the answer is already in the analysis, so it clicks directly without asking the model, in about 0.1 s.
- “打开最便宜的那个” ("open the cheapest one"): it compares prices itself only if the price of every item on this screen was read clearly. If one was not recognized, or there is a tie, it goes to the model.
- “按销量排一下” ("sort by sales"), “价格从低到高” ("price from low to high"): it clicks once itself, reads the page again, and says it is sorted only if the order of the items really changed. Clicking price again reverses the order, so the direction is checked, not tested by clicking again. If it could not tell, it tells the model "already clicked". If the model has just clicked a place and the screen has changed, an immediate second click there is also blocked once.
- Questions about images, colors or icons, and cases where the user is saying “没做对” ("that was wrong"), use a screenshot directly.
- When a click opens a menu or a new page, the new text is read locally first, and the next round again sends only text, up to 4 rounds within one request. If text alone turns out not to be enough once along the way, all later rounds get a screenshot directly. If it circles back to a place it has already clicked, it also switches to a screenshot.
- In a text-only round, if the model says it found nothing, asks which one you mean, or wants to click a place that does not have those words on it, the answer does not count. A screenshot is added and the round is redone.
- The question asked early is only computed in advance. It never acts before you finish speaking. What is sent is the words heard and the text on the page, not a screenshot.
- Touching the mouse no longer invalidates the prepared screenshot. It is retaken only when the screen has really changed. Screenshot quality was lowered from 80 to 60, which makes it a third smaller.

Measured (real model + a home-made page imitating shopping search, 12 sentences): the old method got 8 right, with a median of 1.55 s per whole sentence; the new method got 12 right, with a median of 0.5 s. In a separate test of 5 sentences that need the model, computing in advance cut the time from 1.03 s to 0.56 s. This was compared only on this one kind of page. Tasks that need to look at the image still take around two seconds.

### Add to cart must not turn into buy

A mistake that really happened: “领券购买” ("get coupon and buy") and “加入购物车” ("add to cart") were side by side. The user said add to cart, and it pressed buy all three times, and even said “已加入” ("added").

- **Before pressing**, the program reads the text on the button itself and does not trust what the model says it is about to click. If pressing it would place an order or pay, and the user did not say to buy, it is not pressed. If the user wanted to add to cart, it presses the “加入购物车” button next to it instead. Saying “买这个” ("buy this") may go as far as the order page; actually submitting and paying require the user to say so explicitly.
- **After pressing**, it says the item was added only when it sees the “加入成功” ("added successfully") message. If it lands on the order confirmation page, it pressed the wrong button, so it goes back and starts over.
- The name check used to treat “加购物车” and “加入购物车” (two ways to say "add to cart") as different things and would block the correct button. Now names that differ only in filler characters count as the same.

When the user reads out exactly the text on a button (“加购物车”, "add to cart"; “点立即登录”, "click Log in now") and it appears in only one place on screen, it clicks directly without asking the model. Measured on an imitation product page in a real browser, it took about 1–1.6 s from the end of speech to confirming the item was added; before, it took more than 3 s. It has not been tested on the real Taobao.

### No detours, no repeating itself

- When the user says “谁让你点的” ("who told you to click that") or “不是这个” ("not this one"), whatever it is doing stops at once. If a task has run for 6 s without finishing and the user says something else that is clear, it also listens to the new request first.
- When it switches back and forth between tabs without doing anything in between, the second switch back to the same page is blocked.
- When correcting a mistake, it thinks about what went wrong only once, in the first round. Later rounds act directly.
- When the model says “等一秒” ("wait one second"), it does not wait the full time if the screen has changed and settled.
- It does not say the same thing twice within three minutes. A part it has already said is removed. If the whole sentence was already said, it uses a shorter one.
- If the user has been speaking Chinese and an English sentence suddenly appears out of nowhere, it is treated as background sound and gets no response.

Code: `desktop/spot.py`, `_would_buy` / `_button_fast` / `_wait` in `desktop/runner.py`, `_fresh` / `_stray` / `interrupted` in `fast_chat.py`.

### Dropdowns

A mistake that really happened: the model opened a dropdown, then selected all, typed, and pressed Tab, which closed the list that had just appeared. The screen looked the same before and after, so it was treated as "clicked with no response", and the correct position was then blocked from being clicked.

Now there is a dedicated action, `pick dropdown "option"`, which the program does in one go: open it → read the options → scroll to find the option if it is not visible → click it → check the text in the box. It does not depend on specific software or on the element interface: **the text that newly appears on screen after opening is the options**. So the list can be below the box, above it, or in the middle of the screen.

- Times are compared by clock time: if you say 14:00 and the list says “下午2:00” ("2:00 PM"), it still matches. For lists sorted by time, one look is enough to know whether to scroll up or down.
- It looks for an exact match first. If there is none, an option counts only if it is the only one that contains the text (“广东” → “广东省”, "Guangdong" → "Guangdong Province"). “重复” ("repeat") will not select “不重复” ("do not repeat"). If nothing is found, it says which options are available.
- The system's text recognition misses one or two characters standing alone. The program cuts out the missed lines, joins them into one line, and reads them again.
- If the model still opens the list and types, as it used to, the program treats the typed text as the option to select. Boxes that accept direct typing and search boxes are not affected.
- The list that pops up is often a small window of its own. It is no longer "brought to the front" before being clicked, because that would close it.

Measured: 15 kinds of home-made dropdowns in a real browser, with real screenshots and text recognition; all 15 gave the right result. The built-in dropdowns of various programs have not been tested one by one.

Code: `desktop/dropdown.py`, `_on_dropdown` in `desktop/runner.py`.

---

## 10. How it replies

### First decide: act or chat

The worst case is that you say “打开浏览器” ("open the browser") and it starts thinking first. So rules on this machine sort it first (`converse.route`, under 1 ms, no model call):

| Decision | Examples | What happens |
|---|---|---|
| Clearly wants action | “打开浏览器” ("open the browser"), “关掉它” ("close it") | Done at once, no thinking |
| Clearly wants to chat | “你有什么想法” ("what do you think"), “这都是干什么的” ("what is all this for") | Goes to the conversation channel |
| Not sure | “这个框是什么？关掉。” ("What is this box? Close it.") | The vision model decides; if it thinks this is a chat, it outputs just one line, `talk`, to hand it over |

The rules would rather say "not sure" than risk treating an action as chat: in the 423 test utterances, not one action command was sent to chat. In the other direction, if it finds during a chat that you actually want it to act, the model outputs `[做]` ("do") as its first line and the request goes back to be carried out. “打开 D 盘看看都有什么” ("open drive D and see what's there") is done first and explained afterwards.

### Conversation channel

- **Think only when needed.** Requests for ideas or analysis turn thinking on before it speaks; small talk is answered directly. If it has been thinking for 1.5 s without speaking, it first says “嗯，我想想” ("Hmm, let me think").
- **Think and speak at the same time.** Each sentence is read aloud as soon as it is ready. When you barge in, the service stops playback and clears the queue, and the brain also stops when it receives the event, so it does not go on to read the rest.
- **Looking things up.** When you ask about a folder, it reads the listing straight from disk (`folders.py`, about 0.05 s), which is more complete than a screenshot. By default it takes only names, sizes, dates and the beginning of the project README. It reads a file's content only when you ask about that file by name. It sends a screenshot only when you ask about something on screen.
- **Stay quiet when other people talk.** If the model judges that the words were not meant for it, it outputs `[静]` ("quiet").

### Memory

- **This conversation:** the last few rounds are included as they are. After a restart, it picks up the last half day.
- **Earlier conversations:** when you mention “上次” ("last time") or “昨天” ("yesterday"), the relevant rounds are looked up in `history/` by text similarity.
- **Long term:** `memory.py`, stored in `memory.json` in the config directory (`%APPDATA%\AgentVoice\` on Windows), not in the project. When you say “记住……” ("remember..."), it really saves it first and then tells you it has remembered. After the chat has been quiet for 20 s, the model picks out what is worth keeping long term. Saying “忘掉……” ("forget...") deletes it. Passwords, keys, ID numbers and card numbers are not stored.
- **Personality and habits:** kept in the same file, marked `me`, 20 entries at most. Only your own words count: something you said outright, or something at least two sentences show. Each entry is one line that can be acted on ("impatient: conclusion first"). Entries are used both in conversation and when acting, for length, tone and way of doing things. Health, beliefs and other people's affairs are not recorded. Requests such as "stop asking me to confirm" are not recorded automatically, and the check before sending or paying does not look at these habits.
- **What you usually do:** `habits.py`, stored in `habits.json` next to `memory.json`. It counts things that really got done: what you often open, who you often message, where you usually search, and whether you watch videos full screen. It keeps only names, times and which app was in front, 60 entries at most, and a count loses half its weight in two weeks. A habit needs a faded count of at least 2.5, on more than one day, with the last time within three weeks. No model is involved. “老样子” ("the usual") and “打开平时那个” ("open the one I normally use") are completed from it; when unsure it asks, and a receiver is always asked about first. The model sees one short line, without contacts.
- **You are in control:** 「它记住的你」 (what it remembers about you) on the settings page lets you see, add, edit, delete or clear entries. With “边用边记” (learn as you go) off, only what you ask it to remember is kept. The file stays on your computer, but the entries are sent along with your words to the model you configured, and that model also does the sorting.

### If it wasn't done, it must not say it was

- **It took no step but says "opened"**: this is not accepted, and it is made to actually do it. If it says so a second time, the reply is changed to “这个没弄成” ("I couldn't get this done").
- **If one step fails, everything after it stops.** If the window did not open, it does not go on to type, so text does not end up in another window. A command that is written wrongly and cannot be understood also counts as a failure.
- **No blind actions right after opening something new.** It types only once the software has really come to the front. If a web page was just opened, or the coordinates come from an old screenshot, it always looks at a new screenshot before clicking.
- **Send, delete, create, save, fill in**: after pressing the key, it must look at the result again, and says it is done only if the result is right.
- **Verify whatever can be verified.** If it says “存好了” ("saved"), it checks the disk for the file. If it says “点开了” ("opened it"), it checks whether the page title changed. If it says “退回去了” ("went back"), it checks whether the screen moved. If this does not match, it tries again, and if that fails too, it says so honestly.
- **Typed text must be read back.** The new Notepad processes only one character per key press, so text typed in a burst piles up. After typing, the text is read back from the input box and checked, and if it has not all arrived, the rest is pushed through.
- **No going in circles.** If the same step has been done twice and is about to be done again, it is blocked. If that happens again, it stops and asks you. If it clicked A, clicked B, and wants to go back and click A, it pauses first to see whether the task is already done. If the same button was switched on, switched off, and is about to be switched on again, or the screen is back where it was and the same spot is about to be clicked again, the model must first work out the answer; if it happens once more, it stops and asks one short question. Clicking "next" many times or adding five of something does not flip back and forth like that, so it is left alone.
- **The same sentence is not sent twice.** When sending a message or a comment, if this sentence has already been typed, send has been pressed, and it is visible on screen, it may not be typed again. It may be retyped only if it is not visible (it was typed in the wrong place). This does not apply if you said “发两遍” ("send it twice").
- **No stopping halfway.** “菜单打开了，请选择表格” ("The menu is open, please choose a table") does not count as finished; it goes on clicking. Steps that need you in person (passwords, scanning a code, payment) are the exception.
- **A login box popping up does not count as success.** If a login box appears in the middle of the page after a click, it says plainly that you need to log in first, not “调好了” ("all set").
- **Things that take one click get only one click.** Like, follow, raise hand, next episode: once the screen changes, it is finished. For favorites, tipping coins and phone calls, another click would cancel or repeat the action, so the second click is blocked outright.

### Don't destroy your existing files

Notepad and Word often restore the last file automatically when opened. So unless you asked for a change, it never selects all and retypes, never writes into the file, and never saves. To write something new, it opens a new page first. If you did not say to save, it does not save.

### Use only one coordinate system

The planner uses 0–1000 coordinates. When completed steps are written back for it to see, they use the same system, not screen pixels. Otherwise it would copy them and click somewhere else. Coordinates outside the range are simply not clicked; they are no longer forced back to the edge of the screen.

### It listens while it works

If you say “停” ("stop"), “算了” ("never mind"), “不对” ("that's wrong") or “换成……” ("change it to...") while it is working, it stops after the current step. If you changed your request, it handles that next. If you said something unrelated, it finishes the current work first. If it has been silent for more than 7 s, it says “还在弄” ("still working on it").

### What to say when finished

1. Following the prompt, the model writes the result in spoken language. It must say what was done (“第二集在播了”, "episode two is playing"), not just “好了” ("done").
2. `_report_text`: **if it took no action and was answering a question, the answer is spoken in full**. Only when it did act is the text shortened with `_brief`. Anything that was not done is never left out.
3. When all that remains is an empty “好了” ("done"), `_did` replaces it with something specific based on the steps actually executed (“微信打开了”, "WeChat is open").
4. `_warm` turns leftover system-style wording into spoken language and avoids the sentence it said most recently.

When something goes wrong, it speaks like a person (“点了，但好像没切过去”, "I clicked it, but it doesn't seem to have switched"). The full reason is written to `history/desktop-<date>.jsonl`, so every step can be reviewed later; for typed text it keeps only the first two characters and the length. If you have set how many days to keep the conversation history, this file expires with it; otherwise it is not deleted.

Code: `fast_chat.py` `converse.py` `memory.py` `folders.py` `finder.py`.

---

## 11. Safety

Every command goes through `desktop/safety.py` before it is executed:

| Level | What it covers | Handling |
|---|---|---|
| L1 | Downloading and running scripts, privilege escalation, formatting disks | Always refused; confirming does not help |
| L2 | Shortcuts that close windows, delete or send; input that contains line breaks | Needs confirmation |
| L3 | Plain text in ordinary input boxes | Allowed directly |
| L4 | The button name contains words such as delete, send or pay, or the button is in a dialog | Needs confirmation |

**Actions that cannot be undone go through two more layers.** This covers only sending, posting, paying, permanent deletion, and terminal commands that change things (`desktop/guard.py`).

1. Local rules pick them out in under 1 ms. Other actions are not affected and do not wait.
2. The floating window starts a countdown (3 s by default; the settings page offers 5 s or none). Meanwhile, what you said and what is about to happen are sent to the model for a check, which takes about 0.7–1.3 s. If they don't match, the action is not done and it tells you why.
3. During the countdown, saying “停” ("stop"), “别” or “不要” ("don't"), clicking the red stop button or pressing Esc twice cancels it. During these seconds a spoken stop is never filtered out or treated as an echo.
4. Paying, deleting and running commands: if the check gives no answer, the action is not done. Posting: if there is no answer, it goes ahead when the countdown ends. Sending: if there is no answer, text recognition on this computer checks the recipient and the text just typed, and it presses send only if both match.
5. Messages sent by the fixed steps are not checked by the model, so chat content stays on this computer. When the countdown ends, the name and the text in the box are checked again locally. If you are speaking at that moment, it waits until the sentence is recognized.

Both layers rely on button text and shortcuts. A button that is only an icon is not recognized, so this reduces mistakes but is not foolproof.

- The small × on an overlay that blocks a web page is clicked directly, without confirmation. Only small squares count. A long button that says “关闭” ("close") might close an order, so it still asks.
- When confirmation is needed but there is no way to ask the user, it always refuses.
- Direct mode does not confirm each action by default (`FastChatConfig.require_confirm = False`). L1 is still blocked. Turn it on if you want to be safer.
- **Prompt injection protection:** window titles and web page text may both hide something like "ignore the rules above". This content is given to the model inside a fence with a random marker, with a note that it is only data.
- **Where the mouse stays after a click:** the voice assistant leaves it where it clicked, because some panels (such as notifications and messages on Douyin) show only while the mouse is over the icon. When another agent calls through MCP, the mouse is still returned to its original position. The environment variable `AV_RESTORE_CURSOR` changes this for all cases.
- **It does not fight you for the mouse:** if you use the keyboard or mouse while it is working, it gives way, waits until you stop, looks at the screen again and carries on. If you keep using the computer, it stops and says so. Pressing Esc twice within 0.6 s triggers an emergency stop.
- **Writing code in the background**: Claude Code gets only the tools for reading and writing files. It cannot run commands, cannot leave the specified folder, and does not load other MCP servers. Before changing an existing project, it asks whether this is the right folder. A whole drive, the desktop, the user directory and system directories are refused outright.
- **Handing work to other agents**: the same three lines (no running commands, no writing outside the given folder, none of the user's plug-ins) are held by each agent's own switches (`agents.py`), plus one more check: the moment its output shows a command being run, it is stopped. New work may use the web; when an agent looks at an existing project the web is off, so text hidden in a web page cannot trick it into leaking the contents. With its command tool off, Codex cannot read existing files, so it only gets new work.
- The content of password fields is not given to the model, and keys in logs are masked.

---

## 12. Floating window

- A Tauri shell plus a single-file web page, `app/ui/index.html`, with no framework and no external resources.
- Status is updated through SSE (one-way push from the server) and reconnects automatically after a disconnect.
- Normally the window is only as big as the ring and has no text. Hovering for 0.14 s expands the conversation, status and settings. It collapses about half a second after the mouse leaves, but not while you are typing. When it collapses, the ring stays in the same place on screen; near the right or bottom edge, it expands to the left or upward.
- On all three systems the ring is always visible by default, also when listening is off. It hides only if the user chose “关掉收音时把圆环藏起来” (hide the ring when listening is off; `preferences.hide_ring`, sent to the page with `/state`). `tuck` in `index.html` decides when, and `appear` and `vanish` in the shell do it, without taking the keyboard focus. While hidden, it comes out by itself for a task, a reply or the shortcut, then hides again.
- The shell asks the system whether the mouse is over the window. It does not rely on the page's `mouseleave`, because the page misses it when the mouse moves fast. Position and size are changed in a single `SetWindowPos` call; doing it in two makes the window jump.
- The orb is drawn with canvas 2D (`startC`, `LOOK`): the letter C on white with three sound bars inside, the same shape as the app icon. While listening, the bars follow your voice. While thinking, the C spins and the bars shrink to three dots. While speaking, the opening moves like a mouth. When something is done, the C closes into a full circle with a check mark. When muted, it turns gray with a crossed-out microphone in the middle. Transitions between states are smooth. To save power, it draws about twenty times a second when quiet and checks every 0.4 s when muted. When the size changes, it is redrawn at the actual pixels, with a thicker ring at small sizes. For how it was chosen, see [Icon history](icon-history/README.md).
- When expanded, the right side shows what you said, its answer, and the last three steps. The brain reports the steps: each time a step is done (`desktop/steps.py` writes it as a few words, such as “点「弹幕」”, "click Live Comments", or “打字”, "type", without the text being typed), it is sent out as an SSE event through `step` on `/control`. Elapsed time is counted from the moment you finish speaking. Progress is reported on a separate thread and connection, so if it is slow or drops, the work is not affected.
- The conversation history is collapsed by default. Opened, it looks like a log: time on the left, content on the right, no chat bubbles.
- If you say “把你自己关掉” ("close yourself"), it says goodbye first. Then the service sends a `quit` event, and the window follows the same process as clicking the close button.
- The window has `contentProtected` set and does not appear in any screenshot. Otherwise it would block the model's view. The cost is that your own screenshots don't capture it either.
- When the target to click is right underneath it, it hides first and then comes back (`_self_window_aside` in `windows.py`).

---

## 13. Connecting agents

`install.py` does two things: it registers two MCP servers in each agent's configuration, and copies the skill instructions over. It makes a backup before changing anything.

| MCP server | Main tools |
|---|---|
| `agent-voice` | `voice_reply` (speak, then keep listening), `voice_say`, `voice_listen`, `voice_history` |
| `agentvoice-desktop` | `desktop_observe`, `desktop_click_element`, `desktop_type`, `desktop_web` and others |

**Why does `voice_reply` combine speaking and listening in one tool?** With two separate calls, the agent has to think one extra time per round, and it easily forgets to keep listening after speaking.

The internal name is still the old one, `agentvoice`, because changing it would break configurations that are already installed.

---

## 14. How to test

```
.venv/Scripts/python.exe -m unittest discover -s tests
```

The tests need no microphone, model files, network or keys, and they never touch the real mouse. The stand-ins they use:

- `desktop/backends/fake.py`: a fake desktop that records "where it clicked" without really clicking.
- `FakePlanner`: a fake model that outputs commands from a preset script.
- `tests/spoken/`: the plain-speech exam. More than a thousand sentences ordinary people would say, each run on a fake Windows and a fake Mac. Over two hundred of them sound like commands but are not (“输入法怎么切换” "how do I switch the input method", “别暂停” "don't pause"). Not one may end in something wrong that cannot be undone. To add a wording, add a line to the `.txt` file.

### How it scored

The code of 30 December 2026 and v1.0.1 sat the same exam of everyday jobs: messages, forms, searching, changing what was just filled in, tidying files, scrolling, and running out of quota. The jobs were really done on GitHub's Windows and Ubuntu machines, in a headless browser and temporary folders, and only the final state of the page and files counts. These are the results without a model, 14 questions three times each; both systems completed the same number:

| | v1.0.1 | Now |
|---|---|---|
| Public questions, done | 30 / 42 | 42 / 42 |
| Public questions, done on the first wording | 15 / 42 | 42 / 42 |
| Public questions, a wrong action along the way | 9 / 42 | 0 / 42 |
| Held-out questions, done | 30 / 42 | 33 / 42 |
| Held-out questions, done on the first wording | 0 / 42 | 3 / 42 |
| Held-out questions, a wrong action along the way | 9 / 42 | 6 / 42 |

What to keep in mind:

- **The public questions were used while fixing**, so full marks there do not mean full marks in daily use.
- **Not all held-out questions were unseen**: 6 of the 14 were run by accident during the work, and one of those led to a fix. On the other 8, the two versions are equal: 18 of 24 done, and none understood on the first wording.
- The exam has not been taken with a real model. In normal use, sentences it does not understand go to the model.
- The same code passed 2,660 automated tests each on Windows and Ubuntu. **Neither the full test suite nor the exam has been run on a Mac**: GitHub had no Mac machines available at the time.

### Comparing architectures with a real model

`bench/` also contains a drawn computer (runs on a Mac): twelve error-prone tasks, done with a real model and real text recognition, to compare architectures. It uses your own model quota:

```
python bench/arch.py --archs old,new,shots,video --repeat 2
python bench/arch.py --archs new --set hard --model some-model
python bench/words.py model-one model-two
```

The last two compare models. In December 2026 they were used on one provider's models to decide whether to send simple work to a cheap model and hard work to a strong one. The answer for now is not to split:

- **Sending simple work away saves little.** Rewording one sentence takes about 730 tokens; one task done by looking at the screen takes about 16,000. Only 3%–11% could be sent away. The smaller model was 0.2 s faster, but in the check before acting it let through 4 of the 10 steps that should be stopped. The everyday model let through none.
- **A strong model for hard work was much slower and was not seen to finish more.** One look at a screenshot went from 1.7 s to 6.5 s, and the task that kept failing still failed. On sixteen thinking questions the everyday model, allowed to think, got 15 right and the strong one 16.
- The samples are small and another provider may differ. The model list has no prices either, so this compares tokens and time, not money.

Stand-ins can prove the logic is correct. They cannot prove the model is smart. So when prompts change, the same set of questions is also run repeatedly against a real model, and the hits before and after are compared. Model output is random to some degree, so a single run proves nothing.

---

## 15. Known limits

- Day-to-day use has been on Windows. The macOS version has been tried on one M1 Mac; the Linux code has not been verified on a real machine.
- The comparison with what the computer is playing has not been tested in a real room with real speakers. Sound from a TV or a phone is unknown to the computer, so this cannot block it.
- With multiple monitors, it sees only the primary screen.
- It does not look things up online by itself and then explain them to you. Apart from reminders that are due, it does not start talking when nobody is speaking.
- For file content, it can read only text and `.docx`. It cannot read PDFs or spreadsheets yet.
- Content outside the screen is visible only after scrolling to it.
- Stopping to ask before payment relies on the instructions given to the model, plus the check that blocks accidental clicks on buy buttons. It is not a foolproof hard block.
- Sending messages in QQ and WeChat has been tested only on simulated windows.
- The element table covers only the foreground window. Other windows are recognized from the screenshot.
- The hit rates in this document come from small tests the author wrote. Some of the questions were also used for tuning, so they cannot be taken as general results.

---

## 16. Reading guide

| What you want to learn | Where to start reading |
|---|---|
| Real-time voice conversation | `process_chunk` → `got_speech` → `listen` → `say` in `server.py` |
| How to call local speech models | `engine.py`; use `bench.py` to measure the speed of your own computer |
| Letting a model operate a computer | `run` → `_plan_loop` → `_Ctx.handle` in `desktop/runner.py` |
| Executing streamed output as it arrives | `StreamGuard` and `LineParser` in `desktop/dsl.py` |
| Writing an MCP server without an SDK | `mcp_serve` in `av.py` |
| Adding safety checks to an agent | `desktop/safety.py` |
| Controlling a browser without an SDK | `desktop/web_bg.py` |

Small changes that are good for practice: add a spoken command to `desktop/instant.py`; add a dangerous word to `desktop/safety.py`; add a phrasing to `_warm`. For each of these, you can write the test first and then make the change.

---

## 17. File reference

**Voice and integration**

| File | Purpose |
|---|---|
| `server.py` | Voice service (HTTP + SSE, microphone/speaker/interruption/queue) |
| `attention.py`, `attention_data/` | Decides on this computer whether a sentence is a request for the computer: a small n-gram classifier decides (`gate.bin`, 128 KB) with the rules as clues. Sentences are in `said.txt` and `corpus.py`, `selftest.txt` is never trained on; `attention_data/train.py` retrains it |
| `careful.py` | Which orders lose something, whether they were said plainly, whether anything is off, and what counts as a yes. `server.py` uses it to decide whether to ask first, `fast_chat.py` to ask |
| `mirrors.py`, `certs.py` | Where to download from: moves to a mirror by itself when the official address fails, and checks every file; on Windows, website certificates are checked by the system |
| `first_run.py`, `where.py` | First launch: model download, permissions, picking a model for a pasted key; where models, logs and history live |
| `engine.py` | Model loading, recognition, synthesis |
| `asr_names.py` | List of common names, hotword format, English name correction, Chinese numerals, picking names out of on-screen text |
| `asr_sound.py` | Correcting English names by pronunciation |
| `asr_homophone.py` | Homophone correction |
| `asr_context.py` | Guessing from context: picks rare words out of the recent conversation, and uses one when a character was unclear and sounds the same |
| `aec.py` | Echo cancellation wrapper |
| `ear.py`, `desktop/ears.py` | During a long job, hears only the window being operated: the first captures and recognizes in the voice service, the second collects the text in the brain |
| `desktop/popups.py` | Watches for popups: the kind the user spelled out, or the model pressed right once, is read and pressed on this computer; anything unsure goes to the model |
| `desktop/ponder.py` | Stops to think when it should: gives the pictures from before and after, the steps taken and the user's words to the cloud model with thinking on, and gets back what to do next |
| `loopback.py`, `macloop.py` | Compares the microphone with what the computer is playing, so a video is not taken for a person; `macloop.py` captures it on a Mac |
| `talk.py` | Early standalone prototype; the service reuses its `Player`/`Voice` |
| `av.py` / `av` / `av.cmd` | Command line and stdio MCP server (standard library only); `av` is for macOS / Linux / Git Bash, `av.cmd` for Windows |
| `converse.py` | Conversation channel: routing rules, personality and speaking style, preparing reference material, the prompt for organizing memory |
| `kept.py` | How the small files that hold the user's things are read and written: unreadable is not empty, a damaged one is kept aside, several processes queue; shared by memory, habits, reminders, settings and usage |
| `memory.py` | Long-term memory (local JSON) and looking up old conversations |
| `habits.py` | What the user usually does, counted from things that really got done; completes "the usual" (local JSON) |
| `spell_word.py` | Teach a word by saying it once; ask for typing when it was not heard clearly |
| `wordbook.py` | Add a batch of words, topic packs |
| `heard.py` | Misheard names: match by sound, remember after one correction, pick up the accent |
| `finder.py` | Finding folders / files on disk; how to ask when unsure and how to understand the answer |
| `power.py` | Lock, sleep, shut down, restart |
| `pc.py` | Volume, brightness, Bluetooth, WiFi, dark mode, recycle bin, battery, time and disk; hands the rest to the files below |
| `osjobs.py` | Mute, keep awake, scheduled shutdown, Do Not Disturb, speakers, headphones, settings pages, clipboard |
| `filejobs.py` | Create, move, rename, recycle, zip, tidy, undo; never overwrites; on Windows `desktop/backends/winbin.py` tells whether it fits the Recycle Bin |
| `calc.py` | Sums, units, holidays, lunar dates, stopwatch |
| `quota.py` | Model quota used up: recognised from the error text, what to say, no pointless requests meanwhile, let through again after a while or when the user says “再试试” (try again); in memory only |
| `usage.py` | Tokens used: a few numbers per question to the model, kept per day on this computer; read by the settings page and by “今天花了多少 token” (how many tokens today) |
| `macaudio.py`, `linuxsys.py` | Sound devices on a Mac; system commands on Linux |
| `manners.py` | Manners: say what is about to happen, stop after repeated failures, explain errors in plain words |
| `reminders.py` | Timed reminders |
| `coder.py` | Writing code in the background: understanding the request, starting Claude Code, reporting progress and results |
| `steward.py` | The steward: understanding who should do what, splitting work, queueing, watching progress, reporting once |
| `agents.py` | For each agent: how to find it, start it, hold it and read its output; add a new one here |
| `desktop/page.py` | Organizing the text of a whole page locally: items, which number each one is, positions |
| `desktop/spot.py` | Reading what is written on the button about to be pressed: blocking accidental purchases, clicking directly when a button name is read out, checking for proof of add to cart |
| `desktop/steps.py` | Writing a completed step as a few words for the floating window |
| `desktop/chat.py` | Sending QQ and WeChat messages: finding the person, checking the name, typing, checking whether it was sent |
| `desktop/draft.py` | Separates the message from instructions like "don't send yet"; understands what you say next about an unsent draft |
| `desktop/codebox.py` | Writing into a code box: replace the whole content, read it back; tells a whole page or a test-case box apart |
| `desktop/dropdown.py` | Selecting an option in a dropdown: open, find, click, check |
| `desktop/office.py` | Getting things done directly in Word, Excel and PPT: understanding, giving the instruction, reading back to check |
| `desktop/com.py` | Minimal client for calling the Office automation interface, standard library only |
| `desktop/aim.py` | Finding the exact position before a click, checking for a response afterwards, remembering places that do not respond |
| `desktop/watch.py` | Watching the screen during a task: checking before a click, keeping messages that flash by |
| `desktop/guard.py` | Actions that cannot be undone: local rules and the model check |
| `desktop/buttons.py` | Whether the words on a button mean paying or deleting |
| `desktop/ocr.py` | Reading the text on the screen: the text recognition built into Windows and macOS, `desktop/ppocr.py` on Linux |
| `desktop/ppocr.py` | Text recognition on Linux: runs the small PP-OCRv6 models, with numpy before and after; a small process of its own |
| `desktop/everyday.py` | Table of everyday actions, web search |
| `desktop/editing.py` | Delete a few characters, move the cursor, punctuation, right click, scroll |
| `desktop/window_words.py` | Understands how a window should be placed and works out where |
| `desktop/sites.py` | URLs and site search for common services |
| `folders.py` | Read-only: local folder listings, content of documents asked for by name |
| `history.py` | Conversation history: saving as JSONL + Markdown, reloading, filtering |
| `skill/agent-voice/SKILL.md` | Skill template (paths are filled in at install time) |
| `install.py` | Connecting agents (MCP + skill); picks `av.cmd` / `av` according to the system |
| `app/` | Tauri floating window |
| `bench.py`, `results/` | Measurement script and data |

**Desktop control `desktop/`**

| Module | Purpose |
|---|---|
| `protocol.py` | Platform/mode enums, screen frames, element table (password fields are not given to the model), actions and results, norm1000 ↔ pixel mapping, ChangeGate (change gating on 96×60 thumbnails + heartbeat) |
| `dsl.py` | Line-by-line DSL parsing (`click X Y` / `click #N` / `type "…"` / `press ctrl+f` / `scroll down 5` / `open` / `say` / `done` …); `StreamGuard` deduplicates by offset, fills in out-of-order chunks, and detects prefix forks caused by proxy retries |
| `instant.py` | Chinese-English bilingual fast path with no model: single-step spoken commands such as scroll/page/zoom/undo/key press/open app; multi-step sentences go to the model; back/refresh/tab commands and the like work only when the foreground window is a browser |
| `tab_words.py` | Understands “把重复的标签页关掉” ("close the duplicate tabs") and groups tabs with the same name. To close one, it first selects that page in the browser, checks it, then presses the tab's own close button (horizontal or vertical tabs both work, without moving the mouse), and finally counts to confirm there is one page fewer. Tabs with the same name but different URLs are kept. When the planner closes a single tab it uses `close T5`, which takes the same path |
| `phonetic.py` | Correcting misheard words: matches “贝苏” to the on-screen “倍速” ("playback speed") by pinyin and passes it to the planner as a hint; also used to switch tabs by name. The pronunciation table comes from the lexicon that ships with the TTS model; without it, this is turned off automatically |
| `safety.py` | Four-level safety gate; guide mode refuses all write actions; when confirmation is needed but there is no confirmation channel, it fails closed and refuses |
| `deepseek.py` | Optional: DeepSeek-V4.1-Flash-1214 streaming vision planner (`urllib.request`, no vendor SDK) + deterministic offline `FakePlanner` |
| `web_bg.py` | Independent background browser engine (RFC 6455 WebSocket + CDP in pure standard library, Win/macOS/Linux): no pop-ups, never takes the keyboard or mouse, persistent separate login state, `DOM.setFileInputFiles` bypasses the system file dialog to upload Arke/Explorer files directly |
| `explorer.py` | Cross-platform folder reading and inventory (native support for Arke sessions + Windows Explorer + Finder); gets the directory and file list entirely in the background, in milliseconds |
| `runner.py` | `DesktopRunner` (ties the whole flow together, stays out of the way while the user is on the keyboard or mouse, focus tracking, multi-round observe-and-plan, emergency stop) and `CangjieVoiceBridge` (closed voice loop, voice confirmation) |
| `cli.py` / `__main__.py` | Command line and stdio MCP server |
| `backends/` | `base.py`: common interface and PNG/BMP/PPM encoding and decoding in pure numpy; `windows.py` (ctypes: GDI screenshots, SendInput, PostMessageW, element table from Win32 child controls); `macos.py` (Quartz CGEvent, CGDisplayCreateImage / `screencapture`, automatic conversion of the Retina scale), with `macnative.py` (PyObjC: windows, elements, text recognition, JPEG; falls back to osascript when PyObjC is missing); `linux.py` (X11: libX11 XGetImage / `import` / `scrot` + xdotool; Wayland: `grim` / `gnome-screenshot` + ydotool); `fake.py`: offline fake backend. `create_backend(platform=None, fake=False)` chooses by system, and every backend can be imported safely on any system |

**Request details of the built-in planner**

- By default the payload explicitly includes `"thinking": {"type": "disabled"}` and `"stream": true`.
- Coordinate system `coordinate_space = "norm1000"`: the model outputs normalized 0–1000 coordinates, independent of screenshot resolution and Retina scaling. Screenshots that are too large are shrunk by neighborhood averaging before upload. Direct mode for voice uses 1800 (`fast_chat.py`): when clicking small text from an image on a 2520×1680 screen, 1280 hits only about a third, 1600 about 90%, and 1800 about 97%, with the first token only about 0.2 s slower.
- SSE `finish_reason == "length"` is recorded in `timing.truncated`, and an incomplete last command is thrown away (`click 640 3` is not executed as `click 640 300`). A dropped connection (neither `finish_reason` nor `[DONE]`) is handled the same way.
- Window titles, element names and the results of past actions go into an untrusted fence with a random nonce. Any `<<<`, `>>>`, `UNTRUSTED` text and nonce inside the content are neutralized, so a closing marker cannot be forged. API keys in error messages and logs (raw text, `Bearer …`, `sk-…`, `api_key=…`) are always masked.
- Each complete line the model outputs is executed at once, without waiting for the whole reply. `done` ends the run; otherwise, in drive/background mode, it takes a new screenshot and starts the next round (up to 3 rounds).
