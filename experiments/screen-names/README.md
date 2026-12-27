# Experiments: similar-sounding names on the screen

[中文](README.zh-CN.md)

CangjieVoice gives the names on the screen to its speech recogniser as hints. These programs test what happens when the spoken name is not on the screen but a similar-sounding one is, and when it is better to ask before acting.

The data are on the separate branch [`paper-data`](https://github.com/Xiranwuxianxi/CangjieVoice/tree/paper-data), which contains these programs in the same folders. To recompute the numbers, use that branch: the programs look for the data beside them.

| Path | What it does |
|---|---|
| `实验/01`–`05` | Study 1: make the questions, synthesise the speech, recognise it, grade, score |
| `实验/06`, `实验/07` | Analyses added after study 1 |
| `实验/第二轮/r2_出题.py` | Study 2: draw new name pairs by rule |
| `实验/第二轮/r2_跑.py` | Check the voices, synthesise, recognise, measure time |
| `实验/第二轮/r2_真人.py` | Human recordings from AISHELL-1 |
| `实验/第二轮/r2_重放.py` | Apply earlier and later correction rules to the same records |
| `实验/第二轮/r2_算分.py`, `r2_事后.py`, `r2_补充.py`, `r2_补充二.py` | Registered scoring, then exploratory analyses |
| `实验/第二轮/r2_常见吗*.py` | Count how often similar names occur in public lists |
| `实验/改字规则/` | Trials of the correction rules |
| `独立核对/` | A second, separately written scoring |

To repeat the scoring of study 2 on the data branch, with Python and numpy:

```bash
cd 实验/第二轮 && PYTHONHASHSEED=0 python -B r2_算分.py ../结果-第二轮
```

The scoring writes its summary next to the data. Nothing here is loaded by the product.
