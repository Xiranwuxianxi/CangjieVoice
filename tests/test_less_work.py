"""没人用的时候少干活：结果得和原来一模一样。"""
import queue
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fast_chat  # noqa: E402
from desktop.backends.base import DoubleTapDetector, EscWatch  # noqa: E402


def until(ok, seconds=5.0):
    end = time.monotonic() + seconds
    while not ok() and time.monotonic() < end:
        time.sleep(0.005)
    return ok()


class EscWatchTests(unittest.TestCase):
    def setUp(self):
        self.now, self.looks, self.pressed = 0.0, 0, False
        self.esc = DoubleTapDetector()
        self.w = EscWatch(self.esc, clock=lambda: self.now)
        self.addCleanup(self.w.off)

    def down(self):
        self.looks += 1
        return self.pressed

    def test_rests_when_nothing_is_being_done(self):
        self.w.on(self.down)
        self.assertTrue(until(lambda: self.looks > 2))
        self.now += EscWatch.IDLE + 1
        self.assertTrue(until(lambda: not self.w.watching()))
        n = self.looks
        time.sleep(0.08)
        self.assertEqual(self.looks, n)

    def test_keeps_watching_while_someone_asks(self):
        self.w.on(self.down)
        for _ in range(5):      # 等一件久的事：一直没动手，但一直在问喊停了没有
            self.now += EscWatch.IDLE - 1
            self.w.asked()
            time.sleep(0.03)
            self.assertTrue(self.w.watching())

    def test_double_tap_still_stops_after_a_rest(self):
        self.w.on(self.down)
        self.now += EscWatch.IDLE + 1
        self.assertTrue(until(lambda: not self.w.watching()))
        self.w.asked()
        for self.pressed in (True, False, True):
            n = self.looks
            self.assertTrue(until(lambda: self.looks > n + 1))
        self.assertTrue(self.esc.triggered)

    def test_never_starts_before_the_first_action(self):
        self.w.asked()
        self.assertFalse(self.w.watching())

    def test_off_means_off(self):
        self.w.on(self.down)
        self.w.off()
        self.assertTrue(until(lambda: not self.w.watching()))
        self.w.asked()
        self.assertFalse(self.w.watching())


class SilenceTests(unittest.TestCase):
    def test_silence_comes_out_the_same_without_the_work(self):
        """没在播的时候不算了：输出、块与块之间的接头，都得和老老实实算一样。"""
        from aec import Resampler

        def honest(r, x):
            buf = np.concatenate([r.rest, np.asarray(x, np.float32)])
            n = max(0, int(np.ceil((len(buf) - r.TAPS // 2 - r.at) / r.step)))
            pos = r.at + np.arange(n) * r.step
            whole = pos.astype(np.int64)
            idx = whole[:, None] + np.arange(r.TAPS)[None, :] - r.TAPS // 2 + 1
            out = np.einsum("ij,ij->i", buf[idx], r.table[np.rint((pos - whole) * r.PHASES).astype(np.int64)]) if n else np.zeros(0, np.float32)
            drop = max(0, int(r.at + n * r.step) - r.TAPS // 2)
            r.rest, r.at = buf[drop:], r.at + n * r.step - drop
            return out.astype(np.float32)

        g = np.random.default_rng(7)
        for sr in (16000, 22050, 24000, 44100, 48000):
            a, b = Resampler(sr, 16000), Resampler(sr, 16000)
            for i in range(400):
                k = int(g.choice([512, 512, 1, 7, 900]))
                x = np.zeros(k, np.float32) if i // 20 % 2 else g.normal(0, 0.1, k).astype(np.float32)
                p, q = a(x), honest(b, x)
                self.assertEqual(p.dtype, q.dtype)
                np.testing.assert_array_equal(p, q)
                self.assertEqual(a.at, b.at)


class LoadLessTests(unittest.TestCase):
    def test_package_brings_in_only_what_is_asked(self):
        code = ("import sys, desktop, desktop.notepads; heavy = [m for m in sys.modules if m.startswith('desktop.') and m != 'desktop.notepads'];"
                "assert not heavy, heavy; [getattr(desktop, n) for n in desktop.__all__]; from desktop import *; from desktop import deepseek;"
                "assert desktop.create_backend is desktop.backends.create_backend")
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(done.returncode, 0, done.stderr)


class FakeReaderProcess:
    """假的认字进程：来一行答一行。"""
    made = []

    def __init__(self, *_a, **_k):
        self.lines, self.code, self.stdout, self.stdin = queue.Queue(), None, self, self
        self.lines.put(b'{"ready":true}\n')
        self.made.append(self)

    def readline(self):
        return self.lines.get()

    def write(self, _b):
        self.lines.put(b'{"lines":[[["ok",1,2,3,4]]]}\n')

    def flush(self):
        pass

    def poll(self):
        return self.code

    def kill(self):
        self.code = 1
        self.lines.put(b"")


class ReaderRestTests(unittest.TestCase):
    def test_reader_rests_when_unused_and_comes_back(self):
        from desktop import ocr
        FakeReaderProcess.made = made = []
        page = np.zeros((40, 80, 3), np.uint8)
        with mock.patch.object(ocr.subprocess, "Popen", FakeReaderProcess), mock.patch.object(ocr.ScreenReader, "REST", 1.0):
            r = ocr.ScreenReader()
            r._native, r.disabled = None, False
            first = r.read(page)
            for _ in range(5):      # 一直有人用：不许关
                time.sleep(0.3)
                self.assertEqual(r.read(page), first)
            self.assertEqual((len(made), made[0].code), (1, None))
            self.assertTrue(until(lambda: made[0].code is not None))
            self.assertEqual(r.read(page), first)      # 再要用时现开一个，认出来的一样
            self.assertEqual((len(made), r.disabled), (2, False))
            r.wake()      # 开着的不动
            self.assertEqual(len(made), 2)
            r.close()
            brain = mock.Mock()
            brain._desktop_runner.aimer.reader = r
            fast_chat.HeadStart(brain, "http://127.0.0.1:1").used()      # 有话交过来：不等要认字，先开好
            self.assertTrue(until(lambda: len(made) == 3))
            r.close()


class ThreadTests(unittest.TestCase):
    def test_as_many_as_real_cores_but_never_more_than_four(self):
        import engine
        self.assertEqual([engine.threads(n) for n in (1, 2, 4, 6, 16)], [1, 2, 4, 4, 4])
        self.assertIn(engine.threads(), (1, 2, 3, 4))


class LateVoiceTests(unittest.TestCase):
    """听的先好就先听着；嗓子后到，要出声时等它。"""

    def late(self, make, lost=None):
        import talk
        with mock.patch.object(talk, "Voice", make):
            v = talk.LateVoice("matcha-zh-en", 2, None, lost=lost or (lambda e: None))
            time.sleep(0.05)
            return v

    def test_opens_at_once_and_speaks_when_it_arrives(self):
        go = threading.Event()

        def slow(*_):
            go.wait(5)
            return mock.Mock(sr=16000, say=lambda s, speed: (s, speed))
        v, said = self.late(slow), []
        self.assertEqual((v.sr, v.engine_name), (16000, "matcha-zh-en"))
        t = threading.Thread(target=lambda: said.append(v.say("你好", 1.1)))
        t.start()
        t.join(0.1)
        self.assertEqual(said, [])
        go.set()
        t.join(5)
        self.assertEqual(said, [("你好", 1.1)])

    def test_never_silently_mute(self):
        for make in (mock.Mock(side_effect=OSError("坏了")), lambda *_: mock.Mock(sr=22050)):      # 载不进来，或者采样率跟说好的不一样
            lost = []
            v = self.late(make, lost.append)
            self.assertRaises(RuntimeError, v.say, "你好", 1.0)
            self.assertEqual(len(lost), 1)

    def test_ears_first_when_models_load_one_by_one(self):
        import talk
        from concurrent.futures import Future
        for one, early in ((True, False), (False, True)):
            made, ears = threading.Event(), Future()
            with mock.patch.object(talk, "Voice", lambda *_: made.set() or mock.Mock(sr=16000)), mock.patch.object(talk.engine, "one_by_one", return_value=one):
                v = talk.LateVoice("matcha-zh-en", 2, None, ears)
                self.assertEqual(made.wait(0.3), early)
                ears.set_exception(OSError("识别的模型坏了"))      # 识别没载成也不能一直等下去
                v.ready()

    def test_other_voices_wait_as_before(self):
        import talk
        with mock.patch.object(talk, "Voice", return_value="载好了的"):
            self.assertEqual(talk.open_voice("kokoro", 2, None), "载好了的")


if __name__ == "__main__":
    unittest.main()
