"""往代码框里写代码：整份换、读回来核对、对着题目自查。编辑器、剪贴板全是假的，不碰这台电脑的键盘和剪贴板，哪个系统上都能跑。"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
from desktop import codebox  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.backends.linux import LinuxClipboard  # noqa: E402
from desktop.backends.winclip import WinClipboard  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, FakePlanner, PlannerError, PlanRequest, build_messages  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ActionCommand, Platform, UIElement  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402

TITLE = "1. 两数之和 - 力扣（LeetCode） - Google Chrome"
EMPTY = "class Solution {\npublic:\n    vector<int> twoSum(vector<int>& nums, int target) {\n        \n    }\n};"
BODY = "unordered_map<int, int> seen;\nfor (int i = 0; i < nums.size(); ++i) {\n    if (seen.count(target - nums[i])) return {seen[target - nums[i]], i};\n    seen[nums[i]] = i;\n}\nreturn {};"
WHOLE = EMPTY.replace("        \n", "".join("        " + x + "\n" for x in BODY.split("\n")))
BETTER = WHOLE.replace("return {};", "return {-1, -1};")
PAGE = "力扣\n题库\n1. 两数之和\n简单\n相关标签\n给定一个整数数组 nums 和一个整数目标值 target，请你在该数组中找出和为目标值的两个整数。\n示例 1：\n输入：nums = [2,7,11,15], target = 9\n提交记录\n评论 (2.1K)\n运行\n提交\n"
OK = 'done "没问题，一定对"\n'      # 自查那一轮：没错，不改


def code(text: str, at: str = "") -> str:
    return f"code {at}{json.dumps(text, ensure_ascii=False)}\n"


class Editor(FakeBackend):
    """像 Monaco 那样的代码框：一个个字打会自动补括号、换行自动缩进；光标不在框里时，全选选中的是整个网页。"""
    BOX = (700, 100, 500, 500)

    def __init__(self, text=EMPTY, inside=True, platform=Platform.MACOS, title=TITLE, proc="Google Chrome", knows=True, mangles=0, elements=()):
        super().__init__(1280, 800, platform=platform, process_name=proc, window_title=title, elements=list(elements))
        self.text, self.at, self.inside, self.knows, self.mangles = text, len(text), inside, knows, mangles
        self.all, self.undo, self.board, self.moves, self.clicks, self.keys = False, [], "他复制的", 0, [], []
        self.kind, self.can_borrow = "code", True
        self.mod = Platform.parse(platform).primary_modifier

    def focus_kind(self):
        return "" if not self.knows else self.kind if self.inside else "page"

    def clipboard(self):
        return Board(self) if self.can_borrow else None

    def put_in(self, s):
        self.undo.append(self.text)
        self.text, self.at = (s, len(s)) if self.all else (self.text[:self.at] + s + self.text[self.at:], self.at + len(s))
        self.all = False

    def _apply(self, cmd, mode):
        if cmd.verb == "click":
            self.clicks.append(cmd.label)
            l, t, w, h = self.BOX
            self.inside, self.all = l <= cmd.x < l + w and t <= cmd.y < t + h, False
        elif cmd.verb == "type":
            self.log.append("type")
            for c in cmd.text if self.inside else "":
                more = {"(": ")", "[": "]", "{": "}"}.get(c, "")
                line = self.text[:self.at].rsplit("\n", 1)[-1]
                self.put_in(c + more + (" " * (len(line) - len(line.lstrip())) if c == "\n" else ""))
                self.at -= len(more)
        elif cmd.verb == "press":
            self.keys.append("+".join(cmd.keys))
            held, key = tuple(cmd.keys[:-1]), cmd.keys[-1]
            if held == (self.mod,) and key == "a":
                self.all = True
            elif held == (self.mod,) and key == "c" and self.all:
                self.board, self.moves = self.text if self.inside else PAGE + self.text, self.moves + 1
            elif held == (self.mod,) and key == "v" and self.inside:
                self.put_in(self.board if self.mangles <= 0 else self.board.replace("    ", "  "))
                self.mangles -= 1
            elif held == (self.mod,) and key == "z" and self.undo:
                self.text, self.all = self.undo.pop(), False
            elif key == "backspace" and self.all and self.inside:
                self.put_in("")
            elif key == "left":
                self.all, self.at = False, 0
        return "ok"


class Board:
    def __init__(self, ed):
        self.ed = ed

    def __enter__(self):
        self.kept = self.ed.board
        return self

    def __exit__(self, *_):
        self.ed.board = self.kept

    def put(self, text):
        self.ed.board, self.ed.moves = text, self.ed.moves + 1

    def mark(self):
        self.was = self.ed.moves

    def got(self, _most):
        return self.ed.board if self.ed.moves != self.was else None


class _Deaf(Board):
    def got(self, _most):
        return None


class _Planner(FakePlanner):
    supports_text_only = False


class Case(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(codebox.CodeBox.__init__, "__defaults__", (None, lambda _s: None))      # 假编辑器不用等
        p.start()
        self.addCleanup(p.stop)

    def runner(self, ed, rounds=8):
        r = DesktopRunner(ed, planner=_Planner([]), mode="drive", input_guard_ms=0, max_rounds=rounds, max_history=24, confirm=lambda *_: True)
        self.addCleanup(r.close)
        return r

    def tell(self, r, said, *answers, retry=""):
        r.retry, r.planner = retry, _Planner(list(answers))
        rep = r.run(said)
        r.retry = ""
        self.assertLessEqual(len(r.planner.requests), len(answers), "多问了模型")
        return rep

    @staticmethod
    def history(r, i):
        return " ".join(r.planner.requests[i].history)


class RealMistakes(Case):
    """真实出过的错：说“写完他”，它往光标处打了一段函数体，没看就说写好了；说“代码写到里面去”，又打了一遍整个类；说“不对”，补了几个括号就说好了。"""

    def test_finish_it_writes_the_whole_thing_once(self):
        ed = Editor()
        r = self.runner(ed)
        rep = self.tell(r, "写完他", f'type {json.dumps(BODY)}\ndone "代码已经写好了"\n', code(WHOLE) + 'done "代码已经写好了"\n', OK)
        self.assertEqual((ed.text, ed.log, rep.done), (WHOLE, [], codebox.CODE_CHECKED))
        self.assertIn(EMPTY, r.planner.requests[0].code)          # 开始想之前，框里的内容已经给它看过
        self.assertIsNot(r.planner.requests[0].vision, False)     # 题目要看着图
        self.assertIn("twosum", self.history(r, 1))
        self.assertEqual((ed.board, ed.all), ("他复制的", False))      # 剪贴板还回去，不留一大片选中的

    def test_put_it_inside_replaces_instead_of_adding(self):
        ed = Editor(EMPTY + BODY)
        rep = self.tell(self.runner(ed), "代码写到里面去", f'type {json.dumps(WHOLE)}\ndone "写进去了"\n', OK)
        self.assertEqual((ed.text, ed.log, rep.done), (WHOLE, [], codebox.CODE_CHECKED))

    def test_wrong_is_answered_by_comparing_not_by_adding_brackets(self):
        ed = Editor()
        r = self.runner(ed)
        self.tell(r, "写完他", code(WHOLE), OK)
        ed.text = WHOLE + "\n" + BODY      # 他看到的跟上次写的不一样
        rep = self.tell(r, "不对", 'type "}  };};"\ndone "代码补全了"\n', code(BETTER), OK, retry="[他在说上次没做对]")
        self.assertEqual((ed.text, ed.log, rep.done), (BETTER, [], codebox.CODE_AGAIN))
        shown = r.planner.requests[0].code
        self.assertIn("你上次写的是这份", shown)
        self.assertEqual(shown.count(BODY.split("\n")[0]), 3)      # 框里两份、上次写的一份

    def test_the_same_code_again_is_not_a_fix(self):
        ed = Editor()
        r = self.runner(ed)
        self.tell(r, "写完他", code(WHOLE), OK)
        rep = self.tell(r, "写错了", code(WHOLE) + 'done "改好了"\n', code(BETTER), OK)
        self.assertIn("一字不差，等于没改", self.history(r, 1))
        self.assertEqual((ed.text, rep.done), (BETTER, codebox.CODE_AGAIN))


class Checked(Case):
    def test_typed_by_hand_it_really_gets_messed_up(self):
        """假编辑器得真的会添乱，上面几条才算数。"""
        ed = Editor("")
        ed.execute(ActionCommand(verb="type", text=WHOLE), "drive")
        self.assertFalse(codebox.same(ed.text, WHOLE))

    def test_every_system_uses_its_own_keys(self):
        for plat, proc in ((Platform.WINDOWS, "chrome.exe"), (Platform.LINUX, "chrome"), (Platform.MACOS, "Google Chrome")):
            ed = Editor(platform=plat, proc=proc)
            rep = self.tell(self.runner(ed), "把这道题写完", code(WHOLE), OK)
            self.assertEqual((ed.text, rep.done), (WHOLE, codebox.CODE_CHECKED), plat)
            self.assertTrue({f"{ed.mod}+a", f"{ed.mod}+c", f"{ed.mod}+v"} <= set(ed.keys), plat)
            self.assertNotIn("enter", ed.keys)

    def test_after_writing_it_goes_through_the_problem_once_more(self):
        ed = Editor()
        r = self.runner(ed)
        rep = self.tell(r, "写完他", code(WHOLE) + 'done "写好了"\n', code(BETTER) + 'done "改好了"\n', OK)
        self.assertEqual((ed.text, rep.done), (BETTER, codebox.CODE_CHECKED))
        self.assertIn("对着题目自查一遍", self.history(r, 1))
        self.assertIn(WHOLE, r.planner.requests[1].code)
        self.assertIsNot(r.planner.requests[1].vision, False)

    def test_checking_ends(self):
        for third in (code(WHOLE), code(WHOLE) + OK):      # 最多自查两轮，还在改也收工
            ed = Editor()
            rep = self.tell(self.runner(ed), "写完他", code(WHOLE), code(BETTER), third)
            self.assertEqual((ed.text, rep.done), (WHOLE, codebox.CODE_CHECKED))
        rep = self.tell(self.runner(Editor()), "写完他", code(WHOLE), code(WHOLE))      # 又给了一模一样的：就是没错
        self.assertEqual(rep.done, codebox.CODE_CHECKED)

    def test_a_check_that_never_came_back_is_not_claimed(self):
        ed = Editor()
        r = self.runner(ed)
        r.planner = _Planner([code(WHOLE)])
        stream = r.planner.stream

        def cut(req):
            if req.round > 1:
                raise PlannerError("网断了")
            return stream(req)
        r.planner.stream = cut
        self.assertEqual((r.run("写完他").done, ed.text), (codebox.CODE_DONE, WHOLE))

    def test_a_problem_it_found_but_did_not_fix_is_told(self):
        rep = self.tell(self.runner(Editor()), "写完他", code(WHOLE), 'done "有重复数字时不对，我没想出来。"\n')
        self.assertIn("不对", rep.done)

    def test_changed_by_the_editor_is_undone_and_tried_again(self):
        ed = Editor(mangles=1)
        rep = self.tell(self.runner(ed), "写完他", code(WHOLE), OK)
        self.assertEqual((ed.text, rep.done), (WHOLE, codebox.CODE_CHECKED))

    def test_never_says_written_when_it_does_not_match(self):
        ed = Editor(mangles=0)
        ed.put_in = lambda s, real=ed.put_in: real(s.replace("seen", "sen") if "seen" in s else s)
        rep = self.tell(self.runner(ed, 5), "写完他", *[code(WHOLE) + 'done "代码写好了"\n', 'done "代码已经写好了"\n'] * 3)
        self.assertEqual((ed.text, ed.board), (EMPTY, "他复制的"))      # 撤回原样
        self.assertIn("没写进去", rep.done)
        self.assertIn("没写进去", fast_chat._report_text(rep, "弄好了。"))

    def test_a_box_that_cannot_be_copied_is_not_claimed(self):
        """有的网页不让复制：读不出来不等于是空的，写了也核对不了，放回去，照实说。"""
        ed = Editor(HisOwnCode.OTHER)
        ed.clipboard = lambda: _Deaf(ed)
        rep = self.tell(self.runner(ed, 2), "写完他", *[code(WHOLE) + 'done "写好了"\n'] * 2)
        self.assertEqual(ed.text, HisOwnCode.OTHER)
        self.assertIn("没核对到", rep.done)

    def test_a_broken_line_is_not_written(self):
        for first in ('code "class Solution {\nint x = 1;\n}"\ndone "写好了"\n', 'code "class Solution {'):
            ed = Editor()
            self.tell(self.runner(ed), "写完他", first, 'done "写好了。"\n', code(WHOLE), OK)
            self.assertEqual((ed.text, ed.log), (WHOLE, []), first)

    def test_what_he_hears_is_not_cut_short(self):
        for say in (codebox.CODE_DONE, codebox.CODE_CHECKED, codebox.CODE_AGAIN):
            rep = types.SimpleNamespace(done=say, results=[types.SimpleNamespace(status="executed", detail="", command=types.SimpleNamespace(is_write=True, verb="code"))],
                                        errors=[], stopped=False, extra={}, route="planner", rounds=2, ok=True, executed=1)
            self.assertEqual(fast_chat._report_text(rep, "弄好了。"), say)

    def test_more_to_do_after_writing_goes_on(self):
        ed = Editor()
        rep = self.tell(self.runner(ed), "写完它，然后点运行", code(WHOLE), 'click 700 950 "运行"\n', 'done "点了运行，在跑了。"\n', 'done "点了运行，在跑了。"\n')
        self.assertEqual((ed.clicks, ed.text), (["运行"], WHOLE))
        self.assertIn("运行", rep.done)


class RightPlace(Case):
    def test_outside_the_box_the_page_is_never_taken_for_code(self):
        for knows in (True, False):      # 看得出光标在哪 / 看不出
            ed = Editor(inside=False, knows=knows)
            r = self.runner(ed)
            rep = self.tell(r, "写完他", code(WHOLE) + 'done "写好了"\n', code(WHOLE, "742 437 "), OK)
            self.assertEqual((ed.text, rep.done), (WHOLE, codebox.CODE_CHECKED))
            self.assertNotIn("提交记录", r.planner.requests[0].code)
            self.assertIn("X Y", self.history(r, 1))

    def test_the_box_in_the_element_table_is_clicked(self):
        ed = Editor(inside=False, elements=[UIElement(1, "edit", "Editor content;Press Alt+F1 for Accessibility Options.", (900, 300, 20, 20))])
        r = self.runner(ed)
        self.tell(r, "写完他", code(WHOLE), OK)
        self.assertIn(EMPTY, r.planner.requests[0].code)
        self.assertEqual(ed.text, WHOLE)

    def test_single_line_boxes_and_test_cases_are_left_alone(self):
        ed = Editor("[2,7,11,15]\n9")
        self.assertIn("没写进去", self.tell(self.runner(ed, 2), "写完他", *[code(WHOLE)] * 2).done)
        self.assertEqual(ed.text, "[2,7,11,15]\n9")
        ed = Editor("https://leetcode.cn")
        ed.kind = "field"
        self.tell(self.runner(ed, 2), "写完他", *[code(WHOLE)] * 2)
        self.assertEqual((ed.text, ed.keys), ("https://leetcode.cn", []))

    def test_in_a_terminal_nothing_is_copied(self):
        """在终端里按 ctrl+c，会把正跑着的程序停掉。看不出光标在哪的编辑器软件里，不自己去试。"""
        ed = Editor(knows=False, platform=Platform.WINDOWS, title="main.py - Visual Studio Code", proc="Code.exe")
        self.tell(self.runner(ed, 2), "把这个函数写完", *[code(WHOLE)] * 2)
        self.assertEqual(ed.keys, [])

    def test_the_search_box_still_gets_typed_into(self):
        ed = Editor(inside=False, knows=False)
        self.tell(self.runner(ed, 2), "搜一下两数之和，把代码写完", 'click 200 50 "搜索"\ntype "两数之和"\n', 'done "搜到了。"\n')
        self.assertEqual(ed.log, ["type"])

    def test_without_a_clipboard_it_says_so(self):
        ed = Editor()
        ed.can_borrow = False
        self.assertIn("自己贴", self.tell(self.runner(ed, 2), "写完他", *[code(WHOLE) + 'done "写好了"\n'] * 2).done)
        self.assertEqual(ed.text, EMPTY)


class HisOwnCode(Case):
    OTHER = "def merge(a, b):\n    out = []\n    while a and b:\n        out.append(min(a, b).pop(0))\n    return out + a + b\n\ndef clean(x):\n    return x.strip()\n"
    SORT = "def quick_sort(a):\n    if len(a) < 2:\n        return a\n    p = a[0]\n    return quick_sort([x for x in a[1:] if x < p]) + [p] + quick_sort([x for x in a[1:] if x >= p])\n"

    def test_unrelated_code_is_not_wiped_without_asking(self):
        ed = Editor(self.OTHER, title="tools.py - Visual Studio Code", proc="Code")
        r = self.runner(ed)
        rep = self.tell(r, "帮我写个快排函数", code(self.SORT), 'done "这里写着 merge，原来的要换掉吗？"\n')
        self.assertEqual((ed.text, rep.done), (self.OTHER, "这里写着 merge，原来的要换掉吗？"))
        r.dialogue = [("帮我写个快排函数", rep.done)]
        self.tell(r, "换掉吧", code(self.SORT), OK)
        self.assertEqual(ed.text, self.SORT)

    def test_a_big_file_does_not_lose_its_other_half(self):
        big = "\n".join(f"def f{i}(x):\n    return x + {i}" for i in range(40))
        self.assertIn("会丢", codebox.loses(big, "def f1(x):\n    return x - 1\n"))
        self.assertEqual(codebox.loses(big, big.replace("+ 1", "- 1")), "")
        self.assertEqual(codebox.loses(EMPTY, "class Solution:\n    def two_sum(self, nums, target):\n        return []"), "")      # 换了门语言，还是同一题

    def test_only_when_he_asked_for_code(self):
        ed = Editor()
        self.tell(self.runner(ed, 2), "往下翻一点看看题目", *[code(WHOLE)] * 2)
        self.assertEqual((ed.text, ed.keys), (EMPTY, []))
        for said, want in (("写完他", 1), ("帮我把这道题做了", 2), ("代码写到里面去", 2), ("这段代码什么意思", 0), ("写封邮件", 0), ("别改代码", 0), ("打开微信", 0), ("怎么写的", 0), ("解决这个问题", 1)):
            self.assertEqual(codebox.wants(said), want, said)

    def test_submit_is_his_to_press(self):
        ed = Editor()
        self.tell(self.runner(ed), "写完它然后跑一下", code(WHOLE) + 'click 700 950 "提交"\n', 'press cmd+enter\n', 'done "写进去了，没提交。"\n', 'done "写进去了，没提交。"\n')
        self.assertEqual((ed.clicks, "cmd+enter" in ed.keys), ([], False))


class TidiedUp(unittest.TestCase):
    """真 Windows 上跑出来的：编辑器贴完自己排版，function( 变成 function (，它当成没写对，又撤回去了。"""

    def test_spaces_the_editor_added_are_fine_except_in_python(self):
        js = "var twoSum = function(nums, target) {\n  if(a){return 1;}\n};"
        self.assertTrue(codebox.landed(js, js.replace("function(", "function (").replace("  if(", "    if (")))
        self.assertFalse(codebox.landed(js, js + "\n}"))
        py = "def f(a):\n    d = {}\n    for x in a:\n        d[x] = 1\n    return d"
        self.assertFalse(codebox.landed(py, py.replace("    return", "        return")))
        self.assertTrue(codebox.landed(py, py + "\n"))


class Told(unittest.TestCase):
    def test_the_model_sees_it_whole_and_has_room_to_answer(self):
        frame = Editor().capture()
        box = codebox.prompt("int x = a >>> 1;\n\tint y;")
        text = str(build_messages(PlanRequest(task="写完他", frame=frame, code=box), vision=False)[1]["content"])
        self.assertIn(box, text)      # 换行、缩进、>>> 都原样
        self.assertIn('code "整份代码"', text)
        p = DeepSeekFlashPlanner(DeepSeekConfig(api_key="x", vision=False))
        self.assertGreaterEqual(p.build_payload(PlanRequest(task="写完他", frame=frame, code=""))["max_tokens"], 4000)
        self.assertEqual(p.build_payload(PlanRequest(task="打开微信", frame=frame))["max_tokens"], 512)

    def test_code_is_read_as_written(self):
        got = LineParser(1001, 1001).parse_all('code 500 300 "n: int = 1\\nprint(\\"a\\\\n\\")\\n\\tpass"\n')[0]
        self.assertEqual((got.verb, got.x, got.y, got.text), ("code", 500, 300, 'n: int = 1\nprint("a\\n")\n\tpass'))
        self.assertEqual(LineParser(1001, 1001).parse_all(got.to_dsl() + "\n")[0].text, got.text)


class Clipboards(unittest.TestCase):
    """各系统借剪贴板：假的系统接口，Mac 用一块私有的，都不碰真剪贴板。"""

    def windows(self):
        mem, st = {}, types.SimpleNamespace(seq=1, items={})

        def alloc(_f, n):
            b = ctypes.create_string_buffer(n)
            mem[ctypes.addressof(b)] = (b, n)
            return ctypes.addressof(b)

        def put(kind, h):
            st.items[kind] = h
            st.seq += 1
            return h

        def after(kind):
            ks = [0, *st.items, 0]
            return ks[ks.index(kind) + 1]

        def empty():
            st.items.clear()
            st.seq += 1
        u = types.SimpleNamespace(OpenClipboard=lambda _h: 1, CloseClipboard=lambda: 1, EmptyClipboard=empty, EnumClipboardFormats=after, GetClipboardData=st.items.get, SetClipboardData=put,
                                  GetClipboardSequenceNumber=lambda: st.seq, RegisterClipboardFormatW=lambda n: 0xC000 + len(n), CreateWindowExW=lambda *_: 7, DestroyWindow=lambda _h: 1)
        k = types.SimpleNamespace(GlobalAlloc=alloc, GlobalLock=lambda h: h, GlobalUnlock=lambda _h: 1, GlobalSize=lambda h: mem[h][1], GlobalFree=lambda _h: None)

        def copy(kinds):
            empty()
            for kind, data in kinds.items():
                h = alloc(0, len(data))
                ctypes.memmove(h, data, len(data))
                put(kind, h)
        return (u, k), copy, lambda: {kind: ctypes.string_at(h, mem[h][1]) for kind, h in st.items.items()}

    def test_windows_gives_everything_back(self):
        dlls, copy, now = self.windows()
        wide = lambda s: s.encode("utf-16-le") + b"\0\0"      # noqa: E731
        his = {8: b"picture", 13: wide("他的"), 15: b"files"}
        copy(his)
        with WinClipboard(dlls) as c:
            c.put("a\nb")
            self.assertEqual(now()[13], wide("a\r\nb"))
            c.mark()
            self.assertIsNone(c.got(0.05))
            copy({13: wide("复制到的\r\n二")})
            self.assertEqual(c.got(0.5), "复制到的\r\n二")
        self.assertEqual(now(), his)
        with WinClipboard(dlls) as c:
            c.put("x")
            copy({13: wide("他新复制的")})
        self.assertEqual(now(), {13: wide("他新复制的")})

    def test_linux_gives_it_back(self):
        for wayland in (False, True):
            st = {"image/png": b"png"}

            def run(args, input=None, st=st, **_kw):
                kind = args[args.index("-t") + 1] if "-t" in args else "text"
                if kind == "TARGETS" or "-l" in args:
                    return subprocess.CompletedProcess(args, 0, "\n".join(st).encode())
                if input is not None:
                    st.clear()
                    st[kind] = input
                return subprocess.CompletedProcess(args, 0 if kind in st else 1, st.get(kind, b""))
            with LinuxClipboard(wayland, run) as c:
                c.put("a")
                c.mark()
                self.assertIsNone(c.got(0.1))
                st["text"] = "复制到的".encode()
                self.assertEqual(c.got(0.5), "复制到的")
            self.assertEqual(st, {"image/png": b"png"})

    @unittest.skipUnless(sys.platform == "darwin", "Mac 剪贴板")
    def test_mac_gives_it_back(self):
        try:
            from AppKit import NSPasteboard
            from desktop.backends import macnative
        except ImportError:
            self.skipTest("没装 pyobjc")
        pb = NSPasteboard.pasteboardWithUniqueName()      # 私有的一块，不是他正在用的那块
        text = "public.utf8-plain-text"

        def copy(s):
            pb.clearContents()
            pb.setString_forType_(s, text)
        copy("他的")
        with macnative.Clipboard(pb) as c:
            c.put("a\nb")
            self.assertEqual(pb.stringForType_(text), "a\nb")
            c.mark()
            self.assertIsNone(c.got(0.05))
            copy("复制到的")
            self.assertEqual(c.got(0.5), "复制到的")
        self.assertEqual(pb.stringForType_(text), "他的")
        with macnative.Clipboard(pb) as c:
            c.put("x")
            copy("他新复制的")
        self.assertEqual(pb.stringForType_(text), "他新复制的")
        pb.releaseGlobally()


if __name__ == "__main__":
    unittest.main()
