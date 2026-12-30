"""在 QQ、微信里发消息：听懂要发给谁、发什么；找对人才打字；看到真发出去才说发了；同一句不发第二遍。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fast_chat  # noqa: E402
from desktop import chat  # noqa: E402
from desktop.chat import Chat, Msg  # noqa: E402
from desktop.ocr import Line, _smooth2  # noqa: E402
from desktop.page import Seg  # noqa: E402

W, H, ROW = 1600, 1100, 100


class App:
    """只有文字的假聊天窗口：左边列表、右边聊天、下面输入框。"""

    def __init__(self, names, friends=(), stuck=False, dead=False, draft="", hide=(), times=True):
        self.names, self.friends, self.stuck, self.dead, self.hide, self.times = list(names), list(friends), stuck, dead, set(hide), times
        self.cur, self.focus, self.input, self.query, self.sent, self.web = "", "", draft, "", [], 0
        self.logs = {}

    def lines(self):
        out = [("搜索" if not self.query else self.query, 90, 45)]
        if self.focus == "find" and self.query:
            hits = [f for f in self.friends + self.names if self.query in f]
            out += [("联系人", 80, 100)] * bool(hits) + [(f, 120, 140 + 50 * i) for i, f in enumerate(hits)]
            y = 140 + 50 * len(hits)
            out += [("聊天记录", 80, y), ("包含：" + self.query, 120, y + 50), ("搜索网络 " + self.query, 120, y + 100)]
        else:
            for i, n in enumerate(self.names):
                y = 130 + ROW * i
                out += [(n, 120, y)] * (n not in self.hide) + [("最近一句话", 120, y + 28), (f"1{i}:05", 350, y)]
        if self.cur:
            out.append((self.cur, 500, 40))
            out += [(t, 900, 200 + 60 * i) for i, t in enumerate(self.logs.get(self.cur, []))]
        out += [(self.input, 500, 880)] * bool(self.input) + [("发送", 1500, 1060)]
        return out

    def look(self, box, scale):
        got = []
        for text, x, y in self.lines():
            b = (x, y - 12, x + 22 * len(text), y + 12)
            if box is None or box[0] <= x and box[1] <= y <= box[3] and x < box[2]:
                got.append(Line(((text, b),)))
        return got

    def do(self, verb, x, y, text=""):
        if verb == "click":
            if x > 1450 and y > 1000:
                self._send()
            elif x > 480 and y > 800:
                self.focus = "in"
            elif y < 70 and x < 450:
                self.focus = "find"
            elif x < 480:
                pool = [f for f in self.friends + self.names if self.query in f] if self.query else self.names
                i = round((y - 140) / 50) if self.query else round((y - 140) / ROW)
                if 0 <= i < len(pool) and not self.stuck:
                    self.cur, self.query, self.focus = pool[i], "", ""
        elif verb == "type":
            if self.focus == "in":
                self.input += text
            elif self.focus == "find":
                self.query = text
        elif verb == "press":
            if text == "enter":
                self.web += self.focus == "find"
                if self.focus == "in":
                    self._send()
            elif text == "esc":
                self.query, self.focus = "", ""
            elif text == "backspace":
                self.input = self.input[:-1]
        return True

    def _send(self):
        if self.input and not self.dead:
            self.logs.setdefault(self.cur, []).append(self.input)
            self.sent.append((self.cur, self.input))
            self.input = ""

    def chat(self):
        return Chat((0, 0, W, H), self.look, self.do, sleep=lambda s: None)


NAMES = ["小雨", "考研交流群", "李晓琳", "妈妈"]


class HearTests(unittest.TestCase):
    def test_a_box_on_a_form_is_not_a_person(self):
        """“回复内容填谢谢分享，我试了管用”：填的是“回复内容”那一栏，没有叫“内容填谢谢分享”的人。"""
        for said in ("回复内容填谢谢分享，我试了管用", "回复内容改成楼主谢谢分享，我试了管用", "回复栏填收到，谢谢", "回复输入框打上谢谢分享，我试了",
                     "通知标题填放假通知，明天休息", "通知对象填全体员工，实习生", "回复时间填明天，下午三点", "告诉方式选电话，短信", "发给谁那栏填王伟，李娜"):
            self.assertIsNone(chat.parse(said), said)
        for said, who in (("回复小雨，我到楼下了", "小雨"), ("通知李经理，会议改到三点", "李经理"), ("通知项目群，标题改成周报了", "项目群"), ("回复张三，内容改好了，你看看", "张三")):
            self.assertEqual(chat.parse(said).who, who, said)

    def test_the_word_content_is_kept_when_it_is_what_he_says(self):
        for said, what in (("跟张三说内容改好了，你看看", "内容改好了，你看看"), ("给张三发消息说内容改好了", "内容改好了"), ("给张三发消息，内容是我到了", "我到了"), ("给张三发消息内容我到了", "我到了")):
            self.assertEqual(chat.parse(said).what, what, said)

    def test_who_and_what(self):
        for said, who, what, nth in (
                ("给黎晓林发送消息， 你好呀， 好久不见。", "黎晓林", "你好呀，好久不见", 0),
                ("跟第一个好友说话， 就说你好呀， 好久不见。", "", "你好呀，好久不见", 1),
                ("跟第一个标兵说你好", "", "你好", 1),
                ("给对话列表第一个发你好", "", "你好", 1),
                ("给最上面那个人发你好", "", "你好", 1),
                ("给小雨发消息说晚上吃啥", "小雨", "晚上吃啥", 0),
                ("发给张三，明天见", "张三", "明天见", 0),
                ("我要给张三发消息说我到了", "张三", "我到了", 0),
                ("跟他说我马上到", "", "我马上到", 0),
                ("给妈妈发个消息", "妈妈", "", 0)):
            m = chat.parse(said)
            self.assertIsNotNone(m, said)
            self.assertEqual((m.who, m.what, m.nth), (who, what, nth), said)
        self.assertEqual(chat.parse("在微信上跟李老师说论文交了").app, "微信")

    def test_just_open_the_chat(self):
        for said, who, nth in (("好， 对话列表第一个。", "", 1), ("打开第一个好友", "", 1), ("打开和小雨的聊天", "小雨", 0)):
            m = chat.parse(said)
            self.assertEqual((m.who, m.nth, m.only), (who, nth, True), said)
        a = App(NAMES)
        got = a.chat().send(chat.parse("打开和妈妈的聊天"))
        self.assertTrue(got.ok)
        self.assertIsNone(got.want)          # 没说要发：下一句话绝不能当成消息发出去
        self.assertEqual((a.cur, a.sent), ("妈妈", []))
        for said in ("打开第一个视频", "找张三的聊天记录", "和你聊天"):
            self.assertIsNone(chat.parse(said), said)

    def test_not_a_message(self):
        for said in ("跟我说说今天天气", "给我发个文件", "给妈妈发个红包", "给妈妈发一张照片", "妈妈给我发了什么", "跟张三说了什么", "我想跟你聊天",
                     "给视频点赞", "跟老师说请假怎么说比较好", "跟大家说说人工智能", "打开浏览器", "给这个文件重命名"):
            self.assertIsNone(chat.parse(said), said)

    def test_he_says_it_was_not_sent(self):
        for said in ("你没发", "你没法。", "那你发呀。", "没发出去", "没看到你发"):
            self.assertTrue(chat.complains(said), said)
        for said in ("没法打开", "谁让你重发", "发个朋友圈", "你好"):
            self.assertFalse(chat.complains(said), said)

    def test_answers(self):
        want = Msg("黎晓林", "你好")
        self.assertEqual(chat.answer(want, ["小雨", "李晓琳"], "第二个").who, "李晓琳")
        self.assertEqual(chat.answer(want, ["小雨", "李晓琳"], "是李小林").who, "李晓琳")
        self.assertEqual(chat.answer(want, ["李晓琳"], "对").who, "李晓琳")
        self.assertEqual(chat.answer(want, ["李晓琳"], "算了").who, "-")
        self.assertIsNone(chat.answer(want, ["李晓琳"], "打开浏览器"))
        self.assertEqual(chat.answer(Msg("妈妈"), (), "我晚点回去。").what, "我晚点回去")
        for said in ("打开浏览器", "Thank you.", "把声音调小"):       # 别把另一句吩咐、旁边的英文当成消息发出去
            self.assertIsNone(chat.answer(Msg("妈妈"), (), said), said)


class NameTests(unittest.TestCase):
    def test_same_sound(self):
        self.assertGreater(chat.alike("黎晓林", "李晓琳"), chat.SURE)
        self.assertLess(chat.alike("李老师", "李老板"), chat.SURE)
        self.assertLess(chat.alike("黎晓林", "小雨"), chat.MAYBE)

    def test_two_people_sound_the_same(self):
        self.assertIsNone(chat.choose("王伟", ["王伟", "王薇"])[0])
        self.assertEqual(chat.choose("王薇", ["王伟", "王薇"], exact=True)[0], 1)

    def test_a_row_whose_time_was_not_read(self):
        segs = [Seg("小雨", (120, 118, 164, 142))]
        for i, n in enumerate(NAMES[1:], 1):
            segs += [Seg(n, (120, 118 + 100 * i, 120 + 22 * len(n), 142 + 100 * i)), Seg("昨天", (420, 118 + 100 * i, 464, 142 + 100 * i))]
        got, edge = chat.rows(segs, (0, 0, W, H))
        self.assertEqual([r.name for r in got], NAMES)
        self.assertEqual(edge, 464)


class SendTests(unittest.TestCase):
    def test_right_person_once(self):
        for msg, to in ((Msg("小雨", "你好呀"), "小雨"), (Msg("黎晓林", "你好呀"), "李晓琳"), (Msg("", "你好呀", nth=1), "小雨"), (Msg("", "你好呀", nth=3), "李晓琳")):
            a = App(NAMES)
            got = a.chat().send(msg)
            self.assertTrue(got.ok, got)
            self.assertEqual(a.sent, [(to, "你好呀")])

    def test_search_without_enter(self):
        a = App(NAMES, friends=["周杰"])
        self.assertTrue(a.chat().send(Msg("周杰", "明天见")).ok)
        self.assertEqual((a.sent, a.web), ([("周杰", "明天见")], 0))

    def test_unknown_name_asks(self):
        a = App(NAMES)
        got = a.chat().send(Msg("孙悟空", "在不在"))
        self.assertFalse(got.ok)
        self.assertIn("小雨", got.say)
        self.assertEqual((a.sent, a.input, a.web, a.query), ([], "", 0, ""))
        again = chat.answer(got.want, got.options, "第一个")
        self.assertTrue(a.chat().send(again).ok)
        self.assertEqual(a.sent, [("小雨", "在不在")])

    def test_wrong_chat_types_nothing(self):
        a = App(NAMES, stuck=True)
        a.cur = "考研交流群"
        got = a.chat().send(Msg("妈妈", "我到了"))
        self.assertFalse(got.ok)
        self.assertEqual((a.sent, a.input), ([], ""))

    def test_not_sent_is_not_called_sent(self):
        a = App(NAMES, dead=True)
        got = a.chat().send(Msg("妈妈", "我到了"))
        self.assertFalse(got.ok)
        self.assertIn("没发出去", got.say)

    def test_draft_is_left_alone(self):
        a = App(NAMES, draft="今天的钱我已经转")
        self.assertFalse(a.chat().send(Msg("妈妈", "我到了")).ok)
        self.assertEqual((a.sent, a.input), ([], "今天的钱我已经转"))

    def test_never_twice(self):
        a = App(NAMES)
        a.chat().send(Msg("妈妈", "我到了"))
        got = a.chat().send(Msg("妈妈", "我到了"), again=True)
        self.assertTrue(got.ok)
        self.assertEqual(a.sent, [("妈妈", "我到了")])

    def test_needs_the_words(self):
        a = App(NAMES)
        got = a.chat().send(Msg("妈妈"))
        self.assertIn("说什么", got.say)
        self.assertEqual(got.want.who, "")
        self.assertTrue(a.chat().send(chat.answer(got.want, got.options, "我晚点回去")).ok)
        self.assertEqual(a.sent, [("妈妈", "我晚点回去")])


class RunnerTests(unittest.TestCase):
    """从一句话到发出去：窗口切换、追问、补答、“你没发”都走真正的执行器。"""

    def setUp(self):
        from desktop.backends.fake import FakeBackend
        from desktop.protocol import Platform
        from desktop.runner import DesktopRunner
        from desktop.scene import Scene, WindowInfo
        app = self.app = App(NAMES)

        class Desk(FakeBackend):
            front = 0

            def scene(self):
                return Scene(windows=[WindowInfo(1, 11, "论文.docx - Word", "winword.exe", foreground=not self.front), WindowInfo(2, 22, "QQ", "QQ.exe", foreground=bool(self.front))])

            def window_op(self, w, op):
                self.front = 1
                return True

            def _apply(self, cmd, mode):
                return str(app.do(cmd.verb, cmd.x or 0, cmd.y or 0, cmd.text if cmd.verb == "type" else (cmd.keys or [""])[-1]))

        self.desk = Desk(W, H, platform=Platform.WINDOWS, process_name="QQ.exe", window_title="QQ", elements=[])
        self.r = DesktopRunner(self.desk, planner=None, mode="drive", input_guard_ms=0, confirm=lambda *_: True)
        self.r.aimer.reader = SimpleNamespace(read=lambda px, box=None, scale=1: app.look(box, scale))
        sleep = patch("desktop.runner.chat.time.sleep", lambda s: None)
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_send_then_he_says_not_sent(self):
        rep = self.r.run("给黎晓林发消息，你好呀")
        self.assertEqual((rep.route, self.app.sent), ("message", [("李晓琳", "你好呀")]))
        self.assertIn("李晓琳", rep.done)
        for said in ("你没法。", "那你发呀。", "给黎晓林发消息，你好呀"):
            self.assertTrue(self.r.awaiting(said) or chat.parse(said))
            self.assertIn("没再发第二遍", self.r.run(said).done)
        self.assertEqual(len(self.app.sent), 1)

    def test_a_name_he_just_picked_is_not_asked_twice(self):
        """刚答过“是王薇”，列表里还有个听着一样的王伟：就发给王薇，不再问一遍。"""
        self.app.names = ["王伟", "王薇", *NAMES]
        with patch.object(chat.Chat, "search", return_value=(None, ["王伟", "王薇"])):
            self.assertIn("哪个", self.r.run("给王薇发消息，你好呀").done)
            self.assertEqual(self.app.sent, [])
            self.r._msg_ask, self.r.certain = None, "王薇"
            self.r.run("给王薇发消息，你好呀")
        self.assertEqual(self.app.sent, [("王薇", "你好呀")])

    def test_question_then_answer(self):
        self.assertIn("说什么", self.r.run("给妈妈发个消息").done)
        self.assertFalse(self.r.awaiting("打开浏览器"))
        self.assertTrue(self.r.awaiting("我晚点回去"))
        self.r.run("我晚点回去")
        self.assertEqual(self.app.sent, [("妈妈", "我晚点回去")])

    def test_say_no(self):
        self.assertIn("哪个", self.r.run("给孙悟空发消息，在不在").done)
        self.assertEqual(self.r.run("算了").done, "好，不发了。")
        self.assertEqual(self.app.sent, [])


class BrainTests(unittest.TestCase):
    def brain(self, **kw):
        b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
        b.__dict__.update(dict(clock=lambda: 100.0, _asked=None, _attempts=[], config=SimpleNamespace(desktop_enabled=True), _desktop_runner=None, _runner=None), **kw)
        return b

    def test_short_answer_completes_the_request(self):
        b = self.brain(_asked=(95.0, "要最小化哪个窗口？", "最小化大型创口"))
        self.assertEqual(b._filled_in("当前窗口。"), "最小化当前窗口")
        self.assertEqual(b._filled_in("算了"), "算了")
        self.assertEqual(self.brain()._filled_in("当前窗口。"), "当前窗口。")

    def test_search_there_instead(self):
        b = self.brain(_attempts=[{"at": 90.0, "user": "搜索游民李某。", "reply": "", "steps": ""}])
        self.assertEqual(b._filled_in("我让你在抖音搜索。"), "在抖音搜索游民李某")

    def test_said_twice_in_one_breath(self):
        self.assertEqual(fast_chat._neat("嗯， 搜索游民李某。 搜索游民李某。"), "搜索游民李某。")
        self.assertEqual(fast_chat._neat("下一个。下一个。"), "下一个。下一个。")

    def test_messages_go_straight_to_work(self):
        b = self.brain()
        self.assertTrue(b._messaging("给小雨发消息说晚上吃啥"))
        self.assertFalse(b._messaging("今天天气怎么样"))

    def test_close_yourself(self):
        for s in ("把你自己关掉吧", "关掉悬浮窗", "退出仓颉"):
            self.assertTrue(fast_chat.QUIT_RE.match(s), s)
        for s in ("关掉这个网页", "退出全屏", "关掉微信"):
            self.assertFalse(fast_chat.QUIT_RE.match(s), s)

    def test_keep_scrolling_is_instant(self):
        from desktop.instant import InstantRouter
        from desktop.protocol import Platform
        for s in ("再往下翻一点", "继续往下翻", "往下翻观看历史"):
            m = InstantRouter().route(s, Platform.WINDOWS, "tabbit.exe", "抖音 - Tabbit")
            self.assertTrue(m is not None and m.dsl[0].startswith("scroll down"), s)


class RhythmTests(unittest.TestCase):
    def test_sentence_end_is_longer_than_comma(self):
        import server
        self.assertEqual(server.split_speech("打开了。你想看哪个？"), ["打开了。", "你想看哪个？"])
        self.assertEqual(server.split_speech("好。马上看。"), ["好。马上看。"])
        self.assertGreater(server.pause_after("打开了。"), server.pause_after("第一个，"))

    def test_long_comma_pause_is_shortened(self):
        import talk
        sr = 22050
        tone = (0.2 * np.sin(np.arange(sr // 2) * 0.1)).astype(np.float32)
        x = np.concatenate([tone, np.zeros(int(sr * 0.32), np.float32), tone])
        y = talk.even_pauses(x, sr)
        self.assertAlmostEqual(len(y) / sr, 1.14, delta=0.03)
        self.assertEqual(len(talk.even_pauses(tone, sr)), len(tone))

    def test_quotes_and_dashes_are_not_read(self):
        import talk
        self.assertEqual(talk.Voice.clean("“容易”是相对的——对方愿意听"), "容易是相对的，对方愿意听")


class SmoothTests(unittest.TestCase):
    def test_twice_as_big_and_no_jagged_edge(self):
        g = np.zeros((6, 8), np.uint8)
        g[:, 4:] = 200
        out = _smooth2(g)
        self.assertEqual(out.shape, (12, 16))
        self.assertEqual(sorted(set(out[5].tolist())), [0, 50, 150, 200])


if __name__ == "__main__":
    unittest.main()
