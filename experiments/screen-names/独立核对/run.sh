#!/bin/zsh
# usage: run.sh TAG  -> snapshots the raw files (read-only use of 论文/), runs their 04/05/06 on a copy and my grade/score/score2, writes out_TAG/
cd "${0:A:h}"
R="..."
PY="$R/CangjieVoice/.venv/bin/python"; O=out_$1; mkdir -p $O/raw; export PYTHONHASHSEED=0
for i in 0 1 2; do "$PY" -c "import sys;b=open(sys.argv[1],'rb').read();open(sys.argv[2],'wb').write(b[:b.rfind(b'\n')+1])" "$R/论文/实验/结果/原始/识别_$i.jsonl" $O/raw/识别_$i.jsonl; done
cat $O/raw/*.jsonl | wc -l
(cd theirs/实验 && nice -n 15 "$PY" -B 04_判卷.py $PWD/../../$O/raw $PWD/../../$O/逐条.csv && nice -n 15 "$PY" -B 05_算分.py $PWD/../../$O/逐条.csv $PWD/../../$O > /dev/null) &
nice -n 15 "$PY" -B grade.py $O/raw $O/mine.pkl; wait
nice -n 15 "$PY" -B cmp.py $O/mine.pkl $O/逐条.csv > $O/cmp.txt
nice -n 15 "$PY" -B score.py $O/mine.pkl > $O/score.txt; nice -n 15 "$PY" -B score2.py $O/mine.pkl > $O/score2.txt
