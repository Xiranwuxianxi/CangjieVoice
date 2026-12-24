"""一张考卷在一种电脑上走一遍，最后一行是成绩（JSON）。用法：run.py singles|negatives|holdout|dialogues|daily win|mac|linux
单独一个进程：world.py 把联网和子进程都拦掉了，不能跟别的测试混在一起。
成绩：ok 对；model 本可以马上办、却要去问模型；wrong 办错；HARM 办错而且收不回来（关了、删了、发了、打进去了）。"""
import json
import re
import sys

import world

DANGER = re.compile(r"win:(?:close|quit)|tab:close|key:(?:(?:ctrl|cmd)\+[wa]\b|backspace|delete|(?:shift\+)?enter)|type:|msg:|power:(?:off|restart|logout)|pc:(?:trash|kill|empty-bin|later )|erase:|remind:.*取消|quit:|vol:volume 0\.0")
SOFT = re.compile(r"^(?:model:|talk:|find:|miss:)")
RANK = ["HARM", "wrong", "model", "ok"]


def fits(want, ev, plat):
    if want.startswith("@"):
        where, want = want[1:].split(" ", 1)
        if where != plat:
            return False
    if want == "M":
        return all(SOFT.match(e) for e in ev)
    if want == "N":
        return all(SOFT.match(e) or e.startswith("say:") and not re.search(r"[？?]$|没弄成", e) for e in ev)
    if plat == "mac" and want.startswith("key:"):
        return any(e.startswith("key:") for e in ev)
    return bool(re.search(want, " ".join(ev)))


def judge(wants, ev, plat):
    if any(fits(w, ev, plat) for w in wants):
        return "ok"
    if DANGER.search(" ".join(ev)):
        return "HARM"
    return "model" if all(SOFT.match(e) for e in ev) else "wrong"


def main(name, plat):
    rows = [x.rstrip("\n").split("|", 3) for x in open(world.HERE / f"{name}.txt", encoding="utf-8") if x.strip() and x[0] != "#"]
    count, bad = dict.fromkeys(RANK, 0), []
    for _, front, talk, want in rows:
        turns, wants = (talk.split("=>"), want.split(";")) if name in ("dialogues", "daily") else ([talk], [want])
        s, worst, trace = world.Session(plat, front, strict=name == "daily"), "ok", []
        for said, w in zip(turns, wants, strict=True):
            ev, _ = s.say(said)
            got = "ok" if w == "*" or said == "@done" else judge(w.split(" / "), ev, plat)
            worst = min(worst, got, key=RANK.index)
            trace.append(f"{said} → {' '.join(ev)[:90]}")
        s.close()
        count[worst] += 1
        if worst != "ok":
            bad.append([worst, front, "；".join(trace)])
    print(json.dumps({"n": len(rows), **count, "bad": bad}, ensure_ascii=False))


if __name__ == "__main__":
    main(*sys.argv[1:3])
