"""说出口的密码、验证码、卡号、证件号不留底：对话记录、操作记录、打印进日志的都抹掉；平常话一个字不动。这里的号码和密码都是编的。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as N
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fast_chat  # noqa: E402
import history  # noqa: E402
import housekeeper  # noqa: E402
from desktop import hush  # noqa: E402
from desktop.protocol import ActionCommand  # noqa: E402

# (他说的, 不许留下的)
HIDE = (
    ("密码是 hunter2abc", "hunter2abc"), ("名字叫夕阳，密码是 hunter2abc", "hunter2abc"), ("密码 hunter2abc", "hunter2abc"), ("密码hunter2", "hunter2"), ("密码就是 abc 123", "123"),
    ("我的密码是芝麻开门", "芝麻开门"), ("口令是芝麻开门", "芝麻开门"), ("把密码改成 Qwerty!9", "Qwerty"), ("密码那一栏填 abcd1234", "abcd1234"), ("在密码框里输入 abcd1234", "abcd1234"),
    ("输入密码 123456，然后点登录", "123456"), ("密码应该是 a b c 1 2 3", "a b c"), ("用 hunter2 当密码", "hunter2"), ("把 abc123 填到密码里", "abc123"), ("验证码是八三二一五五", "八三二一五五"),
    ("验证码 8 3 2 1", "8 3 2 1"), ("验证码：883215", "883215"), ("8832 是验证码", "8832"), ("验证码收到了，是 883215", "883215"), ("验证码是 83，21，55", "21"), ("短信验证码八三二幺", "八三二幺"),
    ("银行卡号 6222 0212 3456 7890 123", "3456"), ("我的银行卡号是六二二二零二一二三四五六七八九", "六二二二"), ("卡号是6222021234567890123", "6222021234567890123"),
    ("身份证号是 11010119900307123X", "110101"), ("身份证填110101199003071234", "110101199003071234"), ("身份证 110101 1990 0307 1234", "0307"),
    ("110101199003071234", "110101199003071234"), ("帮我记一下 4111 1111 1111 1111", "4111"), ("一一零一零一一九九零零三零七一二三四", "九九零"), ("护照号 E12345678", "E12345678"),
    ("my password is hunter2abc", "hunter2abc"), ("password: s3cret!", "s3cret"), ("the pin is 4821", "4821"), ("change my password to correcthorse", "correcthorse"),
    ("the verification code is 883 215", "215"), ("密钥是 sk-abcdef0123456789", "sk-abc"), ("用 sk-abcdef0123456789 这把", "sk-abc"), ("支付密码六个八，就是888888", "888888"),
    ("密码\u3000１２３４５６", "１２３４５６"), ("登录密码为Abc@2024", "Abc@2024"), ("密码设成“你好世界”", "你好世界"), ("cvv 四八二一", "四八二一"), ("密码是我生日 19980305", "19980305"), ("密码admin", "admin"),
    ("微信的密码是wx778899别告诉别人", "wx778899"), ("安全码 123，有效期", "123"),
)
# 没带出内容的，一个字不动
KEEP = (
    "密码忘了怎么办", "帮我把密码改一下", "密码是什么", "密码是不是错了", "密码错误", "密码输错了", "打开密码本", "帮我重置密码", "验证码没收到", "验证码是多少", "验证码是发到手机上的", "口令红包怎么领", "这个密码太简单了", "密码必须八位以上", "密码至少要8位",
    "银行卡里还有多少钱", "帮我办一张银行卡", "把身份证复印件发给王老师", "身份证照片在哪个文件夹", "查一下信用卡账单", "信用卡这个月还了多少", "搜一下密码学", "密码锁怎么换电池", "密码输入框在哪", "密码填好了", "密码写在纸上不安全", "把密码写下来", "密码换成功了",
    "密码改成功了", "密码用完了", "密码输入三次就锁了", "密码是谁改的", "打开微信", "给王老师发消息说明天请假", "今天买了三千五百块的东西", "电话是13800138000", "订单号 202612291234567", "明天下午三点二十开会", "我住在 1203 室",
    "iPhone15 多少钱", "打开 4399 小游戏", "播放第 12345 集", "银行卡消费 3500 元", "信用卡 2024 年的账单", "帮我查一下2024年的身份证办理流程", "密码是对的", "忘记密码了", "WiFi密码在路由器背面", "password manager 哪个好用",
    "I forgot my password", "the password is wrong", "reset my password please", "pin 到任务栏", "把微信 pin 住", "一二三四五六七八", "计算 123456 乘以 7890", "邮箱是 abc123@qq.com", "密码我自己输",
    "密码你别管", "在密码那栏停一下", "验证码我来填", "口令听不清", "身份证号怎么查", "身份证丢了，打电话 13800138000 问问", "把验证码页面关掉", "密码改了，打开 4399 看看", "把密码那一栏空着", "2026年12月29日", "圆周率 3.14159265358979",
)


class Words(unittest.TestCase):
    def test_what_he_says_out_loud_is_wiped(self):
        for said, secret in HIDE:
            self.assertNotIn(secret, hush.redact(said), said)

    def test_plain_talk_is_left_alone(self):
        for said in KEEP:
            self.assertEqual(hush.redact(said), said)

    def test_the_rest_of_the_sentence_stays(self):
        self.assertEqual(hush.redact("输入密码 123456，然后点登录"), "输入密码 …，然后点登录")
        self.assertEqual(hush.redact("名字叫夕阳，密码是 hunter2abc，邮箱是 a@b.com"), "名字叫夕阳，密码是 …，邮箱是 a@b.com")

    def test_a_pause_in_the_middle(self):
        now = [0.0]
        n = hush.Notes(lambda: now[0])
        self.assertEqual([n.clean(x) for x in ("密码是", "hunter2abc", "打开微信")], ["密码是", "…", "打开微信"])
        self.assertEqual([n.clean(x) for x in ("验证码是多少？", "八三二一")], ["验证码是多少？", "…"])
        self.assertEqual([n.clean("卡号是"), n.clean("嗯，你说", False), n.clean("6222 0212")], ["卡号是", "嗯，你说", "…"])
        self.assertEqual([n.clean(x) for x in ("帮我重置密码", "打开 4399 小游戏")], ["帮我重置密码", "打开 4399 小游戏"])
        n.clean("密码是")
        now[0] += 60
        self.assertEqual(n.clean("8832 号桌"), "8832 号桌")

    def test_long_text_does_not_hang(self):
        t0 = time.perf_counter()
        for big in ("密码" * 5000, "1 2 3 4 5 6 " * 2000, "a" * 20000, "abc123" * 3000, "密码是，" * 3000, "说明" * 10000):
            hush.redact(big)
        self.assertLess(time.perf_counter() - t0, 5.0)
        for big in ("密码 " + "-".join(["1234"] * 400), "密码 " + "-".join(["1234"] * 400) + "元", "密码忘了，表里是：\n" + "312.50 元\n" * 400, "密钥 " + "-".join(["ab12cd"] * 300)):      # 粘进来的恢复码、表格
            t0 = time.perf_counter()
            hush.redact(big)
            self.assertLess(time.perf_counter() - t0, 1.0, big[:20])
        self.assertNotIn("8822", hush.redact("验证码是 882213 点一下确定"))


class Files(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name) / "history"
        p = mock.patch.dict(os.environ, {"AV_HISTORY_DIR": str(self.dir)})
        p.start()
        self.addCleanup(p.stop)

    def written(self) -> str:
        return "".join(p.read_text("utf-8") for p in self.dir.glob("*"))

    def test_the_conversation_record(self):
        told = []
        h = history.HistoryStore(self.dir, on_change=lambda kind, it: told.append(it["text"]))
        h.add("user", "名字叫夕阳，密码是 hunter2abc")
        h.add("agent", "填好了，验证码是多少？")
        h.add("user", "883215")
        h.add("user", "打开微信")
        for text in (self.written(), h.markdown(), str(h.query()), "".join(told)):
            self.assertNotIn("hunter2abc", text)
            self.assertNotIn("883215", text)
            self.assertIn("名字叫夕阳", text)
            self.assertIn("打开微信", text)

    def test_the_operation_record(self):
        rep = N(route="planner", rounds=1, done="验证码 883215 填好了", errors=["密码是 hunter2abc 没打进去"], parse_errors=[["密码 hunter2abc", "未知命令"]], dropped=[], extra={}, timing={},
                results=[N(command=ActionCommand("think", text="他的密码是 hunter2abc"), status="executed", detail="卡号 6222021234567890123")])
        fast_chat._trace_desktop("密码填 hunter2abc", "在密码框输入 hunter2abc", rep, "密码是 hunter2abc，写好了")
        got = self.written()
        for secret in ("hunter2abc", "883215", "6222021234567890123"):
            self.assertNotIn(secret, got)
        self.assertIn("填好了", got)

    def test_what_was_typed_is_only_counted(self):
        rep = N(route="planner", rounds=1, done="写了「明天下午三点开会」", errors=[], parse_errors=[['type "明天下午三点开', "引号没完"]], dropped=['type "110101'], extra={}, timing={},
                results=[N(command=ActionCommand("type", x=1, y=1, text="明天下午三点开会", label="正文"), status="executed", detail="已输入 明天下午三点开会"),
                         N(command=ActionCommand("type", x=1, y=1, text="110101199003071234", label="身份证号"), status="executed", detail=""),
                         N(command=ActionCommand("type", x=1, y=1, text="8832"), status="executed", detail="8832"),
                         N(command=ActionCommand("click", x=5, y=6, label="发送"), status="executed", detail="")])
        fast_chat._trace_desktop("填一下表", "填一下表", rep, "好了")
        got = json.loads(self.written())
        self.assertEqual([s[0] for s in got["steps"]], ['type "明天…（8 字）"', 'type "…（18 字）"', 'type "…（4 字）"', "click 5 6 〔发送〕"])
        for secret in ("下午三点", "110101", "8832"):
            self.assertNotIn(secret, self.written())
        self.assertIn("引号没完", self.written())

    @unittest.skipIf(os.name == "nt", "Windows 上靠用户目录自己的权限")
    def test_other_users_of_this_computer_cannot_read_them(self):
        history.HistoryStore(self.dir).add("user", "你好")
        fast_chat._trace_desktop("看猫", "看猫", None, "好了")
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual({p.stat().st_mode & 0o777 for p in self.dir.iterdir()}, {0o600})
        with mock.patch.object(history, "DEFAULT_DIR", self.dir):      # 旧版建的：文件夹收紧，里面的旧文件不碰
            self.dir.chmod(0o755)
            history.HistoryStore(self.dir).add("user", "你好")
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o700)
        self.dir.chmod(0o755)      # 他自己指的文件夹：权限不动
        history.HistoryStore(self.dir).add("user", "你好")
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o755)

    def test_the_operation_record_goes_when_he_set_the_days(self):
        self.dir.mkdir()
        names = ("2025-01-01.jsonl", "2025-01-01.md", "desktop-2025-01-01.jsonl", time.strftime("desktop-%Y-%m-%d.jsonl"), "prefs.json", "desktop-notes.jsonl", "my-2025-01-01.jsonl")
        left = lambda: {p.name for p in self.dir.iterdir()}      # noqa: E731
        fill = lambda: [(self.dir / n).write_text("{}", "utf-8") for n in names]      # noqa: E731
        rest = set(names[3:])
        fill()
        housekeeper.Housekeeper(history_dir=self.dir, tmp_dir=self.dir, history_keep_days=30).run_once()
        self.assertEqual(left(), rest)
        fill()
        with mock.patch.dict(os.environ):
            os.environ.pop("AV_HISTORY_KEEP_DAYS", None)
            h = housekeeper.Housekeeper(history_dir=self.dir, tmp_dir=self.dir)
        h.run_once()
        self.assertEqual([housekeeper.chosen(d) for d in (None, 30, 7, 0)], [None, None, 7, 0])      # 1.0.1 会把默认的 30 存进设置：升级上来不算他定的
        self.assertEqual(left(), rest | {names[2]})      # 天数他没定过：对话记录照旧默认 30 天，操作记录不动
        h.keep(0)
        h.run_once()
        self.assertEqual(left(), rest | {names[2]})      # 0 是一直留着
        h.keep(7)
        h.run_once()
        self.assertEqual(left(), rest)

    def test_the_log(self):
        class Client:
            said = ["名字叫夕阳，密码是 hunter2abc", "验证码是", "883215"]

            def __init__(self, *a):
                pass

            def call(self, path, body=None, timeout=0):
                if path != "/listen":
                    return {}
                if not self.said:
                    raise KeyboardInterrupt
                return {"text": self.said.pop(0)}

            def close(self):
                pass

        done = {"reply": "密码是 hunter2abc，记下了", "metrics": {}, "instant": True, "first_clause_ms": 0, "total_ms": 0}
        out, brain = io.StringIO(), fast_chat.FastVoiceBrain
        with mock.patch.dict(os.environ, {"AV_CHILD": "1"}), mock.patch.object(fast_chat, "LocalAVClient", Client), mock.patch.object(fast_chat.HeadStart, "start", lambda s: s), mock.patch.object(fast_chat.usage, "start", lambda *a, **k: None), \
                mock.patch.object(brain, "handle_turn", lambda *a, **k: dict(done)), mock.patch.object(brain, "learn_when_idle", lambda *a: None), contextlib.redirect_stdout(out):
            fast_chat.run_loop(fast_chat.FastChatConfig(model="m", base_url="http://127.0.0.1:9/v1", api_key="", desktop_enabled=False))
        self.assertIn("你：名字叫夕阳", out.getvalue())
        self.assertIn("我（秒通道）", out.getvalue())
        for secret in ("hunter2abc", "883215"):
            self.assertNotIn(secret, out.getvalue())


if __name__ == "__main__":
    unittest.main()
