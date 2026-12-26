"""没名字的输入框，照旁边的字认名字：位置算得对不对（各种排法），三个系统的假控件树走一遍。"""
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from desktop import labels, page
from desktop.backends import linux, macos, uia, windows
from desktop.protocol import ElementTable, UIElement


def wide(s, px=16):
    return int(sum(px if ord(c) > 0x2E7F else px * 0.55 for c in s))


class Form:
    """一张假表：T 写字，E 放框。"""

    def __init__(self, k=1.0):
        self.k, self.els, self.texts, self.frames = k, [], [], []

    def box(self, x, y, w, h):
        return tuple(round(v * self.k) for v in (x, y, w, h))

    def t(self, s, x, y, px=16, right=False, w=None):
        n = w or wide(s, px)
        self.texts.append((s, self.box(x - n if right else x, y, n, round(px * 1.2))))
        return self

    def e(self, x, y, w=240, h=36, role="edit", name="", value="", **kw):
        self.els.append(UIElement(len(self.els) + 1, role, name, self.box(x, y, w, h), value=value, **kw))
        return self

    def tick(self, x, y, s="", role="radio", name="", before=False):
        if before:
            self.t(s, x, y - 2).e(x + wide(s) + 6, y, 14, 14, role, name)
        else:
            self.e(x, y, 14, 14, role, name)
            if s:
                self.t(s, x + 20, y - 2)
        return self

    def frame(self, s, *box):
        self.frames.append((s, self.box(*box)))
        return self

    def run(self):
        labels.named(self.els, self.texts, self.frames)
        return self

    def names(self, *roles):
        self.run()
        return [e.name for e in self.els if (e.role in roles if roles else e.role not in ("button", "link", "listitem"))]

    def groups(self):
        self.run()
        return [(e.group, e.name) for e in self.els if e.role in ("radio", "checkbox")]


class Words(unittest.TestCase):
    def test_clean(self):
        for raw, want in (("* 姓名（必填）：", "姓名"), ("姓名*", "姓名"), ("Email address *", "Email address"), ("邮箱 (optional)", "邮箱"), ("手机号必填", "手机号"),
                          ("（必填）学校", "学校"), ("兴趣（可多选）：", "兴趣"), ("必填", ""), ("*", ""), ("  First \n name: ", "First name"), ("First name required", "First name"),
                          ("预计工资(元)", "预计工资(元)"), ("Skills required for the job", "Skills required for the job")):
            self.assertEqual(labels.clean(raw), want, raw)

    def test_useless(self):
        for s in ("", " ", "*", "输入框", "文本框", "请输入", "请选择", "请输入内容", "单行文本", "text", "Edit", "Text field", "input", "input-1234", "field_12", "el-id-1024-7", ":r1a:", "mui-42", "Select an option",
                  "550e8400-e29b-41d4-a716-446655440000", "a@b.com", "name@example.com", "138xxxxxxxx", "yyyy-mm-dd", "年/月/日", "mm/dd/yyyy", "https://", "例如：张三", "e.g. John", "0.00", "ctl00$Main$txt1", "on"):
            self.assertTrue(labels.useless(s), s)
        for s in ("姓名", "请输入姓名", "搜索", "Email", "First name", "验证码", "QQ", "备注", "Address 1", "address1", "Line 2", "文件名", "内容", "标题", "密码", "Text color", "Input language", "年", "Form of address", "ID", "身份证号", "Edit summary"):
            self.assertFalse(labels.useless(s), s)


class Inputs(unittest.TestCase):
    def test_above(self):
        f = Form().t("Create your account", 100, 20, 28).t("It only takes a minute to join us.", 100, 62)
        for i, s in enumerate(("Username", "Email address", "Phone")):
            f.t(s, 100, 110 + i * 80).e(100, 132 + i * 80)
        self.assertEqual(f.names(), ["Username", "Email address", "Phone"])

    def test_leetcode(self):
        """力扣那样：上面一个小标志，“Username”在框的上面，密码框下面有提醒，最后是按钮。"""
        f = Form().t("LeetCode", 180, 30, 24).t("Username", 100, 100).e(100, 122).t("Password", 100, 180).e(100, 202, sensitive=True).t("Confirm password", 100, 260).e(100, 282, sensitive=True)
        f.t("E-mail address", 100, 340).e(100, 362).e(100, 420, role="button", name="Sign Up").t("Sign Up", 190, 428).t("Have an account?", 100, 470)
        self.assertEqual(f.names(), ["Username", "Password", "Confirm password", "E-mail address"])

    def test_left(self):
        for right in (False, True):
            f = Form().t("报名信息", 40, 10, 26)
            for i, s in enumerate(("姓名：", "手机号码：", "所在单位：", "备注：")):
                f.t(s, 200 if right else 60, 70 + i * 60, right=right).e(215, 62 + i * 60, 300, 36 if i < 3 else 120)
            self.assertEqual(f.names(), ["姓名", "手机号码", "所在单位", "备注"], right)

    def test_left_far_with_hint_under_each(self):
        """左对齐、离得远；每个框下面紧跟一行说明，说明离下一个框也不远。"""
        f = Form()
        for i, (s, n) in enumerate((("姓名", "跟证件上一样"), ("昵称", "别人看得到"), ("QQ", "方便联系你"))):
            f.t(s, 40, 48 + i * 66).e(240, 40 + i * 66).t(n, 240, 79 + i * 66, 13)
        self.assertEqual(f.names(), ["姓名", "昵称", "QQ"])

    def test_error_under_box(self):
        f = Form().t("用户名", 100, 100).e(100, 122).t("用户名不能为空", 100, 161, 13).t("邮箱", 100, 190).e(100, 212).t("Looks taken, try another", 100, 251, 13).t("手机", 100, 280).e(100, 302)
        self.assertEqual(f.names(), ["用户名", "邮箱", "手机"])

    def test_floating_inside(self):
        f = Form().t("Sign in", 160, 20, 26)
        for i, s in enumerate(("Full name", "Work email", "Company")):
            f.e(100, 80 + i * 84, 300, 52).t(s, 114, 96 + i * 84)
        self.assertEqual(f.names(), ["Full name", "Work email", "Company"])

    def test_floating_after_typing(self):
        """点进去以后字缩到框的上边上：那一个照样认得，里面打的字不当名字。"""
        f = Form().e(100, 80, 300, 52, value="张三").t("姓名", 112, 73, 12).t("张三", 114, 97).e(100, 164, 300, 52).t("公司", 114, 180)
        self.assertEqual(f.names(), ["姓名", "公司"])

    def test_floating_with_errors(self):
        f = Form()
        for i, s in enumerate(("姓名", "公司", "职位")):
            f.e(100, 80 + i * 90, 300, 52).t(s, 114, 96 + i * 90).t("这里要写全称哦", 100, 136 + i * 90, 13)
        self.assertEqual(f.names(), ["姓名", "公司", "职位"])

    def test_two_columns(self):
        f = Form().t("姓", 100, 100).t("名", 380, 100).e(100, 122).e(380, 122).t("城市", 100, 180).t("邮编", 380, 180).e(100, 202).e(380, 202)
        self.assertEqual(f.names(), ["姓", "名", "城市", "邮编"])
        f = Form()
        for i, (a, b) in enumerate((("姓名", "性别"), ("电话", "邮箱"))):
            f.t(a, 40, 58 + i * 60).e(110, 50 + i * 60, 200).t(b, 340, 58 + i * 60).e(410, 50 + i * 60, 200)
        self.assertEqual(f.names(), ["姓名", "性别", "电话", "邮箱"])

    def test_inline_row(self):
        f = Form().t("From", 40, 48).e(90, 40, 120).t("City", 230, 48).e(275, 40, 120).t("Travellers", 415, 48).e(505, 40, 60)
        self.assertEqual(f.names(), ["From", "City", "Travellers"])
        f = Form().t("从", 40, 48).e(70, 40, 120).t("到", 200, 48).e(226, 40, 120)
        self.assertEqual(f.names(), ["从", "到"])
        f = Form().t("时间", 40, 48).e(84, 40, 120).t("至", 214, 48).e(240, 40, 120)
        self.assertEqual(f.names(), ["时间", "时间 2"])
        # 字紧贴着框写，下面一行又是一排小框
        f = Form().t("From", 14, 249, 15).e(53, 247, 90, 21).t("To", 144, 249, 15).e(166, 247, 90, 21).t("Travellers", 257, 249, 15).e(340, 247, 50, 21)
        f.t("出生日期", 14, 279, 15).e(78, 277, 58, 21).t("年", 137, 279, 15).e(154, 277, 42, 21).t("月", 197, 279, 15).e(214, 277, 42, 21).t("日", 257, 279, 15)
        self.assertEqual(f.names(), ["From", "To", "Travellers", "出生日期 年", "出生日期 月", "出生日期 日"])

    def test_sidebar_is_not_a_label(self):
        f = Form()
        for i, s in enumerate(("Overview", "Billing", "Members", "Security")):
            f.t(s, 20, 60 + i * 40)
        f.t("Display name", 260, 78).e(260, 100).t("Public email", 260, 158).e(260, 180)
        self.assertEqual(f.names(), ["Display name", "Public email"])

    def test_table_form(self):
        """老式网页：一格写字一格放框，格子本身也是控件。"""
        f = Form()
        for i, s in enumerate(("用户名", "真实姓名", "工作单位")):
            y = 40 + i * 40
            f.e(20, y, 120, 40, "listitem").e(140, y, 300, 40, "listitem").t(s, 130, y + 10, right=True).e(146, y + 5, 280, 28)
        self.assertEqual(f.names(), ["用户名", "真实姓名", "工作单位"])

    def test_star_and_required_pieces(self):
        f = Form().t("*", 90, 100).t("姓名", 100, 100).e(100, 122).t("手机", 100, 180).t("(必填)", 136, 180).e(100, 202).t("邮箱", 100, 260).t("*", 134, 260).e(100, 282)
        self.assertEqual(f.names(), ["姓名", "手机", "邮箱"])
        f = Form().t("*", 40, 48).t("姓名", 52, 48).t("：", 86, 48).e(110, 40)
        self.assertEqual(f.names(), ["姓名"])

    def test_prefix_and_buttons(self):
        f = Form().t("手机号", 40, 48).t("+86", 120, 48).e(155, 40).t("验证码", 40, 108).e(155, 100, 120).e(285, 100, 100, 36, "button", "获取验证码").t("获取验证码", 292, 108)
        self.assertEqual(f.names(), ["手机号", "验证码"])
        self.assertEqual([e.sensitive for e in f.els], [False, True, False])
        f = Form().t("Password", 100, 100).t("Forgot?", 290, 100).e(290, 98, 55, 22, "link", "Forgot?").e(100, 122)
        self.assertEqual(f.names(), ["Password"])

    def test_hint_between(self):
        f = Form().t("Handle", 100, 100).t("This is the name people will see on your page", 100, 122, 14).e(100, 144).t("Bio", 100, 200).t("Tell the others a little bit about yourself", 100, 222, 14).e(100, 244, 300, 120)
        self.assertEqual(f.names(), ["Handle", "Bio"])
        f = Form().t("登录密码", 100, 100).t("至少8个字符，含字母和数字", 100, 122, 14).e(100, 144)
        self.assertEqual(f.names(), ["登录密码"])

    def test_paragraph_is_not_a_name(self):
        f = Form().t("我们会用这些信息跟你联系，不会给别人看，也不会发广告，请放心填写，有问题随时找我们的客服。", 100, 60, w=500).e(100, 84)
        self.assertEqual(f.names(), [""])

    def test_search_in_header(self):
        f = Form().t("MyShop", 30, 28, 20).e(200, 20, 300, 36).e(504, 20, 60, 36, "button", "搜索").t("姓名", 100, 160).e(100, 182)
        self.assertEqual(f.names(), ["搜索", "姓名"])
        self.assertEqual(Form().t("Docs", 30, 28).e(200, 20, 300, 36, "searchbox").names(), ["搜索"])
        self.assertEqual(Form().t("关键词：", 40, 28).e(110, 20).e(354, 20, 60, 36, "button", "搜索").names(), ["关键词"])

    def test_one_name_many_boxes(self):
        f = Form().t("出生日期", 40, 48).e(120, 40, 70).t("年", 194, 48).e(216, 40, 50, role="combobox").t("月", 270, 48).e(292, 40, 50, role="combobox").t("日", 346, 48)
        self.assertEqual(f.names(), ["出生日期 年", "出生日期 月", "出生日期 日"])
        f = Form().t("电话", 40, 48).e(90, 40, 60).t("-", 155, 48).e(170, 40, 140)
        self.assertEqual(f.names(), ["电话", "电话 2"])
        self.assertEqual(Form().t("价格", 40, 48).e(90, 40, 60).t("元", 155, 48).names(), ["价格"])

    def test_inner_box(self):
        f = Form().t("城市", 40, 48).e(100, 40, 240, 36, "combobox").e(104, 44, 200, 28)
        self.assertEqual(f.names(), ["城市", "城市"])

    def test_select_value_is_not_its_name(self):
        f = Form().t("学历", 100, 100).e(100, 122, role="combobox", name="本科", value="本科").t("本科", 110, 130)
        self.assertEqual(f.names(), ["学历"])
        self.assertEqual(Form().e(100, 122, role="combobox", name="本科", value="本科").t("x", 900, 900).names(), ["本科"])      # 找不到更好的就别动

    def test_good_names_stay(self):
        f = Form().t("姓名", 100, 100).e(100, 122, name="Your full name *").t("邮箱", 100, 180).e(100, 202).t("公司", 100, 260).e(100, 282, name="请输入公司")
        self.assertEqual(f.names(), ["Your full name *", "邮箱", "公司"])

    def test_wired_label_is_not_stolen(self):
        f = Form().t("姓名", 100, 100).e(100, 122, name="姓名").e(100, 166)
        self.assertEqual(f.names(), ["姓名", ""])

    def test_poor_and_repeated_names(self):
        f = Form().t("姓名", 40, 48).e(100, 40, name="请输入").t("城市", 40, 108).e(100, 100, name="input-1034").t("邮箱", 40, 168).e(100, 160, name="a@b.com")
        self.assertEqual(f.names(), ["姓名", "城市", "邮箱"])
        f = Form().t("原密码", 40, 48).e(120, 40, name="这里填写").t("工号", 40, 108).e(120, 100, name="这里填写")
        self.assertEqual(f.names(), ["原密码", "工号"])
        f = Form().e(100, 40, name="数量").e(100, 90, name="数量").t("别的话", 500, 300)
        self.assertEqual(f.names(), ["数量", "数量"])
        self.assertEqual(Form().e(100, 40, name="text").t("别的", 700, 700).names(), ["text"])

    def test_textarea(self):
        f = Form().t("Message", 40, 48).e(140, 40, 400, 160).t("自我介绍", 140, 230).e(140, 252, 400, 160)
        self.assertEqual(f.names(), ["Message", "自我介绍"])
        f = Form().t("评论", 100, 80).e(100, 102, 400, 160).t("今天天气不错", 110, 110)      # 里面已经写了字的大框
        self.assertEqual(f.names(), ["评论"])
        f = Form().t("备注", 14, 301).e(14, 334, 302, 62).t("填的字", 16, 336)
        self.assertEqual(f.names(), ["备注"])
        self.assertEqual(Form().e(100, 100, 300, 60).t("Company", 114, 120).names(), ["Company"])

    def test_scale(self):
        for k in (0.75, 1.25, 1.5, 2, 3):
            f = Form(k).t("姓名", 60, 48).e(215, 40).t("至少两个字", 215, 78, 13).t("单位", 60, 108).e(215, 100).t("职位", 60, 168).tick(215, 171, "老师").tick(300, 171, "学生")
            self.assertEqual(f.names("edit"), ["姓名", "单位"], k)
            self.assertEqual(f.groups(), [("职位", "老师"), ("职位", "学生")], k)

    def test_ocr_lines(self):
        els = [UIElement(1, "edit", "", (100, 122, 240, 36)), UIElement(2, "edit", "", (100, 202, 240, 36))]
        segs = [page.Seg("Username", (100, 100, 172, 118)), page.Seg("Password", (100, 180, 170, 198))]
        table = ElementTable(els)
        again = ElementTable(labels.named([*table, *table.masked], labels.from_segs(segs)))
        self.assertEqual([e.name for e in again], ["Username"])
        self.assertEqual([(e.id, e.name) for e in again.masked], [(2, "Password")])


    def test_label_a_pixel_off_and_icon_before_the_box(self):
        self.assertEqual(Form().e(37, 250, 284, 20).t("Team", 36, 250).t("Ask your manager if unsure", 22, 287, 12).names(), ["Team"])
        f = Form().t("用户名", 22, 92, 15).e(27, 115, 16, 16, "button", "user").e(49, 115, 258, 30, name="input-1034")
        self.assertEqual(f.names(), ["用户名"])

    def test_chat_box_does_not_take_what_was_said(self):
        f = Form().t("wifi密码是 12345678", 300, 520).t("好的", 300, 560).e(290, 620, 600, 140, multiline=True)
        self.assertEqual((f.names(), f.els[0].sensitive), ([""], False))
        f = Form().t("你的密码忘了吗", 290, 596).e(290, 620, 600, 140, multiline=True).run()
        self.assertFalse(f.els[0].sensitive)


    def test_words_beside_beat_gray_words(self):
        """框里的灰字是举例子、叫人怎么填的：旁边写着名字就用旁边的，灰字留在 hint 里。"""
        for gray in ("张三", "例如：张三", "请输入真实姓名", "至少 8 位", "8-20 位字母和数字", "Enter your name", "北京市海淀区", "登录名或邮箱都行", "John Doe", "年-月-日"):
            for f in (Form().t("姓名：", 100, 108).e(170, 100, name=gray, hint=gray), Form().t("姓名", 100, 76).e(100, 100, name=gray, hint=gray)):
                self.assertEqual((f.names(), f.els[0].hint), (["姓名"], gray))

    def test_name_left_at_the_end_of_the_line_above(self):
        f = Form()
        for i, (x, y) in enumerate(((100, 20), (300, 20), (500, 20), (40, 60), (240, 60))):
            f.e(x, y, 80, 24).t(f"第{i}项", *((x - 48, y + 2) if i != 3 else (640, 22)))
        self.assertEqual(f.names(), [f"第{i}项" for i in range(5)])
        f = Form().t("金额", 40, 22).e(80, 20, 80, 24).t("按月付", 170, 22).e(40, 60, 300, 24)      # 框后面跟着的说明，折下来的不是它
        self.assertEqual(f.names()[0], "金额")

    def test_gray_words_stay_when_nothing_else_names_the_box(self):
        login = Form().t("欢迎回来", 100, 30, 26).t("账号登录", 100, 96)
        for i, s in enumerate(("请输入手机号", "验证码", "用户名")):
            login.e(100, 130 + 60 * i, name=s, hint=s)
        self.assertEqual(login.names(), ["请输入手机号", "验证码", "用户名"])
        two = Form().t("修改资料", 100, 96).e(100, 130, name="请输入昵称", hint="请输入昵称").e(100, 190, name="请输入城市", hint="请输入城市")
        self.assertEqual(two.names(), ["请输入昵称", "请输入城市"])
        self.assertEqual(Form().t("中国大陆 +86", 100, 108).e(210, 100, name="请输入手机号", hint="请输入手机号").names(), ["请输入手机号"])
        self.assertEqual(Form().t("登录", 100, 66).e(100, 100, name="用户名", hint="用户名").names(), ["用户名"])
        self.assertEqual(Form().t("好的，明天见", 100, 76).e(100, 100, name="给小明发消息", hint="给小明发消息").names(), ["给小明发消息"])
        self.assertEqual(Form().t("商品", 40, 108).e(100, 100, name="搜索商品", hint="搜索商品").names(), ["搜索商品"])
        self.assertEqual(Form().t("邮箱", 40, 108).e(100, 100, name="Work email").names(), ["Work email"])      # 不是灰字：网页自己连好的名字不动
        f = Form().t("请输入公司名称", 100, 76).t("公司", 40, 108).e(100, 100, name="请输入公司名称")      # 外面写着一样的字，那就是它的名字
        self.assertEqual(f.names(), ["请输入公司名称"])


class Ticks(unittest.TestCase):
    def test_row_and_column(self):
        f = Form().t("性别", 40, 98).tick(110, 100, "男").tick(170, 100, "女").tick(230, 100, "不想说").t("兴趣（可多选）", 40, 148)
        for i, s in enumerate(("读书", "跑步", "做饭")):
            f.tick(40, 174 + i * 26, s, "checkbox")
        self.assertEqual(f.groups(), [("性别", "男"), ("性别", "女"), ("性别", "不想说"), ("兴趣", "读书"), ("兴趣", "跑步"), ("兴趣", "做饭")])

    def test_same_answers_two_questions(self):
        f = Form().t("是否已婚", 40, 60).tick(40, 86, "是").tick(100, 86, "否").t("是否有孩子", 40, 130).tick(40, 156, "是").tick(100, 156, "否")
        self.assertEqual(f.groups(), [("是否已婚", "是"), ("是否已婚", "否"), ("是否有孩子", "是"), ("是否有孩子", "否")])
        f = Form().t("Gender", 40, 60)
        for i, s in enumerate(("Male", "Female")):
            f.tick(40, 86 + i * 24, s)
        f.t("Plan", 40, 150)
        for i, s in enumerate(("Free", "Pro")):
            f.tick(40, 176 + i * 24, s)
        self.assertEqual(f.groups(), [("Gender", "Male"), ("Gender", "Female"), ("Plan", "Free"), ("Plan", "Pro")])

    def test_two_questions_on_one_row(self):
        f = Form().t("性别", 40, 98).tick(80, 100, "男").tick(130, 100, "女").t("婚否", 220, 98).tick(260, 100, "是").tick(310, 100, "否")
        self.assertEqual(f.groups(), [("性别", "男"), ("性别", "女"), ("婚否", "是"), ("婚否", "否")])

    def test_words_before_the_circle(self):
        f = Form().tick(40, 100, "男", before=True).tick(100, 100, "女", before=True)
        self.assertEqual([n for _, n in f.groups()], ["男", "女"])

    def test_left_label_column_of_ticks(self):
        f = Form().t("配送方式", 40, 98)
        for i, s in enumerate(("快递", "自提", "邮政")):
            f.tick(140, 100 + i * 26, s)
        self.assertEqual({g for g, _ in f.groups()}, {"配送方式"})

    def test_wired_ticks_get_groups(self):
        f = Form().t("学历", 40, 98).tick(110, 100, "本科", name="本科").tick(180, 100, "硕士", name="硕士")
        self.assertEqual(f.groups(), [("学历", "本科"), ("学历", "硕士")])

    def test_frames(self):
        f = Form().frame("性别", 30, 80, 400, 60).tick(110, 100, "男").tick(170, 100, "女").frame("个人信息", 0, 0, 900, 900).t("姓名", 40, 200).e(100, 192).tick(100, 260, "记住我", "checkbox")
        self.assertEqual(f.groups(), [("性别", "男"), ("性别", "女"), ("", "记住我")])
        f = Form().t("性别：", 40, 98).frame("男 女", 100, 90, 300, 40).tick(110, 100, "男").tick(170, 100, "女")      # 表格的一格
        self.assertEqual(f.groups(), [("性别", "男"), ("性别", "女")])

    def test_lonely_checkbox(self):
        f = Form().t("邮箱", 100, 100).e(100, 122).t("登录密码", 100, 180).e(100, 202, sensitive=True).tick(100, 254, "记住我", "checkbox").tick(100, 290, "", "checkbox").t("我已阅读并同意服务条款，知道自己在做什么，也愿意承担一切后果。", 120, 288)
        f.t("地址", 100, 340).e(100, 362)
        self.assertEqual(f.names("checkbox")[0], "记住我")
        self.assertTrue(f.names("checkbox")[1].startswith("我已阅读并同意"))
        self.assertEqual(f.names("edit"), ["邮箱", "登录密码", "地址"])

    def test_switches_on_the_right(self):
        f = Form()
        for i, s in enumerate(("夜间模式", "自动更新")):
            f.t(s, 40, 48 + i * 50).e(620, 46 + i * 50, 40, 22, "checkbox")
        self.assertEqual(f.names(), ["夜间模式", "自动更新"])

    def test_rating_table(self):
        f = Form()
        for i, s in enumerate(("很差", "一般", "很好")):
            f.t(s, 300 + i * 100 - 16, 60)
        for j, q in enumerate(("服务怎么样", "价格怎么样")):
            f.t(q, 40, 98 + j * 40)
            for i in range(3):
                f.e(293 + i * 100, 100 + j * 40, 14, 14, "radio")
        self.assertEqual(f.groups(), [(q, s) for q in ("服务怎么样", "价格怎么样") for s in ("很差", "一般", "很好")])

    def test_ticks_and_inputs_together(self):
        f = Form().t("姓名", 40, 48).e(120, 40).t("性别", 40, 108).tick(120, 110, "男").tick(180, 110, "女").t("电话", 40, 168).e(120, 160).t("来源", 40, 228).e(120, 220, role="combobox")
        self.assertEqual(f.names("edit", "combobox"), ["姓名", "电话", "来源"])
        self.assertEqual(f.groups(), [("性别", "男"), ("性别", "女")])
        f = Form().t("姓名", 100, 100).e(100, 122).t("性别", 100, 180).tick(100, 206, "男").tick(160, 206, "女").t("电话", 100, 250).e(100, 272)
        self.assertEqual(f.names("edit"), ["姓名", "电话"])
        self.assertEqual(f.groups(), [("性别", "男"), ("性别", "女")])


# ---------------------------------------------------------------- 三个系统：假的控件树

def el(role, name="", box=(0, 0, 0, 0), kids=(), **more):
    return SimpleNamespace(role=role, name=name, box=box, kids=list(kids), **more)


class MacTree(unittest.TestCase):
    """只换掉问系统的那几个函数，走的是 macnative.walk 自己；不碰这台机器上开着的窗口。"""

    def setUp(self):
        fake = {n: mock.MagicMock() for n in ("ApplicationServices", "Quartz", "AppKit", "Foundation")}
        ax = fake["ApplicationServices"]
        ax.kAXValueCGPointType, ax.kAXValueCGSizeType = 1, 2
        self.asked = []

        def one(e, name):
            if name in ("AXPosition", "AXSize"):
                return e.box[:2] if name == "AXPosition" else e.box[2:]
            return {"AXRole": e.role, "AXTitle": e.name, "AXChildren": e.kids, "AXEnabled": True}.get(name, getattr(e, name, None))

        def many(e, names, *_):
            self.asked.append(e)
            return (0, [one(e, n) for n in names]) if not getattr(e, "gone", False) else (-25202, None)
        ax.AXUIElementCopyMultipleAttributeValues = many
        ax.AXUIElementCopyAttributeValue = lambda e, name, _: (0, one(e, name))
        ax.AXValueGetValue = lambda v, kind, _: (True, SimpleNamespace(x=v[0], y=v[1], width=v[0], height=v[1]))
        with mock.patch.dict(sys.modules, fake):
            spec = importlib.util.spec_from_file_location("desktop.backends._fake_macnative", ROOT / "desktop/backends/macnative.py")
            self.n = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
            self.addCleanup(sys.modules.pop, spec.name, None)
            spec.loader.exec_module(self.n)
        self.b = macos.MacOSBackend()
        self.b._scale = 2.0
        text = lambda s, *box: el("AXGroup", box=box, kids=[el("AXStaticText", box=box, AXValue=s)])      # noqa: E731
        self.user = el("AXTextField", box=(100, 122, 240, 36), AXValue="")
        self.secret = el("AXTextField", box=(100, 202, 240, 36), AXSubrole="AXSecureTextField", AXValue="••••")
        self.degree = el("AXPopUpButton", box=(100, 282, 240, 36), AXValue="本科")
        self.age = el("AXIncrementor", box=(100, 442, 240, 36), AXValue=18, AXTitleUIElement=el("AXStaticText", AXValue="年龄 *"))
        self.boy, self.girl = el("AXRadioButton", box=(100, 364, 14, 14), AXValue=1), el("AXRadioButton", box=(170, 364, 14, 14), AXValue=0)
        page_ = el("AXWebArea", box=(0, 60, 900, 700), kids=[
            text("Username", 100, 100, 72, 18), self.user, text("Password", 100, 180, 70, 18), self.secret, text("学历", 100, 260, 32, 18), self.degree,
            text("性别", 100, 336, 32, 18), el("AXGroup", box=(100, 360, 300, 22), kids=[self.boy, text("男", 120, 362, 16, 18), self.girl, text("女", 190, 362, 16, 18)]), self.age,
            el("AXTextField", "已经有名字", (100, 502, 240, 36)), el("AXIncrementor", "步进", (400, 502, 16, 24)), el("AXButton", "注册", (100, 562, 240, 36), [text("注册", 200, 570, 32, 18)])])
        self.win = el("AXWindow", "注册", (0, 0, 900, 760), [page_], AXSubrole="AXStandardWindow")
        for p in (mock.patch.object(macos, "native", lambda: self.n), mock.patch.object(self.b, "_front", lambda n, window=True: (7, "Chrome", self.win)),
                  mock.patch.object(self.b, "logical_size", lambda: (900, 760)), mock.patch.object(self.b, "_require")):
            p.start()
            self.addCleanup(p.stop)

    def test_names_groups_and_text(self):
        t = self.b.elements()
        got = [(e.role, e.name, e.group) for e in t]
        self.assertEqual(got, [("edit", "Username", ""), ("combobox", "学历", ""), ("edit", "年龄", ""), ("edit", "已经有名字", ""), ("button", "步进", ""), ("button", "注册", ""),
                               ("radio", "男", "性别"), ("radio", "女", "性别")])
        self.assertEqual([(e.name, self.b.box_text(e)) for e in t.masked], [("Password", None)])
        by = {e.name: e for e in t}
        self.assertEqual(by["Username"].bounds, (200, 244, 480, 72))
        self.user.AXValue = "小明"
        self.asked.clear()
        self.assertEqual([self.b.box_text(by[n]) for n in ("Username", "学历", "年龄", "男", "女")], ["小明", "本科", "18", "1", "0"])
        self.assertEqual(len(self.asked), 5)      # 一格只问一次，不重看整个窗口
        self.assertIsNone(self.b.box_text(by["注册"]))

    def test_page_drawn_again(self):
        e = next(iter(self.b.elements()))
        kids = self.win.kids[0].kids
        kids[1] = el("AXTextField", box=self.user.box, AXValue="新画的")
        self.user.gone = True
        self.assertEqual(self.b.box_text(e), "新画的")
        kids[1].gone = True
        self.assertIsNone(self.b.box_text(e))


class WindowsTree(unittest.TestCase):
    TEXT, EDIT, COMBO, RADIO, CHECK, SPIN, GROUP = 50020, 50004, 50003, 50013, 50002, 50016, 50026

    def page(self):
        R = uia.UIARecord
        return [R(self.TEXT, "Username", (100, 100, 172, 118)), R(self.EDIT, "", (100, 122, 340, 158)), R(self.TEXT, "Password", (100, 180, 170, 198)), R(self.EDIT, "", (100, 202, 340, 238), password=True),
                R(self.TEXT, "学历", (100, 260, 132, 278)), R(self.COMBO, "", (100, 282, 340, 318)), R(self.EDIT, "", (100, 340, 340, 376), label="公司 *"),
                R(self.SPIN, "", (100, 400, 340, 436), help_text="年龄"), R(self.SPIN, "", (400, 400, 417, 436)),
                R(self.GROUP, "性别", (90, 440, 500, 500)), R(self.RADIO, "男", (100, 460, 114, 474)), R(self.TEXT, "男", (120, 458, 136, 476)), R(self.RADIO, "女", (170, 460, 184, 474)), R(self.TEXT, "女", (190, 458, 206, 476)),
                R(self.CHECK, "", (100, 520, 114, 534)), R(self.TEXT, "记住我", (120, 518, 168, 536)), R(50000, "注册", (100, 560, 340, 596))]

    def test_records(self):
        t = ElementTable(uia.records_to_elements(self.page(), screen=(1920, 1080)))
        self.assertEqual([(e.role, e.name, e.group) for e in t if e.role != "label"],
                         [("edit", "Username", ""), ("combobox", "学历", ""), ("edit", "公司", ""), ("edit", "年龄", ""), ("radio", "男", "性别"), ("radio", "女", "性别"), ("checkbox", "记住我", ""), ("button", "注册", "")])
        self.assertEqual([e.name for e in t.masked], ["Password"])

    def test_box_text(self):
        c = object.__new__(uia.UIAClient)
        now = {"a": {30045: "小明"}, "s": {30019: True, 30045: "x"}, "r": {30079: True}, "c": {30086: 0}, "m": {30086: 2}}

        def prop(e, p):
            if e not in now:
                raise OSError("不在了")
            return now[e].get(p)
        c._prop, c.oleaut, fetched = prop, None, []
        at = lambda x: (x, 10, x + 50, 30)      # noqa: E731
        c._boxes = {5: [(self.EDIT, at(0), "a"), (self.EDIT, at(100), "s"), (self.RADIO, at(200), "r"), (self.CHECK, at(300), "c"), (self.CHECK, at(400), "m"), (self.EDIT, at(-20), "a")]}
        c.fetch = fetched.append
        ask = lambda x, role, w=50: c.box_text([5], (x, 10, w, 20), role, (1000, 800))      # noqa: E731
        self.assertEqual([ask(0, "edit"), ask(100, "edit"), ask(200, "radio"), ask(300, "checkbox"), ask(400, "checkbox"), ask(0, "edit", 30)], ["小明", None, "1", "0", None, "小明"])
        self.assertEqual(fetched, [])
        self.assertIsNone(ask(600, "edit"))
        self.assertEqual(fetched, [5])
        del now["a"]      # 网页重画过：重看一遍再问
        c.fetch = lambda h: c._boxes.update({h: [(self.EDIT, at(0), "n")]}) or now.update(n={30045: "新的"})
        self.assertEqual(ask(0, "edit"), "新的")

    def test_backend_asks_the_held_window(self):
        b = object.__new__(windows.WindowsBackend)
        b._uia, b.screen_size = mock.Mock(disabled=False), lambda: (1000, 800)
        b._uia.box_text.return_value = "小明"
        b._target_foreground_hwnd, b._held_now, b._over = lambda: 5, lambda: 5, lambda: {"popups": [(9, (0, 0, 1, 1))]}
        self.assertEqual(b.box_text(UIElement(1, "edit", "姓名", (0, 10, 50, 20))), "小明")
        b._uia.box_text.assert_called_once_with([5, 9], (0, 10, 50, 20), "edit", (1000, 800))
        self.assertIsNone(b.box_text(UIElement(2, "edit", "密码", (0, 10, 50, 20), sensitive=True)))


FAKE_ATSPI = '''
import json, os
from types import SimpleNamespace as NS
class StateType: ACTIVE, SHOWING, VISIBLE, ENABLED, SENSITIVE, MULTI_LINE, CHECKED, INDETERMINATE, SELECTED = range(9)
class CoordType: SCREEN = 0
class RelationType: LABELLED_BY = 1
class Node:
    def __init__(s, d, up=None):
        s.d, s.up, s.kids = d, up, [Node(k, s) for k in d.get("kids", [])]
    get_name = lambda s: s.d.get("name", "")
    get_role_name = lambda s: s.d["role"]
    get_child_count = lambda s: len(s.kids)
    get_child_at_index = lambda s, i: s.kids[i]
    get_parent = lambda s: s.up
    get_process_id = lambda s: s.d.get("pid", 42)
    get_toolkit_name = lambda s: "gtk"
    get_description = lambda s: ""
    get_attributes = lambda s: {"placeholder-text": s.d.get("hint", ""), **s.d.get("attrs", {})}
    get_extents = lambda s, _: NS(**dict(zip(("x", "y", "width", "height"), s.d.get("box", (0, 0, 0, 0)))))
    get_relation_set = lambda s: [NS(get_relation_type=lambda: 1, get_n_targets=lambda: 1, get_target=lambda i: NS(get_name=lambda: s.d["by"]))] if "by" in s.d else []
    def get_state_set(s):
        on = ({0} if s.d.get("active", True) else set()) | {1, 2, 3} | ({6} if s.d.get("on") else set())
        return NS(contains=on.__contains__)
class Text:
    get_character_count = staticmethod(lambda n: len(n.d["text"]))
    get_text = staticmethod(lambda n, a, b: n.d["text"][a:b])
class Selection:
    get_selected_child = staticmethod(lambda n, i: NS(get_name=lambda: n.d.get("pick", "")))
class Component:
    @staticmethod
    def get_accessible_at_point(n, x, y, _):
        return None      # 有的软件不答，得自己找
def get_desktop(_):
    apps = os.environ.get("FAKE_APPS")
    return Node({"role": "desktop", "kids": json.loads(apps) if apps else [{"role": "application", "name": "chrome", "kids": [json.load(open(os.environ["FAKE_TREE"]))]}]})
'''


class LinuxTree(unittest.TestCase):
    TREE = {"role": "frame", "name": "注册", "box": (0, 0, 900, 760), "kids": [{"role": "document web", "box": (0, 60, 900, 700), "kids": [
        {"role": "label", "name": "Username", "box": (100, 100, 72, 18), "kids": [{"role": "static", "name": "Username", "box": (100, 100, 72, 18)}]}, {"role": "entry", "box": (100, 122, 240, 36), "text": "小明"},
        {"role": "static", "name": "Password", "box": (100, 180, 70, 18)}, {"role": "password text", "box": (100, 202, 240, 36), "text": "••"},
        {"role": "entry", "by": "公司 *", "box": (100, 262, 240, 36), "text": ""}, {"role": "spin button", "hint": "年龄", "box": (100, 322, 240, 36), "text": "18"},
        {"role": "grouping", "name": "性别", "box": (90, 380, 400, 40), "kids": [{"role": "radio button", "name": "男", "box": (100, 390, 14, 14), "on": 1}, {"role": "radio button", "name": "女", "box": (170, 390, 14, 14)}]},
        {"role": "static", "name": "学历", "box": (100, 440, 32, 18)}, {"role": "combo box", "name": "本科", "box": (100, 462, 240, 36), "pick": "本科"}, {"role": "push button", "name": "注册", "box": (100, 520, 240, 36)},
        {"role": "static", "name": "Country", "box": (100, 580, 60, 18)}, {"role": "combo box", "attrs": {"tag": "select", "posinset": "2", "setsize": "2"}, "box": (100, 602, 240, 36), "kids": [
            {"role": "menu", "kids": [{"role": "menu item", "name": "China"}, {"role": "menu item", "name": "France"}]}]},
        {"role": "static", "name": "昵称", "box": (100, 650, 32, 18)}, {"role": "entry", "name": "张三", "attrs": {"name-from": "placeholder"}, "box": (100, 672, 240, 36), "text": ""}]}]}

    @unittest.skipIf(sys.platform == "win32", "问话的那个只在 Linux 上用，Windows 的管道等不了")
    def test_scripts_with_a_fake_desktop(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "gi/repository").mkdir(parents=True)
            (Path(d) / "gi/__init__.py").write_text("require_version = lambda *_: None\n")
            (Path(d) / "gi/repository/__init__.py").write_text("")
            (Path(d) / "gi/repository/Atspi.py").write_text(FAKE_ATSPI, encoding="utf-8")
            (Path(d) / "tree.json").write_text(json.dumps(self.TREE), encoding="utf-8")
            b = linux.LinuxBackend(session="x11")
            self.addCleanup(b.close)
            with mock.patch.dict("os.environ", {"PYTHONPATH": d, "FAKE_TREE": d + "/tree.json", "PYTHONIOENCODING": "utf-8"}), mock.patch.object(linux, "IS_LINUX", True), \
                    mock.patch.object(linux, "which", lambda c: sys.executable if c == "python3" else None), mock.patch.object(linux.sys, "platform", "linux"):
                t = b.elements()
                self.assertEqual([(e.role, e.name, e.group) for e in t],
                                 [("edit", "Username", ""), ("edit", "公司", ""), ("edit", "年龄", ""), ("radio", "男", "性别"), ("radio", "女", "性别"), ("combobox", "学历", ""), ("button", "注册", ""), ("combobox", "Country", ""), ("edit", "昵称", "")])
                self.assertEqual([e.hint for e in t if e.hint], ["年龄", "张三"])
                self.assertEqual([(e.name, b.box_text(e)) for e in t.masked], [("Password", None)])
                self.assertEqual([b.box_text(e) for e in t], ["小明", "", "18", "1", "0", "本科", None, "France", ""])
                first = b._ask
                self.assertEqual(b.box_text(next(iter(t))), "小明")
                self.assertIs(b._ask, first)
                first.kill()
                first.wait()
                self.assertEqual(b.box_text(next(iter(t))), "小明")      # 它自己退了：再起一个接着问

    @staticmethod
    def app(pid, title, box="", active=True):
        kids = [{"role": "entry", "name": box, "box": (100, 100, 200, 30), "text": box + "里的字"}] if box else []
        return {"role": "application", "pid": pid, "kids": [{"role": "frame", "name": title, "active": active, "box": (0, 0, 900, 700), "kids": kids}]}

    @unittest.skipIf(sys.platform == "win32", "问话的那个只在 Linux 上用，Windows 的管道等不了")
    def test_front_window_among_several_that_say_they_are_active(self):
        """Xfce 的窗口管理器有个藏在屏幕外的小窗口，一直说自己在最前面，还排头一个。"""
        wm, web, other = self.app(7, ""), self.app(42, "注册", "姓名"), self.app(43, "便签", "便签", False)
        twin = self.app(42, "注册", "后面那个", False)
        cases = [([wm, web], "注册\n42\n", "姓名"), ([web], "注册\n42\n", "姓名"), ([wm, other, web], "便签\n43\n", "便签"),
                 ([wm, twin, web], "注册\n42\n", "姓名"),      # 同一个软件两个同名窗口：挑自称在最前面的
                 ([wm, web], "注册 (2)\n42\n", "姓名"), ([wm, web], "注册\n", "姓名"), ([wm, web], "注册\n2\n", "姓名"),      # 标题刚变了、窗口不写进程号、装在沙盒里进程号不一样
                 ([web, other], "别的\n99\n", "姓名"), ([web, other], "", "姓名")]      # 对不上、问不出来：照自称的
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "gi/repository").mkdir(parents=True)
            (Path(d) / "gi/__init__.py").write_text("require_version = lambda *_: None\n")
            (Path(d) / "gi/repository/__init__.py").write_text("")
            (Path(d) / "gi/repository/Atspi.py").write_text(FAKE_ATSPI, encoding="utf-8")
            run = linux.subprocess.run
            for apps, front, want in cases:
                b = linux.LinuxBackend(session="x11")
                fake = lambda args, **k: mock.Mock(stdout=front.encode()) if args[0] == "xdotool" else run(args, **k)      # noqa: E731
                with self.subTest(front=front, want=want), mock.patch.dict("os.environ", {"PYTHONPATH": d, "FAKE_APPS": json.dumps(apps), "PYTHONIOENCODING": "utf-8"}), \
                        mock.patch.object(linux, "IS_LINUX", True), mock.patch.object(linux.sys, "platform", "linux"), mock.patch.object(linux.subprocess, "run", fake), \
                        mock.patch.object(linux, "which", lambda c: {"python3": sys.executable, "xdotool": "/usr/bin/xdotool"}.get(c)):
                    t = b.elements()
                    self.assertEqual([(e.name, b.box_text(e)) for e in t], [(want, want + "里的字")])
                b._hush_reader()
                b.close()


class Cost(unittest.TestCase):
    @staticmethod
    def big(named):
        f = Form()
        for i in range(400):
            f.t(f"第{i}段话随便写写", 700 + i % 3 * 200, 20 + i // 3 * 24)
        for i in range(120):
            f.e(1400, 20 + i * 24, 80, 20, "button", f"按钮{i}")
        for i in range(30):
            f.t(f"第{i}项", 40, 48 + i * 50).e(140, 40 + i * 50, name=f"第{i}项" if named else "")
        return f

    def test_fast(self):
        for named, most in ((True, 0.002), (False, 0.03)):
            took = []
            for _ in range(5):
                f = self.big(named)
                t = time.perf_counter()
                f.run()
                took.append(time.perf_counter() - t)
            self.assertEqual(f.els[-1].name, "第29项")
            self.assertLess(min(took), most, named)


if __name__ == "__main__":
    unittest.main()
