"""跨平台全机应用发现与极速解析（Windows / macOS / Linux，100% 标准库洁净室实现）。

解决只硬编码 8 个系统别名导致“打开 VS Code / 微信 / 浏览器 / 指尖时光 / 滴答清单”等打不开的问题：
- 统一规范化查询词（去空白、大小写、常见中英文别名与常用网站直达）
- Windows：开始菜单 / 桌面 `.lnk` + 注册表 `App Paths` + `PATH`（`shutil.which`）+ 后台读好的 UWP（`Get-StartApps`）
- macOS：`/Applications`、`~/Applications`、`/System/Applications` 的 `.app` 扫描 + 别名
- Linux：`/usr/share/applications` 与 `~/.local/share/applications` 的 `.desktop` 解析 + `shutil.which` + 别名

所有目录与系统调用都支持在离线单测里注入替身，三端均可安全导入。
"""
from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import sites

CACHE_TTL_S = 300.0
STORE_READ_S = 40.0      # 在后台问系统装了哪些商店应用，最多等这么久（刚开机、慢电脑上要六秒以上）
STORE_WAIT_S = 10.0      # 他明说要打开、别处又都找不到：最多等名单这么久

_URL_RE = re.compile(r"^(?:https?://|ms-settings:|ms-windows-store:|shell:|trash:)", re.I)
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9_-]+\.)+(?:com|cn|org|net|io|ai|dev|app|edu|gov|co|me|tv|cc|gg|xyz|top)(?:/\S*)?$", re.I)


def is_domain(s: str) -> bool:
    """整个就是一个网址（xiranya.cn、github.com/a）。汉字不算：“搜索xiranya.cn”是一句话，不是网址。"""
    return _DOMAIN_RE.match(str(s or "").strip()) is not None


def _normalize_spoken_domain(raw: str) -> str:
    match = re.fullmatch(r"([a-z0-9-]+)\s*点\s*(com|cn|org|net|io|ai|dev|app|co|me|tv|cc|gg|xyz|top)", raw.strip(), re.I)
    if not match:
        return raw
    host, suffix = match.groups()
    domain = f"{host.lower()}.{suffix.lower()}"
    return "x.com" if domain == "x.co" else domain


def _same_app(key: str, name: str) -> bool:
    """有名有姓的软件不拿名字更长的另一个顶替：没装微信时，“打开微信”不能打开“微信开发者工具”。"""
    rest = name.replace(key, "", 1)
    return bool(re.fullmatch(r"(?:专业|桌面|电脑|个人|旗舰|国际|最新)*版?(?:v?[0-9a-z.]*)|(?:microsoft|google|windows|adobe|mozilla|tencent|腾讯|微软|office)*", rest)) \
        or (key.isascii() and rest.isascii())


def _whole_word(key: str, label: str) -> bool:
    """英文短名要对上整个单词的开头：“opc” 不能算作 Remote Deskt·op C·onnection。"""
    if not key.isascii():
        return True
    words = [w for w in re.split(r"[^0-9a-z]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", label or "").lower()) if w]
    return any("".join(words[i:]).startswith(key) for i in range(len(words)))


def norm_key(text: str) -> str:
    """规范化应用名：小写、去掉空白与常见连接符，便于中英模糊匹配。"""
    s = (text or "").strip().lower()
    return re.sub(r"[\s_\-·.。\"'“”「」()（）]+", "", s)


# 直达某个站里具体一页的说法；网站本身在 sites.py
SITE_ALIASES: Dict[str, str] = {
    "小红书创作平台": "https://creator.xiaohongshu.com/publish/publish",
    "小红书创作者": "https://creator.xiaohongshu.com/publish/publish",
    "小红书发布": "https://creator.xiaohongshu.com/publish/publish",
    "小红书发布页": "https://creator.xiaohongshu.com/publish/publish",
    "小红书后台": "https://creator.xiaohongshu.com/publish/publish",
    "发小红书": "https://creator.xiaohongshu.com/publish/publish",
    "发布到小红书": "https://creator.xiaohongshu.com/publish/publish",
}

# 高频软件中英别名 → 候选程序/显示名（按平台优先顺序尝试）
# 格式：norm_key -> {"win32": [...], "darwin": [...], "linux": [...], "any": [...]}
APP_ALIAS_TABLE: Dict[str, Dict[str, Sequence[str]]] = {
    "vscode": {"win32": ("Visual Studio Code", "code", "Code"), "darwin": ("Visual Studio Code",), "linux": ("code", "visual-studio-code")},
    "visualstudiocode": {"win32": ("Visual Studio Code", "code", "Code"), "darwin": ("Visual Studio Code",), "linux": ("code",)},
    "代码编辑器": {"win32": ("Visual Studio Code", "code"), "darwin": ("Visual Studio Code",), "linux": ("code",)},
    "微信": {"win32": ("微信", "WeChat", "Weixin"), "darwin": ("WeChat",), "linux": ("wechat", "electronic-wechat")},
    "wechat": {"win32": ("微信", "WeChat", "Weixin"), "darwin": ("WeChat",), "linux": ("wechat",)},
    "qq": {"win32": ("QQ", "腾讯QQ"), "darwin": ("QQ",), "linux": ("linuxqq", "qq")},
    "chrome": {"win32": ("Google Chrome", "chrome"), "darwin": ("Google Chrome",), "linux": ("google-chrome", "chromium", "chromium-browser")},
    "谷歌": {"win32": ("Google Chrome", "chrome"), "darwin": ("Google Chrome",), "linux": ("google-chrome", "chromium")},
    "谷歌浏览器": {"win32": ("Google Chrome", "chrome"), "darwin": ("Google Chrome",), "linux": ("google-chrome", "chromium")},
    "edge": {"win32": ("Microsoft Edge", "msedge"), "darwin": ("Microsoft Edge",), "linux": ("microsoft-edge",)},
    "tabbit": {"any": ("Tabbit Browser", "Tabbit", "tabbit")},
    "tabbitbrowser": {"any": ("Tabbit Browser", "Tabbit", "tabbit")},
    "tabbit浏览器": {"any": ("Tabbit Browser", "Tabbit", "tabbit")},
    "浏览器": {"win32": ("Tabbit Browser", "Tabbit", "Microsoft Edge", "msedge", "Google Chrome", "chrome"), "darwin": ("Safari", "Google Chrome"), "linux": ("google-chrome", "firefox", "chromium")},
    "firefox": {"win32": ("Mozilla Firefox", "firefox"), "darwin": ("Firefox",), "linux": ("firefox",)},
    "火狐": {"win32": ("Mozilla Firefox", "firefox"), "darwin": ("Firefox",), "linux": ("firefox",)},
    "火狐浏览器": {"win32": ("Mozilla Firefox", "firefox"), "darwin": ("Firefox",), "linux": ("firefox",)},
    "safari": {"darwin": ("Safari",)},
    "终端": {"win32": ("wt", "Windows Terminal", "powershell", "cmd"), "darwin": ("Terminal", "iTerm"), "linux": ("x-terminal-emulator", "gnome-terminal", "konsole", "alacritty", "kitty")},
    "terminal": {"win32": ("wt", "Windows Terminal", "powershell"), "darwin": ("Terminal", "iTerm"), "linux": ("x-terminal-emulator", "gnome-terminal", "konsole")},
    "powershell": {"win32": ("pwsh", "powershell"), "darwin": ("pwsh",), "linux": ("pwsh",)},
    "命令提示符": {"win32": ("cmd",)},
    "命令行": {"win32": ("wt", "cmd"), "darwin": ("Terminal",), "linux": ("x-terminal-emulator", "gnome-terminal")},
    "记事本": {"win32": ("notepad",), "darwin": ("TextEdit",), "linux": ("gedit", "kate", "mousepad")},
    "notepad": {"win32": ("notepad",), "darwin": ("TextEdit",), "linux": ("gedit", "kate")},
    "文本编辑": {"win32": ("notepad",), "darwin": ("TextEdit",), "linux": ("gnome-text-editor", "gedit", "kate", "mousepad")},
    "计算器": {"win32": ("calc",), "darwin": ("Calculator",), "linux": ("gnome-calculator", "kcalc")},
    "calc": {"win32": ("calc",), "darwin": ("Calculator",), "linux": ("gnome-calculator",)},
    "画图": {"win32": ("mspaint",), "darwin": ("Preview",), "linux": ("gimp", "kolourpaint")},
    "资源管理器": {"win32": ("explorer",), "darwin": ("Finder",), "linux": ("nautilus", "dolphin", "thunar")},
    "文件管理器": {"win32": ("explorer",), "darwin": ("Finder",), "linux": ("nautilus", "dolphin", "thunar")},
    **{k: {"win32": ("explorer",), "darwin": ("Finder",), "linux": ("nautilus", "dolphin", "thunar")}
       for k in ("访达", "文件资源管理器", "windows资源管理器", "我的电脑", "此电脑", "这台电脑", "fileexplorer", "explorer")},
    **{k: {"win32": (v,)} for ks, v in (
        ("蓝牙 蓝牙设置", "ms-settings:bluetooth"), ("wifi wifi设置 无线网络 网络设置 无线设置", "ms-settings:network-wifi"),
        ("显示设置 屏幕设置 分辨率设置", "ms-settings:display"), ("声音设置 音量设置", "ms-settings:sound"),
        ("个性化 个性化设置 壁纸设置 换壁纸", "ms-settings:personalization-background"), ("打印机 打印机设置", "ms-settings:printers"),
        ("默认应用 默认应用设置", "ms-settings:defaultapps"), ("应用管理 已安装的应用 卸载软件 卸载程序", "ms-settings:appsfeatures"),
        ("系统更新 windows更新", "ms-settings:windowsupdate"), ("电源设置 睡眠设置", "ms-settings:powersleep"),
        ("存储设置", "ms-settings:storagesense"), ("通知设置", "ms-settings:notifications"), ("输入法设置 语言设置", "ms-settings:regionlanguage"),
        ("时间设置 日期设置", "ms-settings:dateandtime"), ("应用商店 微软商店 windows商店", "ms-windows-store:")) for k in ks.split()},
    **{k: {"win32": ("ms-windows-store:",), "darwin": ("App Store",), "linux": ("org.gnome.Software", "gnome-software", "snap-store", "plasma-discover")} for k in ("应用商店", "软件商店", "appstore")},
    **{k: {"win32": v} for ks, v in (
        ("ps photoshop", ("Adobe Photoshop", "Photoshop")), ("pr premiere", ("Adobe Premiere Pro", "Premiere")), ("ae aftereffects", ("Adobe After Effects", "After Effects")),
        ("秒表 计时器", ("时钟", "闹钟和时钟", "Clock")), ("表格软件 表格", ("Excel", "excel", "WPS Office")), ("文档软件 写字软件", ("Word", "winword", "WPS Office")),
        ("飞行模式", ("ms-settings:network-airplanemode",)), ("夜间模式 护眼模式 夜灯", ("ms-settings:nightlight",))) for k in ks.split()},
    "便笺": {"win32": ("Sticky Notes (new)", "Sticky Notes", "便笺"), "darwin": ("Stickies",)},
    "便签": {"win32": ("Sticky Notes (new)", "Sticky Notes", "便笺"), "darwin": ("Stickies",)},
    "控制面板": {"win32": ("control",)},
    **{k: {"win32": ("时钟", "闹钟和时钟", "Clock"), "darwin": ("Clock",), "linux": ("gnome-clocks", "org.gnome.clocks")} for k in ("闹钟", "时钟")},
    "截图工具": {"win32": ("SnippingTool", "截图工具"), "darwin": ("Screenshot",), "linux": ("org.gnome.Screenshot", "gnome-screenshot", "spectacle")},
    "文件夹": {"win32": ("explorer",), "darwin": ("Finder",), "linux": ("nautilus", "dolphin")},
    **{k: {"darwin": ("Finder",), "win32": ("explorer",), "linux": ("nautilus",)} for k in ("finder", "访达")},
    "arke": {"win32": ("Arke", "arke")},
    "arke文件管理器": {"win32": ("Arke", "arke")},
    "任务管理器": {"win32": ("taskmgr",), "darwin": ("Activity Monitor",), "linux": ("gnome-system-monitor", "ksysguard")},
    "设置": {"win32": ("ms-settings:",), "darwin": ("System Settings", "System Preferences"), "linux": ("gnome-control-center", "systemsettings")},
    "系统设置": {"win32": ("ms-settings:",), "darwin": ("System Settings", "System Preferences"), "linux": ("gnome-control-center",)},
    "飞书": {"any": ("飞书", "Feishu", "Lark")},
    "feishu": {"any": ("Feishu", "飞书", "Lark")},
    "lark": {"any": ("Lark", "Feishu", "飞书")},
    "钉钉": {"any": ("钉钉", "DingTalk")},
    "dingtalk": {"any": ("DingTalk", "钉钉")},
    "网易云": {"any": ("网易云音乐", "cloudmusic", "NeteaseMusic")},
    "网易云音乐": {"any": ("网易云音乐", "cloudmusic", "NeteaseMusic")},
    "qq音乐": {"any": ("QQ音乐", "QQMusic")},
    "wps": {"any": ("WPS Office", "wps")},
    "word": {"win32": ("Word", "winword", "WPS Office"), "darwin": ("Microsoft Word",), "linux": ("WPS 文字", "libreoffice")},
    "excel": {"win32": ("Excel", "excel", "WPS Office"), "darwin": ("Microsoft Excel",), "linux": ("WPS 表格", "libreoffice")},
    "ppt": {"win32": ("PowerPoint", "powerpnt", "WPS Office"), "darwin": ("Microsoft PowerPoint",), "linux": ("WPS 演示", "libreoffice")},
    "powerpoint": {"win32": ("PowerPoint", "powerpnt"), "darwin": ("Microsoft PowerPoint",), "linux": ("WPS 演示", "libreoffice")},
    "obsidian": {"any": ("Obsidian", "obsidian")},
    "notion": {"any": ("Notion", "notion")},
    "指尖时光": {"win32": ("指尖时光", "fingertip_desktop_demo", "Fingertip"), "any": ("指尖时光", "Fingertip")},
    "滴答清单": {"any": ("滴答清单", "TickTick")},
    "ticktick": {"any": ("TickTick", "滴答清单")},
    "claude": {"any": ("Claude", "claude")},
    "opencode": {"any": ("OpenCode", "opencode")},
    "codex": {"any": ("Codex", "codex")},
    "cursor": {"any": ("Cursor", "cursor")},
    "antigravity": {"any": ("Antigravity", "agy")},
    "剪映": {"any": ("剪映专业版", "剪映", "JianyingPro", "CapCut")},
    "capcut": {"any": ("CapCut", "JianyingPro", "剪映")},
    "spotify": {"any": ("Spotify", "spotify")},
    "telegram": {"any": ("Telegram", "telegram-desktop")},
    "discord": {"any": ("Discord", "discord")},
    "slack": {"any": ("Slack", "slack")},
    "steam": {"any": ("Steam", "steam")},
    "zoom": {"any": ("Zoom Workplace", "Zoom", "zoom")},
    "qq邮箱": {"any": ("QQ邮箱", "Foxmail")},
    "夸克": {"any": ("夸克", "夸克浏览器", "quark")},
    "whatsapp": {"any": ("WhatsApp",)},
}


@dataclass(frozen=True)
class ResolvedApp:
    kind: str       # url | path | command | app_name | desktop_id | uwp | raw
    target: str     # 传给系统启动器的实际目标
    label: str = "" # 人类可读名称
    found: bool = False   # 真在这台电脑上找到了（Mac 上装好的和没找到的都是 app_name，靠它分）
    path: str = ""        # Mac 上装好的那一份在哪：照它打开，不让系统按名字去挑安装盘里的旧版

    @property
    def known(self) -> bool:
        return self.found or self.kind not in ("raw", "app_name")


def candidate_names(query: str, platform: Optional[str] = None) -> List[str]:
    """根据用户口令返回按优先级排列的候选匹配名列表。"""
    plat = platform or sys.platform
    raw = (query or "").strip().strip("“”\"'「」")
    if not raw:
        return []
    key = norm_key(raw)
    out: List[str] = []
    entry = APP_ALIAS_TABLE.get(key)
    if entry:
        for k in (plat, "any"):
            for name in entry.get(k, ()):
                if name not in out:
                    out.append(name)
    if raw not in out:
        out.append(raw)
    return out


def parse_desktop_file(path: Path) -> Optional[Tuple[List[str], str, str]]:
    """解析 Linux .desktop 文件 → ([显示名...], desktop_id, exec_cmd)；NoDisplay/Hidden 返回 None。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_entry = False
    names: List[str] = []
    exec_cmd = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
            continue
        if not in_entry or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k in ("NoDisplay", "Hidden") and v.lower() == "true":
            return None
        if k in ("Name", "GenericName") or k.startswith("Name["):
            if v and v not in names:
                names.append(v)
        elif k == "Exec" and not exec_cmd:
            # 去掉 %u / %F 等字段码
            exec_cmd = re.sub(r"\s+%[fFuUdDnNickvm]", "", v).strip()
    if not names and not exec_cmd:
        return None
    names.append(path.stem)
    return names, path.stem, exec_cmd


@functools.lru_cache(maxsize=2048)
def _own_zh_name(app: str) -> str:
    """软件自己写着的中文名（“访达”“备忘录”）。不能只问系统：装好的仓颉里跑的 Python 没有中文界面，问到的全是英文名。"""
    import plistlib
    res, got = Path(app) / "Contents" / "Resources", {}
    try:
        table = plistlib.loads((res / "InfoPlist.loctable").read_bytes())
        got = table.get("zh_CN") or table.get("zh-Hans") or {}
    except Exception:  # noqa: BLE001 —— 多数软件没有这个文件，写坏了的也有：看下一种
        for lang in ("zh-Hans", "zh_CN", "zh-CN"):
            try:
                raw = (res / f"{lang}.lproj" / "InfoPlist.strings").read_bytes()
            except OSError:
                continue
            try:
                got = plistlib.loads(raw)
            except Exception:  # noqa: BLE001 —— 老写法是一行行的 "名字" = "值";
                text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", "replace")
                got = dict(re.findall(r'"?(CFBundle(?:Display)?Name)"?\s*=\s*"([^"]+)"', text))
            break
    return str(got.get("CFBundleDisplayName") or got.get("CFBundleName") or "").strip() if isinstance(got, dict) else ""


class AppIndex:
    """带缓存的三端应用索引：支持精确/前缀/包含匹配，离线测试可注入扫描目录。"""

    def __init__(self, platform: Optional[str] = None, ttl: float = CACHE_TTL_S,
                 roots: Optional[Sequence[Path]] = None, which_fn=None, reg_reader=None, uwp_reader=None):
        self.platform = platform or sys.platform
        self.ttl = ttl
        self._roots = list(roots) if roots is not None else None
        self._which = which_fn or shutil.which
        self._reg_reader = reg_reader
        self._uwp_reader = uwp_reader
        self._entries: List[Tuple[str, ResolvedApp]] = []
        self._scanned: List[Tuple[str, ResolvedApp]] = []      # 其中除了商店应用的那些
        self._built_at = 0.0
        self._uwp_loaded = False
        self._uwp_pairs: List[Tuple[str, str]] = []
        self._uwp_began = 0.0
        self._uwp_retry = 0.0           # 没读成的话，过了这个时刻再试
        self._lock = threading.RLock()
        self._jobs: Dict[str, threading.Thread] = {}

    def _later(self, name: str, job: Callable[[], None]) -> threading.Thread:
        """放到后台做；同一件事正做着就不再起一份。"""
        with self._lock:
            t = self._jobs.get(name)
            if t is None or not t.is_alive():
                if name == "apps-store":
                    self._uwp_began = time.monotonic()
                t = self._jobs[name] = threading.Thread(target=job, name=name, daemon=True)
                t.start()
            return t

    def _ready(self) -> Optional[threading.Thread]:
        """有名单就先用着，旧了在后台重扫（返回那个线程）；一次都没扫过才当场扫。"""
        if not self._built_at:
            with self._lock:
                if not self._built_at:      # 启动时那一遍正扫着：等它扫完，不扫两遍
                    self.refresh()
            return None
        return self._later("apps-refresh", self.refresh) if self._stale() else None

    def _store(self, wait: bool = False) -> None:
        """商店应用的名单还没有：在后台读。wait 才等它。"""
        if self._uwp_loaded or self.platform != "win32" or time.monotonic() < self._uwp_retry:
            return
        job = self._later("apps-store", self._load_windows_uwp)
        if wait:      # 从开始读算起：读得特别慢时，不让他每句都等这么久
            job.join(max(0.0, self._uwp_began + STORE_WAIT_S - time.monotonic()))

    def _stale(self) -> bool:
        return not self._entries or (time.monotonic() - self._built_at) > self.ttl

    def refresh(self) -> None:
        entries: List[Tuple[str, ResolvedApp]] = []
        if self.platform == "win32":
            entries.extend(self._scan_windows())
        elif self.platform == "darwin":
            entries.extend(self._scan_macos())
        else:
            entries.extend(self._scan_linux())
        with self._lock:
            self._scanned = entries
            self._entries = entries + self._uwp_entries()     # 商店应用读一次要好几秒：重扫开始菜单时别把它们丢了
            self._built_at = time.monotonic()

    # -- Windows 扫描：开始菜单/桌面 .lnk + 注册表 App Paths
    def _win_roots(self) -> List[Path]:
        if self._roots is not None:
            return self._roots
        dirs: List[Path] = []
        for env_k, sub in (
            ("APPDATA", Path("Microsoft/Windows/Start Menu/Programs")),
            ("ProgramData", Path("Microsoft/Windows/Start Menu/Programs")),
            ("USERPROFILE", Path("Desktop")),
        ):
            base = os.environ.get(env_k)
            if base:
                p = Path(base) / sub
                if p.is_dir():
                    dirs.append(p)
        return dirs

    def _scan_windows_reg(self) -> List[Tuple[str, ResolvedApp]]:
        if self._reg_reader is not None:
            return [(norm_key(k), ResolvedApp("path", v, k)) for k, v in self._reg_reader()]
        if sys.platform != "win32":
            return []
        out: List[Tuple[str, ResolvedApp]] = []
        try:
            import winreg  # type: ignore
        except ImportError:
            return out
        sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
        for root_key in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root_key, sub) as h:
                    idx = 0
                    while True:
                        try:
                            name = winreg.EnumKey(h, idx)
                            idx += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(h, name) as app_h:
                                val, _ = winreg.QueryValueEx(app_h, "")
                            path_str = str(val or "").strip().strip('"')
                            if path_str:
                                stem = Path(name).stem
                                out.append((norm_key(stem), ResolvedApp("path", path_str, stem)))
                        except OSError:
                            pass
            except OSError:
                pass
        return out

    def _scan_windows(self) -> List[Tuple[str, ResolvedApp]]:
        out: List[Tuple[str, ResolvedApp]] = []
        seen = set()
        for root in self._win_roots():
            if not root.is_dir():
                continue
            for p in root.rglob("*"):
                if p.suffix.lower() not in (".lnk", ".exe", ".url"):
                    continue
                low = p.stem.lower()
                if any(bad in low for bad in ("uninstall", "卸载", "readme", "help", "manual", "更新")):
                    continue
                k = norm_key(p.stem)
                if k and (k, str(p)) not in seen:
                    seen.add((k, str(p)))
                    out.append((k, ResolvedApp("path", str(p), p.stem)))
        out.extend(self._scan_windows_reg())
        return out

    def _load_windows_uwp(self) -> None:
        if self._uwp_loaded or self.platform != "win32":
            return
        pairs: Iterable[Tuple[str, str]] = ()
        if self._uwp_reader is not None:
            pairs = self._uwp_reader()
        elif sys.platform == "win32":
            try:
                cp = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "   # 中文系统默认按 GBK 输出，“照片”“时钟”会变成乱码
                     "Get-StartApps | ForEach-Object { \"$($_.Name)`t$($_.AppID)\" }"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=STORE_READ_S,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                tmp = []
                for line in cp.stdout.splitlines():
                    if "\t" in line:
                        n, aid = line.split("\t", 1)
                        if n.strip() and aid.strip():
                            tmp.append((n.strip(), aid.strip()))
                pairs = tmp
            except (OSError, subprocess.SubprocessError):
                pairs = ()
            if not pairs:      # 没读成：不能当成一个都没装
                self._uwp_retry = time.monotonic() + self.ttl
                return
        with self._lock:
            self._uwp_pairs = list(pairs)
            self._entries = self._scanned + self._uwp_entries()
            self._uwp_loaded = True

    def _uwp_entries(self) -> List[Tuple[str, ResolvedApp]]:
        return [(norm_key(name), ResolvedApp("uwp", f"shell:AppsFolder\\{aid}", name)) for name, aid in self._uwp_pairs
                if norm_key(name) and not re.match(r"(?:uninstall|卸载)", name.strip(), re.I)]

    def warm(self) -> None:
        """启动时先把装了哪些软件读好，第一次说“打开 XX”就不用等。商店应用那份慢，在后台接着读。"""
        self._ready()
        self._store()

    def installed(self, names: Sequence[str]) -> Optional[ResolvedApp]:
        """这几个叫法里，电脑上真装了的那个软件；名字得对得上（“哔哩哔哩直播姬”不算“哔哩哔哩”）。"""
        self.warm()
        keys = [norm_key(n) for n in names if norm_key(n)]
        tail = re.compile(r"(?:电脑版|桌面版|桌面端|客户端|官方版|pc版?|desktop|app|v?\d[\d.]*)*", re.I)
        for k in keys:
            hit = next((app for e, app in self._entries if e == k), None) \
                or next((app for e, app in self._entries if e.startswith(k) and len(k) >= 2 and tail.fullmatch(e[len(k):])), None)
            if hit is not None:
                return hit
        return None

    # -- macOS 扫描
    def _mac_roots(self) -> List[Path]:
        if self._roots is not None:
            return self._roots
        return [p for p in (Path("/Applications"), Path.home() / "Applications", Path("/System/Applications"), Path("/System/Applications/Utilities"),
                            Path("/Applications/Utilities"), Path("/System/Cryptexes/App/System/Applications"), Path("/System/Library/CoreServices")) if p.is_dir()]

    @staticmethod
    def _shown_name(p: Path) -> str:
        """访达里显示的名字：“Calendar.app” 在中文系统里叫“日历”。"""
        try:
            from Foundation import NSFileManager
            return re.sub(r"\.app$", "", str(NSFileManager.defaultManager().displayNameAtPath_(str(p)) or ""))
        except Exception:  # noqa: BLE001 —— 不是 Mac，或没装 PyObjC
            return ""

    def _scan_macos(self) -> List[Tuple[str, ResolvedApp]]:
        out: List[Tuple[str, ResolvedApp]] = []
        for root in self._mac_roots():
            if not root.is_dir():
                continue
            for p in root.iterdir():
                if p.suffix.lower() == ".app":
                    names = (p.stem, _own_zh_name(str(p)), self._shown_name(p) if self._roots is None else "")
                    for k, n in {norm_key(n): n for n in reversed(names)}.items():
                        if k:
                            out.append((k, ResolvedApp("app_name", p.stem, n, True, str(p))))
        return out

    # -- Linux 扫描
    def _linux_roots(self) -> List[Path]:
        if self._roots is not None:
            return self._roots
        return [p for p in (Path("/usr/share/applications"), Path.home() / ".local/share/applications") if p.is_dir()]

    def _scan_linux(self) -> List[Tuple[str, ResolvedApp]]:
        out: List[Tuple[str, ResolvedApp]] = []
        for root in self._linux_roots():
            if not root.is_dir():
                continue
            for p in root.glob("*.desktop"):
                parsed = parse_desktop_file(p)
                if not parsed:
                    continue
                names, desktop_id, exec_cmd = parsed
                res = ResolvedApp("desktop_id", desktop_id, names[0]) if not exec_cmd else ResolvedApp("desktop_id", desktop_id, names[0])
                for nm in names:
                    k = norm_key(nm)
                    if k:
                        out.append((k, res))
        return out

    def goes_by(self, name: str, app: ResolvedApp) -> bool:
        """系统里就管这个软件叫这个名字：“日历”是 Calendar.app 显示出来的名字，光看 label 认不出。"""
        return any(k == norm_key(name) and a == app for k, a in self._entries)

    # -- 统一匹配
    def _match_exact(self, candidates: Sequence[str]) -> Optional[ResolvedApp]:
        cand_keys = [norm_key(c) for c in candidates if norm_key(c)]
        for ck in cand_keys:
            for ek, app in self._entries:
                if ek == ck:
                    return app
        return None

    def _match_fuzzy(self, candidates: Sequence[str]) -> Optional[ResolvedApp]:
        cand_keys = [norm_key(c) for c in candidates if norm_key(c)]
        # 2. 前缀匹配（较短名字优先，避免误中无关工具）
        for ck in cand_keys:
            if len(ck) < 2:
                continue
            hits = [(len(ek), app) for ek, app in self._entries if ek.startswith(ck) and (ck not in APP_ALIAS_TABLE or _same_app(ck, ek))]
            if hits:
                hits.sort(key=lambda t: t[0])
                return hits[0][1]
        # 3. 包含匹配
        for ck in cand_keys:
            if len(ck) < 2:
                continue
            hits = [(len(ek), app) for ek, app in self._entries if ck in ek and _whole_word(ck, app.label)
                    and (ck not in APP_ALIAS_TABLE or _same_app(ck, ek))]
            if hits:
                hits.sort(key=lambda t: t[0])
                return hits[0][1]
        return None

    def resolve(self, query: str, wait: bool = True) -> ResolvedApp:
        """把口语目标（网址 / 路径 / 应用中英文名）解析为可直接启动的 ResolvedApp。

        真要去打开时用 wait=True：哪儿都找不到，才等一等还没读完的名单。只是想知道“这是不是个软件”的一律 wait=False，用手头有的马上答。"""
        raw = (query or "").strip().strip("“”\"'「」")
        if not raw:
            return ResolvedApp("raw", "")
        if _URL_RE.match(raw):
            return ResolvedApp("url", raw, raw)
        domain = _normalize_spoken_domain(raw)
        if domain.lower() == "x.co":
            domain = "x.com"
        if _DOMAIN_RE.match(domain):
            return ResolvedApp("url", "https://" + domain, raw)
        from . import explorer as _exp
        at = _exp.place(raw, self.platform)
        if at:
            return ResolvedApp("url" if _URL_RE.match(at) else "path", at, raw)
        name, kind = sites.split(raw)
        site = sites.find(name)
        if site is not None:       # 先软件后网页；点名要网页就直接开网页
            names = [c for n in (name, *site.names) for c in candidate_names(n, self.platform)]
            app = None if kind == "web" else self.installed(names)
            if app is None and kind == "app" and wait:      # 点名要软件，手头没有：等商店应用那份名单
                self._store(True)
                app = self.installed(names)
            if app is not None:
                return app
            if kind != "app":
                return ResolvedApp("url", site.home, raw)
        if kind == "app":
            raw = name
        key = norm_key(raw)
        if key in SITE_ALIASES:
            return ResolvedApp("url", SITE_ALIASES[key], raw)
        # 显式存在的本地文件路径或常见用户文件夹别名（下载/桌面/文档/图片/XX文件夹）
        if re.fullmatch(r"[A-Za-z]:", raw):
            raw += "\\"   # “D:” 会打开程序当前所在的目录，不是盘根目录
        if os.path.exists(raw):
            return ResolvedApp("path", raw, raw)
        if key in _exp.FOLDER_ALIASES or raw.endswith(("文件夹", "目录")):
            folder = _exp.resolve_folder_path(raw)
            if folder is not None:
                return ResolvedApp("path", str(folder), folder.name or raw)

        cands = candidate_names(raw, self.platform)
        for c in cands:
            if _URL_RE.match(c):
                return ResolvedApp("url", c, raw)

        scan = self._ready()

        # 1. 本地索引精确匹配优先
        hit = self._match_exact(cands)
        if hit is not None and not (wait and scan is not None and hit.kind == "path" and not os.path.exists(hit.target)):      # 旧名单上的，可能已经卸了、搬了
            return hit

        # 2. PATH 精确命中可执行文件（code / wt / notepad / chrome / firefox / ...）
        for c in cands:
            if key in APP_ALIAS_TABLE and c == raw and len(cands) > 1:
                continue          # “打开PS”是 Photoshop，不是 Git 自带的那个 ps.exe
            found = self._which(c)
            if found:
                return ResolvedApp("command", found, c)

        # 3. 把 Windows 商店应用也算上，再试精确匹配（避免“微信”被前缀误匹配到“微信开发者工具”）
        self._store(wait)
        if wait and scan is not None:      # 刚装的软件，旧名单上没有
            scan.join(STORE_WAIT_S)
        hit = self._match_exact(cands)
        if hit is not None:
            return hit

        # 4. 前缀 / 包含模糊匹配兜底
        hit = self._match_fuzzy(cands)
        if hit is not None:
            return hit

        # 找不到索引条目时：macOS 传首个别名给 `open -a`，其他平台传首个别名兜底
        fallback = cands[0] if cands else raw
        if self.platform == "darwin":
            return ResolvedApp("app_name", fallback, raw)
        return ResolvedApp("raw", fallback, raw)


_DEFAULT_INDEX: Optional[AppIndex] = None


def default_index() -> AppIndex:
    global _DEFAULT_INDEX
    if _DEFAULT_INDEX is None:
        _DEFAULT_INDEX = AppIndex()
    return _DEFAULT_INDEX
