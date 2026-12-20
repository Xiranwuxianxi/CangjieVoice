#!/usr/bin/env python3
"""av — 让任何 agent 用语音和人对话（只用 Python 标准库，3.8+ 均可）。

  av reply "要说的话"     先说再听，打印用户的回答（语音对话的主命令）
  av say "要说的话"       只说
  av listen               只听，打印用户说的话
  av status               服务状态
  av start | stop-voice   启动服务 / 停止当前播放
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


def ensure_server():
    if alive():
        return
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    app = ROOT / "app" / "src-tauri" / "target" / "release" / "agentvoice.exe"
    if app.exists() and os.environ.get("AV_NO_WINDOW") != "1":
        # 有悬浮窗就启动悬浮窗，由它拉起语音服务
        subprocess.Popen([str(app)], cwd=str(app.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    else:
        py = ROOT / ".venv" / "Scripts" / "python.exe"
        if not py.exists():
            py = ROOT / ".venv" / "bin" / "python"
        if os.name == "nt":
            flags |= subprocess.CREATE_NO_WINDOW
        log = open(ROOT / "server.log", "ab")
        subprocess.Popen([str(py), "-X", "faulthandler", str(ROOT / "server.py")], cwd=str(ROOT), stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    for _ in range(120):
        time.sleep(0.5)
        if alive():
            return
    sys.exit("AgentVoice 服务启动失败，见 " + str(ROOT / "server.log"))


def out(s):
    sys.stdout.buffer.write((s + "\n").encode("utf-8"))
    sys.stdout.flush()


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
    wait = timeout + 600  # 说话本身也要时间
    if cmd == "say":
        r = call("/say", {"agent": agent, "text": text}, timeout=wait)
        out(f"[被用户打断] 用户说：{r['heard']}" if r.get("heard") else ("[被用户打断]" if r.get("interrupted") else "[已说完]"))
    elif cmd in ("listen", "reply"):
        path = "/listen" if cmd == "listen" else "/reply"
        r = call(path, {"agent": agent, "text": text, "timeout": timeout}, timeout=wait)
        if r.get("text"):
            out(("[打断] " if r.get("interrupted") else "") + "用户说：" + r["text"])
        else:
            out(f"[{int(timeout)} 秒内没有听到用户说话] 可以再次 av listen 继续等，或结束语音模式。")
    else:
        sys.exit("未知命令：" + cmd)


if __name__ == "__main__":
    main(sys.argv[1:])
