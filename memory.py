"""CangjieVoice 的长期记忆：关于用户的事实（本机一个 JSON 文件）+ 翻以前的对话记录。

- 位置：和配置同一个目录下的 memory.json（Windows 是 %APPDATA%\\AgentVoice\\memory.json），不在项目里，不会被提交。
- 写入：用户说“记住……”立刻原话存下；聊天停下来后由模型从对话里挑值得长期记的（fast_chat 里的 Learner）。
- 绝不存密码、密钥、证件号、银行卡号这类东西。
- 每次改写前留一份 memory.json.bak，删错了能找回来。

只用标准库。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import List, Optional, Sequence

import settings_store
from history import env_dir, load_day, day_of

MAX_FACTS = 80
MAX_FACT_CHARS = 120

SECRET = re.compile(
    r"密码|口令|验证码|身份证|护照|银行卡|信用卡|cvv|密钥|私钥|助记词|password|passwd|secret|api\s*key|access\s*token|"
    r"\bsk-\w{6,}|\bhf_\w{6,}|\bgh[pousr]_\w{6,}|\bAKIA\w{8,}|(?:\d[ -]?){11,}", re.I)

_KEEP = re.compile(r"^(?:你|请|帮我|麻烦)?(?:给我|帮我)?(?:要)?(?:记住|记一下|记下来?|记得|别忘了?|不要忘了?)(?:一下|了|啊|哦|这个)?[，,：:\s]*(?P<what>.{3,})$")
_KEEP_TAIL = re.compile(r"^(?P<what>.{4,}?)[，,。\s]*(?:你|帮我|请)?(?:记住|记一下|记下来)(?:了|啊|哦|吧|这个|这一点)?$")
_ASK = re.compile(r"[吗么嘛呢？?]|什么|多少|几[个点]|谁|哪")
_FORGET = re.compile(r"(?:忘掉|忘了|忘记|删掉|删除|去掉|不要记|别记)(?P<what>.*)")
_FORGET_ABOUT = re.compile(r"记忆|记住的|记的|你记|关于我|这件事|这个事|我说的|我刚才说|别记|不要记|忘掉")
_WIPE = re.compile(r"^(?:你|请|帮我|把)*(?:清空|清除|忘掉|删掉|删除)(?:你)?(?:所有|全部)?(?:的)?(?:记忆|你记住的(?:东西|所有东西|全部)|关于我的(?:一切|所有记忆|记忆))(?:都?(?:清空|清除|删掉|忘掉))?$")
_BACK = re.compile(r"上次|上回|之前|以前|昨天|前天|大前天|前几天|那天|上周|早上|刚才|聊过|说过|提过|讲过|还记得|记不记得|我们.{0,4}聊")


def _bare(text: str) -> str:
    return re.sub(r"^[\s，,。]+|[\s。.!！~～]+$", "", str(text or ""))


def wants_keep(text: str) -> str:
    """“记住我每周三不排课” → “我每周三不排课”；问句（“你记得我说过什么吗”）不算。"""
    s = _bare(text)
    m = _KEEP.match(s) or _KEEP_TAIL.match(s)
    if not m or _ASK.search(s) or _BACK.search(s):
        return ""
    return m.group("what").strip(" ，,。")[:MAX_FACT_CHARS]


def wants_forget(text: str) -> str:
    """“忘掉我说的那个网站的事” → 要忘掉的内容；普通的“删掉这个文件”不算。"""
    s = _bare(text)
    m = _FORGET.search(s)
    if not m or not _FORGET_ABOUT.search(s) or _ASK.search(s) or re.search(r"别忘|不要忘|没忘", s):
        return ""
    return m.group("what").strip(" ，,。") or s


def wants_wipe(text: str) -> bool:
    return bool(_WIPE.match(_bare(text)))


def looks_back(text: str) -> bool:
    return bool(_BACK.search(text or ""))


def default_path() -> Path:
    p = (os.environ.get("AV_MEMORY_PATH") or "").strip()
    return Path(p).expanduser() if p else settings_store.default_config_path().with_name("memory.json")


class Memory:
    def __init__(self, path: Optional[os.PathLike] = None):
        self.path = Path(path) if path else default_path()
        self._lock = threading.RLock()
        self.facts: List[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            rows = data.get("facts") if isinstance(data, dict) else None
            self.facts = [{"id": int(f["id"]), "text": str(f["text"]), "at": float(f.get("at") or 0)}
                          for f in rows or [] if isinstance(f, dict) and f.get("text") and str(f.get("id", "")).isdigit()]
        except (OSError, ValueError, TypeError, KeyError):
            self.facts = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.with_name(self.path.name + ".bak").write_bytes(self.path.read_bytes())
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "facts": self.facts}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, texts: Sequence[str]) -> List[str]:
        """存下新的事实，返回真正存进去的；重复的和敏感的不存。"""
        done = []
        with self._lock:
            have = {_key(f["text"]) for f in self.facts}
            for t in texts:
                t = re.sub(r"\s+", " ", str(t or "")).strip()[:MAX_FACT_CHARS]
                if len(t) < 3 or SECRET.search(t) or _key(t) in have:
                    continue
                self.facts.append({"id": max([f["id"] for f in self.facts], default=0) + 1, "text": t, "at": round(time.time())})
                have.add(_key(t))
                done.append(t)
            if done:
                self.facts = self.facts[-MAX_FACTS:]
                self._save()
        return done

    def remove(self, ids: Sequence[int]) -> List[str]:
        with self._lock:
            want = {int(i) for i in ids if str(i).strip().isdigit()}
            gone = [f["text"] for f in self.facts if f["id"] in want]
            if gone:
                self.facts = [f for f in self.facts if f["id"] not in want]
                self._save()
        return gone

    def wipe(self) -> int:
        with self._lock:
            n = len(self.facts)
            if n:
                self.facts = []
                self._save()
        return n

    def lines(self, ids: bool = False) -> str:
        with self._lock:
            return "\n".join((f"{f['id']}. " if ids else "- ") + f["text"]
                             + ("" if ids else f"（{time.strftime('%m-%d', time.localtime(f['at']))}）" if f["at"] else "")
                             for f in self.facts)


def _key(t: str) -> str:
    return re.sub(r"[\W_]+", "", t).lower()


# ---------------------------------------------------------------- 翻以前的对话

def _grams(s: str) -> set:
    out = set(re.findall(r"[a-z0-9]{2,}", s.lower()))
    for run in re.findall(r"[\u4e00-\u9fff]+", re.sub(r"[的了吗呢啊吧我你他她它是在有和就都也还个这那]", " ", _BACK.sub(" ", s))):
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def recent_turns(directory=None, days: int = 1, now: Optional[float] = None) -> List[dict]:
    """最近几天的 [{ts, user, reply}]，从旧到新。"""
    d, now = Path(directory or env_dir()), time.time() if now is None else now
    turns: List[dict] = []
    for back in range(days - 1, -1, -1):
        for it in load_day(d, day_of(now - back * 86400)):
            if it["role"] == "user":
                turns.append({"ts": float(it.get("ts") or 0), "user": it["text"], "reply": ""})
            elif turns and not turns[-1]["reply"] and float(it.get("ts") or 0) - turns[-1]["ts"] < 90:
                turns[-1]["reply"] = it["text"]
    return turns


def recall(text: str, directory=None, days: int = 30, limit: int = 6, now: Optional[float] = None) -> str:
    """用户提到以前聊过的事：按字面相关度找出那几轮对话。“昨天”“前天”先按日子筛。"""
    now = time.time() if now is None else now
    turns = [t for t in recent_turns(directory, days, now) if len(t["user"]) >= 4]
    for word, back in (("大前天", 3), ("前天", 2), ("昨天", 1)):
        if word in text:
            turns = [t for t in turns if day_of(t["ts"]) == day_of(now - back * 86400)]
            break
    want = _grams(text)
    score = lambda t: len(want & _grams(t["user"] + " " + t["reply"]))
    hits = sorted((t for t in turns if want and score(t)), key=lambda t: (-score(t), -t["ts"]))[:limit]
    if not hits:
        # 没说具体是什么（“昨天我们聊了啥”）：给有内容的那几轮
        hits = sorted(turns, key=lambda t: (-min(len(t["user"]) + len(t["reply"]), 120), -t["ts"]))[:limit]
    hits.sort(key=lambda t: t["ts"])
    return "\n".join(f"[{time.strftime('%m-%d %H:%M', time.localtime(t['ts']))}] 用户：{t['user'][:160]}"
                     + (f"\n  你：{t['reply'][:240]}" if t["reply"] else "") for t in hits)
