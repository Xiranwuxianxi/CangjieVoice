"""检查新版本、下载、换上。只认 GitHub 上正式发布的版本（Release）：提交代码、草稿、预发布都不算。

从哪个仓库更新写在安装包里的 release.json（GitHub 自动打包时填上），自己在本机打的包没有这个文件，就不会去更新。
怎么更新由设置里的 update_mode 定：
  ask   下载好提醒一声，点了才换（默认）
  auto  下载好后，等十分钟没人用再自己换；换不成就改为提醒，同一个版本不反复试
  off   不自动检查，只在用户点“检查更新”时看
有没有新版本、它的 SHA-256 是多少，只听 GitHub 自己的；安装包可以从镜像下（mirrors.py）。
换之前核对 GitHub 给的 SHA-256（macOS 还有签名、软件标识和版本号），有一样不对就不换。
三个系统换法不同：macOS 换掉 .app；Windows 静默跑安装程序；Linux 用 apt 装 .deb，要用户输开机密码，所以不能自己装。
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import first_run
import mirrors
import where

ASSETS = {"darwin": "CangjieVoice-macOS-arm64.dmg", "win32": "CangjieVoice-Windows-x64-setup.exe", "linux": "CangjieVoice-Linux-x64.deb"}
ASSET = ASSETS.get(sys.platform, "")
EVERY_S, QUIET_S = 6 * 3600.0, 600.0
MAX_BYTES = 600 << 20
_GUIDE = re.compile(r"<!-- install -->.*?<!-- /install -->", re.S)      # 发布页上“下载哪一个”那一段：已经装着的人不用看
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


def number(tag: str) -> Optional[tuple]:
    """v1.2.3 → (1, 2, 3)。认不出来的（带 beta 之类）返回 None，不更新。"""
    m = re.fullmatch(r"v?(\d{1,5})\.(\d{1,5})(?:\.(\d{1,5}))?", str(tag or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def installed(root: Path = where.ROOT) -> Dict[str, str]:
    try:
        d = json.loads((root / "release.json").read_text("utf-8"))
        return {"version": str(d.get("version") or ""), "repo": str(d["repo"]) if _REPO.fullmatch(str(d.get("repo") or "")) else ""}
    except (OSError, ValueError, AttributeError):
        return {"version": "", "repo": ""}


def _open(url: str, timeout: float = 20, have: int = 0):
    more = {"Range": f"bytes={have}-"} if have else {}
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CangjieVoice", "Accept": "application/vnd.github+json", **more}), timeout=timeout)


def latest(repo: str, opener: Callable = _open) -> Optional[Dict[str, Any]]:
    """最新的正式版本。还没发布过、安装包还没传好、没有校验值，都当没有。"""
    try:
        with opener(f"https://api.github.com/repos/{repo}/releases/latest") as r:
            d = json.loads(r.read(4 << 20))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if d.get("draft") or d.get("prerelease") or number(d.get("tag_name")) is None:
        return None
    for a in d.get("assets") or []:
        url, sha = str(a.get("browser_download_url") or ""), re.fullmatch(r"sha256:([0-9a-f]{64})", str(a.get("digest") or ""))
        if a.get("name") == ASSET and sha and url.startswith(f"https://github.com/{repo}/releases/download/") and 0 < int(a.get("size") or 0) <= MAX_BYTES:
            return {"version": str(d["tag_name"]).lstrip("v"), "url": url, "size": int(a["size"]), "sha": sha.group(1), "notes": _GUIDE.sub("", str(d.get("body") or "")).strip()[:4000]}
    return None


def _run(*args: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def check_app(new: Path, version: str, old: Optional[Path] = None) -> str:
    """新的这一份能不能换上去。没问题返回空串。"""
    try:
        info = plistlib.loads((new / "Contents" / "Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return "安装包不完整"
    if info.get("CFBundleIdentifier") != first_run.APP_ID or number(info.get("CFBundleShortVersionString")) != number(version):
        return "安装包里不是这个版本"
    if _run("/usr/bin/codesign", "--verify", "--deep", "--strict", str(new)).returncode:
        return "安装包的签名不对"
    if old is not None:      # 现在这份有固定签名的话，新的必须是同一个人签的
        m = re.search(r"designated => (.+)", _run("/usr/bin/codesign", "-d", "-r-", str(old)).stdout)
        if m and "cdhash" not in m.group(1) and _run("/usr/bin/codesign", "--verify", f"-R={m.group(1)}", str(new)).returncode:
            return "新版本不是同一个人签的"
    return ""


# 等旧的退干净 → 旧的挪开 → 新的放上 → 打开；放不上就把旧的放回来
SWAP = """sleep 0.4; kill -TERM "$1" "-$2" 2>/dev/null
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do kill -0 "$1" 2>/dev/null || kill -0 -- "-$2" 2>/dev/null || break; sleep 0.4; done
if /bin/mv "$3" "$5"; then
  if /bin/mv "$4" "$3"; then /bin/rm -rf "$5"; else /bin/mv "$5" "$3"; fi
fi
exec /usr/bin/open "$3"
"""


def place() -> Optional[Path]:
    """装在哪儿；从源码跑的没有，也就不更新。"""
    return first_run.app_path() if sys.platform == "darwin" else where.ROOT.parent if first_run.installed() else None


# apt 会先让旧的退出（包里的 prerm），装好再打开；没装成就什么都不动，旧的接着用
APT = """pkexec env DEBIAN_FRONTEND=noninteractive apt-get install -y "$1" </dev/null || exit $?
exec /usr/bin/cangjievoice
"""


class Updater:
    def __init__(self, emit: Callable[..., Any] = lambda *a, **k: None, folder: Path = where.DATA, opener: Callable = _open, me: Optional[Dict[str, str]] = None,
                 mode: Callable[[], str] = lambda: "ask", quiet_for: Callable[[], float] = lambda: 0.0,
                 pick: Callable[[], str] = lambda: "auto"):
        self.emit, self.folder, self.opener, self.mode, self.quiet_for = emit, folder / "update", opener, mode, quiet_for
        self.route = mirrors.Route(pick, lambda url, timeout, have=0: self.opener(url, timeout, have) if have else self.opener(url, timeout))
        self._auto_ok: Optional[bool] = None
        self.me = me or installed()
        self.lock, self.busy = threading.Lock(), False
        self.found: Optional[Dict[str, Any]] = None
        self.got, self.ready, self.error, self.checked_at, self.looked_at = 0, False, "", 0.0, 0.0

    @property
    def can(self) -> bool:
        return bool(self.me["repo"] and number(self.me["version"]) and place())

    def status(self) -> Dict[str, Any]:
        f = self.found or {}
        return {"mode": self.mode(), "auto_ok": self.auto_ok, "why": self.why_ask, "version": self.me["version"], "repo": self.me["repo"], "can": self.can, "busy": self.busy, "error": self.error, "checked": self.checked_at > 0,
                "new": f.get("version", ""), "notes": f.get("notes", ""), "size": f.get("size", 0), "got": self.got, "ready": self.ready}

    @property
    def auto_ok(self) -> bool:
        """这台电脑上能不能不问人就换。"""
        if self._auto_ok is None:
            self._auto_ok = self.can and (sys.platform == "win32" or sys.platform == "darwin" and self._signed())
        return self._auto_ok

    @property
    def why_ask(self) -> str:
        if not self.can or self.auto_ok:
            return ""
        return "这一份没有固定签名，更新后麦克风等权限要重新允许，所以仍会先问你。" if sys.platform == "darwin" else "Linux 上安装要输开机密码，所以仍会先问你。"

    @staticmethod
    def _signed() -> bool:
        """有固定签名的，更新后系统还认得它，权限不会丢。"""
        try:
            m = re.search(r"designated => (.+)", _run("/usr/bin/codesign", "-d", "-r-", str(place())).stdout)
            return bool(m and "cdhash" not in m.group(1))
        except (OSError, subprocess.SubprocessError):
            return False

    def _tried(self) -> str:
        try:
            return (self.folder / "tried").read_text("utf-8")
        except OSError:
            return ""

    def will_do_it(self) -> bool:
        """这个版本是不是由它自己换上。自己试过一次没成的，不再试，改为提醒。"""
        return bool(self.mode() == "auto" and self.auto_ok and self.found and self._tried() != self.found["version"])

    def check(self, tell: bool = True) -> Dict[str, Any]:
        """看一眼有没有新版本，有就下载好。正在查就不重复查。tell=False：用户正看着更新页，不用再提醒。"""
        if not self.can:
            return self.status()
        with self.lock:
            if self.busy:
                return self.status()
            self.busy, self.error = True, ""
        try:
            f = latest(self.me["repo"], self.opener)
            self.checked_at = time.time()
            if f is None or number(f["version"]) <= number(self.me["version"]):
                self.found, self.ready = None, False
                shutil.rmtree(self.folder, ignore_errors=True)      # 上次更新留下的安装包
            elif not (self.ready and self.found and self.found["sha"] == f["sha"]):
                self.found, self.ready = f, False
                self._download(f)
                self.ready = True
                if tell and not self.will_do_it():
                    self.emit("update", version=f["version"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"检查更新没成功：{e!r}", flush=True)
            self.error = "没连上 GitHub，过会儿再试" if not isinstance(e, ValueError) else str(e)
        finally:
            self.busy = False
        return self.status()

    def file(self) -> Path:
        return self.folder / ASSET

    def _download(self, f: Dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        if self.file().is_file() and self._sha(self.file()) == f["sha"]:
            self.got = f["size"]
            return
        part, self.got = self.file().with_suffix(".part"), 0
        part.unlink(missing_ok=True)      # 上回可能是另一个版本的
        self.route.fresh()
        try:
            self.route.pull(f["url"], part, f["size"], f["sha"], lambda have: setattr(self, "got", have))
        except mirrors.WrongFile as e:
            part.unlink(missing_ok=True)
            raise ValueError("下载的安装包不完整，过会儿再试") from e
        part.replace(self.file())

    @staticmethod
    def _sha(p: Path) -> str:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        return h.hexdigest()

    def install(self) -> Dict[str, Any]:
        """换上下载好的版本，再重新打开。换不了就把安装包打开，让用户自己拖。"""
        app, shell = place(), os.getppid()
        if not (self.ready and self.found and app and (shell > 1 or sys.platform != "darwin")):
            return {"ok": False, "error": "还没有下载好的新版本"}
        if self._sha(self.file()) != self.found["sha"]:
            self.ready = False
            return {"ok": False, "error": "下载的安装包被改过，请重新检查更新"}
        if sys.platform != "darwin":
            return self._windows() if sys.platform == "win32" else self._linux()
        staged, old, mount = app.with_name(".CangjieVoice-new.app"), app.with_name(".CangjieVoice-old.app"), Path(tempfile.mkdtemp(prefix="cangjie-"))
        try:
            if _run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", str(mount), str(self.file())).returncode:
                return {"ok": False, "error": "安装包打不开"}
            try:
                for p in (staged, old):      # 只会是上次没换完留下的
                    shutil.rmtree(p, ignore_errors=True)
                if _run("/usr/bin/ditto", str(mount / "CangjieVoice.app"), str(staged)).returncode:
                    raise OSError("copy")
            finally:
                _run("/usr/bin/hdiutil", "detach", str(mount), "-force")
            bad = check_app(staged, self.found["version"], app)
            if bad:
                shutil.rmtree(staged, ignore_errors=True)
                return {"ok": False, "error": bad + "，没有换"}
            subprocess.Popen(["/bin/sh", "-c", SWAP, "sh", str(shell), str(os.getpgrp()), str(app), str(staged), str(old)], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True}
        except (OSError, subprocess.SubprocessError):
            shutil.rmtree(staged, ignore_errors=True)
            _run("/usr/bin/open", str(self.file()))
            return {"ok": False, "error": "换不上去，已经把安装包打开了，把图标拖到“应用程序”就行"}
        finally:
            try:
                mount.rmdir()
            except OSError:
                pass

    def _windows(self) -> Dict[str, Any]:
        """静默跑安装程序，它会关掉旧的、换好、再打开。中间隔一层 cmd：它退了，安装程序就不算我们的子进程，不会被一起关掉。"""
        try:
            subprocess.Popen(f'cmd.exe /d /c start "" "{self.file()}" /S /RELAUNCH', creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=str(self.folder),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True}
        except OSError:
            return {"ok": False, "error": f"安装程序打不开。可以自己双击：{self.file()}"}

    def _linux(self) -> Dict[str, Any]:
        """系统会弹窗要开机密码。装成了我们会被关掉、换成新的；能等到结果就是没装成。"""
        by_hand = f"可以在终端里自己装：sudo apt install '{self.file()}'"
        try:
            got = _run("dpkg-deb", "-f", str(self.file()), "Package", "Version").stdout
            if "Package: cangjievoice\n" not in got or number(got.rsplit("Version:", 1)[-1]) != number(self.found["version"]):
                return {"ok": False, "error": "安装包里不是这个版本，没有换"}
            if not shutil.which("pkexec"):
                return {"ok": False, "error": by_hand}
            code = subprocess.Popen(["/bin/sh", "-c", APT, "sh", str(self.file())], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).wait(900)
            return {"ok": False, "error": "没有输密码，这次没更新" if code == 126 else f"没装上。{by_hand}"}
        except (OSError, subprocess.SubprocessError):
            return {"ok": False, "error": f"没装上。{by_hand}"}

    def tick(self, now: float) -> None:
        """每分钟看一眼：该查就查；选了自动更新、又没人在用，就换上。"""
        if self.mode() == "off":
            return
        if now - self.looked_at >= EVERY_S:
            self.looked_at = now
            self.check()
        if self.ready and self.will_do_it() and self.quiet_for() >= QUIET_S:
            version = self.found["version"]
            print(f"没人在用，自动更新到 {version}", flush=True)
            (self.folder / "tried").write_text(version, "utf-8")
            r = self.install()
            if not r["ok"]:
                print(f"自动更新没成：{r['error']}", flush=True)
                self.emit("update", version=version)

    def watch(self) -> None:
        """打开半分钟后看一次，以后每六小时看一次。"""
        if not self.can:
            return
        time.sleep(30)
        while True:
            try:
                self.tick(time.time())
            except Exception as e:  # noqa: BLE001  出点错不能从此不再检查
                print(f"检查更新出错：{e!r}", flush=True)
            time.sleep(60)
