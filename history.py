"""CangjieVoice 对话记录：内存环形缓存 + 按天落盘（JSONL 结构化 + Markdown 可读）。

只用标准库，兼容 Python 3.8+（av.py 也会 import 它来离线读记录）。

  history/2026-12-20.jsonl   每行一条：{"id","ts","date","time","role","agent","text","session_id","interrupted","asr_ms"}
  history/2026-12-20.md      按会话分节的人类可读记录

role 只有两种："user"（用户说的话，agent 字段是听这句话的 agent）和 "agent"（agent 的回复原文）。
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path

import where
from desktop import hush

DEFAULT_DIR = where.HISTORY
MAX_ITEMS = 300  # 内存里最多留几条
RESUME_GAP = 30 * 60  # 重启时，当天最后一条记录在这么多秒内就接着原会话


def day_of(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def clock_of(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def new_session_id(ts: float | None = None) -> str:
    ts = time.time() if ts is None else ts
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(ts)) + "-" + secrets.token_hex(2)


def load_day(directory, day: str | None = None) -> list:
    """读某天（默认今天）的 JSONL 记录；文件不存在或有坏行时跳过，不抛异常。"""
    path = Path(directory) / f"{day or day_of(time.time())}.jsonl"
    items = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    it = json.loads(line)
                except ValueError:
                    continue
                if isinstance(it, dict) and it.get("role") in ("user", "agent") and isinstance(it.get("text"), str):
                    items.append(it)
    except OSError:
        pass
    return items


def filter_items(items, limit: int | None = None, agent: str | None = None, session: str | None = None) -> list:
    out = [it for it in items
           if (not agent or it.get("agent") == agent) and (not session or it.get("session_id") == session)]
    if limit is not None:
        out = out[-limit:] if limit > 0 else []
    return out


def _md_line(it: dict) -> str:
    who = "你" if it.get("role") == "user" else (it.get("agent") or "agent")
    mark = " [打断]" if it.get("interrupted") else ""
    if it.get("source") == "text":
        mark += " [文字]"
    text = str(it.get("text", "")).strip().replace("\r\n", "\n").replace("\n", "\n  ")
    return f"- **{it.get('time') or clock_of(it.get('ts', 0))} {who}**{mark}：{text}"


def _md_session_header(session_id: str, ts: float) -> str:
    return f"## 会话 {session_id}（{day_of(ts)} {clock_of(ts)} 开始）"


def to_markdown(items, title: str | None = None) -> str:
    """把记录排成 Markdown：按会话分节，标出说话人、时间和打断。"""
    lines = []
    if title:
        lines += [f"# {title}", ""]
    if not items:
        lines.append("（暂无对话记录）")
        return "\n".join(lines) + "\n"
    cur = None
    for it in items:
        sid = it.get("session_id") or "-"
        if sid != cur:
            if cur is not None:
                lines.append("")
            lines += [_md_session_header(sid, it.get("ts", 0)), ""]
            cur = sid
        lines.append(_md_line(it))
    return "\n".join(lines) + "\n"


class HistoryStore:
    """线程安全的对话记录。persist=False 时只在内存里保留（--no-history）。"""

    def __init__(self, directory=None, persist: bool = True, max_items: int = MAX_ITEMS, on_change=None):
        self.dir = Path(os.path.abspath(directory or env_dir()))  # 绝对路径：agent 拿到的 .md 路径在任何工作目录下都能打开
        self.persist = persist
        self.items: deque = deque(maxlen=max_items)
        self.lock = threading.Lock()
        self.on_change = on_change  # 回调 (kind, payload)：kind = "add" | "reset"
        self.seq = 0
        self._hush = hush.Notes()      # 密码、验证码、卡号这些不留底：文件里、内存里都是抹过的
        self._md_sections: set = set()  # 已在 Markdown 文件里写过标题的 (日期, 会话)
        self.session_id = ""
        if persist:
            self._load()
        if not self.session_id:
            self.session_id = new_session_id()

    # ---------- 读写文件 ----------
    def _load(self):
        today = load_day(self.dir)
        for it in today:
            self._md_sections.add((it.get("date") or day_of(it.get("ts", 0)), it.get("session_id")))
            self.seq = max(self.seq, int(it.get("id") or 0))
        self.items.extend(today)
        if today and time.time() - float(today[-1].get("ts", 0)) < RESUME_GAP and today[-1].get("session_id"):
            self.session_id = today[-1]["session_id"]

    def file_path(self, ext: str, day: str | None = None) -> str | None:
        if not self.persist:
            return None
        return str(self.dir / f"{day or day_of(time.time())}.{ext}")

    def _write(self, it: dict):
        private_dir(self.dir)
        day = it["date"]
        with open(self.dir / f"{day}.jsonl", "a", encoding="utf-8", newline="\n", opener=only_mine) as f:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
        md = self.dir / f"{day}.md"
        parts = []
        if not md.exists() or md.stat().st_size == 0:
            parts.append(f"# CangjieVoice 对话记录 {day}\n")
        key = (day, it["session_id"])
        if key not in self._md_sections:
            parts.append("\n" + _md_session_header(it["session_id"], it["ts"]) + "\n\n")
            self._md_sections.add(key)
        parts.append(_md_line(it) + "\n")
        with open(md, "a", encoding="utf-8", newline="\n", opener=only_mine) as f:
            f.write("".join(parts))

    # ---------- 对外接口 ----------
    def add(self, role: str, text: str, agent: str = "", interrupted: bool = False,
            asr_ms: int | None = None, ts: float | None = None, source: str = "voice") -> dict | None:
        text = (text or "").strip()
        if role not in ("user", "agent") or not text:
            return None
        ts = time.time() if ts is None else float(ts)
        with self.lock:
            text = self._hush.clean(text, role == "user")
            self.seq += 1
            it = {"id": self.seq, "ts": round(ts, 3), "date": day_of(ts), "time": clock_of(ts), "role": role,
                  "agent": agent or "agent", "text": text, "session_id": self.session_id,
                  "interrupted": bool(interrupted), "asr_ms": asr_ms}
            if source and source != "voice":
                it["source"] = source
            self.items.append(it)
            if self.persist:
                try:
                    self._write(it)
                except OSError as e:  # 磁盘写不进去不能影响语音对话
                    print(f"[history] 写入失败：{e!r}", flush=True)
        self._notify("add", dict(it))
        return dict(it)

    def query(self, limit: int | None = None, agent: str | None = None, session: str | None = None) -> list:
        if session == "current":
            session = self.session_id
        with self.lock:
            items = list(self.items)
        return [dict(it) for it in filter_items(items, limit, agent, session)]

    def new_session(self) -> str:
        with self.lock:
            self.session_id = new_session_id()
            sid = self.session_id
        self._notify("reset", None)
        return sid

    def clear_memory(self) -> int:
        """清空内存里的展示视图；已落盘的文件不动。返回清掉的条数。"""
        with self.lock:
            n = len(self.items)
            self.items.clear()
        self._notify("reset", None)
        return n

    def snapshot(self, limit: int | None = None, agent: str | None = None, session: str | None = None) -> dict:
        return {"session_id": self.session_id, "file_md": self.file_path("md"), "file_jsonl": self.file_path("jsonl"),
                "persist": self.persist, "items": self.query(limit, agent, session)}

    def markdown(self, limit: int | None = None, agent: str | None = None, session: str | None = None) -> str:
        return to_markdown(self.query(limit, agent, session), "CangjieVoice 对话记录")

    def _notify(self, kind: str, payload):
        if self.on_change:
            try:
                self.on_change(kind, payload)
            except Exception as e:  # 推送给悬浮窗失败不影响记录
                print(f"[history] 通知失败：{e!r}", flush=True)


def private_dir(d: Path) -> None:
    """记录文件夹只给他自己看（Windows 上它本来就在他自己的用户目录里）。别处现成的文件夹是他自己指的，权限不去动。"""
    made = not d.is_dir()
    d.mkdir(parents=True, exist_ok=True)
    if os.name == "posix" and (made or d == DEFAULT_DIR) and d.stat().st_mode & 0o077:
        d.chmod(0o700)


def only_mine(path, flags) -> int:
    """open(…, opener=only_mine)：新建的记录文件别的用户读不到；已经有的不改。"""
    return os.open(path, flags, 0o600)


def env_dir() -> Path:
    """记录目录：环境变量 AV_HISTORY_DIR，否则项目下的 history/。"""
    d = os.environ.get("AV_HISTORY_DIR")
    return Path(d) if d else DEFAULT_DIR
