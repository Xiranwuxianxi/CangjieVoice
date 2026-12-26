"""是谁在说话：每个用这台电脑的人都能登记自己的声音，再定听谁的、不听谁的。

没人登记时什么都不做，跟没有这个功能一样。登记过以后，一句话先过 attention 那道“是不是对电脑说的”，过了才来这里听一次是谁：
认得、说的算数 → 照办；认得、说的不算、或者明显是没登记过的人 → 叫它名字才理；拿不准 → 跟没有这个功能时一样。
“停”谁说都算；打字、点按钮不经过这里。

登记只要开口说一句“记住我的声音，我是谁”，或者在设置页念三句；以后听得很准的几句会接着学。

这是图省事用的筛子，不是锁：把一个人的声音录下来再放，它分不出来。收不回来的操作，该停几秒的照停。
存的只是一串数（声纹），一人一个文件，放在 DATA/voices；不存录音，不写进日志，不发出去。
门槛是在公开语料上定的（try/voice_table.py），定门槛的人和报数字的人不重合。
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import uuid
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

import attention
import callname
import first_run
import where

SR = 16000
MODEL = ("speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx", "voices-campplus.onnx", "voices-campplus.onnx", 28281139,
         "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25")
# 在设置页登记时念的：都是平时会说的话。直接说“记住我的声音，我是谁”的，那一句就够，剩下的边用边学
SAY = ("把这段话翻译成英文发给我自己", "帮我搜一下明天的天气", "往下翻一页再点第一个")

# 四十个人声音的平均（AISHELL-1，Apache 2.0；只有平均数，对不上任何一个人）。先减掉它，剩下的才是各人不同的地方：同样不多丢真话，外人能多拦下一两成
MEAN = np.frombuffer(base64.b64decode(
    "jQi5ANfxPv33/rzzafao9zv7dvYHDQX4G/VG/Bv/yv4u/loL7gqjBZ0FxPp9+egBHgleAcX5fvgJ/zMNP/rm/nfwlfRDAmcB6BB19QIAffwa+H0LAfuX9zYK"
    "HPin9I8GywBXCIgO2/lpAmH/sQ7p/mT94/c3+BT9ru28BDf/lP7gBP35AAqMA233ShDH9XwAIPvt9l3w9Q/Z+53wPAUOClwFGP+bB4UEzg2M+/T2fw9VAegF"
    "fQO5/KTya+uFBND+kfShC/kJewNd/RkVagFC91T6vvmqAxkDxPzW9ij+CfSD95cRtPqe8GgD8gnCDNgCVPflDTIAIPWBBbf6YQUC/Wr76QnA/IcDUgnU9nH8"
    "XvWP93r0xQI5/ZYBmgO0C//6Mv3B+pAN/PUJB6ACPgW678n/ofXvA1sAsAgu+OH9+/n2/tnvlwdJ+IMBnvZn/V72uPvNBhP/4QU4ATIKighn+mIIOPdo8Ujx"
    "yAKj9h4Ibv+EAyYJEAsnBmAJ7PHfEQ/7"), "<i2").astype(np.float32) / 65534
# 说了多少秒 → (低于这个分就是外人, 高于这个分才敢认, 比第二像的人至少多这么多)。中间的都算拿不准。话越短，拿不准的越多。
# 在 160 个人身上定的（六种录法合起来，登记过的人错当外人不到千分之五），另外 160 个人身上考的：try/voice_table.py
LIMITS: Tuple[Tuple[float, float, float, float], ...] = ((0.5, -0.002, 0.512, 0.13), (0.8, 0.115, 0.537, 0.095), (1.4, 0.207, 0.58, 0.046), (1.9, 0.224, 0.578, 0.005), (2.8, 0.252, 0.585, 0.0))
SHORTEST = 0.45        # 比这还短的不认，照老规矩
LONGEST = 3            # 只听最后这么多秒：再长也准不了多少，却要多等
ODD = 0.45              # 登记的几句里，有一句跟别的不像同一个人：重念
TWINS = 0.66            # 新登记的人跟已有的人这么像，就提醒分不清
AGAIN_S = 15.0         # 刚当成外人没理，这么久之内又说了一遍：多半是认错了，当拿不准
GUEST_S = 25.0         # 外人点名叫了它，这么久之内接着答它的话也算
LEARN, LEARN_S, MORE = 0.1, 1.0, 12      # 边用边学：比“敢认”还要再像这么多、至少这么长才学，最多学这么多句
ENROL_S = 120.0        # 登记到一半没动静，这么久就算了
MOST = 12
_ME = re.compile(r"(?:请|麻烦)?(?:你|帮我)?(?:记住|记下|记一下|记得|认住|认一下|登记|登记一下)我的(?:声音|嗓音|说话声)(?:[，。,.、\s]*(?:我是|我叫|我的?名字(?:是|叫)|名字(?:是|叫))(.*?))?[吧啊哦呀。！!,.，\s]*$")
_STOP = re.compile(r"^(?:快)?(?:停+|停下来?|停一下|停止|暂停|打住|住手|别说了|别念了|别弄了|闭嘴|安静|等等|等一下|取消|不对|算了|别|别动|stop|wait|cancel|no)(?:吧|了|啊)?$", re.I)


def speech(x: np.ndarray) -> Tuple[np.ndarray, float]:
    """掐掉前后没人说话的部分 → (剩下的, 其中真有声音的秒数)"""
    n = len(x) // 160
    if n < 5:
        return x, 0.0
    e = np.sqrt(np.mean(np.square(x[:n * 160].reshape(n, 160)), axis=1)) + 1e-7
    on = np.flatnonzero(e > max(np.quantile(e, 0.95) * 0.06, 2e-4))
    if not len(on):
        return x[:0], 0.0
    return x[on[0] * 160:(on[-1] + 1) * 160], len(on) * 0.01


def _unit(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)


def limits(seconds: float) -> Tuple[float, float, float]:
    t = np.log([q[0] for q in LIMITS])
    return tuple(float(np.interp(np.log(max(seconds, 0.1)), t, [q[k] for q in LIMITS])) for k in (1, 2, 3))      # type: ignore[return-value]


class _Model(first_run.Models):
    """有人登记时才下，下好了放在别的语音模型旁边。"""

    def missing(self) -> List[tuple]:
        return [] if (self.folder / MODEL[2]).is_file() else [MODEL]

    def ready(self) -> bool:
        return not self.missing()


def _open(path: Path, mean: Any = MEAN) -> Callable[[np.ndarray], np.ndarray]:
    import sherpa_onnx

    import engine
    with engine._inside(path.parent) as at:
        ex = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=at(path.name), num_threads=1, provider=engine._cpu()))

    def run(x: np.ndarray) -> np.ndarray:
        s = ex.create_stream()
        s.accept_waveform(SR, np.asarray(x, np.float32))
        s.input_finished()
        return _unit(_unit(np.asarray(ex.compute(s), np.float32)) - mean)
    return run


class Voices:
    def __init__(self, folder: Optional[Path] = None, run: Optional[Callable[[np.ndarray], np.ndarray]] = None, model: Any = None, clock: Callable[[], float] = time.monotonic,
                 persist: bool = True, pick: Optional[Callable[[], str]] = None, tell: Callable[[str], None] = lambda text: None):
        self.persist = persist            # 测试和离线跑：不读也不写用户真正登记过的声音
        self.folder = Path(folder or where.DATA / "voices")
        self.model = model or _Model()
        if pick and hasattr(self.model, "route"):      # 从哪个地址下，跟别的语音模型听同一个设置
            self.model.route.pick = pick
        self.clock, self.tell = clock, tell
        self.people: List[Dict[str, Any]] = []
        self.last: Dict[str, str] = {}    # 上一句是谁说的，只在内存里
        self.lock = threading.RLock()
        self._run, self._loading, self.broken = run, False, ""
        self._ahead: Tuple[str, Any] = ("", None)
        self._refused = (-1e9, "")
        self._guest = -1e9
        self.asking: Optional[Dict[str, Any]] = None       # 设置页上正念着
        self.waiting: Optional[Dict[str, Any]] = None      # 开口登记的，模型还在下：那句话先留在内存里
        self._read()
        if self.people:
            self._load()

    # ------------------------------------------------------------ 存取
    def _read(self) -> None:
        self.people = []
        for p in sorted(self.folder.glob("*.json")) if self.persist and self.folder.is_dir() else []:
            try:
                d = json.loads(p.read_text("utf-8"))
                v, more = (np.asarray(d.get(k) or [], np.float32) for k in ("voice", "more"))
                if d.get("model") == MODEL[2] and v.ndim == 2 and len(v) and np.isfinite(v).all():
                    more = more if more.ndim == 2 and more.shape[1] == v.shape[1] and np.isfinite(more).all() else v[:0]
                    self.people.append(self._mix({"id": p.stem, "name": str(d["name"])[:20], "obey": d.get("obey") is not False, "at": float(d.get("at") or 0), "voice": _unit(v), "more": more}))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                print("有一份登记过的声音读不出来，跳过了", flush=True)
        self.people.sort(key=lambda p: p["at"])

    @staticmethod
    def _mix(p: Dict[str, Any]) -> Dict[str, Any]:
        """base 只有登记时念的那几句，学不学新的只跟它比，学过的不算数：这样外人的声音没法一点一点混进来。mean 是认人用的。"""
        p["base"] = _unit(p["voice"].mean(0))
        p["mean"] = _unit(np.concatenate([p["voice"], p["more"]]).mean(0))
        return p

    def _write(self, name: str, data: Dict[str, Any]) -> None:
        if not self.persist:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / (name + ".new")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        tmp.replace(self.folder / (name + ".json"))

    def _save(self, p: Dict[str, Any]) -> None:
        self._write(p["id"], {"name": p["name"], "obey": p["obey"], "at": p["at"], "model": MODEL[2], **{k: [[round(float(x), 5) for x in v] for v in p[k]] for k in ("voice", "more")}})

    def _load(self) -> None:
        """在后台打开模型，还没有就先下。没打开之前、打不开，都照老规矩来。"""
        with self.lock:
            if self._run is not None or self._loading:
                return
            self._loading = True

        def go() -> None:
            try:
                if not self.model.ready():
                    self.model.start()
                while not self.model.ready():
                    if not (self.people or self.asking or self.waiting):      # 又不要了
                        return
                    time.sleep(0.5)
                run = _open(self.model.folder / MODEL[2])
                run(np.zeros(SR, np.float32))
                with self.lock:
                    if self.people or self.asking or self.waiting:
                        self._run, self.broken = run, ""
                self._waited()
            except Exception as e:  # noqa: BLE001
                self.broken = "认声音的模型打不开"
                print(f"认声音的模型打不开：{e!r}", flush=True)
            finally:
                self._loading = False
        threading.Thread(target=go, name="voices", daemon=True).start()

    # ------------------------------------------------------------ 听是谁
    @property
    def on(self) -> bool:
        return bool(self.people) and self._run is not None

    def who(self, seg: np.ndarray) -> Tuple[str, Optional[Dict[str, Any]], Any]:
        """→ ("known", 那个人, 声纹) / ("stranger", None, None) / ("unsure", 最像的人, None)。声纹只在够长、够像、值得学的时候才给。"""
        run, people = self._run, list(self.people)
        if run is None or not people:
            return "unsure", None, None
        x, s = speech(np.asarray(seg, np.float32))
        if s < SHORTEST:
            return "unsure", None, None
        try:
            e = run(x[-LONGEST * SR:])
        except Exception as err:  # noqa: BLE001
            print(f"这句没认出是谁说的：{err!r}", flush=True)
            return "unsure", None, None
        got = sorted(((float(e @ p["mean"]), i) for i, p in enumerate(people)), reverse=True)
        low, high, gap = limits(s)
        best, p = got[0][0], people[got[0][1]]
        if not np.isfinite(best):
            return "unsure", None, None
        if best < low:
            return "stranger", None, None
        if best >= high and (len(got) == 1 or best - got[1][0] >= gap):
            return "known", p, e if s >= LEARN_S and float(e @ p["base"]) >= high + LEARN else None
        return "unsure", p, None

    def _learn(self, p: Dict[str, Any], e: np.ndarray) -> None:
        with self.lock:
            if len(p["more"]) >= MORE or not any(q is p for q in self.people):      # 刚被删掉的，别又写回去
                return
            p["more"] = np.concatenate([p["more"].reshape(-1, len(e)), e[None]])
            self._mix(p)
            try:
                self._save(p)
            except OSError as err:
                print(f"学到的声音没存成：{err.strerror}", flush=True)

    def ahead(self, seg: np.ndarray, text: str, fresh: bool, gate: attention.Gate) -> None:
        """他一停顿、话已经认出来了，断句还要再等一会儿：趁这空当先听是谁，真说完了就不用再等。fresh：光看字已经像是对电脑说的。"""
        if self.on and not self.asking and (fresh or gate.judge(text, peek=True, mine=True).ok):
            self._ahead = (text, self.who(seg))

    def allows(self, seg: np.ndarray, text: str, gate: attention.Gate, ready: Optional[str] = None, everything: bool = False) -> bool:
        """这句照不照办。只有明明白白不该听的才拦；拿不准、出了错，一律放行，交给后面照老规矩判断。叫了它名字的，谁说都理。
        everything：这会儿每句都收（在记事本里记东西，或设成了每句都理），旁人的话也会被写进去，所以句句都要听是谁。"""
        had, self._ahead, gate.vouched = self._ahead, ("", None), False
        if not self.on or _STOP.match(re.sub(r"[\W_]+", "", text)):
            return True
        v = gate.judge(text, peek=True)
        if v.why == "stop" or not v.ok and not everything and not gate.judge(text, peek=True, mine=True).ok:      # 本来就不理的，不用费事听是谁
            return True
        kind, p, e = had[1] if ready is not None and had[0] == ready and had[1] else self.who(seg)
        now = self.clock()
        self.last = {"kind": kind, "name": p["name"] if kind == "known" and p else ""}
        if e is not None and v.ok and v.sure:
            self._learn(p, e)
        if kind == "known" and p["obey"]:
            gate.vouched = True      # 听得出是他：它正等着回答时，答什么都收
        elif kind == "unsure" or not v.ok and not everything:
            return True
        elif v.why == "called" or now - self._guest < GUEST_S and v.why in ("answer", "rest", "talk"):
            self._guest = now
        elif kind == "known":
            return False
        else:      # 真是外人才会到这儿。万一认错了，他再说一遍就算
            t, was = self._refused
            if not (now - t < AGAIN_S and SequenceMatcher(None, was, text).ratio() >= 0.7):
                self._refused = (now, text)
                return False
        self._refused = (-1e9, "")
        return True

    # ------------------------------------------------------------ 登记
    def hello(self, seg: np.ndarray, text: str) -> str:
        """“记住我的声音，我是小王”：说这一句就登记好了。返回要回他的话；不是这句就返回空串。"""
        for pat in (attention._NAME, attention._PC_CALL):      # 接着外部 agent 时，开头叫它的那一声还在
            text = pat.sub("", text.strip(), count=1)
        text = text[callname.starts(text):]
        m = _ME.match(text.strip())
        if not m:
            return ""
        name = re.sub(r"[^\w ]+|_", "", m[1] or "").strip()[:20]
        if not name:
            return "好，连名字一起说：记住我的声音，我是谁谁。"
        x, s = speech(np.asarray(seg, np.float32))
        if s < LEARN_S:
            return "这句太短了，再说一遍。"
        with self.lock:
            old = next((p for p in self.people if p["name"] == name), None)
            kind, p, _ = self.who(seg)
            if kind == "known":
                return f"我记得你，{name}。" if p is old else f"听着是{p['name']}，已经记过了。要改名，去设置页“听谁的”。"
            if old:      # 不能谁说一声自己是他，就把他的声音换掉
                return f"已经有一个{name}了。你就是{name}的话，去设置页“听谁的”点重录；不是的话换个名字。"
            if len(self.people) >= MOST:
                return f"最多记 {MOST} 个人，先去设置页删掉一个。"
            self.waiting = {"name": name, "seg": x}
            if self._run is None:
                down = not self.model.ready()
                self._load()
                return f"好，{name}。" + (f"先下载一个 {round(MODEL[3] / 1e6)} MB 的小模型，下好就记住你，不用再说一遍。" if down else "稍等几秒。")
        return self._waited(False)

    def _waited(self, aloud: bool = True) -> str:
        """模型好了，把开口登记的那一句记下来。"""
        with self.lock:
            w, self.waiting = self.waiting, None
            if w is None or self._run is None:
                return ""
            try:
                a = {"id": uuid.uuid4().hex[:12], "name": w["name"], "got": [self._run(w["seg"])], "note": ""}
                self._finish(a)
                said = a["note"] or self.done + ("旁边的视频和没记过的人，我就不当成吩咐了；叫我一声“电脑”，谁说我都听。" if len(self.people) == 1 else "")
            except Exception as e:  # noqa: BLE001
                print(f"登记时出错：{e!r}", flush=True)
                said = "声音没记下来，再说一遍。"
        if aloud:
            self.tell(said)
        return said

    def taking(self, seg: np.ndarray, text: str) -> bool:
        """正在登记：听到的都不当吩咐。念对了就记下来，念的不是那句（旁边的声音、念错了）就等他再念。"""
        with self.lock:
            a = self.asking
            if a is None or _STOP.match(re.sub(r"[\W_]+", "", text)):
                return False
            if self.clock() - a["at"] > ENROL_S:
                self.asking = None
                return False
            if self._run is None:      # 模型还在下：该办什么照办，别把他的话吞了
                return False
            want = SAY[len(a["got"])]
            plain = lambda t: re.sub(r"[\W_]+", "", t)      # noqa: E731
            if SequenceMatcher(None, plain(want), plain(text)).ratio() < 0.6:
                a["note"] = "没听成这句，再念一遍。"
                return True
            x, s = speech(np.asarray(seg, np.float32))
            if s < 0.6:
                a["note"] = "太短了，再念一遍。"
                return True
            try:
                e = self._run(x)
            except Exception as err:  # noqa: BLE001
                print(f"登记时出错：{err!r}", flush=True)
                a["note"] = "这句没记下来，再念一遍。"
                return True
            a["at"] = self.clock()
            if len(a["got"]) >= 2 and float(e @ _unit(np.mean(a["got"], 0))) < ODD:
                a["note"] = "这句听着像另一个人。请同一个人再念一遍。"
                a["odd"] += 1
                if a["odd"] >= 3:      # 多半是前面那几句混进了别人：从头来
                    a.update(got=[], odd=0, note="前后听着不像同一个人，从头再念一次。")
                return True
            a["got"].append(e)
            a["note"] = ""
            if len(a["got"]) == len(SAY):
                self._finish(a)
            return True

    def _finish(self, a: Dict[str, Any]) -> None:
        v = np.stack(a["got"])
        old = next((p for p in self.people if p["id"] == a["id"]), None)
        others = [(float(_unit(v.mean(0)) @ p["mean"]), p["name"]) for p in self.people if p is not old]
        p = {**(old or {"id": a["id"], "obey": True, "at": time.time()})}
        p.update(name=a["name"], voice=v, more=v[:0])
        try:
            self._save(p)
        except OSError as e:
            a["got"].pop()
            a["note"] = f"存不进去：{e.strerror or '磁盘出错'}"
            return
        self._mix(p)
        self.people = [p if q is old else q for q in self.people] if old else [*self.people, p]
        twin = max(others, default=(-1.0, ""))
        if self.asking is a:
            self.asking = None
        self.done = f"记住{p['name']}的声音了。" + (f"跟{twin[1]}的声音很像，短句可能分不清，分不清时谁说都照办。" if twin[0] >= TWINS else "")

    done = ""

    # ------------------------------------------------------------ 设置页
    def status(self) -> Dict[str, Any]:
        with self.lock:
            a = self.asking
            if a and self._run is None:
                a["at"] = self.clock()      # 等下载的工夫不算
            if a and self.clock() - a["at"] > ENROL_S:
                a = self.asking = None
            if self.people or a or self.waiting:
                self._load()
            return {"people": [{"id": p["id"], "name": p["name"], "obey": p["obey"]} for p in self.people], "on": self.on, "waiting": self.waiting["name"] if self.waiting else "",
                    "broken": self.broken, "last": self.last if self.on else {}, "done": self.done,
                    "model": {**self.model.status(), "size": MODEL[3]},
                    "asking": {"name": a["name"], "n": len(a["got"]), "of": len(SAY), "say": SAY[len(a["got"])], "note": a["note"], "ready": self._run is not None} if a else None}

    def act(self, body: Dict[str, Any]) -> Dict[str, Any]:
        what, pid = body.get("action"), str(body.get("id") or "")
        with self.lock:
            p = next((q for q in self.people if q["id"] == pid), None)
            name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:20]
            try:
                if what == "enrol":            # 新加一个人，或者给已有的人重新录；没有模型就先下
                    if body.get("agree") is not True:
                        return {"ok": False, "error": "要先由本人同意"}
                    if pid and p is None:
                        return {"ok": False, "error": "没有这个人"}
                    name = name or (p or {}).get("name", "")
                    if not name:
                        return {"ok": False, "error": "先写个名字"}
                    if any(q["name"] == name and q is not p for q in self.people):
                        return {"ok": False, "error": "已经有人叫这个名字了"}
                    if p is None and len(self.people) >= MOST:
                        return {"ok": False, "error": f"最多登记 {MOST} 个人"}
                    self.done = ""
                    self.asking = {"id": pid or uuid.uuid4().hex[:12], "name": name, "got": [], "note": "", "odd": 0, "at": self.clock()}
                    self._load()
                elif what == "cancel":
                    self.asking = self.waiting = None
                elif what == "wipe":
                    self.asking = self.waiting = None
                    for f in [] if not self.persist else [*self.folder.glob("*.json"), *self.folder.glob("*.new")]:
                        f.unlink(missing_ok=True)
                    self._forget([])
                elif p is None:
                    return {"ok": False, "error": "没有这个人"}
                elif what == "remove":
                    if self.persist:
                        (self.folder / f"{pid}.json").unlink(missing_ok=True)
                    if self.asking and self.asking["id"] == pid:
                        self.asking = None
                    self._forget([q for q in self.people if q is not p])
                elif what == "rename":
                    if not name or any(q["name"] == name and q is not p for q in self.people):
                        return {"ok": False, "error": "换个名字，不能空着，也不能跟别人一样"}
                    self._save({**p, "name": name})
                    p["name"] = name
                elif what == "obey":
                    self._save({**p, "obey": body.get("value") is not False})
                    p["obey"] = body.get("value") is not False
                else:
                    return {"ok": False, "error": "不认识的操作"}
            except OSError as e:
                return {"ok": False, "error": f"没存成：{e.strerror or '磁盘出错'}"}
            return {"ok": True, **self.status()}

    def _forget(self, left: List[Dict[str, Any]]) -> None:
        self.people, self.last, self.done, self._ahead = left, {}, "", ("", None)
        if not left:
            self._run = None      # 一个人都没有了：模型占的内存也还回去
