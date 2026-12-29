"""按钮上的字，按下去是不是付钱、转账，或者删掉、清空、注销。guard.py 用它决定要不要倒数、核对。

真机上的按钮很少正好就叫“支付”“删除”：会带金额、数量、括号、快捷键、图标，会两个动作连着写，会点名删的是什么。
所以先去掉这些，再看动词是不是打头或收尾；动词后面跟着“方式”“记录”“设置”，前面是“已”“取消”“恢复”的，说的是一件东西、一个状态，不是动作。
认错的代价不一样：漏了会收不回来，多认了只是多等几秒，所以拿不准的按“是”算。只用标准库，不到 0.1 毫秒。
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, Optional, Tuple

LONGEST = 60      # 比这还长的是一段话，不是按钮

_KEYS = re.compile(r"(?:ctrl|control|cmd|command|shift|alt|option|win)\s*\+\s*(?:\w+\s*\+\s*)*\w+|[⌘⇧⌥⌃]+\s*(?:[a-z0-9](?![a-z0-9]))?", re.I)
_PER = r"(?:\s*(?:/|每|per\s)\s*(?:个?月|年|季度?|周|天|次|人|晚|month|mo|year|yr|week|day)(?![a-z]))?"
_MONEY = re.compile(r"(?:(?:hk|us|nt|a|c)?\$|[¥€£₩₹]|(?<![a-z])(?:rmb|cny|usd|eur|gbp|hkd)|人民币)\s*\d[\d,.]*\s*(?:万?元|万|块|(?:rmb|cny|usd|eur|gbp|hkd|jpy|krw|twd|aud|cad)(?![a-z]))?" + _PER
                    + r"|\d[\d,.]*\s*(?:万?元|块钱?|美元|美金|港币|欧元|日元|(?:rmb|cny|usd|eur|gbp|hkd|dollars?|yuan)(?![a-z]))" + _PER, re.I)
_SUM = re.compile(r"(?:合计|总计|总额|实付款?|应付款?|券后价?|优惠后|到手价|仅需|只需|(?<![a-z])(?:grand\s*)?total(?![a-z]))\s*[::]?", re.I)
_UNIT = r"(?:个|项|件|条|张|份|封|本|笔|位|部|首|款|封邮件)"
_COUNT = re.compile(rf"已?选中?(?:择|了|中)?\s*\d+\s*{_UNIT}?|[共这]?\s*\d+\s*{_UNIT}(?!月)")
_BRACKET = re.compile(r"[(\[【〔<{][^()\[\]【】〔〕<>{}]*[)\]】〕>}]")
_EDGE = " \t.。…·•:：!！~*|｜—–-_→›»>+\"'“”‘’「」『』"
_SUFFIX = re.compile(r"(?:的)?(?:按钮|图标|小图标)$|\s*(?<![a-z])(?:button|icon|btn)$", re.I)
_JOIN = re.compile(r"并且|并|且|同时|然后|[&,，;；。]|(?<![a-z])(?:and|then)(?![a-z])", re.I)
_HAN = "\u4e00-\u9fff"

# ---------------------------------------------------------------- 中文
_FIRM = r"立即|立刻|马上|确认|确定|同意(?:协议|条款)?|一键"
_LEAD = rf"(?:{_FIRM}|现在|仍然|仍要|依然|全部|直接|继续|去|快速|极速|快捷|我要|是的?|好的?|再次|安全|免密|手动|强制|批量|点击|请)*"
_OBJ = r"(?:本次|此|该|我的|剩余)?(?:订单|货款|费用|车费|房费|账单|定金|订金|尾款|押金|保证金|全款|余款|运费|话费|电费|水费|燃气费|学费|会员|罚款|税款|税费|款项)"
_PAY = re.compile(rf"{_LEAD}(?:付款|支付|转账|汇款|打款|充值|续费|付钱|缴款|提交订单|下单)(?:{_OBJ}|(?:给|向).{{1,14}})?|{_LEAD}(?:给|向).{{1,10}}(?:转账|付款|汇款|打款)|(?:指纹|刷脸|面容)(?:支付|付款)|(?:买入|卖出|限价|市价|重新|直接)下单|(?:{_FIRM}).{{1,4}}(?:支付|付款)|{_LEAD}(?:融资|闪电)?(?:买入|卖出)|塞钱?进红包")
_PAY_PRICED = re.compile(r"(?P<who>.{1,8}?)(?:付款|支付|付费|缴费|充值|下单)")
_PAY_FIRM = re.compile(rf"(?P<firm>{_LEAD})(?:(?:(?:使?用|通过)?(?:微信|支付宝|银行卡|储蓄卡|信用卡|余额|零钱|花呗|白条|云闪付|数字人民币|apple\s?pay|paypal)(?:支付|付款))"
                       rf"|(?:付费|缴费|交费|缴纳|还款|提现|转出|买单|打赏|赞赏|捐款|捐赠|代付|投注|扣款|订阅)(?:{_OBJ})?|(?:转账|汇款|充值)(?:到|至).{{1,14}}|开通.{{0,10}}|续订.{{0,8}})", re.I)
_PAY_SURE = re.compile(r"(?:确认|确定|同意)(?:购买|预订|预定|兑换|结账|订单|转入|出价|认购|申购|买入|卖出|交易|赎回)(?:此|该)?(?:商品|订单|会员|套餐|基金)?")
_BUY_PRICED = re.compile(r"购买(?:app|应用)?", re.I)

_WIPE = (r"(?:(?:永久|彻底|完全)?(?:删除|删掉|删了|清空|抹掉|抹除|清倒|粉碎|销毁|卸载|解除安装)|(?:永久|彻底)?注销(?=账号|帐号|账户|帐户|微信|qq|用户|此|该|我的|会员)"
         r"|格式化(?=磁盘|硬盘|[usc-z]盘|sd卡|分区|存储|此|该|驱动器)|解散(?=群|本群|该|此|团队|企业|组织|队伍|讨论组)|(?:恢复|还原)出厂(?:设置)?|重置(?=此|这台|手机|设备|电脑|所有|全部|为出厂)"
         r"|清除(?=所有|全部|聊天|历史|浏览|数据|记录|痕迹|内容|存储|个人)|移除(?=好友|成员|群成员|账号|帐号|账户|设备|联系人|用户))")
_WIPE_FIRST = re.compile(rf"(?:{_LEAD}|从.{{1,12}}?|将?选中的?|所选|退出)(?P<v>{_WIPE})(?P<what>.{{0,40}})", re.I)
_WIPE_LAST = re.compile(rf"(?P<who>.{{1,14}}?)(?:(?:永久|彻底)?(?:删除|删掉)|清空)掉?|(?:确认|确定|申请)注销")
# 动词后面跟的是这些：说的是一个东西、一个状态
_THING = re.compile(r"(?:的|了|过|后|前|中|时|不了|不掉|或更改|好友的).*"
                    r"|线|键|符号?|时间|日期|权限|方式|方法|说明|日志|提示|确认|确认框|成功|失败|完成|原因|功能|选项|规则|保护|策略|设置|模式|更新|补丁|次数|数量|进度|状态|标记"
                    r"|.*(?:怎么办|方法|教程|指南|须知|技巧|步骤|攻略|后果|影响|注意事项|说明书|使用说明|操作说明|查询|反馈|是什么|会怎样|怎么恢复)|(?:账号|帐号|账户|帐户|软件|应用)(?:说明|流程|条件|协议|规则|记录)")
# 编辑里删一点东西，按一下撤销就回来
_SMALL = re.compile(r"(?:整|当前|这一?|所选|选中的?|本|此|左侧|右侧|上方|下方|前后|前面?的?|多余的?)?(?:空白?|重复|数据)?(?:行|列|单元格|空格|空白|项|值|页|段落?|段落标记)(?:和列|和空格)?"
                    r"|超链接|(?:所有|全部)?格式|样式|背景|水印|页眉|页脚|页眉页脚|页码|分页符|分节符|换行符|边框|底纹|分隔符|标点|字符|文字|下划线|网格线|占位符|幻灯片|图层|形状|筛选器?|排序|批注")
_BOX = re.compile(r"(?:当前|所有|全部|已填|已输入的?)?(?:搜索|查询|筛选|过滤|输入|选择|选项|条件|表单|关键[词字]|已选|剪贴板|剪切板|撤销).{0,4}")
_NOT_NOW = re.compile(r"恢复|撤销|撤回|取消|找回|最近|近期|已|未|待|如何|怎[么样]|为什么|不|别|勿|防|避免|禁止|允许|拒绝|无法|可以?|被|刚|误|正在|自动|定时|右键|长按|左滑|右滑|滑动|支持|等待|需要?|保留|关于|是否|谁|跳过|开启|启用|关闭|停止|暂停|查看|设置|无需")
_TITLED = re.compile(r"[【\[](?:.{0,4}(?:教程|攻略|干货|评测|科普|视频|求助|分享|公告|原创|转载|图文))[】\]]")
_ASKS = re.compile(r"[?？吗呢么]$")

# ---------------------------------------------------------------- 英文。认字常把空格丢了、全变小写，所以词和词之间有没有空格都认
_YES = r"(?:(?:yes|ok|please|confirm|agree|accept|continue|proceed|review|finish|finalize|complete|securely|permanently|force|bulk|batch|mass|hard|also|just|click\s*to|tap\s*to|i\s*want\s*to)\s*(?:to(?![a-z])\s*|and\s*)?)*"
_DEAL = r"(?:payment|purchase|transfer|order|checkout|subscription|transaction|donation|booking|reservation|withdrawal)"
_PAY_EN = re.compile(rf"{_YES}(?:pay(?:\s*(?:now|securely|today|here|bills?|invoices?|rent|balance|in\s*full|deposit|order|fees?|tax(?:es)?|all|(?:with|using|via|to|for)\s*[a-z].{{1,22}}|(?:the|your|my|this)\s*[a-z].{{1,22}}))?"
                     rf"|(?:place|submit)\s*(?:your|my|an|the)?\s*(?:order|payment)(?:\s*now)?|(?:confirm|complete|finish|finalize|authori[sz]e|approve|make)\s*(?:your|my|a|the)?\s*{_DEAL}"
                     r"|buy\s*(?:it\s*|.{1,10}\s)?now(?:\s*with\s*.{2,20})?|start\s*(?:my\s*|your\s*)?(?:paid\s*)?(?:subscription|membership)|buy\s*\d+\s*items?|buy\s*(?:with|using)\s*.{2,20}|purchase(?:\s*now)?|subscribe(?:\s*(?:now|monthly|yearly|annually))?|renew\s*(?:now|subscription|membership|plan|domain|licen[sc]e)|donate\s*now"
                     r"|(?:transfer|withdraw|wire|send|remit)\s*(?:money|funds|payment|cash)(?:\s*(?:now|to\s*.{2,24}))?|(?:transfer|withdraw)(?:\s*now)?|top\s*up(?:\s*now)?|recharge(?:\s*now)?)", re.I)
_PRICED_EN = re.compile(rf"{_YES}(?:pay|buy|purchase|donate|give|tip|top\s*up|recharge|reload|renew|subscribe|send|transfer|withdraw|bid|order|authori[sz]e)(?:\s*(?:now|for|(?:to|with|using)\s*.{{2,24}}))?", re.I)
_WIPE_EN = re.compile(rf"{_YES}(?:delete|erase|uninstall|wipe|purge|destroy|shred)(?P<what>.{{0,44}})", re.I)
_WIPE_MORE_EN = re.compile(rf"{_YES}(?:empty\s*(?:the\s*)?(?:trash|recycle\s*bin|bin|junk|spam)(?:\s*now)?|clear\s*(?:all\s*)?(?:my\s*|your\s*)?(?:browsing\s*|chat\s*|search\s*and\s*)?(?:data|history|chats?|conversations?|everything|messages|storage|site\s*data)"
                           r"|factory\s*reset|reset\s*(?:this|your|my)?\s*(?:pc|mac|phone|device|iphone|ipad|to\s*factory.*)|format\s*(?:disk|drive|sd\s*card|volume|partition)|(?:close|terminate|deactivate)\s*(?:my|your|this)?\s*account"
                           r"|drop\s*(?:table|database|collection|schema)|remove\s*(?:account|app|device|member|user|friend|contact|collaborator)s?|disband.{0,20})", re.I)
_THING_EN = re.compile(r"(?:d|r|s|rs|er|ers)(?![a-z]).*|d(?:items?|files?|messages?|mail|photos|posts?|notes?|chats?)"
                       r"|\s*(?:key|(?:blank\s*|empty\s*|duplicate\s*|this\s*|table\s*|sheet\s*)*(?:rows?|columns?|cells?|lines?|words?|characters?|spaces?|(?:page|line|section)\s*breaks?)|duplicates|hyperlinks?|formatting|confirmation|permissions?|polic(?:y|ies)|settings?|options?|protection|mode|logs?|instructions?)"
                       r"|\s*(?:after|before|when|if|until|on|in|via|by|or)(?![a-z]).*|.*(?:how\s*to|guide|tutorial|explained)", re.I)


def _plain(name: str) -> Tuple[str, bool]:
    """去掉金额、数量、括号、快捷键、图标 → (剩下的字, 有没有写着多少钱)。"""
    s = _KEYS.sub(" ", unicodedata.normalize("NFKC", str(name or "")))
    s = "".join(" " if unicodedata.category(c) in ("So", "Sk", "Co", "Cn", "Cs", "Cf", "Cc", "Zs", "Zl", "Zp") or c in "→←↵⏎×✕" else c for c in s if not "\ufe00" <= c <= "\ufe0f")
    priced = bool(_MONEY.search(s))
    s = _SUM.sub(" ", _MONEY.sub(" ", s)) if priced else s
    bare = _BRACKET.sub(" ", s)
    s = _COUNT.sub(" ", bare if re.search(rf"[a-z{_HAN}]", bare, re.I) else s)
    s = re.sub(rf"(?<=[{_HAN}])\s+(?:del|delete|enter|return|esc|[a-z]|\d+)$", "", re.sub(r"\s+", " ", s).strip(_EDGE), flags=re.I)
    return _SUFFIX.sub("", s).strip(_EDGE), priced


def _zh(s: str, priced: bool, firm: bool = False) -> Optional[str]:
    """一小段中文。firm：前一段说了“确认”“同意”（“同意协议并开通”）。"""
    if _PAY.fullmatch(s) or _PAY_SURE.fullmatch(("确认" if firm else "") + s) or priced and _BUY_PRICED.fullmatch(s):
        return "pay"
    m = _PAY_PRICED.fullmatch(s) if priced else None
    if m is not None and not _NOT_NOW.search(m["who"]) and m["who"][-1] not in "人后":      # “拼单支付 ¥9.9”；“¥9.9 300人付款”不算
        return "pay"
    m = _PAY_FIRM.fullmatch(s)
    if m is not None and (firm or priced or "全部" in m["firm"] or re.search(_FIRM, m["firm"]) or re.match(r"使?用|通过", s[m.end("firm"):])) and not re.search(r"(?:方式|说明|记录|设置|权限|条件|流程|须知|指南|教程|功能|中心|通知|提醒)$", s):
        return "pay"
    m = _WIPE_FIRST.fullmatch(s)
    if m is not None:
        what, clears = m["what"].strip(_EDGE), "清空" in m["v"]
        if m.start("v") == 0 or not _NOT_NOW.search(s[:m.start("v")]):
            return None if _THING.fullmatch(what) or (_BOX if clears else _SMALL).fullmatch(what) and "所选" != what else "delete"
    m = _WIPE_LAST.fullmatch(s)
    return "delete" if m is not None and not _NOT_NOW.search(m["who"] or "") else None


def _en(s: str, priced: bool) -> Optional[str]:
    s = re.sub(r"\s*(?:for|of|at|-|:)$", "", s, flags=re.I) if priced else s
    if _PAY_EN.fullmatch(s) or priced and _PRICED_EN.fullmatch(s):
        return "pay"
    m = _WIPE_EN.fullmatch(s)
    return "delete" if m is not None and not _THING_EN.fullmatch(m["what"].rstrip()) or _WIPE_MORE_EN.fullmatch(s) else None


def pieces(name: str) -> List[str]:
    """两个动作连着写的拆开：“保存并发送” → 保存、发送。"""
    return [x for x in (p.strip(_EDGE) for p in _JOIN.split(_plain(name)[0])) if x]


def kind(name: str, title: str = "") -> Optional[str]:
    """按下去是 pay（付钱、转账、下单）还是 delete（删掉、清空、注销）；都不是返回 None。title：窗口标题。"""
    if not name or len(name) > 4 * LONGEST:
        return None
    if _TITLED.match(name.strip()):
        return None
    s, priced = _plain(name)
    said, _, value = s.partition(":")
    if value and (len(said) > 4 or not kind(said)):      # “删除状态：审核中”：说的是冒号后面那几个字
        s = value.strip(_EDGE)
    if not s or len(s) > LONGEST or _ASKS.search(s):
        return None
    if re.fullmatch(r"subscribe", s, re.I) and not priced and re.search(r"youtube|bilibili|哔哩|podcast|播客", title, re.I):      # 关注一个频道，不花钱
        return None

    def one(p: str, firm: bool = False) -> Optional[str]:
        return _zh(re.sub(r"\s+", "", p), priced, firm) if re.search(f"[{_HAN}]", p) else _en(p, priced)
    got, firm = None, False
    for p in [s] + (pieces(name) if _JOIN.search(s) else []):
        got = got or one(p, firm)
        firm = bool(re.search(r"同意|确认|阅读", p))
    if got:
        return got
    parts = s.split(" ")      # 隔开写的几段字（“已选 3 项　删除”）：头尾哪一段是都算。后面接着“方式”“记录”的不算
    if 2 <= len(parts) <= 4 and re.search(f"[{_HAN}]", s):
        whole = "".join(parts)
        for p, rest in ((parts[-1], ""), (parts[0], "".join(parts[1:]))):
            if len(p) > 1 and re.search(f"[{_HAN}]", p) and (k := one(p)) and not (rest and (_THING.fullmatch(rest) or _NAMED.match(rest))) and not _NOT_NOW.search(whole[:-len(p)] if not rest else ""):
                return k
    return None


_NAMED = re.compile(r"方式|记录|历史|说明|密码|码|宝|中心|设置|时间|金额|状态|渠道|成功|失败|详情|管理|协议|通知|凭证|服务|功能|页|线")

__all__ = ["kind", "pieces"]
