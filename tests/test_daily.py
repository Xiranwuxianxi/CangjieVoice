"""一天里会说的四百多句话：每句都真的走一遍判断，看它会按什么键、打开什么、还是交给看屏幕的那一路。

句子在 daily_phrases.txt，一行一句：哪个软件在最前面|说的话|该怎么办。全程假屏幕、假模型，不联网、不碰电脑。
"""
from __future__ import annotations

import contextlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import coder  # noqa: E402
import steward  # noqa: E402
import fast_chat  # noqa: E402
import finder  # noqa: E402
import pc  # noqa: E402
import reminders  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.deepseek import FakePlanner  # noqa: E402
from desktop.protocol import Platform  # noqa: E402
from desktop.runner import DesktopRunner  # noqa: E402
from desktop import apps  # noqa: E402
from tests.offline import NoModel  # noqa: E402

PHRASES = Path(__file__).with_name("daily_phrases.txt")
FRONT = {
    "none": ("explorer.exe", "Program Manager"), "web": ("tabbit.exe", "新标签页 - Tabbit"), "bili": ("tabbit.exe", "某某视频_哔哩哔哩_bilibili - Tabbit"),
    "taobao": ("tabbit.exe", "纸巾_淘宝搜索 - Tabbit"), "music": ("cloudmusic.exe", "网易云音乐"), "pot": ("PotPlayerMini64.exe", "电影.mkv - PotPlayer"),
    "word": ("WINWORD.EXE", "论文.docx - Word"), "wps": ("wps.exe", "论文.docx - WPS Office"), "excel": ("EXCEL.EXE", "成绩.xlsx - Excel"),
    "et": ("et.exe", "成绩.xlsx - WPS 表格"), "ppt": ("POWERPNT.EXE", "答辩.pptx - PowerPoint"), "note": ("notepad.exe", "草稿.txt - Notepad"),
    "files": ("explorer.exe", "下载 - 文件资源管理器"), "wechat": ("Weixin.exe", "微信"), "meeting": ("wemeetapp.exe", "腾讯会议"),
}


class _Planner(FakePlanner):
    supports_text_only = False


def noted(log, kind, fn):
    """跑原来的函数；它真的接了这句话才记一笔。"""
    def run(text, **kw):
        got = fn(text, **kw)
        if got is not None:
            log.append(f"{kind}:{got}")
        return got
    return run


def outcome(front: str, said: str, tmp: Path):
    """这句话最后变成了什么 → (["key:ctrl+t", …], 回答)。"""
    proc, title = FRONT[front]
    log = []
    screen = FakeBackend(1400, 900, platform=Platform.WINDOWS, process_name=proc, window_title=title, elements=[])
    screen.foreground_info = lambda: (title, proc)

    def apply(cmd, mode):
        log.append(f"open:{cmd.text}" if cmd.verb == "open" else "key:" + re.sub(r"^press ", "", cmd.to_dsl()))
        return "ok"

    screen._apply = apply
    model = _Planner(['done "MODEL"\n'] * 3)
    runner = DesktopRunner(screen, planner=model, mode="drive", input_guard_ms=0, max_rounds=1, confirm=lambda *_: True)
    config = fast_chat.FastChatConfig(base_url="http://127.0.0.1:9/v1", api_key="k", model="m")
    config.desktop_mode = "drive"
    brain = fast_chat.FastVoiceBrain(config, transport=NoModel(), desktop_runner=runner, control_fn=lambda a, v: (log.append(f"vol:{a} {v}"), {})[1])
    try:
        brain._talk = lambda *a, **k: (log.append("talk:"), dict(reply="", instant=False))[1]
        brain.pc = mock.Mock(parse=pc.parse, question=lambda d: (log.append(f"ask:{d.name}"), "要吗")[1], run=lambda d, kill=None: (log.append(f"pc:{d}"), "好")[1])
        brain.reminders = reminders.Reminders(tmp / "r.json")
        brain.reminders.handle = noted(log, "remind", brain.reminders.handle)
        writer = coder.Coder(home=tmp, cli=["x"], popen=mock.Mock(side_effect=OSError("x")), opener=lambda *_: None, find=lambda n: [])
        brain.coder = mock.Mock(handle=noted(log, "code", writer.handle), waiting=None)
        boss = steward.Steward(home=Path(tmp), installed=lambda: {"claude": ["x"]}, popen=mock.Mock(side_effect=OSError("x")), opener=lambda *_: None)
        brain.steward = mock.Mock(handle=noted(log, "crew", boss.handle), waiting=None)
        brain.finder = lambda want, near="", **k: (log.append(f"file:{want.name}"),
                                                   [finder.Hit("E:/x/" + (want.name or "x"), 1.0, 0)] if want.sure or want.folder is not None else [])[1]
        brain.opener = lambda hit: True
        brain.power_fn = lambda what: (log.append("power:" + what), "好")[1]
        brain._front_window = lambda: {}
        reply = brain.handle_turn(said, say_fn=lambda t, w, x: {}).get("reply") or ""
        if model.requests:
            log.append("model:")
        return log or [("ask:" if "吗" in reply else "say:") + reply], reply
    finally:
        brain.close()


def fits(want: str, log, reply: str) -> bool:
    if want == "win:":      # 窗口、音量这类自己就回答了的
        return bool(reply) and log[0].startswith("say:")
    return bool(re.search(want if want.startswith(("open", "key")) else re.escape(want), " ".join(log)))


class DailyPhraseTests(unittest.TestCase):
    def test_every_phrase(self):
        rows = [ln.split("|") for ln in PHRASES.read_text("utf-8").splitlines() if ln and ln[0] != "#"]
        self.assertGreater(len(rows), 400)
        wrong = []
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            for front, said, *want in rows:
                log, reply = outcome(front, said, Path(d))
                if not any(fits(w, log, reply) for w in want):
                    wrong.append(f"{front}：{said} → 该是 {want}，得到 {log}")
        self.assertEqual(wrong, [], "\n".join(wrong))

    def test_never_ruins_the_document(self):
        """文档里说格式，绝不能全选、清空、打字；同一个键在 Excel 是别的意思，也不能按。"""
        with tempfile.TemporaryDirectory() as d:
            for front in ("word", "wps", "excel", "et", "ppt", "note", "files"):
                for said in ("改成二级标题", "改成正文", "改成黑体", "改为两倍行距", "右对齐", "居中", "左对齐", "清空", "全部删除", "字大一点"):
                    log = " ".join(outcome(front, said, Path(d))[0])
                    self.assertNotRegex(log, r"ctrl\+a\b|backspace|key:delete|key:type", (front, said))
                    if front in ("excel", "et"):
                        self.assertNotRegex(log, r"key:ctrl\+[relj]\b", (front, said))

    def test_things_inside_the_app_are_not_apps(self):
        with tempfile.TemporaryDirectory() as d:
            for front, said in (("ppt", "打开第三页"), ("excel", "切到二班那个表"), ("wechat", "打开考研群"), ("wechat", "点开李老师"), ("meeting", "打开聊天"), ("bili", "打开弹幕")):
                log = " ".join(outcome(front, said, Path(d))[0])
                self.assertNotIn("open:", log, said)
                self.assertIn("model:", log, said)

    def test_no_phrase_waits_for_the_store_list(self):
        """Windows 上读一遍商店应用要好几秒：只是在琢磨他说的是不是个软件，绝不能停下来等。"""
        asked, real = [], apps.AppIndex._store
        index = apps.AppIndex("win32", roots=[], which_fn=lambda c: None, reg_reader=lambda: [("微信", "C:/微信.exe")], uwp_reader=lambda: [])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(apps, "_DEFAULT_INDEX", index), \
                mock.patch.object(apps.AppIndex, "_store", lambda ix, wait=False: (asked.append(wait), real(ix, wait))[1]):
            for front, said in (("none", "照片"), ("web", "作业本那个"), ("none", "微信"), ("wechat", "打开李老师"), ("word", "打开照片"), ("none", "打开照片和微信"),
                                ("none", "打开雅思资料"), ("none", "切到照片"), ("none", "打开B站")):
                outcome(front, said, Path(d))
        self.assertTrue(asked)
        self.assertNotIn(True, asked)


if __name__ == "__main__":
    unittest.main()
