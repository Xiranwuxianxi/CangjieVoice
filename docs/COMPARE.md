# Why this architecture

**English** | [简体中文](COMPARE.zh-CN.md)

In December 2026 we took ideas from Skydive, Freefall and MiniSkydive and compared them here. There was one rule: measure first, keep what helps, remove what doesn't, and do nothing just because someone else does it.

## Conclusions

- Do it locally when that is possible, ask the vision model only when it isn't, and keep watching the screen in the background while a task runs. This combination did best in the tests below.
- Sending every round to the model as video was just as reliable and took about the same total time, but the first action came 1.3 s later and it used 20% more tokens. So a few frames are attached only when something on screen flashed by.
- Listening still uses on-device recognition. Audio tokens hear more accurately, but they are slower, and the vision model in use does not accept audio.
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

## Listening: on-device recognition or audio tokens

70 sentences in natural synthetic voices, plus the same set with other people talking. Audio tokens used qwen-audio-3.0-realtime-plus.

| | Correct, quiet | Correct, others talking | End of speech to text (median) |
|---|---|---|---|
| On-device recognition | 64/70 | 57/70 | 0.11 s |
| Audio tokens | 67/70 | 67/70 | 0.6–1.3 s, depending on the network |

We also tried both together: the local text first, then a short wait for the online result when it is noisy. With a realistic limit (about 0.8 s after you stop talking), only 10 of 70 answers arrived in time and correct sentences went from 57 to 58. Waiting a full 4 s only reached 64. Slowing every sentence down to get one more right is a bad trade, so it was not kept.

When to look at this again: once there is a model that takes audio and screenshots together and is just as fast. Audio could then go straight into the model that does the work, with no extra step.

## Compared with the other three

Their numbers come from their own published material, measured on different tasks and machines, and **cannot be compared directly with the tables above**.

| | Skydive | Freefall | MiniSkydive | CangjieVoice |
|---|---|---|---|---|
| Seeing the screen | Continuous video | Sends when the screen changes | Screenshots, a fast and a slow model | Local text recognition first, local watching during a task, images or a few frames when needed |
| Listening | Audio tokens | Text while you speak | Not found | On-device; starts recognizing and planning during the pause |
| Actions that cannot be undone | Real-time monitoring, pauses first | Safety check | Verifies afterwards | Rules plus a model check, with a countdown you can stop |
| You touch the mouse | You have priority | – | – | Gives way, looks again, carries on |
| Price and licence | Paid, closed source | MIT | Apache-2.0 | Apache-2.0, bring your own model |

Where they are stronger: Skydive and MiniSkydive both have results on public benchmarks. We have not run any, so we cannot claim to match them.

We borrowed ideas and copied no code. Sources: [Skydive](https://openai.com/index/meet-skydive/), [Freefall](https://github.com/walidboulanouar/freefall), [MiniSkydive](https://github.com/MiG-NJU/MiniSkydive).

## Does it slow the computer down?

- The watching thread does not run between tasks.
- During a task it may use at most a fifth of one core. Measured: about 12%, or 0.1–0.35 s of CPU per task.

## What these numbers do not show

- The screen is drawn, not real software. Real web pages are messier and success will be lower.
- Each task ran only two to four times, so a difference of one or two may be luck. Only large gaps mean something, such as the number of wrong clicks.
- Some of the tasks were used while fixing bugs, which favours the new version.
- The voices are synthetic; there are no real accents.

Run it yourself: `python bench/arch.py --archs old,new,shots,video --repeat 2` (Mac; uses your own model quota).
