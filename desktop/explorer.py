"""跨平台文件管理器 / 文件夹即时读取与打开工具（Windows / macOS / Linux，纯标准库）。

解决两类高频卡点：
1. “打开 XX 文件夹 / 下载文件夹 / 桌面文件夹 / 指定路径”直接毫秒级在文件管理器中打开并置前；
2. “把我现在打开的文件夹里的发布包发到小红书”——直接读取当前已打开的资源管理器 / Finder 窗口路径、
   选中文件以及目录内的图片 / 视频 / 文案文件清单（含正文前 600 字预览），让 Agent 1 次调用拿齐全部素材，
   不再瞎猜路径或耗几十秒跑零散脚本。
3. 原生支持 Arke 文件管理器（arke.exe，标题 “<目录名> - Arke”）：读 %APPDATA%\\Arke\\settings.json 的
   session_windows / session / recent 补齐完整路径与全部标签，与 Explorer 窗口按真实 Z 序合并；
   打开文件夹走系统默认文件管理器（os.startfile，绝不传 CREATE_NO_WINDOW）并强置前。
"""
from __future__ import annotations

import json
import ntpath
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi"})
TEXT_EXTS = frozenset({".md", ".txt", ".json"})

_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # 只用于后台 PowerShell 查询；打开文件夹绝不能用

ARKE_PROCESS = "arke.exe"
ARKE_TITLE_SUFFIX = " - Arke"
EXPLORER_CLASSES = frozenset({"cabinetwclass", "explorewclass"})
OPEN_FOLDER_TIMEOUT, OPEN_FOLDER_INTERVAL = 1.2, 0.08

FOLDER_ALIASES: Dict[str, Sequence[str]] = {
    "桌面": ("Desktop",), "桌面文件夹": ("Desktop",), "desktop": ("Desktop",),
    "下载": ("Downloads",), "下载文件夹": ("Downloads",), "downloads": ("Downloads",), "download": ("Downloads",),
    "文档": ("Documents",), "文档文件夹": ("Documents",), "我的文档": ("Documents",), "documents": ("Documents",),
    "图片": ("Pictures",), "图片文件夹": ("Pictures",), "我的图片": ("Pictures",), "pictures": ("Pictures",),
    "视频": ("Videos", "Movies"), "视频文件夹": ("Videos", "Movies"), "videos": ("Videos", "Movies"),
    "音乐": ("Music",), "音乐文件夹": ("Music",), "music": ("Music",),
    "主目录": ("",), "用户目录": ("",), "home": ("",),
    **{k: ("",) for k in ("个人文件夹", "我的个人文件夹", "用户文件夹", "主文件夹", "个人目录", "家目录")},
    **{k: ("Documents",) for k in ("文稿", "文稿文件夹", "我的文稿")}, **{k: ("Videos", "Movies") for k in ("影片", "影片文件夹")},
    "照片文件夹": ("Pictures",),
}

# 系统自己的几处，位置是固定的：直接开，不去硬盘里找
_PLACES = {"apps": ("/Applications", "shell:AppsFolder", "/usr/share/applications"), "bin": ("~/.Trash", "shell:RecycleBinFolder", "trash:///")}
_PLACE_NAMES = {**{k: "apps" for k in ("应用程序", "应用程序文件夹", "应用文件夹", "应用程序目录", "applications")},
                **{k: "bin" for k in ("废纸篓", "回收站", "垃圾桶", "垃圾箱", "废纸篓文件夹", "回收站文件夹", "trash", "recyclebin")}}
_OPENS = re.compile(r"^(?:请|麻烦|你|帮我|给我|直接|再)*(?:打开|开一?下|进入?|切到|去)(?:一下)?(?:我的)?(.{2,14}?)(?:吧|呗|啊|呀|看看|一下)*$")


def place(name: str, platform: Optional[str] = None) -> str:
    """“应用程序”“废纸篓”在这种系统上的地址；不是这几处就是空串。"""
    kind = _PLACE_NAMES.get(re.sub(r"\s", "", str(name or "")).lower())
    plat = platform or sys.platform
    return "" if kind is None else os.path.expanduser(_PLACES[kind][0 if plat == "darwin" else 1 if plat.startswith("win") else 2])


def names_place(name: str) -> bool:
    """说的是不是系统里人人都有的那几处：应用程序、下载、桌面、文稿、废纸篓……"""
    key = re.sub(r"\s", "", str(name or "")).lower()
    return key in FOLDER_ALIASES or key in _PLACE_NAMES


def opens_place(text: str) -> bool:
    """整句就是要打开其中一处。"""
    m = _OPENS.match(re.sub(r"[\s。.!！~～]+", "", str(text or "")))
    return m is not None and names_place(m[1])

_WIN_OPEN_EXPLORER_PS = r"""
$shell = New-Object -ComObject Shell.Application
$out = @()
foreach ($w in $shell.Windows()) {
    try {
        $url = [string]$w.LocationURL
        if ($url -like 'file:///*') {
            $path = [System.Uri]::new($url).LocalPath
            $sel = @()
            try { foreach ($it in $w.Document.SelectedItems()) { $sel += [string]$it.Path } } catch {}
            $out += [ordered]@{ title = [string]$w.LocationName; path = $path; selected = $sel; hwnd = [int64]$w.HWND }
        }
    } catch {}
}
ConvertTo-Json -InputObject @($out) -Depth 4 -Compress
"""

_MAC_OPEN_FINDER_AS = r'''
set out to ""
tell application "Finder"
  repeat with w in windows
    try
      set p to POSIX path of (target of w as alias)
      set n to name of w
      set out to out & n & tab & p & linefeed
    end try
  end repeat
end tell
return out
'''


_SHELL_FOLDERS = {"Desktop": "Desktop", "Documents": "Personal", "Pictures": "My Pictures", "Videos": "My Video", "Music": "My Music",
                  "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}"}
_known: Dict[str, Optional[Path]] = {}


def _xdg_folder(name: str, conf: Optional[Path] = None) -> Optional[Path]:
    """Linux 登记在 user-dirs.dirs 里：中文系统上是“~/下载”，不是“~/Downloads”。"""
    key = {"Downloads": "DOWNLOAD"}.get(name, name.upper())
    try:
        text = (conf or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "user-dirs.dirs").read_text("utf-8", "replace")
    except OSError:
        return None
    m = re.search(rf'^\s*XDG_{key}_DIR="(.+?)"', text, re.M)
    p = Path(m[1].replace("$HOME", str(Path.home()))) if m else None
    return p if p is not None and p.is_dir() else None


def known_folder(name: str) -> Optional[Path]:
    """系统里登记的真实位置：很多人把桌面、下载、文档搬到了 D 盘，用户目录下的只是空壳。"""
    if name not in _SHELL_FOLDERS:
        return None
    if sys.platform.startswith("linux"):
        return _xdg_folder(name)
    if not sys.platform.startswith("win"):
        return None
    if name not in _known:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                p = Path(os.path.expandvars(str(winreg.QueryValueEx(k, _SHELL_FOLDERS[name])[0])))
            _known[name] = p if p.is_dir() else None
        except (OSError, ImportError):
            _known[name] = None
    return _known[name]


def resolve_folder_path(query: str, home: Optional[Path] = None) -> Optional[Path]:
    """把常见中文/英文文件夹别名或路径解析成存在的本地目录；找不到返回 None。"""
    raw = (query or "").strip().strip("\"'“”「」")
    if not raw:
        return None
    base = home or Path.home()
    key = raw.lower().replace(" ", "")
    for suffix in ("目录",):
        if key.endswith(suffix) and key not in FOLDER_ALIASES:
            key = key[:-len(suffix)]
    at = place(key) if home is None else ""
    if at.startswith("/"):
        return Path(at)
    if key in FOLDER_ALIASES:
        real = known_folder(FOLDER_ALIASES[key][0]) if home is None else None
        if real is not None:
            return real
        for rel in FOLDER_ALIASES[key]:
            cand = base / rel if rel else base
            if cand.is_dir():
                return cand
        rel0 = FOLDER_ALIASES[key][0]
        return (base / rel0) if rel0 else base
    p = Path(os.path.expanduser(raw))
    if p.is_dir():
        return p
    # 尝试在常见用户根目录下按目录名模糊找一级子目录（如“打开壁纸文件夹”→ Desktop/壁纸 或 Downloads/壁纸）
    clean = raw
    for tail in ("文件夹", "目录"):
        if clean.endswith(tail) and len(clean) > len(tail):
            clean = clean[:-len(tail)].strip()
    if clean and not any(ch in clean for ch in ("/", "\\", ":")):
        low = clean.lower()
        for root in (*((known_folder(n) for n in ("Desktop", "Downloads", "Documents")) if home is None else ()),
                     base / "Desktop", base / "Downloads", base / "Documents", base):
            if root is None or not root.is_dir():
                continue
            try:
                for child in root.iterdir():
                    if child.is_dir() and (child.name.lower() == low or low in child.name.lower()):
                        return child
            except OSError:
                continue
    return None


def parse_windows_explorer_json(text: str) -> List[dict]:
    s = (text or "").strip()
    if not s:
        return []
    try:
        data = json.loads(s)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    out: List[dict] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        sel = item.get("selected") or []
        if isinstance(sel, str):
            sel = [sel]
        out.append({
            "title": str(item.get("title") or Path(str(item["path"])).name),
            "path": str(item["path"]),
            "selected": [str(x) for x in sel if x],
            "hwnd": int(item.get("hwnd") or 0),
        })
    return out


def parse_macos_finder_lines(text: str) -> List[dict]:
    out: List[dict] = []
    for line in (text or "").splitlines():
        if "\t" not in line:
            continue
        title, path = line.split("\t", 1)
        path = path.strip()
        if path:
            out.append({"title": title.strip() or Path(path).name, "path": path, "selected": [], "hwnd": 0})
    return out


# ---------------------------------------------------------------- Arke 文件管理器（%APPDATA%\Arke\settings.json）

def _path_name(path: str) -> str:
    """跨平台取目录名（同时认 / 和 \\，去掉末尾分隔符；盘符根目录返回 'E:'）。"""
    p = str(path or "").rstrip("\\/")
    name = re.split(r"[\\/]", p)[-1] if p else ""
    return name


def _norm_path(path: str) -> str:
    p = str(path or "").strip().rstrip("\\/")
    return ntpath.normcase(ntpath.normpath(p)) if p else ""


def _tab_path(tab: Any) -> str:
    """Arke 标签 {"panes": [...], "active_pane": i} → 当前活动 pane 路径（兼容直接是字符串 / {"path": ...}）。"""
    if isinstance(tab, str):
        return tab
    if not isinstance(tab, dict):
        return ""
    panes = tab.get("panes")
    if isinstance(panes, list) and panes:
        try:
            idx = int(tab.get("active_pane") or 0)
        except (TypeError, ValueError):
            idx = 0
        idx = idx if 0 <= idx < len(panes) else 0
        pane = panes[idx]
        if isinstance(pane, dict):
            pane = pane.get("path") or ""
        return str(pane or "")
    return str(tab.get("path") or "")


def _parse_arke_window(win: Any) -> Optional[dict]:
    if not isinstance(win, dict):
        return None
    raw_tabs = win.get("tabs") if isinstance(win.get("tabs"), list) else []
    tabs = [p for p in (_tab_path(t) for t in raw_tabs) if p]
    if not tabs:
        return None
    try:
        active = int(win.get("active") or 0)
    except (TypeError, ValueError):
        active = 0
    active_path = _tab_path(raw_tabs[active]) if 0 <= active < len(raw_tabs) else ""
    return {"active_path": active_path or tabs[0], "tabs": tabs}


def parse_arke_settings(data: Any) -> dict:
    """解析 Arke settings.json → {open_folders_in_arke, windows:[{active_path, tabs}], active_paths, all_tabs, recent}。

    windows 先列 session_windows（每个窗口一项），再补 session（与已有窗口活动路径重复则跳过）。纯函数，可离线测试。"""
    out = {"open_folders_in_arke": False, "windows": [], "active_paths": [], "all_tabs": [], "recent": []}
    if not isinstance(data, dict):
        return out
    out["open_folders_in_arke"] = bool(data.get("open_folders_in_arke"))
    wins: List[dict] = []
    sw = data.get("session_windows")
    for w in (sw if isinstance(sw, list) else []):
        parsed = _parse_arke_window(w)
        if parsed:
            wins.append(parsed)
    sess = _parse_arke_window(data.get("session"))
    if sess and all(_norm_path(sess["active_path"]) != _norm_path(w["active_path"]) for w in wins):
        wins.append(sess)
    out["windows"] = wins
    seen_a, seen_t = set(), set()
    for w in wins:
        key = _norm_path(w["active_path"])
        if key and key not in seen_a:
            seen_a.add(key)
            out["active_paths"].append(w["active_path"])
        for t in w["tabs"]:
            tk = _norm_path(t)
            if tk and tk not in seen_t:
                seen_t.add(tk)
                out["all_tabs"].append(t)
    rec = data.get("recent")
    out["recent"] = [str(r) for r in (rec if isinstance(rec, list) else []) if isinstance(r, str) and r.strip()]
    return out


def arke_settings_path(env: Optional[Dict[str, str]] = None) -> Optional[Path]:
    env = os.environ if env is None else env
    appdata = env.get("APPDATA")
    return Path(appdata) / "Arke" / "settings.json" if appdata else None


def load_arke_settings(path: Optional[Path] = None) -> dict:
    """读取并解析 Arke settings.json；不存在 / 读写竞争 / 格式坏了都返回空解析结果，不抛错。"""
    p = path or arke_settings_path()
    if p is None or not p.is_file():
        return parse_arke_settings(None)
    for _ in range(2):  # Arke 实时写入，偶尔读到半截文件：重试一次
        try:
            return parse_arke_settings(json.loads(p.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError):
            time.sleep(0.01)
    return parse_arke_settings(None)


def arke_title_folder(title: str) -> Optional[str]:
    """“宣传发布包_Social - Arke” → “宣传发布包_Social”；不是 Arke 标题返回 None。"""
    t = str(title or "").strip()
    if t.endswith(ARKE_TITLE_SUFFIX):
        return t[:-len(ARKE_TITLE_SUFFIX)].strip() or None
    return None


def is_arke_window(win: dict) -> bool:
    proc = str(win.get("process") or "").lower()
    if proc:
        return proc == ARKE_PROCESS or proc == "arke"
    return arke_title_folder(str(win.get("title") or "")) is not None


def is_explorer_window(win: dict) -> bool:
    return str(win.get("class") or "").lower() in EXPLORER_CLASSES


def match_arke_folder(name: str, settings: dict, used: Optional[set] = None) -> Optional[dict]:
    """按窗口标题里的目录名，在 Arke 会话里找完整路径与全部标签：
    未占用窗口的活动路径 → 任一窗口活动路径 → 任一标签路径 → recent。找不到返回 None。"""
    key = str(name or "").strip().casefold()
    if not key:
        return None
    used = used if used is not None else set()
    wins = settings.get("windows") or []
    same = [i for i, w in enumerate(wins) if _path_name(w["active_path"]).casefold() == key]
    if same:
        i = next((j for j in same if j not in used), same[0])  # 多个同名窗口时依次分配
        used.add(i)
        return {"path": wins[i]["active_path"], "tabs": list(wins[i]["tabs"]), "source": "session"}
    for i, w in enumerate(wins):
        for t in w["tabs"]:
            if _path_name(t).casefold() == key:
                used.add(i)
                return {"path": t, "tabs": list(w["tabs"]), "source": "tab"}
    for r in settings.get("recent") or []:
        if _path_name(r).casefold() == key:
            return {"path": r, "tabs": [r], "source": "recent"}
    return None


def _enum_windows_win32() -> List[dict]:
    """ctypes EnumWindows：按真实 Z 序（最靠前在前）列出可见、有标题的顶层窗口 {hwnd,title,class,process,z}。
    只对文件管理器候选（Arke 标题 / CabinetWClass）查进程名，整个枚举通常 <10ms。非 Windows 返回 []。"""
    if not sys.platform.startswith("win"):
        return []
    try:
        import ctypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        vp = ctypes.c_void_p
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_int, vp, ctypes.c_ssize_t)
        u.EnumWindows.argtypes, u.EnumWindows.restype = [enum_proc, ctypes.c_ssize_t], ctypes.c_int
        u.IsWindowVisible.argtypes, u.IsWindowVisible.restype = [vp], ctypes.c_int
        u.IsIconic.argtypes, u.IsIconic.restype = [vp], ctypes.c_int
        u.GetWindowTextLengthW.argtypes, u.GetWindowTextLengthW.restype = [vp], ctypes.c_int
        u.GetWindowTextW.argtypes, u.GetWindowTextW.restype = [vp, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int
        u.GetClassNameW.argtypes, u.GetClassNameW.restype = [vp, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [vp, ctypes.POINTER(ctypes.c_ulong)]
        u.GetWindowThreadProcessId.restype = ctypes.c_ulong
        k.OpenProcess.argtypes, k.OpenProcess.restype = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong], vp
        k.CloseHandle.argtypes = [vp]
        k.QueryFullProcessImageNameW.argtypes = [vp, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    except (OSError, AttributeError):
        return []

    def proc_name(pid: int) -> str:
        try:
            import psutil  # type: ignore
            return psutil.Process(pid).name()
        except Exception:
            pass
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(520)
            n = ctypes.c_ulong(520)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return ntpath.basename(buf.value)
            return ""
        finally:
            k.CloseHandle(h)

    out: List[dict] = []

    def cb(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return 1
        n = u.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return 1
        tb = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, tb, n + 1)
        cb_ = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cb_, 256)
        title, cls = tb.value, cb_.value
        rec = {"hwnd": int(hwnd or 0), "title": title, "class": cls, "process": "", "z": len(out),
               "minimized": bool(u.IsIconic(hwnd))}
        if title.endswith(ARKE_TITLE_SUFFIX) or cls.lower() in EXPLORER_CLASSES:
            pid = ctypes.c_ulong(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            rec["process"] = proc_name(pid.value)
        out.append(rec)
        return 1

    try:
        u.EnumWindows(enum_proc(cb), 0)
    except OSError:
        return out
    return out


def arke_open_folders(windows: Sequence[dict], settings: dict) -> List[dict]:
    """把可见 Arke 窗口（标题 “<目录名> - Arke”）与 settings 会话匹配成完整路径 + 全部标签。纯函数。"""
    out: List[dict] = []
    used: set = set()
    for w in windows:
        name = arke_title_folder(str(w.get("title") or ""))
        if not name or not is_arke_window(w):
            continue
        hit = match_arke_folder(name, settings, used)
        if hit is None:
            continue
        out.append({"title": name, "path": hit["path"], "selected": [], "hwnd": int(w.get("hwnd") or 0),
                    "app": "arke", "tabs": hit["tabs"], "match": hit["source"], "z": int(w.get("z", 10 ** 6))})
    return out


def merge_open_folders(arke: Sequence[dict], explorer_wins: Sequence[dict], windows: Sequence[dict]) -> List[dict]:
    """合并 Arke 与 Explorer 窗口，按真实 Z 序排序（当前最靠前的文件管理器窗口排第 0 位）。纯函数。"""
    zmap = {int(w.get("hwnd") or 0): int(w.get("z", 10 ** 6)) for w in windows if w.get("hwnd")}
    merged: List[dict] = []
    for e in explorer_wins:
        item = dict(e)
        item.setdefault("app", "explorer")
        item["z"] = zmap.get(int(item.get("hwnd") or 0), 10 ** 6)
        merged.append(item)
    for a in arke:
        item = dict(a)
        item["z"] = zmap.get(int(item.get("hwnd") or 0), int(item.get("z", 10 ** 6)))
        merged.append(item)
    merged.sort(key=lambda it: it["z"])  # 稳定排序：同 Z 保持原顺序
    return merged


def list_open_folders(
    platform_name: Optional[str] = None,
    runner: Optional[Callable[[Sequence[str]], str]] = None,
    window_lister: Optional[Callable[[], List[dict]]] = None,
    arke_settings: Optional[dict] = None,
) -> List[dict]:
    """列出当前屏幕已打开的文件管理器窗口路径与选中项（Win / macOS / Linux 通用）。

    Windows：ctypes 枚举顶层窗口拿真实 Z 序 → 可见 Arke 窗口按标题 + settings.json 会话补齐完整路径与标签（app=arke）；
    只有存在 Explorer 窗口（CabinetWClass）时才去问它（app=explorer）：直接问，几毫秒；问不出来才开 PowerShell。
    窗口枚举不可用（如注入了 runner 的离线测试）时退回原来的 Explorer 查询。"""
    plat = (platform_name or sys.platform).lower()

    def _run(cmd: Sequence[str]) -> str:
        if runner is not None:
            return runner(cmd)
        r = subprocess.run(
            list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, creationflags=_HIDDEN,
        )
        return r.stdout if r.returncode == 0 else ""

    if plat.startswith("win"):
        if window_lister is not None:
            windows = list(window_lister() or [])
        elif runner is None:
            windows = _enum_windows_win32()
        else:
            windows = []
        arke: List[dict] = []
        if any(is_arke_window(w) and arke_title_folder(str(w.get("title") or "")) for w in windows):
            settings = arke_settings if arke_settings is not None else load_arke_settings()
            arke = arke_open_folders(windows, settings)
        need_shell = (not windows) or any(is_explorer_window(w) for w in windows)
        explorer_wins = None
        if need_shell and runner is None:
            from .backends import winshell
            explorer_wins = winshell.folders()
        if need_shell and explorer_wins is None:
            explorer_wins = parse_windows_explorer_json(
                _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WIN_OPEN_EXPLORER_PS]))
        explorer_wins = explorer_wins or []
        return merge_open_folders(arke, explorer_wins, windows)
    if plat == "darwin":
        if runner is None:      # 直接看窗口：几十毫秒，也不用另要“控制访达”的权限（没给时脚本会一直卡着）
            from .backends.macos import native
            n = native()
            if n is not None:
                return n.finder_folders()
        return parse_macos_finder_lines(_run(["osascript", "-e", _MAC_OPEN_FINDER_AS]))
    # Linux：尝试读取活动窗口标题中可能带有的路径（无侵入）
    out = _run(["xdotool", "getactivewindow", "getwindowname"]) if runner is not None else ""
    p = Path(os.path.expanduser(out.strip())) if out.strip() else None
    if p and p.is_dir():
        return [{"title": p.name, "path": str(p), "selected": [], "hwnd": 0}]
    return []


def inspect_folder(path: str | Path, max_files: int = 40, preview_chars: int = 600) -> dict:
    """盘点文件夹内的发布素材（图片、视频、文案及子文件夹），供 Agent 一步看清全部内容。"""
    p = Path(os.path.expanduser(str(path)))
    if not p.is_dir():
        return {"ok": False, "path": str(p), "error": "目录不存在"}
    images: List[str] = []
    videos: List[str] = []
    texts: List[dict] = []
    subdirs: List[str] = []
    others: List[str] = []
    try:
        entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    except OSError as e:
        return {"ok": False, "path": str(p), "error": str(e)}
    for ent in entries[:max_files]:
        if ent.is_dir():
            subdirs.append(str(ent))
            continue
        ext = ent.suffix.lower()
        if ext in IMAGE_EXTS:
            images.append(str(ent))
        elif ext in VIDEO_EXTS:
            videos.append(str(ent))
        elif ext in TEXT_EXTS:
            snippet = ""
            try:
                snippet = ent.read_text(encoding="utf-8", errors="replace")[:preview_chars].strip()
            except OSError:
                snippet = ""
            texts.append({"path": str(ent), "name": ent.name, "preview": snippet})
        else:
            others.append(str(ent))
    return {
        "ok": True,
        "path": str(p),
        "name": p.name,
        "images": images,
        "videos": videos,
        "texts": texts,
        "subdirs": subdirs,
        "others": others,
        "counts": {"images": len(images), "videos": len(videos), "texts": len(texts), "subdirs": len(subdirs)},
    }


def _same_path(a: str, b: str) -> bool:
    return bool(a) and bool(b) and _norm_path(a) == _norm_path(b)


def arke_is_default_handler(settings: Optional[dict] = None) -> bool:
    """Arke 接管了“打开文件夹”（settings.open_folders_in_arke=true）。"""
    st = settings if settings is not None else load_arke_settings()
    return bool(st.get("open_folders_in_arke"))


def find_folder_window(path_str: str, windows: Sequence[dict]) -> Optional[dict]:
    """在顶层窗口里找显示目标文件夹的 Arke / Explorer 窗口（标题含目录名），按 Z 序取最靠前的。纯函数。"""
    root = re.fullmatch(r"([a-z]):[\\/]*", path_str.strip(), re.I)
    if root:   # 盘根目录：标题是 “E:\ - Arke”“本地磁盘 (E:)”
        pat = re.compile(rf"^{root.group(1)}:|\({root.group(1)}:\)", re.I)
        return next((w for w in windows if (is_arke_window(w) or is_explorer_window(w)) and pat.search(str(w.get("title") or "").strip())), None)
    name = _path_name(path_str).casefold()
    if not name:
        return None
    for w in windows:
        title = str(w.get("title") or "")
        arke_name = arke_title_folder(title)
        if arke_name is not None and is_arke_window(w):
            if arke_name.casefold() == name:
                return w
            continue
        if is_explorer_window(w):
            t = title.strip().casefold()
            # Explorer 标题：“文件夹名”或“文件夹名 - 文件资源管理器 / File Explorer”（多标签时为当前标签）
            if t == name or t.startswith(name + " - ") or t == _norm_path(path_str):
                return w
    return None


def _default_front(hwnd: int) -> bool:
    try:
        from .backends.windows import bring_hwnd_to_front
    except Exception:
        return False
    return bring_hwnd_to_front(hwnd)


def open_folder(
    target: str,
    platform_name: Optional[str] = None,
    home: Optional[Path] = None,
    opener: Optional[Callable[[str], None]] = None,
    list_open: Optional[Callable[[], List[dict]]] = None,
    window_lister: Optional[Callable[[], List[dict]]] = None,
    front: Optional[Callable[[int], bool]] = None,
    arke_settings: Optional[dict] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    timeout: float = OPEN_FOLDER_TIMEOUT,
    interval: float = OPEN_FOLDER_INTERVAL,
) -> dict:
    """打开本地文件夹并强制置前显示（支持路径与“下载/桌面/文档/图片”等中文别名）。

    Windows：
    1. 目标已在某个可见 Arke / Explorer 窗口里打开 → 直接强置前该窗口，返回 reused=True；
    2. 否则 os.startfile 交给系统默认文件管理器（Arke 接管时就是 Arke）正常前台打开——绝不传 CREATE_NO_WINDOW；
    3. 最多轮询 1.2s（每 80ms）找到新出现的目标窗口并强置前（脉冲置顶突破 Win11 前台锁），返回 brought_to_front。
    注入 opener 且未注入 list_open/window_lister 时（离线测试）只调用 opener，不探测真实窗口。"""
    plat = (platform_name or sys.platform).lower()
    resolved = resolve_folder_path(target, home=home)
    if resolved is None:
        return {"ok": False, "error": f"找不到文件夹：{target}"}
    path_str = str(resolved)
    base = {"ok": True, "path": path_str, "name": resolved.name}
    is_win = plat.startswith("win")
    probe = is_win and (opener is None or list_open is not None or window_lister is not None)
    front_fn = front or _default_front

    if probe:
        try:
            wins = (list_open or (lambda: list_open_folders(platform_name=plat, window_lister=window_lister,
                                                             arke_settings=arke_settings)))()
        except Exception:
            wins = []
        hit = next((w for w in wins if w.get("hwnd") and _same_path(str(w.get("path") or ""), path_str)), None)
        if hit is not None:
            ok = bool(front_fn(int(hit["hwnd"])))
            return {**base, "reused": True, "brought_to_front": ok, "app": hit.get("app", "explorer"),
                    "hwnd": int(hit["hwnd"])}

    handler = "default"
    if opener is not None:
        opener(path_str)
    elif is_win:
        settings = arke_settings if arke_settings is not None else load_arke_settings()
        handler = "arke" if arke_is_default_handler(settings) else "explorer"
        try:
            os.startfile(path_str)  # noqa: S606  系统默认文件管理器（Arke / Explorer）前台打开
        except (OSError, AttributeError):
            subprocess.Popen(["explorer.exe", path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL)
    elif plat == "darwin":
        subprocess.Popen(["open", path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

    if not probe:
        return base

    lister = window_lister or _enum_windows_win32
    deadline = clock() + max(0.0, timeout)
    while True:
        try:
            win = find_folder_window(path_str, lister() or [])
        except Exception:
            win = None
        if win is not None and win.get("hwnd"):
            ok = bool(front_fn(int(win["hwnd"])))
            app = "arke" if arke_title_folder(str(win.get("title") or "")) is not None else "explorer"
            return {**base, "reused": False, "brought_to_front": ok, "handler": handler, "app": app,
                    "hwnd": int(win["hwnd"])}
        remaining = deadline - clock()
        if remaining <= 0:
            break
        sleep(min(interval, remaining))
    return {**base, "reused": False, "brought_to_front": False, "handler": handler}
