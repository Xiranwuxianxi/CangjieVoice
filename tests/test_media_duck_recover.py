"""服务被强杀后的媒体恢复：只用假会话和临时文件，不改变主机音量。"""
import json
import os
import tempfile
import unittest
from unittest import mock

import media_duck as md


class Vol:
    """假的 ISimpleAudioVolume：_call 被替换后按 slot 记录写入。"""

    def __init__(self, volume=1.0, muted=False):
        self.volume, self.muted = volume, muted


def fake_call(ptr, slot, *args):
    if slot == 3:
        ptr.volume = args[0].value
    elif slot == 5:
        ptr.muted = bool(args[0].value)
    return 0


class RecoverTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = os.path.join(d.name, "duck.json")

    def write(self, sessions, pid=None):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "sessions": sessions}, f)

    def recover(self, rows, alive=False):
        rows = [(k, v, dict(pid=1, state=0, system=False, sid=sid, volume=v.volume, muted=v.muted))
                for k, sid, v in rows]
        with mock.patch.object(md.sys, "platform", "win32"), mock.patch.object(md, "_com"), \
                mock.patch.object(md, "_all_sessions", return_value=rows), \
                mock.patch.object(md, "_call", side_effect=fake_call), \
                mock.patch.object(md, "_alive", return_value=alive):
            return md.recover_stale(self.path)

    def test_journal_written_before_change_and_cleared_on_restore(self):
        b = md.Win32AudioDucker(state=self.path)
        rows = [("tab", 1, dict(volume=.8, muted=False, sid="S")), ("off", 2, dict(volume=.5, muted=True))]
        seen = []

        def call(ptr, slot, *args):
            if slot in (3, 5):
                seen.append(os.path.exists(self.path))

        with mock.patch.object(md, "_com"), mock.patch.object(md, "_sessions", return_value=rows), \
                mock.patch.object(md, "_call", side_effect=call), mock.patch.object(b, "_pause", return_value=False):
            b.apply("mute", .1)
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(seen, [True])  # 改之前就已落盘
            self.assertEqual(list(data["sessions"]), ["tab"])  # 原本就静音的不记录
            self.assertEqual(data["sessions"]["tab"], {"sid": "S", "slot": 5, "original": 0, "target": 1})
            b.restore()
        self.assertFalse(os.path.exists(self.path))

    def test_failed_restore_keeps_journal(self):
        b = md.Win32AudioDucker(state=self.path)
        with mock.patch.object(md, "_com"), \
                mock.patch.object(md, "_sessions", return_value=[("tab", 1, dict(volume=.8, muted=False))]), \
                mock.patch.object(md, "_call") as call:
            b.apply("duck", .1)
            call.side_effect = OSError("gone")
            with self.assertRaises(OSError):
                b.restore()
        self.assertTrue(os.path.exists(self.path))

    def test_recovers_mute_and_duck_left_by_killed_guard(self):
        self.write({"tab": {"sid": "A", "slot": 5, "original": 0, "target": 1},
                    "music": {"sid": "B", "slot": 3, "original": .75, "target": .12}})
        tab, music = Vol(muted=True), Vol(volume=.12)
        self.assertEqual(self.recover([("tab", "A", tab), ("music", "B", music)]), 2)
        self.assertFalse(tab.muted)
        self.assertAlmostEqual(music.volume, .75)
        self.assertFalse(os.path.exists(self.path))

    def test_user_changes_are_not_overwritten(self):
        self.write({"music": {"sid": "B", "slot": 3, "original": .75, "target": .12},
                    "tab": {"sid": "A", "slot": 5, "original": 0, "target": 1}})
        music, tab = Vol(volume=.4), Vol(muted=False)
        self.assertEqual(self.recover([("music", "B", music), ("tab", "A", tab)]), 0)
        self.assertAlmostEqual(music.volume, .4)
        self.assertFalse(os.path.exists(self.path))

    def test_matches_restarted_session_by_app_identifier(self):
        self.write({"old-instance": {"sid": "A", "slot": 5, "original": 0, "target": 1}})
        tab = Vol(muted=True)
        self.assertEqual(self.recover([("new-instance", "A", tab)]), 1)
        self.assertFalse(tab.muted)

    def test_live_guard_is_left_alone(self):
        self.write({"tab": {"sid": "A", "slot": 5, "original": 0, "target": 1}}, pid=os.getpid() + 1)
        tab = Vol(muted=True)
        self.assertEqual(self.recover([("tab", "A", tab)], alive=True), 0)
        self.assertTrue(tab.muted)
        self.assertTrue(os.path.exists(self.path))

    def test_corrupt_or_missing_journal(self):
        self.assertEqual(md.recover_stale(self.path), 0)
        with open(self.path, "w") as f:
            f.write("{oops")
        self.assertEqual(self.recover([("tab", "A", Vol(muted=True))]), 0)
        self.assertFalse(os.path.exists(self.path))

    def test_ducker_runs_recover_once_at_start(self):
        class Backend:
            def __init__(self):
                self.recovered = 0

            def recover(self):
                self.recovered += 1
                return 1

            def apply(self, mode, level):
                pass

            def restore(self):
                pass

        b = Backend()
        d = md.MediaDucker(md.MediaDuckConfig(), b)
        d.close()
        self.assertEqual(b.recovered, 1)

    def test_state_path_env(self):
        with mock.patch.dict(os.environ, {"AV_MEDIA_DUCK_STATE": ""}):
            self.assertIsNone(md.state_path())
        with mock.patch.dict(os.environ, {"AV_MEDIA_DUCK_STATE": self.path}):
            self.assertEqual(md.state_path(), self.path)


if __name__ == "__main__":
    unittest.main()
