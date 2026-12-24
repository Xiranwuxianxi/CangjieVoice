"""检查更新：只认正式发布；下载的东西有一点不对就不换。"""
import hashlib
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import first_run  # noqa: E402
import updates  # noqa: E402

REPO, DMG = "someone/CangjieVoice", b"new version" * 1000


def release(tag="v1.2.0", **kw):
    a = {"name": updates.ASSET, "size": len(DMG), "digest": "sha256:" + hashlib.sha256(DMG).hexdigest(),
         "browser_download_url": f"https://github.com/{REPO}/releases/download/{tag}/{updates.ASSET}"}
    a.update(kw.pop("asset", {}))
    return {"tag_name": tag, "draft": False, "prerelease": False, "body": "修了几处", "assets": [a], **kw}


class GitHub:
    def __init__(self, answer, body=DMG):
        self.answer, self.body, self.asked = answer, body, []

    def __call__(self, url, timeout=20, have=0):
        self.asked.append(url)
        if "api.github.com" not in url:
            return io.BytesIO(self.body)
        if self.answer is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return io.BytesIO(json.dumps(self.answer).encode())


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(updates, "place", return_value=Path(self.tmp.name) / "CangjieVoice.app")
        p.start()
        self.addCleanup(p.stop)
        self.told = []

    def up(self, hub, version="1.1.0", repo=REPO):
        return updates.Updater(lambda t, **k: self.told.append((t, k)), Path(self.tmp.name), hub, {"version": version, "repo": repo})

    def test_only_a_published_release_counts(self):
        for answer in (None, release(draft=True), release(prerelease=True), release("v1.3.0-beta"), release("nightly"), release(assets=[]),
                       release(asset={"digest": None}), release(asset={"browser_download_url": "https://example.com/x.dmg"})):
            hub = GitHub(answer)
            s = self.up(hub).check()
            self.assertEqual((s["new"], s["ready"], s["error"]), ("", False, ""))
            self.assertEqual(hub.asked, [f"https://api.github.com/repos/{REPO}/releases/latest"])      # 只看正式发布，不看提交
        self.assertEqual(self.told, [])

    def test_newer_is_downloaded_once_and_announced(self):
        hub = GitHub(release())
        up = self.up(hub)
        self.assertTrue(up.check()["ready"])
        up.check()
        self.assertEqual(up.file().read_bytes(), DMG)
        self.assertEqual(sum("download" in u for u in hub.asked), 1)
        self.assertEqual(self.told, [("update", {"version": "1.2.0"})])

    def test_same_or_older_is_left_alone(self):
        for have in ("1.2.0", "1.10.0", "2.0"):
            hub = GitHub(release())
            self.assertFalse(self.up(hub, have).check()["new"], have)
            self.assertEqual(len(hub.asked), 1)

    def test_damaged_download_is_thrown_away(self):
        for body in (DMG[:-1], DMG + b"x", b"y" * len(DMG)):
            up = self.up(GitHub(release(), body))
            s = up.check()
            self.assertFalse(s["ready"])
            self.assertIn("不完整", s["error"])
            self.assertEqual([p.name for p in up.folder.iterdir()], [])

    def test_tampered_after_download_is_not_installed(self):
        up = self.up(GitHub(release()))
        up.check()
        up.file().write_bytes(b"other")
        with mock.patch.object(updates.subprocess, "Popen") as popen:
            self.assertFalse(up.install()["ok"])
        popen.assert_not_called()

    def test_home_made_build_never_asks_github(self):
        hub = GitHub(release())
        for version, repo in (("", ""), ("1.0.0", ""), ("", REPO)):
            self.assertFalse(self.up(hub, version, repo).check()["can"])
        self.assertEqual(hub.asked, [])

    def ready(self, platform, mode="auto", quiet=9999.0, signed=False):
        """在某个系统上、按某种更新方式，看它一轮下来做了什么。"""
        for p in (mock.patch.object(updates.sys, "platform", platform), mock.patch.object(updates.Updater, "_signed", return_value=signed)):
            p.start()
            self.addCleanup(p.stop)
        hub = GitHub(release())
        up = self.up(hub)
        up.mode, up.quiet_for = lambda: mode, lambda: quiet
        up.install = mock.Mock(return_value={"ok": True})
        up.tick(1e9)
        return up, hub

    def test_automatic_waits_until_nobody_is_using_it(self):
        up, _ = self.ready("win32", quiet=30.0)
        up.install.assert_not_called()
        self.assertEqual(self.told, [])      # 会自己换，不用打扰
        up.quiet_for = lambda: 601.0
        up.tick(1e9 + 60)
        up.install.assert_called_once_with()

    def test_failed_automatic_update_turns_into_a_reminder(self):
        up, _ = self.ready("win32", quiet=0.0)
        up.quiet_for, up.install.return_value = lambda: 9999.0, {"ok": False, "error": "x"}
        for i in range(3):
            up.tick(1e9 + 60 * i)
        up.install.assert_called_once_with()      # 不反复试
        self.assertEqual(self.told, [("update", {"version": "1.2.0"})])

    def test_asks_where_it_cannot_do_it_alone(self):
        for platform, signed, alone in (("linux", False, False), ("darwin", False, False), ("darwin", True, True), ("win32", False, True)):
            self.told.clear()
            up, _ = self.ready(platform, signed=signed)
            self.assertEqual((up.install.called, bool(self.told), bool(up.status()["why"])), (alone, not alone, not alone), platform)
            for f in up.folder.iterdir():
                f.unlink()

    def test_ask_never_installs_and_off_never_looks(self):
        up, hub = self.ready("win32", "ask")
        up.install.assert_not_called()
        self.assertEqual([t for t, _ in self.told], ["update"])
        up, hub = self.ready("win32", "off")
        self.assertEqual(hub.asked, [])
        self.assertTrue(up.check(tell=False)["ready"])      # 自己点“检查更新”还是能查
        self.assertEqual(len(self.told), 1)

    def test_looks_every_six_hours(self):
        up, hub = self.ready("win32", "ask")
        n = len(hub.asked)
        up.tick(1e9 + 3600)
        self.assertEqual(len(hub.asked), n)
        up.tick(1e9 + 6 * 3600)
        self.assertGreater(len(hub.asked), n)

    def test_only_linux_needs_the_browser(self):
        """新版本下好了：Mac 和 Windows 的悬浮窗自己开小窗口问，再开一个浏览器就是问两遍。"""
        import server
        for system, opened in (("darwin", []), ("win32", []), ("linux", ["update"])):
            svc = mock.Mock(open_page=mock.Mock())
            with self.subTest(system=system), mock.patch.object(server.sys, "platform", system):
                server.VoiceService.tell_update(svc, "update", version="1.2.0")
            svc.emit.assert_called_once_with("update", version="1.2.0")
            self.assertEqual(opened, [c.args[0] for c in svc.open_page.call_args_list])

    def test_windows_installer_outlives_us(self):
        with mock.patch.object(updates.sys, "platform", "win32"), mock.patch.object(updates.subprocess, "Popen") as popen:
            up = self.up(GitHub(release()))
            up.check()
            self.assertTrue(up.install()["ok"])
        self.assertEqual(popen.call_args.args[0], f'cmd.exe /d /c start "" "{up.file()}" /S /RELAUNCH')

    def test_linux_says_so_when_no_password_is_given(self):
        good = subprocess.CompletedProcess([], 0, "Package: cangjievoice\nVersion: 1.2.0\n", "")
        for out, code, says in ((good, 126, "没有输密码"), (good, 100, "sudo apt install"), (subprocess.CompletedProcess([], 0, "Package: other\nVersion: 1.2.0\n", ""), 0, "不是这个版本")):
            with mock.patch.object(updates.sys, "platform", "linux"), mock.patch.object(updates, "_run", return_value=out), \
                    mock.patch.object(updates.shutil, "which", return_value="/usr/bin/pkexec"), mock.patch.object(updates.subprocess, "Popen") as popen:
                popen.return_value.wait.return_value = code
                up = self.up(GitHub(release()))
                up.check()
                r = up.install()
            self.assertFalse(r["ok"])
            self.assertIn(says, r["error"])

    @unittest.skipUnless(sys.platform == "darwin", "只在 macOS 上有")
    def test_wrong_app_is_refused(self):
        app = Path(self.tmp.name) / "New.app"
        (app / "Contents").mkdir(parents=True)
        plist = app / "Contents" / "Info.plist"
        self.assertTrue(updates.check_app(app, "1.2.0"))
        for ident, version in (("com.other.app", "1.2.0"), (first_run.APP_ID, "1.1.0"), (first_run.APP_ID, "1.2.0")):      # 最后一个没签名
            plist.write_bytes(plistlib.dumps({"CFBundleIdentifier": ident, "CFBundleShortVersionString": version}))
            self.assertTrue(updates.check_app(app, "1.2.0"), ident)

    @unittest.skipIf(os.name == "nt", "用的是 sh")
    def test_swap_puts_the_old_one_back_when_the_new_one_is_missing(self):
        d = Path(self.tmp.name)
        script = updates.SWAP.replace("exec /usr/bin/open", "exec /bin/ls -d")
        for has_new in (True, False):
            app, new, old = d / "A.app", d / "new.app", d / "old.app"
            app.mkdir(exist_ok=True)
            (app / "v").write_text("old")
            if has_new:
                new.mkdir()
                (new / "v").write_text("new")
            victim = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
            run = subprocess.Popen(["/bin/sh", "-c", script, "sh", str(victim.pid), str(victim.pid), str(app), str(new), str(old)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            victim.wait(5)
            run.wait(10)
            self.assertEqual((app / "v").read_text(), "new" if has_new else "old")
            self.assertFalse(old.exists())


if __name__ == "__main__":
    unittest.main()
