"""词典：一次加一批、按行业打开的词包。纯离线，不用识别模型。"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import asr_homophone  # noqa: E402
import asr_names  # noqa: E402
import engine  # noqa: E402
import heard  # noqa: E402
import server  # noqa: E402
import settings_store  # noqa: E402
import wordbook  # noqa: E402
from settings_store import SettingsError, SettingsStore  # noqa: E402

BOOK = len(heard.pinyin()) > 1000 and asr_homophone.shared().load()
need_book = unittest.skipUnless(BOOK, "没下载读音词典")


@need_book
class BatchTests(unittest.TestCase):
    def test_says_what_was_taken_and_why_not(self):
        r = wordbook.take("1. 图鸭\n- 甘特图\n会议\n图芽=图鸭\n公里=功力\n云=运\na=b=c\n密码=123\n今天去吃饭吧，好不好\n塔比特\tTabbit\n图鸭\n12345\n\n=x", {"廖云": "药灵"})
        self.assertEqual(r["added"], ["图鸭", "甘特图", "图芽=图鸭", "功力", "塔比特=Tabbit"])
        self.assertEqual(r["words"], {"廖云": "药灵", "图鸭": "图鸭", "甘特图": "甘特图", "图芽": "图鸭", "功力": "功力", "塔比特": "Tabbit"})
        why = {x["line"]: x["why"] for x in r["skipped"]}
        self.assertEqual(set(why), {"会议", "云=运", "a=b=c", "密码=123", "今天去吃饭吧，好不好", "图鸭", "12345", "=x"})
        self.assertTrue(all(why.values()))
        self.assertIn("平常", why["会议"])
        self.assertEqual([x["line"] for x in r["notes"]], ["公里=功力"])      # “公里”是平常的词：不拿它去换别的字
        settings_store._validate_hotwords(r["words"])

    def test_full_list_says_so(self):
        r = wordbook.take("\n".join(f"图{chr(0x4e00 + i)}鸭" for i in range(heard.MAX_KEEP + 5)))
        self.assertEqual(len(r["words"]), heard.MAX_KEEP)
        self.assertIn("满了", r["skipped"][-1]["why"])

    def test_limit_is_the_same_everywhere(self):
        ok = {f"错{i}字": f"对{i}字" for i in range(heard.MAX_KEEP)}
        s = SettingsStore(None, persist=False)
        s.update({"hotwords": ok})
        with self.assertRaises(SettingsError):
            s.update({"hotwords": {**ok, "多一": "个字"}})
        self.assertLessEqual(len(heard.merge(ok, "青茶山爱抚", "青茶山IF", lambda w: False)), heard.MAX_KEEP)

    def test_fluent_speech_is_left_alone(self):
        """名单一长，总有名字碰巧跟半句正常话同音：读得通的、会切开一个词的，都不换；真听错的照样换。"""
        words = {w: w for w in ("乐宫钟", "利亚斯", "师伯李", "苏晏舟", "林疏桐")}
        fix = lambda t: heard.apply(t, words, heard.pinyin(), heard.common_word)      # noqa: E731
        for t in ("展览大大地吸引了公众的注意", "澳大利亚是大洋洲最大的国家", "啤酒瓶是玻璃做的"):
            self.assertEqual(fix(t), t)
        self.assertEqual(fix("把这个发给苏宴周"), "把这个发给苏晏舟")
        self.assertEqual(fix("昨天我看到林书童了"), "昨天我看到林疏桐了")

    def test_long_list_costs_little(self):
        """登记满了，每句话也只多几毫秒：先按第一个音筛。"""
        words = {f"{a}{b}鸭": f"{a}{b}鸭" for a in "图涂徒突秃屠" for b in (chr(0x4e00 + i) for i in range(400))}
        words = dict(list(words.items())[:heard.MAX_KEEP])
        text = "我想问一下携程怎么用然后帮我把这个文档发给王老师看一下好不好"
        heard.apply(text, words, heard.pinyin(), heard.common_word)
        t = time.perf_counter()
        for _ in range(10):
            self.assertEqual(heard.apply(text, words, heard.pinyin(), heard.common_word), text)
        self.assertLess((time.perf_counter() - t) / 10, 0.05)


class PackTests(unittest.TestCase):
    def test_off_by_default_and_checked(self):
        s = SettingsStore(None, persist=False)
        self.assertEqual(s.get("word_packs"), [])
        self.assertEqual(wordbook.words(s.get("word_packs")), ())
        some = list(wordbook.PACKS)[:2]
        s.update({"word_packs": some[::-1]})
        self.assertEqual(s.get("word_packs"), some)
        with self.assertRaises(SettingsError):
            s.update({"word_packs": ["没有这个"]})
        self.assertEqual(settings_store._normalize({"word_packs": ["以前有过的", *some]})["word_packs"], some)      # 以后去掉一个包，设置照样读得进

    def test_words_are_clean_and_not_repeated(self):
        have = {w.lower() for w in (*asr_names.COMMON_NAMES, *asr_names.COMMON_ZH)}
        for k, (name, ws) in wordbook.PACKS.items():
            ws = ws.split("、")
            self.assertTrue(name and len(ws) >= 5, k)
            self.assertEqual(len({w.lower() for w in ws}), len(ws), k)
            self.assertEqual([w for w in ws if w.lower() in have or not asr_names.hotword(w)], [], k)

    def test_every_word_passed_the_exam(self):
        """词包里的词都得在候选表里：考过才收，不能顺手加。"""
        listed = set((ROOT / "tests" / "words" / "candidates.txt").read_text("utf-8").replace("\n", "、").split("、"))
        self.assertEqual([w for w in wordbook.words(list(wordbook.PACKS)) if w not in listed], [])

    def recognizer(self, plain, biased):
        """两遍：不带词包的听成 plain，带词包的听成 biased。"""
        x = engine.XAsr.__new__(engine.XAsr)
        x._vocab, x._homo, x._words, x._own, x._hot = frozenset(), mock.Mock(fix=lambda s: s), (), (), ""
        x._homo.twin.return_value = mock.Mock(fix=lambda s: s)
        x.rec = mock.Mock(create_stream=lambda hotwords: mock.Mock(result=mock.Mock(text=biased if "甘 特 图" in hotwords else plain)))
        return x

    def test_packs_reach_the_recognizer(self):
        x = self.recognizer("什么是干特图", "什么是甘特图")
        self.assertEqual(engine.XAsr.transcribe_raw(x, np.zeros(16000, np.float32)), "什么是干特图")
        x.set_more(("甘特图", "Kimi"), wordbook.command)
        self.assertEqual(engine.XAsr.transcribe_raw(x, np.zeros(16000, np.float32)), "什么是甘特图")
        x.set_more(())
        self.assertEqual(engine.XAsr.transcribe_raw(x, np.zeros(16000, np.float32)), "什么是干特图")

    def test_a_command_is_never_turned_into_another(self):
        """真实出过的错：词包一开，“换一首”听成“买一首”。没听到词包里的词，就用不带词包的那一遍；整句是口令的，听到了也不换。"""
        for plain, biased in (("换一首", "买一首"), ("今天去图书馆", "今天去涂书馆"), ("下一页", "甘特图")):
            x = self.recognizer(plain, biased)
            x.set_more(("甘特图",), wordbook.command)
            self.assertEqual(engine.XAsr.transcribe_raw(x, np.zeros(16000, np.float32)), plain)
        for s in ("换一首", "下一页", "回到桌面", "暂停一下", "快进十秒", "帮我复制一下"):
            self.assertTrue(wordbook.command(s), s)
        self.assertFalse(wordbook.command("打开幂等那个文件"))


class PageTests(unittest.TestCase):
    def test_settings_page_and_route(self):
        page = (ROOT / "app" / "ui" / "settings.html").read_text("utf-8")
        for x in ("/api/settings/words", "bBatchFile", "word_packs: packsOn()", "gb18030"):
            self.assertIn(x, page)
        with tempfile.TemporaryDirectory() as d:
            svc = mock.Mock(port=0)
            svc.settings = SettingsStore(Path(d) / "c.json", persist=True)
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
            svc.port, svc.starting = httpd.server_address[1], False
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
            req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/api/settings/words", json.dumps({"text": "图鸭\n云=运", "words": {"廖云": "药灵"}}).encode(),
                                         {"Content-Type": "application/json"})
            got = json.load(urllib.request.urlopen(req, timeout=10))
        self.assertEqual((got["ok"], got["words"]), (True, {"廖云": "药灵", "图鸭": "图鸭"}))
        self.assertEqual([x["line"] for x in got["skipped"]], ["云=运"])


if __name__ == "__main__":
    unittest.main()
