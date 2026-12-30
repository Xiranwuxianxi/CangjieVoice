"""存着的东西不会悄悄没了：读不出来不当成空的，坏了的留一份，两个进程一起写谁的都在。全在临时文件夹里，内容都是编的。"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.setdefault("AV_HISTORY_DIR", os.path.join(tempfile.gettempdir(), "cangjievoice-test-history"))

import habits  # noqa: E402
import kept  # noqa: E402
import memory  # noqa: E402
import reminders  # noqa: E402
import server  # noqa: E402
import settings_store as ss  # noqa: E402
import usage  # noqa: E402

FAKE = "test-key-0000"
REAL = Path.read_text


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.mem, self.rem, self.set = self.dir / "memory.json", self.dir / "reminders.json", self.dir / "config.json"

    @contextlib.contextmanager
    def locked(self, *names, times=1):
        """这几个文件正被别的进程占着：头 times 次读不出来。"""
        left = dict.fromkeys(names, times)

        def read(p, *a, **k):
            if left.get(p.name, 0) > 0:
                left[p.name] -= 1
                raise PermissionError(13, "拒绝访问")
            return REAL(p, *a, **k)
        with mock.patch.object(Path, "read_text", read), mock.patch.object(kept.time, "sleep"):
            yield

    def facts(self):
        return [f["text"] for f in memory.Memory(self.mem).facts]

    def two(self, code, *args):
        ps = [subprocess.Popen([sys.executable, "-c", code, *map(str, args), who], cwd=ROOT) for who in "甲乙"]
        self.assertEqual([p.wait(90) for p in ps], [0, 0])


class MemoryFile(Base):
    def test_unreadable_is_not_empty(self):
        memory.Memory(self.mem).add(["每周三不排课", "在学法语"])
        with self.locked("memory.json"):      # 刚启动，头一次正好碰上
            m = memory.Memory(self.mem)
        m.add(["家在城南"])
        self.assertEqual(self.facts(), ["每周三不排课", "在学法语", "家在城南"])
        before = self.mem.read_bytes()
        with self.locked("memory.json", times=10 ** 6):      # 一直读不出来：哪种改法都不写，也不说成了
            m = memory.Memory(self.mem)
            for change in (lambda: m.add(["又一件事"]), lambda: m.edit(1, "改成这个"), lambda: m.remove([1]), m.wipe):
                self.assertRaises(kept.NotSaved, change)
            r = server.change_memory(m, {"action": "add", "text": "又一件事"})
            self.assertEqual((r["ok"], "没改成" in r["error"]), (False, True))
        self.assertEqual(self.mem.read_bytes(), before)

    def test_a_damaged_file_is_kept_aside_and_the_copy_survives(self):
        good = json.dumps({"facts": [{"id": 1, "text": "每周三不排课"}]}, ensure_ascii=False)
        for broken in ('{"facts": [{"id": 1, "text": "在学', "null", '{"facts": {"a": "在学法语"}}'):
            with self.subTest(broken):
                self.mem.write_text(broken, "utf-8")
                self.mem.with_name("memory.json.bak").write_text(good, "utf-8")
                memory.Memory(self.mem).add(["家在城南"])
                self.assertEqual(self.facts(), ["每周三不排课", "家在城南"])
                self.assertEqual(kept.bad(self.mem).read_text("utf-8"), broken)

    def test_two_processes_lose_nothing(self):
        self.two("import sys,memory\nm=memory.Memory(sys.argv[1])\nfor i in range(30):\n m.add([sys.argv[2]+f'说的第{i}件'])\n", self.mem)
        self.assertEqual(len(self.facts()), 60)
        self.two("import sys,time,habits\nh=habits.Habits(sys.argv[1])\nfor i in range(25):\n h.saw([(habits.Deed('open',sys.argv[2]+'软件'+chr(0x4e00+i*7)),time.time(),'')])\n", self.dir / "habits.json")
        self.assertEqual(len(habits.Habits(self.dir / "habits.json").rows), 50)

    def test_the_brain_says_so_and_does_not_claim_it(self):
        import fast_chat
        memory.Memory(self.mem).add(["每周三不排课"])
        b = fast_chat.FastVoiceBrain.__new__(fast_chat.FastVoiceBrain)
        with self.locked("memory.json", times=10 ** 6):
            b.memory = memory.Memory(self.mem)
            for said in ("记住我家在城南", "忘掉你记的那个排课的事", "清空记忆"):
                direct, note = b._memory_command(said)
                self.assertEqual(("没改成" in direct, note), (True, ""), said)
        self.assertEqual(self.facts(), ["每周三不排课"])


class ReminderFile(Base):
    NOW = time.mktime((2026, 12, 24, 10, 0, 0, 0, 0, -1))

    def book(self):
        return reminders.Reminders(self.rem, clock=lambda: self.NOW)

    def whats(self):
        return [x["what"] for x in json.loads(self.rem.read_text("utf-8"))]

    def test_unreadable_is_not_empty(self):
        r = self.book()
        r.handle("明天早上八点提醒我开会")
        r.handle("后天早上八点提醒我交报告")
        with self.locked("reminders.json"):
            r = self.book()
        r.handle("十分钟后提醒我喝水")
        self.assertEqual(self.whats(), ["开会", "交报告", "喝水"])
        before = self.rem.read_bytes()
        with self.locked("reminders.json", times=10 ** 6):
            r = self.book()
            for said in ("有哪些提醒", "取消开会的提醒"):
                self.assertIn("读不出来", r.handle(said), said)      # 不说“现在没有定提醒”
            self.assertRaises(OSError, r.handle, "一小时后提醒我吃药")
        self.assertEqual(self.rem.read_bytes(), before)
        self.NOW += 86400      # 能读了：接上，到点照样响
        self.assertIn("开会", "".join(r.due()))
        self.assertEqual(self.whats(), ["交报告"])

    def test_not_saved_means_not_set(self):
        """说了“没存上”，手上就不留着：他再说一遍，到点只响一回。"""
        r = self.book()
        r.handle("明天早上八点提醒我开会")
        with mock.patch.object(kept, "put", side_effect=OSError(28, "满了")):
            self.assertRaises(OSError, r.handle, "十分钟后提醒我喝水")
        r.handle("十分钟后提醒我喝水")
        self.assertEqual(([x["what"] for x in r.items], self.whats()), (["开会", "喝水"], ["开会", "喝水"]))

    def test_a_damaged_file_is_kept_aside(self):
        for broken in ('[{"at": 1798000000, "what": "开会"', '{"a": "开会"}'):
            self.rem.write_text(broken, "utf-8")
            self.book().handle("十分钟后提醒我喝水")
            self.assertEqual((self.whats(), kept.bad(self.rem).read_text("utf-8")), (["喝水"], broken))


class SettingsFile(Base):
    def fill(self):
        ss.SettingsStore(self.set).update({"chat": {"api_key": FAKE}, "hotwords": {"廖云": "药灵"}})

    def left(self):
        s = ss.SettingsStore(self.set)
        return s.get("chat")["api_key"], s.get("hotwords")

    def test_unreadable_does_not_wipe_the_key(self):
        for names, bak in ((("config.json",), False), (("config.json", "config.json.bak"), True)):
            with self.subTest(names):
                self.fill()
                if not bak:      # 老版本升上来的，还没有第二份
                    self.set.with_name("config.json.bak").unlink()
                with self.locked(*names):
                    s = ss.SettingsStore(self.set)
                s.update({"brain_mode": "direct"})      # 启动时必写一次
                self.assertEqual(self.left(), (FAKE, {"廖云": "药灵"}))
                before = self.set.read_bytes()
                with self.locked(*names, times=10 ** 6):
                    s = ss.SettingsStore(self.set)
                    self.assertRaises(ss.SettingsError, s.update, {"brain_mode": "external"})
                self.assertEqual(self.set.read_bytes(), before)
                self.assertEqual(s.get("chat")["api_key"], FAKE)      # 能读了就接上，不用重启

    def test_a_damaged_file_is_kept_aside(self):
        for broken in ('{"chat": {"api_', "null"):
            self.fill()
            self.set.write_text(broken, "utf-8")
            ss.SettingsStore(self.set).update({"brain_mode": "direct"})
            self.assertEqual((self.left(), kept.bad(self.set).read_text("utf-8")), ((FAKE, {"廖云": "药灵"}), broken))

    def test_what_another_process_changed_stays(self):
        a = ss.SettingsStore(self.set)
        a.update({"brain_mode": "direct"})
        self.fill()      # 另一个进程：av hotword add
        a.update({"brain_mode": "external"})
        self.assertEqual((self.left(), ss.SettingsStore(self.set).get("brain_mode")), ((FAKE, {"廖云": "药灵"}), "external"))

    def test_changing_again_from_inside_the_callback_does_not_hang(self):
        s, seen = ss.SettingsStore(self.set), []
        s.on_change = lambda d: seen or (seen.append(1), s.update({"attention": "everything"}))
        s.update({"brain_mode": "direct"})
        self.assertEqual(ss.SettingsStore(self.set).get("attention"), "everything")


class Odd(Base):
    def test_starts_whatever_is_in_the_files(self):
        """有无穷大的数、套了几万层：都当坏了，起得来。"""
        for odd in ('{"next": 1e999, "facts": [], "habits": []}', "[" * 200000, '[{"at": 1e999, "what": "开会"}]'):
            for f in (self.mem, self.rem, self.set, self.dir / "habits.json", self.dir / "tokens.json"):
                f.write_text(odd, "utf-8")
            with self.subTest(odd[:20]):
                self.assertEqual(memory.Memory(self.mem).facts, [])
                self.assertEqual(habits.Habits(self.dir / "habits.json").rows, [])
                self.assertEqual(reminders.Reminders(self.rem).items, [])
                self.assertEqual(usage.Meter(self.dir / "tokens.json").days(), {})
                ss.SettingsStore(self.set)


class UsageFile(Base):
    def test_a_damaged_file_is_kept_aside(self):
        f = self.dir / "tokens.json"
        for broken in ("{坏了", "[1]"):
            f.write_text(broken, "utf-8")
            m = usage.Meter(f, flush_s=60)
            m.add("chat", {"model": "m1"}, {"prompt_tokens": 9, "completion_tokens": 1})
            self.assertTrue(m.flush())
            self.assertEqual(kept.bad(f).read_text("utf-8"), broken)


class Tool(Base):
    def test_never_half_a_file(self):
        f = self.dir / "a.json"
        f.write_text("原来的", "utf-8")
        with mock.patch.object(kept.os, "fsync", side_effect=OSError(28, "满了")), self.assertRaises(OSError):
            kept.put(f, b"new")
        self.assertEqual((f.read_text("utf-8"), [p.name for p in self.dir.iterdir()]), ("原来的", ["a.json"]))


if __name__ == "__main__":
    unittest.main()
