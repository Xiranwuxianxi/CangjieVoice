"""在软件里一步步点：菜单点开了接着点、点成了就停、同一句话绝不发两遍。假软件 + 假模型，不联网。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desktop import phonetic  # noqa: E402
from desktop.deepseek import build_messages  # noqa: E402
from desktop.runner import _HALFWAY, _ONLY_HE_CAN, _STEP, _TAP  # noqa: E402
from tests.test_page import H, W, Screen, line, runner  # noqa: E402

BAR = [("文件", 20, 20), ("开始", 90, 20), ("插入", 160, 20), ("引用", 230, 20), ("视图", 300, 20)]


def at(label, x, y):
    return f'click {(x + len(label) * 10) * 1000 // W} {(y + 10) * 1000 // H} "{label}"\n'


class App(Screen):
    """states：每个样子屏幕上有哪些字；moves：在哪个样子点了什么会变成哪个样子。"""

    def __init__(self, states, moves, proc="WINWORD.EXE", title="论文.docx - Word", start="start"):
        self.states, self.moves, self.state, self.typed = states, moves, start, ""
        super().__init__([], opens=False)
        self.process_name, self.window_title = proc, title
        self.show(start)

    def show(self, state):
        self.state = state
        self.lines = [line(t, x, y) for t, x, y in self.states[state]]
        self._pixels[:] = 240
        self._pixels[100:500, 100:900] = 60 + 35 * list(self.states).index(state)
        for _, x, y in self.states[state]:
            self._pixels[y:y + 20, x:x + 30] = 10

    def _apply(self, cmd, mode):
        self.log.append(cmd.to_dsl())
        if cmd.verb == "click":
            hit = next((t for t, x, y in self.states[self.state] if x - 10 <= cmd.x <= x + 20 * len(t) + 10 and y - 10 <= cmd.y <= y + 30), "")
            self.show(self.moves.get((self.state, hit), self.state))
        elif cmd.verb == "type":
            self.typed = cmd.text
        elif cmd.verb == "press" and "enter" in cmd.keys and self.typed:
            self.show(self.moves.get((self.state, "enter"), self.state))
        return "ok"

    def clicks(self):
        return [x for x in self.log if x.startswith("click")]


def word():
    return App({"start": BAR + [("人工智能研究", 200, 600)], "ins": BAR + [("表格", 40, 80), ("图片", 120, 80), ("页码", 200, 80)],
                "done": BAR + [("人工智能研究", 200, 600), ("姓名", 300, 700), ("成绩", 400, 700)]},
               {("start", "插入"): "ins", ("ins", "表格"): "done", ("done", "插入"): "ins"})


class MenuTests(unittest.TestCase):
    def test_opening_a_menu_is_not_the_end(self):
        s = word()
        r, p = runner(s, at("插入", 160, 20), 'done "已打开插入菜单，请选择表格。"\n', at("表格", 40, 80), 'done "表格插好了。"\n')
        rep = r.run("插入一个表格")
        self.assertEqual((rep.done, s.state), ("表格插好了。", "done"))

    def test_second_step_reads_the_new_words_without_a_picture(self):
        s = word()
        r, p = runner(s, at("插入", 160, 20), at("表格", 40, 80), 'done "表格插好了。"\n')
        self.assertEqual(r.run("插入一个表格").done, "表格插好了。")
        self.assertIs(p.requests[1].vision, False)
        text = build_messages(p.requests[1])[1]["content"]
        self.assertIsInstance(text, str)
        self.assertIn("表格、图片、页码", text)
        self.assertIn("办公软件", text)

    def test_going_back_to_the_first_button_is_stopped_once(self):
        s = word()
        r, p = runner(s, at("插入", 160, 20), at("表格", 40, 80), at("插入", 160, 20), at("插入", 160, 20), 'done "表格插好了。"\n', 'done "表格插好了。"\n')
        rep = r.run("插入一个表格")
        self.assertEqual((rep.done, s.state, len(s.clicks())), ("表格插好了。", "done", 2))

    def test_what_only_he_can_do_is_left_to_him(self):
        for t in ("已打开插入菜单，请选择表格", "打开了设置，看看有没有清晰度", "请你点一下导出"):
            self.assertTrue(_HALFWAY.search(t) and not _ONLY_HE_CAN.search(t), t)
        for t in ("请输入密码", "请扫码登录，再点确认", "请选哪一个？"):
            self.assertFalse(_HALFWAY.search(t) and not _ONLY_HE_CAN.search(t), t)


class OneTapTests(unittest.TestCase):
    def video(self):
        a, b = [("点赞", 100, 700), ("收藏", 300, 700), ("弹幕", 500, 700), ("狂飙第3集", 40, 40)], [("已赞", 100, 700), ("收藏", 300, 700), ("弹幕", 500, 700), ("狂飙第3集", 40, 40)]
        c = [("点赞", 100, 700), ("已收藏", 300, 700), ("弹幕", 500, 700), ("狂飙第3集", 40, 40)]
        return App({"start": a, "liked": b, "saved": c}, {("start", "点赞"): "liked", ("liked", "已赞"): "start", ("start", "收藏"): "saved", ("saved", "已收藏"): "start"},
                   proc="tabbit.exe", title="狂飙_哔哩哔哩_bilibili")

    def test_like_is_one_click(self):
        s = self.video()
        r, p = runner(s, at("点赞", 100, 700), at("已赞", 100, 700))
        self.assertEqual((r.run("点个赞").done, s.state, len(p.requests)), ("点上赞了。", "liked", 1))

    def test_saving_twice_would_undo_it(self):
        s = self.video()
        r, p = runner(s, at("收藏", 300, 700), *[at("已收藏", 300, 700)] * 3, 'done "收藏好了。"\n')
        r.run("收藏这个视频")
        self.assertEqual((s.state, len(s.clicks())), ("saved", 1))

    def test_next_moves_one_step(self):
        eps = {f"e{i}": [("下一集", 100, 700), (f"正在播放第{i}集", 40, 40), ("评论", 300, 700)] for i in range(1, 5)}
        for said, asked in (("下一集", 0), ("帮我放下一集", 1)):      # 屏幕上就写着“下一集”：本机直接点；说得长一点，模型一直想点也只走一步
            s = App(eps, {(f"e{i}", "下一集"): f"e{i + 1}" for i in range(1, 4)}, proc="tabbit.exe", title="狂飙", start="e1")
            r, p = runner(s, *[at("下一集", 100, 700)] * 3)
            r.run(said)
            self.assertEqual((s.state, len(s.clicks()), len(p.requests)), ("e2", 1, asked), said)

    def test_which_words_mean_one_tap(self):
        for t in ("下一集", "上一张", "切到下一页", "帮我放下一个视频吧", "下一题。"):
            self.assertTrue(_STEP.fullmatch(t), t)
        for t in ("下一集讲什么", "下载一集", "下一集然后全屏", "看第五集"):
            self.assertFalse(_STEP.fullmatch(t), t)
        self.assertTrue(_TAP.search("给他点个赞"))
        self.assertFalse(_TAP.search("赞助商是谁"))


class SendOnceTests(unittest.TestCase):
    BASE = [("张三", 500, 20), ("妈妈", 60, 200), ("李老师", 60, 300), ("晚上吃啥", 500, 200), ("发送", 1200, 850)]

    def chat(self, lands=True):
        return App({"start": self.BASE, "sent": self.BASE + [("吃火锅", 1100, 400)]}, {("start", "enter"): "sent"} if lands else {}, proc="Weixin.exe", title="微信")

    def test_never_sent_twice(self):
        s = self.chat()
        r, p = runner(s, 'type "吃火锅"\npress enter\ndone "回复了。"\n', 'type "吃火锅"\npress enter\n', 'done "回复张三了。"\n')
        rep = r.run("回复他吃火锅")
        self.assertEqual([x for x in s.log if x.startswith("type")], ['type "吃火锅"'])
        self.assertEqual(rep.done, "回复张三了。")
        self.assertTrue(any("别再打一遍" in h for h in p.requests[1].history))

    def test_a_small_new_bubble_is_noticed(self):
        """多出来一个小气泡，整屏看几乎没变，也得认出来已经发过了。"""
        s = self.chat()
        s.show = lambda state, show=s.show, px=s._pixels.copy(): (show(state), s._pixels.__setitem__(slice(None), px))
        r, p = runner(s, 'type "吃火锅"\npress enter\n', 'type "吃火锅"\npress enter\n', 'done "回复张三了。"\n')
        r.run("回复他吃火锅")
        self.assertEqual(sum(x.startswith("type") for x in s.log), 1)

    def test_typed_in_the_wrong_place_may_be_typed_again(self):
        s = self.chat(lands=False)
        r, p = runner(s, 'type "吃火锅"\npress enter\ndone "回复了。"\n', 'type "吃火锅"\npress enter\n', 'done "好了。"\n')
        r.run("回复他吃火锅")
        self.assertEqual(sum(x.startswith("type") for x in s.log), 2)

    def test_twice_when_he_says_twice(self):
        s = self.chat()
        r, p = runner(s, 'type "吃火锅"\npress enter\n', 'type "吃火锅"\npress enter\n', 'done "发了两遍。"\n')
        r.run("发两遍吃火锅")
        self.assertEqual(sum(x.startswith("type") for x in s.log), 2)

    def test_chat_software_hint(self):
        r, p = runner(self.chat(), 'done "妈妈没说话。"\n')
        r.run("妈妈说什么了")
        self.assertIn("摄像机是视频通话", build_messages(p.requests[0])[1]["content"])


class NameTests(unittest.TestCase):
    def test_same_thing_said_differently(self):
        for said, name in (("看那个做红烧肉的", "三分钟学会红烧肉"), ("做个柱状图", "柱形图"), ("插入一个扇形图", "饼图"), ("看那个讲猫的", "讲猫的视频合集")):
            self.assertFalse(phonetic.near_miss(said, name), (said, name))
        for said, name in (("打开冬季度报表", "雪季度报表"), ("看第2集", "第3集")):
            self.assertTrue(phonetic.near_miss(said, name), (said, name))


if __name__ == "__main__":
    unittest.main()
