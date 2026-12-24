"""下拉框：点开、找、滚动、点中、核对。假界面 + 假文字识别，不认任何具体软件。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop import dsl, ocr, phonetic  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import SYSTEM_PROMPT, FakePlanner  # noqa: E402
from desktop.dropdown import Dropdown, holds, minutes, rows_of  # noqa: E402
from desktop.protocol import ActionCommand, ElementTable, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

BOX = (400, 200, 600, 236)
ROW, SHOW = 36, 6
TIMES = [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]


class Screen(FakeBackend):
    """一个会真的弹出、滚动、被误按关掉的下拉框。字用条纹代替，读字的人直接问它现在显示了什么。"""

    def __init__(self, items, value, at=0, role="combobox", name="开始时间", opens=True, place="below", process="app.exe", stuck=False):
        self.items, self.value, self.at, self.open = list(items), value, at, False
        self.opens, self.stuck = opens, stuck
        self.left, self.top = {"below": (400, 240), "above": (400, 200 - 4 - SHOW * ROW), "middle": (900, 500)}[place]
        super().__init__(1280, 800, process_name=process, window_title="窗口", elements=[UIElement(1, role, name, (400, 200, 200, 36))])
        self.draw()

    def rows(self):
        n = min(SHOW, len(self.items))
        return [(self.items[self.at + i], (self.left + 12, self.top + i * ROW + 8, self.left + 12 + 14 * len(self.items[self.at + i]), self.top + i * ROW + 28)) for i in range(n)]

    def draw(self):
        px = np.full((800, 1280, 3), 250, np.uint8)
        texts = [(self.value, (412, 208, 412 + 14 * max(1, len(self.value)), 228))] + (self.rows() if self.open else [])
        for s, (l, t, r, b) in texts:
            for i, c in enumerate(s):      # 每个字一种花纹，换了字画面就变
                px[t:b, l + i * 14:l + i * 14 + 3 + ord(c) % 9] = 20
        self._pixels, self.texts = px, texts

    def _apply(self, cmd, mode):
        self.log.append(cmd.to_dsl())
        if cmd.verb == "click":
            hit = next((s for s, b in self.rows() if b[1] - 8 <= cmd.y < b[3] + 8 and self.left <= cmd.x < self.left + 200), None) if self.open else None
            if BOX[0] <= cmd.x < BOX[2] and BOX[1] <= cmd.y < BOX[3]:
                self.open = self.opens and not self.open
            else:
                self.open = False
                if hit and not self.stuck:
                    self.value = hit
        elif cmd.verb == "scroll" and self.open:
            self.at = max(0, min(max(0, len(self.items) - SHOW), self.at + (3 if cmd.direction == "down" else -3) * cmd.amount))
        elif cmd.verb == "type":
            self.typed.append(cmd.text)
            self.open = False
        elif cmd.verb == "press" and cmd.keys != ("alt", "down"):
            self.open = False
        self.draw()
        return "ok"

    def grab(self):
        return self._pixels.copy()

    disabled = False

    def read(self, px, box=None, scale=1):
        if px.shape != self._pixels.shape:
            return []
        l, t, r, b = box or (0, 0, 1280, 800)
        return [ocr.Line([(s, q)]) for s, q in self.texts if s and l <= (q[0] + q[2]) / 2 <= r and t <= (q[1] + q[3]) / 2 <= b]

    def close(self):
        pass


def pick(s: Screen, want, **kw):
    now = [0.0]
    d = Dropdown(s.grab, lambda c: s.execute(c, s.mode).status == "executed", s, sleep=lambda t: now.__setitem__(0, now[0] + t), clock=lambda: now[0])
    from desktop.protocol import ExecutionMode
    s.mode = ExecutionMode.DRIVE
    return d.pick(BOX, want, **kw)


class PickTests(unittest.TestCase):
    def test_visible_scrolled_down_and_scrolled_up(self):
        for at, want in ((26, "14:00"), (26, "18:30"), (30, "09:00"), (0, "23:30"), (42, "00:00")):
            s = Screen(TIMES, "13:00", at=at)
            got = pick(s, want)
            self.assertTrue(got.ok, (at, want, got.say))
            self.assertEqual(s.value, want)
            self.assertIn("已核对", got.say)

    def test_time_written_another_way(self):
        s = Screen([("上午" if h < 12 else "下午") + f"{(h - 1) % 12 + 1}:00" for h in range(24)], "上午9:00", at=6)
        self.assertTrue(pick(s, "14:00").ok)
        self.assertEqual(s.value, "下午2:00")

    def test_popup_anywhere(self):
        for place in ("below", "above", "middle"):
            s = Screen(["不重复", "每天", "每周", "每两周", "每月"], "不重复", place=place)
            self.assertTrue(pick(s, "每两周").ok, place)
            self.assertEqual(s.value, "每两周")

    def test_long_unsorted_list_is_searched_both_ways(self):
        items = [f"城市{c}" for c in "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉"]
        for at, want in ((0, "城市酉"), (14, "城市甲")):
            s = Screen(items, "请选择", at=at)
            self.assertTrue(pick(s, want).ok, want)
            self.assertEqual(s.value, want)

    def test_short_name_finds_the_only_full_one(self):
        s = Screen(["河北省", "广东省", "广西壮族自治区", "海南省", "四川省", "云南省", "甘肃省", "青海省"], "请选择")
        self.assertTrue(pick(s, "广东").ok)
        self.assertEqual(s.value, "广东省")

    def test_never_takes_a_lookalike(self):
        for items, value, want in ((["不重复", "每天"], "每天", "重复"), (["15", "50"], "15", "5"), (["小", "中", "大"], "小", "特大"), (TIMES, "13:00", "14:15")):
            s = Screen(items, value)
            got = pick(s, want)
            self.assertFalse(got.ok, want)
            self.assertEqual(s.value, value)
            self.assertTrue(got.options)
        s = Screen(["广东省广州市", "广东省深圳市"], "请选择")
        self.assertIn("好几项都像", pick(s, "广东省").say)

    def test_already_selected_is_not_touched(self):
        s = Screen(TIMES, "14:00")
        self.assertTrue(pick(s, "14:00").ok)
        self.assertEqual(s.log, [])

    def test_failures_are_told_as_they_are(self):
        self.assertIn("没看到选项", pick(Screen(TIMES, "13:00", opens=False), "14:00").say)
        got = pick(Screen(TIMES, "13:00", at=26, stuck=True), "14:00")
        self.assertFalse(got.ok)
        self.assertIn("可是框里写的是", got.say)

    def test_risky_option_is_not_clicked(self):
        s = Screen(["编辑", "删除账号"], "编辑")
        self.assertFalse(pick(s, "删除账号", safe=lambda x, y, name: "删除" not in name).ok)
        self.assertEqual(s.value, "编辑")

    def test_words(self):
        self.assertEqual([minutes(x) for x in ("14:00", "14：00", "下午2:00", "2:00 PM", "上午12:30", "每天")], [840, 840, 840, 840, 30, None])
        self.assertTrue(holds("每两周一次", "每两周"))
        self.assertFalse(holds("不重复", "重复"))
        px = np.full((120, 200), 250, np.uint8)
        px[20:34, 30:50] = px[60:74, 30:50] = 10
        self.assertEqual([r[1] for r in rows_of(px, (0, 0, 200, 120))], [20, 60])


def run(s, script, said="把开始时间改成两点"):
    planner = FakePlanner(list(script))
    r = DesktopRunner(s, planner=planner, mode="drive", input_guard_ms=0, max_rounds=3, text_first="off", confirm=lambda *_: True)
    r.aimer.reader = s
    return r, r.run(said)


class RunnerTests(unittest.TestCase):
    def test_pick_command(self):
        for how in ('pick #1 "14:00"', 'pick 390 272 "14:00"'):
            s = Screen(TIMES, "13:00", at=26)
            run(s, [how + "\n", 'done "改好了"\n'])
            self.assertEqual(s.value, "14:00", how)

    def test_the_old_way_still_ends_up_right(self):
        """点开就全选、打字、按 Tab：以前会把下拉框关掉，白忙一场。任何软件和网页都一样。"""
        for process in ("meeting.exe", "chrome.exe", "settings.exe"):
            s = Screen(TIMES, "13:00", at=26, process=process)
            run(s, ['click #1\npress ctrl+a\ntype "14:00"\npress tab\n', 'done "改好了"\n'])
            self.assertEqual((s.value, s.typed), ("14:00", []), process)

    def test_box_that_takes_typing_still_gets_it(self):
        s = Screen(TIMES, "13:00", opens=False)
        run(s, ['click #1\npress ctrl+a\ntype "14:07"\n', 'done "改好了"\n'])
        self.assertEqual(s.typed, ["14:07"])

    def test_search_box_is_for_typing(self):
        s = Screen(["天气预报", "天气"], "", name="搜索")
        run(s, ['click #1\ntype "天气"\npress enter\n', 'done "搜好了"\n'], "在这个软件里找找天气那条记录")
        self.assertEqual(s.typed, ["天气"])

    def test_clicking_a_box_is_never_a_dead_spot(self):
        s = Screen(TIMES, "13:00", opens=False)
        r, _ = run(s, ["click #1\n", "click #1\n", 'done "好了"\n'])
        self.assertEqual(list(r.aimer.dead), [])

    def test_missing_option_is_told_to_the_planner(self):
        s = Screen(["小", "中", "大"], "小")
        r, rep = run(s, ['pick #1 "特大"\n', 'done "没有特大"\n'], "尺寸选特大")
        self.assertEqual(s.value, "小")
        self.assertTrue(any("没选成" in x.detail and "中" in x.detail for x in rep.results))

    def test_parse_and_prompt(self):
        els = ElementTable([UIElement(7, "combobox", "重复", (100, 100, 200, 40))])
        p = dsl.LineParser(1000, 1000, elements=els)
        cmd = p.parse_line('pick #7 "每两周"')
        self.assertEqual((cmd.verb, cmd.x, cmd.y, cmd.text), ("pick", 200, 120, "每两周"))
        self.assertTrue(cmd.is_write)
        self.assertIn("pick #N", SYSTEM_PROMPT)
        with self.assertRaises(dsl.DSLError):
            p.parse_line("pick #7")

    def test_a_time_is_not_a_similar_name(self):
        for said in ("预定两点呢", "你给我预定两点呢"):
            self.assertFalse(phonetic.near_miss(said, "预定会议"), said)
        self.assertTrue(phonetic.near_miss("第2集", "第3集"))
        self.assertFalse(phonetic.near_miss("加购物车", "加入购物车"))


class HintTests(unittest.TestCase):
    def test_telling_it_what_that_thing_is_means_try_again(self):
        """刚说“点了没反应”，用户说“这是个下拉列表啊”：是在教它怎么弄，不是闲聊。"""
        import fast_chat
        from types import SimpleNamespace
        def note(reply, said, ago=10):
            brain = SimpleNamespace(_fixing=False, _attempts=[{"at": 100.0, "user": "帮我填好", "reply": reply, "steps": "click"}], config=SimpleNamespace(desktop_enabled=True))
            return fast_chat.FastVoiceBrain._retry_note(brain, said, 100.0 + ago)
        failed = "我试了三次，它点了没反应，得你来点一下。"
        self.assertIn("在告诉你该怎么弄", note(failed, "这是个下拉列表啊"))
        self.assertIn("在告诉你该怎么弄", note(failed, "要先点开再往下滚"))
        self.assertEqual(note("填好了。", "这是个下拉列表啊"), "")
        self.assertEqual(note(failed, "这是个下拉列表啊", ago=90), "")


if __name__ == "__main__":
    unittest.main()
