"""花了多少 token：每问一次模型记一笔，只记个数，按天加起来，存在这台电脑里。

- 数从服务商的回话里来。没给的（说到一半被打断、那家不报数）按长短估，单独记，绝不混进准数里；估都估不了的只记次数。
- 只有真的在用的进程才记（start() 过的）：语音服务和它的大脑是两个进程，写同一个文件，写的时候排队。
- 文件里只有：日期、用在哪、型号、几个数字。没有说过的话，没有密钥。
- 说“今天花了多少 token”，由 parse / say 在本机答，不问模型。
纯标准库。"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import callname
import settings_store

# 用在哪 → 给人看的说法
KINDS = {
    "screen": "看屏幕办事", "words": "读屏幕上的字办事", "aim": "放大了找图标", "guard": "动手前再核对", "think": "停下来细想",
    "chat": "聊天和回答", "reword": "听岔了帮忙理顺", "aside": "插话时分清轻重", "learn": "记你的习惯", "split": "给 agent 分活", "ack": "先应一声", "test": "试模型通不通",
}
KEEP_DAYS = 100
FLUSH_S = 2.0
CALLS, INP, OUT, CACHED, GUESS, BLANK, FAILED = range(7)      # 问了几次、发出去、收回来、其中命中缓存、估的、没数的次数、没成的次数


def default_path() -> Path:
    return settings_store.default_config_path().with_name("tokens.json")


def _int(v: Any) -> int:
    return max(0, int(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v < 1e12 else 0


def counts(u: Any) -> Optional[Tuple[int, int, int]]:
    """各家报的用量 → (发出去的, 收回来的, 发出去的里命中缓存的)；没报返回 None。"""
    if not isinstance(u, dict):
        return None
    d = lambda k: u.get(k) if isinstance(u.get(k), dict) else {}      # noqa: E731
    if "promptTokenCount" in u:      # Gemini
        got = _int(u["promptTokenCount"]), _int(u.get("candidatesTokenCount")) + _int(u.get("thoughtsTokenCount")), _int(u.get("cachedContentTokenCount"))
    elif "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:      # Anthropic：缓存的那部分不在 input_tokens 里
        hit = _int(u.get("cache_read_input_tokens"))
        got = _int(u.get("input_tokens")) + hit + _int(u.get("cache_creation_input_tokens")), _int(u.get("output_tokens")), hit
    else:
        got = (_int(u.get("prompt_tokens", u.get("input_tokens"))), _int(u.get("completion_tokens", u.get("output_tokens"))),
               _int(d("prompt_tokens_details").get("cached_tokens") or d("input_tokens_details").get("cached_tokens") or u.get("prompt_cache_hit_tokens")))
    return (got[0], got[1], min(got[2], got[0])) if got[0] or got[1] else None


def rough(payload: Any) -> Tuple[int, bool]:
    """一份请求大概多少 token：(字的部分, 有没有图)。只数长短，不留内容。"""
    chars = han = 0
    pic, todo = False, [payload]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            pic = pic or x.get("type") in ("image", "image_url", "video") or "inline_data" in x
            todo += [v for k, v in x.items() if k not in ("inline_data", "image_url", "source", "video")]
        elif isinstance(x, (list, tuple)):
            todo += x
        elif isinstance(x, str):
            n = len(re.findall(r"[\u3000-\u9fff\uff00-\uffef]", x))
            han, chars = han + n, chars + len(x)
    return round(han * 0.65 + (chars - han) * 0.3), pic


class Meter:
    """记账的。add 只在内存里加，过两秒由后台一起写进文件。"""

    def __init__(self, path: Optional[os.PathLike] = None, clock=time.time, flush_s: float = FLUSH_S):
        self.path = Path(path) if path else default_path()
        self.clock, self.flush_s = clock, flush_s
        self._lock = threading.Lock()
        self._writing = threading.Lock()
        self._new: Dict[Tuple[str, str], List[int]] = {}
        self._since = 0.0            # 手上这些最早是什么时候记的：清空之前的，不再写回去
        self._timer: Optional[threading.Timer] = None
        self._usual: Dict[str, Tuple[int, int]] = {}      # 同一种事、同一个型号，平时发出去多少：没给数时拿它来估

    def add(self, kind: str, payload: Any, usage: Any = None, got_chars: int = 0, again: Iterable[str] = (), failed: bool = False, model: str = "") -> None:
        """记一次。again：等不及又多问的那几份是问谁的（它们也花了钱，可没人告诉我们多少）。绝不抛错。"""
        try:
            self._add(kind, payload, usage, got_chars, list(again), failed, model)
        except Exception as e:  # noqa: BLE001 —— 记账不能耽误正事
            print(f"token 没记上：{type(e).__name__}", flush=True)

    def _add(self, kind, payload, usage, got_chars, again, failed, model) -> None:
        model = (model or str((payload or {}).get("model") or "") or "?")[:80]
        got, key, usual = counts(usage), f"{kind}|{model}", f"{kind}|{model}"
        row = [1, 0, 0, 0, 0, 0, int(failed)]
        sent = 0
        if got is not None:
            row[INP], row[OUT], row[CACHED] = got
            sent = got[0]
        elif not failed:
            sent, pic = rough(payload)
            sent = self._usual.get(usual, (0 if pic else sent,))[0]
            row[BLANK if not sent else GUESS] = 1 if not sent else sent + round(got_chars * 0.6)
        with self._lock:
            if got is not None:
                old, n = self._usual.get(usual, (0, 0))
                n = min(n + 1, 20)
                self._usual[usual] = (round(old + (got[0] - old) / n), n)
            day = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
            self._put(day, key, row)
            for other in again:
                extra = [0] * 7
                extra[GUESS if sent else BLANK] = sent or 1
                self._put(day, f"{kind}|{(other or model)[:80]}", extra)
            if self._timer is None:
                self._timer = threading.Timer(self.flush_s, self.flush)
                self._timer.daemon = True
                self._timer.start()

    def _put(self, day: str, key: str, row: List[int]) -> None:
        if not self._new:
            self._since = self.clock()
        old = self._new.setdefault((day, key), [0] * 7)
        for i, v in enumerate(row):
            old[i] += v

    def flush(self) -> bool:
        """把手上的加进文件。写不进去就留着，下次再写。"""
        with self._writing:
            with self._lock:
                self._timer, new, since = None, self._new, self._since
                self._new = {}
            if not new:
                return True
            try:
                with self._alone():
                    data = self._read()
                    if since >= data["cleared"]:
                        for (day, key), row in new.items():
                            old = data["days"].setdefault(day, {}).setdefault(key, [0] * 7)
                            for i, v in enumerate(row):
                                old[i] += v
                        self._write(data)
                return True
            except OSError:
                with self._lock:
                    later, self._new = self._new, new
                    for (day, key), row in later.items():
                        old = self._new.setdefault((day, key), [0] * 7)
                        for i, v in enumerate(row):
                            old[i] += v
                    self._since = since
                return False

    def clear(self) -> None:
        with self._writing:
            with self._lock:
                self._new = {}
            with self._alone():
                self._write({"cleared": self.clock(), "days": {}})

    def days(self) -> Dict[str, Dict[str, List[int]]]:
        self.flush()
        return self._read()["days"]

    # -- 文件
    @contextlib.contextmanager
    def _alone(self):
        """两个进程排队写。锁由系统管：进程没了，锁自己就松开。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_name(self.path.name + ".lock"), "a+b") as f:
            if os.name == "nt":
                import msvcrt
                for i in range(100):
                    try:
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if i == 99:
                            raise
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX)      # 关掉文件就松开
                yield

    def _read(self) -> Dict[str, Any]:
        raw: Any = None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except ValueError:      # 坏了：挪到一边，从头记
            with contextlib.suppress(OSError):
                os.replace(self.path, self.path.with_name(self.path.name + ".bad"))
        raw = raw if isinstance(raw, dict) else {}
        days: Dict[str, Dict[str, List[int]]] = {}
        for day, rows in (raw.get("days") if isinstance(raw.get("days"), dict) else {}).items():
            if re.fullmatch(r"\d{4}-\d\d-\d\d", str(day)) and isinstance(rows, dict):
                days[day] = {str(k): ([_int(x) for x in v] + [0] * 7)[:7] for k, v in rows.items() if isinstance(v, list) and "|" in str(k)}
        return {"cleared": float(raw["cleared"]) if isinstance(raw.get("cleared"), (int, float)) else 0.0, "days": days}

    def _write(self, data: Dict[str, Any]) -> None:
        last = (date.fromtimestamp(self.clock()) - timedelta(days=KEEP_DAYS)).isoformat()
        days = {d: data["days"][d] for d in sorted(data["days"]) if d > last}
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"version": 1, "cleared": data["cleared"], "days": days}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        for i in range(20):
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError:      # Windows 上正好有人在读它
                if i == 19:
                    raise
                time.sleep(0.02)


# ---------------------------------------------------------------- 整个进程共用一个；没 start 过就什么都不记（测试、试跑）

_METER: Optional[Meter] = None


def start(path: Optional[os.PathLike] = None) -> Meter:
    global _METER
    if _METER is None:
        import atexit
        _METER = Meter(path)
        atexit.register(_METER.flush)
        settings_store.METER = watch
    return _METER


def stop() -> None:
    global _METER
    if _METER is not None:
        _METER.flush()
    _METER = settings_store.METER = None


def clear() -> None:
    (_METER or Meter()).clear()


def record(kind: str, payload: Any, usage: Any = None, got_chars: int = 0, again: Iterable[str] = (), failed: bool = False, model: str = "") -> None:
    if _METER is not None:
        _METER.add(kind, payload, usage, got_chars, again, failed, model)


def watch(kind: str, payload: Any, usage: Any = None, got_chars: int = 0, again: Iterable[str] = (), error: Optional[BaseException] = None, model: str = "") -> None:
    """给规划器用的（planner.meter = usage.watch）：没成的那次带着错误来，由这里判断花没花 token。"""
    if getattr(error, "unsent", False):      # 知道没额度，根本没问
        return
    record(kind, payload, usage, got_chars, again, error is not None and failed(error), model)


def failed(e: BaseException) -> bool:
    """服务商没接这一单（密钥不对、限流、连不上）：不花 token。发出去了、等不到回话的不算没花。"""
    return not isinstance(e, (TimeoutError, ConnectionAbortedError, ConnectionResetError, http.client.RemoteDisconnected))


# ---------------------------------------------------------------- 给设置页看的

def _span(period: str, today: date) -> Tuple[date, date]:
    first = today.replace(day=1)
    if period == "yesterday":
        return today - timedelta(days=1), today - timedelta(days=1)
    if period == "week":
        return today - timedelta(days=6), today
    if period == "month":
        return first, today
    if period == "last-month":
        end = first - timedelta(days=1)
        return end.replace(day=1), end
    return today, today


def _sum(rows: Iterable[List[int]]) -> List[int]:
    out = [0] * 7
    for r in rows:
        for i, v in enumerate(r):
            out[i] += v
    return out


def _cost(rows: Dict[str, List[int]], prices: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """照他自己填的单价（每一百万 token）估多少钱；一个都没填返回 None。"""
    total, some, missing = 0.0, False, set()
    for key, r in rows.items():
        model = key.split("|", 1)[1]
        p = prices.get(model)
        if not p:
            if r[INP] or r[OUT] or r[GUESS]:
                missing.add(model)
            continue
        some = True
        hit = p[2] if len(p) > 2 and p[2] is not None else p[0]
        total += ((r[INP] - r[CACHED] + r[GUESS]) * p[0] + r[CACHED] * hit + r[OUT] * p[1]) / 1e6
    return {"money": round(total, 4), "missing": sorted(missing)} if some else None


def _part(name: str, r: List[int], **more) -> Dict[str, Any]:
    return {"name": name, "calls": r[CALLS], "total": r[INP] + r[OUT], "in": r[INP], "out": r[OUT], "cached": r[CACHED], "guess": r[GUESS], "blank": r[BLANK], "failed": r[FAILED], **more}


def period(days: Dict[str, Dict[str, List[int]]], which: str, prices: Optional[Dict[str, Any]] = None, today: Optional[date] = None) -> Dict[str, Any]:
    a, b = (d.isoformat() for d in _span(which, today or date.today()))
    rows: Dict[str, List[int]] = {}
    for day, got in days.items():
        if a <= day <= b:
            for k, r in got.items():
                rows[k] = _sum((rows.get(k, [0] * 7), r))
    split = lambda i: {k.split("|", 1)[i] for k in rows}      # noqa: E731
    group = lambda i, name: _sum(r for k, r in rows.items() if k.split("|", 1)[i] == name)      # noqa: E731
    size = lambda p: -(p["total"] + p["guess"])      # noqa: E731
    return {**_part(which, _sum(rows.values())), "cost": _cost(rows, prices or {}),
            "kinds": sorted((_part(KINDS.get(k, "别的"), group(0, k), id=k) for k in split(0)), key=size),
            "models": sorted((_part(m, group(1, m)) for m in split(1)), key=size)}


def view(meter: Optional[Meter] = None, prices: Optional[Dict[str, Any]] = None, bars: int = 14) -> Dict[str, Any]:
    m = meter or _METER or Meter()
    days, today = m.days(), date.fromtimestamp(m.clock())
    each = []
    for i in range(bars - 1, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        r = _sum(days.get(d, {}).values())
        each.append({"day": d, "total": r[INP] + r[OUT], "guess": r[GUESS]})
    return {"periods": {w: period(days, w, prices, today) for w in ("today", "week", "month")}, "days": each, "prices": prices or {},
            "models": sorted({k.split("|", 1)[1] for rows in days.values() for k in rows}), "since": min(days, default="")}


# ---------------------------------------------------------------- 用说的问

_K = r"(?:tokens?|to[ck]ens?|[托头偷拖透][肯啃]|词元)"
_WHO = r"(?:你|您|我们?|咱们?|(?:这个|咱们?的?)?(?:软件|语音助手|助手)|仓颉|cangjie ?voice)"
_WHEN = (("yesterday", r"昨[天日儿]"), ("last-month", r"上个?月"), ("week", r"(?:这|本)(?:一|个)*(?:周|星期|礼拜)|(?:最近|过去|这|近)(?:一个?(?:周|星期|礼拜)|[七7]天|几天)|近[七7]日"),
         ("month", r"(?:这|本)(?:个|一)*月|(?:最近|过去)一个月"), ("today", r"今[天日儿]|到现在(?:为止)?|目前(?:为止)?|现在(?:为止)?"))
_T = "(?:" + "|".join(p for _, p in _WHEN) + ")"
_SOFT = r"(?:已经|都|大概|大约|差不多|一共|总共|全部|又|到底|究竟|里|给我|的)*"
_SPENT = r"(?:花|用|烧|消耗|耗|费|吃)(?:费|掉)?(?:了|过|去)(?:我)?"
_USED = r"(?:使?用量|使用情况|消耗量?|花费|开销|消费)"
_HOW = r"(?:多少|几)(?:个|万)?"
_LEAD = r"(?:(?:请|麻烦|帮我|给我|帮忙|那|哎|嗯|我想(?:知道|看看?)|看一?看|看一?下|查一?查|查一?下|告诉我|说一?下|说说|报一?下|算一?下|你知道)[，,]?)*"
_ASKS = re.compile("|".join((
    rf"{_LEAD}{_WHO}?{_SOFT}{_T}?{_SOFT}{_WHO}?{_SOFT}{_SPENT}{_SOFT}{_HOW}(?:钱的?)?{_K}",             # 今天花了多少 token
    rf"{_LEAD}{_WHO}?{_SOFT}{_T}{_SOFT}{_WHO}?{_SOFT}(?:花|用|烧|消耗){_SOFT}{_HOW}{_K}",               # 今天用多少 token
    rf"{_LEAD}(?:{_T}|{_WHO})*{_SOFT}{_K}(?:{_T}|{_WHO})*{_SOFT}{_SPENT}{_SOFT}{_HOW}(?:钱)?",          # token 今天花了多少（钱）
    rf"{_LEAD}(?:{_T}|{_WHO})*{_SOFT}{_K}的?{_USED}{_SOFT}(?:是|有|到)?(?:{_HOW}|怎么样|咋样|如何)?",    # 今天的 token 用量（是多少）
)))
_BARE = re.compile(rf"{_LEAD}那?{_WHO}?{_SOFT}{_T}{_SOFT}(?:{_WHO}?{_SOFT}{_SPENT}{_SOFT}{_HOW}(?:钱)?)?")      # “这个月用了多少”“昨天呢”：听不出问的是什么，刚问过 token 才认


def _clean(text: str) -> str:
    s = re.sub(r"[\s，,]+", "", str(text or "")).lower()
    return re.sub(r"(?:了|啦|呢|呀|啊|吗|来着|[。.!！?？~～])+$", "", s)


def parse(text: str, just_asked: bool = False) -> Optional[Tuple[str, bool]]:
    """是不是在问它自己花了多少 token → (哪一段, 是不是问钱)。just_asked：刚问过一次，接着只说“这个月呢”“昨天用了多少”也算。"""
    s = _clean(callname.plain(text))
    if not 2 <= len(s) <= 30:
        return None
    if not (re.search(_K, s) and _ASKS.fullmatch(s)) and not (just_asked and _BARE.fullmatch(s)):
        return None
    return next((name for name, pat in _WHEN if re.search(pat, s)), "today"), s.endswith("钱")


_SAID = {"today": "今天", "yesterday": "昨天", "week": "最近七天", "month": "这个月", "last-month": "上个月"}


def short(n: int) -> str:
    """12345 → 1.2 万：念得出来、一眼看得懂。"""
    if n < 9950:
        return str(n if n < 1000 else round(n, -2))
    big, unit = (n / 1e8, "亿") if n >= 99_950_000 else (n / 1e4, "万")
    return f"{big:.1f}".removesuffix(".0") + f" {unit}" if big < 100 else f"{round(big)} {unit}"


def say(which: str, money: bool = False, meter: Optional[Meter] = None, prices: Optional[Dict[str, Any]] = None) -> str:
    """一句话回答。"""
    m = meter or _METER or Meter()
    p, when = period(m.days(), which, prices, date.fromtimestamp(m.clock())), _SAID[which]
    n = p["total"] + p["guess"]
    if not n:
        return f"{when}问了模型 {p['blank']} 次，那一家没报用量，花了多少不知道。" if p["blank"] else f"{when}还没花 token。" if which in ("today", "week", "month") else f"{when}没有花 token 的记录。"
    about = "大约 " if p["guess"] or p["blank"] else " "
    used = f"{when}用了{about}{short(n)} token"
    if money:
        c = p["cost"]
        if c is None:
            return f"{used}。没填单价，算不出多少钱，在设置里填上就能算。"
        return f"{when}大约花了 {c['money']:.2f} 块，照你填的单价算的{'，有的型号没填价，没算进去' if c['missing'] else ''}。"
    top = p["kinds"][0]
    most = top["total"] + top["guess"]
    return f"{used}，{'都' if len(p['kinds']) == 1 else '大多'}花在{top['name']}上。" if most * 2 > n else f"{used}。"
