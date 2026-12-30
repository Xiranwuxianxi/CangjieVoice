#!/bin/zsh
# 从原始识别结果重新判卷、算分（一两分钟，不联网、不出声）。
cd "${0:A:h}" && P=../../CangjieVoice/.venv/bin/python; export PYTHONHASHSEED=0
shasum -a 256 -c 预先写定.sha256 || exit 1
nice -n 15 $P 04_判卷.py && nice -n 15 $P 05_算分.py > /dev/null && nice -n 15 $P 05b_按计划判定.py > /dev/null && nice -n 15 $P 06_把握漏不漏.py > /dev/null && nice -n 15 $P 07_补充分析.py > /dev/null && cat 结果/按计划判定.txt
