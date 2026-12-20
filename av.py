#!/usr/bin/env python3
"""av — 让任何 agent 用语音和人对话（只用 Python 标准库，3.8+ 均可）。

  av reply "要说的话"     先说再听，打印用户的回答（语音对话的主命令）
  av say "要说的话"       只说
  av listen               只听，打印用户说的话
  av status               服务状态
  av start | stop-voice   启动服务 / 停止当前播放
  av mcp                  作为 MCP 服务器运行（stdio），供各 agent 接入
通用参数：--agent 名字（悬浮窗显示，默认取环境变量 AV_AGENT 或 "agent"）
          --timeout 秒（listen/reply 等待用户开口的最长时间，默认 100）
文本也可以从标准输入读：echo 你好 | av say -
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
URL = os.environ.get("AV_URL", "http://127.0.0.1:8765")


def call(path, body=None, timeout=10):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(URL + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def alive():
    try:
        return call("/health", timeout=2).get("ok")
    except (urllib.error.URLError, OSError, ValueError):
        return False


def launch_detached(cmd):
    """启动一个独立于调用方的进程：语音服务全机共用，不能跟着拉起它的 agent 一起退出。"""
    if os.name != "nt":
        subprocess.Popen(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return
    # 一律经 WMI 启动：新进程的父进程是系统 WMI 服务，不在任何 agent 的进程树里，
    # agent 退出时按进程树或作业对象清理子进程都不会波及语音服务。
    line = subprocess.list2cmdline(cmd).replace("'", "''")
    ps = (f"Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
          f"-Arguments @{{CommandLine='{line}'; CurrentDirectory='{ROOT}'}} | Out-Null")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)


def ensure_server():
    if alive():
        return
    app = ROOT / "app" / "src-tauri" / "target" / "release" / "agentvoice.exe"
    if app.exists() and os.environ.get("AV_NO_WINDOW") != "1":
        cmd = [str(app)]  # 有悬浮窗就启动悬浮窗，由它拉起语音服务
    else:
        py = ROOT / ".venv" / "Scripts" / "pythonw.exe"  # 无控制台窗口
        if not py.exists():
            py = ROOT / ".venv" / "bin" / "python"
        cmd = [str(py), "-X", "faulthandler", str(ROOT / "server.py"), "--log", str(ROOT / "server.log")]
    launch_detached(cmd)
    for _ in range(120):
        time.sleep(0.5)
        if alive():
            return
    sys.exit("AgentVoice 服务启动失败，见 " + str(ROOT / "server.log"))


def out(s):
    sys.stdout.buffer.write((s + "\n").encode("utf-8"))
    sys.stdout.flush()


def do_say(agent, text):
    r = call("/say", {"agent": agent, "text": text}, timeout=900)
    if r.get("heard"):
        return "[被用户打断] 用户说：" + r["heard"]
    return "[被用户打断]" if r.get("interrupted") else "[已说完]"


def do_listen(agent, timeout, text=None):
    path = "/listen" if text is None else "/reply"
    r = call(path, {"agent": agent, "text": text or "", "timeout": timeout}, timeout=timeout + 900)
    if r.get("text"):
        return ("[打断] " if r.get("interrupted") else "") + "用户说：" + r["text"]
    return f"[{int(timeout)} 秒内没有听到用户说话] 语音对话仍在进行，请再次 listen 继续等待；用户明确说结束时才退出。"


# ---------------- MCP（stdio）----------------
MCP_INSTRUCTIONS = (
    "本机语音对话服务 AgentVoice：麦克风一直在听，带回声消除，用户可随时插话；你的话由它念出来。"
    "语音模式下每一轮都调用一次 voice_reply（先说出你的回答，再返回用户的下一句话），不要停下来等文字输入。"
    "说话要口语、简短（1-3 句），不要 Markdown、代码、链接、长路径。"
    "没听到用户说话时再调用 voice_listen 继续等，用户明确说“结束语音”才退出。"
)
_T = {"type": "number", "description": "最多等用户开口多少秒（默认 55，留在 MCP 客户端的调用超时之内）"}
MCP_TOOLS = [
    {"name": "voice_reply", "description": "语音对话主工具：把 text 念给用户听，然后等用户说下一句，返回识别出的文字。每一轮对话调用一次。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "要念出来的回复（口语、简短）"}, "timeout": _T}, "required": ["text"]}},
    {"name": "voice_say", "description": "只说不听，例如做耗时任务前说“好，我去处理，稍等”。用户若插话，会返回他说的话。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "voice_listen", "description": "只听：等用户说完一句话并返回文字。进入语音模式或 voice_reply 超时没听到时使用。",
     "inputSchema": {"type": "object", "properties": {"timeout": _T}}},
    {"name": "voice_status", "description": "查看语音服务状态（是否在运行、谁在说话、谁在听）。",
     "inputSchema": {"type": "object", "properties": {}}},
]
_FRIENDLY = {"claude-code": "claude", "codex-mcp-client": "codex", "gemini-cli-mcp-client": "gemini", "opencode": "opencode"}


def mcp_serve():
    import threading
    lock = threading.Lock()
    state = {"agent": os.environ.get("AV_AGENT", "")}

    def send(obj):
        with lock:
            sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            sys.stdout.flush()

    def tool(name, args):
        agent = args.get("agent") or state["agent"] or "agent"
        timeout = float(args.get("timeout") or 55)
        if name == "voice_status":
            return json.dumps(call("/state"), ensure_ascii=False) if alive() else "AgentVoice 未运行（调用任一语音工具会自动启动）"
        ensure_server()
        if name == "voice_say":
            return do_say(agent, str(args.get("text", "")))
        if name == "voice_reply":
            return do_listen(agent, timeout, str(args.get("text", "")))
        if name == "voice_listen":
            return do_listen(agent, timeout)
        raise ValueError("未知工具 " + name)

    def handle(msg):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            ci = (params.get("clientInfo") or {}).get("name", "")
            state["agent"] = state["agent"] or _FRIENDLY.get(ci, ci) or "agent"
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agent-voice", "version": "0.1.0"},
                "instructions": MCP_INSTRUCTIONS}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": MCP_TOOLS}})
        elif method == "tools/call":
            try:
                text, err = tool(params.get("name"), params.get("arguments") or {}), False
            except SystemExit as e:
                text, err = str(e), True
            except Exception as e:  # 服务连不上等
                text, err = f"语音服务出错：{e!r}", True
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": err}})
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: " + str(method)}})
        # 其余通知（notifications/initialized、cancelled 等）忽略

    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        # 工具调用会阻塞很久，放到线程里，保证 ping 等请求能及时响应
        threading.Thread(target=handle, args=(msg,), daemon=True).start()


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        out(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    agent = os.environ.get("AV_AGENT", "agent")
    timeout = 100.0
    words = []
    i = 0
    while i < len(rest):
        if rest[i] == "--agent" and i + 1 < len(rest):
            agent, i = rest[i + 1], i + 2
        elif rest[i] == "--timeout" and i + 1 < len(rest):
            timeout, i = float(rest[i + 1]), i + 2
        else:
            words.append(rest[i])
            i += 1
    text = " ".join(words)
    if text == "-":
        text = sys.stdin.buffer.read().decode("utf-8")

    if cmd == "mcp":
        mcp_serve()
        return
    if cmd == "start":
        ensure_server()
        out("AgentVoice 已就绪")
        return
    if cmd == "status":
        out(json.dumps(call("/state"), ensure_ascii=False) if alive() else "AgentVoice 未运行")
        return
    ensure_server()
    if cmd == "stop-voice":
        call("/control", {"action": "stop"})
        return
    if cmd in ("say", "reply") and not text.strip():
        sys.exit("缺少要说的文本")
    if cmd == "say":
        out(do_say(agent, text))
    elif cmd in ("listen", "reply"):
        out(do_listen(agent, timeout, text if cmd == "reply" else None))
    else:
        sys.exit("未知命令：" + cmd)


if __name__ == "__main__":
    main(sys.argv[1:])
