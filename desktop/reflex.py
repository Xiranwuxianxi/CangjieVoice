"""语音客户端的安全单步快执行，失败时将原话交给宿主。"""
import os
import time
import importlib

_runner = None


def try_reflex(text, settings=None, runner=None):
    global _runner
    try:
        from .protocol import ExecutionMode, Platform
        from .safety import SafetyGate
        flag = os.environ.get("AV_INSTANT_REFLEX")
        if flag is not None:
            enabled = flag.strip() == "1"
        else:
            if settings is None:
                settings = importlib.import_module("settings_store").SettingsStore()
            enabled = settings.get("instant_reflex").get("enabled", True)
        if not enabled:
            return text
        if runner is None:
            if _runner is None:
                from .backends import create_backend
                from .runner import DesktopRunner
                backend = create_backend()
                if not backend.available():
                    return text
                _runner = DesktopRunner(backend, mode=ExecutionMode.DRIVE, input_guard_ms=1500, prefetch=False)
            runner = _runner
        idle = runner.backend.user_idle_ms()
        if idle is None or idle < 1500:
            return text
        foreground = runner._foreground_fast()
        if foreground is None:
            return text
        platform = getattr(runner.backend, "platform", None) or Platform.current()
        match = runner.router.route(text, platform, foreground[1], foreground[0])
        allowed = {"scroll-down", "scroll-up", "scroll-left", "scroll-right", "page-down", "page-up",
                   "video-fullscreen", "video-exit-fullscreen", "video-play-pause", "video-mute",
                   "video-forward", "video-back", "video-next", "next-tab", "prev-tab",
                   "maximize-window", "minimize-window", "open"}
        if match is None or match.label not in allowed or len(match.dsl) != 1:
            return text
        commands = runner.zero_capture_commands(match.dsl)
        if not commands or SafetyGate(Platform.parse(platform), ExecutionMode.DRIVE).check(commands[0]).verdict != "allow":
            return text
        start = time.perf_counter()
        if match.label == "open":
            focus = getattr(runner.backend, "_focus_running_window", None)
            idle = runner.backend.user_idle_ms()
            if not callable(focus) or idle is None or idle < 1500:
                return text
            result = focus(commands[0].text)
            if isinstance(result, str) and result.startswith("FocusWindow "):
                elapsed = (time.perf_counter() - start) * 1000
                return f"[已本地秒执行 {elapsed:.0f}ms] {result}｜原话：{text}"
            return text
        report = runner.run(text, ExecutionMode.DRIVE)
        if report.route == "instant" and report.ok and len(report.results) == 1 and report.results[0].status == "executed":
            elapsed = (time.perf_counter() - start) * 1000
            return f"[已本地秒执行 {elapsed:.0f}ms] {match.label}（{match.dsl[0]}）｜原话：{text}"
    except Exception:
        pass
    return text
