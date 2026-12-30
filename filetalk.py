"""整理文件的平常话：“桌面上那些截图全挪到图片里去”“刚下载的那个改个名，叫……”“在桌面建个文件夹，把那两张截图塞进去”。

filejobs 认得规规矩矩的说法；这里认语序随便、点着名字、一句两件事的。分三步：听出要哪几个（哪儿的、哪一类、叫什么）、要干什么、放哪儿；
听完还剩下没着落的字就不接。点名的文件得是硬盘上真有的，没有就交回去（NotMine），绝不猜一个动手。
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import List, Optional, Tuple

import filejobs as fj
from desktop import gist

_WORDS = "文件夹 桌面 下载 文档 图片 视频 音乐 截图 表格 压缩包 改名 新建 整理 照片"
_FILL = r"(?:嗯|呃|哎呀?|诶|欸|那个(?=[把将在桌下文图视音帮给])|那(?![个些张几两三份])|就|你|请|麻烦|帮我|帮忙|给我|替我|我想|我要|直接|先|再|然后|顺便|能不能|可以|来|把|将|好|行|也|都|全部?|统统|通通|一股脑儿?|一起|一块儿?)*"
_END = r"(?:一下|给我|帮我|吧|啊|呀|呗|嘛|哈|啦|了|去|来|里去|就行|就好|谢谢|好吗|行吗)*"
_PLACE = r"(?:桌面|下载|文档|图片|照片|视频|影片|音乐)"
_IN = r"(?:文件夹|目录)?(?:里面?|里头|里边|上面?|上头|中|那里|那儿|这儿|底下)?"
_TO = rf"(?P<to>{_PLACE})(?:文件夹|目录|那个文件夹)?(?:里面?|里头|里边|上面?|上头|中|那里|那儿|底下)?(?:去|来)?"
_PUT = r"(?:移动|剪切|复制一份|复制|拷贝一份|拷贝|拷一份|拷|挪动?|移|放|搬|拖|拿|塞|丢|扔|归|转移?|弄|存|收|传)"
_MOVE = re.compile(rf"(?P<x>.*?){_FILL}(?P<v>{_PUT})(?:到|进|去|在|回|往|至|过去|放|存)*(?:我的)?{_TO}{_END}")
_INTO = re.compile(rf"(?P<x>.*?){_FILL}(?P<v>{_PUT})(?:进去|进来|到里面|进里面|里面|到那里面|到里头|里头|进)(?:去)?{_END}")
_NAMED = r"(?:名字)?(?:就)?(?:叫做?|改?为|改?成|改?到|命名为?|写)"
_RENAME = re.compile(rf"(?:给(?![我你他她它]))?(?P<x>.*?){_FILL}(?:的)?(?:(?:文件)?名字?|名儿)?(?:给我|帮我)?(?:重命名|改(?:一?个|一下|下)?(?:名字?|名儿)|换(?:一?个)?(?:名字?|名儿)|名字?改|改(?=[成叫为]))(?:一下)?[，,\s]*{_NAMED}(?P<n>.{{1,30}}?)")
_AFFIX = re.compile(rf"(?P<x>.*?){_FILL}(?:的)?(?:文件)?(?:名字?|名儿)?(?P<at>前面|前边|前头|开头|后面|后边|后头|末尾|最后)(?:再|给我)?(?:加上?|添上?|补上?|写上?)(?:一?个|[一两俩二三四五六]个?字|上)*[，,\s]*(?P<n>.{{1,20}}?)(?:[两俩二三四五六]个字)?")
_TRASH = re.compile(rf"(?P<x>.*?){_FILL}(?:给我)?(?:不要了|不用了|用不着了|没用了|删(?:掉|了|除)?|(?:扔|丢|清)(?:掉|了|除)|(?:扔|丢|放|移)(?:到|进)?(?:回收站|废纸篓|垃圾桶)(?:里)?)(?:[，,\s]*(?:删|扔|丢)(?:掉|了|除)?)?{_END}")
_TRASH_FIRST = re.compile(rf"{_FILL}(?:删|扔|丢)(?:掉|了|除)(?P<x>.+?){_END}")
_MAKE = r"(?:新建|创建|新增|建|弄|搞|整|开|加|来|做)(?:一?个|一下|一?个新的?|新的?)?"
_CALLED = r"(?:，|,|\s)*(?:名字|就|名)?(?:叫做?|写成?|名为|起名叫?|取名叫?|命名为?|起个名字?叫?|取个名字?叫?)"
_MKDIR = re.compile(rf"{_FILL}(?:在|往|到)?(?:我的)?(?:(?P<at>{_PLACE}){_IN})?{_FILL}(?:{_MAKE}(?:空的?)?(?:新的?)?文件夹(?:{_CALLED}(?P<n>.{{1,30}}?))|{_MAKE}(?:{_CALLED})?(?P<n2>.{{1,20}}?(?:[听看用玩吃读写学](?=的)的)?)(?:的)?[，,\s]*(?:文件夹|这么个文件夹|这样的文件夹))(?:啊|吧|呀|呗)*")
_SORT = re.compile(r"(?:嗯|呃|哎呀?|诶|欸|那|就|你|请|麻烦|帮我|帮忙|给我|替我|我想|我要|直接|先|再|然后|顺便|能不能|可以|来|把|将|行|也|都|全部?|统统|通通|一股脑儿?|一起|一块儿?|我的?|这个?|那个?|东西|文件夹?|里头?|里面?|上面?|上|太|也太|好|真|都|实在|有点|乱(?:死了|得很|糟糟的?|七八糟的?|了|套了)?|成一锅粥了|按(?:照)?|种类|类型|类别?|文件类型|不同|(?:整理|收拾|归置|归类|分类|归归类|分分类|理一理|理理|整整|归一归|分一分|归整|清理|规整)(?:一下|一?番|整齐|干净|好|整理|收拾)?|分(?:一下|好|开|个类|到(?:不同的?)?文件夹里?)?|弄(?:整齐|干净|利索)|一?下|清楚|整齐|干净|[，,\s]|吧|啊|呀|呗|嘛|哈|啦|了|里?去|就行|就好|谢谢|好吗|行吗)")      # 一个词一个词地认，见 gist.only
_DOES_SORT = re.compile(r"整理|收拾|归置|归类|分类|归归类|分分类|理一理|理理|整整|归一归|分一分|归整|规整|类.{0,3}分|弄(?:整齐|干净)")
_BACK = re.compile(r"(?:嗯|哎呀?|诶|呃|不对|不是|错了|弄错了?|搞错了?|(?:放|挪|移|搬)错(?:了)?(?:地方|位置)?(?:了)?|不算(?:数)?|后悔了|别动了?|改错了?|刚才|刚刚|那个|这个|它|还是|算了|不要了|不改了|不挪了|我|给我|帮我|把|都|全|再|先|又|[，,\s])*"
                   r"(?P<v>(?:撤|撤销|撤回|撤掉|还原|恢复|恢复原样|变回去|变回来|弄回去|弄回来|(?:放|移|挪|搬|拿|退|改|换|拖)回(?:去|来|原处|原位|原来(?:的|那)?(?:地方|位置|名字?|名儿)?)|(?:放|挪|移)(?:回|在)?原来(?:的|那个?)?(?:地方|位置|那儿|那里)|(?:还是)?(?:叫|用|改成|改回)原来(?:的|那)?(?:个)?(?:名字?|名儿|叫法))(?:了|吧|啊|呀|一下|去|来|，|,|\s)*)+")
_OF_NAME = re.compile(r"改|叫|名")
_COUNT = "一两俩二三四五六七八九十"
_KIND = {**fj._KIND, "表": "表格", "zip": "压缩包", "压缩档": "压缩包", "ppt": "幻灯片", "歌曲": "音乐", "相片": "图片", "图像": "图片", "屏幕截图": "截图", "word文档": "文档", "pdf文件": "pdf", "excel表格": "表格", "录像": "视频", "片子": "视频", "文本": "文档"}
_KINDS = "|".join(sorted(map(re.escape, _KIND), key=len, reverse=True))
_LOOSE = r"(?:那|这|的|一?[个张份些]|几[个张份]|全部?|所有|都|统统|一共|唯一|仅有|就|是|啊|呀|呢|嘛|里面?|里头|上面?|文件|我|给我|，|,|\s)"
_NOT_NAME = re.compile(r"[你他她它谁]|什么|怎么|哪|吗|没有|改名|新建|清空|放到|移到|挪到|^[一两几这那]?[句行段字页格列条张]$")      # 剩下的硬盘上对得上名字才算，这里只挡一看就不是名字的
_NOT_ASKED = re.compile(r"怎么|如何|为什么|什么意思|(?:吗|没|没有|了没|呢)[。.？?\s]*$|(?:^|[，,\s])(?:别|不要(?!了)|先别|不用(?!了))|别(?:删|动|扔|挪|移|放|改)|[他她]|你(?:的|包|电脑|改|把)|上次|昨天|那天|说(?:要|过)|是不是|(?:^|[，,\s])(?:我|咱)(?:刚刚?|已经|早就?)*把"
                        r"|(?<![给帮替])(?:我|咱)们?(?:刚刚?|刚才|已经|早就?|都|全|也|今天|早上|自己)*(?:删|扔|丢|清|挪|移|搬|拷|改|放)(?:掉|除|走|过|完|好|空|[到进][^了]{0,8})?了")      # “合同我删了”：在告诉我，不是叫我删
_FRESH_S = 120.0


@dataclass(frozen=True)
class Pick:
    """要哪几个：at 在哪儿，kinds 哪几类，name 叫什么，n 说了几个（0 没说），one 说的是单独一个，new 最新的那个，all 全部，no 是几号。"""
    at: str = ""
    kinds: Tuple[str, ...] = ()
    name: str = ""
    n: int = 0
    one: bool = False
    new: str = ""
    all: bool = False
    no: str = ""
    also: Tuple[str, ...] = ()      # “发票和报价单”：后面那几个名字
    plain: bool = False             # 只有个名字，没说在哪儿、是哪类、是文件：“把标题改成……”说的多半不是文件
    check: bool = False             # 没说改的是名字：“把简历这个文件改成英文”也许是改里面写的，先问


Step = Tuple[str, Optional[Pick], str]      # (move/copy/rename/before/after/trash/mkdir, 哪几个——None 就是刚才那几个, 放哪儿 / 叫什么)


def pick(said: str, at: str = "") -> Optional[Pick]:
    """“桌面上那两张截图”“下载里最新的那个”“素材那个压缩包”→ Pick；听不出来 None。"""
    s = re.sub(rf"^{_FILL}|[，,\s]+$", "", said.strip())
    if not s or _NOT_ASKED.search(s):
        return None
    new = ""
    if m := re.search(r"(?:我)?(?:刚刚?才?|最近|最新|最后|新)(?:一?个?)?(?:刚)?下(?:载)?(?:好|完|下来|回来)?(?:的)?", s):
        new, s = "recent", s[:m.start()] + s[m.end():]
    elif m := re.search(r"(?:刚刚?才?|最近|最新|最后)(?:一?张)?(?:的|截的)?(?=.{0,3}(?:截图|截屏))|(?:刚刚?才?)截的(?:那张)?图?", s):
        new, s = "shot", s[:m.start()] + s[m.end():]
    elif m := re.search(r"(?:最新|最近|最后)(?:的)?(?:一?[个张])?", s):
        new, s = "newest", s[:m.start()] + s[m.end():]
    p = Pick(at=at, new=new)
    if m := re.match(rf"(?:我的)?(?P<at>{_PLACE})(?P<in>(?:文件夹|目录)?(?:里面?|里头|里边|上面?|上头|中|那里|那儿)?(?:的)?(?:清空|腾空)?)(?=(?P<rest>.*))", s):
        rest = m["rest"].strip(" ，,")
        if m["in"] or rest and re.match(r"那|这|所有|全部?|几|唯一|最", rest):
            p, s = replace(p, at=fj._at(m["at"])), rest
    if m := re.search(rf"([{_COUNT}\d])\s*(?:[个张份首]|(?=表格|截图|照片))", s):
        n = int(m[1]) if m[1].isdigit() else 2 if m[1] in "两俩" else _COUNT.replace("两", "").replace("俩", "").index(m[1]) + 1
        if not re.search(r"第$|[第号]", s[max(0, m.start() - 1):m.start()]):
            p, s = replace(p, n=n if n > 1 else 0, one=n == 1), s[:m.start()] + s[m.end():]
    if m := re.search(rf"第?([{_COUNT}\d])\s*号(?:的)?|第([{_COUNT}\d])(?:张|个)", s):
        c = m[1] or m[2]
        p, s = replace(p, no=c if c.isdigit() else str("零一二三四五六七八九十".index(c)) if c in "一二三四五六七八九十" else "2"), s[:m.start()] + s[m.end():]
    every = re.search(r"那些|这些|所有|全部|几[个张]|都|全", s) is not None
    one = re.search(r"[那这]一?[个张份](?!些)|唯一|那(?=pdf|zip|word|ppt|excel)", s, re.I) is not None
    kinds: List[str] = []
    named: List[str] = []
    for bit in re.split(r"(?:和|跟|与|还有|以及|、)", s):
        m = re.fullmatch(rf"{_LOOSE}*(?P<n>.*?){_LOOSE}*(?P<k>{_KINDS}){_LOOSE}*", bit, re.I)
        left = m["n"] if m else re.sub(rf"^{_LOOSE}+|{_LOOSE}+$", "", bit)
        if m:
            kinds.append(_KIND[m["k"].lower()])
        if re.fullmatch(r"(?:东西|文件|玩意儿?|内容|其他的?)*", left):
            every = every or bool(left)
            continue
        if len(left) > 24 or re.search(r"[\s，,]|清空", left) and not re.search(r"[A-Za-z0-9]", left) or _NOT_NAME.search(left) or len(left) < 2:
            return None
        named.append(left)
    if len(named) > 1 and (kinds or p.no):
        return None
    p = replace(p, kinds=tuple(kinds), name=named[0] if named else "", also=tuple(named[1:]), plain=not (kinds or p.at or new or "文件" in s), one=p.one or one, all=not kinds and not named and not new and every)
    return p if kinds or named or new or p.all and p.at else None


def parse(text: str, bare: bool = False) -> Optional[Tuple[str, tuple]]:
    """→ (filejobs 里的活, 参数)；不是在说文件返回 None。
    bare：只有个名字、没说是哪儿的哪一类（“把合同删了”）也算。门口判断是不是对我说的，不能凭这个：旁边人也会说“把书放桌面上”。"""
    s = re.sub(r"[\s。.!！?？~～]+$", "", str(text or "").strip())
    if not 3 <= len(s) <= 60 or gist.points(s):
        return None
    got = _parse(s) or (_parse(t) if (t := gist.mend(s, _WORDS)) != s else None)
    return None if got is not None and got[0] == "files" and not bare and any(p is not None and p.plain for _, p, _ in got[1]) else got


def _parse(s: str) -> Optional[Tuple[str, tuple]]:
    if (fj._undo or _made) and _BACK.fullmatch(s) and time.monotonic() - max(fj._undo[-1][0] if fj._undo else -1e9, _made[-1][0] if _made else -1e9) < _FRESH_S \
            and not (_OF_NAME.search(s) and not (fj._undo and fj._undo[-1][1] == "改名")):
        return "undo-last", ()
    if _NOT_ASKED.search(s):
        return None
    if m := re.fullmatch(rf"(.*文件夹)(?:，|,|\s)*(?:在|放在?|建在)(?P<at>{_PLACE}){_IN}{_END}", s):      # “新建一个叫工作的文件夹在桌面”
        if (got := _parse(f"在{m['at']}{m[1]}")) is not None and got[1][0][0] == "mkdir":
            return got
    if m := re.match(r"(.+?)[，,\s]*(?:不对|哦不|不不|错了|说错了|不是)[，,\s]*(?:是|应该是)?(.+)$", s):      # “放到图片，不对，放到文档”
        if (got := _parse(m[2])) is not None:
            return got
        at = re.fullmatch(rf"(?:放|挪|移)?(?:到|进)?(?P<at>{_PLACE}){_IN}{_END}", m[2])
        first = _parse(m[1])
        if at and first is not None and first[0] == "files" and first[1][-1][0] in ("move", "copy"):
            return "files", (*first[1][:-1], (*first[1][-1][:2], fj._at(at["at"])))
        return None
    if (at := re.search(r"桌面|下载", s)) and _DOES_SORT.search(s) and gist.only(_SORT, s[:at.start()]) and gist.only(_SORT, s[at.end():]):
        return "tidy", (at[0],)
    steps = _steps(s)
    return ("files", tuple(steps)) if steps else None


def _steps(s: str) -> Optional[List[Step]]:
    whole = _one(s, "", False)
    if whole is not None:
        return [whole]
    # 一句里两件事：从左往右，能成一件的先切下来
    bits = [b for b in re.split(r"[，,；;\s]+|(?:然后|接着|完了|之后)|再(?=[放挪移搬把改])", s) if b.strip()]
    if not 2 <= len(bits) <= 5:
        return None
    out: List[Step] = []
    at, hold = "", ""
    for b in bits:
        cur = f"{hold}，{b}" if hold else b
        got = _one(cur, at, bool(out)) or (_one(hold.replace("，", "") + b, at, bool(out)) if hold else None)
        if got is None and not hold and (m := re.fullmatch(rf"{_FILL}(?P<at>{_PLACE}){_IN}(?:清空|腾空|清一下|太乱了|乱死了)?{_END}", b)):      # “桌面清空，东西全放文档里”：先说的是哪儿
            at = fj._at(m["at"])
            continue
        if got is None:
            hold = cur
            continue
        out.append(got)
        hold = ""
    if hold and out and out[-1][0] in ("mkdir", "rename") and (said := gist.notes(hold)):      # “……叫程安，安全的安”
        new = gist.respell(out[-1][2].rsplit("/", 1)[-1], said)
        if new:
            out[-1] = (*out[-1][:2], out[-1][2].rsplit("/", 1)[0] + "/" + new if "/" in out[-1][2] else new)
            hold = ""
    return out if out and not hold and (len(out) > 1 or len(bits) > 1) else None


def _name(raw: str) -> str:
    got = fj.said_name(re.sub(r"^\s*(?:叫做?|是|就叫)", "", raw))
    value, said = gist.split_note(got)
    if said:
        got = gist.respell(value, said) or ""
    return "" if re.search(r"[，,；;]|然后|什么|(?:再|接着|顺便|并且)(?:放|挪|移|搬|把|改|给|删)", got) else got


def _one(s: str, at: str, after: bool) -> Optional[Step]:
    """一件事。at：前半句说过在哪儿；after：前面已经办了一件，“放进去”“再改个名”说的是那个。"""
    s = s.strip(" ，,")
    if (m := _MKDIR.fullmatch(s)) and (n := _name(m["n"] or m["n2"] or "")) and not re.fullmatch(r"(?:一?个|新的?|空的?|的|那什么|那个)*", n) and (m["n"] or m["at"]) and not re.search(r"文件夹|那什么", n):
        return "mkdir", None, f"{fj._at(m['at']) or at}/{n}"
    if (m := _RENAME.fullmatch(s)) and (n := _name(m["n"])) and (which := _which(m["x"], at, after)) is not False and not re.search("原来", n):
        if re.search("名|叫", s[m.end("x"):m.start("n")]) is None:      # “把简历改成英文”改的是里面写的，不是文件叫什么
            return ("rename", replace(which, plain=False, check=True), n) if which is not None and "文件" in m["x"] else None
        return "rename", replace(which, plain=False) if which is not None and re.search("名", s[:m.start("n")]) else which, n
    if (m := _AFFIX.fullmatch(s)) and (n := _name(m["n"])) and (which := _which(re.sub(r"(?:的)?(?:文件)?名(?:字|儿)?$", "", m["x"]), at, after)) is not False \
            and (re.search(r"名", s) or which is not None and which.plain):
        if which is not None and "名" not in s:      # “合同后面加上签字页”：也许是加在里面
            which = replace(which, check=True)
        return "before" if re.match("前|开", m["at"]) else "after", which, n
    if after and (m := _INTO.fullmatch(s)) and (p := pick(m["x"], at)) is not None:
        return "copy" if re.search("复制|拷", m["v"]) else "move", p, ""
    if (m := _MOVE.fullmatch(s)) and (which := _which(m["x"], at, after)) is not False:
        return "copy" if re.search("复制|拷", m["v"]) else "move", which, fj._at(m["to"])
    m = _TRASH.fullmatch(s) or _TRASH_FIRST.fullmatch(s)
    if m and (p := pick(m["x"], at)) is not None and (p.name or p.kinds or p.new):
        return "trash", p, ""
    return None


def _which(said: str, at: str, after: bool):
    if after and re.fullmatch(rf"(?:{_FILL}|它们?|这个|那个|这些|那些)*", said.strip(" ，,")):
        return None      # “再放到图片里”：刚才那个
    p = pick(said, at)
    return False if p is None else p


# ---------------------------------------------------------------- 是硬盘上的哪几个

_USUAL = ("桌面", "下载", "文档")
_made: List[Tuple[float, Path]] = []      # 刚建的文件夹：“撤了”就收回去


def _bare(name: str) -> str:
    return re.sub(r"[\s_\-—·.（）()\[\]【】]+", "", name).lower()


def find(p: Pick) -> Tuple[List[Path], bool]:
    """→ (找到的, 是不是拿得准)。点了名却没有，抛 NotMine。"""
    if p.new == "recent" and not p.kinds and not p.name and not p.at:
        return [fj.recent()], True
    if p.new == "shot":
        return [fj.shot()], True
    if p.also:
        each = [_found(replace(p, name=n, also=())) for n in (p.name, *p.also)]
        return [x for got, _ in each for x in got], all(ok for _, ok in each)
    sure = True
    if p.at:
        spots = [fj.folder(p.at)]
    elif p.new == "recent":
        spots = [fj.place("下载")]
    else:
        here = fj.front()[0]
        spots = list(dict.fromkeys(([here] if here else []) + [fj.place(x) for x in _USUAL]))
    have = [x for d in spots if d.is_dir() for x in (fj.items(d) if p.name else fj._files(d))]
    if p.kinds and not p.name or p.kinds and any(any(fj.is_kind(x, k) for k in p.kinds) for x in have if _bare(p.name) in _bare(x.stem)):
        have = [x for x in have if any(fj.is_kind(x, k) for k in p.kinds)]
    if p.name:
        want = _bare(p.name)
        full = [x for x in have if _bare(x.stem) == want or _bare(x.name) == want]
        got = full or [x for x in have if want in _bare(x.stem)]
        if not got:      # 识别器写成了同音字：读音一样的只有一个才算，删的还要再问一句
            from desktop.phonetic import table
            t = table()
            key = lambda v: [t.get(c, c) for c in _bare(v)]      # noqa: E731
            got, sure = [x for x in have if t and key(x.stem) == key(p.name)], False
        have = got
    if p.no:
        have = [x for x in have if re.search(rf"(?<!\d)0*{p.no}(?!\d)", x.stem)] or have[int(p.no) - 1:int(p.no)]
    if p.new and have:
        have = [max(have, key=fj._when)]
    if not have:
        raise fj.NotMine("没找到说的那个文件")
    return have, sure


class Which(OSError):
    """说的是一个，找到好几个：问是哪个。"""


def _found(p: Pick) -> Tuple[List[Path], bool]:
    got, sure = find(p)
    single = not p.also and (p.one or p.name and not p.n and not p.all or p.no)
    if single and len(got) > 1:
        raise Which(f"有 {len(got)} 个：{'、'.join(f'「{x.name}」' for x in got[:3])}。说全名，要哪个？")
    return got, sure and not (p.n and p.n != len(got))


def _ahead(steps: tuple) -> List[Optional[Tuple[List[Path], bool]]]:
    """动手之前每一步都先找一遍（None：要等前面那步做了才知道）。有一步要问是哪个，就在这里抛 Which：一件都还没做。"""
    out: List[Optional[Tuple[List[Path], bool]]] = []
    now = None
    for i, (how, p, _) in enumerate(steps):
        if p is None or i and how != "trash" and not p.at and not p.name and not p.kinds:
            now = None if p is not None else now
            out.append(None)
        else:
            out.append(now := _found(p))
        if how in ("rename", "before", "after") and now is not None and len(now[0]) != 1:
            raise Which(f"一次只能给一个改名，这里有 {len(now[0])} 个。要改哪个？")
    return out


def question(steps: tuple) -> str:
    """要先问一句的：全部搬走、说的个数对不上、删的不止两个或者名字只是读音像、说的是一个却有好几个。一共没有的在这里就交回去。
    一句几件事，要问的一次问完；没答之前一件都不做。"""
    try:
        found = _ahead(steps)
    except Which as e:
        return str(e)
    told, bin_, bin_ask = [], [], ""
    for (how, p, to), hit in zip(steps, found):
        if hit is None:
            continue
        got, sure = hit
        what = "、".join(p.kinds) or "文件"
        if how in ("rename", "before", "after") and p.plain and _bare(got[0].stem) != _bare(p.name):
            raise fj.NotMine("说的多半不是文件")
        if how == "trash":
            bin_ += got
            if len(got) > 2 or not sure or p.plain or not p.name and len(got) > 1:
                bin_ask += f"「{got[0].name}」放进{fj.BIN}吗？" if len(got) == 1 else f"有 {len(got)} 个{what}，都放进{fj.BIN}吗？"
        elif how in ("move", "copy") and (p.all and len(got) > 2 or not sure):
            told.append(f"是「{got[0].name}」吗？" if len(got) == 1 else f"{p.at or '一共'}有 {len(got)} 个{what}，都{'复制' if how == 'copy' else '挪'}到{to or '那里面'}吗？")
        elif how in ("rename", "before", "after") and p.check:
            told.append(f"把「{got[0].name}」的文件名改成「{to if how == 'rename' else to + got[0].stem if how == 'before' else got[0].stem + to}」吗？")
        elif how in ("rename", "before", "after") and not sure:
            told.append(f"是「{got[0].name}」吗？")
    if bin_:      # 放不进回收站、一删就没了的，换成那句问
        told.append(fj._warn(bin_, fj._call(bin_)) or bin_ask)
    return "".join(told)


def _names(ps: List[Path]) -> str:
    return "".join(f"「{x.name}」" for x in ps[:3]) + (f"等 {len(ps)} 个" if len(ps) > 3 else "")


def run(steps: tuple) -> str:
    """一步步办，说清办成了什么；中间那步没成，前面办好的照实说。"""
    said, pairs, now, made, what = [], [], [], None, ""
    try:
        seen, agreed = _ahead(steps), fj._agreed
        for (how, p, to), hit in zip(steps, seen):
            if how == "mkdir":
                where, name = to.split("/", 1)
                made = fj.free_name(fj.folder(where) / fj.safe_name(name))
                made.mkdir()
                _made.append((time.monotonic(), made))
                said.append(f"{where or ('这里' if fj.front()[0] else '桌面')}{'上' if where == '桌面' else ''}建好了「{made.name}」")
                continue
            if p is not None:
                now = _found(p)[0]
            if not now:
                raise fj.NotMine("没说是哪个文件")
            stuck: fj.Stuck = []
            if how == "trash":
                if said and hit is not None and set(now) - set(hit[0]):      # 前面那步又搬进来几个，问的时候没算上
                    raise Which(f"现在有 {len(now)} 个了，还没删。都放进{fj.BIN}的话再说一遍")
                fj._agreed = agreed      # 一句里删两回，答应的是一整句
                with fj._noting("删除") as done:
                    fj._bin(now, done, stuck)
                if not done and not said:
                    return fj._none(stuck)
                said.append(fj._deleted(done, stuck, _names([a for a, _ in done]) if stuck else fj._call(now)).rstrip("。") if done else fj._left(stuck))
                if not done:
                    break
                now = []
            elif how in ("move", "copy"):
                dest = made if not to and made is not None else fj.folder(to)
                done = []
                try:
                    fj._send(now, dest, how == "copy", done, stuck)
                finally:
                    if how == "move" and done:
                        pairs, what = pairs + done, what or "移动"
                if stuck and not done and not said:
                    return fj._none(stuck)
                if done or not stuck:
                    said.append(f"{fj._call([a for a, _ in done])}{'复制' if how == 'copy' else '移'}到{to or dest.name}了" if done else f"本来就在{to or dest.name}里")
                if stuck:
                    said.append(fj._left(stuck))
                    break
                now = [b for _, b in done] or now
            else:
                if len(now) != 1:
                    raise Which(f"一次只能给一个改名，这里有 {len(now)} 个。要改哪个？")
                one = now[0]
                stem = one.name if one.is_dir() else one.stem
                n = fj.safe_name(to if how == "rename" else to + stem if how == "before" else stem + to)
                new = one.with_name(n if one.is_dir() or n.lower().endswith(one.suffix.lower()) and one.suffix else n + one.suffix)
                if os.path.lexists(new) and not fj._same(one, new):      # 分大小写的盘上，只差大小写的也是另一个文件
                    said.append(f"这里已经有一个「{new.name}」了，换个名字")
                    break
                one.rename(new)
                pairs, what, now = pairs + [(one, new)], what or "改名", [new]
                said.append(f"改成「{new.name}」了")
    except (Which, fj.NotMine) as e:
        if not said:
            if isinstance(e, Which):
                return str(e)
            raise
        said.append(str(e).rstrip("。"))
    except OSError as e:      # 前面办好的照实说，别让一句“没弄成”盖过去
        if not said:
            raise
        said.append(f"后面那步没弄成，{fj._why(e)}")
    finally:
        if pairs:
            fj._went(what, pairs)
    return "，".join(said).rstrip("？?。") + ("？" if said and said[-1].endswith(("？", "?")) else "。")


def undo_last() -> str:
    """刚做的那一件撤回来；刚建的文件夹还空着就收掉。"""
    if _made and (not fj._undo or _made[-1][0] > fj._undo[-1][0]):
        _, at = _made.pop()
        try:
            at.rmdir()
        except OSError:
            return f"「{at.name}」里已经有东西了，没动它。"
        return f"「{at.name}」收回去了。"
    return fj.undo()
