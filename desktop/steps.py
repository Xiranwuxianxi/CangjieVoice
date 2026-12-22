"""把做过的一步写成一两个词，给悬浮窗展示“做到哪了”。只描述动作，不带用户要打的字。"""
from __future__ import annotations

import re

from .protocol import ActionCommand

LOOK = "看屏幕"
_WINDOW = {"go": "切到", "close": "关掉", "minimize": "收起", "maximize": "放大", "restore": "恢复", "left": "靠左放", "right": "靠右放"}
_WAY = {"up": "往上翻", "down": "往下翻", "left": "往左翻", "right": "往右翻"}


def _name(text: str, limit: int = 10) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip(" \"'“”「」")
    return s if len(s) <= limit else s[:limit - 1] + "…"


def words(cmd: ActionCommand) -> str:
    """认不出或不值得说的返回空串。"""
    v, name = cmd.verb, _name(cmd.label)
    if v in ("click", "double"):
        return f"点「{name}」" if name else "点一下"
    if v == "pick":
        return f"选「{name or _name(cmd.text)}」"
    if v == "type":
        return "打字"
    if v == "press":
        return "按 " + "+".join(cmd.keys)[:16] if cmd.keys else ""
    if v == "scroll":
        return _WAY.get(cmd.direction or "down", "翻页")
    if v == "open":
        return "打开网页" if re.match(r"https?:|www\.", str(cmd.text or "")) else f"打开{_name(cmd.text)}"
    if v in _WINDOW:
        return _WINDOW[v] + (name or "窗口")
    return {"office": "改文档", "drag": "拖动", "find": "在硬盘里找"}.get(v, "")
