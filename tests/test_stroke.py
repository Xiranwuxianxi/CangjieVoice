# -*- coding: utf-8 -*-
"""一笔画过去：斜线、折线、弯线。真实出过的错：拖动只有起点和终点，要画坡就只会来回拉平线。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.backends.base import stroke  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ActionCommand  # noqa: E402
from desktop.providers import action_to_dsl  # noqa: E402


def read(line, w=1000, h=1000):
    p = LineParser(w, h)
    got = p.feed(line + "\n")
    return (got[0] if got else None), p.errors


class Stroke(unittest.TestCase):
    def test_two_points_stay_a_plain_drag(self):
        c, _ = read('drag 100 200 300 400 "滑雪.jpg" "2月"')
        self.assertEqual((c.x, c.y, c.x2, c.y2, c.path, c.label, c.text), (100, 200, 300, 400, (), "滑雪.jpg", "2月"))
        self.assertEqual(c.to_dsl(), "drag 100 200 300 400")

    def test_more_points_are_one_stroke(self):
        c, _ = read("drag 100 500, 300 200, 500 500, 400 300")
        self.assertEqual(c.path, ((100, 500), (300, 200), (500, 500), (400, 300)))
        self.assertEqual((c.x, c.y, c.x2, c.y2), (100, 500, 400, 300))
        self.assertEqual(c.to_dsl(), "drag 100 500 300 200 500 500 400 300")

    def test_a_curve_goes_through_its_points_smoothly(self):
        """弯线让模型写十几个点，越写越歪；只写几个关键的，圆滑的事程序来做。"""
        c, _ = read("drag 100 300 200 100 300 300 400 500 500 300 curve")
        self.assertTrue(c.to_dsl().endswith(" curve"))
        pts = [(100, 300), *stroke(c)]
        for x, y in c.path:
            self.assertLess(min(((a - x) ** 2 + (b - y) ** 2) ** 0.5 for a, b in pts), 9)
        import math
        turn = [abs((math.atan2(z[1] - y[1], z[0] - y[0]) - math.atan2(y[1] - x[1], y[0] - x[0]) + math.pi) % (2 * math.pi) - math.pi) for x, y, z in zip(pts, pts[1:], pts[2:])]
        self.assertLess(max(turn), 0.7)      # 没有尖角（照直线连，最高处要拐两弧度多）
        self.assertTrue(all(75 < y < 525 for _, y in pts))      # 不冲过头

    def test_an_odd_number_is_refused(self):
        c, errors = read("drag 100 500 300 200 500")
        self.assertIsNone(c)
        self.assertTrue(errors)

    def test_tool_calls_can_carry_a_path(self):
        self.assertEqual(action_to_dsl({"action": "drag", "path": [[100, 500], [300, 200], [500, 500]]}), ["drag 100 500 300 200 500 500"])

    def test_it_passes_every_corner_in_small_steps(self):
        c, _ = read("drag 100 500 300 200 500 500")
        pts = [(100, 500), *stroke(c)]
        for corner in ((300, 200), (500, 500)):
            self.assertIn(corner, [(round(x), round(y)) for x, y in pts])
        self.assertLess(max(((a - x) ** 2 + (b - y) ** 2) ** 0.5 for (a, b), (x, y) in zip(pts, pts[1:])), 20)
        self.assertLess(len(stroke(ActionCommand("drag", x=0, y=0, x2=9000, y2=9000, path=((0, 0), (9000, 0), (9000, 9000))))), 300)      # 再长也不会画上十几秒

    def test_the_mac_really_holds_the_button_all_the_way(self):
        try:
            from desktop.backends import macos
        except Exception as e:  # noqa: BLE001
            self.skipTest(str(e))
        did = []
        me = mock.Mock(_mouse_event=lambda kind, x, y, *a: did.append((kind, round(x), round(y))))
        c, _ = read("drag 100 500 300 200 500 500")
        with mock.patch.object(macos.time, "sleep", lambda s: None):
            macos.MacOSBackend._drive(me, c)
        kinds = [k for k, *_ in did]
        self.assertEqual((kinds.count(macos.EV_LEFT_DOWN), kinds.count(macos.EV_LEFT_UP)), (1, 1))
        self.assertIn((macos.EV_LEFT_DRAGGED, 300, 200), did)
        self.assertEqual(did[-1], (macos.EV_LEFT_UP, 500, 500))


if __name__ == "__main__":
    unittest.main()
