# Data for the screen-name experiments

This branch holds the raw data behind the experiments on similar-sounding names on the screen. It shares no history with `main` and is not part of the product. To fetch it alone:

```bash
git clone --single-branch --branch paper-data https://github.com/Xiranwuxianxi/CangjieVoice cangjie-paper-data
```

File and folder names are kept as they were during the work, so that the programs run unchanged.

| Path | Contents |
|---|---|
| `实验/考题/`, `实验/第二轮/r2_考题.json` | Question sets of study 1 and study 2 |
| `实验/结果/原始/` | Study 1: recogniser output and per-token scores for all 5,148 clips, 15 settings each |
| `实验/结果/` | Study 1: one row per clip and policy, scoring output |
| `实验/结果-第二轮/原始/` | Study 2: the same records for all 13,440 clips |
| `实验/结果-第二轮/真人/` | Records for 1,436 AISHELL-1 sentences (no audio) |
| `实验/结果-第二轮/重放/` | Output of the earlier and later correction rules on the same records |
| `实验/结果-第二轮/声音/` | Study 2 audio before noise was added, 4,480 clips |
| `实验/结果-第二轮/准备/` | Voices that passed the check, and the background noise |
| `实验/结果-第二轮/time_*.json`, `常见吗*.json` | Timing, and how often similar names occur in public lists |
| `实验/声音/题/` | Study 1 audio, the 572 clips that may be shared |
| `实验/改字规则/` | Trials of the correction rules, including one more set of new names |
| `实验/代码快照/` | The product code that study 1 ran |
| `独立核对/` | A second, separately written scoring |

## What is not here

- **Most study 1 audio.** Two of its three voices are macOS system voices, and the background noise was mixed from the same voices. Apple's licence does not allow such recordings to be shared. Their recogniser output is here in full, and `实验/02_造声.py` generates the audio again on a Mac.
- **AISHELL-1 audio.** Get it from [OpenSLR 33](https://www.openslr.org/33/). `真人/real.json` lists the sentence identifiers.
- **Models.** See `实验/README.md`; the product downloads the same recogniser.
- **The plans and conclusions.** `预先写定*.md` and `结论*.md` are not published yet. The SHA-256 fingerprints of the plans are already here.
- Copies and caches that the programs write again.

No recording of a user, and no user's screen, files or contacts, was used. In four text files a local folder path was shortened; everything else is byte for byte as recorded.

## Sources

Synthetic speech: Matcha-TTS zh-en by dengcunqin (Apache-2.0), Kokoro-82M-v1.1-zh (Apache-2.0), MeloTTS (MIT), and the icefall VITS model trained on AISHELL-3 (corpus: Apache-2.0). Sentences and name labels in `real.json` come from AISHELL-1 and AISHELL-NER (both Apache-2.0). The records and question sets made here are under the licence of this project, Apache-2.0.
