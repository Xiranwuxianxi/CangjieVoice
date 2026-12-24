"""整理好的模型存一份：有一点不对就用原来的，什么时候都载得进来。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
import warmcopy  # noqa: E402


class CopyTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name).resolve()
        self.src = str(self.dir / "模型" / "encoder.onnx")
        os.makedirs(os.path.dirname(self.src))
        Path(self.src).write_bytes(b"model" * 1000)
        for p in (mock.patch.object(warmcopy, "FOLDER", self.dir / "prepared"), mock.patch.object(warmcopy, "_wanted", []), mock.patch.object(warmcopy, "_seen", []),
                  mock.patch.object(warmcopy.where, "MODELS", self.dir), mock.patch.object(warmcopy, "ROOM", 0), mock.patch.object(warmcopy, "_Runtime", self.runtime())):
            p.start()
            self.addCleanup(p.stop)
        self.copy = warmcopy._place(self.src)

    @staticmethod
    def runtime():
        class Fake:
            def open(self, src, save=None):
                if save:
                    Path(save).write_bytes(b"ready" + Path(src).read_bytes())
        return Fake

    def used(self):
        """这次载的是哪个文件。"""
        return warmcopy.load(lambda p: p, self.src)

    def test_second_start_uses_the_copy(self):
        self.assertEqual(self.used(), self.src)
        self.assertEqual(warmcopy._wanted, [self.src])
        self.assertTrue(warmcopy.build(self.src))
        self.assertEqual(self.used(), str(self.copy))
        self.assertFalse(warmcopy._side(self.copy, "trying").exists())

    def test_anything_wrong_goes_back_to_the_original_and_is_rebuilt(self):
        def flip():
            b = bytearray(self.copy.read_bytes())
            b[len(b) // 2] ^= 1      # 大小没变，中间坏了一位
            self.copy.write_bytes(b)

        def replace_model():
            Path(self.src).write_bytes(b"newer" * 1000)
            os.utime(self.src, ns=(1, 1))
        broken = {"坏了一位": flip, "只剩半截": lambda: self.copy.write_bytes(b"re"), "空文件": lambda: self.copy.write_bytes(b""), "文件没了": self.copy_gone,
                  "说明写坏了": lambda: warmcopy._side(self.copy, "json").write_text("{", "utf-8"), "说明没了": lambda: warmcopy._side(self.copy, "json").unlink(), "换了模型": replace_model}
        for name, harm in broken.items():
            with self.subTest(name):
                warmcopy.build(self.src)
                self.assertEqual(self.used(), str(self.copy))
                harm()
                self.assertEqual(self.used(), self.src)
                self.assertFalse(self.copy.exists())
                warmcopy.build(self.src)
                self.assertEqual(self.used(), str(self.copy))

    def copy_gone(self):
        self.copy.unlink()

    def test_new_library_or_other_cpu_makes_it_stale(self):
        for name, what in (("_cpu", "另一块 CPU"), ("_library", Path(engine.__file__))):
            with self.subTest(name):
                warmcopy.build(self.src)
                with mock.patch.object(warmcopy, name, return_value=what):
                    self.assertEqual(self.used(), self.src)

    def test_library_refuses_the_copy(self):
        warmcopy.build(self.src)

        def make(p):
            if p != self.src:
                raise RuntimeError("bad model")
            return "好的"
        self.assertEqual(warmcopy.load(make, self.src), "好的")
        self.assertFalse(self.copy.exists())

    def test_crash_while_loading_is_remembered(self):
        self.assertTrue(warmcopy.build(self.src))
        trying = warmcopy._side(self.copy, "trying")
        for _ in range(warmcopy.STRIKES + 1):      # 刚打开就退出，偶尔一回：这次用原来的，那份留着，下次照用
            trying.touch()
            warmcopy._wanted.clear()
            self.assertEqual(self.used(), self.src)
            self.assertEqual(warmcopy._wanted, [])      # 好好的，不用重存
            self.assertEqual(self.used(), str(self.copy))
        for left in [True] * (warmcopy.STRIKES - 1) + [False]:      # 接连几回都没载成
            trying.touch()
            self.assertEqual(self.used(), self.src)
            self.assertEqual(self.copy.exists(), left)
        self.assertFalse(warmcopy.build(self.src))      # 老这样就不再存
        with mock.patch.object(warmcopy, "_cpu", return_value="换了电脑"):
            self.assertTrue(warmcopy.build(self.src))

    def test_half_finished_copy_is_never_used(self):
        class Dies(self.runtime()):
            def open(self, src, save=None):
                super().open(src, save)
                raise RuntimeError("断电")
        with mock.patch.object(warmcopy, "_Runtime", Dies), self.assertRaises(RuntimeError):
            warmcopy.build(self.src)
        self.assertEqual(self.used(), self.src)
        self.assertEqual(list(warmcopy.FOLDER.glob("*.onnx*")), [])

    def test_little_room_means_no_copy(self):
        with mock.patch.object(warmcopy, "ROOM", 1e18):
            self.assertFalse(warmcopy.build(self.src))

    def test_waits_until_nobody_is_using_it(self):
        self.used()
        (self.dir / "prepared").mkdir()
        old = self.dir / "prepared" / "旧模型~encoder.onnx"
        old.write_bytes(b"x")
        quiet, waits = iter([0.0, 5.0, 61.0]), []
        with mock.patch.object(warmcopy.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(warmcopy.later(lambda: next(quiet), waits.append))
        self.assertEqual(waits, [warmcopy.QUIET_S, 10.0, 10.0])
        self.assertEqual(run.call_args.args[0][2:], [self.src])
        self.assertFalse(old.exists())      # 旧模型的那份不留着占地方

    def test_voice_that_loads_late_is_not_missed_or_swept_away(self):
        warmcopy._seen.clear()      # 开始等的时候，嗓子还没载
        self.assertTrue(warmcopy.build(self.src))
        self.assertFalse(warmcopy.later(lambda: 99.0, lambda s: self.used()))
        self.assertTrue(self.copy.exists())
        warmcopy.drop(self.src)
        with mock.patch.object(warmcopy.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(warmcopy.later(lambda: 99.0, lambda s: self.used()))
        self.assertEqual(run.call_args.args[0][2:], [self.src])

    def test_sign_is_plain_json(self):
        s = warmcopy.sign(self.src)
        self.assertEqual(json.loads(json.dumps(s)), s)


if __name__ == "__main__":
    unittest.main()
