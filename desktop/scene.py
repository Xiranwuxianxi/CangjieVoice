"""整个桌面的清单：打开着的全部窗口、浏览器里的全部标签页（包括被挡住、最小化、滚到看不见的）。

截图只有“当前显示出来的样子”，元素表只有最前面的窗口。用户说“打开左边浏览器的 Gemini”时，那一页可能在后面的窗口里、
可能滚出了标签栏；清单把它们都列给规划器，用 go W2 / go T5 直接切过去，不靠猜坐标。

后端实现 scene() / switch_tab(tab) / window_op(win, op)；没实现的平台 scene() 返回 None，其余流程不变。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Union

MAX_WINDOWS = 24
MAX_TABS = 80
_GROUP = re.compile(r"\s*-\s*属于(?:“(.*?)”|[^-]*?)群组")
_TAB_SUFFIX = re.compile(r"\s*-\s*(?:属于(?:[“\"].*?[”\"]|未命名)群组|内存(?:使用|用)量.*|memory usage.*|正在播放音频.*|闲置标签页.*)", re.S | re.I)


def tab_title(name: str) -> str:
    """标签名去掉“属于 XX 群组 / 内存用量”等浏览器附注，剩下的就是网页标题（用来核对切换是否成功）。"""
    return _TAB_SUFFIX.sub("", str(name or "")).strip()


@dataclass
class WindowInfo:
    id: int
    hwnd: int
    title: str
    process: str = ""
    minimized: bool = False
    foreground: bool = False

    @property
    def ref(self) -> str:
        return f"W{self.id}"

    @property
    def name(self) -> str:
        return self.title


@dataclass
class TabInfo:
    id: int
    hwnd: int
    raw: str                    # 无障碍接口给的原名（带群组、内存等附注）
    index: int = 0              # 在那个浏览器窗口里排第几
    selected: bool = False
    window: str = ""            # 所在窗口的编号，如 W2

    @property
    def ref(self) -> str:
        return f"T{self.id}"

    @property
    def name(self) -> str:
        return tab_title(self.raw)

    @property
    def group(self) -> str:
        m = _GROUP.search(self.raw)
        return (m.group(1) or "") if m else ""


@dataclass
class Scene:
    windows: List[WindowInfo] = field(default_factory=list)
    tabs: List[TabInfo] = field(default_factory=list)

    def get(self, ref: str) -> Optional[Union[WindowInfo, TabInfo]]:
        m = re.fullmatch(r"#?([WT])(\d+)", str(ref or "").strip().upper())
        if not m:
            return None
        items = self.windows if m.group(1) == "W" else self.tabs
        return next((x for x in items if x.id == int(m.group(2))), None)

    def drop_tab(self, tab: TabInfo) -> None:
        """这一页已经关掉：从清单里去掉，同一个窗口里排在它后面的往前挪一位。"""
        self.tabs = [t for t in self.tabs if t is not tab]
        for t in self.tabs:
            if t.hwnd == tab.hwnd and t.index > tab.index:
                t.index -= 1

    def names(self):
        """[(编号, 名字)]：给读音匹配用。"""
        return [(t.ref, t.name) for t in self.tabs] + [(w.ref, w.title) for w in self.windows]

    @staticmethod
    def _clean(s: str, n: int) -> str:
        return re.sub(r"\s+", " ", s).replace('"', "'")[:n]

    def windows_prompt(self) -> str:
        return "\n".join(
            f'{w.ref} "{self._clean(w.title, 60)}" {self._clean(w.process, 30)}'
            + (" [最前面]" if w.foreground else " [已最小化]" if w.minimized else "") for w in self.windows)

    def tabs_prompt(self) -> str:
        return "\n".join(f'{t.ref} "{self._clean(t.name, 60)}"' + (f" {t.window}" if t.window else "")
                         + (f" 群组:{self._clean(t.group, 16)}" if t.group else "") + (" [正显示]" if t.selected else "")
                         for t in self.tabs)
