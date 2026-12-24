"""回声消除（WebRTC AEC3，经 livekit 包调用）：把扬声器正在播的声音从麦克风信号里减掉。

用法：
    aec = EchoCanceller()
    aec.far(samples_16k)          # 扬声器实际播出的声音（任意长度，内部按 10ms 切）
    clean = aec.near(mic_16k)     # 麦克风声音，返回去掉回声后的结果（长度一致）
"""
from __future__ import annotations

import threading

import numpy as np
from livekit import rtc

SR = 16000
F = SR // 100  # WebRTC 一帧 10ms


def _to_i16(x: np.ndarray) -> np.ndarray:
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


class Resampler:
    """把一块一块的声音连续地换采样率：块与块之间接得上，不丢点也不多点（丢了的话，参考信号会越来越对不上麦克风）。"""

    TAPS, PHASES = 32, 256

    def __init__(self, src: int, dst: int):
        self.step = src / dst
        cut = min(1.0, dst / src) * 0.95
        k = np.arange(self.TAPS) - self.TAPS // 2 + 1
        d = k[None, :] - (np.arange(self.PHASES + 1) / self.PHASES)[:, None]
        w = np.sinc(d * cut) * cut * np.cos(np.clip(d / self.TAPS, -0.5, 0.5) * np.pi) ** 2
        self.table = (w / w.sum(axis=1, keepdims=True)).astype(np.float32)
        self.rest = np.zeros(self.TAPS, np.float32)
        self.at = float(self.TAPS // 2)      # 下一个输出点落在 rest 里的位置

    def __call__(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate([self.rest, np.asarray(x, np.float32)])
        n = max(0, int(np.ceil((len(buf) - self.TAPS // 2 - self.at) / self.step)))
        if not buf.any():      # 没在播：一天里绝大多数时候都是。全是 0，算出来也是 0
            return self._keep(buf, n, np.zeros(n, np.float32))
        pos = self.at + np.arange(n) * self.step
        whole = pos.astype(np.int64)
        phase = np.rint((pos - whole) * self.PHASES).astype(np.int64)
        idx = whole[:, None] + np.arange(self.TAPS)[None, :] - self.TAPS // 2 + 1
        out = np.einsum("ij,ij->i", buf[idx], self.table[phase]) if n else np.zeros(0, np.float32)
        return self._keep(buf, n, out.astype(np.float32))

    def _keep(self, buf: np.ndarray, n: int, out: np.ndarray) -> np.ndarray:
        """留下下一块还要用的尾巴，记住下一个点落在哪。"""
        drop = max(0, int(self.at + n * self.step) - self.TAPS // 2)
        self.rest, self.at = buf[drop:], self.at + n * self.step - drop
        return out


class EchoCanceller:
    KEEP = SR      # 收音关着、没插麦克风时没人来取：只留最近一秒，不然越积越长，越来越费

    def __init__(self, delay_ms: int = 60, ns: bool = True):
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=ns,
                                             high_pass_filter=True, auto_gain_control=False)
        self.delay_ms = delay_ms
        self.far_buf = np.zeros(0, np.float32)
        self.near_rest = np.zeros(0, np.float32)
        self.lock = threading.Lock()

    def far(self, x: np.ndarray):
        with self.lock:
            self.far_buf = np.concatenate([self.far_buf[-self.KEEP:], x.astype(np.float32)])

    def far_cap(self, n: int):
        """参考信号积压太多（时钟漂移）时丢掉最旧的，保持和麦克风对齐。"""
        with self.lock:
            if len(self.far_buf) > n:
                self.far_buf = self.far_buf[-n:]

    def _take(self) -> np.ndarray:
        """这 10ms 该拿什么参考声去比。"""
        with self.lock:
            if len(self.far_buf) < F:
                return np.zeros(F, np.float32)  # 扬声器没声音时送静音，保持两路时间对齐
            f, self.far_buf = self.far_buf[:F], self.far_buf[F:]
            return f

    def _frame(self, x: np.ndarray) -> rtc.AudioFrame:
        return rtc.AudioFrame(_to_i16(x).tobytes(), SR, 1, F)

    def near(self, x: np.ndarray) -> np.ndarray:
        x = np.concatenate([self.near_rest, x.astype(np.float32)])
        n = len(x) // F * F
        self.near_rest = x[n:]
        out = np.empty(n, np.float32)
        for i in range(0, n, F):
            f = self._take()
            self.apm.process_reverse_stream(self._frame(f))
            self.apm.set_stream_delay_ms(self.delay_ms)
            fr = self._frame(x[i:i + F])
            self.apm.process_stream(fr)
            out[i:i + F] = np.frombuffer(fr.data, dtype=np.int16).astype(np.float32) / 32767
        return out
