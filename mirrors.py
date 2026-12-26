"""从哪儿下：语音模型和新版本的安装包，三个地址自己换着来，不用人管。

先用官方的；连不上、断了、一直太慢，就每个地址要一小块比一比，换最快的，下过的留着接着下。都不行就一圈一圈接着试。
镜像是别人办的，内容不能信：下完一律核对 SHA-256，对不上就扔掉、不再用那个地址。
设置里（preferences.download_from）可以钉死一个，默认 auto。
"""
from __future__ import annotations

import collections
import errno
import hashlib
import http.client
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# 名字 → 加在官方地址前面的一截
MIRRORS = {"github": "", "mirror1": "https://gh-proxy.com/", "mirror2": "https://ghproxy.net/"}
PICKS = ("auto", *MIRRORS)

FIRST_S = 6.0           # 头一回连官方，等这么久（三个地址平时都在半秒内答话）
PROBE_S = 8.0           # 比快慢时，每个地址给这么久
WAIT_S = 10.0           # 一个字节都不来，等这么久算断了
SLOW, LOOK_S = 300_000, 20.0      # 最近 20 秒平均不到 300 KB/s（全部要一刻钟以上）：看看别处快不快
BETTER = 2.0            # 快一倍才换；差不多的不换，下回隔更久再看，免得换来换去
PIECE = 1 << 18


class WrongFile(OSError):
    """这个地址给的不是要的那个文件：报错页、大小不对、不能接着下、核对不上。"""


class _Slow(Exception):
    pass


class _Moved(Exception):
    pass


def fetch(url: str, timeout: float, have: int = 0):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "CangjieVoice", **({"Range": f"bytes={have}-"} if have else {})}), timeout=timeout)


def _size(r: Any, have: int, size: int) -> int:
    """看清楚对方给的是不是这个文件。返回从第几个字节给起。"""
    head = getattr(r, "headers", None) or {}
    if getattr(r, "status", 200) == 206:
        m = re.fullmatch(r"bytes (\d+)-\d+/(\d+|\*)", str(head.get("Content-Range") or "").strip())
        if m and (int(m[1]) != have or m[2] not in ("*", str(size))):
            raise WrongFile("给的不是要的那一段")
        return have
    long = head.get("Content-Length")
    if long is not None and int(long) != size:
        raise WrongFile(f"大小不对：{long}")
    return 0


class Route:
    """现在走哪个地址。几个文件同时下时共用一个，一个发现不行，大家一起换。"""

    def __init__(self, pick: Callable[[], str] = lambda: "auto", opener: Callable = fetch, only: bool = False, places: Optional[Dict[str, Callable[[str], str]]] = None):
        """places：不放在 GitHub 上的文件，每个地址各自怎么写。"""
        self.pick, self.opener, self.only, self.places = pick, opener, only, places
        self._turn, self._lock = threading.Lock(), threading.Lock()
        self._bad: set = set()       # 这一圈先不找它
        self._liars: set = set()     # 整个下完核对不上的镜像：再也不用，免得一遍遍白下几百 MB
        self._picked, self._asked_at, self._proved = "", 0.0, False
        self._log: collections.deque = collections.deque()
        self.at = "github"
        self._obey()

    def _obey(self) -> None:
        """设置里改了就照新的来。"""
        want = "github" if self.only else self.pick() or "auto"
        want = want if want in PICKS else "auto"
        if self.places and want != "auto" and want not in self.places:      # 他选了国内的镜像，这里国内的只有一个
            want = "mirror1"
        if want != self._picked:
            self._picked = want
            self._go("github" if want == "auto" else want)
            self._bad, self._proved = set(), want != "auto"

    def _go(self, at: str) -> None:
        with self._lock:
            self.at, self._look, self._since = at, LOOK_S, time.monotonic()
            self._log.clear()

    def all(self) -> List[str]:
        return [n for n in self.places or MIRRORS if n not in self._liars] if self._picked == "auto" else [self._picked]

    def url(self, at: str, url: str) -> str:
        return url if self.only else self.places[at](url) if self.places else MIRRORS[at] + url

    # ---- 比快慢

    def _probe(self, names: List[str], url: str, size: int, limit: float) -> Dict[str, float]:
        """每个地址要一小块，到点就看谁快。连不上的、给错东西的不算。"""
        got: Dict[str, tuple] = {}      # (收到多少, 下完那一块用了几秒；没下完的按给的时间算，不拿开头那一阵充数)
        begun = time.monotonic()

        def one(at: str) -> None:
            n = 0
            try:
                with self.opener(self.url(at, url), limit, 0) as r:
                    _size(r, 0, size)
                    while n < min(PIECE, size) and time.monotonic() - begun < limit:
                        chunk = r.read1(min(1 << 14, min(PIECE, size) - n))
                        if not chunk:
                            return
                        n += len(chunk)
                        got[at] = (n, limit)
                    got[at] = (n, max(1e-3, time.monotonic() - begun))
            except (OSError, ValueError, http.client.HTTPException):
                got.pop(at, None)

        jobs = [threading.Thread(target=one, args=(at,), name="mirror-probe", daemon=True) for at in names]
        for j in jobs:
            j.start()
        for j in jobs:
            j.join(max(0.0, begun + limit - time.monotonic()))
        return {at: n / s for at, (n, s) in list(got.items())}

    def fresh(self) -> None:
        self._obey()
        self._go(self.at)

    def begin(self, url: str, size: int) -> None:
        """头一回：官方几秒内没动静，就别傻等。"""
        with self._turn:
            self.fresh()
            if self._proved or len(self.all()) < 2:
                return
            self._proved = True
            if self._probe([self.at], url, size, FIRST_S):
                return self._go(self.at)      # 从现在起才算快慢，刚才试的那几秒不算
            at = self.at
        self.leave(at, url, size)

    def leave(self, at: str, url: str, size: int, slow: Optional[float] = None) -> bool:
        """这个地址不行了（slow = 它现在的快慢，只是慢）。换好了、或者别人已经换了、或者它又好了，返回 True。"""
        with self._turn:
            if self.at != at:
                return True
            if len(self.all()) < 2:
                return False
            names = [n for n in self.all() if n not in self._bad]
            if not names:      # 一圈都给过错东西：从头再来一圈
                self._bad, names = set(), self.all()
            speed = self._probe([n for n in names if slow is None or n != at], url, size, PROBE_S)
            best = max(speed, key=speed.get, default=None)
            if slow is not None:
                if best is None or speed[best] < BETTER * slow:
                    with self._lock:
                        self._look, self._since = self._look * 2, time.monotonic()
                    return True
            elif best is None:
                self._bad = set()
                return False
            if best != at:
                print(f"换个地址下载：{at} → {best}", flush=True)
                self._go(best)
            return True

    def _tick(self, at: str, n: int) -> None:
        if self.only:
            return
        now = time.monotonic()
        if now - self._asked_at > 1:
            self._asked_at = now
            self._obey()
        with self._lock:
            if self.at != at:
                raise _Moved
            self._log.append((now, n))
            while self._log and now - self._log[0][0] > LOOK_S:
                self._log.popleft()
            if self._picked != "auto" or now - self._since < self._look:
                return
            speed = sum(x for _, x in self._log) / LOOK_S
            if speed < SLOW:
                self._since = now      # 只让一个去比
                raise _Slow(speed)

    # ---- 下一个文件

    def pull(self, url: str, part: Path, size: int, sha: str, count: Callable[[int], None] = lambda have: None) -> None:
        """下到 part，核对过才返回。part 里已经有的接着下。所有地址都不行时，把最后一次的原因抛出来。"""
        idle, came = 0, set()
        while True:
            have = part.stat().st_size if part.is_file() else 0
            at = self.at
            try:
                if have < size:
                    came.add(at)
                    self._stream(at, url, part, have, size, count)
                self._check(part, size, sha)
                return
            except _Moved:
                continue
            except _Slow as e:
                self.leave(at, url, size, slow=e.args[0])
                continue
            except WrongFile as e:
                why: Exception = e
                if not part.is_file():      # 整个下完了才发现不对：里面掺过谁的都不好说，镜像先怀疑
                    count(0)
                    self._liars |= {c for c in came if MIRRORS.get(c)}
                    self._bad.add(at)
                    came = set()
                    if len(self.all()) < 2 and self._picked != "auto":      # 钉死的就是这一个：别接着白下
                        raise
                else:
                    self._bad.add(at)
            except (OSError, http.client.HTTPException) as e:
                if type(e) is PermissionError or getattr(e, "errno", None) == errno.ENOSPC:      # 是这台电脑写不进去，换哪个地址都一样
                    raise
                why = e
            now = part.stat().st_size if part.is_file() else 0
            idle = 0 if now - have >= PIECE else idle + 1
            print(f"{part.name} 从 {at} 没下完：{why!r}", flush=True)
            if idle >= 6 or not self.leave(at, url, size) and (idle >= 3 or len(self.all()) > 1):
                raise why
            time.sleep(min(5.0, 0.5 * idle))

    def _stream(self, at: str, url: str, part: Path, have: int, size: int, count: Callable[[int], None]) -> None:
        with self.opener(self.url(at, url), WAIT_S, have) as r:
            start = _size(r, have, size)
            if start != have and len(self.all()) > 1:
                raise WrongFile("不能接着下")      # 换一个能接着下的，下过的不白费
            have = start
            with open(part, "ab" if have else "wb") as f:
                while have < size:
                    chunk = r.read1(min(1 << 16, size - have))
                    if not chunk:
                        raise ConnectionError("半路断了")
                    f.write(chunk)
                    have += len(chunk)
                    count(have)
                    self._tick(at, len(chunk))
            if r.read1(1):
                part.unlink()
                raise WrongFile("比说好的长")

    @staticmethod
    def _check(part: Path, size: int, sha: str) -> None:
        with open(part, "rb") as f:
            good = part.stat().st_size == size and hashlib.file_digest(f, "sha256").hexdigest() == sha
        if not good:
            part.unlink()
            raise WrongFile("核对不上")
