"""存他的东西的小文件（记忆、习惯、提醒、设置、用量）都照这一套来，免得悄悄弄丢：

- 读不出来（正被别的进程占着、没权限）不等于没有：等一下再试，还不行就不写，绝不拿空的盖掉原来的。
- 内容坏了：先抄一份留在旁边（.bad），再写新的。
- 大脑和语音服务是两个进程，都会写：排队写，各用各的临时文件，写好了才换上去。

只用标准库。
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

TRIES = 6 if os.name == "nt" else 2
DAMAGED = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError)      # 读得出、看不懂：半截的、里面有无穷大的、套了几万层的
_HELD = threading.local()


class NotSaved(PermissionError):
    """没存成：读不出来、被占着、盘满了。手上改过的不算数。"""


def patient(do: Callable[[], Any]) -> Any:
    """Windows 上别的进程正好开着这个文件，会说“拒绝访问”：等一下再试，前后不到半秒。"""
    for i in range(TRIES):
        try:
            return do()
        except PermissionError:
            if i == TRIES - 1:
                raise
            time.sleep(0.03 * (i + 1))


@contextlib.contextmanager
def alone(path: Path) -> Iterator[None]:
    """两个进程排队写。锁由系统管：进程没了，锁自己就松开。已经排上的那个线程里再叫一次，不会自己等自己。"""
    held = _HELD.__dict__.setdefault("paths", [])
    if path in held:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    held.append(path)
    try:
        with _queue(path):
            yield
    finally:
        held.remove(path)


@contextlib.contextmanager
def _queue(path: Path) -> Iterator[None]:
    with open(path.with_name(path.name + ".lock"), "a+b") as f:
        if os.name == "nt":
            import msvcrt
            end = time.monotonic() + 8.0      # Windows 的锁不排先后：对方正一条接一条地写时，两秒未必轮得到
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > end:
                        raise
                    time.sleep(random.uniform(0.002, 0.02))
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)      # 关掉文件就松开
            yield


def put(path: Path, data: bytes, now: bool = True) -> None:
    """先写在旁边、落了盘，再整个换上去：断电、满盘都不会剩半份。文件只有他自己能看。now=False：常写又不要紧的，不等它落盘。"""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:      # 磁盘满时 os.write 只写一半也不报错
            f.write(data)
            if now:
                f.flush()
                os.fsync(f.fileno())
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        patient(lambda: os.replace(tmp, path))
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def stamp(path: Path) -> Optional[tuple]:
    """文件变没变，看这个就知道；不在是 None。"""
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def bad(path: Path) -> Path:
    return path.with_name(path.name + ".bad")


def aside(path: Path) -> None:
    """坏的那份抄一份留着，也许还能救。抄不成就抛错：那就先别写新的。"""
    put(bad(path), patient(path.read_bytes))


class Kept:
    """一份 JSON，以文件为准：别的进程改过就重读。子类说清怎么读进来（_take，看不懂就抛错）、写什么（_give）。

    改的时候一律 `with self.changing(): …改…; self._save()`。"""

    def __init__(self, path: os.PathLike):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._seen: Optional[tuple] = None
        self.unread = False      # 文件在、可这会儿读不出来：不知道里面有什么，就不往里写
        self._broken = False      # 内容坏了：写新的之前先把坏的那份留下
        self.sync()

    def _take(self, data: Any) -> None:
        raise NotImplementedError

    def _none(self) -> None:
        """文件不在、坏了又没有备份：当没有。"""
        raise NotImplementedError

    def _give(self) -> str:
        raise NotImplementedError

    def sync(self):
        """文件被另一个进程改过就重新读；没变只看一眼时间，不到 0.1 毫秒。读不出来就先用手上的，不耽误他。"""
        with self._lock:
            now = stamp(self.path)
            if now != self._seen or now is None:
                self.unread = self._broken = False
                try:
                    self._load()
                except OSError:
                    self.unread = True
                self._seen = () if self.unread else now      # 没读出来：下回再看
        return self

    def _load(self) -> None:
        try:
            self._take(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            self._none()
        except DAMAGED:
            self._broken = True
            self._recover()

    def _recover(self) -> None:
        self._none()

    @contextlib.contextmanager
    def changing(self) -> Iterator[None]:
        """要改之前：排上队，看清文件里现在是什么；读不出来就不改。没改成抛 NotSaved，下回照文件重来。"""
        def look() -> None:
            if self.sync().unread:
                raise NotSaved(errno.EACCES, "存着的文件这会儿读不出来")
        with self._lock:
            try:
                with alone(self.path):
                    patient(look)
                    yield
            except OSError as e:
                self._seen = ()
                raise e if isinstance(e, NotSaved) else NotSaved(e.errno, f"没存成：{e.strerror or e}") from e

    def _save(self) -> None:
        if self._broken:
            aside(self.path)
        self._keep_last()
        put(self.path, self._give().encode("utf-8"))
        self._broken, self._seen = False, stamp(self.path)

    def _keep_last(self) -> None:
        """改写前要不要留上一份：默认不留。"""
