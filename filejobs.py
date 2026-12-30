"""文件的日常活：建文件夹、最近下载的、刚才的截图、移动 / 复制 / 改名 / 删掉选中的、压缩解压、看看下载里有什么、整理桌面、哪些最占地方。

三条规矩：
- 删掉只是放进回收站，说“撤销删除”就回来；移动、改名、整理也都能撤回来。放不进回收站的（U 盘、网络盘、太大的），先问过、答应了才删。
- 从不覆盖：目标那儿有同名的，新来的自动加个数字。动一个记一个：做到一半出了错，动过的照样撤得回来；哪个没动、为什么，照实说。
- 一次要删好几个、要整理一堆，先说清有多少，答应了才动（`question`）。
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BIN = "废纸篓" if MAC else "回收站"
UNDO_S = 1800.0


GONE = Path("没进回收站")      # 删掉的“现在在哪”是它，就是找不回来了


class NoBin(OSError):
    """放不进回收站，一删就真没了：没问过他，不删。"""


class NotMine(Exception):
    """这句话要的东西这里拿不准（没选中文件、不认识那个文件夹）：交给看着屏幕的那一路。"""


# ---------------------------------------------------------------- 地方和种类

_XDG = {"桌面": "DESKTOP", "下载": "DOWNLOAD", "文档": "DOCUMENTS", "图片": "PICTURES", "视频": "VIDEOS", "音乐": "MUSIC"}
_MACD = {"桌面": "Desktop", "下载": "Downloads", "文档": "Documents", "图片": "Pictures", "视频": "Movies", "音乐": "Music"}
_REG = {"桌面": "Desktop", "下载": "{374DE290-123F-4565-9164-39C4925E467B}", "文档": "Personal", "图片": "My Pictures", "视频": "My Video", "音乐": "My Music"}


def place(name: str) -> Path:
    """“桌面”“下载”……在这台电脑的哪里。Windows 上可能被挪到 OneDrive 或别的盘，问系统。"""
    if WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, _REG[name])[0]))
        except OSError:
            return Path.home() / _MACD[name].replace("Movies", "Videos")
    if not MAC and shutil.which("xdg-user-dir"):
        got = subprocess.run(["xdg-user-dir", _XDG[name]], capture_output=True, timeout=5).stdout.decode("utf-8", "replace").strip()
        if got and Path(got) != Path.home():
            return Path(got)
    return Path.home() / (_MACD[name] if MAC else _MACD[name].replace("Movies", "Videos"))


KINDS: Dict[str, frozenset] = {k: frozenset("." + x for x in v.split()) for k, v in {
    "图片": "jpg jpeg png gif webp heic heif bmp tif tiff svg raw cr2 nef psd ai", "视频": "mp4 mov mkv avi flv wmv m4v webm rmvb ts", "音乐": "mp3 flac wav m4a aac ogg ape wma",
    "表格": "xlsx xls csv numbers et ods", "幻灯片": "pptx ppt key dps odp", "文档": "docx doc pdf txt md rtf pages wps epub odt", "压缩包": "zip rar 7z tar gz bz2 xz tgz", "安装包": "dmg pkg exe msi msix deb rpm appimage iso apk",
}.items()}
_KIND = {"图片": "图片", "照片": "图片", "图": "图片", "视频": "视频", "影片": "视频", "音乐": "音乐", "歌": "音乐", "音频": "音乐", "表格": "表格", "excel": "表格", "ppt": "幻灯片", "幻灯片": "幻灯片",
         "文档": "文档", "word": "文档", "pdf": "pdf", "压缩包": "压缩包", "压缩文件": "压缩包", "安装包": "安装包", "安装文件": "安装包", "截图": "截图", "截屏": "截图"}
_SHOT = re.compile(r"^(?:截屏|截图|屏幕截图|屏幕快照|screenshot|screen shot|snip|captur)", re.I)
_SKIP = re.compile(r"^(?:\.|~\$|desktop\.ini$|thumbs\.db$)|\.(?:lnk|url|webloc|desktop|crdownload|part|download|tmp)$", re.I)


def is_kind(p: Path, kind: str) -> bool:
    if kind == "截图":
        return p.suffix.lower() in KINDS["图片"] and bool(_SHOT.match(p.name))
    return p.suffix.lower() == ".pdf" if kind == "pdf" else p.suffix.lower() in KINDS[kind]


def kind_of(p: Path) -> str:
    return "截图" if is_kind(p, "截图") else next((k for k, v in KINDS.items() if p.suffix.lower() in v), "其他")


def items(folder: Path) -> List[Path]:
    """这个文件夹里人看得见的东西；快捷方式、没下完的不算。"""
    return sorted((p for p in folder.iterdir() if not _SKIP.search(p.name)), key=lambda p: p.name.lower())


def _files(folder: Path) -> List[Path]:
    return [p for p in items(folder) if p.is_file() and not p.is_symlink()]


def _when(p: Path) -> float:
    st = p.stat()      # Mac 上“添加日期”拿不到就用状态改变的时间：下载来的文件，修改时间可能是对方几年前的
    return max(st.st_ctime, st.st_mtime)


def recent() -> Path:
    got = [p for p in items(place("下载")) if p.is_file() or p.is_dir()]
    if not got:
        raise NotMine("下载里没有东西")
    return max(got, key=_when)


def shots_folders() -> List[Path]:
    out = [place("桌面")]
    if MAC:
        got = subprocess.run(["/usr/bin/defaults", "read", "com.apple.screencapture", "location"], capture_output=True, timeout=5).stdout.decode("utf-8", "replace").strip()
        out = [Path(got).expanduser()] if got else out
    else:
        out += [place("图片") / x for x in ("Screenshots", "屏幕截图", "截图", ".")]
    return [p for p in out if p.is_dir()]


def shot() -> Path:
    got = [p for d in shots_folders() for p in _files(d) if is_kind(p, "截图")]
    if not got:
        raise NotMine("没找到截图")
    return max(got, key=_when)


# ---------------------------------------------------------------- 眼前的文件夹窗口：在哪、选中了什么

def front() -> Tuple[Optional[Path], List[Path]]:
    """(最前面的文件夹窗口在哪, 选中的)；最前面不是文件夹窗口就是 (None, [])。"""
    if MAC:
        from desktop.backends.macos import native
        n = native()
        pid = n.finder_pid() if n is not None else 0
        if not pid or n.front_app()[0] != pid:
            return None, []
        seen = n.finder_selection(pid)
        if seen is not None:
            return Path(seen[0]), [Path(p) for p in seen[1]]
        import macsys
        rows = macsys.script('tell application "Finder"\nset o to POSIX path of (insertion location as alias)\nrepeat with f in (get selection)\n'
                             'set o to o & linefeed & POSIX path of (f as alias)\nend repeat\nreturn o\nend tell', timeout=3.0).split("\n")
    elif WIN:
        from desktop.backends import winshell
        got = winshell.front()
        rows = [got["path"], *got["selected"]] if got else []
    else:
        return None, []
    rows = [r.rstrip("/\\") if len(r) > 3 else r for r in (x.strip() for x in rows) if r]
    return (Path(rows[0]), [Path(r) for r in rows[1:]]) if rows and os.path.isabs(rows[0]) else (None, [])


# ---------------------------------------------------------------- 听懂

_LEAD = r"(?:(?:那|好|嗯|行|你|请|麻烦|给我|帮我|帮忙|现在|直接|就|再|先|能不能|可以|，|,|\s)*(?:把|将)?)"
_TAIL = r"(?:一下|吧|啊|呀|呗|了|吗|么|呢|\s)*"
_IN = r"(?:里面?|上面?|中|文件夹|目录|\s)*"
_WHERE = r"(?P<{0}>桌面|下载|文档|图片|照片|视频|影片|音乐|(?<![a-z])[c-z]\s*盘)"
_THING = r"(?:文件夹?|东西|图片?|照片|文档|视频|表格|压缩包)"
_SRC = (rf"(?P<src>(?:这一?[个些张份]|这几个|选中的?(?:这?[个些几]个?)?|当前(?:这个)?)(?:{_THING})?"
        rf"|(?:我)?(?:刚刚?|刚才|最近|最新|上一?个)(?:一?[个次])?(?:的)?下载(?:好|下来|完)?(?:的)?(?:那?一?[个份张]|最新)?(?:的)?{_THING}?"
        rf"|(?:我)?(?:刚刚?|刚才|最近|最新|上一?张)(?:的)?(?:那?一?张)?(?:截的?图|截屏|截图|截的那张图?))")
_KINDS_RE = "|".join(sorted(_KIND, key=len, reverse=True))
_DEL = r"(?:删掉|删除|删了|删|扔掉|扔了|扔进(?:回收站|垃圾桶|废纸篓)|(?:移|放)(?:到|进)(?:回收站|垃圾桶|废纸篓))"
_MV = r"(?P<v>移动?到|移进|挪到|挪进|放到|放进|剪切到|搬到|复制到|复制进|拷贝?到|拷贝?进|复制一份到)"
_NAME = r"(?P<name>[^，,。/\\:*?\"<>|]{1,40}?)"


_CLOSE = r"吧|啊|呀|呗|哈|就行|就好|就可以|(?:就)?(?:算了|得了|行了|好了)"


def said_name(raw: str, more: str = "") -> str:
    """他说的名字：“终稿算了”“终稿就行了”，句尾那几个字不是名字。用引号、书名号括着的，括着的都是；去完什么也不剩（“叫算了吧”），那它就是名字。"""
    end = rf"[，,\s]*(?:{_CLOSE}{more})+"
    s = raw.strip(" ，,")
    if m := re.fullmatch(rf"(?:[“\"'「](?P<q>[^“”\"'「」]+)[”\"'」]|(?P<b>《[^《》]+》))(?:{end})?", s):
        return (m["q"] or m["b"]).strip()
    s = s.strip(" “”\"'「」，,")
    return re.sub(end + "$", "", s).strip(" “”\"'「」，,") or s


def _name(m: re.Match) -> str:
    rest = m.string[m.end("name"):]
    return said_name(m["name"] + rest, "|一下|了|吗|么|呢") if re.fullmatch(_TAIL, rest) else said_name(m["name"])


def _src(said: str) -> str:
    return "shot" if "截" in said else "recent" if "下载" in said else "this"


def parse(text: str) -> Optional[Tuple[str, tuple]]:
    s = re.sub(r"[\s。.!！?？~～]+$", "", str(text or "").strip())
    if not s or len(s) > 48 or re.search(r"怎么|如何|为什么|什么意思", s) or re.match(r"(?:不要|别|先别|不用)", s):
        return None
    full = lambda pat: re.fullmatch(_LEAD + rf"(?:{pat})" + _TAIL, s, re.I)
    m = full(r"(?:撤销|撤回|取消)(?:一下)?(?:刚才的?|上一?次的?)?(?P<a>删除|移动|整理|改名|重命名)|(?:把)?(?:刚刚?才?|上次)(?P<b>删|移|挪|整理)(?:掉|走|动)?(?:了)?的?(?:那?[个些])?(?:文件|东西)?(?:给我|帮我)?(?:都)?(?:还原|恢复|找回来?|放回去?|放回来|弄回来|移回去|撤回来?|撤销)|恢复刚才(?P<c>删)的?(?:文件|东西)?")
    if m:      # 说了是哪一种，就撤那一种
        return "undo", ({"删": "删除", "移": "移动", "挪": "移动", "整": "整理"}.get((m["a"] or m["b"] or m["c"])[0], "改名"),)
    if _undo and time.monotonic() - _undo[-1][0] < 120 and full(r"(?:放|移|挪)回去|(?:不对[，,]?)?恢复"):      # 刚动过文件才算；刚挪的是窗口就不归这儿
        return "undo", ()
    if re.search(r"然后|接着|再(?:放|挪|移|搬|把|改)", s):      # 一句两件事：别把“然后……”当成名字的一部分
        import filetalk
        return filetalk.parse(text)
    # 建文件夹、建文件
    w = _WHERE.format("at")
    m = full(rf"(?:在)?(?:{w}{_IN}|这里|这儿)?(?:给我|帮我)?(?:新建|创建|建|新增)(?:一?个)?(?:新的?)?(?:空)?文件夹(?:吧)?(?:，|,)?(?:名字)?(?:叫做?|名为|名字叫|起名叫?|命名为?|取名叫?)(?:做)?{_NAME}") \
        or full(rf"(?:在)?(?:{w}{_IN}|这里|这儿)?(?:给我|帮我)?(?:新建|创建|建)(?:一?个)?(?:叫做?|名为)?{_NAME}(?:的)?文件夹")
    if m and not re.fullmatch(r"(?:一?个|新的?|空的?|的)*", m["name"]):
        return "mkdir", (_at(m["at"]), _name(m))
    m = full(rf"(?:在)?{w}{_IN}(?:给我)?(?:新建|创建|建)(?:一?个)?(?:新的?)?(?:空)?文件夹")
    if m:
        return "mkdir", (_at(m["at"]), "新建文件夹")
    m = full(rf"(?:在)?(?:{w}{_IN}|这里|这儿)(?:给我|帮我)?(?:新建|创建|建)(?:一?[个份])?(?:新的?)?(?:空白?的?)?(?:文本文档|文本文件|txt(?:文件)?|文本)(?:(?:，|,)?(?:名字)?(?:叫做?|名为|命名为?|取名叫?)(?:做)?{_NAME})?")
    if m:
        return "newfile", (_at(m["at"]), _name(m) if m["name"] else "新建文本文档")
    # 对着一个文件：打开、移动、改名、删、多大、路径、压缩
    m = full(rf"(?:打开|看看?|看一?下){_SRC}|{_SRC.replace('?P<src>', '?P<src2>')}(?:给我)?打开")
    if m and m["src2"]:
        return ("open", (_src(m["src2"]),)) if _src(m["src2"]) != "this" else None
    if m and _src(m["src"]) != "this":
        return "open", (_src(m["src"]),)
    if full(r"打开最近(?:用过|打开过?|编辑过?)的(?:那个)?(?:文件|文档)"):
        return "open", ("used",)
    m = full(rf"{_SRC}(?:给我|帮我)?{_MV}{_WHERE.format('to')}{_IN}(?:去)?")
    if m:
        return ("copy" if re.search("复制|拷", m["v"]) else "move"), (_src(m["src"]), _at(m["to"]))
    m = full(rf"(?:给)?{_SRC}(?:的)?(?:名字?)?(?:给我)?(?:改个?名字?|重命名|改|命名)(?:叫做?|成|为|到)(?:做)?{_NAME}")
    if m:
        return "rename", (_src(m["src"]), _name(m))
    m = full(rf"{_SRC}(?:给我|都|全部?)*{_DEL}|{_DEL}{_SRC.replace('?P<src>', '?P<src2>')}")
    if m:
        return "trash", (_src(m["src"] or m["src2"]),)
    m = full(rf"{_SRC}(?:有|占)?(?:多大|多少(?:兆|空间)|大小(?:是)?多少)")
    if m:
        return "size", (_src(m["src"]),)
    if full(r"复制(?:一下)?(?:这个|当前)?(?:文件夹?)?(?:的)?(?:路径|地址|位置)|(?:这个)?(?:文件夹?)的?(?:路径|位置)(?:给我)?(?:复制|拷贝)(?:一下|下来)?"):
        return "path", ("this",)
    m = full(rf"解压(?:缩)?(?:一下)?{_SRC}|{_SRC.replace('?P<src>', '?P<src2>')}(?:给我)?(?:解压(?:缩|开)?|解开)")
    if m:
        return "unzip", (_src(m["src"] or m["src2"]),)
    m = full(rf"(?:压缩|打包)(?:一下)?{_SRC}|{_SRC.replace('?P<src>', '?P<src2>')}(?:给我)?(?:压缩|打包|打个包)(?:起来|成(?:一?个)?(?:压缩包|zip))?")
    if m:
        return "zip", (_src(m["src"] or m["src2"]),)
    m = full(rf"(?:在)?(?:访达|文件夹|资源管理器)(?:里|中)?(?:显示|找到|定位)(?:一下)?{_SRC}?")
    if m:
        return "reveal", (_src(m["src"] or "这个"),)
    # 一个地方、一类东西
    m = full(rf"(?:看看?|看一?下|列一?下|告诉我)?{w}{_IN}(?:都|现在)?(?:有|放了|存了)(?:些)?(?:什么|啥|哪些)(?:东西|文件)?")
    if m:
        return "list", (_at(m["at"]),)
    m = full(rf"(?:看看?|看一?下|数一?下|告诉我)?(?:(?:这个?|当前)(?:文件夹|目录|里)(?:面)?{_IN}|{w}{_IN})(?:都|现在|一共|总共)*有(?:些)?(?:什么|啥|哪些|几|多少)(?:些|个|样)?(?:东西|文件)?")
    if m:
        return "list", (_at(m["at"]),)
    m = full(rf"{w}{_IN}(?:的)?(?P<k>{_KINDS_RE})(?:文件)?(?:都|全部?|全都|给我)*(?P<x>{_DEL}|{_MV}{_WHERE.format('to')}{_IN})|{_DEL}{_WHERE.format('at2')}{_IN}(?:的)?(?:所有|全部)?(?:的)?(?P<k2>{_KINDS_RE})")
    if m:
        kind, at = _KIND[(m["k"] or m["k2"]).lower()], _at(m["at"] or m["at2"])
        if m["to"]:
            return ("copy-kind" if re.search("复制|拷", m["v"]) else "move-kind"), (at, kind, _at(m["to"]))
        return "trash-kind", (at, kind)
    m = full(rf"(?:桌面太乱了[，,]?(?:帮我|给我)?)?(?:整理|收拾|归类|清理|分类)(?:一?下|收拾|整理)?(?:我的)?(?P<at>桌面|下载){_IN}|(?:我的)?(?P<at2>桌面|下载){_IN}(?:的)?(?:文件|东西)?(?:给我)?(?:整理|收拾|归类|分类)(?:一下|好|整齐|干净|整理|收拾)?|(?P<at3>桌面|下载)太乱了[，,]?(?:帮我|给我)?(?:整理|收拾)(?:一下|整理|收拾)?")
    if m:
        return "tidy", (m["at"] or m["at2"] or m["at3"],)
    if full(r"(?:看看?|找一?下|找出|帮我找)?(?:电脑里?|硬盘里?)?(?:有)?(?:哪些|哪个|什么)(?:大)?(?:文件|东西)(?:最)?(?:占(?:用)?(?:地方|空间|硬盘|内存)|大)(?:最多)?|(?:找找?|看看?)(?:一下|出)?(?:最大|占地方|占空间)的(?:几个)?(?:文件|东西)"):
        return "biggest", ()
    m = full(rf"(?:看看?|找一?下|找出|查一?下)?(?:{w}{_IN})?(?:有没有|有哪些|找)?(?:重复|一样)的(?:文件|图片|照片|东西)")
    if m:
        return "same", (_at(m["at"]) if m["at"] else "下载",)
    m = full(r"(?P<v>显示|打开|看看?|隐藏|藏起来?|关掉)(?:一下)?(?:电脑里?的?)?隐藏(?:的)?文件|隐藏文件(?:给我)?(?P<v2>显示|隐藏|藏起来)(?:出来)?")
    if m:
        return "hidden", (not re.search("^(?:隐藏|藏|关)", m["v"] or m["v2"]),)
    import filetalk
    return filetalk.parse(text)      # 语序随便、点着名字、一句两件事的


def _at(raw: Optional[str]) -> str:
    if not raw:
        return ""
    raw = re.sub(r"\s", "", raw)
    return raw[0].upper() + "盘" if raw.endswith("盘") else {"照片": "图片", "影片": "视频"}.get(raw, raw)


# ---------------------------------------------------------------- 动手

LOST = "删没了"
_undo: List[Tuple[float, str, List[Tuple[Path, Path]]]] = []      # (什么时候, 做了什么, [(原来在哪, 现在在哪)])


def _went(what: str, pairs: List[Tuple[Path, Path]]) -> None:
    _undo.append((time.monotonic(), what, pairs))
    del _undo[:-8]


@contextlib.contextmanager
def _noting(what: str):
    """动一个往里记一个；不管后面出什么错，已经动了的都在“撤销”里。"""
    done: List[Tuple[Path, Path]] = []
    try:
        yield done
    finally:
        for name, pairs in ((LOST, [x for x in done if x[1] == GONE]), (what, [x for x in done if x[1] != GONE])):
            if pairs:
                _went(name, pairs)


Stuck = List[Tuple[Path, OSError]]      # 没动成的：(哪个, 为什么)


def _in_use(e: OSError) -> bool:
    return getattr(e, "winerror", None) in (32, 33) or e.errno in (errno.EBUSY, errno.ETXTBSY) or bool(re.search(r"正在使用|正被|占用|being used|in use", str(e)))


def _why(e: OSError) -> str:
    if isinstance(e, NoBin):
        return f"{e}，删了找不回来"
    if _in_use(e):
        return "正被别的软件用着"
    if e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112):
        return "那边的盘满了"
    if isinstance(e, FileNotFoundError):
        return "已经不在那儿了"
    if e.errno == errno.EROFS or getattr(e, "winerror", None) == 19:
        return "那个盘只能读"
    return "系统没让动"


def _left(stuck: Stuck) -> str:
    """“「报表.xlsx」没动，正被别的软件用着”。"""
    names = "".join(f"「{p.name if len(p.name) <= 24 else p.name[:23] + '…'}」" for p, _ in stuck[:2]) + (f"等 {len(stuck)} 个" if len(stuck) > 2 else "")
    return f"{names}没动，{'，'.join(list(dict.fromkeys(_why(e) for _, e in stuck))[:2])}"


def _none(stuck: Stuck) -> str:
    """一个都没动成。系统不许碰这个文件夹的，交给 run 去说怎么开权限。"""
    if all(isinstance(e, PermissionError) and not _in_use(e) for _, e in stuck):
        raise stuck[0][1]
    return _left(stuck) + "。"


def folder(name: str) -> Path:
    if not name:      # 没说在哪：眼前开着的文件夹，没有就是桌面
        return front()[0] or place("桌面")
    if name.endswith("盘"):
        p = Path(f"{name[0]}:\\")
        if not WIN or not p.exists():
            raise NotMine(name)
        return p
    return place(name)


def free_name(at: Path) -> Path:
    """有同名的就加个数字，绝不覆盖。"""
    if not os.path.lexists(at):
        return at
    stem, ext = (at.name, "") if at.is_dir() else (at.stem, at.suffix)
    return next(p for i in range(2, 10000) if not os.path.lexists(p := at.with_name(f"{stem} {i}{ext}")))


def _same(a: Path, b: Path) -> bool:
    """两个写法指的是同一个（只改大小写时，不分大小写的盘上就是）。分大小写的盘上是两个文件，改过去会盖掉一个。"""
    try:
        return a.parent == b.parent and a.name.lower() == b.name.lower() and os.path.samestat(a.lstat(), b.lstat())
    except OSError:
        return False


def safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", name).strip(" .")[:80]
    if not name or name.upper() in {"CON", "PRN", "AUX", "NUL", "COM1", "LPT1"}:
        raise OSError("这个名字用不了")
    return name


def picked(src: str) -> List[Path]:
    if src == "recent":
        return [recent()]
    if src == "shot":
        return [shot()]
    got = [p for p in front()[1] if os.path.lexists(p)]
    if not got:
        raise NotMine("没选中文件")
    return got


def _call(ps: List[Path]) -> str:
    return f"「{ps[0].name}」" if len(ps) == 1 else f"这 {len(ps)} 个"


def _drop(p: Path) -> None:
    """清掉自己刚写了一半的。"""
    with contextlib.suppress(OSError):
        shutil.rmtree(p, ignore_errors=True) if p.is_dir() and not p.is_symlink() else p.unlink()


def _shift(p: Path, at: Path) -> None:
    """挪一个，挪不成就原样不动。shutil.move 改名不成会改成先抄一份再删：文件正开着时，抄得成、删不掉，就变成两份。"""
    if p.lstat().st_dev == at.parent.stat().st_dev:
        try:
            os.rename(p, at)
            return
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
    try:
        shutil.move(str(p), str(at))
    except OSError:
        if os.path.lexists(p) and os.path.lexists(at):
            inside = lambda d: {x.relative_to(d) for x in d.rglob("*")} if d.is_dir() and not d.is_symlink() else set()      # noqa: E731
            if not inside(at) <= inside(p):      # 抄全了，原来那份只删掉一些：新的那份才是全的，算挪过去了
                return
            _drop(at)
        raise


def _send(ps: Iterable[Path], to: Path, copy: bool = False, done: Optional[List[Tuple[Path, Path]]] = None, stuck: Optional[Stuck] = None) -> List[Tuple[Path, Path]]:
    """一个一个来：成了的当场记进 done，不成的记进 stuck，接着弄下一个。"""
    done, stuck = [] if done is None else done, [] if stuck is None else stuck
    new = not to.exists()
    for p in ps:
        if p.parent == to and not copy or to == p or p in to.parents:
            continue
        at = None
        try:
            to.mkdir(parents=True, exist_ok=True)
            at = free_name(to / p.name)
            if copy:
                shutil.copytree(p, at, symlinks=True) if p.is_dir() else shutil.copy2(p, at)
            else:
                _shift(p, at)
        except OSError as e:
            if copy and at is not None:
                _drop(at)
            stuck.append((p, e))
        else:
            done.append((p, at))
    if new and stuck:
        with contextlib.suppress(OSError):      # 专门建的文件夹，一个都没放进去：别留个空的
            to.rmdir()
    return done


_agreed: Tuple[float, Dict[Path, str]] = (-1e9, {})      # 刚问过他的：(什么时候问的, {哪个: 为什么放不进回收站，放得进的是空的})


def _forever(ps: List[Path]) -> Dict[Path, str]:
    """哪个 → 为什么一删就真没了；放得进回收站的是空的，问不出来的不在里头。Mac 的废纸篓、Linux 的回收站放不进就原样不动，不会这样。"""
    if not WIN:
        return {}
    from desktop.backends import winbin
    out: Dict[Path, str] = {}
    takes, room, end = {}, {}, time.monotonic() + 1.5
    total: Dict[str, int] = {}
    for p in ps:
        try:
            if p.parent not in takes:      # 同一个文件夹里的都一样，问一个就够
                takes[p.parent], room[p.parent] = winbin.takes(p), winbin.room(p)
            if not takes[p.parent]:
                out[p] = "这里没有回收站"
            elif room[p.parent] is None:
                out[p] = ""
            else:
                n = _tree_size(p, end)
                # 文件夹没数完，不敢说放得进
                out[p] = "太大，放不进回收站" if n > room[p.parent] else "里面东西很多，可能放不进回收站" if p.is_dir() and time.monotonic() > end else ""
                if not out[p]:
                    total[p.anchor] = total.get(p.anchor, 0) + n
        except OSError as e:      # 问不出来：删的时候还有一道拦着
            print(f"没问出来进不进回收站：{type(e).__name__}: {str(e)[:80]}", flush=True)
    for p in out:      # 单个放得下、加起来放不下：系统会丢掉其中几个，说不准是哪个
        if not out[p] and room[p.parent] is not None and total[p.anchor] > room[p.parent]:
            out[p] = "加起来太大，放不进回收站"
    return out


def _bin(ps: List[Path], done: List[Tuple[Path, Path]], stuck: Stuck) -> None:
    """放进回收站，规矩同 _send。放不进的，问过、答应了的才删，记成 GONE。"""
    global _agreed
    asked, _agreed = _agreed[1] if time.monotonic() - _agreed[0] < 60 else {}, (-1e9, {})      # 答应一次只管这一次
    if WIN:
        gone = _forever([p for p in ps if p not in asked])      # 刚问的时候看过的不再数一遍
        stuck += [(p, NoBin(gone[p])) for p in ps if gone.get(p)]
        _bin_windows([p for p in ps if asked.get(p)], True, done, stuck)
        _bin_windows([p for p in ps if not asked.get(p) and not gone.get(p)], False, done, stuck)
        return
    for p in ps:
        try:
            done += trash([p])
        except OSError as e:
            stuck.append((p, e))


def _bin_windows(ps: List[Path], sure: bool, done: List[Tuple[Path, Path]], stuck: Stuck) -> None:
    """一次交给系统一批快得多；没全成，再把剩下的一个个来。sure：放不进回收站的他也答应删。"""
    from desktop.backends import winbin
    ps = [p for p in ps if os.path.lexists(p)]
    try:
        got = winbin.remove(ps, sure) if ps else []
    except OSError as e:
        stuck += [(p, e) for p in ps]
        return
    for p, x in zip(ps, got):
        if x == winbin.LEFT and len(ps) > 1:
            x = winbin.remove([p], sure)[0]
        if x == winbin.KEPT:
            stuck.append((p, NoBin("放不进回收站")))
        elif x == winbin.LEFT:
            stuck.append((p, OSError("没删掉，可能正被别的软件用着")))
        else:
            done.append((p, Path() if x == winbin.BIN else GONE))


def trash(ps: List[Path]) -> List[Tuple[Path, Path]]:
    """放进回收站 → [(原来在哪, 现在在哪)]。只管 Mac 和 Linux；谁要删都走 _bin。"""
    if WIN:      # 往下是 Linux 的放法，在 Windows 上会挪到一个谁也找不着的文件夹里
        raise OSError("Windows 的回收站要走 _bin")
    if MAC:
        from Foundation import NSURL, NSFileManager
        out = []
        for p in ps:
            ok, at, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(NSURL.fileURLWithPath_(str(p)), None, None)
            if not ok:
                raise OSError(str(err and err.localizedDescription() or "没删掉"))
            out.append((p, Path(str(at.path())) if at is not None else p))
        return out
    import linuxsys
    root = linuxsys.trash_dir()
    for x in ("files", "info"):
        (root / x).mkdir(parents=True, exist_ok=True)
    out = []
    from urllib.parse import quote
    for p in ps:
        at = free_name(root / "files" / p.name)
        info = root / "info" / (at.name + ".trashinfo")
        info.write_text(f"[Trash Info]\nPath={quote(str(p))}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n", encoding="utf-8")
        try:
            _shift(p, at)
        except OSError:
            info.unlink(missing_ok=True)
            raise
        out.append((p, at))
    return out


# 原来的文件夹也没了就建回来，原处又有了同名的就叫“某某 2”，跟 free_name 一样。
# 名字放在文件里交过去：几百个写在命令里就太长，系统不收。后缀可能被系统藏起来了，去掉后缀的也认一遍
_WIN_BACK = r"""$want=@{};$bare=@{};$n=0
foreach($w in [IO.File]::ReadAllLines('LIST')){if($w){$want[$w]=1;$b=[IO.Path]::Combine([IO.Path]::GetDirectoryName($w),[IO.Path]::GetFileNameWithoutExtension($w));$bare[$b]=@($bare[$b])+$w}}
foreach($i in @((New-Object -ComObject Shell.Application).Namespace(10).Items()|sort {$_.ExtendedProperty('System.Recycle.DateDeleted')} -Descending)){
$from=Join-Path $i.ExtendedProperty('System.Recycle.DeletedFrom') ([IO.Path]::GetFileName($i.Name))
$ks=@();if($want.ContainsKey($from)){$ks=@($from)}elseif($bare.ContainsKey($from)){$e=[IO.Path]::GetExtension($i.Path);$ks=@($bare[$from]|?{$_ -and $want.ContainsKey($_) -and [IO.Path]::GetExtension($_) -eq $e})}
$k=$ks|select -First 1
if($k){$d=[IO.Path]::GetDirectoryName($k);[void][IO.Directory]::CreateDirectory($d);$to=$k
$s=[IO.Path]::GetFileName($k);$e='';if(![IO.Directory]::Exists($i.Path)){$s=[IO.Path]::GetFileNameWithoutExtension($k);$e=[IO.Path]::GetExtension($k);if(!$s){$s=$e;$e=''}}
for($x=2;Test-Path -LiteralPath $to;$x++){$to=[IO.Path]::Combine($d,"$s $x$e")}
Move-Item -LiteralPath $i.Path -Destination $to;$n++;$want.Remove($k);if($want.Count -eq 0){break}}}
$n"""


def _win_back(wanted: List[Path]) -> int:
    """从 Windows 回收站放回原处，返回放回了几个。"""
    import tempfile

    import pc
    fd, name = tempfile.mkstemp(suffix=".txt", prefix="cangjie-back-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(map(str, wanted)))
        return int(pc._ps(_WIN_BACK.replace("LIST", name.replace("'", "''")), 20.0 + 0.05 * len(wanted)) or 0)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(name)


def _which(kind: str) -> int:
    """撤第几件。没说是哪一种，就是最近一件；说了就找那一种最近的一次。“撤销移动”没有移动过、刚整理过，说的就是整理。"""
    live = [i for i, u in enumerate(_undo) if time.monotonic() - u[0] <= UNDO_S]
    for kinds in {"": (), "删除": (("删除", LOST),), "移动": (("移动",), ("整理",))}.get(kind, ((kind,),)):
        if hit := [i for i in live if _undo[i][1] in kinds]:
            return hit[-1]
    if kind or not live or live[-1] != len(_undo) - 1:
        raise NotMine("没有能撤的" + kind)
    return live[-1]


def undo(kind: str = "") -> str:
    i = _which(kind)
    after = list(dict.fromkeys("删除" if u[1] == LOST else u[1] for u in _undo[i + 1:]))      # 撤的不是最近一件：说清撤了哪件、后来的没动
    said = _undo_at(i)
    return f"撤的是前面那次{kind}：{said.rstrip('。')}。后来的{'、'.join(after)}没动。" if after else said


def _undo_at(i: int) -> str:
    at, what, pairs = _undo.pop(i)
    if what == LOST:
        return f"{f'「{pairs[0][0].name}」' if len(pairs) == 1 else f'刚才那 {len(pairs)} 个'}没进{BIN}，找不回来了。"
    back, stuck, left = 0, [], []
    try:
        if what == "删除" and WIN:
            try:
                back = _win_back([a for a, _ in pairs])
            except (OSError, subprocess.SubprocessError):      # 没弄成：东西还在回收站里，记着，再说一次还能撤
                left = [(a, b) for a, b in pairs if not os.path.lexists(a)]
                raise
        else:
            for was, now in reversed(pairs):
                if not os.path.lexists(now):
                    continue
                try:
                    was.parent.mkdir(parents=True, exist_ok=True)
                    _shift(now, was if _same(now, was) else free_name(was))
                    back += 1
                except OSError as e:
                    stuck.append((now, e))
                    left.insert(0, (was, now))
            for d in {b.parent for _, b in pairs} if what == "整理" else ():      # 整理时建的、现在空了的文件夹
                try:
                    d.rmdir()
                except OSError:
                    pass
    finally:
        if left:      # 没放回去的还记着，再说一次撤销接着放
            _undo.insert(i, (at, what, left))
    lost = len(pairs) - back - len(stuck)
    if not back:
        if stuck:
            return f"没放回去：{_left(stuck)}。"
        raise OSError("没找回来")
    said = f"{'找回来了' if what == '删除' else '还原了'}，{f'「{pairs[0][0].name}」' if len(pairs) == 1 else f'{back} 个' + ('' if stuck or lost else '都')}放回原来的地方了"
    return said + (f"；{_left(stuck)}，再说一次撤销{'' if i == len(_undo) - 1 else what}我接着放" if stuck else "") + (f"；还有 {lost} 个没找到" if lost else "") + "。"


def _tree_size(p: Path, t_end: float) -> int:
    if not p.is_dir() or p.is_symlink():
        return p.lstat().st_size
    n = 0
    for root, dirs, names in os.walk(p):
        for x in names:
            try:
                n += os.lstat(os.path.join(root, x)).st_size
            except OSError:
                pass
        if time.monotonic() > t_end:
            break
    return n


def say_size(n: float) -> str:
    for unit, k in (("G", 1024 ** 3), ("兆", 1024 ** 2), ("K", 1024)):
        if n >= k:
            return f"{n / k:.1f}".removesuffix(".0") + " " + unit
    return f"{int(n)} 字节"


def show(p: Path, reveal: bool = False) -> None:
    if MAC:
        subprocess.run(["/usr/bin/open"] + (["-R"] if reveal else []) + [str(p)], capture_output=True, timeout=10, check=True)
    elif WIN:
        subprocess.Popen(["explorer.exe", f"/select,{p}"]) if reveal else os.startfile(p)      # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(p.parent if reveal else p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _clip(text: str) -> None:
    args = ["/usr/bin/pbcopy"] if MAC else ["clip.exe"] if WIN else ["wl-copy"] if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy") else ["xclip", "-selection", "clipboard"]
    subprocess.run(args, input=text.encode("utf-16-le" if WIN else "utf-8"), timeout=5, check=True, creationflags=_HIDDEN, env={**os.environ, "LC_CTYPE": "UTF-8"} if MAC else None)


def _unzip(p: Path) -> Path:
    """解到旁边一个同名的文件夹里；只认 zip，别的交给电脑自己的解压软件。"""
    if not zipfile.is_zipfile(p):
        raise NotMine("不是 zip")
    to = free_name(p.with_name(p.stem))
    with zipfile.ZipFile(p) as z:
        if sum(i.file_size for i in z.infolist()) > shutil.disk_usage(p.parent).free * 0.9:
            raise OSError("硬盘装不下")
        for i in z.infolist():
            if not i.flag_bits & 0x800:      # Windows 上打的老式中文包：名字是 GBK
                try:
                    i.filename = i.orig_filename.encode("cp437").decode("gbk").replace("\\", "/")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
            if not i.filename.startswith("__MACOSX/"):
                z.extract(i, to)      # extract 自己会去掉 ../ 和盘符，出不了这个文件夹
    inside = list(to.iterdir())
    if len(inside) == 1 and inside[0].is_dir() and inside[0].name == to.name:      # 包里本来就套着一层同名的
        hold = free_name(to.with_name(to.name + " tmp"))
        inside[0].rename(hold)
        to.rmdir()
        hold.rename(to)
    return to


def _zip(ps: List[Path]) -> Path:
    at = free_name(ps[0].with_name((ps[0].name if ps[0].is_dir() else ps[0].stem if len(ps) == 1 else "归档") + ".zip"))
    with zipfile.ZipFile(at, "w", zipfile.ZIP_DEFLATED) as z:
        for p in ps:
            for f in [p] if not p.is_dir() else sorted(p.rglob("*")):
                if f.name != ".DS_Store" and not f.is_symlink():
                    z.write(f, f.relative_to(p.parent))
    return at


_NOT_HOME = {"library", "appdata", "node_modules", "applications"}


def biggest(root: Optional[Path] = None, budget: float = 5.0) -> List[Tuple[int, Path]]:
    end, got = time.monotonic() + budget, []
    for at, dirs, names in os.walk(root or Path.home()):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in _NOT_HOME and not d.endswith((".photoslibrary", ".app"))]
        for x in names:
            if not x.startswith("."):
                p = Path(at, x)
                try:
                    got.append((p.lstat().st_size, p))
                except OSError:
                    pass
        got = sorted(got, reverse=True)[:5]
        if time.monotonic() > end:
            break
    return got


def same(folder_: Path, budget: float = 6.0) -> List[List[Path]]:
    """内容一模一样的几组：先比大小，再比内容。"""
    end, by, out = time.monotonic() + budget, {}, {}
    for p in _files(folder_):
        by.setdefault(p.stat().st_size, []).append(p)
    for n, ps in by.items():
        if n and len(ps) > 1:
            for p in ps:
                if time.monotonic() > end:
                    break
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    while chunk := f.read(1 << 20):
                        h.update(chunk)
                out.setdefault(h.digest(), []).append(p)
    return [v for v in out.values() if len(v) > 1]


def _kinds(folder_: Path, kind: str) -> List[Path]:
    return [p for p in _files(folder_) if is_kind(p, kind)]


def _warn(ps: List[Path], who: str) -> str:
    """有放不进回收站的：先说清删了找不回来。只记下问过的这几个，他答应了 _bin 才真删。"""
    global _agreed
    asked = _forever(ps)
    _agreed = (time.monotonic(), asked)
    gone = {p: why for p, why in asked.items() if why}
    if not gone:
        return ""
    if len(gone) < len(ps):
        return f"{who}里有 {len(gone)} 个放不进回收站，删了找不回来，都删吗？"
    why = next(iter(gone.values()))
    return f"{why}，{who}删了找不回来，要删吗？" if why.startswith("这里") else f"{who}{why}，删了找不回来，要删吗？"


def question(name: str, v: tuple) -> str:
    """要先问的那几样；返回空串表示不用问。没有那个文件的在这里就抛 NotMine。"""
    if name == "trash":
        ps = picked(v[0])
        return _warn(ps, _call(ps)) or (f"选中了 {len(ps)} 个，都放进{BIN}吗？" if len(ps) > 2 else "")
    if name == "trash-kind":
        ps = _kinds(folder(v[0]), v[1])
        return _warn(ps, f"{v[0]}里的 {len(ps)} 个{v[1]}") or f"{v[0]}里有 {len(ps)} 个{v[1]}，都放进{BIN}吗？" if ps else ""
    if name == "tidy":
        by = _sorted_out(place(v[0]))
        n = sum(map(len, by.values()))
        return f"{v[0]}上有 {n} 个文件，按{'、'.join(by)}分到 {len(by)} 个文件夹里，要整理吗？文件夹不动，也能撤回来。" if n else ""
    if name == "files":
        import filetalk
        return filetalk.question(v)
    return ""


RISKY = ("trash", "trash-kind", "tidy", "files")
JOBS = frozenset("files undo-last undo mkdir newfile open move copy rename trash trash-kind move-kind copy-kind tidy size path unzip zip reveal list biggest same hidden".split())


def _sorted_out(at: Path) -> Dict[str, List[Path]]:
    by: Dict[str, List[Path]] = {}
    for p in _files(at):
        by.setdefault(kind_of(p), []).append(p)
    return by


def _deleted(done: List[Tuple[Path, Path]], stuck: Stuck, who: str) -> str:
    if not done:
        return _none(stuck)
    lost = sum(now == GONE for _, now in done)
    left = f"；{_left(stuck)}" if stuck else ""
    if lost == len(done):
        return f"{who}删掉了，没进{BIN}，找不回来了{left}。"
    if lost:
        return f"{len(done) - lost} 个放进{BIN}了，要找回来就说撤销删除；另外 {lost} 个没进{BIN}，找不回来了{left}。"
    return f"{who}放进{BIN}了{left + '。' if stuck else '，'}要找回来就说撤销删除。"


def run(name: str, v: tuple) -> str:
    try:
        return _run(name, v)
    except PermissionError:
        return "系统没让我碰这个文件夹。" + ("系统设置 › 隐私与安全性 › 文件与文件夹 里允许 CangjieVoice 就行。" if MAC else "可能要管理员才行。")


def _run(name: str, v: tuple) -> str:
    if name in ("files", "undo-last"):
        import filetalk
        return filetalk.run(v) if name == "files" else filetalk.undo_last()
    if name == "undo":
        return undo(*v)
    if name == "mkdir":
        at = free_name(folder(v[0]) / safe_name(v[1]))
        at.mkdir()
        import filetalk
        filetalk._made.append((time.monotonic(), at))
        return f"{v[0] or ('这里' if front()[0] else '桌面')}{'上' if v[0] == '桌面' else ''}建好了「{at.name}」。"
    if name == "newfile":
        n = safe_name(v[1])
        at = free_name(folder(v[0]) / (n if re.search(r"\.\w{1,5}$", n) else n + ".txt"))
        at.touch()
        show(at)
        return f"「{at.name}」建好了，打开了，说要写什么就行。"
    if name == "open":
        p = _used() if v[0] == "used" else picked(v[0])[0]
        show(p, reveal=p.suffix.lower() in KINDS["安装包"] and p.suffix.lower() not in (".dmg", ".iso"))      # 安装程序不替他点开，指给他看
        return f"「{p.name}」" + ("找到了，是个安装程序，你看清楚再点开。" if p.suffix.lower() in KINDS["安装包"] and p.suffix.lower() not in (".dmg", ".iso") else "打开了。")
    if name in ("move", "copy"):
        ps, to, stuck = picked(v[0]), folder(v[1]), []
        with _noting("移动") if name == "move" else contextlib.nullcontext([]) as done:
            _send(ps, to, name == "copy", done, stuck)
        if not done:
            return _none(stuck) if stuck else f"本来就在{v[1]}里。"
        what = f"{'复制' if name == 'copy' else '移'}到{v[1]}了"
        return f"{len(done)} 个{what}；{_left(stuck)}。" if stuck else f"{_call(ps)}{what}。"
    if name == "rename":
        ps = picked(v[0])
        if len(ps) != 1:
            return f"选中了 {len(ps)} 个，一次只能给一个改名。"
        p, n = ps[0], safe_name(v[1])
        at = p.with_name(n if p.is_dir() or n.lower().endswith(p.suffix.lower()) else n + p.suffix)
        if os.path.lexists(at) and not _same(p, at):
            return f"这里已经有一个「{at.name}」了，换个名字。"
        try:
            p.rename(at)
        except OSError as e:
            return _none([(p, e)])
        _went("改名", [(p, at)])
        return f"改成「{at.name}」了。"
    if name == "trash":
        ps, stuck = picked(v[0]), []
        with _noting("删除") as done:
            _bin(ps, done, stuck)
        return _deleted(done, stuck, f"{len(done)} 个" if stuck else _call(ps))
    if name == "trash-kind":
        ps = _kinds(folder(v[0]), v[1])
        if not ps:
            return f"{v[0]}里没有{v[1]}。"
        stuck: Stuck = []
        with _noting("删除") as done:
            _bin(ps, done, stuck)
        return _deleted(done, stuck, f"{len(done)} 个{v[1]}")
    if name in ("move-kind", "copy-kind"):
        ps = _kinds(folder(v[0]), v[1])
        stuck = []
        with _noting("移动") if name == "move-kind" else contextlib.nullcontext([]) as done:
            _send(ps, folder(v[2]), name == "copy-kind", done, stuck)
        if not done:
            return _none(stuck) if stuck else f"{v[0]}里没有{v[1]}。"
        return f"{len(done)} 个{v[1]}{'复制' if name == 'copy-kind' else '移'}到{v[2]}了{f'；{_left(stuck)}' if stuck else ''}。"
    if name == "tidy":
        at = place(v[0])
        stuck = []
        with _noting("整理") as done:
            for kind, ps in _sorted_out(at).items():
                _send(ps, at / kind, False, done, stuck)
        if not done:
            return _none(stuck) if stuck else f"{v[0]}本来就很干净。"
        if stuck:
            return f"{v[0]}整理了一部分，挪了 {len(done)} 个；{_left(stuck)}。不习惯就说撤销整理。"
        return f"{v[0]}整理好了，{len(done)} 个文件分到了{'、'.join(dict.fromkeys(b.parent.name for _, b in done))}。不习惯就说撤销整理。"
    if name == "size":
        ps = picked(v[0])
        return f"{_call(ps)}{'一共' if len(ps) > 1 else '有'} {say_size(sum(_tree_size(p, time.monotonic() + 4) for p in ps))}。"
    if name == "path":
        at, ps = front()
        if not ps and at is None:
            raise NotMine("最前面不是文件夹")
        _clip("\n".join(str(p) for p in ps or [at]))
        return "路径复制好了，去要用的地方粘贴。"
    if name == "unzip":
        to = _unzip(picked(v[0])[0])
        show(to)
        return f"解压到「{to.name}」里了。"
    if name == "zip":
        at = _zip(picked(v[0]))
        return f"压缩成「{at.name}」了，{say_size(at.stat().st_size)}。"
    if name == "reveal":
        p = picked(v[0])[0]
        show(p, reveal=True)
        return f"「{p.name}」在这儿。"
    if name == "list":
        if v[0]:
            here: Optional[Path] = folder(v[0])
        else:
            here = front()[0]
            if here is None:
                raise NotMine("最前面不是文件夹")
        ps = items(here)
        if not ps:
            return f"{v[0] or '这里'}是空的。"
        by: Dict[str, int] = {}
        for p in ps:
            k = "文件夹" if p.is_dir() and not p.suffix else kind_of(p)
            by[k] = by.get(k, 0) + 1
        top = sorted(by.items(), key=lambda kv: -kv[1])[:4]
        return f"有 {len(ps)} 样：{'，'.join(f'{k} {n} 个' for k, n in top)}。最新的是「{max(ps, key=_when).name}」。"
    if name == "biggest":
        got = [x for x in biggest() if x[0] > 50 * 1024 ** 2][:3]
        return "最大的是" + "，".join(f"{p.parent.name}里的「{p.name}」{say_size(n)}" for n, p in got) + "。" if got else "没有特别大的文件。"
    if name == "same":
        got = same(folder(v[0]))
        n = sum(len(g) - 1 for g in got)
        return f"{v[0]}里有 {len(got)} 组内容一模一样的，多出来 {n} 个，比如「{got[0][1].name}」。" if got else f"{v[0]}里没有重复的文件。"
    if name == "hidden":
        return _hidden(bool(v[0]))
    raise OSError("不认识：" + name)


def _used() -> Path:
    """最近改过的那个文档（桌面、下载、文档里，两层以内）。"""
    got: List[Path] = []
    for d in ("桌面", "下载", "文档"):
        for sub in [place(d), *(x for x in (items(place(d)) if place(d).is_dir() else []) if x.is_dir())][:60]:
            try:
                got += [p for p in _files(sub) if kind_of(p) in ("文档", "表格", "幻灯片")]
            except OSError:
                pass
    if not got:
        raise NotMine("没找到")
    return max(got, key=lambda p: p.stat().st_mtime)


def _hidden(on: bool) -> str:
    if MAC:
        import macsys
        macsys.sh("/usr/bin/defaults", "write", "com.apple.finder", "AppleShowAllFiles", "-bool", "true" if on else "false")
        subprocess.run(["/usr/bin/killall", "Finder"], capture_output=True, timeout=5)      # 访达自己会马上重新打开，窗口还在
    elif WIN:
        import ctypes
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Hidden", 0, winreg.REG_DWORD, 1 if on else 2)
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    else:
        import linuxsys
        want = "true" if on else "false"
        if linuxsys.gnome("org.gtk.Settings.FileChooser", "show-hidden", want) != want:
            raise OSError("没改成")
    return "隐藏的文件显示出来了。" if on else "隐藏的文件收起来了。"
