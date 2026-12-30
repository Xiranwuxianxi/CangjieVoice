"""话里带出来的密码、验证码、卡号、证件号，不留底：对话记录、操作记录、日志都从这里过一遍再写。

认两样：一是说了“密码、验证码、卡号、身份证”，抹掉后面的那串（倒着说的“8832 是验证码”也算）；
二是没说是什么、可一看样子就是的：银行卡号（验得过校验位）、身份证号、各家的密钥。
“密码忘了怎么办”“验证码没收到”“银行卡里还有多少钱”这些没带出内容的，一个字不动。只看字，不问模型。"""
from __future__ import annotations

import re
import time
from typing import Tuple

GONE = "…"
FRESH_S = 30.0      # 先说“密码是”，停一下才说那串：隔这么久以内算接着说的

# 一个字换一个字，长度不变：在换过的上面找，在原话上抹
_FLAT = str.maketrans("０１２３４５６７８９零〇一二两三四五六七八九幺壹贰叁肆伍陆柒捌玖：＝－", "0123456789" "00122345678911" "23456789" ":=-")

_PHRASE = r"密码|口令|助记词|私钥|密钥|passwords?|passcode|passphrase"      # 内容可以是一句话：“口令是芝麻开门”
_CODE = (r"验证码|(?:锁屏|解锁|开锁|登[录陆])(?:密?码)|校验码|动态码|安全码|卡号|(?:银行卡|信用卡|储蓄卡|借记卡)(?:号码?)?|银行账[号户]|收款账号|身份证(?:号码?|件号码?)?|证件号码?|护照(?:号码?)?|驾驶证号|社保号"
         r"|(?:verification|security|one[- ]?time|confirmation) code|\botp\b|\bcvv\b|\bcvc\b|\bpin\b(?: (?:number|code))?|(?:credit |debit |bank )?card number|\bssn\b|social security number|passport number|id number|account number|api[ _-]?key|access token")
_WHERE = r"(?:的?(?:那|这)?一?个?(?:[栏项格]|(?:输入|文本)?框)(?:里面?|上)?|里面?|那里|这里|后面)?"
_SOFTLY = r"(?:我|就|要|也|先|请|帮我|给我|再|都|应该|全部|现在|还|新的|[，,\s]){0,8}"
_IS = (r"(?:是|为|等于|叫做?|填(?:成|上|写|入|的是)?|写(?:成|上|的是)?|输(?!入)|输入(?:成|的是)?(?![框法])|录入|改(?:成|为)|换(?:成|为)|变成|用|设(?:置|定)?(?:成|为)|[:=]"
       r"|'s\b|\bis\b|\bwas\b|\bto\b|\bto be\b)")
# “密码是……”后面跟着这些，说的不是密码本身
_TALK = (r"(?![\s，,]*(?:什么|啥|多少|几|哪|谁|怎|为|不|没|错|对|空|正确|必|随|自动|默认|安全|简单|复杂|太|很|强|弱|长|短|用|由|要|需|可|能|会|应|我|你|您|他|她|它|咱|这|那|刚|之前|以前|原来|旧|新|同|一[样个种]|个|了|过|的|吗|呢|吧|啊"
         r"|在|给|跟|和|发|手机|短信|生日|最|指纹|人脸|下来|好|完|框|说明|要求|规则|格式|法|功|页|按钮|通过|假的|真的|有|[\d十一二两三四五六七八九]+多?[位次遍个天]"
         r"|(?:not|wrong|incorrect|correct|invalid|required|too|in|the|a|an|my|your|what|where|how|be|saved|safe|expired|missing|empty|reset|change)\b))")
_STOP = r"[^，,。；;！!？?\n]"
_RUN = r"\d(?:[\s\-—、,，.]{0,2}\d){3,40}"                                                    # 一串数字，念的时候会停顿
_MIXED = r"(?<![A-Za-z0-9])(?=[A-Za-z0-9_!@#$%^&*+=.\-]{0,60}\d)[A-Za-z0-9_!@#$%^&*+=.\-]{4,80}"                        # 字母里带数字
_SPELT = r"(?<![A-Za-z0-9])[A-Za-z0-9](?:[\s\-,，、]{1,2}[A-Za-z0-9](?![A-Za-z0-9])){3,40}"          # 一个一个念的
_TIMES = r"(?:[2-9]\s?个\s?\d[\s，,]{0,2}){1,4}(?=[\s，,。.；;！!？?\n]|[就吧啊呀哈]|$)"          # “六个八”“三个六三个八”
_WORD = r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z_!@#$%^&*+=.\-]{3,60}(?=[\s。.]*(?:[，,；;！!？?\n]|$))"                 # 光是字母：后面得没别的话
_UNIT = r"(?!\s*(?:年|月|元|块|万|亿|个|位|次|点|分|秒|楼|室|米|公里|%))"
# (?>…)：认下一整串就不再回头换拆法，不然一长串“1234-5678-…”会试到天荒地老。后面跟着“元、点”的，退一步只试头一段：宁可多抹
_VALUE = rf"(?:(?>(?:{_SPELT}|{_MIXED}|{_RUN})(?:[\s，,、\-]{{0,2}}(?:{_MIXED}|\d+)(?![\w\u4e00-\u9fff])){{0,8}}){_UNIT}|(?:{_MIXED}|{_RUN}){_UNIT})"
_ELSEWHERE = r"打开|关掉|搜|播|放|去|第|电话|手机号|订单|微信|邮箱|房间|快递|单号|地址|姓名|名字|金额|网址|https?|[，,][^，,]{0,4}(?:日期|生日)"
_GAP = rf"(?:(?!{_ELSEWHERE})[^。！!？?；;\n]){{0,12}}?"

_SAID = re.compile(rf"(?:{_PHRASE})\s*{_WHERE}{_SOFTLY}{_IS}\s*(?:{_IS}\s*)?{_TALK}[\s，,“\"「『']*(?P<x>{_STOP}{{2,60}}(?:[，,]\s*(?:{_MIXED}|{_RUN}|\d{{1,3}})(?![\w\u4e00-\u9fff])){{0,8}})", re.I)
_NEXT = re.compile(rf"(?:{_PHRASE}|{_CODE}){_GAP}(?<![A-Za-z0-9])(?P<x>{_VALUE})", re.I)
_PLAIN = re.compile(rf"(?:{_PHRASE})\s*[，,:]?\s*(?!(?:manager|reset|protected|hint|field|please|app|wifi|again)\b)(?P<x>{_WORD})", re.I)
_BACK = re.compile(rf"(?<![A-Za-z0-9])(?P<x>{_VALUE}|[A-Za-z][A-Za-z_!@#$%^&*+=.\-]{{3,60}})[”\"」』'\s，,]{{0,3}}(?:这个|就|才|是|当作?|作为?|设[成为]|填[到进在]|写[到进在]|输入?[到进在]|放进|\bis\b|\bas\b)[^，,。；;！!？?\n]{{0,6}}?(?:{_PHRASE}|{_CODE})", re.I)
_EACH = re.compile(rf"(?:{_PHRASE}|{_CODE}){_GAP}(?<!\d)(?P<x>{_TIMES})", re.I)
# “口令 芝麻开门”：中间没说“是”。只认停顿一下、后面就这几个字的，里头有问有动作的不算
_OPEN = re.compile(r"口令[ \t:：]+(?P<x>(?![^\n]{0,12}?[怎么什哪吗呢忘改换输填发错对不没帮打红包设有要能可是给找看制删存记在登码号退出录框了过请])[\u4e00-\u9fff]{3,8})(?=\s*(?:[，,。；;！!？?\n]|$))")
# “短信里那个 6 位数是 553201”：说了几位，后面正好几位
_DIGITS = re.compile(r"(?:短信|收到|发来|发给我|手机上)[^。！!？?；;\n]{0,12}?(?P<n>[4-8])\s?位(?:的?数字?|的?(?:验证)?码)[^。！!？?；;\n\d]{0,4}(?P<x>\d(?:[\s\-]?\d){3,7})(?!\d)")
_SHORT = re.compile(r"(?:\bcvv\b|\bcvc\b|安全码)\D{0,6}(?P<x>\d(?:[\s、,，]?\d){2,3})(?!\d)", re.I)
_NAMED = re.compile(rf"{_PHRASE}|{_CODE}", re.I)
_TOKEN = re.compile(r"(?P<x>\b(?:sk|pk|rk)-[A-Za-z0-9_-]{8,}|\bAIza[\w-]{20,}|\b[0-9a-f]{32}\.[A-Za-z0-9]{16}\b|\bhf_\w{8,}|\bgh[pousr]_\w{8,}|\bgithub_pat_\w{8,}|\bAKIA\w{8,}|\bxox[abp]-[\w-]{8,}|(?<=bearer )[A-Za-z0-9._~+/=-]{8,})", re.I)
_IDNO = re.compile(r"(?<!\d)(?P<x>[1-9](?:[\s\-]?\d){5}[\s\-]?(?:1[\s\-]?9|2[\s\-]?0)(?:[\s\-]?\d){2}[\s\-]?(?:0[\s\-]?[1-9]|1[\s\-]?[0-2])[\s\-]?(?:0[\s\-]?[1-9]|[12][\s\-]?\d|3[\s\-]?[01])(?:[\s\-]?\d){3}[\s\-]?[\dXx])(?!\d)")
_CARD = re.compile(r"(?<!\d)(?P<x>\d(?:[\s\-]?\d){12,18})(?!\d)")
_HANGS = re.compile(rf"(?:{_PHRASE}|{_CODE})\s*{_WHERE}{_SOFTLY}(?:{_IS})?(?:多少|什么|呢|啊|嘛)*[\s，,。.:?？…]*$", re.I)      # 说到这儿就停了
_REST = re.compile(rf"^[\s，,]*(?:嗯+|呃|哦|那个|就|是|填|写|叫|[，,\s])*(?P<x>{_VALUE}|{_WORD})", re.I)


def _luhn(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        n = int(c) * (1 + i % 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def redact(text: str, after: bool = False) -> str:
    """抹过的话。after：上一句停在“密码是”，这一句开头那串就是它。"""
    s = str(text or "")
    if len(s) < 3:
        return s
    flat = s.translate(_FLAT)
    named = _NAMED.search(s) is not None
    cut = [m.span("x") for m in _SAID.finditer(s)] if named else []
    cut += [m.span("x") for p in ((_NEXT, _PLAIN, _BACK, _SHORT, _EACH, _OPEN) if named else ()) + (_TOKEN, _IDNO) for m in p.finditer(flat)]
    cut += [m.span("x") for m in _CARD.finditer(flat) if _luhn(re.sub(r"\D", "", m["x"]))]
    cut += [m.span("x") for m in _DIGITS.finditer(flat) if len(re.sub(r"\D", "", m["x"])) == int(m["n"])]
    if after and (m := _REST.search(flat)):
        cut.append(m.span("x"))
    out, at = [], 0
    for a, b in sorted(cut):
        if b <= at:
            continue
        if a >= at:
            out += [s[at:a], GONE]
        at = b
    return "".join(out) + s[at:]


def shorten(typed: str) -> str:
    """打进去的字在操作记录里怎么写：头两个字和字数；像密码、号码的连头两个字也不写。"""
    s = str(typed or "")
    bare = bool(re.fullmatch(r"[\x21-\x7e\d\s-]+", s.translate(_FLAT)))
    return f"{'' if bare or redact(s) != s or len(s) <= 2 else s[:2]}{GONE}（{len(s)} 字）" if s else s


class Notes:
    """记着上一句停在哪儿：“验证码是”停一下，下一句才是那串数字。只在内存里，不记内容。"""

    def __init__(self, clock=time.monotonic):
        self.clock, self._until = clock, 0.0
        self._last: Tuple[str, str] = ("", "")

    def clean(self, text: str, his: bool = True) -> str:
        """按顺序一句一句交过来。his：是他说的；它回的一句（“你说”）不算把话接完了。"""
        now, s = self.clock(), str(text or "")
        out = redact(s, after=his and now < self._until)
        self._until = now + FRESH_S if _HANGS.search(s) else 0.0 if his else self._until
        self._last = (s, out)
        return out

    def same(self, text: str) -> str:
        """同一句又要写到别处：跟刚才抹得一样。"""
        return self._last[1] if text == self._last[0] else redact(text)
