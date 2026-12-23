"""Office 直接办事 + 真机实测（2026-12-22）抓到的毛病。纯离线：不开 Office，不动键鼠。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import fast_chat  # noqa: E402
from desktop import office  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.ocr import Line  # noqa: E402
from desktop.protocol import UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

DOES = {
    "word": {
        "改成二级标题": ("heading", {"v": 2}), "居中": ("align", {"v": "居中"}), "加粗": ("bold", {"no": False}), "取消加粗": ("bold", {"no": True}),
        "字号改成小四": ("size", {"v": "小四"}), "字体改成黑体": ("font", {"v": "黑体"}), "行距调成两倍": ("spacing", {"v": "两"}), "行距改成1.5倍": ("spacing", {"v": "1.5"}),
        "字的颜色改成红色": ("color", {"v": "红"}), "插入一个表格": ("table", {"rows": 0, "cols": 0}), "插入一个三行四列的表格": ("table", {"rows": 3, "cols": 4}),
        "插入页码": ("pagenum", {}), "纸张改成横向": ("orient", {"v": "横"}), "页边距调窄一点": ("margins", {"v": "窄"}), "分成两栏": ("columns", {"n": 2}),
        "这篇有多少字": ("count", {}), "一共几页": ("count", {}), "把评价都换成考核": ("replace", {"a": "评价", "b": "考核"}),
        "光标放到最后，写上谢谢大家": ("append", {"v": "谢谢大家"}), "生成目录": ("toc", {}), "更新目录": ("toc-update", {}), "首行缩进两个字符": ("indent", {"n": 2}),
        "页眉写上课程论文": ("header", {"v": "课程论文"}), "标成黄色": ("mark", {"v": "黄"}), "跳到第三页": ("page", {"n": 3}), "导出成PDF": ("pdf", {}), "加上编号": ("list", {"v": "编号"}),
    },
    "excel": {
        "做个柱状图": ("chart", {"v": "柱状"}), "来个饼图": ("chart", {"v": "饼"}), "冻结首行": ("freeze", {"v": "首行"}), "切到二班那个表": ("sheet", {"v": "二班"}),
        "按总分从高到低排": ("sort", {"k": "总分"}), "点一下李四的数学": ("find-cell", {"a": "李四", "b": "数学"}), "删除重复的行": ("dedupe", {}), "右对齐": ("cells", {"v": "右对齐"}),
        "把这一行标成黄色": ("fill", {"v": "黄", "part": "这一行"}), "算一下总分的平均值": ("calc", {"k": "总分", "f": "平均值"}),
        "在下面加一行孙七，语文90，数学80": ("addrow", {"v": "孙七，语文90，数学80"}), "取消筛选": ("filter", {"no": True}), "自动调整列宽": ("autofit", {}),
        "谁的总分最高": ("who", {"k": "总分", "top": True}), "总分的最高分是多少": ("calc", {"k": "总分", "f": "最高分"}),
    },
    "ppt": {
        "打开第三页": ("slide", {"n": 3}), "插入一个文本框": ("textbox", {}), "换个深色的主题": ("theme", {"v": "深色"}), "加个飞入的动画": ("animate", {"v": "飞入"}),
        "结论那一页": ("slide-named", {"v": "结论"}), "标题改成研究现状": ("title", {"v": "研究现状"}), "字体改成微软雅黑": ("font", {"v": "微软雅黑"}), "字号改成28号": ("size", {"v": "28号"}),
        "全部切换效果都用淡入": ("transition", {"v": "淡入", "all": True}), "一共几页": ("slides", {}), "居中": ("align", {"v": "居中"}),
        "复制这一页": ("slide-copy", {}), "加粗": ("bold", {"no": False}),
    },
}
TARGETS = [("word", "把标题的字号调成二号", "size", "first", 0), ("word", "第二段居中", "align", "nth", 2), ("word", "全文改成宋体", "font", "all", 0),
           ("word", "正文改成小四", "size", "body", 0), ("ppt", "标题居中", "align", "first", 0), ("ppt", "正文字号改成20号", "size", "body", 0)]
LEAVES_ALONE = {
    "word": "切换到微信 打开浏览器 保存一下 关掉这个文档 帮我写一段开头 这段话什么意思 今天天气怎么样 打开第三个文件 把它发给张三 撤销 他说的对不对 播放音乐 这个字念什么 把窗口放到左边 "
            "搜一下黑体字怎么下载 先加粗再居中 删掉第三段 换个壁纸",
    "excel": "今天最高温度多少 打开浏览器 保存一下 这张表讲的什么 关掉这个文件 按一下确定 放首歌 明天几点开会 把它发给李四 谁给我发消息了 新建一个文件夹 删掉这个表 撤销 把数学列删掉",
    "ppt": "切换到微信 下一首 打开浏览器 这一页讲什么 关掉这个文件 保存一下 把它发给老师 帮我做个PPT 上一个窗口 放首歌 撤销 音量大一点 删掉这一页 下一页",
}


class ParseTests(unittest.TestCase):
    def test_understands_each_phrase(self):
        for kind, table in DOES.items():
            for say, (op, args) in table.items():
                for text in (say, say + "。", "帮我" + say):
                    job = office.parse(text, kind)
                    self.assertIsNotNone(job, (kind, text))
                    self.assertEqual(job.op, op, text)
                    for k, v in args.items():
                        self.assertEqual(job.args[k], v, (text, k))

    def test_knows_which_part_is_meant(self):
        for kind, say, op, target, n in TARGETS:
            job = office.parse(say, kind)
            self.assertEqual((job.op, job.target, job.n), (op, target, n), say)

    def test_leaves_other_things_alone(self):
        for kind, says in LEAVES_ALONE.items():
            for say in says.split():
                self.assertIsNone(office.parse(say, kind), (kind, say))

    def test_two_things_in_one_sentence_go_to_the_model(self):
        for say in ("标题换成研究现状，字改大到48磅", "标题改成研究现状，然后居中"):
            self.assertIsNone(office.parse(say, "ppt"), say)
        self.assertEqual(office.parse("标题改成你好，再见", "ppt").args["v"], "你好，再见")

    def test_only_real_office(self):
        self.assertEqual([office.kind_of(p) for p in ("WINWORD.EXE", "EXCEL.EXE", "POWERPNT.EXE")], ["word", "excel", "ppt"])
        for p in ("wps.exe", "et.exe", "chrome.exe", "", None):
            self.assertIsNone(office.parse("居中", office.kind_of(p)), p)


class WordUndoTests(unittest.TestCase):
    """替换 + 合并撤销，在重新打开过的文件上会让 Word 崩掉：替换绝不能套进去，其余的必须套。"""

    def calls(self, say):
        log = []
        doc = NS(ReadOnly=False, ProtectionType=-1)
        win = NS(Application=NS(UndoRecord=lambda name, *a: log.append(name)), Document=doc, Selection=None)
        with mock.patch.object(office, "_word_do", side_effect=lambda *a: log.append("做") or office.Done(True, "好")):
            office._word(office.parse(say, "word"), win, None)
        return log

    def test_replace_is_never_wrapped(self):
        self.assertEqual(self.calls("把评价都换成考核"), ["做"])
        self.assertEqual(self.calls("加粗"), ["StartCustomRecord", "做", "EndCustomRecord"])

    def test_wrap_is_closed_when_it_fails(self):
        log = []
        win = NS(Application=NS(UndoRecord=lambda name, *a: log.append(name)), Document=NS(ReadOnly=False, ProtectionType=-1), Selection=None)
        with mock.patch.object(office, "_word_do", side_effect=office.Sorry("不行")), self.assertRaises(office.Sorry):
            office._word(office.parse("加粗", "word"), win, None)
        self.assertEqual(log[-1], "EndCustomRecord")

    @unittest.skipUnless(sys.platform == "win32", "要 Office 的 COM 接口")
    def test_read_only_is_said_out_loud(self):
        win = NS(Application=None, Document=NS(ReadOnly=True, ProtectionType=-1), Selection=None)
        with mock.patch.object(office.com, "window_object", return_value=win):
            got = office.run(office.parse("加粗", "word"), 1, None)
        self.assertTrue(got.ok and "只读" in got.say)

    def test_no_interface_means_none(self):
        with mock.patch.object(office.com, "window_object", return_value=None):
            self.assertIsNone(office.run(office.parse("加粗", "word"), 1, None))


class Word(FakeBackend):
    def __init__(self, **kw):
        super().__init__(platform="windows", process_name="WINWORD.EXE", window_title="作业.docx - Word", elements=[], **kw)

    def front_hwnd(self):
        return 7


class RunnerOfficeTests(unittest.TestCase):
    def runner(self, planner, answer):
        b = Word()
        r = DesktopRunner(b, planner, mode="drive")
        did = []
        r.office_run = lambda job, hwnd, keys: did.append(job.op) or (answer(job) if callable(answer) else answer)
        return r, b, did

    def test_direct_and_no_screenshot(self):
        r, b, did = self.runner(FakePlanner(), office.Done(True, "全文改成小四了。"))
        rep = r.run("字号改成小四")
        self.assertEqual((rep.route, rep.done, did, b.captures, b.log), ("office", "全文改成小四了。", ["size"], 0, []))

    def test_not_verified_is_not_claimed(self):
        p = FakePlanner(['done "没改成，你再说一遍？"\n'])
        r, _b, did = self.runner(p, office.Done(False, ""))
        rep = r.run("字号改成小四")
        self.assertEqual(did, ["size"])
        self.assertEqual(len(p.requests), 1)              # 交给大模型看屏幕，不替自己说做好了
        self.assertNotEqual(rep.route, "office")

    def test_dry_run_does_nothing(self):
        r = DesktopRunner(Word(), FakePlanner(), mode="dry-run")
        r.office_run = lambda *a: self.fail("演练模式不许动文档")
        r.run("字号改成小四")

    def test_model_repeating_itself_does_not_do_it_twice(self):
        p = FakePlanner(['office "做个柱状图"\nwait 0.01\n', 'office "做个柱状图"\n', 'done "好了"\n'])
        b = FakeBackend(platform="windows", process_name="EXCEL.EXE", window_title="成绩.xlsx - Excel", elements=[])
        b.front_hwnd = lambda: 7
        r = DesktopRunner(b, p, mode="drive")
        did = []
        r.office_run = lambda job, hwnd, keys: did.append(job.op) or office.Done(True, "柱状图画好了。")
        rep = r.run("这些成绩我想看得直观一点，弄成图")
        self.assertEqual((did, rep.done), (["chart"], "柱状图画好了。"))

    def test_reply_is_read_out_whole(self):
        r, _b, _d = self.runner(FakePlanner(), office.Done(True, "这一段改成二级标题了。"))
        rep = r.run("改成二级标题")
        self.assertEqual(fast_chat._report_text(rep, "弄好了。"), "这一段改成二级标题了。")


class RefusedStepTests(unittest.TestCase):
    def test_says_what_is_waiting_for_a_nod(self):
        """右键点了一页、按删除时用户没点头：原来念成“，1 步没有确认，没做”。"""
        b = FakeBackend(platform="windows", process_name="POWERPNT.EXE", window_title="答辩.pptx - PowerPoint", elements=[])
        r = DesktopRunner(b, FakePlanner(['click 200 500\npress delete\ndone "删掉了。"\n', 'done ""\n']), mode="drive", confirm=lambda c, why="": False)
        said = fast_chat._report_text(r.run("删掉这一页"), "弄好了。")
        self.assertIn("点头", said)
        self.assertFalse(said.startswith("，"))


class Reader:
    """屏幕上的字：按次序给，给完了就一直给最后一份。"""

    def __init__(self, *pages):
        self.pages, self.i = pages, 0

    def read(self, pixels, box=None, scale=1):
        got = self.pages[min(self.i, len(self.pages) - 1)]
        self.i += 1
        return [Line(((t, b),)) for t, b in got]


class PageOverlayTests(unittest.TestCase):
    """B 站的登录框挡在中间：点它的叉不用问用户；弹出登录框不能说成做好了。"""

    def close(self, bounds, name="关闭此视图", proc="chrome.exe", title="视频 - Google Chrome", said="快进三十秒"):
        b = FakeBackend(platform="windows", process_name=proc, window_title=title, elements=[UIElement(1, "button", name, bounds)])
        asked = []
        r = DesktopRunner(b, FakePlanner(['click #1\n', 'done "好了"\n']), mode="drive", confirm=lambda c, why="": asked.append(why) or False)
        r.run(said)
        return bool([x for x in b.log if "click" in x]), len(asked)

    def test_small_cross_in_the_page_needs_no_nod(self):
        for name in ("关闭此视图", "关闭", "×"):
            self.assertEqual(self.close((900, 300, 30, 30), name), (True, 0), name)

    def test_other_close_buttons_still_ask_or_stop(self):
        self.assertFalse(self.close((900, 300, 140, 36), "关闭")[0])               # 写着字的长按钮：可能是关订单
        self.assertFalse(self.close((900, 300, 30, 30), "关闭账号")[0])
        self.assertFalse(self.close((1240, 8, 30, 30), "关闭")[0])                 # 窗口右上角那个
        self.assertFalse(self.close((900, 300, 30, 30), proc="notepad.exe", title="记事本")[0])


class LoginWallTests(unittest.TestCase):
    """清晰度点了 480P，弹出来的是登录框，它却说“调到480P了”。"""

    def say(self, words, dim=True, said="清晰度调低一点"):
        class Page(FakeBackend):
            def _drive(self, cmd):
                super()._drive(cmd)
                if cmd.verb == "click" and dim:
                    self._pixels = self._pixels // 2
        b = Page(platform="windows", elements=[])
        r = DesktopRunner(b, FakePlanner(['click 500 500 "480P"\ndone "调到480P了。"\n']), mode="drive")
        r.aimer.reader = Reader([(w, (400, 300 + 30 * i, 80, 20)) for i, w in enumerate(words)])
        return r.run(said).done

    def test_login_box_means_not_done(self):
        self.assertIn("登录", self.say(["密码登录", "短信登录", "忘记密码？"]))

    def test_ordinary_pages_are_believed(self):
        self.assertEqual(self.say(["登录", "首页", "1080P 高清"]), "调到480P了。")
        self.assertEqual(self.say(["密码登录", "短信登录"], dim=False), "调到480P了。")      # 画面没变：本来就在那儿的字


class CommentsTests(unittest.TestCase):
    """“往下看看评论”：大模型一屏一屏滚要 16 秒，本机边滚边认字 4 秒。"""

    def test_scrolls_until_the_heading_shows(self):
        b = FakeBackend(platform="windows", elements=[])
        p = FakePlanner()
        r = DesktopRunner(b, p, mode="drive")
        r.aimer.reader = object()
        page = lambda *t: NS(segs=[NS(text=w, center=(400, y)) for w, y in t])
        seen = iter([page(("视频简介", 300)), page(("相关推荐", 300)), page(("评论", 300), ("最热", 300), ("最新", 300))])
        r.page_now = lambda *a, **k: None
        r.read_page = lambda *a, **k: next(seen)
        rep = r.run("往下看看评论")
        self.assertEqual((rep.done, len(p.requests)), ("到评论了。", 0))
        self.assertEqual(len([x for x in b.log if "scroll" in x]), 2)


class IconInSmallWindowTests(unittest.TestCase):
    """腾讯会议主窗口：齿轮没写字，整屏缩图里只有几个点大，点到了头像上。"""

    def run_it(self, box, where, said="点开设置"):
        b = FakeBackend(1280, 800, platform="windows", process_name="wemeetapp.exe", window_title="腾讯会议", elements=[])
        b.front_box = lambda: box
        p = FakePlanner(['click 300 300 "设置"\ndone "点开了。"\n'])
        asked = []
        p.point = lambda px, name: asked.append((px.shape[:2], name)) or where
        r = DesktopRunner(b, p, mode="drive")
        r.run(said)
        return asked, [x for x in b.log if "click" in x]

    def test_looks_again_at_just_that_window(self):
        asked, log = self.run_it((300, 200, 800, 600), (0.1, 0.8))
        self.assertEqual(asked, [((400, 500), "设置")])
        self.assertIn("350", log[0])
        self.assertIn("520", log[0])

    def test_keeps_the_first_answer_when_unsure(self):
        asked, log = self.run_it((300, 200, 800, 600), None)
        self.assertEqual(len(asked), 1)
        self.assertIn("384", log[0])

    def test_big_window_costs_nothing(self):
        for box in ((0, 0, 1280, 800), None):
            self.assertEqual(self.run_it(box, (0.1, 0.8))[0], [])


if __name__ == "__main__":
    unittest.main()
