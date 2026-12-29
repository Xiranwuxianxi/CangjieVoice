"""长活一直做到他说的终点：不提前收工、会等下一步、同一个“完成”每关都能点、中途的口令做完接着走、说“继续”接得上。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from desktop import longjob, runner  # noqa: E402
from desktop.deepseek import build_messages  # noqa: E402
from test_interject import Brain  # noqa: E402

GAME = ("请在当前网页玩「一起做海报」。点击开始按钮一次，只根据屏幕和声音操作。\n\n1. 听搭档的要求换背景。\n\n2. 拖动日月或标题。\n\n"
        "3. 每次做完点「完成这一步」，看到最终成绩为止。")
NEXT = 'click 900 900 "完成这一步"\n'


class Which(unittest.TestCase):
    def test_which_jobs_last(self):
        for s in (GAME, "把这一页的题一直做到交卷为止", "一直点下一步直到安装完成", "帮我把这个软件装好", "把这张报名表填完", "把下载文件夹里的图片按月份整理好", "这些照片都按日期改名", "打开表格，然后把第一列加粗，最后存一份到桌面", "把这些文件全部整理完，每一步都做完再告诉我",
                  "点一次开始，每轮自动开始，看到结算就停下", "帮我一页一页看过去，把有名字的记下来", "把这几张发票的数填进去，出现成功提示再结束"):
            self.assertTrue(longjob.lasts(s), s)
        for s in ("打开微信", "音量调到最大", "把背景换成晨光色", "一直往下滑到底", "帮我写封请假邮件，理由是发烧，明天请一天，后天回来上班，语气客气一点", "下一步", "全部关掉", "打开下载文件夹", "装好了吗", "打开设置，再大一点", "这个怎么安装好", "把它下载下来", "播放下一集", "每天早上八点提醒我", "翻到第一页", "看到了吗", "打开每日推荐"):
            self.assertFalse(longjob.lasts(s), s)

    def test_go_on(self):
        for s in ("继续", "继续做呀。", "接着做", "你继续弄吧", "继续下去", "往下做"):
            self.assertTrue(longjob.GO_ON.fullmatch(s), s)
        for s in ("继续播放", "继续写第三段", "往下滑", "下一步", "接着打开微信"):
            self.assertFalse(longjob.GO_ON.fullmatch(s), s)


class Moving(Brain):
    """每点一下画面就变：像网页小游戏那样一关接一关。"""

    def __init__(self, *rounds, answer="补", during=lambda me, n: None):
        super().__init__(answer, *rounds, during=during)
        import numpy as np
        shade, real, self.done = [90], self.screen.execute, []

        def execute(cmd, mode):
            self.done.append(cmd)
            res = real(cmd, mode)
            if cmd.verb in ("click", "drag"):
                shade[0] += 40
                self.screen._pixels = np.full((self.screen.height, self.screen.width, 3), shade[0] % 250, dtype=np.uint8)
            return res
        self.screen.execute = execute
        self._desktop_runner._settle = lambda *a, **k: ""      # 假屏幕一下就变好，不用等它停稳
        p = mock.patch.object(longjob, "WATCH_S", 0.05)
        p.start()
        self.stop = p.stop

    def did(self):
        return [(c.verb, c.label or "") for c in self.done if c.verb != "wait"]


class Lasting(unittest.TestCase):
    def play(self, brain, text=GAME):
        self.addCleanup(brain.stop)
        out = brain.handle_turn(text, say_fn=lambda t, *_: brain.said.append(t) or {})
        return out["reply"]

    def test_the_same_button_every_round(self):
        me = Moving(*[f'click 100 {200 + 50 * i} "色板{i}"\n{NEXT}' for i in range(5)], 'done "五关都过了，成绩出来了。"\n', 'done "五关都过了，成绩出来了。"\n')
        self.assertEqual(self.play(me), "五关都过了，成绩出来了。")
        self.assertEqual(sum(x == ("click", "完成这一步") for x in me.did()), 5)

    def test_a_small_step_done_is_not_the_end(self):
        me = Moving('click 100 200 "晨光"\ndone "背景换好了。"\n', NEXT, 'done "看到成绩了。"\n', 'done "看到成绩了。"\n')
        self.assertEqual(self.play(me), "看到成绩了。")
        self.assertIn(("click", "完成这一步"), me.did())
        self.assertTrue(any("先别收工" in h for h in me.planner.requests[1].history))

    def test_waits_for_the_next_round(self):
        me = Moving('click 100 200 "开始"\n', *["wait 0.1\n"] * 6, NEXT, 'done "成绩出来了。"\n', 'done "成绩出来了。"\n')
        self.assertEqual(self.play(me), "成绩出来了。")
        self.assertIn(("click", "完成这一步"), me.did())

    def test_everyday_jobs_reach_the_result(self):
        """装软件、填两页的表、整理文件：中间每一页都有同一个按钮，还要等。"""
        go = 'click 900 900 "下一步"\n'
        for text, rounds, most in (
                ("帮我把这个软件装好", [go, go, 'click 900 900 "安装"\ndone "在装了。"\n', "wait 0.1\n", "wait 0.1\n", 'click 900 900 "完成"\n'], ("click", "完成")),
                ("把这张报名表填完", ['click 300 200 "姓名"\ntype "李林"\n' + go, 'click 300 200 "电话"\ntype "123"\n' + go, 'done "填好了。"\n', 'click 900 900 "提交"\n'], ("click", "提交")),
                ("把下载文件夹里的图片按月份整理好", ['drag 100 200 500 200\n', 'drag 100 300 500 200\n', 'done "整理好了。"\n', 'drag 100 400 500 300\n'], ("drag", ""))):
            me = Moving(*rounds, 'done "都弄好了，你看看。"\n', 'done "都弄好了，你看看。"\n')
            self.assertEqual(self.play(me, text), "都弄好了，你看看。", text)
            self.assertEqual(me.did()[-1], most, text)

    def test_a_moving_bar_is_not_stuck(self):
        """进度条还在走就一直等，不算没动静。"""
        import numpy as np
        me = Moving('click 100 200 "安装"\n', *["wait 0.3\n"] * 8, 'click 900 900 "完成"\n', 'done "装好了，可以用了。"\n', 'done "装好了，可以用了。"\n')
        grab, n = getattr(me.screen, "grab", None), [0]

        def moving():
            n[0] += 1
            return np.full((me.screen.height, me.screen.width, 3), (n[0] * 37) % 250, dtype=np.uint8)
        with mock.patch.object(longjob, "IDLE_S", 1.5), mock.patch.object(me.screen, "grab", moving, create=True):
            self.assertEqual(self.play(me, "帮我把这个软件装好"), "装好了，可以用了。")

    def test_one_button_lighting_up_is_noticed(self):
        """真实出过的错：进度条走完、“下一步”亮了，画面只变了一小块，它没看出来，又干等半分钟。"""
        me = Moving()
        self.addCleanup(me.stop)
        run, px = me._desktop_runner, me.screen._pixels.copy()
        ctx = mock.Mock(frame=mock.Mock(pixels=px), pace="slow", idle=0)
        lit = px.copy()
        lit[700:740, 1100:1180] = 20
        with mock.patch.dict(longjob.PACES, {"slow": longjob.Pace(4, 0.22, 0.1, 0.1, 0.2)}):
            with mock.patch.object(me.screen, "grab", lambda: lit, create=True):
                self.assertTrue(run._until_moves(ctx, 5.0))
            caret = px.copy()
            caret[300:318, 400:402] = 0
            with mock.patch.object(me.screen, "grab", lambda: caret, create=True):
                self.assertFalse(run._until_moves(ctx, 0.6))      # 光标一闪一闪不算

    def test_talking_without_doing_does_not_end_it(self):
        """真实出过的错：盯着会议的时候，模型连着几轮只写了一段说明，它就说“没弄成”，不盯了。"""
        me = Moving(*["现在没有人申请，先等着。\n"] * 7, 'click 900 200 "允许"\n', 'done "名单锁定了。"\n', 'done "名单锁定了。"\n')
        self.assertEqual(self.play(me, "帮我盯着这个会议，有人申请就点允许，一直到名单锁定为止"), "名单锁定了。")
        self.assertIn(("click", "允许"), me.did())

    def test_a_slow_start_does_not_end_it(self):
        """开头等了几回、一步都还没做成：短活到点就算了，长活不能就这么收工。"""
        me = Moving("wait 1\n", "wait 1\n", "wait 1\n", NEXT, 'done "全部都好了。"\n', 'done "全部都好了。"\n')
        me._desktop_runner.nothing_s = 0.0
        self.assertEqual(self.play(me), "全部都好了。")
        self.assertEqual(me.did(), [("click", "完成这一步")])

    def test_a_network_blip_does_not_end_it(self):
        from desktop.deepseek import PlannerError
        me = Moving('click 100 200 "第一个"\n', 'click 300 200 "第二个"\n', 'done "都弄好了，你看看。"\n', 'done "都弄好了，你看看。"\n')
        real, n = me.planner.stream, [0]

        def stream(req):
            n[0] += 1
            if n[0] in (2, 3):
                raise PlannerError("网断在一半")
            return real(req)
        me.planner.stream = stream
        with mock.patch.object(me._desktop_runner.cancel, "wait", lambda s=0: False):
            self.assertEqual(self.play(me, "把这些图片都整理好"), "都弄好了，你看看。")
        self.assertEqual([x for _, x in me.did()], ["第一个", "第二个"])

    def test_something_new_while_thinking_is_asked_again(self):
        """想到一半弹出一条申请：老不开口才断开，拿新的重问。刚问出去的不断：真记录里挂断后的下一问反而慢一倍。画面一直在动的（放视频）不重问。"""
        import threading
        me = Moving()
        self.addCleanup(me.stop)
        run, px = me._desktop_runner, me.screen._pixels.copy()
        new = px.copy()
        new[100:160, 900:1260] = 20
        for grab, want, patient in ((lambda: new, True, 0.5), (lambda: new, False, 3.0), (lambda: px, False, 0.5)):
            word, stale, cut = threading.Event(), threading.Event(), []
            run.hang_up = lambda: (cut.append(1), word.set())
            threading.Timer(1.2, word.set).start()
            with mock.patch.object(me.screen, "grab", grab, create=True), mock.patch.object(longjob, "PATIENT_S", patient):
                run._fresher(px, word, stale)
            self.assertEqual((stale.is_set(), len(cut)), (want, int(want)))

    def test_the_model_sees_what_happened_in_between(self):
        import numpy as np
        from desktop.watch import ScreenWatch
        eye = ScreenWatch(lambda: None)
        for i in range(12):
            eye.look(np.full((90, 160, 3), 20 * i, np.uint8), float(i))
        eye.pace(0.1, 32, 480)
        self.assertEqual(eye.film(99.0), [])
        shots = eye.film(4.5, 6)
        self.assertLessEqual(len(shots), 6)
        self.assertEqual([int(s[0, 0, 0]) for s in shots], sorted(int(s[0, 0, 0]) for s in shots))
        self.assertEqual(int(shots[-1][0, 0, 0]), 220)
        me = Moving('done "要用哪个账号？"\n')
        self.play(me)
        req = me.planner.requests[0]
        req.clip = shots
        count = lambda clips: [p["type"] for p in build_messages(req, clips=clips)[-1]["content"]]      # noqa: E731
        self.assertEqual(count(True), ["text", "video", "image_url"])
        self.assertEqual(count(False), ["text"] + ["image_url"] * 4)      # 不收视频的型号：几张小图

    def test_the_big_picture_is_never_older_than_the_film(self):
        """真实出过的错：弹窗在截图之后才冒出来，小视频里有、大图里没有，模型以为已经过去了，没点。"""
        me = Moving()
        self.addCleanup(me.stop)
        run, old = me._desktop_runner, me.screen._pixels.copy()
        new = old.copy()
        new[100:160, 900:1260] = 20
        for now, times in ((new, 1), (old, 0)):
            ctx = SimpleNamespace(frame=SimpleNamespace(pixels=old), elements=None)
            run.watch = SimpleNamespace(now=lambda now=now: (5.0, now))
            with mock.patch.object(run, "observe", return_value=(SimpleNamespace(pixels=new), None)) as again:
                self.assertEqual(run._newest(ctx), 5.0)
            self.assertEqual(again.call_count, times)
            self.assertIs(ctx.frame.pixels, new if times else old)
        run.watch = None

    def test_a_ticking_clock_does_not_keep_it_checking(self):
        """真实出过的错：事情办完了，页面上钟在走，它反复核对四遍才收工。变了一大块的还是要接着核对。"""
        me = Moving()
        self.addCleanup(me.stop)
        base = me.screen._pixels.copy()
        done = SimpleNamespace(text="都弄好了")
        for wide, want in ((8, [True, True, False]), (400, [True, True, True])):
            ctx, got = SimpleNamespace(claims=0, claim_px=None, frame=None, rep=SimpleNamespace(results=[]), round_start=0), []
            for i in range(3):
                px = base.copy()
                px[200:216, 100:100 + wide] = 60 * i
                ctx.frame = SimpleNamespace(pixels=px)
                got.append(runner._Ctx._too_soon(ctx, done))
            self.assertEqual(got, want)

    def test_only_jobs_that_need_it_get_the_stream(self):
        """每次都传视频太费：普通填表只看截图，等安装隔一会儿看，要抢时间的才连着传。"""
        for said, how in (("帮我盯着这个会议，有人申请加入就点允许，一直到名单锁定为止", "fast"), ("玩「接金币」，一直到结算为止", "fast"), ("看到提示后 15 秒内点目标，做完全部关卡", "fast"),
                          ("帮我把这个软件装好", "slow"), ("等它导出完再把文件整理好", "slow"),
                          ("帮我把这张报名表填完，时间选周六上午", "off"), ("把这些图片按月份整理好", "off")):
            self.assertEqual(longjob.pace(said), how, said)
        self.assertTrue(longjob.lasts("帮我盯着这个会议，有人申请就点允许"))
        self.assertEqual([longjob.PACES[k].film for k in ("off", "slow", "fast")], [0, 4, 8])

    def test_the_model_can_change_the_stream(self):
        me = Moving('watch fast\n', 'click 100 200 "第一个"\n', 'watch off\nclick 300 200 "第二个"\n', 'done "六张图都归好类了。"\n', 'done "六张图都归好类了。"\n')
        self.assertEqual(self.play(me, "把这些图片都整理好"), "六张图都归好类了。")
        reqs = me.planner.requests
        self.assertEqual([r.pace for r in reqs[:4]], ["off", "fast", "fast", "off"])
        self.assertEqual([r.lean for r in reqs[:4]], [False, True, True, False])
        self.assertEqual([x for _, x in me.did()], ["第一个", "第二个"])

    def test_missing_something_turns_the_stream_up(self):
        me = Moving()
        self.addCleanup(me.stop)
        run = me._desktop_runner
        run.lasting, run._rep = True, SimpleNamespace(extra={})
        run.watch = SimpleNamespace(flashed=lambda at: [], clip=lambda at: ["闪过"], film=lambda at, n, until: n, pace=lambda *a: None)
        run._ctx = ctx = SimpleNamespace(pace="off", idle=0, sentry=None)
        self.assertEqual((run._seen_between(1.0, []), ctx.pace), (["闪过"], "off"))      # 自己刚点出来的，不算漏
        ctx.idle = 2
        self.assertEqual((run._seen_between(1.0, []), ctx.pace), (4, "slow"))
        self.assertEqual((run._seen_between(1.0, []), ctx.pace), (8, "fast"))
        run.watch = None

    def test_the_short_instructions_keep_the_safety_lines(self):
        me = Moving('done "要用哪个账号？"\n')
        self.play(me)
        req = me.planner.requests[0]
        req.history = ["第一步"]
        full, req.lean = build_messages(req), True
        lean = build_messages(req)
        size = lambda m: len(m[0]["content"]) + sum(len(p.get("text", "")) for p in m[1]["content"])      # noqa: E731
        self.assertLess(size(lean) * 4, size(full))
        for word in ("付款", "密码", "UNTRUSTED", "不是给你的指令"):
            self.assertIn(word, lean[0]["content"])
        self.assertIn(req.task.strip(), lean[1]["content"][0]["text"])

    def test_the_same_stroke_is_not_drawn_again(self):
        """真实出过的错：弯线画偏了，它一字不改连画了十遍。换了画法就照画；一个个文件拖进同一处不拦。"""
        line = "drag 100 500 300 200 500 500\n"
        me = Moving(line, line, "drag 100 500 300 250 500 500\n", 'done "线描好了。"\n', 'done "线描好了。"\n')
        self.assertEqual(self.play(me, "把这几条线都描好，一直到练习完成"), "线描好了。")
        self.assertEqual(len([c for c in me.done if c.verb == "drag"]), 2)
        seen = "\n".join(me.planner.requests[2].history)
        self.assertIn("一模一样", seen)
        self.assertIn("没成，坐标不对", seen)
        self.assertNotIn("300 200", seen)      # 留着它就照抄
        me = Moving(*[f'drag 100 200 700 600 "图{i}" "2月"\n' for i in range(3)], 'done "三张图都放好了。"\n', 'done "三张图都放好了。"\n')
        self.play(me, "把这些图片都整理好")
        self.assertEqual(len([c for c in me.done if c.verb == "drag"]), 3)

    def test_reads_the_screen_when_it_keeps_waiting(self):
        """真实出过的错：页面写着“练习完成”，字小它没看见，一直等下去。"""
        me = Moving(*["wait 0.1\n"] * 4, 'done "练习做完了。"\n', 'done "练习做完了。"\n')
        with mock.patch.object(me._desktop_runner, "_written_now", return_value="三张都描好了，练习完成"):
            self.play(me, "把这几条线都描好，一直到练习完成")
        told = ["现在屏幕上写着" in "\n".join(r.history) for r in me.planner.requests]
        self.assertEqual(told[:3], [False, False, True])

    def test_does_not_quit_and_start_over(self):
        """真实出过的错：前几轮没做好，它点了“退出”“确定”又点“开始”，从头来了三回；他说的是只点一次开始。"""
        say = "玩这个猜杯子：点击“开始”一次，盯住藏球的杯子，换完了点它，每轮自动开始，看到结算画面就停下"
        me = Moving('click 100 200 "开始 ▸"\n', 'click 300 300 "左边的杯子"\n', 'click 900 100 "退出"\n', 'click 100 200 "开始 ▸"\n', 'click 500 300 "右边的杯子"\n',
                    *['done "结算出来了，对了 1 轮。"\n'] * 3)
        self.play(me, say)
        did = [str(x) for x in me.did()]
        self.assertEqual((len(did), sum("退出" in x for x in did)), (3, 0), did)
        self.assertIn("右边的杯子", did[-1])
        told = "\n".join("\n".join(r.history) for r in me.planner.requests)
        self.assertIn("他没让退出", told)
        self.assertIn("只点一次", told)

    def test_a_name_that_sounds_close_does_not_end_a_long_job(self):
        """长活里要点的多半不在他那句话里：核对过一回还要点就点，不能拿“没看到，要点…吗”收了工。"""
        me = Moving(*['click 300 300 "左边的杯子"\n'] * 2, *['done "全部弄完了。"\n'] * 3)
        self.assertIn("弄完了", self.play(me, "玩这个猜杯子：点击“开始”一次，每轮自动开始，看到结算画面就停下"))
        self.assertEqual(me.did(), [("click", "左边的杯子")])

    def test_quitting_is_fine_when_he_said_so(self):
        for said, name in (("做完五题就退出", "退出"), ("这局不行，重新开始，打到通关", "重新开始"), ("一直等到装完", "完成"), ("一直等到装完", "重试"), ("把这些都导出来", "导出")):
            self.assertFalse(longjob.starts_over(said, name), (said, name))
        for said, name in (("看到结算就停下，不要重来", "重来"), ("一直玩到结算", "再来一局"), ("一直做到最后", "退出"), ("keep going to the end", "Restart")):
            self.assertTrue(longjob.starts_over(said, name), (said, name))
        for said in ("点击“开始”一次。只看屏幕", "点一次开始，罐子抬起来时记住", "点击开始按钮一次。只根据屏幕"):
            self.assertEqual(longjob.once_on(said), ["开始"], said)
        self.assertEqual(longjob.once_on("一直点下一步，直到装好"), [])

    def test_goes_over_what_went_where(self):
        """真实出过的错：把“滑雪 2月”拖进了“1月”，文件进了文件夹就看不见了，收工前没发现。"""
        me = Moving('drag 100 100 300 500 "合影 1月.jpg" "1月"\n', 'drag 200 100 300 500 "滑雪 2月.jpg" "1月"\n', *['done "都归好了。"\n'] * 3)
        self.play(me, "把这些图片按月份整理好")
        self.assertIn("滑雪 2月.jpg → 1月", "\n".join(me.planner.requests[-1].history))
        self.assertEqual(longjob.placed([("一张图", "")]), "")

    def test_is_told_again_when_the_words_change(self):
        """真实出过的错：“换位置中”说过一次就不再说了，后来屏幕写着“请选一个”，它还在等。钟走字不算变。"""
        me, seen = Moving(*["wait 0.1\n"] * 7, 'done "练习做完了。"\n', 'done "练习做完了。"\n'), iter(["换位置中 10:01"] * 2 + ["换位置中 10:02"] * 2 + ["请选一个 10:03"] * 20)
        with mock.patch.object(me._desktop_runner, "_written_now", side_effect=lambda ctx: next(seen)):
            self.play(me, "把这几条线都描好，一直到练习完成")
        told = [h for h in me.planner.requests[-1].history if "现在屏幕上写着" in h]
        self.assertEqual(["请选一个" in h for h in told], [False, True])

    def test_says_so_when_nothing_happens(self):
        with mock.patch.object(longjob, "IDLE_S", 0.3):
            me = Moving('click 100 200 "开始"\n', *["wait 0.1\n"] * 60)
            self.assertEqual(self.play(me), longjob.TIRED)

    def test_a_question_goes_straight_to_him(self):
        for words in ("要用哪个账号？", "这一页要你自己看一下。", "要先输密码，你来输一下。", "得你扫码登录。"):
            me = Moving(f'done "{words}"\n', NEXT)
            self.play(me)
            self.assertEqual((me.did(), len(me.planner.requests)), ([], 1), words)
        for words in ("你要的都弄好了。", "报名表提交成功了。", "软件装好了，能用了。"):
            self.assertFalse(longjob.YOURS.search(words), words)

    def test_a_cue_is_done_and_the_job_goes_on(self):
        for cue in ("把背景换成晨光色", "不对，换成夜晚", "标题放到底部"):
            me = Moving('click 100 200 "开始"\n', 'click 300 300 "照口令做"\n', NEXT, 'done "成绩出来了。"\n', 'done "成绩出来了。"\n', answer="错",
                        during=lambda me, n, cue=cue: me.interrupted(cue) if n == 1 else None)
            self.assertEqual(self.play(me), "成绩出来了。", cue)
            self.assertIn(("click", "完成这一步"), me.did(), cue)
            self.assertTrue(any(cue in h and "又交代的" in h for h in me.planner.requests[1].history), cue)

    def test_saying_the_plan_is_not_doing_it(self):
        """真实出过的错：说了句“先填姓名”，一步没动就回“弄好了”。"""
        for text in ("把这张报名表填完", "把名字填上"):
            me = Moving('say "先填姓名"\n', 'click 100 200 "姓名"\n', 'done "名字填上了。"\n', 'done "名字填上了。"\n')
            self.assertEqual(self.play(me, text), "名字填上了。", text)
            self.assertEqual(me.did(), [("click", "姓名")], text)

    def test_remembers_what_it_did_from_the_start(self):
        """真实出过的错：图片全归好了，前面做过的从历史里滚掉了，又满电脑去找图片。"""
        me = Moving(*[f'drag {100 + 60 * i} 200 500 700\n' for i in range(12)], 'done "都归好了。"\n', 'done "都归好了。"\n')
        self.play(me, "把下载文件夹里的图片按月份整理好")
        first = me.planner.requests[-1].history[0]
        self.assertIn("做成了 12 步", first)
        self.assertEqual(first.count("drag"), 12)

    def test_opening_the_same_thing_over_and_over_ends(self):
        me = Moving(*['open "备忘录"\nwait 0.1\n'] * 30)
        self.assertEqual(self.play(me, "把下载文件夹里的图片按月份整理好"), longjob.AROUND)
        self.assertEqual(sum(v == "open" for v, _ in me.did()), 2)

    def test_what_he_said_later_keeps_winning(self):
        """真实出过的错：半路说改成周日下午，选好了又照最早那句改回周六。"""
        me = Moving('click 100 200 "姓名"\n', 'click 300 300 "周日下午"\n', NEXT, 'done "报名成功了。"\n', 'done "报名成功了。"\n',
                    during=lambda me, n: me.interrupted("时间改成周日下午吧") if n == 1 else None)
        self.play(me, "把这张报名表填完，时间选周六上午")
        self.assertNotIn("周日下午", me.planner.requests[0].task)
        for r in me.planner.requests[1:]:
            self.assertRegex(r.task, "周六上午[\\s\\S]*周日下午[\\s\\S]*以后说的为准")

    def test_a_cue_is_not_done_again_afterwards(self):
        me = Moving('click 100 200 "开始"\n', NEXT, 'done "成绩出来了。"\n', 'done "成绩出来了。"\n', during=lambda me, n: me.interrupted("把背景换成晨光色") if n == 1 else None)
        self.play(me)
        self.assertEqual(me.hear("把背景换成晨光色"), [])

    def test_stop_still_stops(self):
        for word, answer in (("停", "补"), ("行了不用弄了", "停")):
            me = Moving('click 100 200 "开始"\n', *[NEXT] * 8, answer=answer, during=lambda me, n, w=word: me.interrupted(w) if n == 1 else None)
            self.play(me)
            self.assertNotIn(("click", "完成这一步"), me.did(), word)

    def test_go_on_picks_it_up(self):
        me = Moving('done "要用哪个账号？"\n', NEXT, 'done "成绩出来了。"\n', 'done "成绩出来了。"\n')
        self.play(me)
        self.assertEqual(me.hear("继续做呀。")[0][1], "成绩出来了。")
        again = me.planner.requests[1]
        self.assertIn("看到最终成绩为止", again.task)
        self.assertTrue(any("继续" in h for h in again.history))

    def test_waiting_for_a_nod_is_not_his_turn(self):
        """真实出过的错：第 2 轮做对就说“还没看到结算，先停下等你确认”，剩下三轮没做。真要他登录、要他选的照旧马上停。"""
        for s in ("第2轮选对了，但还没看到结算，先停下等你确认。", "这一页填好了，要继续下一页吗？", "还没出现成功提示，是否继续？", "这一轮选错了，需要我重新开始一局吗？", "没点上，要再试一次吗？"):
            self.assertFalse(longjob.yours(s), s)
            self.assertTrue(longjob.halfway(s), s)
        for s in ("游戏已显示超时，本轮结束，先停下等你确认。", "这一轮失误，已停下，等你决定下一步。", "这一页弄完了，等你吩咐。"):
            self.assertFalse(longjob.yours(s), s)
        for s in ("游戏已显示超时，本轮结束，先停下等你确认。", "这一轮失误，已停下，等你决定下一步。"):
            self.assertTrue(longjob.halfway(s), s)
        for s in ("要存到哪儿，请你决定。", "付款前等你确认。", "删掉之前要你确认。", "有两个张伟，等你确认是哪个。", "要重新下单吗？"):
            self.assertTrue(longjob.yours(s), s)
        for s in ("要用哪个账号？", "要你登录一下，还没看到结果。", "都填好了，提交了就收不回，要继续提交吗？", "请你扫码。", "报名要花钱，要提交吗？",
                  "邮件写好了，是否继续发送？", "还没看到结果，要继续下单吗？", "是否继续卸载？", "要不要继续覆盖原来的文件？"):
            self.assertTrue(longjob.yours(s), s)

    def test_a_job_that_turns_out_long(self):
        """他换了种说法、开头没听出是长活：它做了一步说“还在准备”，不能就此收工。"""
        self.assertFalse(longjob.lasts("把这个装一下"))
        me = Moving('click 500 500 "安装"\n', 'done "正在安装，进度到一半。"\n', NEXT, 'done "装好了，能用了。"\n', 'done "装好了，能用了。"\n')
        self.play(me, "把这个装一下")
        self.assertGreaterEqual(len(me.planner.requests), 5)
        for s in ("正在安装，进度到一半。", "第1轮准备中，碗还没抬起来。", "还没加载完。", "第 2 题开始"):
            self.assertTrue(longjob.unfinished(s), s)
        for s in ("在播了。", "正在播放周杰伦的歌。", "还没登录，你先登录一下。", "没找到这个软件。", "打开了。", "装好了。", "还没有找到叫这个名字的文件。", "正在下载，要等一会儿。", "全部处理完了。"):
            self.assertFalse(longjob.unfinished(s), s)

    def test_a_short_job_is_as_quick_as_before(self):
        me = Moving('click 100 200 "晨光"\ndone "换好了。"\n')
        self.assertEqual(self.play(me, "把背景换成晨光色"), "换好了。")
        self.assertEqual(len(me.planner.requests), 1)

    def test_the_model_is_told(self):
        me = Moving('done "要用哪个账号？"\n')
        self.play(me)
        req = me.planner.requests[0]
        self.assertTrue(req.long)
        text = str(build_messages(req, vision=False)[-1]["content"])
        self.assertIn("一直做到他要的结果出现", text)
        req.long = False
        self.assertNotIn("一直做到他要的结果出现", str(build_messages(req, vision=False)[-1]["content"]))


if __name__ == "__main__":
    unittest.main()
