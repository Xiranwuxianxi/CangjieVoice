"""填表、改刚填的、滚动、搜索、整理文件：平常第一句怎么说就怎么办，不用换个规矩的说法。

话里每个字都得有着落才动手；相近但不是这件事的（“正文开头写得不错”“最后一位是谁”）一样都不许动。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fast_chat  # noqa: E402
import filejobs  # noqa: E402
import filetalk  # noqa: E402
from desktop import everyday, formtalk, instant, roll  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import ActionCommand, ElementTable  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from tests.test_form_talk import FORMS, SEX, raw_name, table  # noqa: E402

FILLED = {"姓名": "程小曼", "邮箱": "xm_163@qq.com", "手机": "13800000014", "留言": "到了先打电话。周末也可以送。", "出生日期": "1998-06-15", "期望薪资": "1500", "收货人": "李雯", "手机号码": "13800000014", "性别": "男"}


def fixed(form: str, last: str, said: str, live: bool = True, filled=None) -> dict:
    """这几栏刚填完（最后写的是 last），他说了这句 → {哪一栏: 改成什么}；要先问的放在 "?"。"""
    boxes = formtalk.boxes_of(ElementTable(FORMS[form]))
    have = FILLED if filled is None else filled
    memo = formtalk.Memo(("", "", 0), 0.0, boxes, None, None, {b.key: have[n] for b in boxes if (n := raw_name(b, boxes)) in have})
    memo.last = next(b for b in boxes if raw_name(b, boxes) == last)
    talk = formtalk.understand(said, boxes, memo if live else None, 1.0)
    if talk is None:
        return {}
    got = {raw_name(st.box, boxes): "" if st.how == "clear" else st.value for st in talk.steps}
    return got | ({"?": talk.ask or talk.puzzle} if talk.ask or talk.puzzle else {})


class Mending(unittest.TestCase):
    def test_one_spot_is_changed_without_saying_it_all_again(self):
        """不说栏名、不重报整串：说哪一处就改哪一处。"""
        for form, last, said, want in (
                ("contact", "手机", "末尾是8，不是4", {"手机": "13800000018"}), ("contact", "手机", "倒数第二位是三", {"手机": "13800000034"}), ("contact", "手机", "第三位不是八是九", {"手机": "13900000014"}),
                ("contact", "手机", "名字是程小满，满意的满", {"姓名": "程小满"}), ("contact", "手机", "是程小满，满意的满", {"姓名": "程小满"}), ("contact", "姓名", "号码不对，13800000077", {"手机": "13800000077"}),
                ("contact", "邮箱", "下划线换成点", {"邮箱": "xm.163@qq.com"}), ("contact", "邮箱", "开头那个字母是大写的", {"邮箱": "Xm_163@qq.com"}), ("contact", "留言", "最后那句不要了", {"留言": "到了先打电话。"}),
                ("contact", "留言", "留言不要了，清空吧", {"留言": ""}), ("contact", "手机", "名字删掉重新写，沈一诺", {"姓名": "沈一诺"}), ("job", "出生日期", "应该是九月", {"出生日期": "1998-09-15"}),
                ("job", "期望薪资", "少写了个零", {"期望薪资": "15000"}), ("job", "期望薪资", "点错了，我是女的", {"性别": "女"}),
                ("contact", "姓名", "曼字错了，是满意的满", {"姓名": "程小满"}), ("contact", "姓名", "姓错了，是陈皮的陈", {"姓名": "陈小曼"}), ("contact", "姓名", "不是程小曼是程小满，满意的满", {"姓名": "程小满"}), ("contact", "邮箱", "后缀应该是126的", {"邮箱": "xm_163@126.com"}),
                ("contact", "手机", "最后少了一位，是六", {"手机": "138000000146"}), ("job", "出生日期", "日子不对，是九号", {"出生日期": "1998-06-09"}), ("job", "出生日期", "六月改八月", {"出生日期": "1998-08-15"})):
            self.assertEqual(fixed(form, last, said), want, said)

    def test_what_does_not_match_is_asked_not_written(self):
        """他说“不是1”，可末尾现在是4：先问，不猜。"""
        got = fixed("contact", "手机", "电话最后一位是7，不是1")
        self.assertEqual(list(got), ["?"])
        self.assertIn("13800000017", got["?"])

    def test_what_he_says_it_is_not_is_never_written(self):
        """“二十六号，不是二百六十六”：以前把“不是”后面那个写进去了。"""
        els = table("收货地址", "邮编")
        els[0].value = "青禾路266号"
        boxes = formtalk.boxes_of(ElementTable(els))
        for said, want in (("地址多打了一个六，二十六号，不是二百六十六", ["青禾路26号"]), ("地址是二十六号，不是二百六十六", ["青禾路26号"]), ("地址写得乱七八糟，不是二百六十六", [])):
            memo = formtalk.Memo(("", "", 0), 0.0, boxes, None, None, {boxes[0].key: "青禾路266号"})
            memo.last = boxes[0]
            talk = formtalk.understand(said, boxes, memo, 1.0)
            self.assertEqual([s.value for s in talk.steps] if talk else [], want, said)

    def test_two_swapped(self):
        self.assertEqual(fixed("twins", "备用手机", "这两个写反了，手机和备用手机换过来", filled={"手机": "13800000001", "备用手机": "13800000002"}), {"手机": "13800000002", "备用手机": "13800000001"})

    def test_what_the_page_already_had_can_be_mended_too(self):
        els = table("昵称", "邮箱")
        els[0].value, els[1].value = "阿木", "old@163.com"
        boxes = formtalk.boxes_of(ElementTable(els))
        for said, how, value in (("昵称不要了，清空吧", "clear", ""), ("邮箱那个删了重新写，lin 艾特 qq 点 com", "write", "lin@qq.com"), ("邮箱里old改成new", "write", "new@163.com")):
            self.assertTrue(formtalk.sounds(said), said)
            talk = formtalk.understand(said, boxes)
            self.assertEqual([(s.how, s.value) for s in talk.steps] if talk else None, [(how, value)], said)

    def hear(self, said, choose=()):
        els = table("姓名", "电话", "标题", "地址", "备注")
        for e, v in zip(els, ("李四", "13800138001", "季度报告", "青禾路266号", "先打电话再送货")):
            e.value = v
        boxes = formtalk.boxes_of(ElementTable(els))
        memo = formtalk.Memo(("", "", 0), 0.0, boxes, boxes[4], None, {b.key: b.el.value for b in boxes})
        memo.choose = (boxes, formtalk.WIPE) if choose else ()
        talk = formtalk.understand(said, boxes, memo, 1.0)
        return ({s.box.name: s.value for s in talk.steps}, talk.ask) if talk else ({}, "")

    def test_words_that_only_sound_like_a_change(self):
        """“后退”曾把备注末尾改成“退”，“我是老师”曾把姓名改成老师，“姓名是不是写错了”曾写进去。"""
        for said in ("后退", "后台", "后天", "后面", "我是老师", "我是学生", "我叫你呢", "姓名是不是写错了", "电话是不是少了一位", "备注是不是太长了", "我住这儿挺好的"):
            self.assertEqual(self.hear(said), ({}, ""), said)
        for said, want in (("电话后四位是2233", {"电话": "13800132233"}), ("最后一位是7", {"电话": "13800138007"}), ("名字不对，应该是李思", {"姓名": "李思"}), ("错了，是李四不是李思", {"姓名": "李四"}),
                           ("把标题清掉重新写成季度总结", {"标题": "季度总结"}), ("标题写成《三体》读后感", {"标题": "《三体》读后感"})):
            self.assertEqual(self.hear(said)[0], want, said)

    def test_nothing_is_wiped_without_being_told_which(self):
        """填着表说“再说吧”“不要了”，曾不问就把刚填的清空。说了哪一栏才直接清；都要清的先问一声。"""
        for said in ("再说吧", "再说一遍", "你再说一遍", "不要了", "那不要了吧", "重新来", "重来", "再写一封给李四"):
            self.assertEqual(self.hear(said), ({}, ""), said)
        for said in ("全删了", "都删了", "全部清空重写"):
            steps, ask = self.hear(said)
            self.assertEqual(steps, {}, said)
            self.assertIn("清空吗", ask, said)
        self.assertEqual(self.hear("对", True)[0], dict.fromkeys(("姓名", "电话", "标题", "地址", "备注"), ""))
        for said in ("不用", "打开微信", "等会儿"):
            self.assertEqual(self.hear(said, True)[0], {}, said)
        for said, box in (("备注不要了", "备注"), ("把标题清空", "标题"), ("备注留空", "备注"), ("地址先空着", "地址"), ("重写", "备注"), ("把这个去掉", "备注")):
            self.assertEqual(self.hear(said)[0], {box: ""}, said)
        self.assertEqual(self.hear("不对不对"), ({}, "那备注写什么？"))

    def test_talk_about_it_changes_nothing(self):
        for said in ("最后一位是谁", "后面还有吗", "备注我等会儿再想", "不是这个意思，你听我说完嘛", "电话是对的", "底下的人都没意见", "先不要", "皮去掉再切", "这个号码是谁的", "前面加上不锈钢重新搜", "名字好难听", "我叫了外卖", "备注一下就行", "手机没电了", "你是不是又把我的文件删了", "理由很充分"):
            self.assertEqual({k: v for k, v in fixed("contact", "手机", said).items() if k != "?"}, {}, said)


class Filling(unittest.TestCase):
    def test_said_the_long_way_round(self):
        for form, said, want in (("survey", "我是男的，三十四了", {"性别": "男", "您的年龄": "34"}), ("survey", "人在杭州", {"所在城市": "杭州"}), ("contact", "13800000055，这个是手机号", {"手机": "13800000055"}),
                                 ("contact", "姓名填谁呢，填韩松吧", {"姓名": "韩松"}), ("contact", "名字跟手机填一下，沈一诺，13800000055", {"姓名": "沈一诺", "手机": "13800000055"}), ("contact", "名字是那个沈一诺，承诺的诺", {"姓名": "沈一诺"}),
                                 ("job", "想要一万二一个月", {"期望薪资": "12000"}), ("survey", "女的，二十六，深圳人", {"性别": "女", "您的年龄": "26", "所在城市": "深圳"}), ("contact", "手机先不填，姓名写林一帆", {"姓名": "林一帆"}),
                                 ("contact", "我姓林，叫林一帆", {"姓名": "林一帆"}), ("contact", "留言就一句，带小孩来", {"留言": "带小孩来"}), ("survey", "城市嘛，就深圳吧", {"所在城市": "深圳"}), ("survey", "岁数啊 岁数六十七喽", {"您的年龄": "67"})):
            last = next(n for n in (raw_name(b, bs) for bs in [formtalk.boxes_of(ElementTable(FORMS[form]))] for b in bs))
            self.assertEqual(fixed(form, last, said, filled={}), want, said)

    def test_a_page_not_touched_yet_is_only_looked_at_when_it_sounds_like_filling(self):
        for said in ("收获地址写文化路二十六号", "我叫沈一诺", "手机号的话就写13800000055"):
            self.assertTrue(formtalk.sounds(said), said)
        for said in ("邮箱是多少", "微信是不是退出了", "我叫你别动", "不是，打开微信", "桌面新建个文件夹名字叫发票"):
            self.assertFalse(formtalk.sounds(said), said)


class Rolling(unittest.TestCase):
    def heard(self, said, fresh=False):
        return [(x.direction, x.side) for x in roll.loose(said, fresh)]

    def test_any_order(self):
        for said, want in (("右边正文往下走一走", [("down", "右")]), ("往下拉拉左边那栏", [("down", "左")]), ("哎翻过了，往上回一点", [("up", "")]), ("左边往下，右边往上", [("down", "左"), ("up", "右")]), ("往上，不对，往下翻翻", [("down", "")]), ("左边的菜单拉到底", [("down", "左")]), ("滚下去一点", [("down", "")])):
            self.assertEqual(self.heard(said), want, said)

    def test_not_scrolling(self):
        for said in ("正文开头写得不错", "我往下翻了", "这页我翻过了", "别往下滚了", "往下看看评论", "上面有人找你", "下面一位请准备", "把下拉列表打开", "一直往下滚"):
            self.assertEqual(self.heard(said, True), [], said)

    def test_going_back_to_a_place_is_not_opening_an_app(self):
        """“回到正文开头”当成了打开叫这个名字的软件，还说打开了。"""
        with mock.patch.object(instant.InstantRouter, "_openable", staticmethod(lambda name: name == "微信")):
            for said in ("回到正文开头", "回到文章最前面"):
                got = instant.InstantRouter().route(said, "macos", "Google Chrome", "用户手册")
                self.assertNotEqual(getattr(got, "label", ""), "open", said)
                self.assertFalse(any("open" in d for d in getattr(got, "dsl", [])), said)

    def test_a_blank_spot_is_not_taken_for_the_bottom(self):
        """滚的地方正好是空白，滚了也看不出来：以前说“已经到底了”，还多滚一次。"""
        old = np.full((900, 1440, 3), 255, np.uint8)
        old[100:800:20, 340:950] = 40
        now = np.roll(old, 7, axis=0)
        s = FakeBackend(1440, 900, elements=[])
        s.grab = lambda: now
        r = DesktopRunner(s, planner=FakePlanner([]), mode="drive", input_guard_ms=0)
        ctx = mock.Mock()
        ctx.frame.pixels = old
        self.assertTrue(r._rolled(ctx, ActionCommand(verb="scroll", x=1238, y=495, direction="down", amount=5), 0.1))
        s.grab = lambda: old
        self.assertFalse(r._rolled(ctx, ActionCommand(verb="scroll", x=1238, y=495, direction="down", amount=5), 0.1))


class Seeking(unittest.TestCase):
    def test_only_the_words_are_searched(self):
        from urllib.parse import unquote
        for said, want in (("帮我查查立冬是哪天，立正的立", "立冬是哪天"), ("网上搜一下那个怎么腌萝卜", "怎么腌萝卜")):
            got = instant.InstantRouter().route(said, "macos", "Google Chrome", "今日新闻")
            self.assertIsNotNone(got, said)
            self.assertIn(want, unquote(" ".join(got.dsl)), said)

    def test_in_this_site(self):
        from desktop import seek
        for said, q, go in (("就在这个网站里搜一下保温杯", "保温杯", True), ("在搜索框里输入保温杯，然后点搜索", "保温杯", True), ("搜索框里打上保温杯，先别搜", "保温杯", False)):
            got = seek.box(said, "青禾商店")
            self.assertEqual((got.q, got.go) if got else None, (q, go), said)
        for said in ("换成焖烧杯再搜一遍", "不要这个，搜焖烧杯", "把保温换成焖烧", "保温杯不对，是焖烧杯"):
            self.assertEqual(seek.again(said, "保温杯"), "焖烧杯", said)
        self.assertIsNone(seek.again("再搜一遍", "保温杯"))
        self.assertEqual([seek.just_go(s) for s in ("行，搜吧", "点搜索", "按回车", "点确定", "确定")], [True, True, True, False, False])
        for said in ("他搜到了没有", "搜索框在哪儿", "这个网站搜东西好慢"):
            self.assertIsNone(seek.box(said, "青禾商店"), said)


    def test_only_what_is_like_the_last_search_goes_on_searching(self):
        """刚搜过雨伞，“换成静音模式”“妈妈呢”说的是别的事；“是雨靴不是雨鞋”搜的是雨靴。"""
        from desktop import seek
        for said, want in (("换成雨衣", "雨衣"), ("雨衣呢", "雨衣"), ("那帽子呢", "帽子"), ("换成拖鞋再搜一遍", "拖鞋"), ("换成蓝色的", "蓝色的雨伞"), ("黑色的呢", "黑色的雨伞"), ("前面加上折叠", "折叠雨伞"), ("错了，是雨靴不是雨鞋", "雨靴"), ("是遮阳伞不是雨伞", "遮阳伞"), ("不是雨伞是雨衣", "雨衣"),
                           *((s, None) for s in ("换成静音模式", "换个颜色", "换种颜色", "换个角色", "改成全屏", "换成浏览器", "换成微信", "换个话题", "换成别的", "换成发给李四", "改成下午三点", "妈妈呢", "小王呢", "不对不对", "后面加上我的电话", "不是这个是下面那个", "错了，是李四不是李思", "红色的", "再搜一次"))):
            self.assertEqual(seek.again(said, "雨伞"), want, said)
        for said in ("页面里找一下“退货政策”", "在页面里找运费"):
            self.assertIsNone(seek.box(said), said)

    def test_the_words_are_not_cut_short(self):
        """“搜下周的电影”曾搜成“周的电影”。"""
        from desktop import seek
        for said, want in (("搜下周的电影", "下周的电影"), ("搜下班路上听的歌", "下班路上听的歌"), ("搜看不见的客人", "看不见的客人"), ("搜一下子就学会的菜", "一下子就学会的菜"), ("再搜个雨衣", "雨衣"), ("搜个人所得税", "个人所得税"), ("搜索下周天气", "下周天气"), ("搜下猫", "猫"), ("再搜一次", "")):
            self.assertEqual(seek.web(said), want, said)
        for said, want in (("搜下周的电影", "下周的电影"), ("搜看不见的客人", "看不见的客人"), ("搜一下子就学会的菜", "一下子就学会的菜"), ("在B站搜下班路上听的歌", "下班路上听的歌"), ("搜下猫", "猫")):
            self.assertEqual(everyday.looked_for(said), want, said)

class Tidying(unittest.TestCase):
    """在临时的“家”里真的搬、改名、撤。"""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.at = {k: Path(d.name) / k for k in ("桌面", "下载", "文档", "图片", "视频", "音乐", "bin")}
        for p in self.at.values():
            p.mkdir()

        def trash(ps):
            out = [(p, filejobs.free_name(self.at["bin"] / p.name)) for p in ps]
            for a, b in out:
                a.rename(b)
            return out
        for name, fake in (("place", lambda n: self.at[n]), ("front", lambda: (None, [])), ("trash", trash), ("show", lambda *a, **k: None), ("WIN", False)):
            p = mock.patch.object(filejobs, name, fake)
            p.start()
            self.addCleanup(p.stop)
        filejobs._undo.clear()
        for where, name in (("下载", "春游合影.jpg"), ("下载", "报价单.xlsx"), ("桌面", "截屏1.png"), ("桌面", "截屏2.png"), ("桌面", "会议纪要.docx")):
            (self.at[where] / name).write_text("x", "utf-8")

    def names(self, where):
        return sorted(p.name for p in self.at[where].iterdir())

    def do(self, said, bare=False):
        import filetalk
        import pc
        got = filetalk.parse(said, bare=bare)
        self.assertIsNotNone(got, said)
        do = pc.Do(*got)
        return pc.question(do) if do.risky else "", do

    def test_said_plainly_it_is_done(self):
        import pc
        for said, where, want in (("把下载里那个报价单挪到桌面上", "桌面", "报价单.xlsx"), ("会议纪要改个名，叫周会记录", "桌面", "周会记录.docx"), ("把周会记录拷一份放文档里", "文档", "周会记录.docx"), ("新建一个叫工作的文件夹在桌面", "桌面", "工作")):
            ask, do = self.do(said, True)
            self.assertEqual(ask, "", said)
            pc.run(do)
            self.assertIn(want, self.names(where), said)

    def test_a_file_that_is_not_there_is_not_a_file_job(self):
        ask = None
        try:
            ask, _ = self.do("把闹钟挪到明天", True)
        except (AssertionError, filejobs.NotMine):
            pass
        self.assertIn(ask, (None, ""))
        self.assertEqual(self.names("桌面"), ["会议纪要.docx", "截屏1.png", "截屏2.png"])

    def fill(self, where, *names):
        for n in names:
            (self.at[where] / n).write_text(n, "utf-8")

    def test_two_things_said_are_both_asked_before_either_is_done(self):
        """“图片都删了，再把方案放到文档里”，方案有两个：以前不问就先删光了图片，再问是哪个方案。"""
        import pc
        self.fill("下载", *(f"{i}.jpg" for i in range(8)))
        self.fill("桌面", "方案一.docx", "方案二.docx")
        for said in ("把下载里的图片都删了，再把桌面上的方案放到文档里", "把下载里的图片都删了，再把桌面上的截图改名叫首页"):
            ask, do = self.do(said)
            self.assertIn("有 2 个", ask, said)
            self.assertIn("2 个", pc.run(do), said)      # 答一声“好”也不算说清了是哪个
            self.assertEqual((len(self.names("下载")), self.names("bin"), self.names("文档")), (10, [], []), said)
        ask, _ = self.do("把桌面上的东西都挪到文档里，再把下载里的图片都删了")      # 两处要问的，两处都问到
        self.assertRegex(ask, "都挪到文档吗？.*有 9 个图片，都放进")

    def test_more_to_delete_than_he_was_asked_about(self):
        import pc
        ask, do = self.do("把下载里的图片都挪到桌面，再把桌面上的图片都删了")
        self.fill("下载", "刚下的.jpg")
        said = pc.run(do)
        self.assertEqual(self.names("bin"), [], said)
        self.assertIn("还没删", said)

    def test_what_was_deleted_before_it_went_wrong_can_come_back(self):
        """删两个，第二个正开着：说清删了哪个、哪个没动，删了的能撤回。"""
        import pc
        self.fill("桌面", "旧合同.txt", "旧发票.txt")
        real = filejobs.trash

        def trash(ps):
            if ps[0].name == "旧发票.txt":
                raise OSError("正被别的软件用着")
            return real(ps)
        with mock.patch.object(filejobs, "trash", trash):
            said = pc.run(self.do("把桌面上的旧合同和旧发票都删掉")[1])
        self.assertIn("「旧合同.txt」放进", said)
        self.assertIn("「旧发票.txt」没动，正被别的软件用着", said)
        self.assertIn("「旧合同.txt」", filejobs.undo("删除"))
        self.assertTrue({"旧合同.txt", "旧发票.txt"} <= set(self.names("桌面")))

    def test_what_cannot_go_to_the_bin_is_asked_about_first(self):
        """Windows 的 U 盘上：先说清删了找不回来，答应了才真删；绝不走 Linux 的放法。"""
        import pc
        from desktop.backends import winbin
        self.fill("桌面", "旧合同.txt")
        gone = []

        def remove(ps, sure=False):
            for p in ps if sure else ():
                p.unlink()
                gone.append(p.name)
            return [winbin.GONE if sure else winbin.KEPT for _ in ps]
        with mock.patch.object(filejobs, "WIN", True), mock.patch.object(winbin, "takes", lambda p: False), mock.patch.object(winbin, "room", lambda p: None), mock.patch.object(winbin, "remove", remove):
            _, do = self.do("把桌面上的旧合同删掉")
            filejobs._agreed = (-1e9, {})      # 没问过
            self.assertIn("没动", pc.run(do))
            ask, do = self.do("把桌面上的旧合同删掉")
            self.assertIn("找不回来", ask)
            self.assertEqual(gone, [])
            self.assertIn("找不回来了", pc.run(do))
        self.assertEqual(gone, ["旧合同.txt"])

    def test_a_name_that_differs_only_in_capitals_is_another_file(self):
        """分大小写的盘上，把 Plan 改名叫 plan 会盖掉旁边的 plan。"""
        import pc
        self.fill("下载", "plan.docx")
        if (self.at["下载"] / "PLAN.docx").exists():
            self.skipTest("这块盘不分大小写")
        self.fill("下载", "Plan.docx")
        os.utime(self.at["下载"] / "plan.docx", (1e9, 1e9))
        _, do = self.do("把下载里最新的文档改名叫plan")
        self.assertIn("已经有一个", pc.run(do))
        self.assertEqual((self.at["下载"] / "plan.docx").read_text("utf-8"), "plan.docx")
        self.assertIn("Plan.docx", self.names("下载"))

    def test_how_a_sentence_ends_is_not_part_of_the_name(self):
        """“改名叫终稿算了”曾把文件改成“终稿算了”；名字里真有那几个字的不切。"""
        for end, want in (("终稿算了", "终稿"), ("终稿就行了", "终稿"), ("终稿得了", "终稿"), ("终稿吧", "终稿"), ("《算了吧》", "《算了吧》"), ("“算了吧”", "算了吧"), ("算了吧", "算了吧"), ("《三体》读后感", "《三体》读后感")):
            self.assertEqual(filejobs.parse(f"把方案改名叫{end}") or filetalk.parse(f"把方案改名叫{end}", bare=True), ("files", (("rename", filetalk.Pick(name="方案"), want),)), end)
            self.assertEqual(filejobs.parse(f"把这个文件改名叫{end}"), ("rename", ("this", want)), end)

    def test_a_file_is_renamed_only_when_he_says_name(self):
        """“把简历改成英文”改的是里面写的，不是文件名；“合同我删了”是在告诉它，不是叫它删。"""
        for said in ("把会议纪要改成英文", "会议纪要改成 PPT", "报价单改成人民币", "会议纪要我删了", "报价单我已经删了"):
            self.assertIsNone(filetalk.parse(said, bare=True), said)
        self.assertIn("文件名改成", self.do("把会议纪要这个文件改成英文版", True)[0])
        self.assertIn("放进", self.do("帮我把会议纪要删了", True)[0])

    def test_a_space_in_the_name_stays(self):
        import pc
        for said, want in (("新建个文件夹，名字叫 2026 春节", "2026 春节"), ("在桌面建个文件夹叫 Q4 report", "Q4 report")):
            self.assertEqual(pc.parse(said).value[1], want)

    def test_in_a_document_it_is_the_document_he_means(self):
        """Word 在最前面时说“撤销一下”“字号改成小四”，不许去动文件。"""
        for proc, title, want in (("WINWORD.EXE", "论文.docx - Word", True), ("explorer.exe", "下载 - 文件资源管理器", False), ("chrome.exe", "活动报名", False)):
            brain = mock.Mock(spec=fast_chat.FastVoiceBrain)
            brain._get_desktop_runner.return_value.backend.foreground_info = lambda t=title, p=proc: (t, p)
            self.assertEqual(fast_chat.FastVoiceBrain._front_writes(brain), want, proc)

    def test_a_yes_in_his_own_words(self):
        """它问“要整理吗”，他说“对，弄吧”就是答应；删东西的，得说了删才算。"""
        for said in ("对，弄吧", "行，就这么整", "好啊你弄吧"):
            self.assertTrue(fast_chat._YES_LOOSE.match(said), said)
            self.assertFalse(fast_chat._YES_BIN.match(said), said)
        self.assertTrue(fast_chat._YES_BIN.match("对，都删掉吧"))
        for said in ("对了，弄个文件夹", "先不弄", "对面那家好吃", "行不行啊"):
            self.assertFalse(fast_chat._YES_LOOSE.match(said), said)


class Pointing(unittest.TestCase):
    def test_asked_to_click_is_not_to_search_fill_or_move(self):
        """“点左边那个备注”曾把“点左边”写进备注；“搜索按钮点一下”曾上网搜“按钮点”。"""
        import filetalk
        from desktop import seek
        for said in ("点左边那个备注", "点右上角的姓名", "搜索按钮点一下", "那个搜索按钮点一下吧", "鼠标放到搜索框上", "鼠标放到桌面上", "鼠标移到下载那里", "右键点桌面"):
            self.assertEqual({k: v for k, v in fixed("contact", "手机", said).items() if k != "?"}, {}, said)
            self.assertFalse(seek.web(said), said)
            self.assertIsNone(seek.box(said, "青禾商店"), said)
            self.assertIsNone(filetalk.parse(said, bare=True), said)
            got = instant.InstantRouter().route(said, "windows", "chrome.exe", "青禾商店 - Google Chrome")
            self.assertNotEqual(got.label if got else "", "web-search", said)
        self.assertEqual(seek.web("鼠标双击没反应怎么办，帮我搜一下"), "鼠标双击没反应怎么办")


class Speed(unittest.TestCase):
    def test_listening_costs_next_to_nothing(self):
        """多听懂这些说法，平常一句话不许因此变慢：几十个控件的界面，听一遍不到二十毫秒。"""
        els = table("姓名", "邮箱", "手机", *SEX, "留言", *[("button", f"按钮{i}") for i in range(50)])
        boxes = formtalk.boxes_of(ElementTable(els))
        memo = formtalk.Memo(("", "", 0), 0.0, boxes, boxes[0], None, {boxes[0].key: "程小曼", boxes[2].key: "13800000014"})
        says = ("打开微信", "声音大一点", "帮我看看这个页面讲了什么", "往下翻一点", "明天上午十点提醒我开会")
        for s in says:      # 词表第一回要读进来
            formtalk.understand(s, boxes, memo, 1.0), roll.loose(s), formtalk.sounds(s)
        t0 = time.perf_counter()
        for _ in range(10):
            for s in says:
                formtalk.understand(s, boxes, memo, 1.0), roll.loose(s), formtalk.sounds(s)
        self.assertLess((time.perf_counter() - t0) / 50, 0.02)

    def test_the_same_word_over_and_over_does_not_hang(self):
        """“嗯嗯嗯嗯……”曾让几条规则越算越慢，几十个字就卡住整台电脑。每一处都要在五十毫秒内听完，也不许先把重复的字压掉。"""
        from desktop import formfix, gist, seek
        els = table("姓名", "邮箱", "手机", *SEX, "留言", ("checkbox", "我已阅读并同意条款"))
        boxes = formtalk.boxes_of(ElementTable(els))
        memo = formtalk.Memo(("", "", 0), 0.0, boxes, boxes[-2], boxes[1], {boxes[0].key: "程小曼", boxes[2].key: "13800000014", boxes[-2].key: "到了先打电话。周末也可以送。"})
        jobs = {"web": seek.web, "box": lambda s: seek.box(s, "青禾商店"), "again": lambda s: seek.again(s, "雨伞"), "just_go": seek.just_go, "asks": seek.asks, "web_search": everyday.web_search, "filetalk": lambda s: filetalk.parse(s, bare=True), "back": filetalk._BACK.fullmatch,
                "sort": lambda s: gist.only(filetalk._SORT, s), "filejobs": filejobs.parse, "fix": lambda s: formfix.fix(s, boxes, memo), "loosen": lambda s: formfix.loosen(s, boxes, memo, True), "gather": lambda s: formfix.gather(s, boxes, memo, True), "smells": formfix.smells, "tidy_up": formfix.tidy_up,
                "understand": lambda s: formtalk.understand(s, boxes, memo, 1.0), "understand cold": lambda s: formtalk.understand(s, boxes), "sounds": lambda s: formtalk.sounds(s, memo, 1.0), "points": gist.points, "spoken": gist.spoken, "notes": gist.notes, "mend": lambda s: gist.mend(s, "搜索 删掉 桌面"), "loose": roll.loose}
        for name, job in jobs.items():
            job("你好")
            for unit in ("给我", "那个", "看", "嗯", "给我帮我"):
                for s in (unit * 60, unit * 60 + "哈", (unit * 60)[:48] + "哈", "搜索框" + (unit * 60)[:40] + "勾"):
                    took = []
                    for _ in range(3):      # 共用的机器偶尔自己停一下：取最快的一遍
                        t = time.perf_counter()
                        job(s)
                        took.append(time.perf_counter() - t)
                        if took[-1] < 0.05:
                            break
                    self.assertLess(min(took), 0.05, (name, unit, len(s)))


if __name__ == "__main__":
    unittest.main()
