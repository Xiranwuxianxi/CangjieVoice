"""跟人一起干活的分寸（纯本机，不问模型）：纠错只改错的那处、拿不准就摆出候选、反复不成就停手、收尾说清算哪种结果。

- fix：“不是王伟，是王威” + 上一件事“给王伟发消息说我到了” → “给王威发消息说我到了”，别的一个字不动；
- near：没找到他说的那个，眼前有哪几个像的；
- pick：摆出候选之后，他答的是哪一个；
- judge：一件事收尾时算“完成 / 部分完成 / 已停止 / 需要你处理 / 没做成”的哪一种。
"""
from __future__ import annotations

import re
from typing import Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

import heard

DONE, PART, STOPPED, YOURS, FAILED, ASK = "done", "part", "stopped", "yours", "failed", "ask"

_END = r"[\s。.!！?？~～]*"
_X, _Y = r"(?P<x>[^，,。、？?]{1,16}?)", r"(?P<y>[^，,。？?]{1,16}?)"
_TAIL = r"(?:啊|呀|吧|的|了|嘛)?" + _END
_LEAD = r"(?:不对|错了|哎|诶|啊|嗯|搞错了?|弄错了?|你?听错了|[，,。\s])*"
_FORMS = tuple(re.compile(p) for p in (
    rf"{_LEAD}(?:我说的|要的)?不是{_X}[，,、\s]*(?:而?是|我(?:说|要)的?是|应该是){_Y}{_TAIL}",
    rf"{_LEAD}(?:我(?:说|要)的)?(?:是|应该是){_Y}[，,、\s]*(?:而?不是){_X}{_TAIL}",
))
_ONLY_Y = re.compile(rf"(?:不对|错了|搞错了?|弄错了?|你?听错了)[，,。\s]*(?:我(?:说|要)的)?(?:应该)?(?:是|叫){_Y}{_TAIL}|(?:我(?:说|要)的|应该)是{_Y.replace('<y>', '<z>')}{_TAIL}")
_POINT = re.compile(r"^(?:这个|那个|这|那|它|他|她|这样|那样|这里|那里|这儿|那儿|我|你|吗|什么|哪.*|怎么.*|为什么.*|因为.*|让.*|叫你.*|要.*)$")
_SHAPES = (re.compile(r"第[一二两三四五六七八九十百\d]+[个条集页张封位章节]?"), re.compile(r"(?:上午|下午|晚上|早上|中午|凌晨)?[一二两三四五六七八九十\d]+点(?:半|一刻|[一二三四五六七八九十\d]+分?)?"),
           re.compile(r"今天|明天|后天|昨天|(?:下?周|星期)[一二三四五六日天]"), re.compile(r"[一二两三四五六七八九十百\d]+(?:分钟|小时|秒钟?|天|块钱?|元|个)"), re.compile(r"左边|右边|上面|下面"))


class Fix(NamedTuple):
    task: str       # 改好的整句要求；空串 = 两个词听着一样，得请他写
    wrong: str
    right: str


def correction(text: str) -> Optional[Tuple[str, str]]:
    """是不是在纠正刚才那句：返回 (错的, 对的)，只说了对的那个时错的为空串；不是返回 None。"""
    s = str(text or "").strip()
    if len(s) > 40:
        return None
    for pat in _FORMS:
        m = pat.fullmatch(s)
        if m and not _POINT.match(m["x"]) and not _POINT.match(m["y"]):
            return m["x"].strip(), m["y"].strip()
    m = _ONLY_Y.fullmatch(s)
    y = (m["y"] or m["z"] or "").strip() if m else ""
    return ("", y) if y and not _POINT.match(y) else None


def _slot(task: str, wrong: str, right: str, table: Mapping[str, str]) -> str:
    """要换的那几个字在原话里是哪一段。"""
    if wrong:
        return wrong if wrong in task else heard.pair(wrong, task, table) or (right if right in task and heard.alike(wrong, right, table) >= 0.9 else "")
    for shape in _SHAPES:      # 第几个、几点、哪天：同一类的只有一处，就是它
        if shape.fullmatch(right):
            hits = shape.findall(task)
            return hits[0] if len(hits) == 1 else ""
    if right in task:
        return right
    name = heard.name_in(task)      # “青茶山爱抚”和“灵茶山艾府”：差一个音，也是在说同一个名字
    return heard.pair(right, task, table) or (name if name and heard.is_name(right) and heard.alike(name, right, table) >= 0.6 else "")


def fix(task: str, text: str, table: Mapping[str, str]) -> Optional[Fix]:
    got = correction(text)
    if got is None or not task:
        return None
    wrong, right = got
    at = _slot(task, wrong, right, table)
    whole = re.fullmatch(r"(?:请|帮我|给我|你|再|\s)*(?:打开|切换?到|播放|搜索?|关掉|关闭|启动)(?:一下)?(.{1,16}?)[。.!！\s]*", task)
    if not at and not wrong and whole and heard.is_name(right) and "的" not in right:      # “打开微信”“不对，是计算器”：要的就是另一个
        at = whole[1]
    if not at:
        return None
    if heard.plain(at) == heard.plain(right):
        return Fix("", at, right)
    return Fix(task.replace(at, right, 1), at, right)


# ---------------------------------------------------------------- 候选

def near(name: str, names: Iterable[str], table: Mapping[str, str], limit: int = 3) -> List[str]:
    """眼前像他说的那个的，最像的在前。"""
    want, out = heard.plain(name), {}
    if len(want) < 2:
        return []
    for n in names:
        shown = re.split(r"\s[-–—|·]\s", str(n or "").strip())[0].strip()
        have = heard.plain(shown)
        if not 2 <= len(have) <= 40:
            continue
        score = heard.alike(name, shown, table)
        common = max((k for k in range(len(want), 1, -1) if any(want[i:i + k] in have for i in range(len(want) - k + 1))), default=0)
        score = max(score, 0.45 + 0.5 * common / len(want) if common else 0.0)
        if score >= 0.6 and score > out.get(have, (0.0, ""))[0]:
            out[have] = (score, shown[:24])
    return [s for _, s in sorted(out.values(), key=lambda x: -x[0])[:limit]]


def which(options: Sequence[str]) -> str:
    """把候选写成一句问话。"""
    if len(options) == 1:
        return f"是「{options[0]}」吗？"
    return "是" + "，".join(f"「{o}」" for o in options[:-1]) + f"，还是「{options[-1]}」？"


_NUM = {"一": 0, "1": 0, "二": 1, "两": 1, "2": 1, "三": 2, "3": 2}
_YES = re.compile(r"(?:对|是|嗯+|好|行|可以|没错|就是|就(?:它|这个|他|她))[的啊呀吧了它，,\s]*(?:就是(?:它|这个))?")
_NO = re.compile(r"(?:都)?(?:不是|不对|不要|错了|没有|不)(?:它|这个|这几个|的)?[啊呀了，,\s]*")


def is_no(text: str) -> bool:
    return bool(_NO.fullmatch(re.sub(_END + "$", "", str(text or "").strip())))


def pick(options: Sequence[str], text: str, table: Mapping[str, str]) -> Optional[str]:
    """他答的是哪一个。返回那个候选；"" = 都不是；None = 他说的是另一件事。"""
    s = re.sub(_END + "$", "", str(text or "").strip())
    if not s or len(s) > 30:
        return None
    if _NO.fullmatch(s):
        return ""
    if len(options) == 1 and _YES.fullmatch(s):
        return options[0]
    m = re.fullmatch(r"(?:是|就|要|选)?(?:第)?([一二两三123])(?:个|号)?(?:吧|的)?", s)
    if m:
        i = _NUM[m[1]]
        return options[i] if i < len(options) else None
    if re.fullmatch(r"(?:是|就|要)?(?:前面|上面)(?:的|那个|一个)*", s):
        return options[0]
    if re.fullmatch(r"(?:是|就|要)?(?:后面|最后|下面)(?:的|那个|一个)*", s):
        return options[-1]
    s = re.sub(r"^(?:是|就是|要|选|就|打开|点开?)(?=.{2})|(?:吧|啊|呀|的|那个)$", "", s)
    hits = [o for o in options if heard.plain(s) and heard.plain(s) in heard.plain(o)] or [o for o in options if heard.pair(s, o, table)]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- 收尾

_YOURS = re.compile(r"登录|登一下|验证码|密码|扫码|得你(?:来|点头|自己)|你(?:来|先|自己)(?:点|登|弄|确认|输|填|打开)|轮到你|需要你|要你(?:来|点|自己)|权限|你点一下|看一眼再发")
_BAD = re.compile(r"没(?:弄成|做成|成功|找到|看到|打开|点开|发出去|切过(?:去|来)|存上|反应|听准|太明白|关上|接上|没能|能|拿到|写进去)|找不到|打不开|失败|出了点问题|看不到屏幕|哪儿不对")
_SMALL = ("wait", "move", "think", "look", "say", "done")


def did(report) -> list:
    return [r for r in (getattr(report, "results", None) or []) if getattr(r, "status", "") == "executed"
            and getattr(getattr(r, "command", None), "is_write", False) and getattr(r.command, "verb", "") not in _SMALL]


def judge(reply: str, acted: bool, stopped: bool = False) -> str:
    """这件事收在哪一种；没动手、只是在聊的返回空串。"""
    s = str(reply or "").strip()
    if stopped:
        return STOPPED
    if re.search(r"[？?]\s*$", s):
        return ASK
    if _BAD.search(s):
        return PART if acted else FAILED
    if _YOURS.search(s):
        return YOURS
    return DONE if acted else ""
