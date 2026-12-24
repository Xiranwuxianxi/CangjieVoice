"""大白话考卷：一千多句平常人会说的话（和听着像命令、其实不是的话），在假的 Windows 和 Mac 上各走一遍；daily 那张是平常一天的事，Linux 上也走，没装的软件打不开。

加新说法：往 tests/spoken/*.txt 里添一行就行。改了听懂那块，这里的成绩只许涨不许跌。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AV_HISTORY_DIR", str(Path(os.environ.get("TMPDIR", "/tmp")) / "cangjievoice-test-history"))

import attention  # noqa: E402
import heard  # noqa: E402
import server  # noqa: E402

LEAST = {"singles": 0.97, "negatives": 0.965, "holdout": 0.97, "dialogues": 0.92, "daily": 0.96}


def rows(name):
    return [x.rstrip("\n").split("|", 3) for x in (ROOT / "tests" / "spoken" / f"{name}.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#"]


def plain(name):
    return [x.strip().split("|", 1)[-1] for x in (ROOT / "attention_data" / f"{name}.txt").read_text("utf-8").splitlines() if x.strip() and x[0] != "#"]


class Paper(unittest.TestCase):
    @unittest.skipUnless(len(heard.pinyin()) > 1000, "没下载读音词典")
    def test_everyday_phrases_on_both_computers(self):
        def sit(job):
            out = subprocess.run([sys.executable, "-W", "ignore", str(ROOT / "tests" / "spoken" / "run.py"), *job], capture_output=True, encoding="utf-8", timeout=300,
                                 env={**os.environ, "PYTHONUTF8": "1"})
            return job, out
        jobs = [(name, plat) for name in LEAST for plat in ("win", "mac") + (("linux",) if name == "daily" else ())]
        with ThreadPoolExecutor(2) as pool:
            for (name, plat), out in pool.map(sit, jobs):
                with self.subTest(name=name, plat=plat):
                    self.assertEqual(out.returncode, 0, out.stderr[-1500:])
                    got = json.loads(out.stdout.strip().splitlines()[-1])
                    self.assertEqual([b for b in got["bad"] if b[0] == "HARM"], [])
                    self.assertGreaterEqual(got["ok"] / got["n"], LEAST[name], got["bad"])


class Door(unittest.TestCase):
    """门口那道：刚用过它，接着说的真命令要接；旁边人的闲聊不接。"""

    def ok(self, said, used=True):
        g = attention.Gate(own=server.parse_voice_volume_cmd)
        if used:
            g.took("打开微信")
            g.replied("打开了。")
        return g.judge(said).ok

    def test_real_commands_get_in(self):
        real = [s for n in ("singles", "holdout") for c, _, s, w in rows(n) if c != "talk" and "N" not in w.split(" / ")]
        missed = [s for s in real if not self.ok(s)]
        self.assertLess(len(missed) / len(real), 0.07, missed)
        for s in ("三加五乘二是多少", "下周三是几号", "你声音小一点", "记得提醒我晚上八点吃药", "现在是几点钟了", "你让Codex写一篇关于咖啡的介绍"):
            self.assertTrue(self.ok(s), s)

    def test_people_nearby_stay_out(self):
        self.assertLessEqual(sum(self.ok(s) for s in plain("exam_chatter")), 3)
        self.assertLessEqual(sum(self.ok(s) for s in plain("chatter")), 10)
        for s in ("三公里等于多少米", "下周三是几号", "你声音小一点"):      # 没在用它的时候，这些多半是问旁边的人
            self.assertFalse(self.ok(s, used=False), s)


if __name__ == "__main__":
    unittest.main()
