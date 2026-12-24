"""算数、换算、日子：“三百二十五乘以十八是多少”“五公斤是多少斤”“离春节还有几天”“纽约现在几点”。本机算，不问模型，也不会算错。

只认整句就是在问这个的；认不出、拿不准一律返回 None，交给后面聊天的那一路。汇率天天变，不在这里。
"""
from __future__ import annotations

import datetime as dt
import math
import random
import re
import time
from fractions import Fraction
from typing import Callable, Dict, List, Optional, Tuple

from desktop import spoken

_D = r"[零〇一二两三四五六七八九十百千万亿]"
_NUM = rf"(?:负)?(?:\d[\d,]*(?:\.\d+)?\s*(?:[万亿千百])?|{_D}+(?:点[零〇一二两三四五六七八九]+)?|半)"
_ASK = r"(?:是|等于|得|合|有|换算成|换成|折合|相当于)?\s*(?:几|多少|多大)"
_LEAD = r"^(?:(?:你|请|麻烦|帮我|给我|帮忙|再|那|来|算一?下|算算|计算一?下?|问一?下|查一?下|看看|告诉我|我想知道|我问你|电脑|，|,|\s)+)"
_TAIL = r"(?:啊|呀|呢|来着|了|钱|\s|[。.!！?？~～=])+$"


def number(raw: str) -> Optional[Fraction]:
    """“三百二十五”“三点五”“一万两千”“1.5万”“负三” → 精确的数。"""
    s = re.sub(r"[\s,]", "", str(raw or ""))
    if s.startswith("负"):
        n = number(s[1:])
        return None if n is None else -n
    if not s:
        return None
    if s == "半":
        return Fraction(1, 2)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([万亿千百]?)", s)
    if m:
        return Fraction(m[1]) * {"": 1, "百": 100, "千": 1000, "万": 10 ** 4, "亿": 10 ** 8}[m[2]]
    if "点" in s:
        a, b = s.split("点", 1)
        x = number(a)
        digits = "".join(str("零一二三四五六七八九".find({"〇": "零", "两": "二"}.get(c, c))) for c in b)
        return None if x is None or "-" in digits or not digits else x + Fraction(int(digits), 10 ** len(digits))
    for unit, k in (("亿", 10 ** 8), ("万", 10 ** 4)):
        if unit in s:
            a, b = s.split(unit, 1)
            x, y = number(a), number(b.lstrip("零〇")) if b.strip("零〇") else Fraction(0)
            if x is None or y is None:
                return None
            if len(b) == 1 and b in "一二两三四五六七八九":      # “三万五” = 35000
                y *= k // 10
            return x * k + y
    n = spoken.number(s)
    return None if n is None else Fraction(n).limit_denominator(1000)


def say(n: Fraction) -> str:
    """念得出来的写法：整数原样，小数最多四位。"""
    if n.denominator == 1:
        return str(n.numerator)
    x = float(n)
    digits = 4 if abs(x) < 1000 else 2
    if x and abs(x) < 0.0001:
        return f"{x:.2e}"
    return f"{x:.{digits}f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- 算式

_OPS = ((r"乘以|乘上|乘|[×xX*]", "*"), (r"除以|÷|/", "/"), (r"加上|加|＋|\+", "+"), (r"减去|减掉|减|－|−|-", "-"))
_TOKEN = re.compile("|".join(f"(?P<o{i}>{p})" for i, (p, _) in enumerate(_OPS)) + rf"|(?P<n>{_NUM})|(?P<l>[(（])|(?P<r>[)）])|\s+")


def _tokens(s: str) -> Optional[list]:
    out, at = [], 0
    while at < len(s):
        m = _TOKEN.match(s, at)
        if not m or m.end() == at:
            return None
        at, kind = m.end(), m.lastgroup
        if kind == "n":
            n = number(m.group())
            if n is None:
                return None
            out.append(n)
        elif kind in ("l", "r"):
            out.append("(" if kind == "l" else ")")
        elif kind:
            out.append(_OPS[int(kind[1])][1])
    return out


def evaluate(s: str) -> Optional[Fraction]:
    """先乘除后加减，认括号。不是一个完整的算式返回 None；除以零抛 ZeroDivisionError。"""
    toks = _tokens(s)
    if not toks or len(toks) > 60 or not any(t in ("+", "-", "*", "/") for t in toks if isinstance(t, str)):
        return None
    at = 0

    def atom():
        nonlocal at
        if at >= len(toks):
            raise ValueError
        t = toks[at]
        at += 1
        if t == "(":
            v = add()
            if at >= len(toks) or toks[at] != ")":
                raise ValueError
            at += 1
            return v
        if t == "-":
            return -atom()
        if isinstance(t, str):
            raise ValueError
        return t

    def chain(low, ops):
        nonlocal at
        v = low()
        while at < len(toks) and toks[at] in ops:
            op = toks[at]
            at += 1
            w = low()
            v = v + w if op == "+" else v - w if op == "-" else v * w if op == "*" else v / w
        return v

    mul = lambda: chain(atom, ("*", "/"))
    add = lambda: chain(mul, ("+", "-"))
    try:
        v = add()
    except ValueError:
        return None
    return v if at == len(toks) and abs(v) < 10 ** 30 else None


def _math(s: str, counting: bool = False) -> Optional[str]:
    m = re.fullmatch(rf"({_NUM})的百分之({_NUM})(?:{_ASK})?|({_NUM})的\s*(\d+(?:\.\d+)?)\s*[%％](?:{_ASK})?", s)
    if m:
        a, b = number(m[1] or m[3]), number(m[2] or m[4])
        return None if a is None or b is None else f"{say(a * b / 100)}。"
    m = re.fullmatch(rf"({_NUM})(?:块钱?|元)?(?:的)?打([一二三四五六七八九1-9]{{1,2}}(?:\.\d)?)折(?:后|完)?(?:{_ASK})?", s)
    if m:
        a = number(m[1])
        b = Fraction(int("".join(str("零一二三四五六七八九".find(c)) if not c.isdigit() else c for c in m[2])), 10 ** len(m[2])) if "." not in m[2] else Fraction(m[2]) / 10
        return None if a is None else f"{say(a * b)}。"
    m = re.fullmatch(rf"({_NUM})(?:的)?(平方|立方|平方根|(?:的)?(?:{_NUM})次方)(?:{_ASK})?|根号({_NUM})(?:{_ASK})?|({_NUM})开(?:平)?方(?:{_ASK})?", s)
    if m:
        a = number(m[1] or m[3] or m[4])
        if a is None:
            return None
        if m[3] or m[4] or m[2] == "平方根":
            if a < 0:
                return "负数没有平方根。"
            r = Fraction(math.isqrt(a.numerator), 1) if a.denominator == 1 and math.isqrt(a.numerator) ** 2 == a.numerator else Fraction(math.sqrt(a)).limit_denominator(10 ** 8)
            return f"{say(r)}。" if r * r == a else f"大约 {say(r)}。"
        p = {"平方": 2, "立方": 3}.get(m[2]) or number(re.sub(r"的|次方", "", m[2]))
        if p is None or p != int(p) or abs(p) > 64 or abs(a) > 10 ** 6 or a == 0 and p < 0:
            return None
        got = a ** int(p)
        return f"{say(got)}。" if abs(got) < 10 ** 30 else None
    m = re.fullmatch(rf"(.+?)\s*(?:=|{_ASK})", s) or (re.fullmatch(r"(.+)", s) if counting or re.search(r"乘以|除以|加上|减去|[×÷=]", s) or re.fullmatch(rf"[零一二两三四五六七八九十百千万]+[加减乘][零一二两三四五六七八九十百千万]+", s) else None)
    if m is None:      # 光一个“10-3”“11/12”：可能是比分、日期
        return None
    try:
        v = evaluate(m[1])
    except ZeroDivisionError:
        return "零不能当除数。"
    return None if v is None else f"{say(v)}。" if v.denominator == 1 or say(v) == say(Fraction(say(v))) and Fraction(say(v)) == v else f"大约 {say(v)}。"


# ---------------------------------------------------------------- 单位

_UNITS: Dict[str, Tuple[str, Fraction]] = {}
for _kind, _rows in {
    "长": "公里|千米|km=1000 米|m=1 分米=0.1 厘米|公分|cm=0.01 毫米|mm=0.001 里=500 英里=1609.344 英尺=0.3048 英寸|寸屏=0.0254 码=0.9144 海里=1852 尺|市尺=1/3",
    "重": "吨=1000 公斤|千克|kg=1 斤|市斤=0.5 两=0.05 克|g=0.001 毫克|mg=0.000001 磅=0.45359237 盎司=0.028349523125",
    "容": "升|l=1 毫升|ml=0.001 立方米=1000 加仑=3.785411784",
    "面": "平方公里|平方千米=1000000 公顷=10000 亩=2000/3 平方米|平米|平方=1 平方英尺=0.09290304",
    "时": "年=31536000 周|个星期|星期=604800 天=86400 小时|个小时|钟头=3600 分钟=60 秒|秒钟=1",
    "存": "tb|个t|t=1048576 gb|个g|g=1024 mb|兆|m=1 kb=1/1024",
    "速": "公里每小时|千米每小时=1/3.6 米每秒=1 英里每小时|迈=0.44704",
}.items():
    for _row in _rows.split(" "):
        _names, _k = _row.split("=")
        _v = Fraction(_k) if "." not in _k.split("/")[-1] else Fraction(1) / Fraction(_k.split("/")[1]) if "/" in _k else Fraction(_k)
        for _n in _names.split("|"):
            _UNITS[_kind + _n] = (_kind, _v)
_KINDS = "长重容面时存速"
_U = "|".join(sorted({k[1:] for k in _UNITS}, key=len, reverse=True))


def _unit(s: str) -> Optional[str]:
    m = re.fullmatch(rf"({_NUM})(?:个)?({_U})(?:是|等于|合|有|换算成|换成|折合|相当于)(?:多少|几)(?:个)?({_U})", s, re.I)
    if m:
        a, x, y = number(m[1]), m[2].lower(), m[3].lower()
        kind = next((k for k in _KINDS if k + x in _UNITS and k + y in _UNITS), "")
        if a is None or not kind or x == y:
            return None
        got = a * _UNITS[kind + x][1] / _UNITS[kind + y][1]
        exact = Fraction(say(got)) == got if "e" not in say(got) else False
        return f"{'' if exact else '大约 '}{say(got)} {m[3]}。"
    m = re.fullmatch(rf"(?:摄氏)?(零下|负)?({_NUM})(?:摄氏)?度(?:是|等于|合|换成)?(?:多少|几)?华氏度?(?:多少|几)?度?", s)
    if m:
        c = number(m[2])
        return None if c is None else f"{say((-c if m[1] else c) * 9 / 5 + 32)} 华氏度。"
    m = re.fullmatch(rf"华氏({_NUM})度(?:是|等于|合|换成)?(?:摄氏)?(?:多少|几)(?:摄氏)?度|({_NUM})华氏度(?:是|等于|合|换成)?(?:多少|几)?摄氏度?", s)
    if m:
        f = number(m[1] or m[2])
        return None if f is None else f"{say(Fraction(round((f - 32) * 5 / 9 * 10), 10))} 摄氏度。"
    return None


# ---------------------------------------------------------------- 日子

# 农历 2020–2070：每年一格 = 正月初一的公历月日 + 闰几月（16 进制）+ 13 位大小月（30 天为 1）。从系统日历导出，不是推算的
_LUNAR = ("012540e95 021200d54 0201015aa 0122209b5 02100096c 0129614ae 02170149c 020601a4c 012651d26 021301aa6 020300b54 012330d6a 0211012da 0131b095d "
          "02190095a 02080149a 012861a4b 021501a4a 020401aa4 012451b54 0212016b4 020100ada 01222095b 021000936 013071497 021701496 02060154a 0126516a5 "
          "021400da4 0202015b4 012330ab6 02110126e 02018092f 02190092e 020800c96 012860d4a 021501d4a 020400d64 01244156c 02120155c 02020125c 01213192e "
          "02090192c 012971a95 021701a94 020501b4a 012650b55 021400ad4 0203014da 012340a5d 021100a5a").split()
_MON = "正二三四五六七八九十冬腊"
_WEEK = "一二三四五六日"


def _lunar_months(year: int) -> List[Tuple[int, bool, dt.date, int]]:
    """农历这一年的每个月：(几月, 是不是闰月, 从哪天起, 几天)。"""
    if not 2020 <= year < 2020 + len(_LUNAR):
        return []
    row = _LUNAR[year - 2020]
    at, leap, bits = dt.date(year, int(row[:2]), int(row[2:4])), int(row[4], 16), f"{int(row[5:], 16):013b}"
    out, m, was = [], 1, False
    for i in range(13 if leap else 12):
        n = 30 if bits[i] == "1" else 29
        out.append((m, was, at, n))
        at += dt.timedelta(n)
        if leap == m and not was:
            was = True
        else:
            m, was = m + 1, False
    return out


def lunar(day: dt.date) -> str:
    for y in (day.year, day.year - 1):
        for m, leap, at, n in _lunar_months(y):
            d = (day - at).days
            if 0 <= d < n:
                d += 1
                name = "初" + "一二三四五六七八九十"[d - 1] if d <= 10 else {20: "二十", 30: "三十"}.get(d) or ("十" if d < 20 else "廿") + "一二三四五六七八九"[d % 10 - 1]
                return f"{'闰' if leap else ''}{_MON[m - 1]}月{name}"
    return ""


def _from_lunar(year: int, month: int, day: int) -> Optional[dt.date]:
    return next((at + dt.timedelta(day - 1) for m, leap, at, n in _lunar_months(year) if m == month and not leap and day <= n), None)


_FEAST = {"元旦": (1, 1), "情人节": (2, 14), "妇女节": (3, 8), "植树节": (3, 12), "愚人节": (4, 1), "劳动节": (5, 1), "五一": (5, 1), "青年节": (5, 4), "儿童节": (6, 1), "六一": (6, 1),
          "建党节": (7, 1), "建军节": (8, 1), "教师节": (9, 10), "国庆节": (10, 1), "国庆": (10, 1), "十一": (10, 1), "万圣节": (10, 31), "平安夜": (12, 24), "圣诞节": (12, 25), "圣诞": (12, 25), "跨年": (12, 31)}
_FEAST_L = {"春节": (1, 1), "过年": (1, 1), "大年初一": (1, 1), "元宵节": (1, 15), "端午节": (5, 5), "端午": (5, 5), "七夕": (7, 7), "中秋节": (8, 15), "中秋": (8, 15), "重阳节": (9, 9), "腊八节": (12, 8), "腊八": (12, 8)}


def _feast(name: str, today: dt.date) -> Optional[dt.date]:
    if name in ("母亲节", "父亲节", "感恩节"):
        mon, wd, nth = {"母亲节": (5, 6, 2), "父亲节": (6, 6, 3), "感恩节": (11, 3, 4)}[name]
        days = [dt.date(y, mon, 1) for y in (today.year, today.year + 1)]
        days = [d + dt.timedelta((wd - d.weekday()) % 7 + 7 * (nth - 1)) for d in days]
    elif name in _FEAST:
        days = [dt.date(y, *_FEAST[name]) for y in (today.year, today.year + 1)]
    elif name == "除夕":
        days = [d - dt.timedelta(1) for y in range(today.year, today.year + 2) if (d := _from_lunar(y, 1, 1))]
    elif name in _FEAST_L:
        days = [d for y in range(today.year - 1, today.year + 2) if (d := _from_lunar(y, *_FEAST_L[name]))]
    else:
        return None
    return next((d for d in days if d >= today), None)


def day_of(s: str, today: dt.date) -> Optional[dt.date]:
    """“明天”“下周三”“六月七号”“三天后”“春节” → 哪一天。"""
    s = re.sub(r"\s|的|那天|当天", "", s)
    near = {"大前天": -3, "前天": -2, "昨天": -1, "今天": 0, "明天": 1, "后天": 2, "大后天": 3}
    if s in near:
        return today + dt.timedelta(near[s])
    m = re.fullmatch(rf"({_NUM})(天|周|个?星期|个?礼拜|个?月|年)(之?后|以后|之?前|以前)", s)
    if m:
        n = number(m[1])
        if n is None or n != int(n) or n > 40000:
            return None
        n = int(n) * (-1 if "前" in m[3] else 1)
        if m[2] == "天" or re.search("周|星期|礼拜", m[2]):
            return today + dt.timedelta(n * (1 if m[2] == "天" else 7))
        total = today.year * 12 + today.month - 1 + n * (1 if "月" in m[2] else 12)
        y, mo = divmod(total, 12)
        if not 1900 < y < 2200:
            return None
        last = (dt.date(y + (mo == 11), (mo + 1) % 12 + 1, 1) - dt.timedelta(1)).day
        return dt.date(y, mo + 1, min(today.day, last))
    m = re.fullmatch(r"(上+|下+|这|本)?个?(?:周|星期|礼拜)([一二三四五六日天])", s)
    if m:
        k = len(m[1]) * (1 if m[1][0] == "下" else -1) if m[1] and m[1][0] in "上下" else 0
        return today + dt.timedelta(7 * k + "一二三四五六日".index(m[2].replace("天", "日")) - today.weekday())
    m = re.fullmatch(rf"(?:(\d{{4}}|明|今|去|后)年)?({_NUM})月(?:({_NUM})[号日]?)?", s)
    if m and m[3]:
        mo, d = number(m[2]), number(m[3])
        y = {"今": 0, "明": 1, "后": 2, "去": -1}.get(m[1] or "")
        try:
            if m[1]:
                return dt.date(int(m[1]) if y is None else today.year + y, int(mo), int(d))
            got = dt.date(today.year, int(mo), int(d))
            return got if got >= today else dt.date(today.year + 1, int(mo), int(d))
        except (ValueError, TypeError):
            return None
    return _feast(s, today)


def _date(s: str, today: dt.date) -> Optional[str]:
    full = lambda d: f"{'' if d.year == today.year else f'{d.year} 年 '}{d.month} 月 {d.day} 号，星期{_WEEK[d.weekday()]}"
    if re.fullmatch(r"(?:今天|现在)?(?:是)?(?:农历|阴历)(?:是)?(?:几月)?(?:几[号日]?|多少)|今天(?:是)?(?:农历|阴历)(?:的)?(?:几月)?(?:几[号日]?|什么日子)?", s):
        got = lunar(today)
        return f"农历{got}。" if got else None
    if re.fullmatch(r"(?:现在|今天|这周)?(?:是)?(?:今年)?(?:的)?第几周", s):
        return f"今年第 {today.isocalendar()[1]} 周。"
    if re.fullmatch(r"今年(?:还剩|还有|剩)(?:下)?(?:多少|几)天", s):
        return f"今年还剩 {(dt.date(today.year, 12, 31) - today).days} 天。"
    if re.fullmatch(r"(?:今天|现在)?是?今年(?:的)?第(?:几|多少)天", s):
        return f"今年第 {today.timetuple().tm_yday} 天。"
    m = re.fullmatch(r"(今|明|去)年是(?:不是)?闰年吗?", s)
    if m:
        y = today.year + {"今": 0, "明": 1, "去": -1}[m[1]]
        return f"{m[1]}年{'是' if y % 4 == 0 and (y % 100 or y % 400 == 0) else '不是'}闰年。"
    m = re.fullmatch(r"(?:现在|今天)?(?:距离|距|离)(.{1,12}?)(?:还有|还剩|有|过去|过了)?(?:多少|几)天", s) or re.fullmatch(r"(?:还有|还剩|再过)(?:多少|几)天(?:就|才)?(?:到|是|过(?!年))?(.{1,12})", s) \
        or re.fullmatch(r"(.{1,12}?)(?:还有|还剩|过了|过去)(?:多少|几)天(?:了)?", s)
    if m:
        d = day_of(m[1], today)
        if d is None:
            return None
        n = (d - today).days
        return "就是今天。" if n == 0 else f"还有 {n} 天，{full(d)}。" if n > 0 else f"已经过去 {-n} 天了。"
    m = re.fullmatch(r"(.{1,12}?)(?:是)?(?:星期|礼拜|周)几", s)
    if m and (d := day_of(m[1], today)) is not None and d != today:
        return f"{full(d)}。"
    m = re.fullmatch(r"(.{1,12}?)(?:是)?(?:在)?(?:几月)?几[号日]|(.{1,12}?)是(?:在)?(?:哪天|哪一天|什么时候)", s)
    if m and (d := day_of(m[1] or m[2], today)) is not None and d != today:
        return f"{full(d)}。"
    return None


_ZONES = {"America/New_York": "纽约 华盛顿 波士顿 美东 美国东部 多伦多", "America/Los_Angeles": "洛杉矶 旧金山 西雅图 硅谷 美西 美国西部", "America/Chicago": "芝加哥", "Europe/London": "伦敦 英国 爱丁堡 曼彻斯特",
          "Europe/Paris": "巴黎 法国", "Europe/Berlin": "柏林 德国 慕尼黑", "Europe/Rome": "罗马 意大利 米兰", "Europe/Madrid": "马德里 西班牙 巴塞罗那", "Europe/Moscow": "莫斯科", "Asia/Tokyo": "东京 日本 大阪",
          "Asia/Seoul": "首尔 韩国", "Asia/Singapore": "新加坡", "Asia/Bangkok": "曼谷 泰国", "Asia/Dubai": "迪拜", "Asia/Kolkata": "印度 新德里 孟买", "Australia/Sydney": "悉尼 墨尔本", "Pacific/Auckland": "新西兰 奥克兰",
          "Asia/Shanghai": "北京 上海 中国 国内 香港 台北", "America/Vancouver": "温哥华", "Europe/Amsterdam": "阿姆斯特丹 荷兰", "Europe/Zurich": "瑞士 苏黎世", "Asia/Ho_Chi_Minh": "越南", "Asia/Kuala_Lumpur": "吉隆坡 马来西亚"}
_PLACE = {p: z for z, ps in _ZONES.items() for p in ps.split()}


def _clock(s: str, now: float) -> Optional[str]:
    m = re.fullmatch(r"(?:现在)?(.{2,6}?)(?:那边|那里|时间)?(?:现在)?(?:是)?(?:的)?几点(?:钟)?", s)
    zone = _PLACE.get(m[1]) if m else None
    if zone is None:
        return None
    try:
        from zoneinfo import ZoneInfo
        there = dt.datetime.fromtimestamp(now, ZoneInfo(zone))
    except Exception:  # noqa: BLE001 —— 有的 Windows 没带时区表：不猜，让模型答
        return None
    here = dt.datetime.fromtimestamp(now).date()
    h = there.hour
    part = "凌晨" if h < 6 else "上午" if h < 12 else "中午" if h < 13 else "下午" if h < 18 else "晚上"
    day = {1: "明天", -1: "昨天"}.get((there.date() - here).days, "")
    return f"{m[1]}是{day}{part} {h if h <= 12 else h - 12} 点{f' {there.minute} 分' if there.minute else '整'}。"


# ---------------------------------------------------------------- 随机、秒表

def _chance(s: str, rnd: random.Random) -> Optional[str]:
    if re.fullmatch(r"(?:抛|扔|掷|丢)(?:一?[个枚])?硬币", s):
        return rnd.choice(("正面。", "反面。"))
    if re.fullmatch(r"(?:掷|扔|摇|丢|抛)(?:一?[个次])?(?:骰子|色子)", s):
        return f"{rnd.randint(1, 6)} 点。"
    m = re.fullmatch(rf"(?:随便|随机)(?:给我|说|来|选|挑|抽|生成)?(?:一?个)?(?:({_NUM})到({_NUM})(?:之间)?(?:的)?)?(?:一?个)?(?:数字?|号码?)|({_NUM})到({_NUM})(?:之间)?(?:随便|随机)(?:选|挑|抽|来|说)(?:一?个)?(?:数字?|号码?)?", s)
    if m:
        a, b = (number(x) if x else None for x in (m[1] or m[3], m[2] or m[4]))
        lo, hi = (int(a), int(b)) if a is not None and b is not None else (1, 100)
        return f"{rnd.randint(min(lo, hi), max(lo, hi))}。"
    m = re.fullmatch(r"(?:帮我)?(?:在|从)?(.{1,12}?)(?:和|还是|跟)(.{1,12}?)(?:里|之间|中间)?(?:随便|随机)(?:选|挑)(?:一?个)?", s)
    return f"{rnd.choice((m[1], m[2]))}。" if m else None


class Stopwatch:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock, self.at = clock, None

    def handle(self, s: str) -> Optional[str]:
        """“开始秒表”“停止秒表”“秒表走了多久”。"""
        if re.fullmatch(r"(?:开始|启动|打开|开|按)(?:一?个)?(?:秒表|码表|计秒)|(?:秒表|码表)开始|开始计时", s):
            self.at = self.clock()
            return "开始计时了。"
        stop = re.fullmatch(r"(?:停止|停下?|结束|关掉|按停)(?:一下)?(?:秒表|码表|计时)|(?:秒表|码表|计时)(?:停止?|结束|停下?)", s)
        if stop or re.fullmatch(r"(?:秒表|码表|计时)?(?:走了?|计了?|过了?|现在)(?:多久|多少秒|多长时间)(?:了)?|看看?(?:秒表|码表)", s) and re.search("秒表|码表|计时", s):
            if self.at is None:
                return "秒表没在走。"
            t = self.clock() - self.at
            if stop:
                self.at = None
            m, sec = divmod(t, 60)
            h, m = divmod(int(m), 60)
            return (f"{h} 小时" if h else "") + (f" {m} 分" if m or h else "") + f" {sec:.1f} 秒。" if m or h else f"{sec:.1f} 秒。"
        return None


STOPWATCH = Stopwatch()


def answer(text: str, now: Optional[float] = None, rnd: Optional[random.Random] = None) -> Optional[str]:
    """问的是算数、换算、日子、别处的时间：返回要说的话；不是返回 None。"""
    s = re.sub(_TAIL, "", str(text or "").strip())
    s = re.sub(_LEAD, "", s) or s
    if not s or len(s) > 60 or "\n" in s:
        return None
    now = time.time() if now is None else now
    bare = re.sub(r"\s+", "", s)
    if got := STOPWATCH.handle(bare):
        return got.strip()
    return _plain(s, bare, now, rnd or random.SystemRandom(), counting=re.search(r"算|=", str(text)) is not None)


def _plain(s: str, bare: str, now: float, rnd: random.Random, counting: bool) -> Optional[str]:
    for got in (_chance(bare, rnd), _unit(bare), _date(bare, dt.date.fromtimestamp(now)), _clock(bare, now)):
        if got:
            return got.strip()
    return _math(s, counting=counting)


def go_on(before: str, text: str) -> Optional[str]:
    """刚算完，接着说“再加三十”“除以三”：拿刚才的得数接着算。before 是刚才的回答。"""
    had = re.fullmatch(r"(?:大约 )?(-?\d+(?:\.\d+)?)(万|亿)?。", before or "")
    m = re.fullmatch(rf"(?:然后|那|再|接着|，|,|\s)*(加上?|减去?|乘以?|除以)({_NUM})(?:是|等于)?(?:多少|几)?(?:呢|啊|呀)?[。.?？\s]*", str(text or "").strip())
    if had is None or m is None:
        return None
    b = number(m[2])
    if b is None or b == 0 and m[1] == "除以":
        return None if b is None else "零不能当除数。"
    a = Fraction(had[1]) * {"万": 10 ** 4, "亿": 10 ** 8}.get(had[2] or "", 1)
    v = a + b if m[1][0] == "加" else a - b if m[1][0] == "减" else a * b if m[1][0] == "乘" else a / b
    exact = say(v) == str(v) or v.denominator == 1
    return f"{'' if exact and not before.startswith('大约') else '大约 '}{say(v)}。"


def knows(text: str) -> bool:
    """是不是答得上来的一问。只看，不掐秒表。"""
    s = re.sub(_TAIL, "", str(text or "").strip())
    s = re.sub(_LEAD, "", s) or s
    return bool(s) and len(s) <= 60 and "\n" not in s and _plain(s, re.sub(r"\s+", "", s), time.time(), random.Random(0), counting="算" in str(text)) is not None
