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

    def test_a_name_on_screen_is_not_respelled_as_its_twin(self):
        """“张倩”“张谦”都在屏幕上，他说的是“张倩”：不告诉模型“他说的是张谦”。"""
        with mock.patch.dict(phonetic._table, {"张": "zhang", "倩": "qian", "谦": "qian"}):
            self.assertEqual(phonetic.restore("点张倩", ["张谦", "张倩"]), "")
            self.assertEqual(phonetic.restore("点张倩", ["张谦"]), "点张谦")
            self.assertEqual(phonetic.similar("点张倩", [(1, "张谦"), (2, "张倩")]), [])
            self.assertEqual(phonetic.similar("点张倩", [(1, "张谦")])[0][:2], (1, "张谦"))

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

    def qwen(self, text):
        p, out = LineParser(1000, 1000, "norm1000", table("甲", "乙")), []
        for ch in (text[i:i + 5] for i in range(0, len(text), 5)):
            out += p.feed(ch)
        return [c.to_dsl() for c in out + p.finish()], p.errors

    def test_other_tool_format(self):
        """千问写的 <tool_call> 原来整段认不出来：说了三遍，一步没动。"""
        call = lambda name, **kw: "<tool_call>\n<function=" + name + ">\n" + "".join(f"<parameter={k}>\n{v}\n</parameter>\n" for k, v in kw.items()) + "</function>\n</tool_call>"  # noqa: E731
        for text, want in ((call("open", url="https://a.test/?q=猫"), 'open "https://a.test/?q=猫"'), (call("open", arg="https://a.test"), 'open "https://a.test"'),
                           (call("computer_use", action="key", text="cmd+l"), "press cmd+l"), (call("computer_use", action="type", text="你好"), 'type "你好"'),
                           ('<tool_call>\n{"commands": ["press enter"]}\n</tool_call>', "press enter"),
                           ('<tool_call>\n{"name": "open", "arguments": {"url": "https://a.test"}}\n</tool_call>', 'open "https://a.test"')):
            self.assertEqual(self.qwen(text)[0], [want], text)
        from desktop.dsl import _call_lines
        self.assertEqual(_call_lines(call("click", element_id="2")), ["click #2"])
        self.assertEqual(self.qwen("<tool_call>\npress enter\n</tool_call>")[0], ["press enter"])
        got, errors = self.qwen("<tool_call>\n<function=open>\n")
        self.assertEqual((got, len(errors)), ([], 1))      # 没写完：不做，但记下来，好让它重来
        self.assertEqual(_call_lines(call("go", target="T2")), ["go T2"])

    def test_made_up_clicks_are_not_done(self):
        call = "<tool_call>\n<function=click>\n<parameter=x>\n500\n</parameter>\n<parameter=y>\n300\n</parameter>\n</function>\n</tool_call>"
        self.assertEqual(self.qwen(call)[0], [])                                  # 没写点的是什么：位置是编的
        self.assertEqual(self.qwen("press enter\n\n" + call.replace("click", "wait"))[0], ["press enter"])   # 命令后面拖着的一段不算
        self.assertEqual(self.qwen(call.replace("click", "computer_use").replace("=x>\n500", "=action>\nleft_click"))[0], [])
        self.assertEqual(self.qwen('<tool_call>\n<function=open>\n<parameter=url>\nhttps://a.te')[0], [])   # 没写完的不做

    def test_real_request_is_never_answered_with_nothing_to_do(self):
        for reply in ("用户想看视频，我先看看屏幕。", "", "<tool_call>\n<dummy>none</dummy>", "[屏幕有变化（heartbeat，MAD=0.00）]"):
            planner = FakePlanner([reply] * 9)
            planner.use_spare = mock.Mock()
            r = DesktopRunner(FakeBackend(), planner=planner, mode="drive", instant=False, max_rounds=9, input_guard_ms=0, text_first="off")
            rep = r.run("我要看猫的视频")
            said = fast_chat._report_text(rep, "好的，已经处理好了。")
            self.assertNotIn("没有需要执行", said)
            self.assertIn("没弄成", said)
            self.assertNotIn("再说一遍", said)      # 是我们没办成，不叫他重说
            self.assertEqual(rep.rounds, 3)
            planner.use_spare.assert_called()

    def test_recovers_after_prose_empty_or_wait(self):
        for reply in ("我来帮你打开。", "", "wait 0.1"):
            r = DesktopRunner(FakeBackend(), planner=FakePlanner([reply, 'done "好了，在看了。"']), mode="drive", instant=False, max_rounds=4,
                              input_guard_ms=0, text_first="off")
            self.assertEqual(r.run("我要看猫的视频").done, "好了，在看了。", reply)

    def test_spare_answers_next(self):
        from desktop.deepseek import KeepAliveTransport
        t, body = KeepAliveTransport(), b'{"model": "a", "x": 1}'
        self.assertFalse(t.use_spare("a"))
        t.spare["a"] = "b"
        self.assertTrue(t._bodies(body)[0].startswith(b'{"model": "a"'))
        self.assertTrue(t.use_spare("a"))
        self.assertTrue(t._bodies(body)[0].startswith(b'{"model": "b"'))

    def test_unread_reply_is_kept_for_review(self):
        rep = SimpleNamespace(results=[], parse_errors=[["我来帮你看看", "未知命令"]], dropped=["cli"], route="planner", rounds=3, extra={}, timing={})
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"AV_HISTORY_DIR": d}):
            fast_chat._trace_desktop("看猫", "看猫", rep, "没弄成")
            text = next(Path(d).glob("desktop-*.jsonl")).read_text(encoding="utf-8")
        self.assertIn("我来帮你看看", text)
        self.assertIn("没写完", text)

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

    def test_letters_heard_as_chinese(self):
        sounds = {"青": "qing", "茶": "cha", "山": "shan", "爱": "ai", "抚": "fu", "视": "shi", "频": "pin", "专": "zhuan", "辑": "ji", "冬": "dong", "雪": "xue"}
        with mock.patch.object(phonetic, "_table", sounds):
            for said in ("我要看青茶山爱抚的视频", "我要看这个青茶山爱抚的视频"):
                self.assertIn("青茶山if", phonetic.respell(said, "青茶山IF 视频专辑 - 哔哩哔哩"))
                self.assertFalse(phonetic.near_miss(said, "青茶山IF 视频专辑 - 哔哩哔哩"))
            for said, name in (("我要看青茶山视频", "青茶山IF 视频专辑"), ("爱抚小猫", "青茶山IF 视频专辑"), ("打开冬季度报表", "雪季度报表")):
                self.assertEqual(phonetic.respell(said, name), said)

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
