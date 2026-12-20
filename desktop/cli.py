"""命令行与 stdio MCP 服务器。

  python -m desktop run --text "向下滚动" [--mode dry-run|background|drive|guide] [--voice] [--fake] [--json]
  python -m desktop run --voice [--mode ...]        不给 --text：从 AgentVoice 持续听指令，说“结束桌面控制”退出
  python -m desktop act "click 500 500" 'type "你好"' [--mode ...] [--fake]   每个参数一行 DSL
  python -m desktop observe [--fake]
  python -m desktop doctor [--fake]
  python -m desktop mcp [--fake]                    MCP 工具：desktop_observe / desktop_run / desktop_act / desktop_status

--fake：离线假后端 + 确定性假规划器，不碰真实鼠标键盘、不联网。
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import platform as _platform
import sys
import threading
from typing import List, Optional

from . import __version__
from .backends import create_backend
from .deepseek import DeepSeekConfig, DeepSeekFlashPlanner, FakePlanner, redact
from .protocol import ExecutionMode, px_to_norm1000
from .runner import VOICE_URL, AgentVoiceBridge, DesktopRunner

MODES = [m.value for m in ExecutionMode]


def _utf8_stdio():
    for s in (sys.stdout, sys.stderr):
        if s is not None and hasattr(s, "reconfigure"):
            with contextlib.suppress(OSError, ValueError):
                s.reconfigure(encoding="utf-8", errors="replace")


def _err(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def tty_confirm(cmd, reason: str) -> bool:
    """终端确认：只有交互式终端才会问，管道/后台运行一律拒绝（Fail-Closed）。"""
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    _err(f"需要确认：{cmd.to_dsl()}\n  原因：{reason}")
    try:
        ans = input("确认执行？[y/N] ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes", "是", "确认")


def make_planner(fake: bool):
    if fake:
        return FakePlanner()
    cfg = DeepSeekConfig.from_env()
    return DeepSeekFlashPlanner(cfg, log=_err) if cfg.api_key else None


def make_runner(args, confirm=None) -> DesktopRunner:
    backend = create_backend(fake=args.fake)
    if not args.fake and not backend.available():
        raise SystemExit(f"{backend.name} 后端在本机不可用（缺少系统接口或命令），可先用 --fake 离线试运行；"
                         "详见 python -m desktop doctor")
    return DesktopRunner(backend, make_planner(args.fake), mode=args.mode, confirm=confirm, log=None)


def observe_payload(runner: DesktopRunner, include_image: bool = False):
    frame, elements = runner.observe()
    cur = runner.backend.cursor_position()
    data = {
        "platform": frame.platform.value, "backend": runner.backend.name, "size": [frame.width, frame.height],
        "foreground": {"title": frame.window_title, "process": frame.process_name},
        "cursor_norm1000": list(px_to_norm1000(cur[0], cur[1], frame.width, frame.height)) if cur else None,
        "coordinate_space": "norm1000",
        "elements": elements.to_prompt(frame.width, frame.height),
        "masked_sensitive": len(elements.masked),
    }
    png = None
    if include_image:
        from .deepseek import frame_png
        png = frame_png(frame)
    return data, png


def status_payload(runner: DesktopRunner) -> dict:
    planner = runner.planner
    if isinstance(planner, DeepSeekFlashPlanner):
        pinfo = planner.config.public()
    elif planner is not None:
        pinfo = {"model": getattr(planner, "model", type(planner).__name__), "offline": True}
    else:
        pinfo = {**DeepSeekConfig.from_env().public(), "note": "未设置 DEEPSEEK_API_KEY，只有快通道可用"}
    try:
        backend = runner.backend.doctor()
    except Exception as e:  # doctor 只做诊断，失败也要给出其余信息
        backend = {"backend": runner.backend.name, "error": f"{type(e).__name__}: {e}"}
    return {"version": __version__, "mode_default": runner.mode.value, "modes": MODES, "backend": backend,
            "planner": pinfo, "voice_bus": {"url": VOICE_URL, "alive": AgentVoiceBridge().alive()},
            "python": sys.version.split()[0], "os": f"{_platform.system()} {_platform.release()}"}


# ---------------------------------------------------------------- MCP

MCP_INSTRUCTIONS = (
    "桌面 GUI 控制（Windows/macOS/Linux）。坐标一律是 norm1000（屏幕左上 0,0，右下 1000,1000）。"
    "默认 mode=dry-run 只报告将会做什么；真正操作要显式传 mode=drive（真实鼠标键盘）或 background（不抢焦点）。"
    "高危动作（关窗/删除/发送/支付等）需要用户确认，MCP 下没有确认通道会被直接拒绝（Fail-Closed）。"
    "先 desktop_observe 看屏幕和元素表，再用 desktop_act 执行 DSL，或用 desktop_run 交给 DeepSeek Flash 规划。")
_MODE = {"type": "string", "enum": MODES, "description": "执行模式，默认 dry-run"}
MCP_TOOLS = [
    {"name": "desktop_observe", "description": "截屏并返回前台窗口、屏幕尺寸、光标和元素表（norm1000 坐标）；image=true 时附带截图。",
     "inputSchema": {"type": "object", "properties": {"image": {"type": "boolean", "description": "是否附带截图，默认 false"}}}},
    {"name": "desktop_run", "description": "用自然语言下达桌面任务：先走零模型快通道，未命中交给 DeepSeek Flash 流式规划，逐行过安全闸门后执行。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "任务，如“向下滚动”“搜索 天气”"},
                                                      "mode": _MODE}, "required": ["text"]}},
    {"name": "desktop_act", "description": "直接执行 DSL（每行一条：click X Y / click #N / type \"文本\" / press ctrl+f / scroll down 5 / open \"网址\" …），同样经过安全闸门。",
     "inputSchema": {"type": "object", "properties": {"dsl": {"type": "string"}, "mode": _MODE,
                                                      "coordinate_space": {"type": "string", "enum": ["norm1000", "px"]}},
                     "required": ["dsl"]}},
    {"name": "desktop_status", "description": "后端、规划器（不含密钥）、语音总线与默认模式的诊断信息。",
     "inputSchema": {"type": "object", "properties": {}}},
]


def mcp_serve(runner: DesktopRunner, stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    lock = threading.Lock()   # 输出互斥
    work = threading.Lock()   # 桌面动作串行执行，避免两个调用同时抢鼠标

    def send(obj):
        with lock:
            stdout.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()

    def text_result(obj, is_error=False):
        body = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1)
        return {"content": [{"type": "text", "text": body}], "isError": is_error}

    def tool(name, args):
        if name == "desktop_status":
            return text_result(status_payload(runner))
        with work:
            if name == "desktop_observe":
                data, png = observe_payload(runner, bool(args.get("image")))
                res = text_result(data)
                if png:
                    res["content"].append({"type": "image", "data": base64.b64encode(png).decode("ascii"),
                                           "mimeType": "image/png"})
                return res
            if name == "desktop_run":
                text = str(args.get("text") or "").strip()
                if not text:
                    return text_result("text 不能为空", True)
                rep = runner.run(text, args.get("mode") or runner.mode)
                return text_result(rep.to_dict(), bool(rep.errors))
            if name == "desktop_act":
                dsl = str(args.get("dsl") or "")
                if not dsl.strip():
                    return text_result("dsl 不能为空", True)
                rep = runner.act(dsl, args.get("mode") or runner.mode, args.get("coordinate_space") or "norm1000")
                return text_result(rep.to_dict(), bool(rep.errors))
        raise ValueError("未知工具 " + str(name))

    def handle(msg):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agentvoice-desktop", "version": __version__},
                "instructions": MCP_INSTRUCTIONS}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": MCP_TOOLS}})
        elif method == "tools/call":
            try:
                result = tool(params.get("name"), params.get("arguments") or {})
            except (ValueError, KeyError) as e:
                result = text_result(f"参数错误：{e}", True)
            except Exception as e:  # 后端/规划器出错也要回一个结果，不能让客户端挂起
                result = text_result(redact(f"桌面控制出错：{type(e).__name__}: {e}"), True)
            send({"jsonrpc": "2.0", "id": mid, "result": result})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: " + str(method)}})

    threads = []
    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if not isinstance(msg, dict):
            continue
        t = threading.Thread(target=handle, args=(msg,), daemon=True)
        t.start()
        threads.append(t)
        threads = [x for x in threads if x.is_alive()]
    for t in threads:  # stdin 关闭后把在途调用做完再退出
        t.join(timeout=60)


# ---------------------------------------------------------------- 命令

def _print_report(rep, as_json: bool) -> None:
    if as_json:
        print(json.dumps(rep.to_dict(), ensure_ascii=False, indent=1))
        return
    print(f"[{rep.mode}] 路由：{rep.route}  轮数：{rep.rounds}")
    for r in rep.results:
        print(f"  {r.status:<8} {r.level:<4} {r.command.to_dsl()}" + (f"  — {r.detail}" if r.detail else ""))
    for line, why in rep.parse_errors:
        print(f"  解析失败：{line}  — {why}")
    for d in rep.dropped:
        print(f"  截断丢弃：{d!r}")
    for e in rep.errors:
        print("  错误：" + e)
    if rep.timing:
        keys = ("capture_ms", "route_ms", "ttft_ms", "first_action_ms", "total_ms")
        print("  计时：" + "  ".join(f"{k}={rep.timing[k]}" for k in keys if rep.timing.get(k) is not None))
    if rep.summary():
        print("  总结：" + rep.summary())


def cmd_run(args) -> int:
    if args.voice:
        bridge = AgentVoiceBridge(args.voice_url, agent=args.agent)
        if not bridge.alive():
            _err(f"AgentVoice 语音服务未运行（{args.voice_url}）。先运行 av start 或打开悬浮窗。")
            return 2
        runner = make_runner(args, confirm=bridge.confirm)
        runner.voice = bridge
        if args.text:
            rep = runner.run(args.text)
            _print_report(rep, args.json)
            msg = rep.summary()
            if msg:
                bridge.say(msg)
            return 0 if rep.ok else 1
        n = bridge.loop(runner, on_report=lambda r: _print_report(r, args.json))
        _err(f"语音桌面控制结束，共处理 {n} 条指令。")
        return 0
    if not args.text:
        _err("需要 --text，或加 --voice 从语音总线听指令")
        return 2
    runner = make_runner(args, confirm=tty_confirm)
    rep = runner.run(args.text)
    _print_report(rep, args.json)
    return 0 if rep.ok else 1


def cmd_act(args) -> int:
    runner = make_runner(args, confirm=tty_confirm)
    rep = runner.act("\n".join(args.dsl), coordinate_space=args.coordinate_space, source="cli")
    _print_report(rep, args.json)
    return 0 if rep.ok else 1


def cmd_observe(args) -> int:
    runner = make_runner(args)
    data, _ = observe_payload(runner)
    print(json.dumps(data, ensure_ascii=False, indent=1))
    return 0


def cmd_doctor(args) -> int:
    backend = create_backend(fake=args.fake)
    runner = DesktopRunner(backend, make_planner(args.fake), mode=args.mode)
    print(json.dumps(status_payload(runner), ensure_ascii=False, indent=1))
    return 0


def cmd_mcp(args) -> int:
    backend = create_backend(fake=args.fake)
    runner = DesktopRunner(backend, make_planner(args.fake), mode=args.mode, confirm=None)
    mcp_serve(runner)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m desktop", description="AgentVoice 第二阶段：三端桌面 GUI 控制")
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("--mode", default="dry-run", choices=MODES, help="执行模式（默认 dry-run）")
        sp.add_argument("--fake", action="store_true", help="离线假后端 + 假规划器")
        sp.add_argument("--json", action="store_true", help="输出 JSON 报告")

    r = sub.add_parser("run", help="执行一条自然语言指令")
    common(r)
    r.add_argument("--text", "-t", help="指令文本")
    r.add_argument("--voice", action="store_true", help="接入 AgentVoice：语音反馈 / 语音确认；不给 --text 时持续听指令")
    r.add_argument("--voice-url", default=os.environ.get("AGENTVOICE_URL", VOICE_URL))
    r.add_argument("--agent", default="desktop", help="在悬浮窗里显示的 agent 名")
    r.set_defaults(func=cmd_run)

    a = sub.add_parser("act", help="直接执行 DSL（每个参数一行）")
    common(a)
    a.add_argument("dsl", nargs="+", help="DSL 行，如 'click 500 500' 'type \"你好\"'")
    a.add_argument("--coordinate-space", default="norm1000", choices=["norm1000", "px"])
    a.set_defaults(func=cmd_act)

    o = sub.add_parser("observe", help="截屏并打印前台窗口与元素表")
    common(o)
    o.set_defaults(func=cmd_observe)

    d = sub.add_parser("doctor", help="环境诊断")
    common(d)
    d.set_defaults(func=cmd_doctor)

    m = sub.add_parser("mcp", help="作为 stdio MCP 服务器运行")
    common(m)
    m.set_defaults(func=cmd_mcp)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    _utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        _err("已中断")
        return 130
