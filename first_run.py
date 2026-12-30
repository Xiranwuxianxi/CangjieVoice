"""第一次用：下载语音模型、要系统权限、接一个模型。三件事都做完了就不再出现。

页面是 app/ui/welcome.html，接口是 /api/setup。模型没下好时语音服务还起不来，由这里的小服务先顶着同一个端口。
语音模型不随安装包分发，一打开就自己下：先用 sherpa-onnx 官方发布页，不行自己换镜像（mirrors.py）；AV_MODEL_BASE 可以换成别的地址。
"""
from __future__ import annotations

import base64
import collections
import errno
import functools
import hashlib
import http.client
import json
import math
import os
import random
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import webbrowser
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import mirrors
import quota
import settings_store
import where

OFFICIAL = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
BASE = (os.environ.get("AV_MODEL_BASE") or OFFICIAL).rstrip("/")
XASR = "sherpa-onnx-x-asr-zipformer-transducer-zh-en-punct-int8-2026-06-03"
# (发布页路径, 解开后的名字, 有了这个文件才算下好, 字节数, 发布页给的 SHA-256)
NEEDED = (
    ("asr-models/silero_vad.onnx", "silero_vad.onnx", "silero_vad.onnx", 643854,
     "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"),
    (f"asr-models/{XASR}.tar.bz2", XASR, f"{XASR}/tokens.txt", 136396739,
     "5d02c36d7b44e886b7c8f0d8e051f8713acab96c264bb6ef9e718be39a6a2224"),
    ("tts-models/matcha-icefall-zh-en.tar.bz2", "matcha-icefall-zh-en", "matcha-icefall-zh-en/model-steps-3.onnx", 79033838,
     "271b804af570400d3bcdcb53bf6e53cc9f75180ee763b9f13eb5eaf2b0d086ef"),
    ("vocoder-models/vocos-16khz-univ.onnx", "vocos-16khz-univ.onnx", "vocos-16khz-univ.onnx", 53882848,
     "b599142a1fb8ff03de3e84ac35ff537c619e56f4267a6fe894851a42844acf9e"),
)


RETRY_S = (5.0, 15.0, 30.0, 60.0)      # 一圈都没下成，隔多久自己再来一圈
SAY_S = 60.0      # 一直没进展这么久，才在引导页上说一声


def trouble(e: BaseException) -> str:
    """下不下来时说人话：是没网、网站连不上、磁盘满了，还是写不进去。"""
    e = getattr(e, "reason", None) if isinstance(getattr(e, "reason", None), OSError) else e
    if getattr(e, "errno", None) == errno.ENOSPC or getattr(e, "winerror", None) == 112:
        return "磁盘满了。腾出 1 GB，它会自己接着下。"
    if isinstance(e, PermissionError):
        return "文件存不进去，可能是杀毒软件拦了一下。看看它有没有弹出提示，允许 CangjieVoice 就行。"
    if isinstance(e, mirrors.WrongFile):
        return "下来的文件核对不上，没有用。它会自己接着试。"
    if isinstance(e, ssl.SSLCertVerificationError):
        return "对方网站的证书不对，没有下。看看电脑的日期对不对；它会自己接着试。"
    if isinstance(e, socket.gaierror):
        return "没连上网。网好了，它会自己接着下。"
    return "几个下载地址现在都连不上，它会自己接着试。"


class Models:
    """缺哪个下哪个。先下到临时文件，下完、解开了才放到位；断了接着下，没下成过一分钟自己再试。"""

    WAITS: tuple = ()      # 隔多久再试，空着就照 RETRY_S

    def __init__(self, folder: Optional[Path] = None, pick: Callable[[], str] = lambda: "auto"):
        self.folder = Path(folder or where.MODELS)
        self.got = self.total = 0
        self.name = self._why = ""
        self._stuck = 0.0      # 从什么时候起一点没进展
        self.busy = False
        self._have: Dict[str, int] = {}
        self._pace: collections.deque = collections.deque(maxlen=60)      # (什么时候, 那时下了多少)，算还要多久
        self._lock, self._poke, self._waiting = threading.Lock(), threading.Event(), False
        self.route = mirrors.Route(pick, only=BASE != OFFICIAL)

    @property
    def error(self) -> str:
        """要不要说一声。磁盘满了、写不进去得他来办，马上说；连不上的先自己换着地址试，一直不行才说。"""
        mine = self._why.startswith(("磁盘", "文件存不进去"))
        return self._why if self._why and (mine or time.monotonic() - self._stuck >= SAY_S) else ""

    def _failed(self, e: BaseException) -> None:
        self._stuck = self._stuck or time.monotonic()
        self._why = trouble(e)

    def missing(self) -> List[tuple]:
        return [n for n in NEEDED if not (self.folder / n[2]).is_file()]

    def ready(self) -> bool:
        # 有人自己装了别的识别 / 合成模型（SenseVoice、kokoro……）也算齐，照原来的规矩选
        if not (self.folder / "silero_vad.onnx").is_file():
            return False
        have = {p.name for p in self.folder.iterdir()}
        asr = XASR in have and not any(n[1] == XASR for n in self.missing()) or any("sense-voice" in n or "whisper" in n for n in have) or bool(self.older())
        tts = not any("matcha-icefall-zh-en" in n[1] or "vocos-16" in n[1] for n in self.missing()) or any("kokoro" in n or "zh-baker" in n for n in have)
        return asr and tts

    def older(self) -> List[Path]:
        """上一版软件用的识别模型还在：先用着它，新的在后面悄悄下。"""
        return [p for p in self.folder.glob("sherpa-onnx-x-asr-*") if p.name != XASR and (p / "tokens.txt").is_file() and len(list(p.glob("*.onnx"))) >= 3] if self.folder.is_dir() else []

    def left(self) -> Optional[int]:
        """照最近半分钟的快慢，大约还要几秒；还看不出来就是 None。"""
        now, pace = time.monotonic(), [p for p in list(self._pace) if time.monotonic() - p[0] < 30]
        if len(pace) < 2 or now - pace[0][0] < 3 or self.got <= pace[0][1]:
            return None
        return round((self.total - self.got) * (now - pace[0][0]) / (self.got - pace[0][1]))

    def status(self) -> Dict[str, Any]:
        return {"ready": self.ready(), "busy": self.busy, "got": self.got, "total": self.total, "name": self.name, "error": self.error,
                "left": self.left(), "unpacking": self.busy and 0 < self.total <= self.got, "folder": str(self.folder), "files": [n[0].split("/")[-1] for n in self.missing()]}

    def start(self) -> None:
        with self._lock:
            if self.busy:
                return
            self.busy = True
            if self._waiting:      # 正等着自己再试：不等了
                return self._poke.set()
            self._waiting = True
        threading.Thread(target=self._keep, name="models", daemon=True).start()

    def _keep(self) -> None:
        n = 0
        while True:
            had = self.got
            self._run()
            if not self._why:
                self._waiting = False
                return
            n = 0 if self.got > had else n + 1
            waits = self.WAITS or RETRY_S
            self._poke.wait(waits[min(n, len(waits) - 1)])
            self._poke.clear()
            self.busy = True      # 上次为什么没成先留着，真下起来了再收掉

    def _count(self, name: str, have: int) -> None:
        if have > self._have.get(name, 0):
            self._why, self._stuck = "", 0.0
        self._have[name] = have
        self.got = sum(self._have.values())
        if not self._pace or time.monotonic() - self._pace[-1][0] >= 0.5:
            self._pace.append((time.monotonic(), self.got))

    def _run(self) -> None:
        self.busy = True
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            todo = self.missing()
            for path, *_ in todo:      # 他自己拷进来的压缩包：认下来，核对过才用
                mine, part = self.folder / Path(path).name, self.folder / (Path(path).name + ".part")
                if mine.is_file():
                    mine.replace(part)
            self.total, self._have = sum(n[3] for n in todo), {}
            self._pace.clear()
            for path, name, _mark, want, _sha in todo:
                part = self.folder / (Path(path).name + ".part")
                self._count(name, min(want, part.stat().st_size) if part.is_file() else 0)
            if shutil.disk_usage(self.folder).free < (self.total - self.got) + self.total * 1.5 + 200e6:
                raise OSError(errno.ENOSPC, "磁盘空间不够")
            if todo:
                self.route.begin(f"{BASE}/{todo[0][0]}", todo[0][3])
            with ThreadPoolExecutor(3) as pool:
                for job in [pool.submit(self._fetch, *n) for n in todo]:
                    job.result()
            self._why, self._stuck = "", 0.0
        except Exception as e:  # noqa: BLE001
            self._failed(e)
            print(f"下载模型出错：{e!r}", flush=True)
        finally:
            self.busy = False

    def _fetch(self, path: str, name: str, _mark: str, want: int, sha: str) -> None:
        part = self.folder / (Path(path).name + ".part")
        self.route.pull(f"{BASE}/{path}", part, want, sha, lambda have: self._count(name, have))
        if path.endswith(".tar.bz2"):
            tmp = self.folder / (name + ".new")
            shutil.rmtree(tmp, ignore_errors=True)
            with tarfile.open(part, "r:bz2") as t:
                t.extractall(tmp, filter="data")
            shutil.rmtree(self.folder / name, ignore_errors=True)
            (tmp / name).rename(self.folder / name)
            shutil.rmtree(tmp, ignore_errors=True)
            part.unlink()
        else:
            part.replace(self.folder / name)


# Linux 没有自带的文字识别，认屏幕上的字要用这几个（百度 PaddlePaddle 官方放的，Apache 2.0）。(仓库/放到哪, 名字, 名字, 字节数, SHA-256)
SCREEN = (
    ("PP-OCRv6_tiny_det_onnx/ppocrv6-tiny-det.onnx", "ppocrv6-tiny-det.onnx", "ppocrv6-tiny-det.onnx", 1780590, "193bab7a04fca699a6c82e6abb5b81bdb28177f0abd4062552b04908dafb19f8"),
    ("PP-OCRv6_tiny_rec_onnx/ppocrv6-tiny-rec.yml", "ppocrv6-tiny-rec.yml", "ppocrv6-tiny-rec.yml", 55571, "66170210bad538e83fff3c4a3867e547d6bf20b50d64b20347c4b913f3034ea1"),
    ("PP-OCRv6_tiny_rec_onnx/ppocrv6-tiny-rec.onnx", "ppocrv6-tiny-rec.onnx", "ppocrv6-tiny-rec.onnx", 4462639, "9ef676d6ed3c88256a2d92c640c44f25b0c40947e111b14b8be8f594091563e6"),
)
_FIXED = {"PP-OCRv6_tiny_det_onnx": "2ba1506c0380b8f0b03dd142459aac66d4421f6c", "PP-OCRv6_tiny_rec_onnx": "2612ab37152ae0a677521bae4e1e3d4fb4cf7c30"}      # 钉死在这一次提交


def _in_repo(url: str) -> tuple:
    repo, name = url.split("/")[-2:]
    return repo, "inference" + Path(name).suffix


# 两处都是 PaddlePaddle 官方的，文件一模一样：先找 Hugging Face，国内连不上就换魔搭
SCREEN_AT = {
    "github": lambda url: "https://huggingface.co/PaddlePaddle/{0}/resolve/{2}/{1}".format(*_in_repo(url), _FIXED[_in_repo(url)[0]]),
    "mirror1": lambda url: "https://www.modelscope.cn/models/PaddlePaddle/{0}/resolve/master/{1}".format(*_in_repo(url)),
}


class ScreenWords(Models):
    """认屏幕上的字的模型：只有 Linux 要。没有它也能用，所以等语音好了再悄悄下，下不下来都不说。"""

    WAIT_S = 45.0      # 刚打开那一阵留给语音
    WAITS = (60.0, 300.0, 1800.0)      # 不急，别老去连

    def __init__(self, folder: Optional[Path] = None, pick: Callable[[], str] = lambda: "auto"):
        super().__init__(folder, pick)
        self.route = mirrors.Route(pick, only=BASE != OFFICIAL, places=SCREEN_AT)

    def missing(self) -> List[tuple]:
        return [n for n in SCREEN if not (self.folder / n[2]).is_file()]

    def ready(self) -> bool:
        return not self.missing()

    @classmethod
    def quietly(cls, pick: Callable[[], str]) -> Optional["ScreenWords"]:
        me = cls(pick=pick) if sys.platform.startswith("linux") else None
        if me is None or me.ready():
            return None
        later = threading.Timer(cls.WAIT_S, me.start)
        later.daemon = True
        later.start()
        return me


# ---------------------------------------------------------------- 系统权限（只有 macOS 要）

APP_ID = "local.agentvoice.desktop"
_ASK_FRESH = """import ctypes
f = lambda lib, name: getattr(ctypes.CDLL('/System/Library/Frameworks/%s.framework/%s' % (lib, lib)), name)
a, s = f('ApplicationServices', 'AXIsProcessTrusted'), f('CoreGraphics', 'CGPreflightScreenCaptureAccess')
a.restype = s.restype = ctypes.c_bool
v, o, p = ctypes.CDLL('/System/Library/Frameworks/AVFoundation.framework/AVFoundation'), ctypes.CDLL('/usr/lib/libobjc.A.dylib'), ctypes.c_void_p
o.objc_getClass.restype = o.sel_registerName.restype = p
m = ctypes.CFUNCTYPE(ctypes.c_long, p, p, p)(('objc_msgSend', o))(o.objc_getClass(b'AVCaptureDevice'), o.sel_registerName(b'authorizationStatusForMediaType:'), p.in_dll(v, 'AVMediaTypeAudio'))
print(int(a()), int(s()), int(m == 3))"""


def app_path() -> Optional[Path]:
    """打好包的 .app 在哪儿；从源码跑时没有。"""
    return next((p for p in Path(__file__).resolve().parents if p.suffix == ".app"), None) if sys.platform == "darwin" else None


def fresh() -> Dict[str, bool]:
    """另起一个小进程去问系统。已经在跑的进程会一直记着刚打开时的答案，用户后来开了开关它也不知道。"""
    try:
        a, s, m = subprocess.run([sys.executable, "-S", "-c", _ASK_FRESH], capture_output=True, text=True, timeout=5).stdout.split()
        return {"ax": a == "1", "screen": s == "1", "mic": m == "1"}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def forget_old(which: str) -> None:
    """更新过版本后，系统里留着的是旧版的开关：看着开着，其实不算数，再点也没用。把这个软件自己的那一条清掉，才能重新允许。"""
    service = {"ax": "Accessibility", "screen": "ScreenCapture"}.get(which)
    if service and app_path() is not None:
        subprocess.run(["/usr/bin/tccutil", "reset", service, APP_ID], check=False, timeout=10, capture_output=True)


def _going() -> Path:
    return where.DATA / "setup-going"


def going(on: bool) -> None:
    """引导做到一半的记号：开屏幕录制要退出再打开，回来得接着看到引导页，不能什么都不出来。"""
    if on and app_path() is None:
        return
    try:
        _going().touch() if on else _going().unlink(missing_ok=True)
    except OSError:
        pass


def restart() -> bool:
    """退出再打开，新开的权限才用得上。交给一个独立的小脚本做，自己退了它还在。"""
    app, shell = app_path(), os.getppid()
    if app is None or shell <= 1:
        return False
    script = ('sleep 0.4; kill -TERM "$1" "-$2" 2>/dev/null; for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$1" 2>/dev/null || kill -0 -- "-$2" 2>/dev/null || break; sleep 0.4; done; '
              'exec /usr/bin/open "$3"')
    subprocess.Popen(["/bin/sh", "-c", script, "sh", str(shell), str(os.getpgrp()), str(app)], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


_WANT_SCREEN = "import ctypes; ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics').CGRequestScreenCaptureAccess()"


def _ask_screen() -> None:
    """另起一个小进程去要。同一个进程要过一次，系统就不再理它：清掉旧开关以后再要，列表里还是没有这个软件，“重来一次”也是白点。"""
    subprocess.run([sys.executable, "-S", "-c", _WANT_SCREEN], check=False, timeout=10, capture_output=True)


def permissions(ask: str = "") -> Dict[str, bool]:
    """现在有哪些权限；ask 指定一个就请系统弹窗要。用户自己点允许。"""
    if sys.platform != "darwin":
        return {}
    out: Dict[str, bool] = {}
    try:
        from desktop.backends import macnative
        if ask == "screen":
            _ask_screen()
        out["ax"], out["screen"] = macnative.trusted(ask == "ax"), macnative.screen_allowed(False)
    except Exception as e:  # noqa: BLE001
        print(f"查权限失败：{e!r}", flush=True)
    out["mic"] = _mic(ask == "mic")
    return out


@functools.lru_cache(maxsize=1)
def _capture():
    """只载入一次：每载入一次要占 50 毫秒 CPU，引导开着时一秒要查好几回，收音会跟着卡。"""
    import objc
    ns: Dict[str, Any] = {}
    objc.loadBundle("AVFoundation", ns, "/System/Library/Frameworks/AVFoundation.framework")
    return ns["AVCaptureDevice"]


def _mic_state() -> int:
    """0 还没问过，2 不允许，3 允许；-1 查不出来。"""
    try:
        return int(_capture().authorizationStatusForMediaType_("soun"))
    except Exception as e:  # noqa: BLE001
        print(f"查麦克风权限失败：{e!r}", flush=True)
        return -1


def _no_mic() -> bool:
    """一个麦克风都没接（Mac mini 常见）：系统不会弹窗问，让他点“允许”是白等。"""
    try:
        return _mic_state() == 0 and _capture().defaultDeviceWithMediaType_("soun") is None
    except Exception:  # noqa: BLE001
        return False


_OPEN_MIC = "import sounddevice as sd, time\nwith sd.InputStream(samplerate=16000, channels=1): time.sleep(0.2)"


def _mic(ask: bool) -> bool:
    try:
        state = _mic_state()
        if ask and state == 0:            # 还没问过：打开一下麦克风，系统就会弹窗问
            try:
                import sounddevice as sd
                with sd.InputStream(samplerate=16000, channels=1):
                    time.sleep(0.2)
            except Exception:  # noqa: BLE001 开着以后才插上的麦克风，这个进程看不见：另起一个去开
                subprocess.run([sys.executable, "-c", _OPEN_MIC], check=False, timeout=20, capture_output=True)
        return state == 3
    except Exception as e:  # noqa: BLE001
        print(f"查麦克风权限失败：{e!r}", flush=True)
        return False


_mic_seen: list = [-1e9, ""]      # 上次什么时候查的、查出什么


def mic_problem() -> str:
    """Windows 和 Linux 上收不了音，多半是这两样：none 没接麦克风，off 系统里不许软件用。查不出来就是空串。"""
    if sys.platform == "darwin" or time.monotonic() - _mic_seen[0] < 4:      # 引导页一秒多来问一次
        return "" if sys.platform == "darwin" else _mic_seen[1]
    try:
        got = _mic_windows() if sys.platform == "win32" else _mic_linux()
    except Exception as e:  # noqa: BLE001
        print(f"查麦克风失败：{e!r}", flush=True)
        got = ""
    _mic_seen[:] = time.monotonic(), got
    return got


def _mic_windows() -> str:
    import ctypes
    import winreg
    if ctypes.windll.winmm.waveInGetNumDevs() == 0:
        return "none"
    spot = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, spot), (winreg.HKEY_CURRENT_USER, spot), (winreg.HKEY_CURRENT_USER, spot + r"\NonPackaged")):
        try:
            with winreg.OpenKey(root, key) as k:
                if winreg.QueryValueEx(k, "Value")[0] == "Deny":
                    return "off"
        except OSError:      # 没动过这个开关：没有这一条，就是允许
            pass
    return ""


def _mic_linux() -> str:
    if not shutil.which("pactl"):
        return ""
    r = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=3)
    return "none" if r.returncode == 0 and not [x for x in r.stdout.splitlines() if x.strip() and ".monitor" not in x] else ""


def hands_off() -> bool:
    """Linux 的 Wayland 桌面不许软件替人点击、打字；自己装好了 ydotool 的除外。"""
    if not sys.platform.startswith("linux") or shutil.which("ydotool"):
        return False
    from desktop.backends.linux import detect_session
    return detect_session() == "wayland"


PANES = {"mic": "Privacy_Microphone", "ax": "Privacy_Accessibility", "screen": "Privacy_ScreenCapture"}


def open_pane(which: str) -> None:
    if sys.platform == "darwin" and which in PANES:
        subprocess.run(["/usr/bin/open", f"x-apple.systempreferences:com.apple.preference.security?{PANES[which]}"], check=False, timeout=10)
    elif sys.platform == "win32" and which == "mic":
        os.startfile("ms-settings:privacy-microphone")


def misplaced() -> str:
    """Mac 上直接在安装窗口里、或者在“下载”里就打开了：disk / loose。这样开着不能更新，权限也留不住。"""
    app = app_path()
    if app is None:
        return ""
    at = app.as_posix()
    return "disk" if at.startswith("/Volumes/") else "loose" if "/AppTranslocation/" in at or app.parent == Path.home() / "Downloads" else ""


def show_folder(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(folder)
    else:
        subprocess.Popen(["/usr/bin/open" if sys.platform == "darwin" else "xdg-open", str(folder)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ask_for(which: str) -> Dict[str, bool]:
    """要一个权限：先清掉不算数的旧开关，再请系统弹窗，还没有就打开系统设置的那一页。"""
    if which in ("ax", "screen") and not permissions().get(which) and fresh().get(which) is False:
        forget_old(which)
    popup = which == "mic" and _mic_state() == 0      # 还没问过：系统自己会弹窗，这时别再开系统设置去挡着
    got = permissions(which)
    if not got.get(which) and not popup:
        open_pane(which)
    return got


ORDER = ("mic", "ax", "screen")
_linking: set = set()      # 正在接模型的那几次：这时重开，刚贴的密钥就白贴了


def _lack() -> tuple:
    """(还没开的, 开了但要重开一次才生效的)"""
    perm = permissions()
    off = [k for k in ORDER if perm.get(k) is False]
    now = fresh() if off else {}
    return [k for k in off if not now.get(k)], [k for k in off if now.get(k)]


def _mark(step: str) -> None:
    """在记号里写下走到哪一步：系统自己把软件退出再打开、模型下好后服务重来一遍，都能接着走。"""
    try:
        if step or _going().exists():
            _going().write_text(step, "utf-8")
    except OSError:
        pass


class Flow:
    """一口气开完三个权限：开好一个就把引导叫到前面，接着要下一个，都开了自己重开。
    由服务来盯：引导页被系统设置盖住时会慢下来，靠不住。窗口由悬浮窗那边（shell.rs）隔一会儿来问一次 window()。"""

    TICK, LEAVE = 1.2, 2.0      # 打上勾给人看多久；说了“要重开”再等多久

    def __init__(self, clock=time.monotonic, watch: bool = True):
        self.clock, self.watch = clock, watch
        self.on, self.step, self.at, self.due = False, "", 0.0, 0.0
        self.pin = ""                   # 没走一口气，只单独点了某一个“去允许”
        self.trying = False             # 引导页正带着他试：别让他刚打开的窗口把引导盖住
        self.looked = -1e9              # 引导页上次来问进度的时刻：它每一秒半问一次
        self.front = self.over = 0      # 该把引导叫到前面、该收起引导：各数到第几次了
        self._lock, self._watching = threading.RLock(), False

    def view(self) -> Dict[str, Any]:
        return {"on": self.on, "step": self.step if self.on else "", "since": round(self.clock() - self.at, 1) if self.on else 0}

    def start(self, kept: str = "") -> bool:
        """kept：重开之前就在等的那一步，已经要过了，不再弹一遍。"""
        if app_path() is None:
            return False
        with self._lock:
            if self.on and self.due == math.inf:      # 已经在重开了
                return True
            self.on, self.pin, self.due = True, "", 0.0
            self._next(kept)
            if self.on and self.watch and not self._watching:
                self._watching = True
                threading.Thread(target=self._run, name="setup-flow", daemon=True).start()
        return True

    def stop(self) -> None:
        self.on, self.pin, self.step = False, "", ""
        _mark("")

    def finish(self) -> None:
        """点了“开始用”：收起引导，换小窗出来。"""
        self.stop()
        self.trying = False
        going(False)
        self.over += 1

    def resume(self) -> None:
        try:
            step, old = _going().read_text("utf-8"), time.time() - _going().stat().st_mtime
        except (OSError, ValueError):
            return
        if step and old < 1800:
            self.start(step)

    def _next(self, kept: str = "") -> None:
        left, late = _lack()
        if not self.on:      # 问系统的工夫里点了“以后再说”
            return
        self.step, self.at = left[0] if left else "restart" if late else "", self.clock()
        if not self.step:
            return self.stop()
        _mark(self.step)
        if self.step == "restart":
            self.front += 1
            self.due = self.clock() + self.LEAVE
        elif self.step != kept:
            ask_for(self.step)

    def tick(self) -> None:
        if not self.on:
            return
        if not self.due:
            if self.step not in _lack()[0]:
                self.front += 1
                self.due = self.clock() + self.TICK
        elif self.clock() >= self.due:
            if self.step != "restart":
                self.due = 0.0
                self._next()
            elif not _linking:
                self.due = math.inf
                _mark("")      # 重开回来只开引导，不再接着要、更不会又重开一次
                if not restart():
                    self.stop()

    def _run(self) -> None:
        while True:
            time.sleep(0.6 if self.clock() - self.at < 120 else 3.0)      # 他走开了、关了引导：每查一次要另起一个小进程，慢点查
            with self._lock:
                if not self.on:
                    self._watching = False
                    return
                try:
                    self.tick()
                except Exception as e:  # noqa: BLE001 一次没查成，下次再查
                    print(f"盯权限出错：{e!r}", flush=True)

    def here(self) -> bool:
        """引导页正开着：话已经写在那上面了，小窗别再展开来挡着。"""
        return self.clock() - self.looked < 5

    def window(self, store, models: Optional[Models] = None) -> Dict[str, Any]:
        """引导窗口现在该怎么摆：要不要叫到前面、要不要一直在最上面，还差不差东西（差着，小窗就先不出来）。"""
        if self.pin and self.pin not in _lack()[0]:
            self.pin = ""
            self.front += 1
        return {"on": self.on, "front": self.front, "over": self.over, "top": bool(self.on or self.pin or self.trying),
                "left": not _done(store, models, permissions())}


FLOW = Flow()


# ---------------------------------------------------------------- 接模型：选一家、贴密钥，型号自己挑

_COLORS = {"红": (220, 30, 30), "绿": (30, 160, 60), "蓝": (30, 80, 220), "黄": (245, 210, 30), "紫": (140, 50, 180), "黑": (20, 20, 20)}
_NOT_FOR_THIS = re.compile(r"embed|tts|asr|audio|speech|realtime|live|rerank|whisper|dall|imagen|image|video|wan|sora|moderation|ocr|coder|math|search|transcribe|instruct-\d|aqa|learnlm|gemma|translat|character", re.I)
_LIKE = (r"vl.*flash|flash.*vl", r"gemini.*flash(?!.*lite)", r"gemini.*flash", r"gpt.*mini", r"haiku", r"omni.*flash|flash.*omni", r"vl.*(?:plus|turbo)", r"vl|vision", r"flash", r"mini|lite|turbo", r"plus|sonnet|gpt")


def candidates(models: List[str], preset: str = "") -> List[str]:
    """按“能看图、又快”的可能性排，最多试六个。"""
    ok = [m for m in models if not _NOT_FOR_THIS.search(m)]
    dated = lambda m: bool(re.search(r"\d{4}-?\d{2}-?\d{2}|-\d{4}$", m))      # noqa: E731 带日期的是旧快照，往后放
    rank = lambda m: (next((i for i, p in enumerate(_LIKE) if re.search(p, m, re.I)), 99), dated(m), [-float(x) for x in re.findall(r"\d+(?:\.\d+)?", m)[:1]])      # noqa: E731
    out = sorted(ok, key=rank)
    if preset:
        out = out[:2] + [preset] + out[2:]
    return list(dict.fromkeys(out))[:6]


def _png(w: int, h: int, rows: bytes) -> str:
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))      # noqa: E731
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b"")).decode("ascii")


def _picture() -> tuple:
    """四个不同颜色的大色块排一排：看不了图的瞎猜，三百六十次才蒙对一次。返回 (图, 四种颜色从左到右)。"""
    names = random.sample(list(_COLORS), 4)
    return _png(256, 64, (b"\0" + b"".join(bytes(_COLORS[n]) * 64 for n in names)) * 64), "".join(names)


def _targets() -> tuple:
    """一张像屏幕那么大的白图，四个角附近各有一个小方块：看它指不指得准。返回 (图, 颜色, 横, 纵)，横纵是 0-1000。"""
    w, h, side = 1440, 900, 30
    px = bytearray(b"\xf4" * (w * h * 3))
    at = {}
    for name, (cx, cy) in zip(random.sample(list(_COLORS), 4), ((.25, .25), (.75, .25), (.25, .75), (.75, .75))):
        x, y = int(w * (cx + random.uniform(-.15, .15))), int(h * (cy + random.uniform(-.15, .15)))
        for r in range(y, y + side):
            px[(r * w + x) * 3:(r * w + x + side) * 3] = bytes(_COLORS[name]) * side
        at[name] = ((x + side / 2) * 1000 / w, (y + side / 2) * 1000 / h)
    want = random.choice(list(at))
    return _png(w, h, b"".join(b"\0" + px[r * w * 3:(r + 1) * w * 3] for r in range(h))), want, *at[want]


def _show(cfg: Dict[str, Any], pic: str, ask: str, transport: Any, timeout: float) -> str:
    """给它一张图、问一句，返回它的回答。"""
    url, raw, headers = settings_store.build_request({**cfg, "thinking": "off"}, "", ask, 24, temperature=0.0)
    body, wire = json.loads(raw), cfg.get("wire_format") or "openai_chat"
    if wire == "anthropic":
        body["messages"][-1]["content"] = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": pic}}, {"type": "text", "text": ask}]
    elif wire == "gemini":
        body["contents"][-1]["parts"].insert(0, {"inline_data": {"mime_type": "image/png", "data": pic}})
    else:
        body["messages"][-1]["content"] = [{"type": "text", "text": ask}, {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{pic}"}}]
    return settings_store.parse_reply(wire, settings_store.post_json(url, json.dumps(body).encode("utf-8"), headers, timeout, transport))


def points(cfg: Dict[str, Any], transport: Any = None, timeout: float = 12.0) -> bool:
    """让它指一个小方块在哪：指得准，才点得准。偶尔会看走眼，给两次机会。"""
    return any(_points_once(cfg, transport, timeout) for _ in range(2))


def _points_once(cfg: Dict[str, Any], transport: Any, timeout: float) -> bool:
    pic, want, x, y = _targets()
    try:
        got = re.findall(r"\d+(?:\.\d+)?", _show(cfg, pic, f"图里{want}色小方块的中心在哪？只回坐标 x y（0-1000，左上角是 0 0，右下角是 1000 1000）。", transport, timeout))
        return len(got) >= 2 and abs(float(got[0]) - x) <= 25 and abs(float(got[1]) - y) <= 30
    except Exception:  # noqa: BLE001
        return False


def find_spare(cfg: Dict[str, Any], transport: Any = None) -> str:
    """同一家、同一把密钥里再找一个能看图、指得准的型号：平时用的那个卡住时由它来答。没有就返回空串。"""
    main, best = str(cfg.get("model") or ""), None
    stem = lambda m: re.sub(r"-\d{4}(?:-?\d{2}-?\d{2})?$", "", m)      # noqa: E731 同一个型号的旧快照常常一起堵
    got = settings_store.list_models(cfg, transport=transport)
    for name in [m for m in candidates(got.get("models") or []) if stem(m) != stem(main)][:4]:
        c = {**cfg, "model": name}
        ok, ms, _ = sees(c, transport, 8.0)
        if ok and points(c, transport, 8.0) and (best is None or ms < best[1]):
            best = (name, ms)
        if best is not None and best[1] < 700:
            break
    return best[0] if best else ""


def spare_for(cfg: Dict[str, Any], transport: Any = None, keep_s: float = 7 * 86400.0) -> str:
    """找过的记下来（只记地址和型号，不记密钥），一周之内不重找。"""
    path, key = where.DATA / "spare-model.json", f"{cfg.get('base_url')}|{cfg.get('model')}"
    try:
        old = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        old = {}
    if key in old and time.time() - float(old[key].get("at") or 0) < keep_s:
        return str(old[key].get("model") or "")
    name = find_spare(cfg, transport)
    if not name and quota.now_out() is not None:      # 是没额度才没找着，不能当成“这家没有”记上一星期
        return ""
    try:
        path.write_text(json.dumps({**old, key: {"model": name, "at": time.time()}}, ensure_ascii=False), "utf-8")
    except OSError:
        pass
    return name


BLIND = "看不了图"
UNFIT = "此模型不可用，请更换多模态模型"


def exam(cfg: Dict[str, Any], transport: Any = None) -> Dict[str, Any]:
    """填好的型号出一道看图题。unfit：确实看不了图（只会文字的、语音的）；密钥不对、网不通、没这个型号的，照实说原因，不冤枉它。"""
    why = ""
    for _ in range(2):      # 偶尔会看走眼，给两次机会
        ok, ms, why = sees(cfg, transport)
        if ok:
            return {"ok": True, "unfit": False, "ms": round(ms), "error": ""}
        if why != BLIND:
            break
    unfit = why == BLIND
    if not unfit and quota.read(why) is None and re.match(r"HTTP (?:400|415|422)\b", why) and not re.search(r"key|密钥|auth|thinking|balance|quota|余额|欠费", why, re.I):
        unfit = True      # 收到图就报错：多半是不收图片的，或者只收声音的
    return {"ok": False, "unfit": unfit, "ms": 0, "error": f"{UNFIT}（{'给它看图，它答不上来' if why == BLIND else '它不收图片'}；语音模型、只会文字的模型都不行）" if unfit else why}


def sees(cfg: Dict[str, Any], transport: Any = None, timeout: float = 15.0) -> tuple:
    """给它看四个色块，颜色都说对才算真能看图。返回 (能不能, 毫秒, 出错原因)。"""
    pic, right = _picture()
    ask = f"图里从左到右四个色块分别是什么颜色？只回答四个字，从{''.join(_COLORS)}里选。"
    t0 = time.perf_counter()
    try:
        said = _show(cfg, pic, ask, transport, timeout)
        ok = "".join(re.findall(f"[{''.join(_COLORS)}]", said))[:4] == right
        return ok, (time.perf_counter() - t0) * 1000, "" if ok else BLIND
    except Exception as e:  # noqa: BLE001
        return False, 0.0, settings_store.describe_error(e, (str(cfg.get("api_key") or ""),))


def connect(store, preset: str, key: str, base_url: str = "", model: str = "", transport: Any = None) -> Dict[str, Any]:
    """选一家、贴密钥：自己找一个能看图又快的型号，试通了才保存。"""
    p = settings_store.PROVIDER_PRESETS.get(preset)
    if p is None:
        return {"ok": False, "error": "没有这一家"}
    key = "".join(str(key or "").split()) or ("local" if p["auth"] == "none" else "")      # 不用密钥的本机模型：填个占位，别处才不会当成没接
    cfg = {"preset": preset, "base_url": (base_url or p["base_url"]).strip().rstrip("/"), "api_key": key, "wire_format": p["wire_format"], "auth": p["auth"], "model": model or p["model"]}
    if not cfg["base_url"]:
        return {"ok": False, "error": "还要填接口地址"}
    if not key and p["auth"] != "none":
        return {"ok": False, "error": "密钥是空的"}
    tried, why = [], ""
    if model:
        names = [model]
    else:
        got = settings_store.list_models(cfg, transport=transport)
        names = candidates(got.get("models") or [], p["model"])
        why = "" if got.get("ok") else str(got.get("error") or "")
    best = None
    for name in names:
        ok, ms, err = sees({**cfg, "model": name}, transport)
        aims = ok and not model and points({**cfg, "model": name}, transport)
        tried.append({"model": name, "ok": ok, "ms": round(ms), "error": err, "points": aims})
        if ok and (best is None or (aims, -ms) > (best[2], -best[1])):      # 指得准的优先，其次才是快
            best = (name, ms, aims)
        if ok and (model or aims and (ms < 1500 or sum(t["points"] for t in tried) >= 2)):
            break
        lack = None if ok else quota.read(err)
        if not ok and (not lack.one_model if lack else re.search(r"401|403|密钥|无效|unauthor", err, re.I)):      # 整个账号没额度了，换型号也是白问
            why = err
            break
    if best is None:
        return {"ok": False, "error": why or "这一家没找到能看图的型号。换一家，或在设置里手动填型号。", "tried": tried}
    store.update({"brain_mode": "direct", "chat": {**{k: v for k, v in cfg.items() if v}, "model": best[0], "thinking": "off"}, "desktop": {"reuse_chat": True}})
    return {"ok": True, "model": best[0], "ms": round(best[1]), "tried": tried}


# ---------------------------------------------------------------- 合起来

# 各家建密钥的那一页
SITES = {"bailian": "https://bailian.console.aliyun.com/?tab=model#/api-key", "deepseek": "https://platform.deepseek.com/api_keys", "openai": "https://platform.openai.com/api-keys",
         "anthropic": "https://console.anthropic.com/settings/keys", "gemini": "https://aistudio.google.com/apikey", "openrouter": "https://openrouter.ai/keys"}


def _key(ep: Dict[str, Any]) -> bool:
    return bool(ep.get("base_url") and ep.get("model") and (ep.get("api_key") or ep.get("auth") == "none"))


def _brain(store) -> bool:
    """有没有能想事的：接了模型，或者他选了用外面的大脑（那就不用再贴密钥）。"""
    return store.get("brain_mode") == "external" or _key(store.endpoint_for("chat"))


def later(store) -> bool:
    """手上没有密钥，在引导里点了“先不接”：本机能办的先用起来。"""
    return store.get("preferences").get("key_later") is True and not _brain(store)


def _done(store, models: Optional[Models], perm: Dict[str, bool]) -> bool:
    return bool((models is None or models.ready()) and (_brain(store) or later(store)) and all(perm.values()))


def status(store, models: Optional[Models] = None) -> Dict[str, Any]:
    ep = store.endpoint_for("chat")
    perm = permissions()
    now = fresh() if not all(perm.values()) else {}
    late = [k for k in now if now[k] and not perm.get(k)]      # 开关已经开了，重开一次才生效
    m = models.status() if models is not None else {"ready": True}
    key, wait = _brain(store), later(store)
    return {"later": wait, "from": store.get("preferences").get("download_from") or "auto", "models": m, "permissions": perm, "no_mic": perm.get("mic") is False and _no_mic(), "mic": mic_problem(), "misplaced": misplaced(), "hands_off": hands_off(), "restart": late if app_path() is not None else [], "key": {"ok": key, "model": str(ep.get("model") or "") if key else ""},
            "presets": {k: {"label": v["label"], "needs_url": not v["base_url"], "no_key": v["auth"] == "none", "site": k in SITES} for k, v in settings_store.PROVIDER_PRESETS.items()},
            "again": _going().exists(), "flow": FLOW.view(),
            "done": bool(m["ready"] and (key or wait) and all(perm.values()))}


def act(store, body: Dict[str, Any], models: Optional[Models] = None) -> Dict[str, Any]:
    what = str(body.get("action") or "")
    if what in ("permission", "restart", "connect"):
        going(True)
    if what == "seen":      # 引导页已经把“都好了”给用户看过
        going(False)
        return {"ok": True}
    if what == "permission":
        which = str(body.get("which") or "")
        got = ask_for(which)
        if which in ORDER and not got.get(which) and app_path() is not None:
            FLOW.pin = which
        return {"ok": True, "permissions": got}
    if what == "later":
        store.update({"preferences": {"key_later": True}})
        return {"ok": True}
    if what == "from" and models is not None:      # 几个地址都下不动时，他可以自己定一个；下过的留着接着下
        try:
            store.update({"preferences": {"download_from": body.get("value")}})
        except settings_store.SettingsError as e:
            return {"ok": False, "error": str(e)}
        models.start()
        return {"ok": True}
    if what == "trying":
        FLOW.trying = (app_path() is not None or sys.platform == "win32") and body.get("on") is True
        return {"ok": True}
    if what == "flow":
        if body.get("on") is False:
            FLOW.stop()
            return {"ok": True, "flow": FLOW.view()}
        return {"ok": FLOW.start(), "flow": FLOW.view()}
    if what == "restart":
        return {"ok": False, "error": "正在接模型，接好再重开"} if _linking else {"ok": restart()}
    if what == "download" and models is not None:
        models.start()
        return {"ok": True}
    if what == "site" and body.get("preset") in SITES:
        webbrowser.open(SITES[body["preset"]])
        return {"ok": True}
    if what == "mic":
        open_pane("mic")
        return {"ok": True}
    if what == "folder" and models is not None:      # 网下不动，用别的电脑下好拷进来
        show_folder(models.folder)
        return {"ok": True}
    if what == "get" and models is not None:
        for path in [n[0] for n in models.missing() if n[0].split("/")[-1] == body.get("file")]:
            webbrowser.open(models.route.url(models.route.at, f"{BASE}/{path}"))
        return {"ok": True}
    if what == "connect":
        me = object()
        _linking.add(me)
        try:
            with quota.anyway():
                return connect(store, str(body.get("preset") or ""), str(body.get("api_key") or ""), str(body.get("base_url") or ""), str(body.get("model") or ""))
        except settings_store.SettingsError as e:
            return {"ok": False, "error": str(e)}
        finally:
            _linking.discard(me)
    return {"ok": False, "error": "unknown action"}


def installed() -> bool:
    """是不是安装包装的（自带 Python 就在旁边）；从源码跑的不算。"""
    return (where.ROOT.parent / "python").is_dir() and where.DATA != where.ROOT


def greet(port: int, store, models: Optional[Models] = None) -> bool:
    """Windows 和 Linux 装好后还差模型或密钥：用浏览器打开引导页，每次启动只开一次。macOS 由悬浮窗自己开窗口。"""
    if sys.platform == "darwin" or not installed() or os.environ.get("AV_GREETED") or status(store, models)["done"]:
        return False
    os.environ["AV_GREETED"] = "1"      # 模型下好后服务会原地重来一遍，那时不再开第二个
    threading.Thread(target=webbrowser.open, args=(f"http://127.0.0.1:{port}/welcome",), daemon=True).start()
    return True


def _from(store) -> Callable[[], str]:
    return lambda: store.get("preferences").get("download_from") or "auto"


def wait_for_models(port: int, store, make_handler, server_cls) -> bool:
    """模型没下好就先开个小服务，把引导页和进度给出来；下好了把端口让给语音服务。"""
    models = Models(pick=_from(store))
    if models.ready():
        if models.older() and models.missing():      # 新版本换了识别模型：旧的照用，新的下好了下次打开就换上
            models.start()
        return False
    print("第一次用：正在下载语音模型", flush=True)
    srv = server_cls(("127.0.0.1", port), make_handler(store, models))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    models.start()
    greet(port, store, models)
    FLOW.resume()
    while not models.ready() or models.busy or _linking:      # 正在接模型：这时重来，刚贴的密钥就白贴了
        time.sleep(0.5)
    srv.shutdown()
    time.sleep(0.3)      # 刚接好模型的那句回话，先让它送到页面上
    while _linking:      # 关门那一下又进来一个
        time.sleep(0.1)
    srv.server_close()
    print("语音模型下好了", flush=True)
    return True
