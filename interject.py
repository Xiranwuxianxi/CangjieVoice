"""它正忙着办一件事，他又说了一句：这句跟手上的事是什么关系。

喊停、说做错了的，本机一听就知道，马上停。别的不一定要停——也许是补一句条件，也许是另外一件事：请模型认一下，
手上的照做不误。认不出、没回话，就当另外一件事排着：宁可晚一点做，也不能把手上的扔了，更不能把他的话弄丢。纯标准库。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import List, Optional, Tuple

WAIT_S = 2.5         # 最多等模型这么久
STOP, FIX, ADD, NEW = "停", "错", "补", "新"

SYSTEM = """用户正让电脑助手办一件事，办到一半他又说了一句（语音转的字，可能有错字）。判断新的这句跟手上的事是什么关系，只回一个字：
停  不要办了
错  说它办得不对，或者改主意了：换个目标、换个做法、反过来做。手上的得马上停下重来
补  给手上这件事添条件、补细节、补后半句。手上的不用停
新  另外一件事，跟手上的不冲突。手上的办完再办它

拿不准是“错”还是别的时：照手上的继续办下去，结果会不会不是他要的？会就是“错”。拿不准是“补”还是“新”，回“新”。
例子：
手上：写一封请假邮件。他说：理由写发烧 → 补
手上：写一封请假邮件。他说：顺便把音乐关了 → 新
手上：打开第二个视频。他说：我要看的是第三个 → 错
手上：把这个视频放出来。他说：把它暂停 → 错
手上：把代码写完。他说：要写到右边的框里去 → 错
手上：把代码写完。他说：用哈希表 → 补
手上：搜一下明天的天气。他说：打开微信 → 新
手上：整理桌面。他说：行了不用弄了 → 停"""

_CODE = {"停": STOP, "错": FIX, "补": ADD, "新": NEW}


@dataclass
class Aside:
    """忙的时候他说的一句。kind 空着是还没认出来；done：已经并进手上的事了，不用再办一遍。"""
    text: str
    kind: str = ""
    done: bool = False


@dataclass
class Asides:
    """这几句按先后记着。服务会把连着说的几句合成一句交过来，交来时再拆开：各是各的事，一件一件办。"""
    said: List[Aside] = field(default_factory=list)

    def add(self, text: str) -> Aside:
        self.said = [*self.said[-7:], Aside(text.strip())]
        return self.said[-1]

    def apart(self, text: str) -> List[Tuple[str, str]]:
        """交过来的这句 → [(该办的一句, 是哪种)]。并进手上那件事的不再办；没认出来的跟后面的连着，可能是一句话的两半。"""
        whole, hit = text.strip(), None
        for i in range(len(self.said)):
            for j in range(len(self.said), i, -1):
                if " ".join(a.text for a in self.said[i:j]) == whole:
                    hit = self.said[i:j]
                    break
            if hit:
                break
        if not hit:
            return [(whole, "")]
        self.said = [a for a in self.said if a not in hit]
        out: List[Tuple[str, str]] = []
        half = ""
        for a in hit:
            if a.kind and half:
                out.append((half, ""))
                half = ""
            if a.done:
                continue
            if a.kind:
                out.append((a.text, a.kind))
            else:
                half = f"{half} {a.text}".strip()
        return out + ([(half, "")] if half else [])


def prompt(doing: str, did: str, said: str) -> str:
    return f"手上：{doing[:120]}\n已经做了：{did[:120] or '刚开始'}\n他说：{said[:80]}"


_STOPS = re.compile(r"停|别(?:再)?(?:弄|做|搞|点|玩|考|动|管|继续)|不(?:用|要|必|想)?.{0,3}(?:弄|做|搞|玩|考|要|管)了|不用了|算了|够了|行了|好了|取消|到此为止|打住|罢了|\b(?:stop|cancel|enough|quit)\b", re.I)


def says_stop(said: str) -> bool:
    """长活里模型说这句是喊停，也得话里真有停的意思：旁边飘来一句“睡觉吧”“老说老师说”，不能就把活扔了。"""
    return bool(_STOPS.search(said or ""))


def echoed(said: str, lines: List[str]) -> bool:
    """这句是不是正听着的那个窗口里自己放出来的（会议里的人、页面上的旁白，从麦克风又进来一遍）。"""
    bare = lambda x: re.sub(r"[\W_]+", "", str(x or "")).lower()      # noqa: E731
    s, heard = bare(said), bare("".join(lines))
    if len(s) < 3 or not heard:
        return False
    same = sum(b.size for b in SequenceMatcher(None, heard, s, autojunk=False).get_matching_blocks() if b.size > 1 or len(s) < 5)
    return same >= 0.7 * len(s)


def read(answer: str) -> Optional[str]:
    m = re.match(r"\s*[“\"「]?(停|错|补|新)(?![一-鿿])", answer or "")
    return _CODE[m[1]] if m else None
