"""拿电脑正在放的声音对照：放视频时只减视频、不减人；拿不到、没在放时跟原来一个点都不差。不碰声卡，不出声。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aec  # noqa: E402
import loopback  # noqa: E402
import server  # noqa: E402

SR = 16000


def voice(seed: int, secs: float) -> np.ndarray:
    """像说话的声音：几个会滑动的泛音，一个字一个字地响。"""
    rng, n = np.random.default_rng(seed), int(secs * SR)
    at, step = np.arange(n) / SR, np.arange(0, secs + 0.2, 0.16)
    f0 = np.interp(at, step, rng.uniform(110, 260, len(step)))
    loud = np.interp(at, step, rng.uniform(0, 1, len(step)) ** 2)
    ph = 2 * np.pi * np.cumsum(f0) / SR
    tone = [np.interp(at, step, rng.uniform(0, 1, len(step))) for _ in range(20)]
    x = sum(g * np.sin(k * ph) / k ** 0.5 for k, g in enumerate(tone, 1)) + 0.3 * rng.normal(0, 1, n)
    return (x * loud * 0.08 / np.sqrt(np.mean((x * loud) ** 2))).astype(np.float32)


def in_room(x: np.ndarray, delay: int = 1200) -> np.ndarray:
    rng = np.random.default_rng(3)
    h = np.concatenate([np.zeros(delay), [1.0], rng.normal(0, 0.1, 2400) * np.exp(-np.arange(2400) / 500)])
    n = 1 << int(np.ceil(np.log2(len(x) + len(h))))
    return np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(h, n), n)[:len(x)].astype(np.float32)


def ready() -> loopback.Listener:
    e = loopback.Listener(source=lambda: None)
    e.live = True
    return e


def go(e, mic, played=None, look=None):
    """跟真的一样一块一块地来；look(到第几个点了) 在每块之后叫一次。"""
    out = []
    for i in range(0, len(mic) - 511, 512):
        if played is not None:
            e.heard(played[i:i + 512], SR, 1.0 + i / SR)
        e.far_cap(SR // 2)
        out.append(e.near(mic[i:i + 512]))
        if look:
            look(i + 512)
    return np.concatenate(out)


loud = lambda x: float(np.sqrt(np.mean(np.square(x))) + 1e-9)      # noqa: E731


class SameAsBefore(unittest.TestCase):
    def setUp(self):
        self.mic = voice(1, 4) + np.random.default_rng(0).normal(0, 1e-3, 4 * SR).astype(np.float32)
        self.was = go(aec.EchoCanceller(), self.mic)

    def test_no_way_to_hear_the_computer(self):
        e = loopback.Listener(source=lambda: None)
        e.listen(True)
        np.testing.assert_array_equal(go(e, self.mic), self.was)
        self.assertFalse(e.only_playback(SR, 0))
        e.listen(False)

    def test_computer_is_silent(self):
        for played in (None, np.zeros_like(self.mic)):
            np.testing.assert_array_equal(go(ready(), self.mic, played), self.was)

    def test_own_voice_still_goes_the_old_way(self):
        a, b, own = aec.EchoCanceller(), loopback.Listener(source=lambda: None), voice(5, 4)
        for i in range(0, 3 * SR, 512):
            a.far(own[i:i + 512]), b.far(own[i:i + 512])
            np.testing.assert_array_equal(a.near(self.mic[i:i + 512]), b.near(self.mic[i:i + 512]))

    def test_only_the_assistant_talks(self):
        """电脑放的只有助手自己的声音：跟原来一个点都不差。"""
        a, b, own = aec.EchoCanceller(), ready(), np.concatenate([voice(5, 2), np.zeros(SR, np.float32), voice(6, 1)])
        late = np.concatenate([np.zeros(3000, np.float32), own])      # 交给声卡以后过一会儿才真的放出来
        for i in range(0, 4 * SR - 511, 512):
            a.far(own[i:i + 512]), b.far(own[i:i + 512])
            b.heard(late[i:i + 512], SR, 0.0)
            np.testing.assert_array_equal(a.near(self.mic[i:i + 512]), b.near(self.mic[i:i + 512]))


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.video = voice(2, 12)
        self.echo = in_room(self.video) + np.random.default_rng(1).normal(0, 3e-4, 12 * SR).astype(np.float32)

    def test_video_goes_and_the_person_stays(self):
        me, a, b = voice(7, 12), 8 * SR, 10 * SR
        me[:a], me[b:] = 0, 0
        said = {}
        e = ready()

        def look(i):
            if i // 512 == 7 * SR // 512:
                said["video"] = e.only_playback(2 * SR, 0)
            if i // 512 == b // 512:
                said["person"] = e.only_playback(2 * SR, 0)
        out = go(e, self.echo + me, self.video, look)
        self.assertLess(loud(out[5 * SR:7 * SR]), 0.12 * loud(self.echo[5 * SR:7 * SR]))      # 视频声剩不到一成
        self.assertGreater(loud(out[a:b]), 0.5 * loud(me[a:b]))
        self.assertEqual(said, {"video": True, "person": False})

    def test_someone_talks_while_the_computer_plays_into_headphones(self):
        """戴着耳机：电脑在放，麦克风里没有。人说的话一句都不能丢。"""
        me, e, got = voice(7, 12), ready(), []
        out = go(e, me, self.video, lambda i: got.append(e.only_playback(2 * SR, 0)) if i > 3 * SR else None)
        self.assertFalse(any(got))
        np.testing.assert_array_equal(out, go(aec.EchoCanceller(), me))      # 跟电脑没在放一样

    def test_clocks_that_run_at_different_speeds(self):
        fast = aec.Resampler(SR * (1 + 1.2e-4), SR)
        heard = np.concatenate([fast(self.video[i:i + SR]) for i in range(0, len(self.video), SR)])
        e = ready()
        out = go(e, self.echo[:len(heard)], heard)
        self.assertAlmostEqual(e.pace * 1e6, 120, delta=25)
        self.assertLess(loud(out[10 * SR:11 * SR]), 0.15 * loud(self.echo[10 * SR:11 * SR]))

    def test_paused_and_played_again_still_lines_up(self):
        """Windows 上没声音时系统一个包都不给：再放的时候不能重新学一遍。"""
        video, mic, e = self.video.copy(), None, ready()
        video[6 * SR:9 * SR] = 0
        mic, out = in_room(video), []
        for i in range(0, len(mic) - 511, 512):
            if not 6 * SR <= i < 9 * SR - 700:
                e.heard(video[i:i + 512], SR, 1.0 + i / SR)
            out.append(e.near(mic[i:i + 512]))
        out = np.concatenate(out)
        self.assertLess(loud(out[9 * SR + 4000:10 * SR]), 0.2 * loud(mic[9 * SR + 4000:10 * SR]))

    def test_reference_a_little_late(self):
        """真机上量到过：麦克风比回录还早 0.013 秒。让麦克风等一下就减得掉；视频一停就不再等。"""
        video = np.concatenate([self.video[:10 * SR], np.zeros(2 * SR, np.float32)])
        mic = np.concatenate([in_room(video, 0)[214:], np.zeros(214, np.float32)])
        e = ready()
        out = go(e, mic, video)
        self.assertLess(loud(out[7 * SR:9 * SR]), 0.15 * loud(mic[7 * SR:9 * SR]))
        self.assertEqual((e.hold, len(e.rest)), (0, 0))
        self.assertEqual(len(out), len(mic) // 512 * 512)


class CaptureTests(unittest.TestCase):
    def wait(self, ok, secs=3.0):
        end = time.monotonic() + secs
        while not ok() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(ok())

    def test_only_while_listening_and_nothing_is_left(self):
        class Fake(loopback.Source):
            ran = threading.Event()
            over = threading.Event()

            def run(self, give, stop, ready):
                ready()
                while not stop.wait(0.005):
                    give(np.full(480, 0.1, np.float32), 48000, time.perf_counter())
                    self.ran.set()
                give(np.full(480, 0.1, np.float32), 48000, time.perf_counter())
                self.over.set()
        e = loopback.Listener(source=Fake)
        time.sleep(0.05)
        self.assertFalse(Fake.ran.is_set())
        e.listen(True)
        self.assertTrue(Fake.ran.wait(3))
        self.wait(lambda: e.live and len(e.play) == e.MAX)      # 没人取也只留半秒
        for _ in range(40):
            e.near(np.zeros(512, np.float32))
        e.listen(False)
        self.assertTrue(Fake.over.wait(3))
        self.assertFalse(e.live or len(e.play) or e.cleaner.refs.any() or e.cleaner.X.any() or e.cleaner.log.any())

    def test_failure_changes_nothing(self):
        class Broken(loopback.Source):
            def run(self, give, stop, ready):
                raise OSError("no device")
        e = loopback.Listener(source=Broken)
        e.listen(True)
        self.wait(lambda: e.error)
        x = voice(1, 1)
        np.testing.assert_array_equal(go(e, x), go(aec.EchoCanceller(), x))
        e.listen(False)

    def test_a_long_stall_does_not_leave_it_behind(self):
        e, x = ready(), voice(2, 8)
        e.heard(x[:6000], SR, 0.0)      # 一下子攒了很多
        for i in range(0, len(x) - 511, 512):
            e.heard(x[i:i + 512], SR, 0.0)
            e.near(x[i:i + 512])
        self.assertLess(len(e.play), 1600)


class ServiceTests(unittest.TestCase):
    """接在语音服务里：只有电脑在放的那一句不往下走，别的照旧。"""

    def service(self, only):
        s = object.__new__(server.VoiceService)
        s.init_state(SimpleNamespace(out="", speed=1.0, barge_in=False, port=8765, no_history=True), realtime=False)
        s.aec = mock.Mock(near=lambda x: x, only_playback=mock.Mock(return_value=only))
        s.player = SimpleNamespace(busy=lambda *a: False, paused=False, stop=lambda: None, resume=lambda: None)
        s.barge_vad = s.early_vad = None
        s.ducker, s.emit, s.submit_segment = mock.MagicMock(), mock.Mock(), mock.Mock()
        segs = [SimpleNamespace(start=1000, samples=np.ones(8000, np.float32))]
        s.vad = SimpleNamespace(accept_waveform=lambda x: None, is_speech_detected=lambda: False,
                                front=segs[0], empty=lambda: s.ring.total < 12000 or not segs, pop=segs.pop)
        for _ in range(30):
            s.process_chunk(np.zeros(512, np.float32), 0.0)
        return s

    def test_playback_goes_no_further(self):
        s = self.service(True)
        s.submit_segment.assert_not_called()
        s.emit.assert_any_call("ignored", why="playback")
        begin, end = s.aec.only_playback.call_args.args
        self.assertEqual(begin - end, 8000)

    def test_a_person_goes_on(self):
        self.service(False).submit_segment.assert_called_once()

    def test_follows_the_microphone_and_can_be_turned_off(self):
        s = self.service(False)
        s._hear_computer(True), s._hear_computer(False)
        with mock.patch.dict(server.os.environ, {"AV_LOOPBACK": "0"}):
            s._hear_computer(True)
        self.assertEqual([c.args[0] for c in s.aec.listen.call_args_list], [True, False, False])
        s.aec.listen.reset_mock()
        s.mic_stream = object()      # 收音开着：设置里一关马上不拿，再打开马上接着拿
        s.apply_settings({"preferences": {"ignore_playback": False}})
        s.apply_settings({"preferences": {"ignore_playback": True}})
        self.assertEqual([c.args[0] for c in s.aec.listen.call_args_list], [False, True])
        s.mic_stream = None
        s._hear_computer(False)
        s.aec = None      # 关了回声消除：什么都不做
        s._hear_computer(True)
        self.assertFalse(s._only_computer(0, 1))


if __name__ == "__main__":
    unittest.main()
