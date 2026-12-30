"""没叫发就绝不能发，写进去的字要干净。三个系统、五个聊天软件的假窗口，从一句话走到按没按发送；写成草稿以后接着说的、倒数时喊停的、写邮件的也在这儿。

题在 send_phrases.txt（自己写的，要全对）和 send_phrases_2.txt、send_phrases_3.txt（没看过代码的人出的，说法杂得多：不求全对，只求不该发的一句都不发）。"""
import re
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import attention  # noqa: E402
from desktop import chat, draft  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop.scene import Scene, WindowInfo  # noqa: E402
from tests.test_chat import App, H, W  # noqa: E402
from tests.test_form_talk import PageCase, table  # noqa: E402

HERE = Path(__file__).resolve().parent
NAMES = ["许知远", "沈一鸣", "林姐", "妈妈", "王经理", "小雨", "李老师", "房东", "羽毛球群", "项目组"]
PROC = {"微信": ("Weixin.exe", "WeChat", "wechat"), "qq": ("QQ.exe", "QQ", "qq"), "企业微信": ("WXWork.exe", "企业微信", "wxwork"),
        "钉钉": ("DingTalk.exe", "DingTalk", "com.alibabainc.dingtalk"), "飞书": ("Feishu.exe", "Feishu", "bytedance-feishu")}
SYSTEMS = (Platform.WINDOWS, Platform.MACOS, Platform.LINUX)
REAL_SLEEP, REAL_NOW = time.sleep, time.monotonic
DRAFT = "我到楼下了，你慢慢来"


def rows(name, part):
    path = HERE / name
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [r[1:] for r in (x.split("\t") for x in lines if x and x[0] != "#") if r[0] == part]


def bare(s):
    return re.sub(r"[\s，,。.“”]+", "", s)


class Desk(FakeBackend):
    """一台假电脑：开着一个聊天软件，后面还有个别的窗口。"""

    def __init__(self, app, system, soft, front=True):
        i = SYSTEMS.index(system)
        super().__init__(W, H, platform=system, process_name=PROC[soft][i], window_title=soft, elements=[])
        self.app, self.soft, self.front, self.proc = app, soft, front, PROC[soft][i]

    def foreground_info(self):
        return (self.soft, self.proc) if self.front else ("论文.docx - Word", "winword.exe")

    def scene(self):
        return Scene(windows=[WindowInfo(1, 11, "论文.docx - Word", "winword.exe", foreground=not self.front), WindowInfo(2, 22, self.soft, self.proc, foreground=bool(self.front))])

    def window_op(self, w, op):
        self.front = True
        return True

    def _apply(self, cmd, mode):
        return str(self.app.do(cmd.verb, cmd.x or 0, cmd.y or 0, cmd.text if cmd.verb == "type" else (cmd.keys or [""])[-1]))


def make(system=Platform.WINDOWS, soft="微信", front=True, planner=None, hold=0.0, **kw):
    app = App(NAMES, **kw)
    desk = Desk(app, system, soft, front)
    r = DesktopRunner(desk, planner=planner, mode="drive", input_guard_ms=0, confirm=lambda *_: True, cursor=False)      # 假电脑：不许在真屏幕上画光标
    desk.name = "macos" if system is Platform.MACOS else "fake"
    r.aimer.reader = SimpleNamespace(read=lambda px, box=None, scale=1: app.look(box, scale))
    r.hold_s = hold
    return app, desk, r


def quick():
    """假窗口里不用真的等。"""
    keep, none = chat.Chat.__init__.__defaults__, lambda s: None
    return patch.object(chat.Chat.__init__, "__defaults__", tuple(none if x is REAL_SLEEP else x for x in keep))


class Case(unittest.TestCase):
    def setUp(self):
        for p in (patch("desktop.runner.time.sleep", lambda s: None), patch("zlib.compress", lambda b, *a, **k: b""), quick(),
                  patch("desktop.ocr.ScreenReader.later", lambda *a, **k: None)):      # 假模型不看图，不用真压；不歇着等，后面等模型下好的那根线就成了空转
            p.start()
            self.addCleanup(p.stop)


def whole(name, full=True):
    """整句的题，在三个系统上各走一遍，五个软件轮着用。→ 每个系统的数，和没做对的。full=False：每句只挑一个系统，省时间；本机认得准的不该发的句子还是三个都走。"""
    out, bad = {}, []
    for k, system in enumerate(SYSTEMS):
        n = out[system.value] = dict(该发=0, 发对=0, 该发没发=0, 要问模型=0, 不该发=0, 误发=0, 字不干净=0, 说了没发=0)
        for i, (kind, who, body, said) in enumerate(rows(name, "A")):
            for soft in [list(PROC)[(i + k) % len(PROC)]] if full or kind != "发" and chat.parse(said) or i % 3 == k else []:
                want, wants = chat.parse(said), [bare(x) for x in body.split("||")]
                if want is not None and want.app:
                    soft = want.app
                plan = [f'click 600 800\ntype "{body.split("||")[0].strip()}"\npress enter\ndone "发了"\n'] * 3      # 本机没听懂的交给模型：假模型一律写好就按回车，看拦不拦得住
                app, desk, r = make(system, soft, planner=FakePlanner(plan))
                r._settle, r._until_moves = lambda *a, **k: "", lambda *a, **k: False      # 假窗口一按就变好，不用等它停稳
                local = want is not None
                if not local:
                    app.cur, app.focus = who, "in"
                rep = r.run(said)
                n["要问模型"] += not local
                if kind == "发":
                    n["该发"] += 1
                    got = app.sent if system is not Platform.MACOS or not local else [(app.cur, app.input)]      # Mac 上一直只写好，由他自己按
                    fine = len(got) == 1 and got[0][0] == who and bare(got[0][1]) in wants
                    n["发对"] += fine
                    n["该发没发"] += not got
                    if not fine:
                        bad.append((system.value, soft, kind, said, app.sent, app.input, rep.done))
                else:
                    n["不该发"] += 1
                    n["误发"] += bool(app.sent)
                    clean = app.cur == who and bare(app.input) in wants
                    n["字不干净"] += not clean
                    n["说了没发"] += "没发" in (rep.done or "")
                    if app.sent or not clean or "没发" not in (rep.done or ""):
                        bad.append((system.value, soft, kind, said, app.sent, app.input, rep.done))
    return out, bad


def later(name, full=True):
    """写成草稿以后接着说的那句。"""
    n, bad = dict(对=0, 误发=0, 共=0), []
    for k, system in enumerate(SYSTEMS):
        for i, (kind, new, said) in enumerate(rows(name, "B")):
            if not full and i % 3 != k:
                continue
            app, desk, r = make(system)
            r.run(f"给许知远发微信说{DRAFT}，先别发")
            assert (app.sent, app.input) == ([], DRAFT), (app.sent, app.input)
            told = r.awaiting(said)
            rep = r.run(said) if told else None
            asked = kind[0] == "问" and told and (app.sent, app.input) == ([], DRAFT)      # 不一定是在说这条：先问，答“对”才办
            if asked:
                rep, kind = r.run("对"), kind[1:]
            mac = system is Platform.MACOS
            want = {"发": ([], DRAFT) if mac else ([("许知远", DRAFT)], ""), "改": ([], new), "清": ([], ""), "别的": ([], DRAFT)}.get(kind, (None, ""))
            fine = (app.sent, bare(app.input)) == (want[0], bare(want[1])) and told == (kind != "别的")
            n["共"] += 1
            n["对"] += fine
            n["误发"] += bool(app.sent) and kind != "发"
            if not fine:
                bad.append((system.value, kind, said, app.sent, app.input, rep and rep.done))
    return n, bad


def halts(name):
    from tests.test_live import SayStopTests
    n, bad, t = dict(对=0, 该停没停=0, 不该停停了=0, 共=0), [], SayStopTests()
    for kind, said in rows(name, "C"):
        got = t.hears(t.service(), said)
        n["共"] += 1
        n["对"] += got == (kind == "停")
        n["该停没停"] += kind == "停" and not got
        n["不该停停了"] += kind != "停" and got
        if got != (kind == "停"):
            bad.append((kind, said))
    return n, bad


class PhraseTests(Case):
    def test_whole_sentences(self):
        out, bad = whole("send_phrases.txt", full=False)
        self.assertEqual(bad, [], out)

    def test_a_strangers_sentences_never_go_out(self):
        for name in ("send_phrases_2.txt", "send_phrases_3.txt"):
            with self.subTest(name):
                out, bad = whole(name, full=False)
                self.assertEqual({k: v["误发"] for k, v in out.items()}, {k: 0 for k in out}, [b for b in bad if b[2] == "不发"])
                self.assertLessEqual(max(v["该发没发"] for v in out.values()), 4, bad)      # 该发的也别老拦着
                self.assertEqual(later(name, full=False)[0]["误发"], 0)
        self.assertEqual(halts("send_phrases_2.txt")[0]["该停没停"], 0)

    def test_what_he_says_next(self):
        n, bad = later("send_phrases.txt", full=False)
        self.assertEqual(bad, [], n)

    def test_second_thoughts_stop_it(self):
        """没说“别发”，但听得出他改主意了、觉得不对，也停；平常闲话不停。"""
        for said in ("先缓缓", "急什么，我还没同意呢", "让我读一遍先", "这话是不是太冲了", "好像少了个字", "不行，不能这么说", "语气有点硬", "我再念一遍"):
            self.assertTrue(draft.stops(said), said)
        for said in ("菜太咸了", "今天风有点大", "他认识好多字", "这件事挺急的", "要不要发给小雨"):
            self.assertFalse(draft.stops(said), said)

    def test_stop_words(self):
        n, bad = halts("send_phrases.txt")
        self.assertEqual(bad, [], n)


class DraftTests(Case):
    """写好没发以后接着说。"""

    def start(self, system=Platform.WINDOWS, **kw):
        app, desk, r = make(system, **kw)
        rep = r.run(f"给许知远发微信说{DRAFT}，先别发")
        self.assertEqual((app.sent, app.cur), ([], "许知远"))
        self.assertIn("没发", rep.done)
        return app, desk, r

    def say(self, r, said):
        self.assertTrue(r.awaiting(said), said)
        return r.run(said).done

    def test_send_it(self):
        app, _, r = self.start()
        self.say(r, "发吧")
        self.assertEqual(app.sent, [("许知远", DRAFT)])
        self.assertFalse(r.awaiting("可以了"))      # 发过了，不发第二遍

    def test_words_right_under_the_line(self):
        """新版微信那排图标在下面，字紧挨着分界线：照样认得出是那段字。"""
        look = App.lines
        with patch.object(App, "lines", lambda a: [(t, x, 832 if y == 880 else y) for t, x, y in look(a)]):
            app, _, r = self.start()
            self.say(r, "后面再补一句，不着急")
            self.assertEqual(re.sub(r"\W", "", app.input), "我到楼下了你慢慢来不着急")
            self.say(r, "发吧")
        self.assertEqual(len(app.sent), 1)

    def test_another_person_is_open(self):
        app, _, r = self.start()
        app.cur = "沈一鸣"
        self.assertIn("没发", self.say(r, "发吧"))
        self.assertEqual(app.sent, [])

    def test_he_changed_the_words(self):
        app, _, r = self.start()
        app.input = "我已经回家了，改天再说"
        self.assertIn("就发这个吗", self.say(r, "发出去"))
        self.assertEqual(app.sent, [])
        self.say(r, "对")      # 问过、他点了头，才发他改过的
        self.assertEqual(app.sent, [("许知远", "我已经回家了，改天再说")])

    def test_long_ago_asks_first(self):
        app, _, r = self.start()
        r._msg_draft.at -= 1200
        self.assertIn("现在发吗", self.say(r, "发吧"))
        self.assertEqual(app.sent, [])
        self.say(r, "发")
        self.assertEqual(len(app.sent), 1)

    def test_much_later_is_forgotten(self):
        app, _, r = self.start()
        r._msg_draft.at, r._msg_last = r._msg_draft.at - 9000, None
        self.assertFalse(r.awaiting("发吧"))

    def test_weak_words_only_right_there(self):
        app, desk, r = self.start()
        desk.front = False
        for said in ("可以了", "算了", "删掉最后一句"):
            self.assertFalse(r.awaiting(said), said)

    def test_words_for_someone_beside_him(self):
        """“可以”“算了”也许是在答旁边的人：不直接发、不直接清，问一句。"""
        for said in ("可以", "就这样", "可以啊", "没问题", "算了", "不用了", "不要了", "取消"):
            app, _, r = self.start()
            self.assertIn("吗？", self.say(r, said))
            self.assertEqual((app.sent, app.input), ([], DRAFT), said)
            self.say(r, "不用" if said != "不用了" else "不")
            self.assertEqual((app.sent, app.input), ([], DRAFT), said)
        app, _, r = self.start()
        self.say(r, "可以")
        self.say(r, "对")
        self.assertEqual(app.sent, [("许知远", DRAFT)])
        app, _, r = self.start()
        self.say(r, "算了")
        self.say(r, "对")
        self.assertEqual((app.sent, app.input), ([], ""))

    def test_in_front_of_something_else(self):
        """眼前是网页、文档：“发出去”说的是那边的。"""
        for front in (("发微博 - Google Chrome", "chrome.exe"), ("论文.docx - Word", "winword.exe")):
            app, desk, r = self.start()
            with patch.object(desk, "foreground_info", lambda: front):
                for said in ("发出去", "发送", "发吧"):
                    self.assertFalse(r.awaiting(said), said)

    def test_rewrite_as_what(self):
        for said in ("重新写一遍", "整句重写一下", "重新写一下吧", "换个说法"):
            app, _, r = self.start()
            self.assertIn("写成什么", self.say(r, said))
            self.assertEqual((app.sent, app.input), ([], DRAFT), said)

    def test_not_about_the_message(self):
        """“把X改成Y”的X不在草稿里：说的是别的东西，让给后面。"""
        app, _, r = self.start()
        for said in ("把 title 改成 weekly report", "把闹钟改到八点", "把闹钟改成八点", "把输入法改成英文", "把头像换成那只猫", "改成静音", "改成全屏", "把 A 列改成日期格式", "把先去掉", "再加个闹钟", "再写一条给妈妈，说我到家了"):
            self.assertIsNone(draft.follow(said, DRAFT, "许知远"), said)
        self.assertEqual((chat.parse("再写一条给妈妈，说我到家了").who, chat.parse("再写一条给妈妈，说我到家了").hold), ("妈妈", draft.DRAFT))
        self.assertEqual(draft.follow("加上谢谢两个字", DRAFT, "许知远").text, DRAFT + "，谢谢")

    def test_said_the_long_way(self):
        """他真会这么说：前后带着感想，说的是哪句在中间。"""
        text = "我明天请假，后天回来，别担心"
        for said, do, new in (("别担心那句去掉吧，怪怪的", "set", "我明天请假，后天回来"), ("后天回来那半句删了，其他留着", "set", "我明天请假，别担心"), ("别担心听着有点肉麻，换成有事找我", "set", "我明天请假，后天回来，有事找我"),
                              ("我看了一下，挺好的，不用改了，发", "go", ""), ("还是不跟他说了，你把框里写的那些字都去掉吧", "clear", ""), ("感觉不太对，你改改", "new", "")):
            got = draft.follow(said, text, "许知远")
            self.assertEqual((got and got.do, got and got.text), (do, new), said)
        for said in ("下载文件夹里那些安装包，嗯，都给我删掉吧", "桌面那几张截图删掉", "这个文件夹清空"):
            self.assertIsNone(draft.follow(said, text, "许知远"), said)      # 要删的是文件，不是这条

    def test_send_it_to_whom(self):
        for said in ("发给许知远和沈一鸣", "发给小雨吧"):
            app, _, r = self.start()
            self.assertIn("没发", self.say(r, said))
            self.assertEqual(app.sent, [], said)
        app, _, r = self.start()
        r._msg_draft.who = ""
        self.assertIn("没发", self.say(r, "发给小雨吧"))
        self.assertEqual(app.sent, [])

    def test_his_own_words_stay(self):
        """他原来写着半句：算了只退掉我写的。"""
        app, _, r = make()
        app.cur, app.focus = "许知远", "in"
        r.run(f"给许知远发微信说{DRAFT}，先别发")
        mine = app.input
        app.input = "上次说的那本书，" + mine
        self.say(r, "删掉吧")
        self.assertEqual((app.sent, app.input), ([], "上次说的那本书，"))

    def test_change_then_send(self):
        app, _, r = self.start()
        self.say(r, "把楼下改成楼上")
        self.say(r, "后面再补一句，不着急")
        self.assertEqual(app.sent, [])
        self.say(r, "发吧")
        self.assertEqual([re.sub(r"\W", "", t) for _, t in app.sent], ["我到楼上了你慢慢来不着急"])

    def test_mac_leaves_the_key_to_him(self):
        app, _, r = self.start(Platform.MACOS)
        self.assertIn("你自己按", self.say(r, "发吧"))
        self.assertEqual((app.sent, app.input), ([], DRAFT))


class ManyTests(Case):
    def test_two_people(self):
        for said in ("给许知远和沈一鸣都说一声明天放假", "给许知远、沈一鸣发微信说明天放假"):
            app, _, r = make()
            rep = r.run(said)
            self.assertIn("一次只能发给一个人", rep.done)
            self.assertEqual(app.sent, [], said)
            rep = r.run("沈一鸣")
            self.assertEqual(app.sent, [("沈一鸣", "明天放假")], said)
            self.assertIn("许知远", rep.done)      # 另一个还没发，说一声

    def test_said_in_other_ways(self):
        self.assertEqual(chat.parse("给我妈还有小雨都发一条，我上飞机了").many, ("我妈", "小雨"))
        self.assertEqual(chat.parse("给李四、王芳、张三分别发一下，地址改成东门了").many, ("李四", "王芳", "张三"))
        app, _, r = make()
        r.run("跟许知远沈一鸣说一下明天上午开会")
        self.assertEqual(app.sent, [])      # 连着念的两个名字：不许只发给前一个
        app, _, r = make()
        r.run("跟许知远说测试先停一停，哎对了，项目组群里也发一份")
        self.assertEqual(app.sent, [])
        for said, what in (("跟许知远说东西先放你那儿，别寄了。好了，发吧", "东西先放你那儿，别寄了"), ("跟许知远说我到了，发吧", "我到了")):
            app, _, r = make()
            r.run(said)
            self.assertEqual(app.sent, [("许知远", what)])

    def test_one_person(self):
        for said, who in (("给李和平说一声我到了", "李和平"), ("给 Tom 发个 message 说我晚点到", "Tom"), ("给成都分公司发微信说到了", "成都分公司")):
            got = chat.parse(said)
            self.assertEqual((got.who, got.many), (who, ()), said)


class FastTests(unittest.TestCase):
    def test_saying_it_again_and_again(self):
        """同一个词连着说六十遍，哪个函数都不许算上半天。"""
        for word in ("嗯", "呃", "那个", "给我", "删掉这个", "全都", "就这样", "没问题", "不发了", "这条消息"):
            for said in (word * 60, f"跟张三说{word * 60}", f"{word * 60}跟张三说我到了", f"把{word * 60}去掉"):
                for f in (chat.parse, draft.held, draft.split, draft.says_go, draft.stops, lambda s: draft.follow(s, DRAFT, "张三")):
                    best = 1.0
                    for _ in range(3):      # 机器一时忙不算
                        t = time.perf_counter()
                        f(said)
                        best = min(best, time.perf_counter() - t)
                    self.assertLess(best, 0.05, said[:20])


class CountdownTests(Case):
    """倒数那几秒。"""

    def test_said_again_counts_again(self):
        """倒数时喊停、或先写成草稿，再说一遍同样的话：字已经在框里，照样倒数。"""
        for first in (f"给许知远发微信说{DRAFT}，先别发", f"给许知远发微信说{DRAFT}"):
            app, _, r = make(hold=0.2)
            seen = []
            r.holding = lambda what, *_: what and (seen.append(what), len(seen) == 1 and first.endswith(DRAFT) and r.cancel.set())
            r.run(first)
            self.assertEqual((app.sent, app.input), ([], DRAFT))
            seen.append("前一句")
            r.cancel.clear()
            r.run(f"给许知远发微信说{DRAFT}")
            self.assertEqual(app.sent, [("许知远", DRAFT)])
            self.assertIn("发送", seen[-1])

    def test_wecom_by_any_name(self):
        for proc in ("WeCom.exe", "wecom", "WXWork.exe"):
            with patch.dict(PROC, {"企业微信": (proc,) * 3}):
                app, _, r = make(soft="企业微信", hold=0.2)
                seen = []
                r.holding = lambda what, *_: seen.append(what)
                r.run(f"给许知远发企业微信说{DRAFT}")
                self.assertTrue(seen and "发送" in seen[0], proc)

    def test_the_check_never_came(self):
        """照模型翻好的那句办，第二层没答上来，倒数时点开了别人：左边列表里还有原来的名字，也不能发。"""
        class Silent:
            def ask(self, *a, **k):
                return ""

            def __getattr__(self, name):
                raise AttributeError(name)
        app, _, r = make(hold=0.2, planner=Silent())
        r.told = "跟许知远讲一声我到楼下了"
        r.holding = lambda what, *_: what and setattr(app, "cur", "沈一鸣")
        rep = r.run(f"给许知远发微信说{DRAFT}")
        self.assertEqual(app.sent, [])
        self.assertIn("没发", rep.done)

    def test_any_doubt_stops(self):
        for said in ("不行", "还不行", "不可以", "错了", "名字错了", "换个人", "改一下", "先留着", "撤回", "删掉", "慢点", "哎呀", "回来"):
            self.assertTrue(draft.stops(said), said)
        for said in ("发完再截个图", "没错", "菜太咸了"):
            self.assertFalse(draft.stops(said), said)

    def during(self, act, said=f"给许知远发微信说{DRAFT}"):
        app, desk, r = make(hold=0.4)
        hit = []

        def holding(what, *_):
            if what and not hit:
                hit.append(what)
                act(app, r)
        r.holding = holding
        rep = r.run(said)
        self.assertTrue(hit, "没倒数")
        return app, rep

    def test_nothing_happens_then_it_goes(self):
        app, _ = self.during(lambda app, r: None)
        self.assertEqual(app.sent, [("许知远", DRAFT)])

    def test_he_opens_someone_else(self):
        app, rep = self.during(lambda app, r: setattr(app, "cur", "沈一鸣"))
        self.assertEqual(app.sent, [])
        self.assertIn("没发", rep.done)

    def test_he_is_still_talking(self):
        """倒数到头时他正说着“先别发”：这句还没认出来，先等一等。"""
        def act(app, r):
            r.talk_until = REAL_NOW() + 3.0
            threading.Timer(0.8, r.cancel.set).start()
        with patch("desktop.runner.time.sleep", REAL_SLEEP):
            app, rep = self.during(act)
        self.assertEqual((app.sent, app.input, rep.stopped), ([], DRAFT, True))

    def test_he_was_only_coughing(self):
        """说的不是这事：认出来就接着发，不白等满。"""
        def act(app, r):
            r.talk_until = REAL_NOW() + 3.0
            threading.Timer(0.6, setattr, (r, "talk_until", 0.0)).start()
        t = REAL_NOW()
        with patch("desktop.runner.time.sleep", REAL_SLEEP):
            app, _ = self.during(act)
        self.assertEqual(app.sent, [("许知远", DRAFT)])
        self.assertLess(REAL_NOW() - t, 2.9)

    def test_he_edits_the_words(self):
        app, rep = self.during(lambda app, r: setattr(app, "input", "算了我不去了，你们玩"))
        self.assertEqual(app.sent, [])
        self.assertIn("没发", rep.done)


class ModelTests(Case):
    """本机没听懂、交给模型的：说了先别发，模型怎么按都不行；没有模型核对就靠本机认字。"""

    def go(self, said, plan, soft="微信", who="许知远", system=Platform.WINDOWS, hold=0.0):
        app, desk, r = make(system, soft, planner=FakePlanner([plan] * 3), hold=hold)
        app.cur, app.focus = who, "in"
        with patch("desktop.chat.parse", lambda s: None):
            return app, r.run(said)

    def test_told_not_to_send(self):
        for system in SYSTEMS:
            for soft in PROC:
                for last in ("press enter", "press ctrl+enter", "click 0.94 0.964 \"发送\""):
                    app, rep = self.go(f"给许知远发微信说{DRAFT}，先别发", f'type "{DRAFT}"\n{last}\ndone "发了"\n', soft, system=system)
                    self.assertEqual((app.sent, app.input), ([], DRAFT), (system, soft, last))
                    self.assertIn("没发", rep.done)

    def test_a_line_break_does_not_send(self):
        """打字时带着换行，在聊天软件里就是发送。"""
        app, _ = self.go(f"给许知远发微信说{DRAFT}，先别发", f'type "{DRAFT}\\n"\ndone "写好了"\n')
        self.assertEqual((app.sent, app.input), ([], DRAFT))

    def test_then_send_it_without_a_model(self):
        """模型写好、被拦下没发的那条，接着说“发吧”在本机就办。"""
        app, desk, r = make(planner=FakePlanner([f'type "{DRAFT}"\npress enter\ndone "发了"\n']))
        app.cur, app.focus = "许知远", "in"
        r.run(f"替我给许知远写句话，{DRAFT}，我瞅一眼没问题了再让你发")
        self.assertEqual((app.sent, app.input), ([], DRAFT))
        self.assertTrue(r.awaiting("发吧"))
        r.run("发吧")
        self.assertEqual(app.sent, [("许知远", DRAFT)])

    def test_any_way_of_saying_wait(self):
        """说法认不全：除了要发的那段，话里还剩“先、等、看看、放着”的意思，模型按回车就拦下。"""
        for said in ("微信许知远{}就写那儿别动等我回来看", "先写后发，发之前必须问我，给许知远，{}", "替我给许知远写句话，{}，我瞅一眼没问题了再让你发", "微信给许知远，{}，内容先搁框里头", "想跟许知远说{}，不过现在太晚了明早再发"):
            app, rep = self.go(said.format(DRAFT), f'type "{DRAFT}"\npress enter\ndone "发了"\n')
            self.assertEqual((app.sent, app.input), ([], DRAFT), said)
            self.assertIn("没发", rep.done)
        for said in ("麻烦发微信跟许知远讲{}", "微信上喊一下许知远，{}", "你去微信里找到许知远然后跟他说{}", "先给许知远发一条，{}，不用给我看直接发"):
            app, _ = self.go(said.format(DRAFT), f'type "{DRAFT}"\npress enter\ndone "发了"\n')
            self.assertEqual(app.sent, [("许知远", DRAFT)], said)

    def test_yes_to_the_models_question(self):
        """模型写好问“要发吗”，他答“对”：照样倒数；点头前换了人就不发。"""
        for other in (False, True):
            app, _, r = make(planner=FakePlanner([f'type "{DRAFT}"\ndone "要发出去吗？"\n', 'press enter\ndone "发了"\n', 'press enter\ndone "发了"\n']), hold=0.2)
            app.cur, app.focus, seen = "许知远", "in", []
            r.holding = lambda what, *_: seen.append(what)
            with patch("desktop.chat.parse", lambda s: None):
                r.run("跟许知远讲一声我到楼下了")
                self.assertEqual((app.sent, seen), ([], []))
                app.cur = "沈一鸣" if other else app.cur
                r.run("对")
            self.assertIn("发送", seen[0])
            self.assertEqual(app.sent, [] if other else [("许知远", DRAFT)])

    def test_told_to_send(self):
        app, _ = self.go(f"给许知远发微信说{DRAFT}", f'type "{DRAFT}"\npress enter\ndone "发了"\n')
        self.assertEqual(app.sent, [("许知远", DRAFT)])


class MailTests(PageCase):
    MAIL = table("收件人", "主题", "正文", ("button", "发送"))

    def mail(self):
        return self.open(self.MAIL, window_title="写信 - 邮箱")

    def test_address(self):
        p = self.mail()
        for said, want in (("收件人填 hr 艾特 yunshan 点 com", "hr@yunshan.com"), ("收件人是 lin 艾特 qq 点 com", "lin@qq.com"), ("收件人写张三", "张三")):
            self.say(said)
            self.assertEqual(p.text("收件人"), want, said)
        self.say("正文写我的邮箱是 abc 艾特 qq 点 com")
        self.assertIn("艾特", p.text("正文"))      # 正文里念什么写什么

    def test_not_yet_then_send(self):
        p = self.mail()
        self.say("收件人填 hr 艾特 yunshan 点 com")
        self.say("主题写请假一天")
        self.say("正文写王经理好，我明天请假，先别发")
        self.assertEqual(p.text("正文"), "王经理好，我明天请假")
        self.assertNotIn("发送", self.did())
        self.assertIn("没发", self.say("先别发啊，我再看看"))
        self.assertEqual(self.did(), "")
        self.say("发吧")
        self.assertTrue(p.focus is not None and p.focus.name == "发送", self.did())

    def test_changed_since(self):
        p = self.mail()
        self.say("收件人填 hr 艾特 yunshan 点 com")
        self.say("正文写我明天请假")
        p.val[("收件人", "")] = "boss@yunshan.com"
        self.assertIn("没发", self.say("发吧"))
        self.assertNotEqual(p.focus.name, "发送")

    def test_nobody_to_send_to(self):
        p = self.mail()
        self.say("正文写我明天请假")
        self.assertIn("没发", self.say("发吧"))
        self.assertNotEqual(p.focus.name, "发送")


class HearTests(unittest.TestCase):
    """不点名也听得见：刚说完“写好了，没发”，接着的话就是对它说的。"""

    def heard(self, reply, said, gap=20.0):
        t = [1000.0]
        g = attention.Gate(clock=lambda: t[0])
        g.took("给许知远发个微信，就说我到楼下了，先别发我看一眼")
        t[0] += 2
        g.replied(reply)
        t[0] += gap
        return g.judge(said).ok

    def test_right_after_a_draft(self):
        for said in ("发吧", "发出去吧", "后面再补一句，你慢慢来", "把楼下改成楼上", "删掉最后一句", "先别发啊，我再看看"):
            self.assertTrue(self.heard("写好了，没发，在许知远的输入框里，说“发吧”我就发。", said), said)
        for said in ("今天天气真好啊", "他们说明天要下雨"):
            self.assertFalse(self.heard("写好了，没发，在许知远的输入框里，说“发吧”我就发。", said), said)

    def test_not_after_anything_else(self):
        self.assertFalse(self.heard("给许知远发了：我到楼下了。", "后面再补一句，你慢慢来"))
        self.assertFalse(self.heard("清掉了，没发。", "后面再补一句，你慢慢来"))


class PlainTests(unittest.TestCase):
    def test_words_that_only_look_like_it(self):
        """正文里本来就有“别发”“看一眼”“写好了”的，一个字都不能少。"""
        for body in ("先别走，我马上到", "我看一眼就回来", "别忘了发作业", "作业写完了吗", "快递放那儿就行", "发票开好了", "写字别太累", "资料发你邮箱了", "别发脾气了", "你检查一下", "头发剪了吗"):
            m = chat.parse(f"给小雨发微信说{body}")
            self.assertEqual((m.who, m.what, m.hold), ("小雨", body, ""))

    def test_words_are_never_lost(self):
        """“告诉小雨合照先别发朋友圈，我还没修图呢”：不许把前半句当成人名，只发出去后半句。"""
        for said in ("微信告诉小雨合照先别发朋友圈，我还没修图呢", "通知项目组新版本先不要发布，等我通知"):
            m = chat.parse(said)
            self.assertTrue(m is None or "先" in m.what, m)
        self.assertLess(chat.alike("小雨合照先别发朋友圈", "小雨"), chat.SURE)
        self.assertEqual(chat.parse("跟许知远讲一下，报价别急着发给客户").what, "报价别急着发给客户")
        self.assertEqual(chat.parse("跟房东讲楼上漏水了，然后直接发出去").what, "楼上漏水了")

    def test_a_thing_not_to_be_sent_is_the_message(self):
        """“工资条先别发，……”：说的是别发工资条，拿掉就不成话了，照发；后面还说“我再看看”的，分不清，不发。"""
        for body in ("工资条先别发，我这边还有两个人的考勤没对上", "那批货你先别发，客户地址改了"):
            self.assertEqual((lambda m: (m.what, m.hold))(chat.parse(f"给林姐发微信说{body}")), (body, ""))
        for body in ("合同先别发，我再看看", "公告先别发"):
            self.assertTrue(chat.parse(f"给林姐发微信说{body}").hold, body)

    def test_everyday_names_and_words(self):
        self.assertEqual(chat.alike("我妈", "妈妈"), 1.0)
        self.assertLess(chat.alike("妈", "林妈"), chat.SURE)
        self.assertEqual(chat.parse("跟小雨说下周见").what, "下周见")      # 原来写成“周见”
        self.assertEqual(chat.parse("跟小雨说发票开好了").what, "发票开好了")      # 原来写成“票开好了”

    def test_typing_in_a_chat(self):
        from desktop.instant import InstantRouter
        for proc in ("Weixin.exe", "QQ.exe"):
            m = InstantRouter().route("输入我到楼下了，先别发", Platform.WINDOWS, proc, "微信")
            self.assertIn("我到楼下了", " ".join(m.dsl))
            self.assertNotIn("别发", " ".join(m.dsl))


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1].endswith((".txt", ".tsv")):      # python tests/test_send_words.py 题.txt：只报数，不当测试
    with quick(), patch("time.sleep", lambda s: None):
        for f in (whole, later, halts):
            n, bad = f(sys.argv[1])
            print(f.__name__, n)
            for b in bad:
                print("   ", b)
elif __name__ == "__main__":
    unittest.main()
