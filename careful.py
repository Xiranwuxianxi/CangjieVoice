"""会让他丢东西的吩咐（关窗口、退软件、删、清空、发出去），听着有一点不对劲，就先问一句短的再做。纯标准库，不问模型，不到一毫秒。

- ask：这句照做会不会让他丢东西、收不回来；会就给出该问的那句，不会是空串；
- plain：说得清清楚楚：开口就是这件事，也说了是哪个。不是从长句里抠出来的，也不是光秃秃一个“关了吧”；
- yes / no：问完以后，他点头了没有。

有没有不对劲，由 server.py 看：声音不像在用的人、电脑正在放声音、字没听准、刚有人在旁边聊天。
“撤销”弄得回来的（收起、切换、放大）不归这里管，照做就是。
"""
from __future__ import annotations

import re
import threading

import attention
import callname
import power

WAIT_S = 20.0          # 问完等他点头的时间
_END = re.compile(r"[\s，,。.、！!？?；;~～…]+$")
_CUT = re.compile(r"[，,。；;！!？?\n]+\s*|(?<=[\u4e00-\u9fff]{3})\s+(?=[\u4e00-\u9fff]{3})")
_SOFT = re.compile(r"^(?:(?:[嗯呃额啊哦诶欸哎喂]|那个(?=[，,\s])|就是|好了?|行了?|对了?|ok|那就|那(?=[，,\s])|然后|现在|麻烦|劳驾|请|[你您]|帮我|给我|替我|帮忙|直接|赶紧|快点?|马上|立刻|顺便|先|再|都|就)[，,\s]*)+(?=\S{2})", re.I)
_OFF = r"(?:关(?:闭|掉|了|上|一下)|关(?=微信|qq|浏览器|窗口|标签|网页|软件|机)|退(?:出|掉|了|$)|叉掉|点.{0,8}叉$|删(?:除|掉|了|去|干净)?|清(?:空|除|掉|干净|理|一清)|抹掉|去掉|扔(?:掉|了)|卸(?:载|掉|了)|注销|结束(?:掉|进程|任务)?|解散|踢(?:了|掉|出去)|关机|重启|取消.{0,6}(?:订单|会员|订阅|预约)|(?:订单|会员|订阅|预约).{0,6}取消|quit|close|delete|exit|uninstall|kill)"
# 关的是声音、灯光、开关这类，再开就是；退的是全屏、放映，退完东西都在
_BACK = re.compile(r"退.{0,6}(?:全屏|放映|播放模式|预览|分屏|截图|选择|编辑|模式)|^(?!.*(?:退|删|清|卸|播放器|软件|程序|应用|窗口|标签|网页|页面)).*(?:声音|音量|静音|音乐|歌|弹幕|字幕|蓝牙|wi-?fi|无线网?|热点|网络|勿扰|(?:深色|浅色|夜间|暗色|护眼|飞行|专注|省电|编辑|阅读|大纲|选择|画中画)模式|自动\S{1,6}|闹钟|提醒|倒计时|定时|麦克风|摄像头|共享|录屏|投屏|输入法|大写|悬浮窗|通知|"
                   r"收音|键盘灯|背光|循环|单曲|倍速|倒放|翻译|格式|加粗|下划线|斜体|颜色|底色|高亮|边框|筛选|冻结|排序|空格|标点|勾选?|全屏|放映|播放|预览|分屏|选中|搜索框|全选|置顶)")
_TEXT = re.compile(rf"^(?:在.{{1,8}})?(?:输入(?!框|法)|打字|打上|写上|写(?:一|个|封|段|篇|下)|填|搜|查|百度|谷歌|找|翻译|朗?读|念|记(?:一下|住|下)|提醒|播放|打开|切|看)")
_WORDS = re.compile(r"^(?:在.{1,8})?(?:输入(?!框|法)|打字|打上|写上|写(?:一|个|封|段|篇|下)|填|搜|查|百度|谷歌|翻译|朗?读|念|记(?:一下|住|下)|提醒)")
_SEND = re.compile(r"^(?:把.{1,24}?|.{0,12}?)(?:(?:给|跟|向|回复?|通知|告诉|转告)(?!我[讲说念读]).{1,14}?(?:发|回|说|讲(?!讲|解|课|题|道理|个?(?:故事|笑话|段子)))|(?:转?发|寄|回)(?:给|出去|过去|送|吧$|了吧?$)|回复(?=.{2})|提交|发布|群发|点?发送|发(?:一?[条个封句份]|消息|微信|邮件|短信))|\b(?:send|submit|reply)\b", re.I)
_NOT_YET = re.compile(r"(?:别|不要|不用|不许|先不|甭)(?:给我|再|急着|先)?(?:把.{0,10})?(?:关|退|删|清|发|卸)|(?:怎么|为什么|如何|能不能不|有没有)")
_GO = re.compile(_OFF, re.I)
# 只说了动作没说是哪个
_PLAYS = re.compile(r"视频|音乐|歌|电影|电视剧|直播|播放|这[集部首个]?(?:片|剧)|正在放|bilibili|b站|抖音|优酷|爱奇艺", re.I)      # 要关的正是在响的那个：有声音才对，不算不对劲
_BARE = re.compile(rf"^(?:把|将)?(?:它们?|这个|那个|这些|那些|这|那|东西|全部|所有的?|都|全都?|一下|给我|再)*(?:{_OFF}|发(?:送|出去|过去|给(?:他|她|你|我)们?)?|撤回|提交)(?:它们?|这个|那个|掉|了|吧|啊|呀|呗|都|一下|出去|过去|算了|{_OFF}|[，,\s])*$", re.I)
_LONG = 30             # 一句话比这还长，关、删只是其中几个字：多半是从一大段话里抠出来的


def levels() -> dict:
    """{软件: (在不在出声, 多大声)}。只看一眼系统的记录，不录音。"""
    from desktop import media
    return media.audio_levels() or {}


def playing(read=levels, wait: float = 0.2) -> bool:
    """电脑此刻在不在放声音。只是听歌的不算：歌里冒不出一句“把微信关了”，不值得句句都问。系统答得慢就不等了，当作没有。"""
    from desktop import media
    got: list = []
    t = threading.Thread(target=lambda: got.append(read()), name="levels", daemon=True)
    t.start()
    t.join(wait)
    return any(on and peak >= 0.002 and not (media._MUSIC.search(name) or "音乐" in name) for name, (on, peak) in (got[0] or {}).items()) if got else False


def _bits(text: str) -> list:
    """开头叫它的那一声、语气词去掉，按停顿分成几小句。"""
    s = str(text or "").strip()
    s = callname.drop(s) if callname.current() else s
    for pat in (attention._NAME, attention._PC_CALL):
        s = pat.sub("", s, count=1)
    s = _SOFT.sub("", s)
    return [b for b in (_SOFT.sub("", _END.sub("", p)) for p in _CUT.split(s)) if b and (len(b) > 1 or _GO.match(b))]


def _loses(bit: str) -> bool:
    """这一小句会不会让他丢东西、收不回来。"""
    if _NOT_YET.search(bit):
        return False
    if _SEND.search(bit) and not re.match(r"发(?:现|生|展|音|型)|把.{1,12}发我", bit):
        return True
    return not _TEXT.match(bit) and not _BACK.search(bit) and _GO.search(re.sub(r"关(?:注|于|联|键|系|心|卡|头)|(?:开|相|有|无|海|机|公|难)关|退(?:回|到|款|货|休)|清(?:楚|单|晰|华|明)|删减|发票", "", bit)) is not None


def _which(text: str) -> tuple:
    """(第几小句会丢东西, 那一小句)；没有就是 (-1, "")。要写、要搜、要记的内容里有“删”字不算。"""
    bits = _bits(text)
    if bits and _WORDS.match(bits[0]) and not _SEND.search(bits[0]):
        return -1, ""
    return next(((i, b) for i, b in enumerate(bits) if _loses(b)), (-1, ""))


def ask(text: str) -> str:
    """该问他的那句：“要关掉微信吗？”。不是会丢东西的吩咐就返回空串。关机、重启原来就会先问，不归这里。"""
    if power.parse(text):
        return ""
    i, bit = _which(text)
    if i < 0:
        return ""
    s = re.sub(r"(?:吧|啊|呀|呗|啦|哦|嘛|得了|算了)+$", "", bit)
    s = re.sub(r"^(?:要|我想要?|我要|能不能|可以|可不可以)", "", s)
    if _BARE.match(s) and not _SEND.search(s) and re.match(r"^(?:把|将)?(?:它|都|全都?|给我|再|一下)*(?:关|退)", s):
        s = "退出眼前这个" if "退" in s else "关掉眼前这个"
    s = re.sub(r"(?<=[关退删清卸])了?$", "掉", s)
    s = s if re.match(rf"(?:把|将|在|给|跟|向|用|从|{_OFF}|发|回|转|提交|取消|点|群|send|reply|submit)", s, re.I) else "把" + s      # “浏览器关了吧” → “要把浏览器关掉吗？”
    return f"要{s if len(s) <= 18 else s[:17] + '…'}吗？"


def plain(text: str) -> bool:
    """说得清清楚楚：头一小句就是这件事，说了是哪个，后面顶多补一句为什么。"""
    i, bit = _which(text)
    if i != 0 or _BARE.match(bit) or re.search(r"^(?:的话|如果|要不|要是|是不是)|^(?:我.{0,3}[说讲])?[他她].{0,6}把|昨天(?!的)|(?:以后|之后|要是|如果|的话|完了?).{0,12}(?:就|再)", bit):
        return False
    return _SEND.search(bit) is not None or len(_END.sub("", str(text))) <= _LONG


def doubts(text: str, *, called: bool = False, near: bool = False, crowd: bool = False, voice: str = "", sound: bool = False, heard: bool = True, faint: bool = False) -> str:
    """这句该先问一声才做的（会丢东西、改它的名字），有哪几样不对劲（空格隔开）；清清楚楚的是空串。

    called：叫了它名字；near：接着它刚办的事、刚问的话说的；crowd：旁边刚有人在聊天；voice：声纹听出来是谁（known / stranger / unsure，没登记过是空的）；
    sound：电脑正在放声音；heard：字都听准了；faint：听着像是对它说的，又拿不太准（attention.FIRM）。认得出是他的声音，就不怕是电脑放的；拿不准是谁不算不对劲，不然登记过的人句句都要被问。"""
    out = {"voice": voice == "stranger", "sound": sound and voice != "known" and not called and not (_PLAYS.search(text) and plain(text)), "heard": not heard, "faint": faint, "chat": crowd and not called, "cut": not (called or near or plain(text))}
    return " ".join(k for k, v in out.items() if v)


_YES = re.compile(rf"^(?:(?:对|是|嗯+|好|行|可以|没错|确定|确认|要|当然|赶紧|快|直接|就|帮我|给我|把?它|都|全|不用保存|不(?:用)?存)[的了啊呀吧，,\s]*)*(?:(?:{_OFF}|发(?:送|出去|吧|了|过去)?|关|退|清|做|弄|改|搜|点|提交)(?:它|掉|了|吧|啊|呀|出去|过去|一下|[，,\s])*)*$", re.I)
_NO = re.compile(r"^(?:不(?!用保存|用存|存|错)|别|没(?!错|事[，,]?[关删])|算了|取消|先不|先别|等|停|no\b)", re.I)


# 答的话里点了名要做什么的：(答的话里有, 问的那句里也得有)。“对”“弄吧”“不用保存”没点名，跟什么都配得上
_SAME = tuple((re.compile(a, re.I), re.compile(b, re.I)) for a, b in (
    (r"关\s*(?:掉|了)?(?:电脑|机)", r"关\s*(?:掉|了)?(?:电脑|机)"), (r"重启|重新启动", r"重启|重新启动"), (r"注销", r"注销"), (r"锁屏|睡眠|休眠", r"锁屏|睡眠|休眠"),
    (r"关(?!\s*(?:掉|了)?(?:电脑|机))|退|叉|结束|quit|close", r"关|退|叉|结束|断开?|停|quit|close|exit"),
    (r"删|清(?!楚)|扔|丢|抹|卸|去掉|delete", r"删|清|扔|丢|抹|卸|去掉|不要|回收站|废纸篓|解散|踢|delete|uninstall"),
    (r"发(?!现)|提交|send|submit", r"发|提交|回复|寄|send|submit|reply"), (r"搜", r"搜|查|找"), (r"点(?!头|儿)", r"点|按|选|播|放|开|进|切|找|搜"), (r"改", r"改|换"),
    (r"打开|^开|播", r"开|播|放|点|进|切|找|看"), (r"整理|收拾|归类", r"整理|收拾|归|分")))


def fits(text: str, asked: str) -> bool:
    """他答的和我问的是不是同一件事。asked：问的那句，后面可以接上他原来的话。问“要关掉微信吗”，答“清空”“关机”“发吧”，说的是另一件。"""
    s, asked = str(text or ""), re.sub(r"[^，。？?]*会丢", "", asked)      # “没保存的东西会丢”是提醒，问的不是丢东西
    return all(b.search(asked) for a, b in _SAME if a.search(s))


def yes(text: str, asked: str = "") -> bool:
    """他点头了没有。asked：问的是哪句，给了就得是同一件事；没给的，关机、重启也不当成点头。"""
    s = _END.sub("", str(text or "").strip())
    return 0 < len(s) <= 12 and _NO.match(s) is None and _YES.match(s) is not None and (fits(s, asked) if asked else not power.parse(s))


def bare(text: str) -> bool:
    """只说了个会丢东西的动作，没说是哪个：“清空”“删掉吧”“发吧”。"""
    i, bit = _which(text)
    return i == 0 and _BARE.match(bit) is not None


def in_front(text: str) -> bool:
    """说的是眼前这个（“关掉它”“把这页关了”“删掉”），不是点了名的：点头之前眼前换了，就不是那个了。"""
    bit = _which(text)[1]
    return bool(bit) and (_BARE.match(bit) is not None or re.search(r"这|当前|眼前|现在|它|选中|窗口$|标签|网页|页面", bit) is not None)


def acts(text: str) -> bool:
    """点头的时候把要做的也说出来了：“关吧”“对，删掉”。"""
    return re.search(r"[关退删清卸发改搜点叉]", str(text or "")) is not None


def no(text: str) -> bool:
    s = _END.sub("", str(text or "").strip())
    return len(s) <= 12 and _NO.match(s) is not None
