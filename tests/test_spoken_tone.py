# -*- coding: utf-8 -*-
"""播报口吻：不说“已提交”这类系统腔、不连着重复、没做成的部分不能被省掉。"""
from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace as NS

os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))  # 测试不写进真实对话记录
import fast_chat
from desktop.deepseek import SYSTEM_PROMPT


def report(done="", errors=(), results=(), ok=True):
    return NS(ok=ok, done=done, errors=list(errors), results=list(results), executed=1, stopped=False, route="planner", rounds=1)


class WarmTests(unittest.TestCase):
    def test_no_system_tone_and_no_repeat(self):
        said = []
        for _ in range(3):
            said.append(fast_chat._warm("已提交。", said[-2:]))
        self.assertEqual(len(set(said)), 3)
        self.assertFalse([s for s in said if s.startswith("已")])

    def test_repeat_of_natural_reply_changes(self):
        self.assertEqual(fast_chat._warm("打开了。"), "打开了。")
        self.assertNotEqual(fast_chat._warm("打开了。", ["打开了。"]), "打开了。")

    def test_content_kept(self):
        self.assertEqual(fast_chat._warm("已切回浏览器页面。"), "切回浏览器页面了。")
        for keep in ("你想打开哪个？", "没看到浏览器窗口。", "好的，不关。", "我这边关不掉。", "没提交。", "已关闭了吗？"):
            self.assertEqual(fast_chat._warm(keep, [keep]), keep)

    def test_turns_do_not_repeat(self):
        runner = NS(run=lambda text, mode=None: report("已提交。"))
        brain = fast_chat.FastVoiceBrain(fast_chat.FastChatConfig(), desktop_runner=runner)
        brain._instant_router = NS(route=lambda *a: None)
        spoken = []
        replies = [brain.handle_turn(t, lambda text, w, r: spoken.append(text) or {})["reply"] for t in ("点提交", "再点提交", "再点提交")]
        self.assertEqual(replies, spoken)
        self.assertEqual(len(set(replies)), 3)


class HonestTests(unittest.TestCase):
    def test_failure_part_survives_shortening(self):
        self.assertEqual(fast_chat._brief("那是页面的侧边栏，我这边关不掉。"), "我这边关不掉。")
        self.assertEqual(fast_chat._brief("没看到浏览器窗口，当前前台是 WorkBuddy。"), "没看到浏览器窗口。")
        long = "刚才点了右上角那个很小很小的按钮不过浏览器窗口一直没有任何反应可能要手动处理一下，打开了菜单"
        self.assertEqual(fast_chat._brief(long), "这个没弄成。")
        self.assertEqual(fast_chat._brief("浏览器已经打开了，现在显示的是主页面，没问题。"), "浏览器已经打开了。")

    def test_errors_are_plain_and_never_sound_done(self):
        for err in ("点了标签「提示词精修」，但窗口标题没变成它", "截屏失败：OSError: x", "流式分片与已执行前缀不一致（代理重试分叉），已中止"):
            text = fast_chat._report_text(report(errors=[err], ok=False), "弄好了。")
            self.assertNotRegex(text, r"^(没做完：)?(好了|弄好|搞定)|OSError|分片")

    def test_prompt_rules(self):
        for need in ("不用“已”字开头", "绝不再点同一个地方", "不会出现在截图里"):
            self.assertIn(need, SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
