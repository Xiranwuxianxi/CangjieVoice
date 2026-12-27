"""从 AISHELL-1 的大包里边下边挑，只留考题要用的那几句。用法：r2_取录音.py 考题.json 输出夹 < data_aishell.tgz"""
import io, json, sys, tarfile
from pathlib import Path
want = {i["uid"] for i in json.load(open(sys.argv[1], encoding="utf-8"))["items"]}; spk = {u[6:11] for u in want}; out = Path(sys.argv[2]); out.mkdir(exist_ok=True); got = 0
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as big:
    for t in big:
        n = t.name.rsplit("/", 1)[-1]
        if t.isfile() and n.endswith(".tar.gz") and n[:5] in spk:
            with tarfile.open(fileobj=io.BytesIO(big.extractfile(t).read()), mode="r:gz") as small:
                for u in small:
                    k = u.name.rsplit("/", 1)[-1]
                    if u.isfile() and k.endswith(".wav") and k[:-4] in want: (out / k).write_bytes(small.extractfile(u).read()); got += 1
print("要", len(want), "拿到", got)
