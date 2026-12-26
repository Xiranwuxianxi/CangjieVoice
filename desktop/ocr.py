"""认屏幕上的字在哪（本机运行、不联网）：Windows 和 Mac 用系统自带的文字识别，Linux 没有自带的，用 ppocr.py。

看图模型给的坐标会偏几个到几十个像素。网页自己画的按钮不在系统的控件清单里，偏一点就点在按钮外面，再点一次还是那儿。
点之前把目标附近的字认出来，按字的真实位置点；点完再认一遍，就知道“关注”有没有变成“已关注”。

实现：Windows 上常驻一个隐藏的 PowerShell（和 media.py 一样），Linux 上常驻一个低优先级的 Python；灰度图从管道送进去，一行 JSON 回来，不落盘。
没装中文识别、模型还没下好、电脑太弱、任何失败都返回 None（= 不知道，按原坐标点）。
"""
from __future__ import annotations

import base64
import importlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

from . import ppocr

_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
Box = Tuple[int, int, int, int]     # 左 上 右 下，屏幕像素

_LOOP = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]
$at=([System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0].MakeGenericMethod([Windows.Media.Ocr.OcrResult])
$l=[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages|?{$_.LanguageTag -like 'zh-Hans*'}|select -First 1
$e=$(if($l){[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l)}else{[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()})
if(!$e){[Console]::WriteLine('{"ready":false}');exit}
$in=New-Object IO.StreamReader([Console]::OpenStandardInput(),[Text.Encoding]::ASCII,$false,1048576)
[Console]::WriteLine('{"ready":true}')
while($true){
 $line=$in.ReadLine(); if($line -eq $null -or $line -eq 'quit'){break}
 try{
  $p=$line.Split(' ',3); $b=[Convert]::FromBase64String($p[2])
  $buf=[System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($b)
  $bmp=[Windows.Graphics.Imaging.SoftwareBitmap]::CreateCopyFromBuffer($buf,[Windows.Graphics.Imaging.BitmapPixelFormat]::Gray8,[int]$p[0],[int]$p[1])
  $t=$at.Invoke($null,@($e.RecognizeAsync($bmp))); if(!$t.Wait(3000)){throw 'timeout'}
  $out=New-Object Collections.ArrayList
  foreach($ln in $t.Result.Lines){$ws=New-Object Collections.ArrayList
   foreach($w in $ln.Words){$r=$w.BoundingRect;$null=$ws.Add(@($w.Text,[int]$r.X,[int]$r.Y,[int]($r.X+$r.Width),[int]($r.Y+$r.Height)))}
   $null=$out.Add($ws)}
  $bmp.Dispose()
  [Console]::WriteLine((ConvertTo-Json -Compress -Depth 5 -InputObject @{lines=$out}))
 }catch{[Console]::WriteLine('{"error":true}')}
}
"""


@dataclass(frozen=True)
class Line:
    words: Tuple[Tuple[str, Box], ...]

    @property
    def text(self) -> str:
        return "".join(w for w, _ in self.words)

    @property
    def box(self) -> Box:
        return union([b for _, b in self.words])


def union(boxes: Sequence[Box]) -> Box:
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _mac_reader():
    """macOS 自带的文字识别；不是 macOS 或没装 pyobjc 时返回 None。"""
    if sys.platform != "darwin":
        return None
    try:
        import Vision  # noqa: F401
        from .backends.macnative import recognize
        return recognize
    except ImportError:
        return None


def _linux_models() -> Optional[Path]:
    """Linux 上认字的模型放在哪；不是 Linux、电脑太弱（不到两个真核、内存不到 3 GB）时返回 None。"""
    if not sys.platform.startswith("linux"):
        return None
    try:
        import psutil
        where = importlib.import_module("where")      # 在仓库根目录；单独用这个包时没有它，就不认字
        if (psutil.cpu_count(logical=False) or 2) < 2 or psutil.virtual_memory().total < 3e9:
            return None
        return where.MODELS
    except ImportError:
        return None


class ScreenReader:
    REST = 600.0      # 这么久没人要认字就关掉：它一个就占一百多 MB。现开要约 0.4 秒，所以他一派话就先开（wake）
    _used = 0.0

    def __init__(self, timeout: float = 2.5, start_timeout: float = 6.0):
        self.timeout, self.start_timeout = timeout, start_timeout
        self._native = _mac_reader()
        self._models = _linux_models()
        self.coming = self._models is not None and not ppocr.ready(self._models)      # 模型还在后面下
        self.disabled = sys.platform != "win32" and self._native is None and (self._models is None or self.coming)
        self._proc, self._fails = None, 0
        self._lines: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._lock = threading.Lock()

    def warm(self) -> None:
        if not self.disabled:
            threading.Thread(target=self.read, args=(np.full((40, 80, 3), 255, np.uint8),), name="ocr-warm", daemon=True).start()

    def wake(self) -> None:
        """歇着就先开起来，不等它；开着的不动。"""
        if self._native is None and (self._proc is None or self._proc.poll() is not None):
            self.warm()

    def later(self, use: Callable[["ScreenReader"], None], every: float = 20.0) -> None:
        """模型还在下：下好了再交给 use。在后面隔一会儿看一眼，谁都不用等它。"""
        def wait():
            while not ppocr.ready(self._models):
                time.sleep(every)
            self.coming = self.disabled = False
            use(self)
        if self.coming:
            threading.Thread(target=wait, name="ocr-later", daemon=True).start()

    def _open(self) -> subprocess.Popen:
        pipes = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if self._models is not None:
            return subprocess.Popen([sys.executable, "-P", ppocr.__file__, str(self._models)], env={**os.environ, "OPENBLAS_NUM_THREADS": "1"}, **pipes)
        return subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _LOOP], creationflags=_HIDDEN, **pipes)

    def _start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._lines = q = queue.Queue()
        self._proc = p = self._open()

        def pump():
            for raw in iter(p.stdout.readline, b""):
                q.put(raw)
            q.put(None)

        def rest():
            while self._proc is p:
                left = self._used + self.REST - time.monotonic()
                if left > 0:
                    time.sleep(left)
                    continue
                with self._lock:      # 正认着就等它认完，再看一眼是不是真闲着
                    if self._proc is p and time.monotonic() - self._used >= self.REST:
                        self._kill()

        threading.Thread(target=pump, name="ocr", daemon=True).start()
        threading.Thread(target=rest, name="ocr-rest", daemon=True).start()
        if not self._reply(self.start_timeout).get("ready"):
            self.disabled = True
            raise RuntimeError("这台电脑没有可用的文字识别")

    def _reply(self, timeout: float) -> dict:
        end = time.monotonic() + timeout
        while True:
            raw = self._lines.get(timeout=max(0.01, end - time.monotonic()))
            if raw is None:
                raise RuntimeError("文字识别退出了")
            if raw.lstrip().startswith(b"{"):
                return json.loads(raw.decode("utf-8", "replace"))

    def read(self, pixels: Optional[np.ndarray], box: Optional[Box] = None, scale: int = 1) -> Optional[List[Line]]:
        """认 pixels（整张屏幕）里 box 这一块的字；坐标仍是整张屏幕的。scale=2 放大了再认，小字和白字认得更全。"""
        if self.disabled or pixels is None:
            return None
        h, w = pixels.shape[:2]
        x0, y0, x1, y1 = (0, 0, w, h) if box is None else (max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3]))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return []
        gray = np.ascontiguousarray(pixels[y0:y1, x0:x1, :3].astype(np.uint16) @ np.array([77, 150, 29], np.uint16) >> 8).astype(np.uint8)
        k = max(1, int(scale))
        if k == 2:
            gray = _smooth2(gray)
        elif k > 1:
            gray = np.ascontiguousarray(gray.repeat(k, 0).repeat(k, 1))
        if self._native is not None:
            with self._lock:
                try:
                    found = self._native(gray)
                except Exception:
                    return None
            return [Line(tuple((t, (a // k + x0, b // k + y0, c // k + x0, d // k + y0)) for t, (a, b, c, d) in ln)) for ln in found]
        with self._lock:
            self._used = time.monotonic()
            try:
                self._start()
                self._proc.stdin.write(b"%d %d " % (gray.shape[1], gray.shape[0]) + base64.b64encode(gray.tobytes()) + b"\n")
                self._proc.stdin.flush()
                out = self._reply(self.timeout)
                self._fails = 0
            except Exception:
                self._kill()
                self._fails += 1
                self.disabled = self.disabled or self._fails >= 3
                return None
            finally:
                self._used = time.monotonic()
        if "lines" not in out:
            return None
        got = []
        for ln in out["lines"]:
            words = tuple((str(t), (a // k + x0, b // k + y0, c // k + x0, d // k + y0)) for t, a, b, c, d in ln)
            if words:
                got.append(Line(words))
        return got

    def _kill(self) -> None:
        p, self._proc = self._proc, None
        if p is not None:
            try:
                p.kill()
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            self._kill()


def _smooth2(g: np.ndarray) -> np.ndarray:
    """放大一倍，字边缘是平滑的（双线性）。直接复制像素会出锯齿：“小雨”“张三”这种单独两个字的就认不出来。"""
    h, w = g.shape
    p, out = np.pad(g, 1, "edge").astype(np.uint16), np.empty((2 * h, 2 * w), np.uint8)
    c = p[1:-1, 1:-1]
    for i, dy in ((0, 0), (1, 2)):
        for j, dx in ((0, 0), (1, 2)):
            out[i::2, j::2] = (9 * c + 3 * p[1:-1, dx:w + dx] + 3 * p[dy:h + dy, 1:-1] + p[dy:h + dy, dx:w + dx] + 8) >> 4
    return out


# ---------------------------------------------------------------- 按字找位置（纯函数，可离线测试）

_KEEP = re.compile(r"[0-9a-z\u4e00-\u9fff]")
_KIND = re.compile(r"(?:这个|那个)?(?:按钮|图标|链接|标签|选项|菜单|输入框|搜索框|入口)$")


def _norm(s: str) -> str:
    return "".join(_KEEP.findall(str(s or "").lower()))


def _chars(line: Line) -> List[Tuple[str, Box]]:
    """一行拆成一个个字和它的位置；一个词里的字按宽度均分。"""
    out = []
    for word, (l, t, r, b) in line.words:
        n = max(1, len(word))
        out += [(c.lower(), (l + (r - l) * i // n, t, l + (r - l) * (i + 1) // n, b)) for i, c in enumerate(word) if _KEEP.match(c.lower())]
    return out


def _gap(p: Tuple[int, int], b: Box) -> Tuple[int, int]:
    return max(b[0] - p[0], 0, p[0] - b[2]), max(b[1] - p[1], 0, p[1] - b[3])


def matches(lines: Sequence[Line], label: str) -> List[Tuple[Box, int]]:
    """label 这几个字出现在哪：[(位置, 同一段里多出来几个字)]。先找整个，没有再找它最长的那一段。"""
    names = [_norm(_KIND.sub("", str(label or "").strip()))]
    names += sorted({p for p in (_norm(x) for x in re.split(r"[^0-9A-Za-z\u4e00-\u9fff]+|(?<=[\u4e00-\u9fff])(?=\d)", str(label or ""))) if p}, key=len, reverse=True)
    for name in names:
        if len(name) < 2 or name.isdigit():
            continue
        got = []
        for ln in lines:
            cs = _chars(ln)
            s = "".join(c for c, _ in cs)
            at = s.find(name)
            while at >= 0:
                box = union([b for _, b in cs[at:at + len(name)]])
                # 同一行里隔得开的是另一样东西（“充电   关注”），紧挨着的才算同一段
                h, extra, i = box[3] - box[1], 0, at - 1
                while i >= 0 and cs[i + 1][1][0] - cs[i][1][2] < h:
                    extra, i = extra + 1, i - 1
                i = at + len(name)
                while i < len(cs) and cs[i][1][0] - cs[i - 1][1][2] < h:
                    extra, i = extra + (not cs[i][0].isdigit()), i + 1      # “关注 108万”后面跟的是数量
                got.append((box, extra))
                at = s.find(name, at + 1)
        if got:
            return got
    return []


def locate(pixels: np.ndarray, lines: Sequence[Line], label: str, x: int, y: int) -> Optional[Tuple[int, int]]:
    """模型说要点写着 label 的地方，给的坐标是 (x, y)：字就在旁边却没点在上面时，返回该点的位置；不用挪返回 None。
    离得远的不挪：点封面图、点输入框时，写的字往往是它下面的标题、左边的名字。"""
    best = None
    for box, extra in matches(lines, label):
        h = max(12, box[3] - box[1])
        dx, dy = _gap((x, y), box)
        if dx > 3.6 * h or dy > 2.2 * h:
            continue
        if (dx > 1.2 * h or dy > 1.2 * h) and not _blank(pixels, x, y) and dx + dy <= min(
                (sum(_gap((x, y), ln.box)) for ln in lines if _norm(ln.text) and _norm(label) not in _norm(ln.text)), default=9999):
            continue        # 点在一个图标 / 开关上，旁边最近的字就是它的名字：本来就对，别挪到字上去
        cost = dx + dy + h * min(extra, 6) * 0.5       # “关注我吧，我吃你看”里的“关注”不是那个按钮
        if best is None or cost < best[0]:
            best = (cost, box, dx, dy)
    if best is None or (best[2] == 0 and best[3] == 0):
        return None
    b = best[1]
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def _blank(pixels: np.ndarray, x: int, y: int, r: int = 6) -> bool:
    p = pixels[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1, :3].astype(np.int16)
    return bool(p.size) and int((p.max(axis=(0, 1)) - p.min(axis=(0, 1))).max()) <= 28


def on_icon(pixels: np.ndarray, x: int, y: int, reach: int = 60) -> Optional[Tuple[int, int]]:
    """点在一个小图标的边上、或者擦着它：返回它的中心。四周得是空白的，才认得准是单独一个图标；不是就返回 None。"""
    h, w = pixels.shape[:2]
    if not (reach <= x < w - reach and reach <= y < h - reach):
        return None
    win = pixels[y - reach:y + reach, x - reach:x + reach, :3].astype(np.int16)
    edge = np.concatenate([win[0], win[-1], win[:, 0], win[:, -1]])
    mask = np.abs(win - np.median(edge, axis=0)).max(axis=2) > 28
    ys, xs = np.nonzero(mask[reach - 7:reach + 8, reach - 7:reach + 8])
    if not len(ys):
        return None
    i = int(np.argmin((ys - 7) ** 2 + (xs - 7) ** 2))
    t, b, l, r = _blob(mask, int(ys[i]) + reach - 7, int(xs[i]) + reach - 7)
    if min(b - t, r - l) < 10 or max(b - t, r - l) > 72 or max(b - t, r - l) > 1.8 * min(b - t, r - l) or t == 0 or l == 0 or b == 2 * reach - 1 or r == 2 * reach - 1:
        return None           # 太小的是点，太长的是一行字，伸到边上的是大块内容
    return x - reach + (l + r) // 2, y - reach + (t + b) // 2


def _blob(mask: np.ndarray, y: int, x: int) -> Tuple[int, int, int, int]:
    """从这一点连出去的那一块（相邻 4 个像素以内算连着）：上 下 左 右。"""
    blob = np.zeros_like(mask)
    blob[y, x] = True
    while True:
        grown = blob.copy()
        for d in range(1, 5):
            grown[d:] |= blob[:-d]; grown[:-d] |= blob[d:]; grown[:, d:] |= blob[:, :-d]; grown[:, :-d] |= blob[:, d:]
        grown &= mask
        if grown.sum() == blob.sum():
            break
        blob = grown
    ys, xs = np.nonzero(blob)
    return int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())


def off_target(pixels: np.ndarray, x: int, y: int, reach: int = 60) -> Optional[Tuple[int, int]]:
    """点在一片空白上、旁边几十个像素就有个图标或按钮：返回它的中心。点在东西上、按钮里面、或旁边什么都没有时返回 None。"""
    h, w = pixels.shape[:2]
    if not (reach <= x < w - reach and reach <= y < h - reach):
        return None
    win = pixels[y - reach:y + reach, x - reach:x + reach, :3].astype(np.int16)
    bg = np.median(win[reach - 3:reach + 4, reach - 3:reach + 4].reshape(-1, 3), axis=0)
    mask = np.abs(win - bg).max(axis=2) > 28
    if mask[reach - 6:reach + 7, reach - 6:reach + 7].any():
        return None
    # 从点的地方往外漫，漫不到边上的就是在一个按钮里面：点得没错
    open_, sea = ~mask, np.zeros_like(mask)
    sea[reach, reach] = True
    while True:
        grown = sea.copy()
        grown[1:] |= sea[:-1]; grown[:-1] |= sea[1:]; grown[:, 1:] |= sea[:, :-1]; grown[:, :-1] |= sea[:, 1:]
        grown &= open_
        if grown.sum() == sea.sum():
            break
        sea = grown
    if sum((sea[0].any(), sea[-1].any(), sea[:, 0].any(), sea[:, -1].any())) < 3:
        return None
    ys, xs = np.nonzero(mask)
    if not len(ys):
        return None
    i = int(np.argmin((ys - reach) ** 2 + (xs - reach) ** 2))
    t, b, l, r = _blob(mask, int(ys[i]), int(xs[i]))
    if b - t < 10 or r - l < 10 or t == 0 or l == 0 or b == 2 * reach - 1 or r == 2 * reach - 1:
        return None       # 太小的是灰尘和分隔线，伸到边上的是大块内容
    return x - reach + int(l + r) // 2, y - reach + int(t + b) // 2


def said_change(before: Optional[Sequence[Line]], after: Optional[Sequence[Line]]) -> Tuple[List[str], List[str]]:
    """点前点后这一块的字差在哪：(没了的, 新出来的)。"""
    a, b = ({_norm(l.text): l.text for l in x or [] if len(_norm(l.text)) >= 2} for x in (before, after))
    return [a[k] for k in a if k not in b], [b[k] for k in b if k not in a]
