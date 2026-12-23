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

    def __call__(self, url, timeout=20):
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
        p = mock.patch.object(first_run, "app_path", return_value=Path(self.tmp.name) / "CangjieVoice.app")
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
