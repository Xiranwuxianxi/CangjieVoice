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


class EchoCanceller:
    def __init__(self, delay_ms: int = 60, ns: bool = True):
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=ns,
                                             high_pass_filter=True, auto_gain_control=False)
        self.delay_ms = delay_ms
        self.far_buf = np.zeros(0, np.float32)
        self.near_rest = np.zeros(0, np.float32)
        self.lock = threading.Lock()

    def far(self, x: np.ndarray):
        with self.lock:
            self.far_buf = np.concatenate([self.far_buf, x.astype(np.float32)])

    def far_cap(self, n: int):
        """参考信号积压太多（时钟漂移）时丢掉最旧的，保持和麦克风对齐。"""
        with self.lock:
            if len(self.far_buf) > n:
                self.far_buf = self.far_buf[-n:]

    def _frame(self, x: np.ndarray) -> rtc.AudioFrame:
        return rtc.AudioFrame(_to_i16(x).tobytes(), SR, 1, F)

    def near(self, x: np.ndarray) -> np.ndarray:
        x = np.concatenate([self.near_rest, x.astype(np.float32)])
        n = len(x) // F * F
        self.near_rest = x[n:]
        out = np.empty(n, np.float32)
        for i in range(0, n, F):
            with self.lock:
                if len(self.far_buf) >= F:
                    f, self.far_buf = self.far_buf[:F], self.far_buf[F:]
                else:
                    f = np.zeros(F, np.float32)  # 扬声器没声音时送静音，保持两路时间对齐
            self.apm.process_reverse_stream(self._frame(f))
            self.apm.set_stream_delay_ms(self.delay_ms)
            fr = self._frame(x[i:i + F])
            self.apm.process_stream(fr)
            out[i:i + F] = np.frombuffer(fr.data, dtype=np.int16).astype(np.float32) / 32767
        return out
