"""命令行与 stdio MCP 服务器。

  python -m desktop run --text "向下滚动" [--mode dry-run|background|drive|guide] [--voice] [--fake] [--json]
  python -m desktop run --voice [--mode ...]        不给 --text：从 CangjieVoice 持续听指令，说“结束桌面控制”退出
  python -m desktop act "click 500 500" 'type "你好"' [--mode ...] [--fake]   每个参数一行 DSL
  python -m desktop observe [--fake]
  python -m desktop doctor [--fake]
  python -m desktop click "搜索" [--action click|double|right|focus] [--type-text "你好" --replace --enter] [--mode ...]
  python -m desktop upload [PATH ...] [--folder DIR|open] [--kind images|videos|media|all] [--limit 9] [--mode ...]
  python -m desktop mcp [--fake]                    MCP 工具：desktop_observe / desktop_run / desktop_act / desktop_click_element /
                                                    desktop_upload_files / desktop_type / desktop_fill_form / desktop_explorer /
                                                    desktop_cursor / desktop_status

--fake：离线假后端 + 确定性假规划器，不碰真实鼠标键盘、不联网。

模型选择（desktop/providers.py）：
  python -m desktop --list-providers                列出内置预设（不含密钥）
  --provider NAME|FILE.json                         单模型：预设名（deepseek-v4.1-flash-1214 / openai-chat /
                                                    openai-responses / anthropic / gemini / qwen-vl / ollama …）或模型规格 JSON
  --model-config FILE.json                          自定义结构模型配置（可含 providers / default / fast / strong）
  --fast-model X --strong-model Y                   快慢双模型路由（DualModelPlanner）
  --text-first auto|always|off                      L1 无图 UIA 通道（默认 auto）
以上参数全部可选：作为 MCP 装给外部 Agent（OpenCode / Claude Code / Codex / Gemini CLI）时由宿主 Agent 直接驱动，
免配任何 API Key，全部工具与快通道均可用；desktop_run 未命中快通道时返回当前窗口与候选控件交给宿主接手。
只有脱离外部 Agent 独立做复杂看图规划时，才可选配置内置模型（配置后台 / --provider / 兼容旧的 DEEPSEEK_API_KEY 环境变量）。
环境变量 AV_PROVIDER 等同 --provider。
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import importlib
import json
import os
import platform as _platform
import sys
import threading
from typing import List, Optional

from . import __version__
from .backends import create_backend
from .deepseek import DeepSeekConfig, DeepSeekFlashPlanner, FakePlanner, redact
from .protocol import COORD_SPACES, ExecutionMode, px_to_norm1000
from . import providers as prov
from . import prefs
from .prefs import CURSOR_PRESETS
from .runner import CLICK_ACTION_NAMES, VOICE_URL, CangjieVoiceBridge, DesktopRunner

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


def make_planner(args=False):
    """args 可以是旧接口的 bool（fake），也可以是 argparse 结果（带 --provider / --model-config / 双模型参数）。"""
    fake = args if isinstance(args, bool) else bool(getattr(args, "fake", False))
    if fake:
        return FakePlanner()
    if not isinstance(args, bool):
        provider = getattr(args, "provider", None) or os.environ.get("AV_PROVIDER") or None
        config = getattr(args, "model_config", None)
        fast, strong = getattr(args, "fast_model", None), getattr(args, "strong_model", None)
        if config:
            cfg = prov.load_model_config(config)
            fast, strong = fast or cfg["fast"], strong or cfg["strong"]
            provider = provider or cfg["default"]
        if fast is not None and strong is not None:
            return prov.build_planner(None, fast=fast, strong=strong, log=_err)
        if (fast is None) != (strong is None):
            provider = provider or fast or strong
        if provider is not None:
            return prov.build_planner(provider, log=_err)
    cfg = DeepSeekConfig.from_env()
    if cfg.api_key:
        return DeepSeekFlashPlanner(cfg, log=_err)
    spec = prov.settings_spec()  # 没设环境变量：备选读取本地配置后台（打包用户填一次即可同时驱动对话与桌面）
    if spec is not None:
        try:
            return prov.build_planner(spec, log=_err)
        except (ValueError, KeyError) as e:
            _err(f"配置后台里的桌面模型无效：{e}")
    return None


def _metered(planner):
    """命令行、MCP 里自己规划的那几次也记进用量（usage.py 在仓库根目录；单独用这个包时没有它，就不记）。"""
    each = [p for p in (planner, getattr(planner, "fast", None), getattr(planner, "strong", None)) if hasattr(p, "meter")]
    if each and not prefs.settings_disabled():
        try:
            usage = importlib.import_module("usage")
        except ImportError:
            return planner
        usage.start()
        for p in each:
            p.meter = usage.watch
    return planner


def _runner_opts(args) -> dict:
    return {"text_first": getattr(args, "text_first", None) or "auto"}


def make_runner(args, confirm=None) -> DesktopRunner:
    backend = create_backend(fake=args.fake)
    if not args.fake and not backend.available():
        raise SystemExit(f"{backend.name} 后端在本机不可用（缺少系统接口或命令），可先用 --fake 离线试运行；"
                         "详见 python -m desktop doctor")
    return DesktopRunner(backend, _metered(make_planner(args)), mode=args.mode, confirm=confirm, log=None, **_runner_opts(args))


def observe_payload(runner: DesktopRunner, include_image: bool = False, annotate: bool = True):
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
        from .backends.base import downscale_rgb, annotate_som, encode_png_rgb, decode_image
        pixels = frame.pixels if frame.pixels is not None else (decode_image(frame.png) if frame.png else None)
        if pixels is not None:
            image, scale = downscale_rgb(pixels)
            data["marks"] = annotate_som(image, elements, scale) if annotate else []
            data["image_size"] = [image.shape[1], image.shape[0]]
            png = encode_png_rgb(image, level=1)
    return data, png


AGENT_NATIVE_NOTE = ("当前由宿主 Agent 直接驱动（免配 API Key）：全部 MCP 工具及快通道均可直接使用；"
                     "仅脱离外部 Agent 独立运行 desktop_run 复杂规划时才可选配置内置模型。")


def agent_native_planner_info() -> dict:
    """未配置内置桌面规划模型时的规划器状态：宿主 Agent 即大脑，不需要任何 Key（不读取、不回显任何密钥）。"""
    return {"mode": "agent_native", "configured": False, "key_required": False, "offline": True,
            "note": AGENT_NATIVE_NOTE,
            "recommended_tools": ["desktop_click_element", "desktop_upload_files", "desktop_explorer",
                                  "desktop_fill_form", "desktop_type", "desktop_observe", "desktop_act"]}


def status_payload(runner: DesktopRunner) -> dict:
    planner = runner.planner
    if isinstance(planner, DeepSeekFlashPlanner):
        pinfo = planner.config.public()
    elif planner is not None and callable(getattr(planner, "public", None)):
        pinfo = planner.public()
    elif planner is not None:
        pinfo = {"model": getattr(planner, "model", type(planner).__name__), "offline": True}
    else:
        pinfo = agent_native_planner_info()
    try:
        backend = runner.backend.doctor()
    except Exception as e:  # doctor 只做诊断，失败也要给出其余信息
        backend = {"backend": runner.backend.name, "error": f"{type(e).__name__}: {e}"}
    return {"version": __version__, "mode_default": runner.mode.value, "modes": MODES, "backend": backend,
            "text_first": runner.text_first, "max_history": runner.max_history,
            "input_guard_ms": getattr(runner, "input_guard_ms", 0),
            "virtual_cursor": runner.cursor.status() if runner.cursor is not None else None,
            "planner": pinfo, "voice_bus": {"url": VOICE_URL, "alive": CangjieVoiceBridge().alive()},
            "python": sys.version.split()[0], "os": f"{_platform.system()} {_platform.release()}"}


# ---------------------------------------------------------------- MCP

MCP_INSTRUCTIONS = (
    "【后台助理铁律：键鼠独立、互不干扰】你是用户的后台助理，用户在看东西/工作时绝不抢用户的鼠标键盘、绝不主动弹窗盖住用户。"
    "【严禁用自带插件绕开本工具】禁止调用宿主 Agent 自带的浏览器调试插件/扩展（如 OpenCode Browse / browse MCP / Chrome 调试扩展）接管用户主浏览器，"
    "也禁止手写 PowerShell 模拟桌面点击；所有网页、文件夹和桌面操控必须统一走本 agentvoice-desktop 工具集。"
    "1) 所有网页任务（小红书发布/上传、网页填表、搜索、后台操作）一律优先用 desktop_web（独立后台 CDP 浏览器）："
    "完全独立于用户的鼠标/键盘/主浏览器，upload 直接通过 DOM.setFileInputFiles 把 Arke/Explorer 文件夹里的素材塞进网页，"
    "零系统弹窗、零抢键鼠、100% DOM 精准定位；登录态永久保存在独立 profile，仅首次扫码或用户要求查看时传 visible=true。"
    "2) 盘点当前打开的文件夹（支持 Arke 与 Explorer）用 desktop_explorer(action='list_open'/'inspect')，纯后台零干扰。"
    "3) 本机桌面软件优先用 desktop_click_element / desktop_type / desktop_fill_form / desktop_act 的 mode=background"
    "（Windows UIA Pattern 后台直调 + PostMessage，不动物理鼠标、不抢焦点）；如遇系统文件弹窗可用 desktop_upload_files。"
    "4) 严禁未经允许切 mode=drive 抢前台键鼠（drive 内置用户键鼠活跃保护，用户正在动键鼠时自动拦截）；"
    "只有用户明确要求展示或无法后台操作且征得同意时才用 drive（前台指针操作会自动展示自然虚拟光标）。"
    "全部工具免配任何 API Key、无需另配桌面模型（desktop_status 里 planner.mode=agent_native 为正常状态，不要让用户配 Key；"
    "desktop_run 未命中快通道时返回 handoff 与候选控件交给宿主 Agent 接手）。"
    "发帖/删除/支付等高危操作默认拦截，执行前必须先用 agent-voice 的 voice_reply 语音请用户确认。")
_MODE = {"type": "string", "enum": MODES, "description": "执行模式，默认 dry-run"}
MCP_TOOLS = [
    {"name": "desktop_observe", "description": "截屏并返回前台窗口、屏幕尺寸、光标和元素表（norm1000 坐标）；image=true 时附带截图。",
     "inputSchema": {"type": "object", "properties": {"image": {"type": "boolean", "description": "是否附带截图，默认 false"}, "annotate": {"type": "boolean", "default": True, "description": "叠加控件编号"}}}},
    {"name": "desktop_run", "description": "用自然语言下达桌面任务，免配 API Key：先走零模型快通道（打开软件/网址/文件夹、滚屏、置顶窗口、快捷键、"
     "自动填表），逐行过安全闸门后执行。未命中快通道时：若本机可选配置了内置模型则由它规划；未配置（默认）则返回 handoff"
     "（当前前台窗口 + 候选控件 + 建议），请你直接用 desktop_click_element / desktop_act / desktop_observe 接手。"
     "MCP 下优先用 desktop_click_element / desktop_upload_files / desktop_explorer / desktop_fill_form / desktop_type / desktop_act。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "任务，如“向下滚动”“搜索 天气”"},
                                                      "mode": _MODE}, "required": ["text"]}},
    {"name": "desktop_act", "description": "直接执行 DSL（每行一条：click X Y / click #N / type \"文本\" / press ctrl+f / scroll down 5 / open \"网址\" …），同样经过安全闸门。",
     "inputSchema": {"type": "object", "properties": {"dsl": {"type": "string"}, "mode": _MODE,
                                                      "coordinate_space": {"type": "string", "enum": list(COORD_SPACES) + ["px"]}},
                     "required": ["dsl"]}},
    {"name": "desktop_click_element", "description": "按控件名语义点击（弱模型也能 1 次点准）：读取前台窗口无障碍元素表，"
     "选出最匹配的可用非敏感控件，虚拟光标自然滑过去执行 click/double/right/focus，经过安全闸门；可同时给 type_text 在同一次调用里"
     "完成点击聚焦 +（replace 清空）+ 输入 +（enter 回车）。没找到时返回 candidates（前 5 个控件的 #id/role/name），用 query=\"#编号\" 重试。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "控件名（如“搜索”“发布笔记”“标题”“Submit”）或 #编号"},
         "action": {"type": "string", "enum": list(CLICK_ACTION_NAMES), "description": "默认 click"},
         "type_text": {"type": "string", "description": "点击后要输入的文字（可选）"},
         "replace": {"type": "boolean", "description": "输入前先全选清空，默认 false"},
         "enter": {"type": "boolean", "description": "最后按回车，默认 false"},
         "mode": _MODE}, "required": ["query"]}},
    {"name": "desktop_upload_files", "description": "把本地文件填进已打开的系统文件选择弹窗并确认（Windows 打开对话框 / macOS NSOpenPanel / "
     "Linux 文件选择器）。先在网页点“上传”弹出对话框再调用。paths 给文件列表，或 folder 给目录（\"open\"=当前已打开的第一个文件夹），"
     "kind 选 images/videos/media/all（默认 media，最多 limit 个，默认 9）。文件不存在会直接报错；dry-run 只预演。",
     "inputSchema": {"type": "object", "properties": {
         "paths": {"type": "array", "items": {"type": "string"}, "description": "本地文件路径列表（与 folder 二选一）"},
         "folder": {"type": "string", "description": "目录路径/别名，或 \"open\" 表示当前已打开的文件夹"},
         "kind": {"type": "string", "enum": ["images", "videos", "media", "all"], "description": "folder 模式的文件类型，默认 media"},
         "limit": {"type": "integer", "description": "最多选几个文件（默认 9，上限 50）"},
         "select_all": {"type": "boolean", "description": "macOS/Linux 多文件时允许全选整个目录，默认 false"},
         "submit": {"type": "boolean", "description": "填完是否回车确认，默认 true"},
         "force": {"type": "boolean", "description": "跳过“前台是文件弹窗”的识别检查，默认 false"},
         "mode": _MODE}}},
    {"name": "desktop_type", "description": "零截屏极速打字：直接向当前焦点输入框输入中英文文本（可选 replace=true 先全选清空、enter=true 输完回车），经过安全闸门。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "要输入的文字"},
                                                      "replace": {"type": "boolean", "description": "是否先全选清空当前框，默认 false"},
                                                      "enter": {"type": "boolean", "description": "输入完是否按回车，默认 false"},
                                                      "mode": _MODE}, "required": ["text"]}},
    {"name": "desktop_fill_form", "description": "零大模型智能填表：读取当前前台窗口控件表，按中英文语义自动匹配并填写多个表单字段（自动跳过密码/验证码等敏感框），经过安全闸门。",
     "inputSchema": {"type": "object", "properties": {
         "fields": {"type": "object", "description": "要填写的字段键值对，如 {\"姓名\":\"张三\",\"邮箱\":\"a@b.com\"}"},
         "clear_first": {"type": "boolean", "description": "填写每个框前是否先全选清空，默认 true"},
         "submit": {"type": "boolean", "description": "填完后是否尝试点击提交按钮（会走安全闸门确认），默认 false"},
         "use_profile": {"type": "boolean", "description": "是否合并读取本机 ~/.agentvoice/profile.json 常用资料卡，默认 false"},
         "mode": _MODE,
     }}},
    {"name": "desktop_cursor", "description": "控制或演示独立虚拟 AI 鼠标光标浮层（平滑滑行、点击涟漪、截屏隐身）以及点击后是否自动还原用户真实鼠标位置。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "enable", "disable", "config", "demo"],
                    "description": "操作类型，默认 status"},
         "theme": {"type": "string", "enum": ["cyan", "emerald", "amber", "violet"]},
         "preset": {"type": "string", "enum": list(CURSOR_PRESETS), "description": "节奏预设：natural 220ms / gentle 290ms / fast 110ms / off 关闭"},
         "motion_ms": {"type": "number", "description": "滑行时长毫秒（0=瞬移，默认 110）"},
         "restore_cursor": {"type": "boolean", "description": "点击后是否自动把用户物理鼠标归位（默认 true）"},
     }}},
    {"name": "desktop_web", "description": "独立后台浏览器（纯 CDP，默认无头静默运行）：完全不碰用户鼠标键盘、不抢前台窗口焦点、"
     "不干扰用户正在看的内容！支持打开网页（支持“小红书发布页”等别名）、读取精准 DOM 控件、按名称/选择器点击与输入（兼容 React/Vue/富文本）、"
     "以及 upload 直接通过 CDP DOM.setFileInputFiles 把本地/Arke 文件夹（folder='open'）里的图片/视频零弹窗精准传进网页。"
     "登录态保存在独立 ~/.agentvoice/bg-browser-profile，首次扫码登录可传 visible=true 临时显示窗口。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["open", "state", "click", "type", "upload", "scroll", "status", "show", "close"],
                    "description": "操作类型：open 打开网址 / state 读当前页面和元素 / click 点控件 / type 输入 / upload 零弹窗直传文件 / scroll 滚屏 / show 显示窗口(扫码或检查) / status 状态 / close 关闭"},
         "url": {"type": "string", "description": "open 时要打开的网址或站点别名（如“小红书发布页”）"},
         "query": {"type": "string", "description": "click / type 的目标控件文本、placeholder、#编号或 CSS 选择器"},
         "text": {"type": "string", "description": "type 要输入的文字"},
         "replace": {"type": "boolean", "description": "type 前是否清空原有内容，默认 true"},
         "enter": {"type": "boolean", "description": "type 完是否按回车，默认 false"},
         "paths": {"type": "array", "items": {"type": "string"}, "description": "upload 本地文件路径列表"},
         "folder": {"type": "string", "description": "upload 目录路径或 \"open\"（自动读取当前打开的 Arke/Explorer 文件夹）"},
         "kind": {"type": "string", "enum": ["images", "videos", "media", "all"], "description": "upload 文件类型，默认 media"},
         "limit": {"type": "integer", "description": "upload 最多传几个文件，默认 9"},
         "selector": {"type": "string", "description": "upload 可选 CSS 选择器，默认自动匹配 input[type=file]"},
         "direction": {"type": "string", "enum": ["up", "down", "left", "right"], "description": "scroll 方向，默认 down"},
         "amount": {"type": "integer", "description": "scroll 像素，默认 500"},
         "visible": {"type": "boolean", "description": "open 时是否显示可见窗口（默认 false 纯后台静默）"},
         "allow_sensitive": {"type": "boolean", "description": "click 高危按钮（发布/支付/删除）需经用户明确确认后才可传 true，默认 false"},
     }, "required": ["action"]}},
    {"name": "desktop_explorer", "description": "毫秒级读取或打开文件管理器文件夹（原生支持 Arke 与 Windows Explorer）：list_open 纯后台获取当前已打开文件夹路径与标签并盘点首个目录素材；inspect 盘点指定目录；open 仅在用户明确要求打开查看时使用。",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list_open", "inspect", "open"], "description": "默认 list_open"},
         "path": {"type": "string", "description": "目录路径或别名（inspect / open 时使用）"},
     }}},
    {"name": "desktop_status", "description": "后端、规划器（不含密钥；planner.mode=agent_native 表示由宿主 Agent 驱动、无需任何 Key）、"
     "语音总线、虚拟光标与默认模式的诊断信息。",
     "inputSchema": {"type": "object", "properties": {}}},
]


_ACK_TOOLS = {"desktop_run", "desktop_click_element", "desktop_act", "desktop_web", "desktop_explorer", "desktop_type", "desktop_fill_form", "desktop_upload_files"}
for _tool in MCP_TOOLS:
    if _tool["name"] in _ACK_TOOLS:
        _tool["inputSchema"]["properties"]["ack"] = {"type": "string", "description": "执行前异步播报"}


def _ack_async(text):
    if not isinstance(text, str) or not text.strip():
        return
    def send_ack():
        try:
            import urllib.request
            body = json.dumps({"text": text, "wait": False}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request("http://127.0.0.1:8765/say", data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=0.5):
                pass
        except Exception:
            pass
    threading.Thread(target=send_ack, daemon=True).start()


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
        if name in _ACK_TOOLS:
            _ack_async(args.get("ack"))
        if name == "desktop_status":
            return text_result(status_payload(runner))
        with work:
            if name == "desktop_observe":
                data, png = observe_payload(runner, bool(args.get("image")), bool(args.get("annotate", True)))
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
                # 未配内置模型时的 handoff 是正常交接（附候选控件），不是工具故障
                return text_result(rep.to_dict(), bool(rep.errors) and "handoff" not in rep.extra)
            if name == "desktop_act":
                dsl = str(args.get("dsl") or "")
                if not dsl.strip():
                    return text_result("dsl 不能为空", True)
                rep = runner.act(dsl, args.get("mode") or runner.mode, args.get("coordinate_space") or "norm1000")
                return text_result(rep.to_dict(), bool(rep.errors))
            if name == "desktop_click_element":
                query = str(args.get("query") or "").strip()
                if not query:
                    return text_result("query 不能为空（控件名或 #编号）", True)
                tt = args.get("type_text")
                rep = runner.click_element(query, str(args.get("action") or "click"), args.get("mode") or runner.mode,
                                           type_text=str(tt) if tt not in (None, "") else None,
                                           replace=bool(args.get("replace")), enter=bool(args.get("enter")))
                return text_result(rep.to_dict(), bool(rep.errors))
            if name == "desktop_upload_files":
                paths = args.get("paths")
                if isinstance(paths, str):
                    paths = [paths]
                rep = runner.upload_files(paths=paths or None, folder=args.get("folder"),
                                          kind=str(args.get("kind") or "media"), limit=args.get("limit") or 9,
                                          mode=args.get("mode") or runner.mode,
                                          select_all=bool(args.get("select_all")),
                                          submit=bool(args.get("submit", True)), force=bool(args.get("force")))
                return text_result(rep.to_dict(), bool(rep.errors))
            if name == "desktop_type":
                text = str(args.get("text") or "")
                if not text:
                    return text_result("text 不能为空", True)
                rep = runner.type_text(text, args.get("mode") or runner.mode,
                                       replace=bool(args.get("replace")), enter=bool(args.get("enter")))
                return text_result(rep.to_dict(), bool(rep.errors))
            if name == "desktop_fill_form":
                from . import forms as _forms
                fields = {}
                if args.get("use_profile"):
                    fields.update(_forms.load_profile())
                raw_fields = args.get("fields")
                if isinstance(raw_fields, dict):
                    fields.update({str(k): str(v) for k, v in raw_fields.items() if v is not None})
                if not fields:
                    return text_result("fields 不能为空（或未找到本机 profile.json 资料卡）", True)
                rep = runner.fill_form(fields, args.get("mode") or runner.mode,
                                       clear_first=bool(args.get("clear_first", True)),
                                       submit=bool(args.get("submit", False)),
                                       fallback_to_planner=True)
                return text_result(rep.to_dict(), bool(rep.errors))
            if name == "desktop_cursor":
                from .cursor import CursorConfig, VirtualCursor
                act = str(args.get("action") or "status").strip().lower()
                if runner.cursor is None and act in ("enable", "config", "demo"):
                    runner.attach_cursor(VirtualCursor(CursorConfig.from_env(),
                                                       native=getattr(runner.backend, "name", "") != "fake"))
                preset = str(args.get("preset") or "").strip().lower()
                preset_kw = {}
                if preset in CURSOR_PRESETS:
                    preset_kw = {"preset": preset, "enabled": preset != "off"}
                    if preset != "off":
                        preset_kw["motion_ms"] = CURSOR_PRESETS[preset]
                if "restore_cursor" in args and hasattr(runner.backend, "restore_cursor"):
                    runner.backend.restore_cursor = bool(args["restore_cursor"])
                if act == "status":
                    return text_result({"virtual_cursor": runner.cursor.status() if runner.cursor else None,
                                        "restore_cursor": getattr(runner.backend, "restore_cursor", None)})
                if act == "enable":
                    st = runner.cursor.configure(enabled=True, theme=args.get("theme"), motion_ms=args.get("motion_ms"))
                    return text_result({"virtual_cursor": st, "restore_cursor": getattr(runner.backend, "restore_cursor", None)})
                if act == "disable":
                    st = runner.cursor.configure(enabled=False) if runner.cursor else None
                    return text_result({"virtual_cursor": st, "restore_cursor": getattr(runner.backend, "restore_cursor", None)})
                if act == "config":
                    kw = {**preset_kw, "theme": args.get("theme")}
                    if args.get("motion_ms") is not None:
                        kw["motion_ms"] = args.get("motion_ms")
                    st = runner.cursor.configure(**kw)
                    return text_result({"virtual_cursor": st, "restore_cursor": getattr(runner.backend, "restore_cursor", None)})
                if act == "demo":
                    w, h = runner.backend.screen_size()
                    return text_result(runner.cursor.demo(w // 2, h // 2))
                return text_result(f"未知 cursor 操作：{act}", True)
            if name == "desktop_web":
                from . import web_bg as _web
                bg = getattr(runner, "_bg_browser", None) or _web.get_background_browser()
                act = str(args.get("action") or "state").strip().lower()
                if act == "status":
                    return text_result(bg.status())
                if act == "open":
                    url = str(args.get("url") or "").strip()
                    if not url:
                        return text_result("url 不能为空", True)
                    vis = args.get("visible")
                    res = bg.open(url, visible=None if vis is None else bool(vis))
                    return text_result(res, not res.get("ok"))
                if act == "show":
                    url = str(args.get("url") or "").strip()
                    if url:
                        res = bg.open(url, visible=True)
                    else:
                        bg._ensure_started(visible=True)
                        res = bg.state()
                    return text_result(res, not res.get("ok"))
                if act == "state":
                    res = bg.state(limit=int(args.get("limit") or 40))
                    return text_result(res, not res.get("ok"))
                if act == "click":
                    q = str(args.get("query") or "").strip()
                    if not q:
                        return text_result("query 不能为空", True)
                    res = bg.click(q, allow_sensitive=bool(args.get("allow_sensitive", False)))
                    return text_result(res, not res.get("ok") and not res.get("blocked"))
                if act == "type":
                    q = str(args.get("query") or "").strip()
                    if not q:
                        return text_result("query 不能为空", True)
                    res = bg.type_text(q, str(args.get("text") or ""),
                                       replace=bool(args.get("replace", True)),
                                       enter=bool(args.get("enter", False)))
                    return text_result(res, not res.get("ok") and not res.get("blocked"))
                if act == "upload":
                    res = bg.upload(paths=args.get("paths"), folder=args.get("folder"),
                                    kind=str(args.get("kind") or "media"),
                                    limit=int(args.get("limit") or 9),
                                    selector=args.get("selector") or None)
                    return text_result(res, not res.get("ok"))
                if act == "scroll":
                    res = bg.scroll(str(args.get("direction") or "down"), int(args.get("amount") or 500))
                    return text_result(res, not res.get("ok"))
                if act == "close":
                    return text_result(bg.close())
                return text_result(f"未知 web 操作：{act}", True)
            if name == "desktop_explorer":
                from . import explorer as _exp
                act = str(args.get("action") or "list_open").strip().lower()
                if act == "list_open":
                    wins = _exp.list_open_folders()
                    first = _exp.inspect_folder(wins[0]["path"]) if wins else None
                    return text_result({"open_folders": wins, "active_contents": first})
                if act == "inspect":
                    target = str(args.get("path") or "").strip()
                    if not target:
                        wins = _exp.list_open_folders()
                        target = wins[0]["path"] if wins else ""
                    if not target:
                        return text_result({"ok": False, "error": "未指定目录且当前没有打开的文件夹"}, True)
                    res = _exp.inspect_folder(target)
                    return text_result(res, not res.get("ok"))
                if act == "open":
                    target = str(args.get("path") or "").strip()
                    if not target:
                        return text_result({"ok": False, "error": "path 不能为空"}, True)
                    res = _exp.open_folder(target)
                    return text_result(res, not res.get("ok"))
                return text_result(f"未知 explorer 操作：{act}", True)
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
    handoff = rep.extra.get("handoff")
    for e in rep.errors:
        print(("  交接：" if handoff else "  错误：") + e)
    if handoff:
        fg = handoff.get("foreground") or {}
        print(f"  前台窗口：{fg.get('title') or ''}（{fg.get('process') or ''}）")
        if handoff.get("candidates"):
            print("  候选控件：" + "  ".join(f"{c['ref']}[{c['role']}]{c['name']}" for c in handoff["candidates"]))
    if rep.timing:
        keys = ("capture_ms", "route_ms", "ttft_ms", "first_action_ms", "total_ms")
        print("  计时：" + "  ".join(f"{k}={rep.timing[k]}" for k in keys if rep.timing.get(k) is not None))
    if rep.summary():
        print("  总结：" + rep.summary())


def cmd_run(args) -> int:
    if args.voice:
        bridge = CangjieVoiceBridge(args.voice_url, agent=args.agent)
        if not bridge.alive():
            _err(f"CangjieVoice 语音服务未运行（{args.voice_url}）。先运行 av start 或打开悬浮窗。")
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


def cmd_type(args) -> int:
    runner = make_runner(args, confirm=tty_confirm)
    rep = runner.type_text(args.text, replace=args.replace, enter=args.enter)
    _print_report(rep, args.json)
    return 0 if rep.ok else 1


def cmd_form(args) -> int:
    from . import forms as _forms
    fields = {}
    if args.profile:
        fields.update(_forms.load_profile())
    if args.fields_json:
        obj = json.loads(args.fields_json)
        if not isinstance(obj, dict):
            raise SystemExit("--fields-json 必须是 JSON 对象")
        fields.update({str(k): str(v) for k, v in obj.items() if v is not None})
    for item in args.field or ():
        if "=" not in item:
            raise SystemExit(f"--field 格式应为 键=值：{item}")
        k, v = item.split("=", 1)
        fields[k.strip()] = v.strip()
    if not fields:
        _err("请至少提供一个 --field 键=值、--fields-json 或 --profile")
        return 2
    runner = make_runner(args, confirm=tty_confirm)
    rep = runner.fill_form(fields, clear_first=not args.no_clear, submit=args.submit, fallback_to_planner=True)
    _print_report(rep, args.json)
    return 0 if rep.ok else 1


def cmd_click(args) -> int:
    runner = make_runner(args, confirm=tty_confirm)
    rep = runner.click_element(args.query, args.action, type_text=args.type_text, replace=args.replace,
                               enter=args.enter)
    _print_report(rep, args.json)
    if not args.json and rep.extra.get("candidates") and rep.extra.get("matched") is None:
        print("  候选控件：" + "  ".join(f"{c['ref']}[{c['role']}]{c['name']}" for c in rep.extra["candidates"]))
    return 0 if rep.ok else 1


def cmd_upload(args) -> int:
    runner = make_runner(args, confirm=tty_confirm)
    rep = runner.upload_files(paths=args.paths or None, folder=args.folder, kind=args.kind, limit=args.limit,
                              select_all=args.select_all, submit=not args.no_submit, force=args.force)
    _print_report(rep, args.json)
    return 0 if rep.ok else 1


def cmd_observe(args) -> int:
    runner = make_runner(args)
    data, _ = observe_payload(runner)
    print(json.dumps(data, ensure_ascii=False, indent=1))
    return 0


def cmd_doctor(args) -> int:
    backend = create_backend(fake=args.fake)
    runner = DesktopRunner(backend, _metered(make_planner(args)), mode=args.mode, **_runner_opts(args))
    print(json.dumps(status_payload(runner), ensure_ascii=False, indent=1))
    return 0


def cmd_cursor(args) -> int:
    from .cursor import CursorConfig, VirtualCursor
    backend = create_backend(fake=args.fake)
    cur = VirtualCursor(
        CursorConfig.from_env(theme=args.theme, motion_ms=args.ms),
        native=(not args.fake),
    )
    try:
        if args.action == "demo":
            w, h = backend.screen_size() if backend.available() else (1280, 720)
            res = cur.demo(w // 2, h // 2)
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            print(json.dumps(cur.status(), ensure_ascii=False, indent=1))
        return 0
    finally:
        cur.close()


def cmd_explorer(args) -> int:
    from . import explorer as _exp
    if args.action == "list":
        wins = _exp.list_open_folders()
        first = _exp.inspect_folder(wins[0]["path"]) if wins else None
        print(json.dumps({"open_folders": wins, "active_contents": first}, ensure_ascii=False, indent=1))
        return 0
    if args.action == "inspect":
        target = (args.path or "").strip()
        if not target:
            wins = _exp.list_open_folders()
            target = wins[0]["path"] if wins else ""
        res = _exp.inspect_folder(target) if target else {"ok": False, "error": "当前没有打开的文件夹"}
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res.get("ok") else 1
    res = _exp.open_folder(args.path or "")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res.get("ok") else 1


def cmd_mcp(args) -> int:
    backend = create_backend(fake=args.fake)
    runner = DesktopRunner(backend, _metered(make_planner(args)), mode=args.mode, confirm=None, **_runner_opts(args))
    mcp_serve(runner)
    return 0


def cmd_list_providers(args) -> int:
    if getattr(args, "model_config", None):
        prov.load_model_config(args.model_config)
    print(json.dumps({"providers": prov.REGISTRY.describe(), "wire_formats": list(prov.WIRE_FORMATS),
                      "coord_spaces": list(COORD_SPACES), "action_protocols": list(prov.ACTION_PROTOCOLS),
                      "auth": list(prov.AUTH_MODES) + ["header:<Name>"]}, ensure_ascii=False, indent=1))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m desktop", description="CangjieVoice 第二阶段：三端桌面 GUI 控制")
    p.add_argument("--list-providers", action="store_true", help="列出内置模型预设（不含密钥）后退出")
    p.add_argument("--model-config", default=None, help="配合 --list-providers：同时列出该 JSON 里的自定义模型")
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("--mode", default="dry-run", choices=MODES, help="执行模式（默认 dry-run）")
        sp.add_argument("--fake", action="store_true", help="离线假后端 + 假规划器")
        sp.add_argument("--json", action="store_true", help="输出 JSON 报告")
        sp.add_argument("--provider", default=None, help="模型预设名或模型规格 JSON（见 --list-providers）")
        sp.add_argument("--model-config", default=None, help="自定义结构模型 JSON 配置文件")
        sp.add_argument("--fast-model", default=None, help="快模型（预设名或 JSON），与 --strong-model 一起启用双模型路由")
        sp.add_argument("--strong-model", default=None, help="强模型（预设名或 JSON）")
        sp.add_argument("--text-first", default="auto", choices=["auto", "always", "off"],
                        help="L1 无图 UIA 通道：auto=元素表高匹配时首轮不传截图（默认）")
        sp.add_argument("--list-providers", action="store_true", help="列出内置模型预设后退出")

    r = sub.add_parser("run", help="执行一条自然语言指令")
    common(r)
    r.add_argument("--text", "-t", help="指令文本")
    r.add_argument("--voice", action="store_true", help="接入 CangjieVoice：语音反馈 / 语音确认；不给 --text 时持续听指令")
    r.add_argument("--voice-url", default=os.environ.get("AGENTVOICE_URL", VOICE_URL))
    r.add_argument("--agent", default="desktop", help="在悬浮窗里显示的 agent 名")
    r.set_defaults(func=cmd_run)

    a = sub.add_parser("act", help="直接执行 DSL（每个参数一行）")
    common(a)
    a.add_argument("dsl", nargs="+", help="DSL 行，如 'click 500 500' 'type \"你好\"'")
    a.add_argument("--coordinate-space", default="norm1000", choices=list(COORD_SPACES) + ["px"])
    a.set_defaults(func=cmd_act)

    tp = sub.add_parser("type", help="零截屏极速打字到当前焦点输入框")
    common(tp)
    tp.add_argument("text", help="要输入的文本")
    tp.add_argument("--replace", action="store_true", help="输入前先全选清空")
    tp.add_argument("--enter", action="store_true", help="输入后按回车")
    tp.set_defaults(func=cmd_type)

    fm = sub.add_parser("form", help="按语义自动填写当前窗口表单（跳过密码等敏感框）")
    common(fm)
    fm.add_argument("--field", "-f", action="append", help="字段键值，格式 键=值，可重复多次")
    fm.add_argument("--fields-json", default="", help="JSON 格式字段对象")
    fm.add_argument("--profile", action="store_true", help="合并读取 ~/.agentvoice/profile.json 常用资料卡")
    fm.add_argument("--no-clear", action="store_true", help="追加输入，不先清空原内容")
    fm.add_argument("--submit", action="store_true", help="填完后尝试点击提交按钮（需安全确认）")
    fm.set_defaults(func=cmd_form)

    ck = sub.add_parser("click", help="按控件名语义点击（可同时输入文字），未命中时列出候选控件")
    common(ck)
    ck.add_argument("query", help="控件名或 #编号")
    ck.add_argument("--action", default="click", choices=list(CLICK_ACTION_NAMES))
    ck.add_argument("--type-text", default=None, help="点击后输入的文字")
    ck.add_argument("--replace", action="store_true", help="输入前先全选清空")
    ck.add_argument("--enter", action="store_true", help="最后按回车")
    ck.set_defaults(func=cmd_click)

    up = sub.add_parser("upload", help="把本地文件填进已打开的系统文件选择弹窗并确认")
    common(up)
    up.add_argument("paths", nargs="*", help="文件路径（与 --folder 二选一）")
    up.add_argument("--folder", default=None, help="目录路径/别名，或 open 表示当前已打开的文件夹")
    up.add_argument("--kind", default="media", choices=["images", "videos", "media", "all"])
    up.add_argument("--limit", type=int, default=9)
    up.add_argument("--select-all", action="store_true", help="macOS/Linux 多文件时允许全选整个目录")
    up.add_argument("--no-submit", action="store_true", help="只填入不回车确认")
    up.add_argument("--force", action="store_true", help="跳过“前台是文件弹窗”的识别检查")
    up.set_defaults(func=cmd_upload)

    o = sub.add_parser("observe", help="截屏并打印前台窗口与元素表")
    common(o)
    o.set_defaults(func=cmd_observe)

    d = sub.add_parser("doctor", help="环境诊断")
    common(d)
    d.set_defaults(func=cmd_doctor)

    cu = sub.add_parser("cursor", help="虚拟 AI 鼠标光标状态查看与视觉演示")
    common(cu)
    cu.add_argument("action", nargs="?", default="status", choices=["status", "demo"])
    cu.add_argument("--theme", default=None, choices=["cyan", "emerald", "amber", "violet"])
    cu.add_argument("--ms", type=float, default=None, help="虚拟光标滑行时长（毫秒）")
    cu.set_defaults(func=cmd_cursor)

    ex = sub.add_parser("explorer", help="读取当前已打开文件夹 / 盘点素材 / 打开指定文件夹")
    common(ex)
    ex.add_argument("action", nargs="?", default="list", choices=["list", "inspect", "open"])
    ex.add_argument("path", nargs="?", default="", help="目录路径或别名（inspect / open 时使用）")
    ex.set_defaults(func=cmd_explorer)

    m = sub.add_parser("mcp", help="作为 stdio MCP 服务器运行")
    common(m)
    m.set_defaults(func=cmd_mcp)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    _utf8_stdio()
    try:
        importlib.import_module("certs").use_system()      # Windows 上证书交给系统核对（certs.py 在仓库根目录；单独用这个包时照原来的办法）
    except ImportError:
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "list_providers", False):
        return cmd_list_providers(args)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        _err("已中断")
        return 130
