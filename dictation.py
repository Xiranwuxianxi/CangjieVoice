"""开了记事本就是要记东西：接着说的话直接写进去，不用每句都说“输入”。

“打开记事本”“新建一个记事本”办成之后进入这个状态；最前面一直是那个记事本，就一直记。
说的是明明白白的命令（保存、换行、关掉、打开浏览器、帮我……），照命令做；切到别的软件就不记了，切回来接着记。
“写完了”“别记了”结束。这里只管听懂，动手的在 fast_chat.py。
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

import callname
from desktop.editing import _MARKS
from desktop.notepads import PAD as _PAD, writes

IDLE_S = 900.0        # 这么久没往里写，就当写完了

# 纯粹用来记东西的软件：开了就是要写。Word、WPS 这类多半是打开来看的，说了“新建”才算
_DOC = r"word(?:文档)?|文档|pages(?:文稿)?|文稿|文件"

_LEAD = r"(?:(?:呃|嗯|额|啊|哦|那个|那|然后|好|请|麻烦|帮我|给我|替我|你|我|想要?|要|再|就|先|去|\s|，|,)+)?"
_NEW = r"(?:打开|开|弄|来|起|建|写)?(?:一?个|一?份|一?篇|一?张|一下)?(?:新建|新开|新的?|创建)(?:一?个|一?份|一?篇|一?张|一下)?(?:新的?|空白的?)?"
_OPEN = r"(?:打开|开|启动|调出|切到|切换到|用)(?:一?个|一下)?"
_START = re.compile(rf"{_LEAD}(?:(?P<new>{_NEW})(?P<what1>{_PAD}|{_DOC})?|(?:{_OPEN})(?P<what2>{_PAD})|(?:把)?(?P<what3>{_PAD})(?:给我)?(?:打开|开)(?:一下)?)(?:文件|文档|软件|窗口)?(?:吧|呀|啊|了|呗)?", re.I)

_END = re.compile(r"(?:好了?|行了?|嗯|那)?[，, ]*(?:(?:我|先|就)*(?:不写了|不记了|写完了|记完了|写好了|记好了|说完了|别写了|别记了|不用(?:写|记)了|停止(?:记录|输入|听写|写入)|结束(?:记录|输入|听写)|先?(?:写|记)到这(?:里|儿)?)(?:吧|啊)?|算了[，, ]*(?:不用|不要|不写|不记)了?(?:吧)?)")
_UNDO = re.compile(r"(?:不对[，, ]*)?(?:(?:把)?(?:刚才?|刚刚|上面?|最后|前面)?(?:说|写|记)?的?(?:这|那|上)?一?(?:句|段)话?(?:给我)?(?:删掉|删了|删除|去掉|不要了?|撤回|撤掉)|(?:删掉|删除|删了|去掉|不要|撤回|撤掉)(?:刚才?|刚刚|上面?|最后|前面)?(?:说|写|记)?的?(?:这|那|上)?一?(?:句|段)话?|(?:刚才?|刚刚)(?:说|写)错了|(?:刚才?|刚刚)那句不算)")
_SAY = re.compile(r"(?:请|帮我|给我|再|然后|[，, ])*(?:输入|打上|写上|写下来?|记下来?|记一下|写一下|写入|再写一?句|加上?一?句)\s*[:：，,]?\s*(?=\S)")
_ASKS = re.compile(rf"^{_LEAD}(?:(?:喂[，, ]*)?你?(?:听得?到|听得?见|在不在|在)(?:吗|么)$|(?:全部|全|都)(?:给我)?(?:删掉?|删了|清空|不要了?)(?:重新?写|重来)?$|仓颉|电脑[，, ]|(?:你)?(?:帮我|给我|替我)(?!们)|把.{{1,14}}(?:改成?|换成?|删|加粗|加上|翻译|复制|移到?|放大|缩小|调|设|保存|存|发给|关|变成|标红|居中)|"
                   r"(?:用|在).{1,8}(?:搜|查|打开)|(?:搜索|搜一下|百度一下|查一下|翻译(?:一下|成))(?!功能|框|栏|引擎|结果|不|没|还)|(?:电脑|系统)?(?:的)?(?:声音|音量|亮度|屏幕).{0,5}(?:大|小|高|低|亮|暗)(?:一?点儿?|一些)?$|(?:停|停下来?|停一下|别动|等一下|继续)$|(?:打开|关闭|关掉|切到|切换到|回到|最小化|最大化|播放|暂停|删除|删掉|清空|新建|截图|截屏|保存|另存|打印|撤销|全选|选中|复制|粘贴|加粗|放大|缩小|往[上下]).{0,5}$)")
_FILL = re.compile(r"^(?:(?:呃|嗯|额|啊|哦|唉)+[，,、。\s]*)+(?=\S)")
_LAST = re.compile(r"[，,。.!！?？；;\s]+$")


def starts(text: str) -> Optional[Tuple[str, bool]]:
    """这句是在开记事本：(哪个软件，没说就是空串；是不是要新的)。"""
    s = _LAST.sub("", str(text or "").strip())
    m = _START.fullmatch(s) if len(s) <= 24 else None
    if m is None:
        return None
    what = m["what1"] or m["what2"] or m["what3"] or ""
    if m["new"] is not None and re.fullmatch(r"(?:一?[个份篇张]|一下)?新的?", m["new"]) and not what:
        return None        # 光一句“新的”不算
    if re.fullmatch(r"文件|文档|文稿", what):
        what = ""
    return what, m["new"] is not None


def order(text: str) -> bool:
    """记着东西的时候，这句是不是命令。"""
    import attention
    s = _LAST.sub("", _FILL.sub("", str(text or "").strip()))
    if not s:
        return True
    if len(s) <= 16 and starts(s) is not None:
        return True
    if re.match(r"(?:他|她|它|他们|大家|有人|老师|老板|客户|妈妈?|爸爸?)", s):      # “他说把门关上”：在记别人的话
        return False
    from desktop import tab_words
    if tab_words.nth(s) is not None:
        return True
    kind = attention._parsed(s) if len(s) <= 30 else ""
    if kind == "open":
        from desktop import apps
        m = re.search(r"(?:打开|启动|运行|开启|切到|切换到|回到)(?:一下)?\s*(.+)$", s)
        return m is None or len(s) <= 6 or apps.default_index().resolve(m[1], wait=False).known
    if kind == "remind":
        return re.match(rf"^{_LEAD}(?:.{{0,14}}提醒我|(?:定|设).{{0,12}}(?:闹钟|提醒))", s) is not None
    return bool(kind) or (len(s) <= 40 and _ASKS.match(s) is not None) or callname.starts(s) > 0


def split(text: str) -> Tuple[str, str]:
    """“今天天气很好。保存”：前面的写进去，最后那半句是命令。→ (要写的, 要做的)"""
    s = str(text or "").strip()
    m = re.match(r"(?s)(.*[。！？!?；;]|.*\s)\s*([^。！？!?；;\s]{2,8}[。.!！]?)$", s)
    if m and m[1].strip() and order(m[2]) and not order(s):
        return m[1].strip(), m[2]
    return s, ""


def read(text: str) -> Tuple[str, str]:
    """→ (怎么办, 要写的字)：end 不记了；undo 删掉上一句；do 是命令；type 写进去。"""
    s = _FILL.sub("", str(text or "").strip())
    core = _LAST.sub("", s)
    if _END.fullmatch(core):
        return "end", ""
    if _UNDO.fullmatch(core):
        return "undo", ""
    if core in _MARKS:
        return "type", _MARKS[core]      # 记着东西，单说一个“逗号”：要的是这个标点，不是这两个字
    m = _SAY.match(s)
    if m and m.end() < len(s):
        return "type", s[m.end():]
    return ("do", "") if order(s) else ("type", s)


class Notes:
    """记事状态：记在哪个软件里、是不是空白的新一份、刚写了哪句。"""

    def __init__(self, brain):
        self.brain, self.proc, self.at, self.fresh, self.last = brain, "", -1e9, False, ""

    @property
    def on(self) -> bool:
        return bool(self.proc) and self.brain.clock() - self.at < IDLE_S

    def _set(self, proc: str, fresh: bool = False) -> None:
        changed = proc != self.proc
        self.proc, self.fresh, self.at = proc, fresh, self.brain.clock()
        self.last = "" if changed or fresh else self.last
        if self.brain.control_fn is not None and (changed or proc):
            try:
                self.brain.control_fn("writing", proc)      # 告诉收音那边：这段时间说的都算数，别当成旁人聊天挡掉
            except Exception:  # noqa: BLE001
                pass

    def off(self) -> None:
        if self.proc:
            self._set("")

    def turn(self, text: str) -> Optional[Tuple[str, str]]:
        """→ (怎么收场, 要说的话 / 接着要办的话)：said 已经办完；next 换成这句接着走平常的路；None 不关它的事。"""
        import attention
        runner = self.brain._get_desktop_runner()
        begin = starts(text)
        front = runner._foreground_fast() if begin is not None or self.on else None
        proc = front[1] if front else ""
        if begin is not None and (begin[0] or writes(proc)):
            ok, proc, fresh, why = runner.open_note(*begin)
            if not ok:
                return ("said", why) if why else None
            self._set(proc, fresh)
            return "said", "新建好了，你说我记。" if fresh else "打开了，你说我记。"
        if not self.on or proc != self.proc:
            return None
        called = attention.called(text)
        if called and text[called:].strip():
            return "next", text[called:].strip()
        body, then = split(text)
        how, words = read(body)
        if how == "end":
            self.off()
            return "said", "好，不记了。"
        if how == "undo":
            if not self.last:
                return None
            ok = runner.take_back(self.last)
            self.last, self.at = "", self.brain.clock()
            return "said", "删掉了。" if ok else "没删成，你说“撤销”试试。"
        if how == "do":
            if re.search(r"关|退出", body):
                self.off()
            return None
        ok, why = runner.write_note(words, self.fresh)
        if not ok:
            return "said", why
        self.fresh, self.last, self.at = True, words, self.brain.clock()
        return ("next", then) if then else ("said", "")


def warm() -> None:
    """启动时趁着载入模型，在后台把判断一句话要用的先读进来：第一句话就不用等。"""
    import calc, pc, power, reminders  # noqa: E401,F401
    from desktop import apps, backends, deepseek, desks, everyday, instant, sites, spot, tab_words, window_words  # noqa: F401
