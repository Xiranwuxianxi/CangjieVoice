"""拿电脑正在放的声音对照：放视频时只减视频、不减人；拿不到、没在放时跟原来一个点都不差。不碰声卡，不出声。"""
from __future__ import annotations

import ctypes as ct
import io
import os
import shutil
import subprocess
import sys
import tempfile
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
import macloop  # noqa: E402
import server  # noqa: E402
from settings_store import SettingsStore  # noqa: E402

SR = 16000
_blocked = mock.patch.object(macloop, "_child", side_effect=AssertionError("测试里不许真的录系统声音"))


def setUpModule():
    _blocked.start()      # 在用户的 Mac 上跑测试：绝不能建 tap、弹窗


def tearDownModule():
    _blocked.stop()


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

    def test_the_first_second_of_a_video(self):
        """真机上出过的错：视频刚响、还没开始录的那一两秒，里面的话被当成他说的。跨过去的长话照样分得清是谁。"""
        e, now = ready(), 100.0
        with mock.patch.object(loopback.time, "monotonic", lambda: now):
            e.src = SimpleNamespace(blind=(97.0, 0.0))
            self.assertTrue(e.only_playback(2 * SR, 0))              # 还没录到
            self.assertFalse(e.only_playback(4 * SR, 0))             # 视频响之前就开口了：是人
            e.src.blind = (97.0, 98.2)
            self.assertTrue(e.only_playback(int(2.5 * SR), int(1.4 * SR)))      # 录到以后只剩一点点，对照不出来
            with mock.patch.object(e.cleaner, "compare", return_value=(0.2, 0.2)) as f:
                self.assertFalse(e.only_playback(int(2.5 * SR), 0))      # 后面对得出来、不是视频：是人
                self.assertLess(f.call_args.args[1] - f.call_args.args[0], 1.8 * SR / loopback.B)
            with mock.patch.object(e.cleaner, "compare", return_value=(0.9, 0.9)):
                self.assertTrue(e.only_playback(int(2.5 * SR), 0))
            e.src = SimpleNamespace(blind=(0.0, 0.0))
            self.assertFalse(e.only_playback(2 * SR, 0))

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


_HELPER = """import sys, struct, threading, time, os
threading.Thread(target=lambda: (os.read(0, 1), open(sys.argv[1], "a").write("end "), os._exit(0)), daemon=True).start()
open(sys.argv[1], "a").write("start ")
if sys.argv[2] == "broken": os._exit(1)
while True:
    raw = struct.pack("<480f", *[float(sys.argv[2])] * 480)
    sys.stdout.buffer.write(struct.pack("<ddI", time.monotonic(), 48000.0, len(raw)) + raw)
    sys.stdout.buffer.flush()
    time.sleep(0.01)
"""


class FakeCoreAudio:
    """记下叫过什么，不碰真的声音系统。"""

    def __init__(self, fail_first=False):
        self.did, self.fail, self.proc, self.dicts = [], fail_first, None, []

    def __getattr__(self, name):
        def call(*a):
            self.did.append(name)
            if name in ("AudioHardwareCreateProcessTap", "AudioHardwareCreateAggregateDevice"):
                a[1]._obj.value = 70 + len(self.did)
            if name == "AudioDeviceCreateIOProcID":
                self.proc = a[1]
            if name == "AudioDeviceStart" and self.fail:
                self.fail = False
                return 1852797029
            return 0
        return call


@unittest.skipUnless(sys.platform == "darwin", "只有 Mac 上有")
class MacTests(unittest.TestCase):
    """全用假的：不建 tap，不录声音，不会弹窗。"""

    def setUp(self):
        self.m, self.dir = macloop, Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.log = self.dir / "log"
        self.log.touch()
        self.playing, self.status = False, (0, True)
        for name, fake in (("others_playing", lambda: self.playing), ("_status", lambda: self.status), ("_mark", lambda: self.dir / "mark")):
            p = mock.patch.object(macloop, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def helper(self, level="0.1"):
        p = mock.patch.object(self.m, "_child", lambda: subprocess.Popen([sys.executable, "-c", _HELPER, str(self.log), level], stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        p.start()
        self.addCleanup(p.stop)

    def until(self, ok, secs=8.0):
        end = time.monotonic() + secs
        while not ok() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(ok())

    def test_records_only_while_something_else_plays(self):
        self.helper()
        src, stop, got = self.m.MacSource(), threading.Event(), []
        src.LOOK, src.REST = 0.05, 0.5
        t = threading.Thread(target=src.run, args=(lambda x, rate, at: got.append((len(x), rate, at)), stop, lambda: None))
        t.start()
        time.sleep(0.4)
        self.assertEqual(self.log.read_text(), "")      # 没人放：什么都没开
        self.playing = True
        self.until(lambda: len(got) > 5)
        self.assertEqual(got[0][:2], (480, 48000))
        self.playing = False
        self.until(lambda: self.log.read_text() == "start end ")
        self.playing = True
        self.until(lambda: self.log.read_text() == "start end start ")
        stop.set()      # 收音关了：马上收
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.log.read_text(), "start end start end ")

    def test_no_permission_means_nothing_happens(self):
        self.playing = True
        for status, says in (((1, True), "no"), ((2, True), "ask"), ((2, False), "ask"), ((-1, False), "ask")):
            self.status = status
            self.assertEqual(self.m.state(), says)
            with self.assertRaises(OSError):      # 小进程一次都没开（_child 在这个文件里是堵死的）
                self.m.MacSource().run(None, threading.Event(), self.fail)
        with mock.patch.object(self.m, "others_playing", side_effect=OSError):
            self.assertEqual(self.m.state(), "old")
            self.assertEqual(self.m.ask(), "old")

    def test_a_helper_that_dies_is_reported(self):
        self.helper("broken")
        self.playing, src = True, self.m.MacSource()
        src.LOOK = 0.05
        with self.assertRaises(OSError):
            src.run(None, threading.Event(), lambda: None)

    def test_asks_once_and_only_when_not_answered(self):
        for status in ((0, False), (1, False)):      # 答过了：不再问（_child 是堵死的，开了就会报错）
            self.status = status
            self.m.ask()
        self.helper("0")      # 没给之前只有一片安静
        self.status = (2, False)
        threading.Timer(0.5, lambda: setattr(self, "status", (1, False))).start()
        self.assertEqual(self.m.ask(10), "no")
        self.assertEqual(self.log.read_text(), "start end ")
        self.assertFalse((self.dir / "mark").exists())      # 一片安静不能当成录得到

    def test_real_sound_counts_when_the_system_does_not_say(self):
        self.status = (2, True)
        self.assertEqual(self.m.state(), "ask")
        self.helper()
        self.assertEqual(self.m.ask(10), "yes")
        self.assertEqual(self.m.state(), "yes")
        self.status = (2, False)      # 后来录屏也关了：不能再去碰，免得又弹窗
        self.assertEqual(self.m.state(), "ask")

    def test_copies_everything_and_changes_nothing(self):
        d = self.m._description()
        self.assertTrue(d.isPrivate() and d.isMono() and d.isExclusive())
        self.assertEqual((d.isMuted(), list(d.processes())), (0, []))      # 0 = 照常放出来；一个都不排除

    def record(self, ca, mic=False):
        """拿假的声音系统走一遍小进程。返回 (写出来的, 建临时设备用的说明)。"""
        f = self.m._Format(rate=48000.0, kind=0x6C70636D, flags=9, packet=4, frames=1, frame=4, channels=1, bits=32)
        read = lambda obj, sel, scope="glob": bytes(f) if sel == "tfmt" else b"\1\0\0\0" if sel == "stm#" and mic else b""
        made = []
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        out = io.BytesIO()
        raw = np.full(4, 0.5, np.float32)

        def play():
            self.until(lambda: "AudioDeviceStart" in ca.did and not ca.fail)
            b = self.m._Buffers(1, self.m._Buffer(1, raw.nbytes, raw.ctypes.data))
            ca.proc(0, None, ct.byref(b), ct.byref(self.m._Stamp(host=24000000, flags=2)), None, None, None)
            os.close(w)      # 服务没了
        with mock.patch.multiple(self.m, _ca=lambda: (ca, None), _read=read, _now=lambda: 5, _name=lambda *a: "speaker-uid",
                                 _dictionary=lambda stack, d: made.append(d) or ct.c_void_p()):
            threading.Thread(target=play, daemon=True).start()
            self.m._hear(out, open(r, "rb", closefd=False))
        return out.getvalue(), made

    def test_everything_is_removed_in_order(self):
        ca = FakeCoreAudio()
        out, made = self.record(ca)
        (_, rate, raw), = self.m._packets(io.BytesIO(out))
        self.assertEqual((rate, np.frombuffer(raw, "<f4").tolist()), (48000.0, [0.5] * 4))
        self.assertEqual(ca.did[-4:], ["AudioDeviceStop", "AudioDeviceDestroyIOProcID", "AudioHardwareDestroyAggregateDevice", "AudioHardwareDestroyProcessTap"])
        self.assertEqual((made[0]["private"], "subdevices" in made[0]), (1, False))

    def test_needs_the_speaker_on_some_macs_but_never_opens_a_microphone(self):
        ca = FakeCoreAudio(fail_first=True)
        _, made = self.record(ca)
        self.assertEqual([d.get("subdevices") for d in made], [None, [{"uid": "speaker-uid"}]])
        self.assertEqual(ca.did.count("AudioHardwareCreateAggregateDevice"), ca.did.count("AudioHardwareDestroyAggregateDevice"))
        ca = FakeCoreAudio(fail_first=True)
        with self.assertRaises(OSError):
            self.record(ca, mic=True)
        self.assertEqual(ca.did[-1], "AudioHardwareDestroyProcessTap")

    def test_only_our_own_leftovers_are_removed(self):
        gone = mock.Mock()
        names = {1: "BuiltInSpeaker", 2: self.m.OURS + "999999999", 3: f"{self.m.OURS}{os.getpid()}"}
        with mock.patch.multiple(self.m, _ca=lambda: (gone, None), _name=lambda dev, sel: names[dev],
                                 _read=lambda *a: b"".join(i.to_bytes(4, "little") for i in names)):
            self.m._sweep()
        self.assertEqual([c.args[0].value for c in gone.AudioHardwareDestroyAggregateDevice.call_args_list], [2])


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
        s.settings.update({"preferences": {"ignore_playback": True}})      # Mac 上没设过算关着
        s._hear_computer(True), s._hear_computer(False)
        with mock.patch.dict(server.os.environ, {"AV_LOOPBACK": "0"}):
            s._hear_computer(True)
        self.assertEqual([c.args[0] for c in s.aec.listen.call_args_list], [True, False, False])
        s.aec.listen.reset_mock()
        s.mic_stream = object()      # 收音开着：设置里一关马上不拿，再打开马上接着拿
        s.settings_payload = dict
        s._ask_mac_sound = lambda: None      # Mac 上打开时会去问系统，测试里不问
        s.apply_settings({"preferences": {"ignore_playback": False}})
        s.apply_settings({"preferences": {"ignore_playback": True}})
        self.assertEqual([c.args[0] for c in s.aec.listen.call_args_list], [False, True])
        s.mic_stream = None
        s._hear_computer(False)
        s.aec, s.settings = None, SettingsStore(persist=False)      # 关了回声消除：什么都不做
        s._hear_computer(True)
        self.assertFalse(s._only_computer(0, 1))

    def test_a_mac_asks_once_when_switched_on(self):
        s, asked = self.service(False), threading.Event()
        s.settings_payload, s.mic_stream = dict, object()
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(macloop, "ask", asked.set), mock.patch.object(macloop, "state", lambda: "no"):
            self.assertEqual((s._wants_computer(), s._mac_sound()), (False, ""))      # 没设过就是关着，什么都不问
            s._hear_computer(True)
            s.aec.listen.assert_called_once_with(False)
            s.apply_settings({"preferences": {"ignore_playback": False}})
            self.assertFalse(asked.is_set())
            s.apply_settings({"preferences": {"ignore_playback": True}})
            self.assertTrue(asked.wait(3))
            end = time.monotonic() + 3
            while s.asking_sound and time.monotonic() < end:
                time.sleep(0.01)
            asked.clear()
            s.apply_settings({"preferences": {"ignore_playback": True}})      # 再存一次别的设置：不再问
            time.sleep(0.1)
            self.assertEqual((asked.is_set(), s._mac_sound()), (False, "no"))
        with mock.patch.object(sys, "platform", "win32"):
            s.settings = SettingsStore(persist=False)
            self.assertTrue(s._wants_computer())


if __name__ == "__main__":
    unittest.main()
