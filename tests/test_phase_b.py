"""Phase B 离线测试：desktop_click_element / desktop_upload_files / 光标预设与 assist_tier 热生效 / DslEmitter 畸形 JSON 修复。

全部使用 FakeBackend、内存或临时目录配置与记录型光标浮层：不碰真实鼠标键盘、不联网、
不读写用户真实的 %APPDATA%\\AgentVoice\\config.json，不含任何真实密钥。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import settings_store as ss  # noqa: E402
from desktop import cli, prefs, upload  # noqa: E402
from desktop import providers as P  # noqa: E402
from desktop.backends.fake import FakeBackend  # noqa: E402
from desktop.cursor import CursorConfig, VirtualCursor, _OverlayBase  # noqa: E402
from desktop.protocol import ElementTable, UIElement  # noqa: E402
from desktop.runner import DesktopRunner, match_element  # noqa: E402

CURSOR_ENV = ("AV_VIRTUAL_CURSOR", "AV_VIRTUAL_CURSOR_MS", "AV_VIRTUAL_CURSOR_THEME", "AV_DESKTOP_SETTINGS",
              "AV_MODEL_ASSIST", "AV_CONFIG_PATH", "AV_CONFIG_DIR")


class RecOverlay(_OverlayBase):
    """记录型浮层：只记录 move / pulse，不创建任何窗口。"""

    def __init__(self):
        self.moves, self.pulses, self.themes = [], [], []

    def move(self, x, y):
        self.moves.append((x, y))

    def pulse(self, x, y, kind="left", ripple_ms=240.0):
        self.pulses.append((x, y, kind))

    def set_theme(self, theme):
        self.themes.append(theme)


def rec_cursor(**cfg):
    ov = RecOverlay()
    cur = VirtualCursor(CursorConfig(**cfg), overlay=ov, sleep=lambda s: None, native=False)
    return cur, ov


def clean_env(extra=None):
    """屏蔽可能影响结果的用户环境变量，并可叠加 extra。"""
    env = {k: v for k, v in os.environ.items() if k not in CURSOR_ENV}
    env.update(extra or {})
    return mock.patch.dict(os.environ, env, clear=True)


def dialog_elements():
    return [
        UIElement(1, "combobox", "文件名(N):", (300, 600, 500, 30), popup=True),
        UIElement(2, "button", "打开(O)", (820, 650, 90, 30), popup=True),
        UIElement(3, "button", "取消", (920, 650, 90, 30), popup=True),
    ]


# ======================================================================== desktop_click_element

class TestClickElement(unittest.TestCase):
    def setUp(self):
        self.b = FakeBackend(platform="windows")
        self.r = DesktopRunner(self.b, None, mode="drive")

    def test_click_type_replace_enter_in_one_call(self):
        rep = self.r.click_element("搜索", type_text="天气预报", replace=True, enter=True)
        d = rep.to_dict()
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["matched"]["ref"], "#1")
        self.assertEqual(d["matched"]["role"], "edit")
        self.assertEqual([x["dsl"] for x in d["results"]],
                         ["click 400 100", "press ctrl+a", "press backspace", 'type "天气预报"', "press enter"])
        self.assertTrue(all(x["status"] == "executed" for x in d["results"]))
        self.assertEqual(self.b.typed, ["天气预报"])
        self.assertIn("搜索", d["done"])

    def test_not_found_returns_candidates(self):
        rep = self.r.click_element("根本不存在的控件xyz")
        d = rep.to_dict()
        self.assertFalse(d["ok"])
        self.assertIsNone(d["matched"])
        self.assertTrue(d["errors"] and "candidates" in d["errors"][0])
        self.assertEqual(d["results"], [])
        cands = d["candidates"]
        self.assertTrue(0 < len(cands) <= 5)
        for c in cands:
            self.assertEqual(set(c), {"id", "ref", "role", "name"})
            self.assertEqual(c["ref"], f"#{c['id']}")
        self.assertNotIn("密码", [c["name"] for c in cands])  # 敏感控件永不外露
        self.assertEqual(self.b.log, [])

    def test_retry_by_id_and_sensitive_id_refused(self):
        self.assertEqual(self.r.click_element("#2").to_dict()["matched"]["name"], "确定")
        d = self.r.click_element("#4").to_dict()  # #4 是密码框（sensitive）
        self.assertIsNone(d["matched"])
        self.assertFalse(d["ok"])

    def test_double_right_focus_and_bad_action(self):
        self.assertEqual(self.r.click_element("确定", action="double").results[0].command.to_dsl(), "double 780 100")
        right = self.r.click_element("确定", action="right").results[0].command
        self.assertEqual((right.verb, right.button, right.element_id), ("click", "right", 2))
        self.assertEqual(self.r.click_element("搜索", action="focus").results[0].command.verb, "focus")
        bad = self.r.click_element("确定", action="triple")
        self.assertTrue(bad.errors and not bad.results)

    def test_risky_target_blocked_and_typing_skipped(self):
        rep = self.r.click_element("删除", type_text="不该被输入")
        self.assertEqual(rep.results[0].status, "blocked")  # MCP 无确认通道 → Fail-Closed
        self.assertEqual(len(rep.results), 1)
        self.assertTrue(any("跳过后续输入" in e for e in rep.errors))
        self.assertEqual(self.b.typed, [])

    def test_dry_run_touches_nothing(self):
        rep = self.r.click_element("搜索", mode="dry-run", type_text="x")
        self.assertTrue(all(x.status == "dry-run" for x in rep.results))
        self.assertEqual(self.b.log, [])

    def test_loose_and_role_fallback(self):
        els = ElementTable([UIElement(1, "button", "Publish note", (0, 0, 10, 10)),
                            UIElement(2, "edit", "", (0, 20, 10, 10)),
                            UIElement(3, "button", "Cancel", (0, 40, 10, 10))])
        el, _, how, _ = match_element("那个输入框", els)
        self.assertEqual((el.id, how), (2, "role"))
        el, _, how, ranked = match_element("按钮", els)  # 两个按钮：不乱猜
        self.assertIsNone(el)
        self.assertEqual(how, "role-ambiguous")
        self.assertEqual(len(ranked), 2)
        self.assertIsNone(match_element("不存在的按钮xyz", els)[0])
        el, _, how, _ = match_element("publ", els)
        self.assertEqual((el.id, how), (1, "substring"))

    def test_prefer_input_when_typing(self):
        els = ElementTable([UIElement(1, "button", "标题", (0, 0, 10, 10)),
                            UIElement(2, "edit", "标题输入", (0, 20, 10, 10))])
        self.assertEqual(match_element("标题", els, prefer_input=True)[0].id, 2)

    def test_virtual_cursor_glides_and_ripples(self):
        cur, ov = rec_cursor(motion_ms=220.0)
        r = DesktopRunner(self.b, None, mode="drive", cursor=cur)
        r.click_element("确定", action="right")
        self.assertGreater(len(ov.moves), 1)                 # 平滑多步滑行，不瞬移
        self.assertEqual(ov.moves[-1], (780, 100))
        self.assertEqual(ov.pulses, [(780, 100, "right")])   # 右键涟漪


# ======================================================================== desktop_upload_files

class TestUpload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve() / "发布包"       # macOS 的临时目录本身是个链接
        self.dir.mkdir()
        for n in ("b.jpg", "a.png", "c.mp4", "文案.txt", ".hidden.jpg"):
            (self.dir / n).write_bytes(b"x")
        self.other = Path(self.tmp.name) / "other"
        self.other.mkdir()
        (self.other / "z.jpg").write_bytes(b"x")
        self.open_win = [{"title": "发布包", "path": str(self.dir), "selected": [], "hwnd": 0}]

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, files):
        return [f.name for f in files]

    def test_collect_folder_open_kinds_and_limit(self):
        files, meta = upload.collect_files(folder="open", list_open=lambda: self.open_win)
        self.assertEqual(self.names(files), ["a.png", "b.jpg", "c.mp4"])  # 默认 media，按名排序，跳过隐藏文件
        self.assertEqual((meta["source"], meta["open_folder"]["path"]), ("folder", str(self.dir)))
        self.assertEqual(self.names(upload.collect_files(folder="open", kind="images",
                                                         list_open=lambda: self.open_win)[0]), ["a.png", "b.jpg"])
        self.assertEqual(self.names(upload.collect_files(folder=str(self.dir), kind="videos")[0]), ["c.mp4"])
        self.assertEqual(len(upload.collect_files(folder=str(self.dir), kind="all")[0]), 4)
        files, meta = upload.collect_files(folder=str(self.dir), limit=2)
        self.assertEqual((len(files), meta["total_matched"], meta["truncated"]), (2, 3, True))

    def test_folder_open_uses_explorer_by_default(self):
        with mock.patch("desktop.explorer.list_open_folders", return_value=self.open_win) as m:
            files, _ = upload.collect_files(folder="open")
        m.assert_called_once()
        self.assertEqual(len(files), 3)
        with mock.patch("desktop.explorer.list_open_folders", return_value=[]):
            with self.assertRaises(upload.UploadError):
                upload.collect_files(folder="open")

    def test_strict_file_validation(self):
        with self.assertRaises(upload.UploadError) as cm:
            upload.collect_files(paths=[str(self.dir / "a.png"), str(self.dir / "nope.jpg")])
        self.assertIn("nope.jpg", str(cm.exception))
        with self.assertRaises(upload.UploadError):
            upload.collect_files(paths=[str(self.dir)])          # 目录不能当文件
        with self.assertRaises(upload.UploadError):
            upload.collect_files()                               # 两个参数都没给
        with self.assertRaises(upload.UploadError):
            upload.collect_files(folder=str(self.dir), kind="docs")
        files, _ = upload.collect_files(paths=[str(self.dir / "a.png"), str(self.dir / "a.png")])
        self.assertEqual(len(files), 1)                          # 去重

    def test_windows_multi_file_format(self):
        self.assertEqual(upload.quote_windows_names(["file1.jpg", "图 2.png"]), '"file1.jpg" "图 2.png"')
        with self.assertRaises(upload.UploadError):
            upload.quote_windows_names(['bad".jpg'])
        files = [self.dir / "a.png", self.dir / "b.jpg"]
        plan = upload.plan_upload(files, "windows")
        self.assertEqual(plan.strategy, "win-multi")
        self.assertEqual(plan.typed, [str(self.dir), '"a.png" "b.jpg"'])
        self.assertEqual(plan.dsl[0], "press alt+n")
        self.assertEqual(plan.dsl[-1], "press enter")
        single = upload.plan_upload([self.dir / "a.png"], "windows", submit=False)
        self.assertEqual(single.typed, [str(self.dir / "a.png")])
        self.assertNotIn("press enter", single.dsl)
        with self.assertRaises(upload.UploadError):                # 跨目录多选
            upload.plan_upload([self.dir / "a.png", self.other / "z.jpg"], "windows")

    def test_macos_and_linux_plans(self):
        mac = upload.plan_upload([self.dir / "a.png"], "macos")
        self.assertEqual(mac.dsl[0], "press cmd+shift+g")
        self.assertEqual(mac.dsl[-3:], ["press enter", "wait 0.6", "press enter"])
        with self.assertRaises(upload.UploadError):                # 目录里还有别的文件，不能按名多选
            upload.plan_upload([self.dir / "a.png", self.dir / "b.jpg"], "macos")
        sel = upload.plan_upload([self.dir / "a.png", self.dir / "b.jpg"], "macos", select_all=True)
        self.assertEqual(sel.strategy, "select-all")
        self.assertTrue(sel.warnings)
        self.assertIn("press cmd+a", sel.dsl)
        lin = upload.plan_upload([self.other / "z.jpg"], "linux")
        self.assertEqual(lin.dsl[0], "press ctrl+l")
        exact = upload.plan_upload([self.other / "z.jpg"], "linux")
        self.assertEqual(exact.strategy, "single-path")

    def test_dialog_detection(self):
        self.assertTrue(upload.detect_dialog("打开", ElementTable())[0])
        self.assertTrue(upload.detect_dialog("File Upload", ElementTable())[0])
        self.assertTrue(upload.detect_dialog("", ElementTable(dialog_elements()))[0])
        self.assertFalse(upload.detect_dialog("示例页面 - Google Chrome", ElementTable())[0])

    def test_runner_dry_run_previews_without_touching(self):
        b = FakeBackend(platform="windows")
        r = DesktopRunner(b, None, mode="dry-run")
        rep = r.upload_files(folder="open", kind="images", list_open=lambda: self.open_win)
        d = rep.to_dict()
        self.assertTrue(d["ok"], d)
        self.assertEqual(b.log, [])
        self.assertEqual(b.typed, [])
        self.assertTrue(all(x["status"] == "dry-run" for x in d["results"]))
        self.assertEqual(d["upload"]["plan"]["typed"], [str(self.dir.resolve()), '"a.png" "b.jpg"'])
        self.assertFalse(d["upload"]["dialog_detected"])
        self.assertTrue(d["upload"]["plan"]["warnings"])
        self.assertIn("演练", d["done"])

    def test_runner_drive_requires_dialog_unless_forced(self):
        b = FakeBackend(platform="windows")
        r = DesktopRunner(b, None, mode="drive")
        rep = r.upload_files(paths=[str(self.dir / "a.png")])
        self.assertTrue(rep.errors and not rep.results)
        self.assertEqual(b.log, [])
        rep = r.upload_files(paths=[str(self.dir / "a.png")], force=True)
        self.assertTrue(rep.ok, rep.to_dict())
        self.assertEqual(b.typed, [str(self.dir / "a.png")])

    def test_runner_drive_in_dialog_with_cursor_hints(self):
        b = FakeBackend(platform="windows", window_title="打开", elements=dialog_elements())
        cur, ov = rec_cursor(motion_ms=220.0)
        r = DesktopRunner(b, None, mode="drive", cursor=cur)
        rep = r.upload_files(paths=[str(self.dir / "a.png"), str(self.dir / "b.jpg")])
        d = rep.to_dict()
        self.assertTrue(d["ok"], d)
        self.assertTrue(d["upload"]["dialog_detected"])
        self.assertEqual(b.typed, [str(self.dir.resolve()), '"a.png" "b.jpg"'])
        self.assertEqual(b.log[-1], "drive:press enter")
        self.assertIn((550, 615), ov.moves)                      # 滑到“文件名”框
        self.assertEqual(ov.pulses[-1][:2], (865, 665))           # 确认时在“打开”按钮处涟漪
        self.assertIn("2 个文件", d["done"])

    def test_runner_missing_file_never_types(self):
        b = FakeBackend(platform="windows", window_title="打开")
        r = DesktopRunner(b, None, mode="drive")
        rep = r.upload_files(paths=[str(self.dir / "ghost.jpg")])
        self.assertTrue(rep.errors and "ghost.jpg" in rep.errors[0])
        self.assertEqual((b.log, b.typed), ([], []))


# ======================================================================== 设置：光标预设 / 主题 / assist_tier

class TestSettingsPrefs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.json"
        prefs.clear_cache()

    def tearDown(self):
        prefs.clear_cache()
        self.tmp.cleanup()

    def write(self, patch):
        st = ss.SettingsStore(self.path, persist=True)
        st.update(patch)
        time.sleep(0.02)  # 确保文件签名（mtime_ns/size）变化
        return st

    def test_store_validates_new_fields(self):
        st = ss.SettingsStore.memory()
        self.assertIsNone(st.get("preferences")["cursor_preset"])
        self.assertEqual(st.get("desktop")["assist_tier"], "auto")
        pub = st.update({"preferences": {"cursor_preset": "Gentle", "cursor_theme": "amber"},
                         "desktop": {"assist_tier": "assisted"}})
        self.assertEqual(pub["preferences"]["cursor_preset"], "gentle")
        self.assertEqual(pub["preferences"]["cursor_theme"], "amber")
        self.assertEqual(pub["desktop"]["assist_tier"], "assisted")
        for bad in ({"preferences": {"cursor_preset": "turbo"}}, {"preferences": {"cursor_theme": "pink"}},
                    {"desktop": {"assist_tier": "max"}}, {"chat": {"assist_tier": "strong"}}):
            with self.assertRaises(ss.SettingsError):
                st.update(bad)
        self.assertEqual(st.get("preferences")["cursor_preset"], "gentle")  # 失败不改原值
        st.update({"preferences": {"cursor_preset": None}})
        self.assertIsNone(st.get("preferences")["cursor_preset"])

    def test_bad_values_on_disk_fall_back(self):
        self.path.write_text(json.dumps({"preferences": {"cursor_preset": "warp", "cursor_theme": "violet"},
                                         "desktop": {"assist_tier": "???"}}), encoding="utf-8")
        st = ss.SettingsStore(self.path)
        self.assertIsNone(st.get("preferences")["cursor_preset"])
        self.assertEqual(st.get("preferences")["cursor_theme"], "violet")
        self.assertEqual(st.get("desktop")["assist_tier"], "auto")

    def test_profile_keeps_assist_tier(self):
        st = ss.SettingsStore.memory()
        st.update({"desktop": {"assist_tier": "strong"}})
        st.save_profile("强模型")
        st.update({"desktop": {"assist_tier": "assisted"}})
        st.switch_profile("强模型")
        self.assertEqual(st.get("desktop")["assist_tier"], "strong")

    def test_read_prefs_hot_reload_from_file(self):
        env = {"AV_CONFIG_PATH": str(self.path)}
        self.assertEqual(prefs.read_desktop_prefs(env)["source"], "default")   # 文件还不存在
        self.write({"preferences": {"cursor_preset": "fast", "cursor_theme": "emerald"},
                    "desktop": {"assist_tier": "standard"}})
        p = prefs.read_desktop_prefs(env)
        self.assertEqual((p["cursor_preset"], p["cursor_theme"], p["assist_tier"]), ("fast", "emerald", "standard"))
        self.write({"preferences": {"cursor_preset": "gentle"}})
        self.assertEqual(prefs.read_desktop_prefs(env)["cursor_preset"], "gentle")  # 不重启即生效
        self.assertEqual(prefs.read_desktop_prefs({**env, "AV_DESKTOP_SETTINGS": "0"})["source"], "default")

    def test_cursor_config_from_env_reads_settings(self):
        self.write({"preferences": {"cursor_preset": "gentle", "cursor_theme": "amber"}})
        with clean_env({"AV_CONFIG_PATH": str(self.path)}):
            cfg = CursorConfig.from_env()
            self.assertEqual((cfg.motion_ms, cfg.theme, cfg.enabled, cfg.preset), (290.0, "amber", True, "gentle"))
            os.environ["AV_VIRTUAL_CURSOR_MS"] = "150"
            os.environ["AV_VIRTUAL_CURSOR_THEME"] = "violet"
            cfg = CursorConfig.from_env()
            self.assertEqual((cfg.motion_ms, cfg.theme), (150.0, "violet"))   # 环境变量优先
        self.write({"preferences": {"cursor_preset": "off"}})
        with clean_env({"AV_CONFIG_PATH": str(self.path)}):
            self.assertFalse(CursorConfig.from_env().enabled)
            os.environ["AV_DESKTOP_SETTINGS"] = "0"
            cfg = CursorConfig.from_env()
        self.assertEqual((cfg.enabled, cfg.motion_ms, cfg.theme), (True, 90.0, "cyan"))

    def test_runner_hot_applies_cursor_settings(self):
        store = ss.SettingsStore.memory()
        cur, ov = rec_cursor(motion_ms=220.0)
        r = DesktopRunner(FakeBackend(platform="windows"), None, mode="drive", cursor=cur, prefs_store=store)
        self.assertFalse(r.sync_cursor_settings())                       # 没设置偏好：不动
        store.update({"preferences": {"cursor_preset": "fast", "cursor_theme": "violet"}})
        r.click_element("确定")
        self.assertEqual((cur.config.motion_ms, cur.config.theme, cur.config.preset), (110.0, "violet", "fast"))
        self.assertIn("violet", ov.themes)
        self.assertFalse(r.sync_cursor_settings())                       # 没变化不重复应用
        cur.configure(theme="cyan")                                      # 临时手动切换（如 desktop_cursor）保持到配置再变
        r.type_text("x", mode="dry-run")
        self.assertEqual(cur.config.theme, "cyan")
        store.update({"preferences": {"cursor_preset": "off"}})
        r.act("click #2", mode="drive")
        self.assertFalse(cur.enabled)
        moves = len(ov.moves)
        r.click_element("确定")
        self.assertEqual(len(ov.moves), moves)                           # 关闭后不再绘制
        store.update({"preferences": {"cursor_preset": "gentle"}})
        r.fill_form({"搜索": "abc"}, mode="drive")
        self.assertTrue(cur.enabled)
        self.assertEqual(cur.config.motion_ms, 290.0)

    def test_runner_hot_reload_across_processes_via_file(self):
        with clean_env({"AV_CONFIG_PATH": str(self.path)}):
            cur, _ = rec_cursor(motion_ms=220.0)
            r = DesktopRunner(FakeBackend(platform="windows"), None, mode="drive")
            r.attach_cursor(cur)                                         # 视为 runner 自己的光标
            self.write({"preferences": {"cursor_preset": "fast"}})       # 另一个进程（配置后台）保存
            r.click_element("确定")
            self.assertEqual(cur.config.motion_ms, 110.0)

    def test_settings_spec_and_live_assist_tier(self):
        self.write({"chat": {"base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b", "auth": "none"},
                    "desktop": {"assist_tier": "assisted"}})
        env = {"AV_CONFIG_PATH": str(self.path)}
        spec = P.settings_spec(env=env)
        self.assertEqual((spec["name"], spec["assist_tier"]), (P.SETTINGS_SPEC_NAME, "assisted"))
        self.assertEqual(P.settings_spec(env={**env, "AV_MODEL_ASSIST": "strong"})["assist_tier"], "auto")
        planner = P.ProviderPlanner(spec, env=env)
        self.assertEqual(planner.capability.tier, "assisted")
        self.write({"desktop": {"assist_tier": "strong"}})
        self.assertEqual(planner.capability.tier, "strong")             # 热生效
        planner_env = P.ProviderPlanner(spec, env={**env, "AV_MODEL_ASSIST": "standard"})
        self.assertEqual(planner_env.capability.tier, "standard")       # 环境变量优先
        self.write({"desktop": {"assist_tier": "auto"}})
        self.assertEqual(planner.capability.tier, "assisted")           # 回到规格值


# ======================================================================== DslEmitter 畸形 JSON 修复

class TestJsonRepair(unittest.TestCase):
    def emit(self, protocol, text, repair=True):
        e = P.DslEmitter(protocol, "norm1000", repair=repair)
        return e.text(text) + e.finish(False), e

    def test_lenient_loads(self):
        self.assertEqual(P.lenient_json_loads("{'action': 'click', 'element': 3,}"), {"action": "click", "element": 3})
        self.assertEqual(P.lenient_json_loads('```json\n{"action": "type", "text": "a, b}]",}\n```'),
                         {"action": "type", "text": "a, b}]"})
        self.assertEqual(P.lenient_json_loads("{action: 'press', keys: 'enter', ok: True, x: None}"),
                         {"action": "press", "keys": "enter", "ok": True, "x": None})
        self.assertEqual(P.lenient_json_loads("{'text': \"it's\"}"), {"text": "it's"})
        self.assertEqual(P.lenient_json_loads("[{'action':'click','x':500,'y':300},]"),
                         [{"action": "click", "x": 500, "y": 300}])
        with self.assertRaises(ValueError):
            P.lenient_json_loads("完全不是 JSON {{{")

    def test_json_actions_trailing_comma_and_single_quotes(self):
        out, e = self.emit("json_actions", "{'action': 'click', 'element': 1,}\n{\"action\": \"type\", \"text\": \"你好\",}\n")
        self.assertEqual(out, 'click #1\ntype "你好"\n')
        self.assertEqual((e.bad, e.repaired), (0, 2))

    def test_json_actions_fenced_pretty_printed_block(self):
        text = "好的，动作如下：\n```json\n[\n  {\"action\": \"click\", \"element\": 2},\n  {'action': 'press', 'keys': 'enter'},\n]\n```\n"
        out, e = self.emit("json_actions", text)
        self.assertIn("click #2\npress enter\n", out)
        self.assertEqual(e.bad, 0)
        out, _ = self.emit("json_actions", '```json {"action": "scroll", "direction": "down", "amount": 3} ```\n')
        self.assertEqual(out, "scroll down 3\n")
        out, e = self.emit("json_actions", '```json\n{"action": "click",\n "element": 1}')  # 无结尾换行 / 围栏
        self.assertEqual((out, e.bad), ("click #1\n", 0))

    def test_tool_call_args_repaired(self):
        e = P.DslEmitter("tool_call", "norm1000")
        self.assertEqual(e.tool("computer_action", "{'action': 'press', 'keys': 'ctrl+f',}"), "press ctrl+f\n")
        self.assertEqual(e.tool("click", '```json\n{"element": 1}\n```'), "click #1\n")
        self.assertEqual(e.bad, 0)
        self.assertEqual(e.tool("computer_action", "垃圾"), "")
        self.assertEqual(e.bad, 1)
        out, e2 = self.emit("tool_call", "```json\n{'action': 'done', 'text': '完成',}\n```\n")  # 无工具调用 → 文本兜底
        self.assertEqual(out, 'done "完成"\n')

    def test_repair_off_keeps_strict_behavior(self):
        out, e = self.emit("json_actions", "{'action': 'click', 'element': 1}\n", repair=False)
        self.assertEqual((out, e.bad), ("", 1))
        e = P.DslEmitter("tool_call", "norm1000", repair=False)
        self.assertEqual(e.tool("computer_action", "{'action': 'click'}"), "")

    def test_truncated_multiline_counts_bad(self):
        e = P.DslEmitter("json_actions", "norm1000")
        self.assertEqual(e.text('[\n {"action": "click", "element": 1},\n'), "")
        self.assertEqual(e.finish(True), "")
        self.assertEqual(e.bad, 1)


# ======================================================================== MCP 接入与指引

class TestMcpAndDocs(unittest.TestCase):
    def call(self, runner, *calls):
        reqs = [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call", "params": {"name": n, "arguments": a}}
                for i, (n, a) in enumerate(calls)]
        reqs.insert(0, {"jsonrpc": "2.0", "id": 0, "method": "tools/list"})
        out = io.BytesIO()
        cli.mcp_serve(runner, stdin=io.BytesIO("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reqs)
                                               .encode("utf-8")), stdout=out)
        return {m["id"]: m for m in map(json.loads, out.getvalue().decode("utf-8").splitlines())}

    def test_mcp_click_and_upload(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        f = Path(tmp.name) / "图1.jpg"
        f.write_bytes(b"x")
        r = DesktopRunner(FakeBackend(platform="windows"), None, mode="dry-run")
        res = self.call(r, ("desktop_click_element", {"query": "没有这个"}),
                        ("desktop_click_element", {"query": "搜索", "type_text": "hi", "enter": True}),
                        ("desktop_upload_files", {"paths": [str(f)]}),
                        ("desktop_upload_files", {"paths": [str(Path(tmp.name) / "missing.png")]}),
                        ("desktop_click_element", {}))
        tools = {t["name"]: t for t in res[0]["result"]["tools"]}
        self.assertEqual(tools["desktop_click_element"]["inputSchema"]["required"], ["query"])
        self.assertIn("folder", tools["desktop_upload_files"]["inputSchema"]["properties"])
        miss = res[1]["result"]
        self.assertTrue(miss["isError"])
        self.assertTrue(json.loads(miss["content"][0]["text"])["candidates"])
        hit = json.loads(res[2]["result"]["content"][0]["text"])
        self.assertEqual([x["status"] for x in hit["results"]], ["dry-run"] * 3)
        up = json.loads(res[3]["result"]["content"][0]["text"])
        self.assertFalse(res[3]["result"]["isError"])
        self.assertEqual(up["upload"]["files"], [str(f.resolve())])
        self.assertTrue(res[4]["result"]["isError"])
        self.assertTrue(res[5]["result"]["isError"])

    def test_instructions_and_skill_document_new_tools(self):
        for word in ("desktop_click_element", "desktop_upload_files", "desktop_explorer", "desktop_fill_form",
                     "desktop_type", "desktop_act", "虚拟光标", "确认"):
            self.assertIn(word, cli.MCP_INSTRUCTIONS)
        self.assertIn("无需另配桌面模型", cli.MCP_INSTRUCTIONS)
        skill = (ROOT / "skill" / "agent-voice" / "SKILL.md").read_text(encoding="utf-8")
        for word in ("desktop_click_element", "desktop_upload_files", "免配独立模型", "candidates"):
            self.assertIn(word, skill)

    def test_settings_page_has_new_controls(self):
        html = (ROOT / "app" / "ui" / "settings.html").read_text(encoding="utf-8")
        for token in ('id="pCursor"', 'data-v="gentle"', 'id="pCurTheme"', 'id="dTier"', "cursor_preset",
                      "cursor_theme", "assist_tier"):
            self.assertIn(token, html)

    def test_cli_click_and_upload_subcommands(self):
        p = cli.build_parser()
        a = p.parse_args(["click", "搜索", "--type-text", "你好", "--enter", "--fake"])
        self.assertEqual((a.query, a.type_text, a.enter, a.func), ("搜索", "你好", True, cli.cmd_click))
        a = p.parse_args(["upload", "--folder", "open", "--kind", "images", "--fake"])
        self.assertEqual((a.folder, a.kind, a.limit, a.func), ("open", "images", 9, cli.cmd_upload))


if __name__ == "__main__":
    unittest.main()
