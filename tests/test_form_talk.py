"""说着填表：听懂哪一栏写什么、接着上一句改、读回来核对。全是假窗口、假模型，不联网、不碰电脑。

说法在 form_phrases.txt；不该当成填表的在 form_not.txt，外加整份闲聊和平常吩咐的词表。
"""
from __future__ import annotations

import contextlib
import io
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import fast_chat  # noqa: E402
from desktop import forms, formtalk  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import ElementTable, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from tests.offline import NoModel  # noqa: E402

HERE = Path(__file__).parent
SECRET = ("密码", "password", "验证码")


def table(*rows) -> list:
    """一行一个控件：名字，或者 (角色, 名字[, 属于哪一问])。"""
    out = []
    for i, row in enumerate(rows):
        role, name, group = (("edit", row, "") if isinstance(row, str) else (*row, "")[:3])
        hidden = role == "edit" and any(w in name.lower() for w in SECRET)
        out.append(UIElement(i + 1, role, name, (100, 40 + 46 * i, 300, 32), sensitive=hidden, group=group))
    return out


SEX = (("radio", "男", "性别"), ("radio", "女", "性别"))
FORMS = {
    "leet": table("Username", "Password", "Confirm password", "E-mail", ("button", "Sign Up")),
    "contact": table("姓名 *", "邮箱", "手机", "留言", ("button", "提交")),
    "register": table("请输入用户名", "请输入邮箱", "密码", "确认密码", "验证码", ("checkbox", "我已阅读并同意《用户协议》"), ("checkbox", "记住我"), ("button", "注册")),
    "job": table("姓名", *SEX, "出生日期", "手机号码", "电子邮箱", "毕业院校", "专业", ("combobox", "学历"), "应聘职位", "期望薪资", "自我介绍"),
    "address": table("收货人", "手机号码", ("combobox", "省份"), ("combobox", "城市"), "详细地址", "邮政编码", "备注（选填）"),
    "english": table("First name", "Last name", "Email address", "Phone number", "Company", "Job title", ("combobox", "Country"), "Message",
                     ("checkbox", "I agree to the Terms of Service"), ("checkbox", "Subscribe to newsletter"), ("button", "Send")),
    "survey": table("您的年龄", *SEX, ("checkbox", "篮球", "爱好"), ("checkbox", "音乐", "爱好"), ("checkbox", "阅读", "爱好"), "所在城市", "对我们的建议"),
    "twins": table("手机", "备用手机", "工作邮箱", "个人邮箱", "紧急联系人", "紧急联系人电话"),
    "nameless": table("", "", ""),
    "login": table("手机号/邮箱", "密码", ("button", "登录")),
    "resume": table("Full name", "Website", "Years of experience", "Cover letter", ("button", "Submit")),
    "clinic": table("患者姓名", "年龄", "联系电话", "就诊科室", "就诊日期", ("radio", "有", "有无药物过敏史"), ("radio", "无", "有无药物过敏史"), ("radio", "已婚", "婚姻状况"), ("radio", "未婚", "婚姻状况"),
                    ("radio", "是", "是否需要发票"), ("radio", "否", "是否需要发票"), "发票抬头", "纳税人识别号", ("button", "保存")),
    "trip": table("Full name *", "Passport number", "Nationality", "Destination", "Departure date", "Return date", "Emergency contact", "Relationship", "Budget",
                  ("radio", "Yes", "Do you have any allergies?"), ("radio", "No", "Do you have any allergies?"), ("checkbox", "Subscribe to newsletter"), "Special requests"),
    "dorm": table("姓名", "邮箱", "网址", "出生日期", "手机", "邮政编码", "工龄", ("radio", "是", "是否住宿"), ("radio", "否", "是否住宿"), ("checkbox", "设为默认地址"), ("button", "提交报名")),
    "meeting": table("会议主题", "联系人", "参会人数", "预约日期", "备注"),
}


def raw_name(box: formtalk.Box, boxes) -> str:
    if box.type == "radio":
        return box.el.group
    return box.el.name.rstrip(" *").replace("请输入", "") or str([b.el for b in boxes].index(box.el) + 1)


def heard(form: str, said: str, memo=None, now: float = 0.0) -> dict:
    boxes = formtalk.boxes_of(ElementTable(FORMS[form]))
    talk = formtalk.understand(said, boxes, memo, now)
    if talk is None:
        return {}
    word = {"hand": "人", "tick": "√", "untick": "×", "clear": "空"}
    return {raw_name(st.box, boxes): st.value if st.how in ("write", "pick", "add") or st.box.type == "radio" else word[st.how] for st in talk.steps} | ({"?": talk.ask or talk.puzzle} if talk.ask or talk.puzzle else {})


def rows(name: str) -> list:
    return [ln.split("|") for ln in (HERE / name).read_text("utf-8").splitlines() if ln and ln[0] != "#"]


class HearTests(unittest.TestCase):
    def test_every_phrase(self):
        wrong, all_ = [], rows("form_phrases.txt")
        self.assertGreater(len(all_), 60)
        for form, said, want in all_:
            want = dict(x.split("=", 1) for x in want.split(";"))
            got = heard(form, said)
            if got != want:
                wrong.append(f"{form}：{said} → 该是 {want}，得到 {got}")
            if not formtalk.sounds(said):
                wrong.append(f"{form}：{said} → 光听字没认出来")
        self.assertEqual(wrong, [], "\n".join(wrong))

    def test_not_a_form(self):
        """眼前就开着表，这些话也不该动它。整份闲聊词表一句都不许。"""
        lines = [ln for ln in (HERE / "form_not.txt").read_text("utf-8").splitlines() if ln and ln[0] != "#"]
        self.assertGreater(len(lines), 40)
        lines += [ln.split("|", 1)[1] for ln in (ROOT / "attention_data" / "chatter.txt").read_text("utf-8").splitlines() if "|" in ln and ln[0] != "#"]
        boxes = {f: formtalk.boxes_of(ElementTable(t)) for f, t in FORMS.items()}
        wrong = [f"{f}：{s}" for s in lines for f, b in boxes.items() if formtalk.understand(s, b) is not None]
        self.assertEqual(wrong, [], "\n".join(wrong))

    def test_plain_orders_leave_even_while_asked(self):
        """刚问完“邮箱填什么？”，他说别的事，照办别的事。"""
        boxes = formtalk.boxes_of(ElementTable(FORMS["contact"]))
        real = [b for b in boxes if b.type == "text"]
        for asked in real[:3]:
            memo = formtalk.Memo(("", "", 0), 0.0, boxes, real[0], asked, {real[0].key: "夕阳"})
            for s in ("打开微信", "声音大一点", "往下翻", "今天几号", "帮我看看邮箱有没有新邮件", "谁把我的杯子拿走了", "电话响了你接一下", "搜一下夕阳是什么意思", "这一页写得不错", "再来一个新标签页"):
                self.assertIsNone(formtalk.understand(s, boxes, memo, 1.0, fast_chat.FastVoiceBrain._an_order), f"{asked.say}：{s}")


def answer(form: str, asked: str, said: str):
    """刚问完 asked 那一栏，他说了这句。→ (写了什么, 要不要先问一句)"""
    boxes = formtalk.boxes_of(ElementTable(FORMS[form]))
    box = next(b for b in boxes if asked in (b.el.name.rstrip(" *"), b.el.group))
    talk = formtalk.understand(said, boxes, formtalk.Memo(("", "", 0), 0.0, boxes, boxes[0], box, {boxes[0].key: "李雷"} if box is not boxes[0] else {}), 1.0, fast_chat.FastVoiceBrain._an_order)
    return ({}, False) if talk is None else ({raw_name(st.box, boxes): st.value if st.box.type in ("text", "radio") else st.how for st in talk.steps}, talk.doubt)


class AnswerTests(unittest.TestCase):
    """问完一栏，他回的话未必就是这一栏的答案。"""

    def test_every_answer(self):
        """form_answers.txt：二十来种表，问着哪一栏、他说了什么、该写到哪儿。"""
        wrong, boxes, n = [], [], 0
        for ln in (HERE / "form_answers.txt").read_text("utf-8").splitlines():
            if not ln or ln[0] == "#":
                continue
            if ln[0] == "=":
                rows_ = []
                for it in (x.strip() for x in ln[1:].split(";")):
                    kind, name = (it[0], it[2:]) if it[1:2] == " " and it[0] in "oxvb" else ("", it)
                    if kind == "o":
                        name, opts = name.rsplit(":", 1)
                        rows_ += [("radio", o, name) for o in opts.split("/")]
                    else:
                        rows_.append((dict(x="checkbox", v="combobox", b="button")[kind], name) if kind else name)
                boxes = formtalk.boxes_of(ElementTable(table(*rows_)))
                continue
            ask, said, want = ln.split("|")
            n += 1
            box = next(b for b in boxes if ask in (b.el.name, b.el.group)) if ask != "-" else None
            memo = formtalk.Memo(("", "", 0), 0.0, boxes, boxes[0], box, {}) if box is not None else None
            talk = formtalk.understand(said, boxes, memo, 1.0, fast_chat.FastVoiceBrain._an_order)
            if talk is None or not (talk.steps or talk.ask or talk.puzzle or talk.doubt or talk.skip):
                got = "-"
            elif talk.skip:
                got = "跳"
            elif talk.doubt or not talk.steps:
                got = "问"
            else:
                got = ";".join(sorted(f"{st.box.el.group if st.box.type == 'radio' else st.box.el.name}={dict(tick='√', untick='×', hand='人', clear='空').get(st.how, st.value) if st.box.type != 'radio' else st.value}" for st in talk.steps))
            if got != (want if "=" not in want else ";".join(sorted(want.split(";")))):
                wrong.append(f"[{ask}] {said} → 该是 {want}，得到 {got} {talk.ask or talk.puzzle if talk else ''}")
            elif box is None and not formtalk.sounds(said):
                wrong.append(f"{said} → 光听字没认出来")
        self.assertGreater(n, 180)
        self.assertEqual(wrong, [], f"{len(wrong)}/{n}\n" + "\n".join(wrong))

    def test_wrong_shape_is_never_written(self):
        """邮箱、网址、日期、电话、邮编：样子不对就绝不往里写。整份闲聊和吩咐都拿来试。"""
        said = ["工作年限五年", "部门写市场部", "李雷", "杭州白泽科技有限公司", "我想想", "三楼的那个", "下面进入实操环节", "本科毕业"]
        said += [ln.split("|", 1)[1] for ln in (ROOT / "attention_data" / "chatter.txt").read_text("utf-8").splitlines() if "|" in ln and ln[0] != "#"][::4]
        good = {"邮箱": r"[^@\s]+@[^@\s]+\.\w+", "网址": r"\S+\.\w{2,}\S*", "出生日期": r"\d{4}-\d\d-\d\d", "手机": r"\+?\d{5,}", "邮政编码": r"\d{4,6}"}
        wrong = [f"{ask}：{s} → {got[0][ask]}" for ask, pat in good.items() for s in said
                 if (got := answer("dorm", ask, s))[0].get(ask, "clear") != "clear" and not re.fullmatch(pat, got[0][ask])]
        self.assertEqual(wrong, [])

    def test_a_label_and_a_value_is_not_a_bare_answer(self):
        self.assertEqual(answer("resume", "Website", "工作年限五年"), ({"Years of experience": "5"}, False))
        self.assertEqual(answer("dorm", "网址", "部门写市场部"), ({}, False))
        self.assertEqual(answer("dorm", "网址", "工位写三楼东区")[1], True)

    def test_names_have_a_shape_too(self):
        for ask, said, sure in (("姓名", "李雷", True), ("姓名", "欧阳娜娜", True), ("姓名", "下面进入实操环节", False), ("姓名", "这一列求个和", False)):
            got, doubt = answer("dorm", ask, said)
            self.assertEqual(got.get(ask) == said and not doubt, sure, f"{said} {got} {doubt}")

    def test_yes_and_no(self):
        for said, want in (("不住宿", "否"), ("不需要住宿", "否"), ("住宿", "是"), ("要住宿", "是"), ("不用", "否"), ("需要", "是"), ("是的", "是"), ("否", "否")):
            self.assertEqual(answer("dorm", "是否住宿", said)[0], {"是否住宿": want}, said)
        self.assertEqual(answer("clinic", "发票抬头", "不需要发票")[0], {"是否需要发票": "否"})
        self.assertEqual(answer("trip", "Emergency contact", "没有过敏")[0], {"Do you have any allergies?": "No"})
        self.assertEqual(answer("dorm", "手机", "设为默认地址")[0], {"设为默认地址": "tick"})

    def test_a_parents_number_never_lands_on_his(self):
        """家长那栏还在下面没露出来：不能写到他自己的手机里。"""
        boxes = formtalk.boxes_of(ElementTable(table("姓名", "手机号码")))
        talk = formtalk.understand("姓名王芳，手机13911112222，家长姓名王建国，家长电话13833334444", boxes)
        self.assertEqual([st.value for st in talk.steps], ["王芳", "13911112222"])
        self.assertEqual(talk.missing, ["家长姓名", "家长电话"])

    def test_asks_in_chinese_and_whole_words(self):
        boxes = formtalk.boxes_of(ElementTable(FORMS["resume"]))
        self.assertEqual([formtalk.ask_for(b) for b in boxes][1:3], ["网址填什么？", "工作年限填什么？"])
        self.assertEqual(formtalk._short("Preferred programming environment"), "Preferred programming")

    def test_labels_that_sound_the_same(self):
        boxes = formtalk.boxes_of(ElementTable(table("姓名", ("combobox", "省份"))))
        sound = dict(zip("身份省城", ("shen", "fen", "sheng", "cheng")))
        with mock.patch("desktop.phonetic.table", lambda: sound):
            self.assertEqual([(st.box.name, st.value) for st in formtalk.understand("身份选浙江", boxes).steps], [("省份", "浙江")])

    def test_dialog_over_a_dimmed_page(self):
        """对话框盖着一张表：只填亮着的那一层。没有暗下去就都留着。"""
        els = [UIElement(1, "edit", "姓名", (300, 200, 300, 40)), UIElement(2, "edit", "公司", (300, 300, 300, 40)), UIElement(3, "edit", "联系人", (400, 220, 300, 40)), UIElement(4, "edit", "电话", (400, 280, 300, 40))]
        page = np.full((900, 1200, 3), 255, np.uint8)
        self.assertEqual(formtalk.on_top(els, page), els)
        page[:] = 140
        page[150:360, 380:720] = 255
        self.assertEqual([e.name for e in formtalk.on_top(els, page)], ["联系人", "电话"])


class Page(FakeBackend):
    """会记住每个框里写着什么的假网页。"""

    def __init__(self, rows_, **kw):
        kw.setdefault("window_title", "Sign Up - LeetCode")
        super().__init__(platform="windows", elements=rows_, **kw)
        self.val, self.focus, self.all, self.drop, self.blind = {}, None, False, 0, False

    def key(self, el):
        return el.name, el.group

    def text(self, name):
        return next((v for (n, _), v in self.val.items() if n == name), "")

    def box_text(self, el):
        if self.blind or el.sensitive:
            return None
        return self.val.get(self.key(el), "0" if el.role in ("radio", "checkbox") else "")

    def _apply(self, c, m):
        out = super()._apply(c, m)
        if c.verb == "click":
            el = self.focus = next((e for e in self._elements if e.contains(c.x, c.y)), None)
            self.all = False
            if el is not None and el.role in ("radio", "checkbox"):
                for e in self._elements:
                    if el.role == e.role == "radio" and e.group == el.group:
                        self.val[self.key(e)] = "0"
                self.val[self.key(el)] = "0" if el.role == "checkbox" and self.val.get(self.key(el)) == "1" else "1"
        k = self.key(self.focus) if self.focus is not None else None
        if c.verb == "press" and c.keys == ("ctrl", "a"):
            self.all = True
        elif c.verb == "press" and c.keys == ("backspace",) and k:
            self.val[k], self.all = "" if self.all else self.val.get(k, "")[:-1], False
        elif c.verb == "type" and k:
            if self.drop:
                self.drop -= 1
            else:
                self.val[k], self.all = ("" if self.all else self.val.get(k, "")) + c.text, False
        return out


class PageCase(unittest.TestCase):
    def open(self, rows_, answer=None, **kw):
        self.page = Page(rows_, **kw)
        self.planner = FakePlanner(['done "看着屏幕办的"\n'] * 20)
        self.runner = DesktopRunner(self.page, planner=self.planner, mode="drive", input_guard_ms=0, max_rounds=1, confirm=lambda *_: True)
        self.addCleanup(self.runner.close)
        c = fast_chat.FastChatConfig(base_url="http://127.0.0.1:9/v1", api_key="k", model="m")
        c.desktop_mode = "drive"
        self.brain = fast_chat.FastVoiceBrain(c, transport=NoModel(), desktop_runner=self.runner, control_fn=lambda a, v: {})
        self.brain._talk = lambda *a, **k: dict(reply="聊天", instant=False)
        self.asked = []

        def ask(messages):
            self.asked.append(messages)
            return answer or ""
        self.brain._ask_form = ask
        return self.page

    def say(self, text) -> str:
        self.mark = len(self.page.log)
        self.out = io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out):
            return self.brain.handle_turn(text, say_fn=lambda *a, **k: {}).get("reply")

    def did(self) -> str:
        return "\n".join(self.page.log[self.mark:])


class TalkTests(PageCase):
    def test_what_really_happened(self):
        """作者那天的原话：填名字、重写（听成“从写”）、一个字母一个字母念、说没听准。一次大模型都不用。"""
        page = self.open(FORMS["leet"])
        self.assertEqual(self.say("帮我填写一下这个表单名字叫夕阳。"), "名字写好了：夕阳。邮箱填什么？")
        self.assertEqual(page.text("Username"), "夕阳")
        self.assertEqual(self.say("从写"), "好，名字写什么？")
        self.assertEqual(page.text("Username"), "")
        self.assertEqual(self.say("X I N."), "名字写好了：XIN。邮箱填什么？")
        self.assertEqual(self.say("雷克也没听准"), "那名字写什么？")
        self.assertEqual(self.say("李雷"), "名字改成李雷了。邮箱填什么？")
        self.assertEqual(self.say("不对，是李磊"), "名字改成李磊了。邮箱填什么？")
        self.assertIn("abc@qq.com", self.say("abc 艾特 qq 点 com"))
        self.assertEqual((page.text("Username"), page.text("E-mail")), ("李磊", "abc@qq.com"))
        self.assertEqual((self.planner.requests, self.asked), ([], []))

    def test_spelling_right_after_corrects_it(self):
        page = self.open(FORMS["leet"])
        self.say("名字叫新")
        self.say("X I N")
        self.assertEqual((page.text("Username"), page.text("E-mail")), ("XIN", ""))

    def test_answers_go_one_by_one(self):
        page = self.open(FORMS["contact"])
        self.assertTrue(self.say("姓名张三").endswith("邮箱填什么？"))
        self.assertTrue(self.say("zhangsan 艾特 163 点 com").endswith("手机填什么？"))
        self.assertTrue(self.say("幺三八 零零一三 八零零零").endswith("留言填什么？"))
        self.say("想问一下报价，方便的时候回我")
        self.assertEqual([page.text(n) for n in ("姓名 *", "邮箱", "手机", "留言")], ["张三", "zhangsan@163.com", "13800138000", "想问一下报价，方便的时候回我"])
        self.assertNotIn("click 250 240", "\n".join(page.log))      # 没说提交，按钮没碰
        self.assertEqual(self.planner.requests, [])

    def test_skip_back_and_stop(self):
        page = self.open(FORMS["contact"])
        self.say("姓名张三")
        self.assertTrue(self.say("跳过").endswith("手机填什么？"))
        self.assertIn("改成李四", self.say("把名字改成李四"))
        self.assertEqual(self.say("就这样"), "好，先填到这。")
        self.assertIsNone(self.runner.form_memo())
        self.assertEqual((page.text("姓名 *"), page.text("邮箱")), ("李四", ""))

    def test_other_orders_go_their_own_way(self):
        page = self.open(FORMS["leet"])
        self.say("名字叫夕阳")
        self.assertEqual(self.say("打开微信"), "微信打开了。")
        self.assertEqual(page.text("E-mail"), "")

    def test_another_window_or_later_forgets(self):
        self.open(FORMS["leet"])
        self.say("名字叫夕阳")
        self.assertFalse(self.runner.form_wants("打开设置"))
        self.assertTrue(self.runner.form_wants("重写"))
        self.runner._form.at -= 3600
        self.assertFalse(self.runner.form_wants("重写"))
        self.runner._form.at += 3600
        self.page.window_title = "别的网页"
        with mock.patch.object(self.page, "front_hwnd", return_value=99):
            self.assertIsNone(self.runner.form_memo())

    def test_which_character(self):
        """“西是东西的西”：只换掉读音一样的那个字。"""
        from desktop import phonetic
        page = self.open(FORMS["leet"])
        with mock.patch.object(phonetic, "_table", {"夕": "xi", "西": "xi", "阳": "yang", "东": "dong"}):
            self.say("名字叫夕阳")
            self.say("不对，东西的西")
        self.assertEqual(page.text("Username"), "西阳")

    def test_choices(self):
        page = self.open(FORMS["job"])
        self.say("姓名李雷，性别男，生日是1998年3月5号")
        self.assertEqual((page.val[("男", "性别")], page.text("出生日期")), ("1", "1998-03-05"))
        self.say("性别选女")
        self.assertEqual((page.val[("男", "性别")], page.val[("女", "性别")]), ("0", "1"))

    def test_drop_down(self):
        """点开以后，选项才冒出来：找到那一项点它；没有就照实说。"""
        page = self.open(FORMS["address"])
        real = page._apply

        def pop(c, m):
            was = page.focus
            out = real(c, m)
            el = page.focus
            if c.verb in ("click", "pick") and el is not None and el.role == "combobox":
                page._elements += [UIElement(90 + i, "listitem", n, (500, 400 + 40 * i, 100, 30), group=el.name) for i, n in enumerate(("北京", "上海"))]
            elif c.verb == "click" and el is not None and el.role == "listitem":
                page.val[(el.group, "")] = el.name
                page._elements[:] = [e for e in page._elements if e.role != "listitem"]
            return out
        page._apply = pop
        self.say("省份选北京")
        self.assertEqual(page.text("省份"), "北京")
        self.assertIn("没选成", self.say("城市选火星"))
        self.assertEqual(page.text("城市"), "")

    def test_which_of_two(self):
        page = self.open(FORMS["twins"])
        self.assertIn("是工作邮箱，还是个人邮箱？", self.say("邮箱填 a@b.com"))
        self.say("个人的")
        self.assertEqual((page.text("工作邮箱"), page.text("个人邮箱")), ("", "a@b.com"))
        self.say("备用的填13900139000")
        self.assertEqual(page.text("备用手机"), "13900139000")

    def test_start_over_with_the_new_one(self):
        page = self.open(FORMS["leet"])
        self.say("名字叫夕阳")
        self.say("重新填，叫李雷")
        self.assertEqual(page.text("Username"), "李雷")

    def test_card_and_id_number(self):
        page = self.open(table("姓名", "身份证号", "银行卡号", "CVV"))
        reply = self.say("姓名张三，身份证号是110101199003071234")
        self.assertEqual(page.text("身份证号"), "110101199003071234")
        self.assertNotIn("1101", reply)
        self.say("安全码 731")
        self.assertNotIn("731", str(page.log) + str(self.planner.requests))
        self.assertEqual(page.focus.name, "CVV")

    def test_tick_only_when_needed(self):
        page = self.open(FORMS["register"])
        box = ("我已阅读并同意《用户协议》", "")
        self.say("勾上同意")
        self.assertEqual(page.val[box], "1")
        self.say("勾上同意")                      # 已经勾着，再点就没了
        self.assertEqual(page.val[box], "1")
        page.val[("记住我", "")] = "1"
        self.say("把记住我的勾去掉")
        self.assertEqual(page.val[("记住我", "")], "0")

    def test_password_is_his(self):
        """密码不写、不念、不留底、不发给模型；光标放过去。"""
        page = self.open(FORMS["leet"], answer="{}")
        reply = self.say("名字叫夕阳，密码是 hunter2abc")
        seen = "\n".join(map(str, (reply, page.log, self.out.getvalue(), self.brain._full, self.brain._hearing, self.brain._last_report.text, self.asked, self.planner.requests, getattr(self.brain, "history", ""))))
        self.assertNotIn("hunter2", seen)
        self.assertIn("密码你自己打", reply)
        self.assertEqual(page.focus.name, "Password")

    def test_sends_only_when_told(self):
        page = self.open(FORMS["contact"])
        self.say("姓名张三，邮箱 a@b.com，电话 13800138000")
        self.assertNotIn("提交", page.focus.name)
        reply = self.say("留言写谢谢，然后提交")
        self.assertEqual((page.text("留言"), page.focus.name), ("谢谢", "提交"))
        self.assertIn("点了「提交」", reply)

    def press(self, rows_, after=None, **kw):
        """按了按钮以后，页面变成 after(page)。"""
        page = self.open(rows_, **kw)
        real, self.sent = page._apply, 0

        def apply(c, m):
            out = real(c, m)
            if c.verb == "click" and page.focus is not None and page.focus.role == "button":
                self.sent += 1
                if after:
                    page._pixels = 255 - page._pixels
                    after(page)
            return out
        page._apply = apply
        return page

    def test_submit_says_what_happened(self):
        self.press(FORMS["contact"])
        self.say("姓名张三")
        self.assertEqual(self.say("提交"), "点了「提交」，页面没什么变化。")
        self.assertEqual((self.sent, self.planner.requests), (1, []))

    def test_submit_without_having_filled_anything(self):
        self.press(FORMS["contact"])
        self.assertIn("点了「提交」", self.say("提交"))
        self.press(FORMS["leet"][:1] + FORMS["leet"][3:])
        self.assertIn("点了「Sign Up」", self.say("注册"))

    def test_submit_error_goes_back_to_that_box(self):
        page = self.press(FORMS["contact"], after=lambda p: None)
        self.say("姓名张三，手机 13800138000")
        with mock.patch.object(self.runner, "_form_news", lambda *a: ["请输入正确的手机号"]):
            self.assertEqual(self.say("提交"), "点了「提交」，页面说「请输入正确的手机号」。手机填什么？")
        self.say("13900139000")
        self.assertEqual(page.text("手机"), "13900139000")

    def test_next_page(self):
        def turn(p):
            p._elements[:] = table("学校", "年级", ("button", "提交"))
        page = self.press(table("姓名", "手机号", ("button", "下一步")), after=turn)
        self.say("我叫赵敏，手机是13700001111")
        self.assertEqual(self.say("下一步"), "点了「下一步」，换到下一页了。学校填什么？")
        self.say("杭州二中")
        self.assertEqual(page.text("学校"), "杭州二中")

    def test_never_presses_an_order_he_did_not_name(self):
        """按钮写着“提交订单”，他只说“提交”：那是花钱的事，不走快路。"""
        self.press(table("收货人", "手机号码", ("button", "提交订单并付款")))
        self.say("收货人张三")
        self.say("提交")
        self.assertEqual(self.sent, 0)

    def test_blank_password_is_mentioned_once(self):
        page = self.press(FORMS["leet"])
        page._pixels[:] = 255
        self.say("名字叫夕阳")
        self.assertIn("密码还空着", self.say("注册"))
        self.assertEqual((self.sent, page.focus.name), (0, "Password"))
        self.assertIn("点了「Sign Up」", self.say("注册"))
        self.assertEqual(self.sent, 1)

    def test_asks_when_in_doubt(self):
        """问公司，他说了句不像公司的话：先对一句，说对才写。"""
        page = self.open(table("姓名", "公司", "职位"))
        self.say("姓名张三")
        reply = self.say("下面进入实操环节")
        self.assertEqual((page.text("公司"), len(self.asked)), ("", 1))
        self.assertIn("填在公司这一栏吗？", reply)
        self.say("不是")
        self.assertEqual(page.text("公司"), "")
        self.say("下面进入实操环节")
        self.say("对")
        self.assertEqual(page.text("公司"), "下面进入实操环节")

    def test_long_form_scrolls_for_the_rest(self):
        """一句话说完一整张，下面几栏还没露出来：自己往下滚着填完，不用他再说。"""
        page = self.open(table("姓名", "手机", "学校"))
        page.front_box = lambda: (0, 0, page.width, page.height)
        real = page._apply

        def apply(c, m):
            out = real(c, m)
            if c.verb == "scroll" and c.direction == "down":
                page._elements[:] = table("学校", "专业", "家庭住址", ("button", "提交"))
            return out
        page._apply = apply
        self.say("姓名王芳，手机13911112222，学校济南一中，专业计算机，家庭住址济南市历下区文化东路88号")
        self.assertEqual([page.text(n) for n in ("姓名", "手机", "学校", "专业", "家庭住址")], ["王芳", "13911112222", "济南一中", "计算机", "济南市历下区文化东路88号"])
        self.assertEqual(self.planner.requests, [])

    def test_reads_back_and_tries_again(self):
        page = self.open(FORMS["leet"])
        page.drop = 1
        self.assertIn("写好了：夕阳", self.say("名字叫夕阳"))
        self.assertEqual(page.text("Username"), "夕阳")
        page.drop = 9
        self.assertIn("没写进去", self.say("邮箱是 a@b.com"))

    def test_trusts_when_it_cannot_read(self):
        page = self.open(FORMS["leet"])
        page.blind = True
        self.assertIn("写好了：夕阳", self.say("名字叫夕阳"))
        self.assertEqual(self.did().count("type"), 1)

    def test_empty_box_is_not_cleared(self):
        page = self.open(FORMS["leet"])
        self.say("名字叫夕阳")
        self.assertNotIn("ctrl+a", self.did())
        page.val[("E-mail", "")] = "old@b.com"
        self.say("邮箱是 new@b.com")
        self.assertIn("ctrl+a", self.did())
        self.assertEqual(page.text("E-mail"), "new@b.com")

    def test_page_moves_under_us(self):
        """写完一栏，页面冒出一行提示把后面的往下推：每一栏都写在它现在的地方。"""
        page = self.open(FORMS["contact"])
        real = page._apply

        def push(c, m):
            out = real(c, m)
            if c.verb == "type" and c.text == "张三":
                for i, e in enumerate(page._elements):
                    if e.bounds[1] > 60:
                        x, y, w, h = e.bounds
                        page._elements[i] = fast_chat.replace(e, bounds=(x, y + 46, w, h))
            return out
        page._apply = push
        self.say("姓名张三，邮箱 a@b.com，电话 13800138000")
        self.assertEqual([page.text(n) for n in ("姓名 *", "邮箱", "手机", "留言")], ["张三", "a@b.com", "13800138000", ""])

    def test_stop_halfway(self):
        """填到一半喊停：后面的不再写，也不多话。"""
        page = self.open(FORMS["contact"])
        real = page._apply

        def halt(c, m):
            out = real(c, m)
            if c.verb == "type":
                self.runner.cancel.set()
            return out
        page._apply = halt
        self.assertFalse(self.say("姓名张三，邮箱 a@b.com，电话 13800138000"))
        self.assertEqual([page.text(n) for n in ("姓名 *", "邮箱", "手机")], ["张三", "", ""])

    def test_small_question_when_unsure(self):
        page = self.open(FORMS["job"], answer='{"11": "前端组长"}')
        self.say("帮我填一下这个表，姓名李雷，我想干的活是前端组长")
        self.assertEqual((page.text("姓名"), len(self.asked)), ("李雷", 1))
        sent = str(self.asked[0])
        self.assertNotIn("image", sent)
        self.assertIn("应聘职位", sent)
        self.assertLess(len(sent), 1500)
        self.assertEqual(self.planner.requests, [])

    def test_small_question_fails(self):
        page = self.open(FORMS["leet"])
        reply = self.say("帮我填一下这个表单，名字叫夕阳，外号大锤子")
        self.assertEqual(page.text("Username"), "夕阳")
        self.assertIn("没听准", reply)

    def test_small_question_never_hangs(self):
        """问模型那一小句：答得上就用，慢了、断了、没配钥匙都回空，不拖着他。"""
        self.open(FORMS["leet"])
        ask = lambda: type(self.brain)._ask_form(self.brain, [{"role": "user", "content": "x"}])      # noqa: E731
        sent = []

        def quick(payload, stop=None, kind="chat"):
            sent.append(payload)
            yield '{"1":'
            yield '"夕阳"}'

        def slow(payload, stop=None, kind="chat"):
            stop.wait(5)
            yield "{}"

        def broken(payload, stop=None, kind="chat"):
            raise OSError("断网")
            yield ""
        self.brain._model = quick
        self.assertEqual(ask(), '{"1":"夕阳"}')
        self.assertLessEqual(sent[0]["max_tokens"], 256)
        self.brain._model = broken
        self.assertEqual(ask(), "")
        self.brain._model = slow
        t = time.monotonic()
        with mock.patch.object(fast_chat, "FORM_WAIT_S", 0.2):
            self.assertEqual(ask(), "")
        self.assertLess(time.monotonic() - t, 1.5)
        self.brain.config.api_key = ""
        self.assertEqual(ask(), "")

    def test_answers_that_were_never_said(self):
        boxes = formtalk.boxes_of(ElementTable(FORMS["leet"]))
        talk = formtalk.read_answer('{"1":"王小明","2":"abc","4":"a@b.com"}', "填一下邮箱 a艾特b点com", boxes)
        self.assertEqual([(s.how, s.box.name) for s in talk.steps], [("hand", "Password"), ("write", "E-mail")])
        self.assertIsNone(formtalk.read_answer("我不知道", "随便", boxes))

    def test_no_head_start_for_the_big_model(self):
        self.open(FORMS["leet"])
        self.assertFalse(self.brain.foresee("名字叫夕阳"))

    def test_papers_and_chats_are_not_forms(self):
        for proc, title in (("winword.exe", "报告.docx - Word"), ("wps.exe", "报告"), ("notepad.exe", "无标题")):
            self.assertFalse(formtalk.fillable(proc, title), proc)
        self.assertTrue(formtalk.fillable("chrome.exe", "Sign Up - LeetCode"))


class CostTests(unittest.TestCase):
    def test_long_page(self):
        """两百个框的长表，听懂一句也就几毫秒；跟填表无关的话几乎不花时间。放宽到慢机器也能过。"""
        rows_ = table(*[f"第{i}项内容" for i in range(196)], "姓名", "邮箱", "手机号码", "详细地址")
        formtalk.warm("名字叫夕阳")
        t = time.perf_counter()
        for _ in range(5):
            boxes = formtalk.boxes_of(ElementTable(rows_))
            talk = formtalk.understand("姓名李雷，手机13800138000，邮箱是 abc 艾特 qq 点 com", boxes)
        self.assertEqual(len(talk.steps), 3)
        self.assertLess((time.perf_counter() - t) / 5, 0.15)
        t = time.perf_counter()
        for _ in range(200):
            formtalk.sounds("帮我把声音调小一点然后打开微信")
        self.assertLess((time.perf_counter() - t) / 200, 0.002)


if __name__ == "__main__":
    unittest.main()
