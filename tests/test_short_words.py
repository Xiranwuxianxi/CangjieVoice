"""安静一阵以后说很短的词，也听得见；咳一声、椅子响，不当成话。纯离线，不载模型。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine  # noqa: E402
import server  # noqa: E402
from tests.test_barge_in import FakeVad, make_svc  # noqa: E402

SR = 16000


class DullVad:
    """学断句器的毛病：听了十秒以上安静就迟钝，再有人声也认不出。响的（0.1）是人声，连着 0.3 秒不响算说完。"""

    def __init__(self):
        self.resets, self.out = 0, []
        self._clear()

    def _clear(self):
        self.n = self.still = self.gap = 0
        self.start = None

    def reset(self):
        self.resets += 1
        self._clear()

    def accept_waveform(self, x):
        loud = np.abs(x).max() > 0.05
        self.still = 0 if loud and self.still < 10 * SR else self.still + len(x)
        if loud and self.still == 0:
            self.gap = 0
            self.start = self.n if self.start is None else self.start
        elif self.start is not None:
            self.gap += len(x)
            if self.gap >= 0.3 * SR:
                self.out.append(SimpleNamespace(start=self.start, samples=[0.1] * (self.n + len(x) - self.gap - self.start)))
                self.start = None
        self.n += len(x)

    def is_speech_detected(self): return self.start is not None
    def empty(self): return not self.out
    front = property(lambda self: self.out[0])
    def pop(self): self.out.pop(0)


def feed(vad, seconds, loud=False):
    got = []
    for _ in range(round(seconds * SR / 512)):
        vad.accept_waveform(np.full(512, 0.1 if loud else 0.0, np.float32))
        while not vad.empty():
            got.append((vad.front.start, len(vad.front.samples)))
            vad.pop()
    return got


class FreshTests(unittest.TestCase):
    def test_hears_a_word_after_a_long_silence(self):
        for wait in (0.5, 3, 15, 61.3):
            vad = engine.FreshVad(DullVad())
            feed(vad, wait)
            at = vad.fed
            got = feed(vad, 0.4, True) + feed(vad, 0.5)
            self.assertEqual([g[0] for g in got], [at], wait)      # 位置还是从头算的，前面补的那 0.3 秒才取得对

    def test_never_in_the_middle_of_a_sentence(self):
        vad = engine.FreshVad(DullVad())
        feed(vad, 1)
        self.assertEqual(feed(vad, 30, True), [])
        self.assertEqual(vad.vad.resets, 0)
        self.assertEqual(len(feed(vad, 5)), 1)      # 清完补听的是最近半秒，不会把刚说完的又断出来一遍

    def test_left_alone_while_it_is_talking(self):
        vad = engine.FreshVad(DullVad())
        vad.hold = True
        feed(vad, 9)
        self.assertEqual(vad.vad.resets, 0)


class ShortTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.now, self.jobs, self.got = make_svc(), 100.0, [], []
        self.svc.start_asr_worker = lambda: None
        self.svc.early_vad = FakeVad()
        self.svc.got_speech = lambda seg, waited, ended_at=None, ready=None, sure=False: self.got.append(ready)
        self.svc.asr_q = SimpleNamespace(put=lambda j: self.jobs.append(j[2]), empty=lambda: True, unfinished_tasks=0)

    def feed(self, seconds, rms=0.0):
        for _ in range(round(seconds * SR / 512)):
            self.now += 0.032
            self.svc.process_chunk(np.full(512, rms, np.float32), self.now)

    def blip(self, seconds=0.2, rms=0.05):
        """主断句不收，灵敏的那个收了。"""
        self.feed(1)
        start = self.svc.ring.total
        self.feed(seconds, rms)
        n = self.svc.ring.total - start
        self.feed(0.13)
        out = [SimpleNamespace(start=start, samples=[0.0] * n)]
        vad = self.svc.early_vad = SimpleNamespace(accept_waveform=lambda x: None, empty=lambda: not out, pop=lambda: out.pop(0))
        vad.front = out[0]
        self.feed(0.04)

    def hear(self, text, probs, plain=None, **kw):
        plain = text if plain is None else plain
        self.svc.recognize = lambda seg: text
        self.svc.rec = SimpleNamespace(_hear=lambda x, sr, hot: SimpleNamespace(tokens=list(plain), ys_log_probs=probs, text=plain))
        self.blip(**kw)
        self.feed(0.3)
        for j in self.jobs:
            self.svc.run_asr_job(j)
        return self.got

    def test_a_short_word_is_taken(self):
        self.assertEqual(self.hear("对", [-0.05]), ["对"])
        self.assertEqual([j[0] for j in self.jobs], ["short"])

    def test_noises_are_not(self):
        for text, probs, plain, rms in (("对", [-1.5], None, 0.05), ("嗯", [-0.01], None, 0.05), ("Yeah.", [-0.01] * 5, None, 0.05), ("", [], None, 0.05),
                                        ("外观", [-0.1, -0.1], "歪", 0.05), ("对", [-0.05], None, 0.004)):
            self.setUp()
            self.assertEqual(self.hear(text, probs, plain, rms=rms), [], (text, rms))

    def test_nothing_is_lost_over_so_short_a_sound(self):
        self.assertEqual(self.hear("关掉", [-0.01, -0.01]), [])

    def test_the_start_of_a_sentence_is_not_a_word(self):
        self.svc.recognize = mock.Mock()
        self.blip()
        self.svc.vad.hot = True      # 0.3 秒之内又接着说了：是同一句，由主断句来收
        self.feed(0.5, 0.05)
        self.svc.vad.hot = False
        self.feed(0.5)
        self.assertEqual(self.jobs, [])

    def test_not_while_it_is_talking(self):
        self.svc.player.push(np.ones(100000, np.float32) * 0.1)
        self.blip()
        self.feed(0.5)
        self.assertEqual([j for j in self.jobs if j[0] == "short"], [])


if __name__ == "__main__":
    unittest.main()
