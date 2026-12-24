"""按你说的名字，直接在硬盘里找文件夹和文件；找到几个、或者没找到，就问一句具体的。

以前是让看图模型在屏幕上点来点去地找，常常点错。现在直接扫硬盘：四层深、全部盘不到 1 秒（实测），不建索引，不联网。
- `parse(话)`     听出要找什么：哪个盘、叫什么、是文件夹还是文件
- `search(…)`    找，按像不像排好
- `Ask`          找到几个 / 没找到时的那句问话；`answer()` 听懂你的回答（“E 盘那个”“第二个”“里面有 xx”）
"""
from __future__ import annotations

import itertools
import os
import re
import string
import sys
import time
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

DEPTH = 4
DEEPER = 7             # 四层里没有，再往深处找
BUDGET_S = 2.0         # 盘太慢时到点就停，用已经找到的
ASK_TTL_S = 90
SURE, MAYBE = 0.8, 0.62

_SKIP = {"windows", "program files", "program files (x86)", "programdata", "node_modules", "system volume information", "appdata",
         "site-packages", "__pycache__", "venv", "recovery", "perflogs", "msocache", "windowsapps", "library", "proc", "sys", "dev"}
RISKY = {".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".msi", ".scr", ".reg", ".lnk", ".pif", ".hta", ".cpl", ".jar"}

_KINDS = {"表格": (".xlsx", ".xls", ".csv"), "excel": (".xlsx", ".xls", ".csv"), "ppt": (".pptx", ".ppt"), "幻灯片": (".pptx", ".ppt"),
          "pdf": (".pdf",), "word": (".docx", ".doc"), "文档": (".docx", ".doc", ".pdf", ".md", ".txt"),
          "图片": (".png", ".jpg", ".jpeg", ".webp", ".gif"), "照片": (".png", ".jpg", ".jpeg", ".heic"),
          "视频": (".mp4", ".mov", ".mkv", ".avi", ".webm"), "压缩包": (".zip", ".rar", ".7z"), "文件": ()}
_LEAD = r"(?:那|好|嗯|行|然后|接着|再|现在|先|快|你|我|请|麻烦|给我|帮我|帮忙|直接|就|能不能|可以|想|要|去|，|,|\s)*"
_VERB = r"(?:打开(?:一?下(?!载))?|开(?:一下)?|进入到?|进到?|切到|切换到|找(?:一?下(?!载)|到|找)?|搜(?:一?下(?!载))?|看(?:一?下(?!载)|看)|去到?|定位到?)"
_DRIVE = re.compile(r"(?:我是|就是|是)?(?:在|去|到)?\s*(?<![a-z])(?P<d>[a-z])\s*(?:盘|磁盘|槃|判|panel?)(?:里面?|上面?(?!海)|中)?", re.I)
_DRIVE_ZH = re.compile(r"(?<=打开|是在|就在|开下|一下|在我)\s*(?P<d>[一亿意依低弟地迪西希喜])\s*盘(?=里|的|上|有|$|\s|[，,。])")   # “E 盘”常被听成“一盘”，D 盘成“地盘”
_ONLINE = re.compile(r"网盘|云端|云盘|飞书|语雀|书签|收藏夹|邮箱|微信|钉钉|网页|网站|标签|浏览器", re.I)
_TAIL = re.compile(r"(?:这个|那个|的)?\s*(?P<k>文件夹|文件家|目录|文件|文档|表格|excel|ppt|幻灯片|pdf|word|图片|照片|视频|压缩包)(?:里面?|那边)?(?:吧|呗|啊|呀|呢|吗|一下|给我)*$", re.I)
_FILLER = re.compile(r"^(?:里面?|上面?|下面|底下|中|根目录)?(?:的|有个|有一个|有|那个|这个|一个|叫做?|名字是|名叫|名为|我的|我|是|在|把|将|找|,|，|\s)+|(?:的|这个|那个|叫|,|，|\s)+$")
# 系统自带的几个文件夹、“我的电脑”这类：原来就有秒开的路，不用扫硬盘
_KNOWN = re.compile(r"^(?:桌面|下载|文档|图片|照片|视频|音乐|回收站|我的电脑|此电脑|资源管理器|文件资源管理器|新的?|新建的?|上[一级层]*|父|当前|最近的?|刚才的?|刚刚的?|另一?个|其他的?|第.个|所有的?|全部的?)$")


OPEN = re.compile(rf"^{_LEAD}(?:打开|开一?下|开|进入|进到?|点开|双击)|(?:打开|点开)(?:一?下|吧|看看)*[\s。.!！]*$", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s.lower())


def join_letters(text: str) -> str:
    """识别会把字母一个个念出来的词分开写：“O P C 文件夹” → “OPC 文件夹”。"""
    return re.sub(r"(?<![A-Za-z])[A-Za-z](?:[ .、][A-Za-z](?![A-Za-z]))+", lambda m: re.sub(r"[ .、]", "", m.group()), text or "")


@dataclass
class Want:
    name: str = ""
    drive: str = ""
    folder: Optional[bool] = True   # True 文件夹，False 文件，None 没说（两样都找）
    exts: Tuple[str, ...] = ()
    inside: str = ""        # “books 里的雅思”：上级目录叫 books
    find: bool = False      # 说的是“找”，不是“打开”
    sure: bool = True       # 说得够明白，找不到就该问；False 表示也可能指网页上的东西，找不到就交给看屏幕的那一路
    rest: str = ""          # 后面还有别的要求：“……，看看里面有什么”

    @property
    def what(self) -> str:
        return {True: "文件夹", False: "文件", None: "文件夹或文件"}[self.folder]


def _drive(text: str) -> Tuple[str, str]:
    """(盘符, 去掉盘符后的话)。"""
    m = _DRIVE.search(text)
    if m:
        return m.group("d").upper(), (text[:m.start()] + " " + text[m.end():]).strip()
    m = _DRIVE_ZH.search(text)
    if m:
        d = "E" if m.group("d") in "一亿意依" else "C" if m.group("d") in "西希喜" else "D"
        return d, (text[:m.start()] + " " + text[m.end():]).strip()
    return "", text


def _is_site(said: str) -> bool:
    from desktop import apps, everyday, sites
    name = re.sub(rf"^{_LEAD}(?:{_VERB})?|(?:吧|呗|啊|呀|一下)+$", "", said, flags=re.I).strip()
    return sites.find(name) is not None or apps.norm_key(name) in apps.APP_ALIAS_TABLE or bool(everyday.IN_APP.fullmatch(name))


def is_app(text: str) -> bool:
    """“打开微信”：说的就是软件或网站，不用去查开着的文件夹（Windows 上查一次近 1 秒）。“打开里面的微信”不算。"""
    return _is_site(re.sub(r"[\s。.!！?？~～]+$", "", join_letters(text).strip()))


def parse(text: str, asked: bool = False) -> Optional[Want]:
    """听出是不是要找本机的文件夹 / 文件。asked：刚在说找文件夹的事，没有“打开”两个字也算。"""
    s = re.sub(r"[\s。.!！?？~～]+$", "", join_letters(text).strip())
    if _ONLINE.search(s):
        return None
    parts = re.split(r"[，,。；;]|然后|接着|并且|再(?=帮|给|看|把)", s, maxsplit=1)
    head, rest = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
    if rest and _DRIVE.fullmatch(head):       # “E 盘，打开 OPC 文件夹”
        head, rest = f"{head}{rest}", ""
    drive, head = _drive(head)
    seeks = re.match(rf"^{_LEAD}(?:找|搜|定位)", head) and re.search(r"(?:那个|这个)(?:表格?|视频)$", head)      # “找一下预算那个表格”：是找文件，不是切工作表
    if not drive and not seeks and _is_site(head):
        return None                           # “打开腾讯视频”：是网站 / 软件的名字，不是叫“腾讯”的视频文件
    m = re.match(rf"^{_LEAD}(?P<v>{_VERB})?(?P<body>.*)$", head, re.I)
    verb, name = m.group("v") or "", m.group("body").strip()
    t = _TAIL.search(name)
    kind = (t.group("k").lower() if t else "").replace("文件家", "文件夹")
    if not verb and not (asked and (drive or kind)):
        return None
    seek = verb.startswith(("找", "搜", "定位"))
    under = re.match(r"^.{1,16}?(?:文件夹|目录)(?:里面?|下面|底下)的?\s*.{2,20}$", name)      # “工作文件夹里的预算”：没说预算是文件还是文件夹
    if not (drive or kind or under):
        return None
    if re.search(r"(?:有|是)(?:些)?(?:什么|啥|哪些)|多少|怎么|为什么|最大|最近|最新", name):
        return None                           # 问句、要比较的，不是一个名字
    if t:
        name = name[:t.start()]
        if kind == "文档" and re.search(r"word\s*$", name, re.I):
            name, kind = re.sub(r"word\s*$", "", name, flags=re.I), "word"
    folder = True if kind in ("文件夹", "目录") else False if kind else None
    for _ in range(3):
        name = _FILLER.sub("", name.strip())
    name = name.strip(" “”\"'")
    inside = ""
    m = re.match(r"^(.{1,16}?)(?:文件夹|目录)?(?:里面?|下面|底下)的?\s*(.{1,20})$", name)
    if m and not drive or m and len(m.group(1)) >= 2:
        inside, name = _FILLER.sub("", m.group(1).strip()), _FILLER.sub("", m.group(2).strip())
    if not name:
        return Want(drive=drive, rest=rest) if drive and folder is not False else None
    if len(_norm(name)) == 1 and not _norm(name).isascii():
        return None                           # “找个文档”：没说是哪个
    if (_KNOWN.match(name) and not drive) or len(_norm(name)) > 24 or not _norm(name):
        return None
    return Want(name=name, drive=drive, folder=folder, exts=_KINDS.get(kind, ()) if folder is False else (), inside=inside, find=seek,
                sure=bool(drive or folder or seek), rest=rest)


# ---------------------------------------------------------------- 找

def drives() -> List[str]:
    if sys.platform.startswith("win"):
        import ctypes
        k = ctypes.windll.kernel32
        mask = k.GetLogicalDrives()
        roots = [f"{c}:\\" for i, c in enumerate(string.ascii_uppercase) if mask >> i & 1]
        return [r for r in roots if k.GetDriveTypeW(ctypes.c_wchar_p(r)) in (2, 3)]   # 本机硬盘和 U 盘；网络盘太慢，不扫
    return [str(Path.home())]


_ALIKE = [set("bpdtegcv"), set("ahkj"), set("mn"), set("fsx"), set("iy"), set("uq")]   # 念字母时容易听混的


def usual() -> List[str]:
    """人平时放东西的地方。Windows 要从盘根一层层扫，慢电脑上两秒还没扫到桌面就到点了，得先看这几处。"""
    if not sys.platform.startswith("win"):
        return []
    import filejobs
    return [str(p) for p in map(filejobs.place, ("桌面", "文档", "下载")) if p.is_dir()]


def _letters_alike(a: str, b: str) -> bool:
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(a) == len(b) and 2 <= len(a) <= 6 and len(diff) == 1 and any(diff[0][0] in g and diff[0][1] in g for g in _ALIKE)


def likeness(said: str, name: str) -> float:
    """说的名字和真实名字有多像（0..1）：字面、读音、念字母听混、一两个字的差别。"""
    a, b = _norm(said), _norm(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a.isascii() and b.isascii():
        if _letters_alike(a, b):
            return 0.85
        if len(a) >= 4 and a in b:
            return 0.7 + 0.2 * len(a) / len(b)
        r = SequenceMatcher(None, a, b, autojunk=False).ratio()
        return 0.95 * r if min(len(a), len(b)) >= 4 and r >= 0.7 else 0.0
    from desktop import phonetic
    x, y = phonetic.syllables(a), phonetic.syllables(b)
    if x and x == y:
        return 0.96
    if len(a) >= 2 and a in b:
        return 0.7 + 0.2 * len(a) / len(b)
    if min(len(x), len(y)) >= 2 and x and y:
        cost = sum(phonetic.same(p, q) for p, q in zip(x, y)) / max(len(x), len(y)) if len(x) == len(y) else 0.0
        r = SequenceMatcher(None, x, y, autojunk=False).ratio()
        best = max(cost, 0.95 * r)
        return best if best >= MAYBE else 0.0
    return 0.0


@dataclass
class Hit:
    path: str
    score: float
    depth: int
    folder: bool = True

    @property
    def name(self) -> str:
        return os.path.basename(self.path.rstrip("\\/")) or self.path

    @property
    def drive(self) -> str:
        return self.path[0].upper() if self.path[1:2] == ":" else ""

    def where(self) -> str:
        """说给人听的位置：“E 盘的 Opc”“D 盘 books 里的 Opc”。"""
        if re.fullmatch(r"[A-Za-z]:[\\/]*", self.path):
            return f"{self.drive} 盘"
        parent = os.path.basename(os.path.dirname(self.path.rstrip("\\/")))
        at = f"{self.drive} 盘" if self.drive else ""
        if parent:
            at += f"{' ' if at else ''}{parent[:16]} 里"
        return f"{at}的 {self.name[:24]}" if at else self.name[:24]


def _walk(roots: Sequence[str], depth: int, files: bool, t_end: float, enough: Callable[[], bool]) -> Iterable[Tuple[str, int, bool]]:
    level, k = list(roots), 1
    while level and k <= depth:
        if k > DEPTH and enough():
            return
        nxt: List[str] = []
        for d in level:
            if time.monotonic() > t_end:
                return
            try:
                with os.scandir(d) as it:
                    rows = list(it)
            except OSError:
                continue
            for e in rows:
                if e.name.startswith((".", "$", "~$")) or e.name.lower() in _SKIP:
                    continue
                try:
                    isd = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if isd:
                    yield e.path, k, True
                    nxt.append(e.path)
                elif files:
                    yield e.path, k, False
        level, k = nxt, k + 1


def search(want: Want, roots: Optional[Sequence[str]] = None, near: str = "", inside: str = "", depth: int = DEEPER) -> List[Hit]:
    """按像不像、再按深浅排好。先看桌面、文档、下载，再看整个盘。near：正开着的文件夹，里面的优先；inside：路径里要有的上级目录名。"""
    first: List[str] = []
    if roots is None:
        first = [p for p in usual() if not want.drive or p[0].upper() == want.drive]
        roots = [r for r in drives() if not want.drive or r[0].upper() == want.drive]
    if not roots:
        return []
    inside = inside or want.inside
    hits: List[Hit] = []
    t_end = time.monotonic() + BUDGET_S
    sure = lambda: any(h.score >= SURE for h in hits)      # noqa: E731
    files, seen = want.folder is not True, set()
    near_by = ((p, k + len(Path(r).parts) - 1, d) for r in first for p, k, d in _walk([r], DEPTH, files, t_end - BUDGET_S / 2, sure))      # 最多用掉一半时间
    for path, k, isd in itertools.chain(near_by, _walk(roots, depth, files, t_end, sure)):
        if want.folder not in (None, isd) or path in seen:
            continue
        if first:
            seen.add(path)
        base = os.path.basename(path)
        if not isd:
            stem, ext = os.path.splitext(base)
            if want.exts and ext.lower() not in want.exts:
                continue
            base = base if _norm(want.name) == _norm(base) else stem
        s = likeness(want.name, base)
        if s >= MAYBE and (not inside or any(likeness(inside, p) >= SURE for p in re.split(r"[\\/]", os.path.dirname(path)) if p)):
            hits.append(Hit(path, s, k, isd))
    if near:
        n = os.path.normcase(near.rstrip("\\/"))
        for h in hits:
            if os.path.normcase(os.path.dirname(h.path)) == n:
                h.depth = 0
    return sorted(hits, key=lambda h: (-round(h.score, 2), h.depth, len(h.path)))


def lookup(name: str, drive: str = "") -> List[Tuple[str, bool]]:
    """给规划器的 find 命令用：最像的几个 (完整路径, 是不是文件夹)。名字里带扩展名也行。"""
    d, rest = _drive(name)
    want = Want(name=_strip_tail(join_letters(rest)) or rest, drive=(drive or d).upper()[:1], folder=None)
    return [(h.path, h.folder) for h in search(want)[:6]]


def children(folder: str, text: str) -> Optional[Hit]:
    """“打开里面的 AgentVoice”“进 docs”：正开着的文件夹里就有这一项时，直接就是它。"""
    s = re.sub(r"[\s。.!！?？]+$", "", join_letters(text))
    s = re.sub(rf"^({_LEAD})(?:把)?(.{{1,24}}?)(?:给我)?(?:打开|点开|开)(?:一?下|吧|看看)*$", r"\1打开\2", s, flags=re.I)   # “里面的 xx 打开一下”
    m = re.match(rf"^{_LEAD}(?:打开|开一?下|开|进入|进到?|点开|双击)\s*(?P<x>.{{1,24}})$", s, re.I)
    if not m:
        return None
    name = _strip_tail(_FILLER.sub("", m.group("x").strip()))
    if not _norm(name) or _KNOWN.match(name):
        return None
    try:
        with os.scandir(folder) as it:
            rows = [Hit(e.path, max(likeness(name, e.name), 0.0 if e.is_dir() else likeness(name, os.path.splitext(e.name)[0])), 0, e.is_dir())
                    for e in it if not e.name.startswith((".", "$", "~$"))]
    except OSError:
        return None
    rows = sorted((h for h in rows if h.score >= 0.85), key=lambda h: -h.score)
    return rows[0] if rows and (len(rows) == 1 or rows[0].score - rows[1].score > 0.05) else None


def choose(hits: Sequence[Hit]) -> Tuple[Optional[Hit], List[Hit]]:
    """(有把握的那一个, 要问的候选)。同名的有好几个、又分不出主次时，不替用户做主。"""
    sure = [h for h in hits if h.score >= SURE]
    if not sure:
        return None, _spread(hits)
    top = sure[0]
    rivals = [h for h in sure if top.score - h.score < 0.08]
    if len(rivals) == 1 or top.depth == 0:
        return top, []
    if top.depth == 1 and all(h.depth >= 2 for h in rivals[1:]):   # 盘根目录下的 Opc，和埋在里面的同名目录：先开前者，说清是哪个
        return top, []
    return None, _spread(rivals)


def others(hits: Sequence[Hit], hit: Hit) -> List[Hit]:
    """开错了时可以换的那几个。"""
    rest = [h for h in hits if h.path != hit.path]
    return _spread([h for h in rest if h.score >= SURE] or (rest if len(hits) <= 3 else []))


# “我的简历在哪”“合同那个文件放哪儿了”：硬盘上真有几乎同名的才算找文件，钥匙、手机不会有
_WHERE_IS = re.compile(rf"{_LEAD}(?:我的(?P<a>[^，,。的]{{2,12}}?)(?:文件夹?|文档|表格)?|(?P<b>[^，,。]{{2,12}}?)(?:的|那个|这个)?(?:文件夹?|文档|表格))(?:现在)?(?:放|存|保存)?(?:在|到)?(?:了)?(?:哪里|哪儿|哪|什么地方)(?:了|啊|呀|呢)?")


def parse_bare(text: str) -> Optional[Want]:
    """“打开 OPC”“帮我找一下专科三年规划”：没说是文件夹还是别的。只在名字几乎一样时才算数，否则照旧看屏幕。"""
    s = re.sub(r"[\s。.!！?？~～]+$", "", join_letters(text).strip())
    if (at := _WHERE_IS.fullmatch(s)) and not _ONLINE.search(s) and not _KNOWN.match(name := _FILLER.sub("", (at["a"] or at["b"]).strip())) and 2 <= len(_norm(name)) <= 16:
        return Want(name=name, folder=None, find=True, sure=False)
    parts = re.split(r"[，,。；;]|然后|接着|并且", s, maxsplit=1)
    m = re.match(rf"^{_LEAD}(?P<v>打开(?:一?下)?|开(?:一下)?|找(?:一?下|到|找)?)\s*(?P<x>.{{2,20}})$", parts[0].strip(), re.I)
    if not m or _ONLINE.search(s) or _TAIL.search(m.group("x")):
        return None
    name = re.sub(r"(?<=.{2})(?:来)?(?:看看|看一下|瞧瞧)$", "", _FILLER.sub("", m.group("x").strip()))
    if _is_site(parts[0].strip()) or re.match(r"始|机", name) and m.group("v") == "开":
        return None                           # “开始放映”不是打开一个叫“始放映”的东西
    if not 2 <= len(_norm(name)) <= 16 or _KNOWN.match(name) or re.search(r"的|什么|怎么|哪|窗口|页面|软件|应用|第.|一个|开关|音乐|歌|视频", name):
        return None
    return Want(name=name, folder=None, find=m.group("v").startswith("找"), sure=False, rest=parts[1].strip() if len(parts) > 1 else "")


def _spread(hits: Sequence[Hit]) -> List[Hit]:
    out: List[Hit] = []
    for h in hits:
        if all(h.where() != o.where() for o in out):
            out.append(h)
    return out[:3]


# ---------------------------------------------------------------- 问一句，再听懂回答

_NEVER = re.compile(r"^(?:算了|不用了?|不找了|别找了|不要了|没事了?|取消|不开了)")
_YES = re.compile(r"^(?:对|是|是的|嗯+|好|好的|对的|没错|就是(?:它|这个|那个)?|就它|可以|行)(?:啊|呀|的|了|吧)?$")
_NO = re.compile(r"^(?:不是|不对|都不是|没有|不)(?:这些|这个|那个|它)?(?:啊|呀|的)?$")
_NUM = {"一": 0, "二": 1, "两": 1, "三": 2, "1": 0, "2": 1, "3": 2}


@dataclass
class Ask:
    want: Want
    options: List[Hit] = field(default_factory=list)
    at: float = 0.0
    tries: int = 1

    def question(self) -> str:
        what = self.want.what
        if len(self.options) > 1:
            names = "，".join(h.where() for h in self.options)
            return f"找到{'两三'[len(self.options) - 2]}个：{names}。要哪个？"
        if self.options:
            return f"没找到叫{self.want.name}的{what}，是{self.options[0].where()}吗？"
        at = f"{self.want.drive} 盘里" if self.want.drive else ""
        if self.tries > 1:
            return f"{at}还是没找到{self.want.name}。你先打开它外面那层，或者说说里面有什么？"
        return f"{at}没找到叫{self.want.name}的{what}。它在哪个盘，或者里面有什么？"


def answer(ask: Ask, text: str, find: Callable[..., List[Hit]] = search):
    """听用户怎么回答。返回 Hit（就是它）、Ask（再问一句）、""（不找了）或 None（说的是别的事）。"""
    s = re.sub(r"[\s。.!！?？~～，,]+$", "", join_letters(text).strip())
    if _NEVER.match(s):
        return ""
    if ask.options:
        if len(ask.options) == 1 and _YES.match(s):
            return ask.options[0]
        m = re.search(r"第\s*([一二两三123])\s*个?|^([一二三123])$", s)
        if m:
            i = _NUM[m.group(1) or m.group(2)]
            return ask.options[i] if i < len(ask.options) else ask
        if re.search(r"最后(?:面)?(?:一个|那个)?|后面那个", s):
            return ask.options[-1]
        if re.search(r"^(?:前面|上面)(?:的|那个)|随便|都行|都可以", s):
            return ask.options[0]
        if _NO.match(s):
            return Ask(ask.want, [], tries=ask.tries)
    m = re.search(r"里面?(?:有|是|放着?|存着?)(?:个|一个|一些|叫)?(?P<x>.{2,20})$", s)
    if m and not re.search(r"什么|啥|哪些", m.group("x")):
        inner = _strip_tail(m.group("x"))
        for folder in (True, False):
            w = Want(name=inner, drive=ask.want.drive, folder=folder)
            got = [h for h in find(w) if h.score >= SURE]
            if got:
                up = os.path.dirname(got[0].path)
                return Hit(up, 1.0, max(0, got[0].depth - 1), True)
        return Ask(ask.want, [], tries=ask.tries + 1)
    drive, _ = _drive(s)
    w = parse(s, asked=True)
    if w is not None and w.name:
        want = replace(ask.want, name=w.name, drive=w.drive or ask.want.drive, folder=ask.want.folder if w.folder is None else w.folder,
                       exts=w.exts or ask.want.exts, inside=w.inside, rest=ask.want.rest or w.rest)
        return _again(ask, want, find)
    if drive:
        here = [h for h in ask.options if h.drive == drive]
        if len(here) == 1:
            return here[0]
        return _again(ask, replace(ask.want, drive=drive), find)
    if ask.options:
        near = sorted(((max(likeness(_strip_tail(s), p) for p in re.split(r"[\\/]", h.path) if p), h) for h in ask.options), key=lambda x: -x[0])
        if near[0][0] >= SURE and (len(near) == 1 or near[0][0] - near[1][0] > 0.05):
            return near[0][1]
    m = re.match(r"^(?:在|就在|它在)?(?P<x>.{2,16}?)(?:里面?|下面?|底下|文件夹里?|目录里?)$", s)
    if m:
        got = find(ask.want, inside=_strip_tail(m.group("x")))
        return _settle(ask, ask.want, got)
    m = re.match(r"^(?:是|叫|名字(?:是|叫)|应该(?:是|叫))(?:叫)?(?P<x>.{2,16}?)(?:，?不是.*)?$", s)
    if m:
        return _again(ask, replace(ask.want, name=_strip_tail(m.group("x")), inside=""), find)
    return None


def _strip_tail(s: str) -> str:
    s = _TAIL.sub("", s.strip())
    return re.sub(r"^(?:是|在|那个|这个|叫|的)+|(?:那个|这个|里面?|的|吧|啊|呀)+$", "", s).strip()


def _again(ask: Ask, want: Want, find):
    return _settle(ask, want, find(want))


def _settle(ask: Ask, want: Want, hits: List[Hit]):
    one, some = choose(hits)
    return one if one is not None else Ask(want, some, tries=ask.tries + 1)


FILE_OPEN_S = 10.0


def _wait_front(stem: str) -> bool:
    """等标题里带这个文件名的窗口真的出现，再拿到最前面。Word 冷启动要好几秒，没出来之前不能说打开了。"""
    from desktop.backends.windows import bring_hwnd_to_front
    from desktop.explorer import _enum_windows_win32
    key, end = _norm(stem), time.monotonic() + FILE_OPEN_S
    while time.monotonic() < end:
        w = next((w for w in _enum_windows_win32() if key and key in _norm(str(w.get("title") or ""))
                  and not re.match(r"(?i)arke|explorer", str(w.get("process") or ""))), None)
        if w is not None:
            return bring_hwnd_to_front(int(w["hwnd"]))
        time.sleep(0.15)
    return False


def open_hit(hit: Hit, reveal: bool = False) -> bool:
    """真的打开；返回有没有弹到最前面。可执行文件不直接运行，只在文件夹里选中它。"""
    if hit.folder:
        from desktop.explorer import open_folder
        r = open_folder(hit.path)
        if not r.get("ok"):
            raise OSError(str(r.get("error")))
        return bool(r.get("brought_to_front", True))
    if reveal or os.path.splitext(hit.path)[1].lower() in RISKY:
        if sys.platform.startswith("win"):
            import subprocess
            subprocess.Popen(f'explorer.exe /select,"{os.path.normpath(hit.path)}"')
            return True
        return open_hit(Hit(os.path.dirname(hit.path), 1.0, 0, True))
    if sys.platform.startswith("win"):
        os.startfile(hit.path)  # noqa: S606 —— 文档类文件交给默认程序
        return _wait_front(os.path.splitext(hit.name)[0])
    else:
        import subprocess
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", hit.path])
    return True
