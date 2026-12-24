"""收不回来的事有哪些：付钱、下单、发出去、删掉、注销……中英文都算。只有这一份，两处都用它：
光念一个名字时，这类按钮不替他点（spot.bare_label）；模型翻出来的口令里有这类事，他原话里没说就不认（reword.read）。

英文按整个词认：“Payments guide”“Sender”“Postman”不算。只用标准库。
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, Set, Tuple

# 哪一类：(按钮上、口令里的中文, 英文整词, 他嘴上还会怎么说)
_KINDS: Dict[str, Tuple[str, str, str]] = {
    "pay": (r"付款|支付|付费|付钱|缴费|交费|买单|结账|结算|充值|打赏|续费|打款", r"pay(?:\s?now)?|check\s?out|top\s?up|recharge|donate", r"付|交钱|充钱|充[一二三四五六七八九十百\d]"),
    "buy": (r"购买|立即买|马上买|去买|抢购|订购|下单|提交订单|确认订单|开通|订阅(?!号|内容|列表|源|中心|管理|页)|投币", r"buy(?:\s?now)?|purchase|(?:place\s?(?:my\s|your\s|an\s)?)?order(?:\s?now)?(?!\s?(?:history|details?|status|list|by\b|number|id\b))|subscribe", r"买(?!单)|投.{0,3}币"),
    "refund": (r"退款|退货|退订|退票", r"refund|unsubscribe", r"把.{0,8}退(?:了|掉)"),
    "cancel": (r"取消(?:订单|预订|预约|订阅|会员|续费|报名|申请)|撤单", r"cancel\s(?:(?:my|the|this|your)\s)?(?:order|subscription|booking|reservation|plan|membership)", r"取消"),
    "transfer": (r"转账|汇款|转出|提现", r"transfer|withdraw", r"转.{0,6}[钱块元]|汇"),
    "send": (r"发送|群发|发出去?|发给|寄出|转发", r"send", r"发(?!现|生|票|明|展|音|烧|型|呆|布|表|帖)"),
    "post": (r"发布|发表|发帖|投稿", r"post|publish|tweet", r"发(?!现|生|票|明|展|音|烧|型|呆|送|给)"),
    "submit": (r"提交|交卷", r"submit|hand\s?in", r"交(?:了|上去|掉)"),
    "delete": (r"删|清空|清除|抹掉|移除|移出|丢弃|舍弃|销毁|粉碎|格式化|重置|恢复出厂|不保存|放弃|扔掉|扔到|移到(?:回收站|废纸篓|垃圾桶)|覆盖|替换全部|全部替换|下架",
               r"delete|remove|erase|wipe|discard|clear|reset|destroy|trash|overwrite|replace\sall|archive\sall|drop(?![\s-]?down)|revert|unpublish|empty\s(?:the\s)?bin|move\sto\sbin|don'?t\ssave", r"去掉|扔|丢掉|盖掉|全.{0,3}(?:替换|换成)|清(?:了|掉|一下)"),
    "leave": (r"解散|退群|退出群|踢出|踢了|解绑|解除(?:绑定|好友|关系|关联|合约)|结束(?:会议|通话)|离开会议|挂断", r"disband|dissolve|leave|kick|unlink|unbind|end\s(?:meeting|call)|hang\s?up", r"踢|挂了|挂掉|退会"),
    "uninstall": (r"卸载", r"uninstall", r"卸"),
    "logout": (r"注销|登出|退出(?:登[录陆]|账号|帐号|账户)", r"log[\s-]?out|log[\s-]?off|sign[\s-]?out", r"下线|退出|退登"),
    "quit": (r"退出(?!登[录陆]|账号|帐号|账户|群)", r"quit|exit", r"退(?!款|货|订|票|后|回|休|群)|关(?!于|注|系|键|心|联|节|卡|怀)"),
    "power": (r"关机|重启|重新启动|睡眠|休眠|待机|关(?:掉|闭|了|上)?(?:这台|整个)?(?:电脑|主机|系统)(?!的?(?:声|静|屏|亮|蓝|通知|提示))|(?:电脑|主机)(?:给我|都|直接)?(?:关|重启)(?!.{0,3}(?:声|静|屏|蓝))",
              r"shut[\s-]?down|restart|reboot|power\s?off|sleep|hibernate", r"重开|睡"),
    "confirm": (r"确认|确定", r"confirm", ""),
    "agree": (r"同意|接受|授权|允许|信任", r"agree|accept|authori[sz]e|allow|approve|grant|trust", ""),
    "call": (r"拨打|拨号|呼叫|回拨|接听|打电话|语音通话|视频通话", r"call|dial|answer", r"接|打(?:个|给|过去|一下)?.{0,6}(?:电话|语音|视频)|拨"),
    "block": (r"拉黑|屏蔽|举报|黑名单", r"block|report\s(?:user|spam|abuse|post)", ""),
    "close": (r"关闭|全部关", r"close|turn\s?off", ""),
    "cut": (r"断开|停止共享|停用|禁用|断网", r"disconnect|stop\ssharing|deactivate|disable", r"断|停"),
    "merge": (r"合并请求|强制推送", r"merge\s(?:pull\srequest|branch|into\b)|force[\s-]?push", r"合并|强推|(?<![A-Za-z])merge(?![A-Za-z])"),
    "recall": (r"撤回", r"recall|unsend", ""),
}
_WORD = r"(?<![A-Za-z])(?:{})(?![A-Za-z])"
_MADE = {k: re.compile(zh + "|" + _WORD.format(en), re.I) for k, (zh, en, _) in _KINDS.items()}
_SAID = {k: re.compile("|".join(x for x in (zh, _WORD.format(en), more) if x), re.I) for k, (zh, en, more) in _KINDS.items()}
# 认字常把空格丢了：“DeleteAccount”“SignoutofGitHub”。打头的是它，后面接着另一个词才算（“Sendersettings”不算）
_GLUED = {k: re.compile(rf"(?i:{en})(?=$|[A-Z]|(?:of|all|this|the|my|your|from|to|and|now|it|account)(?:[A-Za-z]|$))") for k, (_, en, _) in _KINDS.items()}
_APART = re.compile(r"(?<=(?<![A-Za-z])[A-Za-z]) (?=[A-Za-z](?![A-Za-z]))")
# 字面上有那个词，说的却是一页记录、一个软件：“购买记录”“提交记录”“支付宝”
_JUST_A_PAGE = re.compile(r"支付宝|(?:购买|付款|支付|充值|缴费|退款|转账|提现|提交|发布|下单|结算)(?:记录|历史|须知|说明|指南|攻略|方式)|"
                          r"有关|相关|开关|公关|海关|机关|没关系|无关|出发|开发|沙发|头发|自发|(?:收|寄)发室")
# “先别删”“不要发”：说了这个词，意思正相反
_NOT = re.compile(r"(?:别|甭|勿|不要|不用|不想|不许|先不|没让|没叫|don'?t|do not|never)[^的，,。]{0,3}$", re.I)
_CLOSE = re.compile(r"关(?!于|注|系|键|心|联|节|卡|怀|机)|(?<![交分刀开])叉(?!车|子|路|口|开)|退(?!款|货|订|票|后|回|休|群)|不要了|不看了|不用了|(?<![A-Za-z])(?:close|quit|exit)(?![A-Za-z])", re.I)

_sets = lambda *combos: frozenset(frozenset(c.split("+")) for c in combos)      # noqa: E731
_SHUTS_MAC = {"window": _sets("cmd+w", "shift+cmd+w", "alt+cmd+w", "alt+shift+cmd+w"), "app": _sets("cmd+q", "alt+cmd+q"),
              "force": _sets("alt+cmd+esc", "alt+shift+cmd+esc", "shift+cmd+q", "alt+shift+cmd+q")}
_SHUTS = {"window": _sets("alt+f4", "ctrl+w", "ctrl+f4", "ctrl+shift+w"), "app": _sets("ctrl+q", "ctrl+shift+q"), "force": _sets("ctrl+alt+backspace", "ctrl+alt+esc")}
_DELETES_MAC = _sets("cmd+backspace", "cmd+delete", "alt+cmd+backspace", "alt+cmd+delete", "shift+cmd+backspace", "shift+cmd+delete")
_DELETES = _sets("delete", "shift+delete", "ctrl+d")

_RUNS = re.compile(r"\.(?:exe|bat|cmd|com|msi|msix|appx|ps1|vbs|js|jar|sh|bash|zsh|command|app|scr|lnk|reg|pkg|dmg|deb|rpm|appimage|run|py|scpt|workflow|hta|wsf|cpl|url|webloc)\s*$", re.I)
_RUNS_KIND = re.compile(r"^(?:应用程序(?!扩展)|应用$|windows\s?(?:批处理|安装程序|installer|powershell)|(?:unix\s?)?可执行|安装(?:包|程序)|磁盘映像|快捷方式|application$|shortcut|disk\s?image)|脚本|script", re.I)


def shuts(keys: Iterable[str], mac: bool, files: bool = False) -> str:
    """这个组合键按下去等于关掉、删掉什么：window 窗口或标签页，app 整个软件，force 强制结束或注销，files 删文件（files：眼前是文件管理器）。都不是返回空串。"""
    k = frozenset(keys)
    if files and k in (_DELETES_MAC if mac else _DELETES):
        return "files"
    return next((what for what, sets in (_SHUTS_MAC if mac else _SHUTS).items() if k in sets), "")


def runs(name: str, row: Iterable[str] = ()) -> bool:
    """文件管理器里双击它是不是会跑起来：看扩展名；扩展名藏着时看同一行写的类型。"""
    return bool(_RUNS.search(re.sub(r"\s", "", str(name or "")))) or any(_RUNS_KIND.search(str(t).strip()) for t in row)


def _says(words: re.Pattern, said: str) -> bool:
    return any(not _NOT.search(said[:m.start()]) for m in words.finditer(said))


def kinds(text: str) -> Set[str]:
    """这几个字里有哪几类收不回来的事；没有就是空的。"""
    s = _JUST_A_PAGE.sub(" ", str(text or ""))
    one = _APART.sub("", s)      # “S i g n o u t”：认字有时一个字母一个字母地出来
    glued = [w for w in re.findall(r"[A-Za-z]+", one) if len(w) >= 10] if one != s or re.search(r"[A-Za-z]{10}", s) else []
    return {k for k, words in _MADE.items() if words.search(s) or any(_GLUED[k].match(w) for w in glued)}


def wants(kind: str, said: str) -> bool:
    """他自己的话里说没说要做这一类事。close 是关窗口、关标签页。"""
    return _says(_CLOSE if kind == "close" else _SAID[kind], _JUST_A_PAGE.sub(" ", str(said or "")))


def unsaid(made: str, said: str) -> Set[str]:
    """made 里收不回来、而他原话 said 里没说过的那几类。"""
    return {k for k in kinds(made) if not wants(k, said)}


def only_named(said: str) -> bool:
    """光念了这么个按钮的名字（“结账”“Delete”），没说要点它。"""
    s = str(said or "").strip()
    return 0 < len(re.sub(r"[\W_]+", "", s)) <= 14 and bool(kinds(s)) and not re.search(r"[点按选把帮给我请你它]|了|掉|一下|这个|那个", s)
