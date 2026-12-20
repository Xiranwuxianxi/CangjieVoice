"""DesktopRunner：截屏 → 快通道 / 流式规划 → StreamGuard + LineParser → SafetyGate → 后端执行。

instant 零截屏快通道：run() 先只取前台窗口（标题/进程名，不截屏不编码）试 InstantRouter；
命中的 DSL 全部不引用 #N 元素、不带坐标时直接执行，跳过 observe()（这类命令的安全判定本来就不依赖截图和元素表）。
AgentVoiceBridge：经 HTTP 消费 AgentVoice 语音总线（/listen 听、/say 说），把“说话 → 识别 → 界面操作 → 语音反馈”串成闭环。

语音服务 server.py 保持纯语音总线，不知道桌面控制的存在；两者只通过 127.0.0.1:8765 的 HTTP 接口解耦。
默认执行模式是 dry-run：只报告“将会做什么”，不碰鼠标键盘。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .backends.base import DesktopBackend
from .deepseek import PlannerError, PlanRequest
from .dsl import LineParser, StreamGuard
from .instant import InstantRouter
from .protocol import ActionCommand, ActionResult, ChangeGate, ElementTable, ExecutionMode, Platform, ScreenFrame, UIElement
from .safety import ConfirmFn, SafetyGate

VOICE_URL = "http://127.0.0.1:8765"
EXIT_PHRASES = re.compile(r"^(?:结束|退出|停止|关闭)(?:桌面)?(?:控制|操作|模式)?$|^(?:stop|exit|quit)(?: desktop)?$", re.I)
YES = re.compile(r"^(?:确认|确定|是的?|好的?|可以|执行|对|没问题|yes|yeah|ok|okay|confirm|sure)", re.I)


@dataclass
class RunReport:
    text: str
    mode: str
    route: str = ""                  # instant / planner / act / none
    results: List[ActionResult] = field(default_factory=list)
    spoken: List[str] = field(default_factory=list)
    done: Optional[str] = None
    errors: List[str] = field(default_factory=list)
    parse_errors: List[List[str]] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)   # 截断丢弃的残行
    truncated: bool = False
    stopped: bool = False            # 急停
    diverged: bool = False           # 流式分片前缀分叉，已中止
    rounds: int = 0
    timing: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.stopped and all(r.ok for r in self.results)

    def counts(self) -> dict:
        c: dict = {}
        for r in self.results:
            c[r.status] = c.get(r.status, 0) + 1
        return c

    def summary(self) -> str:
        """给语音反馈用的一句话。"""
        if self.stopped:
            return "已急停，后面的操作都没有执行。"
        if self.errors and not self.results:
            return "没做成：" + self.errors[0][:60]
        c = self.counts()
        writes = [r for r in self.results if r.command.is_write]
        parts = []
        if self.mode == ExecutionMode.DRY_RUN.value and writes:
            parts.append(f"演练模式，将执行 {len(writes)} 步，实际没有操作")
        elif c.get("executed"):
            parts.append(f"已执行 {c['executed']} 步")
        blocked = c.get("blocked", 0) + c.get("denied", 0)
        if blocked:
            parts.append(f"{blocked} 步被安全闸门拦下")
        if c.get("error"):
            parts.append(f"{c['error']} 步出错")
        if self.done:
            parts.insert(0, self.done)
        if not parts:
            parts.append("没有需要执行的操作" if not self.spoken else "")
        return "，".join(p for p in parts if p) + ("。" if parts and parts[-1] else "")

    def to_dict(self) -> dict:
        return {"text": self.text, "mode": self.mode, "route": self.route, "ok": self.ok, "rounds": self.rounds,
                "done": self.done, "spoken": self.spoken, "results": [r.to_dict() for r in self.results],
                "counts": self.counts(), "errors": self.errors, "parse_errors": self.parse_errors,
                "dropped": self.dropped, "truncated": self.truncated, "stopped": self.stopped,
                "diverged": self.diverged, "timing": self.timing, "summary": self.summary()}


class _Stop(Exception):
    """急停：中止本次运行余下的全部动作。"""


class DesktopRunner:
    def __init__(self, backend: DesktopBackend, planner=None, mode=ExecutionMode.DRY_RUN,
                 confirm: Optional[ConfirmFn] = None, voice: Optional["AgentVoiceBridge"] = None,
                 instant: bool = True, max_rounds: Optional[int] = None, gate: Optional[ChangeGate] = None,
                 log: Optional[Callable[[str], None]] = None):
        self.backend = backend
        self.planner = planner
        self.mode = ExecutionMode.parse(mode)
        self.confirm = confirm
        self.voice = voice
        self.router = InstantRouter() if instant else None
        self.max_rounds = max_rounds
        self.gate = gate or ChangeGate()
        self._log = log

    def log(self, msg: str) -> None:
        if self._log:
            self._log(msg)

    # ------------------------------------------------------------ 观察
    def observe(self):
        frame = self.backend.capture()
        try:
            elements = self.backend.elements(frame)
        except Exception as e:  # 元素表只是加速项，失败时退化为纯视觉
            self.log(f"元素表获取失败：{type(e).__name__}: {e}")
            elements = ElementTable()
        return frame, elements

    # ------------------------------------------------------------ 零截屏快通道
    def _foreground_fast(self):
        """(标题, 进程名)；后端不支持或出错时返回 None（退回截屏后再路由）。"""
        try:
            info = self.backend.foreground_info()
            title, proc = info[0], info[1]
            return str(title or ""), str(proc or "")
        except Exception as e:
            self.log(f"前台窗口信息获取失败：{type(e).__name__}: {e}")
            return None

    @staticmethod
    def zero_capture_commands(dsl: List[str]) -> Optional[List[ActionCommand]]:
        """instant DSL 能否不截屏执行：全部能解析、都不引用 #N、都不带坐标时返回命令列表，否则 None。"""
        parser = LineParser(1, 1, "norm1000", ElementTable(), source="instant")
        cmds = parser.parse_all("\n".join(dsl) + "\n")
        if parser.errors or not cmds:
            return None
        for c in cmds:
            if c.element_id is not None or c.has_point or c.x2 is not None or c.y2 is not None:
                return None
        return cmds

    def _run_instant(self, ctx: "_Ctx", m, elements: ElementTable, cmds: Optional[List[ActionCommand]] = None):
        rep, frame = ctx.rep, ctx.frame
        rep.route = "instant"
        rep.rounds = 1
        rep.timing["route_ms"] = round(m.elapsed_ms, 3)
        rep.timing["instant"] = m.label
        parser = None
        try:
            if cmds is None:
                parser = LineParser(frame.width, frame.height, "norm1000", elements, source="instant")
                cmds = parser.parse_all("\n".join(m.dsl) + "\n")
            for cmd in cmds:
                ctx.handle(cmd)
        except _Stop:
            rep.stopped = True
        if parser is not None:
            rep.parse_errors += [list(e) for e in parser.errors]
        return ctx.finish()

    # ------------------------------------------------------------ 入口
    def run(self, text: str, mode=None) -> RunReport:
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        rep = RunReport(text=text, mode=mode.value)
        t0 = time.perf_counter()
        m = None
        if self.router is not None:
            fg = self._foreground_fast()
            if fg is not None:
                rep.timing["foreground_ms"] = round((time.perf_counter() - t0) * 1000, 3)
                plat = getattr(self.backend, "platform", None) or Platform.current()
                m = self.router.route(text, plat, fg[1], fg[0])
                cmds = self.zero_capture_commands(m.dsl) if m is not None else None
                if cmds is not None:
                    size = None
                    try:
                        size = self.backend.screen_size()
                    except Exception:
                        size = None
                    w, h = size if size else (1, 1)
                    frame = ScreenFrame(w, h, platform=Platform.parse(plat),
                                        window_title=fg[0], process_name=fg[1])
                    rep.timing["capture_ms"] = 0.0
                    rep.timing["zero_capture"] = True
                    ctx = _Ctx(self, rep, mode, frame, ElementTable(), t0)
                    return self._run_instant(ctx, m, ctx.elements, cmds)
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            rep.route = "none"
            return rep
        rep.timing["capture_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        self.gate.check(frame)
        ctx = _Ctx(self, rep, mode, frame, elements, t0)

        if self.router is not None:
            # 前台信息拿到且已命中（但需要元素/坐标）时直接用那次结果，避免重复路由改动“再来一次”状态；
            # 没命中时按截屏帧的前台信息再试一次（未命中不改状态，无副作用）
            if m is None:
                m = self.router.route(text, frame.platform, frame.process_name, frame.window_title)
            if m is not None:
                return self._run_instant(ctx, m, elements)

        if self.planner is None:
            rep.route = "none"
            rep.errors.append("快通道没有命中，且没有配置规划器（设置 DEEPSEEK_API_KEY 或使用 --fake）")
            return ctx.finish()
        rep.route = "planner"
        return self._plan_loop(ctx, text)

    def act(self, dsl_text: str, mode=None, coordinate_space: str = "norm1000", source: str = "mcp") -> RunReport:
        """直接执行一段 DSL（MCP desktop_act）：同样经过 SafetyGate 与模式检查。"""
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        rep = RunReport(text=dsl_text, mode=mode.value, route="act", rounds=1)
        t0 = time.perf_counter()
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            return rep
        ctx = _Ctx(self, rep, mode, frame, elements, t0)
        parser = LineParser(frame.width, frame.height, coordinate_space, elements, source=source)
        try:
            for cmd in parser.parse_all(dsl_text if dsl_text.endswith("\n") else dsl_text + "\n"):
                ctx.handle(cmd)
        except _Stop:
            rep.stopped = True
        rep.parse_errors += [list(e) for e in parser.errors]
        return ctx.finish()

    # ------------------------------------------------------------ 规划循环
    def _plan_loop(self, ctx: "_Ctx", text: str) -> RunReport:
        rep, mode = ctx.rep, ctx.mode
        rounds = self.max_rounds or (3 if mode.executes else 1)
        history: List[str] = []
        for rnd in range(1, rounds + 1):
            rep.rounds = rnd
            req = PlanRequest(task=text, frame=ctx.frame, elements=ctx.elements, history=list(history),
                              mode=mode, round=rnd)
            guard = StreamGuard()
            parser = LineParser(ctx.frame.width, ctx.frame.height, getattr(self.planner, "coordinate_space", "norm1000"),
                                ctx.elements, source="model")
            first_round_results = len(rep.results)
            stream = None
            tp = time.perf_counter()
            try:
                stream = self.planner.stream(req)
                for offset, chunk in stream:
                    new = guard.accept(offset, chunk)
                    if guard.diverged:
                        rep.diverged = True
                        rep.errors.append("流式分片与已执行前缀不一致（代理重试分叉），已中止")
                        break
                    for cmd in parser.feed(new):
                        ctx.handle(cmd)
                    if ctx.finished:
                        break
                timing = stream.timing
                if not ctx.finished and not rep.diverged:
                    rep.truncated = rep.truncated or timing.truncated
                    for cmd in parser.finish(truncated=timing.truncated or timing.incomplete):
                        ctx.handle(cmd)
                if parser.dropped:
                    rep.dropped.append(parser.dropped)
                rep.timing.setdefault("rounds", []).append(timing.to_dict())
                if rnd == 1:
                    rep.timing["ttft_ms"] = None if timing.ttft_ms is None else round(timing.ttft_ms, 1)
            except _Stop:
                rep.stopped = True
            except PlannerError as e:
                rep.errors.append(str(e))
            finally:
                if stream is not None:
                    stream.close()
                rep.timing.setdefault("plan_ms", []).append(round((time.perf_counter() - tp) * 1000, 1))
            rep.parse_errors += [list(e) for e in parser.errors]
            if ctx.finished or rep.errors or rep.stopped or not mode.executes:
                break
            executed = [r for r in rep.results[first_round_results:] if r.status == "executed" and r.command.is_write]
            if not executed:
                break
            for r in rep.results[first_round_results:]:
                history.append(f"{r.command.to_dsl()} → {r.status}{('：' + r.detail) if r.detail else ''}")
            try:
                ctx.frame, ctx.elements = self.observe()
            except Exception as e:
                rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
                break
            decision = self.gate.check(ctx.frame)
            history.append(f"[屏幕{'有变化' if decision.changed else '无明显变化'}（{decision.reason}，MAD={decision.mad:.2f}）]")
        return ctx.finish()


class _Ctx:
    """一次运行内的执行上下文：安全检查、焦点跟踪、say/done 处理。"""

    def __init__(self, runner: DesktopRunner, rep: RunReport, mode: ExecutionMode, frame: ScreenFrame,
                 elements: ElementTable, t0: float):
        self.r = runner
        self.rep = rep
        self.mode = mode
        self.frame = frame
        self.elements = elements
        self.t0 = t0
        self.safety = SafetyGate(frame.platform, mode, runner.confirm)
        self.focused: Optional[UIElement] = None
        self.finished = False

    def _target(self, cmd: ActionCommand) -> Optional[UIElement]:
        if cmd.element_id is not None:
            return self.elements.get(cmd.element_id)
        if cmd.has_point:
            return self.elements.hit(cmd.x, cmd.y)
        if cmd.verb == "type":
            return self.focused
        return None

    def _add(self, res: ActionResult) -> None:
        if "first_action_ms" not in self.rep.timing:
            self.rep.timing["first_action_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        self.rep.results.append(res)
        self.r.log(f"[{res.status}] {res.command.to_dsl()} {res.level} {res.detail}")

    def handle(self, cmd: ActionCommand) -> None:
        if self.finished:
            return
        if self.r.backend.emergency_stop():
            self.rep.stopped = True
            self._add(ActionResult(cmd, "skipped", "急停已触发"))
            raise _Stop()
        if cmd.verb == "say":
            self.rep.spoken.append(cmd.text or "")
            if self.r.voice is not None and cmd.text:
                # 边说边做：不等念完就继续执行后面的界面动作（语音总线不支持 wait 时退回阻塞）
                try:
                    self.r.voice.say(cmd.text, wait=False)
                except TypeError:
                    self.r.voice.say(cmd.text)
            self._add(ActionResult(cmd, "spoken", cmd.text or "", "L0"))
            return
        if cmd.verb == "done":
            self.rep.done = cmd.text or ""
            self.finished = True
            self._add(ActionResult(cmd, "done", cmd.text or "", "L0"))
            return

        target = self._target(cmd)
        if self.mode is ExecutionMode.DRY_RUN:
            d = self.safety.check(cmd, target, self.elements)
            if d.verdict == "deny":
                self._add(ActionResult(cmd, "denied", d.reason, d.level))
                return
            res = self.r.backend.execute(cmd, self.mode)
            if d.verdict == "confirm":
                res.detail += f"（实际执行时需确认：{d.reason}）"
            res.level = d.level
        else:
            d = self.safety.evaluate(cmd, target, self.elements, interactive=True)
            if not d.allowed:
                self._add(ActionResult(cmd, "denied" if d.verdict == "deny" else "blocked", d.reason, d.level))
                return
            res = self.r.backend.execute(cmd, self.mode)
            res.level = d.level
            if d.fast_path:
                res.detail += "（L3 快路径）"
        if cmd.is_write and target is not None and cmd.verb in ("click", "focus", "type", "double"):
            self.focused = target
        self._add(res)

    def finish(self) -> RunReport:
        self.rep.timing["total_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        return self.rep


# ---------------------------------------------------------------- 语音总线

class AgentVoiceBridge:
    """AgentVoice HTTP 客户端：POST /listen {agent, timeout} → {text}；POST /say {agent, text} → {interrupted, heard}。
    say(text, wait=False) 发 {"wait": false}：语音服务入队后立即返回 {queued, speaking}，不等念完。"""

    def __init__(self, base_url: str = VOICE_URL, agent: str = "desktop", listen_timeout: float = 55.0,
                 urlopen: Callable = urllib.request.urlopen):
        self.base_url = base_url.rstrip("/")
        self.agent = agent
        self.listen_timeout = listen_timeout
        self._urlopen = urlopen
        self.said: List[str] = []

    def _call(self, path: str, body: Optional[dict] = None, timeout: float = 10.0) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, headers={"Content-Type": "application/json"},
                                     method="GET" if body is None else "POST")
        with self._urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")

    def alive(self) -> bool:
        try:
            return bool(self._call("/health", timeout=2).get("ok"))
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def listen(self, timeout: Optional[float] = None) -> Optional[str]:
        t = float(timeout if timeout is not None else self.listen_timeout)
        r = self._call("/listen", {"agent": self.agent, "timeout": t}, timeout=t + 900)
        text = r.get("text")
        return text.strip() if isinstance(text, str) and text.strip() else None

    def say(self, text: str, wait: bool = True) -> dict:
        self.said.append(text)
        body = {"agent": self.agent, "text": text}
        if not wait:
            body["wait"] = False
        return self._call("/say", body, timeout=900 if wait else 10)

    def confirm(self, cmd: ActionCommand, reason: str) -> bool:
        """语音确认：念出原因，等用户说“确认”。没听到或说别的都算拒绝（Fail-Closed）。"""
        self.say(f"这一步需要你确认：{reason}。说“确认”执行，说别的就取消。")
        try:
            heard = self.listen(15)
        except (urllib.error.URLError, OSError, ValueError):
            return False
        return bool(heard and YES.match(heard))

    def loop(self, runner: DesktopRunner, mode=None, max_turns: Optional[int] = None,
             on_report: Optional[Callable[[RunReport], None]] = None) -> int:
        """听 → 执行 → 念结果，直到用户说“结束桌面控制”。返回处理的指令数。"""
        runner.voice = self
        if runner.confirm is None:
            runner.confirm = self.confirm
        self.say("桌面控制已就绪，请说要做什么。")
        turns, idle = 0, 0
        while max_turns is None or turns < max_turns:
            text = self.listen()
            if text is None:
                idle += 1
                if max_turns is not None and idle >= max_turns:
                    break
                continue
            if EXIT_PHRASES.match(text.strip(" 。.!！")):
                self.say("好的，已退出桌面控制。")
                break
            turns += 1
            rep = runner.run(text, mode)
            if on_report:
                on_report(rep)
            msg = rep.summary()
            if msg and not (rep.spoken and rep.spoken[-1] == msg):
                self.say(msg)
        return turns
