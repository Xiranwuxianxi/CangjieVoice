"""网页、软件里写代码的框：整份读出来，整份换掉，再读回来核对。

真实出过的错：让它把题写完，它往光标处一行行打，编辑器自己又补括号、又缩进，写乱了也不看，张口就说“代码已经写好了”。
所以写代码只走这一条路：全选、复制读出原来的，一次整块粘贴，再全选、复制读回来比。一样才算写进去了；不一样就撤销回原样。

按键和剪贴板由外面给（各系统的后端），这里不碰系统，用假编辑器就能测。
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable, Optional, Sequence, Tuple

CODE_DONE = "写进去了，核对过一遍，要不要点运行看看？"      # 只说核对到的：字都进去了。算法对不对要运行才知道
CODE_CHECKED = "写进去了，又查了一遍，要不要点运行看看？"      # 让模型对着题目自查过
CODE_AGAIN = "重新写了一份进去，又查了一遍，再运行看看？"
CHECKS = 2              # 写完最多自查几轮：免得来回改
CHECK = ("[写进去了，读回来一字不差，先别急着 done。现在对着题目自查一遍：题目给的例子、空的、只有一个、重复的、边界，逐个在心里走一遍；"
         "框里现在的完整代码和截图都给你了。有错就用 code 整份改，没错就 done]")
LATELY_S = 600.0        # 多久之内说“不对”，算在说刚写的代码
SHOW_MOST = 12000       # 给模型看的最多这么长

# ---------------------------------------------------------------- 他是不是要写代码

_DO = r"写|补|改|修|实现|完成|做(?:完|一?下|这|出来|了)|解(?:一?下|决|出|这|了)|填|优化|重构|加上?|删|换成|生成|敲|弄"
_CODE = r"代码|函数|算法|编程|程序|脚本|(?<![问标话])题|力扣|leetcode|\bbug\b|编译|报错|注释|\bsql\b|python|java|c\+\+|\bgo\b|rust|typescript"
_STRONG = re.compile(rf"(?:{_DO}).*(?:{_CODE})|(?:{_CODE}).*(?:{_DO})", re.I)
_WEAK = re.compile(_DO)
_NOT_CODE = re.compile(r"清单|文章|作文|邮件|日记|总结|文案|消息|回复|评论|弹幕|微信|标题|简历|项目|工程|仓库|做.{0,4}(?:网站|网页|小程序|软件|应用|游戏)|(?:别|不要|不用|先别)(?:再|乱|动)?(?:写|改|补|动)")
_ASKS = re.compile(r"怎么|为什么|为啥|什么意思|解释|讲讲?|是什么|[吗么][？?。]?$")
_ASKED_TO = re.compile(r"帮我|给我|改一?[下改]|[写补填](?:进|到|完|上|出来|一)")
_WRONG = re.compile(r"不对|错|没有?(?:写|进|成|过|改|弄|放|补|看)|没有|重复|两遍|乱|少了|多了|报错|不行|不是|里面|里头|位置|地方|通不过|编译|重[写来]|再[写来]")
_YES = re.compile(r"(?:对|是的?|好的?|可以|行|嗯|换吧?|换掉|确定|没问题|覆盖)[啊呀吧的，,。.!！\s]*(?:换掉?|覆盖|写)?[吧啊。.!！\s]*")
_WIPE = re.compile(r"换掉|覆盖|清空|重写|重新写|从头|都不要")


def wants(said: str) -> int:
    """他这句是不是要写、补、改代码：2 = 明说了代码、题目；1 = 只说“写完它”，得眼前真有代码框才算；0 = 不是。"""
    s = str(said or "")
    if _NOT_CODE.search(s) or _ASKS.search(s) and not _ASKED_TO.search(s):
        return 0
    return 2 if _STRONG.search(s) else 1 if _WEAK.search(s) else 0


def complains(said: str) -> bool:
    """刚写完代码，他说“不对”“写错地方了”“代码写到里面去”。长句子要提到代码才算，免得“点开里面那张图”也算上。"""
    s = str(said or "")
    return bool(_WRONG.search(s)) and (len(s) <= 14 or re.search(_CODE, s, re.I) is not None)


def lets_go(said: str, dialogue: Sequence[Tuple[str, str]] = ()) -> bool:
    """他点过头：框里原来的可以不要。说了“重写、换掉”，或者刚问过他要不要换、他说好。"""
    asked = dialogue[-1][1] if dialogue else ""
    return bool(_WIPE.search(said or "") or _YES.fullmatch((said or "").strip()) and re.search(r"换掉|覆盖|不要了|整份换", asked or ""))


# ---------------------------------------------------------------- 眼前有没有代码框

IDE = re.compile(r"visual studio|^code(?:\.exe)?$|code - insiders|vscodium|^cursor|windsurf|^trae|idea|pycharm|webstorm|clion|goland|^rider|phpstorm|rubymine|android ?studio|^studio64|devenv|xcode|"
                 r"sublime|^zed|eclipse|hbuilder|notepad\+\+|spyder|rstudio", re.I)
SITE = re.compile(r"力扣|leetcode|牛客|洛谷|luogu|codeforces|atcoder|acwing|hackerrank|lintcode|codewars|codepen|jsfiddle|codesandbox|stackblitz|replit|playground|jupyter|colab|在线(?:编程|运行|编译)|代码编辑", re.I)
# 控件的类名、无障碍名字：Monaco（力扣、VS Code）、CodeMirror、Ace
EDITOR = re.compile(r"monaco|inputarea|native-edit-context|ime-text-area|\bcm-(?:content|editor)\b|codemirror|ace_(?:text-input|editor)", re.I)
NAMED = re.compile(r"^(?:editor content|编辑器内容|code editor|代码编辑)", re.I)
TERMINAL = re.compile(r"xterm|^\s*(?:terminal|终端)\s+\d", re.I)


# ---------------------------------------------------------------- 读出来的是什么

_LINE = re.compile(r"[{};]\s*$|^\s*(?://|/\*|\*|#|--|<!--|</?\w+|@\w|'''|\"\"\")|[\w\])\"']\s*(?:[-+*/%&|^<>=!]?=|=>|->|::|:=)\s*\S|\w\(.*\)|:\s*$|"
                   r"^\s*(?:return|def|class|import|from|if|else|elif|for|while|try|except|public|private|static|func|fn|let|const|var|int|void|using|package|select|insert|update|end|begin|pass|break|continue)\b", re.I)


def _lines(text: str) -> list:
    return [x for x in (text or "").splitlines() if x.strip()]


def is_code(text: str) -> bool:
    """一半以上的行看着像代码。整个网页全选出来的，题目、按钮、评论占大多数，不算。"""
    rows = _lines(text)
    return bool(rows) and 2 * sum(bool(_LINE.search(x)) for x in rows) >= len(rows)


def is_page(text: str, title: str) -> bool:
    """光标没进代码框时，全选选中的是整个网页：标题那几个字也在里面，或者大半不像代码。"""
    name = re.sub(r"^[\d.\s]+", "", re.split(r"\s+[-–—|]\s+|[_|]", title or "")[0]).strip()
    head = [x for x in _lines(text) if not re.match(r"\s*(?://|/?\*|#)", x)]
    return bool(_lines(text)) and (not is_code(text) or len(name) >= 3 and any(name in x for x in head))


def is_data(text: str) -> bool:
    """测试用例的框：每行都是数字、数组、字符串。"""
    def one(x: str) -> bool:
        try:
            json.loads(x)
            return True
        except ValueError:
            return False
    rows = _lines(text)
    return bool(rows) and all(map(one, rows))


def same(a: str, b: str) -> bool:
    """行尾的空白、换行的写法、末尾的空行不算差别；缩进要一样，Python 靠它。"""
    def flat(s: str) -> list:
        return [x.rstrip() for x in (s or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").rstrip().split("\n")]
    return flat(a) == flat(b)


_BY_INDENT = re.compile(r"^\s*(?:async\s+)?(?:def|class|if|elif|else|for|while|try|except|with)\b[^{]*:\s*(?:#.*)?$", re.M)


def landed(new: str, now: str) -> bool:
    """写进去的算不算数。靠大括号的语言，有的编辑器贴完会自己排版，多几个空格不算写错；Python 靠缩进，一格都不能差。"""
    if same(new, now):
        return True
    return "{" in new and not _BY_INDENT.search(new) and re.sub(r"\s", "", new) == re.sub(r"\s", "", now or "")


_NAMES = re.compile(r"\b(?:def|function|func|fn|fun|interface|struct|enum|trait)\s+\**(\w+)|\b(\w+)\s*(?:=|:)\s*(?:async\s*)?(?:function\b|\([^()]*\)\s*=>)|\b(\w+)\s*\([^;{}()]*\)\s*(?:const|override|noexcept|throws\s+\w+)?\s*(?::[^{};=]+|->[^{};]+)?\{")
_COMMON = frozenset("if for while switch catch function return main solution init new else do try with foreach lock using synchronized".split())


def names(text: str) -> set:
    """这份代码里定义了哪些函数。大小写、下划线不管：换个语言写，twoSum 会变成 two_sum。"""
    bare = re.sub(r"/\*.*?\*/|//[^\n]*|(?m:^\s*#[^\n]*)", "", text or "", flags=re.S)
    return {n for m in _NAMES.finditer(bare) for n in [next(g for g in m.groups() if g).replace("_", "").lower()] if n and n not in _COMMON}


def loses(old: str, new: str) -> str:
    """换掉以后会不会丢了他原来写的 → 原因；不会就是空串。"""
    was, now = _lines(old), _lines(new)
    if len(was) <= 2:
        return ""
    a, b = names(old), names(new)
    if a and not a & b:
        return f"框里原来写的是 {'、'.join(sorted(a)[:3])}，你给的这份里没有它"
    kept = {x.strip() for x in now}
    if not a and len(was) > 8 and sum(x.strip() in kept for x in was) < 0.3 * len(was):
        return f"框里原来有 {len(was)} 行别的代码，跟你给的几乎没关系"
    if len(was) >= 40 and 2 * len(now) < len(was):
        return f"框里原来有 {len(was)} 行，你只给了 {len(now)} 行，剩下的会丢"
    return ""


# ---------------------------------------------------------------- 动手

class CodeBox:
    """光标已经在框里了：读、整份换。press(键…) 按一下；clip 是借来的剪贴板；peek 能不动选区就读到完整内容（读不到返回 None）。"""

    def __init__(self, press: Callable[..., bool], clip, mod: str, peek: Optional[Callable[[], Optional[str]]] = None, wait: Callable[[float], None] = time.sleep):
        self.press, self.clip, self.mod, self.peek, self.wait = press, clip, mod, peek, wait
        self.unread = False      # 上一次什么也没复制出来：可能是空的，也可能是这里不让复制

    def read(self) -> str:
        got = self.peek() if self.peek is not None else None
        for most in (0.8, 1.5) if got is None else ():
            self.clip.mark()
            if not (self.press(self.mod, "a") and self.press(self.mod, "c")):
                raise OSError("按键没发出去")
            got = self.clip.got(most)
            if got is not None:
                break
        self.unread = got is None
        return (got or "").replace("\r\n", "\n")

    def free(self) -> None:
        """别留着一大片选中的：下一个键会把它整个盖掉。"""
        self.press("left")

    def write(self, text: str, old: str) -> Tuple[bool, str]:
        """→ (写成了没有, 框里现在是什么)。没写成的话，框里尽量是原来的样子。"""
        now = old
        for clear in (False, True):      # 第二遍先删空再贴：有的编辑器会拿原来的缩进去改贴进来的
            self.press(self.mod, "a")
            if clear:
                self.press("backspace")
            self._paste(text)
            now = self.read()
            if not same(now, text):      # 大一点的网页慢半拍
                self.wait(0.4)
                now = self.read()
            if self.unread:      # 刚贴了东西却什么也复制不出来：核对不了，放回去，别当成写好了，也别说还是原样
                self.press(self.mod, "a") and self._paste(old) if old else self.press(self.mod, "z")
                raise OSError("这个框里的内容复制不出来，没法核对")
            if same(now, text) or clear and landed(text, now):      # 先争取一字不差；两遍都只差它自己排的版，就算写成了
                return True, now
            now = self._back(old, now)
        return False, now

    def _paste(self, text: str) -> None:
        self.clip.put(text)
        self.press(self.mod, "v")
        self.wait(0.2)

    def _back(self, old: str, now: str) -> str:
        for _ in range(4):
            if same(now, old):      # 本来就没变的一下都不撤：Mac 的 Safari 里 cmd+z 会把关掉的网页又开出来
                return now
            self.press(self.mod, "z")
            self.wait(0.15)
            now = self.read()
        if not same(now, old):
            self.press(self.mod, "a")
            self._paste(old) if old else self.press("backspace")
            now = self.read()
        return now


def prompt(box: Optional[str], last: str = "", moved: bool = False) -> str:
    """框里现在的样子，写给模型看。last：说“不对”的时候，上次写进去的那份。"""
    out = []
    if box is not None:
        rows = len(_lines(box))
        out.append(f"代码框里现在的完整内容（{rows} 行{'；读的时候动过选区，光标现在在最前面' if moved else ''}）：\n{box[:SHOW_MOST]}" if rows else "代码框里现在是空的。")
        if len(box) > SHOW_MOST:
            out.append("（太长，后面的没列出来：别整份重写，先问他改哪一段）")
    if last:
        how = "" if box is None else "，框里现在就是它，字没进错，错在写法上" if same(box, last) else "，框里现在跟它不一样，对照着看"
        out.append(f"你上次写的是这份{how}：\n{last[:SHOW_MOST]}")
    return "\n\n".join(out)
