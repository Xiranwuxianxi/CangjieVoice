"""听错字、上下文、半句话、异常输出格式：让“说错几个字也能懂”。纯离线。"""
from __future__ import annotations

import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat  # noqa: E402
import server  # noqa: E402
from desktop import phonetic  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner, PlanRequest, _downscale, build_messages  # noqa: E402
from desktop.dsl import LineParser  # noqa: E402
from desktop.protocol import ElementTable, ScreenFrame, UIElement  # noqa: E402
from desktop.runner import DesktopRunner, best_tab  # noqa: E402

PINYIN = {"倍": "bei", "贝": "bei", "速": "su", "苏": "su", "下": "xia", "夏": "xia", "上": "shang", "一": "yi",
          "集": "ji", "级": "ji", "载": "zai", "在": "zai", "点": "dian", "我": "wo", "的": "de", "队": "dui", "对": "dui",
          "伍": "wu", "武": "wu", "成": "cheng", "绩": "ji", "全": "quan", "屏": "ping", "品": "pin", "雅": "ya", "思": "si",
          "听": "ting", "力": "li", "设": "she", "置": "zhi"}


def table(*names):
    return ElementTable([UIElement(id=i + 1, role="button", name=n, bounds=(10, 10 + i * 40, 100, 30))
                         for i, n in enumerate(names)])


def user_text(req):
    c = build_messages(req, vision=False)[1]["content"]
    return c if isinstance(c, str) else c[0]["text"]


class PhoneticTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(phonetic, "_table", dict(PINYIN))
        p.start()
        self.addCleanup(p.stop)

    def test_homophone_hits_real_button(self):
        names = [(1, "倍速"), (2, "下一集"), (3, "全屏")]
        self.assertEqual(phonetic.similar("点一下贝苏", names)[0][:2], (1, "倍速"))
        self.assertEqual(phonetic.similar("夏一级", names)[0][:2], (2, "下一集"))
        self.assertEqual(phonetic.similar("全品", names)[0][:2], (3, "全屏"))  # 前后鼻音不分
        self.assertEqual(phonetic.similar("点倍速", names), [])  # 字面就对，不需要纠错

    def test_restore_only_when_unambiguous(self):
        self.assertEqual(phonetic.restore("点下在", ["下载", "倍速"]), "点下载")
        self.assertEqual(phonetic.restore("点下在", ["倍速"]), "")
        self.assertEqual(phonetic.restore("贝苏", ["倍速", "被苏"]), "倍速")  # “被”不在表里 → 只有一个能对上
        with mock.patch.dict(phonetic._table, {"被": "bei"}):
            self.assertEqual(phonetic.restore("贝苏", ["倍速", "被苏"]), "")  # 两个都对得上：不猜

    def test_tab_matched_by_sound(self):
        tabs = [SimpleNamespace(role="tab", name=n) for n in ("雅思听力", "我的队伍/成绩 - ModelScope")]
        e, top, second = best_tab("我的对武成级", tabs)
        self.assertEqual(e.name, "我的队伍/成绩 - ModelScope")
        self.assertGreater(top, 0.9)
        self.assertEqual(second, 0.0)

    def test_prompt_carries_hint_and_restored_text(self):
        t = user_text(PlanRequest(task="点下在", frame=ScreenFrame(1000, 800), elements=table("下载", "倍速")))
        self.assertIn("用户说的是：点下载", t)
        self.assertIn('#1 "下载"（几乎完全同音）', t)

    def test_missing_lexicon_is_silent(self):
        with mock.patch.object(phonetic, "_table", None), mock.patch.dict(os.environ, {"AV_PINYIN_LEXICON": ""}):
            self.assertEqual(phonetic.similar("点一下贝苏", [(1, "倍速")]), [])
            self.assertEqual(phonetic.restore("贝苏", ["倍速"]), "")
            phonetic._table = None

    def test_lexicon_file_parsing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lexicon.txt"
            p.write_text("倍 bei4\n倍速 bei4 su4\nabc a b c\n速 su4\n", encoding="utf-8")
            with mock.patch.object(phonetic, "_table", None), mock.patch.dict(os.environ, {"AV_PINYIN_LEXICON": str(p)}):
                self.assertEqual(phonetic.table(), {"倍": "bei", "速": "su"})


class ToolFormatTests(unittest.TestCase):
    """实测约一成的操作被模型写成 <｜DSML｜ …> 工具调用，原来整段被丢掉（说了没反应）。"""

    def parse(self, body):
        text = "<｜DSML｜ calls>\n" + body + "\n</｜DSML｜ invoke>\n</｜DSML｜ calls>"
        p = LineParser(1000, 1000, "norm1000", table("甲", "乙", "丙"))
        out = []
        for ch in (text[i:i + 5] for i in range(0, len(text), 5)):  # 流式小片段
            out += p.feed(ch)
        return out + p.finish(), p.errors

    def test_variants(self):
        param = '<｜DSML｜ parameter name="{}" string="true">{}</｜DSML｜ parameter>'
        cases = [('<｜DSML｜ invoke name="click #2</｜DSML｜ parameter>', ("click", 2, None)),
                 ('<｜DSML｜ invoke name="click" #3</｜DSML｜ parameter>', ("click", 3, None)),
                 ('<｜DSML｜ invoke name="click">\n' + param.format("url", "#1"), ("click", 1, None)),
                 ('<｜DSML｜ invoke name="click">\n' + param.format("num", "2"), ("click", 2, None)),
                 ('<｜DSML｜ invoke name="type">\n' + param.format("element", "2") + "\n" + param.format("text", '他说"好"'),
                  ("type", 2, '他说"好"')),
                 ('<｜DSML｜ invoke name="open">\n' + param.format("name", "微信"), ("open", None, "微信"))]
        for body, (verb, eid, text) in cases:
            cmds, errors = self.parse(body)
            self.assertEqual([(c.verb, c.element_id, c.text) for c in cmds], [(verb, eid, text)], body)
            self.assertEqual(errors, [])

    def test_coordinates_and_keys(self):
        param = '<｜DSML｜ parameter name="{}" string="false">{}</｜DSML｜ parameter>\n'
        cmds, _ = self.parse('<｜DSML｜ invoke name="click">\n' + param.format("x", 75) + param.format("y", 304))
        self.assertAlmostEqual(cmds[0].x, 75, delta=1)
        self.assertAlmostEqual(cmds[0].y, 304, delta=1)
        cmds, _ = self.parse('<｜DSML｜ invoke name="press">\n' + param.format("key", "ctrl+shift+a"))
        self.assertEqual(cmds[0].verb, "press")

    def test_unfinished_call_never_executes(self):
        p = LineParser(1000, 1000, "norm1000", table("甲"))
        self.assertEqual(p.feed('<｜DSML｜ invoke name="click #1\n') + p.finish(truncated=True), [])

    def test_unreadable_round_is_retried_not_reported_done(self):
        r = DesktopRunner(FakeBackend(), planner=FakePlanner(["我来帮你点一下那个按钮", 'done "好了。"']), mode="drive",
                          instant=False, max_rounds=4, input_guard_ms=0, text_first="off")
        rep = r.run("点一下设置")
        self.assertEqual(rep.rounds, 2)
        self.assertEqual(rep.done, "好了。")


class DialogueTests(unittest.TestCase):
    def test_dialogue_in_prompt(self):
        t = user_text(PlanRequest(task="就最后那个", frame=ScreenFrame(1000, 800),
                                  dialogue=[("打开我的队伍成绩", "网址是什么？")]))
        self.assertIn("打开我的队伍成绩", t)
        self.assertIn("网址是什么？", t)
        self.assertLess(t.index("最近对话"), t.index("用户指令"))

    def test_brain_passes_dialogue_every_turn(self):
        now = [100.0]
        runner = mock.Mock()
        seen = []
        ex = SimpleNamespace(status="executed", command=SimpleNamespace(is_write=True, to_dsl=lambda: "click #1"), detail="")
        rep = SimpleNamespace(ok=True, results=[ex], executed=1, done="好了。", errors=[], stopped=False, route="planner",
                              rounds=1, extra={}, timing={})
        runner.run.side_effect = lambda *a, **k: (seen.append(list(runner.dialogue)), rep)[1]
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(base_url="https://x.test/v1", api_key="k", model="m"),
                                         desktop_runner=runner, clock=lambda: now[0])
        say = lambda *a: {}  # noqa: E731
        brain.handle_turn("把左边那个窗口弄大一点", say)
        now[0] += 5
        brain.handle_turn("在最后一页", say)  # 没有任何“跟进”关键词，也要带上文
        self.assertEqual(seen[0], [])
        self.assertEqual(seen[1], [("把左边那个窗口弄大一点", "好了。（实际执行了 1 步操作）")])
        now[0] += fast_chat.DIALOGUE_TTL_S + 1
        brain.handle_turn("把右边那个窗口弄小一点", say)
        self.assertEqual(seen[2], [])


class HalfSentenceTests(unittest.TestCase):
    def test_looks_unfinished(self):
        for t in ("能帮我把这个。", "打开浏览器然后", "帮我", "我想要", "把这个发给"):
            self.assertTrue(server.looks_unfinished(t), t)
        for t in ("打开。", "点一下", "下一集", "帮我打开微信", "你在哪里？", "是的", "播放", "好的", "搜索"):
            self.assertFalse(server.looks_unfinished(t), t)

    def service(self):
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.lock = threading.RLock()
        svc.listeners, svc.last_agent, svc.last_listen, svc.user_speaking = {}, "", 0.0, False
        svc.utter = queue.Queue()
        svc._direct_routing_active = lambda: False
        svc.emit = svc.emit_state = svc._arm_think_ack = lambda *a, **k: None
        return svc

    def test_waits_for_second_half(self):
        svc = self.service()
        svc.utter.put((time.time(), "能帮我把这个。"))
        threading.Timer(0.3, lambda: svc.utter.put((time.time(), "窗口关掉。"))).start()
        self.assertEqual(svc.listen("a", 5), "能帮我把这个。 窗口关掉。")

    def test_complete_sentence_is_not_delayed(self):
        svc = self.service()
        svc.utter.put((time.time(), "打开微信。"))
        t = time.perf_counter()
        self.assertEqual(svc.listen("a", 5), "打开微信。")
        self.assertLess(time.perf_counter() - t, 0.1)

    def test_gives_up_waiting(self):
        svc = self.service()
        svc.utter.put((time.time(), "然后"))
        with mock.patch.object(server, "UNFINISHED_WAIT_S", 0.2):
            self.assertEqual(svc.listen("a", 5), "然后")


class RightTargetTests(unittest.TestCase):
    """屏幕上没有用户要的东西时：不拿名字相近的顶替，不谎报完成。"""

    def test_near_miss(self):
        for said, name in (("打开雪季度报表", "冬季度报表"), ("打开毕业论文终稿", "毕业论文初稿.docx"), ("点第2集", "第3集"), ("打开哈利波特与魔法石2", "哈利波特与魔法石3：完整加长版")):
            self.assertTrue(phonetic.near_miss(said, name), (said, name))
        for said, name in (("点第二集", "第2集"), ("点一下打印机设置", "文件菜单"), ("打开课程资料文件夹", "课程资料"),
                           ("播放第一个视频", "洛九川：山海行 第12集"), ("对", "花旅行照片"),
                           ("我想看那个人民大会堂吃饭的视频", "人民大会堂吃一顿多少钱"), ("我想看人民大会堂吃饭的视频", "人民大会堂吃一顿多少钱"), ("不是这个，我要的是形容词副词那个", "chapter 4形容词副词 · 屠鸭计划听力"), ("给他发消息说明天开会", "发送消息"),
                           ("点击这个排查拉 doc 弹窗。", "排查 Nano Dock 无法打开")):
            self.assertFalse(phonetic.near_miss(said, name), (said, name))

    def run_with(self, *rounds, text="打开雪季度报表", opens=""):
        b = FakeBackend()
        if opens:  # 点完窗口标题真的变成了它
            run = b.execute
            b.execute = lambda cmd, mode: (setattr(b, "window_title", opens) if cmd.verb == "click" else None, run(cmd, mode))[1]
        r = DesktopRunner(b, planner=FakePlanner(list(rounds)), mode="drive", instant=False, max_rounds=5,
                          input_guard_ms=0, text_first="off")
        rep = r.run(text)
        return rep, [x for x in rep.results if x.status == "executed" and x.command.verb == "click"]

    def test_wrong_name_is_not_clicked_and_user_is_asked(self):
        wrong = 'click 100 100 "冬季度报表"\ndone "打开了。"'
        rep, clicks = self.run_with(wrong, wrong)
        self.assertEqual(clicks, [])
        self.assertEqual(rep.done, "没看到，要点「冬季度报表」吗？")
        self.assertEqual(fast_chat._report_text(rep, "好的，已经处理好了。"), "没看到，要点「冬季度报表」吗？")

    def test_right_name_is_clicked_at_once(self):
        rep, clicks = self.run_with('click 100 100 "雪季度报表"\ndone "打开了。"', opens="雪季度报表.xlsx - Excel")
        self.assertEqual((len(clicks), rep.done, rep.rounds), (1, "打开了。", 1))

    def test_opened_is_not_claimed_when_nothing_happened(self):
        rep, clicks = self.run_with('click 100 100 "雪季度报表"\ndone "打开了。"', 'done "点了没反应。"')
        self.assertEqual((len(clicks), rep.done, rep.rounds), (1, "点了没反应。", 2))

    def test_empty_done_after_click_looks_again(self):
        rep, clicks = self.run_with('click 20 10 "文件"\ndone ""', 'done "没看到打印机设置。"', text="点一下打印机设置")
        self.assertEqual((len(clicks), rep.rounds, rep.done), (1, 2, "没看到打印机设置。"))

    def test_typing_or_target_click_is_never_repeated(self):
        for out, said in (('type "你好"\npress enter\ndone ""', "发个你好"), ('click 20 10 "发送"\ndone ""', "点发送按钮")):
            rep, _ = self.run_with(out, out, text=said)
            self.assertEqual(rep.rounds, 1, said)

    def test_running_out_of_rounds_is_not_reported_as_done(self):
        rep = SimpleNamespace(ok=True, results=[], executed=3, done=None, errors=[], stopped=False, route="planner", rounds=5)
        self.assertEqual(fast_chat._report_text(rep, "好的，已经处理好了。"), "试了几步没看到结果。你看下屏幕，哪儿不对跟我说。")

    def test_click_label_syntax(self):
        p = LineParser(1000, 1000, "norm1000", table("甲"))
        cmds = p.parse_all('click 100 200 "下一集"\nclick 100 200 right "菜单"\nclick #1\ndouble 10 20')
        self.assertEqual([(c.verb, c.label, c.button) for c in cmds],
                         [("click", "下一集", "left"), ("click", "菜单", "right"), ("click", "", "left"), ("double", "", "left")])
        self.assertEqual(p.errors, [])


class FloatingWindowTests(unittest.TestCase):
    """自己的悬浮窗不挡视线（截图里排除），也不挡点击（目标在它下面时先让开）。"""

    def backend(self, title):
        from desktop.backends import windows
        b = windows.WindowsBackend(uia=False)
        win = mock.Mock()
        win.user32.GetAncestor.return_value = 7
        for target, name, value in ((windows, "_WIN", win), (b, "_window_text", mock.Mock(return_value=title))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return b, win.user32

    def test_moves_aside_and_comes_back_even_on_error(self):
        from desktop.protocol import ActionCommand
        b, u = self.backend("CangjieVoice")
        with self.assertRaises(OSError):
            with b._self_window_aside(ActionCommand(verb="click", x=5, y=5)):
                self.assertEqual(u.ShowWindow.call_args_list, [mock.call(7, 0)])
                raise OSError("x")
        self.assertEqual(u.ShowWindow.call_args_list, [mock.call(7, 0), mock.call(7, 4)])

    def test_other_windows_untouched(self):
        from desktop.protocol import ActionCommand
        b, u = self.backend("记事本")
        with b._self_window_aside(ActionCommand(verb="click", x=5, y=5)):
            pass
        u.ShowWindow.assert_not_called()

    def test_window_excluded_from_capture(self):
        import json
        conf = json.loads((Path(__file__).resolve().parents[1] / "app/src-tauri/tauri.conf.json").read_text("utf-8"))
        self.assertTrue(conf["app"]["windows"][0]["contentProtected"])


class ScreenshotTests(unittest.TestCase):
    def test_thin_strokes_survive_downscale(self):
        px = np.full((1680, 2520, 3), 255, np.uint8)
        px[:, ::7] = 0  # 1 像素宽的竖笔画
        img = _downscale(px, 1800)
        self.assertEqual(max(img.shape[:2]), 1800)
        cols = img[0, :, 0] < 250
        strokes = int(np.count_nonzero(np.diff(np.r_[False, cols].astype(int)) == 1))
        self.assertGreaterEqual(strokes, 2520 // 7 * 0.98)  # 最近邻会整条丢掉约三成


if __name__ == "__main__":
    unittest.main()
