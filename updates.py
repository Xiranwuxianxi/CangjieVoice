"""检查新版本、下载、换上。只认 GitHub 上正式发布的版本（Release）：提交代码、草稿、预发布都不算。

从哪个仓库更新写在安装包里的 release.json（GitHub 自动打包时填上），自己在本机打的包没有这个文件，就不会去更新。
下载好了不会自己重启打断人：告诉用户一声，点了才换。换之前核对 GitHub 给的 SHA-256、签名、软件标识和版本号，有一样不对就不换。
"""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import first_run
import where

ASSET = "CangjieVoice-macOS-arm64.dmg"
EVERY_S = 6 * 3600.0
MAX_BYTES = 600 << 20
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


def _open(url: str, timeout: float = 20):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CangjieVoice", "Accept": "application/vnd.github+json"}), timeout=timeout)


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
            return {"version": str(d["tag_name"]).lstrip("v"), "url": url, "size": int(a["size"]), "sha": sha.group(1), "notes": str(d.get("body") or "")[:4000]}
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


class Updater:
    def __init__(self, emit: Callable[..., Any] = lambda *a, **k: None, folder: Path = where.DATA, opener: Callable = _open, me: Optional[Dict[str, str]] = None):
        self.emit, self.folder, self.opener = emit, folder / "update", opener
        self.me = me or installed()
        self.lock, self.busy = threading.Lock(), False
        self.found: Optional[Dict[str, Any]] = None
        self.got, self.ready, self.error, self.checked_at = 0, False, "", 0.0

    @property
    def can(self) -> bool:
        return bool(self.me["repo"] and number(self.me["version"]) and first_run.app_path())

    def status(self) -> Dict[str, Any]:
        f = self.found or {}
        return {"version": self.me["version"], "repo": self.me["repo"], "can": self.can, "busy": self.busy, "error": self.error, "checked": self.checked_at > 0,
                "new": f.get("version", ""), "notes": f.get("notes", ""), "size": f.get("size", 0), "got": self.got, "ready": self.ready}

    def check(self) -> Dict[str, Any]:
        """看一眼有没有新版本，有就下载好。正在查就不重复查。"""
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
            elif not (self.ready and self.found and self.found["sha"] == f["sha"]):
                self.found, self.ready = f, False
                self._download(f)
                self.ready = True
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
        part, h, self.got = self.file().with_suffix(".part"), hashlib.sha256(), 0
        with self.opener(f["url"], 60) as r, open(part, "wb") as out:
            while chunk := r.read(1 << 18):
                self.got += len(chunk)
                if self.got > f["size"]:
                    break
                h.update(chunk)
                out.write(chunk)
        if self.got != f["size"] or h.hexdigest() != f["sha"]:
            part.unlink(missing_ok=True)
            raise ValueError("下载的安装包不完整，过会儿再试")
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
        app, shell = first_run.app_path(), os.getppid()
        if not (self.ready and self.found and app and shell > 1):
            return {"ok": False, "error": "还没有下载好的新版本"}
        if self._sha(self.file()) != self.found["sha"]:
            self.ready = False
            return {"ok": False, "error": "下载的安装包被改过，请重新检查更新"}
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

    def watch(self) -> None:
        """打开半分钟后看一次，以后每六小时看一次。"""
        if not self.can:
            return
        time.sleep(30)
        while True:
            self.check()
            time.sleep(EVERY_S)
