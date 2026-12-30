"""定时提醒：“十分钟后提醒我喝水”“明天早上八点叫我起床”“每天九点提醒我打卡”。

到点由助手念出来。存在和配置同一个目录的 reminders.json 里，重启不丢；
关着的时候错过的，下次打开时说一声。
"""
from __future__ import annotations

import datetime as dt
import errno
import json
import re
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import kept
import settings_store
from desktop import spoken

N = spoken.NUM
_ASK = r"(?:提醒|叫醒|叫|喊|通知|告诉)(?:一下)?我(?![妈爸们家老朋同])(?:一下|一声)?"
_IN = re.compile(rf"(?:再)?(?:过|等)?(?P<span>{spoken.SPAN})(?:钟)?(?:之后|以后|后|过后)?")
_DAY = r"(?P<day>今天|今晚|今早|明天|明早|明晚|后天|大后天|(?:下个?|这个?)?(?:周|星期|礼拜)[一二三四五六日天])?(?:的)?"
_PART = r"(?P<part>凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|半夜)?(?:的)?"
_CLOCK = re.compile(rf"(?P<every>每天|每日|天天|工作日|每个工作日)?(?:的)?{_DAY}{_PART}(?P<h>\d{{1,2}}|[零一二两三四五六七八九十]+)(?:点钟?|[:：时])(?P<m>半|一刻|三刻|整|\d{{1,2}}|[零一二三四五六七八九十]+)?分?")
_LEAD = r"^(?:(?:那|好|嗯|你|请|麻烦|帮我|给我|记得|到时候|一会儿?|待会儿?|等会儿?|等下|，|,|\s)*)"
# “他叫我三点过去”：在说别人
_OTHERS = re.compile(r"(?:他|她|他们|她们|人家|有人|老师|老板|领导|妈妈?|爸爸?|老婆|老公|同事|同学|朋友|客户|经理|[总姐哥])(?:刚才?|刚刚|昨天|今天|又|还|也|都|让|老)*$")


# “周五上午提醒我交报告”：哪天说了，几点没说。只差这一样，就问这一样
_NO_HOUR = re.compile(rf"(?:(?:请|麻烦|帮我|给我|记得|你|到时候)*){_DAY}{_PART}(?:要|再|记得)?(?:提醒|喊|通知)(?:一下)?我(?:一下)?(?P<what>.{{0,30}})")


def path() -> Path:
    return settings_store.default_config_path().with_name("reminders.json")


def parse(text: str, now: Optional[float] = None) -> Optional[Tuple[float, str, str]]:
    """→ (什么时候, 提醒什么, 重复："" / daily / workday)；不是定提醒返回 None；时间没说清返回 (0, 事, "")。"""
    now = time.time() if now is None else now
    s = re.sub(r"[\s。.!！?？~～]+$", "", str(text or "").strip())
    if len(s) > 60:
        return None
    alarm = re.search(r"(?:(?:定|设|订)(?:一?个|好|置)?|(?:上|开|来)一?个).{0,16}?(?:的)?(?P<k>闹钟|倒计时|计时器?|定时器?|提醒)|倒计时|^(?:帮我|给我|请)*(?:计(?:个|一下)?时(?!比赛|收费|工资|赛)|定时(?=[\d零一二两三四五六七八九十半几]+个?(?:多|半)?(?:秒|分|小时|钟头)钟?$))", s)
    ask = re.search(_ASK, s)
    if not alarm and not ask or re.match(r"(?:怎么|如何|为什么|我?有没有)", s) or ask and _OTHERS.search(s[:ask.start()].rstrip()):
        return None
    if ask and re.match(r"告诉", ask.group()) and not re.search(rf"{spoken.SPAN}(?:之后|以后|后)|点(?:钟|半|\b)?.{{0,4}}告诉", s):
        return None       # “告诉我现在几点”不是定提醒
    m = _CLOCK.search(s)
    when, every, cut = 0.0, "", None
    if m is not None and not (re.match(r"(?:过|再过)", s[max(0, m.start() - 2):m.start()])):
        h = spoken.number(m.group("h"))
        raw = m.group("m") or ""
        mi = {"半": 30, "一刻": 15, "三刻": 45, "整": 0, "": 0}.get(raw, spoken.number(raw) if raw else 0)
        if h is not None and mi is not None and h <= 24 and mi < 60:
            when = _next(now, int(h), int(mi), m.group("day") or "", m.group("part") or "", bool(m.group("every")))
            every = "" if not m.group("every") else "workday" if "工作日" in m.group("every") else "daily"
            if every == "workday":
                while dt.datetime.fromtimestamp(when).weekday() >= 5:
                    when += 86400
            cut = m.span()
    if cut is None:
        for m in _IN.finditer(s):
            sec = spoken.seconds(m.group("span"))
            if sec and sec > 0:
                when, cut = now + sec, m.span()
                break
    rest = s if cut is None else s[:cut[0]] + " " + s[cut[1]:]
    if ask:
        rest = re.sub(_ASK, " ", rest, count=1)
    if alarm:
        rest = re.sub(r"(?:(?:定|设|订)(?:一?个|好|置)?|(?:上|开|来)一?个)\s*(?:的)?\s*(?:闹钟|倒计时|计时器?|定时器?|提醒)|(?:的)?(?:闹钟|倒计时|计时器?|定时器?|计个时|计时)|^(?:.{0,6})?(?:定|设|订)(?:一?个|置)?(?=\s)", " ", rest)
    what = re.sub(_LEAD + r"|^(?:要|去|来|一下|一声|的时候|，|,|\s)+|(?:\s|，|,|的|吧|啊|呀|哦|好吗|可以吗|行吗)+$", "", re.sub(r"\s+", " ", rest).strip()).strip(" ，,")
    if cut is None and not (ask and what):
        return None if not alarm else (0.0, what, "")
    if cut is None and not re.match(_LEAD + r"(?:提醒(?:一下)?我|叫我起床)", s):      # 没说时间的，只认明摆着在定提醒的说法
        return None
    return when, what[:40], every


def _next(now: float, h: int, mi: int, day: str, part: str, every: bool) -> float:
    base = dt.datetime.fromtimestamp(now)
    if day in ("今晚", "明晚"):
        part = part or "晚上"
    if day in ("今早", "明早"):
        part = part or "早上"
    if part in ("下午", "傍晚", "晚上") and h < 12 or part == "中午" and h < 11:
        h += 12
    if part in ("半夜", "夜里", "晚上") and h in (12, 24):
        h = 24
    add = {"明天": 1, "明早": 1, "明晚": 1, "后天": 2, "大后天": 3}.get(day, 0)
    week = re.search(r"[一二三四五六日天]$", day) if re.search("周|星期|礼拜", day) else None
    if week:
        want = "一二三四五六日".index(week.group().replace("天", "日"))
        add = (want - base.weekday()) % 7 if not day.startswith("下") else 7 - base.weekday() + want
    t = base.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=add, hours=h, minutes=mi)
    if not part and 1 <= h <= 6:      # “两点一刻”没说凌晨，说的就是下午
        t += dt.timedelta(hours=12)
    if t <= base and week:
        t += dt.timedelta(days=7)
    elif t <= base and (not day or every):
        # 没说上午下午：下午三点说“五点提醒我”是今天五点（17 点），不是明早
        later = t + dt.timedelta(hours=12 if t.hour < 12 else 24)
        t = later if not part and h <= 12 and later > base and not every else t + dt.timedelta(days=1)
    return t.timestamp()


def say_when(at: float, now: Optional[float] = None, every: str = "") -> str:
    now = time.time() if now is None else now
    d, n = dt.datetime.fromtimestamp(at), dt.datetime.fromtimestamp(now)
    left = at - now
    if not every and left < 3600 * 1.01 and left % 60 < 2 or left < 60:
        return f"{round(left)} 秒后" if left < 60 else f"{round(left / 60)} 分钟后"
    days = (d.date() - n.date()).days
    day = {"daily": "每天", "workday": "工作日"}[every] if every else {0: "", 1: "明天", 2: "后天"}.get(days, f"{d.month} 月 {d.day} 号")
    part = "凌晨" if d.hour < 6 else "上午" if d.hour < 12 else "中午" if d.hour < 13 else "下午" if d.hour < 18 else "晚上"
    return f"{day}{part} {d.hour if d.hour <= 12 else d.hour - 12} 点" + (f" {d.minute} 分" if d.minute else "")


UNREAD = "存提醒的文件这会儿读不出来，过一会儿再跟我说一遍。"


class Reminders:
    def __init__(self, file: Optional[Path] = None, clock: Callable[[], float] = time.time):
        self.file, self.clock = Path(file) if file else path(), clock
        self._lock = threading.Lock()
        self.items: List[dict] = []
        self.last: Optional[dict] = None      # 刚定的那个：他说“不对，是九点”，换掉的就是它
        self.last_at = -1e9
        self.waiting: Optional[Tuple[float, str, str, str]] = None      # 问了“几点提醒你”，等他说时间；后两格是他已经说了的“周五”“上午”
        self._known = False      # 文件里存着的读进来没有：读不出来不等于没有定过
        self._read()

    def _read(self) -> bool:
        """把存着的接上（只接一回，写它的只有我一个）；这会儿读不出来返回 False，下回再试。"""
        if self._known:
            return True
        try:
            got = json.loads(self.file.read_text("utf-8"))
            if not isinstance(got, list):
                raise ValueError("不是提醒")
        except FileNotFoundError:
            got = []
        except OSError:
            return False
        except (ValueError, RecursionError):      # 坏了：留一份在旁边，从头记
            got = []
            try:
                kept.aside(self.file)
            except OSError:
                return False
        self.items = [x for x in got if isinstance(x, dict) and isinstance(x.get("at"), (int, float)) and 0 < x["at"] < 1e11] + self.items
        self._known = True
        return True

    def _wait(self) -> None:
        def look() -> None:
            if not self._read():
                raise PermissionError(errno.EACCES, "提醒的文件这会儿读不出来")
        kept.patient(look)

    def _save(self) -> None:
        self._wait()      # 没读进来就写，会把他定过的全盖掉
        self.file.parent.mkdir(parents=True, exist_ok=True)
        kept.put(self.file, json.dumps(self.items, ensure_ascii=False).encode("utf-8"))

    def _book(self, new: dict, now: float) -> None:
        """定上一个。没存进去就当没定：他会照着再说一遍，不然到点响两回。"""
        with self._lock:
            self._wait()
            self.items.append(new)
            try:
                self._save()
            except OSError:
                self.items.remove(new)
                raise
            self.last, self.last_at = new, now

    def handle(self, text: str) -> Optional[str]:
        """这句话是在定 / 查 / 取消提醒时办了并返回要说的话；否则 None。"""
        s, now = re.sub(r"[\s。.!！?？~～]+$", "", str(text or "").strip()), self.clock()
        ask, self.waiting = self.waiting, None
        if re.fullmatch(r"(?:我|你|现在|今天|都|帮我|看看?|一下|查一?下|还|\s)*(?:有没有定|有|定了|设了|记了)?(?:哪些|什么|几个|多少个?)?(?:的)?(?:提醒|闹钟|定时)(?:有哪些|有几个|列表|吗|没有)?", s) and re.search("哪些|什么|几个|多少|看|查|有", s):
            with self._lock:
                try:
                    self._wait()
                except OSError:
                    return UNREAD
                got = sorted(self.items, key=lambda x: x["at"])
            if not got:
                return "现在没有定提醒。"
            return f"{len(got)} 个：" + "；".join(f"{say_when(x['at'], now, x.get('every') or '')}{x['what'] or '响铃'}" for x in got[:4]) + ("，后面还有。" if len(got) > 4 else "。")
        m = re.fullmatch(r"(?:帮我|请|把|给我|\s)*(?:取消|删掉|删除|关掉|关闭|去掉|不要)(?P<a>.{0,16}?)(?:的)?(?:提醒|闹钟|倒计时|定时)(?:了|吧|都取消)?|(?:把)?(?P<b>.{0,16}?)(?:的)?(?:提醒|闹钟|倒计时)(?:都|全部?|给我)*(?:取消掉?|删掉|删了|关掉|关了|不要了?)(?:了|吧)?|(?:不用|别)(?:再)?(?:(?:提醒|叫)我|提醒(?=了?$))(?P<c>.{0,12}?)(?:了|吧)?", s)
        if m and m.group("c") and not any(m.group("c") in x["what"] or x["what"] and x["what"] in m.group("c") for x in self.items):
            return None        # “别叫我小明”：说的是称呼
        if m:
            return self._cancel(re.sub(r"^(?:那个|这个|刚才的?|所有的?|全部的?|的)+|(?:都|全部|所有|的)+$", "", (m.group("a") or m.group("b") or m.group("c") or "").strip()), bool(re.search("所有|全部|都", s)))
        if self.last is not None and now - self.last_at < 60 and len(s) <= 16 and (got := self._amend(s, now)) is not None:
            return got
        got = parse(s, now)
        if got is None and (m := _NO_HOUR.fullmatch(s)) and (m["day"] or m["part"]) and len(m["what"]) >= 2 and not re.search(r"[吗呢么？?谁]|什么|几点|提醒我[的了]", s):
            self.waiting = (now, m["what"], m["day"] or "", m["part"] or "")
            return f"{m['day'] or ''}{m['part'] or ''}几点提醒你？"
        if got is None and ask is not None and now - ask[0] < 40:
            own = re.match(rf"{_DAY}{_PART}", s)      # 他这回又说了哪天、上午还是下午，就以这回的为准
            t = parse((own["day"] or ask[2]) + (own["part"] or ask[3]) + s[own.end():] + "提醒我", now)
            got = (t[0], ask[1], t[2]) if t is not None and t[0] else None
        if got is None:
            self.last_at = -1e9      # 说到别的事了：后面的“取消吧”不再是说这个提醒
            return None
        at, what, every = got
        if not at:
            self.waiting = (now, what, "", "")
            return "什么时候提醒你？"
        self._book({"at": at, "what": what, "every": every}, now)
        return f"好，{say_when(at, now, every)}{'提醒你' + what if what else '叫你'}。"

    def _amend(self, s: str, now: float) -> Optional[str]:
        """刚定完接着说“改成二十分钟”“不对，是吃药”“取消吧”：只改那一处。"""
        old = self.last
        if re.fullmatch(r"(?:算了|取消|不用了?|不要了?)(?:吧|了|，|,|取消|不要了?)*", s):
            return f"{old['what'] or '那个'}的提醒取消了。" if self.take_back() else None
        m = re.fullmatch(r"(?P<no>不对|不是|错了|说错了)?[，, ]*(?P<to>改成?|改到|换成?|还是|应该是|是)?(?P<x>.{2,12}?)(?P<ba>吧)?", s)
        if not m or not (m["no"] or m["to"] or m["ba"]):
            return None
        t = parse(m["x"] + ("后" if re.fullmatch(spoken.SPAN, m["x"]) else "") + "提醒我", now)
        if t is not None and t[0]:
            at, what = t[0], old["what"]
        elif m["no"] and m["to"] and not re.search(r"打开|关|搜|删|点|窗口", m["x"]):
            at, what = old["at"], m["x"]
        else:
            return None
        if not self.take_back():
            return None
        self._book({"at": at, "what": what, "every": old.get("every") or ""}, now)
        return f"改好了，{say_when(at, now, old.get('every') or '')}{'提醒你' + what if what else '叫你'}。"

    def take_back(self) -> bool:
        """刚定的那个不算了（他在改时间，要重新定一个）。"""
        with self._lock:
            last, self.last = self.last, None
            if last is None or last not in self.items:
                return False
            self.items = [x for x in self.items if x is not last]
            self._save()
        return True

    def _cancel(self, what: str, every: bool) -> str:
        with self._lock:
            try:
                self._wait()
            except OSError:
                return UNREAD
            if not self.items:
                return "本来就没有提醒。"
            hit = list(self.items) if every or not what and len(self.items) == 1 else \
                [x for x in self.items if what and (what in x["what"] or x["what"] and x["what"] in what)] if what else self.items[-1:]
            if not hit:
                return f"没有找到{what}的提醒。"
            self.items = [x for x in self.items if x not in hit]
            self._save()
        return f"{len(hit)} 个提醒都取消了。" if len(hit) > 1 else f"{hit[0]['what'] or '那个'}的提醒取消了。"

    def due(self) -> List[str]:
        """到点的（取出来，返回要念的话）。错过超过 5 分钟的说明是之前的。"""
        now, out = self.clock(), []
        with self._lock:
            self._read()
            hit = [x for x in self.items if x["at"] <= now]
            if not hit:
                return []
            keep = [x for x in self.items if x["at"] > now]
            for x in hit:
                late = now - x["at"] > 300
                out.append(("我没开着的时候，" + say_when(x["at"], x["at"] - 7200) + "该提醒你：" if late else "时间到了，") + (x["what"] or "闹钟响了") + "。")
                if x.get("every"):
                    at = x["at"]
                    while at <= now or x["every"] == "workday" and dt.datetime.fromtimestamp(at).weekday() >= 5:
                        at += 86400
                    keep.append({**x, "at": at})
            self.items = keep
            try:
                self._save()
            except OSError as e:      # 存不进去也得先把话说出来
                print(f"存提醒失败：{type(e).__name__}", flush=True)
        return out
