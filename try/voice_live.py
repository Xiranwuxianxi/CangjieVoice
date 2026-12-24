"""云端走一遍真的：没人登记不下载；说一句就自己下、自己打开、记住；几个人各认各的；重开还在；删了就没了。
声音是 AISHELL-1（Apache 2.0）里的真人，念的是新闻，只看通不通，不拿来定门槛。voice_live.py 存语料的文件夹"""
import collections, sys, tempfile, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import attention, voice_prep, voices

data = Path(sys.argv[1])
voice_prep.get_aishell(str(data), 10, 14)
CLIPS = [[voice_prep.load(str(f))[:4 * 16000] for f in sorted(p.glob("*.wav"))] for p in sorted(data.glob("S0*"))]
print("people", len(CLIPS), "clips each", {len(c) for c in CLIPS})
turn = collections.Counter()


def say(who, text):
    """这个人的下一段录音；内容跟 text 无关，认的是声音。"""
    turn[who] += 1
    return CLIPS[who][turn[who] % len(CLIPS[who])]


d = Path(tempfile.mkdtemp())
told = []
new = lambda: voices.Voices(d / "voices", model=voices._Model(d / "models"), tell=told.append)      # noqa: E731
v = new()
v.allows(say(9, "打开浏览器"), "打开浏览器", attention.Gate()); v.status(); time.sleep(1)
assert not (d / "models").exists() and not v._loading, "没人登记就动了"
t = time.time()
print(v.hello(say(0, "记住我的声音，我是小王，以后听我的。"), "记住我的声音，我是小王"))
while not told and time.time() - t < 300:
    time.sleep(0.2)
print(f"downloaded, opened, remembered in {time.time() - t:.1f} s:", told)
assert v.on and [p["name"] for p in v.people] == ["小王"], v.status()
C = np.stack([voices._unit(np.mean([v._run(x) for x in c[:6]], 0)) for c in CLIPS])
print("how alike the people are (centred):\n", (C @ C.T).round(2))
print(v.hello(say(1, "登记我的声音，我叫小李，以后也听我的。"), "登记我的声音，我叫小李"))
assert len(v.people) == 2
ORDERS = ("打开浏览器看看今天的新闻", "把声音调小一点然后往下翻", "帮我搜一下明天上海的天气", "关掉这个窗口再打开微信", "把这段话翻译成英文")


def go(v, sids, label):
    n = ok = 0
    kinds = {}
    for s in sids:
        for o in ORDERS:
            v._refused = (-1e9, "")
            x = say(s, o)
            ok += v.allows(x, o, attention.Gate()); n += 1
            k = v.last["kind"] + (" " + v.last["name"] if v.last["name"] else "")
            kinds[k] = kinds.get(k, 0) + 1
    print(f"{label}: obeyed {ok}/{n}", kinds)
    return ok, n


a, n = go(v, (0, 1), "enrolled"); assert a == n
b, k = go(v, range(2, len(CLIPS)), "other voices"); assert b < k
assert v.allows(say(5, "电脑，打开微信"), "电脑，打开微信", attention.Gate()) and v.allows(say(5, "停"), "停", attention.Gate())
x, ts = say(0, ORDERS[2]), []
for _ in range(20):
    t = time.perf_counter(); v.who(x); ts.append(1000 * (time.perf_counter() - t))
print(f"one check of {len(x) / 16000:.1f} s of speech: median {np.median(ts):.0f} ms")
w = new(); t = time.time()
while not w.on and time.time() - t < 60:
    time.sleep(0.05)
a, n = go(w, (0, 1), "after a restart"); assert a == n
w.act({"action": "remove", "id": w.people[0]["id"]})
assert len(list((d / "voices").glob("*"))) == 1 and [p["name"] for p in w.people] == ["小李"]
w.act({"action": "wipe"}); assert not list((d / "voices").glob("*")) and w._run is None
print("ALL OK")
