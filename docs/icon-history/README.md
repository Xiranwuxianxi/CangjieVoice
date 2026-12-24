# Icon history

**English** | [简体中文](README.zh-CN.md)

The CangjieVoice icon has had three looks. Every version, and every draft that wasn't used, is kept here with what it looked like and why it changed. When it changes again, add the new one below and leave the old ones in place.

| Date | Look | Notes |
|---|---|---|
| 2026-12-20 | <img src="01-microphone.png" width="96" alt="White microphone on blue"> | **First: a white microphone on blue.** The project had just started, and this said "voice tool" at a glance |
| 2026-12-22 | <img src="02-dial.png" width="96" alt="White dial with a yellow center"> | **Second: the dial.** It matched the floating window of the time: ticks that stretched with your voice, and a center that turned yellow while thinking |
| 2026-12-24 | <img src="04-letter-c-white.svg" width="96" alt="Letter C on white with three sound bars inside"> | **Third, in use now: the letter C on white.** C is for Cangjie, and the three bars are a sound wave |

## Why the dial was replaced

The floating window moved to a glass material, and the dial no longer matched it. At small sizes its ring of ticks also blurred together.

This is the floating window it came from:

<img src="02-window.png" width="560" alt="The floating window of the second version: expanded panels on the left, four states on the right">

## How the third one was chosen

**Drafts first.** Four directions: a glowing orb, a plain sound wave, the letter C, and an orb on a light background.

<img src="03-draft-1.svg" width="110" alt="Draft 1: glowing orb on dark"> <img src="03-draft-2.svg" width="110" alt="Draft 2: sound wave"> <img src="03-draft-3.svg" width="110" alt="Draft 3: letter C"> <img src="03-draft-4.svg" width="110" alt="Draft 4: orb on light">

**Then four candidates.** Lines were thickened and highlights cleaned up. Each was compared with the old icon in a dock, and each got a full set of animations.

| Glass orb on white | Glowing orb on dark | Sound wave | Letter C on dark |
|---|---|---|---|
| <img src="03-glass-orb-light.svg" width="110" alt="Glass orb on white"> | <img src="03-glass-orb-dark.svg" width="110" alt="Glowing orb on dark"> | <img src="03-sound-wave.svg" width="110" alt="Sound wave"> | <img src="03-letter-c-dark.svg" width="110" alt="Letter C on dark"> |
| Closest to the orb in the floating window | Feels high-tech, but fades in a dark dock | Simplest, and easiest to confuse with other voice apps | Most recognizable |

**Finally, two became one:** the shape of the letter C on a white background. Three bar colors were tried. The first won: a deep teal that stands apart from the ring without looking black.

<img src="04-letter-c-white.svg" width="110" alt="Chosen: deep teal bars"> <img src="04-letter-c-white-b.svg" width="110" alt="Not chosen: bright teal bars and a thicker ring"> <img src="04-letter-c-white-c.svg" width="110" alt="Not chosen: nearly black bars">

## It moves

The orb in the floating window is this same C:

<img src="04-motion.gif" width="240" alt="Animation demo: starting, standing by, listening, thinking, speaking, done, muted">

| State | What it does |
|---|---|
| Starting | The C is drawn in one stroke |
| Listening | The three bars follow your voice |
| Thinking | The bars shrink to three hopping dots and the whole C spins |
| Speaking | The opening moves like a mouth, and ripples spread outward |
| Done | The C closes into a full circle with a check mark inside |
| Muted | It turns gray, with a crossed-out microphone in the middle |

The animation above is the demo used for choosing the icon, where muted is a plain slash. The app uses a crossed-out microphone instead because it is easier to recognize. Download [motion.html](motion.html) and open it in a browser to see all five animated sets; click one to enlarge it. Its labels are in Chinese.

## Changing the icon

The source is [`icon.svg`](../../app/src-tauri/icons/icon.svg). Below 30 pixels, [`icon-small.svg`](../../app/src-tauri/icons/icon-small.svg) is used: a thicker ring and a single bar, readable down to 16 pixels. The Mac icon keeps the margin the system expects. The Windows and Linux icons use a smaller one so they don't look small in the taskbar.

If you replace the icon, save the old one in this folder and add a row to the first table saying why it changed.
