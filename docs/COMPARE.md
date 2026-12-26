# Why this architecture

**English** | [简体中文](COMPARE.zh-CN.md)

In December 2026 we took ideas from Skydive, Freefall and MiniSkydive and compared them here. There was one rule: measure first, keep what helps, remove what doesn't, and do nothing just because someone else does it.

## Conclusions

- Do it locally when that is possible, ask the vision model only when it isn't, and keep watching the screen in the background while a task runs. This combination did best in the tests below.
- Sending every round to the model as video was just as reliable and took about the same total time, but the first action came 1.3 s later and it used 20% more tokens. So a few frames are attached only when something on screen flashed by.
- Your speech is recognized on your own computer, and replies are spoken by a voice made on your own computer. Neither goes online or uses tokens. You connect just one cloud model, which looks at the screen and does the work; it must be able to see images and does not need to hear or speak.
- Sending the sound straight to a cloud model (audio tokens) was tried too. It hears more accurately but is slower, so it is not part of the app.
- We tried asking the model once more at the end whether the goal had been reached. It helped once in 108 runs and made every task more than a second slower, so it was removed.

## Four approaches, the same tasks

Twelve tasks: open the third item, find the cheapest, add to cart, fill in a form, flip switches, a submenu, scroll to find something, an install wizard, and two that are deliberately nasty, where the page shifts down just as it is about to click. Each was done four times, 48 runs in total, with a real model (qwen3.8-flash) and real text recognition on a drawn screen, on an M1 Mac.

| Approach | Completed | Wrong clicks | Time per task (median) | First action (median) | Tokens per task |
|---|---|---|---|---|---|
| **Now: local first, always watching** | 48/48 | 0 | 7.4 s | 1.7 s | 12,300 |
| Local first, not watching | 41/48 | 6 | 7.0 s | 1.6 s | 11,600 |
| A screenshot every round, no local shortcuts | 36/48 | 8 | 7.7 s | 2.8 s | 14,400 |
| Video every round, no local shortcuts | 48/48 | 0 | 7.5 s | 3.0 s | 14,800 |

All four use today's code and differ only in approach. "Not watching" is slightly faster because it did not notice that the page had moved, and clicked anyway.

"Wrong clicks" means clicking something it should not have, such as Delete instead of Download.

Is watching the screen worth it on its own? (An earlier round, three runs per task, 36 in total.)

| | Completed | Wrong clicks |
|---|---|---|
| On | 35/36 | 0 |
| Off | 31/36 | 5 |

## Compared with before this update

The same twelve tasks: twice each with the code from before the update (c30e7fa), against the four runs above:

| | Before | Now |
|---|---|---|
| Completed | 17/24 | 48/48 |
| Wrong clicks | 2 | 0 |
| Average time | 9.1 s | 6.7 s |
| First action (median) | 2.0 s | 1.7 s |
| Flip three switches | 22 s, failed once | 5–9 s |
| Click through a font installer | 19–24 s | 8–11 s |
| Choose a colour, add to cart | 9–12 s | 3.5–9.5 s |

What did not get faster: a submenu takes 10–14 s (about 9 s before, but it failed); slow-loading pages still take 7–9 s; and when a page shifts, looking again costs a few extra seconds.

## Listening: why recognition stays on your computer

**The app always recognizes your speech on your own computer.** "Audio tokens" below is the alternative it was compared with: sending the sound straight to a cloud model. That comparison borrowed qwen-audio-3.0-realtime-plus. It was used only in this test, **it is not part of the app, and you should not enter it in Settings**.

70 sentences in natural synthetic voices, plus the same set with other people talking.

| | Correct, quiet | Correct, others talking | End of speech to text (median) |
|---|---|---|---|
| **On-device recognition (what the app uses)** | 64/70 | 57/70 | 0.11 s |
| Audio tokens (compared only, not used) | 67/70 | 67/70 | 0.6–1.3 s, depending on the network |

We also tried both together: the local text first, then a short wait for the online result when it is noisy. With a realistic limit (about 0.8 s after you stop talking), only 10 of 70 answers arrived in time and correct sentences went from 57 to 58. Waiting a full 4 s only reached 64. Slowing every sentence down to get one more right is a bad trade, so it was not kept.

When to look at this again: once a single model can both hear and see images and is as fast as the one in use now. It would still be one model, with the sound going straight to it. There is none today, so listening stays on the computer.

## Compared with the other three

Taken from their own pages on 24 December 2026. All of them are still changing, so their pages have the last word. "Not stated" means we did not find it on the pages we read, not that it is missing. The numbers they publish come from different tasks and machines and **cannot be compared directly with the tables above**, so they are not listed here.

| | Skydive | Freefall | MiniSkydive | CangjieVoice |
|---|---|---|---|---|
| Systems | Mac (macOS 26 or later), Windows (10 version 2004 or later) | Mac (Apple silicon, macOS 14 or later); Windows and Linux in preview | Most complete on Mac; Windows, Linux and Android in preview | Windows 10 (version 2004 or later) and 11, Mac (Apple silicon, macOS 14 or later); on Linux it installs and opens but has not been used on a real machine |
| Price and licence | Closed source. Needs ChatGPT Pro (from $100 a month) or a Business Premium seat | MIT, free, you pay for the model | Apache-2.0 | Apache-2.0, free, you pay for the model |
| Whose model | OpenAI's own | Your choice, including one on your computer | Your choice | Your choice, including local Ollama; to see the screen it must accept images |
| Seeing the screen | Continuous video | Sends when the screen changes | Watches the screen, sends screenshots to a vision model | Local text recognition first, local watching during a task, images or a few frames when needed |
| Listening | Sound goes straight to OpenAI's model; they say recordings are not kept | Online recognition by default, on-device optional | On-device by default, online optional | On-device by default, CPU only, recordings never leave the computer; starts recognizing and planning during the pause |
| Done without asking a model | Not stated | Scrolling, switching tabs, opening apps, typing and more | Not stated | Volume, windows, tabs, scrolling, shortcuts, in-site search and more |
| Knows who is speaking | Not stated | Not stated | Not stated | Say “记住我的声音，我是小王” (remember my voice, I am Xiao Wang) once to enrol, then choose whose orders count; does nothing if nobody enrols |
| A video playing nearby | Not stated | Judges whether speech is meant for it; nothing stated about sound from the computer itself | Not stated | Compares with what the computer is playing to sort out speech from it, and now and then misses some; on a Mac this is off until you turn it on |
| Actions that cannot be undone | Pauses a few seconds for you to look before sending, permanent deletion and the like; also real-time monitoring | Asks before sending, deleting, paying or entering a password | Verifies afterwards | Rules plus a model check, then a 3-second countdown you can stop; asks before paying or shutting down; you type passwords yourself |
| You touch the mouse | You have priority and it pauses | Background mode leaves your mouse alone; in the mode that uses the real mouse, it stops when you move | Not stated | Uses its own pointer during a long job in one window, so you can work in another; a few things need the real mouse, and it waits until your hands are still. If you use its window, it gives way, looks again and carries on |

A few more things ours does:

- **Teach it a word.** Explain a word once, out loud, and it remembers. You can also paste in a batch, or turn on a ready-made word group.
- **See what it used.** The settings page shows tokens for today, the last 7 days and this month, what they went on and which model.
- **Downloads that work in China.** If the official address is unreachable or slow, it moves to a mirror by itself, checks every file, and refuses one that does not match.
- **Updates come only from published GitHub releases.** By default it asks first and changes nothing until you click.

### Where they are stronger

- **Public results.** Skydive and MiniSkydive have both been tested on public benchmarks. Freefall wrote its own tasks and publishes the raw runs. We have not run a public benchmark, so we cannot claim to match them.
- **Skydive**: the model is their own, continuous video and sound go into the same one, and it can start before you finish talking. We have to join separate parts for hearing, seeing and thinking.
- **Freefall**: Background mode works in another app without moving your pointer, so you can carry on with your own work. Ours does the same during a long job in one window; short one-line requests are still done in the window in front of you. On Linux with Wayland it cannot do this yet and uses the real mouse. Other agents can also use it through MCP, with the same safety checks. We have MCP too, but every step takes a detour, so we do not recommend it for controlling the computer.
- **Languages.** Freefall can be set to many languages. Ours is built for Chinese: it copes with English words inside Chinese sentences, but its interface and replies are in Chinese.

### Where we still fall short

- Tasks that need arithmetic, or comparing things and choosing one, are unreliable. Check the result.
- Speech from a video can still be taken as an order. It happens less than before, but not never. Knowing the speaker is not a lock either: a recording can fool it.
- On a Mac, comparing with what the computer is playing has only been tested with simulated sound, not yet by recording on a real Mac.
- In unfamiliar software it relies on the model to look and click, so it will not succeed every time.

### Which one to pick

- You already pay for ChatGPT Pro and want the least setup: try Skydive first.
- You speak a language other than Chinese: look at Freefall.
- You speak Chinese, use an ordinary Windows PC or an Apple silicon Mac, do not want recordings sent anywhere, and want to choose the model: give CangjieVoice a try. In long jobs it has its own pointer, so you can carry on in other windows; a few actions still borrow the real mouse, and Linux with Wayland cannot do it yet.

We borrowed ideas and copied no code. Sources:

- Skydive: [announcement](https://openai.com/index/meet-skydive/) (Windows added on 18 December), [help page](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac), [guide](https://learn.chatgpt.com/docs/features/skydive), [pricing](https://learn.chatgpt.com/docs/pricing). Pro users in the European Economic Area, the UK and Switzerland cannot use it yet. Plus users have a limited trial that ends on 2 January 2027. On allowance, the announcement says that spending all of it on Skydive gives about 5 hours a week on the $100 plan, 10 on the $200 plan and 25 on the $500 plan at default speed; the help page says it is shared with ChatGPT Work and Codex, that silent listening counts, and that you can go on with purchased credits.
- Freefall: [README](https://github.com/walidboulanouar/freefall), whose install section gives version 0.3.0 (17 December 2026) while other parts already mention 0.3.1; [benchmarks](https://github.com/walidboulanouar/freefall/blob/HEAD/BENCHMARKS.md).
- MiniSkydive: [README](https://github.com/MiG-NJU/MiniSkydive).

## Does it slow the computer down?

- The watching thread does not run between tasks.
- During a task it may use at most a fifth of one core. Measured: about 12%, or 0.1–0.35 s of CPU per task.

## What these numbers do not show

- The screen is drawn, not real software. Real web pages are messier and success will be lower.
- Each task ran only two to four times, so a difference of one or two may be luck. Only large gaps mean something, such as the number of wrong clicks.
- Some of the tasks were used while fixing bugs, which favours the new version.
- The voices are synthetic; there are no real accents.

Run it yourself: `python bench/arch.py --archs old,new,shots,video --repeat 2` (Mac; uses your own model quota).
