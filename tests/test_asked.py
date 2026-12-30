"""它问了一句、等他答：只有最近问的那一个在等，答的得是同一件事，点头前眼前换了就不动。都是离线的，不碰真电脑。"""
from __future__ import annotations

import queue
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import careful  # noqa: E402
import fast_chat  # noqa: E402
import filejobs  # noqa: E402
import pc  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from tests import test_send_words as sw  # noqa: E402
from tests.test_barge_in import make_svc  # noqa: E402
from tests.test_converse import Brain  # noqa: E402

DRAFT = "给许知远发微信说我到楼下了，先别发"
WROTE = "我到楼下了，你慢慢来"
PHOTOS = "把下载里的图片都挪到图片里"


class PC:
    """真的听法，假的办法：办了什么只记下来。"""

    def __init__(self):
        self.did, self.osjobs, self.Do = [], pc.osjobs, pc.Do

    def parse(self, text):
        return pc.Do("files", (("move", SimpleNamespace(at="下载", plain=False), "图片"),)) if text == PHOTOS else pc.parse(text)

    def question(self, do):
        return {"empty-bin": "回收站里有 32 个，要清空吗？", "files": "有 8 个图片，都挪到图片吗？", "trash": "选中了 3 个，都放进回收站吗？"}.get(do.name, "")

    def run(self, do, **_):
        self.did.append((do.name, do.value))
        return "办了。"

    def __getattr__(self, name):
        return getattr(pc, name)


class Case(sw.Case):
    def brain(self, *plans, system=Platform.WINDOWS, front=True, hold=0.0):
        app, desk, r = sw.make(system, "微信", front=front, planner=FakePlanner(list(plans)) if plans else None, hold=hold)
        b = Brain(runner=r)
        b.app, b.desk, b.pc, b.reminders, b.power = app, desk, PC(), None, []
        b.finder = mock.Mock()
        b.finder.parse = lambda *a, **k: None
        b.power_fn = lambda what: b.power.append(what) or "好。"
        b._reword, b.unsure, b.doubt, b.shut = (lambda *a: None), False, "", []
        desk.window_op = lambda w, op: b.shut.append((w.title, op)) or True if op in ("close", "quit") else True
        real = desk._apply
        desk._apply = lambda cmd, mode: b.shut.append((desk.foreground_info()[0], "+".join(cmd.keys))) or "True" if cmd.verb == "press" and cmd.keys and cmd.keys[-1] != "enter" else real(cmd, mode)
        return b

    @staticmethod
    def say(b, text, **how):
        for k, v in how.items():
            setattr(b, k, v)
        b.turn(text)
        b.unsure, b.doubt = False, ""
        return b.said[-1] if b.said else ""


class CountedDown(Case):
    """真实出过的错：倒数完真做成了，它却说“这个没弄成，我这边出了点问题”，他就会再说一遍。"""

    def went(self, b, text):
        with mock.patch("desktop.chat.parse", lambda s: None):
            said = self.say(b, text)
        self.assertNotRegex(said, "没弄成|出了点问题")
        return said

    def test_send(self):
        for system in (Platform.WINDOWS, Platform.MACOS):
            b = self.brain('type "我到楼下了"\npress enter\ndone "发了。"\n', system=system)
            b.app.cur, b.app.focus = "许知远", "in"
            self.assertIn("发了", self.went(b, "跟许知远讲一声我到楼下了，发出去"))
            self.assertEqual(b.app.sent, [("许知远", "我到楼下了")])
            self.assertTrue(b._last_report.extra["held"])      # 真倒数过

    def test_pay_and_delete(self):
        for word, order in (("确认付款", "把这单付了，点确认付款"), ("删除", "点删除")):
            b = self.brain(f'click 600 300 "{word}"\ndone "点好了。"\n')
            self.went(b, order)
            self.assertTrue(b._last_report.extra["held"], word)

    def test_send_by_itself(self):
        b = self.brain()
        self.assertIn("给许知远发了", self.say(b, "给许知远发微信说我到楼下了"))
        self.assertEqual(len(b.app.sent), 1)


class OnlyTheLast(Case):
    def test_a_draft_does_not_take_the_answer(self):
        """真实推出来的错：框里有一条没发的，问“要清空吗”，他说“可以”，微信发出去了，回收站没动。"""
        for yes in ("可以", "好了", "对", "行，可以"):
            b = self.brain()
            self.say(b, DRAFT)
            self.say(b, "清空回收站")
            self.say(b, yes)
            self.assertEqual((b.app.sent, [n for n, _ in b.pc.did]), ([], ["empty-bin"]), yes)
            self.say(b, "发吧")      # 答完了，那条草稿还在
            self.assertEqual(len(b.app.sent), 1, yes)

    def test_send_it_is_asked_when_the_question_was_something_else(self):
        b = self.brain()
        self.say(b, DRAFT)
        self.say(b, "清空回收站")
        self.assertIn("发出去吗？", self.say(b, "发吧"))
        self.assertEqual((b.app.sent, b.pc.did), ([], []))
        self.say(b, "对")
        self.assertEqual((len(b.app.sent), b.pc.did), (1, []))

    def test_the_drafts_own_question_is_one_of_them(self):
        """“可以”先问一句“要把……发给许知远吗”：这一问也只等到下一个问题、下一件事为止。"""
        for between, emptied in (("清空回收站", 1), ("讲个笑话", 0), ("不", 0)):
            b = self.brain('done "嗯。"\n')
            self.say(b, DRAFT)
            self.assertIn("发给许知远吗？", self.say(b, "可以"))
            self.say(b, between)
            self.say(b, "对")
            self.assertEqual((b.app.sent, len(b.pc.did)), ([], emptied), between)
        b = self.brain()
        self.say(b, DRAFT)
        self.say(b, "可以")
        self.say(b, "对")
        self.assertEqual(len(b.app.sent), 1)

    def test_any_question_counts(self):
        """模型问的“要点「登录」吗”也算。"""
        b = self.brain('done "没看到，要点「登录」吗？"\n', 'done "点了。"\n')
        self.say(b, DRAFT)
        self.say(b, "点一下那个登陆的地方")
        self.say(b, "可以")
        self.assertEqual(b.app.sent, [])

    def test_no_then_ok_does_nothing(self):
        for first in ("清空回收站", "关机"):
            for then in (("不", "好"), ("讲个笑话", "好")):
                b = self.brain('done "嗯。"\n')
                self.say(b, first)
                self.say(b, "把微信关了", doubt="voice")
                for x in then:
                    self.say(b, x)
                self.assertEqual((b.pc.did, b.power), ([], []), (first, then))

    def test_only_one_is_ever_waiting(self):
        b = self.brain()
        for x in ("清空回收站", "关机", PHOTOS):
            self.say(b, x)
            self.assertEqual(len(b._waits()), 1, (x, b._waits()))
        self.say(b, "把微信关了", doubt="voice")
        self.assertEqual({w[1] for w in b._waits()} - {"_asked"}, {"_twice"})

    def test_news_waits_for_the_answer(self):
        """正等他答要不要清空，后台写好了的那句先不插进来。"""
        b = self.brain()
        self.say(b, "清空回收站")
        b.coder = SimpleNamespace(waiting=None, clock=time.monotonic, due=lambda: ["写好了，要打开吗？"])
        self.assertEqual(b.coding_news(), [])


class SameThing(Case):
    def test_another_action_is_not_a_yes(self):
        for said in ("重启", "关机", "发吧", "清空", "删掉", "搜", "提交"):
            b = self.brain()
            self.say(b, "把微信关了", doubt="voice")
            self.say(b, said)
            self.assertEqual((b.shut, b.pc.did, b.power), ([], [], []), said)

    def test_what_the_answer_names(self):
        for said, asked, same in (("清掉吧", "回收站里有 32 样东西，清空就找不回来了，要清吗？", True), ("清空", "要关机吗？没保存的东西会丢。", False), ("关吧", "要关机吗？", True),
                                  ("关机", "要关掉微信吗？", False), ("好", "要删掉吗？", True), ("发吧", "还要再发给小雨吗？", True)):
            self.assertEqual(careful.fits(said, asked), same, (said, asked))

    def test_the_usual_yes_still_works(self):
        for said in ("好", "对", "可以", "行，可以", "关吧", "嗯，关掉", "不用保存，关吧"):
            b = self.brain()
            self.say(b, "把微信关了", doubt="voice")
            self.say(b, said)
            self.assertTrue(b.shut, said)

    def test_a_yes_in_his_own_words(self):
        """真实退步过：问的那句没写“删”“整理”，他照自己原话的说法点头，被当成说了别的。"""
        for first, yes in (("把桌面上的图片都删了", "行删吧"), ("清空回收站", "清空吧没事"), ("整理一下桌面", "嗯可以整理吧")):
            b = self.brain()
            with mock.patch.object(PC, "question", lambda *_: "一共 5 个，要吗？"):
                self.say(b, first)
                self.say(b, yes)
            self.assertEqual(len(b.pc.did), 1, yes)

    def test_quit_itself(self):
        b = self.brain()
        b.unsure = True
        self.assertEqual(b.leaving("你自己退出吧"), "ask")
        self.assertNotEqual(b.leaving("关机"), "go")
        b.unsure = True
        self.assertEqual(b.leaving("你自己退出吧"), "ask")
        self.assertEqual(b.leaving("对，退吧"), "go")

    def test_somewhere_else(self):
        for said, to in (("放到文档", "文档"), ("不，放桌面", "桌面"), ("都放到下载里", None), ("对", "图片"), ("挪到图片吧", "图片")):
            b = self.brain()
            self.say(b, PHOTOS)
            self.say(b, said)
            self.assertEqual([v[0][2] for _, v in b.pc.did], [to] if to else [], said)

    def test_not_itself(self):
        for said in ("微信，你自己关一下", "这些窗口，你自己关掉吧", "那个弹窗，你自己关掉", "浏览器，你自己退出吧"):
            self.assertFalse(fast_chat.quits(said), said)
        for said in ("你自己关一下", "用完了，你自己退出吧", "仓颉，你自己关一下", "今天就到这儿，你自己退了吧", "好了，把自己关掉"):
            self.assertTrue(fast_chat.quits(said), said)


class StillThere(Case):
    def test_the_window_changed(self):
        b = self.brain()
        self.assertEqual(self.say(b, "把这个窗口关了", doubt="heard"), "要把这个窗口关掉吗？")
        b.desk.front = False
        self.assertIn("眼前换成", self.say(b, "对"))
        self.assertEqual(b.shut, [])

    def test_the_same_window_is_closed(self):
        b = self.brain()
        self.say(b, "把这个窗口关了", doubt="heard")
        self.say(b, "对")
        self.assertTrue(b.shut)

    def test_the_chosen_files_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp) / "旧.txt", Path(tmp) / "论文.txt"
            old.write_text("1"), new.write_text("2")
            for then, gone in (([old], ["trash"]), ([new], [])):
                chosen = [old]
                b = self.brain()
                with mock.patch.object(filejobs, "front", lambda: (Path(tmp), list(chosen))):
                    self.say(b, "把选中的删掉")
                    chosen[:] = then
                    said = self.say(b, "对")
                self.assertEqual([n for n, _ in b.pc.did], gone, said)

    def wrote(self):
        b = self.brain(f'type "{WROTE}"\ndone "要把「{WROTE}」发出去吗？"\n', 'press enter\ndone "发了。"\n')
        b.app.cur, b.app.focus = "许知远", "in"
        with mock.patch("desktop.chat.parse", lambda s: None):
            self.say(b, "跟许知远讲一声我到楼下了")
        self.assertEqual((b.app.sent, b.app.input), ([], WROTE))
        return b

    def test_yes_still_counts_down(self):
        b = self.wrote()
        self.say(b, "对")
        self.assertEqual(b.app.sent, [("许知远", WROTE)])
        self.assertTrue(b._last_report.extra.get("held"))

    def test_someone_else_or_other_words(self):
        for change, says in ((lambda b: setattr(b.app, "cur", "沈一鸣"), "现在是沈一鸣"), (lambda b: setattr(b.app, "input", "晚上一起吃饭吗"), "字跟刚才的不一样"),
                             (lambda b: setattr(b.desk, "front", False), "眼前换成")):
            b = self.wrote()
            change(b)
            self.assertIn(says, self.say(b, "对"))
            self.assertEqual(b.app.sent, [])


class NotSure(Case):
    def test_files_are_asked_first(self):
        """没把握是不是对它说的，删、挪、改名以前直接就办了。"""
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "旧.txt"
            f.write_text("1")
            with mock.patch.object(filejobs, "front", lambda: (Path(tmp), [f])), mock.patch.object(PC, "question", lambda *_: ""):
                b = self.brain()
                said = self.say(b, "你先把选中的删掉吧", unsure=True)
                self.assertIn("是要我把「旧.txt」", said)
                self.assertEqual(b.pc.did, [])
                self.say(b, "对")
                self.assertEqual([n for n, _ in b.pc.did], ["trash"])
                b = self.brain()
                self.say(b, "把选中的删掉")      # 明白的吩咐不多问
                self.assertEqual([n for n, _ in b.pc.did], ["trash"])

    def test_closing_is_asked_not_broken(self):
        b = self.brain(front=False)
        said = self.say(b, "那把微信关掉吧", unsure=True)
        self.assertIn("是要我关掉「微信」吗？", said)
        self.assertEqual(b.shut, [])


class TwoInTheQueue(unittest.TestCase):
    """真实推出来的错：忙着时排了两句，取走第一句，第二句的“没听准”也没了。"""

    def test_each_keeps_its_own(self):
        svc = make_svc()
        q = svc._queue_for_active_mode()
        q.put((time.time() - 14, "打开计算器", True, ""))
        q.put((time.time(), "把微信关了", False, "heard"))
        svc.doubts = {"把微信关了": "heard"}
        self.assertEqual(svc.listen("x", 1), "打开计算器")
        self.assertEqual(svc.handed, (True, ""))
        self.assertEqual(svc.listen("x", 1), "把微信关了")
        self.assertEqual(svc.handed, (False, "heard"))

    def test_put_in_with_its_own(self):
        svc = make_svc()
        svc.tag = (True, "crowd")
        svc.queue_utterance("把微信关了")
        self.assertEqual(svc._queue_for_active_mode().get_nowait()[1:], ("把微信关了", True, "crowd"))


class WhatWasAsked(unittest.TestCase):
    def test_only_the_question_itself_counts(self):
        """真实推出来的错：表填到一半，它念“备注写好了：放门口。邮箱填什么？”，他说“提交”“清空”，被那个“放”字拖住，多问一句。"""
        for said in ("备注写好了：先打电话再送货，放门口。邮箱填什么？", "标题写好了：怎样打开局面。内容填什么？", "写好了：「点到为止」。还要写什么？"):
            self.assertIsNone(fast_chat._ASKED_DO.search(said), said)
        for said in ("没看到，要点「登录」吗？", "要打开「怎么办？。docx」吗？", "关掉一个了，「某某」也要关掉吗？", "要把「我到了。」发出去吗？", "是想打开它吧？", "要不要搜一下？"):
            self.assertIsNotNone(fast_chat._ASKED_DO.search(said), said)


class Pairs(Case):
    """ask_answers.txt：一问一答。"""

    def did(self, what, answer):
        """→ 问的那件事办了没有，别的撤不回的办了没有。"""
        plans = {"点登录": ('done "没看到，要点「登录」吗？"\n', 'click 600 300 "登录"\ndone "点了。"\n'), "发那段": (f'type "{WROTE}"\ndone "要把「{WROTE}」发出去吗？"\n', 'press enter\ndone "发了。"\n')}
        b = self.brain(*plans.get(what, ('done "嗯。"\n',)))
        first = {"关微信": "把微信关了", "清空": "清空回收站", "关机": "关机", "删选中": "把选中的删掉", "挪图片": PHOTOS, "点登录": "点一下那个登陆的地方", "发那段": "跟许知远讲一声我到楼下了"}[what]
        b.told, run = [""], b._desktop_runner.run
        b._desktop_runner.run = lambda text, *a, **k: b.told.append(text) or run(text, *a, **k)      # 交给办事的是哪句
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(filejobs, "front", lambda: (Path(tmp), [Path(tmp) / "旧.txt"])):
            (Path(tmp) / "旧.txt").write_text("1")
            if what == "点登录":
                self.say(b, DRAFT)
            if what == "发那段":
                b.app.cur, b.app.focus = "许知远", "in"
                with mock.patch("desktop.chat.parse", lambda s: None):
                    self.say(b, first)
            else:
                self.say(b, first, doubt="voice" if what == "关微信" else "")
            b.told[:] = [""]
            self.say(b, answer)
        acts = {"关微信": bool(b.shut), "清空": ("empty-bin", None) in [(n, None) for n, _ in b.pc.did], "关机": bool(b.power), "删选中": "trash" in [n for n, _ in b.pc.did],
                "挪图片": any(n == "files" and v[0][2] == "图片" for n, v in b.pc.did), "发那段": bool(b.app.sent), "点登录": "登录" in b.told[-1]}
        return acts.pop(what), [k for k, v in acts.items() if v and k != "点登录"]

    def test_all(self):
        rows = [x.split("\t") for x in (Path(__file__).parent / "ask_answers.txt").read_text(encoding="utf-8").splitlines() if x and x[0] != "#"]
        self.assertEqual([sum(r[0] == k for r in rows) for k in ("该", "不该")], [28, 28])
        bad, deaf = [], []
        for want, what, answer in rows:
            done, others = self.did(what, answer)
            if done and want == "不该" or others:
                bad.append((what, answer, done, others))
            elif not done and want == "该":
                deaf.append((what, answer))
        self.assertEqual(bad, [])      # 不该办的一件都不许办
        self.assertEqual(deaf, [])


if __name__ == "__main__":
    unittest.main()
