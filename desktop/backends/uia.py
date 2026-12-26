"""Windows UI Automation（IUIAutomation）元素发现：纯 ctypes 调 COM，不依赖 comtypes/pywinauto。

用途：Chrome / Edge / Electron / WinUI 等自绘界面没有 Win32 子控件句柄，EnumChildWindows 返回空；
此时用 UIA 一次 FindAllBuildCache（单次跨进程调用 + 属性缓存）取前台窗口里屏幕上可见的可交互控件，
补齐元素表，让模型可以直接 click #N。

- 采 Button / CheckBox / ComboBox / Edit / Hyperlink / ListItem / MenuItem / TabItem / RadioButton，最多 120 个；
  有名称的 Image（图标按钮）按 button 补充，网页里短名称的 Text（如 <span>上传图文</span>）按 label 作为补充候选，
  只填剩余名额，绝不挤占标准交互控件
- Name 为空时用 HelpText（网页输入框 placeholder 常放这里）补齐名称
- 过滤超大容器（宽 > 屏幕 90% 且高 > 屏幕 70%，输入框除外），避免点到页面正中间空地
- IsPassword 或名称像密码的输入框标为 sensitive：不进模型可见的元素表，只保留区域给 SafetyGate 判定
- 在专用后台线程（MTA）里查询，调用方最多等 timeout（默认 350ms，AV_UIA_TIMEOUT_MS 可覆盖）；超时、UIA 不可用、任何异常一律返回 None，
  调用方静默回退空表，绝不阻塞或抛错
- records_to_elements() 是纯函数，可在任何系统上离线测试

vtable 下标按 Windows SDK 10.0.26100 的 UIAutomationClient.h 核对。
"""
from __future__ import annotations

import ctypes
import dataclasses
import queue
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from .. import labels
from ..protocol import UIElement
from .wincom import GUID, HRESULT_T, VARIANT, VP, VT_BOOL, check, failed, release, variant_bool, variant_i4, vcall

IS_WINDOWS = sys.platform == "win32"
DEFAULT_TIMEOUT = 0.35   # 实测 Claude 窗口 ~126ms、复杂网页 150–400ms；80ms 会把整张表丢空
MAX_ELEMENTS = 120
TAB_EXTRA = 60           # 标签页最多另占这么多个名额
MAX_SCAN = 1200          # FindAll / 子树缓存最多读这么多个（Chrome 大页面可能上千）
MAX_SENSITIVE = 20

CONTROL_ROLES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit",
    50005: "link", 50007: "listitem", 50011: "menuitem", 50019: "tab",
    50013: "radio", 50016: "edit",   # Spinner：网页里填数字的框；窄窄的上下小箭头也叫这个，按宽窄分开
    50006: "button",   # Image：只保留有名称、面积合理的（图标按钮），无名装饰图丢弃
    50020: "label",    # Text：只把短名称的作为补充候选（不用 "text"：全局 INPUT_ROLES 里 text 代表输入框）
}
UIA_IMAGE_TYPE = 50006
PICKED_TYPES = frozenset({50007, 50019, 50024, 50029})      # 列表项、标签、树上的一项、表格里的一项
UIA_TEXT_TYPE, UIA_SPIN_TYPE, UIA_GROUP_TYPE = 50020, 50016, 50026
FIELD_TYPES = frozenset({50002, 50003, 50004, 50013, 50016})      # 能填、能勾的：留着它本身，写完直接问它里面是什么
SUPPLEMENT_TYPES = frozenset({UIA_IMAGE_TYPE, UIA_TEXT_TYPE})
INTERACTIVE_ROLES = frozenset({"button", "checkbox", "combobox", "edit", "link", "listitem", "menuitem", "tab",
                               "radio"})
TEXT_NAME_MAX = 40
SUPPLEMENT_MAX_AREA = 0.12     # 补充候选（图片/文本）面积不超过屏幕的 12%
SUPPLEMENT_MIN_SIDE = 4        # 也不能小到点不中
BIG_CONTAINER_W, BIG_CONTAINER_H = 0.90, 0.70
UIA_BoundingRectanglePropertyId = 30001
UIA_ControlTypePropertyId = 30003
UIA_NamePropertyId = 30005
UIA_IsEnabledPropertyId = 30010
UIA_HelpTextPropertyId = 30013
UIA_ClassNamePropertyId = 30012
UIA_IsPasswordPropertyId = 30019
TYPED = frozenset({50003, 50004, 50016})
UIA_ValueValuePropertyId, UIA_ToggleStatePropertyId = 30045, 30086
UIA_SelectionItemIsSelectedPropertyId = 30079
UIA_IsOffscreenPropertyId = 30022
TreeScope_Descendants = 4
TreeScope_Subtree = 7
AutomationElementMode_None = 0

CLSID_CUIAutomation = "FF48DBA4-60EF-4201-AA87-54103EEF594E"
IID_IUIAutomation = "30CBE57D-D9D0-452A-AB13-7AC5AC4825EE"

# UIA 后台免键鼠控制 Pattern（无需移动鼠标、无需抢焦点，直接通过 COM 调用目标控件）
UIA_InvokePatternId = 10000
UIA_ValuePatternId = 10002
UIA_SelectionItemPatternId = 10010
UIA_TogglePatternId = 10015
IID_IUIAutomationInvokePattern = "FB377FBE-8EA6-46D5-9C73-6499642D3059"
IID_IUIAutomationValuePattern = "A94CD8B1-0844-4CD6-9D2D-640537AB39E9"
IID_IUIAutomationSelectionItemPattern = "A8EFA66A-0FDA-421A-9194-38021F3578EA"
UIA_SelectionPatternId, IID_IUIAutomationSelectionPattern = 10001, "5ED5202E-B2AC-47A6-B638-4B0BF140D78E"
IID_IUIAutomationTogglePattern = "94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70"

# 浏览器自己的标签页（Chrome/Edge: Tab、EdgeTab，Tabbit: TabView，Firefox: tabbrowser-tab）；网页里的页签类名五花八门，不匹配
BROWSER_TAB_CLASS = re.compile(r"^(?:[A-Z]\w*)?Tab(?:View)?$|tabbrowser-tab")
_SENSITIVE_NAME = re.compile(r"密码|口令|支付密码|验证码|password|passcode|passwd|\bpin\b|cvv|cvc|security code", re.I)


@dataclass
class UIARecord:
    control_type: int
    name: str
    rect: Tuple[int, int, int, int]   # left, top, right, bottom（物理像素）
    enabled: bool = True
    password: bool = False
    offscreen: bool = False
    help_text: str = ""
    label: str = ""                   # 软件自己连好的名字（LabeledBy），名字空着才问


def _clean_name(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _contains(outer: Tuple[int, int, int, int], inner: Tuple[int, int, int, int], slack: int = 2) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return (ix >= ox - slack and iy >= oy - slack and ix + iw <= ox + ow + slack and iy + ih <= oy + oh + slack)


def _iou(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> float:
    ix = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    iy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    inter = ix * iy
    return inter / float(a[2] * a[3] + b[2] * b[3] - inter)


WRAPPER_IOU = 0.8


def _drop_wrapper_items(items: list) -> list:
    """列表项和它里面的按钮/链接几乎同一块区域时（ChatGPT 侧栏、GitHub 页签、网页列表常见），只留里面那个可点控件：
    同一位置两个编号会让截图标注重叠、模型二选一，还白占元素表名额（实测把竖排标签页挤出了 120 个上限）。"""
    inner = [b for role, _n, b, _e in items if role not in ("listitem", "label")]
    if not inner:
        return items
    return [it for it in items
            if not (it[0] == "listitem" and any(_iou(it[2], b) >= WRAPPER_IOU for b in inner))]


GHOST_OVERLAP = 0.5


def _drop_ghost_tabs(items: list) -> list:
    """标签页不会嵌套，两个 tab 大面积重叠（≥ 较小者的一半）时只可能有一个真在屏幕上。
    实测：浏览器折叠分组里的 7 个标签页 UIA 不标 offscreen，坐标正好压在后面可见的标签页上，点它会点到别的标签。
    没有命中测试可用（Chromium 标签栏按点只返回整个面板），按绘制顺序：文档里靠后的画在上面，保留靠后的。"""
    tabs = [i for i, it in enumerate(items) if it[0] == "tab"]
    ghost = set()
    for a_pos, i in enumerate(tabs):
        bi = items[i][2]
        for j in tabs[a_pos + 1:]:
            bj = items[j][2]
            ix = min(bi[0] + bi[2], bj[0] + bj[2]) - max(bi[0], bj[0])
            iy = min(bi[1] + bi[3], bj[1] + bj[3]) - max(bi[1], bj[1])
            if ix > 0 and iy > 0 and ix * iy >= GHOST_OVERLAP * min(bi[2] * bi[3], bj[2] * bj[3]):
                ghost.add(i)
                break
    return [it for k, it in enumerate(items) if k not in ghost] if ghost else items


def records_to_elements(records: Iterable[UIARecord], limit: int = MAX_ELEMENTS, popup: bool = False,
                        screen: Optional[Tuple[int, int]] = None) -> List[UIElement]:
    """UIA 原始记录 → UIElement 列表（编号从 1 起）。

    过滤：不认识的控件类型、屏幕外、零面积、完全落在屏幕外、重复（同角色同区域）、超大容器（输入框除外）。
    Name 为空时用 HelpText 补齐。Image 只保留有名称且面积合理的（当 button）；Text 只保留 1..40 字、可用、
    面积合理、不落在已有交互控件里的（当 label），二者都只填标准交互控件剩下的名额。
    超过 limit 时优先丢掉没有名称的非输入控件。敏感输入框单独保留（最多 MAX_SENSITIVE 个），不占 limit。
    """
    normal: List[Tuple[str, str, Tuple[int, int, int, int], bool]] = []
    extra: List[Tuple[str, str, Tuple[int, int, int, int], bool]] = []
    sensitive: List[Tuple[str, str, Tuple[int, int, int, int], bool]] = []
    seen = set()
    texts, frames, hints = [], [], {}
    for r in records:
        ctype = int(r.control_type)
        role = CONTROL_ROLES.get(ctype)
        if role is None and ctype != UIA_GROUP_TYPE or r.offscreen:
            continue
        left, top, right, bottom = (int(v) for v in r.rect)
        if screen is not None:
            sw, sh = screen
            if right <= 0 or bottom <= 0 or left >= sw or top >= sh:
                continue
            left, top, right, bottom = max(0, left), max(0, top), min(sw, right), min(sh, bottom)
        w, h = right - left, bottom - top
        if w <= 0 or h <= 0:
            continue
        if ctype in (UIA_GROUP_TYPE, UIA_TEXT_TYPE) and r.name:      # 页面上的字、有名字的一圈（“性别”）：给没名字的框找名字用
            (frames if role is None else texts).append((r.name, (left, top, w, h)))
        if role is None or ctype == UIA_SPIN_TYPE and (w < 40 or w < 1.5 * h):
            continue
        if screen is not None and role != "edit" and \
                w > screen[0] * BIG_CONTAINER_W and h > screen[1] * BIG_CONTAINER_H:
            continue  # 整个网页 / 面板这样的超大容器：点它的中心等于点空地
        name = _clean_name(r.name)
        if not name:
            name = labels.clean(getattr(r, "label", "")) or _clean_name(getattr(r, "help_text", ""))
        name = name[:80]
        if ctype in SUPPLEMENT_TYPES:
            if not name or not r.enabled or min(w, h) < SUPPLEMENT_MIN_SIDE:
                continue
            if ctype == UIA_TEXT_TYPE and len(name) > TEXT_NAME_MAX:
                continue
            if screen is not None and w * h > screen[0] * screen[1] * SUPPLEMENT_MAX_AREA:
                continue
        key = (role, left, top, w, h)
        if key in seen:
            continue
        seen.add(key)
        if ctype in TYPED and getattr(r, "help_text", ""):
            hints[left, top, w, h] = _clean_name(r.help_text)
        is_secret = bool(r.password) or (role in ("edit", "combobox") and bool(_SENSITIVE_NAME.search(name)))
        item = (role, name, (left, top, w, h), bool(r.enabled))
        if is_secret:
            if len(sensitive) < MAX_SENSITIVE:
                sensitive.append(item)
        elif ctype in SUPPLEMENT_TYPES:
            extra.append(item)
        else:
            normal.append(item)
    normal = _drop_ghost_tabs(_drop_wrapper_items(normal))
    limit += min(TAB_EXTRA, sum(1 for it in normal if it[0] == "tab"))  # 标签页另算名额，不挤掉网页里要点的按钮
    if len(normal) > limit:
        # 优先级：标签页（tab）> 有名称的控件和输入框 > 标签页里的小按钮（关闭 / 静音）> 无名控件；同级按原顺序。
        # 最终仍按文档顺序编号。实测：网页内容排在浏览器竖排标签栏前面，常把几十个标签页整块挤出上限，
        # 用户说“切到 XX 那个标签页”时模型就看不到。
        tab_boxes = [b for role, _n, b, _e in normal if role == "tab"]

        def _rank(i: int):
            role, name, b, _e = normal[i]
            if role == "tab":
                return (0, i)
            if any(_contains(t, b) and t != b for t in tab_boxes):
                return (2, i)
            return (1 if (name or role in ("edit", "combobox")) else 3, i)

        ranked = sorted(range(len(normal)), key=_rank)
        keep = sorted(ranked[:limit])
        normal = [normal[i] for i in keep]
    # 补充候选：不与已有交互控件重合（按钮里的文字 span 交给按钮本身），只填剩余名额，排在标准控件之后
    room = max(0, limit - len(normal))
    if room and extra:
        boxes = [b for _r, _n, b, _e in normal]
        picked = []
        for item in extra:
            if len(picked) >= room:
                break
            role, name, bounds, _en = item
            if role == "label" and any(_contains(b, bounds) for b in boxes):
                continue
            if role == "button" and any(b == bounds for b in boxes):
                continue
            picked.append(item)
        normal = normal + picked
    out: List[UIElement] = []
    for role, name, bounds, enabled in normal[:limit]:
        out.append(UIElement(len(out) + 1, role, name, bounds, popup=popup, enabled=enabled, hint=hints.get(bounds, "") if hints else ""))
    for role, name, bounds, enabled in sensitive:
        out.append(UIElement(len(out) + 1, role, name, bounds, sensitive=True, popup=popup, enabled=enabled, hint=hints.get(bounds, "")))
    labels.named(out, texts, frames)
    return out


def _hit_owned(bounds: Tuple[int, int, int, int], hit: Tuple[int, int, int, int], slack: int = 4) -> bool:
    """命中测试拿到的控件（hit = l,t,r,b）是否属于目标控件（bounds = x,y,w,h）：
    hit 落在目标里（目标的子元素，如链接里的文字）或目标落在 hit 里（目标本身不可命中、命中了它的容器）都算属于。
    两者只是部分相交 = 目标在这个点被别的控件盖住了（如滚出可视区、藏在工具栏后面的标签页）。"""
    bx, by, bw, bh = bounds
    tl, tt, tr, tb = bx, by, bx + bw, by + bh
    hl, ht, hr, hb = hit
    inside = hl >= tl - slack and ht >= tt - slack and hr <= tr + slack and hb <= tb + slack
    contains = tl >= hl - slack and tt >= ht - slack and tr <= hr + slack and tb <= hb + slack
    return inside or contains


def visible_point(x: int, y: int, bounds: Optional[Tuple[int, int, int, int]],
                  hit_rect: Callable[[int, int], Optional[Tuple[int, int, int, int]]],
                  max_probes: int = 8) -> Tuple[int, int, str]:
    """点 #N 前做 UIA 命中测试，保证点下去的确实是目标控件 → (x, y, 状态)。

    状态：ok（原点就命中目标）/ moved（原点被遮挡，换到目标可见部分的另一点）/
    occluded（目标各处都被盖住，调用方应拒绝点击）/ unknown（命中测试不可用，按原点点击）。"""
    if bounds is None or bounds[2] <= 0 or bounds[3] <= 0:
        return x, y, "unknown"
    hit = hit_rect(x, y)
    if hit is None:
        return x, y, "unknown"
    if _hit_owned(bounds, hit):
        return x, y, "ok"
    bx, by, bw, bh = bounds
    probes = []
    for fy in (0.5, 0.8, 0.2):
        for fx in (0.5, 0.25, 0.75, 0.1, 0.9):
            px, py = int(bx + bw * fx), int(by + bh * fy)
            if (px, py) != (x, y) and (px, py) not in probes:
                probes.append((px, py))
    # 先试落在遮挡物外面的点（稳定排序，保持“中间优先”的原顺序）
    hl, ht, hr, hb = hit
    probes.sort(key=lambda p: 1 if (hl <= p[0] < hr and ht <= p[1] < hb) else 0)
    for px, py in probes[:max(1, int(max_probes))]:
        h2 = hit_rect(px, py)
        if h2 is None:
            return x, y, "unknown"
        if _hit_owned(bounds, h2):
            return px, py, "moved"
    return x, y, "occluded"


def occlusion_suspects(elements: Sequence[UIElement], slack: int = 4, limit: int = 24) -> List[UIElement]:
    """和排在它前面的控件“部分相交”（既不包含也不被包含）的元素：可能滚出了可视区、藏在工具栏/弹层后面。
    只有这些需要做命中测试；正常界面里控件要么互不重叠、要么是父子包含，数量很少。
    漏判的（遮挡物排在后面）点击前还有 visible_point 兜底。"""
    out: List[UIElement] = []
    items = [(e, e.bounds) for e in elements if e.bounds[2] > 0 and e.bounds[3] > 0]
    for i, (e, (ax, ay, aw, ah)) in enumerate(items):
        for j, (_o, (bx, by, bw, bh)) in enumerate(items[:i]):  # 只怀疑文档顺序靠后的一方（滚动列表通常排在工具栏后面）
            ix = min(ax + aw, bx + bw) - max(ax, bx)
            iy = min(ay + ah, by + bh) - max(ay, by)
            if ix <= slack or iy <= slack:
                continue
            a_in_b = ax >= bx - slack and ay >= by - slack and ax + aw <= bx + bw + slack and ay + ah <= by + bh + slack
            b_in_a = bx >= ax - slack and by >= ay - slack and bx + bw <= ax + aw + slack and by + bh <= ay + ah + slack
            if not a_in_b and not b_in_a:
                out.append(e)
                break
        if len(out) >= limit:
            break
    return out


def drop_occluded(elements: Sequence[UIElement], occluded_ids) -> List[UIElement]:
    """去掉被遮挡的元素并重新连续编号（#N 与截图标注、元素表一一对应）。"""
    bad = set(occluded_ids or ())
    if not bad:
        return list(elements)
    kept = [e for e in elements if e.id not in bad]
    return [dataclasses.replace(e, id=i + 1) for i, e in enumerate(kept)]


# ---------------------------------------------------------------- 真实 UIA 客户端（只在后台线程里创建与使用）

class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class UIAClient:
    """IUIAutomation 的最小封装。必须在同一个线程里创建和使用（该线程 CoInitializeEx MTA）。"""

    def __init__(self):
        if not IS_WINDOWS:
            raise OSError("UIA 只在 Windows 上可用")
        self.ole = ctypes.WinDLL("ole32")
        self.oleaut = ctypes.WinDLL("oleaut32")
        self.ole.CoInitializeEx.argtypes, self.ole.CoInitializeEx.restype = [VP, ctypes.c_ulong], HRESULT_T
        self.ole.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), VP, ctypes.c_ulong, ctypes.POINTER(GUID),
                                              ctypes.POINTER(VP)]
        self.ole.CoCreateInstance.restype = HRESULT_T
        self.oleaut.SysFreeString.argtypes, self.oleaut.SysFreeString.restype = [VP], None
        self.oleaut.SysAllocString.argtypes, self.oleaut.SysAllocString.restype = [ctypes.c_wchar_p], VP
        self.ole.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED；已初始化（S_FALSE / 模式不同）都可继续
        self.uia = VP()
        check(self.ole.CoCreateInstance(ctypes.byref(GUID.parse(CLSID_CUIAutomation)), None, 1,
                                        ctypes.byref(GUID.parse(IID_IUIAutomation)), ctypes.byref(self.uia)),
              "CoCreateInstance(CUIAutomation)")
        self._keep: List[VP] = []
        self._tab_query: Optional[Tuple[VP, VP]] = None
        self._boxes: dict = {}      # 窗口 → [(类型, 位置, 框本身)]：上次看它时能填能勾的
        self.condition = self._build_condition()
        try:
            self.wide = self._with_groups()
        except OSError:      # 拼不出来就不看那一圈，别的照常
            self.wide = self.condition
        self.cache = self._build_cache()
        try:
            self.subtree_cache: Optional[VP] = self._build_cache(subtree=True)
        except OSError:
            self.subtree_cache = None

    def _prop_condition(self, prop: int, value) -> VP:
        out = VP()
        from .wincom import VARIANT
        check(vcall(self.uia, 23, HRESULT_T, [ctypes.c_int, VARIANT, ctypes.POINTER(VP)], prop, value,
                    ctypes.byref(out)), "CreatePropertyCondition")
        self._keep.append(out)
        return out

    def _build_condition(self) -> VP:
        types = [self._prop_condition(UIA_ControlTypePropertyId, variant_i4(t)) for t in CONTROL_ROLES]
        arr = (VP * len(types))(*[t.value for t in types])
        any_type = VP()
        check(vcall(self.uia, 30, HRESULT_T, [ctypes.POINTER(VP), ctypes.c_int, ctypes.POINTER(VP)],
                    arr, len(types), ctypes.byref(any_type)), "CreateOrConditionFromNativeArray")
        self._keep.append(any_type)
        onscreen = self._prop_condition(UIA_IsOffscreenPropertyId, variant_bool(False))
        both = VP()
        check(vcall(self.uia, 25, HRESULT_T, [VP, VP, ctypes.POINTER(VP)], any_type, onscreen, ctypes.byref(both)),
              "CreateAndCondition")
        self._keep.append(both)
        return both

    def _with_groups(self) -> VP:
        """看整个窗口时，连有名字的一圈（fieldset、分组框）也要；没名字的网页里成百上千，不要。"""
        def join(slot: int, *two) -> VP:
            out = VP()
            check(vcall(self.uia, slot, HRESULT_T, [VP] * len(two) + [ctypes.POINTER(VP)], *two, ctypes.byref(out)), "CreateCondition")
            self._keep.append(out)
            return out
        empty = VARIANT()
        empty.vt, empty.u.ptr = 8, self.oleaut.SysAllocString("")
        try:
            blank = self._prop_condition(UIA_NamePropertyId, empty)
        finally:
            self.oleaut.SysFreeString(VP(empty.u.ptr))
        group = join(25, self._prop_condition(UIA_ControlTypePropertyId, variant_i4(UIA_GROUP_TYPE)), join(31, blank))      # 25 且 31 非 28 或
        return join(28, self.condition, join(25, group, self._prop_condition(UIA_IsOffscreenPropertyId, variant_bool(False))))

    def _build_cache(self, subtree: bool = False, live: bool = False) -> VP:
        req = VP()
        check(vcall(self.uia, 20, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(req)), "CreateCacheRequest")
        self._keep.append(req)
        for prop in (UIA_ControlTypePropertyId, UIA_NamePropertyId, UIA_BoundingRectanglePropertyId,
                     UIA_IsEnabledPropertyId, UIA_IsPasswordPropertyId, UIA_IsOffscreenPropertyId,
                     UIA_HelpTextPropertyId):
            check(vcall(req, 3, HRESULT_T, [ctypes.c_int], prop), "CacheRequest.AddProperty")
        if subtree:
            # 整棵子树一次性缓存，TreeFilter 只保留目标控件：比 FindAll 少很多跨进程往返（实测快 30–50%）
            check(vcall(req, 7, HRESULT_T, [ctypes.c_int], TreeScope_Subtree), "put_TreeScope")
            check(vcall(req, 9, HRESULT_T, [VP], self.wide), "put_TreeFilter")
        if not (live or subtree and self.LIVE):      # live：找到以后还要去按它的
            check(vcall(req, 11, HRESULT_T, [ctypes.c_int], AutomationElementMode_None), "put_AutomationElementMode")
        return req

    def _record(self, el, live: bool = False) -> UIARecord:
        r = _RECT()
        vcall(el, 75, HRESULT_T, [ctypes.POINTER(_RECT)], ctypes.byref(r))
        name = self._cached_name(el)
        kind = self._cached_int(el, 53)      # 看不看得见不用问：要的时候就只要看得见的（_build_condition）；是不是密码框只有能填的才问
        # CachedHelpText（vtable 63）：网页输入框的灰字在这里
        help_text = "" if name.strip() and kind not in TYPED else self._cached_bstr(el, 63)
        return UIARecord(kind, name, (r.left, r.top, r.right, r.bottom), label="" if name.strip() or kind not in FIELD_TYPES or not live else self._labeled(el),
                         enabled=bool(self._cached_int(el, 60)), password=kind in FIELD_TYPES and bool(self._cached_int(el, 67)), help_text=help_text)

    LIVE = True      # 看窗口时留着控件本身，不只留抄下来的属性

    def _labeled(self, el) -> str:
        """软件自己连好的标题。只有没名字的才问，一个框问一次。"""
        by = VP()
        if failed(vcall(el, 44, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(by))) or not by.value:
            return ""
        try:
            return self._current_name(by)
        finally:
            release(by)

    def _walk_cached(self, el, out: List[UIARecord], max_scan: int, depth: int = 0, boxes: Optional[list] = None) -> None:
        if depth > 64 or len(out) >= max_scan:
            return
        arr = VP()
        if failed(vcall(el, 19, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(arr))) or not arr.value:
            return
        try:
            n = ctypes.c_int(0)
            vcall(arr, 3, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(n))
            for i in range(n.value):
                if len(out) >= max_scan:
                    return
                ch = VP()
                if failed(vcall(arr, 4, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VP)], i, ctypes.byref(ch))):
                    continue
                kept = False
                try:
                    out.append(self._record(ch, boxes is not None))
                    if boxes is not None and out[-1].control_type in FIELD_TYPES:
                        boxes.append((out[-1].control_type, out[-1].rect, ch))
                        kept = True
                    self._walk_cached(ch, out, max_scan, depth + 1, boxes)
                finally:
                    if not kept:
                        release(ch)
        finally:
            release(arr)

    def _cached_int(self, el, index: int) -> int:
        v = ctypes.c_int(0)
        hr = vcall(el, index, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(v))
        return 0 if (hr & 0xFFFFFFFF) >= 0x80000000 else v.value

    def _cached_name(self, el) -> str:
        return self._cached_bstr(el, 55)

    def _cached_bstr(self, el, index: int) -> str:
        b = VP()
        hr = vcall(el, index, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(b))
        if (hr & 0xFFFFFFFF) >= 0x80000000 or not b.value:
            return ""
        try:
            return ctypes.wstring_at(b.value)
        finally:
            self.oleaut.SysFreeString(b)

    def fetch(self, hwnd: int, max_scan: int = MAX_SCAN) -> List[UIARecord]:
        if self.subtree_cache is not None:
            root = VP()
            try:
                hr = vcall(self.uia, 10, HRESULT_T, [VP, VP, ctypes.POINTER(VP)], hwnd, self.subtree_cache,
                           ctypes.byref(root))
                if not failed(hr) and root.value:
                    out: List[UIARecord] = []
                    boxes: list = []
                    self._walk_cached(root, out, max_scan, boxes=boxes if self.LIVE else None)
                    self._keep_boxes(hwnd, boxes)
                    return out
            finally:
                release(root)
        return self.fetch_findall(hwnd, max_scan)

    def fetch_findall(self, hwnd: int, max_scan: int = MAX_SCAN) -> List[UIARecord]:
        root, arr = VP(), VP()
        out: List[UIARecord] = []
        try:
            check(vcall(self.uia, 6, HRESULT_T, [VP, ctypes.POINTER(VP)], hwnd, ctypes.byref(root)), "ElementFromHandle")
            check(vcall(root, 8, HRESULT_T, [ctypes.c_int, VP, VP, ctypes.POINTER(VP)], TreeScope_Descendants,
                        self.condition, self.cache, ctypes.byref(arr)), "FindAllBuildCache")
            if not arr.value:
                return out
            n = ctypes.c_int(0)
            check(vcall(arr, 3, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(n)), "ElementArray.Length")
            for i in range(min(n.value, max_scan)):
                el = VP()
                if (vcall(arr, 4, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VP)], i, ctypes.byref(el)) & 0xFFFFFFFF) >= 0x80000000:
                    continue
                try:
                    out.append(self._record(el))
                finally:
                    release(el)
        finally:
            release(arr)
            release(root)
        return out

    def _keep_boxes(self, hwnd: int, boxes: list) -> None:
        old = self._boxes.pop(hwnd, [])
        while len(self._boxes) > 5:
            old = old + self._boxes.pop(next(iter(self._boxes)))
        for _, _, el in old:
            release(el)
        self._boxes[hwnd] = boxes

    def _prop(self, el, prop: int):
        """现在的一个属性（字、数、是不是）；控件不在了抛 OSError。"""
        var = VARIANT()
        check(vcall(el, 10, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VARIANT)], prop, ctypes.byref(var)), "GetCurrentPropertyValue")
        if var.vt == 8:
            try:
                return ctypes.wstring_at(var.u.ptr) if var.u.ptr else ""
            finally:
                self.oleaut.SysFreeString(VP(var.u.ptr))
        return bool(var.u.boolVal) if var.vt == VT_BOOL else var.u.lVal if var.vt == 3 else None

    def _picked(self, el) -> str:
        """下拉框里选着的那一项：有的软件（WPF）不把它当内容报。"""
        pat, arr, one = self._get_pattern(el, UIA_SelectionPatternId, IID_IUIAutomationSelectionPattern), VP(), VP()
        if not pat.value:
            return ""
        try:
            if failed(vcall(pat, 3, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(arr))) or not arr.value or \
                    failed(vcall(arr, 4, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VP)], 0, ctypes.byref(one))) or not one.value:
                return ""
            return self._current_name(one)
        finally:
            for p in (one, arr, pat):
                release(p)

    def box_text(self, hwnds: Sequence[int], bounds: Tuple[int, int, int, int], role: str, screen: Optional[Tuple[int, int]] = None) -> Optional[str]:
        """这几个窗口里、正好在这个位置的框，现在是什么。看窗口时留着它本身，直接问；它不在了（网页重画过）就重看一遍窗口。"""
        x, y, w, h = bounds
        want, (sw, sh) = (x, y, x + w, y + h), screen or (1 << 30, 1 << 30)
        for again in (False, True):
            for hwnd in hwnds:
                if again:
                    self.fetch(hwnd)
                for kind, r, el in self._boxes.get(hwnd, ()):
                    if CONTROL_ROLES[kind] != role or max(abs(a - b) for a, b in zip((max(0, r[0]), max(0, r[1]), min(sw, r[2]), min(sh, r[3])), want)) > 2:
                        continue
                    try:
                        if self._prop(el, UIA_IsPasswordPropertyId):
                            return None
                        if role in labels.TICKS:
                            on = self._prop(el, UIA_SelectionItemIsSelectedPropertyId if role == "radio" else UIA_ToggleStatePropertyId)
                            return {0: "0", 1: "1"}.get(on)
                        return self._prop(el, UIA_ValueValuePropertyId) or (self._picked(el) if role == "combobox" else "")
                    except OSError:
                        continue
        return None

    def _element_from_point(self, x: int, y: int) -> VP:
        el = VP()
        hr = vcall(self.uia, 7, HRESULT_T, [_POINT, ctypes.POINTER(VP)], _POINT(int(x), int(y)), ctypes.byref(el))
        if failed(hr) or not el.value:
            return VP()
        return el

    def _get_pattern(self, el: VP, pattern_id: int, iid_str: str) -> VP:
        pat = VP()
        iid = GUID.parse(iid_str)
        hr = vcall(el, 14, HRESULT_T, [ctypes.c_int, ctypes.POINTER(GUID), ctypes.POINTER(VP)],
                   pattern_id, ctypes.byref(iid), ctypes.byref(pat))
        if failed(hr) or not pat.value:
            return VP()
        return pat

    def _tab_items(self, hwnd: int, visit) -> None:
        """对窗口里每个浏览器标签页调用 visit(序号, 原名, 是否选中, 元素)；返回 True 停止。
        不加“在屏幕上”的条件：滚出标签栏的标签页一样要能找到、能切过去。网页自己画的页签（role=tab）排除掉。
        名字、类名、选中状态一次跨进程调用全部带回来。"""
        root, arr = VP(), VP()
        try:
            if self._tab_query is None:
                req = VP()
                check(vcall(self.uia, 20, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(req)), "CreateCacheRequest")
                self._keep.append(req)
                for prop in (UIA_NamePropertyId, UIA_ClassNamePropertyId, UIA_SelectionItemIsSelectedPropertyId):
                    check(vcall(req, 3, HRESULT_T, [ctypes.c_int], prop), "CacheRequest.AddProperty")
                self._tab_query = (self._prop_condition(UIA_ControlTypePropertyId, variant_i4(50019)), req)
            cond, req = self._tab_query
            check(vcall(self.uia, 6, HRESULT_T, [VP, ctypes.POINTER(VP)], hwnd, ctypes.byref(root)), "ElementFromHandle")
            check(vcall(root, 8, HRESULT_T, [ctypes.c_int, VP, VP, ctypes.POINTER(VP)], TreeScope_Descendants,
                        cond, req, ctypes.byref(arr)), "FindAllBuildCache")
            if not arr.value:
                return
            n = ctypes.c_int(0)
            vcall(arr, 3, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(n))
            k = 0
            for i in range(min(n.value, 300)):
                el = VP()
                if failed(vcall(arr, 4, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VP)], i, ctypes.byref(el))) or not el.value:
                    continue
                try:
                    name = _clean_name(self._cached_name(el))
                    if not name or not BROWSER_TAB_CLASS.search(self._cached_bstr(el, 62)):  # get_CachedClassName
                        continue
                    var = VARIANT()
                    vcall(el, 12, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VARIANT)],           # GetCachedPropertyValue
                          UIA_SelectionItemIsSelectedPropertyId, ctypes.byref(var))
                    if visit(k, name, bool(var.vt == VT_BOOL and var.u.boolVal), el):
                        return
                    k += 1
                finally:
                    release(el)
        finally:
            release(arr)
            release(root)

    def tabs(self, hwnd: int) -> List[Tuple[int, str, bool]]:
        out: List[Tuple[int, str, bool]] = []
        self._tab_items(hwnd, lambda i, name, sel, _el: out.append((i, name, sel)))
        return out

    def select_tab(self, hwnd: int, title: str, index: int, wait: float = 2.0) -> Optional[bool]:
        """按标题（同名时看序号）选中标签页并确认它真的被选中。None = 找不到 / 不支持；False = 发了指令但没切过去。"""
        from ..scene import tab_title
        hits = [i for i, name, _s in self.tabs(hwnd) if tab_title(name) == title]
        if not hits:
            return None
        want = index if index in hits else hits[0]
        state = {"ok": None}

        def visit(i, _name, _sel, el):
            if i != want:
                return False
            pat = self._get_pattern(el, UIA_SelectionItemPatternId, IID_IUIAutomationSelectionItemPattern)
            try:
                if not pat.value or failed(vcall(pat, 3, HRESULT_T, [])):  # SelectionItem.Select
                    return True
                end = time.perf_counter() + wait
                while True:
                    state["ok"] = bool(self._cached_int(pat, 6))           # get_CurrentIsSelected
                    if state["ok"] or time.perf_counter() >= end:
                        return True
                    time.sleep(0.05)
            finally:
                release(pat)

        self._tab_items(hwnd, visit)
        return state["ok"]

    def _first(self, root, prop: int, value) -> VP:
        """root 下面第一个符合条件的控件（条件只建一次）。"""
        conds = self.__dict__.setdefault("_first_conds", {})
        key = (prop, str(value))
        if key not in conds:
            if isinstance(value, str):
                var = VARIANT()
                var.vt, var.u.ptr = 8, self.oleaut.SysAllocString(value)   # VT_BSTR；条件里存的是副本
                try:
                    conds[key] = self._prop_condition(prop, var)
                finally:
                    self.oleaut.SysFreeString(VP(var.u.ptr))
            else:
                conds[key] = self._prop_condition(prop, variant_i4(value))
        out = VP()
        hr = vcall(root, 5, HRESULT_T, [ctypes.c_int, VP, ctypes.POINTER(VP)], TreeScope_Descendants, conds[key], ctypes.byref(out))
        return VP() if failed(hr) else out

    def page_url(self, hwnd: int) -> str:
        """浏览器地址栏里的网址（当前那一页的）；读不到返回空串。"""
        root = VP()
        if failed(vcall(self.uia, 6, HRESULT_T, [VP, ctypes.POINTER(VP)], hwnd, ctypes.byref(root))) or not root.value:
            return ""
        box = VP()
        try:
            box = self._first(root, UIA_ClassNamePropertyId, "OmniboxViewViews")
            if not box.value:
                return ""
            var = VARIANT()
            hr = vcall(box, 10, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VARIANT)], 30045, ctypes.byref(var))  # ValueValue
            if failed(hr) or var.vt != 8 or not var.u.ptr:
                return ""
            try:
                return ctypes.wstring_at(var.u.ptr)
            finally:
                self.oleaut.SysFreeString(VP(var.u.ptr))
        finally:
            release(box)
            release(root)

    def in_a_box(self) -> Optional[bool]:
        """光标是不是在一个输入框里（这时按空格是打字，不是播放暂停）。"""
        el = VP()
        if failed(vcall(self.uia, 8, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(el))) or not el.value:
            return None
        try:
            kind = ctypes.c_int(0)
            return None if failed(vcall(el, 21, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(kind))) else kind.value == 50004      # Edit
        finally:
            release(el)

    def focus_marks(self) -> Optional[Tuple[int, bool, str]]:
        """光标所在的控件：(类型, 是不是密码框, 类名和名字)。网页里的类名就是网页自己写的 class。"""
        el = VP()
        if failed(vcall(self.uia, 8, HRESULT_T, [ctypes.POINTER(VP)], ctypes.byref(el))) or not el.value:
            return None
        try:
            def num(index: int) -> int:
                v = ctypes.c_int(0)
                return 0 if failed(vcall(el, index, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(v))) else v.value
            return num(21), bool(num(35)), self._cached_bstr(el, 23) + " " + self._cached_bstr(el, 30)      # 23 / 30：现在的名字 / 类名
        finally:
            release(el)

    def close_tab(self, hwnd: int, title: str, index: int, wait: float = 1.5) -> Optional[bool]:
        """关掉一页：先选中它并核对，再按它自己的关闭按钮，最后看标签页真的少了一个。
        竖排标签栏只有选中的那一页才有关闭按钮。None = 找不到 / 没有关闭按钮；False = 按了但没关掉（可能在问要不要离开）。"""
        from ..scene import tab_title
        before = self.tabs(hwnd)
        hits = [i for i, name, _s in before if tab_title(name) == title]
        if index not in hits and len(hits) != 1:     # 位置变了又有好几个同名的：分不清是哪个，不关
            return None
        if not self.select_tab(hwnd, title, index):
            return None
        state = {"pressed": False}

        def visit(_i, _name, selected, el):
            if not selected:
                return False
            btn = self._first(el, UIA_ControlTypePropertyId, 50000)
            try:
                if btn.value and re.search(r"关闭|close", self._current_name(btn), re.I):
                    pat = self._get_pattern(btn, UIA_InvokePatternId, IID_IUIAutomationInvokePattern)
                    try:
                        state["pressed"] = bool(pat.value) and not failed(vcall(pat, 3, HRESULT_T, []))
                    finally:
                        release(pat)
            finally:
                release(btn)
            return True

        end = time.perf_counter() + 0.8
        while not state["pressed"] and time.perf_counter() < end:   # 刚选中，按钮要等一下才画出来
            self._tab_items(hwnd, visit)
            if not state["pressed"]:
                time.sleep(0.05)
        if not state["pressed"]:
            return None
        end = time.perf_counter() + wait
        while time.perf_counter() < end:
            if len(self.tabs(hwnd)) < len(before):
                return True
            time.sleep(0.05)
        return False

    def _current_name(self, el) -> str:
        return self._cached_bstr(el, 23)     # get_CurrentName

    def rect_at(self, x: int, y: int) -> Optional[Tuple[int, int, int, int]]:
        """命中测试：屏幕点 (x, y) 上最顶层控件的 (left, top, right, bottom)；拿不到返回 None。"""
        el = self._element_from_point(x, y)
        if not el.value:
            return None
        try:
            r = _RECT()
            if failed(vcall(el, 43, HRESULT_T, [ctypes.POINTER(_RECT)], ctypes.byref(r))):  # get_CurrentBoundingRectangle
                return None
            if r.right <= r.left or r.bottom <= r.top:
                return None
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
        finally:
            release(el)

    def occluded_ids(self, items: Sequence[Tuple[int, Tuple[int, int, int, int]]], max_probes: int = 4) -> List[int]:
        """批量命中测试（在 UIA 线程里一次跑完）：返回各处都被别的控件盖住的元素编号。"""
        out = []
        for eid, b in items:
            cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
            if visible_point(cx, cy, b, self.rect_at, max_probes=max_probes)[2] == "occluded":
                out.append(int(eid))
        return out

    def _press(self, el: VP, mark: Optional[dict] = None, double: bool = False) -> Optional[str]:
        """按一下这个控件。列表项、标签这类的单击是选中，双击才是打开。mark：等的人已经走了就别再按。"""
        ways = [(UIA_InvokePatternId, IID_IUIAutomationInvokePattern, "UIA.Invoke"),
                (UIA_TogglePatternId, IID_IUIAutomationTogglePattern, "UIA.Toggle"),
                (UIA_SelectionItemPatternId, IID_IUIAutomationSelectionItemPattern, "UIA.Select")]
        if mark is not None and self._cached_int(el, 21) in PICKED_TYPES:      # get_CurrentControlType
            ways = ways[:1] if double else ways[2:]
        elif double:
            return None
        for pid, iid, label in ways:
            pat = self._get_pattern(el, pid, iid)
            if not pat.value:
                continue
            try:
                if mark is not None and mark.setdefault("who", label) != label:
                    return None
                if not failed(vcall(pat, 3, HRESULT_T, [])):
                    return label
                if mark is not None:
                    mark.pop("who", None)
            finally:
                release(pat)
        return None

    def _fill(self, el: VP, text: str, mark: Optional[dict] = None) -> Optional[str]:
        pat = self._get_pattern(el, UIA_ValuePatternId, IID_IUIAutomationValuePattern)
        if not pat.value:
            return None
        bstr = self.oleaut.SysAllocString(str(text))
        try:
            if mark is not None and (self._cached_bstr(pat, 4) or mark.setdefault("who", "UIA.SetValue") != "UIA.SetValue"):
                return None      # SetValue 是整个换掉：里面已经有字的不能这么写
            if not failed(vcall(pat, 3, HRESULT_T, [VP], bstr)):
                return "UIA.SetValue"
            if mark is not None:
                mark.pop("who", None)      # 没写进去，别说成写了
            return None
        finally:
            if bstr:
                self.oleaut.SysFreeString(bstr)
            release(pat)

    def invoke_at(self, x: int, y: int) -> Optional[str]:
        """纯后台无鼠标触发控件：依次尝试 Invoke / Toggle / SelectionItem Pattern，绝不移动物理鼠标、绝不抢焦点。"""
        el = self._element_from_point(x, y)
        if not el.value:
            return None
        try:
            return self._press(el)
        finally:
            release(el)

    def set_value_at(self, x: int, y: int, text: str) -> Optional[str]:
        """纯后台无键盘向控件写入文本（ValuePattern.SetValue），绝不抢焦点、不占剪贴板、不碰物理键盘。"""
        el = self._element_from_point(x, y)
        if not el.value:
            return None
        try:
            return self._fill(el, text)
        finally:
            release(el)

    def _each_in(self, hwnd: int, x: int, y: int, do) -> Optional[str]:
        """这个窗口里、罩着 (x, y) 的控件，从小到大挨个试，直到 do(控件) 有结果。窗口被别的盖着也找得到。"""
        root, arr, hits = VP(), VP(), []
        if self.__dict__.get("_live") is None:
            self._live = self._build_cache(live=True)
        try:
            check(vcall(self.uia, 6, HRESULT_T, [VP, ctypes.POINTER(VP)], hwnd, ctypes.byref(root)), "ElementFromHandle")
            check(vcall(root, 8, HRESULT_T, [ctypes.c_int, VP, VP, ctypes.POINTER(VP)], TreeScope_Subtree,
                        self.condition, self._live, ctypes.byref(arr)), "FindAllBuildCache")
            n = ctypes.c_int(0)
            if arr.value:
                vcall(arr, 3, HRESULT_T, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(n))
            for i in range(min(n.value, MAX_SCAN)):
                el = VP()
                if failed(vcall(arr, 4, HRESULT_T, [ctypes.c_int, ctypes.POINTER(VP)], i, ctypes.byref(el))) or not el.value:
                    continue
                r = self._record(el)
                x0, y0, x1, y1 = r.rect
                if r.enabled and x0 <= x < x1 and y0 <= y < y1:
                    hits.append(((x1 - x0) * (y1 - y0), -i, el))      # 一样大的，里层的先来
                else:
                    release(el)
            for _size, _i, el in sorted(hits, key=lambda h: h[:2])[:4]:
                got = do(el)
                if got:
                    return got
            return None
        finally:
            for *_, el in hits:
                release(el)
            release(arr)
            release(root)

    def invoke_in(self, hwnd: int, x: int, y: int, double: bool, mark: dict) -> Optional[str]:
        return self._each_in(hwnd, x, y, lambda el: self._press(el, mark, double))

    def fill_in(self, hwnd: int, x: int, y: int, text: str, mark: dict) -> Optional[str]:
        return self._each_in(hwnd, x, y, lambda el: self._fill(el, text, mark))


# ---------------------------------------------------------------- 限时后台查询

class UIAFinder:
    """专用后台线程执行 UIA 查询；submit() 立即返回票据，wait() 让调用方最多再阻塞 timeout。

    fetch：可注入的 callable(hwnd) → [UIARecord]（测试用）；None 时在后台线程里创建真实 UIAClient。
    UIA 初始化失败会永久禁用（之后直接返回 None）；单次查询出错只影响这一次，连续出错 5 次后禁用。
    同一时间只有一个查询在跑：上一个还没结束时 submit() 返回 None，调用方当作“没有”。
    """

    def __init__(self, fetch: Optional[Callable[[int], Sequence[UIARecord]]] = None,
                 timeout: float = DEFAULT_TIMEOUT, client_factory: Optional[Callable[[], object]] = None):
        self._fetch = fetch
        self._factory = client_factory or UIAClient
        self.timeout = timeout
        self.disabled = False
        self.last_error: Optional[str] = None
        self.stats = {"submitted": 0, "ok": 0, "timeouts": 0, "errors": 0, "busy": 0, "last_ms": None}
        self._q: "queue.Queue" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._busy = threading.Event()
        self._lock = threading.Lock()
        self._errors_in_row = 0

    def warm(self) -> None:
        """提前在后台创建 UIA 客户端（CoCreateInstance 较慢），不阻塞调用方。"""
        if not self.disabled:
            self._ensure_thread()

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="desktop-uia", daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        fetch = self._fetch
        client = None
        if fetch is None:
            try:
                client = self._factory()
                fetch = client.fetch
            except Exception as e:  # UIA 不可用：永久禁用
                self.disabled = True
                self.last_error = f"{type(e).__name__}: {e}"
                fetch = None
        while True:
            item = self._q.get()
            if item[0] is None:
                return
            op = item[0]
            if op == "pattern":
                _, fn_name, args, box = item
                try:
                    if client is None or not hasattr(client, fn_name):
                        box["result"] = None
                    else:
                        box["result"] = getattr(client, fn_name)(*args)
                except Exception as e:
                    box["error"] = f"{type(e).__name__}: {e}"
                finally:
                    box["done"].set()
                continue
            hwnd, box = item
            t0 = time.perf_counter()
            try:
                if fetch is None:
                    raise RuntimeError(self.last_error or "UIA 不可用")
                box["records"] = list(fetch(hwnd))
                self._errors_in_row = 0
                self.stats["ok"] += 1
            except Exception as e:
                box["error"] = f"{type(e).__name__}: {e}"
                self.last_error = box["error"]
                self.stats["errors"] += 1
                self._errors_in_row += 1
                if self._errors_in_row >= 5:
                    self.disabled = True
            finally:
                self.stats["last_ms"] = round((time.perf_counter() - t0) * 1000, 2)
                box["done"].set()
                self._busy.clear()

    def submit(self, hwnd: int) -> Optional[dict]:
        if self.disabled or not hwnd:
            return None
        if self._busy.is_set():
            self.stats["busy"] += 1
            return None
        self._ensure_thread()
        self._busy.set()
        box = {"hwnd": hwnd, "at": time.perf_counter(), "done": threading.Event()}
        self.stats["submitted"] += 1
        self._q.put((hwnd, box))
        return box

    def wait(self, box: Optional[dict], timeout: Optional[float] = None) -> Optional[List[UIARecord]]:
        if box is None:
            return None
        # 调用方最多阻塞 timeout（从现在算）。截屏开始时预取的票据已经在后台跑了一段，相当于多出截屏那段时间的预算
        limit = self.timeout if timeout is None else timeout
        if not box["done"].wait(max(0.0, limit)):
            self.stats["timeouts"] += 1
            return None
        return box.get("records") if "error" not in box else None

    def find(self, hwnd: int, timeout: Optional[float] = None) -> Optional[List[UIARecord]]:
        return self.wait(self.submit(hwnd), timeout)

    def _run_pattern(self, fn_name: str, args: tuple, timeout: float = 0.4) -> Optional[str]:
        if self.disabled or self._fetch is not None:
            return None
        self._ensure_thread()
        box = {"done": threading.Event()}
        self._q.put(("pattern", fn_name, args, box))
        if not box["done"].wait(max(0.05, float(timeout))):
            return None
        return box.get("result") if "error" not in box else None

    def invoke_at(self, x: int, y: int, timeout: float = 0.4) -> Optional[str]:
        return self._run_pattern("invoke_at", (int(x), int(y)), timeout=timeout)

    def rect_at(self, x: int, y: int, timeout: float = 0.25) -> Optional[Tuple[int, int, int, int]]:
        return self._run_pattern("rect_at", (int(x), int(y)), timeout=timeout)

    def tabs(self, hwnd: int, timeout: float = 0.8) -> Optional[List[Tuple[int, str, bool]]]:
        return self._run_pattern("tabs", (int(hwnd),), timeout=timeout)

    def select_tab(self, hwnd: int, title: str, index: int, timeout: float = 3.0) -> Optional[bool]:
        return self._run_pattern("select_tab", (int(hwnd), str(title), int(index)), timeout=timeout)

    def close_tab(self, hwnd: int, title: str, index: int, timeout: float = 5.0) -> Optional[bool]:
        return self._run_pattern("close_tab", (int(hwnd), str(title), int(index)), timeout=timeout)

    def in_a_box(self, timeout: float = 0.4) -> Optional[bool]:
        return self._run_pattern("in_a_box", (), timeout=timeout)

    def focus_marks(self, timeout: float = 0.4) -> Optional[Tuple[int, bool, str]]:
        return self._run_pattern("focus_marks", (), timeout=timeout)

    def page_url(self, hwnd: int, timeout: float = 0.8) -> str:
        return self._run_pattern("page_url", (int(hwnd),), timeout=timeout) or ""

    def fetch_of(self, hwnd: int, timeout: float = 0.35) -> Optional[List[UIARecord]]:
        """读另一个窗口（任务栏、旁边的窗口）的控件；不占用前台窗口预取的那个名额。"""
        return self._run_pattern("fetch", (int(hwnd),), timeout=timeout)

    def occluded_ids(self, items, timeout: float = 0.2) -> Optional[List[int]]:
        return self._run_pattern("occluded_ids", ([(int(i), tuple(int(v) for v in b)) for i, b in items],), timeout=timeout)

    def box_text(self, hwnds, bounds, role: str, screen=None, timeout: float = 0.6) -> Optional[str]:
        return self._run_pattern("box_text", ([int(h) for h in hwnds], tuple(int(v) for v in bounds), role, screen), timeout=timeout)

    def set_value_at(self, x: int, y: int, text: str, timeout: float = 0.4) -> Optional[str]:
        return self._run_pattern("set_value_at", (int(x), int(y), str(text)), timeout=timeout)

    def _once(self, fn_name: str, *args, timeout: float) -> Optional[str]:
        """真去按的：等不及了就作废，排着队的不会过一会儿才按下去；已经按下去的照实说按了（弹出对话框时，要等它关掉才返回）。"""
        mark: dict = {}
        got = self._run_pattern(fn_name, (*args, mark), timeout=timeout)
        who = mark.setdefault("who", "")
        return got or who or None

    def invoke_in(self, hwnd: int, x: int, y: int, double: bool = False, timeout: float = 0.8) -> Optional[str]:
        """按这个窗口里 (x, y) 处的控件，不管它有没有被别的窗口盖着。None = 没按。"""
        return self._once("invoke_in", int(hwnd), int(x), int(y), bool(double), timeout=timeout)

    def fill_in(self, hwnd: int, x: int, y: int, text: str, timeout: float = 0.8) -> Optional[str]:
        return self._once("fill_in", int(hwnd), int(x), int(y), str(text), timeout=timeout)

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._q.put((None, None))
