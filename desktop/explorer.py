"""跨平台文件管理器 / 文件夹即时读取与打开工具（Windows / macOS / Linux，纯标准库）。

解决两类高频卡点：
1. “打开 XX 文件夹 / 下载文件夹 / 桌面文件夹 / 指定路径”直接毫秒级在文件管理器中打开并置前；
2. “把我现在打开的文件夹里的发布包发到小红书”——直接读取当前已打开的资源管理器 / Finder 窗口路径、
   选中文件以及目录内的图片 / 视频 / 文案文件清单（含正文前 600 字预览），让 Agent 1 次调用拿齐全部素材，
   不再瞎猜路径或耗几十秒跑零散脚本。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi"})
TEXT_EXTS = frozenset({".md", ".txt", ".json"})

_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

FOLDER_ALIASES: Dict[str, Sequence[str]] = {
    "桌面": ("Desktop",), "桌面文件夹": ("Desktop",), "desktop": ("Desktop",),
    "下载": ("Downloads",), "下载文件夹": ("Downloads",), "downloads": ("Downloads",), "download": ("Downloads",),
    "文档": ("Documents",), "文档文件夹": ("Documents",), "我的文档": ("Documents",), "documents": ("Documents",),
    "图片": ("Pictures",), "图片文件夹": ("Pictures",), "我的图片": ("Pictures",), "pictures": ("Pictures",),
    "视频": ("Videos", "Movies"), "视频文件夹": ("Videos", "Movies"), "videos": ("Videos", "Movies"),
    "音乐": ("Music",), "音乐文件夹": ("Music",), "music": ("Music",),
    "主目录": ("",), "用户目录": ("",), "home": ("",),
}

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
    if key in FOLDER_ALIASES:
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
        for root in (base / "Desktop", base / "Downloads", base / "Documents", base):
            if not root.is_dir():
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


def list_open_folders(
    platform_name: Optional[str] = None,
    runner: Optional[Callable[[Sequence[str]], str]] = None,
) -> List[dict]:
    """列出当前屏幕已打开的文件管理器窗口路径与选中项（Win / macOS / Linux 通用）。"""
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
        return parse_windows_explorer_json(_run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WIN_OPEN_EXPLORER_PS]))
    if plat == "darwin":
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


def open_folder(
    target: str,
    platform_name: Optional[str] = None,
    home: Optional[Path] = None,
    opener: Optional[Callable[[str], None]] = None,
) -> dict:
    """打开本地文件夹并尽量置前显示（支持路径与“下载/桌面/文档/图片/当前文件夹”等中文别名）。"""
    plat = (platform_name or sys.platform).lower()
    resolved = resolve_folder_path(target, home=home)
    if resolved is None:
        return {"ok": False, "error": f"找不到文件夹：{target}"}
    path_str = str(resolved)
    if opener is not None:
        opener(path_str)
    elif plat.startswith("win"):
        subprocess.Popen(["explorer.exe", path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, creationflags=_HIDDEN)
    elif plat == "darwin":
        subprocess.Popen(["open", path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    return {"ok": True, "path": path_str, "name": resolved.name}
