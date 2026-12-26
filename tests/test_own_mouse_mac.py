"""Mac 上自己的鼠标：点击、打字直接交给认准的窗口，他的光标不动、最前面的窗口不换。真机上试过的做法，这里守住不退回去。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.backends import macos  # noqa: E402
from desktop.protocol import ActionCommand as Cmd, ExecutionMode as Mode  # noqa: E402

WEB, HIS, NUM = 70, 80, 900


class Desk:
    """他在最前面的窗口里（HIS），网页（WEB）被盖住一块。"""

    def __init__(self, front=HIS):
        self.front, self.sent, self.real, self.woke, self.raised, self.idle = front, [], [], [], [], 60_000
        self.HELD, self.boxed = 0, False
        self.HANDLES = NS(get=lambda h: (WEB, "web") if h == 5 else None)
        self.cg = mock.MagicMock()
        self.cg.CGEventCreateMouseEvent.side_effect = lambda _, kind, p, b: {"kind": kind, "at": (p.x, p.y)}
        self.cg.CGEventCreateKeyboardEvent.side_effect = lambda _, code, down: {"key": code, "down": down}
        self.cg.CGEventCreateScrollWheelEvent2.side_effect = lambda *a: {"wheel": a[3]}
        self.can_give = True

    # 系统那边
    trusted = secure_focus = staticmethod(lambda: True)
    secure_focus = staticmethod(lambda: False)
    front_app = lambda self: (self.front, "Edge" if self.front == WEB else "备忘录")      # noqa: E731
    front_window = lambda self, pid: "web" if pid == WEB else "notes"      # noqa: E731
    window_number = staticmethod(lambda el: NUM if el == "web" else NUM + 1)
    box_of = staticmethod(lambda el: (0.0, 0.0, 800.0, 600.0))
    app_name = staticmethod(lambda pid, shown="": "Edge")
    insert_text = lambda self, line: self.boxed      # noqa: E731

    def onscreen_windows(self):
        his, web = {"num": NUM + 1, "pid": HIS, "box": (100.0, 100.0, 300.0, 300.0)}, {"num": NUM, "pid": WEB, "box": (0.0, 0.0, 800.0, 600.0)}
        return [his, web] if self.front == HIS else [web, his]

    def under(self, x, y, pid=0):
        for w in self.onscreen_windows():
            b = w["box"]
            if (not pid or w["pid"] == pid) and b[0] <= x < b[0] + b[2] and b[1] <= y < b[1] + b[3]:
                return {**w, "layer": 0}
        return None

    def raise_window(self, pid, el, wait=0.8):
        self.raised.append(pid)
        self.front = pid
        return True

    # 发事件那边
    def give(self, ev, to, at):
        self.sent.append((to["pid"], to["num"], ev))

    def post(self, ev):
        self.real.append(ev)

    def wake(self, pid, num, on):
        self.woke.append((pid, on))
        return True


class OwnMouseMac(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(macos, "native", lambda: self.desk), mock.patch.object(macos.MacOSBackend, "q", property(lambda _: self.desk)),
                  mock.patch.object(macos, "IS_MACOS", True), mock.patch.object(macos.MacOSBackend, "_ensure_watch", lambda _: None),
                  mock.patch.object(macos.MacOSBackend, "user_idle_ms", lambda _: self.desk.idle), mock.patch.object(macos.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def on(self, front=HIS, hold=True):
        self.desk, b = Desk(front), macos.MacOSBackend()
        if hold:
            self.assertTrue(b.hold(5))
        return b

    def test_he_keeps_his_mouse(self):
        b = self.on()
        for cmd in (Cmd(verb="click", x=200, y=200), Cmd(verb="double", x=20, y=20), Cmd(verb="scroll", x=200, y=200, direction="down", amount=3),
                    Cmd(verb="drag", x=20, y=20, x2=90, y2=90), Cmd(verb="press", keys=("space",)), Cmd(verb="type", text="你好")):
            self.desk.sent.clear()
            r = b.execute(cmd, Mode.DRIVE)
            self.assertEqual(r.status, "executed", r.detail)
            self.assertIn("自己的鼠标", r.detail)
            self.assertEqual({s[:2] for s in self.desk.sent}, {(WEB, NUM)}, cmd.verb)
        self.assertEqual((self.desk.real, self.desk.raised), ([], []))
        self.desk.cg.CGWarpMouseCursorPosition.assert_not_called()

    def test_it_is_told_it_is_in_use_only_once(self):
        """不先说一声，字写不进后面网页的框；说完第一下点击会被吃掉，先往外面空点一下。松开时说不用了。"""
        b = self.on()
        for _ in range(2):
            b.execute(Cmd(verb="click", x=200, y=200), Mode.DRIVE)
        self.assertEqual(self.desk.woke, [(WEB, True)])
        self.assertEqual([s[2]["at"] for s in self.desk.sent[:3]], [(-1.0, -1.0), (-1.0, -1.0), (200.0, 200.0)])
        b.hold(0)
        self.assertEqual(self.desk.woke, [(WEB, True), (WEB, False)])
        self.assertEqual(self.desk.HELD, 0)

    def test_two_people_two_windows(self):
        b = self.on()
        self.assertFalse(b.busy_here())
        self.assertEqual((b.covered(200, 200), b.covered(700, 500)), (True, False))
        self.assertEqual(b._front(self.desk)[0], WEB)      # 看的、读的都是认准的那个
        self.desk.front = WEB
        self.assertTrue(b.busy_here())
        self.assertFalse(b.hold(99))      # 找不到的窗口认不了

    def test_without_a_window_only_the_front_one(self):
        """平常一句话的事：点最前面的窗口用自己的鼠标；点后面露着的窗口，照旧真点一下，让它到前面来。"""
        b = self.on(front=WEB, hold=False)
        self.assertIn("自己的鼠标", b._ghost(Cmd(verb="click", x=20, y=20)))
        self.assertIsNone(b._ghost(Cmd(verb="press", keys=("space",))))
        self.desk.front = HIS
        self.assertIsNone(b._ghost(Cmd(verb="click", x=20, y=20)))
        self.desk.can_give = False
        self.assertIsNone(b._ghost(Cmd(verb="click", x=200, y=200)))

    def test_a_drag_the_page_ignored_borrows_his_mouse_politely(self):
        b, pull = self.on(), Cmd(verb="drag", x=20, y=20, x2=90, y2=90)
        b.execute(pull, Mode.DRIVE)
        self.assertEqual(self.desk.real, [])
        b.execute(pull, Mode.DRIVE)
        self.assertTrue(self.desk.real)
        self.assertEqual(self.desk.raised, [WEB, HIS])      # 做完把他的窗口放回前面
        self.desk.real.clear()
        self.desk.idle = 0      # 他手没停过：不抢，照实说没做
        with mock.patch.object(macos.time, "monotonic", side_effect=iter([x * 0.5 for x in range(400)]).__next__):
            r = b.execute(pull, Mode.DRIVE)
        self.assertEqual((r.status, self.desk.real), ("error", []))
        self.assertIn("他正在用", r.detail)


if __name__ == "__main__":
    unittest.main()
