"""极速流式语音直连大脑（0.6s 级首字开口 + 0-LLM 秒开桌面/打字/填表/礼貌回应）。

核心降延迟路径（全部标准库，Win / macOS / Linux 通用）：
1. 本地 0-LLM 秒回快通道：礼貌寒暄（0ms 缓存）、打开/切换软件、语音打字/替换/清空、自动填表（<25ms），不进大模型；
2. 持久化 HTTPS Keep-Alive 连接池（复用 TCP+TLS，省 300–450ms 握手）；
3. 默认关闭慢思考（enable_thinking=False + thinking={"type":"disabled"}），彻底消除 1.5–2.5s 隐藏 CoT 空等；
4. 边生成边按气口分句推送到 CangjieVoice `/say (wait=false)`：首句 4–20 字一到立刻合成发声，总延迟压缩到 ~0.6–0.8s；
5. 硬滑动历史窗口（默认保留最近 12 轮），高强度连聊上百轮也不会越聊越慢。

用法：
  av chat                                   # 自动复用本机配置的极速模型（如 bailian deepseek-v4.1-flash-1214）
  av chat --model deepseek-v4.1-flash-1214 --base-url https://...
  av chat --once "你好你好"                 # 单轮压测（打印首字/首句/总耗时）
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import functools
import http.client
import inspect
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import asr_names  # noqa: E402
import attention  # noqa: E402
import callname  # noqa: E402
import heard  # noqa: E402
import memory as mem  # noqa: E402
import settings_store  # noqa: E402
import calc  # noqa: E402
import careful  # noqa: E402
import coder  # noqa: E402
import converse  # noqa: E402
import dictation  # noqa: E402
import filejobs  # noqa: E402
import filetalk  # noqa: E402
import finder  # noqa: E402
import habits  # noqa: E402
import interject  # noqa: E402
import kept  # noqa: E402
import manners  # noqa: E402
import pc  # noqa: E402
import power  # noqa: E402
import quota  # noqa: E402
import reminders  # noqa: E402
import reword  # noqa: E402
import steward  # noqa: E402
import usage  # noqa: E402
from desktop import chat as chatting  # noqa: E402
from desktop import draft, everyday, guard, hush, longjob, roll as rolling, seek  # noqa: E402
from desktop.deepseek import DeepSeekConfig, DeepSeekFlashPlanner, KeepAliveTransport, frame_image, iter_sse  # noqa: E402
from desktop.model_adapter import ThinkTagFilter  # noqa: E402
from desktop.protocol import ExecutionMode, Platform  # noqa: E402
from desktop.samehost import open_url  # noqa: E402

DEFAULT_SYSTEM_PROMPT = (
    "你正在和用户实时通电话。像真人朋友一样自然干脆地回应：\n"
    "- 简单闲聊或确认只用 1 句（8–25 字），直接先给结论，不要铺垫和废话；\n"
    "- 复杂问题控制在 1–2 句核心要点，口语化，绝不用 Markdown、列表、代码块、链接或长路径；\n"
    "- 用户道谢、打招呼或道别时简短自然地礼貌回应。未实际执行操作不得声称消息已发送，也不得编造权限或鼠标连接故障。"
    "用户说没看见、没发出去或没生效时，绝不要犟嘴说我这边显示已发送成功或让用户刷新，必须诚实承认并说明马上去核查。"
    "不要凭空声称无法操作页面或点击视频；操作结果必须以实际执行为准。"
)

EXIT_RE = re.compile(r"^(?:结束语音|退出语音(?:模式)?|挂了吧|先挂了|关闭语音(?:对话)?)$")
QUIT_RE = re.compile(r"^(?:那|请|帮我)?(?:把?你自己(?:给)?(?:关(?:掉|闭|了|上)?|退出)|(?:关掉|关闭|关了|退出)(?:你自己|仓颉|cangjie\s*voice|语音助手|(?:这个)?悬浮[窗球])|你(?:可以)?(?:退出|退下|关掉自己)|你?自我关闭|(?:你)?自己(?:关掉|退出)|关(?:闭|掉)自己)(?:吧|了|呀|啊)*$", re.I)
# “把自己关掉”“你先把自己关一下”“我要开会了，你把自己退了吧”：说的是它。中间夹着别的东西（“把自己的窗口关掉”“把自己关在房间里”）、说的是别人的，不是
_ITSELF = re.compile(r"^(?:[^，,他她它咱]{1,14}[，,]\s*(?:你?对?就是你[，,]\s*)?)?(?:你|请|麻烦|那|先|就|可以|能不能|现在|快|再|给我|帮我|\s)*"
                     r"(?:(?:把|将)(?:你?这个助手)?你?(?:自己|自个儿?)(?:先|给我|给|都)*(?:关(?:掉|闭|上|了|一下|停)?|退(?:出|了|掉|一下)|停掉|结束掉)|(?<=你)(?:现在|先|就|能不能|可以)*(?:自己|自个儿?|自行)(?:先|给我|就)*(?:关(?:掉|闭|上|了|一下)|退(?:出|下|了|掉|一下)|下线)|"
                     r"关(?:掉|闭|了)?你?自己|(?<=你先)退下|(?<=你就)退下)(?:一下|就行|吧|了|呀|啊|啦|呗|吗|好吗|行吗)*(?:[，,](?:谢谢|辛苦了?|有事再叫你|我自己[弄来]))?$", re.I)


def quits(text: str) -> bool:
    """叫它把自己关掉。"""
    s = re.sub(r"[。.!！?？\s]+$", "", callname.plain(text))
    return bool(QUIT_RE.match(s) or _ITSELF.match(s) and not _on_its_own(s))


# “你自己关一下”前面带着的话：在叫它、在说为什么（“用完了”“今天就到这儿”），不是在说别的什么东西
_WHY = re.compile(r"(?:嘿|嗨|喂|哎|诶|欸|哦|嗯|啊)*(?:仓颉|助手|电脑|那个|这样|ok|okay)?|.*(?:了|我|咱|要|到|好|行|不|没|别|谢|辛苦|吧|先).*", re.I)
_A_THING = re.compile(r"窗口?|弹[窗框]|对话框|标签|网页|页面|[这那]一?[页个些](?=.)|软件|程序|应用|浏览器|播放器|视频|音乐|文档|表格|文件|广告|它")


def _on_its_own(s: str) -> bool:
    """“微信，你自己关一下”“那个弹窗，你自己关掉”：逗号前面说的是哪样东西，叫它去关那个，不是叫它退出自己。“把自己关掉”说死了是它，不算。"""
    from desktop import apps
    head, _, rest = re.sub(",", "，", s).partition("，")
    if not rest or re.search(r"(?:把|将)(?:你?这个助手)?你?自[己个]|(?:关|退出|停)(?:掉|闭|了)?你?自己", s):
        return False
    return _WHY.fullmatch(head) is None or _A_THING.search(head) is not None or any(len(k) > 1 and k in head.lower() for k in (*apps.APP_ALIAS_TABLE, *apps.SITE_ALIASES))


FIRST_CLAUSE_BREAK = re.compile(r"[，。！？；：,!?;:\n]")
NEXT_CLAUSE_BREAK = re.compile(r"[。！？!?；;\n]")
SOFT_CLAUSE_BREAK = re.compile(r"[，,、：:]")
_COURTESY_THANKS = re.compile(
    r"^(?:(?:好的?|行|不用了?|没事了?|算了|不需要了?|可以了?)\s*[，,、。]?\s*)?"
    r"(?:谢谢(?:你|您)?(?:啦|哈|啊|哦|了|呀)?|多谢(?:啦|了)?|非常感谢|太感谢了?|感谢(?:你|啦)?|辛苦了?|麻烦(?:你)?了?|"
    r"thanks?(?:\s+a\s+lot|\s+so\s+much)?|thank\s+you(?:\s+very\s+much|\s+so\s+much)?|thx|appreciate\s+it)$",
    re.I,
)
_COURTESY_HELLO = re.compile(r"^(?:你好(?:呀|啊|吗)?|哈喽|嗨|在吗|在不在|hello|hi(?:\s+there)?|hey(?:\s+there)?)$", re.I)
_COURTESY_BYE = re.compile(r"^(?:拜拜|再见|回头聊|先这样(?:吧|了)?|bye(?:\s*bye)?|goodbye|see\s+you)$", re.I)


BRIEF_MAX = 20      # 动手之后的播报上限（字）：说清做成了什么就行
ANSWER_MAX = 160    # 没动手、是在回答问题：完整说出来，绝不能压成一句“好了”
DIALOGUE_TURNS = 6      # 给桌面规划器看的最近对话轮数
DIALOGUE_TTL_S = 300    # 超过多久的对话不再参考
FRAGMENT_TTL_S = 15     # 没有回应的半句话 / 噪音只参考这么久
BRIEF_ASK_MAX = 60  # 需要用户回答的问句上限：带着候选问，截掉就没法选了
STILL_AT_IT_S = 7   # 干活超过这么久还没吭声，说一句“还在弄”
WRONG_ONE_S = 60    # 打开之后多久内说“不是这个”，算是要换同名的另一个

# 正在动手时又说话：叫停、改口，马上停手；别的话排队，做完手上的接着做
ECHO_S = 1.2          # 正听着窗口时，他说的话等这么久，对一下是不是窗口里放出来的
_GONE = re.compile(r"关(?!注|于|联|键|系|心)|退出|删|清空|注销|锁屏|睡眠|休眠|重启|卸载|还原|\b(?:close|quit|delete|exit)\b", re.I)
_GONE_SAID = re.compile(r"关(?:掉|闭|了|上|一下|机)|关.{0,6}(?:窗|页|标签|软件|程序|灯|声)|退出|退掉|叉掉|删|清空|注销|锁屏|锁定|睡眠|休眠|重启|卸载|还原|\b(?:close|quit|delete|exit|shut)\b", re.I)
_HALT = re.compile(r"(?:(?:停|停下来?|停一下|别动|别弄|别点|别搞|住手|算了|取消|不用|不弄|不要|等等|等一?下|等会儿?|先别[动弄点]?|先等等|stop|wait|hold on|cancel)[了吧啊呀，,。.!！\s]*)+", re.I)
_CHANGE = re.compile(r"^(?:啊|哦|诶|哎|嗯|，|,|\s)*(?:不对|不是|错了|搞错|弄错|点错|换成|改成|我说的是|我是说|我要的是|应该是|不要|别(?!人|的)|先别|停|算了|不[发删付]了|先不[发删付弄]|慢着)")
_NOT_THERE = re.compile(r"没(?:有)?(?:给我)?(?:打开|开|看[到见]|出来|反应|动静|弹出来)|哪儿?呢|在哪[里儿]?[啊呀]?$|看不[到见]")
_YES_DO = re.compile(r"^(?:对|是|是的|嗯+|好|好的|确定|确认|可以|行|没错|关|关吧|关机|重启吧?|清空?|结束|要|要的|保存(?:好)?了)[吧啊呀的了，,。.!！\s]*(?:关吧?|关机|重启)?[吧。.!！\s]*$")
_YES_MORE = re.compile(r"^(?!没事|没关系)(?:(?:对|是的?|嗯+|好的?|可以|行|确定|确认|没错|要)[吧啊呀的，,\s]*)*(?:(?:清空?|删掉?|删了|删除|整理|关机?|关掉?|重启|结束)(?:吧|了|啊|一下)*)?[，,\s]*(?:没事|没关系)?[。.!！\s]*$")
# 撤得回来的（整理、挪文件），答应的话可以随便点：“对，弄吧”“好嘞，都放过去”；删东西得把“删”说出来
_YES_LOOSE = re.compile(r"^(?:(?:对|是的?|好|行|可以|嗯+|没错|要|来|中|成)[吧啊呀的了嘞嘛呗，,。.!！\s]*)*(?:就|都|全部?|给我|帮我|你|快|赶紧|这么|这样|那么|照|按照?|种类|类型|类别?|分|整理|收拾|归|弄|整|搞|做|办|干|来|放|挪|移|搬|过去|进去|回去|到|在|那里?|里面?|去|[一两二三四五六七八九十\d]+[个张份]|桌面|下载|文档|图片|视频|音乐|文件夹|文件|东西|动手|开始|吧|啊|呀|了|的|好|嘞|呗|[，,。.!！\s])*$")
_PUT_IN = re.compile(rf"(?:不是?|不对|不要|别|算了|对|是|好的?|行|可以|嗯+|还是|那|就|都|全部?|给我|帮我|你|把它们?|改|[，,\s])*(?:放|挪|移|搬|换|弄|存|复制|拷|归)?(?:到|成|进|去|在)?(?:我的)?{filetalk._PLACE}{filetalk._IN}(?:去|吧|啊|呀|了|呗|好了|就行|就好|[，,。.!！\s])*")
_FILES_MOVE = frozenset("files trash trash-kind move copy rename move-kind copy-kind tidy unzip zip".split())
_YES_BIN = re.compile(r"^(?:(?:对|是的?|好|行|可以|嗯+|没错|确定|要)[吧啊呀的了嘞，,\s]*)+(?:就|都|全部?|给我|帮我|把|它们?|这些|那些)*(?:删|扔|丢|清)(?:掉|了|除|吧|啊|呀)*[。.!！\s]*$")
_NOT_THAT = re.compile(r"^(?:不是|不对)[，,\s]*(?:我(?:是)?(?:说|要)的?是?|是(?:要)?)[，,\s]*(?=\S{2})")      # “不是，我是说重启”：不要刚才那个，要这个
# 我刚问了“要点它吗”“是想打开它吧”，他这样答就是让我去做（“分点呀”是“快点呀”听错了）
_AGREE = re.compile(r"^(?:(?:对|是|嗯+|好|行|可以|要|没错|当然|确定|来|就是|就这个|就是它|就是这个|一样|都一样|随便|都行|弄|做|开|打开|点开?|点它|播放?|放|发(?:出去)?|.?点|去|那你?|你|快|赶紧|直接|给我|帮我)"
                    r"[吧呀啊的了嘛哦嘞啦呗么它这个，,。.!！\s]*)+$")
_ASKED_DO = re.compile(r"(?:打开|(?<![讲说早晚几有一快多少差])点(?![儿别什吗])|播|放|关|切|搜|开|找)(?:「[^」]{0,60}」|[^「。！!？?\n]){0,40}[？?]\s*$|」发出去吗？$")      # 只看问的那半句：“备注写好了：放门口。邮箱填什么？”没在问放不放
FORM_WAIT_S = 2.5       # 问“这句填哪一栏”最多等多久
_ONE_MORE = re.compile(r"」(?:(也要关掉)|发出去)吗？$")      # runner 停下来问的那两句
_LEAVE_IT = re.compile(r"(?:不用|不要|不是|没有|不|别|算了|取消|先)(?:用|了|关|发|它|别|不|吧|啊|呀|掉|出去|[，,。.!！\s])*")
ASKED_TTL_S = 45
HABIT_TURNS = 8          # 光动手没聊天时，攒够这么多句才整理一次习惯
_HABIT = re.compile(r"以后|每次|每回|总是|一直都|下次|别再|不要再|(?:说|讲|回答)?(?:太|别那么|不要那么)(?:长|慢|啰嗦|吵|快)|啰嗦|我(?:这个?人)?(?:不|最|很|比较)?(?:喜欢|讨厌|习惯)|直接(?:说|做)就")
NAME_TTL_S = 180         # 请他打字写名字，等这么久
_NOT_CAUGHT = re.compile(r"没听准|名字.{0,6}没(?:听清|听懂|听明白)")
_NAME_LOST = re.compile(r"没(?:有)?(?:看到|看见|找到|搜到|找着|听清|听明白|听懂)|找不到|没太(?:听)?明白|没有(?:叫|这个)")
_GOT_IT = re.compile(r"(?:打开|点开|切过去|在播|播上|找到)了")
_DROP_NAME = re.compile(r"(?:请|帮我|你)*(?:把)?(?:忘掉|忘了|别记|不要记|删掉)「?(.{2,20}?)」?(?:这个|那个)(?:名字|词|叫法)[。.!！]?")
_WRONG_ONE = re.compile(r"不是(?:这个|它|这里|这儿)?|不对|错了|另[外一]+个|换一个|开错")


_FAILED = re.compile(r"(?<!有)没(?!问题|关系|事)|[关点打找看切选输播放删拖拉搜登做弄]不[了到开掉上动]|失败|无法|(?<!能)不能|不行|不支持|不成功")

# 报结果的口头说法：同一个意思备几种，免得回回都是一句“已提交”。只换说法，不改变意思。
_WAYS = [(re.compile(rf"(?:好的?，)?(?:已经?|成功)*(?:帮你)?(?:{verb})(?:成功|完成|完|好)?(?:了|啦)?"), ways) for verb, ways in (
    ("提交", ("交上去了。", "递上去啦。", "交好了。")),
    ("打开|开", ("打开了。", "开好啦。", "给你打开了。")),
    ("关闭|关掉|关", ("关掉了。", "关好啦。", "给你关了。")),
    ("最小化", ("收起来了。", "收下去啦。")),
    ("最大化", ("放大了。", "铺满啦。")),
    ("输入|写入|填写|填入|填|写", ("写上了。", "填好啦。", "写进去了。")),
    ("发送|发出", ("发出去了。", "发过去啦。")),
    ("保存", ("存好了。", "存下来啦。")),
    ("复制", ("复制好了。", "拷下来啦。")),
    ("删除", ("删掉了。", "删好啦。")),
    ("选择|选中", ("选上了。", "选好啦。")),
    ("点击|点开", ("点开了。", "点好啦。")),
    ("切换", ("切过去了。", "换好啦。")),
    ("完成|搞定|处理|弄|操作", ("好了。", "弄好啦。", "搞定。")),
)] + [(re.compile(r"(?:好的?，)?(?:已经帮你弄|已经处理)?好了?"), ("好了。", "弄好啦。", "搞定。"))]


def _warm(text: str, recent: Sequence[str] = ()) -> str:
    """把“已提交。”这类系统腔换成口头说法，并避开最近刚说过的那句。带具体内容的话只去掉“已”字。"""
    t = str(text or "").strip()
    core = t.rstrip("。.!！~～ ")
    if not core or re.search(r"[？?]", t):
        return t
    for pat, ways in _WAYS:
        if pat.fullmatch(core):
            if not core.startswith(("已", "成功", "好的")) and t not in recent:
                return t  # 模型自己说得就挺自然，又没重复，照用
            return next((w for w in ways if w not in recent), ways[0] if ways[0] != (recent or [""])[-1] else ways[1])
    m = re.fullmatch(r"已经?(打开|关闭|切到|切回|点开|选中|找到|搜索|写入|输入|提交|保存|发送|删除|播放)(.+)", core)
    if m and not re.search(r"[了啦]$", core):
        return f"{m.group(1)}{m.group(2)}了。" if len(core) <= 8 else f"{m.group(1)}了{m.group(2)}。"
    return t


NO_MODEL = "这个要用模型，还没接。" + {"darwin": "点菜单栏的图标，选“权限和模型”。", "win32": "点任务栏右下角的图标，选“接模型”。"}.get(sys.platform, "去设置里填一下密钥。")


_CAUSES = (      # 模型那边出的错 → 他能照着办的一句话；他说英文就用后面那句
    (r"HTTP (?:Error )?401|unauthorized|invalid.?api|incorrect api", "模型的密钥不对，或者过期了，去设置里重新填一下。", "The model key is wrong or expired. Please enter it again in settings."),
    (r"HTTP (?:Error )?403", "模型那边不让用，去设置里看看密钥和型号。", "The model service refused. Please check the key and the model in settings."),
    (r"HTTP (?:Error )?404|model.?not.?(?:exist|found)", "模型名不存在，请在设置页检查模型名称。", "There is no model by that name. Please check it in settings."),
    (r"HTTP (?:Error )?429|rate.?limit|limit_requests|quota limit", "模型那边太忙了，等一分钟再说。", "The model is too busy. Try again in a minute."),
    (r"HTTP (?:Error )?5\d\d", "模型那边出故障了，过一会儿再试。", "The model service is having trouble. Try again in a while."),
    (r"HTTP (?:Error )?30\d|回来的是网页", "这个网络要先登录：打开浏览器登录一下，再跟我说。", "This network needs a sign-in. Sign in with a browser, then tell me again."),
    (r"网断在一半", "网断了，这件还没办，你再说一遍。", "The network dropped before I did it. Please say it again."),
    (r"断在半路", "话没说完，网断了。要听就说“继续”。", "The network dropped halfway. Say “continue” to hear the rest."),
    (r"getaddrinfo|nodename nor|name resolution|Name or service|unreachable|No route to host", "电脑好像没连上网，连上了再跟我说。", "The computer seems to be offline. Tell me again once it is connected."),
)


def _speaks_english(text: str) -> bool:
    return re.search(r"[A-Za-z]{2}", text or "") is not None and re.search(r"[\u4e00-\u9fff]", text or "") is None


def _cause(detail: str, en: bool = False) -> str:
    return quota.tell(detail, en) or next((english if en else say for pat, say, english in _CAUSES if re.search(pat, detail, re.I)), "")


def _trouble(detail: str, en: bool = False) -> str:
    """没做成时怎么说：说人话，不念内部报错（完整原因在执行轨迹里）。"""
    d = str(detail or "")
    if known := _cause(d, en):
        return known
    need = re.search(r"找不到命令 (\S+?)(?:[；，。]|$)", d)
    if need and "截屏" not in d:
        return f"这台电脑还差一个小工具，装上 {need[1]} 我就能动手了。"
    for pat, say in (
        (r"窗口标题没变|没切", "点了，但好像没切过去。"),
        (r"截屏失败", "我这会儿看不到屏幕。"),
        (r"画面没有变化", "试了两次，都没反应。"),
        (r"确认|拒绝|未获|闸门|不放行", "这步得你点头，我先没动。"),
        (r"键鼠|正在使用|活跃", "你正在用鼠标，我先没动。"),
        (r"超时|timed? ?out|URLError|连接|网络", "网络卡了一下，你再说一遍。"),
    ):
        if re.search(pat, d, re.I):
            return say
    return "这个没弄成。"


def _brief(text: str, limit: int = BRIEF_MAX) -> str:
    """把操作结果压成一句短话：问句保留到第一个问号；否则取第一句 / 第一个分句；还长就按动作给通用短句。"""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(t) <= limit:
        return t
    q = re.search(r"[？?]", t)
    if q and q.end() <= BRIEF_ASK_MAX:
        return t[:q.end()]
    bad = next((c.strip() for c in re.split(r"[，,；;。！!：:（()）]", t) if _FAILED.search(c)), "")
    if bad:  # 没做成的部分绝不能被省掉：“那是侧边栏，我这边关不掉” 不能只剩前半句
        return bad + "。" if len(bad) <= limit + 6 else "这个没弄成。"
    first = re.split(r"(?<=[。！!；;])", t, maxsplit=1)[0].strip()
    if len(first) <= limit:
        return first
    clause = re.split(r"[，,；;：:（(]", first, maxsplit=1)[0].strip(" 。")
    if 2 <= len(clause) <= limit:
        return clause + "。"
    if re.search(r"播|放", t):
        return "在播了。"
    if len(clause) <= limit * 2:
        return clause + "。"
    if re.search(r"打开|切到|切回|跳转|进入", t):
        return "打开了。"
    return "好了。"


_GENERIC = re.compile(r"(?:好的?，?)?(?:都|已经?|帮你|给你)*(?:弄|处理|搞|做|操作)?(?:好|定|完成|完)(?:了|啦)?")


_DID_KEYS = {"undo": "撤回去了。", "redo": "恢复了。", "copy": "复制了。", "paste": "贴上了。", "save": "存了。", "save-new": "这份还没名字，存到哪、叫什么你定一下。", "select-all": "全选上了。",
             "show-desktop": "都收起来了。", "system-volume": "音量调了一格。", "system-mute": "静音切换了。", "zoom-in": "放大了。",
             "zoom-out": "缩小了。", "zoom-reset": "恢复原来大小了。", "back": "退回去了。", "forward": "往前了。", "reload": "刷新了。",
             "new-tab": "新标签页开好了。", "close-tab": "这页关掉了。", "clear-field": "清空了。", "type-text": "写上了。", "replace-text": "换好了。",
             "maximize-window": "放大了。", "minimize-window": "收起来了。", "web-search": "搜出来了。", **everyday.REPLIES}


def _did(report) -> str:
    """刚才到底做成了什么（照着真实执行的步骤说）：用来代替一句空的“好了”。说不清就返回空串。"""
    label = (getattr(report, "timing", None) or {}).get("instant") if isinstance(getattr(report, "timing", None), dict) else None
    if label in _DID_KEYS:
        return _DID_KEYS[label]
    cmd = next((r.command for r in reversed(getattr(report, "results", None) or [])
                if getattr(r, "status", "") == "executed" and getattr(getattr(r, "command", None), "is_write", False)), None)
    if cmd is None:
        return ""
    verb = getattr(cmd, "verb", "")
    if verb == "scroll":
        return {"up": "往上翻了。", "down": "往下翻了。", "left": "往左翻了。", "right": "往右翻了。"}.get(cmd.direction or "", "")
    name = str(getattr(cmd, "text" if verb == "open" else "label", "") or "").strip()
    detail = next((str(getattr(r, "detail", "") or "") for r in reversed(getattr(report, "results", None) or []) if getattr(r, "command", None) is cmd), "")
    if verb == "open" and "没能放到最前面" in detail:
        return f"{name if 0 < len(name) <= 14 else '它'}开着，可是没切到最前面，再说一遍我接着切。"
    if verb == "open" and re.search(r"ShellExecute https?://", detail) and not re.search(r"://|\.(?:com|cn|net|org)", name):
        name = re.sub(r"(?:的)?(?:网页版?|官网|网站)$", "", name).strip()      # 开的是网页就说网页，别让他以为开的是软件
        return f"{name}网页打开了。" if 0 < len(name) <= 14 else ""
    name = re.split(r"\s[-–—|·]\s", name)[0].strip()
    if not name or len(name) > 16 or re.search(r"://|[\\/]|\.(?:com|cn|net|org)", name):
        return ""
    say = {"open": "{}打开了。", "go": "切到{}了。", "minimize": "{}收起来了。", "maximize": "{}放大了。", "close": "{}关掉了。",
           "restore": "{}还原了。", "left": "{}放到左边了。", "right": "{}放到右边了。", "click": "点了{}。", "double": "{}点开了。"}.get(verb)
    return say.format(name) if say else ""


def _steps_said(acts) -> str:
    """真做过的几步，说成人话：点了「…」、打了「…」、按了回车。"""
    out = []
    for verb, what in acts:
        what = what.strip()
        if verb == "press":
            said = "按了" + ("回车" if what == "enter" else what)
        elif verb in ("wait", "move"):
            continue
        else:
            word = {"click": "点了", "double": "点开了", "type": "打了", "open": "打开了", "go": "切到了", "scroll": "翻了翻页面", "close": "关了", "pick": "选了", "code": "写了代码"}.get(verb, "动了")
            said = word + (f"「{what[:14]}」" if what and verb != "scroll" else "")
        if said not in out:
            out.append(said)
    return "、".join(out[:5])


STARVED_S = 6 * 3600.0  # 没额度时撂下的事，多久之内说“再试试”还接着办
GIVE_UP = 3             # 同一件事做到第几次还不对就停手
FIX_TTL_S = 120         # 多久之内的“不是王伟，是王威”算在改刚才那件事
_TRY_AGAIN = re.compile(r"(?:那|你|就|请|麻烦)*(?:再|重新|接着|继续)(?:试|来|弄|做|搞)(?:试|一?[次下遍回])*(?:看看|吧|呗)?[。.!！\s]*")
STUCK_S = 3.0           # 请求发出去这么久还没回应，就算卡住了（平时 1 秒出头）
RETRY_WINDOW_S = 90     # 多久之内的重复 / 抱怨算在说上一件事
_COMPLAIN = re.compile(
    r"没有?(?:给我|帮我)?(?:真的?)?(?:打开|点开|开|切|关|成功|反应|动静|弄|点[到中]|点|变|生效|用|搜|发|播|看[到见])|(?<!是)不是(?!吗|吧|很|太)|不对|"
    r"(?:打|点|开|搞|弄|又|都)错|错了|还是(?:没|不|那)|还没|根本|我说的?是|我是说|我要的是|说了.{0,3}遍|假的|骗")
# 正在动手时听到这种话：手上做的就是错的，马上停，别做完再说
_WRONG_NOW = re.compile(r"谁让你|谁叫你|没让你|没叫你|我(?:都|又|可)?没(?:说|让|叫|要)|不是这个|不要这个|别点|别买|不是购买|点错|弄错|搞错|怎么(?:又|点进)|关掉(?:这个|它)|我要(?:看|的)?就是|回去|退回去")
NOTED = ("好，弄完这个就去。", "记下了，马上轮到它。")      # 忙着的时候他又说了另一件事
LOOKING = ("我看看哪儿不对。", "等下，我查查错在哪。", "我再看一眼。")      # 他说没做对：先应一声，再去查
_EN_PLAIN = re.compile(r"\b(?:open|close|play|pause|resume|next|previous|search|find|show|go|click|type|scroll|please|what|why|how|who|where|when|which|can|could|would|is|are|do|does|hello|hi|hey|thanks?|thank|volume|mute|louder|help|tell|write|read|translate|start)\b", re.I)
_LONE_EN = re.compile(r"(?:no|nope|yes|yep)[\s,.!?]*", re.I)      # 说中文的人不会冷不丁冒一声“No.”：三天里听到的四次全是杂音。连说几声（“no no no”）的不算，那是真急了
_EVERYDAY_EN = re.compile(r"ok(?:ay)?|app|pdf|ppt|word|excel|wi|fi|wifi|vip|ip|cpu|gpu|usb|ai|bug|csv|html|css|python|java|tab|esc|enter|ctrl|cmd|command|control|shift|alt|option|mac|windows|pc|agents?|claude|codex|gemini", re.I)
_MURMUR = re.compile(r"(?:(?:so|okay|ok|well|yeah|yep|um+|uh+|oh|ah|hmm+|mm+|right|and|but|the|you|i|it|let me see|let's see|i see|thank you(?: very much| so much)?|thanks|bye(?: bye)?|"
                     r"one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty)[\s,.!?]*)+", re.I)      # 旁边视频里漏进来的，或把咳嗽、翻书听成了英文
_FILLER = re.compile(r"^(?:(?:嗯+|呃+|额+|啊+|哦+|哎|诶|欸|那个|就是)[，,。、\s]+|(?:嗯+|呃+|额(?!头|度|外)|哎(?![呀哟])|诶|欸)(?:那个|就是)*(?=[\u4e00-\u9fffA-Za-z]{2}))+(?=\S{2})")
# “麻烦你帮我开一下”“我想让你帮我写个……”“快点打开微信”：客气话叠了两层，只留里面那层
_POLITE = re.compile(r"^(?:就是)?(?:那个)?(?:麻烦你?|请你|劳烦你?|辛苦你|我想(?:让|请)你|我要你|你能不能|快点?|赶紧|你)(?=(?:帮我|给我|替我|帮忙)(?!们)|(?:打开|关掉|关闭|切到|开一下|搜一下))")
_THRICE = re.compile(r"^(.{4,12}?)\1$")
_VERB_ONLY = re.compile(r"^(?:你|请|帮我|把)*((?:最[小大]化|关闭|关掉|打开|切换?到|点击?|搜索?|播放|删除|还原|恢复)(?:一下)?)")
_WHICH = re.compile(r"哪一?[个扇张条首部集篇页]|什么|哪里|哪儿|谁")
# “不是，打开QQ”：前半句是说刚才错了，后半句自己就说全了——照后半句办，不用拿整句去问模型
_NOT_BUT = re.compile(r"^(?:哎呀?|啊|哦|，|,|\s)*(?:不是|不对|错了|我?(?:说|弄|搞)错了)[，,。\s]+(?:我(?:是)?(?:说|要|想|让你)的?是?|应该是|是|你)?\s*(?:帮我|给我)?"
                      r"(?P<to>(?:打开|启动|关掉|关闭|退出|切到|切换到|最小化|最大化|搜索|搜一下|[在去].{2,8}搜|把.{2,12}(?:关|打开|退|最小化|最大化|放大|放到|收起)).{0,20})$")
_POINTS = re.compile(r"[这那]个|第.{1,2}个|刚才|上面|下面|左边|右边|另|它|别的|其他|错|不对|没|怎么|干嘛|为什么|[之以]后|时候|就|[吗呢？?]")
# 做几遍都不要紧、他也常常连着要的动作：说“再来一次”就是把刚才那句再做一遍
_CAN_REPEAT = re.compile(r"(?:请|帮我|给我|再)*(?:[下上]一?(?:首|曲|页|张)(?:歌)?|切歌|快[进退].{1,8}|倒回去?.{1,8}|撤销.{0,4}|撤一步|重做|翻页|往[上下左右].{1,4}|(?:网页|页面)?(?:放大|缩小)一?点?|"
                         r"(?P<tab>(?:新建|新开|再开|打开|开)(?:一?个)?(?:新的?)?(?:空白)?标签页?)|退格|删.{1,3}个字|(?:下|上)一?个(?:视频|标签页?)?|"
                         r"(?P<shut>(?:关闭|关掉|关了)(?:一下)?(?:当前|这个|这一?)的?(?:标签页?|网页|页面|页)|把?(?:当前|这个|这一?)的?(?:标签页?|网页|页面|页)(?:给我)?(?:关闭|关掉|关了|关上)))(?:吧|啊|呀|了|一下)?")
_ONCE_MORE = re.compile(r"再来(?:一?[次个下遍回首])?|再一次|又一次|再(?P<tab>开|新建)一?个|(?:继续|接着|[再在])(?P<shut>关)(?:掉|闭)?(?:一?[个页])?(?:吧|啊|呀)?")      # “再关”常听成“在关”
_CARRY_ON = re.compile(r"(?:好了?|行了?|可以了?|嗯|，|,|\s)*(?:继续(?:看|听)?|接着(?:看|听|来)?)(?:吧|啊|呀|了)?")      # 刚暂停过才是“继续播”，平时说“继续”是让我接着干活、接着说
_ABOUT_VOICE = re.compile(r"你|说话|讲话|说得|语音|播报|助手|仓颉")
_HINT = re.compile(r"(?:这|那)(?:里|儿)?是|是(?:一)?个|下拉|要先|得先|应该|你(?:得|要|先)|点开|往[上下]|滚")
# 本来就会连着说好几遍的话（一直往下翻、下一个、再大声点）：重复不代表没做对
_STEPS = re.compile(r"[，,；;]|然后|并且|(?<=.)再|向[^\s，。！？]{1,12}发|给[^\s，。！？]{1,12}发")      # 不止一步的话
_COPY_ALL = re.compile(r"(?:帮我|请)?(?:全选|全部选中|选中全部|全都选中)[，,]?(?:然后|再|并且)?复制(?:一下)?[。.]?")      # 听着是两步，其实一口气就能按完
_DICTATE = re.compile(r"^(?:帮我|请|再|然后|,|，)*(?:输入|写上|写|打字|打上|填上|填|键入|记下|搜索?|发送?)")
_AGAIN_OK = re.compile(r"翻|滚|滑|下一|上一|下个|上个|再|继续|快进|快退|后退|前进|音量|声音|大一?点|小一?点|放大|缩小|刷新|撤销|往[上下左右]|退格|删|"
                       r"^(?:好|对|是|嗯|行|可以|确认|确定|谢谢|你好|在吗)")


# 自己就说全了、不用看上文的话：“关掉这个标签页”里的“这个”指眼前这页，不是接着上一件事说
_CLEAR_ALONE = re.compile(r"(?:请|麻烦|帮我|给我)*(?:(?:关闭|关掉|关了|刷新)(?:一下)?(?:当前|这个|这一?)(?:标签页?|网页|页面|页)"
                          r"|把?(?:当前|这个|这一?)(?:标签页?|网页|页面|页)(?:给我)?(?:关闭|关掉|关了|关上))(?:吧|了|一下)*")
_CONTRAST = ("左右", "上下", "大小", "开关", "前后", "一二两三四五六七八九十百零0123456789", "abcdefghijklmnopqrstuvwxyz")


def _took_back(text: str) -> bool:
    """他这句是在说刚才那件没做对（“不对”“不是这个”“没打开”“关掉它”）：刚才那次不能算进他的习惯。"""
    s = text.strip()
    return bool(manners.is_no(s) or _COMPLAIN.search(s) or _CHANGE.search(s) or _WRONG_NOW.search(s) or _NOT_THERE.search(s) or re.match(r"撤销|撤回|算了", s)) or manners.correction(s) is not None


def _bare_end(text: str) -> str:
    return re.sub(r"[\s。.!！]+$", "", text.strip())


def _place(name: str) -> str:
    """这个名字是装着的软件（app）、有网页（url）还是都没有（空）。"""
    from desktop import apps
    got = apps.default_index().resolve(name, wait=False)
    return ("url" if got.kind == "url" else "app") if got.known else ""


def _neat(text: str) -> str:
    """去掉开头的“嗯，”；同一句连着说了两遍的只留一遍（“下一个、下一个”那种本来就要做两次的不动）。"""
    s = _POLITE.sub("", _FILLER.sub("", text.strip()))
    if (m := _THRICE.match(s)) and not _AGAIN_OK.search(s):      # “打开微信打开微信”
        s = m[1]
    parts = [p.strip() for p in re.split(r"(?<=[。.！!？?])\s*", s) if p.strip()]
    if len(parts) == 2 and len(parts[0]) >= 5 and _gist(parts[0]) == _gist(parts[1]) and not _AGAIN_OK.search(parts[0]):
        s = parts[0]
    return s or text


def _same_ask(a: str, b: str) -> bool:
    """两句话是不是同一个要求又说了一遍（按读音比，听写每次可能不同字）。"""
    for group in _CONTRAST:      # “打开 D 盘”接“打开 E 盘”、“第一个”接“第二个”：差的正是关键字，是新的要求
        p, q = ({c for c in s.lower() if c in group} for s in (a, b))
        if p and q and p != q and (group[0] != "a" or not re.search(r"[a-z]{2}", (a + b).lower())):
            return False
    from difflib import SequenceMatcher
    from desktop import phonetic
    x, y = phonetic.syllables(a), phonetic.syllables(b)
    if min(len(x), len(y)) < 3:
        return x == y and len(x) >= 2
    return SequenceMatcher(None, x, y, autojunk=False).ratio() >= 0.72


def _silent_report(report) -> bool:
    """规划器判断这句是噪音 / 旁人说话 / 与它无关（done ""）且什么都没做：保持安静，不回应。"""
    if report is None or getattr(report, "done", None) != "":
        return False
    if getattr(report, "errors", None) or getattr(report, "stopped", False):
        return False
    return not any(getattr(getattr(r, "command", None), "is_write", False) for r in (getattr(report, "results", None) or []))


_AGAIN_SAY = ("好了，你看看对不对。", "这回呢？", "又弄了一遍，你看一眼。")


def _gist(s: str) -> str:
    return re.sub(r"重新|再次|已经|已|又|正|再|了|的|呢|啦|吧|都|\W", "", s)


def _same_gist(a: str, b: str) -> bool:
    """两句说的是不是一回事：一句是另一句的缩写也算（“已加入购物车” / “重新加购了”）；差一个字的（第二个 / 第三个）不算。"""
    a, b = sorted((a, b), key=len)
    if len(a) < 4 or len(a) < 0.6 * len(b):
        return False
    it = iter(b)
    return all(c in it for c in a)


_LOG = hush.Notes()      # 打印进 server.log 的话，密码、验证码、卡号先抹掉


def _hushed(dsl: str) -> str:
    """一行动作里要打的那串字，只留头两个字和字数。"""
    return re.sub(r'^(\s*(?:type|code|pick)\b[^"]*)"((?:[^"\\]|\\.)*)("?)', lambda m: f'{m[1]}"{hush.shorten(m[2])}{m[3]}', str(dsl))


def _trace_desktop(user_text: str, target: str, report, reply: str) -> None:
    """每次桌面操作写一行执行轨迹（history/desktop-YYYY-MM-DD.jsonl，设了留几天就随对话记录一起清理）：
    出了“说做了其实没做 / 点错了”能复盘到每一步。打进去的字只记头两个字和字数，密码、号码抹掉。失败静默。"""
    try:
        import json as _json
        from history import env_dir, only_mine, private_dir
        d = env_dir()
        private_dir(d)
        typed = sorted({t for r in (getattr(report, "results", None) or []) if r.command.verb in ("type", "code", "pick") and len(t := str(r.command.text or "")) > 3}, key=len, reverse=True)

        def safe(x, most: int = 400) -> str:
            """别处又提到打进去的那串，也只留头两个字和字数。"""
            s = str(x if x is not None else "")
            for t in typed:
                s = s.replace(t, hush.shorten(t))
            return hush.redact(s)[:most]

        def bare(v):
            """一格里套着几样的（标签页：找什么、找到哪个、多少分）：只抹字，样子不变。"""
            return {k: bare(x) for k, x in v.items()} if isinstance(v, dict) else [bare(x) for x in v] if isinstance(v, (list, tuple)) else safe(v) if isinstance(v, str) else v

        rec = {"ts": round(time.time(), 3), "user": _LOG.same(user_text), "reply": hush.redact(reply)}
        if target != user_text:
            rec["target"] = hush.redact(target)[:400]
        if report is not None:
            rec.update({
                "route": getattr(report, "route", ""), "rounds": getattr(report, "rounds", 0),
                "done": None if getattr(report, "done", None) is None else safe(report.done), "errors": [safe(e) for e in list(getattr(report, "errors", []) or [])[:5]],
                "steps": [[(_hushed if r.command.verb in ("type", "code", "pick") else safe)(r.command.to_dsl()) + (f" 〔{safe(r.command.label, 20)}〕" if r.command.label and r.command.verb in ("click", "double") else ""), r.status, safe(getattr(r, "detail", "") or "", 160)]
                          for r in (getattr(report, "results", None) or [])][:30],
                "unread": [[safe(_hushed(a), 200), safe(b, 80)] for a, b in (getattr(report, "parse_errors", None) or [])][:6]
                + [[safe(_hushed(x), 200), "没写完"] for x in (getattr(report, "dropped", None) or [])][:2],      # 模型写了、但没认出来的：没执行时全靠它查原因
                "thought": next((safe(r.command.text) for r in (getattr(report, "results", None) or []) if r.command.verb == "think"), ""),
                "extra": {k: bare(v) for k, v in (getattr(report, "extra", {}) or {}).items() if k in ("tab", "tab_hint", "media_hint", "aimed")},
                "timing": {k: v for k, v in (getattr(report, "timing", {}) or {}).items()
                           if k in ("capture_ms", "plan_ms", "ttft_ms", "media_ms", "tab_ms", "button_ms", "media_verified", "media_fallback")},
            })
        with open(d / time.strftime("desktop-%Y-%m-%d.jsonl"), "a", encoding="utf-8", opener=only_mine) as f:
            f.write(_json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


def _report_text(report, fallback: str, en: bool = False) -> str:
    if report is None:
        return fallback
    extra = getattr(report, "extra", None)
    if isinstance(extra, dict) and extra.get("shut_out"):
        return extra["shut_out"]      # 权限没开：在哪儿打开得整句说完，别截短
    if getattr(report, "stopped", False):
        return "停下了。"
    results = getattr(report, "results", None) or []
    failed = [r for r in results if getattr(getattr(r, "command", None), "is_write", False)
              and getattr(r, "status", "") in ("blocked", "denied", "error")]
    executed = getattr(report, "executed", None)
    if executed is None:
        executed = sum(getattr(r, "status", "") == "executed" for r in results)
    if failed and executed == 0:
        return _trouble(getattr(failed[0], "detail", ""))
    errors = getattr(report, "errors", None)
    if not getattr(report, "ok", True) and errors:
        return _halfway(report, errors[0], en) + _trouble(errors[0], en)
    text = str(getattr(report, "done", "") or "")
    if text and (getattr(report, "route", "") in ("scene", "office", "message", "desk")
                 or any(getattr(getattr(r, "command", None), "verb", "") == "office" and getattr(r, "status", "") == "executed" for r in results)):
        return text  # “开着哪些窗口”问的就是这串名字，不能截短；Office 里核对到的结果也照原话说（“二级标题”别被当成内部用语删掉）
    if text and not executed and getattr(report, "route", "") == "planner" and not errors:
        return _whole(text)  # 没动手，这句就是回答
    if not text and failed:
        return _trouble(getattr(failed[-1], "detail", ""))      # 前面几步做了，最后要点头的那步没做
    if not text and getattr(report, "route", "") == "planner" and executed and (getattr(report, "rounds", 0) or 0) > 1:
        return "试了几步没看到结果。你看下屏幕，哪儿不对跟我说。"  # 轮数用完也没给出结果：不能说“处理好了”
    if not text:
        summary = getattr(report, "summary", None)
        text = str(summary() if callable(summary) else summary or "")
        if "不是你说错了" in text:      # 一步都没做成：整句说完，别截成半句
            return text
    text = re.sub(r"[，,]?已执行\s*\d+\s*步|[（(]?L[0-4]\s*快路径[）)]?|(?:一|二|三|四|第[一二三四\d]+)级(?:反射|直连|规划|安全|闸门)?|等待确认窗口状态", "", text, flags=re.I)
    said = _brief(text) if text.strip(" \t\r\n，,。.!！?？；;：:（）()") else fallback
    return _did(report) or said if _GENERIC.fullmatch(said.strip("。.!！ ")) else said


def _halfway(report, why: str, en: bool = False) -> str:
    """办到一半额度没了：先说清做到哪了。一步都没做、不是额度的事，就是空串。"""
    did = manners.did(report) if quota.read(why) is not None else []
    if not did:
        return ""
    if en:
        return f"I stopped partway: {len(did)} step{'s' if len(did) > 1 else ''} done, the rest is not. "
    acts = _steps_said([(r.command.verb, str(r.command.label or r.command.text or "+".join(r.command.keys or ()))) for r in did[-3:]])
    return f"做到一半停了：{'最后' if len(did) > 3 else ''}{acts}，后面的没做。" if acts else "做到一半停了，后面的没做。"


def _whole(text: str, limit: int = ANSWER_MAX) -> str:
    """完整的回答；太长时在句子边界收住。"""
    t = re.sub(r"\s+", " ", text).strip()
    if len(t) <= limit:
        return t
    cut = max(t.rfind(c, 0, limit) for c in "。！？!?；")
    return t[:cut + 1] if cut > 20 else t[:limit] + "。"


def _friendly_error(exc: BaseException, en: bool = False) -> str:
    """按异常类型给出真实口语提示，避免把模型/鉴权错误一律说成网络卡顿。"""
    if known := _cause(quota.text_of(exc), en):      # 没钱了、免费额度用完了，都只写在正文里
        return known
    if isinstance(exc, OSError) and (exc.filename or exc.errno == 28) and not isinstance(exc, urllib.error.URLError):
        return "没存上，看看磁盘是不是满了。"
    if isinstance(exc, (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException)):
        return "The network hiccuped. Please say it again." if en else "刚才网络卡了一下，你再说一遍。"
    return "Something went wrong just now. The details are in the log." if en else "刚才处理出了点小问题，详情已记在日志里。"


def _fast_courtesy(text: str) -> str:
    s = re.sub(r"[。.!！?？~～\s]+$", "", (text or "").strip())
    if not s or len(s) > 24:
        return ""
    if _COURTESY_THANKS.match(s):
        return "不客气，随时叫我。"
    if _COURTESY_HELLO.match(s):
        return "我在，你说。"
    if _COURTESY_BYE.match(s):
        return "好的，回头聊。"
    return ""


# “在干什么”“你刚才点了什么”“为什么要输入两次”：照着真做过的步骤说，不让模型编
_WHAT_DID = re.compile(r"(?:你|那你)?(?:刚才|刚刚|现在)?(?:到底)?(?:是)?(?:在)?(?:干什么|干嘛|干啥|做什么|弄什么|搞什么|搞啥|弄啥)(?:呢|啊|呀)?|(?:你)?(?:刚才|刚刚)(?:都)?(?:做|干|点|打|输入|弄|动)了?(?:什么|啥|哪里|哪儿)")
_WHY_DID = re.compile(r"(?:你)?(?:刚才|刚刚)?(?:(?:为什么|为啥|干嘛)(?:又|还|总是|老是|一直|会|要|就|给我)*|怎么(?:又|还|总是|老是|一直|给我)+)(?:输入|打字|打了?|点了?|发了?|按了?|删了?|关了?|写了?|动).{0,8}|(?:谁|我没)(?:让|叫|要)?你?(?:输入|打字|点|发|按|删|关|写|动).{0,8}")
_WHICH_MODEL = re.compile(r"(?:那|请问|哎)?(?:你|您)?(?:现在|目前|背后|到底)?(?:用的?|是|接的?|跑的?)(?:的)?(?:是)?(?:什么|啥|哪个|哪一个|哪家的?|哪种)(?:大|语言|AI|ai)*模型(?:呀|啊|呢|来着)?"
                          r"|(?:what|which)(?:ai|language)?model(?:areyou|areyouusing|doyouuse)", re.I)


def current_platform() -> Platform:
    if sys.platform.startswith("win"):
        return Platform.WINDOWS
    if sys.platform == "darwin":
        return Platform.MACOS
    return Platform.LINUX


# 多步电脑操作意图（轻量规则，0-LLM 判断是否交给桌面流式规划器；纯聊天问答不命中）
_DESKTOP_ACTION_RE = re.compile(
    r"(?:刷|看(?:一下|看|这个|那个|第[一二三四五六七八九十\d]+个)?|播(?:放)?|暂停|全屏|点(?:个|一下|开|进去|击|赞)?|选(?:一个|这个|那个|第[一二三四五六七八九十\d]+个)?|进(?:入|去)|翻(?:页|到)|往[上下左右]|拉[上下]|放大|缩小|刷新|后退|前进|收藏|投币|关注|评论|弹幕)|"
    r"(?:点击|点一下|点开|点右上|点右下|点左上|点左下|双击|右键|左键|选中|勾选|取消勾选|拖拽|拖动|滚动|滑动|悬停|"
    r"输入|打字|填入|填写|填表|清空|替换|粘贴|剪切|撤销|全选|"
    r"打开|启动|关闭|关掉|切到|切换到|切回|最小化|最大化|置顶|"
    r"发个(?:消息|微信|短信|信息)?|发条(?:消息|微信|短信|信息)?|发一句|发给|给[^\s，。！？]{1,12}发|向[^\s，。！？]{1,12}发|告诉[^\s，。！？]{1,12}|私信|点发送|帮我发|帮我点|帮我找|看(?:一下|看)?屏幕|查一下屏幕|发送|发一条|发消息|回复|提交|上传|传上|下载|保存|删除|重命名|新建|创建|移动|解压|压缩|"
    r"截屏|截图|录屏|录制屏幕|搜索|搜一下|查找|操作一下|处理一下|弄一下|"
    r"\b(?:click|double\s*click|right\s*click|type|scroll|drag|open|launch|close|send|upload|download|search|screen)\b)",
    re.I,
)
_DESKTOP_CONTEXT_RE = re.compile(
    r"(?:视频|首页|主页|推荐|列表|第[一二三四五六七八九十\d]+个|B站|哔哩哔哩|bilibili|抖音|小红书|知乎|微博|淘宝|京东|YouTube|油管|谷歌|百度|播放器|进度条|评论区|标题|封面|卡片|链接|网页里|页面里)|"
    r"(?:屏幕|桌面|窗口|文件夹|文件管理器|网页|网站|页面|浏览器|标签页|网址|输入框|搜索框|按钮|图标|菜单|"
    r"工具栏|任务栏|托盘|通知栏|弹窗|对话框|下拉框|应用|软件|程序|企业微信|微信|钉钉|飞书|QQ|"
    r"左上角|右上角|左下角|右下角|设置页|设置里|当前屏幕|当前窗口|文件夹里的)",
    re.I,
)
_DESKTOP_EXPLAIN_RE = re.compile(r"^(?:请?你?解释|说明|讲解|介绍|科普|什么是|为什么|为啥|怎么理解|讲讲|讲一下|说说)")
_IMPERATIVE_GUARD_RE = re.compile(r"(?:帮我|请你|点击|点一下|打开|上传|发送|截图|截屏|填表|输入|传上|切换到)")
_DESKTOP_FOLLOW_RE = re.compile(
    r"没看见|没看到|没发出去|没收到|你没发|还没发|没点|没反应|假的|根本没|发错|发给|发个|点发送|再试一次|继续|"
    r"这个|那个|第[一二三四五六七八九十\d]+个|点开|点它|^(?:刷|搜)$"
)


def is_desktop_task(text: str) -> bool:
    """判断一句话是不是需要操作电脑的多步任务（不是纯聊天问答）。"""
    s = (text or "").strip()
    if not s:
        return False
    if _DESKTOP_EXPLAIN_RE.match(s) and not _IMPERATIVE_GUARD_RE.search(s):
        return False
    if re.match(r"^(?:为什么|为啥|怎么会)", s) and not re.search(r"(?:帮我|点击|点一下|打开|上传|发送|截图|截屏)", s):
        return False
    return bool(_DESKTOP_ACTION_RE.search(s) or _DESKTOP_CONTEXT_RE.search(s))


@dataclass
class FastChatConfig:
    speak_ack: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = "deepseek-v4.1-flash-1214"
    thinking: str = "off"          # off | on
    max_tokens: int = 160
    temperature: float = 0.4
    max_turns: int = 12            # 保留最近 N 轮对话，防长聊变慢
    timeout: float = 30.0
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    agent_name: str = "CangjieVoice"
    desktop_enabled: bool = True
    desktop_mode: str = "drive"    # drive | dry-run | guide
    require_confirm: bool = False
    hold_s: float = 3.0         # 发送、付款、彻底删除之类收不回来的，动手前停几秒（0 = 不停，安全核对照做）
    source: str = ""               # env | settings | opencode | none（凭据来源，不含密钥）
    extra_headers: Optional[Dict[str, str]] = None   # 来自配置后台的自定义请求头 / 请求体字段
    extra_body: Optional[Dict[str, object]] = None
    desktop_always: bool = True

    @property
    def endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("generativelanguage.googleapis.com/v1beta"):      # Gemini 的这种写法在 /openai 下面
            base += "/openai"
        return base if base.endswith("/chat/completions") else base + "/chat/completions"

    def public(self) -> dict:
        return {
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "thinking": self.thinking,
            "max_turns": self.max_turns,
            "desktop_enabled": self.desktop_enabled,
            "desktop_always": self.desktop_always,
            "desktop_mode": self.desktop_mode,
            "source": self.source,
        }


def _read_opencode_fallback(path: Optional[Path] = None) -> Tuple[str, str, str]:
    """只读读取本机 ~/.config/opencode/opencode.json 中已配好的极速模型，绝不打印密钥。"""
    return settings_store.read_opencode_fallback(path)


def discover_config(
    env: Optional[Mapping[str, str]] = None,
    opencode_cfg: Optional[Path] = None,
    store=None,
    **overrides,
) -> FastChatConfig:
    """凭据优先级：环境变量（AV_CHAT_* > DEEPSEEK_* > OPENAI_*）→ 本地配置后台（settings_store）→ opencode.json 兜底。

    store 不传时：使用真实进程环境（env=None）才读用户配置文件；显式传入 env 字典视为隔离调用，不读配置文件。
    store=False 显式跳过配置后台。"""
    if store is None and env is not None:
        store = False
    ep = settings_store.resolve_chat_endpoint(store=store, env=env, opencode_cfg=opencode_cfg)
    env = os.environ if env is None else env
    model = ep.get("model") or "deepseek-v4.1-flash-1214"
    thinking = (env.get("AV_CHAT_THINKING") or env.get("AV_THINKING") or ep.get("thinking") or "off").strip().lower()
    cfg = FastChatConfig(base_url=ep.get("base_url", ""), api_key=ep.get("api_key", ""), model=model,
                         thinking=thinking, source=ep.get("source", ""),
                         extra_headers=dict(ep.get("extra_headers") or {}) or None,
                         extra_body=dict(ep.get("extra_body") or {}) or None)
    for k, v in overrides.items():
        if v is not None and hasattr(cfg, k):
            setattr(cfg, k, v)
    return cfg


class ClauseStreamSplitter:
    """流式分句器：首句在 4–20 字遇到首个标点就立刻吐出压低首字延迟，后续按整句吐出保持真人连贯语调。"""

    def __init__(self, first_min: int = 4, first_max: int = 20, next_max: int = 44):
        self.first_min = first_min
        self.first_max = first_max
        self.next_max = next_max
        self.buf = ""
        self.emitted = 0

    def feed(self, delta: str) -> List[str]:
        if not delta:
            return []
        self.buf += delta
        out: List[str] = []
        while self.buf:
            if self.emitted == 0:
                m = FIRST_CLAUSE_BREAK.search(self.buf)
                if m and m.end() >= self.first_min:
                    piece = self.buf[:m.end()].strip()
                    self.buf = self.buf[m.end():].lstrip()
                    if piece:
                        out.append(piece)
                        self.emitted += 1
                    continue
                if len(self.buf) >= self.first_max:
                    piece = self.buf.strip()
                    self.buf = ""
                    if piece:
                        out.append(piece)
                        self.emitted += 1
                break
            m = NEXT_CLAUSE_BREAK.search(self.buf)
            if m:
                piece = self.buf[:m.end()].strip()
                self.buf = self.buf[m.end():].lstrip()
                if piece:
                    out.append(piece)
                    self.emitted += 1
                continue
            if len(self.buf) >= self.next_max:
                ms = list(SOFT_CLAUSE_BREAK.finditer(self.buf))
                cut = ms[-1].end() if ms else len(self.buf)
                piece = self.buf[:cut].strip()
                self.buf = self.buf[cut:].lstrip()
                if piece:
                    out.append(piece)
                    self.emitted += 1
                continue
            break
        return out

    def flush(self) -> Optional[str]:
        rest = self.buf.strip()
        self.buf = ""
        if rest:
            self.emitted += 1
            return rest
        return None


class LocalAVClient:
    """连接本机 CangjieVoice 服务（127.0.0.1:8765）的持久化 HTTP 客户端，省去每句新建 TCP 连接。"""

    def __init__(self, url: str = "http://127.0.0.1:8765"):
        self.url = url.rstrip("/")
        u = urllib.parse.urlsplit(self.url)
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 8765
        self._conn: Optional[http.client.HTTPConnection] = None

    def _get_conn(self, timeout: float) -> http.client.HTTPConnection:
        if self._conn is None or self._conn.sock is None:
            self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        else:
            self._conn.timeout = timeout
            try:
                self._conn.sock.settimeout(timeout)
            except OSError:
                self._conn.close()
                self._conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        return self._conn

    def call(self, path: str, body: Optional[dict] = None, timeout: float = 15.0) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        method = "POST" if data is not None else "GET"
        headers = {"Connection": "keep-alive"}
        if data is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        for attempt in range(2):
            conn = self._get_conn(timeout)
            try:
                conn.request(method, path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
            except (http.client.HTTPException, OSError):
                if self._conn is not None:
                    self._conn.close()
                    self._conn = None
                if attempt == 1:
                    raise
        return {}

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class FastVoiceBrain:
    """极速语音大脑：本地 0-LLM 秒通道 + 持久化 Keep-Alive 无思考流式直连。"""

    habits: Optional[habits.Habits] = None         # 他常做的事（habits.py）；只有真实对话才接上
    front = ""                                     # 最前面是哪个软件（ScreenWords 顺手报来的）
    _deed: Optional[tuple] = None                  # (时刻, 他的话, 办成的几件, 清空过几次, 改正的是哪个时段)：他没说不对，才数进习惯
    _by_habit: Optional[dict] = None               # 刚才照哪条习惯办的 / 问的：他说不对就记住
    _teaching: Optional[tuple] = None              # (时刻, 哪类事, 时段)：猜错了，等着看他真正要的是哪个
    _long: Optional[Tuple[str, float]] = None      # 最近一件长活（原话, 时刻）：说“继续”就接着办它
    _resuming = False
    _starved: Optional[Tuple[float, str, bool]] = None      # 因为没额度没办成的那件：(时刻, 原话, 是不是做到一半)
    hear_app: Optional[Callable[[int], dict]] = None      # 办长活时听一个软件在说什么（服务那边的 ear.py）；没接上就是听不了

    def __init__(
        self,
        config: Optional[FastChatConfig] = None,
        transport: Optional[KeepAliveTransport] = None,
        desktop_executor: Optional[Callable[[str], Optional[str]]] = None,
        control_fn: Optional[Callable[[str, object], dict]] = None,
        clock: Callable[[], float] = time.perf_counter,
        desktop_runner=None,
        desktop_planner=None,
        confirm_fn: Optional[Callable[[object, str], bool]] = None,
        on_clause: Optional[Callable[[str], None]] = None,
    ):
        self.config = config or discover_config()
        self.transport = transport or KeepAliveTransport(max_idle=2)
        self._runner_lock = threading.RLock()
        self.desktop_executor = desktop_executor
        self.control_fn = control_fn
        self.clock = clock
        self.desktop_runner = desktop_runner
        self.desktop_planner = desktop_planner
        self.confirm_fn = confirm_fn
        self.on_clause = on_clause
        self.history: List[Dict[str, str]] = []
        self._runner = None
        self._desktop_runner = desktop_runner
        self.on_step = lambda text, live=False: None      # 每做一步报一声，悬浮窗用
        self.on_plan = lambda text, effect="": None       # 准备做什么（还没做），会不会影响他手上的事
        self.on_outcome = lambda kind, note="", choices=(): None      # 这件事收在哪一种：完成 / 部分完成 / 已停止 / 需要你处理……
        self.on_hold = lambda what, seconds: None         # 收不回来的操作要做了，倒数几秒
        self._last_report = None                          # 这一句动手的结果（秒通道、规划器都算）
        self._did_now = False                             # 这一句真办了事，但不经过执行器（打开文件夹这类）
        self._task: Optional[tuple] = None                # (时刻, 整句要求)：他接着纠正的就是这件事
        self._pick: Optional[tuple] = None                # (时刻, 整句要求, 听成的名字, 候选)：等他挑一个
        self._open: Optional[tuple] = None                # (时刻, 整句要求, 不对的名字)：他说都不是，等他说名字
        self._gave_up: Optional[tuple] = None             # (时刻, 整句要求)：反复不成已经停手的那件
        self._sent: Optional[tuple] = None                # (时刻, 收信人, 是不是真发出去了)
        self._kept = ""                                   # 被叫停时，已经做了、留在那里的
        self._instant_router = None
        self._last_desktop_task = None
        self._previous_desktop_task = None
        self._said: List[str] = []  # 最近说过的结果，避免连着重复同一句
        self._dialogue: List[Tuple[float, str, str]] = []  # (时间, 用户原话, 回复)：给桌面规划器理解指代 / 纠正
        self._attempts: List[dict] = []  # 同一件事最近几次怎么做的：用户重复 / 纠正时拿来反省，换个办法
        self._instant_report = None
        self.memory: Optional[mem.Memory] = None   # 长期记忆；只有真实对话（run_loop）才接上
        self._counted: List[tuple] = []                 # 数好了、等着写进习惯文件的：闲下来再写，不耽误说话
        self._talked: Tuple[float, str] = (-1e9, "")  # 上次聊天的时间和我说的话
        self._to_learn: List[tuple] = []               # 聊过的、还没整理进记忆的：(他说的, 我说的, 是不是打字)
        self._acted: List[tuple] = []                  # 动手的那些话：攒够几句才看一次习惯
        self._last_turn = -1e9
        self._was_typed = False
        self._wiped: Optional[int] = None
        self._folders: Tuple[float, str, list] = (-1e9, "", [])
        self.finder: Optional[Callable] = None  # 在硬盘里找文件夹 / 文件（finder.search）；只有真实对话才接上
        self.opener: Callable = finder.open_hit
        self.power_fn: Callable = power.run             # 锁屏、关机
        self.pc = None                                  # 音量、亮度、蓝牙……（pc.py）；只有真实对话才接上
        self.reminders = None                           # 定时提醒；同上
        self.coder = None                               # 后台写代码（coder.py）；同上
        self.steward = None                             # 给别的 agent 派活（steward.py）；同上
        self._tokens_at = -1e9                          # 刚问过花了多少 token：接着说“这个月呢”还是问它
        self._dial: tuple = ("", -1e9)                  # 刚调的是什么（音量 / 亮度 / 窗口 / 页面）：接着说“再大一点”还是调它
        self._sure_pc: Optional[tuple] = None           # (时刻, 要做的事, 问的那句和他的原话, 是哪几个)：清空回收站这类，等他点头
        self._asked: Optional[tuple] = None             # (时刻, 我问的, 他原来的要求, 问的时候眼前是哪个)
        self.asides = interject.Asides()                # 忙的时候他又说的几句
        self._aside_lock = threading.Lock()
        self._say_now: Optional[Callable] = None
        self._last_noted = self._last_looking = ""
        self._took, self._fixing = "", False              # 这句是忙的时候插进来的，认出来是哪种；是不是在说做得不对
        self._dropped: Tuple[float, str] = (-1e9, "")   # 卡在网络上、被下一句顶掉的那句
        self._sure: Optional[tuple] = None              # (时刻, 动作)：刚问了“要关机吗”，等他点头
        self._ask: Optional[finder.Ask] = None          # 刚问了用户“要哪个 / 在哪个盘”，等他回答
        self._opened: Optional[tuple] = None            # (时刻, 要找的, 打开的, 其余同名的)
        self._folder_now: Tuple[float, str] = (-1e9, "")  # 刚替用户打开的文件夹
        self._acting = False                            # 正在动手（规划器在跑）
        self._acting_at = -1e9
        self._spoken: List[Tuple[float, str]] = []           # 最近说过的话，用来不重复
        self._repeat: Tuple[str, float] = ("", -1e9)    # 刚做过、可以“再来一次”的那句
        self._paused = -1e9                             # 上一句就是替他暂停的：这时说“继续”是接着播
        self._sum: Tuple[str, float] = ("", -1e9)       # 刚算出来的得数，等着“再加三十”
        self._halted = -1e9                             # 上次被用户叫停的时刻
        self.words: Dict[str, str] = {}                 # 学到的名字：听成的 → 正确的（和语音服务里的是同一份）
        self._typed_now: Optional[str] = None
        self._exact = ""                                # 他刚打字写明的名字
        self.notes = dictation.Notes(self)              # 开了记事本，接着说的直接写进去
        self.unsure = False                             # 门口没把握这句是不是对我说的
        self.doubt = ""                                 # 会让他丢东西的一句，服务那边觉得哪儿不对劲（careful.doubts）
        self._leave = -1e9                              # 刚问了“要把我自己关掉吗？”的时刻
        self._twice: Optional[tuple] = None             # 刚问了“要关掉微信吗？”“是要我搜……吗？”，等他点头：(时刻, 原来那句, 改过字的名字, 问的那句, 问的时候眼前是哪个)
        self._gone = ""                                 # 他点头要关的那个窗口，已经不在眼前了：该说的话
        self._before: list = []                         # 这句话来之前，还等着他答的是哪几个（_waits）
        self._in_chat = False                           # 告诉过语音服务“现在是在聊天”
        self.typed = False                              # 这句是打字来的：字是准的，拿来对照刚才听错的
        self._began, self._full, self._note_later, self._yours = -1e9, "", "", False
        self.swaps: tuple = ()                          # 这句里哪几个名字不是识别器原样写的：(原来写的, 改成的, 还可能是哪几个)，见 asr_context.swapped
        self._certain = ""                              # 刚问过“是哪个”，他挑定的那个名字
        self._name_asked: Optional[dict] = None         # 刚请他打字告诉我一个名字：{at, user, heard}
        self._lesson: Optional[tuple] = None            # 他在教一个词，还差哪个字没说清：(什么时候问的, spell_word.Lesson)
        self._last_word = ""                            # 刚教会的那个词（“忘掉刚才那个词”）
        self._names_asked: List[str] = []               # 这次开着已经问过的，不追着问
        self._shown: dict = {}              # 报给语音服务的那一份
        self._reword_missed, self._reword_rest = 0, 0.0      # 请模型翻口令，连着几次没等到；歇到什么时候
        self._as_told = ""                               # 正在照模型翻好的那句办；这里是他的原话
        self.on_screen: Tuple[str, ...] = ()            # 眼前的窗口、标签页、按钮叫什么（ScreenWords 报来的）
        self._maybe: Optional[tuple] = None             # (时刻, 听成的, 屏幕上对着的)：他没说不对，就记下来
        self._stop_talk = threading.Event()   # 用户插话：立刻停下，不再往下说
        self._hearing = ""                    # 正在回答的这句话
        self.busy = False   # 正在处理一句话（run_loop 设置）：后台的 ScreenWords 这时不读屏幕
        self.trace = False  # 执行轨迹只在真实对话（run_loop）里写盘，测试不污染用户的记录

    def close(self) -> None:
        runner = getattr(self, "_desktop_runner", None)
        if runner is not None and hasattr(runner, "close"):
            try:
                runner.close()
            except Exception:
                pass
        media = getattr(runner, "media", None) if runner is not None else None
        if media is not None and hasattr(media, "close"):
            try:
                media.close()
            except Exception:
                pass
        self.transport.close()

    def _build_desktop_planner(self) -> DeepSeekFlashPlanner:
        """复用极速直连配置（settings_store / env / opencode.json）构造无思考流式桌面规划器。"""
        c = self.config
        dcfg = DeepSeekConfig(
            api_key=c.api_key or "",
            base_url=(c.base_url or "https://api.deepseek.com/v1").rstrip("/"),
            model=c.model or "deepseek-v4.1-flash-1214",
            thinking="disabled",
            vision=True,
            annotate_som=True,
            # 实测（2520×1680 屏、看图点小字）：1280 命中约 1/3，1600 约 9 成，1800 约 97%，首字只多约 0.2 秒
            image_format="auto", max_image_side=1800, jpeg_quality=60,      # 60 比 80 小三分之一，字照样清楚，开口快约 0.4 秒
           
        )
        if "aliyuncs.com" in dcfg.base_url:      # 实测改六段坏代码：直接写对五段，先想一想全对，多等两秒。别家的想多久封不了顶，不开
            dcfg.hard_extra = self._thinking(True)
            dcfg.code_extra = {**dcfg.hard_extra, "thinking_budget": 4000}
            dcfg.code_max_tokens += 4000      # 他说的：写代码不求快，只求准
        dcfg.think_extra = {**self._thinking(True), **({"thinking_budget": 1500} if "aliyuncs.com" in dcfg.base_url else {})}      # 该想的时候才想
        planner = DeepSeekFlashPlanner(dcfg, transport=self.transport)
        planner.meter = usage.watch
        return planner

    def warm(self) -> bool:
        """提前连好模型服务（不发内容）。"""
        c = self.config
        return bool(c.api_key and self.transport.warm(c.endpoint))

    def _dry(self) -> Optional[Exception]:
        """云端这会儿没额度：返回要抛的那个错，好省下看屏幕、念“我想想”的工夫。有额度、该再试一次了，返回 None。"""
        if quota.now_out() is None:
            return None
        c = self.config
        out = quota.Ask(c.endpoint, {"Authorization": f"Bearer {c.api_key}"}, c.model).shut() if c.base_url and c.api_key else None
        return quota.Empty(c.endpoint, out) if out is not None and not out.lack.one_model else None

    def _tried(self, text: str, say_fn, record_fn, *rest) -> dict:
        t0 = self.clock()
        try:
            return self._turn(text, say_fn, record_fn, *rest)
        except Exception as e:  # noqa: BLE001 —— 只接额度没了的，别的照旧交给外面
            if quota.read(quota.text_of(e)) is None:
                raise
            return self._starve(text, e, say_fn, t0)

    def _starve(self, text: str, e: Exception, say_fn, t0: float) -> dict:
        """要用云端，可额度没了：说一句，记着是哪件事，他说“再试试”就接着办。"""
        self._starved = (self.clock(), self._own(text), False)
        reply = _friendly_error(e, _speaks_english(self._own(text)))
        say_fn(reply, False, True)      # 不记进聊天：不然额度回来了，它还当自己没额度
        ms = round((self.clock() - t0) * 1000.0, 1)
        return {"reply": reply, "instant": False, "first_token_ms": ms, "first_clause_ms": ms, "total_ms": ms, "clauses": [reply]}

    def _try_again(self, say, en: bool = False) -> object:
        """他说“再试试”“充好了”：放行。有等着的事就去办，没有就问一小句看通不通。"""
        quota.retry()
        was, self._starved = self._starved, None
        if was is not None and self.clock() - was[0] < STARVED_S:
            self._resuming = was[2]      # 做到一半的：看清走到哪了接着做，不从头来
            return self._again_with(was[1])
        try:
            "".join(self._model({"model": self.config.model, "stream": True, "max_tokens": 4, "messages": [{"role": "user", "content": "1"}], **self._thinking(False)}, kind="test"))
        except Exception as e:  # noqa: BLE001 —— 还不通：照实说是哪样
            return say(_friendly_error(e, en))
        return say("The model works again." if en else "好了，模型又能用了。")

    def rehearse(self) -> None:
        """启动时空走一遍判断用的函数：模块和正则先载好，第一句话不用等它们。只判断，不动手，不联网。"""
        from desktop import forms, formtalk, media, office, tab_words, window_words
        from desktop.instant import InstantRouter
        from server import parse_voice_volume_cmd
        plat, router, now = current_platform(), InstantRouter(), time.time()
        for s in ("打开微信", "暂停", "把那个先放着"):
            for judge in (parse_voice_volume_cmd, pc.parse, calc.answer, converse.route, power.parse, finder.parse, finder.parse_bare, chatting.parse,
                          window_words.parse, window_words.pair, window_words.only_here, tab_words.nth, tab_words.wants_dedupe, forms.parse_form_utterance, formtalk.warm,
                          media.media_intent, media.seek_intent, lambda x: office.parse(x, "word"), lambda x: reminders.parse(x, now), lambda x: router.route(x, plat, "", "")):
                try:
                    judge(s)
                except Exception:  # noqa: BLE001 —— 只是预热
                    pass

    def _get_desktop_runner(self):
        with self._runner_lock:  # 启动时后台先载入，用户第一句话可能同时到
            return self._load_desktop_runner()

    def _load_desktop_runner(self):
        if self._desktop_runner is not None:
            return self._desktop_runner
        if self._runner is not None:
            self._desktop_runner = self._runner
            return self._desktop_runner
        planner = self.desktop_planner if self.desktop_planner is not None else self._build_desktop_planner()
        from desktop.backends import create_backend
        from desktop.runner import DesktopRunner
        backend = create_backend()
        if os.environ.get("AV_RESTORE_CURSOR") is None:
            # 像人一样，点完鼠标就停在那儿。送回原位的话，靠鼠标停着才显示的面板（抖音的通知、消息）一闪就收，怎么点都“打不开”
            backend.restore_cursor = False
        self._desktop_runner = DesktopRunner(
            backend=backend,
            planner=planner,
            mode=ExecutionMode.parse(self.config.desktop_mode),
            confirm=self.confirm_fn,
            max_rounds=20, max_history=24, input_guard_ms=0,   # 像人一样把一件多步的事做完；画面两次没动静就会停
            text_first="page" if self.config.desktop_always else "auto",      # 先只发本机整理好的整页文字，不够用再给截图
        )
        self._desktop_runner.on_step = lambda text, live=False: self.on_step(text, live)
        self._desktop_runner.on_plan = lambda text, effect="": self.on_plan(text, effect)
        self._desktop_runner.on_hold = lambda what, seconds: self.on_hold(what, seconds)
        self._desktop_runner.hold_s = self.config.hold_s
        self._desktop_runner.hang_up = lambda: self.transport.abort()
        self._desktop_runner.ears.ask = self.hear_app
        self._desktop_runner.gives_way = self._desktop_runner.keeps_watching = True
        try:  # 认字找按钮：本机的文字识别，提前启动好
            from desktop.ocr import ScreenReader
            aimer, reader = self._desktop_runner.aimer, ScreenReader()

            def use(r):
                r.warm()
                aimer.reader = r
            if not reader.disabled:
                use(reader)
            else:
                reader.later(use)      # Linux 上认字的模型还在后面下：下好了自己接上
        except Exception:
            pass
        try:  # 系统媒体会话：播放/暂停幂等、点开视频后按真实播放状态立即完成（非 Windows 自动停用）
            from desktop.media import MediaControl, audible
            media = MediaControl()
            if not media.disabled:
                media.warm()
                self._desktop_runner.media = media
                self._desktop_runner.audible = audible
        except Exception:
            pass
        return self._desktop_runner

    def build_payload(self, user_text: str) -> dict:
        c = self.config
        msgs = [{"role": "system", "content": c.system_prompt + (f"\n- {callname.note()}" if callname.current() else "")}]
        if c.max_turns > 0 and self.history:
            msgs.extend(self.history[-(c.max_turns * 2):])
        msgs.append({"role": "user", "content": user_text})
        payload: dict = {
            "model": c.model,
            "messages": msgs,
            "stream": True,
            "max_tokens": int(c.max_tokens),
            "temperature": c.temperature,
        }
        if str(c.thinking).lower() in ("off", "false", "0", "disabled", "none"):
            payload["enable_thinking"] = False
            payload["thinking"] = {"type": "disabled"}
        if c.extra_body:
            payload.update(c.extra_body)
        return payload

    def _run_desktop_instant(self, text: str) -> Optional[str]:
        if not self.config.desktop_enabled:
            return None
        if _STEPS.search(text) and not _COPY_ALL.fullmatch(text.strip()):
            return None
        if self.desktop_executor is not None:
            return self.desktop_executor(text)
        try:
            from desktop.instant import InstantRouter
            from desktop.runner import DesktopRunner
        except Exception:
            return None
        if self._instant_router is None:
            self._instant_router = InstantRouter()
        plat = current_platform()
        mode = ExecutionMode.parse(self.config.desktop_mode)
        matched = self._instant_router.route(text, plat)
        if matched is None:      # 填表的在 _fill_in 已经试过了
            return None
        self._runner = self._get_desktop_runner()
        res = self._instant_report = self._runner.run(text, mode=mode)
        if not getattr(res, "ok", True):
            results = getattr(res, "results", None) or []
            if not isinstance(results, (list, tuple)):
                results = []
            if any(getattr(r, "status", "") in ("denied", "blocked") for r in results):
                return _report_text(res, "这步得你点头，我先没动。")
            errors = [r for r in results if getattr(r, "status", "") == "error"]
            report_errors = getattr(res, "errors", None)
            if errors or isinstance(report_errors, (list, tuple)) and report_errors:
                err = getattr(errors[-1], "detail", "") if errors else report_errors[0]
                self._last_instant_error = f"本地快通道尝试「{text[:35]}」失败：{str(err)[:55]}。请反思目标是网站、文件还是其他任务，切勿重复失败命令。"
            return None
        return _report_text(res, "弄好了。")

    def _try_volume(self, text: str) -> Optional[str]:
        if self.control_fn is None:
            return None
        from server import parse_voice_volume_cmd
        cmd = parse_voice_volume_cmd(text)
        if not cmd:
            return None
        kind, val = cmd
        if kind in ("set", "delta") and not _ABOUT_VOICE.search(callname.plain(text)) and self._something_plays():      # 正放着歌、看着视频：嫌的是它，不是我说话的声音
            try:
                said = self.pc.run(pc.Do("volume", min(100, round(val * 100))) if kind == "set" else pc.Do("volume-by", 12 if val > 0 else -12))
                self._dial = ("音量", self.clock())
                return said
            except Exception as e:  # noqa: BLE001
                print(f"电脑音量没调成：{type(e).__name__}", flush=True)
        if kind == "set":
            r = self.control_fn("volume", val)
        elif kind == "delta":
            r = self.control_fn("volume_up" if val > 0 else "volume_down", abs(val))
        else:
            r = self.control_fn("volume_mute", None)
        pct = r.get("volume_pct")
        if pct is None and "volume" in r:
            pct = round(float(r["volume"]) * 100)
        if pct == 0:
            return "好，我不出声了。"
        return f"调到百分之{pct}了。" if pct is not None else "音量调好了。"

    def _something_plays(self) -> bool:
        """电脑上正放着声音：最前面的就在放；或者后台在放、而我这几秒没说过话。"""
        if self.pc is None or not self.config.desktop_enabled:
            return False
        try:
            runner = self._get_desktop_runner()
            fg = runner._foreground_fast()
            if fg is not None and runner._media_state(fg[1])[0] is True:
                return True
            spoke = max((t for t, _, r in self._dialogue if r), default=-1e9)
            return self.clock() - spoke > 8 and any(x.playing is True for x in runner._media_sessions() or [])
        except Exception:  # noqa: BLE001 看不出来就当没有
            return False

    def _what_i_did(self, text: str) -> str:
        """问它刚才做了什么、为什么那么做：把真做过的几步说出来，多做了就认。"""
        s = re.sub(r"[。.!！?？~～\s]+$", "", str(text or "").strip())
        why = _WHY_DID.fullmatch(s) is not None
        last = self._attempts[-1] if self._attempts else None
        if not why and not _WHAT_DID.fullmatch(s) or last is None or self.clock() - last["at"] > 180:
            return ""
        said, did = last["user"].strip("。.!！?？ ")[:16], _steps_said(last.get("acts") or ())
        if not did:
            return f"刚才你说「{said}」，我什么都没动。"
        return f"刚才你说「{said}」，我{did}。" + ("不该多做，这是我弄错了。" if why else "")

    def _about_me(self, text: str) -> str:
        """“用的啥模型”：看自己的设置就知道，不去问模型。真实出过的错：它照着屏幕上别的程序的字，答成了别家的型号。"""
        s = re.sub(r"[。.!！?？~～，,\s]+", "", text or "")
        return f"我现在用的是 {self.config.model}。" if self.config.model and _WHICH_MODEL.fullmatch(s) else ""

    def try_instant(self, text: str, *, desktop_follow: bool = False) -> Optional[str]:
        """0-LLM 秒级拦截：独立音量调节 / 礼貌寒暄 / 打开切换软件 / 语音打字 / 表单填写。"""
        vol_reply = self._try_volume(text)
        if vol_reply:
            return vol_reply
        if desktop_follow:
            return None
        reply = _fast_courtesy(text) or self._about_me(text) or self._what_i_did(text)
        if reply:
            return reply
        return self._run_desktop_instant(text)

    def stream_deltas(self, user_text: str) -> Iterator[str]:
        """持久连接流式请求 LLM，仅产出可见正文增量（自动忽略 reasoning_content）。"""
        c = self.config
        if not (c.base_url and c.api_key):
            raise RuntimeError("未配置模型 API（请在 http://127.0.0.1:8765/settings 配置，"
                               "或设置 AV_CHAT_API_KEY/BASE_URL，或在 opencode.json 配置提供商）")
        payload = {**self.build_payload(user_text), "stream_options": {"include_usage": True}}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {c.api_key}",
            "Connection": "keep-alive",
        }
        if c.extra_headers:
            headers.update({str(k): str(v) for k, v in c.extra_headers.items()})
        try:
            if KeepAliveTransport.proxied(c.endpoint):
                req = urllib.request.Request(c.endpoint, data=body, headers=headers)
                stream = quota.through(functools.partial(self.transport.ask, open_url), req, c.timeout)
                pooled = False
            else:
                stream = self.transport.post(c.endpoint, body, headers, timeout=c.timeout)
                pooled = True
        except Exception as e:
            usage.watch("chat", payload, error=e)
            raise
        finished, told, got = False, None, 0
        think_filter = ThinkTagFilter()
        try:
            for data in iter_sse(stream):
                if data == "[DONE]":
                    finished = True
                    break
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                if (bad := quota.fault(ev)) is not None:      # 以前不看这个，报了错也一声不吭
                    raise RuntimeError(f"模型报错：{json.dumps(bad, ensure_ascii=False)[:quota.MOST]}")
                told = ev.get("usage") or told
                choices = ev.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content") or ""
                got += len(piece)
                if piece:
                    clean = think_filter.feed(piece)
                    if clean:
                        yield clean
            tail = think_filter.flush()
            if tail:
                yield tail
        finally:
            usage.watch("chat", payload, told, got, getattr(stream, "again", ()), None, getattr(stream, "model", ""))
            if pooled:
                stream.finish(drain=finished)
            else:
                stream.close()

    # ------------------------------------------------------------ 对话：思考、看资料、记忆

    def halt(self) -> None:
        """点了停止、倒数时喊了停：不管他原话里有没有“停”这个字，正在做的都停下。"""
        self._stop_talk.set()
        cancel = getattr(self._desktop_runner, "cancel", None)
        if self._acting and cancel is not None:
            self._halted = self.clock()
            cancel.set()
            self.transport.abort()
        else:
            self.transport.abort(self._stop_talk)      # 光在聊天：只断正要回他的那一句

    def call_off(self, one: str) -> None:
        """悬浮窗上点了派出去那一行的 ×；all 是全部。"""
        if one in ("code", "all") and self.coder is not None:
            self.coder.stop()
        if one and one != "code" and self.steward is not None:
            self.steward.stop(one="" if one == "all" else one)

    def interrupted(self, text: Optional[str] = None, settled: bool = False, doubt: str = "") -> None:
        """用户插话了（text 是他新说的话，None 表示刚打断还没听完）：正在说的、正在想的都停下。settled：这句服务自己已经办了，不会再交过来。"""
        if text is None or text.strip() not in self._hearing:  # 服务会把连着的几句合成一句交过来，那几句不算插话
            if text and self._acting and doubt:      # 会丢东西、又不对劲的：别并进手上的活，办完再问他
                return
            if text and self._acting and self._crumb(text):
                self.asides.add(text).done = True
                return
            self._stop_talk.set()
            if not self._acting:
                self.transport.abort(self._stop_talk)
            if not text or not self._acting:
                return
            lasting = getattr(self._desktop_runner, "lasting", False) is True
            halt = bool(_HALT.fullmatch(text.strip()) or not lasting and (_CHANGE.search(text) or chatting.parse(self._hearing or "") is not None and draft.stops(text)))      # 正替他发消息：“我再看看”也是叫停
            # 上一句卡在网络上等回应，他又说了件明确的事：别让新的这句排队干等，马上换它
            stuck = not halt and not lasting and self.transport.waiting_s() >= STUCK_S and converse.route(text) == "act"
            cancel = getattr(self._desktop_runner, "cancel", None)
            wrong = not halt and not lasting and bool(_WRONG_NOW.search(text))
            stuck = stuck and not wrong
            if (halt or stuck or wrong) and cancel is not None:
                self._halted = self.clock()
                if stuck:
                    self._dropped = (self.clock(), self._hearing)
                cancel.set()
                self.transport.abort()
            elif cancel is not None and not settled:      # 也许是补一句，也许是另外一件事：先弄明白，手上的不停
                one = self.asides.add(text)
                if lasting and hasattr(self._desktop_runner, "asides"):      # 长活里听到的就是口令：马上并进去，不等模型认；认出来是“停”再停
                    one.kind = interject.ADD
                    if not self._listening():
                        self._desktop_runner.asides.append(one)
                threading.Thread(target=self._weigh, args=(one, self._began, lasting), name="aside", daemon=True).start()

    def _listening(self) -> bool:
        """正听着一个窗口：那里面说的话，麦克风可能又听进来一遍。"""
        return getattr(getattr(self._desktop_runner, "ears", None), "on", False) is True

    def _its_own(self, text: str) -> bool:
        """这句是那个窗口自己放出来的，不是他说的。两边认字有先后，等它一小会儿。"""
        until = time.monotonic() + ECHO_S
        while True:
            if interject.echoed(text, self._desktop_runner.ears.lately()):
                return True
            if time.monotonic() >= until or not self._listening():
                return False
            time.sleep(0.1)

    def _weigh(self, one: "interject.Aside", began: float, lasting: bool = False) -> None:
        """请模型认一下这句跟手上的事是什么关系，再决定停、并进去、还是排着。"""
        runner, stop, kind = self._desktop_runner, threading.Event(), None
        if lasting and hasattr(runner, "asides") and self._listening():
            if self._its_own(one.text):
                one.done = True
                return
            if self._began != began or not self._acting:
                return
            runner.asides.append(one)
        timer = threading.Timer(interject.WAIT_S, stop.set)
        timer.daemon = True
        timer.start()
        try:
            did = "，".join(getattr(runner, "so_far", lambda: [])())
            out = ""
            if _ONCE_MORE.fullmatch(re.sub(r"[。.！!，,\s]+$", "", one.text)):      # “再关一个”：就是再来一次，不用问
                kind = interject.NEW
            for piece in () if kind else self._model({"model": self.config.model, "stream": True, "max_tokens": 4, "temperature": 0,
                                      "messages": [{"role": "system", "content": interject.SYSTEM}, {"role": "user", "content": interject.prompt(self._hearing, did, one.text)}],
                                      **self._thinking(False), **(self.config.extra_body or {})}, stop, "aside"):
                out += piece
                if stop.is_set() or (kind := interject.read(out + "。")):
                    break
        except Exception:  # noqa: BLE001 没接模型、断网：照“另外一件事”排着
            pass
        finally:
            timer.cancel()
        with self._aside_lock:
            if self._began != began or not self._acting:      # 手上那件已经办完了：这句轮到它自己办
                return
            if lasting:
                if kind != interject.STOP or not interject.says_stop(one.text):
                    return
                one.done = True
            one.kind = kind or interject.NEW
            if one.kind in (interject.STOP, interject.FIX):
                self._halted = self.clock()
                runner.cancel.set()
            elif one.kind == interject.ADD and hasattr(runner, "asides"):
                runner.asides.append(one)
        if one.kind in (interject.STOP, interject.FIX):
            self.transport.abort()
        elif kind == interject.NEW and self._say_now is not None:
            line = next(x for x in NOTED if x != self._last_noted)
            self._last_noted = line
            self._say_now(line, False, False)      # 应一声：听见了，不是没理他

    # ------------------------------------------------------------ 硬盘里的文件夹和文件：直接找，找不准就问

    def _on_screen(self, name: str) -> bool:
        """屏幕上就有叫这个名字的东西（网页里的、软件里的）：那多半说的是它，不是硬盘里的。"""
        try:
            _, elements = self._get_desktop_runner().observe()
            return any(finder.likeness(name, e.name) >= finder.SURE for e in elements)
        except Exception:
            return False

    def _known_app(self, name: str) -> bool:
        """是装着的软件 / 常用网站，或者开着的窗口、标签页的名字：那就不是在说硬盘里的文件夹。"""
        try:
            from desktop import apps, sites
            if sites.find(name) is not None:
                return True
            app, key = apps.default_index().resolve(name, wait=False), apps.norm_key(name)
            if app.known and (key in apps.APP_ALIAS_TABLE or key in apps.SITE_ALIASES or app.kind == "url"
                                                        or finder.likeness(name, app.label) >= 0.9):
                return True
            scene = self._get_desktop_runner()._scene()
            return scene is not None and any(finder.likeness(name, p) >= 0.9 for _, n in scene.names() for p in [n, *re.split(r"\s[-–—|·]\s", n)])
        except Exception:
            return False

    def _front_folder(self) -> str:
        """正开着的文件夹：刚打开的那个，或者最前面的文件夹窗口。"""
        at, path = self._folder_now
        try:
            from desktop import explorer
            w = self._front_window()
            if w and (explorer.is_explorer_window(w) or explorer.is_arke_window(w)):
                if self.clock() - at < 30 and os.path.basename(path.rstrip("\\/")).lower() in str(w.get("title") or "").lower():
                    return path
                got = self._opened_folders(str(w.get("title") or ""))
                return str(got[0]["path"]) if got else ""
        except Exception as e:  # noqa: BLE001
            print(f"看前台文件夹失败：{type(e).__name__}", flush=True)
        return ""

    def _code(self, text: str, say_fn, record_fn, t0: float, force: bool = False) -> Optional[dict]:
        """写代码、问写得怎么样、叫它停：交给后台，马上答一句，接着能聊别的。"""
        return self._backstage([self.coder], "写代码", text, say_fn, record_fn, t0, force)

    def _backstage(self, crews: list, what: str, text: str, say_fn, record_fn, t0: float, force: bool = False) -> Optional[dict]:
        """后台干的活（写代码、给 agent 派活）：接得住就马上答一句，接不住返回 None。"""
        if self._ask is not None or self._sure is not None or self._sure_pc is not None:
            return None
        for crew in (c for c in crews if c is not None):
            try:
                got = crew.handle(text, force=force)
            except Exception as e:  # noqa: BLE001
                print(f"{what}那边出错：{type(e).__name__}: {str(e)[:120]}", flush=True)
                got = f"{what}那边出了点问题，没弄成。"
            if got is not None:
                return self._answered(text, got, say_fn, record_fn, t0)
        return None

    def _hand_out(self, text: str, say_fn, record_fn, t0: float) -> Optional[dict]:
        """派活和写代码。两边都在等他点头时，后问的那个先听。"""
        crews = [self.steward, self.coder]
        crews.sort(key=lambda c: -(c.waiting[0] if c is not None and c.waiting else -1e9))
        return self._backstage(crews, "派活", text, say_fn, record_fn, t0)

    def just_said(self) -> str:
        """刚才聊的几句，给派出去的 agent 当背景。"""
        return "\n".join(f"用户：{u[:300]}\n助手：{a[:500]}" for u, a in self._recent_dialogue()[-3:] if u and a)

    def consider(self, prompt: str) -> str:
        """不对着用户说的一次思考：分活用。"""
        payload = {"model": self.config.model, "stream": True, "max_tokens": 1500, "temperature": 0.2,
                   "messages": [{"role": "user", "content": prompt}], **self._thinking(False), **(self.config.extra_body or {})}
        return "".join(self._model(payload, kind="split"))

    def _here(self) -> str:
        """最前面的文件夹窗口是哪个。"""
        got = self._opened_folders(str(self._front_window().get("title") or ""))
        return got[0]["path"] if got else ""

    def coding_news(self) -> List[str]:
        """后台写完了要说的话；正在答他的话时先压着，免得抢话。"""
        mine = [w for w in self._waits() if w[1] != "waiting"]
        if self.busy or any(w[4] < careful.WAIT_S for w in mine):      # 正等他答一句要紧的：这时插一句“写好了，要打开吗”，他说的“好”就分不清答的是哪个
            return []
        out: List[str] = []
        for crew, what in ((self.coder, "后台写代码"), (self.steward, "派出去的活")):
            for line in crew.due() if crew is not None else ():
                self._dialogue = (self._dialogue + [(self.clock(), f"（{what}有结果了）", line)])[-DIALOGUE_TURNS * 2:]
                self._remember(f"（程序说明：{what}有结果了，把结果告诉我）", line)
                out.append(line)
        if any(re.search(r"[？?]\s*$", x) for x in out):
            self._void(mine)
        return out

    # ------------------------------------------------ 问了他一句，等他答
    def _waits(self) -> list:
        """现在等着他答的：[(记在谁那儿, 叫什么, 是哪一个, 那一个是什么时候问的, 问了多久)]。
        规矩只有一条：等着的只能是最近问出去的那一个。每句话办完，还是这句话之前就挂着的一律作废（handle_turn），所以答了“不”、说了别的、又问了新的，旧的都不会再被一声“好”办掉。
        各管什么：_sure 关机重启；_sure_pc 清空、整理、删一批文件；_twice 没听准、没把握的一句；_asked 模型或执行那边问的；_ask 要打开哪个文件；_pick / _open 是哪个名字；
        _msg_ask 发给谁；草稿的 asked 是“就发这个吗”；waiting 是派活、写代码那边问的。"""
        runner, got = self._desktop_runner or self._runner, []
        spots = [(self, x, self.clock) for x in ("_ask", "_sure", "_sure_pc", "_pick", "_open", "_asked", "_twice")] + [(runner, "_msg_ask", time.monotonic)]
        spots += [(c, "waiting", c.clock) for c in (self.coder, self.steward) if c is not None and not (getattr(c, "_news", None) and (getattr(c, "waiting", None) or ("", ""))[1] == "打开")]      # 还没念给他听的不算
        for where, name, clock in spots:
            one = getattr(where, name, None)
            if isinstance(one, (tuple, finder.Ask)):
                at = one[0] if isinstance(one, tuple) else one.at
                got.append((where, name, one, at, clock() - at))
        draft_ = getattr(runner, "_msg_draft", None)
        if isinstance(draft_, chatting.Drafted) and draft_.asked:
            got.append((draft_, "asked", draft_.asked, draft_.asked, time.monotonic() - draft_.asked))
        return got

    @staticmethod
    def _void(waits: list) -> None:
        """这几个不等了。已经换成新问题的不动。"""
        for where, name, one, at, _ in waits:
            now = getattr(where, name, None)
            if now is one and (not isinstance(now, finder.Ask) or now.at == at):
                setattr(where, name, 0.0 if name == "asked" else None)

    def _question(self) -> str:
        """刚问他的那句，后面接上他原来的要求：问“都放进回收站吗”，他原话是“都删了”，答“删吧”说的就是这件。"""
        return next((f"{a} {u}" for _, u, a in reversed(self._dialogue) if a), "")

    def _whose_yes(self, text: str) -> str:
        """问了他别的，框里正好还有一条写好没发的，他这句说的是哪个。aside：“可以”“好了”“算了”答的是那个问题，不是说草稿；
        send：问的是清空，他说“发吧”，两边都不敢动，得问清楚；空串：没有这回事，或者明着在说草稿（“把楼下改成楼上”“不发了”）。"""
        runner = self._desktop_runner or self._runner
        if not isinstance(getattr(runner, "_msg_draft", None), chatting.Drafted) or not self._before or any(name in ("asked", "_msg_ask") for _, name, *_ in self._before) \
                or chatting.parse(text) is not None or (got := runner._draft_next(text)) is None:
            return ""
        if got.do == "go" and not got.weak:
            return "aside" if careful.fits(text, self._question()) else "send"
        return "" if got.do == "set" and not got.weak or got.do == "new" or got.do in ("who", "keep", "clear") and re.search(r"发|草稿|框", text) else "aside"

    def _send_that(self, text: str, say_fn, record_fn, t0: float) -> dict:
        d = (self._desktop_runner or self._runner)._msg_draft
        d.asked, d.about = time.monotonic(), "go"
        return self._answered(text, f"是要把{'给' + d.who + '的' if d.who else '框里'}那条“{d.text[:20]}”发出去吗？", say_fn, record_fn, t0)

    def _eyes(self, person: bool = False) -> Optional[tuple]:
        """眼前是哪个窗口：((标题, 软件), 句柄, 聊天软件里开着的是谁)。看不到是 None。person：要不要认是谁（得认字，只有要发东西才认）。"""
        runner = self._desktop_runner or self._runner
        try:
            fg = runner._foreground_fast()
            who = runner._open_chat(fg[1])[0] if person and isinstance(fg, tuple) else "-"
            return (fg, runner._front_now(), None if who == "-" else who) if isinstance(fg, tuple) else None
        except Exception:  # noqa: BLE001 —— 看不到就不比
            return None

    def _moved(self, was: Optional[tuple], text: str) -> str:
        """问他的时候眼前是 was，现在换了没有：换了返回该说的话。关窗口的，还是那个窗口就行，标题变了不算；说的是网页、标签页的，标题也得一样。"""
        if was is None:
            return ""
        from desktop.runner import _other_window
        now = self._eyes(was[2] is not None)
        if now is None:
            return "看不到眼前是哪个窗口了，没动。"
        same = was[1] and was[1] == now[1] and not re.search(r"页|标签", text)
        if was[1] and now[1] and was[1] != now[1] or not same and _other_window(was[0], now[0]):
            return f"眼前换成「{(now[0][0] or now[0][1])[:14]}」了，没动。要的话再说一声。"
        if was[2] is not None and (not was[2] or not now[2] or chatting.alike(was[2], now[2]) < chatting.SURE):
            return "开着的好像不是刚才那个人了，没发。要发再说一声。"
        return ""

    def _page_named(self, text: str):
        """“蓝牙设置”“去打印机设置那里”：只说了是哪一页，就是要打开它。"""
        from desktop import spot
        name = spot.bare_label(text) or ""
        if len(name) > 1 and (copy := pc.osjobs.from_installer(name)) is not None:      # 光念软件名也是要打开它，一样先说清楚
            return pc.Do("swap-copy", copy)
        do = self.pc.parse("打开" + name) if name.endswith("设置") and len(name) > 2 else None
        return do if do is not None and do.name == "page" else None

    def _pc_jobs(self, text: str, say_fn, record_fn, t0: float) -> Optional[dict]:
        """音量、亮度、蓝牙、几点了、还有多少电、定提醒：本机直接办，不看屏幕也不问模型。"""
        sure, self._sure_pc = self._sure_pc, None
        if self.pc is None or not self.config.desktop_enabled or not ExecutionMode.parse(self.config.desktop_mode).executes:
            return None
        tell = lambda reply: self._answered(text, reply, say_fn, record_fn, t0)
        do, agreed = None, False
        if sure is not None and self.clock() - sure[0] < 20:
            if (to := self._elsewhere(sure[1], text.strip())) is not None:      # 问“都挪到图片吗”，他说“放到文档”：放那儿，不再问一遍
                if isinstance(to, str):
                    return tell(to)
                do, agreed = to, True
            elif (_YES_DO.match(text.strip()) or _YES_MORE.match(text.strip()) or self._goes_along(sure[1], text.strip())) and careful.fits(text, sure[2]) or self._named_it(sure, text):      # 问“要清空吗”，他说“重启”“关吧”：不是答应
                do = sure[1]
            elif sure[1].name == "eject-which" and (got := pc.osjobs.pick_disk(text, sure[1].value)) is not None:
                do = pc.Do("eject", got)
            elif sure[1].name == "swap-copy" and re.fullmatch(r"(?:要|就)?(?:换|退掉)(?:了|掉|成|上|它|旧的|装好的|新的|那个|那份|一下|吧|啊|呀|[，,。.!！\s])*", text.strip()):
                do = sure[1]
            elif _NOT_THAT.match(text.strip()):
                text = _NOT_THAT.sub("", text.strip())
            elif re.match(r"^(?:不|别|算了|取消|先不)", text.strip()) and len(text) <= 8:
                return tell("好，不动它。")
        if do is not None and (why := self._not_those(sure)):
            return tell(why)
        if do is None:
            if self.reminders is not None and self._ask is None:
                try:
                    got = self.reminders.handle(text)
                except OSError as e:
                    print(f"存提醒失败：{type(e).__name__}", flush=True)
                    got = "提醒没存上，你先自己记一下。"
                if got is not None:
                    return tell(got)
            if self._ask is None and (got := calc.answer(text) or (calc.go_on(self._sum[0], text) if self.clock() - self._sum[1] < 60 else None)) is not None:      # 算数、换算、日子：本机算，不会错
                self._sum = (got, self.clock())
                return tell(got)
            do = self.pc.parse(text) or self._page_named(text)
            if do is None and (named := filetalk.parse(text, bare=True)) is not None:      # “歌单拿到桌面”：硬盘上真有这个文件才算
                do = pc.Do(*named)
            if do is not None and (do.name == "undo-last" or do.name == "files" and any(p is not None and p.plain and how in ("rename", "before", "after", "trash") for how, p, _ in do.value)) and self._front_writes():
                do = None      # Word 在最前面：“撤销一下”“字号改成小四”说的是文档里的，不是文件
            if do is None and self.clock() - self._tokens_at < 60 and (asked := usage.parse(text, True)) is not None:      # 刚问过 token，接着说“这个月呢”
                do = pc.Do("tokens", asked)
            self._tokens_at = self.clock() if do is not None and do.name == "tokens" else self._tokens_at
            if do is not None and (do.name == "mute" or do.name == "tool") and not re.search(r"电脑|系统", text) and self._front_mutes():
                return None      # 开会、看视频时说“静音”“打开摄像头”，指的是眼前这个
            if do is None:
                return None
        try:
            if not agreed and (sure is None or do is not sure[1] or do.name == "eject-which"):      # 问弹哪张，他只答“好”：还得再问，也还等着他答
                ask = self.pc.question(do) if do.risky else ""
                if not ask and do.name in _FILES_MOVE and self.unsure and not self._an_order(self._full or text):      # 没把握是不是对它说的，动他文件的先问一句
                    ask = self._would_do(do, self._which_ones(do))
                if ask:
                    self._sure_pc = (self.clock(), do, f"{ask} {text}", self._which_ones(do, True))
                    return tell(ask)
            said = tell(self.pc.run(do, kill=self._force_quit))
            self._dial = ({"volume": "音量", "volume-by": "音量", "brightness": "亮度", "brightness-by": "亮度"}.get(do.name, ""), self.clock())
            return said
        except filejobs.NotMine as e:      # 没选中文件、说的不是这台电脑上的地方：看着屏幕办
            print(f"看着屏幕办：{hush.redact(str(e))}", flush=True)
            return None
        except Exception as e:  # noqa: BLE001
            print(f"电脑设置没弄成：{do.name} {type(e).__name__}: {str(e)[:120]}", flush=True)
            why = "这台电脑现在没有能出声的设备" if "-2147023728" in str(e) else str(e).strip("。") if isinstance(e, OSError) and re.match(r"[\u4e00-\u9fff]", str(e)) and len(str(e)) <= 30 else ""
            if isinstance(e, FileNotFoundError):
                why = "这台电脑上没装能办这件事的工具"
            return tell(f"没弄成：{why}。" if why else "这个没弄成，系统没让改。")

    def _which_ones(self, do, quiet: bool = False):
        """这件事动的是哪几个：选中的、找到的文件；没说名字的“强制结束”是眼前那个窗口。看不出来是 None；没有那个文件的抛 NotMine（quiet 就不抛）。"""
        v = do.value
        try:
            if do.name in ("trash", "move", "copy", "rename", "unzip", "zip"):
                return tuple(filejobs.picked(v[0]))
            if do.name in ("trash-kind", "move-kind", "copy-kind"):
                return tuple(sorted(filejobs._kinds(filejobs.folder(v[0]), v[1])))
            if do.name == "tidy":
                return tuple(sorted(x for xs in filejobs._sorted_out(filejobs.place(v[0])).values() for x in xs))
            if do.name == "files":
                return tuple(sorted({x for _, which, _ in v if which is not None for x in filetalk._found(which)[0]}))
            return self._eyes() if do.name == "kill" and not v else None
        except filejobs.NotMine:
            if quiet:
                return None
            raise
        except Exception:  # noqa: BLE001 —— 说不清是哪几个，就不比
            return None

    def _not_those(self, sure: tuple) -> str:
        """点头之前，选中的、那几个文件、眼前的窗口换了没有：换了返回该说的话，一个都不动。"""
        _, do, _, was = sure
        if was is None:
            return ""
        if do.name == "kill":
            return self._moved(was, "")
        if self._which_ones(do, True) == was:
            return ""
        return "你选中的换了，没动。要动现在选中的，再说一声。" if do.name in ("trash", "move", "copy", "rename", "unzip", "zip") else "那几个文件刚才变了，没动。再说一遍，我重新数。"

    @staticmethod
    def _would_do(do, ones) -> str:
        """没把握的一句，要动他的文件：说清是哪几个、要怎么动，问他是不是。"""
        v = do.value
        steps = v if do.name == "files" else ((do.name.split("-")[0], None, v[-1] if len(v) > 1 else ""),)
        says = {"trash": "放进" + filejobs.BIN, "move": "挪到{}", "copy": "复制到{}", "rename": "改名叫「{}」", "before": "名字前面加上「{}」", "after": "名字后面加上「{}」", "unzip": "解压", "zip": "打包"}
        acts = [says[how].format(to or "那里面") for how, _, to in steps if how in says]
        who = f"「{ones[0].name}」" if ones and len(ones) == 1 else f"这 {len(ones)} 个文件" if ones else "那几个文件"
        return f"刚才那句，是要我把{who}{'，再'.join(acts) or '动一下'}吗？"

    @staticmethod
    def _elsewhere(do, said: str):
        """问的是挪到哪儿，他答了另一个地方（“放到文档”“不，放桌面”）：返回换好地方的那件事，换不了的返回该说的话；没说别的地方是 None。"""
        if do.name not in filejobs.JOBS or not (_PUT_IN.fullmatch(said) or _YES_LOOSE.match(said)):
            return None
        spots = [filejobs._at(m[0]) for m in re.finditer(filetalk._PLACE, said) if not re.match(r"(?:文件夹)?[里上]?面?的", said[m.end():])]
        steps = list(do.value) if do.name == "files" else []
        puts = [i for i, (how, _, to) in enumerate(steps) if how in ("move", "copy") and to]
        if not spots or puts and spots[-1] == steps[puts[-1]][2] or do.name == "tidy" and spots[-1] == do.value[0]:
            return None
        if do.name in ("move", "copy", "move-kind", "copy-kind"):
            return None if do.value[-1] == spots[-1] else pc.Do(do.name, (*do.value[:-1], spots[-1]))
        if len(puts) != 1:
            return f"好，没动。要放到{spots[-1]}的话，说一声是哪些。"
        how, which, _ = steps[puts[0]]
        if which is not None and which.at == spots[-1]:
            return f"它们本来就在{spots[-1]}里，没动。"
        steps[puts[0]] = (how, which, spots[-1])
        return pc.Do("files", tuple(steps))

    def _named_it(self, sure: tuple, text: str) -> bool:
        """问“要清空吗”，他把要做的又说了一遍：“对，清掉”“全删了吧”“对，清空回收站”。比光说一个“对”还明白。"""
        if careful.acts(text) and careful.yes(text, sure[2]):
            return True
        again = re.sub(r"^(?:(?:对|是的?|嗯+|好的?|可以|行|没错|确定|确认)(?:[啊呀吧的，,\s]+|(?=[清删把])))+", "", text.strip())
        return self.pc.parse(again) == sure[1]

    @staticmethod
    def _goes_along(do, said: str) -> bool:
        """问“要整理吗”，他答“对，弄吧”：算答应。撤得回来的才听得这么宽。"""
        if do.name not in filejobs.JOBS or not said or len(said) > 16:
            return False
        bins = do.name.startswith("trash") or do.name == "files" and any(x[0] == "trash" for x in do.value)
        return bool((_YES_BIN if bins else _YES_LOOSE).match(said))

    def _front_mutes(self) -> bool:
        """最前面的是会议或网页视频：它们自己有静音。"""
        try:
            title, proc = self._get_desktop_runner().backend.foreground_info()
        except Exception:  # noqa: BLE001 看不到前台就当不是
            return False
        return bool(re.search(r"meeting|会议|zoom|teams|voov", f"{proc} {title}", re.I) or re.search(r"哔哩|bilibili|youtube|视频|直播", title or "", re.I))

    def _front_writes(self) -> bool:
        """最前面的是写字、做表的软件。"""
        from desktop import everyday, instant
        try:
            title, proc = self._get_desktop_runner().backend.foreground_info()
        except Exception:  # noqa: BLE001 看不到前台就当不是
            return False
        at = everyday.place(proc or "", False, False, title or "")
        return bool(at and "files" not in at or instant._EDITOR.search(proc or ""))

    def _force_quit(self, name: str) -> str:
        runner = self._get_desktop_runner()
        if not hasattr(runner.backend, "force_quit"):
            return "这个系统上我还不会强制结束程序，你在系统监视器里关一下。"
        done = runner.force_quit(name)
        return f"{done}结束了。" if done else f"没看到开着的{name}。" if name else "没找到要结束哪个。"

    def _agreed(self, text: str) -> str:
        """我刚问过“要点「…」吗”“是想打开它吧”，这句是答应：返回现在该去做的事（已经写成一句完整的要求），不是则返回空串。"""
        asked, self._asked = self._asked, None
        s = text.strip()
        if asked is None or self.clock() - asked[0] > ASKED_TTL_S or len(s) > 12 or not _AGREE.match(s) or not _ASKED_DO.search(asked[1]) or not careful.fits(s, asked[1] + asked[2]):
            return ""
        _, question, before, there = (*asked, None)[:4]
        if there is not None and (careful.in_front(question) or question.endswith("发出去吗？")) and (why := self._moved(there, question)):
            self._gone = why
            return ""
        m = re.search(r"「(.{1,60}?)」", question)
        if m:
            if question.endswith("」发出去吗？"):
                return f"把「{m.group(1)}」发出去"
            if "关掉" in question:      # “关掉一个了，「某某」也要关掉吗？”：答应的是关，不是点开
                return "关掉" + ("当前窗口" if m.group(1) == "当前窗口" else f"「{m.group(1)}」")
            return f"{'打开' if '打开' in question else '播放' if '播' in question else '点开'}「{m.group(1)}」"
        thing = re.sub(r"[\s。.!！?？]+$", "", before.strip())
        if re.search(r"打开|开", question) and len(thing) <= 16:
            thing = re.sub(r"^(?:打开|开)", "", thing).strip()
            if thing and self._known_app(thing):
                return "打开" + thing
        return f"用户先说「{before[:60]}」，你问他「{question[:60]}」，他答应了。当前用户要求：照你问的做"

    def _files(self, text: str, say_fn, record_fn, t0: float):
        """这句话是在找 / 打开硬盘里的东西、或者在回答刚才的问题时，就地办了。
        返回结果；("go", 剩下的要求, 给规划器的说明) 表示打开了、还有后续；None 表示跟这个无关。"""
        if self.finder is None or not self.config.desktop_enabled or not ExecutionMode.parse(self.config.desktop_mode).executes:
            return None
        ask, self._ask = self._ask, None
        sure, self._sure = self._sure, None
        text = _NOT_THAT.sub("", text.strip()) if sure is not None else text
        if sure is not None and (m := re.match(r"(?:不是|不对|错了)[，,\s]+(\S{2,8})$", text)) and power.parse(m[1]) in power.NAMES:
            text = m[1]      # “要关机吗”“不是，重启”：换一样，照样先问
        what = power.parse(text)
        if sure is not None and what in power.NAMES and what != sure[1]:
            sure = None
        if sure is not None and self.clock() - sure[0] < 20 and (_YES_DO.match(text.strip()) or _YES_MORE.match(text.strip()) or what == sure[1]) and careful.fits(text, power.NAMES[sure[1]]):
            what = sure[1]
        elif what in power.NAMES:   # 没保存的会丢，听错了也麻烦：先问
            self._sure = (self.clock(), what)
            return self._answered(text, f"要{power.NAMES[what]}吗？没保存的东西会丢。", say_fn, record_fn, t0)
        elif sure is not None and re.match(r"^(?:不|别|算了|取消)", text.strip()):
            return self._answered(text, "好，不动它。", say_fn, record_fn, t0)
        if what:
            try:
                reply = self.power_fn(what)
            except Exception as e:  # noqa: BLE001
                print(f"电源操作失败：{type(e).__name__}", flush=True)
                reply = None
            return self._answered(text, "这个没弄成。" if reply is None else reply, say_fn, record_fn, t0)
        want = hit = None
        rest_of: List[finder.Hit] = []
        if ask is not None and self.clock() - ask.at <= finder.ASK_TTL_S:
            got = finder.answer(ask, text, self.finder)
            if got == "":
                return self._answered(text, "好，不找了。", say_fn, record_fn, t0)
            if isinstance(got, finder.Ask):
                return self._ask_back(text, got, say_fn, record_fn, t0)
            if got is not None:
                hit, want, rest_of = got, ask.want, ask.options
        last = self._opened
        if hit is None and last is not None and self.clock() - last[0] < WRONG_ONE_S and len(text) <= 24 and _WRONG_ONE.search(text) \
                and finder.parse(text, asked=True) is None:
            self._opened = None
            others = finder.others(last[3], last[2])
            if not others:
                return self._ask_back(text, finder.Ask(replace(last[1], drive=""), [], tries=2), say_fn, record_fn, t0)
            if len(others) > 1:
                return self._ask_back(text, finder.Ask(last[1], others), say_fn, record_fn, t0)
            hit, want, rest_of = others[0], last[1], last[3]
        recent = last is not None and self.clock() - last[0] < WRONG_ONE_S
        if hit is None and recent and len(last) < 5 and len(text) <= 14 and _NOT_THERE.search(text):   # “没看见”：再把它拿到最前面，看看到底成没成
            self._opened = (self.clock(), *last[1:4], True)   # 又说一遍就换规划器看着屏幕查
            hit, want, rest_of = last[2], last[1], last[3]
            try:
                front = self.opener(hit)
            except Exception:  # noqa: BLE001
                front = False
            reply = f"{hit.where()} 在最前面了，你看。" if front else f"{hit.where()} 开着，可我没能把它弄到最前面，你看看任务栏。"
            self._log_steps(text, reply, f'open "{hit.path}"')
            return self._answered(text, reply, say_fn, record_fn, t0)
        if hit is None:
            from desktop import explorer
            if explorer.opens_place(text):      # 应用程序、下载、废纸篓：位置是固定的，不用翻硬盘（一翻还会弹出系统的权限窗口）
                return None
            want = finder.parse(text, asked=ask is not None or recent)
            if want is None:
                want = finder.parse_bare(text)
                if want is not None and (self._known_app(want.name) or self._on_screen(want.name)):
                    want = None
            if want is None:
                near = self._front_folder() if finder.OPEN.search(text) and not finder.is_app(text) else ""
                hit = finder.children(near, text) if near else None
                if hit is None:
                    return None
                want = finder.Want(name=hit.name, folder=hit.folder)
            elif not want.name:
                root = f"{want.drive}:\\"
                have = [d[0].upper() for d in finder.drives()]
                if have and want.drive not in have:
                    return self._answered(text, f"这台电脑没有 {want.drive} 盘，有 {'、'.join(have)}。" if have != ["/"] else f"{want.drive} 盘是 Windows 上的，这台电脑不分盘。直接说文件夹的名字，我来打开。", say_fn, record_fn, t0)
                hit = finder.Hit(root, 1.0, 0)
            elif not want.sure and want.folder is None and not want.rest and (here := finder.children(self._front_folder(), text)) is not None:
                hit, want = here, finder.Want(name=here.name, folder=here.folder)      # 眼前的文件夹里就有：不去翻整个硬盘，也不用认屏幕上的字
            else:
                timer = threading.Timer(1.2, lambda: say_fn("我找找。", False, False))
                timer.daemon = True
                timer.start()
                try:
                    bare = not want.sure and want.folder is None
                    found = self.finder(want, near=self._folder_now[1], **({"depth": finder.DEPTH} if bare else {}))
                    if bare:
                        found = [h for h in found if h.score >= 0.95]
                finally:
                    timer.cancel()
                hit, options = finder.choose(found)
                rest_of = found
                if hit is None:
                    if not want.sure or self._on_screen(want.name):
                        return None   # 说的可能是屏幕上、网页里的东西：交给看屏幕的那一路
                    return self._ask_back(text, finder.Ask(want, options), say_fn, record_fn, t0)
        slow = threading.Timer(1.5, lambda: say_fn("正在打开。", False, False))
        slow.daemon = True
        slow.start()
        try:
            front = self.opener(hit)
        except Exception as e:  # noqa: BLE001
            print(f"打开失败：{type(e).__name__}: {e}", flush=True)
            return self._answered(text, f"{hit.where()}找到了，但是打不开。", say_fn, record_fn, t0)
        finally:
            slow.cancel()
        self._opened = (self.clock(), want, hit, rest_of)
        self._folder_now = (self.clock(), hit.path if hit.folder else os.path.dirname(hit.path))
        self._folders = (-1e9, "", [])
        reply = f"{'找到了，' if want.find else ''}{hit.where()} 打开了{'。' if front else '，不过没弹到最前面。'}"
        if hit.folder is False and not front:
            reply = f"{hit.where()} 点开了，可窗口还没出来，你等它一下。"
        if hit.folder is False and os.path.splitext(hit.path)[1].lower() in finder.RISKY:
            reply = f"{hit.where()}找到了，是个程序，要运行你说一声。"
        self._log_steps(text, reply, f'open "{hit.path}"')
        if want.rest and (converse.tell_after(text) or converse.route(want.rest) == "talk"):
            res = self._talk(text, say_fn, record_fn, t0, after=True)
            return res if "act" not in res else self._answered(text, reply, say_fn, record_fn, t0)
        if want.rest:
            path = hit.path.replace("\\", "/")
            return "go", want.rest, f'[程序已经替用户打开了 {path}，不要再打开一遍。用户的原话是“{text[:80]}”，现在接着做后面的：{want.rest[:80]}]'
        return self._answered(text, reply, say_fn, record_fn, t0)

    def _ask_back(self, text: str, ask: "finder.Ask", say_fn, record_fn, t0: float) -> dict:
        ask.at, self._ask = self.clock(), ask
        return self._answered(text, ask.question(), say_fn, record_fn, t0)

    def _answered(self, text: str, reply: str, say_fn, record_fn, t0: float) -> dict:
        text = self._own(text)
        if reply:
            say_fn(reply, False, False)
        self._remember(text, reply or "（照做了）")
        self._dialogue = (self._dialogue + [(self.clock(), text, reply)])[-DIALOGUE_TURNS * 2:]
        self._last_desktop_task = (text, self.clock())
        if record_fn is not None and reply:
            record_fn(reply)
        ms = round((self.clock() - t0) * 1000.0, 1)
        return {"reply": reply, "instant": True, "files": True, "first_token_ms": ms, "first_clause_ms": ms, "total_ms": ms, "clauses": [reply] if reply else []}

    def _log_steps(self, text: str, reply: str, steps: str) -> None:
        self._attempts = [{"at": self.clock(), "user": self._own(text), "reply": reply, "steps": steps}]
        self._did_now = True

    def _model(self, payload: dict, stop: Optional[threading.Event] = None, kind: str = "chat") -> Iterator[str]:
        """按给定内容问一次模型，流式给出正文；stop 置位就立刻断开。kind：用在哪，只用来记用量。"""
        c = self.config
        payload = {**payload, "stream_options": {"include_usage": True}}      # 让它在最后报一下花了多少 token
        if not (c.base_url and c.api_key):
            raise RuntimeError("未配置模型 API（请在 http://127.0.0.1:8765/settings 配置）")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {c.api_key}",
                   **{str(k): str(v) for k, v in (c.extra_headers or {}).items()}}
        try:
            if KeepAliveTransport.proxied(c.endpoint):
                stream = quota.through(functools.partial(self.transport.ask, open_url, stop=stop), urllib.request.Request(c.endpoint, data=body, headers=headers), c.timeout)
            else:
                stream = self.transport.post(c.endpoint, body, headers, timeout=c.timeout, stop=stop)
        except Exception as e:
            usage.watch(kind, payload, error=e)
            if isinstance(e, ConnectionAbortedError) and stop is not None and stop.is_set():      # 他喊停，我们自己掐断的
                return
            raise
        finished, think_filter, seen, ended = False, ThinkTagFilter(), False, False
        told, got = None, 0
        try:
            for data in iter_sse(stream):
                if stop is not None and stop.is_set():
                    return
                if data.strip() == "[DONE]":
                    finished = seen = True
                    break
                try:
                    ev = json.loads(data)
                    choices = ev.get("choices") or []
                except (ValueError, AttributeError):
                    continue
                if (bad := quota.fault(ev)) is not None:
                    raise RuntimeError(f"模型报错：{json.dumps(bad, ensure_ascii=False)[:quota.MOST]}")
                told = ev.get("usage") or told
                seen = True
                ended = ended or bool(choices and choices[0].get("finish_reason"))
                piece = ((choices[0].get("delta") or {}).get("content") or "") if choices else ""
                got += len(piece) + len((choices[0].get("delta") or {}).get("reasoning_content") or "") if choices else 0
                clean = think_filter.feed(piece) if piece else ""
                if clean:
                    yield clean
            tail = think_filter.flush()
            if tail:
                yield tail
            if not seen:
                raise ConnectionError("回来的是网页，不是模型的回答")
            if finished or ended:
                self._says_end = c.endpoint
            elif getattr(self, "_says_end", "") == c.endpoint:      # 这家平时说完会打招呼，这回没有：断了
                raise ConnectionError("回答断在半路")
        except ConnectionAbortedError:      # 他喊停，我们自己掐断的，不算网断了
            if stop is None or not stop.is_set():
                raise
        finally:
            if not finished and told is None and int(payload.get("max_tokens") or 0) <= 64 and hasattr(stream, "finish"):
                # 短答听到一半就够用了：剩下那几个字由后台收完，才知道花了多少，连接也不用重建。长的不收，叫停了还让它写就是白花钱
                threading.Thread(target=self._hear_rest, args=(stream, kind, payload, got), name="hear-rest", daemon=True).start()
            else:
                usage.watch(kind, payload, told, got, getattr(stream, "again", ()), None, getattr(stream, "model", ""))
                if hasattr(stream, "finish"):
                    stream.finish(drain=finished)
                else:
                    stream.close()

    @staticmethod
    def _hear_rest(stream, kind: str, payload: dict, got: int) -> None:
        told, finished = None, False
        try:
            for data in iter_sse(stream):
                if data.strip() == "[DONE]":
                    finished = True
                    break
                told = (json.loads(data) or {}).get("usage") or told
        except Exception:  # noqa: BLE001 —— 收不完就按估的记
            pass
        usage.watch(kind, payload, told, got, getattr(stream, "again", ()), None, getattr(stream, "model", ""))
        stream.finish(drain=finished)

    def show_names(self) -> None:
        """眼前写着哪些字报给语音服务（只在本机、只留在内存里）：他光念一个名字时，它才知道那是在叫眼前的东西。"""
        page = getattr(self._desktop_runner or self._runner, "page", None)
        now = {"names": list(dict.fromkeys(n[:40] for n in self.on_screen))[:500],
               "lines": list(dict.fromkeys(s.text[:40] for s in page.segs))[:500] if page is not None else [],
               "title": page.title if page is not None else ""}
        if now == self._shown or self.control_fn is None or not self.config.desktop_enabled:
            return
        self._shown = now
        try:      # 名字说半截也算，页面上的字要整行对上，所以分开报；title 是这些字在哪个窗口里
            self.control_fn("seen", now)
        except Exception:  # noqa: BLE001 —— 没报上只是少认几个名字
            self._shown = {}

    def _reword(self, said: str):
        """本机规则都没接住：马上请模型把这句翻成明白口令，跟看屏幕同时进行。不值得问的返回 None。"""
        if self._as_told or self.clock() < self._reword_rest or not reword.worth(said) or not (self.config.base_url and self.config.api_key) or self._dry():
            return None
        try:
            fg = self._get_desktop_runner()._foreground_fast() or ("", "")
        except Exception:
            fg = ("", "")
        msgs = [{"role": "system", "content": reword.SYSTEM},
                {"role": "user", "content": reword.prompt(said, f"{fg[1]}｜{fg[0]}", [n for n in self.on_screen if len(n) <= 40], self._recent_dialogue())}]
        ask = lambda m, stop: self._model({"model": self.config.model, "stream": True, "max_tokens": 48, "temperature": 0,      # noqa: E731
                                           "messages": m, **self._thinking(False), **(self.config.extra_body or {})}, stop, "reword")
        return reword.start(ask, msgs, said, tell=self._reword_came)

    def _reword_came(self, came: bool) -> None:
        """连着几次都没等到回话：先歇一会儿，直接照老办法办。"""
        self._reword_missed = 0 if came else self._reword_missed + 1
        if not came and self.trace:
            print("（模型没来得及翻，直接看着屏幕办）", flush=True)
        if self._reword_missed >= reword.MISSES:
            self._reword_missed, self._reword_rest = 0, self.clock() + reword.REST_S

    def _as_meant(self, said: str, got: Tuple[str, str], say_fn, record_fn, is_interrupted, on_clause, t0: float) -> dict:
        """模型听懂了：照它翻的那句再走一遍本机的路。记下来的还是他的原话。"""
        kind, line = got
        if kind == "do" and _GONE.search(line) and not _GONE_SAID.search(said):      # 没听准、靠猜的：关窗口、退软件这种先问，猜错了他的东西就没了
            kind, line = "ask", f"刚才那句没听准，是要「{line}」吗？"
        if self.trace:
            print(f"（模型听成：{'问他' if kind == 'ask' else '做'}「{hush.redact(line)}」）", flush=True)
        if kind == "ask":
            return self._answered(said, line, say_fn, record_fn, t0)
        runner = self._get_desktop_runner()
        if isinstance(runner.cancel, threading.Event) and runner.cancel.is_set():      # 刚翻好他就喊停、改口了
            return {"reply": "", "instant": False, "silent": True, "aborted": True, "first_token_ms": 0.0, "first_clause_ms": 0.0, "total_ms": 0.0, "clauses": []}
        whole = self._full
        self._as_told = runner.told = said      # 记下来的、算不算他点过头的，都只看他的原话
        try:
            res = self.handle_turn(line, say_fn, record_fn, is_interrupted, on_clause)
        finally:
            self._as_told = runner.told = ""
            self._full = self._hearing = whole
        return {**res, "total_ms": round((self.clock() - t0) * 1000.0, 1), "meant": line}

    def _thinking(self, on: bool) -> dict:
        """开 / 关思考的请求参数。思考长度封顶：实测首句 1.2–2.2 秒，不封顶偶尔会想很久。"""
        if not on:
            return {"enable_thinking": False, "thinking": {"type": "disabled"}}
        p: dict = {"enable_thinking": True, "thinking": {"type": "enabled"}}
        if "aliyuncs.com" in self.config.base_url:
            p["thinking_budget"] = 400
        return p

    def _front_window(self) -> dict:
        from desktop import explorer
        try:
            return next((w for w in explorer._enum_windows_win32() if str(w.get("title") or "").strip()
                         and "cangjievoice" not in str(w.get("process") or "").lower()), {})
        except Exception:
            return {}

    def _opened_folders(self, key: str) -> list:
        """开着的文件夹窗口，最前面的排第一。查一次要近 1 秒，所以停顿时先查好（HeadStart），短时间内复用。"""
        from desktop import explorer
        at, k, got = self._folders
        if key and k == key and self.clock() - at < 20:      # key 空着：Mac，看一眼只要几十毫秒，每次看新的
            return got
        got = sorted(explorer.list_open_folders(), key=lambda w: w.get("z", 0))
        self._folders = (self.clock(), key, got)
        return got

    def look_folder(self) -> None:
        """提前准备：前台就是文件夹窗口时，先查好它的路径。"""
        from desktop import explorer
        w = self._front_window()
        if w and (explorer.is_explorer_window(w) or explorer.is_arke_window(w)):
            self._opened_folders(str(w.get("title")))

    def open_folder(self, text: str):
        """(这句话说的是哪个文件夹, 前台窗口说明)；跟文件夹无关时路径为 None。"""
        import folders
        from desktop import explorer
        try:
            w = self._front_window()
            front = f"{w.get('process') or ''} {w.get('title') or ''}".strip()
            path = self._folder_now[1] if self.clock() - self._folder_now[0] < 20 else folders.named(text)   # 刚替他打开的，说的就是它
            is_folder = bool(w) and (explorer.is_explorer_window(w) or explorer.is_arke_window(w))
            mac = sys.platform == "darwin" and not w
            opened = self._opened_folders("") if mac and path is None else []
            is_folder = is_folder or bool(opened and opened[0].get("front"))
            if path is None and converse.about_files(text, is_folder):
                opened = opened if mac else self._opened_folders(str(w.get("title") or ""))
                path = opened[0]["path"] if opened else None
            return path, front
        except Exception as e:  # noqa: BLE001 —— 资料拿不到就不带，照样回答
            print(f"读文件夹失败：{type(e).__name__}", flush=True)
            return None, ""

    def look(self):
        """(截图, 前台窗口说明)：问的是屏幕上的东西时才用。"""
        try:
            frame, _ = self._get_desktop_runner().observe()
            return frame_image(frame, 1600), f"{frame.process_name} {frame.window_title}".strip()
        except Exception as e:  # noqa: BLE001
            print(f"看屏幕失败：{type(e).__name__}", flush=True)
            return None, ""

    def _memory_command(self, text: str) -> Tuple[str, str]:
        """“记住…”“忘掉…”先真的办了，再让它说。返回 (直接要说的话, 给模型的说明)。"""
        if self.memory is None:
            return "", ""
        try:
            return self._change_memory(text)
        except kept.NotSaved:
            return "存记忆的文件这会儿动不了，没改成，过一会儿再跟我说一遍。", ""

    def _change_memory(self, text: str) -> Tuple[str, str]:
        if mem.wants_wipe(text):
            n = self.memory.wipe()
            self._to_learn, self._acted, self._deed, self._counted = [], [], None, []
            return (f"关于你的 {n} 条都清掉了。" if n else "我这儿本来就没记什么。"), ""
        what = mem.wants_keep(text)
        if what:
            if mem.SECRET.search(what):
                return "", "程序没有记：像是密码、证件或卡号这类，不存。"
            return "", f"程序已记下：{what}" if self.memory.add([what], mem.kind_of(what)) else "这条早就记着了。"
        what = mem.wants_forget(text)
        if what:
            with self.memory.changing():      # 读不出来就直说，不能说成“没找到”
                pass
            gone = self._learn(forget=what)
            return "", f"程序已删除：{'；'.join(gone)}" if gone else "程序没找到相关的记忆，什么都没删。"
        return "", ""

    def _learn(self, forget: str = "") -> List[str]:
        """从刚聊的内容里挑出值得长期记的（或按要求删掉）；返回删掉的条目。"""
        store, turns = self.memory, self._acted[-12:] + self._to_learn
        if store is None or not (turns or forget) or (forget and not store.sync().facts):
            return []
        if not forget:
            self._to_learn, self._acted = [], []
        payload = {"model": self.config.model, "stream": True, "max_tokens": 400, "temperature": 0.1,
                   "messages": [{"role": "system", "content": converse.LEARN_SYSTEM},
                                {"role": "user", "content": converse.learn_prompt(store, turns, forget)}], **self._thinking(False)}
        got = converse.parse_learned("".join(self._model(payload, kind="learn")))
        gone = store.remove(got["remove"])
        if not forget:
            store.add(got["add"])
            store.add(got["me"], "me")
            self._learn_typed(got["names"], [t[0] for t in turns if len(t) > 2 and t[2]])
        return gone

    def _learn_typed(self, names: Sequence[str], typed: Sequence[str]) -> None:
        """他打字写过的专有名词：记住，以后听到读音相近的优先往它上靠。必须原样出现在他打的字里，普通词不记。"""
        known = {heard.plain(v) for v in self.words.values()}
        for name in names:
            if heard.plain(name) not in known and heard.is_name(name) and any(name in t for t in typed) and not heard.common_word(name) and not mem.SECRET.search(name):
                self._learn_name(word=name)

    def learn_when_idle(self, idle_s: float = 20.0) -> None:
        """聊完安静一会儿再整理记忆，不占用正在进行的对话。"""
        if self.memory is None:
            return
        now = self.memory.sync()
        if now.unread:      # 这会儿读不出来：先留着，能读了再整理
            return
        wiped, self._wiped = self._wiped, now.wiped
        if wiped is not None and wiped != self._wiped:      # 刚在设置页清空过：清空之前说的不再记回来
            self._to_learn, self._acted = [], []
        if self.busy or self.clock() - max(self._talked[0], self._last_turn) < idle_s or self._dry():      # 没额度就先留着，有了再整理
            return
        if not self._to_learn and len(self._acted) < HABIT_TURNS and not any(t[2] or _HABIT.search(t[0]) for t in self._acted):
            return
        from desktop.prefs import read_desktop_prefs
        if read_desktop_prefs().get("learn_me") is False:      # 设置里关了“边用边记”：只记他明说要记的
            self._to_learn, self._acted = [], []
            return
        try:
            self._learn()
        except Exception as e:  # noqa: BLE001
            print(f"整理记忆失败：{type(e).__name__}", flush=True)

    def _talk(self, text: str, say_fn, record_fn, t0: float, after: bool = False) -> dict:
        """好好回答一句。返回和 handle_turn 一样的结果；其实该动手时返回 {"act": 要做的事}。"""
        self._stop_talk.clear()
        self._hearing = text
        self._chatting(True)
        direct, note = self._memory_command(text)
        if after:
            note += "\n程序说明：这句话里要动手的部分已经处理过了，现在只需要回答或讲解，不要输出“[做]”。"
        think, spoken, lock = converse.deep(text), [], threading.Lock()
        first: List[float] = []

        def speak(s: str) -> None:
            with lock:
                if self._stop_talk.is_set():
                    return
                if not first:
                    first.append(round((self.clock() - t0) * 1000.0, 1))
                spoken.append(s)
                say_fn(s, False, False)

        def filler() -> None:
            with lock:
                if not first and not self._stop_talk.is_set():
                    say_fn(converse.FILLERS[len(self.history) // 2 % len(converse.FILLERS)], False, False)

        full: List[str] = []
        timer = threading.Timer(converse.FILLER_AFTER_S, filler)
        timer.daemon = True
        if direct:
            full.append(direct)
            speak(direct)
        else:
            if (dry := self._dry()) is not None:
                raise dry
            if think:
                timer.start()
            try:
                info, image = converse.materials(text, self)
                if note:
                    info += "\n\n" + note
                ask: object = f"{info}\n\n用户说：{text}"
                if image:
                    ask = [{"type": "text", "text": ask},
                           {"type": "image_url", "image_url": {"url": f"data:{image[0]};base64," + base64.b64encode(image[1]).decode("ascii")}}]
                payload = {"model": self.config.model, "stream": True, "max_tokens": 1200 if think else 500, "temperature": 0.6,
                           "messages": [{"role": "system", "content": converse.system()}, *self.history[-16:], {"role": "user", "content": ask}],
                           **self._thinking(think), **(self.config.extra_body or {})}
                try:
                    got = self._hear_out(payload, full, speak)
                except urllib.error.HTTPError as e:
                    if e.code != 400 or not think or full:
                        raise
                    got = self._hear_out({**{k: v for k, v in payload.items() if k != "thinking_budget"}, **self._thinking(False)}, full, speak)
            finally:
                timer.cancel()
            if got is not None:   # [做]、[写]、[派] 或 [静]
                if got.startswith("[派]"):
                    return self._backstage([self.steward], "派活", got[3:] or text, say_fn, record_fn, t0, force=True) or self._answered(text, "现在派不了活。", say_fn, record_fn, t0)
                if got.startswith("[写]"):
                    return self._code(got[3:] or text, say_fn, record_fn, t0, force=True) or self._answered(text, "这边没接上写代码的工具，写不了。", say_fn, record_fn, t0)
                if got:
                    self._chatting(False)
                    return {"act": got}
                if converse.sigh(text):
                    return self._answered(text, converse.sigh(text), say_fn, record_fn, t0)
                return {"reply": "", "instant": False, "aborted": False, "first_token_ms": 0.0, "first_clause_ms": 0.0,
                        "total_ms": round((self.clock() - t0) * 1000.0, 1), "clauses": [], "silent": True}
        cut = self._stop_talk.is_set()
        reply = ("".join(spoken) if cut else "".join(full)).strip()
        if reply:
            self._remember(text, reply + ("……（说到这里被用户打断）" if cut else ""))
            self._note_dialogue(text, reply)
            self._to_learn = (self._to_learn + [(text, reply, self._was_typed)])[-12:]
            if self._acted and self._acted[-1][0] == text:
                self._acted.pop()
            if record_fn is not None:
                record_fn(reply)
        self._attempts, self._starved = [], None
        self._last_desktop_task = None
        self._talked = (self.clock(), reply)
        ms = round((self.clock() - t0) * 1000.0, 1)
        return {"reply": reply, "instant": False, "talk": True, "aborted": cut, "first_token_ms": first[0] if first else ms,
                "first_clause_ms": first[0] if first else ms, "total_ms": ms, "clauses": spoken}

    def _chatting(self, on: bool) -> None:
        """告诉语音服务接下来说的是聊天还是办事：聊天时的反问，不能让旁边随便一句话都成了回答。"""
        if on == self._in_chat or self.control_fn is None:
            return
        self._in_chat = on
        try:
            self.control_fn("chat", on)
        except Exception:  # noqa: BLE001 —— 没报上，只是门口松一点
            self._in_chat = not on

    def _nobody_knows(self, text: str) -> str:
        """“TTG 从眼前撤走”：点了个名字，可屏幕上没有、没装、没聊过，又不是一句明白的吩咐。返回那个名字。"""
        s = text.strip()
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9]+", s) if not _EVERYDAY_EN.fullmatch(w)]
        if not words or not re.search(r"[\u4e00-\u9fff]", s) or converse.route(s) or attention.wants_answer(s) or attention.Gate().plain(s.rstrip("。.!！?？ ")).ok:
            return ""
        around = " ".join([*self.on_screen, *(u + a for _, u, a in self._dialogue[-6:]), *self.words, *self.words.values()]).lower()
        return "" if any(w.lower() in around or self._known_app(w) for w in words) else words[0]

    def _hear_out(self, payload: dict, full: List[str], speak: Callable[[str], None]) -> Optional[str]:
        """边收边说。开头是“[做] …”时返回要做的事，“[静]”返回空串；正常说完返回 None。"""
        splitter, held, opened = ClauseStreamSplitter(first_min=6, next_max=60), "", False
        for delta in self._model(payload, self._stop_talk):
            if not opened:
                held += delta
                if held.lstrip()[:1] in ("", "[", "［", "【") and len(held) < 200:
                    continue
                opened, delta = True, held
            full.append(delta)
            for clause in splitter.feed(delta):
                speak(clause)
        if not opened and held.strip():
            m = re.match(r"\s*[\[［【]\s*(做|写|派|静)\s*[\]］】]\s*[:：]?\s*(.*)", held, re.S)
            if m:
                if m.group(1) in "写派":
                    return f"[{m.group(1)}]" + m.group(2).strip()
                return (m.group(2).strip() or "照用户说的做") if m.group(1) == "做" else ""
            full.append(held)
            for clause in splitter.feed(held):
                speak(clause)
        tail = splitter.flush()
        if tail:
            speak(tail)
        return None

    def _own(self, text: str) -> str:
        """照模型翻好的那句办时，记下来的还是他的原话。"""
        return self._as_told or text

    def _remember(self, user_text: str, reply_text: str) -> None:
        user_text = self._own(user_text)
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": reply_text})
        cap = max(2, self.config.max_turns * 2)
        if len(self.history) > cap:
            self.history = self.history[-cap:]

    def _recent_dialogue(self) -> List[Tuple[str, str]]:
        now = self.clock()
        return [(u, a) for t, u, a in self._dialogue
                if now - t <= (DIALOGUE_TTL_S if a else FRAGMENT_TTL_S)][-DIALOGUE_TURNS:]

    def _say_warm(self, text: str) -> str:
        text = _warm(text, self._said)
        self._said = (self._said + [text])[-2:]
        return text

    def _can_note(self) -> bool:
        """有话等着他回答的时候，这句是回答，不是要记的。"""
        return self.config.desktop_enabled and self.finder is not None and self.desktop_executor is None \
            and all(x is None for x in (self._ask, self._sure, self._sure_pc, self._asked))

    def foresee(self, text: str) -> bool:
        """话音刚停，按听到的先算着（简单的事常常他刚说完就有结果）。要先问一句、在纠错、在聊天的不预测。"""
        c = self.config
        if self.busy or self.notes.on or not (c.desktop_enabled and c.desktop_always and c.base_url and c.api_key) or len(text.strip()) < 3 or self._dry() \
                or self._ask is not None or self._sure is not None or self._sure_pc is not None or self._asked is not None:
            return False
        now = self.clock()
        text = _neat(text)
        if self.habits is not None and habits.wants(text) is not None:
            return False      # “老样子”：换成哪件事还没定，先问模型是白花钱
        if self._form_runner(text) is not None:
            return False      # 填表本机就办了：不替他先花一次模型
        if self._stray(text) or self._messaging(text) or self._retry_note(text, now) or converse.route(text, now - self._talked[0], self._talked[1]) not in ("act", ""):
            return False
        return self._get_desktop_runner().foresee(text, self._recent_dialogue(), True, self._known())

    def _crumb(self, text: str) -> bool:
        """正办着他用中文说的一件事，冒出一声“No.”“Oh,”：不是喊停，手上的照做，也不当成下一件事。真问着他话的时候不算。
        真实出过的错：“点第一个”正要点，一声“No.”被模型认成喊停，没点成，他只好再说一遍。"""
        s = text.strip()
        waits = getattr(self._desktop_runner, "awaiting", None)
        return (_LONE_EN.fullmatch(s) or _MURMUR.fullmatch(s)) is not None and re.search(r"[\u4e00-\u9fff]", self._hearing or "") is not None \
            and all(x is None for x in (self._ask, self._sure, self._sure_pc, self._asked)) and not (callable(waits) and waits(text) is True)

    def _stray(self, text: str) -> bool:
        """他一直在说中文，突然冒出一句没头没脑的英文（“Taco was hell”“Turn on”）：是旁边的声音或听错了，不为它花几秒。"""
        s = text.strip()
        words = re.findall(r"[A-Za-z][A-Za-z']*", s)
        murmur = _MURMUR.fullmatch(s) is not None or _LONE_EN.fullmatch(s) is not None
        if re.search(r"[\u4e00-\u9fff\d]", s) or self._asked is not None or not murmur and (len(words) < 2 or len(words) > 8 or _EN_PLAIN.search(s)):
            return False
        lately = [u for t, u, _ in self._dialogue[-4:] if self.clock() - t < 600]
        if sum(bool(re.search(r"[\u4e00-\u9fff]", u)) for u in lately) < 2 or self._known_app(s):
            return False
        try:
            scene = self._get_desktop_runner()._scene()
            names = " ".join(n for _, n in scene.names()).lower() if scene is not None else ""
        except Exception:
            names = ""
        return not any(len(w) >= 4 and w.lower() in names for w in words)

    def _filled_in(self, text: str) -> str:
        """补全半截话：我问“最小化哪个窗口”，他答“当前窗口” → “最小化当前窗口”；
        他说“我让你在抖音搜索” → 接上刚才要搜的那几个字。不是半截话就原样返回。"""
        s = re.sub(r"[。.！!\s]+$", "", text.strip())
        now = self.clock()
        asked = self._asked
        if asked is not None and now - asked[0] <= ASKED_TTL_S and 2 <= len(s) <= 14 and _WHICH.search(asked[1]) and not re.search(r"[？?，,]", s):
            verb = _VERB_ONLY.match(asked[2].strip())
            if verb and not _VERB_ONLY.match(s) and not _AGREE.match(s) and not re.match(r"不|算了|取消|没|别|随便|都", s):
                return verb[1] + re.sub(r"^(?:是|就是|就)(?=.{2})|(?:吧|啊|呀)$", "", s)
        m = re.fullmatch(r"(?:我(?:是)?(?:让|叫|要)你|我说的?是|是)?(在.{2,10}?(?:里面?|上)?)(?:搜索?|搜一下|找|查)", s)
        if m:
            for a in reversed(self._attempts):
                q = re.search(r"(?:搜索?|搜一下|查一下)(?!框|栏|引擎)(.{2,30}?)[。.\s]*$", a["user"]) if now - a["at"] <= RETRY_WINDOW_S else None
                if q:
                    return f"{m[1]}搜索{q[1].strip()}"
        return text

    def _dialed(self, text: str) -> str:
        """刚调过电脑音量、亮度、窗口、网页，接着说“再大一点”“太亮了”“还是三十吧”：补成一整句，还是调那样东西。"""
        what, at = self._dial
        s = re.sub(r"[。.！!，,\s]+$", "", text.strip())
        if (m := _NOT_BUT.match(s)) and not _POINTS.search(m["to"]) and self._ask is None \
                and not (self._attempts and _same_ask(m["to"], self._attempts[-1]["user"])):      # 又说了一遍同样的：是在说没做成
            self._sure = self._sure_pc = None      # 刚问的“要关机吗”他没答应，说的是另一件事
            return m["to"]
        if self.clock() - self._paused < 1800 and _CARRY_ON.fullmatch(s):
            return "继续播放"
        if self._long and self.clock() - self._long[1] < 1800 and longjob.GO_ON.fullmatch(s):
            self._resuming = True
            return self._long[0]
        last, when = self._repeat
        if last and self.clock() - when < 30 and (m := _ONCE_MORE.fullmatch(s)) and (not m["tab"] or "标签" in last) and (not m["shut"] or re.search(r"关.*页|页.*关|关.*标签|标签.*关", last)):
            self._attempts = []
            return last
        if not what or self.clock() - at > 45 or len(s) > 10:
            return text
        m = re.fullmatch(r"(?:还是|还要|再|稍微|那|就|\s)*(大|高|响|亮|小|低|轻|暗)(?:一?点儿?|一?些)(?:吧|啊|呀)?", s)
        over = re.fullmatch(r"(?:有点|太)(?:过)?(大|高|响|吵|亮|刺眼|小|低|轻|暗)(?:了|啦)?", s)
        if what == "窗口" and re.fullmatch(r"(?:还原|恢复)(?:一下|原样|原来的?大小)?", s):
            return "还原窗口"
        if what == "窗口" and (side := re.fullmatch(r"(?:还是|不对[，,]?)?放(左|右|中)[边间](?:吧)?", s)):
            return f"窗口放{side[1]}{'间' if side[1] == '中' else '边'}"
        up = (m[1] in "大高响亮") if m else over[1] in ("小", "低", "轻", "暗") if over else None
        n = re.fullmatch(r"(?:不对|不是)?[，,\s]*(?:还是|是|改成?|换成|调到|到|就|那)*((?:百分之)?(?:\d{1,3}|[一二三四五六七八九十百]+))(?:吧)?", s)
        if up is not None or n:
            self._dial = (what, self.clock())
        if up is not None:
            return {"音量": f"电脑声音{'大' if up else '小'}一点", "亮度": f"屏幕{'亮' if up else '暗'}一点", "窗口": f"窗口{'大' if up else '小'}一点",
                    "页面": f"页面{'放大' if up else '缩小'}一点"}[what]
        return f"{'电脑音量' if what == '音量' else '屏幕亮度'}调到{n[1]}" if n and what in ("音量", "亮度") else text

    def _drafting(self, text: str) -> bool:
        """有一条写好没发的，这句说的就是它。"""
        r = getattr(self, "_desktop_runner", None) or getattr(self, "_runner", None)
        return isinstance(getattr(r, "_msg_draft", None), chatting.Drafted) and r.awaiting(text) is True

    def _messaging(self, text: str) -> bool:
        """这句是要发消息，或者在补全 / 追问刚才那条消息：直接去办，不聊、不猜。"""
        if not self.config.desktop_enabled:
            return False
        waits = getattr(getattr(self, "_desktop_runner", None) or getattr(self, "_runner", None), "awaiting", None)
        return callable(waits) and waits(text) is True or chatting.parse(text) is not None

    def _fresh(self, reply: str, acted: bool) -> str:
        """同样的话三分钟内不说第二遍：说过的半句去掉；整句都说过，做了事就换个短的说法。"""
        now = self.clock()
        self._spoken = [(t, s) for t, s in self._spoken if now - t < 180][-6:]
        old = [_gist(c) for _, s in self._spoken for c in re.split(r"[，。！？,!?]", s)]
        parts = [p for p in re.findall(r"[^，。！？,!?]+[，。！？,!?]*", reply) if p.strip()]
        new = [p for p in parts if not any(_same_gist(_gist(p), o) for o in old)]
        if not re.search(r"[？?]", reply) and len(new) < len(parts):
            if new:
                reply = re.sub(r"[，,]\s*$", "。", "".join(new).strip())
            elif acted:
                reply = next((s for s in _AGAIN_SAY if s not in [x for _, x in self._spoken[-2:]]), _AGAIN_SAY[0])
        self._spoken.append((now, reply))
        return reply

    def _note_dialogue(self, user_text: str, reply: str, report=None) -> None:
        """记下这一轮。附上到底有没有动手，免得它把没做的事当成做过。没回应的话（多半是噪音或半句）只短暂保留。"""
        if reply and report is not None:
            n = sum(1 for r in (getattr(report, "results", None) or [])
                    if getattr(r, "status", "") == "executed" and getattr(getattr(r, "command", None), "is_write", False))
            reply += f"（实际执行了 {n} 步操作）" if n else "（没有执行操作）"
        user_text = self._own(user_text)
        self._dialogue = (self._dialogue + [(self.clock(), user_text, reply)])[-DIALOGUE_TURNS * 2:]
        if reply and self.memory is not None:
            self._acted, self._last_turn = (self._acted + [(user_text, reply, self._was_typed)])[-20:], self.clock()
        said = re.sub(r"（[^（）]*操作）$", "", reply or "")
        self._asked = (self.clock(), said, user_text, self._eyes() if re.search(r"关|退|发出去吗", said) else None) if re.search(r"[？?]\s*$", said) else None

    # ------------------------------------------------ 名字：听错了怎么学
    def answers_to(self, text: str) -> str:
        """打字说的“小鱼，打开微信”：去掉开头叫它的那一声。刚在那边改了名字，这一句就用上。"""
        callname.sync()
        return text if self.notes.on else callname.drop(text)      # 记着东西的时候要留着：靠它分清是吩咐还是内容

    def _known(self) -> str:
        """给模型看的：用户告诉过的事，加上他常说的名字。"""
        me, facts = (self.memory.lines(kind=k) if self.memory is not None else "" for k in ("me", "fact"))
        usual = self.habits.brief() if self._counts() else ""
        own = f"- {callname.note()}" if callname.current() else ""
        return "\n".join(x for x in (own, me, usual, heard.note(getattr(self, "words", None) or {}), facts) if x)

    # ------------------------------------------------ 他常做的事
    def _counts(self) -> bool:
        """设置里关了“边用边记”：不数，也不用。"""
        if getattr(self, "habits", None) is None or not self.config.desktop_enabled:
            return False
        from desktop.prefs import read_desktop_prefs
        return read_desktop_prefs().get("learn_me") is not False

    def _usual(self, said: str, text: str, say_fn, record_fn, t0: float):
        """“老样子”“打开平时那个”“老样子搜猫”“给他发消息”：按他常做的补全。返回要办的话；问了、答了就返回结果。平常的话原样返回。"""
        if self.habits is None or not self.config.desktop_enabled or self.notes.on or self._lesson is not None or self._name_asked is not None and self.typed:
            return text
        say = lambda line: self._answered(said, line, say_fn, record_fn, t0)      # noqa: E731
        by, self._by_habit = self._by_habit, None
        by = by if by is not None and t0 - by["at"] < RETRY_WINDOW_S else None
        if by is not None and by["asked"]:
            if text in by["asked"]:      # 问了他，他挑了这个：下回同一个时段就不用再问
                self._counted.append(("right", by["asked"][text], by["part"], self.habits.wiped))
                return text
            if text != said and self._counts():      # 都不是，他另外说了一个：等它办成了再记
                self._teaching = (t0, by["kind"], by["part"])
        elif by is not None and _took_back(said):
            if self._counts():
                self._counted.append(("wrong", by["id"], by["part"], self.habits.wiped))
                self._teaching = (t0, by["kind"], by["part"])
            if manners.is_no(said):
                if by["kind"] == "full":
                    return say("好，记住了，下回不自己全屏。")
                self._open = (t0, by["task"], habits.SLOT)
                self._attempts = []
                return say("好，记住了，不是它。那你要的是哪个？说名字就行。")
        if habits.wants_wipe(text):
            if self.unsure:
                self._pick = (t0, "", "", [_bare_end(text)])
                return say("要把我记的你常做的那些都清掉吗？")
            try:
                n = self.habits.wipe()
            except OSError:
                return say("习惯文件这会儿动不了，没清成，过一会儿再说一遍。")
            self._deed, self._counted, self._teaching = None, [], None
            more = self.memory is not None and bool(self.memory.lines(False, "me"))
            return say(("你常做的那些都清掉了。" if n else "你常做的事，我这儿本来就没记。") + ("性格和说话习惯那几条还在，要清就说清空记忆。" if more else ""))
        if one := habits.wants_drop(text):
            try:
                gone = self.habits.forget(one)
            except OSError:
                return say("习惯文件这会儿动不了，没忘成，过一会儿再说一遍。")
            if gone:
                self._deed = None
                return say(f"好，{'、'.join(gone[:3])}这条忘掉了。")
            if one.startswith("打开"):      # 不说清楚，后面会当成让我去打开它
                return say(f"我没记着「{one}」这条，别的都没动。")
        ask = habits.wants(text)
        if ask is None:
            return text
        if any(x is not None and t0 - x[0] < 20 for x in (self._sure, self._sure_pc)):      # 正等他点头：关机、清空这类，“老样子”不算答应
            if not ask.plainly:
                return text
            self._before = [w for w in self._before if w[1] not in ("_sure", "_sure_pc")]      # 等于把那句又问了一遍：还等着
            return say("这一步得你亲口说，要还是不要？")
        acting = self._desktop_runner or self._runner
        waits = getattr(acting, "awaiting", None)
        if self._ask is not None or callable(waits) and waits(text) is True:
            return text
        asked = self._asked if self._asked is not None and t0 - self._asked[0] <= ASKED_TTL_S else None
        if asked is not None and not ask.kind:
            if not re.search(r"打开.{0,6}哪|哪.{0,6}打开", asked[1]):
                return text      # “最近怎么样？”“要关掉它吗？”“老样子”：是在答话，不是吩咐，更不算答应
            ask = habits.Ask("open", "打开" + habits.SLOT, ask.rest, ask.plainly)
        lately = self._dialogue[-1][0] if self._dialogue else -1e9
        if not ask.plainly and (t0 - lately < 120 or self._sent is not None and t0 - self._sent[0] < 600):
            return text      # 刚说过别的：“那个”“他”指的是刚才的
        if not self._counts():
            return say("设置里的“边用边记”关着，我没记你平时怎么做。直接说要做什么就行。") if ask.plainly else text
        fg = getattr(acting, "_foreground_fast", lambda: None)()
        self.front = fg[1] if isinstance(fg, tuple) else self.front
        if ask.kind == "msg" and not ask.plainly and attention.is_chat(self.front):
            return text      # 眼前就是聊天窗口：“他”是这个人
        self._keep_habits()      # 刚纠正过的先写下来，这句就要用
        rows, clear = self.habits.usual((ask.kind,) if ask.kind else ("open", "msg"), self.front)
        part = habits.part_of_day(self.habits.clock())
        if not rows:
            if not ask.plainly:
                return text
            if self.unsure and t0 - lately > 60:
                return dict(_HUSH)
            return ask.rest or say("我还没摸清你平时怎么弄。这回直接说要做什么，做过几次我就记住了。")
        whole = lambda r: ask.task.replace(habits.SLOT, r["name"]) if ask.task else f"打开{r['name']}" if r["kind"] == "open" else f"给{r['name']}发消息"      # noqa: E731
        top = rows[0]
        # 收信人是猜的，一定先问；没把握是不是对我说的，也先问，绝不自己动手
        if clear and top["kind"] != "msg" and not (self.unsure and t0 - lately > 60):
            self._by_habit = {"at": t0, "id": top["id"], "part": part, "kind": top["kind"], "asked": {}, "task": ask.task or "打开" + habits.SLOT, "name": top["name"]}
            self.on_plan(f"照你平时的习惯：{whole(top)}", "")
            return whole(top)
        rows = rows[:1] if clear else rows[:3]
        tasks = {whole(r): r["id"] for r in rows}
        self._by_habit = {"at": t0, "id": 0, "part": part, "kind": ask.kind or "open", "asked": tasks, "task": ask.task}
        names = [r["name"] for r in rows] if ask.task and ask.kind != "full" else list(tasks)
        self._pick = (t0, ask.task, habits.SLOT, names) if ask.task and ask.kind != "full" else (t0, "", "", names)
        return say(f"是发给「{names[0]}」吗？" if ask.kind == "msg" and len(names) == 1 else manners.which(names))

    def _aloud(self, by: dict, say_fn, record_fn):
        """照习惯办的，开口第一句说明白是照哪条，他才好马上纠正。"""
        def lead(text: str) -> str:
            head = {"search": f"照老样子在{by['name']}搜", "full": "照老样子放全屏"}.get(by["kind"], "照老样子" if by["name"] in text else f"照老样子打开{by['name']}")
            return f"{head}，{text}"

        told = {"say": False, "record": False}

        def once(which: str, text: str) -> str:
            if told[which] or not text.strip():
                return text
            told[which] = True
            return lead(text)

        return (lambda text, wait=False, record=False: say_fn(once("say", text), wait, record)), \
            (None if record_fn is None else lambda text: record_fn(once("record", text))), lambda: told["say"]

    def _count_last(self, said: str) -> None:
        """他又开口了：上一件没说不对，就算数；说了不对、又说了一遍同样的，不算。"""
        last, self._deed = self._deed, None
        if last is None or self.clock() - last[0] < RETRY_WINDOW_S and (_took_back(said) or _same_ask(said, last[1])):
            return
        self._counted.append(("saw", last[2], last[4], last[3]))

    def _note_deed(self, text: str, res: dict) -> None:
        """这件真办成了：先放着，等他下一句。没做成、被打断、没把握是对我说的、长活和考试，都不算。"""
        rep = self._last_report if self._last_report is not None else self._instant_report
        if not self._counts() or rep is None or self.unsure or res.get("noted") or res.get("talk") or getattr(rep, "ok", False) is not True \
                or getattr(rep, "stopped", False) or getattr(rep, "errors", None) or len(text) > 40 or "\n" in text or longjob.lasts(text) \
                or manners.judge(str(res.get("reply") or getattr(rep, "done", "") or ""), True) != manners.DONE:
            return
        extra, timing = (x if isinstance(x, dict) else {} for x in (getattr(rep, "extra", None), getattr(rep, "timing", None)))
        msg = extra.get("message") if isinstance(extra.get("message"), dict) else {}
        steps = [(r.command.verb, r.command.text or "", r.command.label or "", getattr(r, "detail", "")) for r in getattr(rep, "results", None) or [] if getattr(r, "status", "") == "executed"]
        got = habits.deeds(text, steps, str(timing.get("instant") or ""), msg.get("who") or "" if msg.get("ok") and not msg.get("draft") else "")
        if not got:
            return
        teach, self._teaching = self._teaching, None
        part = teach[2] if teach is not None and self.clock() - teach[0] < FIX_TTL_S and any(d.kind == teach[1] for d in got) else ""
        at = self.habits.clock()
        self._deed = (self.clock(), text, [(d, at, self.front) for d in got], self.habits.wiped, part)

    def _keep_habits(self) -> None:
        """攒着的写进文件。设置页刚清空过、刚关掉开关的，不再写。"""
        todo, self._counted = self._counted, []
        if not todo or not self._counts():
            return
        try:
            while todo:
                what, a, b, before = todo[0]
                if before == self.habits.sync().wiped:
                    self.habits.saw(a, b) if what == "saw" else self.habits.judged(a, b, what == "right")
                todo.pop(0)
        finally:
            self._counted = (todo + self._counted)[-50:]      # 这会儿写不进去的留着，下一圈再写

    def settle_habits(self, after_s: float = 25.0) -> None:
        """做完一阵子他都没说不对：算数，写下来。在后台闲着时做，不占他说话的工夫。"""
        if self.habits is None or self.busy:
            return
        if self._deed is not None and self.clock() - self._deed[0] >= after_s:
            self._count_last("")
        self._keep_habits()

    def _learn_name(self, **v) -> bool:
        """交给语音服务存（它那边听写时要用）；真有变化返回 True。不带参数就是取一份现有的。"""
        try:
            got = self.control_fn("learn", v) if self.control_fn is not None else None
        except Exception as e:  # noqa: BLE001 —— 没记成不影响这句话照做
            print(f"名字没记成：{type(e).__name__}", flush=True)
            return False
        if not isinstance(got, dict) or not isinstance(got.get("words"), dict):
            return False
        self.words = got["words"]
        from desktop import phonetic
        heard.learn_accent(self.words, phonetic.table())
        return bool(got.get("changed"))

    def _taught(self, text: str, say_fn, now: float) -> str:
        """这句话是不是在教我一个名字。返回接下来要办的那句话；教完就没别的事时返回空串。"""
        typed, self.typed = self.typed, False
        asked, maybe = self._name_asked, self._maybe
        from desktop import phonetic
        if not self.notes.on and self._word_taught(text, typed, say_fn, now):
            return ""
        m = _DROP_NAME.fullmatch(text.strip())
        if m and self.words and any(heard.plain(m[1]) in (heard.plain(k), heard.plain(v)) for k, v in self.words.items()):
            self._learn_name(forget=m[1])
            say_fn(f"「{m[1]}」我忘掉了。", False, True)
            return ""
        if maybe is not None:      # 上次按读音对上的：他没说不对，也没重说一遍，就是对的
            self._maybe = None
            if not (_COMPLAIN.search(text) or _WRONG_NOW.search(text) or _HALT.fullmatch(text.strip()) or self._attempts and _same_ask(text, self._attempts[-1]["user"])):
                self._learn_name(heard=maybe[1], word=maybe[2])
        if not typed:
            return text
        self._name_asked = None
        name = text.strip().strip("「」“”\"。.")
        if asked is not None and now - asked["at"] <= NAME_TTL_S and heard.is_name(name):
            again = re.sub(re.escape(asked["heard"]) + r"(?:的(?=[\W_]*$))?", lambda _: name, asked["user"])      # “打开可二的。”那个“的”是顺口带的，不是名字
            self._exact = name
            kept = self._learn_name(heard=asked["heard"], word=name)
            say_fn(f"「{name}」，{'记住了' if kept else '知道了'}，我再找找。", False, True)
            self._attempts = []      # 名字换对了，是新的一回，不算重复上次
            return again
        for a in reversed([asked] if asked is not None and now - asked["at"] <= NAME_TTL_S else [x for x in self._attempts if not x.get("typed") and now - x["at"] <= NAME_TTL_S]):
            wrong, right = heard.align(a["user"], text, phonetic.table())
            if right:
                if self._learn_name(heard=wrong, word=right):
                    self.on_step(f"记住了：{right}")
                self._attempts = []
                break
        else:
            self._typed_special(text)
        return text

    def _typed_special(self, text: str) -> None:
        """他打字要搜、要打开的是拼音写的名字或一个网址（xiranya、xiranya.cn）：词典里不会有，打过一次就记住，下回说出来认得。"""
        from desktop import apps, phonetic
        name = heard.name_in(text)
        if not name or not re.fullmatch(r"[A-Za-z0-9.-]{4,24}", name) or not (heard.sounded(name, phonetic.table()) or apps.is_domain(name)) \
                or mem.SECRET.search(name) or any(heard.plain(name) == heard.plain(v) for v in self.words.values()):
            return
        from desktop.prefs import read_desktop_prefs
        if read_desktop_prefs().get("learn_me") is not False:
            self._learn_name(heard="", word=name)

    def _word_taught(self, text: str, typed: bool, say_fn, now: float) -> bool:
        """“记住，图鸭是图画的图、鸭子的鸭”“教你一个词”“忘掉图鸭”，还有问了以后的回答。每个字都有凭据才直接记；不然把最像的写法放进打字框，请他看一眼。"""
        import spell_word
        table = heard.pinyin()
        asked, self._lesson = self._lesson, None
        if asked is not None and now - asked[0] > NAME_TTL_S:
            asked = None
        got = spell_word.teach(text, table, typed)
        if got is None and asked is not None:
            old, s = asked[1], re.sub(r"[\s。.!！~～]+$", "", text.strip())
            if re.fullmatch(r"(?:不用|算了|不记|取消|没事|别记)(?:记|了|吧|，|,)*", s):
                say_fn("好，不记了。", False, True)
                return True
            if old.word and re.fullmatch(r"(?:对|是|没错|就是|嗯|可以|写?得?对)(?:的|了|对|啊|呀|这个|它|，|,)*", s):
                got = dataclasses.replace(old, sure=True)
            else:
                got = spell_word.answer(old, text, table, typed)
            if got is None and typed and spell_word.fits(old, s):      # 打在框里的，就是准的
                got = spell_word.Lesson(old.heard, [s], s, sure=True)
        if got is None:
            gone = spell_word.forgets(text, self.words, table, self._last_word)
            if gone:
                self._learn_name(forget=gone)
                say_fn(f"「{gone}」我忘掉了。", False, True)
            elif not typed:
                self._lesson = asked      # 说的是别的事：框还开着，等他打
            return bool(gone)
        if mem.SECRET.search(text):
            say_fn("像是密码、证件这类，我不存。", False, True)
            return True
        if not (got.word and got.sure):
            self._lesson = (now, got)
            try:
                self.control_fn("ask_name", {"heard": got.heard, "draft": got.draft})
            except Exception:  # noqa: BLE001 —— 打字框没弹出来，他自己也能点开
                pass
            say_fn(got.ask, False, True)
            return True
        new = self._learn_name(heard=got.heard, word=got.word)
        kept = got.word in self.words.values()
        self._last_word = got.word if kept else self._last_word
        say_fn((f"{got.word}，{got.how}，记住了。" if got.how else f"「{got.word}」记住了。") + "说错了就讲“忘掉刚才那个词”。" if new
               else f"「{got.word}」早就记着了。" if kept else f"「{got.word}」没记成。", False, True)
        return True

    def _same_sound(self, text: str) -> Tuple[str, str, str]:
        """叫它去搜一个名字：眼前单独写着、或者词本里记着一个读音一模一样的，搜那个；没有、不止一个，照他说的搜。返回同 _sounds_like。"""
        from desktop import phonetic
        q = "" if self._was_typed else everyday.looked_for(text)
        if not q or not phonetic.table():
            return text, "", ""
        there = {x for n in (*self.on_screen, *self.words.values()) for x in (n, *re.split(r"[^\w\u4e00-\u9fff]+", n)) if 2 <= len(x) <= 12 and re.search(r"[\u4e00-\u9fff]", x)}
        for said in dict.fromkeys((q, *re.split(r"的|是谁|是什么|是哪|在哪|怎么|多少|几点|地址|电话|\s", q))):
            if len(said) < 2 or not re.search(r"[\u4e00-\u9fff]{2}", said) or any(said in x for x in there):
                continue
            hits = [x for x in there if len(x) == len(said) and phonetic.syllables(x) == phonetic.syllables(said)]
            if len(hits) == 1:
                return hits[0].join(text.rsplit(said, 1)), said, hits[0]
        return text, "", ""

    def _sounds_like(self, text: str) -> Tuple[str, str, str]:
        """他说的名字眼前没有，但有且只有一个读音对得上的：换成那个。返回 (换好的话, 听成的, 正确的)。"""
        said = heard.name_in(text)
        if len(heard.plain(said)) < 3 or not self.on_screen or any(heard.plain(said) in heard.plain(n) for n in self.on_screen):
            return text, "", ""
        from desktop import phonetic
        hits = {heard.plain(x): x for x in (heard.pair(said, n, phonetic.table()) for n in self.on_screen) if x}
        if 2 <= len(hits) <= 3 and not self._was_typed:
            self._pick = (self.clock(), text, said, list(hits.values()))
        if len(hits) != 1:
            return text, "", ""
        right = next(iter(hits.values()))
        return text.replace(said, right), said, right

    def _noticed(self, text: str, report, retry: bool, swapped: Sequence[str] = ()) -> None:
        """他说的名字字不对、读音对，这回照着屏幕上的找到了：先记在心里，他没说不对再存。"""
        self._maybe = None
        if any(swapped) and getattr(report, "ok", False) is True and any(getattr(r, "status", "") == "executed" for r in getattr(report, "results", None) or []):
            self._maybe = (self.clock(), *swapped)
            return
        said = heard.name_in(text)
        if not said or retry or report is None or getattr(report, "ok", False) is not True or getattr(report, "stopped", False):
            return
        from desktop import phonetic
        if (name := self._read_there(said, report)):
            self._maybe = (self.clock(), "", name)
            return
        for r in reversed(getattr(report, "results", None) or []):
            cmd = getattr(r, "command", None)
            if getattr(r, "status", "") != "executed" or getattr(cmd, "verb", "") not in ("go", "click", "double", "open"):
                continue
            names = [str(getattr(cmd, "label", "") or ""), *re.findall(r'"([^"]+)"', str(getattr(cmd, "told", "") or "") + str(cmd.to_dsl()))]
            right = next((x for x in (heard.pair(said, n, phonetic.table()) for n in names if n and "://" not in n) if x), "")
            if right and len(heard.plain(said)) >= 3:
                self._maybe = (self.clock(), said, right)
            return

    def _read_there(self, said: str, report) -> str:
        """他说的名字，屏幕上一字不差、单独写着（“苍山老猫 · 3天前”）：没听错，值得记住。普通词、标题里的半截不算。"""
        if len(re.findall(r"[\u4e00-\u9fff]", said)) < 3 or len(heard.plain(said)) > 12 or heard.common_word(said) or mem.SECRET.search(said) \
                or any(heard.plain(said) == heard.plain(v) for v in self.words.values()):
            return ""
        alone = re.compile(rf"(?:^|[\s·|｜《「“\[【(（:：,，/@-]){re.escape(said)}(?=$|[\s·|｜》」”\]】)）:：,，/-])")
        labels = [str(getattr(getattr(r, "command", None), "label", "") or "") for r in getattr(report, "results", None) or []]
        if not any(alone.search(x) for x in labels):
            return ""
        from desktop.prefs import read_desktop_prefs
        return said if read_desktop_prefs().get("learn_me") is not False else ""

    def settle_names(self, after_s: float = 25.0) -> None:
        """做完一阵子他都没说不对：记下来。"""
        maybe = self._maybe
        if maybe is not None and not self.busy and self.clock() - maybe[0] >= after_s:
            self._maybe = None
            self._learn_name(heard=maybe[1], word=maybe[2])

    def _ask_name(self, text: str, reply: str, report, retry: bool) -> str:
        """名字怎么都没对上：请他打字写一遍，悬浮窗把打字框打开。不用问就返回空串。"""
        who = heard.name_in(text)
        if not who or self.control_fn is None or heard.plain(who) in self._names_asked or getattr(report, "stopped", False):
            return ""
        if any(heard.plain(who) == heard.plain(v) for v in self.words.values()):
            return ""      # 这个名字早就知道怎么写：不是听错，是真没有
        if any(heard.plain(who) in heard.plain(n) for n in self.on_screen):
            return ""      # 屏幕上就写着它：名字没错，是别的没办成
        lost = _NAME_LOST.search(reply or "") is not None or re.search(r"没有[^，,。]{0,4}" + re.escape(who), reply or "") is not None
        ask = re.search(r"[^，,。！!]*[？?]\s*$", reply or "")
        rest = (reply or "").replace(who, " ")
        # 他问的是“要我去搜一下吗”，或者提的那个读音真的像（李林 / 李琳）：让用户先回这句。拿个不相干的来问（“是 GitHub 吗”），不如请他写
        from desktop import phonetic
        offers = ask is not None and (re.search(r"搜|找|官网|下载|打开", ask[0]) is not None or heard.pair(who, rest, phonetic.table()) != "")
        third = retry and len(self._attempts) >= 2
        close = manners.near(who, self.on_screen, phonetic.table()) if not retry and (lost or _NOT_CAUGHT.search(reply or "")) and not offers else []
        if close:      # 没有一模一样的，但眼前有像的：摆出来让他挑，不用他把整句再说一遍
            self._pick = (self.clock(), text, who, close)
            return f"没看到「{who}」。{manners.which(close)}"
        if not (_NOT_CAUGHT.search(reply or "") or lost and (retry or not offers) or third and not _GOT_IT.search(reply or "")):
            return ""
        self._names_asked = (self._names_asked + [heard.plain(who)])[-20:]
        self._name_asked = {"at": self.clock(), "user": text, "heard": who}
        try:
            self.control_fn("ask_name", who)
        except Exception:  # noqa: BLE001 —— 打字框没弹出来，他自己也能点开
            pass
        return f"「{who}」这个名字我没听准。你打字告诉我怎么写，我就记住，下次不用再打。"

    def _retry_note(self, text: str, now: float) -> str:
        """用户在重复上一句，或说“没打开 / 不是这个”：写明之前怎么做的，让规划器先想清楚错在哪再动。不是则返回空串。"""
        last = self._attempts[-1] if self._attempts else None
        if last is None or now - last["at"] > RETRY_WINDOW_S or not self.config.desktop_enabled:
            return ""
        s = text.strip()
        hint = now - last["at"] < 60 and re.search(r"没反应|没成|没弄成|没选成|得你来", last["reply"] or "") and _HINT.search(s)      # 刚说没弄成，他告诉你该怎么弄
        name = re.sub(r"[\s。.!！?？~～]+$|(?:一下|吧|啊|呀)$", "", re.sub(r"^(?:请|麻烦|帮我|给我|你|再)*打开(?:一下)?", "", s)) if "打开" in s else ""
        if name and len(name) <= 14 and self._known_app(name):
            return ""       # “打开豆包”又说了一遍：名字没听错，是没看见它。直接再拿到最前面，不去想半天
        again = not _AGAIN_OK.search(s) and not _CAN_REPEAT.fullmatch(re.sub(r"[\s。.!！]+$", "", s)) and any(_same_ask(s, a["user"]) for a in self._attempts)
        if not again and not hint and not self._fixing and not _COMPLAIN.search(s):
            return ""
        tried = "\n".join(
            f"- {max(1, round(now - a['at']))} 秒前用户说「{a['user'][:60]}」；你做了：{a['steps'] or '什么都没做'}；你回答「{a['reply'] or '（没回应）'}」"
            for a in self._attempts[-3:])
        n = len(self._attempts)
        return (f"注意：用户{'又说了一遍' if again else '在告诉你该怎么弄' if hint else '在说上次没做对'}，说明他看到的结果不是他要的（也可能还要再做一次，看截图判断）。之前是这样做的：\n{tried}\n"
                "第一行先输出 think \"错在哪；这次换什么办法\"（不超过 20 个字），然后按新的判断去做：\n"
                "- 不要再做一遍上次那几步，也不要用“已经开着了”“打开了”应付；\n"
                "- 上次可能认错了目标（英文名常被听成中文、说的是另一个窗口或标签页），重新对照窗口清单、标签页清单和截图；\n"
                "- 图标点了没反应、面板没出来：可能要鼠标停在上面才显示，用 move X Y 停上去看；\n"
                "- 实在分不清就问一句具体的，把候选说出来。"
                + (f"\n已经连续 {n} 次没让用户满意，必须走完全不同的路。" if n >= 2 else ""))

    def _log_attempt(self, text: str, reply: str, report, retry: bool) -> None:
        if quota.now_out() is None:
            self._starved = None      # 额度回来了，他也说起别的了：以后的“再试试”不是说撂下的那件
        steps, acts = [], []
        for r in (getattr(report, "results", None) or []) if report is not None else []:
            cmd = getattr(r, "command", None)
            if getattr(cmd, "is_write", False):
                if getattr(r, "status", "") == "executed":
                    acts.append((getattr(cmd, "verb", ""), str(getattr(cmd, "label", "") or getattr(cmd, "text", "") or "+".join(getattr(cmd, "keys", None) or ()))))
                steps.append(f"{getattr(cmd, 'told', '') or cmd.to_dsl()}{'' if getattr(r, 'status', '') == 'executed' else '（没成功）'}")
        a = {"at": self.clock(), "user": self._own(text), "reply": reply, "steps": "，".join(steps)[:200], "acts": acts, "typed": text == self._typed_now}
        self._attempts = (self._attempts + [a])[-4:] if retry else [a]

    # ------------------------------------------------ 纠错、候选、停手、收尾
    def _again_with(self, task: str) -> str:
        self._attempts, self._ask, self._asked = [], None, None      # 是新的一回，不算重复上次
        self.typed = False
        return task

    @staticmethod
    def _names_one(options: Sequence[str], text: str) -> bool:
        """答的像是候选里的某个名字，只是字对不上。"""
        s = re.sub(r"^(?:是|就是|要|选|发给|给)(?=.{2})|(?:吧|啊|呀|的|那个|[。.!！\s])+$", "", text.strip())
        return any(heard.pair(s, o, heard.pinyin()) or heard.pair(o, s, heard.pinyin()) for o in options)

    def _which(self, text: str) -> Optional[Tuple[str, List[str]]]:
        """这句里有没有名字是改过字的，不是听到什么写什么：(改成的名字, 都可能是谁)。眼前没有第二个像的，就把原来写的也摆上：他要的可能根本不在眼前。
        教过它就是这个、眼前又没有第二个像的，不算。"""
        msg = chatting.parse(text) if self.swaps else None
        for was, name, others in self.swaps:
            if others is None:      # 改的是个平常词：正好在收信人的名字里才要紧
                if msg is None or not msg.who or name not in msg.who:
                    continue
                was = msg.who.replace(name, was, 1) if len(was) == len(name) else ""
                name, others = msg.who, [was] if was else []
            at = text.lower().find(name.lower())
            if at < 0 or not others and heard.plain(self.words.get(was, "")) == heard.plain(name):
                continue
            name = text[at:at + len(name)]
            return name, list(dict.fromkeys([name, *(others or [was] * (len(was) == len(name)))]))[:3]
        return None

    @staticmethod
    def _which_line(options: Sequence[str]) -> str:
        return f"名字没听准，{'说第几个就行：' if len(options) > 1 else ''}{manners.which(options)}"

    def _ask_typed(self, task: str, wrong: str, line: str, say: Callable[[str], dict]) -> dict:
        self._name_asked = {"at": self.clock(), "user": task, "heard": wrong}
        if self.control_fn is not None:
            with contextlib.suppress(Exception):
                self.control_fn("ask_name", wrong)
        return say(line)

    def _meant(self, text: str, say_fn, record_fn, t0: float):
        """他这句是不是在挑候选、改刚才那句里的一个词、叫我再试：是就换成一整句要求。返回要办的话；已经答完了返回结果。"""
        from desktop import phonetic
        s, now = text.strip(), t0
        say = lambda line: self._answered(text, line, say_fn, record_fn, t0)
        live = lambda x, ttl=60.0: x is not None and now - x[0] <= ttl
        if self._drafting(text):
            return text      # “把楼下改成楼上”“算了”说的是框里还没发的那条，不是把整句要求换个词重做
        if quota.AGAIN.fullmatch(s) and (quota.now_out() is not None or live(self._starved, STARVED_S)):
            return self._try_again(say, _speaks_english(s))
        pick, self._pick, self._certain = self._pick, None, ""
        opened, self._open = self._open, None
        gave, self._gave_up = self._gave_up, None
        if live(pick):
            _, task, wrong, options = pick
            if re.fullmatch(r"(?:不用|算了|不发|先不|不要|取消|没事)(?:发|了|吧|找|弄|，|,)*[。.!！\s]*", s) or not wrong and manners.is_no(s):
                return say("好，不弄了。")
            got = manners.pick(options, s, phonetic.table())
            if got is None and len(options) == 1 and careful.acts(s) and careful.yes(s, self._question()):      # “还要再发给小雨吗？”“发吧”
                got = options[0]
            twins = wrong in options      # 问的是“发给张谦还是张倩”：两个听着一样，这句答话自己也可能听错
            if twins and len(options) > 1 and (any(got == n for _, n, _ in self.swaps) if got else got is None and (_YES_DO.match(s) or self._names_one(options, s))):
                self._pick = (now, task, wrong, options)
                return say("这两个听着太像了。说第一个，还是第二个？")
            if got and twins:
                self._certain, self.swaps = got, ()
                acting = self._desktop_runner or self._runner
                if isinstance(getattr(acting, "_msg_ask", None), tuple):      # 发消息那边也在等这个名字：从现在算起
                    acting._msg_ask = (time.monotonic(), *acting._msg_ask[1:])
            if got:
                if wrong and not twins and wrong != habits.SLOT and heard.pair(wrong, got, phonetic.table()):
                    self._learn_name(heard=wrong, word=got)
                return self._again_with(task.replace(wrong, got, 1) if wrong else got)
            if got == "":
                self._open = (now, task, wrong) if wrong or self._by_habit is None else (now, "打开" + habits.SLOT, habits.SLOT)
                return say("好，都不是。那它叫什么？说名字就行。")
        if live(opened) and heard.is_name(re.sub(r"^(?:是|叫|就是)(?=.{2})", "", s.rstrip("。.!！ "))) and converse.route(s) != "talk":
            name = re.sub(r"^(?:是|叫|就是)(?=.{2})", "", s.rstrip("。.!！ "))
            return self._again_with(opened[1].replace(opened[2], name, 1) if opened[2] else name)
        if live(gave, 180.0) and _TRY_AGAIN.fullmatch(s):
            return self._again_with(gave[1])
        waits = getattr(self._desktop_runner or self._runner, "awaiting", None)
        busy_asking = self._ask is not None or self._sure is not None or self._sure_pc is not None or callable(waits) and waits(text) is True
        if self._asked is not None and now - self._asked[0] <= ASKED_TTL_S and (m := _ONE_MORE.search(self._asked[1])) and _LEAVE_IT.fullmatch(s):
            self._asked = None
            return say("好，留着。" if m[1] else "好，没发，字还在框里。")
        if self._asked is not None and not busy_asking and now - self._asked[0] <= ASKED_TTL_S and manners.is_no(s) and _ASKED_DO.search(self._asked[1]):
            before = self._asked[2]
            self._asked, self._open = None, (now, before, heard.name_in(before))
            return say("好，没动。你要的是哪个？说名字就行。")
        fixed = manners.fix(self._task[1], s, phonetic.table()) if live(self._task, FIX_TTL_S) and self.config.desktop_enabled else None
        if fixed is None:
            return text
        if not fixed.task:
            return self._ask_typed(self._task[1], fixed.wrong, "这两个听着一样。你打字写一下是哪个，别的都不变。", say)
        if _DICTATE.search(self._task[1]) and not chatting.parse(self._task[1]):
            return self._again_with(f"把刚写的「{fixed.wrong}」改成「{fixed.right}」，别的字不动")
        if self.reminders is not None and getattr(self.reminders, "take_back", None) is not None:
            from reminders import parse as is_reminder
            if is_reminder(self._task[1], time.time()) is not None:
                self.reminders.take_back()
        self.on_plan(f"只改这一处：{fixed.right}", "")
        sent = self._sent if live(self._sent, FIX_TTL_S) else None
        if sent is not None and chatting.parse(fixed.task) is not None and chatting.parse(self._task[1]) is not None:
            for r in (self._desktop_runner, self._runner):      # 换了个人（或者换了内容），不是同一条又发一遍
                if r is not None and getattr(r, "_msg_last", None) is not None:
                    r._msg_last = None
            if sent[2]:
                self._pick = (now, fixed.task, "", [fixed.task])
                return say(f"刚才那条已经发给{sent[1] or fixed.wrong}了，我撤不回来。还要再发给{fixed.right}吗？")
            self._note_later = f"{sent[1] or fixed.wrong}那边打好的字还在，没发出去"
        return self._again_with(fixed.task)

    def _stop_trying(self, text: str, say_fn, record_fn, t0: float) -> dict:
        """同一件事试了几次都没成：停手，说清卡在哪、他能怎么接手。"""
        first, last = self._attempts[0]["user"], self._attempts[-1]
        said = re.sub(r"[。.!！\s]+$", "", str(last.get("reply") or ""))
        did = _steps_said(last.get("acts") or [])
        where = said if said and _FAILED.search(said) and len(said) <= 24 else f"{did}之后没变成你要的样子" if did else "一直没找到你说的那个"
        n = len(self._attempts)
        self._attempts, self._gave_up = [], (t0, first)
        self._yours = True
        return self._answered(text, f"试了{'两三四五'[min(n, 5) - 2]}次都没成，我先停手。卡在：{where}。你点一下，或者打字写清楚。", say_fn, record_fn, t0)

    def _choices(self, reply: str) -> List[dict]:
        """我问了一句，他点一下就能答的那几个。"""
        both = lambda items: [{"label": str(x)[:16], "say": str(x)} for x in items]
        yes_no = [{"label": "是", "say": "是的"}, {"label": "不是", "say": "不是"}]
        if self._pick is not None:
            if len(self._pick[3]) == 1:
                return yes_no
            return both(self._pick[3]) + [{"label": "都不是", "say": "都不是"}]
        if self._ask is not None and len(self._ask.options) > 1:
            return both("第一个 第二个 第三个".split()[:len(self._ask.options)])
        waiting = getattr(self._desktop_runner or self._runner, "_msg_ask", None)
        if isinstance(waiting, tuple) and len(waiting) == 3 and len(waiting[2]) > 1:
            return both(waiting[2][:3]) + [{"label": "都不是", "say": "不是"}]
        named = re.findall(r"「([^」]{1,20})」", reply)
        if len(named) > 1 and re.search(r"还是|哪", reply):
            return both(dict.fromkeys(named[-3:]))
        if self._sure_pc is not None or self._sure is not None:
            return [{"label": "是，做吧", "say": "是的"}, {"label": "先不要", "say": "不用了"}]
        return yes_no if re.search(r"(?:吗|吧|对不对|是不是[^？?]*|要不要[^？?]*|[^什怎多]么)[？?]\s*$", reply) else []

    def _settle(self, text: str, res: dict) -> None:
        """这句话办完了：算哪一种结果，告诉悬浮窗。"""
        rep = self._last_report if self._last_report is not None else self._instant_report
        did, reply = manners.did(rep), str(res.get("reply") or "")
        stopped = getattr(rep, "stopped", False) is True
        note, self._note_later = self._note_later, ""
        if stopped:
            acts = _steps_said([(r.command.verb, str(r.command.label or r.command.text or "+".join(r.command.keys or ()))) for r in did])
            note = f"已经{acts}，留着没动" if acts else "还没动手"
            self._kept = f"停了。{note}。" + ("要去掉就说撤销。" if did and did[-1].command.verb == "type" else "") if acts else ""
            if self._dropped[0] > self._began:
                return      # 是他又说了件新的，不是叫停
        msg = (getattr(rep, "extra", None) or {}).get("message") if isinstance(getattr(rep, "extra", None), dict) else None
        if isinstance(msg, dict):
            who = chatting.parse(text)
            self._sent = (self.clock(), who.who if who is not None else "", bool(msg.get("ok")) and not msg.get("draft"))
        yours, self._yours = self._yours, False
        kind = manners.YOURS if yours else manners.judge(reply, bool(did) or self._did_now, stopped)
        starved = self._starved is not None and self._starved[0] >= self._began and not stopped
        if starved:
            kind = manners.PART if did else manners.FAILED
        if res.get("noted") or not kind:
            return
        if kind != manners.STOPPED and len(text) >= 4 and not res.get("silent"):
            self._task = (self.clock(), text)
        choices = self._choices(reply) if kind == manners.ASK else \
            [{"label": "我来点", "do": "mine"}, {"label": "打字写", "do": "type"}, {"label": "再试一次", "say": "再试一次"}] if yours else \
            [{"label": "打字写", "do": "type"}, {"label": "再试一次", "say": text}] if kind == manners.FAILED else []
        if starved:
            choices = [{"label": "再试试", "say": "再试试"}]      # 原话再说一遍不会去问云端，这句才会
        self.on_outcome(kind, note, choices)

    def handle_turn(
        self,
        user_text: str,
        say_fn: Callable[[str, bool, bool], dict],
        record_fn: Optional[Callable[[str], None]] = None,
        is_interrupted: Optional[Callable[[], bool]] = None,
        on_clause: Optional[Callable[[str], None]] = None,
    ) -> dict:
        """听他一句话，办完。等着他答的问题只留最近问出去的那一个：这句之前就挂着的，办完一律作废（见 _waits）。"""
        if self._as_told:
            return self._handle(user_text, say_fn, record_fn, is_interrupted, on_clause)
        self._before, runner, aside, res = self._waits(), self._desktop_runner or self._runner, None, None
        if (whose := self._whose_yes(user_text)) == "aside":
            aside, runner._msg_draft = runner._msg_draft, None
        try:
            res = self._send_that(user_text, say_fn, record_fn, self.clock()) if whose == "send" else self._handle(user_text, say_fn, record_fn, is_interrupted, on_clause)
            return res
        finally:
            if aside is not None and runner._msg_draft is None:
                runner._msg_draft = aside
            if not (isinstance(res, dict) and res.get("silent") and not res.get("desktop") and not res.get("noted")):      # 旁边的杂音、没当成对它说的，不算他说了别的
                self._void(self._before)

    def _handle(self, user_text: str, say_fn, record_fn=None, is_interrupted=None, on_clause=None) -> dict:
        """办这一句，说清收在哪一步。"""
        t0 = self.clock()
        self._last_report = self._instant_report = None
        self._did_now = False
        if self._as_told:      # 还是刚才那一句，换成了明白话接着办：收场、记账都由外面那一层做一次
            return self._turn(user_text, say_fn, record_fn, is_interrupted, on_clause)
        self._began = t0
        self._count_last(user_text)
        self._chatting(False)
        user_text, filled = self._nodded(user_text, say_fn, record_fn, t0)
        self._guarded(user_text)
        filled = filled or self._fill_in(user_text, say_fn, record_fn, t0)      # 正填着表的时候，“重写”“X I N”都是在说那张表：得赶在别的猜法前面
        text = filled if filled is not None else self._meant(user_text, say_fn, record_fn, t0)
        by = None
        if filled is None and isinstance(text, str):
            text = self._usual(user_text, text, say_fn, record_fn, t0)
            by = self._by_habit if isinstance(text, str) and self._by_habit is not None and not self._by_habit["asked"] else None
        if isinstance(text, dict):
            res = text
        elif by is None:
            res = self._tried(text, say_fn, record_fn, is_interrupted, on_clause)
        else:
            say, record, told = self._aloud(by, say_fn, record_fn)
            res = self._tried(text, say, record, is_interrupted, on_clause)
            if not told() and not getattr(self._last_report, "stopped", False):      # 一声没吭就办完了：也得说是照习惯办的
                say_fn(f"照你平时的习惯，{text}。", False, False)
        try:
            self._settle(user_text if isinstance(text, dict) and filled is None else self._full or text, res)
            if not isinstance(text, dict):
                self._note_deed(text, res)
        except Exception as e:  # noqa: BLE001 —— 只是展示和记账，不能让办好的事变成“出错了”
            print(f"收尾没记上：{type(e).__name__}: {e}", flush=True)
        if self._sum[1] < t0:
            self._sum = ("", t0)      # 说到别的事了：后面的“再加三十”不是接着算
        said = re.sub(r"[。.！!，,\s]+$", "", self._full or "")
        rep = self._last_report or self._instant_report
        self._paused = self.clock() if getattr(rep, "ok", False) is True and re.fullmatch(r"(?:先|给我|帮我|把|视频|歌|音乐|一下)*(?:暂停|停)(?:一下|播放|视频|歌|音乐|吧|啊)*", said) else -1e9
        if _CAN_REPEAT.fullmatch(said) and getattr(rep, "ok", False) is True:
            self._repeat = (said, self.clock())
        else:
            self._repeat = (self._repeat[0], self.clock()) if self._repeat[0] and _ONCE_MORE.fullmatch(said) else ("", t0)
        if self._dial[1] < t0:
            from desktop import window_words
            w = window_words.parse(user_text)
            self._dial = ("窗口" if w and w[0] in ("bigger", "smaller", "maximize", "left", "right", "center") else "页面" if re.search(r"(?:网页|页面)(?:放大|缩小)", user_text) else "", self.clock())
        return res

    # ------------------------------------------------ 没把握的话，先问再动手
    def _guarded(self, text: str) -> None:
        """没把握是不是对我说的、话里也听不出是什么吩咐：办事的那个（runner.unsure）就只做看得见、退得回的，别的停下来问。"""
        runner = self._desktop_runner or self._runner
        if runner is None and self.unsure and self.config.desktop_enabled and self.desktop_executor is None:
            with contextlib.suppress(Exception):
                runner = self._get_desktop_runner()
        if runner is not None:
            runner.unsure = self.unsure and not self._an_order(text)

    def leaving(self, text: str) -> str:
        """叫它把自己关掉：go 就退；没把握是不是对它说的、哪儿不对劲，先问（ask）；问完说不用就留下（stay）；说的是别的事是空串。"""
        asked, self._leave = self.clock() - self._leave <= careful.WAIT_S, -1e9
        if asked and careful.yes(text, "要把我自己关掉吗，退出"):
            return "go"
        if asked and careful.no(text):
            return "stay"
        if asked:
            self._asked = (self.clock(), "", "", None)      # 刚问的是退不退：他这句“可以了”说的不是框里的草稿
        if not quits(text):
            return ""
        if not self.typed and (self.unsure or self.doubt):
            self._void(self._waits())
            self._leave = self.clock()
            return "ask"
        return "go"

    def _nodded(self, text: str, say_fn, record_fn, t0: float) -> Tuple[str, Optional[dict]]:
        """刚问了“要……吗？”，这句是不是答应：是就换回原来那句，这回直接办。返回 (该办的话, 已经答完了的结果)。"""
        twice, self._twice = self._twice, None
        if twice is not None and t0 - twice[0] <= careful.WAIT_S:
            _, before, swaps, asked, there = (*twice, "", None)[:5]
            if careful.yes(text, f"{asked or careful.ask(before)} {before}"):
                if why := self._moved(there, before):      # 问的是那个窗口，点头前换了：不关新的这个
                    return text, self._answered(text, why, say_fn, record_fn, t0)
                self.unsure, self.doubt, self.swaps = False, "", swaps      # 名字改过字的还得问是哪个：“对”答的只是要不要做
                return before, None
            if careful.no(text):
                return text, self._answered(text, "好，不动它。", say_fn, record_fn, t0)
        other = careful.bare(text) and not careful.fits(text, self._question()) and any(name in ("_sure", "_sure_pc", "_twice") or name == "_asked" and _ASKED_DO.search(one[1]) for _, name, one, *_ in self._before)      # 问的是关微信，他只说“清空”：不是答应，清的是哪儿也得问
        if (other or self.doubt and not self.typed) and (asks := careful.ask(text)) and not (self._which(text) and (guard.said(text) or chatting.parse(text))):      # 名字也没听准的，等下反正要问是哪个，不问两遍
            # 关、退、删、清空、发出去：声音不像他、电脑正响着、没听准、刚在聊天，先问一句短的
            self._twice = (t0, text, self.swaps, asks, self._there(text))
            return text, self._answered(text, asks, say_fn, record_fn, t0)
        return text, None

    def _there(self, text: str) -> Optional[tuple]:
        """他要关、要发的是眼前这个的，记下眼前是哪个；点了名的不用。"""
        msg = chatting.parse(text)
        if not (careful.in_front(text) or msg is not None and not msg.who and not msg.nth):
            return None
        return self._eyes(msg is not None or guard.said(text) and re.search(r"发|回|提交|send", text, re.I) is not None)

    def _held(self, text: str, report, say_fn, record_fn, t0: float) -> Optional[dict]:
        """没把握的一句，手停在打字、点击之前了：问一句是不是要它做这个。"""
        cmd = (getattr(report, "extra", None) or {}).get("asks") if isinstance(getattr(report, "extra", None), dict) else None
        if cmd is None:
            return None
        asks = f"刚才那句，是要我{_would(cmd)}吗？"
        self._twice = (self.clock(), text, self.swaps, asks, self._there(text))
        return self._answered(text, asks, say_fn, record_fn, t0)

    def _form_runner(self, text: str):
        """这句像在填眼前的表就给出办事的那个；不像回 None。只看字，不截屏，平常的话不到 0.1 毫秒。"""
        from desktop import formtalk
        acting = getattr(self, "_desktop_runner", None) or getattr(self, "_runner", None)
        if getattr(acting, "_form", None) is None and not formtalk.sounds(text):
            return None
        if not self.config.desktop_enabled or self.desktop_executor is not None or self._took == interject.STOP or self._ask is not None or self._sure is not None or self._sure_pc is not None \
                or self._pick is not None or self._lesson is not None or self._name_asked is not None and self.typed:
            return None      # 有别的话等着他答
        try:
            runner = self._get_desktop_runner()
            if getattr(type(runner), "form_talk", None) is None or (getattr(runner, "_msg_ask", None) is not None or getattr(runner, "_msg_draft", None) is not None) and runner.awaiting(text) or not runner.form_wants(text, self._an_order):
                return None
        except Exception as e:  # noqa: BLE001 —— 看不出来就照平常办
            print(f"没看出是不是填表：{type(e).__name__}", flush=True)
            return None
        return None if chatting.parse(text) is not None else runner

    @staticmethod
    def _an_order(text: str) -> bool:
        """本来就是一句明白的吩咐（“打开微信”“声音大一点”）：不能当成填进框里的字。"""
        return attention.Gate().plain(text.strip().rstrip("。.!！?？ ")).ok

    def _fill_in(self, user_text: str, say_fn, record_fn, t0: float) -> Optional[dict]:
        """他在说怎么填眼前这张表：本机听懂、填好、读回来核对，马上回话。不是就回 None，照常往下走。"""
        text = _neat(user_text)
        runner = self._form_runner(text)
        if runner is None:
            return None
        from desktop import formtalk
        from desktop.prefs import read_desktop_prefs
        said = formtalk.redact(text)      # 他嘴上带出来的密码不进记录
        if isinstance(getattr(runner, "cancel", None), threading.Event):
            runner.cancel.clear()
        runner.backend.clear_stop()
        held = read_desktop_prefs()["hold_s"] if getattr(runner, "hold_s", None) is not None else None
        runner.hold_s = held if held is not None else self.config.hold_s if getattr(runner, "hold_s", None) is not None else None
        runner.retry = runner.exact = ""
        self._acting, self._acting_at = True, self.clock()
        try:
            rep = runner.form_talk(text, mode=ExecutionMode.parse(self.config.desktop_mode), ask=self._ask_form, sure=not self.unsure, known=self._an_order)
        except Exception as e:  # noqa: BLE001 —— 本机这条路出错，还有看屏幕那条
            print(f"填表没走通：{type(e).__name__}: {e}", flush=True)
            rep = None
        finally:
            self._acting = False
        if rep is None:
            return None
        self._last_report, self.typed, self._took, self._full, self._hearing = rep, False, "", said, said
        reply = "" if rep.stopped else str(rep.done or "")
        res = self._answered(said, reply, say_fn, record_fn, t0)
        self._asked = (self.clock(), reply, said) if re.search(r"[？?]\s*$", reply) else None
        self._log_attempt(said, reply, rep, False)
        if self.trace:
            _trace_desktop(said, said, rep, reply)
        return {**res, "desktop": True, "silent": not reply}

    def _ask_form(self, messages: list) -> str:
        """哪句话填哪一栏，本机没对全：只发框的名字和他这句话去问，最多等两秒多。问不到回空串。"""
        if not (self.config.base_url and self.config.api_key) or self.clock() < self._reword_rest:
            return ""
        stop, done, got = threading.Event(), threading.Event(), [""]
        cancel = getattr(self._desktop_runner, "cancel", None)

        def work() -> None:
            try:
                for piece in self._model({"model": self.config.model, "stream": True, "max_tokens": 220, "temperature": 0, "messages": messages,
                                          **self._thinking(False), **(self.config.extra_body or {})}, stop, "reword"):
                    got[0] += piece
                    if "}" in piece:      # 就一行，听到收尾就够了
                        break
            except Exception:  # noqa: BLE001 —— 问不到就照本机听懂的办
                got[0] = ""
            finally:
                done.set()

        threading.Thread(target=work, name="ask-form", daemon=True).start()
        end = time.monotonic() + FORM_WAIT_S
        while not done.wait(0.03) and time.monotonic() < end and not (cancel is not None and cancel.is_set()):
            pass
        came = done.is_set()
        stop.set()
        return got[0] if came else ""

    def _turn(
        self,
        user_text: str,
        say_fn: Callable[[str, bool, bool], dict],
        record_fn: Optional[Callable[[str], None]] = None,
        is_interrupted: Optional[Callable[[], bool]] = None,
        on_clause: Optional[Callable[[str], None]] = None,
    ) -> dict:
        """先试秒通道，默认用截图规划，显式关闭后可走纯文本流式回复。"""
        t0 = self.clock()
        self._last_instant_error = ""
        was_typed = self._was_typed = self.typed
        user_text = self._taught(user_text, say_fn, t0)
        self._typed_now = user_text if was_typed else None
        if not user_text:
            return {"reply": "", "instant": True, "silent": False, "first_token_ms": 0.0, "first_clause_ms": 0.0, "total_ms": 0.0, "clauses": []}
        text_in = user_text
        acting = self._desktop_runner or self._runner
        if isinstance(getattr(acting, "cancel", None), threading.Event) and not self._as_told:
            acting.cancel.clear()       # 叫停的是上一件事。不清掉，这一句刚要直接做就被自己叫停，只好绕去问模型
        if acting is not None and not self._as_told and hasattr(getattr(acting, "backend", None), "clear_stop"):
            acting.backend.clear_stop()     # 上次连按两下 Esc 停的是上次那件事
        noted = None if was_typed or not self._can_note() else self.notes.turn(text_in)
        if noted is not None:
            if noted[0] == "said":
                res = self._answered(text_in if noted[1] else "", noted[1], say_fn, record_fn, t0) if noted[1] else None
                return res or {"reply": "", "instant": True, "silent": True, "noted": True, "first_token_ms": 0.0, "first_clause_ms": 0.0,
                               "total_ms": round((self.clock() - t0) * 1000.0, 1), "clauses": []}
            user_text = text_in = noted[1]
        user_text = finder.join_letters(user_text) if not _DICTATE.search(user_text) else user_text
        self._hearing = self._full = text_in
        user_text = self._dialed(self._filled_in(_neat(user_text))) if not _DICTATE.search(user_text) else _POLITE.sub("", _FILLER.sub("", user_text))
        took, self._took = self._took, ""
        self._fixing = took == interject.FIX
        if took == interject.STOP or self.clock() - self._halted < 8 and _HALT.fullmatch(user_text.strip()):
            self._halted = -1e9
            kept, self._kept = self._kept, ""
            return self._answered(user_text, kept or "好，停了。", say_fn, record_fn, t0)
        last_task = self._last_desktop_task
        short_text = user_text.strip().rstrip("。.!！?？~～").rstrip()
        follow = bool(
            self.config.desktop_enabled and last_task and t0 - last_task[1] <= 120
            and len(short_text) <= 24 and not _CLEAR_ALONE.fullmatch(short_text)
            and (_COURTESY_HELLO.fullmatch(short_text) or _DESKTOP_FOLLOW_RE.search(short_text))
        )
        messaging, self._gone = self._messaging(user_text), ""
        agreed = "" if messaging or self._ask is not None or self._sure is not None or self._sure_pc is not None else self._agreed(user_text)
        if self._gone:
            return self._answered(user_text, self._gone, say_fn, record_fn, t0)
        if agreed:
            user_text = agreed
            follow = False
        if not agreed and not messaging and self._stray(user_text):
            return {"reply": "", "instant": True, "silent": True, "first_token_ms": 0.0, "first_clause_ms": 0.0, "total_ms": 0.0, "clauses": []}
        strange = "" if agreed or messaging or was_typed or self._asked is not None or self._pick is not None or not self.config.desktop_enabled else self._nobody_knows(user_text)
        if strange:      # 没听准的话不拿去动屏幕：没把握是对我说的就当没听见，有把握就问一句
            return dict(_HUSH) if self.unsure else self._answered(user_text, f"「{strange[:12]}」是哪个？我这儿没看到。", say_fn, record_fn, t0)
        which = None if agreed or was_typed or not self.config.desktop_enabled else self._which(user_text)
        if which is not None and (messaging and not getattr(chatting.parse(user_text), "only", False) or guard.said(user_text)):      # 发出去、删掉就收不回来：名字不是听到什么写什么的，先问
            self._pick = (t0, user_text, *which)
            return self._answered(user_text, self._which_line(which[1]), say_fn, record_fn, t0)
        done = None if agreed or messaging else self._hand_out(user_text, say_fn, record_fn, t0) or self._pc_jobs(user_text, say_fn, record_fn, t0) or self._files(user_text, say_fn, record_fn, t0)
        if isinstance(done, dict):
            return done
        opened_note = ""
        dropped, self._dropped = self._dropped, (-1e9, "")
        if done is None and not messaging and t0 - dropped[0] < 10 and dropped[1] and not _same_ask(dropped[1], user_text):
            opened_note = f"[上一句「{dropped[1][:60]}」没做完就被这句接上了。要是这句是接着它往下说的，先把那句做了；要是另外一件事，只做这句]"
        if done is not None:
            _, user_text, opened_note = done
        exact, self._exact = self._exact, ""
        if exact and not opened_note and not any(heard.plain(exact) in heard.plain(n) for n in self.on_screen):
            opened_note = (f"[他刚打字写明了：名字就是「{exact}」，一个字都不会错。窗口、标签页、屏幕上没有写着它的，就是没有开着："
                           "绝不要切到或点开别的来顶替，去网上搜它，或者直接说没看到]")
        retry = "" if opened_note or agreed else self._retry_note(user_text, t0)
        if retry and not messaging and len(self._attempts) >= GIVE_UP:
            return self._stop_trying(user_text, say_fn, record_fn, t0)
        swapped: tuple = ()
        if not agreed and not messaging and self.config.desktop_enabled:
            user_text, *swapped = self._same_sound(user_text)
            if not any(swapped):
                user_text, *swapped = self._sounds_like(user_text)      # 名字字不对、读音对得上眼前的：就是它
            if self._pick is not None:      # 读音对得上的不止一个：别替他挑
                return self._answered(user_text, manners.which(self._pick[3]), say_fn, record_fn, t0)
        self._instant_report = None
        chat_ok = self.config.desktop_always and bool(self.config.base_url and self.config.api_key)
        kind = converse.route(user_text, t0 - self._talked[0], self._talked[1]) if chat_ok and not retry else ""
        if agreed or messaging or kind == "talk" and (rolling.loose(user_text) or seek.asks(user_text)):      # “后面还有哪些集，列表往下划划”“上网查查那家店靠不靠谱”：听着像在问，要的是动手
            kind, follow = "act", False
        if kind == "talk":
            instant = self._try_volume(user_text) or _fast_courtesy(user_text) or self._about_me(user_text) or self._what_i_did(user_text) or None
        else:
            instant = None if messaging or exact else self.try_instant(user_text, desktop_follow=(follow and kind != "follow") or bool(retry))
        if (asks := self._held(user_text, self._instant_report, say_fn, record_fn, t0)) is not None:
            return asks
        if instant is None and kind in ("talk", "follow"):
            res = self._talk(user_text, say_fn, record_fn, t0)
            if "act" not in res:
                return res
            chat_ok = False   # 它说这句是要动手：直接去做，不再绕回来聊
        if instant is not None:
            if self._instant_report is not None:
                self._noticed(user_text, self._instant_report, bool(retry), swapped)
            asks = self._ask_name(user_text, instant, self._instant_report, bool(retry)) if self._instant_report is not None else ""
            instant = asks or self._say_warm(instant)
            dt_ms = round((self.clock() - t0) * 1000.0, 1)
            say_fn(instant, False, True)
            if self.config.desktop_enabled and is_desktop_task(user_text):
                self._previous_desktop_task = None
                self._last_desktop_task = (self._own(user_text), self.clock())
            self._remember(user_text, instant)
            self._note_dialogue(user_text, instant, self._instant_report)
            if self._instant_report is not None:
                self._log_attempt(user_text, instant, self._instant_report, False)
                if self.trace:
                    _trace_desktop(user_text, user_text, self._instant_report, instant)
            return {
                "reply": instant,
                "instant": True,
                "first_token_ms": dt_ms,
                "first_clause_ms": dt_ms,
                "total_ms": dt_ms,
                "clauses": [instant],
            }

        if self.config.desktop_enabled and (self.config.desktop_always or follow or retry or is_desktop_task(user_text)):
            target = user_text
            if follow:
                recent_tasks = (self._previous_desktop_task, last_task)
                context = "；".join(task[0][:160] for task in recent_tasks if task and t0 - task[1] <= 120)
                target = f"近期用户原话（仅作参考，那些已经做过了，不要再做一遍，也不用保持原样）：{context}。重新查看真实屏幕。当前用户要求：{user_text}"
            ack = "好，马上处理。"
            if self.config.speak_ack:
                emit = on_clause or self.on_clause
                if emit is not None:
                    emit(ack)
                else:
                    say_fn(ack, False, False)
            first_ms = round((self.clock() - t0) * 1000.0, 1)
            teller = _Teller(say_fn)
            if retry and self.finder is not None:      # 他说没做对：先应一声再去查，别闷着
                line = next(x for x in LOOKING if x != self._last_looking)
                self._last_looking = line
                say_fn(line, False, False)
            self._say_now = say_fn if self.finder is not None else None
            try:
                runner = self._get_desktop_runner()
                runner.asides = []
                runner.dialogue = self._recent_dialogue()
                if getattr(runner, "hold_s", None) is not None:
                    from desktop.prefs import read_desktop_prefs
                    held = read_desktop_prefs()["hold_s"]         # 设置里改了马上生效
                    runner.hold_s = self.config.hold_s if held is None else held
                runner.retry = retry
                runner.exact = exact
                runner.which = (which[0], self._which_line(which[1])) if which is not None else None      # 话里没说要发要删，办着办着要点“发送”了：那时再问
                runner.certain, self._certain = self._certain, ""
                runner.can_talk = chat_ok
                runner.memory = self._known()
                if hasattr(runner, "reword"):
                    runner.reword = None if retry or exact or agreed or messaging or opened_note else self._reword
                still = threading.Timer(STILL_AT_IT_S, teller.still)
                still.daemon = True
                if self.finder is not None:   # 真实对话
                    runner.voice = teller
                    if not self._as_told:
                        runner.cancel.clear()
                    runner.finder = finder.lookup
                    still.start()
                self._acting, self._acting_at = True, self.clock()
                mode = ExecutionMode.parse(self.config.desktop_mode)
                router = getattr(runner, "router", None)
                use_planner = follow or bool(
                    _STEPS.search(user_text) and not _COPY_ALL.fullmatch(user_text.strip())
                )
                try:
                    if use_planner and hasattr(runner, "router"):
                        runner.router = None
                    kwargs = {"mode": mode}
                    if self._last_instant_error or opened_note:
                        params = inspect.signature(runner.run).parameters
                        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                        if accepts_kwargs or "initial_history" in params:
                            kwargs["initial_history"] = [x for x in (opened_note, self._last_instant_error) if x]
                        if accepts_kwargs or "use_instant" in params:
                            kwargs["use_instant"] = False
                        elif hasattr(runner, "router"):
                            runner.router = None
                            use_planner = True
                    if self._resuming and "initial_history" in inspect.signature(runner.run).parameters:
                        kwargs["initial_history"] = [*(kwargs.get("initial_history") or []), longjob.RESUMED]
                    self._resuming = False
                    if longjob.lasts(user_text) and not getattr(runner, "unsure", False):
                        self._long = (user_text, self.clock())
                    if self._as_told:
                        kwargs["initial_history"] = [*kwargs.get("initial_history", []), f"[他的原话是「{self._as_told[:60]}」]"] if "initial_history" in inspect.signature(runner.run).parameters else None
                        kwargs = {k: v for k, v in kwargs.items() if v is not None}
                    report = self._last_report = runner.run(target, **kwargs)
                finally:
                    self._acting = getattr(self._last_report, "route", "") == "reword"      # 翻好了接着就办：中间喊停也得算数
                    still.cancel()
                    runner.retry = runner.exact = runner.certain = ""
                    runner.which = None
                    if hasattr(runner, "reword"):
                        runner.reword = None
                    if use_planner and hasattr(runner, "router"):
                        runner.router = router
                if (got := (getattr(report, "extra", None) or {}).get("reword")) and getattr(report, "route", "") == "reword":
                    try:
                        return self._as_meant(user_text, got, say_fn, record_fn, is_interrupted, on_clause, t0)
                    finally:
                        self._acting = False
                if (asks := self._held(user_text, report, say_fn, record_fn, t0)) is not None:
                    return asks
                reply = "" if _silent_report(report) else _report_text(report, "弄好了。", _speaks_english(self._own(user_text)))
                why = next(iter(getattr(report, "errors", None) or []), "")
                if getattr(report, "stopped", False) and self.clock() - self._halted < 60:
                    reply = ""     # 用户叫停或改口了，他那句话马上就轮到：不抢着说
                elif teller.said and not quota.read(why) and (reply.strip("。.!！ ") in ("", teller.said[-1].strip("。.!！ ")) or not getattr(report, "done", "")):
                    reply = ""     # 已经边做边说过了，不重复
            except Exception:
                report, why = None, ""
                reply = "这个没弄成，我这边出了点问题。"
            if not (self.config.base_url and self.config.api_key) and self.desktop_planner is None and self.desktop_runner is None \
                    and not getattr(report, "ok", False):
                reply = NO_MODEL       # 不是没弄成，是还没法弄：直说该去哪接
            if reply and quota.read(why):      # 没额度了：不算一次失败的尝试，也不记进聊天
                if self.trace:
                    _trace_desktop(user_text, target, report, reply)
                self._starved = (self.clock(), self._own(user_text), bool(manners.did(report)))
                say_fn(reply, False, True)
                total_ms = round((self.clock() - t0) * 1000.0, 1)
                return {"reply": reply, "instant": False, "desktop": True, "aborted": False, "first_token_ms": first_ms, "first_clause_ms": first_ms, "total_ms": total_ms, "clauses": [reply]}
            handed = getattr(report, "extra", None)
            handed = isinstance(handed, dict) and handed.get("talk") is True
            if not handed and chat_ok and report is not None and getattr(report, "ok", False) is True and converse.tell_after(user_text) \
                    and any(getattr(r, "status", "") == "executed" for r in getattr(report, "results", None) or []):
                handed = True
            if handed and self.unsure and not attention.wants_answer(user_text) and not manners.did(report):
                return dict(_HUSH)      # 本来就没把握是对我说的，看了也没事可做，又没问我什么：别接话
            if handed:   # 规划器看过了：这句是要聊的（或做完了要接着讲）
                if self.trace:
                    _trace_desktop(user_text, target, report, "（转去回答）")
                res = self._talk(user_text, say_fn, record_fn, t0, after=True)
                if "act" not in res:
                    return res
                reply = "这个我没太明白，你再说具体点？"
            self._noticed(user_text, report, bool(retry), swapped)
            if which is not None and isinstance(getattr(report, "extra", None), dict) and report.extra.get("which"):
                self._pick = (self.clock(), user_text, *which)
            asks = self._ask_name(user_text, reply, report, bool(retry)) if self._pick is None else ""
            if asks:
                reply = asks
            elif reply:
                acted = report is not None and any(getattr(r, "status", "") == "executed" and getattr(getattr(r, "command", None), "is_write", False) for r in getattr(report, "results", None) or [])
                reply = self._fresh(self._say_warm(reply), acted)
            if self.trace:
                _trace_desktop(user_text, target, report, reply)
            self._note_dialogue(user_text, reply or "".join(teller.said), report)
            if reply or teller.said or not retry:
                self._log_attempt(user_text, reply, report, bool(retry))
            self._previous_desktop_task = last_task if follow else None
            self._last_desktop_task = (self._own(user_text), self.clock())
            if reply:
                say_fn(reply, False, False)
                self._remember(user_text, reply)
                if record_fn is not None:
                    record_fn(reply)
            total_ms = round((self.clock() - t0) * 1000.0, 1)
            return {
                "reply": reply,
                "instant": False,
                "desktop": True,
                "aborted": False,
                "first_token_ms": first_ms,
                "first_clause_ms": first_ms,
                "total_ms": total_ms,
                "clauses": ([ack] if self.config.speak_ack else []) + ([reply] if reply else []),
                "silent": not reply,
            }

        splitter = ClauseStreamSplitter()
        clauses: List[str] = []
        full: List[str] = []
        first_tok_ms: Optional[float] = None
        first_clause_ms: Optional[float] = None
        aborted = False
        for delta in self.stream_deltas(user_text):
            if first_tok_ms is None:
                first_tok_ms = round((self.clock() - t0) * 1000.0, 1)
            full.append(delta)
            for clause in splitter.feed(delta):
                if is_interrupted and is_interrupted():
                    aborted = True
                    break
                if first_clause_ms is None:
                    first_clause_ms = round((self.clock() - t0) * 1000.0, 1)
                clauses.append(clause)
                say_fn(clause, False, False)
            if aborted:
                break
        if not aborted:
            tail = splitter.flush()
            if tail:
                if first_clause_ms is None:
                    first_clause_ms = round((self.clock() - t0) * 1000.0, 1)
                clauses.append(tail)
                say_fn(tail, False, False)
        reply = "".join(full).strip() or " ".join(clauses).strip()
        if reply:
            self._remember(user_text, reply)
            if record_fn is not None:
                record_fn(reply)
        total_ms = round((self.clock() - t0) * 1000.0, 1)
        return {
            "reply": reply,
            "instant": False,
            "aborted": aborted,
            "first_token_ms": first_tok_ms or total_ms,
            "first_clause_ms": first_clause_ms or total_ms,
            "total_ms": total_ms,
            "clauses": clauses,
        }


# 当没听见：不出声，也不记成一件事
def _would(cmd) -> str:
    """还没做的那一步，说给他听：“搜「红烧肉」”“点「登录」”。"""
    what = str(cmd.label or cmd.text or "").strip()[:16]
    if cmd.verb == "open":
        got = re.search(r"[?&](?:q|wd|word|query|keyword|search\w*|k)=([^&]+)", cmd.text or "")
        return f"搜「{urllib.parse.unquote_plus(got[1])[:16]}」" if got else "上网搜"
    if cmd.verb == "type":
        return f"打上「{str(cmd.text or '')[:16]}」"
    if cmd.verb in ("click", "double", "pick", "focus"):
        return f"点「{what}」" if what else "点一下那里"
    return {"press": f"按 {'+'.join(cmd.keys or ())}", "close": f"关掉「{what}」", "quit": f"退出「{what}」", "drag": "拖一下那个"}.get(cmd.verb, "动手")


_HUSH = {"reply": "", "instant": True, "silent": True, "first_token_ms": 0.0, "first_clause_ms": 0.0, "total_ms": 0.0, "clauses": []}


class _Teller:
    """动手过程中要说的话（规划器的 say）：当场说出来，最多两句；做得久了应一声。"""

    def __init__(self, say_fn: Callable[[str, bool, bool], dict]):
        self.say_fn = say_fn
        self.said: List[str] = []

    def say(self, text: str, wait: bool = False) -> None:
        text = str(text or "").strip()
        if text and len(self.said) < 2 and text not in self.said:
            self.said.append(text)
            self.say_fn(text, False, True)

    def still(self) -> None:
        if not self.said:
            self.say_fn("还在弄，稍等。", False, False)


class ScreenWords:
    """把屏幕上的名字（标签页、窗口、前台按钮）报给本机语音服务，让它听到“切到稚晖君”时能选对字。

    平时只看一眼前台窗口换没换（不到 0.2 毫秒）；换了才读一次名单。大脑正在干活时不读，不抢资源。
    用自己单独的后端实例：读控件会改后端里的缓存，和执行动作的那个共用会互相干扰。
    名字只发给 127.0.0.1 上自己的语音服务，只留在内存里。"""

    POLL = 0.5
    GAP_APP, GAP_TITLE, MAX_AGE = 1.5, 5.0, 60.0  # 换了程序 / 只是标题变了（网页计时、未读数会一直变）/ 什么都没变

    def __init__(self, brain: "FastVoiceBrain", send: Callable[[List[str]], object], backend=None,
                 clock: Callable[[], float] = time.monotonic):
        self.brain, self.send, self.backend, self.clock = brain, send, backend, clock
        self._stop = threading.Event()
        self._seen: Tuple[str, str] = ("", "")
        self._at = -1e9
        self._sent: List[str] = []

    def start(self) -> "ScreenWords":
        threading.Thread(target=self._loop, name="screen-words", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        from desktop.backends import tidy
        fails = 0
        while not self._stop.wait(self.POLL if fails < 5 else 30.0):
            try:
                with tidy():
                    self.step()
                fails = 0
            except Exception as e:  # noqa: BLE001 —— 锦上添花的功能，出错不能影响对话
                fails += 1
                if fails == 1:
                    print(f"读屏幕上的名字失败：{type(e).__name__}", flush=True)

    def step(self) -> bool:
        """看一次；有新名单并发出去时返回 True。"""
        if self.brain.busy:
            return False
        if self.backend is None:
            from desktop.backends import create_backend
            self.backend = create_backend()
        backend, now = self.backend, self.clock()
        front = tuple(backend.foreground_info())
        gap = self.MAX_AGE if front == self._seen else self.GAP_APP if front[1] != self._seen[1] else self.GAP_TITLE
        if now - self._at < gap:
            return False
        self._seen, self._at = front, now
        self.brain.front = str(front[1] or "")
        scene = backend.scene()
        names = [n for _, n in scene.names()] if scene else []
        names += [e.name for e in backend.elements() if not e.sensitive and len(e.name) <= 24]
        self.brain.on_screen = tuple(names[:400])
        getattr(self.brain, "show_names", lambda: None)()      # 光念名字用的那份，报不了也不耽误下面的
        words = asr_names.screen_words(names)
        if words == self._sent:
            return False
        self.send(words)
        self._sent = words
        return True


class HeadStart:
    """用户还在说话时就先做准备，等他说完直接发请求。

    开口（hear/speech）→ 把到模型服务的连接建好；停顿（hear/pause）→ 截屏、读控件、压图。
    听出大概（hear/guess）→ 简单的话先问着模型，只发文字和本机认出来的页面文字，不发截图。
    截图只在内存里；说完后屏幕变了会照常重截。大脑在干活时什么都不做。"""

    GAP = 0.8   # 两次提前截图至少隔这么久；截了没用上（电视、旁人说话）间隔就翻倍，最多约 13 秒

    def __init__(self, brain: "FastVoiceBrain", url: str, clock: Callable[[], float] = time.monotonic):
        self.brain, self.url, self.clock = brain, url.rstrip("/"), clock
        self._stop = threading.Event()
        self._jobs: Dict[str, threading.Thread] = {}
        self._looked = -1e9
        self._wasted = 0

    def used(self) -> None:
        """真有一句话交过来了：刚才的准备没白做。认字的歇着就趁问模型的工夫先开好。"""
        self._wasted = 0
        reader = getattr(getattr(getattr(self.brain, "_desktop_runner", None), "aimer", None), "reader", None)
        if reader is not None:
            reader.wake()

    def start(self) -> "HeadStart":
        threading.Thread(target=self._loop, name="head-start", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._run("warm", self._first)
        while not self._stop.is_set():
            try:
                u = urllib.parse.urlsplit(self.url)
                conn = http.client.HTTPConnection(u.hostname or "127.0.0.1", u.port or 8765, timeout=40)  # 服务每 15 秒发一次心跳
                try:
                    conn.request("GET", "/events")
                    for line in conn.getresponse():
                        if self._stop.is_set():
                            return
                        if line.startswith(b'data: {"type": "hear"'):
                            ev = json.loads(line[6:])
                            self.on(ev.get("stage", ""), str(ev.get("text") or ""))
                        elif line.startswith((b'data: {"type": "ignored"', b'data: {"type": "echo"')):
                            self.talking(0.0)
                        elif line.startswith(b'data: {"type": "halt"'):
                            self.brain.halt()
                        elif line.startswith(b'data: {"type": "cloud_ok"'):      # 设置页上测通了：不用等到下回放行
                            quota.clear()
                        elif line.startswith(b'data: {"type": "crew_stop"'):
                            self.brain.call_off(str(json.loads(line[6:]).get("id") or ""))
                        elif line.startswith(b'data: {"type": "interrupted"'):
                            self.brain.interrupted()
                        elif line.startswith(b'data: {"type": "user"'):
                            ev = json.loads(line[6:])
                            self.talking(0.3)      # 叫停的话，halt 紧跟着就到
                            if ev.get("queued"):
                                self.brain.interrupted(str(ev.get("text") or ""), bool(ev.get("courtesy")), str(ev.get("doubt") or ""))
                finally:
                    conn.close()
            except (OSError, ValueError, http.client.HTTPException):
                pass
            self._stop.wait(3.0)

    def _first(self) -> None:
        """启动后先把桌面那套东西载入好，第一句话就不用等它。"""
        if self.brain.config.desktop_enabled:
            self.brain._get_desktop_runner()
            self.brain.rehearse()
            from desktop import apps
            apps.default_index().warm()      # 先把装了哪些软件认一遍，第一次说“打开……”就不用等；商店应用那份慢，它自己在后台读
        self.brain.warm()

    def talking(self, until: float) -> None:
        """他开口了 / 这句认出来了：正倒数着的，先等他说完再决定发不发。"""
        r = getattr(self.brain, "_desktop_runner", None)
        if r is not None:
            r.talk_until = time.monotonic() + until

    def on(self, stage: str, text: str = "") -> None:
        if stage == "speech":
            self.talking(6.0)
        if self.brain.busy:
            return
        if stage == "guess" and text:
            self._run("guess", lambda: self.brain.foresee(text))
            return
        if stage == "speech":
            self._run("warm", self.brain.warm)
            if self.brain.config.desktop_enabled and self.brain.config.desktop_always:
                self._run("page", lambda: (self.brain._get_desktop_runner().look_ahead(), self.brain.show_names()))     # 他说话的工夫把页面认一遍
        elif stage == "pause" and self.brain.config.desktop_enabled and self.brain.config.desktop_always \
                and self.clock() - self._looked >= self.GAP * 2 ** min(self._wasted, 4):
            self._looked = self.clock()
            self._wasted += 1
            self._run("look", lambda: self.brain._get_desktop_runner().prepare())
            self._run("folder", self.brain.look_folder)

    def _run(self, name: str, job: Callable[[], object]) -> None:
        t = self._jobs.get(name)
        if t is not None and t.is_alive():
            return

        def work():
            try:
                job()
            except Exception as e:  # noqa: BLE001 —— 只是提前准备，失败了正式那次照常做
                print(f"提前准备失败：{type(e).__name__}", flush=True)

        t = self._jobs[name] = threading.Thread(target=work, name="head-start-" + name, daemon=True)
        t.start()


def hold_words(what: str) -> str:
    """倒数时念的那句。里头不能有“停”“别”“不要”：不然他这时喊停，会被当成它自己的回声。"""
    kind = next((k for k in ("付款", "支付", "转账", "删除", "清空", "卸载", "发布", "发表", "发送", "运行") if k in re.sub(r"「[^」]*」$", "", what)), "")
    kind = kind or next((k for k in ("付款", "支付", "转账", "提交订单", "删除", "清空", "卸载", "发布", "发表", "发送") if k in what), "")
    return f"马上{kind}了。" if kind else "马上就做了。"


DOOR_S = 60.0      # 语音服务最多等这么久


def run_loop(cfg: FastChatConfig, av_url: str = "http://127.0.0.1:8765", timeout: float = 100.0) -> None:
    import av
    client = LocalAVClient(av_url)
    if os.environ.get("AV_CHILD") != "1":
        av.ensure_server()
    else:      # 语音服务带起来的：只认它。等它开好门；它没了就跟着结束，绝不自己另开一个（那会多出一只开着的麦克风）
        began = time.monotonic()
        for i in range(100):
            try:
                client.call("/state", None, timeout=5.0)
                break
            except OSError:      # Windows 上敲一扇没开的门，一次就要等四秒：不能只数次数
                if i == 99 or time.monotonic() - began > DOOR_S:
                    raise
                time.sleep(0.1)
    agent = cfg.agent_name or "CangjieVoice"

    def confirm_fn(cmd, reason: str) -> bool:
        """高危动作语音确认：问用户“确认执行吗？”，只在明确肯定时放行（Fail-Closed）。"""
        try:
            prompt = f"{reason}。确认执行吗？" if reason else "这一步需要确认执行吗？"
            resp = client.call("/reply", {"agent": agent, "text": prompt, "timeout": 15.0}, timeout=25.0)
            heard = str((resp or {}).get("text") or "").strip()
        except Exception:
            return False
        heard = re.sub(r"^[\s，,。.!！?？]+", "", heard)
        return bool(re.match(r"^(?:确认|确定|好的?|好|发吧|执行|可以|是的?|没问题|行|yes|yeah|ok|okay|confirm|sure)", heard, re.I))

    brain = FastVoiceBrain(
        cfg,
        control_fn=lambda action, value: client.call("/control", {"action": action, "value": value}, timeout=5.0),
        confirm_fn=confirm_fn if cfg.require_confirm else lambda cmd, reason: True,
    )
    ear = LocalAVClient(av_url)      # 自己一条连接：主循环那条常占着
    brain.hear_app = lambda pid: ear.call("/control", {"action": "ear", "value": pid}, timeout=3.0)
    brain.trace = True
    usage.start()
    brain.finder = finder.search
    brain.memory = mem.Memory()
    brain.habits = habits.Habits()
    brain.style = lambda: str(settings_store.SettingsStore.default().get("smart_ack").get("style_hint") or "")      # 他设的“语气风格”，改了下一句就用上
    callname.sync()
    brain.pc = pc
    brain.reminders = reminders.Reminders()
    brain._learn_name()      # 把记着的名字取过来
    if cfg.desktop_enabled:
        brain.coder = coder.Coder(find=finder.lookup, here=brain._here)
        brain.steward = steward.Steward(find=finder.lookup, here=brain._here, think=brain.consider, talked=brain.just_said, helper=brain.coder, place=_place)
    try:  # 接上最近半天聊过的，重启不至于失忆
        for t in [t for t in mem.recent_turns(days=2) if t["reply"] and time.time() - t["ts"] < 12 * 3600][-6:]:
            brain._remember(t["user"], t["reply"])
    except Exception as e:  # noqa: BLE001
        print(f"读旧对话失败：{type(e).__name__}", flush=True)
    done = threading.Event()

    told: List[str] = [""]

    def settle(step: Callable, *a) -> None:
        """闲时整理的一步：没成也不能连累别的（以前习惯文件写不进去一次，这个线程就没了），下一圈再来。"""
        try:
            step(*a)
        except Exception as e:  # noqa: BLE001
            why = f"闲时整理没成：{getattr(step, '__name__', '')} {type(e).__name__}"
            if why != told[0]:      # 一直没好的，日志里只写一回
                print(why, flush=True)
            told[0] = why

    def keep_learning() -> None:
        while not done.wait(5.0):
            for step in (brain.learn_when_idle, brain.settle_names, brain.settle_habits):
                settle(step)

    threading.Thread(target=keep_learning, name="learn", daemon=True).start()

    def keep_time() -> None:
        own = LocalAVClient(av_url)      # 主循环正占着自己那条连接等用户说话
        while not done.wait(1.0):
            try:
                lines = brain.reminders.due() + brain.coding_news()
            except Exception as e:  # noqa: BLE001 这一轮出了岔子，后面的提醒还得响
                print(f"看提醒出错：{e!r}", flush=True)
                continue
            for line in lines:
                try:
                    own.call("/say", {"agent": agent, "text": line, "wait": False, "record": True}, timeout=10.0)
                except Exception as e:  # noqa: BLE001
                    print(f"没念出来：{type(e).__name__}：{line}", flush=True)
        own.close()

    threading.Thread(target=keep_time, name="reminders", daemon=True).start()
    if cfg.desktop_enabled:
        todo: "queue.Queue[tuple]" = queue.Queue()

        def report() -> None:       # 单独一条连接、单独一个线程：报进度不能拖慢干活
            own = LocalAVClient(av_url)
            while True:
                action, value = todo.get()
                try:
                    own.call("/control", {"action": action, "value": value}, timeout=2.0)
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=report, name="steps", daemon=True).start()
        brain.on_step = lambda text, live=False: todo.put(("step", {"text": text, "live": live}))
        brain.coder.on_change = lambda: todo.put(("crew", [*brain.coder.crew(), *brain.steward.crew()]))
        brain.steward.on_change = lambda _crew: brain.coder.on_change()
        todo.put(("crew", []))      # 上一个大脑派的活，跟着它一起停了

        def holding(what: str, seconds: float) -> None:
            todo.put(("hold", {"text": what, "s": seconds}))
            if seconds > 0:
                threading.Thread(target=warn, args=(what,), name="hold-say", daemon=True).start()

        def warn(what: str) -> None:       # 他可能没在看悬浮窗：也说一声。单独一条连接，不挡倒数
            own = LocalAVClient(av_url)
            try:
                own.call("/say", {"agent": agent, "text": hold_words(what), "wait": False, "record": False}, timeout=3.0)
            except Exception:  # noqa: BLE001
                pass
            finally:
                own.close()

        brain.on_hold = holding
        quota.listeners.append(lambda: todo.put(("cloud", {"why": quota.status(), "until": getattr(getattr(quota.now_out(), "lack", None), "until", 0.0)})))      # 圆环、设置页上写着
        brain.on_plan = lambda text, effect="": todo.put(("plan", {"text": text, "effect": effect}))
        brain.on_outcome = lambda kind, note="", choices=(): todo.put(("outcome", {"kind": kind, "note": note, "choices": list(choices)}))
    words = ScreenWords(brain, lambda w: client.call("/control", {"action": "words", "value": w}, timeout=5.0)) if cfg.desktop_enabled else None
    if words is not None:
        words.start()
    head = HeadStart(brain, av_url).start()
    from desktop.backends import tidy

    def spare() -> None:
        """平时用的型号偶尔会卡十几秒：后台找好一个替补，卡住时由它先答。"""
        import first_run
        try:
            name = first_run.spare_for({"base_url": cfg.base_url, "api_key": cfg.api_key, "model": cfg.model, "wire_format": "openai_chat", "auth": "bearer",
                                        "extra_headers": cfg.extra_headers or {}})
        except Exception as e:  # noqa: BLE001 —— 没有替补照样能用
            print(f"找备用型号没成：{type(e).__name__}", flush=True)
            return
        if name:
            brain.transport.spare[cfg.model] = name
            print(f"备用型号：{name}", flush=True)

    if cfg.api_key and not re.search(r"//(?:localhost|127\.|\[::1\])", cfg.base_url):
        threading.Thread(target=spare, name="spare", daemon=True).start()

    def say_fn(text: str, wait: bool, record: bool) -> dict:
        return client.call("/say", {"agent": agent, "text": text, "wait": wait, "record": record},
                           timeout=600.0 if wait else 10.0)

    def record_fn(full_text: str) -> None:
        client.call("/history", {"agent": agent, "role": "agent", "text": full_text}, timeout=5.0)

    try:
        print(f"极速语音直连就绪（模型：{cfg.model}，慢思考：{cfg.thinking}，桌面秒通道：{'开' if cfg.desktop_enabled else '关'}）",
              flush=True)
        if not (client.call("/state", None, timeout=5.0) or {}).get("muted"):      # 收音关着时安静地启动
            say_fn("我在呢，你说。", False, True)
        while True:
            r = client.call("/listen", {"agent": agent, "timeout": timeout}, timeout=timeout + 30.0)
            text = (r.get("text") or "").strip()
            if not text:
                continue
            print(f"你：{_LOG.clean(text)}", flush=True)
            head.used()
            text = brain.answers_to(text)
            brain.typed, brain.unsure, brain.doubt = r.get("typed") is True, r.get("sure") is False, str(r.get("doubt") or "")
            brain.swaps = tuple(tuple(x) for x in r.get("swaps") or ())
            if EXIT_RE.match(re.sub(r"[。.!！?？\s]+$", "", text)):
                say_fn("好的，回头聊。", True, True)
                break
            leave = brain.leaving(text)
            if leave in ("ask", "stay"):
                say_fn("要把我自己关掉吗？" if leave == "ask" else "好，我还在。", False, True)
                continue
            if leave:      # 把悬浮窗和服务一起关掉
                say_fn("好，我先退下，要用再打开我。", True, True)
                client.call("/control", {"action": "quit"}, timeout=5.0)
                break
            try:
                brain.busy = True
                for one, brain._took in brain.asides.apart(text):      # 忙的时候连着说了几件事：一件一件办
                    with tidy():
                        res = brain.handle_turn(one, say_fn=say_fn, record_fn=record_fn)
                    tag = "秒通道" if res["instant"] else f"首句 {res['first_clause_ms']:.0f}ms / 总 {res['total_ms']:.0f}ms"
                    print(f"我（{tag}）：{_LOG.clean(res['reply'], False)}", flush=True)
            except Exception as e:
                print(f"回复失败：{hush.redact(repr(e))[:600]}", flush=True)
                say_fn(_friendly_error(e, _speaks_english(text)), False, True)
            finally:
                brain.busy = False
    except KeyboardInterrupt:
        pass
    finally:
        done.set()
        for crew in (brain.steward, brain.coder):      # 最先收：后面整理记忆要问模型，服务只等 5 秒就强关
            if crew is not None:
                crew.close()
        head.stop()
        settle(brain.settle_habits, 3.0)
        settle(brain.learn_when_idle, 0.0)
        if words is not None:
            words.stop()
        brain.close()
        client.close()


def main(argv: Optional[List[str]] = None) -> None:
    import certs
    certs.use_system()
    ap = argparse.ArgumentParser(description="CangjieVoice 极速无思考流式语音直连")
    ap.add_argument("--model", default=None)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--thinking", default=None, choices=["off", "on"])
    ap.add_argument("--mode", default="drive", choices=["drive", "dry-run", "guide"])
    ap.add_argument("--no-desktop", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    ap.add_argument("--agent", default="CangjieVoice")
    ap.add_argument("--url", default=os.environ.get("AV_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--timeout", type=float, default=100.0)
    ap.add_argument("--once", default="", help="单轮文本测试并打印首字/首句耗时（不播报）")
    a = ap.parse_args(argv)
    cfg = discover_config(
        model=a.model,
        base_url=a.base_url,
        api_key=a.api_key,
        thinking=a.thinking,
        desktop_enabled=not a.no_desktop,
        desktop_mode=a.mode,
        require_confirm=a.confirm,
        agent_name=a.agent,
    )
    if a.once:
        brain = FastVoiceBrain(cfg)
        try:
            res = brain.handle_turn(a.once, say_fn=lambda *_: {"queued": True})
            print(json.dumps(res, ensure_ascii=False))
        finally:
            brain.close()
        return
    import signal

    def leave(*_) -> None:      # 服务用 SIGTERM 关我们：不接住就直接没了，派出去的 agent 会留在后台接着花额度
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, leave)
    run_loop(cfg, av_url=a.url, timeout=a.timeout)


# 兼容旧称呼：语音主循环同时可叫 run_chat
run_chat = run_loop


if __name__ == "__main__":
    main()
