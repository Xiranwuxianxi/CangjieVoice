"""没把握是不是对它说的，只做看得见、退得回的；会丢东西的先问一句。都是离线的，不碰真电脑。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import attention  # noqa: E402
import careful  # noqa: E402
import fast_chat  # noqa: E402
from tests import test_callname  # noqa: E402
from tests.test_converse import Brain, planner_runner  # noqa: E402

CHAT = ("你昨天那个方案老板怎么说", "他说还行，就是预算超了一点", "那咱们周末再对一遍吧")


def brain(*plans, unsure=True, reword=None):
    b = Brain("嗯。", runner=planner_runner(*plans))
    b.unsure, b._reword = unsure, lambda *a: reword
    b.did = lambda: [x.split(":", 1)[-1] for x in b._desktop_runner.backend.log]
    return b


class Unsure(unittest.TestCase):
    """真实出过的错：旁边的杂话引出了搜索、点击，还往正在写的地方打了字。"""

    def test_unsure_words_never_type_or_click(self):
        for plan, asks in (('type "面"\n', "打上「面」"), ('click 100 200 "登录"\n', "点「登录」"), ('press cmd+p\n', "按 cmd+p"), ('open "https://www.baidu.com/s?wd=马马虎虎"\n', "搜「马马虎虎」")):
            b = brain(plan)
            b.turn("还是马马虎虎那样子")
            self.assertEqual(b.did(), [], plan)
            self.assertIn(asks, b.said[-1])
            self.assertTrue(b.said[-1].endswith("吗？"), b.said)

    def test_a_nod_does_it_once(self):
        b = brain('click 100 200 "登录"\n', 'click 100 200 "登录"\n', 'done "点了。"\n')
        b.turn("还是马马虎虎那样子")
        b.unsure = False
        b.turn("对")
        self.assertEqual(len([x for x in b.did() if x.startswith("click")]), 1, b.did())

    def test_no_or_something_else_leaves_it_alone(self):
        for said in ("不要", "算了"):
            b = brain('click 100 200 "登录"\n')
            b.turn("还是马马虎虎那样子")
            b.turn(said)
            self.assertEqual((b.did(), b.said[-1]), ([], "好，不动它。"))

    def test_what_can_be_seen_and_undone_is_still_done(self):
        b = brain('scroll down 5\n', 'done "好了。"\n')
        b.turn("还差那么一点点下面")
        self.assertTrue([x for x in b.did() if x.startswith("scroll")], b.said)

    def test_a_clear_order_is_not_held_back(self):
        for unsure, said in ((True, "点一下登录"), (False, "还是马马虎虎那样子")):
            b = brain('click 100 200 "登录"\n', 'done "点了。"\n', unsure=unsure)
            b.turn(said)
            self.assertTrue([x for x in b.did() if x.startswith("click")], (said, b.said))


class Hush(unittest.TestCase):
    def test_not_catching_it_is_kept_to_itself(self):
        """本来就没把握是对它说的，又没弄明白：别出声反问。"""
        for said in ("「甲乙」这句我没听准，是要我做什么？", "这个没弄成，我没找准是哪一个。", "你说的是哪个？", "这个没弄成。"):
            self.assertTrue(attention.only_confused(said), said)
        for said in ("打开了。", "刚才那句，是要我搜「红烧肉」吗？", "要关掉微信吗？"):
            self.assertFalse(attention.only_confused(said), said)


class Typing(unittest.TestCase):
    def test_up_there_is_a_place_not_words_to_type(self):
        from desktop.instant import InstantRouter
        from desktop.protocol import Platform
        for said, typed in (("打上面", None), ("写上边", None), ("打上头", None), ("写上面试时间", "面试时间"), ("打上面包", "面包"), ("打上头条两个字", "头条两个字"), ("打上你好", "你好")):
            m = InstantRouter().route(said, Platform.MACOS)
            self.assertEqual(m and m.dsl, typed and [f'type "{typed}"'], said)


if __name__ == "__main__":
    unittest.main()
