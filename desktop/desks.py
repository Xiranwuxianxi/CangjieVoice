"""“滑到左边的桌面”“第二个桌面”“三指左滑”：听懂要去哪个桌面（虚拟桌面、调度中心里的那些）就直接切，切完核对真的换了没有。

只管听懂，拿不准返回 None。怎么切、有几个桌面由后端的 desks() 告诉：能数的数着切，数不了的按一次键算一次。
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

from . import spoken

_LEAD = r"(?:请|麻烦|你|帮我|给我|我(?:想|要)|那|就|再|继续|接着|把(?:它|屏幕|画面)?|[，,\s])*"
_GO = r"(?:三指|三个手指|四指)?(?:切换?|换|滑动?|划|去|到|回|跳|翻|移动?|转|挪|拉|看看?|打开)?(?:一下)?(?:到|回|去|过去|至)?(?:我的?)?"
_ONE = r"(?:的)?(?:那|这)?(?:边|面|侧)?(?:的)?(?:那|这)?(?:一)?(?:个|张|块)?(?:的)?"
_DESK = r"[床窗张装庄]?(?:(?:虚拟|工作)?(?:桌面|卓面)|工作区|(?:虚拟|工作)空间)"       # “桌面”前面常多听出一个字。“桌布”是壁纸，光说“空间”多半是硬盘或 QQ 空间
_END = r"(?:上)?(?:去|来|那(?:里|儿|边)|看看|看一下|一下|吧|啊|呀|呗|了|好吗|[。.!！?？，,\s])*"
_L, _R = r"(?:最)?左(?!右)", r"(?:最)?右"
_SIDE = (("left", rf"(?:{_L}|上一?|前一|前面)"), ("right", rf"(?:{_R}|下一?|后一|后面|隔壁|旁边)"))
_NUM = r"([一二两三四五六七八九十]|\d{1,2})"
_AGAIN = re.compile(rf"{_LEAD}(?:再来一[次个下]|还要|再[切滑划换](?:一[次个下])?|(?:再|继续|接着)(?:(?:往|向)?(左|右)(?:边|面)?)(?:一[次个下])?|(?:再)?(?:往|向)(左|右)(?:边|面)?(?:一个|切|滑|划)(?:一下)?|(?:再)?(左|右)边?(?:那|一)个){_END}")
_BACK = re.compile(rf"{_LEAD}(?:切|滑|划|换|回|退)(?:回|到)?(?:来|去)(?:原来的?|刚才的?)?{_END}")


def goes_back(text: str) -> bool:
    """“切回来”“滑回去”：只说了回去，没说回哪。“退回去”“换回来”多半是在说网页、说改字，不算。"""
    s = str(text or "").rsplit("当前用户要求：", 1)[-1].strip().lower()
    return re.search(r"[切滑划]", s) is not None and _BACK.fullmatch(s) is not None


def parse(text: str, lately: bool = False) -> Optional[Tuple[str, int]]:
    """→ ("left"/"right", 几个) / ("to", 第几个，-1 是最后一个) / ("back", 0) / ("other", 0) / ("overview", 0) / ("windows", 0)。
    lately：刚切过桌面，“再往左”“切回来”说的就是桌面。"""
    s = str(text or "").rsplit("当前用户要求：", 1)[-1].strip().lower()
    if not s or len(s) > 24 or re.search(r"别(?!的)|[不没]|怎么|为什么|文件|图标|壁纸|新建|新开|关|删|共享|远程|截", s):
        return None
    m = re.fullmatch(rf"{_LEAD}(?:用)?(?:三|四|3|4)(?:根|个)?(?:手)?指(?:头)?(?:一起)?(?:往|向|朝)?(左|右|上|下)(?:边|面)?(?:滑动?|划|扫|推)?{_END}|{_LEAD}(?:用)?(?:三|四|3|4)(?:根|个)?(?:手)?指(?:头)?(?:一起)?(?:滑动?|划)(?:往|向|到)?(左|右|上|下)(?:边|面)?{_END}", s)
    if m:      # 说的是手势：手指往左划，画面跟着往左走，来的是右边那个
        return {"左": ("right", 1), "右": ("left", 1), "上": ("overview", 0), "下": ("windows", 0)}[m.group(1) or m.group(2)]
    if re.fullmatch(rf"{_LEAD}{_GO}(?:最左|第一个?|头一个?){_ONE}{_DESK}{_END}", s):
        return "to", 1
    if re.fullmatch(rf"{_LEAD}{_GO}(?:最右|最后){_ONE}{_DESK}{_END}", s):
        return "to", -1
    m = re.fullmatch(rf"{_LEAD}{_GO}(?:第{_NUM}{_ONE}{_DESK}|{_NUM}号?{_DESK}|{_DESK}{_NUM}){_END}", s)
    if m:
        n = int(spoken.number(next(g for g in m.groups() if g)) or 0)
        return ("to", n) if 0 < n <= 20 else None
    for way, words in _SIDE:
        many = rf"(?:(?:往|向|朝){words}(?:边|面)?)(?:切换?|换|滑动?|划|移动?|翻|跳|挪|走)?(?:动)?(?:过去)?{_NUM}?(?:个|下)?{_DESK}"
        m = re.fullmatch(rf"{_LEAD}{many}{_END}", s)
        if m:
            return way, int(spoken.number(m.group(1)) or 1) if m.group(1) else 1
        if re.fullmatch(rf"{_LEAD}{_GO}{words}{_ONE}{_DESK}{_END}|{_LEAD}{_DESK}(?:往|向){words}(?:边|面)?(?:切|滑|划|移|换)?(?:一个|一下)?{_END}", s):
            return way, 1
    if re.fullmatch(rf"{_LEAD}(?:回|切回?|换回?|滑回?|退回?)(?:到)?(?:刚刚?才?|原来|之前|原先){_ONE}{_DESK}{_END}", s):
        return "back", 0
    if re.fullmatch(rf"{_LEAD}(?:切换?|换|滑动?|划)(?:一下)?(?:到)?桌面{_END}", s) and "到" in s:      # “切到桌面”：要看的是桌面本身，不是旁边那个
        return None
    if re.fullmatch(rf"{_LEAD}(?:切换?|换|滑动?|划)(?:一下)?(?:到)?(?:一?个|别的|另外?一?个|其他)?{_DESK}{_END}|{_LEAD}(?:另外?一?个|别的|其他){_ONE}{_DESK}{_END}", s):
        return "other", 0
    if lately:
        if m := _AGAIN.fullmatch(s):
            side = next((g for g in m.groups() if g), "")
            return {"左": ("left", 1), "右": ("right", 1)}.get(side, ("again", 0))
        if _BACK.fullmatch(s):
            return "back", 0
    return None
