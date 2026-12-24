"""电脑上装着的 agent：怎么找到、怎么开、怎么管住、怎么听懂它在干什么。大管家（steward.py）照着这张表派活。

能派活的要满足三条，缺一条就不列进来：不能运行命令；写不出给它的文件夹；不加载用户装的插件（免得它替人发消息）。
这三条靠它自己的开关保证，开关的写法都查过官方文档或源码。Claude Code 在真机上试过越界，拦得住；
Codex、Gemini CLI、千问还没有真机试过，所以另外多一道：看到它在运行命令，马上停掉。

加一个新的：照着写一个 Kind，再在 tests/test_agents.py 里放一段它真实打印的内容。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

ONLY_WINDOW = ("豆包", "ChatGPT", "Kimi", "Cursor", "Trae", "元宝")      # 只有窗口、没有命令入口（或管不住）的：能打开，派不了后台的活


@dataclass
class Need:
    """这一次怎么开：在哪个文件夹、给它的规矩、接着哪一次、能不能上网、是不是只看不改。"""
    folder: str
    tell: str
    session: str = ""
    web: bool = True
    look: bool = False


@dataclass
class Call:
    args: List[str]
    tells: bool = False                          # 规矩已经放进参数里了；False 就跟活写在一起
    env: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Kind:
    id: str
    name: str
    heard: str                                   # 语音里怎么叫它
    good: str                                    # 拿手什么（分活时给模型看）
    call: Callable[[List[str], Need], Call]
    read: Callable[[object, str], bool]          # 听它打印的一行，记到那件活上；返回 True 是它越界了
    commands: tuple                              # 命令叫什么
    package: tuple = ()                          # npm 包里真正的程序：Windows 上不经过 .cmd
    codes: bool = True
    site: bool = False                           # 也有网页版 / 窗口：没装命令的时候照老办法打开它
    reads: bool = True                           # 能自己看文件夹里的文件；不能的，只派新的活


# ---------------------------------------------------------------- 找

def places() -> List[str]:
    """从桌面图标启动的程序拿不到终端里的 PATH，这几个常见的地方自己找。"""
    home = Path.home()
    if os.name == "nt":
        out = [home / ".local" / "bin", Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "npm",
               Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local") / "pnpm", home / ".bun" / "bin"]
    else:
        out = [home / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), home / ".npm-global" / "bin", home / ".bun" / "bin",
               home / ".volta" / "bin", home / "Library" / "pnpm", home / ".local" / "share" / "pnpm", Path("/home/linuxbrew/.linuxbrew/bin")]
        out += sorted((home / ".nvm" / "versions" / "node").glob("*/bin"), reverse=True)[:3]
    return [str(p) for p in out if p.is_dir()]


def path_env() -> str:
    """给它的 PATH：不少 agent 是用 node 跑的，得找得到 node。"""
    have = [p for p in (os.environ.get("PATH") or "").split(os.pathsep) if p]
    return os.pathsep.join(have + [p for p in places() if p not in have])


def locate(kind: Kind) -> List[str]:
    """怎么启动它；没装返回空。"""
    path = path_env()
    for name in kind.commands:
        got = shutil.which(name, path=path)
        if not got:
            continue
        if os.name == "nt" and got.lower().endswith((".cmd", ".bat", ".ps1")):      # 批处理会再过一层命令行，参数里的字会被它解释
            js, node = Path(got).parent.joinpath("node_modules", *kind.package), shutil.which("node", path=path)
            if not kind.package or not js.is_file():
                continue
            if js.suffix == ".exe":
                return [str(js)]
            if not node:
                continue
            return [node, str(js)]
        return [got]
    return []


_seen: tuple = (-1e9, {})


def installed() -> Dict[str, List[str]]:
    """装着的、能派活的：{id: 启动命令}。半分钟内不重复找。"""
    global _seen
    if time.monotonic() - _seen[0] > 30:
        _seen = (time.monotonic(), {k.id: exe for k in KINDS for exe in [locate(k)] if exe and not (k.id == "gemini" and _managed())})
    return dict(_seen[1])


# ---------------------------------------------------------------- 听

def _load(line: str) -> dict:
    try:
        d = json.loads(line)
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _loose(t, line: str) -> None:
    """不是 JSON 的一行：多半是启动时的报错，先记着，没有结果时用来说原因。"""
    if not t.error and re.search(r"error|invalid|log ?in|auth|quota|limit|unknown (?:option|argument)", line, re.I):
        t.hint = line.strip()[:200]


def _wrote(t, path: str) -> None:
    """记下它写了哪个文件，用相对路径；文件夹外面的不算。"""
    if not path:
        return
    base = os.path.realpath(str(t.folder))
    full = os.path.realpath(os.path.join(base, path))
    if full.startswith(base + os.sep):
        name = os.path.relpath(full, base)
        if name not in t.files:
            t.files.append(name)
        t.doing = f"在写 {os.path.basename(name)}"


def _used(t, tool: str, given: dict) -> None:
    """它用了一个工具：换成人话。"""
    low, path = tool.lower(), str(given.get("file_path") or given.get("path") or "")
    if re.search(r"web_?search", low):
        q = str(given.get("query") or "").strip()
        t.doing = f"在查“{q[:16]}”" if q else "在上网查"
    elif re.search(r"web_?fetch", low):
        m = re.match(r"https?://([^/:?#\s\[]+)", str(given.get("url") or ""), re.I)
        host = m.group(1) if m else ""
        t.doing = f"在看 {host.removeprefix('www.')} 的网页" if host else "在看网页"
    elif low in ("write", "edit", "write_file", "replace", "notebook_edit"):
        _wrote(t, path)
    elif path:
        t.doing = f"在看 {os.path.basename(path)}"
    elif low in ("glob", "grep", "grep_search", "list_directory", "read_many_files"):
        t.doing = "在翻文件"


_RUNS = re.compile(r"^(?:bash|powershell|shell|run_shell_command|monitor|exec_command)$", re.I)


def read_claude(t, line: str) -> bool:
    """Claude Code 和千问的输出是同一种格式。"""
    d = _load(line)
    if not d:
        _loose(t, line)
        return False
    t.session = str(d.get("session_id") or t.session)
    if d.get("type") == "assistant":
        for c in (d.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                name = str(c.get("name") or "")
                if _RUNS.match(name):
                    return True
                _used(t, name, c.get("input") or {})
    elif d.get("type") == "result":
        if d.get("is_error") or d.get("subtype") not in (None, "success"):
            t.error = str(d.get("result") or d.get("error") or d.get("subtype") or "error")[:300]
        else:
            t.said = str(d.get("result") or "")
    return False


def read_codex(t, line: str) -> bool:
    d = _load(line)
    if not d:
        _loose(t, line)
        return False
    what, item = d.get("type"), d.get("item") or {}
    if what == "thread.started":
        t.session = str(d.get("thread_id") or t.session)
    elif what in ("item.started", "item.updated", "item.completed"):
        kind = item.get("type")
        if kind == "command_execution":
            return True
        if kind == "agent_message" and what == "item.completed":
            t.said = str(item.get("text") or "")          # 最后一条才是结果，前面的会被盖掉
        elif kind == "file_change" and item.get("status") != "failed":
            for c in item.get("changes") or []:
                if c.get("kind") != "delete":
                    _wrote(t, str(c.get("path") or ""))
        elif kind == "web_search":
            _used(t, "web_search", item)
    elif what == "turn.failed":
        t.error = str((d.get("error") or {}).get("message") or "error")[:300]
    elif what == "error":
        t.hint = str(d.get("message") or "")[:200]        # 断线重连也会报一条，不一定真失败了
    return False


def read_gemini(t, line: str) -> bool:
    d = _load(line)
    if not d:
        _loose(t, line)
        return False
    what = d.get("type")
    if what == "init":
        t.session = str(d.get("session_id") or t.session)
    elif what == "message" and d.get("role") == "assistant":
        t.said = (t.said if d.get("delta") else "") + str(d.get("content") or "")
    elif what == "tool_use":
        name = str(d.get("tool_name") or "")
        if _RUNS.match(name):
            return True
        t.said = ""                                       # 动手之前说的是过程，最后那段才是结果
        _used(t, name, d.get("parameters") or {})
    elif what == "error":
        t.hint = str(d.get("message") or "")[:200]
    elif what == "result" and d.get("status") not in (None, "success"):
        t.error = str((d.get("error") or {}).get("message") or t.hint or "error")[:300]
    return False


# ---------------------------------------------------------------- 开

def call_claude(exe: List[str], n: Need) -> Call:
    """--restricted：没有命令工具，文件工具出不了文件夹，不读用户的设置；--strict-mcp-config：不带 MCP。"""
    tools = "Read,Glob,Grep" + ("" if n.look else ",Edit,Write") + (",WebSearch,WebFetch" if n.web else "")
    args = [*exe, "-p", "--output-format", "stream-json", "--verbose", "--restricted", "--strict-mcp-config",
            "--permission-mode", "acceptEdits", "--tools", tools, "--append-system-prompt", n.tell]
    if n.web:
        args += ["--allowedTools", "WebSearch,WebFetch"]
    return Call(args + (["--resume", n.session] if n.session else []), tells=True)


def call_codex(exe: List[str], n: Need) -> Call:
    """关掉命令工具，再套上系统级沙箱（只能写这个文件夹、连不出网）；--ignore-user-config：不带用户的 MCP。"""
    args = [*exe, "exec", "--json", "--ignore-user-config", "--skip-git-repo-check", "--sandbox", "read-only" if n.look else "workspace-write"]
    for c in ('approval_policy="never"', f'web_search="{"live" if n.web else "disabled"}"', "features.shell_tool=false", "features.unified_exec=false",
              "features.apps=false", "sandbox_workspace_write.network_access=false", "sandbox_workspace_write.exclude_slash_tmp=true",
              "sandbox_workspace_write.exclude_tmpdir_env_var=true"):
        args += ["-c", c]
    return Call(args + (["resume", n.session] if n.session else []) + ["-"])


def _managed() -> bool:
    """公司统一管着的 Gemini 不听我们的规矩文件，那就不派它。"""
    at = {"darwin": "/Library/Application Support/GeminiCli/policies", "win32": r"C:\ProgramData\gemini-cli\policies"}.get(sys.platform, "/etc/gemini-cli/policies")
    return os.path.isdir(at)


def _policy(n: Need) -> str:
    """Gemini 的规矩文件：先全不许，再把要用的几个放行。"""
    from settings_store import default_config_path
    ok = ["read_file", "read_many_files", "list_directory", "glob", "grep_search", "write_todos"]
    ok += ([] if n.look else ["write_file", "replace"]) + (["google_web_search", "web_fetch"] if n.web else [])
    p = default_config_path().parent / f"gemini-{'look' if n.look else 'write'}-{'web' if n.web else 'local'}.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 1\n\n'
                 f'[[rule]]\ntoolName = {json.dumps(ok)}\ndecision = "allow"\npriority = 900\n', "utf-8")
    return str(p)


def call_gemini(exe: List[str], n: Need) -> Call:
    return Call([*exe, "-o", "stream-json", "--approval-mode", "auto_edit", "--admin-policy", _policy(n)] + (["-r", n.session] if n.session else []))


def call_qwen(exe: List[str], n: Need) -> Call:
    """--safe-mode：不带 MCP、插件和技能；--core-tools 之外的内置工具都没有，再把能运行命令、再派别人的点名去掉。"""
    tools = ["read_file", "glob", "grep_search"] + ([] if n.look else ["edit", "write_file"]) + (["web_fetch"] if n.web else [])
    args = [*exe, "--output-format", "stream-json", "--safe-mode", "--approval-mode", "auto-edit", "--core-tools", ",".join(tools),
            "--exclude-tools", "run_shell_command,agent,task,skill,monitor,send_message"]
    if n.web:
        args += ["--allowed-tools", "web_fetch"]
    return Call(args + (["--resume", n.session] if n.session else []))


KINDS = (
    Kind("claude", "Claude", r"claude(?:\s*code)?|cloud\s*code|克劳德|克洛德", "查资料、写文章、写代码都行，最稳", call_claude, read_claude,
         ("claude.exe", "claude") if os.name == "nt" else ("claude",), ("@anthropic-ai", "claude-code", "bin", "claude.exe")),
    Kind("codex", "Codex", r"code?x|co\s*dex|扣得克斯|科德克斯|寇德克斯", "写代码、查资料；看不了文件夹里已有的文件，要用到的内容得写给它", call_codex, read_codex,
         ("codex",), ("@openai", "codex", "bin", "codex.js"), reads=False),
    Kind("gemini", "Gemini", r"gemini|杰米尼|杰米奈", "用谷歌搜资料、读长文", call_gemini, read_gemini,
         ("gemini",), ("@google", "gemini-cli", "bundle", "gemini.js"), codes=False, site=True, reads=False),
    Kind("qwen", "千问", r"qwen(?:\s*code)?|(?:通义)?千问", "中文写作、写代码；只能看给了网址的网页，不会自己搜", call_qwen, read_claude,
         ("qwen",), ("@qwen-code", "qwen-code", "cli.js"), site=True),
)
BY_ID = {k.id: k for k in KINDS}
