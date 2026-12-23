"""点之前看清那个按钮上写的是什么；用户念出按钮名字时直接去点；点完看有没有凭据。

真实出过的错：“领券购买”和“加入购物车”挨着，用户说加购物车，它按了购买，还说“已加入”。
按钮上的字由程序自己认，不听模型说它要点的是什么。
"""
from __future__ import annotations

import re
from typing import List, Optional, Sequence, Tuple

from . import ocr

BUY_TEXT = re.compile(r"购买|立即买|马上买|去买单|下单|结算|付款|支付|提交订单|确认订单|buynow|checkout|placeorder|paynow", re.I)
_NOT_BUTTON = re.compile(r"人付款|人购买|人下单|已付款|已购买|购买过|购买记录|购买须知|支付宝|付款方式|支付方式|货到付款|购买数量|购买力")
_WANT_BUY = re.compile(r"买单|下单|结算|结账|付款|付钱|支付|提交订单|购买|买(?!东西|了|过|的|家)", re.I)
_NO_BUY = re.compile(r"(?:不是|不要|没让|没叫|没说|别|不用|不想|先不|谁让|不|没).{0,5}(?:买|购买|下单|付款|结算|支付)|这(?:个)?(?:是|叫).{0,4}(?:买单|下单|购买|结算)")
_CART = re.compile(r"(?:[加家佳嘉放丢扔]|加入|加到|加进|放到|放进|添加到?)(?:一下|个)?购物车|加购(?!买)")
_CART_ONLY = re.compile(r"(?:帮我|给我|请|你|那就|那|就|把?(?:这个|它)|我要|我想|直接|再|，|,|\s)*(?:[加家佳嘉]入?|加到|加进|放到|放进|添加到?)(?:一下|个)?购物车(?:里面?|吧|啊|呀|了|。|\.|！|!)*|(?:帮我|给我|请|直接)*加购(?:一下|吧|。)*")
_PRESS = re.compile(r"(?:帮我|给我|请|你|那就|就|直接|，|,|\s)*(?:点击|点一下|按一下|选一下|点下|按下|勾选|选择|点|按|选)(?:一下|这个|那个)?[「“\"]?([\u4e00-\u9fff]{2,10}|[A-Za-z][A-Za-z ]{1,18})[」”\"]?(?:这个|那个)?(?:按钮|选项)?(?:吧|啊|呀|。|\.|！|!|\s)*")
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


def wants_install(said: str) -> bool:
    return bool(_WANT_INSTALL.search(said)) and not _NO_INSTALL.search(said)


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


def bare_label(text: str) -> Optional[str]:
    """只念了名字没说“点”：“观看历史。”。屏幕上恰好有一个就写着这几个字才会去点。"""
    m = re.fullmatch(r"([\u4e00-\u9fff]{3,8})[。.\s]*", str(text or "").strip())
    if m is None or re.search(r"[的了吗呢吧啊呀嘛我你他她]|什么|怎么|没|不|好|谢|可以|知道|感觉|觉得", m[1]) or _VAGUE.search(m[1]) or BUY_TEXT.search(m[1]):
        return None
    return m[1]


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
