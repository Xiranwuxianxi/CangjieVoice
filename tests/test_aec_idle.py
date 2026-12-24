import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aec  # noqa: E402


class IdleTests(unittest.TestCase):
    """真实出过的错：关着收音放了二十分钟，参考声音没人取，一直攒着，语音服务白占了一个核的两成。"""

    def test_nothing_piles_up_while_not_listening(self):
        a, x = aec.EchoCanceller(), np.zeros(480, np.float32)
        for _ in range(400):      # 十二秒
            a.far(x)
        self.assertLessEqual(len(a.far_buf), aec.SR + len(x))

    def test_listening_hears_exactly_the_same(self):
        """取得慢、取得快，留给回声消除的都和全攒着时一模一样。"""
        rng, small, whole = np.random.default_rng(1), aec.EchoCanceller(), aec.EchoCanceller()
        whole.KEEP = 10 ** 9
        for n in rng.integers(1, 90, 40):
            for _ in range(n):
                x = rng.normal(0, .1, 480).astype(np.float32)
                small.far(x), whole.far(x)
            mic = rng.normal(0, .1, 512).astype(np.float32)
            for a in (small, whole):
                a.far_cap(aec.SR // 2)
            np.testing.assert_array_equal(small.far_buf, whole.far_buf)
            np.testing.assert_array_equal(small.near(mic), whole.near(mic))


if __name__ == "__main__":
    unittest.main()
