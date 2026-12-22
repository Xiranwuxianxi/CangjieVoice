"""对话时要看的本机文件夹：直接读清单（名字、大小、日期、子文件夹里有什么），比看截图全，也快。

只读，不改任何东西。默认只取名字，不取文件内容；用户点名问某个文件写了什么，才读那一个的开头。
名字像密码 / 密钥的文件从不读内容。
"""
from __future__ import annotations

import os
import re
import time
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

from memory import SECRET

MAX_ITEMS = 70
BUDGET_S = 0.6      # 子文件夹太多、盘太慢时，到点就不再往里看
FILE_CHARS = 3500
_SKIP = re.compile(r"^(?:\$|~\$|\.|desktop\.ini$|thumbs\.db$|System Volume Information$|pagefile\.sys$|hiberfil\.sys$|swapfile\.sys$|DumpStack)", re.I)
_NO_READ = re.compile(r"密码|密钥|secret|passw|credential|token|cookie|\.env|id_rsa|id_ed25519|\.(?:pem|key|p12|pfx|kdbx)$", re.I)
_TEXT_EXT = {".md", ".txt", ".py", ".js", ".ts", ".tsx", ".json", ".yaml", ".yml", ".toml", ".csv", ".log", ".html", ".css", ".java",
             ".go", ".rs", ".c", ".cpp", ".h", ".sh", ".bat", ".ps1", ".xml", ".ini", ".srt", ".tex", ".vue", ".sql"}


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit in ("B", "KB") else f"{n:.1f}{unit}"
        n /= 1024
    return ""


def _entries(p: Path) -> List[os.DirEntry]:
    with os.scandir(p) as it:
        return sorted((e for e in it if not _SKIP.match(e.name)), key=lambda e: (not _is_dir(e), e.name.lower()))


def _is_dir(e: os.DirEntry) -> bool:
    try:
        return e.is_dir()
    except OSError:
        return False


def _about(p: Path) -> str:
    """项目自己写的一句介绍：README 的第一行正文。"""
    for name in ("README.md", "readme.md", "README.txt", "SKILL.md"):
        try:
            with open(p / name, encoding="utf-8", errors="replace") as f:
                head = f.read(1500)
        except OSError:
            continue
        rows = [re.sub(r"<[^>]+>|!?\[([^\]]*)\]\([^)]*\)|[#*`>|]", r"\1", r).strip() for r in head.splitlines()]
        rows = [r for r in rows if len(r) >= 4 and not r.startswith(("---", "name:")) and not SECRET.search(r)]
        return " / ".join(rows[:2])[:110]
    return ""


def listing(path: os.PathLike, limit: int = MAX_ITEMS) -> str:
    """一个文件夹的清单，每行一项。读不了时返回空串。"""
    p = Path(path)
    try:
        rows = _entries(p)
    except OSError:
        return ""
    t_end = time.monotonic() + BUDGET_S
    dirs = sum(map(_is_dir, rows))
    out = [f"文件夹 {p}：{dirs} 个子文件夹，{len(rows) - dirs} 个文件"]
    for e in rows[:limit]:
        if _is_dir(e):
            extra = ""
            if time.monotonic() < t_end:
                try:
                    sub = _entries(Path(e.path))
                    names = "、".join(x.name[:28] for x in sub[:6])
                    extra = f"：里面 {len(sub)} 项（{names}{'……' if len(sub) > 6 else ''}）" if sub else "：空的"
                    about = _about(Path(e.path))
                    extra += f"；介绍：{about}" if about else ""
                except OSError:
                    extra = "：打不开"
            out.append(f"[文件夹] {e.name}{extra}")
        else:
            try:
                st = e.stat()
                out.append(f"[文件] {e.name}（{_size(st.st_size)}，{time.strftime('%Y-%m-%d', time.localtime(st.st_mtime))}）")
            except OSError:
                out.append(f"[文件] {e.name}")
    if len(rows) > limit:
        out.append(f"……还有 {len(rows) - limit} 项没列出来")
    return "\n".join(out)


def read_file(path: os.PathLike, chars: int = FILE_CHARS) -> Tuple[str, str]:
    """(内容开头, 读不了的原因)。"""
    p = Path(path)
    if _NO_READ.search(p.name):
        return "", "名字像是存密码或密钥的，不读"
    try:
        if p.suffix.lower() == ".docx":
            with zipfile.ZipFile(p) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            text = re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml))
        elif p.suffix.lower() in _TEXT_EXT:
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read(chars * 2)
        else:
            return "", f"{p.suffix or '这种'} 格式还读不了内容"
    except (OSError, KeyError, zipfile.BadZipFile) as e:
        return "", f"打不开（{type(e).__name__}）"
    rows = [r for r in text.splitlines() if not SECRET.search(r)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(rows)).strip()[:chars], ""


def pick(text: str, path: os.PathLike) -> Optional[Path]:
    """这句话说的是这个文件夹里的哪一项（按字面和读音）；说不准返回 None。"""
    from desktop import phonetic
    try:
        rows = _entries(Path(path))
    except OSError:
        return None
    said = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text.lower())
    best: List[Tuple[float, Path]] = []
    for e in rows[:300]:
        stem = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (e.name if _is_dir(e) else Path(e.name).stem).lower())
        if len(stem) < 2:
            continue
        if stem in said:
            best.append((1.0 + len(stem) / 100, Path(e.path)))
        elif len(stem) >= 3:
            s = max(phonetic.score(text, stem), phonetic.cross_score(text, stem))
            if s >= 0.75:
                best.append((s, Path(e.path)))
    best.sort(key=lambda x: -x[0])
    if not best or (len(best) > 1 and best[0][0] - best[1][0] < 0.01):
        return None
    return best[0][1]


def named(text: str) -> Optional[Path]:
    """话里直接说了的位置：D 盘、桌面、下载。"""
    m = re.search(r"(?<![a-z])([a-z])\s*盘", text, re.I)
    if m:
        p = Path(f"{m.group(1).upper()}:/")
        return p if p.is_dir() else None
    from desktop.explorer import resolve_folder_path
    m = re.search(r"(桌面|下载|文档|图片|视频|音乐)(?:文件夹|目录|里)", text)
    return resolve_folder_path(m.group(1)) if m else None
