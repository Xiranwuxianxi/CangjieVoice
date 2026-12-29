"""点之前看清那个按钮上写的是什么；用户念出按钮名字时直接去点；点完看有没有凭据。

真实出过的错：“领券购买”和“加入购物车”挨着，用户说加购物车，它按了购买，还说“已加入”。
按钮上的字由程序自己认，不听模型说它要点的是什么。
"""
from __future__ import annotations

import re
from typing import List, NamedTuple, Optional, Sequence, Tuple

from . import heavy, ocr

BUY_TEXT = re.compile(r"购买|立即买|马上买|去买单|下单|结算|付款|支付|提交订单|确认订单|buynow|checkout|placeorder|paynow", re.I)
_NOT_BUTTON = re.compile(r"人付款|人购买|人下单|已付款|已购买|购买过|购买记录|购买须知|支付宝|付款方式|支付方式|货到付款|购买数量|购买力")
_WANT_BUY = re.compile(r"买单|下单|结算|结账|付款|付钱|支付|提交订单|购买|买(?!东西|了|过|的|家)", re.I)
_NO_BUY = re.compile(r"(?:不是|不要|没让|没叫|没说|别|不用|不想|先不|谁让|不|没).{0,5}(?:买|购买|下单|付款|结算|支付)|这(?:个)?(?:是|叫).{0,4}(?:买单|下单|购买|结算)")
_CART = re.compile(r"(?:[加家佳嘉放丢扔]|加入|加到|加进|放到|放进|添加到?)(?:一下|个)?购物车|加购(?!买)")
_CART_ONLY = re.compile(r"(?:帮我|给我|请|你|那就|那|就|把?(?:这个|它)|我要|我想|直接|再|，|,|\s)*(?:[加家佳嘉]入?|加到|加进|放到|放进|添加到?)(?:一下|个)?购物车(?:里面?|吧|啊|呀|了|。|\.|！|!)*|(?:帮我|给我|请|直接)*加购(?:一下|吧|。)*")
_PRESS = re.compile(r"(?:帮我|给我|请|你|那就|就|直接|，|,|\s)*(?:双击|点击|点一下|按一下|选一下|点下|按下|勾选|选择|点|按|选)(?:一下|这个|那个)?\s*[「“\"]?([\u4e00-\u9fff]{2,10}|[A-Za-z][A-Za-z ]{1,18}(?: \d{1,2})?)[」”\"]?(?:这个|那个)?(?:按钮|选项)?(?:吧|啊|呀|。|\.|！|!|\s)*")
DOUBLE = re.compile(r"双击|double[ -]?click", re.I)
_VAGUE = re.compile(r"第|这|那|它|上面|下面|左|右|旁边|中间|最|一个|视频|刚才|开|错|击|赞|歌|餐|外卖|钟|时|分|播|暂停|关|退|删|发|下一|上一|确[认定]|照|住|回|名|菜|到")
ADDED = re.compile(r"(?:成功(?:加入|添加)|(?:加入|添加|加购)(?:购物车)?成功|已(?:成功)?(?:加入|添加)(?:到)?(?:购物车|您)|商品已(?:成功)?加)")
ORDER_PAGE = re.compile(r"确认订单|提交订单|确认收货地址")


def said_now(task: str) -> str:
    """用户这次说的话；他答应了我们的提问时，要连着那句提问一起看。"""
    now = task.rsplit("当前用户要求：", 1)[-1]
    return task if "照你问的做" in now else now


def wants_cart(said: str) -> bool:
    return bool(_CART.search(said))


def wants_buy(said: str) -> bool:
    return bool(_WANT_BUY.search(said)) and not _NO_BUY.search(said)


def may_buy(said: str, button: str) -> bool:
    """用户的话够不够按这个按钮。说“买这个”可以去下单页；真正提交、付钱，要他明说下单 / 付款。"""
    if not wants_buy(said):
        return False
    return not re.search(r"提交|付款|支付|pay|place", button, re.I) or bool(re.search(r"下单|付款|付钱|支付|结算|结账|买单|提交", said))


def is_buy(text: str) -> bool:
    n = ocr._norm(text)
    return 0 < len(n) <= 16 and bool(BUY_TEXT.search(n)) and not _NOT_BUTTON.search(n)


# 装东西、更新、重启：按下去就改了这台电脑。真实出过的错：旁边一句听岔的“三到八嗯”，它按了网页上的「立即安装」
INSTALL_TEXT = re.compile(r"^(?:(?:立即|马上|现在|一键|开始|继续|确认|同意并|下载并|免费)?(?:安装|更新|升级|重启|重新启动)(?:并(?:重启|重新启动|安装))?(?:更新|应用|软件|电脑|到最新版本?)?"
                          r"|(?:install|update|upgrade|restart|reboot)(?:now|andrestart|andrelaunch|update|updates|app)?)$", re.I)
_WANT_INSTALL = re.compile(r"装(?!修|作|饰|备|满|死|傻)|更新|升级|重启|重新启动|重开|\b(?:install|update|upgrade|restart|reboot)\b", re.I)
_NO_INSTALL = re.compile(r"(?:不是|不要|没让|没叫|没说|别|不用|不想|先不|谁让|不|没).{0,4}(?:安装|装|更新|升级|重启|重新启动)|\b(?:don'?t|do not|never)\b.{0,12}(?:install|update|upgrade|restart|reboot)", re.I)


def is_install(text: str) -> bool:
    return bool(INSTALL_TEXT.search(ocr._norm(text)))


# 三种事分开算：“更新微信，别重启电脑”，更新能按，重启不能按
_INSTALL_KINDS = (re.compile(r"装|install", re.I), re.compile(r"更新|升级|update|upgrade", re.I), re.compile(r"重启|重新启动|重开|restart|reboot|relaunch", re.I))
_CLAUSE = re.compile(r"[，,。；;！!？?、\n]|但是?|不过|然后|\bbut\b|\bthen\b", re.I)
_INSTALL_PAGE = re.compile(r"(?:安装|更新|升级)(?:的?(?:那一?)?页面?|界面|包|教程|目录|位置|路径|说明|步骤|方法|日志|记录|内容)")      # 说的是一页、一个文件，不是要装
_THE_REST = re.compile(r"别的|其[他它余]|剩下的|\b(?:others?|rest)\b", re.I)
_POLITE = re.compile(r"能不能|可不可以|可以不可以|行不行|好不好|是不是")      # “能不能帮我装上微信”：里面的“不”不是不要
_HOW_TO = re.compile(r"(?:怎么|怎样|如何|咋)[^，。,.]{0,6}(?:安装|装|更新|升级|重启)(?!好|上了|不)|(?:要不要|该不该|用不用)(?:安装|装|更新|升级|重启)[^，。,.]{0,8}[吗呢？?]?$")      # 是在问，不是要装
_VERB = re.compile(r"(?:不是|不要|没让你?|没叫你?|没说要?|别|不用|不想|先不|谁让你?|不|没|don'?t|do not|never)|(?:立即|马上)?(?:安装|装|更新|升级|重启|重新启动|重开)|\b(?:install|update|upgrade|restart|reboot)\b", re.I)
_NOBODY = re.compile(r"[\s了啊呀吧呢哦嗯的都也又先还就再给我你咱们]|(?<=再)说|算了|现在|马上|暂时|千万|等[一]?[下会]儿?|过[一]?会儿?|[一]会儿|回头|改天|[今明后]天|今晚|晚点|待会儿?|吧|这个|那个|这些|那些|它|他|一下|任何|东西|软件|\b(?:it|this|that|please|yet|now|anything|the|any)\b", re.I)


def _install_clauses(said: str) -> Tuple[List[Tuple[set, str]], List[Tuple[set, str]]]:
    """一小句一小句看：(要的, 不要的)，每条是 (哪几种事, 说的是哪样东西)。没说是哪样的，东西是空的。"""
    yes, no = [], []
    for c in _CLAUSE.split(_POLITE.sub("", str(said or ""))):
        kinds = {i for i, k in enumerate(_INSTALL_KINDS) if k.search(c)}
        if not kinds or not _WANT_INSTALL.search(c):
            continue
        m = _NO_INSTALL.search(c)
        if m is None and _INSTALL_PAGE.search(c):
            continue
        rest = c if m is None else c[:m.start()] + _VERB.sub(" ", c[m.start():])
        what = "别的那些" if _THE_REST.search(c) else re.sub(r"^(?:上|好|掉|帮|把|请|将|点)+|(?:上|好|掉)$", "", _NOBODY.sub("", _VERB.sub(" ", rest)))
        (yes if m is None else no).append((kinds, what))
    return yes, no


def left_out(said: str) -> str:
    """要装一样，又点了名不要另一样（“捆绑的那些都别装”）→ 不要的是什么；没有就是空的。"""
    yes, no = _install_clauses(said)
    return "、".join(w for _, w in no if w)[:24] if yes else ""


def wants_install(said: str, button: str = "", about: str = "") -> bool:
    """他要不要装（更新、重启）。一句里又有要的、又有不要的，分开算：“装这个播放器，捆绑的都别装”是要装的；光说“别装”，前面说过什么都不算数。

    button 是要按的那个按钮上的字，about 是它在哪（窗口标题、按钮旁边写的）：正好是他不要的那一样，就是不要。"""
    said = _POLITE.sub("", said or "")
    if not _WANT_INSTALL.search(said) or _HOW_TO.search(said):
        return False
    if not _NO_INSTALL.search(said):
        return True
    yes, no = _install_clauses(said)
    mine = {i for i, k in enumerate(_INSTALL_KINDS) if k.search(button)}
    wanted = {w for _, w in yes if w}
    if not yes:
        return False
    for kinds, what in no:
        hit = kinds & mine if mine else kinds
        if not hit:
            continue
        if not what or any(what in w or w in what for w in wanted) or not any(hit & k for k, _ in yes):
            return False
        near = lambda w: any(w[i:i + 2] in about for i in range(max(1, len(w) - 1)))      # noqa: E731
        if about and near(what[-3:]) and not any(near(w[-3:]) for w in wanted):
            return False
    return True


def segments(lines: Sequence[ocr.Line]) -> List[Tuple[str, ocr.Box]]:
    """认出来的一行拆成一段段：隔得开的是不同的按钮。"""
    out = []
    for ln in lines:
        run: List[Tuple[str, ocr.Box]] = []
        for c in ocr._chars(ln):
            if run and c[1][0] - run[-1][1][2] >= max(12, run[-1][1][3] - run[-1][1][1]) * 0.9:
                out.append(run)
                run = []
            run.append(c)
        if run:
            out.append(run)
    return [("".join(c for c, _ in r), ocr.union([b for _, b in r])) for r in out]


def under(lines: Sequence[ocr.Line], x: int, y: int) -> str:
    """(x, y) 按下去的那个按钮上写着什么。按钮比字大一圈，所以取最近的一段。"""
    best = min(((sum(ocr._gap((x, y), b)), s, b) for s, b in segments(lines)), default=None, key=lambda t: t[0])
    if best is None:
        return ""
    dx, dy = ocr._gap((x, y), best[2])
    return best[1] if dx <= 90 and dy <= 22 else ""


def _runs(lines: Sequence[ocr.Line]) -> List[Tuple[str, ocr.Box]]:
    """跟 segments 一样一段段拆，字照原样留着：“¥”“$”、英文的空格都在。"""
    out: List[Tuple[str, ocr.Box]] = []
    for ln in lines:
        run: List[Tuple[str, ocr.Box]] = []
        for w, b in (*ln.words, ("|", (0, 0, 0, 0))):
            bar = not w.strip("|│┃ ")
            if run and (bar or b[0] - run[-1][1][2] >= max(12, run[-1][1][3] - run[-1][1][1]) * 0.9):
                text = run[0][0]
                for (u, a), (v, c) in zip(run, run[1:]):
                    text += (" " if u[-1].isascii() and v[0].isascii() and (len(u) + len(v) > 2 or c[0] - a[2] > 0.3 * (a[3] - a[1])) else "") + v
                out.append((text, ocr.union([a for _, a in run])))
                run = []
            if not bar:
                run.append((w, b))
    return out


_NUMBER = re.compile(r"[\W\d]*\d[\W\d]*(?:元|块|万|[件项个份张]|/?[月年]|[A-Za-z]{3})?[\W]*")
_ONE_HAN = re.compile(r"[\u4e00-\u9fff]")


def _plain(px, l: int, t: int, r: int, b: int) -> bool:
    """这一小条是不是一片底色，中间没有边。"""
    a = px[max(0, t):max(0, b), max(0, l):max(0, r), 1].astype("int16")
    return a.size == 0 or int((abs(a[:, 1:] - a[:, :-1]) > 14).sum()) + int((abs(a[1:] - a[:-1]) > 14).sum()) <= 0.02 * a.size


def _boxed(px, box: ocr.Box, h: int) -> bool:
    """这几个字是不是正好摆在一个按钮框中间：往外走，上下左右都不远就到了框边，左右一样宽。"""
    l, t, r, b = box
    y, x, H, W = max(0, t - 3), max(0, l - 3), *px.shape[:2]
    if y >= H or x >= W:
        return False
    row, col, base = px[y, :, 1].astype("int16"), px[:, x, 1].astype("int16"), int(px[y, x, 1])
    far = lambda line, at, step, most: next((i for i in range(1, most) if not 0 <= at + step * i < len(line) or abs(int(line[at + step * i]) - base) > 14), 0)      # noqa: E731
    left, right, up, down = far(row, l, -1, 180), far(row, r, 1, 180), far(col, t, -1, int(2 * h) + 4), far(col, b, 1, int(2 * h) + 4)
    return bool(left and right and up and down) and abs(left - right) <= 0.35 * (left + right) + 8


def whole(lines: Sequence[ocr.Line], px, x: int, y: int) -> str:
    """跟 under 一样找 (x, y) 按下去的那个按钮，再把同一个框里隔开写的几段字合起来：“支付　¥1299.00”“删　除”、上下两行的。
    光看最近的一段，取到的可能只是金额。旁边是另一个按钮（中间有边、隔得远）的不合。"""
    runs = [s for s in _runs(lines) if s[0].strip()]
    best = min(runs, default=None, key=lambda s: sum(ocr._gap((x, y), s[1])))
    if best is None or (gap := ocr._gap((x, y), best[1]))[0] > 90 or gap[1] > 22:
        return ""
    mine, rest = [best], [s for s in runs if s is not best]
    while True:
        box = ocr.union([b for _, b in mine])
        for s in rest:
            (l, t, r, b), h = s[1], max(10, min(s[1][3] - s[1][1], best[1][3] - best[1][1]))
            side, down = max(l - box[2], box[0] - r), max(t - box[3], box[1] - b)
            if down < 0 and side <= 4 * h:      # 同一行
                if not _plain(px, min(r, box[2]) + 1, max(t, box[1]) + 2, max(l, box[0]) - 1, min(b, box[3]) - 2):
                    continue
                ok = any(_NUMBER.fullmatch(m) or _NUMBER.fullmatch(s[0]) or _ONE_HAN.fullmatch(m) and _ONE_HAN.fullmatch(s[0]) for m, _ in mine) or side <= 1.6 * h and _boxed(px, ocr.union([box, s[1]]), h)
            else:
                ok = side < 0 <= down <= 1.2 * h and _plain(px, max(l, box[0]), min(b, box[3]) + 1, min(r, box[2]), max(t, box[1]) - 1) and _boxed(px, ocr.union([box, s[1]]), h)
            if ok:
                mine.append(s)
                rest.remove(s)
                break
        else:
            return " ".join(s for s, _ in sorted(mine, key=lambda s: (round(s[1][1] / 12), s[1][0])))


def alone(lines: Sequence[ocr.Line], name: str) -> List[ocr.Box]:
    """单独写着 name 的地方（按钮、选项），不算夹在一句话里的。"""
    n = ocr._norm(name)
    return [b for s, b in segments(lines) if s == n]


def named_button(text: str) -> Optional[str]:
    """用户念的就是一个按钮的名字：“加购物车”“点立即登录”→ 按钮上的字；说得含糊的返回 None，交给看图的。"""
    s = str(text or "").strip()
    if _CART_ONLY.fullmatch(s):
        return "加入购物车"
    m = _PRESS.fullmatch(s)
    if m is None or _VAGUE.search(m.group(1)) or BUY_TEXT.search(m.group(1)):
        return None
    return m.group(1).strip()


class Point(NamedTuple):
    """他把要点的说全了：上面写着什么、怎么点、在哪一边。how：click / double / right / move（只把鼠标放过去）。where：左 右 上 下 或两个字连着，没说是空的。"""
    name: str
    how: str
    where: str


_HEAD = r"(?:帮我|给我|请|麻烦|你|那就|就|直接|现在|再|把|将|，|,|\s)*"
_SIDE = r"(?:(?:屏幕|页面|网页|窗口|这个)?(?:的)?(?:最)?(?P<where>[左右][上下]|[左右上下])(?:角|边|面|方|侧)(?:上)?(?:的)?(?:那个|这个)?)?"
_CALLED = r"[「“\"]?(?P<name>[\u4e00-\u9fff]{2,10}?|[A-Za-z][A-Za-z ]{1,18}?(?: \d{1,2})?)[」”\"]?"
_KIND = r"(?P<kind>(?:的|那个|这个|那一?个?|这一?个?)?(?:按钮|选项卡?|图标|标签|链接|菜单|一?栏)|那里|那儿|那边|这里|这儿|那个|这个)?"
_POINT = tuple(re.compile(r + r"(?:吧|啊|呀|呗|。|\.|！|!|\s)*") for r in (
    _HEAD + r"(?P<how>双击|右键(?:点击|单击|点)?|右击|点击|点开|点进|点|按|选中?|选择)(?:一下|下(?!一))?\s*(?:那个|这个)?" + _SIDE + _CALLED + _KIND,
    _HEAD + r"(?:那个|这个)?" + _SIDE + _CALLED + _KIND + r"(?:给我|帮我)?(?P<how>双击|右键(?:点击|单击|点)?|右击|点击|点开|点|按)(?:一?下|了)?",
    _HEAD + r"(?P<how>鼠标|悬停)(?:移动?|放|挪|停|悬停)?(?:到|在)(?:那个|这个)?" + _SIDE + _CALLED + _KIND + r"(?:的?上面?|那里|那儿)?(?:去)?"))
# 整个按钮就叫这几个字：说的是它，不是含糊话
_WHOLE = frozenset("下一步 上一步 下一页 上一页 确定 返回".split())


def pointed(text: str) -> Optional[Point]:
    """“登录点一下”“点右上角的登录”“右键点回收站”“鼠标放到设置上”。说得含糊的、点了要花钱的返回 None。"""
    s = said_now(text)
    for rule in _POINT:
        m = rule.fullmatch(s)
        if m is None:
            continue
        name, how, kind = m["name"].strip(), m["how"], m["kind"] or ""
        if BUY_TEXT.search(name) or _VAGUE.search(name) and name not in _WHOLE and not (name == "视频" and re.search(r"标签|选项|栏", kind)):
            return None
        return Point(name, "double" if how == "双击" else "right" if how.startswith("右") else "move" if how in ("鼠标", "悬停") else "click", m["where"] or "")
    return None


_LAYER = r"(?:这个|那个|这条|那条)?(?:弹窗|弹框|弹出来的(?:那个|这个|东西|窗口)?|广告|浮层|提示框)"
_CLOSE_LAYER = re.compile(_HEAD + rf"(?:(?:关掉|关闭|关了|关一下|叉掉)(?:一下)?{_LAYER}|{_LAYER}(?:给我|帮我)?(?:关掉|关闭|关了|关一下|叉掉)(?:一下)?|点(?:一下|掉)?(?:那个|这个)?小?(?:叉叉?|叉号)|(?:那个|这个)?小?(?:叉叉?|叉号)点(?:一下|掉))(?:吧|啊|呀|呗|。|\.|！|!|\s)*")
_SEARCH_IN = re.compile(_HEAD + r"在?(?:这个|那个|上面的?)?(?:搜索框|搜索栏)(?:里面?|中|内)?(?:输入|打上?|填上?|写上?)(?:一下)?[：:\s]*(?P<words>.{1,40}?)(?P<go>[，,\s]*(?:然后|再|并|接着)?(?:按?一?下?回车|搜索|搜一?下|搜))?(?:吧|啊|呀|呗|。|！|!|\s)*")


def closes_layer(text: str) -> bool:
    """“把弹窗关了”“关掉这个广告”“点那个叉”：要关的是网页上挡着的那一层。"""
    return _CLOSE_LAYER.fullmatch(said_now(text)) is not None


def into_search(text: str) -> Optional[Tuple[str, bool]]:
    """“在搜索框里输入猫然后回车” → (猫, True)。后面还有别的事、没说清打什么的返回 None。"""
    m = _SEARCH_IN.fullmatch(said_now(text))
    if m is None or re.search(r"然后|接着|[，,。；;\n]|再(?=[点按开关选打])|刚才|那个|这个|什么", m["words"]):
        return None
    return m["words"].strip(" “”\"'「」"), bool(m["go"])


def exactly(segs, want: Point, box: Optional[ocr.Box], elements=()) -> Optional[Tuple[int, int, str]]:
    """屏幕上一字不差写着它的唯一一处；他说了在哪一边，就得真在那一边。有两处、一处都没有、边上对不上，都是 None。"""
    n = ocr._norm(want.name)
    inside = lambda x, y: box is None or box[0] <= x < box[2] and box[1] <= y < box[3]      # noqa: E731
    own = [(*e.center, e.name) for e in elements if e.enabled and e.role.lower() in _PRESSED and ocr._norm(e.name) == n and inside(*e.center)]
    if len(own) != 1 or want.where:      # 控件表常有漏的：他说了在哪一边，说明不止一处，连着屏幕上的字一起数
        own += [(*s.center, s.text) for s in segs if ocr._norm(s.text) == n and inside(*s.center)
                and not any(e.enabled and e.role.lower() in _PRESSED and ocr._norm(e.name) == n and e.contains(*s.center) for e in elements)]
    if want.where:
        if box is None:
            return None
        mx, my = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        on = {"左": lambda p: p[0] < mx, "右": lambda p: p[0] > mx, "上": lambda p: p[1] < my, "下": lambda p: p[1] > my}
        own = [p for p in own if all(on[w](p) for w in want.where)]
    return own[0] if len(own) == 1 else None


_TALK = re.compile(r"^(?:你好|您好|谢谢|多谢|好的?|好了|对|对的|是的?|不是|不对|不用|不要|可以|行|没事|没有|哈哈+|嗯+|哦+|啊+|喂|在吗|再见|拜拜|晚安|早上好|真的|当然|算了|随便|等等|等一下|继续|停|停下|加油|辛苦了|知道了|明白了?|ok|okay|yes|no|hi|hello|thanks?|thank you|bye|yeah|well|right|sure|please|sorry)$", re.I)
_ASKS = re.compile(r"[吗呢吧嘛么？?]$|什么|怎么|为什么|哪|谁|多少|几[点个号]|是不是|有没有|能不能|要不要")
_AROUND = re.compile(r"^(?:(?:那个|这个|就是|就|看看?|我要看?|我想看?|来个?|去|到|进)[，,\s]*)+(?=.{2})|(?:那个|这个|这里|那里|这边|那边)?(?:按钮|选项|图标|这个|那个|那栏|这栏|那一?[栏项条页])?[吧啊呀哦呗，,。.！!\s]*$")

_CHAT = re.compile(r"^(?:你|那|来|先|再|就)*(?:([说讲聊谈想试听看问猜])(?:一|了)?\1看|([讲聊谈想试听看问猜])(?:一|了)?\2)$")      # “说说看”“试试”：是在聊，不是名字
_DO = (r"(?:下载|收藏|保存|复制|粘贴|剪切|打印|翻译|播放|分享|转发|编辑|修改|上传|安装|搜索|查找|解释|总结|概括|分析|朗读|关注|点赞|评论|回复|添加|截图|放大|缩小|download|save|copy|print|translate|play|share|edit|open|like|follow)")
_DO_THIS = re.compile(rf"^{_DO}\s*(?:这个|那个)$|^这个{_DO}$", re.I)      # “下载这个”：是要对眼前这个动手，不是有样东西叫“下载”。“下载那个按钮”才是


def bare_label(text: str) -> Optional[str]:
    """只念了名字没说“点”：“观看历史”“Problems”“五年级上册那个”。是不是真有这么个东西由调用的人去对，对上了才点。"""
    s = str(text or "").rsplit("当前用户要求：", 1)[-1].strip()
    said = re.sub(r"[吧啊呀哦呗，,。.！!\s]+$", "", s)
    if _CHAT.match(said) or _DO_THIS.match(said):
        return None
    s = _AROUND.sub("", _AROUND.sub("", s)).strip(" “”\"'「」《》")
    n = ocr._norm(s)
    if not 2 <= len(n) <= 24 or re.search(r"[，,。；;！!？?\n]", s) or n.isdigit() or _TALK.fullmatch(s) or _ASKS.search(s) or heavy.kinds(s):      # 点错了收不回来的，光念名字不算让它点
        return None
    if re.search(r"把|帮我|给我|让|留着|然后|一下|关了|关掉|打开|切到|不要", s):      # 是一句吩咐，不是名字
        return None
    if re.match(r"^(?:我|你|他|她|它|咱|大家|帮|把|给|让|请|别|不|没|再|往|向|第[一二两三四五六七八九十\d])", s) and len(n) < 6:
        return None
    return s


def called(segs, name: str, box: Optional[ocr.Box] = None, elements=()) -> Tuple[Optional[Tuple[int, int, str]], int]:
    """屏幕上叫这个名字的那一处 → ((x, y, 上面写的字) 或 None, 有几处像)。先要一模一样的，再要唯一一条标题里带着这几个字的，
    最后要唯一一处读音一样的。分不出是哪一处就不点。"""
    from . import phonetic
    n = ocr._norm(name)
    inside = lambda x, y: box is None or box[0] <= x < box[2] and box[1] <= y < box[3]      # noqa: E731
    own = [e for e in elements if e.enabled and e.role.lower() in _PRESSED and ocr._norm(e.name) == n and inside(*e.center)]
    if len(own) == 1:
        return (*own[0].center, own[0].name), 1
    here = [s for s in segs if inside(*s.center)]
    same = [s for s in here if ocr._norm(s.text) == n]
    if len(same) != 1 and own:      # 有好几个：系统说得清哪些能点，落在上面的唯一一处才算
        same = [s for s in same if any(e.contains(*s.center) for e in own)]
    if same:
        return ((*same[0].center, same[0].text), 1) if len(same) == 1 else (None, len(same))
    if len(own) > 1:
        return None, len(own)
    if len(n) >= (3 if _HAN.search(n) else 4):
        for ok in (lambda t: n in ocr._norm(t), lambda t: len(ocr._norm(t)) <= 2 * len(n) + 2 and phonetic.score(n, ocr._norm(t)) >= 0.95):
            some = [s for s in here if ok(s.text)]
            if some:
                return ((*some[0].center, some[0].text), 1) if len(some) == 1 else (None, len(some))
    return None, 0


_HAN = re.compile(r"[\u4e00-\u9fff]")
_PRESSED = frozenset(("button", "link", "hyperlink", "menuitem", "tab", "tabitem", "radio", "radiobutton", "checkbox", "listitem", "treeitem", "splitbutton"))


_SORT = re.compile(r"(?:帮我|给我|请|你|就|那|再|，|,|\s)*(?:把|按照?|以|用|根据)?(?:商品|它们|这些)?(?:的)?(销量|价格|价钱|综合|最新|时间|评分|好评|人气|热度|播放量?|信用|距离)(?:来)?"
                   r"(?:(?:从|由)?(低到高|高到低|便宜到贵|贵到便宜|小到大|大到小))?(?:的顺序)?(?:来)?(排序|排列|排一?下序?|排个序|排|优先|排)?(?:一下)?(?:吧|啊|呀|。|\.|！|!|\s)*")


def sort_key(text: str) -> Optional[Tuple[str, str]]:
    """“按销量排一下”“价格从低到高” → (点哪个字, "up" / "down" / "")；不是在说排序返回 None。"""
    m = _SORT.fullmatch(str(text or "").strip())
    if m is None or not (m.group(2) or m.group(3)):
        return None
    way = m.group(2) or ""
    return m.group(1).replace("价钱", "价格"), "up" if way in ("低到高", "便宜到贵", "小到大") else "down" if way else ""


def cart_state(lines: Sequence[ocr.Line]) -> str:
    """加购之后屏幕上的凭据："added" 加上了 / "order" 跑到下单页去了 / "" 看不出来。"""
    texts = [ocr._norm(ln.text) for ln in lines]
    if any(ADDED.search(t) for t in texts):
        return "added"
    return "order" if any(ORDER_PAGE.search(t) and len(t) <= 24 for t in texts) else ""
