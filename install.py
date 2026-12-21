"""把 CangjieVoice 接入本机各个 agent：注册 MCP 服务器 + 安装 agent-voice skill。

  python install.py              # 安装/更新（MCP + skill）
  python install.py --dry-run    # 只显示会改哪些文件，不动手
  python install.py --remove     # 全部撤销
  python install.py --mcp-only / --skill-only

改配置前会备份为 <原文件>.bak-agentvoice。只处理本机已安装的 agent。
语音引擎和模型只在本目录一份；各 agent 通过 `av mcp`（stdio MCP）或 `av` 命令接入：
Windows 用 av.cmd，macOS / Linux 用 av（POSIX shell 脚本，安装时自动加可执行权限）。
"""
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOME = Path.home()


def launcher_path(root=ROOT, windows=None):
    """各 agent 注册的启动命令：Windows → av.cmd，macOS / Linux → av。"""
    windows = (os.name == "nt") if windows is None else windows
    return Path(root) / ("av.cmd" if windows else "av")


def ensure_executable(p: Path, windows=None):
    """Unix 下给启动脚本补上可执行权限（git 检出或解压后可能丢失）。返回是否改动了权限。"""
    windows = (os.name == "nt") if windows is None else windows
    if windows or not p.exists():
        return False
    mode = p.stat().st_mode
    want = mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    if mode == want:
        return False
    p.chmod(want)
    return True


AV_CMD = str(launcher_path())
NAME = "agent-voice"
DESKTOP_NAME = "agentvoice-desktop"
DRY = "--dry-run" in sys.argv
REMOVE = "--remove" in sys.argv


def desktop_python(root=ROOT, windows=None):
    windows = (os.name == "nt") if windows is None else windows
    venv = Path(root) / ".venv"
    cands = [venv / "Scripts" / "python.exe"] if windows else [venv / "bin" / "python3", venv / "bin" / "python"]
    for p in cands:
        if p.is_file():
            return str(p)
    return sys.executable


DESKTOP_PY = desktop_python()


def backup(p: Path):
    if p.exists() and not DRY:
        shutil.copy2(p, p.with_name(p.name + ".bak-agentvoice"))


def edit_json(p: Path, path: list, value):
    """在 JSON 文件的 path 处写入（value=None 表示删除）。"""
    data = json.loads(p.read_text("utf-8")) if p.exists() else {}
    node = data
    for k in path[:-1]:
        node = node.setdefault(k, {})
    old = node.get(path[-1])
    if value is None:
        if old is None:
            return "未注册，跳过"
        node.pop(path[-1])
    elif old == value:
        return "已是最新"
    else:
        node[path[-1]] = value
    if not DRY:
        backup(p)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return ("将" if DRY else "已") + ("删除" if value is None else "写入")


def edit_codex(p: Path):
    text = p.read_text("utf-8") if p.exists() else ""
    text2 = text
    for sec_name, cmd_str, args_toml in (
        (NAME, AV_CMD, '["mcp"]'),
        (DESKTOP_NAME, DESKTOP_PY, '["-m", "desktop", "mcp"]'),
    ):
        block_re = re.compile(rf"\n*^\[mcp_servers\.{re.escape(sec_name)}\][ \t]*\n(?:^(?!\[).*\n?)*", re.M)
        text2 = block_re.sub("", text2)
        if not REMOVE:
            cmd = cmd_str.replace("'", "")
            text2 = text2.rstrip("\n") + (f"\n\n[mcp_servers.{sec_name}]\ncommand = '{cmd}'\nargs = {args_toml}\n"
                                          f"tool_timeout_sec = 600\n")
    if text2 == text:
        return "已是最新" if not REMOVE else "未注册，跳过"
    if not DRY:
        backup(p)
        p.write_text(text2, "utf-8")
    return ("将" if DRY else "已") + ("删除" if REMOVE else "写入")


def claude_code():
    """优先用官方命令（~/.claude.json 会被运行中的 Claude Code 频繁重写，直接改可能被覆盖）。"""
    import subprocess
    exe = shutil.which("claude")
    results = []
    specs = [
        (NAME, [AV_CMD, "mcp"], {"type": "stdio", "command": AV_CMD, "args": ["mcp"], "env": {}}),
        (DESKTOP_NAME, [DESKTOP_PY, "-m", "desktop", "mcp"],
         {"type": "stdio", "command": DESKTOP_PY, "args": ["-m", "desktop", "mcp"], "env": {}}),
    ]
    for srv_name, cli_cmd, json_val in specs:
        if exe:
            listed = subprocess.run([exe, "mcp", "get", srv_name], capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=60)
            exists = listed.returncode == 0
            if REMOVE and not exists:
                results.append(f"{srv_name}:未注册")
                continue
            if DRY:
                results.append(f"{srv_name}:将" + ("删除" if REMOVE else ("更新" if exists else "写入")))
                continue
            if exists:
                subprocess.run([exe, "mcp", "remove", srv_name, "-s", "user"], capture_output=True, timeout=60)
            if REMOVE:
                results.append(f"{srv_name}:已删除")
                continue
            r = subprocess.run([exe, "mcp", "add", "-s", "user", srv_name, "--", *cli_cmd], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=60)
            if r.returncode == 0:
                results.append(f"{srv_name}:已写入")
                continue
        results.append(f"{srv_name}:{edit_json(HOME / '.claude.json', ['mcpServers', srv_name], None if REMOVE else json_val)}")
    return "；".join(results)


def _edit_opencode():
    p = HOME / ".config" / "opencode" / "opencode.json"
    r1 = edit_json(p, ["mcp", "servers", NAME],
                   None if REMOVE else {"type": "local", "command": [AV_CMD, "mcp"], "enabled": True})
    r2 = edit_json(p, ["mcp", "servers", DESKTOP_NAME],
                   None if REMOVE else {"type": "local", "command": [DESKTOP_PY, "-m", "desktop", "mcp"],
                                        "cwd": str(ROOT), "enabled": True})
    return f"{NAME}:{r1}；{DESKTOP_NAME}:{r2}"


def _edit_gemini():
    p = HOME / ".gemini" / "settings.json"
    r1 = edit_json(p, ["mcpServers", NAME],
                   None if REMOVE else {"command": AV_CMD, "args": ["mcp"], "timeout": 600000})
    r2 = edit_json(p, ["mcpServers", DESKTOP_NAME],
                   None if REMOVE else {"command": DESKTOP_PY, "args": ["-m", "desktop", "mcp"],
                                        "cwd": str(ROOT), "timeout": 600000})
    return f"{NAME}:{r1}；{DESKTOP_NAME}:{r2}"


# agent 名 → (是否已安装的判断目录, 注册函数)
MCP = {
    "Claude Code": (HOME / ".claude", claude_code),
    "opencode": (HOME / ".config" / "opencode", _edit_opencode),
    "Gemini CLI": (HOME / ".gemini", _edit_gemini),
    "Codex": (HOME / ".codex", lambda: edit_codex(HOME / ".codex" / "config.toml")),
}

SKILL_DIRS = {
    "Claude Code": HOME / ".claude" / "skills",
    "pi": HOME / ".pi" / "agent" / "skills",
    "opencode": HOME / ".config" / "opencode" / "skills",
    "Codex": HOME / ".codex" / "skills",
    "Gemini CLI": HOME / ".gemini" / "skills",
}


def install_skills():
    text = (ROOT / "skill" / NAME / "SKILL.md").read_text("utf-8")
    text = text.replace("{{AV_SH}}", (ROOT / "av").as_posix()).replace("{{AV_CMD}}", AV_CMD)
    for name, skills in SKILL_DIRS.items():
        if not skills.parent.exists():
            print(f"  skill  {name}: 未安装该 agent，跳过")
            continue
        dst = skills / NAME
        if REMOVE:
            if dst.exists() and not DRY:
                shutil.rmtree(dst)
            print(f"  skill  {name}: {'将' if DRY else '已'}删除 {dst}" if dst.exists() or DRY else f"  skill  {name}: 未安装，跳过")
        else:
            if not DRY:
                dst.mkdir(parents=True, exist_ok=True)
                (dst / "SKILL.md").write_text(text, "utf-8")
            print(f"  skill  {name}: {'将' if DRY else '已'}写入 {dst}")


def install_mcp():
    for name, (home, fn) in MCP.items():
        if not home.exists():
            print(f"  MCP    {name}: 未安装该 agent，跳过")
            continue
        try:
            print(f"  MCP    {name}: {fn()}")
        except Exception as e:
            print(f"  MCP    {name}: 失败 {e!r}")


def main():
    print(("【预览】" if DRY else "") + ("卸载" if REMOVE else "安装") + " CangjieVoice")
    if not REMOVE and os.name != "nt":
        av = ROOT / "av"
        if DRY:
            print(f"  启动器 {av}: 将确保可执行权限")
        else:
            print(f"  启动器 {av}: " + ("已加可执行权限" if ensure_executable(av) else "可执行权限正常"))
    if "--skill-only" not in sys.argv:
        install_mcp()
    if "--mcp-only" not in sys.argv:
        install_skills()
    if not DRY and not REMOVE:
        print("完成。已打开的 agent 需要重启或重新加载 MCP 才能看到 agent-voice。")
        print("无需配置任何 API Key：agent-voice + agentvoice-desktop 由宿主 Agent 直接驱动；"
              "模型 Key 只用于可选增强（AI 实时承接 / 独立 av chat / 独立 desktop_run 规划），可在 av settings 里填。")


if __name__ == "__main__":
    main()
