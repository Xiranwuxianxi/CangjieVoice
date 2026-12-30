"""翻他真实用过的记录找出来的毛病：每条都拿该改的、不该动的两边一起考，三种电脑都走一遍。电脑、模型都是假的，句子都是编的。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
import urllib.parse
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))
import fast_chat  # noqa: E402
import reword  # noqa: E402
from desktop import chat, longjob, phonetic  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop.scene import Scene, TabInfo, WindowInfo  # noqa: E402
from tests import test_page  # noqa: E402
from tests.test_short import Brain, Page, page_runner  # noqa: E402

KINDS = (Platform.MACOS, Platform.WINDOWS, Platform.LINUX)
NAMES = {Platform.MACOS: ("Safari", "WeChat", "TextEdit"), Platform.WINDOWS: ("chrome.exe", "Weixin.exe", "notepad.exe"), Platform.LINUX: ("google-chrome", "wechat", "gnome-text-editor")}


def lines(text):
    return [x.strip() for x in text.strip().splitlines()]


class Desk(FakeBackend):
    """最前面是浏览器，开着四页；后面还有一个聊天窗口、一个记事本。关了就真的没了。deaf：头几下关闭快捷键没反应。"""

    def __init__(self, plat, deaf=0, listed=True, front=0):
        web, chat, note = NAMES[plat]
        self.wins = [[11, "", web], [22, "微信", chat], [33, "购物单", note]]
        self.wins = self.wins[front:] + self.wins[:front]
        self.pages, self.gone, self.deaf, self.listed = ["天气", "菜谱", "地图", "新闻"], [], deaf, listed
        super().__init__(1400, 900, platform=plat, process_name=web, window_title="天气", elements=[])

    def name(self, w):
        return (self.pages[0] if self.pages else "") if w[0] == 11 else w[1]

    def foreground_info(self):
        return (self.name(self.wins[0]), self.wins[0][2]) if self.wins else ("", "")

    def scene(self):
        if not self.listed:
            return None
        return Scene([WindowInfo(i + 1, w[0], self.name(w), w[2], foreground=i == 0) for i, w in enumerate(self.wins)],
                     [TabInfo(i + 1, 11, t, i, i == 0, "W1") for i, t in enumerate(self.pages)])

    def close_tab(self, tab):
        self.pages.remove(tab.name)
        self.gone.append(tab.name)
        return True

    def select_tab(self, tab):
        return True

    def window_op(self, win, op):
        if op in ("close", "quit"):
            self.gone.append(win.title)
            self.wins = [w for w in self.wins if w[0] != win.hwnd]
        return True

    def _apply(self, cmd, mode):
        if cmd.verb == "press" and cmd.keys[-1] in ("w", "f4", "q"):
            if self.deaf:
                self.deaf -= 1
            elif self.wins and self.wins[0][0] == 11 and len(self.pages) > 1:
                self.gone.append(self.pages.pop(0))
            elif self.wins:
                self.gone.append(self.wins.pop(0)[1])
        return "ok"


def closes(said, *rounds, **k):
    b = Desk(**k)
    r = DesktopRunner(b, planner=FakePlanner([x + "\n" for x in rounds] + ['done "弄好了"\n'] * 4), mode="drive", input_guard_ms=0, max_rounds=len(rounds) + 1, text_first="off",
                      cursor=False, confirm=lambda *_: True)
    r.page_wait_s = r.look_wait_s = 0.02
    # 只考模型那条路上的数量核对：本机规则先办掉的，本来就只关一个
    r._window_fast = r._tab_fast = lambda *a: None
    return b, r.run(said)


class CloseOne(unittest.TestCase):
    ONE = lines("""
        把这页关掉
        关掉现在这页
        帮我把这个标签页关了呗
        那个，嗯，就是，关掉现在这页，然后看看下面有什么
        我都说了把这页关掉
        都几点了，把这个窗口关了吧
        把第三个标签页关一下
        这一页不要了，换下一个看看
        把那个叉掉
        把刚才打开的那个网页关掉
        把菜谱那个页面关了
        你先把这个关了，然后帮我看看天气怎么样
        呃你把那个，把那个页面，关掉，关掉现在这页，我们继续
        我说把这页关掉
        看完了，关掉吧
        这个视频看完了把它关了
        不是让你关微信，是把这个网页关掉
        把右边那个窗口关掉，左边的别关
        把广告那个窗口叉掉
        把这个窗口关了我要睡觉了
        那这页没用了你关一下
        关一下这个页面，然后跟我说说新闻
    """)
    MANY = lines("""
        关掉这三个
        全关了
        都关了吧
        把这几个标签页都关掉
        把所有窗口关掉
        其他的标签页帮我关掉
        除了这个别的都关了
        把剩下的关了
        这三个标签页，帮我关了
        一个一个给我关掉
        一直关到只剩最后一页
        把没用的标签页清理一下
        把这些网页关了
        只留这一个，别的叉掉
        挨个关掉
        把淘宝的那几页全关了
        左边三个窗口关了
        统统关掉
        把那些没看的网页都给我关了
        开着的窗口全部关闭
        后面那三页关掉吧
    """)

    def test_one_means_one(self):
        """真实出过的错：一句又长又断的话里夹着“关掉现在这页”，关掉了七个窗口和标签页。"""
        for plat in KINDS:
            key = "cmd+w" if plat is Platform.MACOS else "ctrl+w"
            for said in self.ONE:
                for rounds in (("press %s\npress %s\npress %s\nclose W2" % (key, key, key),), ("press " + key, "press " + key, "close W2"), ("close T1", "close T2", "close W2")):
                    with self.subTest(plat=plat.value, said=said, rounds=rounds):
                        b, rep = closes(said, *rounds, plat=plat)
                        self.assertEqual(len(b.gone), 1, b.gone)
                        if rep.route == "planner":      # 本机规则一下就办完的，没有第二下可问
                            self.assertRegex(rep.done, "也要关掉吗？$")

    def test_many_means_many(self):
        for plat in KINDS:
            key = "cmd+w" if plat is Platform.MACOS else "ctrl+w"
            for said in self.MANY:
                with self.subTest(plat=plat.value, said=said):
                    b, rep = closes(said, "press " + key, f"press {key}\npress {key}", plat=plat)
                    self.assertEqual((b.gone, rep.done), (["天气", "菜谱", "地图"], "弄好了"))

    def test_as_many_as_he_named(self):
        for plat in KINDS:
            for said, n in (("关掉微信和记事本", 2), ("把微信关了，再把记事本关了", 2), ("这个关掉，那个也关了", 2), ("把微信、记事本、浏览器关了", 3), ("关掉微信然后关掉记事本", 2)):
                with self.subTest(plat=plat.value, said=said):
                    b, rep = closes(said, "close W3", "close W2", "close W1", plat=plat)
                    self.assertEqual(len(b.gone), n, b.gone)

    def test_one_that_did_not_close_is_tried_again(self):
        """头一下没关掉，换个办法再关还是同一个，不许多问；列不出窗口的电脑上按次数算。"""
        for plat in KINDS:
            key = "alt+f4" if plat is not Platform.MACOS else "cmd+w"
            b, rep = closes("那个，把现在这页关掉", "press " + key, "press " + key, plat=plat, deaf=1)
            self.assertEqual((b.gone, rep.done), (["天气"], "弄好了"))
            b, rep = closes("那个，把现在这页关掉", "press " + key, "press " + key, plat=plat, listed=False)
            self.assertEqual(len(b.gone), 1)
            self.assertRegex(rep.done, "也要关掉吗？$")

    def test_yes_closes_the_one_it_asked_about(self):
        for plat in KINDS:
            for said, left in (("对", 2), ("关吧", 2), ("要的", 2), ("不用", 3)):
                with self.subTest(plat=plat.value, said=said):
                    b = Desk(plat)
                    r = DesktopRunner(b, planner=FakePlanner(["close T1\nclose T2\n", 'close T1\ndone "关掉了。"\n']), mode="drive", input_guard_ms=0, max_rounds=1, text_first="off", cursor=False, confirm=lambda *_: True)
                    r._window_fast = r._tab_fast = lambda *a: None
                    me = Brain(r)
                    self.assertIn("「菜谱」也要关掉吗", me.turn("那个，把现在这页，关掉，我们接着看")["reply"])
                    del r._window_fast, r._tab_fast
                    self.assertEqual(me.turn(said)["reply"], "关掉了。" if left == 2 else "好，留着。")
                    self.assertEqual(len(b.pages), left, (b.gone, b.log))


CHATS = {Platform.MACOS: ("WeChat", "QQ", "Lark"), Platform.WINDOWS: ("Weixin.exe", "QQ.exe", "DingTalk.exe"), Platform.LINUX: ("wechat", "qq", "telegram-desktop")}


def chats(said, *rounds, plat=Platform.MACOS, proc="WeChat", title="工作群", elements=()):
    """眼前是聊天窗口，模型照这几轮回答时，真正做出去的是什么。"""
    b = FakeBackend(1400, 900, platform=plat, process_name=proc, window_title=title, elements=list(elements))
    log = []
    b._apply = lambda cmd, mode: (log.append(cmd.to_dsl()), "ok")[1]
    r = DesktopRunner(b, planner=FakePlanner([x + "\n" for x in rounds] + ['done "弄好了"\n'] * 3), mode="drive", input_guard_ms=0, max_rounds=len(rounds) + 1, text_first="off",
                      cursor=False, confirm=lambda *_: True)
    r.page_wait_s = r.look_wait_s = 0.02
    return log, r.run(said), r


class SendOnlyWhenTold(unittest.TestCase):
    LINE = "这个问题的答案是什么呢"
    NOT = lines("""
        把字调大一点我看不清
        往上翻翻昨天那段
        第三个问题那儿
        给观众讲明白我的想法
        我得给大家讲清楚这件事
        给孩子讲个故事
        那个头像点一下
        这个群好吵啊
        聊天记录里找一下发票
        上个月谁给我发过地址来着
        他刚才发了什么图
        最上面那条让我瞅瞅
        再吸进去一点
        今天开发进度怎么这么慢
        这人老发表情包
        昨天说的那个时间在哪儿
        我跟你讲哦，那家面馆真不错
        沙发往左边挪一挪
        把群公告调出来
        这条先别回我再想想
        问题出在哪一步
        发现新版本了没
    """)
    YES = lines("""
        给小王发一句我路上堵车
        回他就说好的收到
        告诉小雨钥匙放门口了
        问问老张明天几点集合
        在群里说一下今晚的会取消了
        帮我回个消息语气客气点
        跟妈说一声我不回去吃了
        通知一下大家周五带身份证
        就回两个字可以
        替我跟老张道个歉
        跟他讲钱我转过去了
        回复一下呗说我考虑两天
        催一下小王方案啥时候给
        替我在那儿打上我到楼下了然后回车
        在这个框里写上明天有课然后发送
        喊小李下楼拿快递
        让小王明天把电脑带来
        艾特所有人开会了
        祝他生日快乐
        把刚才那句发出去
        跟客服聊两句问能不能退
        tell him I am on my way
        约小雨周六吃火锅
    """)

    def test_not_told_to_send_is_asked(self):
        """真实出过的错：想看聊天里的第三个问题、旁边人的一句闲话，它都在输入框里打了字按了回车。"""
        for plat in KINDS:
            for i, said in enumerate(self.NOT):
                for rounds in ((f'click 700 850 "输入框"\ntype "{self.LINE}"\npress enter',), (f'type "{self.LINE}"', "press enter"), (f'type "{self.LINE}"', 'click 900 850 "发送"'), (f'type "{self.LINE}\\n"',)):
                    with self.subTest(plat=plat.value, said=said, rounds=rounds):
                        log, rep, _ = chats(said, *rounds, plat=plat, proc=CHATS[plat][i % 3])
                        self.assertEqual([x for x in log if "enter" in x or "发送" in x or "\\n" in x], [])
                        self.assertEqual(rep.done, f"要把「{self.LINE}」发出去吗？")

    def test_told_to_send_just_sends(self):
        for plat in KINDS:
            for i, said in enumerate(self.YES):
                with self.subTest(plat=plat.value, said=said):
                    log, rep, _ = chats(said, 'click 700 850 "输入框"\ntype "好的我知道了"\npress enter', plat=plat, proc=CHATS[plat][i % 3])
                    self.assertEqual((log[-1], rep.done), ("press enter", "弄好了"))

    def test_looking_for_a_name_is_not_sending(self):
        """在搜索框里打一个名字按回车，不是发消息；别的软件里按回车也不归这条管。"""
        for plat in KINDS:
            for said, answer in (("打开考研群", 'click 100 60 "搜索"\ntype "考研群"\npress enter'), ("帮我找小雨", 'press ctrl+f\ntype "小雨"\npress enter'),
                                 ("翻翻有没有合同", 'click 100 60 "搜索聊天记录"\ntype "合同"\npress enter'), ("把备注改成小王二号", 'type "小王二号"\npress enter')):
                with self.subTest(plat=plat.value, said=said):
                    self.assertEqual(chats(said, answer, plat=plat, proc=CHATS[plat][0])[0][-1], "press enter")
            self.assertEqual(chats("这一行往下空一格", 'type "第二段"\npress enter', plat=plat, proc="notepad.exe", title="草稿")[0][-1], "press enter")

    def test_talking_to_an_ai(self):
        """跟 AI 聊天的窗口：叫它干活就是要发给它，光看、光念的不是。"""
        for said in ("让它给我列个清单", "帮我想个标题", "西红柿炒蛋要不要放糖呢", "把这段翻译成英文", "接着刚才的继续", "总结一下这篇"):
            self.assertEqual(chats(said, 'type "列个清单"\npress enter', proc="豆包", title="豆包")[0][-1], "press enter", said)
        for said in ("第三个问题那儿", "往上翻一翻昨天那段", "再吸进去一点"):
            for proc, title in (("豆包", "豆包"), ("chrome.exe", "新对话 - ChatGPT - Google Chrome")):
                self.assertIn("发出去吗", chats(said, f'type "{self.LINE}"\npress enter', proc=proc, title=title)[1].done or "", (said, proc))

    def test_yes_sends_it(self):
        for said, sent in (("对", True), ("发吧", True), ("发", True), ("可以", True), ("不用", False), ("别发", False)):
            with self.subTest(said=said):
                log, _, r = chats("先占个位")
                me = Brain(r)
                r.planner = FakePlanner([f'type "{self.LINE}"\npress enter\n', 'press enter\ndone "发了。"\n'])
                self.assertEqual(me.turn("第三个问题那儿")["reply"], f"要把「{self.LINE}」发出去吗？")
                reply = me.turn(said)["reply"]
                self.assertEqual("press enter" in log, sent, log)
                self.assertEqual(reply, "发了。" if sent else "好，没发，字还在框里。")

    def test_explaining_is_not_a_message(self):
        for said in ("给观众讲明白我的想法", "给大家讲清楚这个方案", "给孩子讲故事", "给孩子讲个故事", "给我妈讲讲怎么用", "给学生讲一道题", "给他讲解一下这页", "向客户讲透这个方案"):
            self.assertIsNone(chat.parse(said), said)
        for said, who, what in (("给小雨讲，我晚点到", "小雨", "我晚点到"), ("跟老张讲一声我不去了", "老张", "我不去了"), ("给小雨发消息，你好呀", "小雨", "你好呀"), ("跟他说我到了", "", "我到了")):
            got = chat.parse(said)
            self.assertEqual((got.who, got.what), (who, what), said)


class ChatterIsNotALongJob(unittest.TestCase):
    NOISE = lines("""
        再靠近再再轻轻眨个眼再挪一下
        先放一点盐然后翻炒两下再倒点水盖上盖
        左脚往前迈一步然后蹲下再慢慢站起来
        你先往前走然后左拐再走两百米就到了
        吸气然后憋住再慢慢吐出来再来一次
        水开了以后下面条然后加青菜再卧个鸡蛋
        他先跑过去然后摔了一跤再爬起来接着跑
        先把头发吹干然后抹点油再拿夹板夹一下
        这个线从下面穿过来然后绕一圈再拉紧
        昨天先去了趟超市然后接孩子再回家做饭
        把肩膀放松然后头往左转再往右转
        先涂底妆然后画眉毛再上一点腮红
        我们先读一遍课文然后讲生词再做练习
        螺丝先别拧死然后把板子对齐再一颗一颗拧紧
        球传给他然后跑到空位再接回来投篮
        面粉先过筛然后打两个蛋再加点牛奶搅匀
        坐稳了然后脚踩住再把安全带系上
        先洗手然后擦干再过来吃饭
        猫先趴在那儿然后伸个懒腰再跳下来
        这一段先弹右手然后弹左手再合起来
        他先哭了一会儿然后睡着了再没醒过
        来跟着我手举高然后弯腰再摸脚尖
    """)
    REAL = lines("""
        打开浏览器然后搜一下天气再把结果复制到备忘录里
        先点开第一个链接然后往下滑到底再点下一页
        把这个文档另存一份然后改个名再发到群里
        先登录网站然后找到我的订单再把发票下载下来
        新建一个表格然后把这几行填进去再保存到桌面
        截个图然后粘贴到文档里再加一行字说明
        先把音量调小然后打开播放器再放第一首
        打开设置然后找到蓝牙再把耳机连上
        把标题加粗然后正文字号调大再全部居中
        盯着这个页面有人回复就告诉我
        一直点下一步直到安装完成
        帮我看着下载进度下完了就打开它
        把这一页的题一直做到交卷为止
        把这张报名表填完
        帮我把这个软件装好
        一直刷新直到出票为止
        每轮自动开始看到结算画面就停下
        把下载文件夹里的图片按月份整理好
        这些照片都按日期改名
        一直翻到最后一页为止把标题都记下来
        把这几张发票的数填进去出现成功提示再结束
        先点右上角的头像然后点设置再把通知关了
    """)

    def runner(self, plat):
        return chats("这句不要紧", 'done "好"', plat=plat)[2]

    def test_chatter_is_not_a_long_job(self):
        """真实出过的错：视频里教人做动作，话里两个“再”，就被当成长活，一直点了好几分钟。"""
        for plat in KINDS:
            r = self.runner(plat)
            for said in self.NOISE:
                with self.subTest(plat=plat.value, said=said):
                    with mock.patch.object(r, "_keep_at_it") as kept:
                        r.planner = FakePlanner(['done "好"\n'] * 3)
                        r.run(said)
                    self.assertFalse(kept.called)
                    self.assertTrue(r.planner.requests)      # 真走到了会不会当长活的那一处

    def test_real_long_jobs_still_last(self):
        for plat in KINDS:
            r = self.runner(plat)
            for said in self.REAL:
                with self.subTest(plat=plat.value, said=said):
                    with mock.patch.object(longjob, "WATCH_S", 0.01), mock.patch.object(r, "_keep_at_it") as kept:
                        r.planner = FakePlanner(['done "好"\n'] * 4)
                        r.run(said)
                    self.assertTrue(kept.called)

    def test_not_sure_is_never_long(self):
        """没把握是不是对它说的：哪怕话里有“一直”，也不许一直做下去。"""
        for unsure in (True, False):
            r = self.runner(Platform.MACOS)
            r.unsure = unsure
            with mock.patch.object(r, "_keep_at_it") as kept:
                r.planner = FakePlanner(['done "好"\n'] * 3)
                r.run("一直点下一步直到安装完成")
            self.assertEqual(kept.called, not unsure)


class NamesHeSaid(unittest.TestCase):
    """模型把一句话翻成口令时，“打开X”“点击X”“切到X窗口”的 X 得是他提到的。"""
    MADE_UP = (("点四", "点击Sign Up"), ("用我这个呀", "点击Claude"), ("用我这个", "点击Claude"), ("就点这个嘛", "点击设置"), ("把这个打开", "打开微信"), ("看看我存的那些", "点击收藏夹"), ("嗯我知道啦", "点击确定"),
               ("怎么又这样", "点击刷新"), ("你先等等", "打开微信"), ("这个颜色挺好看", "点击Sign Up"), ("孩子快放学了", "打开日历"), ("有点冷", "打开设置"), ("我去倒杯水", "切到微信窗口"), ("那边是谁呀", "点击Profile"), ("算了不管它", "点击取消"),
               ("你试试看", "点击Start"), ("真好听", "打开浏览器"), ("哪有这种道理", "点击帮助"), ("我就说嘛", "点击Next"), ("别着急", "打开记事本"), ("点三", "点击下一步"), ("他们都走了", "切到Excel窗口"), ("进这个", "点击GitHub"), ("开那个", "打开Finder"))
    HIS_OWN = (("我想用一下计算器", "打开计算器"), ("看看我以前看过的那些", "点击观看历史"), ("改特哈布", "点击GitHub"), ("我要用改特哈布", "点击GitHub"), ("看看我收藏的那些", "点击收藏夹"), ("去注册", "点击Sign Up"), ("登录呗", "点击Log in"),
               ("设置在哪儿", "点击Settings"), ("我想听歌", "打开音乐"), ("去油管看看", "打开YouTube"), ("上谷歌瞧瞧", "打开Google"), ("点下在", "点击下载"), ("那个微信给我弄出来", "打开微信"), ("想上网", "打开浏览器"), ("excel走一个", "打开Excel"),
               ("回表格那儿去", "切到表格窗口"), ("来个地图看看路", "打开地图"), ("讨论那块儿", "点击Discuss"), ("我要发邮件", "打开邮箱"), ("计事本那个窗口调过来", "切到记事本窗口"), ("下一步吧", "点击Next"), ("保存它呀", "点击Save"),
               ("滑到旁边那个桌子上", "切到右边的桌面"), ("声音有点吵", "电脑声音小一点"))

    def test_the_model_cannot_pick_a_name_for_him(self):
        for said, made in self.MADE_UP:
            with self.subTest(said=said, made=made):
                self.assertIsNone(reword.read("做：" + made, said))

    def test_what_he_did_mention_goes_through(self):
        for said, made in self.HIS_OWN:
            with self.subTest(said=said, made=made):
                self.assertEqual(reword.read("做：" + made, said), ("do", made))

    def test_a_made_up_name_is_never_clicked(self):
        """整条路走一遍：翻出来的名字是编的，本机不点它，改去看着屏幕办。"""
        for plat in KINDS:
            for said, made, clicks in (("用我这个呀", "点击Claude", 0), ("用一下克劳德呀", "点击Claude", 1)):
                with self.subTest(plat=plat.value, said=said):
                    b = Page("首页", "Claude", "稍后再看")
                    b.platform = plat
                    r, p = page_runner(b, *['done "看过了"\n'] * 3)
                    me = Brain(r, f"做：{made}\n")
                    me.turn(said)
                    self.assertEqual((len(me.sent), sum("click" in x for x in b.log), bool(p.requests)), (1, clicks, not clicks), b.log)


VIDEO, NEWS = "猫咪大战 - YouTube - Google Chrome", "新闻首页 - Google Chrome"


def watching(plat, title):
    b = FakeBackend(1400, 900, platform=plat, process_name="chrome.exe", window_title=title)
    b.scene = lambda: Scene([WindowInfo(1, 11, b.window_title, b.process_name, foreground=True)], [])
    r = DesktopRunner(b, planner=FakePlanner(['done "看了看。"\n'] * 8), mode="drive", input_guard_ms=0, max_rounds=2, text_first="off", cursor=False, confirm=lambda *_: True)
    r.page_wait_s = r.look_wait_s = 0.02
    return b, r, Brain(r)


class OutOfFullScreen(unittest.TestCase):
    OUT = lines("""
        退出
        退出吧
        退出来
        退出来吧
        退出去
        退出一下
        帮我退出
        给我退出来
        好了退出
        行了，退出吧
        看完了，退出
        嗯，退出
        你退出来吧
        先退出来
        快退出
        退回来
        退回去吧
        出来吧
        缩回去
        变回来
        再缩回去吧
        退出。
    """)
    OTHER = lines("""
        退出微信
        退出这个软件
        退出登录
        退出账号
        把浏览器退出
        退出这个群
        怎么退出
        他退出比赛了
        出来吃饭
        退货怎么弄
        返回
        退出编辑
        退出会议
        退出当前账号
        退一步讲
        先别退出
        不要退出
        退出安全模式怎么弄
        什么时候退出的
        从这个页面退出
        退钱给我
        退出语音
    """)

    def test_just_out_leaves_full_screen(self):
        """真实出过的错：刚替他把视频全屏，他说“退出”，去问模型，按了键还反问一句。"""
        for plat in KINDS:
            for said in self.OUT:
                with self.subTest(plat=plat.value, said=said):
                    b, r, me = watching(plat, VIDEO)
                    me.turn("全屏")
                    me.turn(said)
                    self.assertEqual((b.log, r.planner.requests), (["drive:press f", "drive:press esc"], []))
            b, r, me = watching(plat, NEWS)      # 普通网页：进去按哪个键，出来还按那个
            me.turn("全屏")
            me.turn("退出")
            self.assertEqual((len(b.log), b.log[0], r.planner.requests), (2, b.log[1], []))

    def test_other_exits_are_not_touched(self):
        for plat in KINDS:
            b, r, me = watching(plat, VIDEO)
            for said in self.OTHER:
                with self.subTest(plat=plat.value, said=said):
                    r._full = (time.monotonic(), "chrome.exe")
                    self.assertEqual(r._out_of_full(said), said)
                    self.assertIsNotNone(r._full)

    def test_only_when_it_made_it_full(self):
        """没替他全屏过、已经退出来了、换到别的软件了：“退出”还照原来的办。"""
        for plat in KINDS:
            for before, elsewhere in (((), False), (("全屏", "退出全屏"), False), (("全屏", "退出"), False), (("全屏",), True)):
                with self.subTest(plat=plat.value, before=before, elsewhere=elsewhere):
                    b, r, me = watching(plat, VIDEO)
                    for x in before:
                        me.turn(x)
                    if elsewhere:
                        b.process_name, b.window_title = "notepad.exe", "草稿"
                    n = len(b.log)
                    me.turn("退出")
                    self.assertEqual((b.log[n:], len(r.planner.requests) > 0), ([], True))


class QuitItself(unittest.TestCase):
    ITSELF = lines("""
        把自己关掉
        把自己关掉吧
        你先把自己关一下
        你把自己关了吧
        请把自己关闭
        把你自己关掉
        把你自己先关一下
        麻烦你把自己关了
        你可以把自己关掉吗
        行了，你把自己关了吧
        我要开会了，你先把自己关上
        今天就到这儿，你自己退了吧
        你自己关一下
        你自己退出吧
        你自行退出
        关掉你自己
        电脑别关，关你自己就行
        你能不能把自己关一下
        那就把自己退出吧
        你先把自己给关了
        不用你了，把自己关了吧，谢谢
        把自己停掉吧
        你现在把自己退掉
    """)
    NOT = lines("""
        把自己的窗口关掉
        把自己关在房间里
        他把自己关掉了
        把我自己开的那个窗口关了
        把自己写的文档关掉
        你把自己打开的网页关了
        你自己关一下门
        你自己关一下那个窗口
        电脑自己关了
        让它自己关掉
        她把自己关起来了
        把自己的麦克风关掉
        把自己账号退出
        这个软件怎么自己退出了
        我自己关就行
        把灯关掉
        把这个关掉
        退出
        关掉
        把微信关了
        他说要把自己关掉
        自己设置一个定时关闭
        把自己关注的人列出来
        你自己看着关
    """)

    def test_told_to_close_itself(self):
        for said in self.ITSELF:
            with self.subTest(said=said):
                self.assertTrue(fast_chat.quits(said))

    def test_other_things_closing(self):
        for said in self.NOT:
            with self.subTest(said=said):
                self.assertFalse(fast_chat.quits(said))


@unittest.skipUnless(phonetic.table(), "没有读音表")
class SearchTheNameHeMeans(unittest.TestCase):
    """听成了同音的别的字：眼前单独写着、词本里记着那个名字的，搜那个。"""
    SEEN = ("张倩", "李雯静 2 小时前", "欣荷苑站", "首页", "关注", "消息", "林可馨", "陆家嘴", "试验田", "苏慕雨 · 设计师")
    BOOK = {"青山路": "清衫路", "旧": "赵熙媛"}
    SWAP = tuple(x.split(" → ") for x in lines("""
        搜一下张欠 → 搜一下张倩
        搜张茜 → 搜张倩
        帮我搜一下张欠 → 帮我搜一下张倩
        搜索李文静 → 搜索李雯静
        查一下李文静 → 查一下李雯静
        搜一下新荷苑站 → 搜一下欣荷苑站
        搜一下林可心 → 搜一下林可馨
        搜搜林可欣 → 搜搜林可馨
        在B站搜林可心 → 在B站搜林可馨
        百度一下陆家醉 → 百度一下陆家嘴
        搜一下苏木雨 → 搜一下苏慕雨
        搜索苏木雨 → 搜索苏慕雨
        搜一下赵西园 → 搜一下赵熙媛
        搜赵希元 → 搜赵熙媛
        查一查 → 查一查
        搜一下青衫路 → 搜一下清衫路
        搜索清山路 → 搜索清衫路
        搜一下张欠是谁 → 搜一下张倩是谁
        搜一下李文静的作品 → 搜一下李雯静的作品
        搜一下青衫路在哪 → 搜一下清衫路在哪
        去搜一下赵西园吧 → 去搜一下赵熙媛吧
        给我搜林可心的照片 → 给我搜林可馨的照片
    """))
    KEEP = lines("""
        搜一下张倩
        搜一下张三
        搜一下王芳
        搜索李雯静
        搜一下天气
        搜一下附近的饭店
        搜一下红烧肉怎么做
        搜一下陆家嘴
        搜索林可
        搜一下苏州
        搜一下欣荷苑
        打开张欠
        发给张欠
        张欠是谁
        搜一下守夜人
        搜一下 python 教程
        搜一下关东煮
        在B站搜猫
        百度一下今天的新闻
        查一下高铁票
        搜一下赵云
        把张欠关掉
    """)

    def brain(self, seen=SEEN, book=BOOK):
        me = Brain(watching(Platform.MACOS, NEWS)[1])
        me.on_screen, me.words = tuple(seen), dict(book)
        return me

    def test_the_name_on_screen_or_in_the_book(self):
        me = self.brain()
        for said, want in self.SWAP:
            with self.subTest(said=said):
                self.assertEqual(me._same_sound(said)[0], want)

    def test_everything_else_is_searched_as_said(self):
        me = self.brain()
        for said in self.KEEP:
            with self.subTest(said=said):
                self.assertEqual(me._same_sound(said), (said, "", ""))

    def test_two_alike_or_typed_is_left_alone(self):
        self.assertEqual(self.brain(seen=("张倩", "张茜"))._same_sound("搜一下张欠")[0], "搜一下张欠")
        me = self.brain()
        me._was_typed = True
        self.assertEqual(me._same_sound("搜一下张欠")[0], "搜一下张欠")

    def test_the_whole_way(self):
        for plat in KINDS:
            for said, name in (("搜一下张欠", "张倩"), ("搜一下王芳", "王芳")):
                with self.subTest(plat=plat.value, said=said):
                    b, r, me = watching(plat, NEWS)
                    me.on_screen = self.SEEN
                    me.turn(said)
                    self.assertEqual(([urllib.parse.quote(name) in x for x in b.log], r.planner.requests), ([True], []), b.log)


class GoInSeesThePicture(unittest.TestCase):
    """眼前是一页商品。没说名字、只说进去的，头一回问模型就带着截图；看字就够的照旧只给字。"""
    IN = lines("""
        点进去
        进去
        进去看看
        点进去看看
        进去吧
        进里面去
        到里面去
        进到里面去
        点开它进去
        就这个，点进去
        进这个
        进这里面看看
        往里点
        看看里面有什么
        进到仓库里
        进到这里头去
        帮我进一下这个
        那就进去瞧瞧
        嗯，进去
        钻进去看一下
        你点进去呀
        直接进去就行
        进到书架里去
        咱进去瞅瞅
    """)
    WORDS = lines("""
        点开清风原木纸巾
        打开那个手帕纸
        洗洁精多少钱
        进去以后把声音关小
        怎么进不去呀
        把这个文件放进去
        把名字填进去
        他们都进去了
        把这几个加进去
        进入清风原木纸巾
        点进清风原木纸巾里
        这页说的是什么
        哪个最便宜
        有没有抽纸
        点一下销量
        按销量排一下
        把图片拖进去
        再混进去一点
        他进去过没有
        刚才进来的那个人是谁
        把钱存进去
        最近怎么样
    """)

    def test_pointing_and_going_in_gets_the_picture(self):
        """真实出过的事：说“点进去”，头一轮只给文字，模型回一句“我要看图”，白等一秒多。"""
        for plat in KINDS:
            for said, sees in [(x, True) for x in self.IN] + [("哪个最便宜", False), ("有没有抽纸", False)]:
                with self.subTest(plat=plat.value, said=said):
                    s = test_page.Screen()
                    s.platform = plat
                    r, p = test_page.runner(s, *['done "看过了。"\n'] * 4)
                    r.run(said)
                    self.assertEqual(p.requests[0].vision is not False, sees)      # False：这一轮只给文字，不带截图

    def test_words_are_still_enough(self):
        pg = test_page.page.analyze(test_page.frame(test_page.Screen()), test_page.shop())
        for said in self.WORDS:
            with self.subTest(said=said):
                self.assertNotEqual(DesktopRunner._needs_picture(said, pg, []), "in")


if __name__ == "__main__":
    unittest.main()
