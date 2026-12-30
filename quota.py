"""云端模型的额度用光了：认得出来，说得清楚，别再白问，恢复了自己接上。

- 很多家“额度没了”和“一分钟里问得太多”都回 429，只能看正文（read）。后一种不归这里管，照旧说“太忙了”。
- 记在“哪一家 + 哪把密钥”上：聊天、看屏幕、备用型号、先应一声用的是同一份额度，一处碰到，别处就不再去试；换了密钥不受影响。
  只有百炼的“免费额度用完”是一个型号一份，那种只停那一个型号。
- 停着的时候不发请求，当场抛 Empty（跟那次的报错一个样子）。隔一阵放行一次，答上来了就恢复；他说“再试试”（retry）马上放行。
- 只在内存里，不写文件，不留密钥。
各家的报错原文（2026-12 查的）：
  百炼 https://help.aliyun.com/zh/model-studio/error-code 、coding-plan-faq、token-plan-personal-faq、token-plan-team-faq
  DeepSeek https://api-docs.deepseek.com/zh-cn/quick_start/error_codes ，OpenAI https://developers.openai.com/api/docs/guides/error-codes
  智谱 https://docs.bigmodel.cn/cn/faq/api-code ，OpenRouter https://openrouter.ai/docs/api/reference/errors-and-debugging
纯标准库。"""
from __future__ import annotations

import contextlib
import datetime as dt
import email.utils
import hashlib
import io
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

HOUR, DAY, WEEK, MONTH, PLAN, FREE, CAP, OWED, OVER, SOON = "hour", "day", "week", "month", "plan", "free", "cap", "owed", "over", "soon"
MOST = 8000      # 报错的正文最多读这么多：是哪一种，有的家写在最后面。给人看的另外截短

# 正文里也写着 quota，可只是这一分钟、这一会儿问得太多：过一下就好
_MINUTE = re.compile(r"per.?minute|每分钟", re.I)
_BUSY = re.compile(r"concurrency allocated quota|increase your quota limit|per.?minute|每分钟|batch requests|voice.?clone|voice storage", re.I)
_DAILY = re.compile(r"(?:Requests|Tokens)\w{0,40}PerDay")      # Gemini 把超了的都列出来：每分钟的和每天的一起超，算今天用完了
_KINDS = tuple((kind, re.compile(pat, re.I)) for kind, pat in (
    (CAP, r"spend_limit_exceeded|usage_limit_exceeded|BudgetLimitExceeded|budget limit exceeded|budget configured in"),
    (OVER, r"套餐已?(?:到期|过期|失效)|(?:subscription|plan) (?:has )?expired"),
    (SOON, r"usage allocated quota exceeded"),
    (HOUR, r"\bhour allocated quota|\b(?:5|five)[\s-]?hours?\b.{0,40}(?:limit|quota|usage)|5\s*(?:个)?小时.{0,12}(?:上限|限额|额度)"),
    (PLAN, r"每周/每月"),
    (DAY, _DAILY.pattern + r"|(?:tokens|requests) per day\b|free-models-per-day|今天的次数用完"),      # Gemini、Groq、OpenRouter：明天就好，不是欠费
    (WEEK, r"\bweek allocated quota|\bweekly (?:usage )?(?:limit|quota)|(?:每周|7\s*天).{0,12}(?:上限|限额|额度)"),
    (MONTH, r"\bmonth allocated quota|\bmonthly (?:usage |spend )?(?:limit|quota)|每月.{0,12}(?:上限|限额|额度)"),
    (FREE, r"FreeTierOnly|free.?tier|free allocated quota|免费额度"),
    (OWED, r"HTTP (?:Error )?402|insufficient.?(?:balance|credits?|funds)|balance is (?:too low|insufficient)|credit.?balance|out of credits|arrearage|good standing|(?:Bill|Account).?Overdue|overdue balance|CommodityNotPurchased|欠费|余额不足"),
    (PLAN, r"insufficient.?quota|quota.{0,20}(?:exhausted|used up)|exceeded.{0,12}current.{0,3}quota|AllocationQuota|额度.{0,4}(?:用完|用尽|耗尽|不足)"),
))
_RESET = re.compile(r"(?:reset|重置|恢复).{0,24}?(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?)|(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?).{0,12}(?:重置|恢复)", re.I)
_IN = re.compile(r"try again in (?=\d)(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m(?!s))?(?:(?P<s>\d+(?:\.\d+)?)s)?", re.I)
CHINA = dt.timezone(dt.timedelta(hours=8))

WAITS = (600.0, 1200.0, 1800.0)      # 隔多久放行一次：越试不通隔得越久。没人要用云端时不会自己去试
TOLD_S = 7200.0                      # 整句的说过了，这么久之内只说短的
# “再试试”“充好了”：马上再试一次
AGAIN = re.compile(r"(?:(?:我|已经|刚|刚刚|那|你|就|请|好了|现在|模型|额度|费|钱)*(?:充|续|恢复|交|买|有额度)(?:值|费|钱|上|好)*了?[，,。\s]*)?(?:那|你|就|请|麻烦|可以)*(?:再|重新)试(?:试|一?[次下遍])*(?:看看|吧|呗|看)?[。.!！\s]*"
                   r"|(?:我|已经|刚|刚刚|模型)*(?:充(?:值|钱|好|上)*|续(?:费|上|好)+|额度(?:恢复|续上|有|回来))了[。.!！\s]*|(?:please )?(?:try|retry)(?: it)?(?: again)?(?: now)?[.!\s]*", re.I)


@dataclass(frozen=True)
class Lack:
    """没额度了：哪一种，什么时候恢复（0 是不知道），是不是只有那一个型号没了。"""
    kind: str
    until: float = 0.0

    @property
    def one_model(self) -> bool:
        return self.kind in (FREE, DAY)


def read(text: Any, headers: Optional[Mapping[str, str]] = None, host: str = "", now: Optional[float] = None) -> Optional[Lack]:
    """报错的正文 → 是不是额度没了。限流、密钥错、服务器坏都返回 None。"""
    s = str(text or "")
    if not s or _BUSY.search(s) and not _DAILY.search(s):
        return None
    kind = next((k for k, pat in _KINDS if pat.search(s)), "")
    return Lack(kind, _until(kind, s, headers, host, time.time() if now is None else now)) if kind else None


def _until(kind: str, s: str, headers, host: str, now: float) -> float:
    if m := _RESET.search(s):      # 智谱这样把时间写在话里，北京时间
        with contextlib.suppress(ValueError):
            at = dt.datetime.fromisoformat((m[1] or m[2]).replace(" ", "T")).replace(tzinfo=CHINA).timestamp()
            if at > now:
                return at
    if kind in (OWED, OVER, CAP):      # 要他自己去弄，等是等不来的
        return 0.0
    with contextlib.suppress(Exception):
        said = str((headers or {}).get("Retry-After") or "").strip()
        wait = float(said) if re.fullmatch(r"\d+(?:\.\d+)?", said) else email.utils.parsedate_to_datetime(said).timestamp() - now if said else 0.0
        if wait > 0:
            return now + wait
    if kind == DAY and (m := _IN.search(s)) and m[0].strip():      # Groq 说了还要等多久
        return now + sum(float(m[k] or 0) * n for k, n in (("h", 3600), ("m", 60), ("s", 1)))
    if kind == HOUR:
        return now + 5 * 3600      # 最晚：五小时是从头一次用算起的
    if kind == SOON:
        return now + 3600
    if kind == WEEK and host.endswith("aliyuncs.com"):      # 百炼写明了：每周一零点（北京时间）
        d = dt.datetime.fromtimestamp(now, CHINA)
        return (d.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=7 - d.weekday())).timestamp()
    return 0.0


# ---------------------------------------------------------------- 怎么说

_NO = {HOUR: ("模型这五小时的额度用完了", "The model's five-hour quota is used up"), DAY: ("模型今天的次数用完了", "The model's quota for today is used up"), WEEK: ("模型这周的额度用完了", "The model's weekly quota is used up"),
       MONTH: ("模型这个月的额度用完了", "The model's monthly quota is used up"), PLAN: ("模型的额度用完了", "The model's quota is used up"),
       FREE: ("模型的免费额度用完了", "The model's free quota is used up"), CAP: ("模型的额度用到你设的上限了", "The model reached the spending limit you set"),
       OWED: ("模型那边没额度了，要充值", "The model account is out of credit and needs topping up"), OVER: ("模型的套餐到期了，额度停了", "The model plan has expired"),
       SOON: ("模型的额度这阵子用得太猛，先停了", "The model quota was used too fast and is paused")}
_SITES = (("aliyuncs.com", "百炼后台", "the Bailian console"), ("deepseek.com", "DeepSeek 后台", "the DeepSeek site"), ("openai.com", "OpenAI 后台", "the OpenAI site"),
          ("bigmodel.cn", "智谱后台", "the Zhipu site"), ("openrouter.ai", "OpenRouter 后台", "the OpenRouter site"), ("anthropic.com", "Anthropic 后台", "the Anthropic console"))


def when(at: float, now: Optional[float] = None, en: bool = False) -> str:
    """周一零点、今天晚上八点十分：念得出来的。往后进到整十分。"""
    now = time.time() if now is None else now
    d, n = dt.datetime.fromtimestamp((at + 599) // 600 * 600), dt.datetime.fromtimestamp(now)
    days = (d.date() - n.date()).days
    if en:
        day = {0: "", 1: "tomorrow "}.get(days, d.strftime("%A ") if days < 7 else f"{d.strftime('%B')} {d.day} ")
        return day + f"{d.hour % 12 or 12}{f':{d.minute:02d}' if d.minute else ''} {'am' if d.hour < 12 else 'pm'}"
    day = {0: "今天", 1: "明天", 2: "后天"}.get(days, "周" + "一二三四五六日"[d.weekday()] if days < 7 else "下周" + "一二三四五六日"[d.weekday()] if days == 7 else f"{d.month} 月 {d.day} 号")
    if not d.hour and not d.minute:
        return day + "零点"
    part = "凌晨" if d.hour < 6 else "上午" if d.hour < 12 else "中午" if d.hour < 13 else "下午" if d.hour < 18 else "晚上"
    return f"{day}{part} {d.hour if d.hour <= 12 else d.hour - 12} 点" + (f" {d.minute} 分" if d.minute else "")


def _back(x: "Lack", now: float, en: bool) -> str:
    """什么时候恢复；不知道就是空串。"""
    if x.until <= now:
        return ""
    at = when(x.until, now, en)
    return (f"back by {at}" if x.kind == HOUR else f"back {at}") if en else f"{'最晚' if x.kind == HOUR else ''}{at}恢复"


def _where(host: str, en: bool) -> str:
    return next((b if en else a for h, a, b in _SITES if host.endswith(h)), "")


def full(x: Lack, host: str = "", en: bool = False, now: Optional[float] = None) -> str:
    """头一次碰到时说的：没了哪种额度、什么时候恢复、去哪看、还能办什么。"""
    back, site = _back(x, time.time() if now is None else now, en), _where(host, en)
    if x.kind == DAY:
        return f"{_NO[DAY][1]}, {back or 'try again tomorrow'}, or switch to another model. Simple things still work." if en else f"{_NO[DAY][0]}，{back or '明天再来'}，或者换一个。简单的事我照样办。"
    if en:
        return ", ".join(p for p in (_NO[x.kind][1], back, f"see {site}" if site else "") if p) + ". Simple things still work."
    return "，".join(p for p in (_NO[x.kind][0], back, f"去{site}能看" if site else "去模型那家的后台能看") if p) + "。简单的事我照样办。"


def short(x: Lack, en: bool = False, now: Optional[float] = None, hint: bool = True) -> str:
    """后来又碰到时说的。hint：教他说“再试试”，教一次就够。"""
    back = _back(x, time.time() if now is None else now, en)
    if en:
        return f"That needs the model, and its quota is still used up{', ' + back if back else ''}." + (" Say “try again” once it is back." if hint else "")
    return f"模型的额度还没恢复{'，' + back if back else ''}，这件先办不了。" + ("好了就说“再试试”。" if hint else "")


# ---------------------------------------------------------------- 记着哪家没了

@dataclass
class _Out:
    lack: Lack
    host: str
    code: int
    reason: str
    detail: bytes
    since: float
    next: float = 0.0        # 到这时候放行一次
    tries: int = 0
    told: float = 0.0        # 什么时候说过整句的
    hinted: bool = False     # 教过他说“再试试”了


_LOCK = threading.RLock()
_OUT: Dict[Tuple[str, str, str], _Out] = {}
_MINE = threading.local()
listeners: List[Callable[[], None]] = []      # 没了、恢复了都叫一声


class Empty(urllib.error.HTTPError):
    """知道没额度，没去问。样子跟真问了被拒一样，原来怎么处理报错的还怎么处理。"""
    unsent = True

    def __init__(self, url: str, out: _Out):
        super().__init__(url, out.code, out.reason, None, io.BytesIO(out.detail))
        self.detail = out.detail


def _changed() -> None:
    for tell in list(listeners):
        with contextlib.suppress(Exception):
            tell()


@contextlib.contextmanager
def anyway():
    """他点了“测试”、正在换密钥：就是要真去问一次。只管这条线程。"""
    _MINE.anyway = True
    try:
        yield
    finally:
        _MINE.anyway = False


_SAID = re.compile(r'"(?:content|text|reasoning_content|thinking|arguments|partial_json)"\s*:\s*"[^"]')


class Ask:
    """要问的这一次：哪一家、哪把密钥、哪个型号。"""

    def __init__(self, url: str, headers: Mapping[str, str], model: str = ""):
        h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        parts = urlsplit(url)
        key = next((h[k] for k in ("authorization", "x-api-key", "x-goog-api-key", "api-key") if h.get(k)), parts.query)
        self.url, self.model, self.host = url, model, parts.hostname or ""
        self.who = (parts.netloc, hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:12])
        self._sure = False

    def shut(self) -> Optional[_Out]:
        """这会儿别问：返回为什么；能问返回 None。"""
        if getattr(_MINE, "anyway", False):
            return None
        now = time.time()
        with _LOCK:
            for key in ((*self.who, ""), (*self.who, self.model)):
                o = _OUT.get(key)
                if o is not None and 0 < o.next - now <= WAITS[-1]:      # 离得比最长的还远，是电脑的钟改过
                    return o
        return None

    def check(self) -> None:
        o = self.shut()
        if o is not None:
            raise Empty(self.url, o)

    def refused(self, code: int, reason: str, detail: bytes, headers: Optional[Mapping[str, str]] = None) -> Optional[Lack]:
        """它没答，回了这些：是额度没了就记下来。"""
        now = time.time()
        lack = read(f"HTTP {code} {reason}: {detail.decode('utf-8', 'replace')}", headers, self.host, now)
        if lack is None:
            return None
        key = (*self.who, self.model if lack.one_model else "")
        with _LOCK:
            old = _OUT.get(key)
            if old is None and getattr(_MINE, "anyway", False):      # 设置页上试的多半是还没存的密钥：告诉他就行，不算平时用的那把没了
                return lack
            if old is not None and old.next > now:      # 同时问出去的另一份，不算又试了一次
                return old.lack
            o = _Out(lack, self.host, int(code), str(reason or ""), detail[:MOST], old.since if old else now, 0.0, old.tries + 1 if old else 0, old.told if old else 0.0, bool(old and old.hinted))
            o.next = now + WAITS[min(o.tries, len(WAITS) - 1)]
            if lack.until > now:
                o.next = min(o.next, lack.until + 5)
            _OUT[key] = o
        _changed()
        return lack

    def answered(self) -> None:
        self._sure = True
        with _LOCK:
            gone = [_OUT.pop(k, None) for k in ((*self.who, ""), (*self.who, self.model))]
        if any(gone):
            _changed()

    def heard(self, data: str) -> None:
        """它回的一段：答上来了就是恢复了；开了头才报“额度没了”的也认得。"""
        if '"error"' in data or '"choices"' not in data and '"code"' in data:
            if (bad := fault(data)) is not None:
                self.refused(200, "", json.dumps(bad, ensure_ascii=False).encode("utf-8"))
                return
        if not self._sure and (_SAID.search(data) or data.strip() == "[DONE]"):
            self.answered()


def fault(ev: Any) -> Optional[Any]:
    """流里的这一段是不是在报错：是就返回错在哪。"""
    if isinstance(ev, str):
        try:
            ev = json.loads(ev)
        except ValueError:
            return None
    if not isinstance(ev, dict):
        return None
    return ev.get("error") or ({"code": ev["code"], "message": ev["message"]} if ev.get("code") and ev.get("message") and "choices" not in ev else None)


def through(opener: Callable, request: urllib.request.Request, timeout: float):
    """不走连接池的那条路（设了代理时）：一样先看有没有额度，一样记下来。"""
    m = re.match(rb'\{"model": "([^"\\]+)"', request.data or b"")
    ask = Ask(request.full_url, dict(request.header_items()), m[1].decode("utf-8", "replace") if m else "")
    ask.check()
    try:
        resp = opener(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        ask.refused(e.code, str(e.reason or ""), body_of(e), e.headers)
        raise
    with contextlib.suppress(Exception):
        resp.ask = ask
    return resp


def body_of(e: BaseException) -> bytes:
    """报错的正文。读过一次就留着，后面的人还能再读。"""
    got = getattr(e, "detail", None)
    if isinstance(got, bytes):
        return got
    got = b""
    if isinstance(e, urllib.error.HTTPError):
        with contextlib.suppress(Exception):
            got = e.read(MOST)
        got = got if isinstance(got, bytes) else str(got or "").encode("utf-8")
        with contextlib.suppress(Exception):
            e.fp = e.file = io.BytesIO(got)
            e.read = e.fp.read
            e.detail = got
    return got


def text_of(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}" + body_of(e).decode("utf-8", "replace")


def now_out(model: str = "") -> Optional[_Out]:
    """眼下哪家没额度（最近碰到的那家）；都好着、或者说好的恢复时候已经过了，返回 None。"""
    t = time.time()
    with _LOCK:
        live = [o for (_, _, m), o in _OUT.items() if (not m or not model or m == model) and not 0 < o.lack.until < t]
    return max(live, key=lambda o: o.since, default=None)


def tell(text: Any, en: bool = False) -> str:
    """碰到了怎么跟他说：头一次说整句，后面只说短的。不是额度的事返回空串。"""
    lack = read(text)
    if lack is None:
        return ""
    with _LOCK:
        o = max((x for x in _OUT.values() if x.lack.kind == lack.kind), key=lambda x: x.since, default=None)
        if o is None:
            return full(lack, "", en)
        t = time.time()
        if o.told and t - o.told < TOLD_S:
            hint, o.hinted = not o.hinted, True
            return short(o.lack, en, t, hint)
        o.told, o.hinted = t, False
        return full(o.lack, o.host, en)


def explain(text: Any) -> str:
    """设置页上写的：同一个意思，不管说没说过。"""
    lack = read(text)
    if lack is None and re.match(r"\W*HTTP (?:Error )?429\b", str(text)) and _MINUTE.search(str(text)):
        return "每分钟能问的次数到顶了，过一会儿再试"
    return full(lack).split("。")[0] if lack is not None else ""


def status() -> str:
    """圆环、设置页上写的一句；有额度就是空串。"""
    o = now_out()
    if o is None:
        return ""
    back = _back(o.lack, time.time(), False)
    return f"听得到，{_NO[o.lack.kind][0]}{f'（{back}）' if back else ''}：只会做简单的事"


def retry() -> None:
    """他说再试试：马上放行，还不行就再说一遍整句的。"""
    with _LOCK:
        for o in _OUT.values():
            o.next, o.tries, o.told = 0.0, -1, 0.0


def clear() -> None:
    """换了密钥、换了型号、别处已经问通了：从头来。"""
    with _LOCK:
        had = bool(_OUT)
        _OUT.clear()
    if had:
        _changed()
