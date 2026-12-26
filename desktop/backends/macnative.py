"""macOS 原生接口（pyobjc）：读控件、列窗口和标签页、认字、压图。只在 macOS 上导入。

原来走 osascript，读一次控件约 0.67 秒、只看得到窗口第一层；这里直接问系统的辅助功能接口，几毫秒到几十毫秒，整棵树都看得到。
本文件坐标全部是“点”；换算成像素由 macos.py 负责。
"""
from __future__ import annotations

import ctypes
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import ApplicationServices as AX
import Quartz
from AppKit import NSRunningApplication, NSScreen, NSWorkspace  # noqa: F401
from Foundation import NSData, NSMutableData

from .. import codebox, labels

# 这些名字第一次用到时才去系统里取，好几个线程同时取会出错（截屏、压图、读控件是同时做的）：先挨个取好
for _name in ("CGColorSpaceCreateDeviceGray", "CGColorSpaceCreateDeviceRGB", "CGDataProviderCreateWithCFData", "CGImageCreate", "CGImageDestinationAddImage",
              "CGImageDestinationCreateWithData", "CGImageDestinationFinalize", "CGPointMake", "CGSizeMake", "CGWindowListCopyWindowInfo", "kCGImageAlphaNoneSkipLast",
              "kCGImageDestinationLossyCompressionQuality", "kCGNullWindowID", "kCGWindowListExcludeDesktopElements", "kCGWindowListOptionOnScreenOnly"):
    getattr(Quartz, _name)

Box = Tuple[float, float, float, float]      # 左 上 宽 高（点）
SELF_NAMES = ("cangjievoice",)
BROWSERS = ("chrome", "safari", "edge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium", "tabbit", "dia")
CHROMIUM = ("chrome", "edge", "brave", "opera", "vivaldi", "arc", "chromium", "tabbit", "dia")

ROLES = {
    "AXTextField": "edit", "AXSecureTextField": "edit", "AXTextArea": "edit", "AXSearchField": "searchbox", "AXComboBox": "combobox",
    "AXPopUpButton": "combobox", "AXButton": "button", "AXMenuButton": "button", "AXDisclosureTriangle": "button", "AXCheckBox": "checkbox",
    "AXSwitch": "checkbox", "AXRadioButton": "radio", "AXLink": "link", "AXMenuItem": "menuitem", "AXMenuBarItem": "menuitem",
    "AXRow": "listitem", "AXCell": "listitem", "AXSlider": "button", "AXIncrementor": "button", "AXDockItem": "button",
}
_ATTRS = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPosition", "AXSize", "AXEnabled", "AXChildren",
          "AXPlaceholderValue", "AXVisibleRows"]


def trusted(prompt: bool = False) -> bool:
    """有没有“辅助功能”权限；prompt=True 时系统会弹窗带用户去打开。"""
    return bool(AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: bool(prompt)}))


def screen_allowed(prompt: bool = False) -> bool:
    return bool(Quartz.CGRequestScreenCaptureAccess() if prompt else Quartz.CGPreflightScreenCaptureAccess())


def attr(el, name: str):
    err, v = AX.AXUIElementCopyAttributeValue(el, name, None)
    return v if err == 0 else None


def set_attr(el, name: str, value) -> bool:
    return AX.AXUIElementSetAttributeValue(el, name, value) == 0


def press(el, action: str = "AXPress") -> bool:
    return AX.AXUIElementPerformAction(el, action) == 0


def _pair(v, kind) -> Optional[Tuple[float, float]]:
    if v is None:
        return None
    try:
        ok, p = AX.AXValueGetValue(v, kind, None)
    except (TypeError, ValueError):
        return None
    if not ok:
        return None
    return (p.x, p.y) if kind == AX.kAXValueCGPointType else (p.width, p.height)


def box_of(el) -> Optional[Box]:
    p, s = _pair(attr(el, "AXPosition"), AX.kAXValueCGPointType), _pair(attr(el, "AXSize"), AX.kAXValueCGSizeType)
    return (*p, *s) if p and s else None


def _text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


@dataclass
class Node:
    role: str
    name: str
    box: Box
    enabled: bool = True
    secure: bool = False
    multiline: bool = False
    popup: bool = False
    value: str = ""
    el: object = field(default=None, repr=False, compare=False)      # 能填、能勾的留着它本身，写完直接问它里面是什么
    hint: str = ""      # 框里的灰字


_AWAKE: Dict[int, bool] = {}


def wake_web(pid: int, name: str) -> None:
    """Chrome 系浏览器和 Electron 软件平时不交出网页里的控件，说一声它才给。每个进程只说一次。"""
    if _AWAKE.get(pid):
        return
    _AWAKE[pid] = True
    app = AX.AXUIElementCreateApplication(pid)
    set_attr(app, "AXManualAccessibility", True)
    if any(b in name.lower() for b in CHROMIUM):
        set_attr(app, "AXEnhancedUserInterface", True)


_APP_NAMES: Dict[int, str] = {}


def app_name(pid: int, shown: str = "") -> str:
    """这个进程是哪个软件，用 .app 本来的名字：WeChat、Safari、Finder。界面上的中文名（微信、访达）各台机器不一样，共用的判断认不出。"""
    got = _APP_NAMES.get(pid)
    if got is None:
        r = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        url = r.bundleURL() if r is not None else None
        got = os.path.basename(str(url.path())).removesuffix(".app") if url is not None else str(r.localizedName() or "") if r is not None else ""
        if len(_APP_NAMES) > 200:
            _APP_NAMES.clear()
        if got:
            _APP_NAMES[pid] = got
    return got or shown


_WIN_NUM: list = []


def window_number(el) -> int:
    """这个窗口在系统里的编号（截它、往它里面送点击都要用）。没有公开的接口能从控件问到；问不到是 0，由调用方按位置对。"""
    if not _WIN_NUM:
        import objc
        try:
            f = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")._AXUIElementGetWindow
            f.restype, f.argtypes = ctypes.c_int32, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            _WIN_NUM.append(lambda e: (f, objc.pyobjc_id(e)))
        except (OSError, AttributeError):
            _WIN_NUM.append(None)
    if _WIN_NUM[0] is None:
        return 0
    f, at = _WIN_NUM[0](el)
    n = ctypes.c_uint32(0)
    return int(n.value) if f(at, ctypes.byref(n)) == 0 else 0


def is_self(name: str, pid: int = 0) -> bool:
    return pid == os.getpid() or any(n in (name or "").lower() for n in SELF_NAMES)


def running_apps() -> list:
    """现在开着的软件。每次现查：NSWorkspace 的软件表和“谁在最前面”，在没有事件循环的进程里停在启动那一刻，不会更新。"""
    raw = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or []
    pids = dict.fromkeys(int(w.get("kCGWindowOwnerPID", 0)) for w in raw)
    return [r for r in (NSRunningApplication.runningApplicationWithProcessIdentifier_(p) for p in pids if p) if r is not None and not r.isTerminated()]


def onscreen_windows() -> List[dict]:
    """从最上面到最下面、看得见的普通窗口。不含自己、菜单栏、程序坞。"""
    raw = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []
    out = []
    for w in raw:
        if int(w.get("kCGWindowLayer", 0)) != 0 or float(w.get("kCGWindowAlpha", 1)) < 0.05:
            continue
        b = w.get("kCGWindowBounds") or {}
        pid = int(w.get("kCGWindowOwnerPID", 0))
        name = app_name(pid, str(w.get("kCGWindowOwnerName") or ""))
        if is_self(name, pid) or b.get("Width", 0) < 60 or b.get("Height", 0) < 40:
            continue
        out.append({"pid": pid, "app": name, "title": str(w.get("kCGWindowName") or ""), "num": int(w.get("kCGWindowNumber", 0)),
                    "box": (float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"]))})
    return out


_SCREEN_OWNERS = ("Window Server", "WindowManager", "Dock", "程序坞", "Control Center", "控制中心", "Notification Center", "通知中心", "Spotlight", "聚焦")


def under(x: float, y: float, pid: int = 0) -> Optional[dict]:
    """这个点上最上面的窗口，菜单、下拉单这些浮着的也算。给了 pid 就只在那个软件里找，压在上面的别人不管。自己的窗口不算。"""
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []:
        b, own = w.get("kCGWindowBounds") or {}, int(w.get("kCGWindowOwnerPID", 0))
        if float(w.get("kCGWindowAlpha", 1)) < 0.05 or not (b.get("X", 0) <= x < b.get("X", 0) + b.get("Width", 0) and b.get("Y", 0) <= y < b.get("Y", 0) + b.get("Height", 0)):
            continue
        shown = str(w.get("kCGWindowOwnerName") or "")
        if (own != pid if pid else is_self(app_name(own, shown), own) or shown in _SCREEN_OWNERS and b.get("Width", 0) > 1000):
            continue
        return {"pid": own, "num": int(w.get("kCGWindowNumber", 0)), "layer": int(w.get("kCGWindowLayer", 0)), "app": app_name(own, shown),
                "box": (float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"]))}
    return None


def front_app() -> Tuple[int, str]:
    """(进程号, 软件名)。先问系统谁有键盘焦点；焦点在自己身上时，取最上面的别人的窗口。"""
    err, app = AX.AXUIElementCopyAttributeValue(AX.AXUIElementCreateSystemWide(), "AXFocusedApplication", None)
    if err == 0 and app is not None:
        err, pid = AX.AXUIElementGetPid(app, None)
        if err == 0 and pid:
            name = app_name(pid)
            if name and not is_self(name, pid):
                return int(pid), name
    ws = onscreen_windows()
    return (ws[0]["pid"], ws[0]["app"]) if ws else (0, "")


def front_window(pid: int):
    app = AX.AXUIElementCreateApplication(pid)
    AX.AXUIElementSetMessagingTimeout(app, 0.6)
    return attr(app, "AXFocusedWindow") or attr(app, "AXMainWindow") or next(iter(attr(app, "AXWindows") or []), None)


def window_title(win) -> str:
    """窗口标题。上面压着保存 / 打开面板时，前面加上那个面板的名字（“存储 - 未命名”），共用的判断靠它知道面板出来了。"""
    if win is None:
        return ""
    title = _text(attr(win, "AXTitle"))
    sheet = next((k for k in attr(win, "AXChildren") or [] if _text(attr(k, "AXRole")) == "AXSheet"), None)
    ident = _text(attr(sheet, "AXIdentifier")) if sheet is not None else ""
    head = "存储" if "save" in ident.lower() else "打开" if "open" in ident.lower() else ""
    return f"{head} - {title}" if head else title


def _label_of(el) -> str:
    """网页、软件自己连好的名字（<label for>、标题控件）。"""
    t = attr(el, "AXTitleUIElement")
    return "" if t is None else labels.clean(_text(attr(t, "AXValue")) or _text(attr(t, "AXTitle")) or _text(attr(t, "AXDescription")) or first_text(attr(t, "AXChildren"), time.perf_counter() + 0.02))


def walk(root, screen: Tuple[float, float], budget: float = 0.35, limit: int = 160, popup: bool = False, texts: Optional[list] = None, frames: Optional[list] = None) -> List[Node]:
    """一层一层往里看，收能点、能填的控件。到时间或够数就停；看不见的（屏幕外、被滚走的）不收。
    texts、frames：路过的字、有名字的一圈（“性别”），连位置记下来，给没名字的框找名字用；本来就要看它们，不多问系统。"""
    end = time.perf_counter() + budget
    out: List[Node] = []
    queue = [(root, (0.0, 0.0, screen[0], screen[1]), popup, 0)]
    i = 0
    while i < len(queue) and len(out) < limit and time.perf_counter() < end:
        el, clip, pop, depth = queue[i]
        i += 1
        err, vals = AX.AXUIElementCopyMultipleAttributeValues(el, _ATTRS, 0, None)
        if err != 0 or vals is None:
            continue
        role, sub, title, desc, value, pos, size, enabled, kids, hint, rows = vals
        role, sub = _text(role), _text(sub)
        p, s = _pair(pos, AX.kAXValueCGPointType) if not isinstance(pos, str) else None, \
            _pair(size, AX.kAXValueCGSizeType) if not isinstance(size, str) else None
        inner = clip
        if p and s:
            x0, y0, x1, y1 = max(clip[0], p[0]), max(clip[1], p[1]), min(clip[2], p[0] + s[0]), min(clip[3], p[1] + s[1])
            seen = x1 - x0 >= 3 and y1 - y0 >= 3
            if not seen and s[0] > 0 and s[1] > 0 and role not in ("AXGroup", "AXWebArea", "AXUnknown"):
                continue
            if role in ("AXWindow", "AXScrollArea", "AXSheet"):
                inner = (x0, y0, x1, y1)
            pop = pop or role in ("AXSheet", "AXMenu") or sub in ("AXDialog", "AXSystemDialog")
            kind = "tab" if sub == "AXTabButton" else ROLES.get(role)
            if role == "AXIncrementor" and s[0] >= 40 and s[0] > 1.5 * s[1]:      # 网页里填数字的框也叫这个；真的上下小箭头很窄
                kind = "edit"
            if texts is not None and role == "AXStaticText" and seen:
                texts.append((_text(value) or _text(title) or _text(desc), (x0, y0, x1 - x0, y1 - y0)))
            elif frames is not None and role in ("AXGroup", "AXRadioGroup") and seen and (_text(title) or _text(desc)):
                frames.append((_text(title) or _text(desc), (x0, y0, x1 - x0, y1 - y0)))
            if kind and seen and kids is not None:
                box = kind in labels.FIELDS
                label = _text(title) or _text(desc) or (_label_of(el) if box and time.perf_counter() < end else "") or _text(hint) or (_text(value)[:60] if kind in ("link", "menuitem", "combobox") else "")
                if not label and kind in ("listitem", "link", "button", "menuitem"):
                    label = first_text(kids, end)
                if label or box:
                    secure = role == "AXSecureTextField" or sub == "AXSecureTextField"
                    out.append(Node(kind, label[:120], (x0, y0, x1 - x0, y1 - y0), enabled is not False and enabled != 0, secure,
                                    role == "AXTextArea", pop, "" if secure or kind not in ("edit", "searchbox", "combobox") else _text(value)[:200], el if box else None, _text(hint)[:80] if box else ""))
        if depth < 40:
            use = rows if isinstance(rows, (list, tuple)) and len(rows) else kids      # 长表格只看露出来的那几行
            if hasattr(use, "__iter__") and not isinstance(use, str):
                queue.extend((k, inner, pop, depth + 1) for k in list(use)[:400])
    return out


def first_text(kids, end: float, depth: int = 3) -> str:
    """一行、一个图标按钮自己没名字时，拿里面的第一段字当名字。"""
    if not hasattr(kids, "__iter__") or isinstance(kids, str):
        return ""
    for k in list(kids)[:6]:
        if time.perf_counter() > end:
            return ""
        err, v = AX.AXUIElementCopyMultipleAttributeValues(k, ["AXTitle", "AXValue", "AXDescription", "AXChildren"], 0, None)
        if err != 0 or v is None:
            continue
        got = _text(v[0]) or _text(v[1]) or _text(v[2]) or (first_text(v[3], end, depth - 1) if depth > 0 else "")
        if got:
            return got
    return ""


# ---------------------------------------------------------------- 窗口和标签页

@dataclass
class Win:
    handle: int
    pid: int
    app: str
    title: str
    el: object
    minimized: bool = False


@dataclass
class Handles:
    """窗口没有公开的编号，自己发一个：同一个窗口每次拿到同一个号。"""
    items: Dict[int, Tuple[int, object]] = field(default_factory=dict)
    last: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def of(self, pid: int, el) -> int:
        with self.lock:
            for h, (p, e) in self.items.items():
                if p == pid and e == el:
                    return h
            self.last += 1
            self.items[self.last] = (pid, el)
            if len(self.items) > 300:
                self.items.pop(next(iter(self.items)))
            return self.last

    def get(self, handle: int):
        return self.items.get(int(handle or 0))


HANDLES = Handles()


def _app_windows(app) -> list:
    """一个软件的窗口。全屏的窗口在另一个桌面上时系统给的是空清单，再问一下它的主窗口。"""
    got = list(attr(app, "AXWindows") or [])
    for k in ("AXMainWindow", "AXFocusedWindow") if not got else ():
        el = attr(app, k)
        if el is not None and el not in got:
            got.append(el)
    return got


_SPACES: dict = {}


def spaces() -> Optional[Tuple[int, List[bool]]]:
    """调度中心里从左到右有哪些桌面、现在在哪个：(第几个，每个是不是普通桌面)。系统没有公开的接口，读不到就返回 None。"""
    if not _SPACES:
        import objc
        from Foundation import NSBundle      # 不用 objc.loadBundle：它会把全部类翻一遍，第一次要等一秒
        kit, got = NSBundle.bundleWithPath_("/System/Library/PrivateFrameworks/SkyLight.framework"), {}
        if kit is None or not kit.load():
            return None
        objc.loadBundleFunctions(kit, got, [("CGSMainConnectionID", b"i"), ("CGSGetActiveSpace", b"Qi"),
                                            ("CGSCopyManagedDisplaySpaces", b"@i", "", {"retval": {"already_retained": True}})])      # Copy 来的归我们放，不说明就一直漏
        _SPACES.update(got)
    if len(_SPACES) < 3:
        return None
    from . import tidy
    with tidy():      # 切一次要连着看好多眼，临时对象看完就还
        me = _SPACES["CGSMainConnectionID"]()
        now = int(_SPACES["CGSGetActiveSpace"](me))
        for screen in _SPACES["CGSCopyManagedDisplaySpaces"](me) or ():      # 每块屏幕各有一排
            row = [(int(s.get("ManagedSpaceID") or 0), int(s.get("type") or 0) == 0) for s in screen.get("Spaces") or ()]
            if now in [i for i, _ in row]:
                return [i for i, _ in row].index(now), [plain for _, plain in row]
    return None


def desk_keys_on() -> bool:
    """系统设置里“向左 / 向右移动一个空间”的快捷键是不是开着（没动过就是开着）。"""
    from Foundation import NSUserDefaults
    keys = (NSUserDefaults.standardUserDefaults().persistentDomainForName_("com.apple.symbolichotkeys") or {}).get("AppleSymbolicHotKeys") or {}
    return all(bool((keys.get(k) or {}).get("enabled", True)) for k in ("79", "81"))


def windows(limit: int = 24) -> List[Win]:
    """全部软件的窗口，最上面的在前，收进程序坞的在后。"""
    order = onscreen_windows()
    pids = list(dict.fromkeys(w["pid"] for w in order))
    for r in running_apps():
        if r.activationPolicy() == 0 and int(r.processIdentifier()) not in pids and not is_self(str(r.localizedName() or ""), int(r.processIdentifier())):
            pids.append(int(r.processIdentifier()))
    found: List[Win] = []
    for pid in pids:
        app = app_name(pid)
        ref = AX.AXUIElementCreateApplication(pid)
        AX.AXUIElementSetMessagingTimeout(ref, 0.25)
        for el in _app_windows(ref):
            if _text(attr(el, "AXSubrole")) not in ("AXStandardWindow", "AXDialog", "AXFloatingWindow"):
                continue
            title = window_title(el) or app
            found.append(Win(HANDLES.of(pid, el), pid, app, title, el, bool(attr(el, "AXMinimized"))))

    def rank(w: Win) -> int:
        if w.minimized:
            return 10_000
        b = box_of(w.el)
        for i, o in enumerate(order):
            if o["pid"] == w.pid and b and all(abs(a - c) <= 3 for a, c in zip(b, o["box"])):
                return i
        return 5_000
    return sorted(found, key=rank)[:limit]


def tab_strip(win) -> List[Tuple[object, str, bool]]:
    """浏览器窗口的标签页 → [(控件, 标题, 是不是正显示)]。"""
    todo, seen = [(win, 0)], 0
    while todo and seen < 400:
        el, depth = todo.pop(0)
        seen += 1
        err, v = AX.AXUIElementCopyMultipleAttributeValues(el, ["AXRole", "AXChildren", "AXTabs"], 0, None)
        if err != 0 or v is None:
            continue
        role, kids, tabs = v
        if role in ("AXWebArea", "AXOutline", "AXTable"):      # 网页正文、Safari 边栏：又大又没有标签栏
            continue
        kids = list(kids) if hasattr(kids, "__iter__") and not isinstance(kids, str) else []
        # 新版 Safari 的标签栏不再是 AXTabGroup：一个普通的组，里面一排“标签按钮”
        if role == "AXTabGroup" or role == "AXOpaqueProviderGroup" and any(_text(attr(k, "AXSubrole")) == "AXTabButton" for k in kids[:3]):
            items = list(tabs) if hasattr(tabs, "__iter__") and not isinstance(tabs, str) else kids
            out = []
            for t in items:
                if _text(attr(t, "AXRole")) != "AXRadioButton":
                    continue
                on = attr(t, "AXValue")
                out.append((t, _text(attr(t, "AXTitle")) or _text(attr(t, "AXDescription")), bool(on) if isinstance(on, (int, bool)) else False))
            if out:
                return out
        if depth < 9:
            todo.extend((k, depth + 1) for k in kids[:60])
    return []


def _close_action(tab) -> str:
    """新版 Safari 的标签上没有关闭按钮，只登记了一个叫“关闭标签页”的动作。"""
    err, names = AX.AXUIElementCopyActionNames(tab, None)
    return next((str(n) for n in names or [] if re.match(r"Name:\s*(?:关闭|關閉|Close)", str(n), re.I)), "") if err == 0 else ""


def close_tab(tab) -> bool:
    act = _close_action(tab)
    if act and press(tab, act):
        return True
    return any(press(k) for k in attr(tab, "AXChildren") or [] if _text(attr(k, "AXRole")) == "AXButton") or press(tab, "AXClose")


def web_url(win) -> str:
    doc = _text(attr(win, "AXDocument"))
    if doc.startswith("http"):
        return doc
    todo, n = [(win, 0)], 0
    while todo and n < 300:
        el, depth = todo.pop(0)
        n += 1
        if _text(attr(el, "AXRole")) == "AXWebArea":
            u = attr(el, "AXURL")
            return str(u.absoluteString()) if u is not None and hasattr(u, "absoluteString") else str(u or "")
        if depth < 12:
            todo.extend((k, depth + 1) for k in list(attr(el, "AXChildren") or [])[:40])
    return ""


def raise_window(pid: int, el, wait: float = 0.8) -> bool:
    """拿到最前面并核对。"""
    if el is not None:
        if attr(el, "AXMinimized"):
            set_attr(el, "AXMinimized", False)
        press(el, "AXRaise")
        set_attr(el, "AXMain", True)
    app = AX.AXUIElementCreateApplication(pid)
    set_attr(app, "AXFrontmost", True)
    r = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if r is not None:
        r.activateWithOptions_(2)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if front_app()[0] == pid:
            return True
        time.sleep(0.02)
    return False


def _pids_of(app: str) -> List[int]:
    """这个软件（名字或 .app 路径）现在的进程号。每次现问系统：NSWorkspace 那张表在没有事件循环的进程里是旧的。"""
    from AppKit import NSBundle, NSWorkspace
    path = app if app.startswith("/") else NSWorkspace.sharedWorkspace().fullPathForApplication_(app)
    bid = NSBundle.bundleWithPath_(str(path)).bundleIdentifier() if path and NSBundle.bundleWithPath_(str(path)) is not None else None
    if not bid:
        return []
    return [int(a.processIdentifier()) for a in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bid) if not a.isTerminated()]


def copies(path: str) -> List[Tuple[int, str]]:
    """跟这一份是同一个软件、正开着的：[(进程号, 从哪开的)]。装好的和安装盘里的旧版算同一个软件。"""
    rs = [(p, NSRunningApplication.runningApplicationWithProcessIdentifier_(p)) for p in _pids_of(path)]
    return [(p, str(r.bundleURL().path())) for p, r in rs if r is not None and r.bundleURL() is not None]


def gone(pid: int) -> bool:
    """这个进程真没了。不看 isTerminated：没有事件循环的进程里它不会更新。"""
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True
    except PermissionError:
        return False


def quit_app(pid: int, wait: float = 3.0) -> bool:
    """跟点菜单里的“退出”一样，绝不强制：没保存的它自己会问。真退了才返回 True。"""
    r = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if r is None or not r.terminate():
        return gone(pid)
    end = time.monotonic() + wait
    while not gone(pid):
        if time.monotonic() >= end:
            return False
        time.sleep(0.03)
    return True


def bring_app(app: str, wait: float = 3.0, stop=None) -> bool:
    """把刚打开的软件拿到最前面，并且真看得见它的窗口才算数。

    不用 AppleScript 的 activate：第一次碰一个软件时系统会弹窗问“允许控制吗”，没人点就一直卡着。"""
    end = time.monotonic() + wait
    while True:
        for pid in _pids_of(app):
            win = front_window(pid)
            if win is None:
                continue
            raise_window(pid, win, 0.4)
            if front_app()[0] == pid and any(w["pid"] == pid for w in onscreen_windows()):
                return True
        if time.monotonic() >= end or stop is not None and stop():
            return False
        time.sleep(0.08)


def work_area(box: Optional[Box]) -> Box:
    """窗口所在屏幕去掉菜单栏和程序坞后的范围（左上角为原点）。"""
    screens = list(NSScreen.screens())
    top = screens[0].frame().size.height
    def area(s):
        f = s.visibleFrame()
        return f.origin.x, top - f.origin.y - f.size.height, f.size.width, f.size.height
    if box:
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        for s in screens:
            f = s.frame()
            if f.origin.x <= cx < f.origin.x + f.size.width and top - f.origin.y - f.size.height <= cy < top - f.origin.y:
                return area(s)
    return area(screens[0])


def areas() -> List[Box]:
    """每块屏幕去掉菜单栏和程序坞后的范围。"""
    return [work_area((f.origin.x + f.size.width / 2, NSScreen.screens()[0].frame().size.height - f.origin.y - f.size.height / 2, 0, 0)) for f in (s.frame() for s in NSScreen.screens())]


def put_window(el, x: float, y: float, w: float, h: float) -> None:
    pos = AX.AXValueCreate(AX.kAXValueCGPointType, Quartz.CGPointMake(x, y))
    size = AX.AXValueCreate(AX.kAXValueCGSizeType, Quartz.CGSizeMake(w, h))
    err, pid = AX.AXUIElementGetPid(el, None)
    app = AX.AXUIElementCreateApplication(pid) if err == 0 else None
    slow = app is not None and bool(attr(app, "AXEnhancedUserInterface"))      # 开着它，窗口是带动画挪的，后一条会把前一条盖掉：大小就没变
    if slow:
        set_attr(app, "AXEnhancedUserInterface", False)
    try:
        set_attr(el, "AXSize", size)
        set_attr(el, "AXPosition", pos)
        set_attr(el, "AXSize", size)      # 原来的位置放不下这么大时，第一次会被截短
    finally:
        if slow:
            set_attr(app, "AXEnhancedUserInterface", True)


# ---------------------------------------------------------------- 访达里选中了什么

def _path_of(el, depth: int = 0) -> Optional[str]:
    url = attr(el, "AXURL")
    if url is not None and url.isFileURL():
        real = url.filePathURL()
        return str(real.path()) if real is not None else None
    for kid in (attr(el, "AXChildren") or [])[:4] if depth < 3 else []:
        got = _path_of(kid, depth + 1)
        if got:
            return got
    return None


def finder_pid() -> int:
    runs = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.apple.finder")
    return int(runs[0].processIdentifier()) if runs else 0


def finder_selection(pid: int) -> Optional[Tuple[Optional[str], List[str]]]:
    """(眼前这个文件夹, 选中的)。从窗口上读，不用另外要“控制访达”的权限；看不出来返回 None。"""
    app = AX.AXUIElementCreateApplication(int(pid))
    el = attr(app, "AXFocusedUIElement")
    for _ in range(4):
        if el is None:
            break
        chosen = attr(el, "AXSelectedRows") or attr(el, "AXSelectedChildren") or []
        paths = [p for p in (_path_of(x) for x in list(chosen)[:200]) if p]
        if paths:
            return paths[0].rstrip("/").rpartition("/")[0] or "/", list(dict.fromkeys(paths))
        el = attr(el, "AXParent")
    win = attr(app, "AXFocusedWindow")
    here = _folder_of(win) if win is not None else None
    return (here, []) if here else None


def _folder_of(win) -> Optional[str]:
    """这个访达窗口开着哪个文件夹：看里面随便一样东西在哪。空文件夹看不出来，返回 None。"""
    from Foundation import NSFileManager
    title = window_title(win)
    todo = [(win, 0)]
    while todo and title:
        el, d = todo.pop(0)
        if el is None or attr(el, "AXIdentifier") == "sidebar" or attr(el, "AXRole") in ("AXToolbar", "AXMenuButton", "AXButton"):
            continue
        rows = attr(el, "AXRows") or (attr(el, "AXChildren") if attr(el, "AXRole") == "AXList" else None)
        first = next((p for p in (_path_of(x) for x in list(rows or [])[:3]) if p), None)
        here = first.rstrip("/").rpartition("/")[0] if first else ""
        if here and title in (here.rpartition("/")[2], str(NSFileManager.defaultManager().displayNameAtPath_(here))):      # 边栏里也有带地址的，名字对得上窗口标题才算
            return here
        todo += [(k, d + 1) for k in (attr(el, "AXChildren") or [])[:12]] if d < 7 and not first else []
    return None


def finder_folders() -> List[dict]:
    """访达开着的文件夹，最前面的排第一；front 是访达正在最前面。"""
    pid = finder_pid()
    if not pid:
        return []
    is_top = front_app()[0] == pid
    out: List[dict] = []
    for win in list(attr(AX.AXUIElementCreateApplication(pid), "AXWindows") or [])[:8]:
        path = _folder_of(win)
        if path:
            out.append({"title": window_title(win), "path": path, "selected": [], "hwnd": 0, "z": len(out), "front": is_top and not out})
    return out


# ---------------------------------------------------------------- 焦点里的字、粘贴

def box_text(el, role: str) -> Tuple[bool, Optional[str]]:
    """(这个框还在不在, 里面是什么)。勾着的是 "1"，没勾的是 "0"；密码框、半勾的说不上来，是 None。"""
    AX.AXUIElementSetMessagingTimeout(el, 0.3)
    err, v = AX.AXUIElementCopyMultipleAttributeValues(el, ["AXRole", "AXSubrole", "AXValue"], 0, None)
    if err != 0 or v is None or not _text(v[0]):
        return False, None
    if "AXSecureTextField" in (_text(v[0]), _text(v[1])):
        return True, None
    v = v[2]
    if role in labels.TICKS:
        return True, {0: "0", 1: "1"}.get(int(v)) if isinstance(v, (int, float)) else None
    return True, v if isinstance(v, str) else str(int(v) if v == int(v) else v) if isinstance(v, (int, float)) else None


HELD = 0      # 认准的那个窗口是哪个进程的：问“光标在哪”时问它，不问他正在用的软件


def focused():
    if HELD:
        return attr(AX.AXUIElementCreateApplication(HELD), "AXFocusedUIElement")
    err, el = AX.AXUIElementCopyAttributeValue(AX.AXUIElementCreateSystemWide(), "AXFocusedUIElement", None)
    return el if err == 0 else None


def focused_value() -> Optional[str]:
    """正在打字的那个框里有什么；密码框和读不到的返回 None。"""
    el = focused()
    if el is None or _text(attr(el, "AXSubrole")) == "AXSecureTextField" or _text(attr(el, "AXRole")) == "AXSecureTextField":
        return None
    v = attr(el, "AXValue")
    return str(v) if isinstance(v, str) else None


def in_a_box() -> bool:
    """光标是不是在一个能打字的框里：是的话，按空格是往里打字。"""
    return _text(attr(focused(), "AXRole")) in ("AXTextArea", "AXTextField", "AXComboBox", "AXSearchField")


def focus_kind() -> str:
    """光标在什么里面（见 backends/base.py）。网页里的看它的类名，类名常写在外面一两层上。"""
    el = focused()
    role = _text(attr(el, "AXRole")) if el is not None else ""
    if secure_focus() or role in ("AXTextField", "AXComboBox", "AXSearchField"):
        return "field"
    if role == "AXWebArea":
        return "page"
    marks, up = _text(attr(el, "AXDescription")) if el is not None else "", el
    for _ in range(4):
        if up is None:
            break
        marks += " " + " ".join(str(c) for c in attr(up, "AXDOMClassList") or [])
        up = attr(up, "AXParent")
    if codebox.TERMINAL.search(marks):
        return "field"
    if codebox.EDITOR.search(marks) or codebox.NAMED.search(marks):
        return "code"
    err, all_names = AX.AXUIElementCopyAttributeNames(el, None) if el is not None else (1, None)
    return "text" if role == "AXTextArea" and err == 0 and not any(str(n).startswith("AXDOM") for n in all_names or []) else ""


def secure_focus() -> bool:
    el = focused()
    return el is not None and "AXSecureTextField" in (_text(attr(el, "AXSubrole")), _text(attr(el, "AXRole")))


def insert_text(text: str) -> bool:
    """把字直接放到光标处，不经过键盘和输入法（微信输入法这类开着拼音时，会把发过去的字截走）。
    读回来确实多了才算；网页里的框不这么写：网页自己收不到“有人打字了”的消息。"""
    el = focused()
    if el is None or _text(attr(el, "AXRole")) not in ("AXTextArea", "AXTextField", "AXComboBox", "AXSearchField"):
        return False
    err, names = AX.AXUIElementCopyAttributeNames(el, None)
    if err != 0 or any(str(n).startswith("AXDOM") for n in names or []):
        return False
    before = attr(el, "AXValue")
    if not isinstance(before, str) or not set_attr(el, "AXSelectedText", text):
        return False
    end = time.perf_counter() + 0.4
    while time.perf_counter() < end:
        now = attr(el, "AXValue")
        if isinstance(now, str) and now != before:
            return True
        time.sleep(0.02)
    return False


def drop_last(text: str) -> Optional[bool]:
    el = focused()
    now = focused_value()
    if el is None or now is None or not now.endswith(text) or any(str(n).startswith("AXDOM") for n in AX.AXUIElementCopyAttributeNames(el, None)[1] or []):
        return None
    size = lambda s: len(s.encode("utf-16-le")) // 2      # noqa: E731
    at = AX.AXValueCreate(AX.kAXValueCFRangeType, (size(now) - size(text), size(text)))
    if at is None or not set_attr(el, "AXSelectedTextRange", at) or not set_attr(el, "AXSelectedText", ""):
        return None
    return focused_value() == now[:-len(text)]


class Clipboard:
    """借剪贴板用一下，用完把他原来复制的东西原样放回去；中途他自己又复制了别的就不动。"""

    def __init__(self, pb=None):
        from AppKit import NSPasteboard
        self.pb = pb if pb is not None else NSPasteboard.generalPasteboard()

    def __enter__(self) -> "Clipboard":
        from AppKit import NSPasteboardItem
        self.kept = []
        for it in self.pb.pasteboardItems() or []:
            new = NSPasteboardItem.alloc().init()
            for t in it.types() or []:
                data = it.dataForType_(t)
                if data is not None:
                    new.setData_forType_(data, t)
            self.kept.append(new)
        self.mine = None      # 还没动过它
        return self

    def __exit__(self, *_exc) -> None:
        if self.mine is not None and self.pb.changeCount() == self.mine:
            self.pb.clearContents()
            if self.kept:
                self.pb.writeObjects_(self.kept)

    def put(self, text: str) -> bool:
        from AppKit import NSPasteboardItem
        item = NSPasteboardItem.alloc().init()
        item.setString_forType_(text, "public.utf8-plain-text")
        item.setString_forType_("", "org.nspasteboard.TransientType")      # 剪贴板历史一类的软件看到它就不记
        self.pb.clearContents()
        ok = bool(self.pb.writeObjects_([item]))
        self.mine = self.pb.changeCount()
        return ok

    def mark(self) -> None:
        self.was = self.pb.changeCount()

    def got(self, most_s: float) -> Optional[str]:
        end, s = time.monotonic() + most_s, None
        while s is None and time.monotonic() < end:
            time.sleep(0.02)
            if self.pb.changeCount() != self.was:      # 先清空、再放上来，中间差一小会儿
                s = self.pb.stringForType_("public.utf8-plain-text")
        if self.pb.changeCount() == self.was:
            return None
        self.mine = self.pb.changeCount()
        return str(s or "")


def with_clipboard(text: str, paste) -> bool:
    """借剪贴板贴一下。"""
    with Clipboard() as clip:
        if not clip.put(text):
            return False
        paste()
        time.sleep(0.3)      # 有的软件收到按键后过一会儿才来取
    return True


# ---------------------------------------------------------------- 图：压缩、认字

def _cgimage(data: bytes, w: int, h: int, channels: int):
    d = NSData.dataWithBytes_length_(data, len(data))
    p = Quartz.CGDataProviderCreateWithCFData(d)
    if channels == 1:
        return Quartz.CGImageCreate(w, h, 8, 8, w, Quartz.CGColorSpaceCreateDeviceGray(), 0, p, None, False, 0)
    return Quartz.CGImageCreate(w, h, 8, 32, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(), Quartz.kCGImageAlphaNoneSkipLast, p, None, False, 0)


def encode_jpeg(rgb, quality: int = 80) -> bytes:
    import numpy as np
    h, w = rgb.shape[:2]
    rgba = np.full((h, w, 4), 255, np.uint8)
    rgba[..., :3] = rgb
    out = NSMutableData.data()
    dst = Quartz.CGImageDestinationCreateWithData(out, "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImage(dst, _cgimage(rgba.tobytes(), w, h, 4), {Quartz.kCGImageDestinationLossyCompressionQuality: quality / 100.0})
    if not Quartz.CGImageDestinationFinalize(dst):
        raise OSError("JPEG 压缩失败")
    return bytes(out)


def recognize(gray) -> List[List[Tuple[str, Tuple[int, int, int, int]]]]:
    """系统自带的文字识别（本机、不联网）→ 每行 [(字, (左, 上, 右, 下)), …]，坐标是这张图上的像素。"""
    import Vision
    h, w = gray.shape
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(0)      # 0 = 精确档；快速档不认中文
    req.setRecognitionLanguages_(["zh-Hans", "en-US"])
    req.setUsesLanguageCorrection_(False)
    ok, err = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(_cgimage(gray.tobytes(), w, h, 1), {}).performRequests_error_([req], None)
    if not ok:
        raise OSError(f"文字识别失败：{err}")
    lines = []
    for ob in req.results() or []:
        top = ob.topCandidates_(1)
        if not top:
            continue
        t, words = top[0], []
        s, i = str(t.string()), 0
        while i < len(s):
            j = i + 1
            if s[i].isascii() and not s[i].isspace():      # 英文和数字按整个词，中文按单个字
                while j < len(s) and s[j].isascii() and not s[j].isspace():
                    j += 1
            if not s[i].isspace():
                r, _ = t.boundingBoxForRange_error_((i, j - i), None)
                b = r.boundingBox() if r is not None else ob.boundingBox()
                words.append((s[i:j], (int(b.origin.x * w), int((1 - b.origin.y - b.size.height) * h),
                                       int((b.origin.x + b.size.width) * w), int((1 - b.origin.y) * h))))
            i = j
        if words:
            lines.append(words)
    return lines
