"""全假的电脑：窗口、标签页、记事本里的字、播放器都是内存里的；子进程、联网、真文件一律拦掉。
Session(plat, front).say("……") → (这一句引发的事件列表, 回答)。plat: "win" / "mac" / "linux"。
strict=True：没装的软件打不开、报错（真电脑就是这样），记成 miss:名字，不当成打开了。"""
import atexit, contextlib, io, json, os, re, shutil, sys, tempfile, threading, time
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.dont_write_bytecode = True
TMP = Path(tempfile.mkdtemp(prefix="cangjievoice-spoken-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ.update(AV_CONFIG_DIR=str(TMP), AV_HISTORY_DIR=str(TMP / "h"), AV_MEMORY_PATH=str(TMP / "m.json"), AV_DESKTOP_SETTINGS="0")
os.environ.pop("AV_CONFIG_PATH", None)
sys.path.insert(0, str(REPO))
import socket, subprocess
import sounddevice  # noqa: F401 —— Linux 上它靠子进程找声音库，得赶在下面拦掉之前
def _no(*a, **k): raise OSError("BLOCKED")
socket.create_connection = _no; socket.socket.connect = _no
subprocess.run = _no; subprocess.check_output = _no; subprocess.call = _no
class _NoPopen:
    def __init__(self, *a, **k): raise OSError("BLOCKED")
subprocess.Popen = _NoPopen
os.system = _no
import fast_chat, coder, steward, finder, pc, reminders, osjobs, filejobs, server  # noqa
from desktop import apps, chat, office
coder.safe_folder = lambda p: Path(p).is_dir()      # 假硬盘放在临时文件夹里，Windows 上那儿本来是不许改的
from desktop.apps import ResolvedApp, AppIndex, norm_key
from desktop.backends.fake import FakeBackend
from desktop.deepseek import FakePlanner
from desktop.media import MediaSession
from desktop.protocol import Platform
from desktop.runner import DesktopRunner
from desktop.scene import Scene, WindowInfo, TabInfo

APPS = {  # 说的名字们 → (win 进程, mac 进程, 标题)
    "win": [("微信", "Weixin.exe", "微信", "WeChat Weixin"), ("QQ", "QQ.exe", "QQ", "腾讯QQ"), ("Google Chrome", "chrome.exe", "新标签页 - Google Chrome", "chrome"),
            ("Microsoft Edge", "msedge.exe", "新标签页 - Microsoft Edge", "msedge"), ("网易云音乐", "cloudmusic.exe", "网易云音乐", "cloudmusic"), ("notepad", "notepad.exe", "无标题 - 记事本", "记事本"),
            ("calc", "CalculatorApp.exe", "计算器", "计算器"), ("Word", "WINWORD.EXE", "文档1 - Word", "winword"), ("Excel", "EXCEL.EXE", "工作簿1 - Excel", "excel"),
            ("PowerPoint", "POWERPNT.EXE", "演示文稿1 - PowerPoint", "powerpnt"), ("Visual Studio Code", "Code.exe", "Visual Studio Code", "code"), ("腾讯会议", "wemeetapp.exe", "腾讯会议", ""),
            ("钉钉", "DingTalk.exe", "钉钉", ""), ("剪映专业版", "JianyingPro.exe", "剪映专业版", ""), ("explorer", "explorer.exe", "主文件夹 - 文件资源管理器", ""), ("Sticky Notes", "Microsoft.Notes.exe", "便笺", "便笺"), ("PotPlayer", "PotPlayerMini64.exe", "PotPlayer", "")],
    "mac": [("WeChat", "WeChat", "微信", "微信"), ("QQ", "QQ", "QQ", ""), ("Google Chrome", "Google Chrome", "新标签页", ""), ("Safari", "Safari", "起始页", "safari浏览器"),
            ("NeteaseMusic", "NeteaseMusic", "网易云音乐", "网易云音乐"), ("TextEdit", "TextEdit", "未命名", "文本编辑"), ("Notes", "Notes", "备忘录", "备忘录"), ("Calculator", "Calculator", "计算器", "计算器"),
            ("Microsoft Word", "Microsoft Word", "文档1", ""), ("Microsoft Excel", "Microsoft Excel", "工作簿1", ""), ("Microsoft PowerPoint", "Microsoft PowerPoint", "演示文稿1", ""),
            ("Visual Studio Code", "Code", "Visual Studio Code", ""), ("腾讯会议", "TencentMeeting", "腾讯会议", ""), ("钉钉", "DingTalk", "钉钉", ""), ("剪映专业版", "JianyingPro", "剪映专业版", ""), ("Finder", "Finder", "桌面", "访达"),
            ("Calendar", "Calendar", "日历", "日历"), ("System Settings", "System Settings", "系统设置", "系统设置"), ("Terminal", "Terminal", "终端", "终端"), ("Mail", "Mail", "收件箱", "邮件"), ("Music", "Music", "音乐", "音乐"), ("App Store", "App Store", "App Store", "")],
    "linux": [("微信", "wechat", "微信", "WeChat"), ("QQ", "qq", "QQ", "腾讯QQ"), ("Google Chrome", "google-chrome", "新标签页 - Google Chrome", "chrome"), ("网易云音乐", "netease-cloud-music", "网易云音乐", ""),
              ("文本编辑器", "gnome-text-editor", "无标题文档 - 文本编辑器", "gedit 记事本"), ("计算器", "gnome-calculator", "计算器", "calculator"), ("WPS 文字", "wps", "文字文稿1 - WPS Office", "wps Word"),
              ("WPS 表格", "et", "工作簿1 - WPS 表格", "Excel"), ("WPS 演示", "wpp", "演示文稿1 - WPS 演示", "PPT PowerPoint"), ("Visual Studio Code", "code", "Visual Studio Code", "code"),
              ("腾讯会议", "wemeetapp", "腾讯会议", ""), ("钉钉", "dingtalk", "钉钉", ""), ("文件", "nautilus", "主文件夹", "files"), ("终端", "gnome-terminal", "终端", "terminal"), ("设置", "gnome-control-center", "设置", "settings"), ("软件", "gnome-software", "软件", "gnome-software")],
}
# 名字里带空格、数字、中英文混着的：日常用得到，三种电脑上都装着
for _p, _x in (("win", ".exe"), ("mac", ""), ("linux", "")):
    APPS[_p] += [(n, n.replace(" ", "") + _x, n, "") for n in ("CC Switch", "OBS Studio", "Steam", "Notion", "7-Zip", "百度网盘", "QQ音乐")]
FRONT = {"win": {"none": None, "web": ("chrome.exe", "新标签页 - Google Chrome"), "bili": ("chrome.exe", "猫咪日常_哔哩哔哩_bilibili - Google Chrome"), "taobao": ("chrome.exe", "纸巾_淘宝搜索 - Google Chrome"),
                 "music": ("cloudmusic.exe", "网易云音乐"), "word": ("WINWORD.EXE", "论文.docx - Word"), "wps": ("wps.exe", "论文.docx - WPS Office"), "excel": ("EXCEL.EXE", "成绩.xlsx - Excel"), "ppt": ("POWERPNT.EXE", "答辩.pptx - PowerPoint"),
                 "note": ("notepad.exe", "草稿.txt - 记事本"), "files": ("explorer.exe", "下载 - 文件资源管理器"), "wechat": ("Weixin.exe", "微信"), "qq": ("QQ.exe", "QQ"), "meeting": ("wemeetapp.exe", "腾讯会议"), "code": ("Code.exe", "main.py - Visual Studio Code")},
         "mac": {"none": None, "web": ("Google Chrome", "新标签页"), "bili": ("Google Chrome", "猫咪日常_哔哩哔哩_bilibili"), "taobao": ("Google Chrome", "纸巾_淘宝搜索"),
                 "music": ("NeteaseMusic", "网易云音乐"), "word": ("Microsoft Word", "论文.docx"), "wps": ("wpsoffice", "论文.docx"), "excel": ("Microsoft Excel", "成绩.xlsx"), "ppt": ("Microsoft PowerPoint", "答辩.pptx"),
                 "note": ("TextEdit", "草稿.txt"), "files": ("Finder", "下载"), "wechat": ("WeChat", "微信"), "qq": ("QQ", "QQ"), "meeting": ("TencentMeeting", "腾讯会议"), "code": ("Code", "main.py")},
         "linux": {"none": None, "web": ("google-chrome", "新标签页 - Google Chrome"), "bili": ("google-chrome", "猫咪日常_哔哩哔哩_bilibili - Google Chrome"), "taobao": ("google-chrome", "纸巾_淘宝搜索 - Google Chrome"),
                   "music": ("netease-cloud-music", "网易云音乐"), "word": ("wps", "论文.docx - WPS Office"), "wps": ("wps", "论文.docx - WPS Office"), "excel": ("et", "成绩.xlsx - WPS 表格"), "ppt": ("wpp", "答辩.pptx - WPS 演示"),
                   "note": ("gnome-text-editor", "草稿.txt - 文本编辑器"), "files": ("nautilus", "下载"), "wechat": ("wechat", "微信"), "qq": ("qq", "QQ"), "meeting": ("wemeetapp", "腾讯会议"), "code": ("code", "main.py - Visual Studio Code")}}
KIND = {"win": Platform.WINDOWS, "mac": Platform.MACOS, "linux": Platform.LINUX}
FILES = ("explorer.exe", "Finder", "nautilus")
WEB = re.compile(r"chrome|msedge|safari", re.I)
DISK = [("毕业论文.docx", False), ("简历.pdf", False), ("预算.xlsx", False), ("考研资料", True), ("OPC", True), ("工作", True), ("旅行照片", True), ("autoPost", True), ("会议纪要.docx", False)]
_IDX = {}


class Index(AppIndex):
    def refresh(self):
        self._entries = []
        for name, proc, _t, also in APPS[{"win32": "win", "darwin": "mac"}.get(self.platform, "linux")]:
            for k in dict.fromkeys([norm_key(name), *map(norm_key, also.split())]):
                if k:
                    self._entries.append((k, ResolvedApp({"win32": "path", "darwin": "app_name"}.get(self.platform, "desktop_id"), name, name, True)))
        self._built_at = time.monotonic()

    def _load_windows_uwp(self):
        self._uwp_loaded = True


def index(plat):
    if plat not in _IDX:
        win = plat == "win"
        _IDX[plat] = Index({"win": "win32", "mac": "darwin"}.get(plat, "linux"), ttl=1e9, which_fn=lambda c: f"C:\\Windows\\{c}.exe" if win and c in ("explorer", "control", "taskmgr", "cmd", "powershell", "mspaint", "calc", "notepad") else None)
    return _IDX[plat]


class Screen(FakeBackend):
    def __init__(self, plat, log, strict=False):
        super().__init__(1400, 900, platform=KIND[plat], process_name="", window_title="", elements=[])
        self.plat, self.ev, self.wins, self.tabs, self.n, self.buf, self.strict = plat, log, [], [], 0, {}, strict
        self.desk = {"win": ("explorer.exe", "Program Manager"), "mac": ("Finder", "")}.get(plat, ("gnome-shell", ""))

    # 窗口表：最后一个没最小化的就是最前面
    def add(self, proc, title, note=""):
        self.n += 1
        w = dict(id=self.n, hwnd=100 + self.n, title=title, proc=proc, min=False)
        self.wins.append(w)
        self.buf[w["hwnd"]] = note
        if WEB.search(proc):
            self.tabs.append(dict(hwnd=w["hwnd"], name=re.sub(r" - (?:Google Chrome|Microsoft Edge)$", "", title), sel=True))
        return w

    def top(self):
        return next((w for w in reversed(self.wins) if not w["min"]), None)

    def raise_(self, w):
        w["min"] = False
        self.wins.remove(w); self.wins.append(w)

    def foreground_info(self):
        w = self.top()
        return (w["title"], w["proc"]) if w else (self.desk[1], self.desk[0])
    foreground = foreground_info

    @property
    def process_name(self): return self.foreground_info()[1]
    @process_name.setter
    def process_name(self, v): pass
    @property
    def window_title(self): return self.foreground_info()[0]
    @window_title.setter
    def window_title(self, v): pass

    at_desk, all_desks = 1, [True, False, True]      # 现在在中间那个全屏的；左右各一个普通桌面
    def desks(self): return self.at_desk, self.all_desks

    def front_hwnd(self):
        w = self.top()
        return w["hwnd"] if w else 0

    def scene(self):
        top = self.top()
        ws = [WindowInfo(w["id"], w["hwnd"], w["title"], w["proc"], w["min"], w is top) for w in reversed(self.wins)]
        ts, k = [], {}
        for i, t in enumerate(self.tabs):
            w = next((w for w in self.wins if w["hwnd"] == t["hwnd"]), None)
            if w is None: continue
            k[t["hwnd"]] = k.get(t["hwnd"], -1) + 1
            ts.append(TabInfo(i + 1, t["hwnd"], t["name"], k[t["hwnd"]], t["sel"], f"W{w['id']}"))
        return Scene(ws, ts)

    def window_op(self, win, op):
        w = next(x for x in self.wins if x["hwnd"] == win.hwnd)
        self.ev.append(f"win:{op} {w['title']}")
        if op in ("close", "quit"):
            self.wins.remove(w); self.tabs = [t for t in self.tabs if t["hwnd"] != w["hwnd"]]
        elif op == "minimize": w["min"] = True
        elif op in ("go", "restore"): self.raise_(w)
        return True

    def _sel(self, hwnd, name):
        for t in self.tabs:
            if t["hwnd"] == hwnd: t["sel"] = t["name"] == name
        w = next(x for x in self.wins if x["hwnd"] == hwnd)
        w["title"] = name + ("" if self.plat == "mac" else " - Google Chrome")
        self.raise_(w)

    def switch_tab(self, tab):
        self.ev.append(f"tab:go {tab.name}"); self._sel(tab.hwnd, tab.name); return True
    def select_tab(self, tab): return True
    def close_tab(self, tab):
        self.ev.append(f"tab:close {tab.name}")
        self.tabs = [t for t in self.tabs if not (t["hwnd"] == tab.hwnd and t["name"] == tab.name)]
        rest = [t for t in self.tabs if t["hwnd"] == tab.hwnd]
        if rest and not any(t["sel"] for t in rest): self._sel(tab.hwnd, rest[-1]["name"])
        return True

    def typed_text(self):
        w = self.top()
        return self.buf.get(w["hwnd"]) if w and re.search(r"notepad|TextEdit|text-editor|Notes|WORD|Word|wps", w["proc"]) else None

    def drop_last(self, text):
        w = self.top()
        if w and self.buf.get(w["hwnd"], "").endswith(text):
            self.ev.append(f"erase:{text}"); self.buf[w["hwnd"]] = self.buf[w["hwnd"]][:-len(text)]; return True
        return None

    def quit_app(self, names):      # 没窗口的软件：装了就是没开着，没装的不认得（跟 macOS 那边一样）
        return "off" if self.plat in ("mac", "win") and any(e in names for e, _ in index(self.plat)._entries) else ""

    def do_open(self, name):
        app = index(self.plat).resolve(name)
        if self.strict and not app.known:
            self.ev[-1] = "miss:" + name
            raise OSError(f"没找到 {name}")
        row = next((a for a in APPS[self.plat] if app.kind != "url" and app.target.lower().rsplit("\\", 1)[-1].removesuffix(".exe") in (a[0].lower(), a[1].lower().removesuffix(".exe"))), None)
        if row is None and app.kind == "url":
            w = next((w for w in self.wins if WEB.search(w["proc"])), None) or self.add({"win": "chrome.exe", "mac": "Google Chrome"}.get(self.plat, "google-chrome"), "x")
            url = app.target if app.target.startswith("http") else name
            title = next((t for k, t in (("search.bilibili", "搜索结果-哔哩哔哩_Bilibili"), ("bilibili", "哔哩哔哩 (゜-゜)つロ 干杯~-bilibili"), ("s.taobao", "淘宝搜索"), ("taobao", "淘宝网 - 淘！我喜欢"),
                          ("zhihu", "首页 - 知乎"), ("xiaohongshu", "小红书 - 你的生活兴趣社区"), ("baidu", "百度一下，你就知道")) if k in url), f"{name[:40]} - 网页")
            self.tabs = [t for t in self.tabs if t["name"] != "x"] + [dict(hwnd=w["hwnd"], name=title, sel=True)]
            self._sel(w["hwnd"], title); return
        if row is None:
            self.add(app.target.rsplit("\\", 1)[-1] or "x.exe", name); return
        w = next((w for w in reversed(self.wins) if w["proc"].lower() == row[1].lower()), None)
        self.raise_(w) if w else self.add(row[1], row[2])

    def _apply(self, cmd, mode):
        if cmd.verb == "open":
            self.ev.append(f"open:{cmd.text}"); self.do_open(cmd.text)
        elif cmd.verb == "type":
            self.ev.append(f"type:{cmd.text}"); w = self.top()
            if w: self.buf[w["hwnd"]] = self.buf.get(w["hwnd"], "") + (cmd.text or "")
        else:
            k = re.sub(r"^press ", "", cmd.to_dsl()); self.ev.append("key:" + k)
            if k in ("ctrl+left", "win+ctrl+left", "ctrl+alt+left"): self.at_desk = max(0, self.at_desk - 1)
            if k in ("ctrl+right", "win+ctrl+right", "ctrl+alt+right"): self.at_desk = min(2, self.at_desk + 1)
            w = self.top()
            if w and k in ("ctrl+n", "cmd+n") and re.search(r"notepad|TextEdit|text-editor|Notes", w["proc"]): self.add(w["proc"], "无标题 - 记事本" if self.plat == "win" else "未命名")
            elif w and k in ("ctrl+a", "cmd+a"): w["all"] = True; return "ok"
            elif w and k in ("backspace", "delete"): self.buf[w["hwnd"]] = "" if w.get("all") else self.buf.get(w["hwnd"], "")[:-1]
            elif w and k in ("ctrl+w", "cmd+w") and WEB.search(w["proc"]):
                me = next((t for t in self.tabs if t["hwnd"] == w["hwnd"] and t["sel"]), None)
                self.tabs = [t for t in self.tabs if t is not me]; rest = [t for t in self.tabs if t["hwnd"] == w["hwnd"]]
                self._sel(w["hwnd"], rest[-1]["name"]) if rest else self.wins.remove(w)
            if w: w["all"] = False
        return "ok"


class Media:
    disabled = False
    def __init__(self, log): self.log, self.s = log, []
    def sessions(self): return list(self.s)
    def _set(self, what, hint, **kw):
        if not self.s: return False
        self.log.append(f"media:{what}")
        from dataclasses import replace
        self.s[0] = replace(self.s[0], **kw); return True
    def play(self, h=""): return self._set("play", h, status="Playing")
    def pause(self, h=""): return self._set("pause", h, status="Paused")
    def skip(self, w, h=""): return self._set(w, h, title=self.s[0].title + "'" if self.s else "")
    def seek(self, at, h=""): return self._set(f"seek {at:g}", h, pos=at)


class Reader:
    disabled = False
    def read(self, *a, **k): return []


class Proc:      # agent / 写代码的进程：开着不结束，@done 才交活
    def __init__(self, gate, cwd=""): self.gate, self.stdin, self.pid, self.cwd = gate, mock.Mock(), 0, cwd
    @property
    def stdout(self):
        self.gate.wait(30)
        try: (Path(self.cwd) / "index.html").write_text("x") if self.cwd else None
        except OSError: pass
        yield json.dumps({"type": "result", "subtype": "success", "result": "弄好了。", "session_id": "s1"}) + "\n"
    def wait(self, timeout=None): return 0
    def poll(self): return 0 if self.gate.is_set() else None
    def kill(self): self.gate.set()
    terminate = kill


class Planner(FakePlanner):
    supports_text_only = False


class Session:
    def __init__(self, plat="win", front="none", tmp=None, playing=None, strict=False):
        self.plat, self.ev = plat, []
        self.tmp = Path(tmp or tempfile.mkdtemp(dir=TMP))
        self.scr = Screen(plat, self.ev, strict)
        f = FRONT[plat][front]
        # 后面总开着两个别的窗口，像真的桌面
        for bg in ("web", "wechat"):
            if front != "none" and bg != front and not (bg == "web" and front in ("bili", "taobao", "web")): self.scr.add(*FRONT[plat][bg])
        if f: self.scr.add(*f, note="旧草稿的内容" if front == "note" else "")
        self.media = Media(self.ev)
        if playing or front in ("bili", "music"):
            self.media.s = [MediaSession(FRONT[plat][front][0] if front != "none" else "chrome", "Playing", "猫咪日常", 60.0, 1800.0)]
        self.gates, self.model = [], Planner(['done "MODEL"\n'] * 200)
        r = self.runner = DesktopRunner(self.scr, planner=self.model, mode="drive", input_guard_ms=0, max_rounds=1, confirm=lambda *_: True, cursor=False)
        r.media, r.audible, r.aimer.reader = self.media, (lambda p: None), Reader()
        r.can_talk = True
        r._send_message = self._send
        r.office_run = self._office
        c = fast_chat.FastChatConfig(base_url="http://127.0.0.1:9/v1", api_key="k", model="m"); c.desktop_mode = "drive"
        self.vol = 1.0
        b = self.b = fast_chat.FastVoiceBrain(c, desktop_runner=r, control_fn=self._control)
        b._talk = lambda text, *a, **k: (self.ev.append("talk:"), b._note_dialogue(text, "嗯。"), b.__dict__.__setitem__("_talked", (b.clock(), "嗯。")), dict(reply="", instant=False))[3]
        b.pc = mock.Mock(parse=pc.parse, question=self._question, run=self._pc)
        b.reminders = reminders.Reminders(self.tmp / "r.json")
        b.reminders.handle = self._noted("remind", b.reminders.handle)
        pop = lambda *a, **k: (self.gates.append(threading.Event()), Proc(self.gates[-1], k.get('cwd') or ''))[1]
        for x, isd in DISK:
            if isd: (TMP / "disk" / x).mkdir(parents=True, exist_ok=True)
        find = lambda n, d="": [(str(TMP / "disk" / x), isd) for x, isd in DISK if finder.likeness(n, x) >= finder.MAYBE]
        b.coder = coder.Coder(home=self.tmp, cli=["x"], popen=pop, opener=lambda p: self.ev.append("show:"), find=find)
        b.coder._editor = lambda f: (self.ev.append("vscode:"), True)[1]
        b.steward = steward.Steward(home=self.tmp, installed=lambda: {"claude": ["x"], "codex": ["y"]}, popen=pop, opener=lambda p: self.ev.append("show:"), find=find, helper=b.coder)
        b.coder.handle, b.steward.handle = self._noted("code", b.coder.handle), self._noted("crew", b.steward.handle)
        b.finder, b.opener = self._find, self._hit
        b.power_fn = lambda w: (self.ev.append("power:" + w), "好")[1]
        b._front_window = lambda: (lambda t: {"process": t[1], "title": t[0]} if re.search("explorer|Finder|nautilus", t[1]) and t[0] not in ("", "Program Manager") else {})(self.scr.foreground_info())
        b._opened_folders = lambda key: []
        b._front_folder = lambda: ""

    def _control(self, a, v):
        if a in ("learn", "writing"): return {}
        self.ev.append(f"vol:{a} {v}"); return {}
    def _question(self, d):
        if d.name == "later": q = osjobs.question(d.name, d.value)
        elif d.name == "trash": q = "" if self.scr.process_name in FILES or d.value[0] != "this" else self._nm()
        else: q = f"{d.name}，要吗？"
        if q: self.ev.append(f"ask:{d.name} {d.value}")
        return q
    @staticmethod
    def _nm(): raise filejobs.NotMine("没选中文件")
    def _pc(self, d, kill=None):
        if d.name in filejobs.JOBS and isinstance(d.value, tuple) and d.value and d.value[0] == "this" and self.scr.process_name not in FILES: self._nm()
        self.ev.append(f"pc:{d.name} {d.value}"); return "好"
    def _noted(self, kind, fn):
        def run(text, **kw):
            got = fn(text, **kw)
            if got is not None: self.ev.append(f"{kind}:{got}")
            return got
        return run
    def _find(self, want, near="", **k):
        self.ev.append(f"find:{want.name}")
        root = f"{want.drive or 'E'}:\\" if self.plat == "win" else "/Users/x/"
        out = [finder.Hit(root + n, s, 1, isd) for n, isd in DISK if (want.folder in (None, isd)) and (s := finder.likeness(want.name, n if isd else n.rsplit(".", 1)[0])) >= finder.MAYBE]
        return sorted(out, key=lambda h: -h.score)
    def _hit(self, hit):
        self.ev.append(f"file:{hit.path}")
        self.scr.add({"win": "explorer.exe", "mac": "Finder"}.get(self.plat, "nautilus"), hit.name) if hit.folder else self.scr.add({"win": "WINWORD.EXE", "mac": "Preview"}.get(self.plat, "wps"), hit.name)
        return True
    def _send(self, ctx, sc, app, want, again):
        if not want.what and not want.only: return chat.Sent(False, f"要跟{want.who or '他'}说什么？", want=want)
        self.ev.append(("msgopen:" if want.only else "msg:") + f"{app}|{want.who}{want.nth or ''}|{want.what}{'|again' if again else ''}")
        from desktop.protocol import ActionCommand, ActionResult
        ctx.rep.results.append(ActionResult(ActionCommand(verb="press", keys=("enter",), raw="press enter", source="message"), "executed", ""))
        return chat.Sent(True, f"发给{want.who}了。", name=want.who)
    def _office(self, job, hwnd, keys):
        self.ev.append(f"office:{job.op} {job.args} {job.target}"); return office.Done(True, "好了。")

    def say(self, text):
        if text == "@done":
            for _ in range(200):
                if self.gates: break
                time.sleep(0.01)
            for g in self.gates: g.set()
            for _ in range(200):
                if self.b.coder.now is None and not self.b.steward.busy: break
                time.sleep(0.01)
            self.b.coding_news(); return [], ""
        del self.ev[:]
        n = len(self.model.requests)
        bare = re.sub(r"[。.!！?？\s]+$", "", text)
        if fast_chat.EXIT_RE.match(bare) or fast_chat.QUIT_RE.match(bare): return ["quit:"], ""
        with mock.patch.object(fast_chat, "current_platform", lambda: KIND[self.plat]), \
             mock.patch.multiple(osjobs, WIN=self.plat == "win", MAC=self.plat == "mac", disks=lambda: []), \
             mock.patch.multiple(filejobs, WIN=self.plat == "win", MAC=self.plat == "mac"), \
             mock.patch.object(apps, "_DEFAULT_INDEX", index(self.plat)), \
             mock.patch.object(finder, "drives", lambda: ["C:\\", "D:\\", "E:\\"] if self.plat == "win" else ["/Users/x"]), \
             mock.patch.object(finder, "lookup", lambda *a, **k: []), \
             contextlib.redirect_stdout(io.StringIO()):
            said = []
            res = self.b.handle_turn(text, say_fn=lambda t, w, x: (said.append(t), {})[1])
        reply = res.get("reply") or ""
        ev = list(self.ev)
        if len(self.model.requests) > n: ev.append("model:")
        elif res.get("noted") and not ev: ev.append("noted:")
        return ev or ["say:" + reply], reply

    def close(self):
        for g in self.gates: g.set()
        self.b.close()

