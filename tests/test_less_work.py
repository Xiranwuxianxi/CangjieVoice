"""没人用的时候少干活：结果得和原来一模一样。"""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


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


if __name__ == "__main__":
    unittest.main()
