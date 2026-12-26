"""数一数哪些音不能当名字：python attention_data/openers.py → openers.json（两到四个音 → 拿它当名字，有几句闲话会被当成在叫它，只留两句以上的）。

给它起名字时用（callname.py）：这些音当了名字，旁边一说话它就以为在叫它。改了 callname 里怎么算“在叫它”，也要再跑一遍。
用的都是仓库里编的闲话，没有真人对话。加了新句子，再跑一遍。"""
import collections
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import callname  # noqa: E402
import heard  # noqa: E402


def idle_talk():
    """旁边的人聊天、讲课、视频和电视剧里的话。"""
    rows = lambda p: [x.strip().split("|") for x in p.read_text("utf-8").splitlines() if "|" in x and x[0] != "#"]      # noqa: E731
    out = [r[1] for n in ("chatter", "exam_chatter", "video") for r in rows(HERE / f"{n}.txt")]
    tests = HERE.parent / "tests"
    out += [r[1] for n in ("answer_phrases", "door_phrases") for r in rows(tests / f"{n}.txt") if r[0] == "bg"]
    return out + [x.strip() for r in rows(tests / "door_phrases.txt") if r[0] == "seq" for x in r[1].split("=>")]


def main():
    said, n = idle_talk(), collections.Counter()
    for s in said:
        s = re.sub(r"^(?:(?:嗯|呃|额|啊|哦|哎|诶|欸|喂|嘿|嗨)+[，,。\s]*)+", "", s)
        toks = heard.tokens(s, callname.table())
        for k in (2, 3, 4):
            if len(toks) < k:
                break
            callname.use(s[:toks[k - 1][2]])      # 假装这几个字就是它的名字
            if callname.starts(s):
                n[" ".join(heard.fold(t[0]) for t in toks[:k])] += 1
    out = {k: v for k, v in sorted(n.items()) if v > 1}
    (HERE / "openers.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
    print(f"{len(said)} 句，留下 {len(out)} 种")


if __name__ == "__main__":
    main()
