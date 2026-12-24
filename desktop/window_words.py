"""“把当前窗口最小化”“关掉记事本”这类只管收放窗口的话，听懂就直接做，不用截图问大模型（那样要 4~9 秒）。

这里只管听懂；拿不准一律返回 None，交给后面的流程。“不要关掉”“关掉这个网页”“把声音关掉”都不归这里管。
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

HERE = ""        # 名字为空 = 最前面那个窗口
_OPS = (("go", r"(?:放|调|提|弄|拿|挪|移|切|显示|置)(?:到|在)?(?:屏幕)?(?:的)?(?:最)?(?:前面?|上面|前边|顶上|顶层?)(?:来)?(?:给我)?(?:看看?)?|置前|置顶"),
        ("minimize", r"最小化|缩到最小|收起来|收下去"), ("maximize", r"最大化|放到最大|铺满(?:整个)?(?:屏幕)?"),
        ("left", r"(?:放|挪|移动?|摆|拖|贴|靠)(?:到|在|去)?(?:屏幕)?(?:的)?最?左(?:半?[边侧屏]|半边)?(?:去)?"),
        ("right", r"(?:放|挪|移动?|摆|拖|贴|靠)(?:到|在|去)?(?:屏幕)?(?:的)?最?右(?:半?[边侧屏]|半边)?(?:去)?"),
        ("restore", r"还原|恢复(?:原来的?)?(?:大小|原样)?"), ("close", r"关闭|关掉|关上|关了"))
_LEAD = re.compile(r"^(?:(?:请|麻烦|你|帮我|帮忙|给我|那就?|嗯|好的?|来)[，,\s]*)+")
_TAIL = re.compile(r"(?:一下|掉|吧|呗|啊|呀|啦|了|谢谢)+$")
_THIS = re.compile(r"^(?:(?:当前|现在|眼前|最前面|这个|这|此|该|它|我)(?:的|个)?)+")
_KIND = re.compile(r"(?:的)?(?:这个|那个)?(?:窗口|软件|程序|应用|界面)$")
_NOT_MINE = re.compile(r"[别不没勿吗？?]|标签|网页|页面|文档|文件|弹窗|广告|字幕|声音|音乐|视频|所有|全部|其他|别的|两个|都|和|悬浮窗|仓颉|cangjie", re.I)


def _one(s: str) -> Optional[Tuple[str, str]]:
    s = _LEAD.sub("", s.strip())
    if not s or len(s) > 24 or _NOT_MINE.search(s):
        return None
    for op, words in _OPS:
        m = re.fullmatch(rf"(?:把|将)?(.*?)(?:给我)?(?:{words})(?:一下|掉|吧|呗|啊|呀|啦|了|谢谢)*", s) \
            or re.fullmatch(rf"(?:{words})(?:掉|了)?(.+)", s)
        if not m:
            continue
        said = _TAIL.sub("", m.group(1).strip()) if m.group(1) else ""
        kind = _KIND.search(said)
        name = _KIND.sub("", said).strip()
        bare = _THIS.sub("", name).strip()
        here = not bare
        if here and op == "go":
            return op, HERE         # “放到前面来”：说的是刚打开的那个
        if here and op in ("close", "restore", "left", "right") and not kind:
            return None         # 光说“关掉 / 恢复 / 放到左边”，不知道指的是不是窗口
        if here:
            return op, HERE
        return (op, bare) if len(bare) >= 2 else None
    return None


def parse(text: str) -> Optional[Tuple[str, str]]:
    """→ (minimize | maximize | left | right | restore | close, 窗口名；空串表示最前面的窗口)。同一句说了两遍也算一句。"""
    said = str(text or "").rsplit("当前用户要求：", 1)[-1]
    if re.search(r"[吗？?]", said):
        return None
    got = [_one(p) for p in re.split(r"[。.!！，,；;]+", said) if p.strip()]
    return got[0] if got and got[0] is not None and all(g == got[0] for g in got) else None
