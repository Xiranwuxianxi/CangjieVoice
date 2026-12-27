"""Linux 上认屏幕的字：不用模型也能跑的部分。模型的输出是编出来的，跑模型那一层用一个几十字节的小模型试。"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import first_run  # noqa: E402
import mirrors  # noqa: E402
from desktop import cursor, ocr, ppocr, watch  # noqa: E402
from desktop.backends import linux  # noqa: E402
from tests.test_install import Place  # noqa: E402

WORDS = ["", *"关注我的搜索设置小雨", *"abc12", " "]


def until(ok, limit=5.0):
    end = time.monotonic() + limit
    while not ok() and time.monotonic() < end:
        time.sleep(0.02)
    return ok()


def relu() -> bytes:
    """一个只有一步 Relu 的 ONNX 模型，手写出来的。"""
    f = lambda n, b: bytes([n << 3 | 2, len(b)]) + b      # noqa: E731
    v = lambda n, i: bytes([n << 3, i])      # noqa: E731
    dims = b"".join(f(1, f(2, bytes([97 + i]))) for i in range(4))
    info = lambda name: f(1, name) + f(2, f(1, v(1, 1) + f(2, dims)))      # noqa: E731
    return v(1, 8) + f(7, f(1, f(1, b"x") + f(2, b"y") + f(4, b"Relu")) + f(2, b"g") + f(11, info(b"x")) + f(12, info(b"y"))) + f(8, v(2, 13))


class Screen:
    """假的一屏：每个字画成一个 16×16 的方块，字和字隔 4 个像素。det 照画的位置给芯子，rec 照画的顺序给答案。"""

    def __init__(self, rows, size=(600, 200), dark=False):
        self.bg, self.fg = (30, 220) if dark else (250, 20)
        self.gray, self.rows, self.asked = np.full(size[::-1], self.bg, np.uint8), rows, 0
        for text, x, y in rows:
            for i, c in enumerate(text):
                if c != " ":
                    self.gray[y:y + 16, x + i * 20:x + i * 20 + 16] = self.fg
                    self.gray[y + 1:y + 15, x + i * 20 + 1:x + i * 20 + 3] = self.fg - 5 + WORDS.index(c) % 9      # 不同的字样子不一样

    def reader(self, **kw):
        r = ppocr.Reader.__new__(ppocr.Reader)
        r.words, r.det, r.rec, r.batch, r.seen, r.spent, r.band, r.last = WORDS, self.det, self.rec, 6, ppocr.collections.OrderedDict(), {}, 10**6, (np.zeros((0, 0), np.uint8), [])
        vars(r).update(kw)
        return r

    def det(self, x):
        p = np.zeros((1, 1, *x.shape[2:]), np.float32)
        for text, l, t in self.rows:
            p[0, 0, t + 4:t + 12, l + 3:l + len(text) * 20 - 7] = 0.9
        return p

    def rec(self, x):
        """跟真的一样：一步 8 个像素，字的答案落在它中间那一步，别处是“空”。"""
        self.asked += len(x)
        out = np.zeros((len(x), x.shape[3] // 8, len(WORDS)), np.float32)
        out[..., 0] = 0.9
        for k in range(len(x)):
            text, l, _ = self.rows[self.order.pop(0)]
            box = next(b for b in self.boxes if b[0] <= l < b[2] and abs((b[1] + b[3]) / 2 - self.rows[self.rows.index((text, l, _))][2] - 8) < 6)
            for i, c in enumerate(text):
                at = int((l + i * 20 + 8 - box[0]) * 48 / (box[3] - box[1]) / 8)
                out[k, at, 0], out[k, at, WORDS.index(c)] = 0.0, 0.95
        return out

    def read(self, r, order=None):
        self.boxes = r.find(self.gray)
        wide = {i: next(b[2] - b[0] for b in self.boxes if b[0] <= l < b[2] and b[1] <= t < b[3]) for i, (_, l, t) in enumerate(self.rows)}
        self.order = sorted(wide, key=lambda i: (wide[i], self.rows[i][2], self.rows[i][1])) if order is None else order
        return r.read(self.gray)


class RuntimeTests(unittest.TestCase):
    def test_runs_a_model_with_the_library_already_here(self):
        """不多装东西：直接用语音识别包里带着的 ONNX Runtime。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.onnx"
            p.write_bytes(relu())
            net, x = ppocr.Net(p, 1), np.random.default_rng(0).standard_normal((2, 3, 5, 7)).astype(np.float32)
            for y in (x, x[:, :, ::-1], x[:1]):      # 大小每次可以不一样；倒着放的数组也行
                self.assertTrue(np.array_equal(np.maximum(y, 0), net(y)))
            with self.assertRaises(RuntimeError):
                net(np.zeros((2, 2), np.float32))
            self.assertTrue(np.array_equal(np.maximum(x, 0), net(x)))      # 错过一次不影响下一次


class FindTests(unittest.TestCase):
    def test_every_blob_once_with_its_box(self):
        p = np.zeros((60, 90), np.float32)
        p[5:10, 5:40], p[5:10, 50:80] = 0.8, 0.6
        p[20:40, 10:14], p[36:40, 10:60], p[20:40, 56:60] = 0.9, 0.9, 0.9      # 凹字形的也是一块
        got = sorted((b, round(s, 2)) for b, s in ppocr.blobs(p))
        self.assertEqual([((5, 5, 40, 10), 0.8), ((10, 20, 60, 40), 0.9), ((50, 5, 80, 10), 0.6)], got)
        self.assertEqual([], ppocr.blobs(p * 0))

    def test_boxes_grow_back_to_the_whole_line_and_stay_inside(self):
        p = np.zeros((100, 300), np.float32)
        p[40:46, 20:200], p[0:6, 250:300], p[80:86, 20:60] = 0.9, 0.9, 0.3      # 第三块没把握
        a, b = ppocr.spots(p, p.shape)
        self.assertEqual((0, 300), (a[1], a[2]))
        self.assertTrue(b[0] <= 17 and b[2] >= 203 and 12 <= b[3] - b[1] <= 18, b)

    def test_a_doubtful_old_form_counts_as_the_plain_one(self):
        words = ["", "内", "內", " "]
        for plain, want in ((0.4, "内"), (0.01, "內")):
            p = np.array([[0.0, plain, 0.99 - plain, 0.01], [1, 0, 0, 0]], np.float32)
            self.assertEqual(want, ppocr.decode(p, words)[0][0][0])

    def test_searching_piece_by_piece_finds_the_same(self):
        """分段找是为了省内存：正压在接缝上的一行也只算一行。"""
        rows = [(None, 50, y) for y in (10, 88, 150, 200, 260)]
        gray = np.zeros((300, 400), np.uint8)
        for _, x, y in rows:
            gray[y:y + 12, x:x + 200] = 255
        high = []

        def det(x):
            high.append(x.shape[2])
            return (x[:, :1] > 1).astype(np.float32) * 0.9
        r = Screen([]).reader(det=det)
        whole = r.find(gray)
        r.band = 96
        self.assertEqual(whole, r.find(gray))
        self.assertEqual((5, [320]), (len(whole), high[:1]))
        self.assertLessEqual(max(high[1:]), 96 + 2 * ppocr.EXTRA)

    def test_a_very_big_screen_is_looked_at_half_size(self):
        s = Screen([("关注", 100, 80)], size=(400, 200))
        seen = []

        def det(x):
            seen.append(x.shape)
            p = np.zeros((1, 1, *x.shape[2:]), np.float32)
            p[0, 0, 42:46, 52:68] = 0.9
            return p
        (l, t, r, b), = s.reader(det=det).find(s.gray, True)
        self.assertEqual([(1, 3, 128, 224)], seen)      # 200×100，凑成 32 的倍数
        self.assertTrue(l <= 104 and r >= 136 and t <= 84 and b >= 92)


class ReadTests(unittest.TestCase):
    def test_words_and_places(self):
        for dark in (False, True):
            with self.subTest(dark=dark):
                s = Screen([("关注我的", 40, 20), ("搜索 ab12", 300, 20), ("小雨", 40, 100)], dark=dark)
                got = [ocr.Line(tuple((c, tuple(b)) for c, b in ln)) for ln in s.read(s.reader())]
                self.assertEqual({"关注我的", "搜索ab12", "小雨"}, {ln.text for ln in got})
                words = {w: b for ln in got for w, b in ln.words}
                self.assertEqual((40, 20, 56, 36), words["关"])      # 每个字正好框住它自己
                self.assertEqual((60, 20, 76, 36), words["注"])
                self.assertEqual((360, 20, 436, 36), words["ab12"])      # 英文数字连着的是一个词
                self.assertEqual((60, 100, 76, 116), words["雨"])

    def test_the_aimer_can_use_it(self):
        """给偏的坐标，照认出来的字挪到按钮上。"""
        s = Screen([("关注", 300, 100), ("设置", 300, 20)])
        lines = [ocr.Line(tuple((c, tuple(b)) for c, b in ln)) for ln in s.read(s.reader())]
        px = np.repeat(s.gray[..., None], 3, 2)
        self.assertEqual((318, 108), ocr.locate(px, lines, "关注按钮", 352, 120))

    def test_only_changed_lines_are_read_again(self):
        s = Screen([("关注我的", 40, 20), ("搜索", 300, 20), ("小雨", 40, 100)])
        r = s.reader()
        first = s.read(r)
        self.assertEqual(3, s.asked)
        self.assertEqual(first, s.read(r))
        self.assertEqual(3, s.asked)
        s.gray[100:116, 40:56] = s.bg      # “小”没了
        s.read(r, order=[2])
        self.assertEqual(4, s.asked)

    def test_only_the_changed_part_of_the_screen_is_searched(self):
        rows = [("关注我的", 40, 20), ("搜索", 300, 20), ("小雨", 40, 400), ("设置", 700, 560)]
        s, seen = Screen(rows, size=(900, 600)), []
        r = s.reader()
        real = r.det
        r.det = lambda x: (seen.append(x.shape[2:]), real(x))[1]
        whole = r.look(s.gray.copy())
        self.assertEqual(whole, r.look(s.gray.copy()))
        self.assertEqual([(608, 928)], seen)      # 没变：不用再找
        s.gray[404:408, 62:66] = 99      # “雨”变了一点
        at = {}

        def part(x):      # 剪下来的一块里，只有这两个字
            seen.append(x.shape[2:])
            p = np.zeros((1, 1, *x.shape[2:]), np.float32)
            l, t, _, _ = at["cut"]
            p[0, 0, 404 - t:412 - t, 43 - l:73 - l] = 0.9
            return p
        box = next(b for b in whole if b[1] < 404 < b[3])
        at["cut"] = (box[0] - 24, box[1] - 24, 0, 0)
        r.det = part
        self.assertEqual(whole, r.look(s.gray.copy()))
        self.assertLess(seen[-1][0] * seen[-1][1], 20_000)

    def test_unsure_is_left_out(self):
        s = Screen([("关注", 40, 20)])
        r = s.reader(rec=lambda x: np.full((len(x), x.shape[3] // 8, len(WORDS)), 0.04, np.float32))
        self.assertEqual([], s.read(r))

    def test_same_character_twice_needs_a_gap(self):
        p = np.zeros((7, len(WORDS)), np.float32)
        p[:, 0] = 0.5
        p[[1, 2, 4], 1] = 0.9
        got, sure = ppocr.decode(p, WORDS)
        self.assertEqual([("关", 2.0), ("关", 4.5)], [(c, round(x, 2)) for c, x in got])
        self.assertAlmostEqual(0.9, sure, places=3)

    def test_word_list_is_read_as_written(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.yml"
            p.write_text("PostProcess:\n  name: CTCLabelDecode\n  character_dict:\n  - '!'\n  - '\"'\n  - ''''\n  - \"\\u3000\"\n  - 关\n  - '1'\n  - '-'\n", "utf-8")
            self.assertEqual(["", "!", '"', "'", "\u3000", "关", "1", "-", " "], ppocr.read_words(p))


class ServeTests(unittest.TestCase):
    def test_one_line_in_one_line_out(self):
        class Fake:
            def __init__(self, folder):
                pass

            def read(self, g):
                if g.shape == (1, 1):
                    raise ValueError("坏了")
                return [[("关", (1, 2, 3, 4)), ("注", (4, 2, 6, 4))]]
        ask = lambda w, h: b"%d %d " % (w, h) + base64.b64encode(bytes(w * h)) + b"\n"      # noqa: E731
        out = io.StringIO()
        with mock.patch.object(ppocr, "Reader", Fake), mock.patch.object(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(ask(4, 2) + ask(1, 1) + b"junk\n" + ask(4, 2) + b"quit\n"))), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            ppocr.serve(Path("."))
        got = [json.loads(x) for x in out.getvalue().splitlines()]
        good = {"lines": [[["关", 1, 2, 3, 4], ["注", 4, 2, 6, 4]]]}
        self.assertEqual([{"ready": True}, good, {"error": True}, {"error": True}, good], got)

    def test_no_models_says_so_and_ends(self):
        """真的另起一个进程：模型打不开，老实说用不了，不报错、不卡住。"""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ocr, "_linux_models", lambda: Path(d)), mock.patch.object(ocr, "_mac_reader", lambda: None):
            r = ocr.ScreenReader(start_timeout=30)
            r.disabled = False
            self.assertIsNone(r.read(np.zeros((40, 80, 3), np.uint8)))
            self.assertTrue(r.disabled)
            r.close()


class LowestTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "nice"), "只有 Mac、Linux 有")
    def test_already_at_the_lowest_priority(self):
        """电脑已经给它排在最后了，再往后排会报错（Mac）：不能因为这个就退出。"""
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, "-P", ppocr.__file__, d], preexec_fn=lambda: os.setpriority(os.PRIO_PROCESS, 0, 20), stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual({"ready": False}, json.loads(p.stdout))


class LaterTests(unittest.TestCase):
    def linux(self, folder, cores=4, memory=8e9):
        ps = types.SimpleNamespace(cpu_count=lambda logical: cores, virtual_memory=lambda: types.SimpleNamespace(total=memory))
        for p in (mock.patch.object(ocr.sys, "platform", "linux"), mock.patch.dict(sys.modules, {"psutil": ps}), mock.patch("where.MODELS", folder)):
            p.start()
            self.addCleanup(p.stop)

    def test_works_as_before_until_the_models_are_here(self):
        with tempfile.TemporaryDirectory() as d:
            self.linux(Path(d))
            r, given = ocr.ScreenReader(), []
            self.assertTrue(r.disabled and r.coming)
            self.assertIsNone(r.read(np.zeros((40, 80, 3), np.uint8)))
            r.later(given.append, every=0.02)
            for n in (ppocr.DET, ppocr.REC):
                (Path(d) / n).write_bytes(b"x")
            time.sleep(0.1)
            self.assertEqual([], given)      # 还差一个，不算
            (Path(d) / ppocr.WORDS).write_bytes(b"x")
            self.assertTrue(until(lambda: given == [r]))
            self.assertFalse(r.disabled or r.coming)

    def test_a_weak_computer_does_without(self):
        with tempfile.TemporaryDirectory() as d:
            for cores, memory in ((1, 8e9), (4, 2e9)):
                self.linux(Path(d), cores, memory)
                r = ocr.ScreenReader()
                self.assertTrue(r.disabled and not r.coming)

    def test_other_systems_do_not_need_it(self):
        with mock.patch.object(ocr.sys, "platform", "win32"):
            self.assertIsNone(ocr._linux_models())
            self.assertFalse(ocr.ScreenReader().disabled)


class ShotTests(unittest.TestCase):
    """真量出来的：X11 上截的图里有我们自己的光标，正好盖着刚点的那几个字，认不出也核对不了。"""

    def test_our_cursor_steps_aside_before_the_picture(self):
        did, over = [], cursor.LinuxX11CursorOverlay.__new__(cursor.LinuxX11CursorOverlay)
        over._closed, over._ok, over._shown, over._gone, over._q = False, True, True, threading.Event(), queue.Queue()

        def screen():
            did.append(over._q.get(timeout=5)[0])
            over._shown = False
            over._gone.set()
        threading.Thread(target=screen, daemon=True).start()
        b = linux.LinuxBackend.__new__(linux.LinuxBackend)
        b.session, b._held, b._xlib_error, b._xlib = "x11", 0, None, mock.Mock(grab=lambda: did.append("grab") or "图")
        with mock.patch.object(linux, "IS_LINUX", True), mock.patch.object(cursor, "_IN_SHOT", {over}):
            self.assertEqual("图", b.grab())
            self.assertEqual("图", b.grab())      # 没显示着就不用等
        self.assertEqual(["aside", "grab", "grab"], did)

    def test_watching_does_not_make_the_cursor_blink(self):
        """手在路上、长活里盯着时一秒看很多张：不能每张都让光标藏一下。要核对时才截干净的。"""
        b, blinks = linux.LinuxBackend.__new__(linux.LinuxBackend), []
        b.session, b._held, b._xlib_error, b._xlib = "x11", 0, None, mock.Mock(grab=lambda: np.zeros((90, 160, 3), np.uint8))
        with mock.patch.object(linux, "IS_LINUX", True), mock.patch.object(linux, "out_of_shot", lambda: blinks.append(1)):
            eye = watch.ScreenWatch(b.grab, every_s=0.01, peek=b.peek).start()
            try:
                for _ in range(20):
                    eye.raw()
                end = time.monotonic() + 5
                while eye.looks < 5 and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertGreaterEqual(eye.looks, 5)
                self.assertEqual([], blinks)
                self.assertIsNotNone(eye.now())
                self.assertEqual([1], blinks)
            finally:
                eye.stop()


class DownloadTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def test_two_official_places_with_the_same_file(self):
        m = first_run.ScreenWords(self.dir)
        self.assertEqual(["github", "mirror1"], m.route.all())
        for path, name, _, size, sha in first_run.SCREEN:
            hf, ms = (m.route.url(at, f"{first_run.BASE}/{path}") for at in ("github", "mirror1"))
            self.assertRegex(hf, r"^https://huggingface\.co/PaddlePaddle/PP-OCRv6_\w+_onnx/resolve/[0-9a-f]{40}/inference\.(onnx|yml)$")
            self.assertRegex(ms, r"^https://www\.modelscope\.cn/models/PaddlePaddle/PP-OCRv6_\w+_onnx/resolve/master/inference\.(onnx|yml)$")
            self.assertEqual((hf.rsplit("/", 1)[1], 64), (ms.rsplit("/", 1)[1], len(sha)))
        self.assertEqual({ppocr.DET, ppocr.REC, ppocr.WORDS}, {n[1] for n in first_run.SCREEN})
        self.assertEqual("mirror1", mirrors.Route(lambda: "mirror2", places=first_run.SCREEN_AT).at)      # 他钉死了另一个国内镜像：用国内的这个

    def test_official_blocked_then_the_other_one_and_checked(self):
        data = b"model" * 60_000
        dead, good = Place(self, "dead", data=data), Place(self, data=data)
        need = [(f"r/{n}", n, n, len(data), hashlib.sha256(data).hexdigest()) for n in (ppocr.DET, ppocr.REC, ppocr.WORDS)]
        with mock.patch.object(first_run, "SCREEN", need), mock.patch.object(first_run, "SCREEN_AT", {"github": lambda u: dead.url, "mirror1": lambda u: good.url}), \
                mock.patch.object(mirrors, "FIRST_S", 0.5), mock.patch.object(mirrors, "WAIT_S", 1.0), mock.patch("builtins.print"):
            m = first_run.ScreenWords(self.dir)
            self.assertFalse(m.ready())
            m._run()
        self.assertEqual(("", True, True), (m._why, ppocr.ready(self.dir), all((self.dir / n[1]).read_bytes() == data for n in need)))

    def test_speech_never_waits_for_it(self):
        self.assertFalse({n[1] for n in first_run.SCREEN} & {n[1] for n in first_run.NEEDED})
        started = []
        with mock.patch.object(first_run.ScreenWords, "start", lambda me: started.append(threading.current_thread())), mock.patch.object(first_run.where, "MODELS", self.dir):
            with mock.patch.object(first_run.sys, "platform", "win32"):
                self.assertIsNone(first_run.ScreenWords.quietly(lambda: "auto"))
            with mock.patch.object(first_run.sys, "platform", "linux"), mock.patch.object(first_run.ScreenWords, "WAIT_S", 0.3):
                self.assertIsNotNone(first_run.ScreenWords.quietly(lambda: "auto"))
                self.assertEqual([], started)      # 先让语音用起来
                self.assertTrue(until(lambda: len(started) == 1))
        self.assertIsNot(started[0], threading.main_thread())


if __name__ == "__main__":
    unittest.main()
