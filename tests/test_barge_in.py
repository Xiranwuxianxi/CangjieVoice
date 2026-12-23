"""插话：一听到你开口就先闭嘴；真插话就停，咳一声就接着说；不抢你的话。纯离线，不出声。"""
from __future__ import annotations

import os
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
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import server  # noqa: E402
import talk  # noqa: E402
from aec import Resampler  # noqa: E402

SR = 16000


def make_player(sr=1000):
    p = object.__new__(talk.Player)
    p.sr, p.buf, p.lock, p.on_played = sr, np.zeros(0, np.float32), threading.Lock(), None
    p.volume, p.last_audio, p.out_path, p.rec = 1.0, -9.0, "", []
    return p


def play(p, n):
    out = np.zeros((n, 1), np.float32)
    p._cb(out, n, None, None)
    return out[:, 0]


class FakeVad:
    hot = False

    def accept_waveform(self, x): pass
    def is_speech_detected(self): return self.hot
    def empty(self): return True


def make_svc():
    svc = object.__new__(server.VoiceService)
    svc.init_state(SimpleNamespace(out="", speed=1.15, barge_in=False, port=8765, no_history=True), realtime=False)
    svc.vad, svc.barge_vad, svc.early_vad = FakeVad(), FakeVad(), None
    svc.aec = SimpleNamespace(far_cap=lambda n: None, near=lambda c: c, far=lambda x: None)
    svc.voice, svc.player, svc.events = SimpleNamespace(sr=1000), make_player(), []
    svc.emit = lambda kind, **kw: svc.events.append(kind)
    svc.ducker = mock.MagicMock()
    return svc


class PlayerTests(unittest.TestCase):
    def test_pause_is_silent_and_resume_steps_back_a_little(self):
        p = make_player()
        p.push(np.arange(1, 1001, dtype=np.float32) / 2000)
        play(p, 400)
        p.pause()
        self.assertFalse(play(p, 300).any())
        self.assertTrue(p.busy(0))                       # 没说完，还算在说
        p.resume()
        self.assertAlmostEqual(float(play(p, 1)[0]) * 2000, 400 - 60 + 1, places=2)

    def test_stop_forgets_everything(self):
        p = make_player()
        p.push(np.ones(1000, np.float32))
        play(p, 400)
        p.pause()
        p.stop()
        p.resume()
        self.assertFalse(play(p, 300).any())
        p.push(np.full(10, 0.5, np.float32))             # 下一句照常出声，前面不带上一句的尾巴
        self.assertEqual(float(play(p, 1)[0]), 0.5)

    def test_never_stuck_in_silence(self):
        p = make_player()
        p.push(np.ones(1000, np.float32) * 0.5)
        p.pause()
        for _ in range(7):
            last = play(p, 1000)
        self.assertTrue(last.any())


class HushTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.now = make_svc(), 100.0
        self.svc.speaking_agent = "CangjieVoice"
        self.svc.player.push(np.ones(100000, np.float32) * 0.1)

    def feed(self, seconds, hot, rms):
        self.svc.barge_vad.hot = hot
        for _ in range(int(round(seconds / 0.05))):
            self.now += 0.05
            self.svc.process_chunk(np.full(int(SR * 0.05), rms, np.float32), self.now)

    def test_quiet_at_once_then_stops_for_real(self):
        self.feed(0.1, True, 0.03)
        self.assertTrue(self.svc.player.paused)
        self.assertFalse(self.svc.interrupt.is_set())
        self.feed(0.5, True, 0.03)
        self.assertTrue(self.svc.interrupt.is_set())
        self.assertEqual(len(self.svc.player.buf), 0)

    def test_cough_goes_on_talking(self):
        self.feed(0.15, True, 0.03)
        self.assertTrue(self.svc.player.paused)
        self.feed(0.6, False, 0.0)
        self.assertFalse(self.svc.player.paused)
        self.assertFalse(self.svc.interrupt.is_set())
        self.assertGreater(len(self.svc.player.buf), 0)

    def test_leftover_echo_is_not_a_person(self):
        self.feed(0.1, True, 0.002)                      # 漏了一点回声：停一下
        self.assertTrue(self.svc.player.paused)
        self.feed(0.6, True, 0.0001)                     # 自己一停，就什么都没有了
        self.assertFalse(self.svc.interrupt.is_set())
        self.assertFalse(self.svc.player.paused)
        self.feed(0.3, True, 0.002)                      # 马上又来一次：不再一卡一卡
        self.assertFalse(self.svc.player.paused)

    def play_out_loud(self, seconds, leak, hot=True, rms=None):
        """喇叭里放着 0.1 大小的声音，麦克风里剩下 leak 成。"""
        for _ in range(int(round(seconds / 0.05))):
            self.svc.far_rms.append((self.now + 0.05, 0.1))
            self.feed(0.05, hot, 0.1 * leak if rms is None else rms)

    def test_own_voice_in_a_loud_room_does_not_stop_it(self):
        """第一次真人用时一句话停了好几次：它自己的声音漏回麦克风，被当成有人开口。"""
        self.play_out_loud(1.0, 0.08, hot=False)         # 先知道自己的声音会漏回来多少
        self.play_out_loud(3.0, 0.08)
        self.assertNotIn("hush", self.svc.events)
        self.assertFalse(self.svc.interrupt.is_set())
        self.play_out_loud(0.1, 0, rms=0.03)             # 真有人开口，比漏回来的响
        self.assertTrue(self.svc.player.paused)
        self.feed(0.5, True, 0.03)
        self.assertTrue(self.svc.interrupt.is_set())

    def test_waits_for_recognition_before_going_on(self):
        self.feed(0.15, True, 0.03)
        self.svc.asr_q.put((0, 0, None))
        self.feed(1.0, False, 0.0)
        self.assertTrue(self.svc.player.paused)

    def test_mute_lets_it_go_on(self):
        self.feed(0.1, True, 0.03)
        self.svc.muted = True
        self.feed(0.05, True, 0.03)
        self.assertFalse(self.svc.player.paused)

    def test_interrupt_flag_is_up_before_the_sound_is_cleared(self):
        seen = []
        self.svc.player.stop = lambda: seen.append(self.svc.interrupt.is_set())
        self.svc.trigger_interrupt("vad")
        self.assertEqual(seen, [True])


class HeardTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_svc()
        self.svc.speaking_agent, self.svc.say_text = "CangjieVoice", "今天的天气不错适合出门"
        self.svc.player.push(np.ones(1000, np.float32))
        self.seg = np.full(SR, 0.05, np.float32)

    def test_understood_words_stop_it(self):
        self.svc.got_speech(self.seg, 0.3, ready="不是这个换一个")
        self.assertTrue(self.svc.interrupt.is_set())
        self.assertEqual(len(self.svc.player.buf), 0)

    def test_its_own_words_do_not(self):
        self.svc.got_speech(self.seg, 0.3, ready="天气不错适合出门")
        self.assertFalse(self.svc.interrupt.is_set())


class YieldTests(unittest.TestCase):
    def setUp(self):
        self.svc = make_svc()
        self.svc._synth_piece = lambda p: np.ones(20, np.float32) * 0.1
        self.svc.player = SimpleNamespace(pushed=[], push=lambda x: self.svc.player.pushed.append(x), stop=lambda: None,
                                          busy=lambda tail=0.3: False, paused=False)

    def run_say(self, during):
        self.svc.user_speaking = True
        box = {}
        t = threading.Thread(target=lambda: box.update(self.svc.say("CangjieVoice", "好了。")))
        t.start()
        time.sleep(0.15)
        self.assertEqual(self.svc.player.pushed, [])     # 他在说：一声不吭
        during()
        self.svc.user_speaking = False
        t.join(3)
        return box

    def test_waits_until_you_finish(self):
        self.assertFalse(self.run_say(lambda: None)["interrupted"])
        self.assertTrue(self.svc.player.pushed)

    def test_drops_the_stale_line_but_still_shows_it(self):
        r = self.run_say(lambda: setattr(self.svc, "words_n", self.svc.words_n + 1))
        self.assertTrue(r["interrupted"])
        self.assertEqual(self.svc.player.pushed, [])
        self.assertIn("agent", self.svc.events)

    def test_does_not_wait_forever(self):
        self.svc.user_speaking = True
        with mock.patch.object(server, "YIELD_MAX", 0.1):
            self.assertTrue(self.svc._yield_to_user("好了。"))


class ResamplerTests(unittest.TestCase):
    def test_no_samples_lost(self):
        """每块少半个采样，一分钟就差出几十毫秒，回声就对不上了。"""
        r, x = Resampler(22050, SR), np.sin(np.arange(22050 * 4) * 2 * np.pi * 440 / 22050).astype(np.float32)
        y = np.concatenate([r(x[i:i + 512]) for i in range(0, len(x), 512)])
        self.assertLessEqual(abs(len(y) - SR * 4), 32)
        self.assertAlmostEqual(float(np.abs(y[1000:-1000]).max()), 1.0, places=2)


if __name__ == "__main__":
    unittest.main()
