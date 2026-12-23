#!/usr/bin/env python3
"""av — 让任何 agent 用语音和人对话（只用 Python 标准库，3.8+ 均可）。

  av reply "要说的话"     先说再听，打印用户的回答（语音对话的主命令）
  av say "要说的话"       只说（说完才返回）
  av say "要说的话" --no-wait
                          入队后立即返回，不等念完：干活前的短应答（“好的，马上点”）用它，边说边做
  av listen               只听，打印用户说的话
  av chat                 极速直连模式（关闭慢思考 + Keep-Alive 流式边出字边念 + 0-LLM 桌面秒通道，~0.6s 开口）
  av volume [值|+10|-10|mute]
                          单独查看或调节 CangjieVoice 播报音量（0%~150%，不影响电脑其他软件声音）
  av duck [on|off|duck|mute|pause|status]
                          设置或查看对话期间其他软件的音频避让
  av status               服务状态
  av settings             在默认浏览器打开本地配置后台（模型 URL / API Key / 多方案 / 拟人承接 / 避让 / 音量）
                          加 --print 只打印地址不打开浏览器
  av history [--limit N] [--agent 名字]
                          打印最近的语音对话记录（Markdown）和本地 .md 文件路径；服务没运行时直接读当天文件
  av start | stop-voice   启动服务 / 停止当前播放
  av mcp                  作为 MCP 服务器运行（stdio），供各 agent 接入
通用参数：--agent 名字（悬浮窗显示，默认取环境变量 AV_AGENT 或 "agent"）
          --timeout 秒（listen/reply 等待用户开口的最长时间，默认 100）
文本也可以从标准输入读：echo 你好 | av say -
"""
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
URL = os.environ.get("AV_URL", "http://127.0.0.1:8765")
sys.path.insert(0, str(ROOT))
import history  # noqa: E402  同目录、只用标准库
import where  # noqa: E402

_HTTP_LOCAL = threading.local()


def call(path, body=None, timeout=10):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    u = urllib.parse.urlsplit(URL + path)
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"):
        key = (u.hostname, u.port or 80)
        method = "POST" if data is not None else "GET"
        req_path = u.path + (f"?{u.query}" if u.query else "")
        headers = {"Connection": "keep-alive"}
        if data is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        for attempt in range(2):
            conn = getattr(_HTTP_LOCAL, "conn", None)
            if conn is None or getattr(_HTTP_LOCAL, "key", None) != key or conn.sock is None:
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass
                conn = http.client.HTTPConnection(key[0], key[1], timeout=timeout)
                _HTTP_LOCAL.conn, _HTTP_LOCAL.key = conn, key
            else:
                conn.timeout = timeout
                try:
                    conn.sock.settimeout(timeout)
                except OSError:
                    conn.close()
                    conn = http.client.HTTPConnection(key[0], key[1], timeout=timeout)
                    _HTTP_LOCAL.conn = conn
            try:
                conn.request(method, req_path, body=data, headers=headers)
                r = conn.getresponse()
                raw = r.read()
                if r.status >= 400:
                    raise urllib.error.HTTPError(URL + path, r.status, r.reason, r.headers, None)
                return json.loads(raw.decode("utf-8"))
            except (http.client.HTTPException, OSError):
                try:
                    conn.close()
                except OSError:
                    pass
                _HTTP_LOCAL.conn = None
                if attempt == 1:
                    raise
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


def app_candidates(root=ROOT, platform=None):
    """悬浮窗可执行文件的候选路径（按优先级）。platform 取 sys.platform 的写法：win32 / darwin / linux。"""
    platform = platform or sys.platform
    release = Path(root) / "app" / "src-tauri" / "target" / "release"
    # 改名前编译的 agentvoice 排在后面兜底：拉新代码后还没重新编译也能打开
    if platform.startswith("win"):
        return [release / "cangjievoice.exe", release / "agentvoice.exe"]
    if platform == "darwin":
        return [release / "bundle" / "macos" / f"{app}.app" / "Contents" / "MacOS" / app.lower()
                for app in ("CangjieVoice", "AgentVoice")] + [release / "cangjievoice", release / "agentvoice"]
    return [release / "cangjievoice", release / "agentvoice"]


def find_app(root=ROOT, platform=None):
    """已编译的悬浮窗；没有编译过返回 None。"""
    for p in app_candidates(root, platform):
        if p.is_file():
            return p
    return None


def python_candidates(root=ROOT, platform=None):
    """虚拟环境 Python 的候选路径。Windows 优先 pythonw.exe（不弹控制台窗口）。"""
    platform = platform or sys.platform
    venv = Path(root) / ".venv"
    win = [venv / "Scripts" / "pythonw.exe", venv / "Scripts" / "python.exe"]
    unix = [venv / "bin" / "python3", venv / "bin" / "python"]
    return win + unix if platform.startswith("win") else unix + win


def find_venv_python(root=ROOT, platform=None):
    """虚拟环境里的 Python；没有虚拟环境时退回当前解释器。"""
    for p in python_candidates(root, platform):
        if p.is_file():
            return p
    return Path(sys.executable)


def ensure_server():
    if alive():
        return
    app = find_app()
    if app and os.environ.get("AV_NO_WINDOW") != "1":
        cmd = [str(app)]  # 有悬浮窗就启动悬浮窗，由它拉起语音服务
    else:
        py = find_venv_python()
        cmd = [str(py), "-X", "faulthandler", str(ROOT / "server.py"), "--log", str(where.LOG)]
    launch_detached(cmd)
    for _ in range(120):
        time.sleep(0.5)
        if alive():
            return
    sys.exit("CangjieVoice 服务启动失败，见 " + str(where.LOG))


def out(s):
    sys.stdout.buffer.write((s + "\n").encode("utf-8"))
    sys.stdout.flush()


def do_say(agent, text, wait=True):
    body = {"agent": agent, "text": text}
    if not wait:
        body["wait"] = False
    r = call("/say", body, timeout=900 if wait else 10)
    if r.get("queued"):
        return "[已排队播报，未等说完] 可以马上开始干活；用户若插话，下次 listen 会拿到"
    if r.get("heard"):
        return "[被用户打断] 用户说：" + r["heard"]
    return "[被用户打断]" if r.get("interrupted") else "[已说完]"


def do_listen(agent, timeout, text=None):
    path = "/listen" if text is None else "/reply"
    r = call(path, {"agent": agent, "text": text or "", "timeout": timeout}, timeout=timeout + 900)
    if r.get("text"):
        heard = r["text"]
        try:
            from desktop.reflex import try_reflex
            heard = try_reflex(heard)
        except Exception:
            pass
        return ("[打断] " if r.get("interrupted") else "") + "用户说：" + heard
    return f"[{int(timeout)} 秒内没有听到用户说话] 语音对话仍在进行，请再次 listen 继续等待；用户明确说结束时才退出。"


def do_history(limit=30, agent=None):
    """最近的对话记录（Markdown）+ 本地文件路径。服务在跑就问服务，否则读当天的 JSONL。"""
    limit = max(1, min(int(limit or 30), 300))
    agent = agent or None
    if alive():
        q = {"limit": limit, "format": "json"}
        if agent:
            q["agent"] = agent
        snap = call("/history?" + urllib.parse.urlencode(q))
        items, file_md, sid = snap.get("items") or [], snap.get("file_md"), snap.get("session_id")
        src = "语音服务"
    else:
        d = history.env_dir()
        items = history.filter_items(history.load_day(d), limit, agent)
        today = d / (history.day_of(time.time()) + ".md")
        file_md = str(today) if today.exists() else None
        sid = items[-1].get("session_id") if items else None
        src = "本地文件（语音服务未运行）"
    head = f"CangjieVoice 对话记录 · 最近 {len(items)} 条" + (f" · agent={agent}" if agent else "")
    lines = [f"# {head}", "",
             f"- 来源：{src}",
             f"- 当前会话：{sid or '无'}",
             f"- 完整记录文件：{file_md or '无（未落盘或今天还没有记录）'}", ""]
    body = history.to_markdown(items)
    return "\n".join(lines) + "\n" + body


# ---------------- MCP（stdio）----------------
MCP_INSTRUCTIONS = (
    "本机语音对话服务 CangjieVoice：麦克风一直在听，带回声消除，用户可随时插话；你的话由它念出来。"
    "【一步到位启动】用户说“启动 CangjieVoice / 打开 CangjieVoice / 启动仓颉 / 启动 AgentVoice（旧名）/ 开语音 / 开始语音 / 语音模式”时，"
    "禁止只调 voice_say 或 voice_status 后停下来反问用户！直接调用 voice_reply(text=\"CangjieVoice 已启动，直接说就行。\")——"
    "这一步会自动拉起悬浮窗和服务、念出提示、并立刻进入持续语音对话循环（除非用户明确说“只启动后台服务，先用文字聊”）。"
    "【极速真人感准则】收到用户语音后尽量零思考直出，闲聊/确认直接 1 句（8–25 字）调用 voice_reply，先说结论不铺垫；"
    "需要查文件、跑命令或操控电脑前，务必先立刻调用 voice_say(text='好，马上看。', wait=false) 再干活，绝不冷场超过 1 秒。"
    "语音模式下每一轮都调用一次 voice_reply（先说出你的回答，再返回用户的下一句话），不要停下来等文字输入。"
    "说话要口语、简短（1-2 句），不要 Markdown、代码、链接、长路径。"
    "没听到用户说话时再调用 voice_listen 继续等，用户明确说“结束语音”才退出。"
    "语音内容默认藏在折叠的工具调用里，聊天界面看不到：每轮调用工具时，在正文里同步写一行简短可读的文字"
    "（例如“用户：…… / 我：……”的要点）。退出语音模式或完成一个阶段任务时，调用 voice_history 取回对话记录，"
    "把纪要（或原文）写进聊天正文，并给出本地 .md 记录文件路径，确保会话里永久留痕。"
)
_T = {"type": "number", "description": "最多等用户开口多少秒（默认 55，留在 MCP 客户端的调用超时之内）"}
MCP_TOOLS = [
    {"name": "voice_reply", "description": "语音对话主工具：把 text 念给用户听，然后等用户说下一句，返回识别出的文字。每一轮对话调用一次。"
     "未启动时会自动拉起悬浮窗和语音服务，适合一步到位启动并开始语音对话（用户说“启动 CangjieVoice”时直接调用它）。",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "要念出来的回复（口语、简短）"}, "timeout": _T}, "required": ["text"]}},
    {"name": "voice_say", "description": "只说不听，例如做耗时任务前说“好，我去处理，稍等”。默认说完才返回，用户若插话会返回他说的话；"
     "wait=false 时入队后立即返回、不等念完，适合干活前的短应答（边说边做），插话会留给下一次 listen。"
     "不要只用它来“启动 CangjieVoice”然后停下来等文字指令，启动请直接用 voice_reply。",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"},
         "wait": {"type": "boolean", "default": True,
                  "description": "是否等念完再返回（默认 true）；干活前的短应答用 false，立刻开始操作"}},
         "required": ["text"]}},
    {"name": "voice_listen", "description": "只听：等用户说完一句话并返回文字。进入语音模式或 voice_reply 超时没听到时使用。",
     "inputSchema": {"type": "object", "properties": {"timeout": _T}}},
    {"name": "voice_status", "description": "查看语音服务状态（是否在运行、谁在说话、谁在听、独立音量）。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "voice_volume", "description": "单独查看或调节 CangjieVoice 自身播报音量（0%~150%，只调 CangjieVoice，绝不改系统主音量和其他软件声音）。"
     "value 可填 0.6 / '60%' / '+15%' / '-15%' / 'mute'；不填则返回当前音量。",
     "inputSchema": {"type": "object", "properties": {
         "value": {"type": "string", "description": "目标音量（如 '50%'、'0.5'、'+15%'、'-15%'、'mute'）；省略则只查询"}}}},
    {"name": "voice_history", "description": "取回最近的语音对话记录（Markdown，含说话人、时间、打断标记）和本地 .md 记录文件路径。"
     "退出语音模式或完成阶段任务时调用，并把纪要写进聊天正文留痕。不会启动语音服务。",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "description": "最多返回多少条（默认 30，最多 300）"},
         "agent": {"type": "string", "description": "只看和某个 agent 的对话（如 opencode、claude）；不填则全部"}}}},
]
def _bool(value, default=True):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    return default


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
            return json.dumps(call("/state"), ensure_ascii=False) if alive() else "CangjieVoice 未运行（调用任一语音工具会自动启动）"
        if name == "voice_volume":
            ensure_server()
            val = args.get("value")
            if val is None or str(val).strip() == "":
                st = call("/state")
                return f"当前 CangjieVoice 独立音量：{st.get('volume_pct', 100)}%"
            s = str(val).strip().lower()
            r = call("/control", {"action": "volume_mute"} if s in ("mute", "toggle") else {"action": "volume", "value": val})
            if r.get("error"):
                return r["error"]
            return f"CangjieVoice 独立音量已调至 {r.get('volume_pct', 100)}%（不影响系统其他声音）"
        if name == "voice_history":
            return do_history(args.get("limit") or 30, args.get("agent") or None)
        ensure_server()
        if name == "voice_say":
            return do_say(agent, str(args.get("text", "")), wait=_bool(args.get("wait"), True))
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
    if cmd == "hotword":
        from settings_store import SettingsStore, SettingsError
        store = SettingsStore.default()
        words = store.get("hotwords")
        if rest == ["list"]:
            out(json.dumps(words, ensure_ascii=False, indent=2))
        elif len(rest) == 3 and rest[0] == "add":
            words[rest[1]] = rest[2]
            try:
                store.update({"hotwords": words})
            except SettingsError as exc:
                sys.exit(str(exc))
        elif len(rest) == 2 and rest[0] == "remove":
            words.pop(rest[1], None)
            store.update({"hotwords": words})
        else:
            sys.exit("用法：av hotword list | add <错词> <正词> | remove <错词>")
        return
    agent = os.environ.get("AV_AGENT", "agent")
    timeout = 100.0
    limit = 30
    wait = True
    agent_filter = None
    words = []
    i = 0
    while i < len(rest):
        if rest[i] == "--agent" and i + 1 < len(rest):
            agent, i = rest[i + 1], i + 2
        elif rest[i] == "--timeout" and i + 1 < len(rest):
            timeout, i = float(rest[i + 1]), i + 2
        elif rest[i] == "--no-wait":
            wait, i = False, i + 1
        elif rest[i] == "--limit" and i + 1 < len(rest):
            try:
                limit = int(rest[i + 1])
            except ValueError:
                sys.exit("--limit 必须是整数")
            i += 2
        else:
            words.append(rest[i])
            i += 1
    text = " ".join(words)
    if text == "-":
        text = sys.stdin.buffer.read().decode("utf-8")

    if cmd == "mcp":
        mcp_serve()
        return
    if cmd == "chat":
        import fast_chat
        fast_chat.main(rest)
        return
    if cmd == "start":
        ensure_server()
        out("CangjieVoice 已就绪")
        return
    if cmd == "status":
        out(json.dumps(call("/state"), ensure_ascii=False) if alive() else "CangjieVoice 未运行")
        return
    if cmd == "history":  # --agent 在这里是过滤条件，不填就看全部
        if "--agent" in rest:
            agent_filter = agent
        out(do_history(limit, agent_filter))
        return
    if cmd == "settings":
        ensure_server()
        url = URL.rstrip("/") + "/settings"
        if "--print" not in rest:
            import webbrowser
            try:
                webbrowser.open(url, new=2)
            except Exception:
                pass
        out(f"CangjieVoice 配置后台：{url}")
        return
    ensure_server()
    if cmd == "stop-voice":
        call("/control", {"action": "stop"})
        return
    if cmd == "duck":
        value = text.strip().lower() or "status"
        if value not in ("on", "off", "duck", "mute", "pause", "status"):
            sys.exit("用法：av duck [on|off|duck|mute|pause|status]")
        st = call("/state") if value == "status" else call("/control", {"action": "media_duck", "value": value})
        if "media_duck" not in st:
            sys.exit(st.get("error", "当前服务不支持媒体避让，请重启服务"))
        out(json.dumps(st["media_duck"], ensure_ascii=False))
        return
    if cmd == "volume":
        val = text.strip()
        if not val:
            st = call("/state")
            out(f"CangjieVoice 独立音量：{st.get('volume_pct', 100)}%")
        elif val.lower() in ("mute", "toggle"):
            r = call("/control", {"action": "volume_mute"})
            out(f"CangjieVoice 独立音量：{r.get('volume_pct', 100)}%")
        else:
            r = call("/control", {"action": "volume", "value": val})
            if r.get("error"):
                sys.exit(r["error"])
            out(f"CangjieVoice 独立音量已调至 {r.get('volume_pct', 100)}%")
        return
    if cmd in ("say", "reply") and not text.strip():
        sys.exit("缺少要说的文本")
    if cmd == "say":
        out(do_say(agent, text, wait=wait))
    elif cmd in ("listen", "reply"):
        out(do_listen(agent, timeout, text if cmd == "reply" else None))
    else:
        sys.exit("未知命令：" + cmd)


if __name__ == "__main__":
    main(sys.argv[1:])
