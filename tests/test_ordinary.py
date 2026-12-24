"""平常一天里说的话，三种电脑：毁东西的、没做说做了的、办错的，各一条规矩；每条都带“听着像、其实不能动”的句子。

整句整句走一遍的考卷在 tests/spoken/daily.txt。"""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calc  # noqa: E402
import dictation  # noqa: E402
import finder  # noqa: E402
import pc  # noqa: E402
import reminders  # noqa: E402
import server  # noqa: E402
from desktop import everyday, media, window_words  # noqa: E402
from desktop.backends import linux  # noqa: E402
from desktop.instant import InstantRouter  # noqa: E402
from desktop.protocol import Platform  # noqa: E402

WIN, MAC, LINUX = Platform.WINDOWS, Platform.MACOS, Platform.LINUX
WEB, BILI = ("chrome", "新标签页 - Google Chrome"), ("chrome", "猫咪日常_哔哩哔哩_bilibili - Google Chrome")
WORD, NOTE = ("WINWORD.EXE", "论文.docx - Word"), ("notepad.exe", "草稿.txt - 记事本")


def keys(said, front=("", ""), plat=WIN, router=None):
    m = (router or InstantRouter()).route(said, plat, *front)
    return None if m is None else [x.removeprefix("press ") for x in m.dsl]


class Destroys(unittest.TestCase):
    HOLD = [("Mail", "收件箱"), ("Notes", "备忘录"), ("Photos", "照片"), ("Terminal", "zsh"), ("Preview", "合同.pdf"), ("gnome-text-editor", "草稿.txt"),
            ("soffice.bin", "答辩.odp"), ("AutoCAD", "图纸.dwg"), ("chrome", "周报 - 腾讯文档 - Google Chrome"), ("chrome", "收件箱 - QQ邮箱"), WORD, NOTE]

    def test_clear_all_only_in_an_input_box(self):
        for front in self.HOLD:
            for said in ("清空", "全部删除", "全选删除", "清空内容", "替换成好的"):
                for plat in (WIN, MAC, LINUX):
                    self.assertIsNone(keys(said, front, plat), (said, front, plat))
        self.assertEqual(keys("清空输入框", WEB), ["ctrl+a", "backspace"])
        self.assertEqual(keys("清空", ("WeChat", "微信"), MAC), ["cmd+a", "backspace"])

    def test_clearing_a_page_is_not_clearing_a_box(self):
        self.assertIsNone(keys("全部删除", ("chrome", "购物车 - Google Chrome")))
        self.assertIsNone(keys("清空", WEB))
        r = InstantRouter()
        self.assertIsNotNone(r.route("输入你好", WIN, *WEB))
        self.assertEqual(keys("清空", WEB, router=r), ["ctrl+a", "backspace"])      # 刚替他打的字

    def test_deleting_a_line_is_for_text(self):
        for said in ("删除这一行", "删掉三个字"):
            for front in (("Mail", "收件箱"), ("Photos", "照片"), ("vlc", "电影.mkv"), ("Preview", "合同.pdf")):
                self.assertIsNone(keys(said, front, MAC), (said, front))
            self.assertIsNotNone(keys(said, NOTE), said)

    def test_leaving_a_meeting_is_not_quitting_the_app(self):
        for said in ("退出会议", "关掉直播间", "退出登录", "退出群聊"):
            self.assertIsNone(window_words.parse(said), said)
        self.assertEqual(window_words.parse("退出腾讯会议"), ("quit", "腾讯会议"))


class Claims(unittest.TestCase):
    def test_linux_does_not_say_opened_for_a_missing_app(self):
        b = object.__new__(linux.LinuxBackend)
        b.auto_front = False
        raw = lambda t: mock.Mock(kind="raw", target=t)
        with mock.patch.object(linux, "which", lambda c: c == "xdg-open"), mock.patch.object(linux.subprocess, "Popen") as run, \
                mock.patch.object(linux.apps, "default_index") as index:
            index.return_value.resolve = raw
            for name in ("美图秀秀", "CC Switch"):
                with self.assertRaises(OSError):
                    b._open(name)
            run.assert_not_called()
            for real in ("https://a.cn", "trash:///", "/home/x/a.txt", "~/下载", "github.com"):
                b._open(real)
            self.assertEqual(run.call_count, 5)

    def test_linux_has_its_own_keys(self):
        self.assertEqual(keys("截图", plat=LINUX), ["printscreen"])
        self.assertEqual(keys("全屏截图", plat=LINUX), ["shift+printscreen"])
        self.assertEqual(keys("截图", plat=WIN), ["win+shift+s"])
        for m in everyday.MOVES:
            for k in everyday.linux_dsl(m):
                self.assertTrue(m.label in everyday._LINUX or not k.startswith("press win+"), (m.label, k))

    def test_saved_only_where_something_is_saved(self):
        for front in (WEB, ("WeChat", "微信"), ("explorer.exe", "下载 - 文件资源管理器")):
            self.assertIsNone(keys("保存", front), front)
        self.assertEqual(InstantRouter().route("保存", WIN, "WINWORD.EXE", "文档1 - Word").label, "save-new")
        self.assertEqual(InstantRouter().route("保存", MAC, "TextEdit", "未命名").label, "save-new")
        self.assertEqual(InstantRouter().route("保存", WIN, *WORD).label, "save")

    def test_louder_to_the_top_is_the_top(self):
        self.assertEqual(server.parse_voice_volume_cmd("声音调到最大"), ("set", server.VOLUME_MAX))
        self.assertEqual(server.parse_voice_volume_cmd("声音大一点")[0], "delta")
        self.assertIsNone(server.parse_voice_volume_cmd("视频声音调到最大"))


class WrongThing(unittest.TestCase):
    def test_next_is_not_tab_everywhere(self):
        for front in (WORD, NOTE, ("Photos", "照片"), ("cloudmusic.exe", "网易云音乐"), BILI):
            self.assertIsNone(keys("下一个", front), front)
        self.assertEqual(keys("下一个", WEB), ["tab"])
        self.assertEqual(keys("下一个输入框", WORD), ["tab"])
        self.assertEqual(media.here_too("下一个", "cloudmusic.exe"), ("next", 0.0))
        for said, proc in (("下一个", "chrome.exe"), ("下一个问题", "cloudmusic.exe"), ("下一步", "cloudmusic.exe")):
            self.assertIsNone(media.here_too(said, proc), said)

    def test_video_keys_only_on_a_video(self):
        for said in ("暂停", "静音", "下一个视频"):
            self.assertIsNone(keys(said, WEB), said)
        r = InstantRouter()
        self.assertEqual([keys(x, WEB, router=r) for x in ("全屏", "退出全屏")], [["f11"], ["f11"]])
        self.assertEqual(keys("全屏", BILI), ["f"])
        self.assertEqual(keys("退出全屏", BILI), ["esc"])

    def test_talk_about_pausing_is_not_pausing(self):
        for said in ("他刚才说暂停一下", "暂停是什么意思", "妈妈让你停下来", "怎么暂停"):
            self.assertIsNone(media.media_intent(said), said)
        for said in ("暂停一下", "先暂停吧", "别放了", "停下来"):
            self.assertEqual(media.media_intent(said), "pause", said)
        self.assertEqual(media.seek_intent("还是上一首吧"), ("prev", 0.0))

    def test_this_app_means_quit(self):
        self.assertEqual(window_words.parse("关闭这个软件"), ("quit", ""))
        self.assertEqual(window_words.parse("关闭这个窗口"), ("close", ""))
        self.assertEqual(window_words.parse("关掉微信"), ("close", "微信"))

    def test_which_one_is_not_an_app(self):
        for said in ("打开下一个", "打开下面那个", "切到下一个", "打开第二个链接", "打开文件", "打开第三个视频"):
            self.assertIsNone(keys(said, WEB), said)
        for said in ("打开微信", "打开文件管理器", "打开第一财经"):
            self.assertTrue((keys(said, WEB) or [""])[0].startswith("open "), said)


class Local(unittest.TestCase):
    """本来就听得懂的事，不用去问模型。"""

    def test_ways_of_saying_the_same(self):
        for said, front, want in (("刷新下", WEB, "f5"), ("回上一页", WEB, "alt+left"), ("存一下吧", WORD, "ctrl+s"), ("再撤一步", WORD, "ctrl+z"),
                                  ("往下一点", WEB, "scroll down 5"), ("把这个页面存成书签", WEB, "ctrl+d"), ("截一下全屏", WEB, "win+printscreen"),
                                  ("复制这个文件", ("explorer.exe", "下载 - 文件资源管理器"), "ctrl+c"), ("粘贴到这里", WORD, "ctrl+v")):
            self.assertEqual((keys(said, front) or [""])[0], want, said)
        for said, front in (("放下", WEB), ("留下", WORD), ("复制这个文件", WORD), ("回上一页", ("cloudmusic.exe", "网易云音乐"))):
            self.assertIsNone(keys(said, front), said)

    def test_a_visit_needs_a_known_site(self):
        self.assertEqual(keys("上淘宝"), ['open "淘宝"'])
        for said in ("上厕所", "去吃饭", "上班", "刷牙", "去公司看看", "逛街"):
            self.assertIsNone(keys(said), said)

    def test_a_mark_alone_only_while_writing(self):
        self.assertEqual(keys("逗号", NOTE), ['type "，"'])
        for front in (WEB, ("", ""), ("cloudmusic.exe", "网易云音乐")):
            self.assertIsNone(keys("逗号", front), front)

    def test_a_mark_in_dictation(self):
        self.assertEqual(dictation.read("逗号。"), ("type", "，"))
        self.assertEqual(dictation.read("逗号用错了"), ("type", "逗号用错了"))

    def test_sums_go_on(self):
        self.assertEqual([calc.go_on("4320。", x) for x in ("再减二百", "再加三十", "除以三", "再除以零")], ["4120。", "4350。", "1440。", "零不能当除数。"])
        self.assertEqual(calc.answer("一加一"), "2。")
        for before, said in (("微信打开了。", "再加三十"), ("8。", "再加一个人"), ("8。", "加班"), ("8。", "再来一次")):
            self.assertIsNone(calc.go_on(before, said), said)
        for said in ("一加", "十加手机", "三加五块钱"):
            self.assertIsNone(calc.answer(said), said)

    def test_a_day_without_an_hour_is_asked_and_kept(self):
        now = [dt.datetime(2026, 12, 24, 10, 0).timestamp()]      # 星期四
        with tempfile.TemporaryDirectory() as d:
            r = reminders.Reminders(Path(d) / "r.json", clock=lambda: now[0])
            self.assertEqual(r.handle("周五上午提醒我交报告"), "周五上午几点提醒你？")
            self.assertIn("交报告", r.handle("九点"))
            at = dt.datetime.fromtimestamp(r.items[0]["at"])
            self.assertEqual((at.day, at.hour), (25, 9))
            self.assertIn("取消", r.handle("不用提醒了"))
            for said in ("今天谁提醒我的", "明天要提醒我什么", "不用提醒他了"):
                self.assertIsNone(r.handle(said), said)

    def test_frozen_app_and_earphones(self):
        self.assertEqual((pc.parse("微信卡死了，强制退出").name, pc.parse("微信卡死了，强制退出").value), ("kill", "微信"))
        self.assertIsNone(pc.parse("微信卡死了"))
        self.assertEqual(pc.parse("连我的AirPods").name, "link")
        for said in ("连夜赶工", "连我都不知道"):
            self.assertNotEqual(getattr(pc.parse(said), "name", ""), "link", said)

    def test_where_is_my_file(self):
        self.assertEqual(finder.parse_bare("我的简历在哪").name, "简历")
        self.assertEqual(finder.parse_bare("打开毕业论文看看").name, "毕业论文")
        for said in ("你在哪", "厕所在哪", "北京在哪里", "下载在哪"):
            self.assertIsNone(finder.parse_bare(said), said)


if __name__ == "__main__":
    unittest.main()
