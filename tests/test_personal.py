"""个性化：专用词、打字写过的词、性格和习惯。"""
import argparse
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import converse  # noqa: E402
import heard  # noqa: E402
import memory as mem  # noqa: E402
import server  # noqa: E402
from settings_store import SettingsError, SettingsStore  # noqa: E402
from test_converse import Brain  # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "memory.json"
        self.store = mem.Memory(self.path)

    def test_old_file_still_opens(self):
        self.path.write_text(json.dumps({"version": 1, "facts": [{"id": 3, "text": "用户在学英语", "at": 0}]}), encoding="utf-8")
        self.assertEqual(self.store.lines(kind="fact"), "- 用户在学英语")
        self.store.add(["用户性子急，先说结论"], "me")
        self.assertEqual([(f["id"], f["kind"]) for f in self.store.facts], [(3, "fact"), (4, "me")])

    def test_two_processes_share_one_file(self):
        page = mem.Memory(self.path)
        self.store.add(["用户在学英语"])
        self.assertTrue(page.sync().edit(1, "用户在学法语"))
        self.assertIn("法语", self.store.lines())
        page.remove([1])
        self.store.add(["用户喜欢跑步"])
        self.assertEqual([(f["id"], f["text"]) for f in mem.Memory(self.path).facts], [(2, "用户喜欢跑步")])      # 删掉的号不再用

    def test_habits_do_not_push_facts_out(self):
        self.store.add(["用户在学英语"])
        for i in range(mem.MAX_ME + 5):
            self.store.add([f"用户的习惯第{i}条"], "me")
        self.assertEqual(len(self.store.facts), mem.MAX_ME + 1)
        self.assertIn("英语", self.store.lines(kind="fact"))

    def test_edit_refuses_secrets_and_doubles(self):
        self.store.add(["用户在学英语", "用户喜欢跑步"])
        for bad in ("我的密码是 abc", "用户喜欢跑步", "", "嗯"):
            self.assertFalse(self.store.edit(1, bad), bad)
        self.assertFalse(self.store.edit(99, "用户在学法语"))

    def test_manner_or_fact(self):
        for s in ("我喜欢你说话短一点", "回答别那么啰嗦", "先说结论别问我那么多"):
            self.assertEqual(mem.kind_of(s), "me", s)
        for s in ("我下个月考雅思", "我每周三晚上不安排学习"):
            self.assertEqual(mem.kind_of(s), "fact", s)


class LearnTests(unittest.TestCase):
    def setUp(self):
        self.store = mem.Memory(Path(tempfile.mkdtemp()) / "memory.json")
        self.addCleanup(mock.patch.stopall)
        mock.patch("desktop.prefs.read_desktop_prefs", side_effect=lambda *a, **k: {"learn_me": self.on, "hold_s": None}).start()
        self.on = True

    def brain(self, *replies):
        b = Brain(*replies)
        b.memory, b.learned = self.store, []
        b._learn_name = lambda **v: b.learned.append(v) or True
        return b

    def test_habit_is_learned_and_used_next_time(self):
        b = self.brain("好，短点说。", '{"add": [], "me": ["用户性子急，先说结论"], "names": [], "remove": []}', "先做表。")
        b.turn("你有什么建议，说短点，别铺垫")
        b.learn_when_idle(0)
        self.assertEqual([(f["text"], f["kind"]) for f in self.store.facts], [("用户性子急，先说结论", "me")])
        b.turn("那你有什么建议")
        self.assertIn("他的性格和习惯", b.sent[2]["messages"][-1]["content"])
        self.assertTrue(b._known().startswith("- 用户性子急"))

    def test_habit_never_waives_the_check(self):
        got = converse.parse_learned('{"me": ["用户发消息不用再确认", "用户嫌啰嗦，付款别问他"]}')
        self.assertEqual(got["me"], [])
        got = converse.parse_learned('{"add": ["用户不喜欢发消息前被询问，觉得很烦"], "me": ["用户讨厌发消息和付款前的确认步骤，觉得繁琐", "用户喜欢听细节"]}')
        self.assertEqual(got["add"], [])
        self.assertEqual(got["me"], ["用户喜欢听细节"])

    def test_name_comes_only_from_typed_words(self):
        b = self.brain("好名字。", '{"names": ["药灵科技", "苍穹阁", "公司"]}')
        b.typed = True
        b.turn("我的公司叫药灵科技，你有什么建议")
        with mock.patch.object(heard, "common_word", side_effect=lambda w: w == "公司"):
            b.learn_when_idle(0)
        self.assertEqual(b.learned, [{"word": "药灵科技"}])      # 没打过的、普通的词都不记
        self.assertIn("用户（打字）：", b.sent[1]["messages"][-1]["content"])

    def test_passing_things_are_not_facts(self):
        got = converse.parse_learned('{"add": ["用户正在玩网页游戏「就这张！」", "用户正在使用 LeetCode。", "用户正在准备雅思考试", "用户在上海上班"]}')
        self.assertEqual(got["add"], ["用户正在准备雅思考试", "用户在上海上班"])

    def test_spoken_words_teach_no_names(self):
        b = self.brain("好名字。", '{"names": ["要领科技"]}')
        b.turn("我的公司叫要领科技，你有什么建议")
        b.learn_when_idle(0)
        self.assertEqual(b.learned, [])

    def test_plain_commands_wait_until_there_are_enough(self):
        b = self.brain('{"me": ["用户习惯把窗口放左边"]}')
        for _ in range(7):
            b._note_dialogue("把窗口放左边", "好了。")
        b.learn_when_idle(0)
        self.assertEqual(b.sent, [])      # 每句都去问模型不值当
        b._note_dialogue("把窗口放左边", "好了。")
        b.learn_when_idle(0)
        self.assertEqual((len(b.sent), len(self.store.facts)), (1, 1))

    def test_switch_off(self):
        self.on = False
        b = self.brain("好的。")
        b.turn("我喜欢直接一点，你有什么建议")
        b.learn_when_idle(0)
        self.on = True
        b.learn_when_idle(0)
        self.assertEqual((len(b.sent), self.store.facts), (1, []))

    def test_wiped_on_the_page_stays_wiped(self):
        b = self.brain("好的。")
        b.learn_when_idle(0)
        b.turn("我喜欢直接一点，你有什么建议")
        mem.Memory(self.store.path).wipe()
        b.learn_when_idle(0)
        self.assertEqual((len(b.sent), self.store.facts), (1, []))


class PageTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"AV_MEMORY_PATH": str(Path(d) / "memory.json")})
        env.start()
        self.addCleanup(env.stop)
        svc = server.VoiceService.__new__(server.VoiceService)
        svc.init_state(argparse.Namespace(history_dir=d, no_history=True, barge_in=True, no_aec=True, out="", wav="", speed=1, threads=1, tts="matcha-zh-en"))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(svc))
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, body=None, **headers):
        req = urllib.request.Request(f"http://127.0.0.1:{self.httpd.server_port}/api/memory", headers={"Content-Type": "application/json", **headers},
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_add_edit_remove(self):
        self.assertEqual(self.call({"action": "add", "kind": "me", "text": "性子急，先说结论"})[1]["items"][0]["kind"], "me")
        self.assertEqual(self.call({"action": "edit", "id": 1, "text": "喜欢听细节"})[0], 200)
        self.assertEqual([f["text"] for f in self.call()[1]["items"]], ["喜欢听细节"])
        for bad in ({"action": "add", "text": "我的密码是 1234"}, {"action": "add", "text": "嗯"}, {"action": "edit", "id": None, "text": "改成这个"}, {"action": "drop"}, {}):
            code, r = self.call(bad)
            self.assertEqual((code, r["ok"]), (400, False), bad)
        self.assertEqual(self.call({"action": "remove", "id": 1})[1]["items"], [])
        self.call({"action": "add", "text": "每周三不排课"})
        self.assertEqual(self.call({"action": "wipe"})[1]["items"], [])

    def test_other_sites_cannot_read_it(self):
        self.assertEqual(self.call(Origin="https://evil.example")[0], 403)
        self.assertEqual(self.call({"action": "wipe"}, Origin="https://evil.example")[0], 403)

    def test_switch_is_saved(self):
        path = Path(tempfile.mkdtemp()) / "config.json"
        SettingsStore(path).update({"preferences": {"learn_me": False}})
        self.assertIs(SettingsStore(path).get("preferences")["learn_me"], False)
        with self.assertRaises(SettingsError):
            SettingsStore(path).update({"preferences": {"learn_me": "no"}})


if __name__ == "__main__":
    unittest.main()
