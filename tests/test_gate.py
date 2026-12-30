"""门口那个小模型：换个说法不听漏，旁人的话不放进来，拿不准又会丢东西的先问。离线，不碰真电脑。"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import attention  # noqa: E402
import careful  # noqa: E402

KEPT = [x.split("|", 3) for x in (ROOT / "attention_data" / "selftest.txt").read_text("utf-8").splitlines() if x.count("|") >= 3]


def hear(said, *before):
    now = [1000.0]
    g = attention.Gate(clock=lambda: now[0])
    for s in before:
        g.judge(s)
        now[0] += 3
    return g.judge(said)


class Model(unittest.TestCase):
    def test_small_enough_and_there(self):
        self.assertLess((ROOT / "attention_data" / "gate.bin").stat().st_size, 1 << 20)
        self.assertTrue(attention._load_gate())

    def test_a_broken_file_falls_back_to_rules(self):
        was, attention._model = attention._model, ()
        try:
            self.assertTrue(hear("打开微信").ok)
            self.assertFalse(hear("他昨天说这个不好吃").ok)
        finally:
            attention._model = was

    def test_kept_out_of_training(self):
        """自测的句子混进训练里，分数就是假的。"""
        taught = {x.split("|", 3)[3] for x in (ROOT / "attention_data" / "said.txt").read_text("utf-8").splitlines() if x.count("|") >= 3}
        self.assertEqual([r[3] for r in KEPT if r[3] in taught], [])

    def test_quick(self):
        g, t = attention.Gate(), time.perf_counter()
        for r in KEPT[:300]:
            g.judge(r[3])
        self.assertLess((time.perf_counter() - t) / 300, 0.006)      # 一句两毫秒以内，云端机器忙，放宽到三倍


class Table(unittest.TestCase):
    """整类没练过的句子：四格各自的上限。改了模型、门槛，哪一格变差了这里就红。"""

    def test_four_cells(self):
        n, bad = {}, {}
        for want, harm, _, said in KEPT:
            v, k = hear(said), (want, harm)
            wrong = not v.ok if want == "do" else v.ok and not (v.why == "faint" and careful.ask(v.text))
            n[k], bad[k] = n.get(k, 0) + 1, bad.get(k, 0) + wrong
        got = {k: round(bad[k] / n[k], 3) for k in n}
        for k, most in LIMITS.items():
            self.assertLessEqual(got[k], most, got)


# 旧的那版：漏 56%、62%，误放 4.9%、1.5%
LIMITS = {("do", "safe"): 0.30, ("do", "gone"): 0.32, ("no", "safe"): 0.049, ("no", "gone"): 0.015}


class Says(unittest.TestCase):
    # 换个说法就漏的：先抱怨再吩咐、只说结果、东西在前、带着“我、孩子、昨天”
    NEW = ("这字儿太小了给我弄大一点", "孩子睡了声音小点", "刚才那个网页再给我找回来", "收件人写错了改成王芳", "昨天没看完的那集接着放", "我想听点安静的歌", "表格最下面再加一行", "页面太长了直接到底", "照片按时间排一下")
    TALK = ("他把那个文件删了", "妈你先把电视关了", "接下来我们把这一列删掉就可以了", "我昨天就把那个群退了", "等会儿我得把这些都关了", "谁把窗户打开了", "老师说先保存再提交")

    def test_other_ways_of_saying_it(self):
        self.assertEqual([s for s in self.NEW if not hear(s).ok], [])

    def test_talk_that_sounds_like_an_order(self):
        self.assertEqual([s for s in self.TALK if hear(s).ok], [])

    def test_a_half_heard_line_brings_nothing_in(self):
        """没把握的半句放进来了，旁边那人接着说“旧的那份删了”，不能当成下半句照办。"""
        now = [1000.0]
        for sure, let in ((False, False), (True, True)):
            g = attention.Gate(clock=lambda: now[0])
            g.took("名字一样的那个", sure)
            now[0] += 2.5
            v = g.judge("旧的那份删了，留新的")
            self.assertEqual(v.ok and v.why == "rest", let)

    def test_unsure_and_costly_is_asked_first(self):
        """规则没认出来、分数也不够高，照做又会丢东西：放进来，但先问。"""
        for said in (r[3] for r in KEPT):
            v = hear(said)
            if v.why == "faint":
                self.assertFalse(v.sure, said)
                self.assertTrue(careful.ask(said), said)
        self.assertIn("faint", careful.doubts("旧的那几份不要了删掉吧", near=True, faint=True))
        self.assertEqual(careful.doubts("把微信关了", near=True), "")


if __name__ == "__main__":
    unittest.main()
