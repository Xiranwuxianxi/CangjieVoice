"""边聊边写代码：交给本机装好的 Claude Code 在后台写，说完就能接着聊，写完念一句结果。

“帮我写个番茄钟网页” → 桌面上新建一个文件夹，在里面写
“在 autoPost 项目里加个重试功能” → 找到这个文件夹，确认一次再改
“写得怎么样了”“别写了”“打开看看”“再加个暂停按钮” → 问进度、停下、打开、接着改

安全：它只有读写文件的工具，不能运行命令，也出不了那个文件夹；不读用户别的设置和 MCP（免得它也抢着说话）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from desktop import hush

MAX_S = 1800          # 写这么久还没完就停
ASK_S = 45            # 问了一句，等他回答多久
RECENT_S = 1800       # 写完多久之内，“再加个……”还算接着它
NOISE = 0x08000000    # CREATE_NO_WINDOW

_LEAD = r"^(?:(?:那|好|嗯|行|然后|接着|再|现在|先|快|请|麻烦|你|来|去|帮我|给我|替我|帮忙|能不能|可以|能|一下|顺便|边聊边|后台|在后台|用claude(?:\s*code)?|让claude(?:\s*code)?|用(?:那个|这个)?\s*vs\s*code|用(?:python|java|js|javascript|html|c\+\+|go|rust)(?:语言)?|(?:不是)?(?:刚才|跟你|让你|叫你|都)*说了?(?:让你|要|去)?|，|,|\s)*)"
_THING = r"(?:代码|程序|脚本|网页|网站|小游戏|游戏|爬虫|插件|小工具|工具|app|应用|软件|接口|函数|算法|组件|demo|前端|后端|计算器|番茄钟|机器人)"
_NEW = re.compile(rf"{_LEAD}(?:我(?:想|要)(?:让你|你)?(?:帮我|给我)?)?(?:写|做|弄|搞|开发|编|实现|生成|搭)(?:一下|一?[个段套些份]|点)?(?:那个|这个|一个)?(?!了|过|的|完|什么|啥)(?P<what>.{{0,40}}?{_THING}.{{0,60}})$", re.I | re.S)
_FIX = r"(?:改|修复?|优化|重构|加上?|添加|补上?|调整|完善|调试|实现|去掉|删掉|换成?)"
_CODE = r"(?:代码|bug|功能|函数|接口|前端|后端|报错|脚本|程序)"
_CHANGE = re.compile(rf"{_FIX}.{{0,24}}{_CODE}|{_CODE}.{{0,24}}{_FIX}|(?:项目|仓库).{{0,30}}{_FIX}", re.I)
_NOT = re.compile(r"[吗嘛]$|怎么(?:写|做|改)|如何|为什么|会不会|(?:不用|别|不要|先别|不准|不许)(?:你|再|自己)?改|的话|是什么|什么意思|记事本|word|excel|输入框|光标|(?:写|打|填|粘贴)(?:到|进|在)(?!项目)|在(?:这里|这儿)写|发给|念|读一|难不难|(?:好|很|真|太|挺|有点|这么)(?:难|累|烦|简单|麻烦|有意思)(?:啊|呀|了|哦)?$|(?:要|得|花)(?:花)?多(?:久|长时间|少钱).{0,8}$", re.I)
_AGAIN = re.compile(rf"^(?:那|好|嗯|，|\s)*(?:再|顺便|还要|给它|把它|(?:把|给)?(?:刚才|刚刚|你写的|你做的|那个|这个).{{0,10}}?).{{0,24}}?{_FIX}", re.I)
_HOW = re.compile(r"(?:写|做|弄|改|代码|程序|网页|进度).{0,6}(?:怎么样|咋样|如何|好了?[没吗]|完了?[没吗]|到哪|哪了|多久)|^(?:好了?没|好了吗|完了吗|还要多久|进度)")
_STOP = re.compile(r"^(?:你|那|算了|好了|先|，|,|\s)*(?:(?:别|不用|不要|停止|停下|取消|停).{0,4}(?:写|改|编|做|弄).{0,8}|(?:停止|取消|停掉|停了?).{0,6}(?:代码|程序|网页|那个活).{0,4}|把.{0,8}(?:代码|任务).{0,4}(?:停|取消).{0,3})$")
_OPEN = re.compile(r"(?:打开|看看|看一?下|运行|试试)(?:一下)?(?:刚才|刚刚|你|那个|这个|它)*(?:写|做|弄)(?:好|完)?的|^(?:打开|看看|打开看看|打开它|看一?下|打开试试)$")
_YES = re.compile(r"^(?:好|好的|好啊|行|行啊|可以|嗯+|对|对的|是|是的|要|改吧|弄吧|写吧|动手吧?|没错|确认|确定|打开吧?|看看吧?|ok|yes)(?:吧|啊|呀|的)*$", re.I)
_NO = re.compile(r"^(?:不|别|算了|取消|先不|不用|不是|不对)")
_EDITOR = re.compile(r"vs\s*code|visual\s*studio\s*code", re.I)
_CPP = re.compile(r"(?:[zc]|西|see)\s*(?:加\s*加|\+\s*\+)|(?<![\w+])加加(?=的|语言|写)", re.I)
_CALLED = re.compile(r"(?:文件夹|目录)(?:名字)?(?:叫|名叫|起名叫?|命名为)(?:做|个)?\s*(?P<n>[\w\u4e00-\u9fff\-]{1,20}?)(?=[，,。\s]|里|然后|$)")
_PROJECT = re.compile(r"(?:在|给|把|帮我把|到|的|，|^)?(?P<n>[A-Za-z][A-Za-z0-9_ .\-]{1,30}|[\w\u4e00-\u9fff\-]{2,16}?)\s*(?:这个|那个)?(?:项目|仓库|文件夹|目录|工程)")
_THIS = re.compile(r"(?:这个|当前|现在这个|打开的)(?:项目|文件夹|目录|仓库|工程)")

TELL = ("你在一个语音助手的后台替用户写代码，用户在跟助手聊天，看不到你的过程。\n"
        "要求来自语音识别，可能有同音错字，按意思理解。拿不准的地方按常识自己定，不要停下来问，最后提一句就行。\n"
        "只做要求里的事：改已有项目时先读懂再动手，照它原来的写法，不删用户的文件，不碰无关的代码。\n"
        "他说了用什么语言就用什么语言。没说的话，新写小东西时优先做成双击就能用的（单个 index.html 最好），不要依赖要另外安装的东西；界面用中文。\n"
        "你不能运行命令，所以写完自己从头读一遍检查。没运行过就不要说测试过。\n"
        "最后一条消息会直接念给用户听：一到两句口语中文，五十字以内，说做成了什么、有什么要他注意；不要代码、路径、文件名列表、Markdown。")


def find_cli() -> List[str]:
    """Claude Code 在哪；没装返回空。优先真正的 exe：.cmd 会多经过一层命令行。"""
    for name in ("claude.exe", "claude"):
        got = shutil.which(name)
        if not got:
            continue
        exe = Path(got).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        return [str(exe if exe.is_file() else got)]
    import agents
    return agents.locate(agents.BY_ID["claude"])      # 不在 PATH 里：常见的安装位置再找一遍


def clean_env(env: Optional[dict] = None) -> dict:
    """从别的 Claude Code 会话里带来的变量会让它以为自己是子会话，去掉。"""
    env = dict(os.environ if env is None else env)
    nested = "CLAUDECODE" in env
    keep = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH") + (() if nested else ("CLAUDE_CODE_OAUTH_TOKEN",))
    return {k: v for k, v in env.items() if not (k.startswith("CLAUDE") and k not in keep) and not (nested and k.startswith("ANTHROPIC_"))}


def show(path: str) -> None:
    """用系统默认的程序打开文件或文件夹。"""
    if os.name == "nt":
        os.startfile(path)      # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


_job = None


def leash(p) -> None:
    """Windows：我不在了它也跟着结束（系统的“作业”）。那边关程序是直接掐掉，来不及一个个收，不拴住它会在后台接着花额度。"""
    global _job
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class Limits(ctypes.Structure):      # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2), ("count", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        if _job is None:
            job, lim = k.CreateJobObjectW(None, None), Limits(flags=0x2000)      # KILL_ON_JOB_CLOSE
            if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(lim), ctypes.sizeof(lim)):
                raise ctypes.WinError(ctypes.get_last_error())
            _job = job
        if not k.AssignProcessToJobObject(_job, int(p._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
    except (OSError, AttributeError, TypeError) as e:
        print(f"没拴住后台的 agent：{e}", flush=True)


def desktop_dir() -> Path:
    from desktop.explorer import known_folder
    return Path(known_folder("Desktop") or Path.home() / "Desktop")


def safe_folder(p: Path) -> bool:
    """整个盘、用户目录、桌面、系统目录都不能交给它改。"""
    try:
        p = p.resolve()
    except OSError:
        return False
    if not p.is_dir() or p == Path(p.anchor) or p in (Path.home().resolve(), desktop_dir().resolve()) or p in Path.home().resolve().parents:
        return False
    low = str(p).lower()
    return not re.match(r"^[a-z]:\\(?:windows|program files(?: \(x86\))?|programdata|\$recycle\.bin)(?:\\|$)", low) and "\\appdata\\" not in low + "\\" \
        and p.name.lower() not in ("downloads", "下载", "documents", "文档", ".ssh", ".git")


def short_name(what: str) -> str:
    s = re.sub(_LEAD, "", what.strip(), flags=re.I)
    s = re.sub(r"^(?:一?[个段套些份]|那个|这个|能够?|可以|用来|简单的?|小小的)+", "", s)
    s = re.split(r"[，,。；;！!？?\n]", s)[0]
    m = re.match(rf"(.{{0,14}}?{_THING}+)", s, re.I)
    s = re.sub(r'[\\/:*?"<>|\s]+|的(?=算法|代码|程序|脚本|网页|工具)', "", m.group(1) if m else s[:12]).strip(". ")
    return s or "小程序"


def spoken(text: str, limit: int = 90) -> str:
    """结果念出来：去掉代码、路径、标记，只留开头一两句。"""
    s = re.sub(r"```.*?```", "", text or "", flags=re.S)
    s = re.sub(r"`([^`]*)`|\*\*([^*]*)\*\*", lambda m: m.group(1) or m.group(2) or "", s)
    s = re.sub(r"^\s*(?:[-*#>]+|\d+[.、])\s*", "", s, flags=re.M)
    out = ""
    for part in re.findall(r"[^。！？!?\n]+[。！？!?]?", re.sub(r"[ \t]+", " ", s)):
        part = part.strip()
        if part and len(out) + len(part) > limit and out:
            break
        out += part if not part or part[-1] in "。！？!?" else part + "。"
    return out[:limit + 20]


@dataclass
class Job:
    ask: str
    folder: Path
    name: str
    new: bool
    editor: bool = False              # 要在 VS Code 里看着写
    session: str = ""                 # 接着上次的写
    started: float = 0.0
    ended: float = 0.0
    files: List[str] = field(default_factory=list)
    state: str = "queued"             # queued / running / done / failed / stopped
    proc: Optional[subprocess.Popen] = None


class Coder:
    def __init__(self, find: Optional[Callable[[str], List[Tuple[str, bool]]]] = None, here: Callable[[], str] = lambda: "",
                 cli: Optional[List[str]] = None, home: Optional[Path] = None, clock: Callable[[], float] = time.monotonic,
                 popen: Callable = subprocess.Popen, opener: Optional[Callable[[str], None]] = None):
        self.find, self.here, self.clock, self.popen = find, here, clock, popen
        self._cli = cli
        self.home = home
        self.opener = opener or show
        self._lock = threading.RLock()
        self.queue: List[Job] = []
        self.now: Optional[Job] = None
        self.last: Optional[Job] = None
        self.waiting: Optional[tuple] = None                     # (时刻, "改哪个"/"确认"/"打开", 数据)
        self.agreed: set = set()                                 # 这次运行里点过头的文件夹
        self._news: List[str] = []
        self.on_change: Callable[[], None] = lambda: None        # 悬浮窗上那一行

    def crew(self) -> List[dict]:
        """给悬浮窗看的，跟 steward.crew() 一个样子。"""
        job = self.now
        return [] if job is None or job.state != "running" else [{"id": "code", "who": "Claude", "name": job.name, "state": "running", "doing": f"在{'写' if job.new else '改'}{job.name}", "s": round(self.clock() - job.started)}]

    # ---------------------------------------------------------------- 听懂

    def handle(self, text: str, force: bool = False) -> Optional[str]:
        """跟写代码有关就办了、返回要说的话；无关返回 None。force：对话那边已经判断出是要写代码。"""
        s = _CPP.sub("C++", re.sub(r"[\s。.!！?？~～]+$", "", str(text or "").strip()))
        wait, self.waiting = self.waiting, None
        if wait is not None and self.clock() - wait[0] <= ASK_S:
            got = self._answer(wait, s)
            if got is not None:
                return got
        if not s:
            return None
        if not force:
            got = self._about_job(s)
            if got is not None:
                return got
        if _EDITOR.search(s) and len(s) <= 14 and re.search(r"写|打开|看", s) and not re.search(_THING, s, re.I) \
                and (self.now or self.last and self.clock() - self.last.ended < RECENT_S):       # “用 VS Code 写”
            job = self.now or self.last
            return "VS Code 里打开了，" + ("正在写。" if self.now else "写好的都在里面。") if self._editor(job.folder) else "没找到 VS Code。"
        told = re.match(r"^(?:我)?不是.{0,6}说", s)            # “不是跟你说写个……嘛”：是在催，不是在问
        question = not told and (bool(_NOT.search(s)) or bool(re.search(r"[?？吗]\s*$", str(text).strip())) and not re.match(_LEAD + r"(?:写|做)", s, re.I))
        if question and not force:
            return None
        last = self.now or self.last
        if last is not None and _AGAIN.search(s) and not _PROJECT.search(s) and (self.now or self.clock() - last.ended < RECENT_S) \
                and (self.now or last.state == "done"):
            return self._add(Job(s, last.folder, last.name, last.new, session=last.session or "?"))
        change = bool(_CHANGE.search(s)) and (bool(_PROJECT.search(s)) or bool(re.search(r"代码|bug", s, re.I)))
        fresh = next((m for m in (_NEW.search(c) for c in [s, *re.split(r"[，,。；;]|然后", s)[1:]]) if m), None)
        if change and (_PROJECT.search(s) or not fresh):
            return self._where(s)
        if fresh or force:
            called = _CALLED.search(s)
            name = called.group("n") if called else short_name(fresh.group("what") if fresh else s)
            drive = re.search(r"(?<![a-z])([a-z])\s*盘", s, re.I)
            root = Path(drive.group(1).upper() + ":\\") if drive else None
            if root is not None and not root.exists():
                return f"这台电脑没有 {drive.group(1).upper()} 盘。"
            return self._add(Job(s, self._new_folder(name, root), name, True, editor=bool(_EDITOR.search(s))))
        return None

    def _about_job(self, s: str) -> Optional[str]:
        job = self.now
        if job is not None and len(s) <= 18:
            if _STOP.search(s):
                return self.stop()
            if _HOW.search(s):
                return self.progress()
        if job is None and self.last is not None and self.clock() - self.last.ended < RECENT_S and len(s) <= 18:
            if _OPEN.search(s) and (len(s) > 5 or self.clock() - self.last.ended < 90):
                return self.open_last()
            if _HOW.search(s) and re.search(r"写|代码|程序|网页", s):
                return f"{self.last.name}{ {'done': '已经写好了', 'failed': '没写成', 'stopped': '停下来了'}.get(self.last.state, '停下来了')}。"
        return None

    def _answer(self, wait: tuple, s: str) -> Optional[str]:
        _, what, data = wait
        if _NO.match(s) and len(s) <= 8:
            return "好，那就不弄。" if what != "打开" else "好。"
        if what == "打开":
            return self.open_last() if _YES.match(s) else None
        if what == "确认":
            if not _YES.match(s):
                return None
            self.agreed.add(str(data.folder))
            return self._add(data)
        if len(s) <= 24:         # 在回答“改哪个项目”
            name = re.sub(r"^(?:就|是|在|那个|改|，|\s)+|(?:这个|那个)?(?:项目|文件夹|目录|仓库)?(?:里|吧|啊|呀|的)*$", "", s)
            return self._where(data, name) if name else None
        return None

    def _where(self, ask: str, name: str = "") -> str:
        """改已有的项目：找到是哪个文件夹，问一句再动。"""
        folder = None
        if not name and _THIS.search(ask) or name in ("这个", "当前"):
            here = self.here()
            folder = Path(here) if here else None
        else:
            m = _PROJECT.search(ask) if not name else None
            name = name or (re.sub(r"^(?:帮我|给我|请|在|给|把|我的|一下|那个|这个)+", "", m.group("n")).strip() if m else "")
            hits = [Path(p) for p, is_dir in (self.find(name) if self.find and name else []) if is_dir]
            good = [p for p in hits if safe_folder(p)]
            folder = good[0] if good else None
        if folder is None:
            self.waiting = (self.clock(), "改哪个", ask)
            return f"没找到{name}这个文件夹，换个名字说说？" if name else "改哪个项目？说文件夹的名字就行。"
        if not safe_folder(folder):
            return f"{folder.name or folder} 这个范围太大了，我不敢整个去改，你说具体一点的项目文件夹。"
        job = Job(ask, folder, folder.name, False)
        if str(folder) in self.agreed:
            return self._add(job)
        self.waiting = (self.clock(), "确认", job)
        up = folder.parent.name or folder.anchor[:1] + "盘"
        return f"要改的是 {up} 里的 {folder.name}，对吧？"

    def _new_folder(self, name: str, root: Optional[Path] = None) -> Path:
        base = (root or self.home or desktop_dir() / "语音写的代码") / name
        with self._lock:
            taken = {str(j.folder) for j in [*self.queue, self.now, self.last] if j}
        n, p = 2, base
        while str(p) in taken or p.exists() and not (p.is_dir() and not any(p.iterdir())):      # 刚建好的空文件夹就用它
            p, n = base.with_name(f"{name}{n}"), n + 1
        return p

    # ---------------------------------------------------------------- 干活

    def _add(self, job: Job) -> str:
        cli = self._cli if self._cli is not None else find_cli()
        if not cli:
            return "这台电脑没装 Claude Code，我自己写不了整段代码。"
        self._cli = cli
        resumed = bool(job.session)      # 先记下：一启动，后台那条线程就会把会话号填进去
        with self._lock:
            if self.now is not None:
                if len(self.queue) >= 3:
                    return "手上已经排了好几个了，等写完一个再说。"
                self.queue.append(job)
                return "记下了，手上这个写完接着弄。"
            self._start(job)
        if job.new and not resumed:
            where = f"在 {job.folder.drive[0]} 盘的{job.folder.name}里" if job.folder.parent == Path(job.folder.anchor) else "在后台"
            return f"好，我{where}写，" + ("VS Code 里能看着，" if job.editor else "") + "咱们接着聊。"
        return "好，接着改，你先忙别的。" if resumed else f"好，我在后台{'写' if job.new else '改'}，咱们接着聊。"

    def _start(self, job: Job) -> None:
        job.state, job.started, self.now = "running", self.clock(), job
        self.on_change()
        threading.Thread(target=self._run, args=(job,), name="coder", daemon=True).start()

    def _run(self, job: Job) -> None:
        said, error = "", ""
        try:
            job.folder.mkdir(parents=True, exist_ok=True)
            if job.editor:
                self._editor(job.folder)
            if job.session == "?":          # 接着正在写的那个：现在它写完了，会话号也有了
                job.session = self.last.session if self.last is not None and self.last.folder == job.folder else ""
            args = [*self._cli, "-p", "--output-format", "stream-json", "--verbose", "--restricted", "--strict-mcp-config",
                    "--permission-mode", "acceptEdits", "--tools", "Read,Glob,Grep,Edit,Write", "--append-system-prompt", TELL]
            if job.session:
                args += ["--resume", job.session]
            p = self.popen(args, cwd=str(job.folder), env=clean_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding="utf-8", errors="replace", creationflags=NOISE if os.name == "nt" else 0)
            leash(p)
            job.proc = p
            if job.state != "running":      # 刚起来就被叫停
                self._kill(p)
            timer = threading.Timer(MAX_S, self._kill, (p,))
            timer.daemon = True
            timer.start()
            try:
                p.stdin.write(job.ask)
                p.stdin.close()
                for line in p.stdout:
                    said, error = self._line(job, line, said, error)
                code = p.wait(timeout=20)
            finally:
                timer.cancel()
            if code and not said and not error:
                error = f"exit {code}"
        except Exception as e:  # noqa: BLE001
            error = error or f"{type(e).__name__}: {e}"
        self._finish(job, said, error)

    @staticmethod
    def _line(job: Job, line: str, said: str, error: str) -> Tuple[str, str]:
        try:
            d = json.loads(line)
        except ValueError:
            return said, error or (line.strip()[:200] if re.search(r"error|invalid|login", line, re.I) else "")
        if not isinstance(d, dict):
            return said, error
        job.session = d.get("session_id") or job.session
        if d.get("type") == "assistant":
            for c in (d.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") in ("Write", "Edit"):
                    f = os.path.basename(str((c.get("input") or {}).get("file_path") or ""))
                    if f and f not in job.files:
                        job.files.append(f)
        elif d.get("type") == "result":
            if d.get("is_error") or d.get("subtype") != "success":
                error = str(d.get("result") or d.get("subtype") or "error")[:300]
            else:
                said = str(d.get("result") or "")
        return said, error

    def _finish(self, job: Job, said: str, error: str) -> None:
        with self._lock:
            job.ended = self.clock()
            stopped = job.state == "stopped"
            if not stopped:
                job.state = "failed" if error or not said else "done"
                if job.state == "failed":
                    print(f"后台写代码没成：{hush.redact(error)[:200]}", flush=True)
                    self._news.append(f"{job.name}没写成，{self._why(error)}")
                else:
                    page = self._page(job)
                    self._news.append(f"{job.name}{'写' if job.new else '改'}好了。{spoken(said)}" + ("要打开看看吗？" if page and not job.editor else ""))
                    if page and not job.editor:
                        self.waiting = (self.clock(), "打开", None)
            self.last, self.now = job, None
            self.on_change()
            if job.new and not job.files:
                try:
                    job.folder.rmdir()      # 什么都没写成，空文件夹不留
                except OSError:
                    pass
            if self.queue:
                nxt = self.queue.pop(0)
                self._start(nxt)

    @staticmethod
    def _why(error: str) -> str:
        if re.search(r"rate.?limit|overloaded|too many requests|\b529\b", error, re.I) and not re.search(r"usage limit|quota|额度", error, re.I):
            return "Claude Code 那边太忙了，过一会儿再试。"
        if re.search(r"limit|quota|额度|429", error, re.I):
            return "Claude Code 的额度用完了，晚点再试。"
        if re.search(r"log ?in|auth|api key|401|403", error, re.I):
            return "Claude Code 没登录，你在终端里登录一下。"
        if re.search(r"network|connect|timed? ?out|ENOTFOUND", error, re.I):
            return "网络断了，要不要再来一次？"
        return "中途断了，要的话你再说一遍，我重来。"

    @staticmethod
    def _page(job: Job) -> Optional[Path]:
        if not job.new:
            return None
        names = [f for f in job.files if f.lower().endswith((".html", ".htm"))]
        hits = [p for p in (job.folder / n for n in sorted(names, key=lambda n: n.lower() != "index.html")) if p.is_file()]
        return hits[0] if hits else None

    @staticmethod
    def _kill(p) -> None:
        if p.poll() is not None:
            return
        if os.name == "nt":
            done = subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=NOISE)
            if done.returncode == 0:
                return
        p.kill()

    # ---------------------------------------------------------------- 问、停、看

    def progress(self) -> str:
        job = self.now
        if job is None:
            return "现在没在写。"
        s = int(self.clock() - job.started)
        t = f"{s} 秒" if s < 60 else f"{s // 60} 分钟"
        did = f"写到 {job.files[-1]} 了" if len(job.files) == 1 else f"动了 {len(job.files)} 个文件，刚写到 {job.files[-1]}" if job.files else "还在看和想，没动文件"
        return f"{job.name}还在弄，{t}了，{did}。" + (f"后面还排着 {len(self.queue)} 个。" if self.queue else "")

    def stop(self) -> str:
        with self._lock:
            job = self.now
            self.queue.clear()
            if job is None:
                return "现在没在写。"
            job.state = "stopped"
            p = job.proc
        if p is not None:
            self._kill(p)
        return "停了。" + ("已经写的那部分还在。" if job.files else "")

    def _editor(self, folder: Path) -> bool:
        """在 VS Code 里打开这个文件夹；直接起 Code.exe，不经过命令行。"""
        got = shutil.which("code")
        exe = Path(got).resolve().parent.parent / "Code.exe" if got else None
        if exe is None or not exe.is_file():
            return False
        try:
            subprocess.Popen([str(exe), str(folder)], env=clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return True

    def open_last(self) -> str:
        job = self.last
        if job is None:
            return "还没写过东西。"
        page = self._page(job)
        try:
            self.opener(str(page or job.folder))
        except OSError:
            return "写好了，可是没打开，你去桌面的“语音写的代码”里看看。" if job.new else "没打开。"
        return f"{job.name}打开了。" if page else f"{job.name}的文件夹打开了。"

    def due(self) -> List[str]:
        """写完了要说的话（取出来就没了）。"""
        with self._lock:
            out, self._news = self._news, []
            if out and self.waiting is not None and self.waiting[1] == "打开":
                self.waiting = (self.clock(), *self.waiting[1:])
        return out

    def close(self) -> None:
        if self.now is not None:
            self.stop()
