"""他常做的事：只从真办成的里头数出来，说半句也能接上（“老样子”“打开平时那个”“老样子搜一下猫”）。

- 位置：memory.json 旁边的 habits.json，只在这台电脑里；不问模型，全是数数。
- 只记四样：常打开什么（open）、常发消息给谁（msg）、搜东西常去哪（search）、看视频要不要全屏（full）。
  记的只有名字、几点、当时最前面是哪个软件；消息写了什么、搜了什么、表里填了什么，一概不记。
- 会淡：两周减一半，两个月没做就没了。够次数、不止一天、最近还在做，才算习惯。
- 他说“不对”的那次不算；照习惯办错了，同一个时段不再拿它猜；他改成的那个马上记住。
- 大脑和语音服务是两个进程，都会写：读写前先看文件变没变，以文件为准（跟 memory.py 一样）。坏了、没有，都当没有习惯。
- 只帮忙猜他说的是哪个：发送、付款、删除前该问的照问，收信人猜出来也要先问一声。
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import List, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

import heard
import memory as mem

KINDS = ("open", "msg", "search", "full")
MAX_KEPT, MAX_HITS, A_DAY = 60, 30, 3      # 最多留几条；一条最多留几次；一天最多算几次（一下午来回切二十次，不等于天天用）
HALF_DAYS, GONE_DAYS = 14.0, 60.0
ENOUGH, DAYS, FRESH_DAYS = 2.5, 2, 21.0      # 淡过之后还有这么多次、不止一天、最近三周做过，才算习惯
TAUGHT_DAYS = 60.0                         # 他亲口改过的，记这么久
CLEAR = 1.8                                # 比第二名多出这么多倍才算“明显的一个”
MAX_NAME = 20
SLOT = "〔哪个〕"                           # 还不知道是哪个时先占着位置，等他说
DAY = 86400.0


def part_of_day(ts: float) -> str:
    h = time.localtime(ts).tm_hour
    return "夜里" if h < 5 else "早上" if h < 11 else "下午" if h < 18 else "晚上"


# ---------------------------------------------------------------- 听懂

_USUAL = (r"(?:(?:按照?|照着?)?(?:我的?)?(?:老样子|老规矩|老习惯)|照旧|照常|(?:跟|和|像|照)我?(?:平时|平常|往常|以往|以前)的?(?:一样|那样)|(?:按照?|照着?)我?(?:平时|平常)的?(?:习惯|那样|来))")
_LEAD = r"(?:请|帮我|给我|你|就|还是|那|再|电脑|[，,\s])*"
_TAIL = r"(?:来|办|做|弄|打开|吧|呗|啊|呀|就行|就好|一下|[，,\s])*"
_ONLY = re.compile(_LEAD + _USUAL + _TAIL)
_DOES = r"(?=(?:打开|开|搜|查|放|播|看|发|给|把|点))"
_FIRST = re.compile(_LEAD + _USUAL + r"[，,\s]*(?:的?(?:方式|办法)[，,\s]*)?" + _DOES + r"(?P<rest>.{1,60})")
_LAST = re.compile(_LEAD + _DOES + r"(?P<rest>.{1,60}?)[，,\s]*(?:还是|就|也|要)?" + _USUAL + _TAIL)
_THING = r"(?:软件|程序|应用|app|网站|网页|页面)?"
_THAT = re.compile(rf"{_LEAD}(?:打开|开)(?:一下)?(?:(?:那|内)一?个{_THING}|(?P<often>我?(?:平时|平常|经常|常)(?:用|开|看|去|上|打开)?的?(?:那一?个)?{_THING}|老地方))(?:吧|啊|呀)?", re.I)
_TO_HIM = re.compile(r"(?:^|[给跟向对和])(?:他们?|她们?|对方)(?=发|说|讲|回|留|打|$)")
_JUST_TO_HIM = re.compile(_LEAD + r"(?:发|回)给?(?:他们?|她们?|对方)(?:吧|啊|呀)?")
_SEARCH = re.compile(r"(?:帮我|给我|去)?(?:搜索一?下|搜一?搜|搜一?下|搜索|搜|查一?下|查查)[，,\s]*(?P<q>.{1,40})")
_VIDEO = re.compile(r"视频|电影|这一?集|第.{1,3}集|直播|动漫|番|剧")
_OF_HABIT = r"(?:老?习惯|(?:平时|经常|常)(?:做|用|开)的(?:那?些|事|活|东西)*)"
_DROP = r"(?:清空|清除|清掉|忘掉|忘了|忘记|删掉|删除|别记|不要记)"
_WIPE = re.compile(rf"(?:你|请|帮我|给我)*{_DROP}(?:你)?(?:记(?:住|下|着)?的?)?(?:所有|全部)?我的?(?:所有|全部|那些|这些)?的?{_OF_HABIT}(?:了|吧)?|(?:你|请|帮我)*把(?:你记(?:住|下|着)?的?)?我的?(?:所有|全部|那些)?的?{_OF_HABIT}(?:都|全|全都|给我)*{_DROP}(?:了|吧)?")
_DROP_ONE = re.compile(rf"(?:你|请|帮我|把)*{_DROP}(?:我)?(?P<x>.{{2,24}}?)(?:这个|那个|的)?习惯(?:了|吧)?")


# “忘掉打开微信这个习惯”里除了名字以外的字
_NOT_NAME = (r"打开|开|启动|去|到|上|用|看|给|跟|和|还有|以及|找|在|里面?|搜索|搜东西|搜|查东西|查|东西|发消息|发信息|发微信|发|消息|聊天|联系|视频|时候?|就|要|全屏|每天|早上|上午|中午|下午|晚上|夜里|平时|经常|总是|常|老是?|我|你|他|她"
             r"|记(?:住|着|下)?|的|了|那个|这个|那条|这条|软件|程序|应用|网站|网页|app|[\s，,、“”「」]")


class Ask(NamedTuple):
    """他这半句话指的是哪一类事。"""
    kind: str = ""         # open / msg / search / full；空 = 光说“老样子”，哪一类都行
    task: str = ""         # 补全之后的样子，SLOT 是还不知道的那个
    rest: str = ""         # 去掉“老样子”剩下的话
    plainly: bool = True   # 明说了照平时来；“打开那个”不算，先看是不是在说刚才的事


def _bare(text: str) -> str:
    return re.sub(r"^[\s，,。]+|[\s。.!！~～]+$", "", str(text or ""))


def wants(text: str) -> Optional[Ask]:
    """“老样子”“照旧打开”“老样子搜猫”“打开那个”“给他发消息说我到了” → 指的哪一类；平常的话返回 None。只看字，不到 0.1 毫秒。"""
    s = _bare(text)
    if not 2 <= len(s) <= 80 or re.search(r"[？?]|[吗呢么]$", s):
        return None
    if _ONLY.fullmatch(s):
        return Ask("open", "打开" + SLOT) if "打开" in s else Ask()
    if m := _THAT.fullmatch(s):
        return Ask("open", "打开" + SLOT, "", bool(m["often"]))
    if m := _FIRST.fullmatch(s) or _LAST.fullmatch(s):
        return _about(m["rest"].strip(" ，,"))
    if _JUST_TO_HIM.fullmatch(s):
        return Ask("msg", f"给{SLOT}发消息", "", False)
    if _TO_HIM.search(s):
        return _to(s, False)
    return None


def _about(rest: str) -> Optional[Ask]:
    if re.fullmatch(r"(?:打开|开)(?:一下)?", rest):
        return Ask("open", "打开" + SLOT)
    if re.fullmatch(r"(?:发|给.{1,2}发)(?:一?[条个])?(?:消息|信息|微信)", rest):
        return Ask("msg", f"给{SLOT}发消息")
    if _TO_HIM.search(rest):
        return _to(rest, True)
    if m := _SEARCH.fullmatch(rest):
        return Ask("search", f"在{SLOT}搜索{m['q'].strip()}", rest)
    if re.match(r"(?:打开|开|放|播|看|点|把)", rest) and _VIDEO.search(rest) and "全屏" not in rest:
        return Ask("full", rest + "，然后全屏", rest)
    return None


def _to(s: str, plainly: bool) -> Optional[Ask]:
    from desktop import chat
    msg = chat.parse(s)
    if msg is None or msg.who or msg.nth or msg.only:
        return None
    return Ask("msg", f"{'在' + msg.app + '里' if msg.app else ''}给{SLOT}发消息" + (f"说{msg.what}" if msg.what else ""), "", plainly)


def wants_wipe(text: str) -> bool:
    return bool(_WIPE.fullmatch(_bare(text)))


def wants_drop(text: str) -> str:
    """“忘掉打开微信这个习惯” → “打开微信”。"""
    m = _DROP_ONE.fullmatch(_bare(text))
    return m["x"] if m and not wants_wipe(text) else ""


# ---------------------------------------------------------------- 办成了什么

class Deed(NamedTuple):
    kind: str
    name: str


_ASKED_OPEN = re.compile(r"打开|启动|切换?到|切回|回到|进入|^(?:帮我|给我|请)*(?:开|去|上|看)")
_FILE = re.compile(r"[\\/]|\.(?!com$|cn$|net$|org$|io$|ai$|dev$|tv$|me$|cc$|app$)[a-z0-9]{1,5}$", re.I)
_PROGRAM = re.compile(r"\.(?:app|exe|lnk|url|appref-ms|msc|cpl|desktop|cmd|bat)\b", re.I)
_QUERY = {"q", "wd", "word", "keyword", "query", "search", "search_query", "searchkey", "kw", "key", "k", "w", "s", "p", "term", "qw"}
_VAGUE = re.compile(r"(?:这|那|哪|第|上一|下一).{0,3}(?:个|页|张|条|集|首).*|它|东西|文件夹?|窗口|标签页?|网页|桌面|新.{0,4}")


def fit(name: str) -> str:
    """能记的名字：短、像个名字、不是密码证件。不能记的返回空串。"""
    s = re.sub(r"\s+", " ", str(name or "")).strip(" 「」“”\"'，,。.!！")
    return s if 1 < len(s) <= MAX_NAME and heard.plain(s) and not _VAGUE.fullmatch(s) and not mem.SECRET.search(s) and "://" not in s and not re.search(r"[，,。；;？?@\n]|\d{6,}", s) else ""


def _named(name: str) -> str:
    from desktop import sites
    s = sites.find(name) or sites.find(sites.split(name)[0])
    return s.names[0] if s is not None else name


def _site(url: str) -> str:
    """网址只留是哪个站：后面那一串（搜了什么、看哪一页）不记。"""
    from desktop import sites
    s = sites.of_url(url)
    return s.names[0] if s is not None else re.sub(r"^www\.", "", urlsplit(url).hostname or "")


def _is_search(url: str) -> bool:
    from desktop import sites
    s = sites.of_url(url)
    return s is not None and s.search and url.startswith(s.search.split("{")[0]) or any(k.lower() in _QUERY for k in parse_qs(urlsplit(url).query)) or "/search" in urlsplit(url).path


def deeds(said: str, steps: Sequence[Tuple[str, str, str, str]], instant: str = "", sent_to: str = "") -> List[Deed]:
    """办成的一件事里，哪些值得数。steps：真执行了的 (动作, 参数, 名字, 细节)；sent_to：核对过真发出去了，发给了谁。"""
    out: List[Deed] = []
    low = str(said or "").lower()
    if name := fit(sent_to):
        out.append(Deed("msg", name))
    if instant == "video-fullscreen":
        out.append(Deed("full", "全屏"))
    for verb, text, label, detail in steps:
        text, detail = str(text or "").strip(), str(detail or "")
        if verb == "open":
            url = text if "://" in text else ""
            if url and _is_search(url):
                site = _site(url)
                # 没说去哪搜时是我替他选的搜索引擎，不是他的习惯
                if site and (site.lower() in low or site not in ("必应", "Bing", "bing", "bing.com")):
                    out.append(Deed("search", site))
                continue
            target = re.sub(r"^(?:open(?: -a)?|ShellExecute|OpenFolder|Launch|xdg-open|gtk-launch|gio open)\s+", "", detail)
            if not url and (_FILE.search(text) or detail.startswith("OpenFolder") or re.match(r"/|~|[a-z]:\\", target, re.I) and not _PROGRAM.search(target)):
                continue      # 打开的是文件、文件夹
            name = _site(url) if url else _named(text)
            if name and (_ASKED_OPEN.search(said) or heard.plain(name) in heard.plain(said)):
                out.append(Deed("open", name))
        elif verb == "go":      # 已经开着、切过去的：他说的名字就是那个窗口、那个标签页，才算
            m = re.search(r"(?:打开|切换?到|切回|回到)(?:一下)?(.{2,20}?)(?:的?(?:窗口|标签页?|网页|页面|那边))?[吧啊呀。.!！\s]*$", said)
            parts = [heard.plain(p) for p in re.split(r"\s*[-–—|·_]\s*", label or "")]
            if m and not _FILE.search(m[1]) and not _FILE.search(label or "") and heard.plain(m[1]) and heard.plain(m[1]) in parts:
                out.append(Deed("open", _named(m[1])))
    return [Deed(d.kind, fit(d.name)) for d in dict.fromkeys(out) if fit(d.name)]


# ---------------------------------------------------------------- 存、数

def default_path() -> Path:
    p = (os.environ.get("AV_HABITS_PATH") or "").strip()
    return Path(p).expanduser() if p else mem.default_path().with_name("habits.json")


def _row(d) -> Optional[dict]:
    """文件里的一条；不像样的不要。"""
    try:
        times = lambda k: {str(a): float(b) for a, b in (d.get(k) or {}).items()}      # noqa: E731
        got = {"id": int(d["id"]), "kind": d["kind"], "name": fit(d["name"]), "hits": sorted([float(t), str(f)[:40]] for t, f in d["hits"])[-MAX_HITS:], "yes": times("yes"), "no": times("no")}
    except (TypeError, KeyError, ValueError, AttributeError):
        return None
    return got if got["kind"] in KINDS and got["name"] else None


_TRIES = 6 if os.name == "nt" else 2


def _patient(do):
    """Windows 上别的进程正好开着这个文件，会说“拒绝访问”：等一下再试，前后不到半秒。"""
    for i in range(_TRIES):
        try:
            return do()
        except PermissionError:
            if i == _TRIES - 1:
                raise
            time.sleep(0.03 * (i + 1))


class Habits:
    def __init__(self, path: Optional[os.PathLike] = None, clock=time.time):
        self.path, self.clock = Path(path) if path else default_path(), clock
        self._lock = threading.RLock()
        self.rows: List[dict] = []
        self._next, self.wiped = 1, 0      # wiped：清空过几次。清空之前办的、还没来得及写下的，不再写进来
        self._seen: Optional[tuple] = None
        self._unread = False      # 文件在、可这会儿读不出来（正被别的进程占着）：不知道里面有什么，就不往里写
        self._broken = False      # 内容坏了：当没有习惯用，写新的之前先把坏的那份留下
        self._line: Tuple[object, str] = (None, "")      # 给模型看的那行：文件没变、还是这个钟点，就不重算
        self.sync()

    def _stamp(self) -> Optional[tuple]:
        try:
            st = self.path.stat()
            return st.st_mtime_ns, st.st_size, st.st_ino
        except OSError:
            return None

    def sync(self) -> "Habits":
        with self._lock:
            now = self._stamp()
            if now != self._seen or now is None:
                self._load()
                self._seen = () if self._unread else now      # 没读出来：下回再看
        return self

    def _to_write(self) -> None:
        """要改之前：先看文件里现在是什么。读不出来就不改，不然会拿空的盖掉他攒下的。"""
        def look():
            if self.sync()._unread:
                raise PermissionError(errno.EACCES, "习惯文件这会儿读不出来")
        _patient(look)      # 只在要改时等：平常说话读不出来就用手上的，不耽误他

    def _load(self) -> None:
        self._unread = self._broken = False
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.rows = []
            return
        except OSError:
            self._unread = True      # 手上原来有的照用
            return
        except ValueError:
            text = ""
        try:
            data = json.loads(text)
            self.rows = [r for r in map(_row, data["habits"]) if r is not None]
            self._next = max([int(data.get("next") or 1), *(r["id"] + 1 for r in self.rows)])
            self.wiped = int(data.get("wiped") or 0)
        except (ValueError, TypeError, KeyError, AttributeError):
            self.rows, self._broken = [], True

    def _save(self) -> None:
        now = self.clock()
        for r in self.rows:
            r["hits"] = [h for h in r["hits"] if now - h[0] < GONE_DAYS * DAY][-MAX_HITS:]
        rows = [r for r in self.rows if r["hits"] or any(now - t < TAUGHT_DAYS * DAY for t in r["yes"].values())]
        keep = {r["id"] for r in sorted(rows, key=lambda r: (bool(r["yes"]), self._score(r, now)), reverse=True)[:MAX_KEPT]}
        self.rows = [r for r in rows if r["id"] in keep]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")      # 大脑和语音服务会同时写：各用各的
        try:
            if self._broken:
                _patient(lambda: os.replace(self.path, self._spoilt()))
                self._broken = False
            tmp.write_text(json.dumps({"version": 1, "next": self._next, "wiped": self.wiped, "habits": self.rows}, ensure_ascii=False), encoding="utf-8")
            _patient(lambda: os.replace(tmp, self.path))      # 不留 .bak：说了忘掉就真没了
        except OSError:
            self._seen = ()      # 没写成：手上改过的不算，下回照文件里的重来
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            raise
        self._seen = self._stamp()

    def _spoilt(self) -> Path:
        return self.path.with_name(self.path.name + ".bad")

    def _find(self, kind: str, name: str) -> Optional[dict]:
        k = heard.plain(_named(name))      # “B站”和“哔哩哔哩”是一个
        return next((r for r in self.rows if r["kind"] == kind and heard.plain(_named(r["name"])) == k), None)

    def saw(self, done: Sequence[Tuple[Deed, float, str]], taught: str = "") -> None:
        """真办成了的：(什么事, 什么时候, 当时最前面的软件)。taught：他刚把猜错的改成了这个，记在哪个时段。"""
        with self._lock:
            self._to_write()
            for d, at, front in done:
                name = fit(d.name)
                if d.kind not in KINDS or not name:
                    continue
                r = self._find(d.kind, name)
                if r is None:
                    r = {"id": self._next, "kind": d.kind, "name": name, "hits": [], "yes": {}, "no": {}}
                    self._next += 1
                    self.rows.append(r)
                today = [h for h in r["hits"] if mem.day_of(h[0]) == mem.day_of(at)]
                if len(today) >= A_DAY:
                    r["hits"].remove(today[0])
                r["hits"] = sorted([*r["hits"], [round(at), str(front or "")[:40]]])
                if taught:
                    r["yes"][taught] = round(at)
                    r["no"].pop(taught, None)
            if done:
                self._save()

    def judged(self, id: int, part: str, right: bool) -> None:
        """照习惯办的（或者问他挑的）对不对：同一个时段下回照着来。"""
        with self._lock:
            self._to_write()
            r = next((r for r in self.rows if r["id"] == id), None)
            if r is not None:
                r["yes" if right else "no"][part] = round(self.clock())
                r["no" if right else "yes"].pop(part, None)
                self._save()

    # ---- 数
    def _score(self, r: dict, now: float) -> float:
        return sum(0.5 ** (max(0.0, now - t) / DAY / HALF_DAYS) for t, _ in r["hits"])

    def _known(self, r: dict, now: float) -> bool:
        if any(now - t < TAUGHT_DAYS * DAY for t in r["yes"].values()):
            return True
        return bool(r["hits"]) and now - r["hits"][-1][0] < FRESH_DAYS * DAY and len({mem.day_of(t) for t, _ in r["hits"]}) >= DAYS and self._score(r, now) >= ENOUGH

    def usual(self, kinds: Sequence[str], front: str = "", skip: Sequence[int] = ()) -> Tuple[List[dict], bool]:
        """这类事里他最常做的几件，最像的在前；第二个是“明显就是第一个”。同一个时段、同一个软件里做过的更算数；正开在眼前的不算。"""
        with self._lock:
            self.sync()
            now = self.clock()
            part, out = part_of_day(now), []
            for r in self.rows:
                if r["kind"] not in kinds or r["id"] in skip or not self._known(r, now) or now - r["no"].get(part, -1e12) < TAUGHT_DAYS * DAY:
                    continue
                if r["kind"] == "open" and front and heard.plain(front) == heard.plain(r["name"]):
                    continue
                near = sum((part_of_day(t) == part) + bool(front and f == front) for t, f in r["hits"] if now - t < FRESH_DAYS * DAY)
                out.append((now - r["yes"].get(part, -1e12) < TAUGHT_DAYS * DAY, r["yes"].get(part, 0), self._score(r, now) + near, r))
            out.sort(key=lambda x: x[:3], reverse=True)
            clear = bool(out) and (len(out) == 1 or out[0][0] or out[0][2] >= CLEAR * out[1][2])
            return [dict(x[3]) for x in out], clear

    def items(self) -> List[dict]:
        """设置页看的：记着的每一条，最常做的在前。"""
        with self._lock:
            self.sync()
            now = self.clock()
            rows = sorted(self.rows, key=lambda r: (self._known(r, now), self._score(r, now)), reverse=True)
            return [{"id": r["id"], "kind": r["kind"], "name": r["name"], "times": len(r["hits"]), "known": self._known(r, now)} for r in rows]

    def brief(self) -> str:
        """给模型看的一小行。发消息常找谁不写：那是别人的名字，也免得它自己去猜收信人。"""
        self.sync()
        when = (self._seen, int(self.clock() // 3600))
        if self._line[0] == when:
            return self._line[1]
        got = {k: [r["name"] for r in self.usual((k,))[0]] for k in ("open", "search", "full")}
        out = ["常打开" + "、".join(got["open"][:3])] if got["open"] else []
        out += ["没说在哪搜时多半去" + got["search"][0]] if got["search"] else []
        out += ["看视频常要全屏"] if got["full"] else []
        self._line = (when, "- 他" + "；".join(out) if out else "")
        return self._line[1]

    # ---- 改、删
    def edit(self, id: int, name: str) -> bool:
        with self._lock:
            self._to_write()
            r = next((r for r in self.rows if r["id"] == id), None)
            new = fit(name)
            if r is None or not new or r["kind"] == "full":
                return False
            twin = self._find(r["kind"], new)
            if twin is not None and twin is not r:      # 改成了已经有的那个：并在一起
                r["hits"] = sorted([*r["hits"], *twin["hits"]])
                r["yes"] = {**twin["yes"], **r["yes"]}
                self.rows.remove(twin)
            r["name"] = new
            self._save()
        return True

    def remove(self, ids: Sequence[int]) -> int:
        with self._lock:
            self._to_write()
            want = {int(i) for i in ids if str(i).strip().isdigit()}
            n = sum(r["id"] in want for r in self.rows)
            if n:
                self.rows = [r for r in self.rows if r["id"] not in want]
                self._save()
        return n

    def forget(self, what: str) -> List[str]:
        """“打开微信” → 只删打开微信这一条。先找一字不差的；没有再从长的找起（“微信读书”不会连“微信”一起删），剩下还有没对上的字就不删。"""
        kind = next((k for k, said in (("search", "搜|查"), ("msg", "发(?:消息|信息|微信)|联系"), ("full", "全屏"), ("open", "打开|^开")) if re.search(said, what)), "")
        with self._lock:
            self._to_write()
            rest = heard.plain(re.sub(rf"^(?:{_NOT_NAME})+|(?:{_NOT_NAME})+$", "", what))
            name = lambda r: heard.plain(r["name"])      # noqa: E731
            hit = [r for r in self.rows if name(r) == rest or heard.plain(_named(r["name"])) == heard.plain(_named(rest))]
            if not hit:
                left = heard.plain(what)
                for r in sorted(self.rows, key=lambda r: len(name(r)), reverse=True):
                    if name(r) in left or any(name(r) == name(x) for x in hit):
                        hit.append(r)
                        left = left.replace(name(r), "　")
                if re.sub(rf"(?:{_NOT_NAME}|　)+", "", left):
                    hit = []
            hit = [r for r in hit if r["kind"] == kind] or hit      # “打开B站”说的不是“搜东西去B站”
            self.remove([r["id"] for r in hit])
        return list(dict.fromkeys(r["name"] for r in hit))

    def wipe(self) -> int:
        with self._lock:
            self._to_write()
            n = len(self.rows)
            self.rows, self.wiped = [], self.wiped + 1
            self._save()
            with contextlib.suppress(OSError):      # 要清就清干净：坏了留下的那份也不留
                self._spoilt().unlink(missing_ok=True)
        return n
