"""“把当前窗口最小化”“关掉记事本”这类只管收放窗口的话，听懂就直接做，不用截图问大模型（那样要 4~9 秒）。

这里只管听懂；拿不准一律返回 None，交给后面的流程。“不要关掉”“关掉这个网页”“把声音关掉”都不归这里管。
"""
from __future__ import annotations

import importlib
import re
from typing import Optional, Tuple

HERE = ""        # 名字为空 = 最前面那个窗口
LAST = "刚打开的"        # “把它关了”“关掉刚才那个”：刚替他打开的那个
_LAST = re.compile(r"它|(?:我|你)?刚(?:才|刚)?(?:打开|开)?的?(?:那个|这个)?")
_TO = r"(?:放|挪|移动?|摆|拖|贴|靠)(?:到|在|去)?(?:屏幕)?(?:的)?"
_OPS = (("go", r"(?:放|调|提|弄|拿|挪|移|切|显示|置)(?:到|在)?(?:屏幕)?(?:的)?(?:最)?(?:前面?|上面|前边|顶上|顶层?)(?:来)?(?:给我)?(?:看看?)?|置前|置顶"),
        ("minimize", r"最小化|缩到最小|收起来|收下去|隐藏(?:起来)?|藏起来"), ("maximize", r"最大化|放到最大|铺满(?:整个)?(?:屏幕)?"),
        ("topleft", _TO + r"左上[角边]?"), ("topright", _TO + r"右上[角边]?"), ("bottomleft", _TO + r"左下[角边]?"), ("bottomright", _TO + r"右下[角边]?"),
        ("top", _TO + r"上半[边屏]"), ("bottom", _TO + r"下半[边屏]"), ("center", _TO + r"(?:正)?中间|居中"),
        ("screen", _TO + r"(?:另外?一?个|第?二个?|旁边的?|外接的?|别的)(?:屏幕|显示器)|换(?:一?个|到另一个)(?:屏幕|显示器)"),
        ("bigger", r"(?:给我)?(?:再)?(?:(?:调|变|弄|拉|放)大(?:一?点儿?|一?些)?|大(?:一?点儿?|一?些))"), ("smaller", r"(?:给我)?(?:再)?(?:(?:调|变|弄|拉|缩)小(?:一?点儿?|一?些)?|小(?:一?点儿?|一?些))"),
        ("unfull", r"(?:退出|取消)全屏"), ("fullscreen", r"(?:变成|进入)?全屏(?:显示)?"), ("quit", r"退出|退掉"),
        ("left", r"(?:放|挪|移动?|摆|拖|贴|靠)(?:到|在|去)?(?:屏幕)?(?:的)?最?左(?:半?[边侧屏]|半边)?(?:去)?"),
        ("right", r"(?:放|挪|移动?|摆|拖|贴|靠)(?:到|在|去)?(?:屏幕)?(?:的)?最?右(?:半?[边侧屏]|半边)?(?:去)?"),
        ("restore", r"还原|恢复(?:原来的?)?(?:大小|原样)?"), ("close", r"关闭|关掉|关上|关了|关一下"))
_LEAD = re.compile(r"^(?:(?:请|麻烦|你|帮我|帮忙|给我|那就?|嗯|好的?|来)[，,\s]*)+")
_FULLY = re.compile(r"\s*(?:彻底|完全|立刻|立即|马上|赶紧|直接)地?(?:给我)?(?=退出|退掉|关)")      # “把 X 彻底退出”：名字是 X，不是“X 彻底”
_TAIL = re.compile(r"(?:一下|掉|吧|呗|啊|呀|啦|了|谢谢)+$")
_THIS = re.compile(r"^(?:(?:当前|现在|眼前|最前面|这个|这|此|该|它|我)(?:的|个)?)+")
_KIND = re.compile(r"(?:的)?(?:这个|那个)?(?:窗口|软件|程序|应用|界面)$")
_NOT_MINE = re.compile(r"[别不没勿吗？?]|标签|网页|页面|文档|文件|弹窗|广告|字幕|声音|音乐|视频|所有|全部|其他|别的|两个|都|和|悬浮窗|仓颉|cangjie", re.I)


def _its_name(s: str) -> bool:
    """“把小鱼关掉”：小鱼是它自己的名字，跟“仓颉”一样，不是哪个窗口。"""
    try:
        name = importlib.import_module("callname").current()
    except ImportError:
        return False
    return bool(name) and name in s


def _one(s: str) -> Optional[Tuple[str, str]]:
    s = _FULLY.sub("", _LEAD.sub("", s.strip()))
    if not s or len(s) > 24 or _NOT_MINE.search(s) or _its_name(s):
        return None
    for op, words in _OPS:
        m = re.fullmatch(rf"(?:把|将)?(.*?)(?:给我)?(?:{words})(?:一下|掉|吧|呗|啊|呀|啦|了|谢谢)*", s) \
            or re.fullmatch(rf"(?:{words})(?:掉|了)?(.+)", s)
        if not m:
            continue
        said = _TAIL.sub("", re.sub(r"^一下(?=.{2})", "", m.group(1).strip())) if m.group(1) else ""
        kind = _KIND.search(said)
        name = _KIND.sub("", said).strip()
        if op == "close" and kind and re.search(r"软件|程序|应用", kind.group()):
            op = "quit"         # “关掉这个软件”：是整个软件不要了。Mac 上只关窗口，它还在程序坞里开着
        if re.fullmatch(r"那个(?:窗口|软件|程序|应用|界面)", said) and op in ("close", "quit"):
            return op, LAST         # “关掉那个窗口”：不一定是最前面这个
        if op in ("quit", "close") and re.fullmatch(r"(?:视频|线上|网络|这个|当前)?(?:会议|通话|群聊?|直播间?|房间|账号|登录|游戏房间)", name):
            return None         # “退出会议”是离开这场会，不是把开会的软件关掉
        if name and _LAST.fullmatch(name) and op not in ("minimize", "maximize", "go"):
            return op, LAST
        bare = re.sub(r"^那个(?=.{2})", "", _THIS.sub("", name)).strip()
        here = not bare
        if here and op == "go":
            return op, HERE         # “放到前面来”：说的是刚打开的那个
        if here and op not in ("minimize", "maximize") and not kind:
            return None         # 光说“关掉 / 恢复 / 放到左边”，不知道指的是不是窗口
        if here:
            return op, HERE
        return (op, bare) if len(bare) >= 2 else None
    return None


def _said(text: str) -> str:
    return str(text or "").rsplit("当前用户要求：", 1)[-1].strip()


OTHERS = re.compile(r"(?:请|帮我|给我)?(?:把)?(?:其他|别的|其它|剩下)的?(?:所有)?窗口(?:都|全都?|全部)?(?:给我)?(?:收起来|最小化|隐藏(?:起来)?|藏起来|收了)(?:吧|了)?|只留(?:下)?(?:这个|当前|眼前的?)(?:这个)?窗口(?:就行|就好|吧)?")
SPLIT = re.compile(r"(?:请|帮我|给我)?(?:左右)?分(?:个|一下)?屏(?:一下|显示|吧)?|(?:把)?(?:这)?两个窗口(?:给我)?(?:并排|左右)(?:放|摆|排|显示)?(?:好|一下)?")


BACK = re.compile(r"(?:请|帮我|给我)?(?:把)?(?:(?:刚才|刚刚?)(?:收起来|收|藏|最小化|隐藏)(?:的|了的)?|其他|别的|其它|那些|刚才)的?(?:那些|几个|所有)?窗口(?:都|全都?|全部)*(?:给我)?"
                  r"(?:放回来|放回去|放出来|弄回来|打开|展开|恢复|还原|显示出来|弹出来|拿出来|调出来)(?:吧|了|一下)?|(?:窗口)?(?:都|全都?|全部)(?:给我)?(?:放回来|放出来|弄回来)(?:吧)?|(?:恢复|还原)(?:所有|全部|其他|刚才的?)窗口")


# 刚收起、切换了窗口，说一声就回去（runner.run）
UNDO = re.compile(r"(?:不对|错了|不是|哎|诶|[，,\s])*(?:撤回|撤销|还原|恢复)(?:一?下|刚才的|刚才那步|回去|回来|吧|了)*|(?:不对|错了|不是|哎|诶|[，,\s])*(?:给我|把?它|再|都)*(?:弄|放|换|切|搞|调|变)回(?:来|去)(?:吧|了)?")


TO_ANOTHER = re.compile(r"(?:请|帮我|给我|麻烦|现在)*(?:切|换|打开|开一?[下个]|回到|去|看看|把)")


def undo(text: str) -> bool:
    return UNDO.fullmatch(re.sub(r"[\s。.!！]+$", "", _said(text))) is not None


def back_again(text: str) -> bool:
    """“把刚才收起来的窗口都放回来”。"""
    return BACK.fullmatch(re.sub(r"[\s。.!！]+$", "", _said(text))) is not None


def only_here(text: str) -> bool:
    """“把其他窗口都收起来”。"""
    return OTHERS.fullmatch(re.sub(r"[\s。.!！]+$", "", _said(text))) is not None


def pair(text: str) -> Optional[Tuple[str, str]]:
    """“把浏览器放左边，文档放右边”“左右分屏” → (左边的, 右边的)；光说分屏时两个都是空串。"""
    s = re.sub(r"[\s。.!！]+$", "", _said(text))
    if SPLIT.fullmatch(s):
        return HERE, HERE
    put, half = r"(?:给我)?(?:放|摆|挪|移)(?:到|在)?(?:屏幕)?(?:的)?", r"(?:半?[边侧])"
    m = re.fullmatch(rf"(?:请|帮我|给我)?(?:把)?(?P<a>.{{2,10}}?){put}(?P<x>左|右){half}(?:，|,|\s|然后|再)*(?:把)?(?P<b>.{{2,10}}?){put}(?P<y>左|右){half}(?:吧|去)?", s)
    if not m or m["x"] == m["y"]:
        return None
    a, b = (_KIND.sub("", m[k]).strip() for k in "ab")
    return (a, b) if m["x"] == "左" else (b, a)


MANY = 99
_SHUT = re.compile(r"关(?!于|注|系|键|心|联|节|卡|怀|机|灯|门|火)|(?<![交分刀开])叉(?!车|子|路|口|开)|退(?!款|货|订|票|后|回|休|群)|合上|(?:删|清|去|弄|收)掉|[删清]了|清[理空场]|不要(?:了|$)|不看了|(?<![A-Za-z])(?:close|quit|exit)(?![A-Za-z])", re.I)
_DONT_SHUT = re.compile(r"(?:别(?![的人])|甭|不要|不用|不想|不许|先不|没让|没叫|不是(?:让|叫|要)?)(?!了)[^，,。]{0,8}?(?=关|叉|退|删|清)")
# “我都说了把这页关掉”“都几点了”：这个“都”说的不是要关几个
_ALL_NOT = re.compile(r"都(?:说|讲|跟你|告诉|几点|什么时候|不|没|已经|快|怪|听|看|用完|弄完)|第\s*[一二两三四五六七八九十\d]+|一[个页张]?都")
_ALL = re.compile(r"都|全(?!屏)|所有|一切|通通|统统|几[个页张]|一直(?!在|有|没|不|卡|响|弹|是)|不停|挨[个着]|逐个|一个个|一个一个|一个不留|每[一个页张]|其[他它余]|别的|剩|另外|除了|只留|只剩|留一|这些|那些|哪些|一堆|一起|一块儿?|一并|接着关|连着|多余|多出来|重复|一样的|没用的|不用的|清理|清空|清一|干净|光光|关光|两边|(?:[两二俩三仨四五六七八九十]|\d+)\s*(?:[个页张次下]|标签|窗口)|俩|仨|\b(?:all|every|both|other|others|these|those|tabs|windows)\b", re.I)
_WHICH = re.compile(r"(?:这|那|当前|现在|眼前|最前面|它|刚才|刚刚?|打开|的|一|个|页|张|窗口|标签页?|网页|页面|浏览器|软件|程序|把|给我|帮我|请|你|我|先|就|再|直接|然后|一下|吧|了|掉|啊|呀|嘛|呢|嗯|呃|那个|\s)+")


def shuts(text: str) -> bool:
    """话里有没有说要关掉什么。"""
    return any(_SHUT.search(p) and not _DONT_SHUT.search(p) for p in re.split(r"[，,。；;：！!？?\n]+", str(text or "")))


def how_many(text: str) -> int:
    """他这句话要关掉几个窗口、标签页：没说“都、全部、几个、一直”就是一个；点了几个名字算几个（“关掉微信和 QQ”）。说不清是几个返回 MANY。"""
    names, here, before = [], 0, ""
    for part in re.split(r"[，,。；;：！!？?\n]+|然后|接着(?!关)|(?<=[掉闭了上])再(?=把|关)", str(text or "")):
        if not _SHUT.search(part) or _DONT_SHUT.search(part):
            before = part
            continue
        name = re.sub(r"\s+", "", _SHUT.sub("", part))
        this = not name or _WHICH.fullmatch(name) is not None      # 说的就是眼前这个
        if _ALL.search(_ALL_NOT.sub("", part)) or this and (_ALL.search(_ALL_NOT.sub("", before)) or re.search(r"还有.|、.", before)):      # “这三个标签页，帮我关了”
            return MANY
        if this:      # 断断续续说了两遍还是它，“那个也关了”才是另一个
            here = here + 1 if "也" in part else max(here, 1)
        else:
            names += [x for x in re.split(r"(?<=.)(?:和|跟|还有|以及|加上|、)(?=.)", name) if x not in names]
        before = part
    return max(1, here + len(names)) if here or names or not _ALL.search(_ALL_NOT.sub("", str(text or ""))) else MANY


Box = Tuple[float, float, float, float]


def box(op: str, area: Box, now: Box) -> Optional[Box]:
    """摆到哪：area 是屏幕能用的范围，now 是窗口现在的样子（左, 上, 宽, 高）。"""
    x, y, w, h = area
    halves = {"left": (0, 0, 1, 2), "right": (1, 0, 1, 2), "top": (0, 0, 2, 1), "bottom": (0, 1, 2, 1),
              "topleft": (0, 0, 1, 1), "topright": (1, 0, 1, 1), "bottomleft": (0, 1, 1, 1), "bottomright": (1, 1, 1, 1), "maximize": (0, 0, 2, 2)}
    if op in halves:
        i, j, a, b = halves[op]
        return x + w / 2 * i, y + h / 2 * j, w / 2 * a, h / 2 * b
    if op not in ("center", "bigger", "smaller", "screen"):
        return None
    k = {"bigger": 1.2, "smaller": 0.82}.get(op, 1.0)
    nw, nh = min(w, max(360, now[2] * k)), min(h, max(240, now[3] * k))
    cx, cy = (x + w / 2, y + h / 2) if op in ("center", "screen") else (now[0] + now[2] / 2, now[1] + now[3] / 2)
    return min(max(cx - nw / 2, x), x + w - nw), min(max(cy - nh / 2, y), y + h - nh), nw, nh


def landed(op: str, want: Box, old: Box, got: Optional[Box], dx: float = 12, dy: float = 12) -> bool:
    """真摆成了没有。有的软件大小是定死的，或者有最小宽度：放到哪边，位置对了就算；要变大变小的，一点没变就是没成。"""
    if got is None or abs(got[0] - want[0]) > dx or abs(got[1] - want[1]) > dy:
        return False
    return all(abs(p - q) <= 24 for p, q in zip(got[2:], want[2:])) or op not in ("bigger", "smaller", "maximize") or any(abs(p - q) > 4 for p, q in zip(got[2:], old[2:]))


def parse(text: str) -> Optional[Tuple[str, str]]:
    """→ (minimize | maximize | left | right | restore | close | center | topleft…, 窗口名；空串表示最前面的窗口)。同一句说了两遍也算一句。"""
    said = _said(text)
    if re.search(r"[吗？?]", said):
        return None
    got = [_one(p) for p in re.split(r"[。.!！，,；;]+", said) if p.strip()]
    return got[0] if got and got[0] is not None and all(g == got[0] for g in got) else None
