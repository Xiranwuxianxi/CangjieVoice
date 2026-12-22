"""热帧缓存 FrameCache：连续工具调用复用最近一帧 (ScreenFrame, ElementTable)，不再每次重截屏 + 重读 UIA。

对标 Freefall 的“持续帧缓存”：
  - 缓存最新 (frame, elements, captured_at)；默认 TTL 1.2s（AV_FRAME_CACHE_MS 可改，0 = 关闭缓存）
  - 命中条件：未被 invalidate() 标脏、未过 TTL、且 validator(frame, age_s) 通过
    （runner 里的 validator 会核对前台窗口没换、用户在截屏后没有动过键鼠，代价 < 1ms）
  - 任何变更型动作执行后立即 invalidate()：代际计数 +1，正在进行中的旧加载结果也不会写回缓存，保证动作后必拿新帧
  - prefetch(delay_s)：动作后在后台线程延迟刷新一帧，让下一次 get() 零等待；已有新鲜帧时什么都不做

线程安全：状态读写由 _lock 保护；加载由 _load_lock 串行化（同一时间只有一个线程在截屏），
其余线程等加载完成后直接复用结果，不会重复截屏。
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

DEFAULT_TTL_MS = 1200
DEFAULT_PREFETCH_MS = 220


def env_ttl_ms(default: int = DEFAULT_TTL_MS) -> int:
    raw = (os.environ.get("AV_FRAME_CACHE_MS") or "").strip()
    if not raw:
        return default
    try:
        return max(0, min(60000, int(float(raw))))
    except ValueError:
        return default


@dataclass
class _Entry:
    frame: object
    elements: object
    captured_at: float
    gen: int
    load_ms: float


class FrameCache:
    def __init__(self, loader: Callable[[], Tuple[object, object]], ttl_ms: float = DEFAULT_TTL_MS,
                 clock: Callable[[], float] = time.monotonic,
                 validator: Optional[Callable[[object, float], bool]] = None):
        self._loader = loader
        self.ttl_ms = max(0.0, float(ttl_ms))
        self._clock = clock
        self._validator = validator
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()
        self._entry: Optional[_Entry] = None
        self._gen = 0
        self._prefetch_thread: Optional[threading.Thread] = None
        self.hits = 0
        self.misses = 0
        self.prefetches = 0
        self.last_hit = False
        self.last_ms = 0.0
        self.last_age_ms: Optional[float] = None

    @property
    def generation(self) -> int:
        """每次标脏加一：跟着画面一起失效的东西（窗口清单）拿它判断。"""
        return self._gen

    @property
    def enabled(self) -> bool:
        return self.ttl_ms > 0

    # ------------------------------------------------------------------ 状态
    def invalidate(self) -> None:
        """标脏：丢弃当前缓存，并让正在进行的旧加载结果作废（代际计数 +1）。"""
        with self._lock:
            self._gen += 1
            self._entry = None

    def _fresh(self) -> Optional[_Entry]:
        if not self.enabled:
            return None
        with self._lock:
            e = self._entry
            if e is None or e.gen != self._gen:
                return None
            age = self._clock() - e.captured_at
        if age < 0 or age * 1000.0 > self.ttl_ms:
            return None
        if self._validator is not None:
            try:
                ok = bool(self._validator(e.frame, age))
            except Exception:
                ok = False
            if not ok:
                with self._lock:
                    if self._entry is e:
                        self._entry = None
                return None
        return e

    def peek(self) -> Optional[Tuple[object, object, float]]:
        """不加载、不校验：最近一次缓存的 (frame, elements, age_s)；没有时 None（handoff 附带上下文用）。"""
        with self._lock:
            e = self._entry
        if e is None:
            return None
        return e.frame, e.elements, max(0.0, self._clock() - e.captured_at)

    # ------------------------------------------------------------------ 读取
    def get(self, force: bool = False) -> Tuple[object, object]:
        t0 = time.perf_counter()
        if not force:
            e = self._fresh()
            if e is not None:
                self._mark(True, t0, e)
                return e.frame, e.elements
        with self._load_lock:
            if not force:
                e = self._fresh()  # 等锁期间别的线程（如预热）刚好加载完：直接复用
                if e is not None:
                    self._mark(True, t0, e)
                    return e.frame, e.elements
            with self._lock:
                gen = self._gen
            started = self._clock()
            tl = time.perf_counter()
            frame, elements = self._loader()
            load_ms = (time.perf_counter() - tl) * 1000.0
            entry = _Entry(frame, elements, started, gen, load_ms)
            if self.enabled:
                with self._lock:
                    if gen == self._gen:  # 加载期间被 invalidate 过：结果照常返回给调用方，但不写回缓存
                        self._entry = entry
        self._mark(False, t0, entry)
        return frame, elements

    def _mark(self, hit: bool, t0: float, e: _Entry) -> None:
        with self._lock:
            if hit:
                self.hits += 1
            else:
                self.misses += 1
            self.last_hit = hit
            self.last_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self.last_age_ms = round(max(0.0, self._clock() - e.captured_at) * 1000.0, 1)

    # ------------------------------------------------------------------ 预热
    def prefetch(self, delay_s: float = DEFAULT_PREFETCH_MS / 1000.0) -> bool:
        """后台延迟刷新一帧（动作后给界面一点时间落稳再截），已有预热线程在跑时不重复启动。返回是否启动。"""
        if not self.enabled:
            return False
        with self._lock:
            t = self._prefetch_thread
            if t is not None and t.is_alive():
                return False

            def run():
                if delay_s > 0:
                    time.sleep(delay_s)
                if self._fresh() is not None:  # 期间已有人加载过新鲜帧：不重复截屏
                    return
                try:
                    self.get()
                    with self._lock:
                        self.prefetches += 1
                except Exception:
                    return  # 预热只是加速项，失败时下一次 get() 照常同步加载

            t = threading.Thread(target=run, name="desktop-frame-prefetch", daemon=True)
            self._prefetch_thread = t
        t.start()
        return True

    def wait_prefetch(self, timeout: float = 5.0) -> None:
        t = self._prefetch_thread
        if t is not None:
            t.join(timeout)

    def stats(self) -> dict:
        with self._lock:
            return {"enabled": self.enabled, "ttl_ms": self.ttl_ms, "hits": self.hits, "misses": self.misses,
                    "prefetches": self.prefetches, "last_hit": self.last_hit, "last_ms": self.last_ms,
                    "last_age_ms": self.last_age_ms,
                    "last_load_ms": round(self._entry.load_ms, 2) if self._entry is not None else None}
