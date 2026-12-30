"""DesktopRunner：截屏 → 快通道 / 流式规划 → StreamGuard + LineParser → SafetyGate → 后端执行。

instant 零截屏快通道：run() 先只取前台窗口（标题/进程名，不截屏不编码）试 InstantRouter；
命中的 DSL 全部不引用 #N 元素、不带坐标时直接执行，跳过 observe()（这类命令的安全判定本来就不依赖截图和元素表）。
CangjieVoiceBridge：经 HTTP 消费 CangjieVoice 语音总线（/listen 听、/say 说），把“说话 → 识别 → 界面操作 → 语音反馈”串成闭环。

语音服务 server.py 保持纯语音总线，不知道桌面控制的存在；两者只通过 127.0.0.1:8765 的 HTTP 接口解耦。
默认执行模式是 dry-run：只报告“将会做什么”，不碰鼠标键盘。

高强度连用恒定开销：规划循环的历史只保留最近 max_history（默认 6）条精简摘要，第 100 轮和第 1 轮的提示词一样长。
L1 无图 UIA 通道（text_first）：前台窗口已有 UIA / AX / AT-SPI 元素表、且指令与某个控件名高度匹配
（或规划器 vision=False）时，第一轮不上传截图、纯文本规划（输出 click #N）；没产出动作或执行后画面没变化，
自动升级为带 JPEG 截图的视觉规划。
"""
from __future__ import annotations

import contextlib
import json
import copy
import os
import re
import queue
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Callable, List, Optional, Tuple

import numpy as np

from . import chat, office, forms, formtalk, steps
from . import chase, draft, guard, hand
from . import ponder as pondering
from . import model_adapter
from . import phonetic
from . import upload as _upload
from . import apps, codebox, desks, ears, everyday, heavy, longjob, notepads, popups, sites, tab_words, window_words
from . import follow as following
from .ocr import _norm as ocr_key, matches as ocr_matches
import quota
from heard import plain
from .apps import candidate_names, norm_key
from .backends.base import DesktopBackend
from .cursor import CursorConfig, VirtualCursor, settings_cursor_overrides
from .deepseek import PlannerError, PlanRequest, _downscale
from .dsl import LineParser, StreamGuard
from .frame_cache import DEFAULT_PREFETCH_MS, FrameCache, env_ttl_ms
from .instant import _VIDEO, InstantRouter, _is_browser, _is_file_manager
from . import roll as rolling, seek
from .aim import Aimer
from .dropdown import Dropdown
from . import spot
from . import page as pages
from . import watch as watching
from .media import clock_words, here_too, leaving, media_intent, playing_session, seek_intent
from .protocol import (PASSIVE_ROLES, PLACE_VERBS, SCENE_VERBS, ActionCommand, ActionResult, ChangeGate, ElementTable, ExecutionMode, Platform,
                       ScreenFrame, UIElement, px_to_norm1000, thumbnail_gray)
from .safety import ConfirmFn, SafetyDecision, SafetyGate
from .scene import Scene, tab_title

VOICE_URL = "http://127.0.0.1:8765"
DEFAULT_MAX_HISTORY = 6
HISTORY_ITEM_CHARS = 160
NOTE_CHARS = 600        # 程序查到的事实（硬盘里找到的路径等）不截断
DEFAULT_INPUT_GUARD_MS = 1500  # 用户最近 1.5s 内有真实键鼠活动时，禁止 drive 抢占物理键鼠（AV_INPUT_GUARD_MS=0 可关闭）
TEXT_FIRST_MODES = ("auto", "always", "off", "page")     # page：发本机整理好的整页文字，不够用再给截图
TEXT_FIRST_THRESHOLD = 0.75
EXIT_PHRASES = re.compile(r"^(?:结束|退出|停止|关闭)(?:桌面)?(?:控制|操作|模式)?$|^(?:stop|exit|quit)(?: desktop)?$", re.I)
YES = re.compile(r"^(?:确认|确定|是的?|好的?|可以|执行|对|没问题|yes|yeah|ok|okay|confirm|sure)", re.I)


# ---------------------------------------------------------------- 按名字切浏览器标签页（零模型）
_TAB_CUE = re.compile(r"标签|网页|页面|这一?[面页]|那一?[面页]|浏览器|\btab\b", re.I)
_TAB_VERB = re.compile(r"打开|切到|切换|切回|回到|跳到|点开|点一?下|点击|去|看一?下|找到?|进入", re.I)
_TAB_EXCLUDE = re.compile(r"新建|新开|关闭|关掉|刷新|收藏|下载|翻到|翻页|最后一页|下一页|上一页|滚|搜索(?!标签)|输入|发送|复制|粘贴")
_TAB_FILLER = re.compile(
    r"帮我|帮忙|给我|请|麻烦|有一?个|你|我要|我想|打开|切换到|切换|切到|切回|回到|跳到|点开|点一?下|点个?击|点|看一?下|看看|找到?|进入|去|"
    r"浏览器|标签页?|网页|页面|这一?[面页]|那一?[面页]|这个|那个|里面|里头|里|上面|上|左边|右边|列表|一下|的|在|吧|呗|啊|呀|了")


def _tab_norm(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(s or "").lower())


def tab_query(text: str) -> Optional[str]:
    """“帮我打开浏览器里 SGLang 我的队伍成绩那个页面” → “sglang我的队伍成绩”；不像“切到某个标签页”时返回 None。"""
    t = str(text or "")
    if "当前用户要求：" in t:
        t = t.rsplit("当前用户要求：", 1)[1]
    if re.search(r"(?:上|下|前|后|左边?的?|右边?的?)一?个(?:标签|网页|页面)|(?:新建|新开|再开|多开|开)(?:一?个)?(?:新的?)?(?:空白的?)?(?:标签|网页|页面)", t):
        return None          # 说的是挨着的那一页，不是名字
    name = re.sub(r"^(?:帮我|帮忙|给我|请|麻烦|你|(?:用|在)浏览器里?|\s)*(?:打开|启动|开个?|切到|切换到|切回到?|回到)(?:一下)?|(?:这边|那边)?[\s。.!！?？吧呀啊呗]*$", "", t).strip()
    if apps.norm_key(name) in apps.APP_ALIAS_TABLE or sites.split(name)[1] == "web" or re.search(r"[用在]浏览器", t) and sites.find(name) is not None:
        return None          # “打开谷歌浏览器”“打开微信网页版”
    strong = re.search(r"浏览器|标签", t)  # “在浏览器，我的队伍成绩这一面”：没有动词，但目标很明确
    if not (_TAB_CUE.search(t) and (_TAB_VERB.search(t) or strong)) or _TAB_EXCLUDE.search(t):
        return None
    q = _tab_norm(_TAB_FILLER.sub(" ", t))
    return q if len(q) >= 2 else None


def _bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _word_like(w: str, words: List[str]) -> float:
    """英文词按整词比（sgaline ≈ sglang、modelco ≈ modelscope）；按单个字母比会让 bilibili “像” Library。"""
    best = max((1.0 if w in x else SequenceMatcher(None, w, x, autojunk=False).ratio() for x in words), default=0.0)
    return best if best >= 0.6 else 0.0


def tab_score(query: str, name: str) -> float:
    """口令与标签名的相似度（0..1）：中文按字和相邻两字的召回，英文按整词相似度，按长度加权；能扛 ASR 错字。"""
    cq, cn = phonetic.canon(query), phonetic.canon(name)
    q, n = _tab_norm(cq), _tab_norm(cn)
    if not q or not n:
        return 0.0
    latin = re.findall(r"[a-z]{2,}", q)
    han = re.sub(r"[a-z]{2,}", " ", q)
    size = sum(map(len, latin)) + len(han.replace(" ", ""))
    words = re.findall(r"[a-z]+", cn) + re.findall(r"[a-z]{2,}", n)
    got = sum(len(w) * _word_like(w, words) for w in latin)
    chars = [c for c in han if c != " "]
    if chars:
        hit = sum(c in n for c in chars) / len(chars)
        grams = {g for part in han.split() for g in _bigrams(part)}
        got += len(chars) * (0.5 * hit + 0.5 * (len(grams & _bigrams(n)) / len(grams) if grams else hit))
    # 字面对不上时按读音再比一次（“我的对武成级” = “我的队伍成绩”）；略打折，字面匹配优先
    # 英文名被听成中文的（“谷歌ja妹奶” = “Google Gemini”）按辅音骨架比
    x = phonetic.cross_score(query, name)
    return max(got / size, 0.95 * phonetic.score(q, n), (0.9 if x >= 0.8 else 0.5) * x)  # 只有几分像的不够直接切过去


_TAB_GENERIC = {"tab", "app", "web", "the", "page", "site", "window"}  # “gemini 那个 tab”：说的是标签页本身，不是名字


def _key_missing(query: str, name: str) -> bool:
    """用户说的关键词在这个名字里完全没有：“谷歌ja妹奶”跟“我的云端硬盘 - Google 云端硬盘”只有“谷歌”对上，不能算找到了。"""
    if phonetic.cross_score(query, name) >= 0.6:
        return False
    cq, cn = _TAB_FILLER.sub(" ", phonetic.canon(query)), phonetic.canon(name)
    n = _tab_norm(cn)
    words = re.findall(r"[a-z]+", cn) + re.findall(r"[a-z]{2,}", n)
    latin = re.findall(r"[a-z]{2,}", cq)
    if any(len(w) >= 3 and w not in _TAB_GENERIC and not _word_like(w, words) for w in latin):
        return True
    rest = _tab_norm(" ".join(w for w in re.findall(r"[a-z]+|[\u4e00-\u9fff]+", cq) if not (len(w) >= 3 and w.isascii())))
    han = re.findall(r"[\u4e00-\u9fff]", rest)
    return len(han) >= 2 and not any(c in n for c in han) and phonetic.score(rest, n) < 0.6


_OPEN_ONLY = re.compile(r"^(?:请|麻烦|你)?(?:帮我|帮忙|给我)?(?:打开|切换到|切到|切回|回到|跳到)(?:一?下)?(?:那个|这个)?(.{2,30}?)(?:这边|那边|这儿|那儿|这里|那里|一下|吧|呗|啊|呀|了)*$")
_BRING = re.compile(r"^(?:请|麻烦|你)?(?:帮我|帮忙|给我)?把(?:那个|这个|我的)?(.{2,30}?)(?:那个|这个|的)?(?:文档|窗口|软件|程序|页面|网页|标签页)?(?:给我)?"
                    r"(?:调|弄|拿|切|找|翻|叫)出来(?:给我)?(?:看看|看一下|瞧瞧)?(?:吧|呗|啊|呀|了)*$")
_ASK_OPEN = re.compile(r"(?:开着|打开了|开了|有)(?:哪些|哪几个|几个|多少个?|什么)(窗口|标签页?|网页|软件|程序|应用)|(?:哪些|哪几个|什么)(窗口|标签页?|网页|软件|程序|应用)(?:是)?(?:还)?(?:开着|打开着?)")
# 关窗口 / 关标签页的叉，和用户话里“确实想关”的说法
_CLOSE_MARK = re.compile(r"[×✕✖xX]|关闭.{0,14}|close\b.{0,20}", re.I)
# 网页中间那层挡路的东西（登录框、广告、提示）上的叉：关掉它什么都不会丢
_OVERLAY_CLOSE = re.compile(r"[×✕✖xX]|(?:关闭|close)(?:此|这个|当前)?(?:视图|弹窗|弹框|弹层|对话框|广告|提示|登录框?|浮层| ?dialog| ?modal| ?popup)?(?:按钮)?|dismiss", re.I)
# 登录框上的字：出现两样以上才算（页面角上写着“登录”两个字的不算）
_LOGIN_WALL = re.compile(r"(?:扫码|扫描二维码|二维码|密码|短信|验证码|手机号?|微信|QQ|微博|账号|其他方式)[^。]{0,3}登[录陆]|忘记密码|请输入(?:账号|密码|手机号|验证码)|登[录陆]后|(?:log|sign) ?in (?:with|to)|forgot password", re.I)
_TROUBLE_PAGE = re.compile(r"出错了|出了点?(?:问题|错)|发生错误|错误代码|页面(?:不存在|找不到|走丢|丢失)|找不到(?:该|此|这个)?(?:网页|页面)|无法(?:访问|打开|加载|连接|显示)|(?:加载|打开|连接|请求|操作)失败|网络(?:异常|错误|不可用)|没有权限|"
                           r"(?<!\d)(?:404|403|50[0-4])(?!\d).{0,20}(?:not found|error|forbidden|gateway|错误|页面)|page not found|something went wrong|access denied|can.t (?:be reached|open)|^(?:错误|警告|提示|error|warning|alert)$", re.I)
_NAMELESS = re.compile(r"^(?:帮我|请|麻烦)?(?:点开|打开|点一下|点击|点|按一下|按|进入?|看看|找到?)|(?:按钮|图标|一下)$")
_MAX_CLICK_RUN = 5     # 一轮里连着点这么多下，就得先看一眼结果
_WANT_CLOSE = re.compile(r"(?:保留|保佑|留下?|剩下?)了?一[个页张]|关|叉|(?:删|清).{0,6}(?:标签|网页)|(?:标签|网页).{0,8}(?:删|清)|退出|去掉|取消|收起|不要了|close|quit|exit|dismiss", re.I)

# “关键”“相关”里的关不是要关东西
_NOT_CLOSE = re.compile(r"[有相机海公难开]关|关(?=于|注|系|键|心|联|节|卡|怀|头)")
# 他自己念了这几个键（“按 Command 加 W”）；重开一个软件得先退掉它
_SAID_KEYS = re.compile(r"(?:command|cmd|ctrl|control|alt|option|⌘|⌥).{0,14}(?<![a-z])(?:w|q|f\s?4|esc(?:ape)?)(?![a-z])|(?:重启|重开|重新(?:打开|启动|开))|强退|强制|结束|杀掉|注销|登出|log ?out", re.I)
_GOES_ON = re.compile(r"也|还|都|再|这|那|它|另|剩|其他|其它|其余|全部|继续|第.|不对|不是|^是|^对")      # 接着上一句说的


def open_query(text: str) -> Optional[str]:
    """“打开 Gemini”：没说是标签页，但可能就是已经开着的那一页。不是单纯的“打开 X”时返回 None。"""
    t = re.sub(r"[\s。.!！?？~～，,]+$", "", str(text or "").rsplit("当前用户要求：", 1)[-1].strip())
    bring = _BRING.match(t)
    m = bring or _OPEN_ONLY.match(t)
    if not m or _TAB_EXCLUDE.search(t) or re.search(r"[，,；;。]|然后|再", t):
        return None
    q = m.group(1).strip()
    return q if len(_tab_norm(q)) >= (2 if bring else 3) else None


def _app_part(title: str) -> str:
    """窗口标题里的程序名（“作业.docx - Word”的 Word）；没有分隔就是整个标题。"""
    return re.split(r"\s+[-–—|·]\s+", str(title or "").strip())[-1]


def _runs(name: str, process: str) -> bool:
    """窗口是不是这个程序开的（语雀的窗口标题是文档名，不带“语雀”两个字）。"""
    proc = norm_key(re.sub(r"\.exe$", "", str(process or ""), flags=re.I))
    return bool(proc) and proc in {norm_key(n) for n in candidate_names(name)}


def _is_app(name: str, w) -> bool:
    """这个窗口是不是他说的那个软件：看程序名、标题，还有它在别的语言的系统里叫什么（“计算器”的窗口标题可能是 Calculator）。"""
    part = _app_part(w.title)
    called = {norm_key(n) for p in ("win32", "darwin", "linux") for n in candidate_names(name, p)}
    return _runs(name, w.process) or _names_it(name, part) or norm_key(part) in called or norm_key(re.sub(r"\.exe$", "", w.process or "", flags=re.I)) in called - {""}


def _site_word(name: str) -> str:
    """“淘宝网”“知乎官网”说的就是淘宝、知乎；不是认识的网站原样返回。"""
    rest = re.sub(r"(?:官方网站|官网|网站|网)$", "", name)
    return rest if sites.find(name) is None and rest and sites.find(rest) is not None else name


def _called_that(name: str, app) -> bool:
    """装着的软件真就叫这个名字（通用的别名也算）。"""
    key = norm_key(name)
    return key in apps.APP_ALIAS_TABLE or key == norm_key(app.label) or apps.default_index().goes_by(name, app) or _names_it(name, app.label) and len(key) * 2 >= len(norm_key(app.label))


def _names_it(query: str, name: str) -> bool:
    """名字里确实有用户说的那个词（字面、中英文名对应，或整句读音对上），比 tab_score 严。"""
    q, n = _tab_norm(phonetic.canon(query)), _tab_norm(phonetic.canon(name))
    return bool(q) and (q in n or phonetic.score(q, n) >= 0.9 or _sounds_like_part(query, name))


def _sounds_like_part(query: str, name: str) -> bool:
    """中文念的英文名：得跟标题里隔开的一整段差不多长。真实出过的错：“访达”只有三个辅音，
    一百多个字母的网页标题里碰巧有个 filters，就被当成了它。"""
    size = len(phonetic.sound_key(query))
    return any(len(phonetic.sound_key(part, latin_only=True)) <= 2 * size and phonetic.cross_score(query, part) >= 0.9
               for part in {name, *re.split(r"\s+[-–—|·]\s+|[:：,，/|()（）_]", name)})


# 说“打开 / 切到 / 关掉”的话，点完要看结果才能说做好了
_NEEDS_LOOK = re.compile(r"打开|切到|切换到|切回|回到|进入|跳到|点开|关掉|关闭|关上|关了|收起")
# 只是要看、要打开、要切过去：没让打字
_JUST_LOOK = re.compile(r"^(?:请|麻烦|帮我|给我|你|我|想要?|要|再|那|就|呃|嗯|[，,\s])*(?:看(?!有没有)|打开|点开|点一?下|点击|点|切到|切换到|切回|回到|去|到|翻到|滚到|选|第[一二两三四五六七八九十\d]+[个条页张集首篇项]|最后一?[个条页张集首篇项])")
_TYPES = re.compile(r"搜|查|找|输入|打字|打上|写|填|发|回复|回他|回她|回一|说|问|告诉|留言|评论|翻译|新建|建一?个|改|换成|备注|命名|记|总结|分析|整理|做[个成]|生成|贴|登录|网址|[a-z]+\.[a-z]+", re.I)


def _not_asked_to_type(said: str, typing: str) -> bool:
    """“我想看第四个问题”：点开给他看就行。真实出过的错：点完又往对话框里打了一句乱的，还发了出去。
    要打的字就是他说的那个名字时放行：在搜索框里找一个人、一个群得打名字。"""
    s = str(said or "").rsplit("当前用户要求：", 1)[-1].strip()
    if not _JUST_LOOK.match(s) or _TYPES.search(s):
        return False
    norm = lambda t: re.sub(r"[\W_]+", "", t).lower()
    return bool(re.search(r"第[一二两三四五六七八九十\d]+[个条页张集首篇项]|最后一?[个条页张集首篇项]", s)) or not norm(typing) or norm(typing) not in norm(s)


# 发消息、发评论：同一句发两遍，对方真的会收到两条
_SENDS = re.compile(r"回复|回他|回她|回一?[句个]|发|告诉|跟.{1,10}说|评论|留言|弹幕")
_TWICE = re.compile(r"[两二三四五六七八九十几\d][遍次条]|再发|重发|重新发|又发|刷屏|多发")
_NOT_CLAIM = re.compile(r"[？?]|没|不|找不到|哪")
# 一步都没做却说做成了：“打开了”“发出去了”。说现状的（已经开着、正在播）不算
_CLAIMED = re.compile(r"(?:打开|开|切|回|点|关|发|送|输|填|写|放大|缩小|收起?|删|建|移|挪|复制|粘贴|存|搜|播|停|弄|搞|处理|办|改|选|装|翻)[^，,。]{0,6}了|搞定|完成")
# “好的，正在退出 CC Switch。”：说得像在做，其实一步没做，跟说“退出了”一样是空话
_DOING = re.compile(r"(?:正在|这就|马上|现在就)(?:帮你|给你|为你)?(?:把.{1,14})?(?:退出|关闭|关掉|打开(?!着)|启动|切换?到|弹出|推出|点击|双击|删除?|卸载|安装|发送|保存|新建|移动)")
_STATE = re.compile(r"已经|本来|早就|一直|正在|正[开放播]|在播|开着|就在|现在就?是")
_ORDER = re.compile(r"开|切|关|点|退|弹|双击|发|输入|填|写|放大|缩小|收|删|建|移|挪|复制|粘贴|保存|搜|找|播|放|停|改|选|装|翻|滚|进|回到|去|弄")
# 做完必须亲眼看过结果才能说成了的事：发错人、删错东西、建错地方，光凭“按过键了”说不准
_MUST_SEE = re.compile(r"发给|发送|发到|发条|发个|回复|提交|发布|删|清空|保存|存[到成为]|新建|建[一个]|重命名|改名|移动?到|挪到|复制到|放到.{1,12}(?:里|盘|文件夹)|安装|卸载|填")
# ---- 不能毁掉用户原有的内容：记事本、Word 会自动恢复上次的文件，“打开记事本写句话”不能写进、更不能盖掉那份旧文件
_EDITOR = re.compile(r"notepad|textedit|microsoft (?:word|powerpoint)|^(?:pages|numbers|keynote)|visual studio code|winword|\bwps|excel|powerpnt|typora|obsidian|sublime|markdown|wordpad|^et\.|^wpp\.|^code\.|cursor\.", re.I)
# Mac 上这些键是 Cmd 加，模型顺手写成 Ctrl 时改过来；终端里 Ctrl 有别的意思，不改
_CTRL_ON_MAC = frozenset("acvxzsnfwtlpbiuok")


def _mac_keys(keys, frame):
    if frame is None or not keys or keys[0] != "ctrl" or keys[-1] not in _CTRL_ON_MAC \
            or any(k not in ("ctrl", "shift") for k in keys[:-1]) or re.search(r"terminal|iterm|终端|warp|ghostty", frame.process_name or "", re.I):
        return keys
    return ("cmd", *keys[1:])


_BLANK = re.compile(r"^\W*(?:无标题|未命名|untitled|新建|文档\s?\d|document\s?\d|演示文稿\s?\d|presentation\s?\d|工作簿\s?\d|book\s?\d)", re.I)
_DIALOG = re.compile(r"^(?:另存为|存储|保存|打开|选择|浏览|前往|save|open|browse|select)", re.I)
_REPLACE = re.compile(r"全部|全选|清空|替换|重写|重新写|改成|改为|换成|覆盖|删|都不要|从头")
_SAVE = re.compile(r"存|save", re.I)
_WANT_FILE = re.compile(r"存|save|放[到在进]|文件|文档|建[一个份]|[做写]一?[个份篇]", re.I)
_SAVE_AS = re.compile(r"存(?:到|在|进|为|成)|另存|文件名|名字?叫|命名|起名|取名")
_THIS_DOC = re.compile(r"这[个份篇里页]|当前|光标|接着|继续|后面|末尾|最后|开头|前面|原来的|上次")
_PATH = re.compile(r"^\s*(?:[A-Za-z]:[\\/]|(?:~|/(?:Users|Volumes|home|tmp|private|var))/)")
_WINDOW_BUTTON = re.compile(r"\s*(?:最小化|最大化|还原|向下还原|minimi[sz]e|maximi[sz]e|restore)", re.I)
_OPEN_ITEM = re.compile(r"(?:点开|打开|点一?下|点击|进|看).{0,12}(?:第.{1,3}[个条篇]|结果|链接)|(?:第.{1,3}[个条篇]|结果|链接).{0,6}(?:点开|打开|点一?下|点进去)")
# 点了会换一页的东西：点完得等新页面出来，才知道点没点中
_GOES_IN = re.compile(r"视频|文章|帖子|笔记|链接|结果|商品|直播|电影|电视剧|番|节目|新闻|歌|作品|课|第.{1,3}[个条篇集]|点开|点进|(?<![加放填写装塞])进去|想看|要看|想听|要听")
_WRITING = re.compile(r"文档|表格|编辑|写文章|草稿|邮箱|邮件|mail|docs|sheets|会议|meet|问卷|考试", re.I)     # 关掉可能丢东西的网页：不顺手关
STILL_ROUNDS = 4       # 连着这么多轮都没动静才放弃（中间每次都要换办法）
PAGE_WAIT_S, LOOK_WAIT_S = 3.0, 1.2      # 等换页 / 等画面有动静，最多这么久
REST_S = 0.6           # 要点的点下去以后，再听模型说这么久（多半是一句 done），还没说完就不等了
SOUGHT_S = 120.0       # 刚搜完，这么久以内“那重庆呢”“换成雨衣”说的是接着搜
_GO_BUTTON = re.compile(r"搜索?|搜一下|百度一下|查找|查询|检索|search|go", re.I)
_OWN_BOX = re.compile(r"地址和搜索|地址栏|搜索或输入|网址|在此页面|address|search or (?:type|enter)|omnibox|find in page", re.I)      # 浏览器自己的框
SPOT_S = 60.0          # 刚滚过的那一块，这么久以内接着说“往上”还是滚它
NAME_WAIT_S = 0.8      # 只念了个名字、页面还没认完：最多等这么久
_ONLY_OPEN = re.compile(r"(?:请|麻烦|帮我|给我)*(?:点开|打开|点一?下|点击|点)(?:一下)?(?:那个|这个|搜索)?(?:的)?第.{1,3}[个条篇](?:搜索)?(?:结果|链接|网页|文章|视频)?(?:吧|看看)?[。.!！]?")
_ONLY_GO = re.compile(r"(?:请|麻烦|帮我|给我)*(?:切到|切换到|切回|回到)(?!.*(?:然后|再|点|搜|打开|看|写|输入|关|播))[^，,。；;]{1,30}[。.!！]?")
_TURN_PAGE = {"back": "退不了，前面没有页面了。", "forward": "后面没有页面了。"}   # 按了却没动静时照实说
_LOADING = re.compile(r"(?:还在|正在|没)加载|还没(?:加载|打开|出来|显示)|没加载|加载中|空白|转圈")
OPEN_SETTLE_S = 2.5            # 打开软件后，最多等它多久跑到最前面，才接着打字
_WORKED = re.compile(r"成功|已(?:添加|加入|保存|存储|提交|复制|收藏|关注|导出|完成|更新|创建|安装)|开始下载|saved|copied|added|success", re.I)
_FAILED = re.compile(r"失败|请先|请选择|请输入|不能|无法|出错|错误|未成功|没有成功|not |fail|error", re.I)
SEEK_STEP = 3         # 找东西时一小段翻几格
_SEEKS = re.compile(r"(?:点开|打开|点进|点击|(?<![一有几])点(?!看)|找到?一?下?|找出|进入?|播放|选择?)(?:一下)?(?:那个|这个)?([^，,。！!？?\s]{2,20}?)(?:那个|这个|吧|呗|啊|呀|给我)?(?:$|[，,。！!？?\s])")      # 他要找的那个名字
_ABOUT_TO = re.compile(r"我(?:打算|准备|这就|马上|先)|先(?:点|打开|去点|按)|(?:点开|打开)「|(?:需要|得|要)走?.{0,4}菜单|点(?:一下)?(?:顶|左|右|上|下)[部面边上]")      # 光说不做
_CANT_SEE = re.compile(r"没看[到见]|看不[到见清]|没找[到着]|找不[到着]|没有看到|截图|画面里没|屏幕上没|你(?:说|指)的?(?:是)?(?:哪|什么)|是哪一?[个张款]|要哪一?[个张款]|哪个[？?]")
_GIVES_UP = re.compile(_CANT_SEE.pattern + r"|没有|不够|凑不|不行|[办做弄]不[了到成]|没法|没办法|超了")
_ASKING = re.compile(r"[吗呢？?]|什么|怎么|有没有|哪|多少|几[个点]|觉得|为啥")      # 他在问，不是让办事
# “打开插入菜单了，请选择表格”：走到一半就停下、剩下的叫用户自己点。要用户本人做的（密码、扫码、付款）不算
_HALFWAY = re.compile(r"请(?:你)?(?:再|手动|自己|继续)?(?:选|点|挑|找)|看看(?:有没有|里面|.{0,8}(?:选项|在哪))|我再(?:看看|找找|试)|接下来(?:再|就|请)?")
_ONLY_HE_CAN = re.compile(r"密码|验证码|扫码|二维码|付款|支付|登录|指纹|人脸|确认|权限|哪[个一种些]|[？?]")
# 点一下就成、再点一下就取消的
_TAP = re.compile(r"(?:点(?:一?个|一下)?赞|关注|举(?:一?个|一下)?手)")
_N_CN = r"[两俩二三四五六七八九十百几\d]"
_ON_PURPOSE = re.compile(rf"来回|反复|轮流|轮着|一直|连续|不停|连点|{_N_CN}+\s*[次遍下回]")      # 他自己要来回点的
# 要好几份（“加五份”，不是“第五个”）：加了一件提示一闪就没，画面跟没加一样，再点是对的
_SOME = re.compile(rf"(?:加|减|来|要|买|点|按|翻|添|调)[^，。,.第]{{0,8}}{_N_CN}\s*[份个件瓶杯包张只盒斤箱袋颗本双页级格档]|多[点加按来买]|再[点加按来]")
_OPENS_NAMED = re.compile(r"(?:帮我|给我|请)?(?:打开|点开)(?:一下)?(?!第|这个|那个|它)(.{2,24}?)(?:这个|那个)?(?:文件夹?|图片|文档)?[吧啊呀。.!！]*")
# 要挑几样：“挑两件”“选三个”。“第三个”不是
_HOW_MANY = re.compile(r"(?:挑|选|勾|加|拿)[^，。,.第]{0,5}?([两二三四五六七八九2-9])\s*[个件样张本门首双支款]")
_MANY = "零一二三四五六七八九0123456789"
# 本来就要一下一下点过去的按钮
_STEPS = re.compile(r"[+＋\-－−>＞<＜›‹]|(?:下|上|后|前)一?(?:页|步|张|章|节|题|个|条|月|天|周|级)|加|减|增加|减少|更多")
_NO_TWICE = re.compile(_TAP.pattern + r"|收藏|投(?:一?个|两个)?币|(?:视频|语音)(?:电话|通话)|打(?:一?个|一下)?(?:视频|电话|语音)")
# 往前 / 往后挪一格：动了一下就是办完了，看着新画面再点又多挪一格
_STEP = re.compile(r"(?:帮我|给我|请|麻烦|切到?|切换到?|换到?|跳到?|播放?|放|看|去|到|点|翻到?|来|\s)*(?:下|上)一?(?:集|首|曲|个视频|条|张|页|章|节|题|步|封|期|关|话|回)(?:吧|啊|呀)?[。.!！]*")
# 他明说了一路点下去：同一个窗口里的“下一步”不用每页都去问模型。要他自己拿主意的页面（协议、密码、付款、捆绑、报错）还是交给模型
_ALL_NEXT = re.compile(r"一路(?:往下|点|下一步|继续|默认|到底)|一直(?:往下)?(?:点|下一步|继续|默认)|(?:全部?|都)(?:选|用|按|点)?(?:默认|下一步)|next到底", re.I)
_NEXT = re.compile(r"(?:下一步|继续|安装|立即安装|开始安装|完成|next|continue|install|finish)(?:\([a-z]\))?[>›»]?", re.I)
_LAST = re.compile(r"完成|finish", re.I)
_MILD = frozenset(("confirm", "cancel", "close"))      # 屏幕上有这几类字，不妨碍替他按“确定”
_MINE_TO_SAY = re.compile(r"协议|许可|同意|条款|隐私|密码|口令|购买|付款|支付|试用|激活|序列号|推荐|捆绑|附加|赠送|请输入|请选择|必填|错误|失败|警告|无法|覆盖|删除|卸载|重启|"
                          r"licen[sc]e|agree|terms|privacy|password|purchase|trial|serial|error|fail|warning|overwrite|remove|restart", re.I)
_BUSY = re.compile(r"正在|请稍候|请稍等|安装中|剩余|installing|please wait|copying", re.I)
# 只让点一下、点完就没别的事的话：点中了、画面也动了就是办完，不用再问一遍模型（多等几秒，还可能又点一次）
_ONE_CLICK = re.compile(r"(?:请|麻烦|你|帮我|给我|就|呃|嗯|，|,|\s)*(?P<how>点(?:一下|一点|开|进|击|选|中)?|按(?:一下|下)?|选中?|打开|进)"
                        r"(?!.*(?:然后|再|；|;|[，,].*(?:点|开|按|切|看|写|放|说|告诉|别|不)|里的|里面|菜单|下面的|搜|输入|填|写|发|关|删|买|加|直到|几[下次]|[两二三四五六七八九十\d]+[下次遍]))[^？?]{1,24}")
# 指的是前面说过的、他自己知道的：光看这张图定不了，要连着最近的话一起问
_FROM_BEFORE = re.compile(r"它|他|她|刚才|刚刚|上次|之前|另外|另一|别的|还是|不是|不对|我的|平时|常用|这个$|那个$|空格|回车|键|不[要用]")
_NOT_A_CLICK = re.compile(r"点(?:一?下|一?个|一?点)?(?:完|评|外卖|餐|单|菜|歌|名|杯|份|[^，。]{0,2}(?:奶茶|咖啡|吃的|喝的))")      # 点外卖、点完了告诉我
_GOING_IN = ("打开", "点开", "进", "点进")      # 要的是打开它，不只是点一下
_BY_LOOKS = re.compile(r"第[一二两三四五六七八九十\d]+|最[左右上下前后]|[左右]数|图标|那个|这个|[圆方三]角?[形块圈]")     # 说的是样子和位置，不是名字
_WHICH_ONE = re.compile(r"第[一二两三四五六七八九十\d]+|最[左右上下前后]|[左右]数|倒数|旁边|[左右上下]边")
_THAT_ONE = re.compile(r"(?:打开|点开|点进|进)(?:一下)?(?:.*(?:那个|这个|那条|这条)|最(?!近|新版|小化|大化))")
RETRY_ON = "用户在说上次没做对。错在哪你已经想过了：不要再写 think，也不要重复上面做过的步骤，直接做下一步。"
_SEARCHY = re.compile(r"搜|查找|地址|网址|提问|search|find|address|url|ask", re.I)     # 带联想词的搜索框也叫 combobox，但它是用来打字的
NOTHING_DONE = "这个没弄成，我没找准是哪一个。它叫什么名字，或者在屏幕哪个位置？"      # 用户开口要的事，绝不能回一句“没有需要执行的操作”；问一句他好接的
NOTHING_S = 15.0       # 试过两轮、这么久了一步都没做成：别闷着耗，停下来问他。平时就慢的模型按它自己的快慢放宽
ONLY_COMMANDS = ("[上一轮写的不是命令，一步都没有执行。这一轮直接写命令，每行一条，第一个词就是命令，例如 go T2 / open \"https://search.bilibili.com/all?keyword=词\" / "
                 "click 250 80 \"目标上的字\" / done \"一句话\"。不要写解释，不要写标签，不要抄这些方括号里的话]")
WRITE_LINE = re.compile(r"^\s*(?:[-*]\s+|\d+[.)]\s+)?(?:click|double|pick|drag|type|press|open|focus|go|close|minimize|maximize|restore|scroll|move|find|code|(?:left|right)\s+w\d)\b", re.I)

TAB_MIN_SCORE = 0.5
TAB_MARGIN = 0.12


def best_tab(query: str, elements) -> Tuple[Optional[object], float, float]:
    scored = sorted(((tab_score(query, e.name), e) for e in elements if e.role == "tab"),
                    key=lambda x: -x[0])
    if not scored:
        return None, 0.0, 0.0
    top, e = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    return e, top, second


MEDIA_POLL_S = 1.2       # 点击后等待媒体开始播放的最长时间（比再看一轮截图便宜得多）
MEDIA_POLL_STEP = 0.15


@dataclass
class _MediaGoal:
    intent: str                     # play / resume / pause
    proc: str                       # 前台进程（匹配 SMTC 会话与音频会话）
    was_playing: bool               # 开始时是否在播
    baseline_title: Optional[str]   # 开始时在播的 SMTC 标题


def _media_hint(proc: str) -> str:
    from .media import _hint
    return _hint(proc).lower()


@dataclass
class RunReport:
    text: str
    mode: str
    route: str = ""                  # instant / planner / act / none
    results: List[ActionResult] = field(default_factory=list)
    spoken: List[str] = field(default_factory=list)
    done: Optional[str] = None
    errors: List[str] = field(default_factory=list)
    parse_errors: List[List[str]] = field(default_factory=list)
    dropped: List[str] = field(default_factory=list)   # 截断丢弃的残行
    truncated: bool = False
    stopped: bool = False            # 急停
    diverged: bool = False           # 流式分片前缀分叉，已中止
    rounds: int = 0
    timing: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)     # 各高阶工具的结构化附加结果（matched / candidates / upload …）

    @property
    def ok(self) -> bool:
        return not self.errors and not self.stopped and all(r.ok for r in self.results)

    def counts(self) -> dict:
        c: dict = {}
        for r in self.results:
            c[r.status] = c.get(r.status, 0) + 1
        return c

    def summary(self) -> str:
        """给语音反馈用的一句话。"""
        if self.stopped:
            return "已急停，后面的操作都没有执行。"
        if self.errors and not self.results:
            return "没做成：" + self.errors[0][:60]
        c = self.counts()
        writes = [r for r in self.results if r.command.is_write]
        parts = []
        if self.mode == ExecutionMode.DRY_RUN.value and writes:
            parts.append(f"演练模式，将执行 {len(writes)} 步，实际没有操作")
        elif c.get("executed"):
            parts.append(f"已执行 {c['executed']} 步")
        blocked = c.get("blocked", 0) + c.get("denied", 0)
        if blocked:
            parts.append(f"{blocked} 步没有确认，没做")
        if c.get("error"):
            parts.append(f"{c['error']} 步出错")
        if self.done:
            parts.insert(0, self.done)
        if not parts:
            parts.append(NOTHING_DONE if writes and self.mode != ExecutionMode.DRY_RUN.value or not self.spoken else "")
        return "，".join(p for p in parts if p) + ("。" if parts and parts[-1] and parts[-1][-1] != "？" else "")

    def to_dict(self) -> dict:
        return {"text": self.text, "mode": self.mode, "route": self.route, "ok": self.ok, "rounds": self.rounds,
                "done": self.done, "spoken": self.spoken, "results": [r.to_dict() for r in self.results],
                "counts": self.counts(), "errors": self.errors, "parse_errors": self.parse_errors,
                "dropped": self.dropped, "truncated": self.truncated, "stopped": self.stopped,
                "diverged": self.diverged, "timing": self.timing, "summary": self.summary(), **self.extra}


def _norm_name(s: str) -> str:
    return re.sub(r"[\W_]+", "", str(s or "")).lower()


def _bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else ({s} if s else set())


def uia_match(task: str, elements: ElementTable):
    """指令与元素表控件名的匹配度 → (最高分 0–1, 元素或 None)。
    控件名（≥2 个字符）整体出现在指令里记 1.0；否则按控件名的二元组被指令覆盖的比例打分；英文按整词覆盖比例。
    单字符控件名（“X”“+”）太含糊，不参与。纯函数，微秒级。"""
    t = _norm_name(task)
    t_words = set(re.findall(r"[a-z0-9]+", str(task or "").lower()))
    t_grams = _bigrams(t)
    best, best_el = 0.0, None
    for e in elements:
        n = _norm_name(e.name)
        if len(n) < 2 or not e.enabled:
            continue
        if n in t:
            score = 1.0
        else:
            words = re.findall(r"[a-z0-9]+", e.name.lower())
            if words and all(w.isascii() for w in words):
                score = sum(w in t_words for w in words) / len(words)
            else:
                g = _bigrams(n)
                score = len(g & t_grams) / len(g) if g else 0.0
        if score > best:
            best, best_el = score, e
    return best, best_el


CLICK_ACTIONS = {
    "click": "click", "left": "click", "single": "click", "点击": "click", "单击": "click",
    "double": "double", "double_click": "double", "dblclick": "double", "双击": "double",
    "right": "right", "right_click": "right", "context": "right", "右键": "right",
    "focus": "focus", "聚焦": "focus",
}
CLICK_ACTION_NAMES = ("click", "double", "right", "focus")
CLICK_ACTION_LABELS = {"click": "点击", "double": "双击", "right": "右键点击", "focus": "聚焦"}
_ROLE_WORDS = (
    (("输入框", "文本框", "编辑框", "搜索框", "输入栏", "textbox", "text box", "input", "edit", "field", "searchbox"),
     ("edit", "textbox", "text", "searchbox", "search", "combobox", "textfield", "input")),
    (("按钮", "button"), ("button", "splitbutton")),
    (("复选框", "勾选框", "checkbox"), ("checkbox",)),
    (("单选", "radio"), ("radio", "radiobutton")),
    (("链接", "link"), ("link", "hyperlink")),
    (("下拉框", "下拉", "combobox", "dropdown"), ("combobox",)),
    (("标签页", "tab"), ("tab", "tabitem")),
    (("菜单", "menu"), ("menuitem", "menu")),
)


# 纯文字/图片节点（UIA Text 补充候选等）与真正可交互控件同分或接近时，让位给交互控件
PASSIVE_PENALTY = 0.15
# click_element 点中输入框后、打字前等焦点落稳（replace 时还要再等一下才 ctrl+a，避免把全选发到旧焦点）
FOCUS_SETTLE_S = 0.08
REPLACE_SETTLE_S = 0.12


def _is_passive(e: UIElement) -> bool:
    return (e.role or "").lower() in PASSIVE_ROLES


def prefer_interactive(ranked):
    """[(分数, 元素)] 重新排序：纯文字/图片节点扣 PASSIVE_PENALTY 再比较，分数本身不改。"""
    return sorted(ranked, key=lambda it: (-(it[0] - (PASSIVE_PENALTY if _is_passive(it[1]) else 0.0)), it[1].id))


def element_card(e: UIElement, score: Optional[float] = None, how: str = "",
                 size: Optional[tuple] = None, include_coords: bool = False) -> dict:
    """候选控件卡片；给了屏幕尺寸 size=(w, h) 时附带中心点归一化坐标 at=[x, y]（norm1000）。"""
    card = {"id": e.id, "ref": f"#{e.id}", "role": e.role, "name": e.name}
    if score is not None:
        card["score"] = round(float(score), 3)
    if how:
        card["match"] = how
    if include_coords and size and size[0] > 1 and size[1] > 1:
        cx, cy = e.center
        card["at"] = list(px_to_norm1000(cx, cy, size[0], size[1]))
    return card


def visible_candidates(elements: ElementTable, limit: int = 5, size: Optional[tuple] = None,
                       interactive_first: bool = False, include_coords: bool = False) -> List[dict]:
    """前 N 个可见、可用、非敏感控件（敏感控件已被 ElementTable 过滤）；具名控件优先，
    interactive_first=True 时纯文字/图片节点再往后排。"""
    usable = [e for e in elements if e.enabled]
    named = [e for e in usable if (e.name or "").strip()]
    rest = [e for e in usable if not (e.name or "").strip()]
    order = named + rest
    if interactive_first:
        order = [e for e in order if not _is_passive(e)] + [e for e in order if _is_passive(e)]
    return [element_card(e, size=size, include_coords=include_coords) for e in order[:limit]]


# 低于此分且不是控件名的精确子串命中时，match_element 拒绝点击（防瞎点）
MIN_MATCH_SCORE = 0.45


def _strong_name_hit(query: str, e: UIElement) -> bool:
    """查询与控件名互为子串（规范化后、≥2 字）才算强命中；只沾几个二元组的不算。"""
    qn, n = _norm_name(query), _norm_name(e.name)
    return len(qn) >= 2 and len(n) >= 2 and (qn in n or n in qn)


def match_element(query: str, elements: ElementTable, prefer_input: bool = False):
    """控件名 → (元素或 None, 分数, 命中方式, 排序后的候选 [(分数, 元素)])。

    顺序：#编号直达 → model_adapter.rank_candidate_elements 中英文相似度 → 宽松子串 → 角色词兜底（“输入框”“按钮”）。
    只会返回可用、非敏感控件。prefer_input=True（随后要打字）时，候选里只要有输入框就优先输入框。"""
    q = str(query or "").strip()
    m = re.fullmatch(r"#\s*(\d+)", q)
    if m:
        e = elements.get(int(m.group(1)))
        if e is not None and e.enabled and not e.sensitive:
            return e, 1.0, "id", [(1.0, e)]
        return None, 0.0, "id", []
    ranked = prefer_interactive(model_adapter.rank_candidate_elements(q, elements, limit=8))[:5]
    if ranked:
        best_score, best = ranked[0]
        if prefer_input and not best.is_input:  # 随后要打字：候选里有输入框就选它（往按钮里打字毫无意义）
            alt = next(((sc, e) for sc, e in ranked if e.is_input), None)
            if alt is not None:
                best_score, best = alt
        if best_score >= MIN_MATCH_SCORE or _strong_name_hit(q, best):
            return best, best_score, "rank", ranked
        # 低置信度：宁可不点也不瞎点错控件。先看有没有宽松子串命中，否则把候选交回调用方（看 SoM 编号图后用 #N 精准点）
        weak = (best_score, ranked)
    else:
        weak = None
    qn = _norm_name(q)
    loose = []
    if len(qn) >= 2:  # 单个字太含糊，不做子串猜测
        for e in elements:
            n = _norm_name(e.name)
            if not e.enabled or not n:
                continue
            if qn in n or (len(n) >= 2 and n in qn):
                loose.append((round(min(len(qn), len(n)) / max(len(qn), len(n)), 3), e))
    if loose:
        loose = prefer_interactive(loose)
        if prefer_input:
            loose.sort(key=lambda it: (not it[1].is_input, -it[0], it[1].id))
        return loose[0][1], loose[0][0], "substring", loose[:5]
    # 角色词兜底只认“几乎只说了角色”的查询（“输入框”“那个按钮”），绝不让“不存在的按钮xyz”随便点中某个按钮；
    # 输入框取第一个，其余角色只有唯一一个同类控件时才选中，多个时交给调用方从 candidates 里挑
    low = q.lower()
    for words, roles in _ROLE_WORDS:
        hit_words = [w for w in words if w in low]
        if not hit_words:
            continue
        rest = low
        for w in sorted(hit_words, key=len, reverse=True):
            rest = rest.replace(w, " ")
        rest = re.sub(r"[\W_]+|这个|那个|一个|的|the|an?\b", "", rest)
        if rest:
            continue
        hits = [e for e in elements if e.enabled and e.role.lower() in roles]
        if hits and (len(hits) == 1 or "edit" in roles):
            return hits[0], 0.3, "role", [(0.3, e) for e in hits[:5]]
        return None, 0.0, "role-ambiguous", [(0.3, e) for e in hits[:5]]
    if weak is not None:
        return None, weak[0], "low-confidence", weak[1]
    return None, 0.0, "none", []


HANDOFF_NEXT = "请直接使用 desktop_click_element / desktop_act / desktop_observe 完成操作，无需配置额外 API Key"
HANDOFF_HINT = ("interactive 里已是当前窗口前 8 个可交互控件（#编号 + norm1000 坐标）：能对上就直接 "
                "desktop_click_element(query=\"#N\")；对不上再调 desktop_observe(image=true, annotate=true) 看 SoM 编号图后按 #N 点，"
                "不要盲猜像素坐标")


_TO_COMMENTS = re.compile(r"(?:帮我|给我|我想|我要)?(?:往下|向下|下面)?(?:滚|翻|拉|滑|划|去|跳|到)*(?:到|去)?(?:看看?|看一?下|瞧瞧)?(?:下面)?(?:的)?评论(?:区|部分)?(?:那里|那儿)?(?:看看|看一?下)?")
_COMMENT_HEAD = re.compile(r"(?:全部|精选|热门|最新)?评论(?:区)?\s*[（(]?\s*[\d.,万+]*\s*[）)]?|[\d.,万+]+\s*条?评论")
_COMMENT_BOX = re.compile(r"善语结善缘|发表(?:你的)?评论|写(?:下|条)?(?:你的)?评论|说点什么|留下你的(?:精彩)?评论|登录后(?:查看|发表).{0,10}评论|友善(?:的)?评论|发一?条(?:友善的)?评论")


_COUNTED = re.compile(r"第([一二两三四五六七八九十]|\d{1,2})[个条款项张](?!.{0,2}(?:标签|窗口|桌面|网页|页面))")
# 要点的是“那个……”，或者明说了点、按、选
_POINTS_AT = re.compile(r"(?:请|麻烦|你|帮我|给我|就|把|我要|我想|，|,|\s)*(?:(?P<how>点(?:一下|开|击|进|选)?|按(?:一下|下)?|选中?|勾选?)|打开|进入?|看看?|播放)(?:一下)?(?P<that>那个|这个|那一?[条款张]|这一?[条款张])?(?P<name>[^，,。；;]{0,16})")

# “点进去”“进里面看看”“进到仓库里”：指着眼前的东西要进去。放进去、填进去、进不去，说的不是这个
_GO_IN = re.compile(r"(?<![放写填加塞吸拖装传存输倒插贴算混掉怎])(?:进去|进来)(?!以后|之后|的|了|过|不)|进一下|往里(?:点|走|进|去)|[进到](?:到|入)?(?:[这那]个?)?(?:里(?:面|头|边)?)(?:去|看|瞧|瞅|来|$)|进(?:到|入)?(?:这个|那个|这|那)(?:$|里|看|瞧|瞅)|"
                    r"[看瞧瞅瞄](?:看|瞧|瞅|一?眼|一下)?里(?:面|头|边)儿?(?:有|是|写|的内容|$)|进到?(?P<name>[^，,。；;这那里去来]{1,12})里(?:面|头|边)?(?:去)?$")


_PERSON = re.compile(r"姓名|名字|昵称|称呼|^(?:your|full|first)?name")      # “名字叫夕阳”说的是人名，不是“公司名称”
# 填表那句话里不带内容的字：剩下的都填进去了，才算没别的事
_FILLING = re.compile(r"帮我|给我|麻烦|一下|这个|那个|这张|这份|表单|表格|输入框|填写|填成|填到|填上|填入|填进|输入|录入|写上|写入|写进|写成|打上|打进|改成|改为|名字|姓名|叫做|就是|里面|上面|直接|[请你我把将在往填写打框栏里表叫是为就吧啊呀的了和跟也呢嘛去]")


def _just_names(said: str, label: str) -> bool:
    """他只念了一个按钮的名字（“提交”“帮我提交一下”），点的正好就写着这几个字。"""
    flat = lambda s: re.sub(r"[\W_]+", "", str(s or "").lower())      # noqa: E731
    name = flat(label)
    return len(name) >= 2 and re.sub(r"^(?:请|麻烦|你|帮我|给我|就|那就|直接)+|(?:一下|吧|啊|呀|了)+$", "", flat(said)) == name


def _said_now(text: str) -> str:
    return text.rsplit("当前用户要求：", 1)[-1].strip()


def _just_points(said: str) -> bool:
    """“点右上角的齿轮”：只要点一样看得见的东西，别的都不用想。打开、选中、付款这些不算：要想清楚的照平常问。"""
    said = said.rstrip("。.!！吧啊呀 ")
    m = _ONE_CLICK.fullmatch(said)
    return m is not None and m["how"].startswith(("点", "按")) and m["how"] not in _GOING_IN and not (_FROM_BEFORE.search(said) or _ONLY_HE_CAN.search(said) or _TAP.search(said) or _NOT_A_CLICK.search(said) or longjob.chases(said))


# 没有按键权限也能办的：问个事、打开个东西
_NO_HANDS = re.compile(r"[吗呢么？?]\s*$|什么|怎么|为什么|为啥|哪|谁|多少|几[点个号]|是不是|有没有|看看|讲讲|说说|介绍|总结|解释|意思|告诉我|打开|启动|运行")
_FREE = SCENE_VERBS | PLACE_VERBS | {"open", "office"}      # 不靠按键、鼠标的：打开东西、摆窗口；没给权限也许照样能成，成不成看结果

_LOOK_KEYS = frozenset({"pageup", "pagedown", "up", "down", "home", "end", "ctrl+home", "ctrl+end", "cmd+up", "cmd+down", "ctrl+tab", "ctrl+shift+tab", "win+d", "f11", "ctrl+left", "ctrl+right", "ctrl+up", "ctrl+down", "win+tab",
                        "ctrl+=", "ctrl+-", "ctrl+0", "cmd+=", "cmd+-", "cmd+0"})
_A_SEARCH = re.compile(r"[?&](?:q|wd|word|query|keyword|search\w*|k)=|/search|search\?", re.I)


def _gentle(cmd: ActionCommand) -> bool:
    """看得见、退得回的一步：翻页、切窗口、切标签、打开个东西。没把握是不是对它说的时候，只许做这些；打字、点击、搜索、关掉都不算。"""
    if cmd.verb == "press":
        return "+".join(cmd.keys or ()).lower() in _LOOK_KEYS
    return cmd.verb in ("scroll", "move") or cmd.verb in _FREE - {"close", "quit", "office"} and not (cmd.verb == "open" and _A_SEARCH.search(cmd.text or ""))


STOP_HOLD_S = 10.0     # 别的 agent 连着发指令时，急停要管住紧跟着的几步；用户自己又开口说话，立刻就不算了


_NO_LIST = "没选成，点开没看到选项"


class _Stop(Exception):
    """急停：中止本次运行余下的全部动作。"""


class _ShutOut(_Stop):
    """系统不让按键、点鼠标：这一句后面的都不用试了。"""


def _scene_hint(frame: ScreenFrame) -> str:
    from .instant import _is_file_manager, _is_browser
    proc, title = frame.process_name or "", frame.window_title or ""
    if _is_file_manager(proc, title) or "#32770" in (proc + " " + title).lower():
        return "当前处于文件管理器/文件窗口：优先判断为本地文件或文件夹，在当前窗口搜索、筛选或打开。"
    if _is_browser(proc, title):
        return "当前处于浏览器：优先判断为网页、网站或在线内容，可打开网址或搜索。"
    return "当前未打开文件管理器：优先考虑网站或在线内容，在写作或聊天界面也可能是文章或消息，请结合屏幕判断。"


# “退出预览”“退出编辑”“退出会议”：多半是眼前这个软件里的一种状态，不是要退掉叫“预览”“文本编辑”“腾讯会议”的软件
_A_MODE = re.compile(r"(?:打印)?预览|编辑|会议|设置|查找|搜索|通话|电话|游戏|直播|翻译|阅读|放映|朗读|录音|录屏|截图")
LAST_LOOK_S = 0.06      # 核对花了这么久以上，点之前再看一眼
LOOKS = 3               # 连着看几次都对不上，就不做了
_MOVIE = re.compile(r"视频|画面|播放|直播|动图|封面|video|player|live|gif", re.I)      # 本来就一直在动的东西
_TITLE_NOISE = re.compile(r"[(（\[【][^)）\]】]{0,6}[)）\]】]|\d+[:%]\d*|[\W_]+")      # 标题自己会跳的：未读条数、播放到几分几秒、没保存的星号
_TURNS = re.compile(r"下一|上一|继续|next|continue", re.I)      # 每一页都有的按钮
YIELD_MS, YIELD_BACK_MS, YIELD_MOST_S = 400, 1200, 30.0      # 刚动过键鼠算“他在用”；停手多久接着做；最多等多久
YIELD_FIRST_S = 8.0      # 一步都还没做成时最多等这么久：没有做到一半的东西，不值得让他干等半分钟


class Named:
    """只知道是哪个程序。"""

    def __init__(self, process: str):
        self.process = process


FULL_TTL_S = 3 * 3600      # 看一部电影那么久
_FULL = re.compile(r"全屏|视频放大|放大视频|full ?screen", re.I)
_NOT_FULL = re.compile(r"退出|取消|不要|别|关|不用|结束|exit|leave", re.I)
_JUST_OUT = re.compile(r"(?:好了?|行了?|嗯|看完了?|可以了?|那|帮我|给我|你|先|就|快|再|[，,\s])*(?:退(?:出|一下|了|回来|回去)(?:来|去)?|出来|[缩变]回(?:去|来)|exit)(?:一下|吧|了|啊|呀|呗|啦|[。.!！\s])*", re.I)


class DesktopRunner:
    def __init__(self, backend: DesktopBackend, planner=None, mode=ExecutionMode.DRY_RUN,
                 confirm: Optional[ConfirmFn] = None, voice: Optional["CangjieVoiceBridge"] = None,
                 instant: bool = True, max_rounds: Optional[int] = None, gate: Optional[ChangeGate] = None,
                 log: Optional[Callable[[str], None]] = None, max_history: int = DEFAULT_MAX_HISTORY,
                 text_first: str = "auto", text_first_threshold: float = TEXT_FIRST_THRESHOLD,
                 cursor=None, prefs_store=None,
                 input_guard_ms: Optional[int] = None, frame_cache_ms: Optional[float] = None,
                 prefetch: Optional[bool] = None):
        self.backend = backend
        self.planner = planner
        self.mode = ExecutionMode.parse(mode)
        self.confirm = confirm
        self.voice = voice
        self.router = InstantRouter() if instant else None
        # 系统媒体会话（desktop.media.MediaControl）：有则让播放/暂停幂等、点开视频后按真实播放状态立即完成
        self.media = None
        self.web_paused_at = -1e9      # 上次替他把网页里的视频停下来是什么时候
        self.said_stopped_at = -1e9   # 上次说“停了”、其实没亲眼看见它停下来，是什么时候（静音的、一直是一张图的课件）
        self.web_behind = -1e9       # 上次替他停下后面那个视频（最前面是别的窗口）是什么时候
        self.web_still = False        # 上次停的那个视频，在放的时候画面也不动
        self.audible = None   # callable(进程名) → 是否真在出声（desktop.media.audible）；只作“在播”的正面证据
        self.media_poll_s = MEDIA_POLL_S
        self.page_wait_s, self.look_wait_s = PAGE_WAIT_S, LOOK_WAIT_S
        self._scene_lock = threading.Lock()
        self._scene_kept: Optional[tuple] = None  # (清单, 代际, 读取时刻, 当时的前台窗口)
        self._opener = ""    # 上次点开链接之前，浏览器停在哪一页（窗口标题）
        self.aimer = Aimer()   # 点之前找准位置，点完看有没有反应
        self._msg_ask: Optional[tuple] = None    # 发消息时问了一句，等他补：(时刻, 还差什么的消息, 候选名字)
        self._msg_draft: Optional[chat.Drafted] = None      # 写在输入框里、还没发的那条
        self._left: Optional[tuple] = None       # 模型写进聊天框、那次没发的：(时刻, 哪个软件, 开着的是谁, 那段字)
        self._chat: Optional[chat.Chat] = None   # 正在哪个聊天窗口里写
        self.talk_until = 0.0           # 他正开口说着话：倒数完也先等这句认出来（到这个时刻为止）
        self._msg_last: Optional[tuple] = None   # 刚发的那条：(时刻, 消息, 哪个软件, 他原话里说的是谁)
        self.last_opened: Tuple[float, str] = (-1e9, "")      # 刚打开的是什么：接着说“放到前面来”指的就是它
        self._stowed: List[int] = []      # 一起收起来的那些窗口：说“都放回来”时全放回来
        self._undone: Tuple[float, str, int] = (-1e9, "", 0)     # 上一件事是收起、切换窗口：说“撤回”等于说哪句、回到哪个窗口
        self._back_to = 0
        self._minimized = 0  # 刚按用户的话收起来的窗口：接着说“恢复窗口”时指的是它
        self._at_work: Optional["_Ctx"] = None      # run 里正办着的那一件
        self.unsure = False      # 这句没把握是不是对它说的，话里也听不出是什么吩咐（语音大脑每次 run 前设）：只做看得见、退得回的，见 _gentle
        self.retry = ""  # 用户在重复 / 纠正上一件事时，由语音大脑写明上次做了什么；非空时不走零模型捷径
        self.can_talk = False  # 语音大脑有对话通道时设为真：规划器遇到该聊的话输出 talk 交回去
        self.memory = ""       # 用户以前告诉它的事，供规划器参考
        self.finder = None     # callable(名字, 盘符) → [(路径, 是不是文件夹), …]：在硬盘里找，find 命令用
        self.office_run = office.run
        self.on_plan: Optional[Callable[[str, str], None]] = None   # 动手之前先报：准备做什么、会不会影响他手上的事
        self.on_step: Optional[Callable[[str, bool], None]] = None   # 每做一步报一声（几个字, 是不是还在进行），悬浮窗用；不设就不报
        self.which: Optional[tuple] = None      # 他这句里有个名字是改过字的：(名字, 要问他的话)。真要做收不回来的一步，先问，见 _cleared
        self.certain = ""      # 刚问过“是哪个”，他挑定的名字：一字不差才算
        self.hold_s: Optional[float] = None     # 收不回来的操作先停几秒（见 guard.py）；None = 不过这一关
        self.on_hold: Optional[Callable[[str, float], None]] = None      # 开始倒数（要做什么, 几秒）；结束时报 ("", 0)
        self.hang_up: Optional[Callable[[], None]] = None      # 模型还没回话时，把正等着的请求断开
        self.nothing_s = NOTHING_S
        self.gives_way = False     # 办到一半用户自己动了键鼠：让给他，停手后看了新画面再接着做
        self.keeps_watching = False      # 办事的时候一直看着屏幕（见 watch.py）
        self.watch: Optional[watching.ScreenWatch] = None
        self.cancel = threading.Event()  # 用户说“停”或改口了：做到一半也马上停手，后面的不再做
        self.dialogue: List[Tuple[str, str]] = []  # 最近几轮 (用户原话, 助手回复)，由语音大脑在每次 run 前更新
        self.max_rounds = max_rounds
        self.gate = gate or ChangeGate()
        self._log = log
        self.max_history = max(1, int(max_history))
        if input_guard_ms is None:
            try:
                raw_guard = os.environ.get("AV_INPUT_GUARD_MS", "")
                self.input_guard_ms = max(0, int(raw_guard)) if raw_guard.strip() else DEFAULT_INPUT_GUARD_MS
            except ValueError:
                self.input_guard_ms = DEFAULT_INPUT_GUARD_MS
        else:
            self.input_guard_ms = max(0, int(input_guard_ms))
        tf = str(text_first if text_first is not None else "auto").strip().lower()
        if tf in ("1", "true", "on", "yes"):
            tf = "always"
        elif tf in ("0", "false", "no", "none"):
            tf = "off"
        if tf not in TEXT_FIRST_MODES:
            raise ValueError(f"text_first 只能是 {'/'.join(TEXT_FIRST_MODES)}")
        self.text_first = tf
        self.text_first_threshold = float(text_first_threshold)
        if cursor is False:  # 显式关闭（如语音服务里的本地反射执行只发按键，不需要光标浮层）
            self.cursor = None
            self._owns_cursor = False
        elif cursor is not None:
            self.cursor: Optional[VirtualCursor] = cursor
            self._owns_cursor = False
        elif getattr(backend, "name", "") != "fake":
            self.cursor = VirtualCursor(CursorConfig.from_env(), native=True)
            self._owns_cursor = True
        else:
            self.cursor = None
            self._owns_cursor = False
        # 配置后台光标偏好热生效：runner 自己建的光标（或显式注入 prefs_store）每次操作前按配置文件签名同步
        self._prefs_store = prefs_store
        self._cursor_sig = self._cursor_signature() if (self._owns_cursor and prefs_store is None) else None
        # 热帧缓存：真实后端默认 1.2s（AV_FRAME_CACHE_MS），离线假后端默认关闭（测试里直接改假数据时不读到旧帧）
        is_fake = getattr(backend, "name", "") == "fake"
        if frame_cache_ms is not None:
            ttl = max(0.0, float(frame_cache_ms))
        else:
            ttl = 0.0 if is_fake else float(env_ttl_ms())
        self.frame_cache = FrameCache(self._observe_fresh, ttl_ms=ttl, validator=self._frame_still_valid)
        if prefetch is None:
            prefetch = (not is_fake) and (os.environ.get("AV_FRAME_PREFETCH", "1").strip().lower()
                                          not in ("0", "false", "no", "off"))
        self.prefetch = bool(prefetch)
        self._guess: Optional[_Guess] = None        # 提前问的那一份
        self._router = self.router      # 接着上一件事说时，外面会先把 router 拿掉；说的要是一个名字，还得用它去开
        self._desk = (-1e9, "", None)   # 刚切过桌面：什么时候、往哪边、从第几个来的（数不出来是 None）
        self._sought: tuple = (-1e9, "", "", "")      # 刚搜的：(时刻, 搜了什么, web 网上 / box 站内 / typed 只打了字没按, 哪个软件)
        self._spot: Optional[tuple] = None      # 上次滚、点的地方：(时刻, 滚还是点, x, y, 哪个窗口, 那一块叫什么)
        self._shut = ""                 # 这一句里有按键、点击被系统拦下了：该跟他说的话
        self._meant, self._keys_shut = None, False      # 正请模型翻的那句；这一句里权限是不是没开
        self.lasting = False            # 手上这件是长活
        self.apart = False            # 正认准一个窗口干活：他去用别的窗口也不碍事
        self._ctx: Optional["_Ctx"] = None      # 手上这件长活
        self._looked_at = 0.0           # 上次把画面送给模型是什么时候
        self.gaze: Optional[following.Gaze] = None      # 连着看画面的长活里开着：替模型跟住一个会动的东西
        self.asides: list = []          # 办到一半他补的话（interject.Aside）：下一轮规划时并进来
        self._rep: Optional[RunReport] = None
        self.ears = ears.Ears(lambda: self.backend.front_pid())      # 长活要听着窗口里的声音才办得了时用；.ask 由语音大脑接上
        self.told = ""                  # 正照着模型翻好的那句办：他的原话。算不算他点过头，只看这个
        self._full: Optional[tuple] = None      # 刚替他全屏的：(什么时候, 哪个软件)
        self.reword = None              # 本机听不懂时，请模型翻成一句明白口令：reword(原话) → 一个等结果的函数，或者 None
        self.page: Optional[pages.Page] = None      # 最近一次页面分析
        self.exact = ""      # 用户刚打字写明的名字：标签页不叫这个就不切
        self._no_list: set = set()      # 下拉框点开后，系统报不出一项项的软件：直接认字，不再等
        self._form: Optional[formtalk.Memo] = None      # 正填着的那张表：刚写的是哪一栏、在等他说哪一栏
        self._page_lock = threading.Lock()
        self.last_code: Tuple[float, str] = (-1e9, "")      # 上次要写进代码框的那份：说“不对”的时候拿来对照

    # ------------------------------------------------------------ 虚拟光标偏好热生效
    def _cursor_signature(self):
        try:
            return tuple(sorted(settings_cursor_overrides(self._prefs_store).items()))
        except Exception:
            return None

    def attach_cursor(self, cursor: VirtualCursor) -> None:
        """换上一只由调用方（如 MCP desktop_cursor）新建的光标：视为已与当前配置同步，之后配置变化再热更新。"""
        self.cursor = cursor
        self._owns_cursor = True
        self._cursor_sig = self._cursor_signature()

    def sync_cursor_settings(self) -> bool:
        """配置后台的虚拟光标节奏预设 / 主题有变化时热更新到当前光标；返回是否应用了变化。"""
        cur = self.cursor
        if cur is None or not (self._owns_cursor or self._prefs_store is not None):
            return False
        try:
            ov = settings_cursor_overrides(self._prefs_store)
        except Exception:
            return False
        sig = tuple(sorted(ov.items()))
        if sig == self._cursor_sig:
            return False
        self._cursor_sig = sig
        if ov:
            cur.configure(**ov)
        return bool(ov)

    def close(self) -> None:
        self.aimer.close()
        if self._owns_cursor and self.cursor is not None:
            self.cursor.close()
            self.cursor = None

    def log(self, msg: str) -> None:
        if self._log:
            self._log(msg)

    # ------------------------------------------------------------ 观察
    def _observe_fresh(self):
        frame = self.backend.capture()
        try:
            elements = self.backend.elements(frame)
        except Exception as e:  # 元素表只是加速项，失败时退化为纯视觉
            self.log(f"元素表获取失败：{type(e).__name__}: {e}")
            elements = ElementTable()
        return frame, elements

    def _frame_still_valid(self, frame, age_s: float) -> bool:
        """缓存帧是否仍可信（< 1ms）：前台窗口没换，且截屏之后用户没有动过真实键鼠。"""
        try:
            title, proc = self.backend.foreground_info()[:2]
        except Exception:
            return False
        if (str(title or ""), str(proc or "")) != (frame.window_title or "", frame.process_name or ""):
            return False
        idle_fn = getattr(self.backend, "user_idle_ms", None)
        idle = idle_fn() if callable(idle_fn) else None
        if idle is not None and idle + 30 < age_s * 1000.0:
            return self._looks_same(frame)     # 动过键鼠：多半只是碰了下鼠标，画面没变就接着用，省下重读控件的 0.2–0.4 秒
        return True

    def _looks_same(self, frame) -> bool:
        grab = getattr(self.backend, "grab", None)
        if grab is None or frame.pixels is None:
            return False
        try:
            now = grab()
        except Exception:
            return False
        if now.shape[:2] != frame.pixels.shape[:2]:
            return False
        a, b = now[::4, ::4, :3].astype(np.int16), frame.pixels[::4, ::4, :3].astype(np.int16)
        return int((np.abs(a - b).max(axis=2) > 24).sum()) < 20      # 打了一个字也看得出来

    # ------------------------------------------------------------ 页面分析：提前在本机算好
    def look_ahead(self) -> None:
        """用户刚开口：先把眼前这一屏认一遍。只截图、认字，不读控件，不动任何东西。"""
        grab, fg = getattr(self.backend, "grab", None), self._foreground_fast()
        if grab is None or fg is None or self.aimer.reader is None:
            return
        px = grab()
        if self._foreground_fast() != fg:      # 截图的工夫窗口换了：不能把这一屏的字记到刚才那个窗口名下
            return
        self.read_page(ScreenFrame(px.shape[1], px.shape[0], pixels=px, window_title=fg[0], process_name=fg[1]))

    def read_page(self, frame, fresh: bool = False) -> Optional[pages.Page]:
        """这一屏的分析；已经分析过、画面没怎么变就直接用。fresh：刚动过手，多出来一个小气泡也算数，重新读。"""
        if self.aimer.reader is None or frame.pixels is None:
            return None
        with self._page_lock:
            if not fresh and self.page is not None and self.page.same(frame):
                return self.page
            t0 = time.perf_counter()
            lines = self.aimer.reader.read(frame.pixels, None, 1)
            if lines is None:
                return None
            self.page = pages.analyze(frame, lines, (time.perf_counter() - t0) * 1000)
            return self.page

    def page_soon(self, frame, wait_s: float = NAME_WAIT_S) -> Optional[pages.Page]:
        """他只念了几个字，得认了字才知道屏幕上有没有：等一小会儿。认得慢就先往下走，后台接着认，后面还用得上。"""
        got: List[Optional[pages.Page]] = []
        t = threading.Thread(target=lambda: got.append(self.read_page(frame)), name="read-page", daemon=True)
        t.start()
        t.join(wait_s)
        return got[0] if got else None

    def foresee(self, text: str, dialogue, can_talk: bool, memory: str) -> bool:
        """他话音刚停、还没确定说完：先按听到的去问模型（只发文字，不发截图，不动任何东西）。说完没变就直接用，变了就扔掉。"""
        if self.text_first != "page" or self.planner is None:
            return False
        fg = self._foreground_fast()
        try:      # 本机秒回的（打开软件、暂停、音量……）不用问；拿一份副本去试，不改它记着的状态
            if fg is not None and self.router is not None and copy.copy(self.router).route(text, getattr(self.backend, "platform", None) or Platform.current(), fg[1], fg[0]) is not None:
                return False
        except Exception:
            return False
        frame, elements = self.observe()
        page = self.page_now(frame, 0.6)
        if page is None or page.nth(text) or page.named(text) or page.extreme(text) or spot.named_button(text) or spot.pointed(text) or spot.closes_layer(text) or seek.box(_said_now(text)) is not None or spot.sort_key(text) or not self.text_first_decision(elements, text, page)[0]:
            return False
        req = PlanRequest(task=text, frame=frame, elements=elements, history=[], mode=self.mode, round=1, vision=False, dialogue=list(dialogue),
                          scene=self._scene(), can_talk=can_talk, memory=memory, page=page.prompt(), lines=page.lines())
        self._guess = _Guess(req, page, self.planner.stream(req))
        return True

    def _take_guess(self, req: PlanRequest, page) -> Optional["_Guess"]:
        g, self._guess = self._guess, None
        same = lambda s: re.sub(r"[\W_]+", "", s.lower())
        if g is None or req.round != 1 or req.retry or req.history or req.vision is not False or g.page is not page or same(g.req.task) != same(req.task) \
                or g.req.dialogue != req.dialogue or g.req.can_talk != req.can_talk or g.failed or time.monotonic() - g.at > 4.0:
            return None
        return g

    def page_now(self, frame, wait_s: float = 0.25) -> Optional[pages.Page]:
        """已经算好的分析；正在算就等一小会儿，来不及就算了，绝不为它拖慢回答。"""
        if not self._page_lock.acquire(timeout=max(0.0, wait_s)):
            return None
        try:
            return self.page if self.page is not None and self.page.same(frame) else None
        finally:
            self._page_lock.release()

    def observe(self, force: bool = False):
        """(帧, 元素表)。热帧缓存新鲜时 < 5ms 直接返回；force=True 或缓存过期 / 被动作标脏时重新截屏。"""
        return self.frame_cache.get(force=force)

    def prepare(self) -> None:
        """用户刚停顿、还没确定说完：先截屏、读控件、压好图。说完后这一帧还新鲜就直接用，不新鲜会照常重截。"""
        frame, elements = self.observe()
        if self.text_first == "page":
            threading.Thread(target=self.read_page, args=(frame,), name="read-page", daemon=True).start()
        ready = getattr(self.planner, "prepare", None)
        if ready is not None:
            ready(frame, elements, self._scene())

    def invalidate_frame(self) -> None:
        """界面可能已变化（执行了写操作）：立即标脏，下一次 observe() 必拿新帧。"""
        self.frame_cache.invalidate()

    # ------------------------------------------------------------ 零截屏快通道
    def _foreground_fast(self):
        """(标题, 进程名)；后端不支持或出错时返回 None（退回截屏后再路由）。"""
        try:
            info = self.backend.foreground_info()
            title, proc = info[0], info[1]
            return str(title or ""), str(proc or "")
        except Exception as e:
            self.log(f"前台窗口信息获取失败：{type(e).__name__}: {e}")
            return None

    @staticmethod
    def zero_capture_commands(dsl: List[str]) -> Optional[List[ActionCommand]]:
        """instant DSL 能否不截屏执行：全部能解析、都不引用 #N、都不带坐标时返回命令列表，否则 None。"""
        parser = LineParser(1, 1, "norm1000", ElementTable(), source="instant")
        cmds = parser.parse_all("\n".join(dsl) + "\n")
        if parser.errors or not cmds:
            return None
        for c in cmds:
            if c.element_id is not None or c.has_point or c.x2 is not None or c.y2 is not None:
                return None
        return cmds

    def _run_instant(self, ctx: "_Ctx", m, elements: ElementTable, cmds: Optional[List[ActionCommand]] = None):
        rep, frame = ctx.rep, ctx.frame
        rep.route = "instant"
        rep.rounds = 1
        rep.timing["route_ms"] = round(m.elapsed_ms, 3)
        rep.timing["instant"] = m.label
        if m.label == "show-desktop" and ctx.mode.executes and self.backend.at_desktop():      # 这个快捷键按第二次会把窗口又翻回来
            rep.done = "已经在桌面了。"
            return rep
        parser = None
        try:
            if cmds is None:
                parser = LineParser(frame.width, frame.height, "norm1000", elements, source="instant")
                cmds = parser.parse_all("\n".join(m.dsl) + "\n")
            old = self._look_now() if m.label in _TURN_PAGE and ctx.mode.executes else None
            if m.label == "web-search" and (q := seek.said_in(cmds[0].text or "", rep.text)):
                self._sought = (time.monotonic(), q, "web", frame.process_name or "")
            for cmd in cmds:
                if cmd.verb == "scroll" and not cmd.has_point:
                    self._scroll_the_page(cmd, frame, m.where)
                ctx.handle(cmd)
            if old is not None and rep.results and rep.results[-1].status == "executed" and not self._page_moved(old):
                rep.done = "这页是新开的，切回刚才那页了。" if m.label == "back" and self._back_to_opener() else _TURN_PAGE[m.label]
        except _Stop:
            rep.stopped = True
        if parser is not None:
            rep.parse_errors += [list(e) for e in parser.errors]
        return ctx.finish()

    def _scroll_the_page(self, cmd: ActionCommand, frame: ScreenFrame, where: str = "") -> None:
        """滚轮滚的是鼠标底下那一块：刚点完左边菜单、顶上搜索框就说“往下翻”，要翻的是中间的内容，先把鼠标挪过去。
        刚滚过右边的列表又说“往上”，接着滚的还是那个列表。"""
        whole = where == rolling.PAGE
        if not whole and (at := self._last_spot(frame, where == rolling.HERE)) is not None:
            cmd.x, cmd.y = at
            return
        try:
            box, at = self.backend.front_box(), self.backend.cursor_position()
        except Exception:
            return
        if box is None or not whole and (at is None or not _is_browser(frame.process_name or "", frame.window_title or "")):
            return
        l, t, r, b = box
        fx, fy = (at[0] - l) / max(1, r - l), (at[1] - t) / max(1, b - t)
        if whole or not (0.2 <= fx <= 0.95 and 0.16 <= fy <= 0.95):
            cmd.x, cmd.y = l + int((0.45 if whole else 0.58) * (r - l)), t + int(0.55 * (b - t))

    @staticmethod
    def _window_key(frame: ScreenFrame) -> tuple:
        return frame.process_name or "", re.sub(r"[\d\W_]+", "", frame.window_title or "")      # 标题里跳着的未读数不算换了一页

    def _touched(self, cmd: ActionCommand, frame: ScreenFrame, where: str = "") -> None:
        """记下刚滚、刚点的是哪儿。"""
        if cmd.has_point and cmd.verb in ("scroll", "click", "double"):
            self._spot = (time.monotonic(), "scroll" if cmd.verb == "scroll" else "click", cmd.x, cmd.y, self._window_key(frame), where)

    def _last_spot(self, frame: ScreenFrame, clicks: bool = False, name: str = "") -> Optional[Tuple[int, int]]:
        """刚才滚的那一块在哪；隔久了、换了窗口换了页就不算。clicks：点过的也算。name：得是叫这个名字的那一块。"""
        if self._spot is None:
            return None
        at, kind, x, y, key, called = self._spot
        if time.monotonic() - at > SPOT_S or key != self._window_key(frame) or kind == "click" and not clicks or name and called != name:
            return None
        box = self.backend.front_box()
        return (x, y) if box is None or box[0] <= x < box[2] and box[1] <= y < box[3] else None

    def _roll_part(self, ctx: "_Ctx", m) -> bool:
        """“把那个系列往下拉一下”：在本机认着字找到那一块，只滚一次，滚动了就算办完。找不到、滚不动返回 False，交给模型指位置。"""
        frame, name, t0 = ctx.frame, m.side + m.where, time.perf_counter()
        if m.side == "另":      # “另一边也往下”：刚才滚的是左边，就是右边
            was, box = self._last_spot(frame), self.backend.front_box() or (0, 0, frame.width, frame.height)
            if was is None:
                return False
            m.side = "左" if was[0] > (box[0] + box[2]) / 2 else "右"
            name = m.side + m.where
        at = self._last_spot(frame, name=name)
        spot, sure = at, at is not None
        if spot is None:
            box = self.backend.front_box() or (0, 0, frame.width, frame.height)
            page = self.page_now(frame, 0.6) or self.read_page(frame)
            texts = [(e.name, (e.bounds[0], e.bounds[1], e.bounds[0] + e.bounds[2], e.bounds[1] + e.bounds[3])) for e in ctx.elements if e.name and not e.where]
            texts += [(s.text, s.box) for s in page.segs] if page is not None else []
            got = rolling.find(texts, box, m.where, m.side)
            spot, sure = (got[:2], got[2]) if got is not None else (None, False)
        if spot is None and rolling.vague(m.where):
            spot = self._last_spot(frame, True)
        if spot is None:
            return False
        _, way, amount = m.dsl[0].split()
        cmd = ActionCommand(verb="scroll", x=spot[0], y=spot[1], direction=way, amount=int(amount), label=name, source="instant")
        ctx.handle(cmd)
        last = ctx.rep.results[-1] if ctx.rep.results else None
        if last is None or last.status != "executed":
            ctx.round_failed = False
            return False
        ctx.rep.timing["roll_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        moved = self._rolled(ctx, cmd)
        if moved is False and not sure:
            ctx.notes.append("[已经替你滚过一下，猜的那个位置没动静。看截图找准他说的那一块，在它正中间滚一次]")
            return False
        if moved is False:
            ctx.rep.done = "已经到底了。" if cmd.direction == "down" else "已经到顶了。" if cmd.direction == "up" else "到头了，滚不动了。"
        ctx.rep.route, ctx.rep.rounds, ctx.rep.timing["instant"], ctx.finished = "instant", 1, m.label, True
        for one in m.more:      # “左边往下，右边往上”
            ctx.finished = self.cancel.is_set()
            if ctx.finished or not self._roll_part(ctx, one):
                ctx.rep.done = "只滚了一边，另一边没找准。"
                break
        ctx.finished = True
        return True

    def _rolled(self, ctx: "_Ctx", cmd: ActionCommand, most_s: float = 0.8) -> Optional[bool]:
        """滚的那一块动了没有。只比那一小片：旁边放着的视频一直在动，不能当凭据。看不了返回 None。"""
        grab, old = getattr(self.backend, "grab", None), ctx.frame.pixels
        if grab is None or old is None:
            return None
        h, w = old.shape[:2]
        for wide in (0.09, 0.2, 0.35):      # 指的地方正好是空白，滚没滚都一个样：往两边放宽到看得见字
            cut = np.s_[max(0, cmd.y - int(0.2 * h)):cmd.y + int(0.2 * h):2, max(0, cmd.x - int(wide * w)):cmd.x + int(wide * w):2, :3] if cmd.has_point else np.s_[::4, ::4, :3]
            if not cmd.has_point or np.ptp(old[cut], axis=(0, 1)).max(initial=0) > 24:
                break
        end, was = time.perf_counter() + most_s, old[cut].astype(np.int16)
        while not self.cancel.is_set():
            time.sleep(min(0.08, most_s))
            try:
                now = grab()
            except Exception:  # noqa: BLE001
                return None
            if now.shape != old.shape or (np.abs(now[cut] - was).max(axis=2) > 24).mean() >= 0.01:
                return True
            if time.perf_counter() >= end:
                return False
        return None

    def _back_to_opener(self) -> bool:
        """链接是在新标签页里打开的，没有上一页可退：切回点它时的那一页。"""
        was = re.sub(r"\s+[-–—]\s+[^-–—]{1,16}$", "", self._opener)[:20] if self._opener else ""
        sc = self._scene() if was else None
        tab = next((t for t in sc.tabs if t.name.startswith(was) and not t.selected), None) if sc is not None else None
        try:
            return bool(tab is not None and self.backend.switch_tab(tab))
        except Exception:
            return False

    def _look_now(self):
        """(窗口标题, 缩略图)：按键前后各看一眼，用来核对页面到底动没动。看不了返回 None。"""
        try:
            pixels = self.backend.capture().pixels
            return None if pixels is None else ((self._foreground_fast() or ("",))[0], thumbnail_gray(pixels))
        except Exception:
            return None

    def _page_moved(self, old, timeout: float = 1.2) -> bool:
        end = time.perf_counter() + timeout
        while True:
            time.sleep(0.15)
            if (self._foreground_fast() or ("",))[0] != old[0]:
                return True
            new = self._look_now()
            if new is None or float(np.mean(np.abs(new[1] - old[1]))) >= 0.5:
                return True
            if time.perf_counter() >= end:
                return False

    def _into_view(self) -> None:
        """最前面的窗口有一大截在屏幕外：先拉进来，不然看不见也点不到。"""
        try:
            if self.backend.pull_into_view():
                self.invalidate_frame()
        except Exception as e:
            self.log(f"窗口拉回屏幕失败：{type(e).__name__}: {e}")

    # ------------------------------------------------------------ 入口
    def run(self, text: str, mode=None, initial_history: Optional[List[str]] = None,
            use_instant: Optional[bool] = None) -> RunReport:
        self._shut, self._held = "", None
        (at, back, hwnd), self._undone = self._undone, (-1e9, "", 0)
        if back and time.monotonic() - at < 60 and window_words.undo(text):      # 只有上一件事就是收起、切换才算；别的时候“撤回”还是撤销编辑
            text, self._back_to = back, hwnd
        was = self._front_now() if window_words.TO_ANOTHER.match(text) else 0
        router = self.router
        if (out := self._out_of_full(text)) != text:
            text, use_instant, self.router = out, None, self._router
        try:
            rep = self._run(text, mode, initial_history, use_instant)
        except _ShutOut:
            rep = RunReport(text=text, mode=(ExecutionMode.parse(mode) if mode is not None else self.mode).value)
        except _Stop:      # 本机直接点的那几条路上，正要点他喊停了，或者没把握是不是对它说的
            if self._at_work is None and self._held is None:
                raise
            if self._at_work is None:      # 本机关窗口、切标签页那几条快路，还没开始办就停了：照样去问
                rep = RunReport(text=text, mode=(ExecutionMode.parse(mode) if mode is not None else self.mode).value)
            else:
                self._at_work.rep.stopped = True
                rep = self._at_work.finish()
        finally:
            self._at_work = None
            self.router = router
            self._drop_meant()
            self.ears.forget()
            self._back_to = 0
        did = [r.command.verb for r in rep.results if r.status == "executed" and r.command.is_write]
        if was and rep.ok and did in (["open"], ["go"]) and self._front_now() != was:
            self._undone = (time.monotonic(), "恢复窗口", was)
        if rep.route == "desk" and rep.ok and self._desk[1]:
            self._undone = (time.monotonic(), "回到刚才那个桌面", 0)
        if self._held is not None:      # 没把握是对我说的，要打字、点击：一步都没做，交给语音大脑去问
            rep.route, rep.done, rep.stopped, rep.errors, rep.extra["asks"] = "held", "", False, [], self._held      # extra["held"] 是倒数的记录，别混了
        if self._shut:      # 按不出去还说办好了，就是骗他；说“没弄成”他也不知道怎么办
            rep.route, rep.done, rep.stopped, rep.errors = "shut-out", self._shut, False, []
            rep.results = [r for r in rep.results if r.ok]
            rep.extra["shut_out"] = self._shut
        if _FULL.search(said := _said_now(text)) and any(r.status == "executed" and r.command.is_write for r in rep.results):
            fg = None if _NOT_FULL.search(said) else self._foreground_fast()
            self._full = (time.monotonic(), fg[1]) if fg else None
        return rep

    def _open_chat(self, proc: str, words: bool = False) -> tuple:
        """聊天软件里开着的是谁：(谁, [框里的字])，words 才读框里的字。没看清是 ("", [])；不是聊天软件、这台电脑认不了字是 ("-", [])。"""
        reader = self.aimer.reader
        if reader is None or not self._chat_app(Named(proc)):
            return "-", []
        box = self.backend.front_box() or (0, 0, *self.backend.screen_size())
        grab = getattr(self.backend, "grab", None) or (lambda: self.backend.capture().pixels)
        try:
            c = chat.Chat(box, lambda b, k: reader.read(grab(), b, k), lambda *a: False, grab)
            c.scan()
            return c.heading(), [c.in_box(k) for k in (2, 3)] if words else []
        except Exception:  # noqa: BLE001 没看清就当不知道
            return "", []

    def _not_as_asked(self, text: str) -> str:
        """刚问过“要把「…」发出去吗”，他点了头：人、框里的字跟问的时候不一样，回该说的话。一样就回空串往下走，按发送时照样倒数、核对（_left_there）。"""
        said, left = re.fullmatch(r"把「(.{1,60})」发出去", text.strip()), self._left
        if said is None or left is None or not re.sub(r"\n", " ", left[3]).startswith(said[1]):
            return ""
        proc = (self._foreground_fast() or ("", ""))[1]
        if self._chat_app(Named(proc)) != left[1]:
            return "眼前换成别的窗口了，那段没发。"
        who, wrote = self._open_chat(proc, True)
        if who == "-":
            return ""
        if not who or not left[2]:
            return "没看清开着的是谁，我先没发。你看一眼，对的话自己按一下发送。"
        if chat.alike(left[2], who) < chat.SURE:
            return f"刚才开着的是{chat.short(left[2])}，现在是{chat.short(who)}，没发。"
        return "" if any(chat.same(x, left[3]) for x in wrote) else "框里的字跟刚才的不一样了，没发。你看一眼。"

    def _front_now(self) -> int:
        """最前面是哪个窗口；查不到是 0。"""
        try:
            return int(self.backend.front_hwnd() or 0)
        except Exception:  # noqa: BLE001
            return 0

    def _out_of_full(self, text: str) -> str:
        """刚替他全屏过，还停在那个软件里，他只说“退出”：退的是全屏。"""
        if self._full is None or not _JUST_OUT.fullmatch(_said_now(text)):
            return text
        (at, proc), self._full = self._full, None
        fg = self._foreground_fast()
        return "退出全屏" if fg and fg[1] == proc and time.monotonic() - at <= FULL_TTL_S else text

    def _drop_meant(self) -> None:
        """本机已经办了、或者不用等了：把还在问的那句断开。"""
        meant, self._meant = self._meant, None
        drop = getattr(meant, "drop", None)
        if callable(drop):
            drop()

    def _keys_off(self) -> str:
        """系统还不让按键、点鼠标时，该跟他说的那句话；能用就是空串。"""
        why = getattr(self.backend, "shut_out", lambda: "")()
        return why if isinstance(why, str) else ""

    def _run(self, text: str, mode=None, initial_history: Optional[List[str]] = None,
             use_instant: Optional[bool] = None) -> RunReport:
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        self.sync_cursor_settings()
        rep = RunReport(text=text, mode=mode.value)
        t0 = time.perf_counter()
        if why := self._not_as_asked(text):
            rep.route, rep.done = "message", why
            return rep
        m = None
        if mode.executes and self._desk_fast(text, rep, t0):
            return rep
        fast, skip_toggle = self._web_video(text, rep, mode, t0)
        if fast is None and not skip_toggle and not (self.retry and not leaving(text)):
            fast, skip_toggle = self._media_fast(text, rep, mode, t0)
        if self.retry:
            if mode.executes and self.router is not None and self.backend.at_desktop() \
                    and getattr(self.router.route(_said_now(text), Platform.parse(self.backend.platform), "", ""), "label", "") == "show-desktop":
                rep.route, rep.done = "instant", "已经在桌面了。"      # 又说一遍也不用再试别的办法：桌面就在眼前
                return rep
            use_instant = False
        if fast is not None:
            return fast
        sent = self._message_fast(text, rep, mode, t0)
        if sent is not None:
            return sent
        native = None if self.retry else self._office_fast(text, rep, mode, t0)
        if native is not None:
            return native
        win = None if self.retry else self._window_fast(text, rep, mode, t0)
        if win is not None:
            return win
        if mode.executes and tab_words.wants_dedupe(text) and self._close_same_tabs(rep, t0):
            return rep
        tab = self._tab_fast(text, rep, mode, t0)
        if tab is not None:
            return tab
        if skip_toggle:
            use_instant = False  # 状态已知是“需要切换”，但别盲按空格：让规划器看图点播放键，点完按真实状态确认
            initial_history = list(initial_history or []) + [rep.extra.get("media_hint", "")]
        if rep.extra.get("office_hint"):
            initial_history = list(initial_history or []) + [rep.extra["office_hint"]]
        if rep.extra.get("tab_hint"):
            initial_history = list(initial_history or []) + [rep.extra["tab_hint"]]
        if self.text_first == "page" and _THAT_ONE.search(text.rsplit("当前用户要求：", 1)[-1]):
            use_instant = False  # “打开那个手帕纸”“打开最便宜的”：说的是眼前的东西，不是软件名
        if tab_query(text) is not None and mode.executes:
            use_instant = False  # 说的是浏览器里的某个页面：快通道会把它当应用名去 open，交给规划器看图
        quick, said = self.router if use_instant is not False else None, text
        if mode.executes and (self.router or self._router) is not None and (way := rolling.roll(_said_now(text)) or next(iter(rolling.loose(_said_now(text))), None)) is not None and not (self.retry and (way.where or way.side)):
            quick, said = self.router or self._router, _said_now(text)      # 接着上一件事说、又说了一遍：滚动就是再滚一下，不用想
        elif quick is None and mode.executes and self._router is not None and not self.retry and seek.web(_said_now(text)):
            quick, said = self._router, _said_now(text)      # “查查立秋是哪天，立正的立”：后半句说的是哪个字，不是第二件事
        if quick is not None:
            fg = self._foreground_fast()
            if fg is not None:
                rep.timing["foreground_ms"] = round((time.perf_counter() - t0) * 1000, 3)
                plat = getattr(self.backend, "platform", None) or Platform.current()
                m = quick.route(said, plat, fg[1], fg[0])
                cmds = self.zero_capture_commands(m.dsl) if m is not None and m.label != "scroll-part" else None
                if cmds is not None:
                    size = None
                    try:
                        size = self.backend.screen_size()
                    except Exception:
                        size = None
                    w, h = size if size else (1, 1)
                    frame = ScreenFrame(w, h, platform=Platform.parse(plat),
                                        window_title=fg[0], process_name=fg[1])
                    rep.timing["capture_ms"] = 0.0
                    rep.timing["zero_capture"] = True
                    ctx = _Ctx(self, rep, mode, frame, ElementTable(), t0)
                    return self._run_instant(ctx, m, ctx.elements, cmds)
        if mode.executes and (why := self._keys_off()):      # 按了也是白按：直说，不一遍遍试。光念一个软件、网站的名字，打开它不用这个权限
            if not self.retry and (got := self._open_named(text, mode)) is not None:
                return got
            if not _NO_HANDS.search(_said_now(text)):
                self._shut = why
                return rep
            self._keys_shut = True      # 只是问、只是要打开什么：接着走。真要按键点击时，handle 那里会拦下来说清楚
        else:
            self._keys_shut = False
        seeks = m is None and self._seeks(text, *(self._foreground_fast() or ("", ""))[:2]) is not None      # 站内搜索本机就能办，不用去问模型是什么意思
        meant = self.reword(_said_now(text)) if self.reword is not None and m is None and not seeks and mode.executes and not self._keys_shut else None
        self._drop_meant()
        self._meant = meant
        if mode.executes:
            self._into_view()
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            rep.route = "none"
            return rep
        rep.timing["capture_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        self.gate.check(frame)
        ctx = self._at_work = _Ctx(self, rep, mode, frame, elements, t0)

        if quick is not None:
            # 前台信息拿到且已命中（但需要元素/坐标）时直接用那次结果，避免重复路由改动“再来一次”状态；
            # 没命中时按截屏帧的前台信息再试一次（未命中不改状态，无副作用）
            if m is None:
                m = quick.route(said, frame.platform, frame.process_name, frame.window_title)
            part = m is not None and m.label == "scroll-part"
            if m is not None and not part:
                return self._run_instant(ctx, m, elements)
            if part and mode.executes and self._roll_part(ctx, m):
                return ctx.finish()

        if (m is None or m.label == "type-text") and mode.executes and self._seek_fast(ctx, text):
            return ctx.finish()
        # 零大模型智能表单填写：口语“帮我填表：姓名张三，邮箱 a@b.com”或“用我的资料填表”
        if not self.retry and formtalk.fillable(frame.process_name, frame.window_title) and formtalk.sounds(_said_now(text), self.form_memo(), time.monotonic()) \
                and (filled := self._form_go(ctx, _said_now(text))) is not None:
            return filled
        if rep.results:      # 填表那条路点过一下又交回来了：重新看一眼，别带着它没做成的那几步往下走
            frame, elements = self.observe()
            ctx = self._at_work = _Ctx(self, rep, mode, frame, elements, t0)
        parsed_fields = forms.parse_form_utterance(text)
        if parsed_fields is None and forms.wants_profile_fill(text):
            parsed_fields = forms.load_profile() or None
        if parsed_fields:
            submit_req = bool(re.search(r"并提交|并发送|提交表单|and\s+submit", text, re.I))
            return self._run_form(ctx, parsed_fields, clear_first=True, submit=submit_req, fallback_to_planner=True)

        if m is None and mode.executes and not self.retry and (self._comments_fast(ctx, text) or self._sort_fast(ctx, text) or self._layer_fast(ctx, text) or self._button_fast(ctx, text) or self._nth_fast(ctx, text)):
            return ctx.finish()
        if m is None and mode.executes and not self.retry and not ctx.rep.results and (got := self._called(ctx, text, t0)) is not None:
            return got
        if meant is not None and not ctx.rep.results:
            say = meant(self.cancel)
            if self.cancel.is_set():      # 等着的工夫他喊停、改口了
                rep.stopped = True
                return rep
            if say:
                if say[0] == "do" and desks.goes_back(text) and (desks.parse(say[1]) or ("",))[0] in ("left", "right", "to", "other"):
                    say = ("do", "回到刚才那个桌面")      # 他说的是回去，不是往左往右：有得回才回
                rep.route, rep.extra["reword"] = "reword", say
                return rep
        if ctx.notes:
            initial_history, ctx.notes = list(initial_history or []) + ctx.notes, []
            try:
                self.invalidate_frame()
                ctx.frame, ctx.elements = self.observe()
            except Exception as e:
                self.log(f"重新截屏失败：{type(e).__name__}")

        if self.planner is None:
            return self._handoff(ctx, text)
        rep.route = "planner"
        return self._plan_loop(ctx, text, initial_history=initial_history)

    # ------------------------------------------------------------ 切桌面、念名字
    def _desk_fast(self, text: str, rep: RunReport, t0: float) -> bool:
        """“滑到左边的桌面”“第二个桌面”：数得出有几个桌面就数着切，切完核对；到头了直说，不谎报。"""
        at, last, came = self._desk
        want = desks.parse(text, time.monotonic() - at < 20)
        if want is None or want[0] == "again" and not last:      # “再来一个”：上回没切动，不知道他要往哪边
            self._desk = (-1e9, last, came)      # 不算刚切过了，但记着从哪来的：隔几句再说“回到刚才那个桌面”还回得去
            return False
        if want[0] == "back" and not last:
            rep.route, rep.done = "desk", "刚才没换过桌面，还在这个。"
            return True
        if why := self._keys_off():
            self._shut = why
            return True
        op, n = want
        if op not in ("overview", "windows"):      # 这回没切动也算在说桌面：接着一句“切回来”不能当成别的
            last, came = (last, came) if time.monotonic() - at < 20 or op == "back" else ("", None)
            self._desk = (time.monotonic(), last, came)
        plat = Platform.parse(getattr(self.backend, "platform", None) or Platform.current())
        mac, rep.route = plat is Platform.MACOS, "desk"
        if op == "overview" and not getattr(self.backend, "can_overview", lambda: True)():
            rep.done = "这台电脑没有摊开所有窗口的快捷键。"
            return True
        if op in ("overview", "windows"):
            if op == "windows" and self.backend.at_desktop():
                rep.done = "已经在桌面了。"
                return True
            keys = {"overview": "ctrl+up" if mac else "win+tab", "windows": "ctrl+down" if mac else "win+d"}[op]
            if self._press_now("press", keys=tuple(keys.split("+"))):
                rep.done = "开着的都在这儿。" if op == "overview" or mac else "回到桌面了。"
            else:
                rep.errors.append("按键没发出去")
            self.invalidate_frame()
            return True
        see = lambda: self.backend.desks()      # noqa: E731
        try:
            now = see()
        except Exception:
            now, see = None, lambda: None
        way = {"back": {"left": "right", "right": "left"}.get(last, "left"), "again": last or "right", "other": "right"}.get(op, op)
        n, beyond, goal = max(1, n), False, None
        if now is not None:
            i, plain = now
            if op == "to":
                own = [k for k, ok in enumerate(plain) if ok]      # “桌面 2”是系统里写着的那个编号，全屏的软件不占号
                if want[1] > len(own):
                    rep.done = f"一共只有 {len(own)} 个桌面。"
                    return True
                goal = own[want[1] - 1] if want[1] > 0 else len(plain) - 1
            elif op == "back" and came is not None and came < len(plain):
                goal = came      # “切回来”是回到刚才那个，不管中间隔着几个
            else:
                goal = i + (n if way == "right" else -n)
                if op in ("other", "back") and not 0 <= goal < len(plain):
                    goal = i - 1 if way == "right" else i + 1
            if goal == i:
                rep.done = "已经在这个桌面了。"
                return True
            if len(plain) < 2:
                rep.done = "现在只有一个桌面。"
                return True
            if not 0 <= goal < len(plain) and i == (len(plain) - 1 if goal > i else 0):
                rep.done = "右边没有桌面了，这是最右边那个。" if goal > i else "左边没有桌面了，这是最左边那个。"
                return True
            beyond, goal = not 0 <= goal < len(plain), min(max(goal, 0), len(plain) - 1)
            way, n = ("right" if goal > i else "left"), abs(goal - i)
        elif op == "to":
            if n == 1 and want[1] == 1:
                way, n = "left", 12
            elif want[1] == -1:
                way, n = "right", 12
            else:
                rep.route = ""
                return False
        keys = ("ctrl", way) if mac else ("win", "ctrl", way) if plat is Platform.WINDOWS else ("ctrl", "alt", way)
        pressed = 0
        if goal is not None:
            try:
                jumped = getattr(self.backend, "desk_to", lambda i: False)(goal) is True
            except Exception as e:
                jumped = False
                self.log(f"直接跳桌面失败：{type(e).__name__}: {e}")
            if jumped:      # 能一步到就不一个个切；到没到照样看一眼，没到再按键
                pressed = 1
                self._until(lambda: (see() or now)[0] == goal, 1.5)
                at = (see() or now)[0]
                way, n = ("right" if goal > at else "left"), abs(goal - at)
                keys = (*keys[:-1], way)
        for _ in range(n):
            was = see() if now is not None else None
            if not self._press_now("press", keys=keys):
                break
            pressed += 1
            if was is None:
                time.sleep(0.12)
            elif not self._until(lambda: (see() or was)[0] != was[0], 1.5):
                break
        self.invalidate_frame()
        rep.timing["desk_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if not pressed:
            rep.done = "没切过去，按键没发出去。"
            return True
        end, side = see() if now is not None else None, "左" if way == "left" else "右"
        if end is None:      # 数不出来就看不出到没到：只说按了什么
            self._desk = (time.monotonic(), way, None)
            rep.done = f"往{side}一直切到头了，你看看是不是这个。" if n == 12 else f"往{side}切了{'一下' if pressed == 1 else f' {pressed} 下'}。"
            return True
        if end[0] == now[0]:
            why = getattr(self.backend, "desks_off", lambda: "")()
            rep.done = why or "没切过去，系统没理这个快捷键。"
            return True
        self._desk = (time.monotonic(), way, now[0])
        full = not end[1][end[0]]
        if end[0] != goal:
            rep.done = f"只切到{'一个全屏窗口' if full else f'第 {sum(end[1][:end[0] + 1])} 个桌面'}，后面的没切动。"
        elif beyond:
            rep.done = f"到最{side}边那个了，{side}边没有了。"
        elif op in ("to", "back"):
            rep.done = "到了。" if op == "to" else "到刚才那个桌面了。"
        else:
            rep.done = f"到{side}边的{'全屏窗口' if full else '桌面'}了。"
        return True

    def _called(self, ctx: "_Ctx", text: str, t0: float) -> Optional[RunReport]:
        """他只念了一个名字：“微信”“LeetCode”“作业本那个”。意思就是点它、切到它。
        眼前写着的已经由 _button_fast 点过了，这里接着找：装着的软件、开着的标签页和窗口、认识的网站和文件夹。都没有就返回 None。"""
        name = spot.bare_label(text)
        if name is None:
            return None
        sc = self._scene()
        app = apps.default_index().resolve(_site_word(name), wait=False)
        known = app.known and (app.kind in ("url", "path") or _called_that(name, app))      # 只有几个字像，不算
        own = known and app.kind not in ("url", "path")
        if not own and sc is not None:
            rep = RunReport(text=text, mode=ctx.mode.value)
            tabs = {t.name: t for t in sc.tabs if _names_it(name, t.name)}
            if len(tabs) == 1:
                tab = next(iter(tabs.values()))
                if tab.selected and any(w.foreground and w.hwnd == tab.hwnd for w in sc.windows):
                    rep.route, rep.done = "tab", "已经在这页了。"
                    return rep
                if self.backend.switch_tab(tab):
                    self.invalidate_frame()
                    rep.results.append(ActionResult(ActionCommand(verb="go", text=tab.ref, label=tab.name[:60], raw=f"go {tab.ref}", source="tab"), "executed", "已核对选中", "L4"))
                    rep.route, rep.done = "tab", f"到了，{tab.name[:14]}。"
                    return rep
            if not tabs and self._bring_window(name, sc, rep, t0):
                rep.done = "到前面了。"
                return rep
            if len(tabs) == 1 or not tabs and sum(_names_it(name, w.title) for w in sc.windows) == 1:
                return None      # 开着的就是它，却没切过去：不另开一个来顶替，交给看着屏幕的
        return self._open_named(text, ctx.mode) if known else None

    def _open_named(self, text: str, mode: ExecutionMode) -> Optional[RunReport]:
        """他念的是装着的软件、认识的网站或文件夹：打开它。不是就返回 None。"""
        name = spot.bare_label(text)
        name = _site_word(name) if name is not None else None
        app = apps.default_index().resolve(name, wait=False) if name is not None else None
        if app is None or not app.known or app.kind not in ("url", "path") and not _called_that(name, app):
            return None
        router, self.router = self.router, self._router
        try:
            rep = self.run(f"打开{name}", mode, use_instant=True)
        finally:
            self.router = router
        rep.text = text
        return rep

    # ------------------------------------------------------------ 媒体：幂等播放 / 暂停
    # 播放键、空格都是“切换”：不知道当前状态就按，正在播时会把它停掉（实测）。这里先读真实状态再决定动不动。
    # 状态 = 系统媒体会话（SMTC）+ 真实声音输出（WASAPI 峰值）。声音只当“在播”的正面证据：
    # 对话时 media_duck 会把外部媒体静音，峰值读成 0 不代表停了。
    def _media_sessions(self):
        media = self.media
        if media is None or getattr(media, "disabled", False):
            return None
        try:
            return media.sessions()
        except Exception as e:
            self.log(f"媒体状态读取失败：{type(e).__name__}: {e}")
            return None

    def _media_state(self, proc: str):
        """(是否在播 True/False/None=未知, 在播的 SMTC 会话或 None)。"""
        sessions = self._media_sessions()
        mine = [x for x in (sessions or []) if (_media_hint(proc) in x.app.lower() if _media_hint(proc) else not proc and not x.app)]      # 有的软件不报自己叫什么
        p = playing_session(mine) if mine else None
        if p is not None:
            return True, p
        if self.audible is not None and self.audible(proc):
            return True, None
        if mine:
            return False, None
        return None, None

    def _moving(self, gap: float = 0.3) -> bool:
        """最前面那个窗口里的画面在不在动：隔一小会儿看两眼。"""
        try:
            a = self.backend.grab()
            box = self.backend.front_box() or (0, 0, a.shape[1], a.shape[0])
            time.sleep(gap)
            b = self.backend.grab()
        except Exception:  # noqa: BLE001 看不到就当不知道，由调用的人按没动处理
            return False
        l, t, r, d = (max(0, int(v)) for v in box)
        a, b = (x[t:d:6, l:r:6, :3].astype(np.int16) for x in (a, b))
        return a.shape == b.shape and a.size > 0 and float((np.abs(a - b).max(axis=2) > 10).mean()) > 0.02

    def _web_video(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float):
        """网页里的“播放”“暂停”（Mac；Windows 上系统不知道的静音视频）→ (报告或 None, 是否别再盲按)。空格是切换键：先弄清楚在不在放，最多按一次。

        系统说得出哪个软件在出声：一出声 0.02 秒就知道；停下来却要 7 秒多才改口（WebKit 实测），所以停没停看画面还动不动。
        以前不知道在不在放，模型看着图反复按空格，按停又按放，13 秒没个结果。"""
        intent = media_intent(text)
        plat = getattr(self.backend, "platform", None)
        if intent not in ("resume", "pause") or leaving(text) or not mode.executes or self.audible is None or plat not in (Platform.MACOS, Platform.WINDOWS):
            return None, False
        title, proc = (self._foreground_fast() or ("", ""))[:2]
        videos = getattr(self.backend, "videos", None) or set
        seen = lambda: any(str(proc).lower().startswith(v) for v in videos())      # noqa: E731 系统说它正在放视频：一停就没了，最准
        on, seen_now = videos(), seen()
        if (on and not seen_now) if intent == "pause" else not on and time.monotonic() - self.web_behind < 1800 and not _is_browser(proc, title):
            return self._video_behind(intent, videos, rep, t0)
        if plat is Platform.WINDOWS:
            playing, sound = self._page_playing(intent, title, proc) if _is_browser(proc, title) and self.media is not None else None, False
            if playing is None:
                return None, False
        else:
            sound = True if seen_now else self.audible(proc) if _is_browser(proc, title) else None
            if sound is None:      # 不是浏览器，或者这个浏览器从没出过声
                return None, False
            stopped_by_me = time.monotonic() - self.web_paused_at < 9.0
            moving = seen_now or self._moving()
            playing = moving if seen_now or stopped_by_me or not sound else True      # 静了音的也会动；刚停的那几秒，系统还说它在出声
            if intent == "pause" and not playing and time.monotonic() - self.said_stopped_at < 20.0:      # 说了“已经停了”他还喊停：多半是没看出来（静着音放课件），去看图
                self.said_stopped_at = -1e9
                rep.extra["media_hint"] = "[刚才以为视频已经停了，他又说了一遍暂停。看图：还在放（按钮是两条竖线）就点一次暂停；真停着就直接 done，说“看着是停着的”，别按空格]"
                return None, True
        done = ("在播了。" if playing and (sound or plat is Platform.WINDOWS) else None) if intent == "resume" else None if playing else "已经停了。"
        if done is None:
            typing = getattr(self.backend, "in_a_box", None)
            if typing is not None and typing():      # 光标在输入框里，按空格是打字
                return None, True
            ctx = _Ctx(self, rep, ExecutionMode.DRIVE, ScreenFrame(1, 1, platform=plat, window_title=title, process_name=proc), ElementTable(), t0)
            ctx.handle(ActionCommand(verb="press", keys=("space",), raw="press space", source="instant"))
            if not rep.results or rep.results[-1].status != "executed":
                return None, True
            self.invalidate_frame()
            until = time.perf_counter() + 1.5
            while done is None and time.perf_counter() < until:
                if intent == "pause":
                    if not (seen() if seen_now else self._moving(0.2)):
                        done = "暂停了。"
                    elif seen_now:
                        time.sleep(0.05)
                elif seen() or (not sound and self.audible(proc)) or (sound or plat is Platform.WINDOWS) and self._moving(0.2):
                    done = "继续播了。"
                else:
                    time.sleep(0.05)
            if done is None and intent == "resume" and plat is Platform.MACOS and stopped_by_me and self.web_still:
                done = "继续播了。"      # 画面本来就不动，等也看不出来；刚才按空格停得下来，再按就是接着放
            self.web_paused_at = time.monotonic() if intent == "pause" and done else -1e9
            self.web_still = plat is Platform.MACOS and intent == "pause" and not moving
        unsure = plat is Platform.MACOS and intent == "pause" and done and not moving and not (done == "已经停了。" and stopped_by_me)
        self.said_stopped_at = time.monotonic() if unsure else -1e9
        rep.timing["media_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if done is None:
            rep.extra["media_hint"] = f"[已经按过一次空格，没看出{'停下来' if intent == 'pause' else '开始放'}。看图：点一次画面里的{'暂停' if intent == 'pause' else '播放'}键就 done，不要再按空格，也不要重复点]"
            return None, True
        rep.route, rep.done = "media", done
        return rep, False

    def _video_behind(self, intent: str, videos, rep: RunReport, t0: float):
        """视频在后面放，最前面是别的窗口：按系统的 播放/暂停 键，不用切过去。按完看系统那张清单，真变了才算。"""
        self.backend.play_key()
        until = time.perf_counter() + 1.5
        while (changed := bool(videos()) == (intent == "resume")) is False and time.perf_counter() < until:
            time.sleep(0.05)
        rep.timing["media_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        self.web_behind = time.monotonic() if changed and intent == "pause" else -1e9
        if not changed:
            rep.extra["media_hint"] = "[已经按过一次系统的播放/暂停键，没起作用。切到放视频的那个窗口，点一次画面里的播放/暂停键]"
            return None, True
        rep.route, rep.done = "media", "暂停了。" if intent == "pause" else "继续播了。"
        return rep, False

    def _page_playing(self, intent: str, title: str, proc: str) -> Optional[bool]:
        """Windows：眼前这页的视频，系统的媒体清单里没有（静着音的、从没出过声的），或者清单里那个是别的标签页的：看画面动不动。
        True 在放 / False 停着 / None 不用看，清单说了算。以前这时直接按空格：停着的说“暂停”，反倒放起来了。"""
        flat = lambda s: re.sub(r"[\W_]+", "", s or "").lower()      # noqa: E731
        sessions, page = self._media_sessions() or [], flat(title)
        mine = [x for x in sessions if _media_hint(proc) and _media_hint(proc) in x.app.lower()]
        this = next((x for x in mine if flat(x.title)[:8] in page), None)
        if this is not None and this.title and this.playing == (intent == "resume"):
            return this.playing      # 已经是他要的样子：又说一遍也直说，不去试别的办法
        if this is not None or self.audible(proc):
            return None
        if intent == "pause":
            return None if any(x.playing for x in sessions) else self._moving()
        return self._moving() if _VIDEO.search(title) else None

    def _media_fast(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float):
        """“播放 / 继续播放 / 暂停”这类不带目标的口令 → (报告或 None, 是否跳过空格快通道)。
        状态已知且 SMTC 命令真的生效 → 直接完成；SMTC 命令被网页忽略（实测 Tabbit 返回成功却不动）→
        不盲按空格，交给规划器点播放键，并在点完后按真实状态立刻完成。状态未知 → 原路径。"""
        jump = seek_intent(text) if mode.executes and self.media is not None else None
        if jump is None and mode.executes and self.media is not None:
            jump = here_too(text, (self._foreground_fast() or ("", ""))[1])
        if jump is not None:
            return self._media_jump(jump, rep, t0)
        intent = media_intent(text)
        if intent not in ("resume", "pause") or not mode.executes or self.media is None:
            return None, False
        leave = leaving(text)
        fg = self._foreground_fast()
        proc = fg[1] if fg else ""
        state, _p = self._media_state(proc)
        if leave and (state is not True or "关" in text) and self._leave_page(rep, t0):
            return rep, False
        if state is None:
            # 前台应用没有媒体（用户停在聊天窗口里说“继续播放 / 暂停”）：改对系统里正在播 / 最近的媒体会话操作
            sessions = self._media_sessions() or []
            pick = next((x for x in sessions if x.playing), sessions[0] if sessions else None)
            if pick is None:
                return None, False
            proc, state = pick.app, pick.playing
        rep.route = "media"
        done = None
        if intent == "resume":
            if state:
                done = "在播了。"
            elif self.media.play(proc) and self._wait_state(proc, True, 1.5):
                done = "继续播了。"
        else:
            if not state:
                done = "已经停了。"
            elif self.media.pause(proc) and self._wait_state(proc, False, 1.5):
                done = "暂停了。"
        rep.timing["media_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if done is None:
            rep.route = ""
            rep.timing["media_fallback"] = intent
            app = re.split(r"[._]", proc)[0] if proc else ""
            rep.extra["media_hint"] = (
                f"[系统媒体状态：{app or '前台应用'} 当前{'在播' if state else '已暂停'}；系统播放指令被网页忽略。"
                f"请在画面里把它{'暂停' if intent == 'pause' else '播放'}——不在前台就先切过去，只点一次播放/暂停键，"
                "点完系统会按真实播放状态自动确认，不要重复点，也不要按空格]")
            return None, True
        rep.done = done
        return rep, False

    def _leave_page(self, rep: RunReport, t0: float) -> bool:
        """“不看了”而且已经停着（或本来就不是视频）：把正在看的这一页关掉。只关浏览器里的网页；在写的东西不动。"""
        fg = self._foreground_fast()
        sc = self._scene() if fg is not None and _is_browser(fg[1], fg[0]) and not _WRITING.search(fg[0]) else None
        w = next((w for w in sc.windows if w.foreground), None) if sc is not None else None
        if w is None or not any(t.hwnd == w.hwnd for t in sc.tabs):
            return False
        ctx = _Ctx(self, rep, ExecutionMode.DRIVE, ScreenFrame(1, 1, platform=getattr(self.backend, "platform", None) or Platform.current(),
                                                               window_title=fg[0], process_name=fg[1]), ElementTable(), t0)
        ctx.scene = sc
        ctx.handle(ActionCommand(verb="press", keys=("ctrl", "w"), raw="press ctrl+w", source="instant"))
        if not rep.results or rep.results[-1].status != "executed":
            return False
        self.invalidate_frame()
        rep.route = "media"
        rep.done = "这页关掉了，要找回来就说恢复标签页。"
        rep.timing["media_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return True

    def _media_jump(self, jump, rep: RunReport, t0: float):
        """“第十六分钟”“快进三十秒”“下一首”：直接告诉播放器，再读一次进度核对；播放器不理就交给规划器。"""
        what, n = jump
        fg = self._foreground_fast()
        sessions = self._media_sessions() or []
        hint = _media_hint(fg[1]) if fg else ""
        mine = [x for x in sessions if hint and hint in x.app.lower()] or [x for x in sessions if x.playing] or sessions
        now = next((x for x in mine if x.playing), mine[0] if mine else None)
        done = ""
        if now is not None:
            if what in ("next", "prev"):
                if self.media.skip(what, now.app) and self._until(lambda: any(x.app == now.app and x.title and x.title != now.title
                                                                             for x in self._media_sessions() or []), 2.5):
                    done = "换下一首了。" if what == "next" else "回到上一首了。"
            elif what == "to" or now.pos >= 0:
                at = n if what == "to" else max(0.0, now.pos + n)
                if now.length > 1 and at >= now.length:
                    rep.route, rep.done = "media", f"它一共才 {clock_words(now.length)}。"
                    return rep, False
                if self.media.seek(at, now.app) and (now.playing or self.media.play(now.app)) and self._until(   # 停着的时候播放器不报新进度
                        lambda: any(x.app == now.app and -2 <= x.pos - at <= 6
                                                                           for x in self._media_sessions() or []), 2.0):
                    done = f"到 {clock_words(at)}了。"
        rep.timing["media_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if done:
            rep.route, rep.done = "media", done
            return rep, False
        rep.extra["media_hint"] = "[系统的播放指令没起作用：在画面里操作播放器（拖进度条、点上一首 / 下一首；网页视频里 左右方向键一次跳 5 秒左右）。没有在放的东西就直说]"
        return None, True

    @staticmethod
    def _until(ok, timeout: float) -> bool:
        end = time.perf_counter() + timeout
        while not ok():
            if time.perf_counter() >= end:
                return False
            time.sleep(MEDIA_POLL_STEP)
        return True

    def _wait_state(self, proc: str, want: bool, timeout: float) -> bool:
        deadline = time.perf_counter() + max(0.0, timeout)
        while True:
            if self._media_state(proc)[0] is want:
                return True
            if time.perf_counter() >= deadline:
                return False
            time.sleep(MEDIA_POLL_STEP)

    def _tab_fast(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float) -> Optional[RunReport]:
        """“打开浏览器里 XX 那个页面 / 切到 XX 标签页”：不管前台是什么窗口，直接读浏览器标签栏按名字匹配，
        切到浏览器、点中标签、按窗口标题核对。匹配不唯一 / 不可见 / 后端不支持时返回 None 走原流程。"""
        b = self.backend
        if self._whats_open(text, rep):
            return rep
        if mode.executes and self._tab_nth(text, rep, mode, t0):
            return rep
        if mode.executes:
            handled, res = self._tab_by_scene(text, rep, t0)
            if handled:
                return res
        if not mode.executes or not all(hasattr(b, f) for f in ("browser_windows", "window_elements", "activate_window", "title_of")):
            return None
        q = tab_query(text)
        if q is None:
            return None
        try:
            wins = b.browser_windows()
        except Exception:
            return None
        for hwnd, _title, _proc in wins[:3]:
            els = b.window_elements(hwnd)
            e, top, second = best_tab(q, els)
            if e is None or top < TAB_MIN_SCORE or top - second < TAB_MARGIN or _key_missing(q, e.name):
                continue
            want = tab_title(e.name)
            rep.route = "tab"
            rep.extra["tab"] = {"query": q, "match": e.name, "score": round(top, 3), "second": round(second, 3)}
            if not b.activate_window(hwnd):
                return None
            if want and b.title_of(hwnd).startswith(want[:20]):
                rep.done = "已经在这页了。"
                return rep
            time.sleep(0.12)
            self.invalidate_frame()
            frame, fresh = self.observe(force=True)
            target = next((x for x in fresh if x.role == "tab" and x.name == e.name), None)
            if target is None:  # 在浏览器里但当前不可见（如折叠分组）：交给规划器，已切到浏览器
                rep.route = ""
                rep.extra["tab_hint"] = (f"[目标标签页「{want[:40]}」在浏览器标签栏里但当前不可见（可能在折叠的分组里）："
                                         "先点开它所在的分组或用“搜索标签页”找到它，再点开]")
                return None
            ctx = _Ctx(self, rep, mode, frame, fresh, t0)
            ctx.handle(ActionCommand(verb="click", x=target.center[0], y=target.center[1], element_id=target.id,
                                     raw=f"click #{target.id}", source="tab"))
            if not rep.results or rep.results[-1].status != "executed":
                return rep
            deadline = time.perf_counter() + 1.5
            while time.perf_counter() < deadline:
                if not want or b.title_of(hwnd).startswith(want[:20]):
                    rep.done = "打开了。"
                    break
                time.sleep(0.1)
            else:
                rep.errors.append(f"点了标签「{want[:30]}」，但窗口标题没变成它")
            self.invalidate_frame()
            rep.timing["tab_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return rep
        return None

    def _tab_nth(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float) -> bool:
        """“第四个标签页”“关掉第二个标签页”：照标签栏的顺序数，不看图、不问模型。"""
        want = tab_words.nth(_said_now(text))
        sc = self._scene() if want is not None else None
        if want is None:
            return False
        n, close = want
        wins = [w for w in (sc.windows if sc is not None else []) if any(t.hwnd == w.hwnd for t in sc.tabs)]
        win = next((w for w in wins if w.foreground), wins[0] if wins else None)
        if win is None:      # 读不到标签栏：浏览器就在眼前的话，前八个有快捷键
            fg = self._foreground_fast()
            if close or fg is None or not _is_browser(fg[1], fg[0]) or not (1 <= n <= 8 or n == -1):
                return False
            plat = getattr(self.backend, "platform", None) or Platform.current()
            mod = "cmd" if plat is Platform.MACOS else "alt" if plat is Platform.LINUX else "ctrl"
            ctx = _Ctx(self, rep, mode, ScreenFrame(1, 1, platform=plat, window_title=fg[0], process_name=fg[1]), ElementTable(), t0)
            ctx.handle(ActionCommand(verb="press", keys=(mod, str(9 if n == -1 else n)), raw=f"press {mod}+{9 if n == -1 else n}", source="tab"))
            rep.route, rep.done = "tab", "切过去了。"
            self.invalidate_frame()
            return True
        tabs = sorted((t for t in sc.tabs if t.hwnd == win.hwnd), key=lambda t: t.index)
        rep.route = "tab"
        if n > len(tabs) or -n > len(tabs):
            rep.done = f"一共只有 {len(tabs)} 个标签页。"
            return True
        tab = tabs[n - 1 if n > 0 else n]
        name = re.split(r"\s*[-–—|_·]\s*", tab.name)[0][:16] or tab.name[:16]
        if tab.selected and win.foreground and not close:
            rep.done = f"已经在这页了，{name}。"
            return True
        ok = self.backend.close_tab(tab) if close else self.backend.switch_tab(tab)
        self.invalidate_frame()
        rep.timing["tab_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        verb = "close" if close else "go"
        cmd = ActionCommand(verb=verb, text=tab.ref, label=tab.name[:60], raw=f"{verb} {tab.ref}", source="tab")
        if not ok:
            rep.route = ""
            rep.extra["tab_hint"] = f"[要的是第 {tabs.index(tab) + 1} 个标签页 {tab.ref}「{tab.name[:40]}」，程序直接{'关' if close else '切'}没成功，换个办法]"
            return False
        rep.results.append(ActionResult(cmd, "executed", "已核对", "L4"))
        rep.done = f"关掉了，{name}。" if close else f"到了，{name}。"
        return True

    def let_go(self) -> None:
        """不再认准那个窗口：接下来说的又是眼前的。"""
        if self.apart:
            self.apart = False
            self.backend.hold(0)
            self.invalidate_frame()

    def _scene(self) -> Optional[Scene]:
        """全部窗口和标签页的清单；后端不支持或出错时返回 None。
        读一次要 0.02~0.1 秒，一句话里会用到两三次：什么都没动过就复用，规则和热帧缓存一样（动作之后必重读）。"""
        with self._scene_lock:
            kept, gen = self._scene_kept, self.frame_cache.generation
            if kept is not None and self.frame_cache.enabled and kept[1] == gen:
                age = time.monotonic() - kept[2]
                if age * 1000 <= self.frame_cache.ttl_ms and self._frame_still_valid(kept[3], age):
                    return kept[0]
            self._scene_kept = None
            at, front = time.monotonic(), self._foreground_fast()
            try:
                sc = self.backend.scene()
            except Exception as e:
                self.log(f"窗口清单读取失败：{type(e).__name__}: {e}")
                return None
            if not isinstance(sc, Scene):
                return None
            if front is not None:
                self._scene_kept = (sc, gen, at, ScreenFrame(1, 1, window_title=front[0], process_name=front[1]))
            return sc

    def _whats_open(self, text: str, rep: RunReport) -> bool:
        """“现在开着哪些窗口 / 标签页”：清单里就有答案，直接说，不用看图。"""
        said = text.rsplit("当前用户要求：", 1)[-1]
        m = _ASK_OPEN.search(said)
        if not m or len(said) > 24:
            return False
        sc = self._scene()
        if sc is None:
            return False
        tabs = (m.group(1) or m.group(2))[:2] in ("标签", "网页")
        names = [t.name for t in sc.tabs] if tabs else [w.title for w in sc.windows]
        short = list(dict.fromkeys(re.split(r"\s+[-–—|·]\s+|\s*[|｜]\s*", n)[0 if tabs else -1].strip()[:14] for n in names if n.strip()))
        kind = "网页" if tabs else "窗口"
        rep.route = "scene"
        rep.done = f"没看到开着的{kind}。" if not short else f"开着{len(names)}个{kind}：" + "、".join(short[:4]) + ("，还有别的。" if len(short) > 4 else "。")
        return True

    # ------------------------------------------------------------ Word / Excel / PPT：直接下指令
    def office_do(self, text: str, mode: ExecutionMode, proc: str, sure: bool = False) -> Tuple[Optional[office.Job], Optional[office.Done]]:
        """(听懂了什么, 做得怎样)。第二个是 None：正弹着窗口之类，接口用不上。"""
        job = office.parse(text, office.kind_of(proc), sure)
        hwnd = self.backend.front_hwnd() if job is not None and mode.executes else 0
        if not hwnd:
            return job, None

        def keys(verb: str, what: str) -> None:
            if self.cancel.is_set() or self.backend.emergency_stop():
                raise OSError("用户喊停了")
            cmd = ActionCommand(verb=verb, text=what, source="office") if verb == "type" else \
                ActionCommand(verb=verb, keys=tuple(what.split("+")), source="office")
            res = self.backend.execute(cmd, mode)
            if res.status != "executed":
                raise OSError(res.detail)

        done = self.office_run(job, hwnd, keys)
        self.invalidate_frame()
        return job, done

    def _office_fast(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float) -> Optional[RunReport]:
        """“字号改成小四”“冻结首行”：不截图、不问大模型，做完读回来核对。没把握的返回 None，照常看屏幕。"""
        fg = self._foreground_fast() if mode.executes else None
        if fg is None or not office.kind_of(fg[1]):
            return None
        job, done = self.office_do(text, mode, fg[1])
        if done is None:
            return None
        if not done.ok:
            rep.extra["office_hint"] = f"[已经用 office 试过这句，没成：{done.say or '做完核对对不上'}。换个对象、换种说法，或者看屏幕点]"
            return None
        said = _said_now(text)
        rep.results.append(ActionResult(ActionCommand(verb="office", text=said, source="office"), "executed", done.say, "L0"))
        rep.route, rep.done = "office", done.say
        rep.timing["total_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if self.prefetch:
            self.frame_cache.prefetch(DEFAULT_PREFETCH_MS / 1000.0)
        return rep

    def awaiting(self, text: str) -> bool:
        """刚问过“发给哪个”“要说什么”，这句是回答；或者刚发过消息，他说没发出去。"""
        now = time.monotonic()
        if self._msg_ask is not None and now - self._msg_ask[0] < 25:
            return chat.answer(self._msg_ask[1], self._msg_ask[2], text) is not None
        if self._draft_next(text) is not None:
            return True
        return self._sent_lately(now) and chat.complains(text)

    def _sent_lately(self, now: float) -> bool:
        """刚发过消息。最近这条还是草稿的，本来就没发，不算。"""
        last, d = self._msg_last, self._msg_draft
        return last is not None and now - last[0] < 90 and (d is None or d.at < last[0] - 1.0)

    def _draft_next(self, text: str) -> Optional[draft.Next]:
        """写好没发的那条，他接着说了什么；说的是别的事、隔太久了就是 None。"""
        d, now = self._msg_draft, time.monotonic()
        if d is None or not str(text or "").strip():
            return None
        if now - d.at > 7200:
            self._msg_draft = None
            return None
        said = text.rsplit("当前用户要求：", 1)[-1].strip()
        if d.asked and now - d.asked < 25:       # 刚问过“就发这个吗”
            s = said.rstrip("。.！! ")
            if chat._YES.fullmatch(s) and not (d.about == "clear" and "发" in s) or d.about == "go" and draft._WEAK.fullmatch(s):
                return draft.Next(d.about)
            if chat._NO.fullmatch(s):
                return draft.Next("keep")
        if chat.parse(said) is not None:
            return None
        got, old = draft.follow(said, d.text, d.who), now - d.at
        if got is None:
            return None
        fg = self._foreground_fast()
        here = fg is not None and self._chat_app(Named(fg[1])) == d.app
        if got.do == "go" and not got.weak:      # 眼前是别的软件、网页：说的是那边的，不算在说草稿；看不出眼前是什么，问一句
            return got if here else got._replace(weak=True) if fg is None and old < 600 else None
        return got if here and old < (60 if got.weak and got.do != "set" else 600) else None

    def _draft_fast(self, got: draft.Next, rep: RunReport, mode: ExecutionMode, t0: float) -> Optional[RunReport]:
        """“发吧”“后面再补一句……”“算了”：都先核对框里还是不是那个人、那段字。"""
        d, now = self._msg_draft, time.monotonic()
        rep.route = "message"
        asked, d.asked = d.asked, 0.0
        if got.weak and got.do in ("go", "clear"):      # “可以”“算了”也许是在答旁边的人：发了收不回来，清了找不回来，问一句
            d.asked, d.about = now, got.do
            rep.done = f"要把“{d.text[:30]}”发给{d.who or '眼前这个人'}吗？" if got.do == "go" else f"写给{d.who or '对方'}的那段，要清掉吗？"
            return rep
        if got.do in ("keep", "who", "new", "lost"):
            rep.done = {"keep": "好，没发，还在框里。", "who": f"框里这段是写给{d.who}的，没发。要发给{d.who}就说“发吧”，别的人另说一句“跟谁谁说……”。" if d.who else "没记下框里这段是写给谁的，没发。你看一眼开着的是不是这个人，是就说“发吧”。",
                        "new": "想写成什么？说“整句改成……”，我就换。原来的没动。",
                        "lost": "没听出要改哪几个字，没动。说“把什么改成什么”，或者“整句改成……”。"}[got.do]
            d.at = now
            return rep
        if got.do == "go" and now - d.at > 600 and not (asked and now - asked < 25):
            d.asked, d.about = now, "go"
            rep.done = f"这是{int((now - d.at) // 60)}分钟前写{'给' + d.who + '的' if d.who else '的'}：“{d.text[:30]}”。现在发吗？"
            return rep
        sc = self._scene()
        if sc is None:
            return None
        ctx = _Ctx(self, rep, mode, ScreenFrame(1, 1, platform=getattr(self.backend, "platform", None) or Platform.current()), ElementTable(), t0)
        want = chat.Msg(d.who, d.text, d.app)
        try:
            c = self._chat_window(ctx, sc, d.app, chat.Msg())
            if isinstance(c, chat.Sent):
                sent = c
            else:
                if got.do != "go":
                    sent = c.rewrite(d.text, got.text, d.who)
                    if sent.options:
                        d.text = sent.options[0]
                    if sent.ok and got.do == "clear":
                        self._msg_draft = None
                if got.do == "go" or got.then and sent.ok:
                    c.wrote, ctx.typed = (d.who, d.text), d.text      # 照样倒数几秒，照样能喊停
                    sent = c.finish(d.text, d.who)
                    if sent.options:      # 他自己改过了：问一句，答“对”就发框里的
                        d.text, d.asked, d.about = sent.options[0], time.monotonic(), "go"
                    elif sent.ok and not sent.draft:
                        self._msg_draft = None
                        self._msg_last = (time.monotonic(), want, d.app, want)
        except _Stop:
            d.at, rep.stopped = time.monotonic(), True
            return ctx.finish()
        d.at = time.monotonic()
        rep.done, ctx.finished = sent.say, True
        rep.extra["message"] = {"ok": sent.ok, "app": d.app, "draft": sent.draft or got.do == "clear", "who": d.who}
        return ctx.finish()

    def _message_fast(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float) -> Optional[RunReport]:
        """“给小雨发消息，你好呀”：不问大模型，照固定的步子做，每一步都核对（见 chat.py）。"""
        if not mode.executes or self.aimer.reader is None:
            return None
        said, now = text.rsplit("当前用户要求：", 1)[-1], time.monotonic()
        if self._msg_ask is None and (got := self._draft_next(said)) is not None and (done := self._draft_fast(got, rep, mode, t0)) is not None:
            return done
        ask, self._msg_ask = self._msg_ask, None
        want, again, rest = None, False, []
        if ask is not None and now - ask[0] < 25:
            want = chat.answer(ask[1], ask[2], said)
            if want is not None and want.who == "-":
                rep.route, rep.done = "message", "好，不发了。"
                return rep
        elif self._sent_lately(now) and chat.complains(said):
            want, again = self._msg_last[1], True
        want = want or chat.parse(said)
        if want is None:
            return None
        if want.many:
            rest = [n for n in want.many if n != want.who]
            if len(rest) == len(want.many):      # 还没挑
                rep.route, rep.done = "message", f"一次只能发给一个人，先发给{'还是'.join(want.many)}？"
                self._msg_ask = (now, want, want.many)
                return rep
            want = replace(want, exact=False, many=())      # 名字是他念的，不是从屏幕上抄的
        if self.certain and want.who == self.certain:
            want = replace(want, exact=True)
        last = self._msg_last
        if not again and last is not None and now - last[0] < 90 and want.what and chat.seen(last[1].what, want.what) >= 0.9 \
                and (want.nth and want.nth == last[3].nth or chat.alike(want.who, last[1].who) >= chat.MAYBE or want.who == last[3].who and not want.nth):
            again = True      # 同一句又说了一遍：多半是没看见，先查聊天记录，别发两遍
        sc = self._scene()
        if sc is None:
            return None
        fg = next((w for w in sc.windows if w.foreground), None)
        app = want.app or next((a for a in chat.APPS if fg is not None and self._chat_app(fg) == a), "") \
            or (self._msg_last[2] if self._msg_last is not None else "") or next((a for w in sc.windows for a in chat.APPS if self._chat_app(w) == a), "")
        if not app:
            if want.nth or not want.who or want.only:
                return None
            rep.route, rep.done = "message", "用 QQ 还是微信发？没看到它们开着，你先说打开哪个。"
            return rep
        ctx = _Ctx(self, rep, mode, ScreenFrame(1, 1, platform=getattr(self.backend, "platform", None) or Platform.current()), ElementTable(), t0)
        rep.route, self._chat = "message", None
        try:
            got = self._send_message(ctx, sc, app, want, again)
        except _Stop:
            rep.stopped = True
            self._note_draft(app)
            return ctx.finish()
        if got is None:           # 这个软件的样子没看懂，一个字都没动：照平常看着屏幕办
            rep.route = ""
            return None
        self._note_draft(app)
        rep.done, ctx.finished = (got.say if got.ok else rep.extra.get("unsent") or got.say) + (f"{'、'.join(rest)}那边，要发就再说一声。" if rest and got.ok else ""), True
        if got.want is not None:
            self._msg_ask = (time.monotonic(), replace(got.want, app=app), tuple(got.options))
        if want.what:
            self._msg_last = (time.monotonic(), replace(want, app=app, who=got.name or want.who, nth=0 if got.name else want.nth), app, want)
        rep.extra["message"] = {"ok": got.ok, "app": app, "draft": got.draft, "who": "" if want.only else got.name or want.who}
        return ctx.finish()

    def _note_draft(self, app: str) -> None:
        """字还在输入框里没发：记下来，他接着说“发吧”“改成……”就知道说的是它。"""
        c, self._chat = self._chat, None
        if c is not None and c.wrote:
            self._msg_draft = chat.Drafted(time.monotonic(), app, *c.wrote)

    @staticmethod
    def _chat_app(w) -> str:
        proc = re.sub(r"\.exe$", "", str(w.process or "").lower())
        return next((a for a, procs in chat.APPS.items() if proc in procs), "")

    def _send_message(self, ctx: "_Ctx", sc, app: str, want: chat.Msg, again: bool) -> Optional[chat.Sent]:
        c = self._chat_window(ctx, sc, app, want)
        if isinstance(c, chat.Sent):
            return c
        if app not in ("qq", "微信") and (want.who or want.nth) and not c.scan()[1]:      # 左边不是一行一行的会话
            return None
        self._chat = c
        return c.send(want, again)

    def _chat_window(self, ctx: "_Ctx", sc, app: str, want: chat.Msg):
        """把那个聊天软件切到最前面，回一个能在里面动手的 Chat；切不过来回一句话。"""
        def main_window(scene):
            ws = [w for w in scene.windows if self._chat_app(w) == app and not re.search(r"搜索|图片|查看|设置|登录中", w.title)] if scene is not None else []
            if not want.who and not want.nth and any(w.foreground for w in ws):
                return next(w for w in ws if w.foreground)
            return next((w for w in ws if w.title.strip().lower() in ("qq", "微信", "weixin", "wechat", "企业微信", "wecom", "钉钉", "dingtalk", "飞书", "feishu", "lark")), ws[0] if ws else None)

        w = main_window(sc)
        if w is None:                 # 收在右下角或没开：打开它，等主窗口出来
            ctx.handle(ActionCommand(verb="open", text="QQ" if app == "qq" else app, raw=f'open "{app}"', source="chat"))
            end = time.monotonic() + 8.0
            while w is None and time.monotonic() < end and not self.cancel.is_set():
                time.sleep(0.4)
                sc = self._scene()
                w = main_window(sc)
            if w is None:
                return chat.Sent(False, f"{app.upper()}没打开，消息没发。")
        if not w.foreground:
            ctx.scene = sc
            ctx.handle(ActionCommand(verb="go", text=w.ref, label=w.title[:40], raw=f"go {w.ref}", source="chat"))
            if ctx.rep.results[-1].status != "executed":
                return chat.Sent(False, f"{app.upper()}没切过来，消息没发。")
            time.sleep(0.25)
        grab = getattr(self.backend, "grab", None) or (lambda: self.backend.capture().pixels)
        width, height = self.backend.screen_size()
        ctx.frame.width, ctx.frame.height = width, height
        box = self.backend.front_box() or (0, 0, width, height)

        def do(verb: str, x: int, y: int, what: str = "") -> bool:
            if verb == "press":
                if c.wrote and what == "enter":
                    ctx.typed = c.wrote[1]      # 字是上回就写在框里的，这回没重打：照样算发送，照样倒数、核对
                cmd = ActionCommand(verb=verb, keys=tuple(what.split("+")), raw=f"press {what}", source="chat")
            elif verb == "type":
                cmd = ActionCommand(verb=verb, text=what, raw="type …", source="chat")
            else:
                cmd = ActionCommand(verb=verb, x=int(x), y=int(y), raw=f"{verb} {int(x)} {int(y)}", source="chat")
            before = len(ctx.rep.results)
            ctx.handle(cmd)
            if verb == "click":
                time.sleep(0.12)
            return len(ctx.rep.results) > before and ctx.rep.results[-1].status == "executed"

        c = chat.Chat(box, lambda b, k: self.aimer.reader.read(grab(), b, k), do, grab, stop=lambda: self.cancel.is_set() or self.backend.emergency_stop(), note=self.step)
        c.draft_only = getattr(self.backend, "name", "") == "macos"
        c.end_key = "cmd+down" if ctx.frame.platform is Platform.MACOS else "ctrl+end"
        c.guarded = self.hold_s is not None
        ctx.check = lambda: c.check()
        return c

    def holding(self, what: str, seconds: float = 0.0) -> None:
        if self.on_hold is None:
            return
        try:
            self.on_hold(what, seconds)
        except Exception:  # noqa: BLE001
            pass

    def about_to(self, cmd: ActionCommand, mode: ExecutionMode) -> None:
        text = steps.words(cmd) if self.on_plan is not None and mode.executes and cmd.is_write else ""
        if not text:
            return
        try:
            self.on_plan(text, steps.effect(cmd))
        except Exception:  # noqa: BLE001 展示用的
            pass

    def step(self, text: str, live: bool = False) -> None:
        if self.on_step is None or not text:
            return
        try:
            self.on_step(text, live)
        except Exception:  # noqa: BLE001 展示用的，出错不能耽误干活
            pass

    def _window_fast(self, text: str, rep: RunReport, mode: ExecutionMode, t0: float) -> Optional[RunReport]:
        """“把当前窗口最小化”“关掉记事本”：窗口对得上唯一一个就直接做并核对，不截图、不问大模型。"""
        if not mode.executes:
            return None
        want, two, rest = window_words.parse(text), window_words.pair(text), window_words.only_here(text)
        back = bool(self._stowed) and window_words.back_again(text)
        sc = self._scene() if want is not None or two is not None or rest or back else None
        if sc is None:
            return None
        if two is not None or rest or back:
            return self._windows_fast(two, sc, rep, mode, t0, back)
        op, name = want
        if op == "go" and name == window_words.HERE:
            at, name = self.last_opened
            if time.monotonic() - at > 300 or not name:
                return None
            ctx = _Ctx(self, rep, mode, ScreenFrame(1, 1, platform=getattr(self.backend, "platform", None) or Platform.current()), ElementTable(), t0)
            ctx.handle(ActionCommand(verb="open", text=name, raw=f'open "{name}"', source="tab"))
            rep.route = "window"
            res = rep.results[-1]
            rep.done = f"{name[:14]}在最前面了。" if res.status == "executed" and "没能放到最前面" not in (res.detail or "") else f"{name[:14]}没切过来，系统没让它到前面。"
            return rep
        if name == window_words.LAST:      # “把它关了”：一分钟内刚打开、还在最前面、不是浏览器的那个；别的情况看着屏幕定
            at, opened = self.last_opened
            hits = [w for w in sc.windows if w.foreground and opened and time.monotonic() - at < 60 and _is_app(opened, w)
                    and not any(t.hwnd == w.hwnd for t in sc.tabs)]
        elif name == window_words.HERE:
            hits = [w for w in sc.windows if w.foreground]
            if op == "restore":  # “恢复窗口”：刚收起来的那个优先
                hits = [w for w in sc.windows if w.hwnd == self._back_to] if self._back_to else [w for w in sc.windows if w.hwnd == self._minimized and w.minimized] or hits
        elif re.fullmatch(r"(?:那个)?浏览器", name):
            hits = [w for w in sc.windows if any(t.hwnd == w.hwnd for t in sc.tabs)]
        else:
            hits = [w for w in sc.windows if _is_app(name, w)]
            if op == "close" and any(_names_it(name, t.name) for t in sc.tabs):
                return None  # 说的更像浏览器里的某一页：别把整个浏览器关了
        if op == "quit" and len({w.process for w in hits}) == 1:      # 一个软件开着几个窗口：退出是整个软件的事
            hits = hits[:1]
        if op == "quit" and not hits and name not in (window_words.HERE, window_words.LAST):
            return self._quit_unseen(name, rep)
        if len(hits) != 1:
            return None
        w = hits[0]
        ctx = _Ctx(self, rep, mode, ScreenFrame(1, 1, platform=getattr(self.backend, "platform", None) or Platform.current(),
                                                window_title=w.title, process_name=w.process), ElementTable(), t0)
        ctx.scene = sc
        if op == "quit" and re.sub(r"\.exe$", "", w.process.lower()) in ("explorer", "finder", "nautilus", "dolphin", "thunar"):
            op = "close"      # 文件管理器管着整个桌面：只关这个窗口
        verb = "go" if op == "restore" and (w.minimized or w.hwnd == self._back_to) else op
        ctx.handle(ActionCommand(verb=verb, text=w.ref, label=w.title[:60], raw=f"{verb} {w.ref}", source="tab"))
        rep.route = "window"
        rep.timing["window_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        res = rep.results[-1]
        if res.status == "executed":
            self._minimized = w.hwnd if op == "minimize" else 0
            if op in ("minimize", "maximize"):
                self._undone = (time.monotonic(), "恢复窗口", w.hwnd if op == "minimize" else 0)
            rep.done = {"minimize": "收起来了。", "maximize": "放大了。", "close": "关掉了。",
                        "left": "放到左边了。", "right": "放到右边了。", "center": "放到中间了。", "topleft": "放到左上角了。", "topright": "放到右上角了。",
                        "bottomleft": "放到左下角了。", "bottomright": "放到右下角了。", "top": "放到上半边了。", "bottom": "放到下半边了。", "bigger": "大了一点。", "smaller": "小了一点。",
                        "screen": "挪到另一个屏幕了。", "fullscreen": "全屏了。", "unfull": "退出全屏了。", "quit": f"{(name or '这个软件')[:14]}退出了。"}.get(op, "恢复了。")
        elif op == "screen" and res.status == "error":
            res.status = "executed"
            rep.done = "没看到第二个屏幕。"
        elif res.status == "error" and op in ("bigger", "smaller", "maximize", "fullscreen"):
            res.status = "executed"
            rep.done = "这个窗口的大小是定死的，变不了。"
        elif op in ("close", "quit") and res.status == "error":  # 常见原因：程序弹了“要不要保存”
            res.status = "executed"
            rep.done = "还没关上，看看它是不是在问保存。"
        return rep

    def _quit_unseen(self, name: str, rep: RunReport) -> Optional[RunReport]:
        """要退出的软件没有窗口：可能只在菜单栏里待着，按名字正常退。没开着就直说；不是软件的名字返回 None。"""
        if _A_MODE.fullmatch(name):
            return None
        app = apps.default_index().resolve(name, wait=False)
        own = app.known and app.kind not in ("url", "path") and _called_that(name, app)
        keys = {norm_key(n) for p in ("win32", "darwin", "linux") for n in candidate_names(name, p)} | ({norm_key(app.target), norm_key(app.label)} if own else set())
        got = self.backend.quit_app(keys - {""})
        if not got or got == "off" and not own:
            return None
        rep.route, shown = "window", name[:14]
        self.invalidate_frame()
        if got != "off":
            cmd = ActionCommand(verb="quit", text=name, label=name[:60], raw=f'quit "{name}"', source="tab")
            rep.results.append(ActionResult(cmd, "executed", "已核对" if got == "done" else "说了退出，还没退", "L4"))
        rep.done = {"done": f"{shown}退出了。", "off": f"{shown}没开着。"}.get(got, f"{shown}还没退，看看它是不是在问保存。")
        return rep

    def _windows_fast(self, two, sc: Scene, rep: RunReport, mode: ExecutionMode, t0: float, back: bool = False) -> Optional[RunReport]:
        """“左右分屏”“浏览器放左边文档放右边”（two）；“把其他窗口都收起来”（two 为 None）；“都放回来”（back）。"""
        shown = [w for w in sc.windows if not w.minimized]
        if back:
            at = {h: i for i, h in enumerate(self._stowed)}
            jobs = [("go", w) for w in sorted((w for w in sc.windows if w.minimized and w.hwnd in at), key=lambda w: -at[w.hwnd])]
            jobs += [("go", w) for w in shown if w.foreground] if jobs else []      # 眼前这个还在最前面
        elif two is None:
            here = next((w for w in shown if w.foreground), None)
            if here is None:
                return None
            jobs = [("minimize", w) for w in shown if w is not here]
        elif two == (window_words.HERE, window_words.HERE):
            shown.sort(key=lambda w: not w.foreground)
            if len(shown) < 2:
                rep.route, rep.done = "window", "只开着一个窗口，分不了屏。"
                return rep
            jobs = [("right", shown[1]), ("left", shown[0])]
        else:
            def one(name):
                hits = [w for w in sc.windows if (any(t.hwnd == w.hwnd for t in sc.tabs) if re.fullmatch(r"(?:那个)?浏览器", name) else notepads.writes(w.process) if name in ("文档", "文章", "论文") else _is_app(name, w))]
                return hits[0] if hits and len({w.process for w in hits}) == 1 else None
            a, b = one(two[0]), one(two[1])
            if a is None or b is None or a is b:
                return None
            jobs = [("right", b), ("left", a)]
        rep.route = "window"
        ctx = _Ctx(self, rep, mode, ScreenFrame(1, 1, platform=getattr(self.backend, "platform", None) or Platform.current()), ElementTable(), t0)
        ctx.scene = sc
        for verb, w in jobs:
            ctx.handle(ActionCommand(verb=verb, text=w.ref, label=w.title[:60], raw=f"{verb} {w.ref}", source="tab"))
        ok = sum(r.status == "executed" for r in rep.results)
        rep.timing["window_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if back:
            self._stowed = []
            rep.done = f"{len(jobs) - sum(w.foreground for _, w in jobs)} 个窗口都放回来了。" if jobs and ok == len(jobs) else "有几个没放回来，它不让我动。" if jobs else "没有要放回来的，都开着。"
            return rep
        if two is None:
            self._stowed = [w.hwnd for (_, w), r in zip(jobs, rep.results[-len(jobs):]) if r.status == "executed"] if jobs else self._stowed
            self._undone = (time.monotonic(), "都放回来", 0)
            if ok and ok == len(jobs):
                rep.done = f"{ok} 个窗口收起来了，只留了这个。要用就说都放回来。"
                return rep
        rep.done = "本来就只有这一个。" if not jobs else "一左一右摆好了。" if ok == len(jobs) else f"有 {len(jobs) - ok} 个没动，它不让我挪。"
        return rep

    def force_quit(self, name: str) -> str:
        """强制结束一个开着的程序（用户已经确认过）→ 结束了的那个的名字；没找到唯一一个返回空串。"""
        sc = self._scene()
        if sc is None or not hasattr(self.backend, "force_quit"):
            return ""
        hits = [w for w in sc.windows if (_is_app(name, w) if name else w.foreground)]
        if not hits or len({w.process for w in hits}) != 1:
            return ""
        return (name or _app_part(hits[0].title)[:16]) if self.backend.force_quit(hits[0].hwnd) else ""

    def _close_same_tabs(self, rep: RunReport, t0: float) -> bool:
        """关掉重复的标签页，每样留一页。名字一样、网址不一样的（两个不同的 Gemini 对话）留着，并告诉用户。"""
        sc = self._scene()
        if sc is not None and not sc.tabs:      # 浏览器正忙时会一下子读不到
            time.sleep(0.5)
            self.invalidate_frame()
            sc = self._scene()
        if sc is None or not sc.tabs:
            return False
        rep.route = "tabs"
        front = next((w.hwnd for w in sc.windows if w.foreground), 0)
        if any(t.hwnd == front for t in sc.tabs):       # 开着几个浏览器窗口：只管眼前这个
            sc.tabs = [t for t in sc.tabs if t.hwnd == front]
        stay = {t.hwnd: t for t in sc.tabs if t.selected}
        b, closed, differ, failed, asking = self.backend, 0, 0, 0, False
        try:
            pairs = tab_words.groups(sc.tabs)
            if tab_words.KEEP_ONE.search(rep.text):       # “雅思评分标准打开了三个，留一个”：点了名就只管它
                pairs = [p for p in pairs if phonetic.related(rep.text.rsplit("当前用户要求：", 1)[-1], p[0].name)] or pairs
            for keep, same in pairs:
                url = b.page_url(keep.hwnd) if b.select_tab(keep) else ""
                for tab in reversed(same):
                    if self.cancel.is_set() or b.emergency_stop():
                        rep.stopped = True
                        return True
                    other = b.page_url(tab.hwnd) if b.select_tab(tab) else ""
                    if url and other and url != other:
                        differ += 1
                        continue
                    ok = self._close_checked(tab, sum(t.hwnd == tab.hwnd for t in sc.tabs))
                    cmd = ActionCommand(verb="close", text=tab.ref, label=tab.name[:60], raw=f"close {tab.ref}", source="tab")
                    rep.results.append(ActionResult(cmd, "executed" if ok else "error", "已核对" if ok else "没关掉", "L4"))
                    if ok:
                        closed += 1
                        sc.drop_tab(tab)
                    else:
                        failed += 1
                        if ok is False:      # 网页在问“要离开吗”：后面的先别碰
                            asking = True
                            return True
        finally:
            for tab in stay.values():        # 回到用户原来看的那一页
                if not asking and tab in sc.tabs:
                    b.select_tab(tab)
            self.invalidate_frame()
            rep.timing["tab_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            left = f"还有{differ}个名字一样、内容不同，我留着了。" if differ else ""
            if failed:
                rep.done = (f"关掉了{closed}个，" if closed else "") + ("有一个没关掉，你看看它是不是在问什么。" if asking else f"有{failed}个没关掉。")
            elif closed:
                rep.done = f"关掉了{closed}个重复的。" + left
            else:
                rep.done = f"有{differ}个名字一样、但内容不同，没敢关。" if differ else "没有重复的标签页了。"
        return True

    def _close_checked(self, tab, count: int) -> Optional[bool]:
        """关一页；没得到准信就重新数一遍，确实还在才再试一次，绝不多关。count 是关之前那个窗口的页数。"""
        ok = self.backend.close_tab(tab)
        if ok is not None:
            return ok
        time.sleep(0.4)
        now = self.backend.scene()
        left = sum(t.hwnd == tab.hwnd for t in now.tabs) if now is not None else 0
        if left == count - 1:
            return True
        return self.backend.close_tab(tab) if left == count else None

    def _bring_window(self, name: str, sc: Scene, rep: RunReport, t0: float) -> bool:
        """“把语雀调出来”：名字确实对上唯一一个窗口时直接切过去。"""
        hits = [w for w in sc.windows if _names_it(name, w.title)] or [w for w in sc.windows if _runs(name, w.process)]
        if len(hits) != 1:
            return False
        w = hits[0]
        if not self.backend.window_op(w, "go"):
            return False
        self.invalidate_frame()
        cmd = ActionCommand(verb="go", text=w.ref, label=w.title[:60], raw=f"go {w.ref}", source="tab")
        rep.results.append(ActionResult(cmd, "executed", "已核对在最前面", "L4"))
        rep.route, rep.done = "tab", "调出来了。"
        rep.timing["tab_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return True

    def _tab_by_scene(self, text: str, rep: RunReport, t0: float):
        """有标签页清单时按名字直接切：滚出标签栏、在后面窗口里的都能切到，并核对真的切过去了。
        返回 (是否已处理, 报告)。拿不准（没对上 / 好几个都像）时交给规划器，它手里有同一份清单。"""
        q, plain = tab_query(text), None
        if q is None:
            plain = open_query(text)
            if plain is None:
                return False, None
        sc = self._scene()
        bring = plain is not None and _BRING.match(re.sub(r"[\s。.!！?？~～，,]+$", "", text.rsplit("当前用户要求：", 1)[-1].strip()))
        if sc is not None and bring and not self.retry and not any(_names_it(plain, t.name) for t in sc.tabs) \
                and self._bring_window(plain, sc, rep, t0):
            return True, rep
        if sc is None or not sc.tabs:
            return False, None
        said = q or plain

        def rank(query):
            r = sorted(((tab_score(query, t.name), t) for t in sc.tabs), key=lambda x: -x[0])
            return r[0][0], r[0][1], next((s for s, t in r[1:] if t.name != r[0][1].name), 0.0)

        top, tab, second = rank(said)
        rest = ""
        if top - second < TAB_MARGIN:
            # 好几个标签页都带“Google”：去掉这个分不出谁是谁的词，用剩下的（“ja妹奶”）再比
            names = [phonetic.canon(t.name) for t in sc.tabs]
            rest = re.sub(r"[a-z]{3,}", lambda m: " " if sum(m.group() in n for n in names) > 1 else m.group(), phonetic.canon(said))
            if len(_tab_norm(rest)) >= 2 and _tab_norm(rest) != _tab_norm(phonetic.canon(said)):
                t2, tab2, s2 = rank(rest)
                if t2 - s2 >= TAB_MARGIN:
                    top, tab, second = t2, tab2, s2
        if (top < TAB_MIN_SCORE or top - second < TAB_MARGIN) and q is not None:
            # 字面分不出，但英文名听成中文的读音只跟其中一个对得上（“谷歌jam栏” = Google Gemini）
            x = sorted(((phonetic.cross_score(said, t.name), t.id, t) for t in sc.tabs), key=lambda v: -v[0])
            s2 = next((s for s, _, t in x[1:] if t.name != x[0][2].name), 0.0)
            if x[0][0] >= 0.8 and x[0][0] - s2 >= 0.25:
                top, tab, second = x[0][0], x[0][2], s2
        if top < TAB_MIN_SCORE or top - second < TAB_MARGIN or _key_missing(said, tab.name):
            if q is not None:
                near = sorted(((tab_score(x, t.name), t) for t in sc.tabs for x in {said, rest or said}), key=lambda x: -x[0])
                near = list(dict.fromkeys(f"{t.ref}「{t.name[:24]}」" for v, t in near if v >= 0.35))[:3]
                if near:
                    rep.extra["tab_hint"] = "[跟这句话最像的标签页（仅供参考，自己再判断）：" + "、".join(near) + "]"
            return q is not None, None
        if plain is not None:
            # 没说“标签页”：名字得真对得上，而且说的不是某个装好的软件
            if not _names_it(plain, tab.name):
                return False, None
            from . import apps
            app = apps.default_index().resolve(plain, wait=False)
            if app.known and app.kind != "url":
                return False, None
        if self.retry and not _names_it(rest or said, tab.name):
            return True, None  # 用户在抱怨：没有确实的名字就别再凭感觉切，交给规划器想
        rep.extra["tab"] = {"query": said, "match": tab.name, "score": round(top, 3), "second": round(second, 3)}
        shown = tab.selected and any(w.foreground and w.hwnd == tab.hwnd for w in sc.windows)
        if shown and self.retry:
            return True, None  # 明明就在这页，用户还在说：不能再答“已经开着了”，让规划器看截图想清楚
        rep.route = "tab"
        if shown:
            rep.done = "已经在这页了。"
            return True, rep
        ok = self.backend.switch_tab(tab)
        self.invalidate_frame()
        rep.timing["tab_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        cmd = ActionCommand(verb="go", text=tab.ref, label=tab.name[:60], raw=f"go {tab.ref}", source="tab")
        rep.results.append(ActionResult(cmd, "executed" if ok else "error", "已核对选中" if ok else "没切过去", "L4"))
        if ok:
            rep.done = "打开了。"
            return True, rep
        rep.results.pop()
        rep.route = ""
        rep.extra["tab_hint"] = f"[程序试过直接切到标签页 {tab.ref}「{tab.name[:40]}」但没成功，换个办法]"
        return True, None

    @staticmethod
    def _one_click_done(said: str, cmd: ActionCommand, big: bool, proc: str, title: str) -> bool:
        """他只要点这一下，点的又确实是他说的那个：画面动了就算办完。"""
        m = _ONE_CLICK.fullmatch(said.rstrip("。.!！吧啊呀 "))
        if m is None and cmd.verb == "click" and _just_names(said, cmd.label):
            return True         # 只念了按钮的名字：“提交”
        if m is None or cmd.verb not in ("click", "double"):
            return False
        opens = "开" in m["how"] or "进" in m["how"]
        if opens and (not big or _is_browser(proc, title or "") or cmd.verb == "click" and re.search(r"访达|finder|explorer|资源管理", proc or "", re.I)):
            return False        # 要“打开”的：只是选中变了个色不算；网页和文件夹另有办法核对
        return bool(cmd.label) and phonetic.related(said, cmd.label) or bool(_BY_LOOKS.search(said))

    @staticmethod
    def _landed(ctx: "_Ctx", cmd: ActionCommand, text: str) -> bool:
        """他只要点这一下，而且系统说得清：点的就是叫这个名字、能点的按钮。画面没动静也算点到了，不再点第二次（“提交”点两次就交了两份）。"""
        m = _ONE_CLICK.fullmatch(text.rsplit("当前用户要求：", 1)[-1].strip().rstrip("。.!！吧啊呀 "))
        el = ctx.elements.hit(cmd.x, cmd.y) if cmd.has_point else None
        flat = lambda s: re.sub(r"[\W_]+", "", str(s or "").lower())      # noqa: E731
        return (m is not None and m["how"] not in _GOING_IN or _just_names(_said_now(text), cmd.label)) and el is not None and el.enabled \
            and "button" in (el.role or "").lower() and bool(flat(cmd.label)) and flat(el.name) == flat(cmd.label)

    def _typed_it(self, ctx: "_Ctx", said: str) -> str:
        """他只要填这几个字，字也读回来确实在框里了 → 该说的话。还说了别的事、没全填上、读不回来都返回空串，照常再看一轮。"""
        did = [r.command for r in ctx.rep.results if r.command.is_write and r.command.verb != "wait" and r.status == "executed"]
        flat = lambda s: re.sub(r"[\W_]+", "", str(s or "").lower())      # noqa: E731
        put = [c for c in did if c.verb == "type" and flat(c.text)]
        if not put or any(c.verb not in ("click", "focus", "type") and not (c.verb == "press" and c.keys and c.keys[-1] in ("a", "tab", "backspace", "delete")) for c in did):
            return ""
        told, at, boxes = flat(said), 0, [e for e in ctx.elements if e.is_input]
        for c in sorted(put, key=lambda c: told.find(flat(c.text))):
            pos = told.find(flat(c.text), at)
            if pos < 0:
                return ""        # 填的不是他念的那几个字：对不对得看一眼
            lead, at, i = told[at:pos], pos + len(flat(c.text)), did.index(c)
            on = c if c.has_point else next((p for p in reversed(did[:i]) if p.has_point), None)
            el = min((e for e in boxes if on is not None and e.contains(on.x, on.y)), key=lambda e: e.bounds[2] * e.bounds[3], default=None)
            got = self.backend.box_text(el) if el is not None else None
            if got is None and c is did[-1]:
                got = self.backend.typed_text()
            if got is None or flat(got) != flat(c.text):
                return ""
            # 字对了，框也得对：他说的那一项（“姓名”“电话”）要正好是这个框的名字；框没名字的，只有一个框才不会填错
            name, person = flat(el.name if el is not None else "") or flat(on.label if on is not None else ""), re.search(r"名字|姓名", lead)
            key = _FILLING.sub("", lead)
            if (person or key) and not name and len(boxes) != 1 or name and (person and not _PERSON.search(name) or key and key not in _FILLING.sub("", name)):
                return ""
            if key and not name:
                return ""
        if _FILLING.sub("", told[at:]):
            return ""            # 后面还有别的事
        return f"「{put[0].text.strip()[:12]}」填上了。" if len(put) == 1 else "都填上了。"

    def _refused(self, ctx: "_Ctx", page, read: bool) -> bool:
        """点完冒出来的是“请先登录”“不能为空”：让模型看了再说。read：只念了按钮名字的（“提交”），把新的一屏认一遍再放心。"""
        if any(_FAILED.search(ln.text) for ln in ctx._came_up()):
            return True
        now = self.read_page(ctx.frame, fresh=True) if read else None
        had = {s.text for s in page.segs} if page is not None else set()
        return now is not None and any(_FAILED.search(s.text) and s.text not in had for s in now.segs)

    def _that_was_it(self, ctx: "_Ctx", now) -> bool:
        """他只要点一样东西，这一轮已经点中了它：模型后面再写什么都不影响。"""
        last = next((r for r in reversed(now) if r.command.is_write), None)
        if last is None or last.status != "executed" or last.command.verb not in ("click", "double") or not last.command.label or ctx.round_failed or ctx.lasting or self.retry:
            return False
        said, name = _said_now(ctx.rep.text).rstrip("。.!！吧啊呀 "), last.command.label
        return _just_names(said, name) or bool(pages.OPENS_ITEM.fullmatch(said) or _ONLY_OPEN.fullmatch(said) or _ONE_CLICK.fullmatch(said)) \
            and (phonetic.related(said, name) or bool(_BY_LOOKS.search(said)))

    def _keep_next(self, ctx: "_Ctx", cmd: ActionCommand, said: str, history: List[str], most: int = 12) -> bool:
        """“一路下一步”：模型点了第一下，后面同一个窗口里的下一步本机认着字接着点。点到“完成”、窗口也变了返回 True；拿不准就停下交回给模型。"""
        if cmd.verb != "click" or cmd.keys or cmd.button != "left" or not _NEXT.fullmatch((cmd.label or "").strip()) or not _ALL_NEXT.search(said):
            return False
        app, waited = ctx.frame.process_name, time.monotonic()
        while most > 0 and not self.cancel.is_set() and not ctx.finished:
            page = self.read_page(ctx.frame, fresh=True)
            if page is None or ctx.frame.process_name != app:
                return False
            box = self.backend.front_box()
            segs = [s for s in page.segs if box is None or box[0] <= s.center[0] < box[2] and box[1] <= s.center[1] < box[3]]
            if any(_MINE_TO_SAY.search(s.text) for s in segs):
                return False
            hits = [s for s in segs if _NEXT.fullmatch(s.text.strip())]
            if not hits and any(_BUSY.search(s.text) for s in segs) and time.monotonic() - waited < 60:
                time.sleep(0.3)      # 正在装：等它
                self.invalidate_frame()
                ctx.frame, ctx.elements = self.observe()
                continue
            if len(hits) != 1:
                return False
            seg, before = hits[0], ctx.frame
            n = len(ctx.rep.results)
            ctx.handle(ActionCommand(verb="click", x=seg.center[0], y=seg.center[1], label=seg.text.strip(), source="model"))
            new = ctx.rep.results[n:]
            for r in new:
                self.remember(history, f"{_told(r.command, None, ctx.elements)} → {r.status}{('：' + r.detail) if r.detail else ''}")
            if not any(r.command.verb == "click" and r.status == "executed" for r in new):
                return False
            self._settle(ctx, new[-1].command, said)
            ctx.frame, ctx.elements = self.observe()
            how, _ = self.aimer.outcome(ctx.frame)
            if how != "changed" and ctx.frame.window_title == before.window_title:
                return False
            most, waited = most - 1, time.monotonic()
            if _LAST.match(seg.text.strip()):
                now = self.read_page(ctx.frame, fresh=True)
                return now is not None and not any(_NEXT.fullmatch(s.text.strip()) or _MINE_TO_SAY.search(s.text) for s in now.segs)
        return False

    def _settle(self, ctx: "_Ctx", cmd: Optional[ActionCommand], text: str) -> str:
        """点完等结果出来再看：网页开得慢时，马上截图还是旧的，会以为没点中又点一次——结果开了两份，
        或者点在刚打开的播放器上把它停了。返回要告诉规划器的话。"""
        if cmd is None or cmd.verb not in ("click", "double") and not (cmd.verb == "press" and cmd.keys and cmd.keys[-1] == "enter"):
            return ""
        before = ctx.frame
        browser = _is_browser(before.process_name, before.window_title or "")
        page = browser and cmd.button == "left" and not cmd.keys and bool(_GOES_IN.search(text))
        t0, calm, last = time.perf_counter(), 0, None
        grab = getattr(self.backend, "grab", None)
        base = thumbnail_gray(before.pixels) if before.pixels is not None else None
        one = _ONE_CLICK.fullmatch(text.rsplit("当前用户要求：", 1)[-1].strip().rstrip("。.!！吧啊呀 "))
        part = near = None      # 只点一下就完事的话：点的那一小块变了、停住了就行，不用等整个画面
        if one is not None and one["how"] not in _GOING_IN and cmd.has_point and before.pixels is not None:
            part = np.s_[max(0, cmd.y - 60):cmd.y + 60, max(0, cmd.x - 130):cmd.x + 130, :3]
        while time.perf_counter() - t0 < (self.page_wait_s if page else self.look_wait_s):
            if self.cancel.is_set():
                return ""
            fg = self._foreground_fast()
            if fg is None:
                return ""
            if fg[0] != (before.window_title or ""):
                time.sleep(min(0.5, self.look_wait_s))     # 标题先变，内容还要一会儿才画出来
                self.invalidate_frame()
                return ""
            if not page:
                if base is None:
                    return ""
                self.invalidate_frame()
                try:
                    shot = grab() if grab is not None else self.observe()[0].pixels      # 只比画面，不用每次都把控件重读一遍
                    now = thumbnail_gray(shot)
                except Exception:
                    return ""
                # 有一块明显变了（弹出了菜单、面板），而且停下来了
                moved = float(np.mean(np.abs(now - base) > 8)) >= 0.01 or shot.shape == before.pixels.shape and watching.popped(before.pixels, shot, cmd)
                calm = calm + 1 if moved and last is not None and float(np.mean(np.abs(now - last))) < 1.0 else 0
                last = now
                if part is not None and shot.shape == before.pixels.shape:
                    here = shot[part].astype(np.int16)
                    if near is not None and (np.abs(here - before.pixels[part]).max(axis=2) > 24).sum() >= 60 and (np.abs(here - near).max(axis=2) > 24).sum() < 20:
                        return ""
                    near = here
                if calm:
                    return ""
            time.sleep(0.1)
        self.invalidate_frame()
        if page and cmd.verb != "press":
            return ("[点完等了几秒，浏览器还是原来那一页，没点进去。看新截图里目标现在的位置（页面可能动过了），"
                    "点它的封面正中间；被挡着、没露全就先滚一下]")
        return ""

    def _media_goal(self, text: str, proc: str) -> Optional[_MediaGoal]:
        intent = media_intent(text)
        if intent is None and "当前用户要求：" in text and re.search(r"点|看|放|播|开", text.rsplit("当前用户要求：", 1)[-1]):
            before = text.split("当前用户要求：", 1)[0]     # “我想看那个视频”“快点呀”：说的还是要播它
            intent = "play" if media_intent(re.split(r"[；。]", before.split("：", 1)[-1])[0]) == "play" else None
        if intent is None or self.media is None:
            return None
        state, p = self._media_state(proc)
        if state is None and intent == "pause":
            return None
        return _MediaGoal(intent, proc, bool(state), p.title if p is not None else None)

    def _goal_reached(self, goal: _MediaGoal, timeout: float) -> bool:
        """暂停：已经不在播。播放：在播，且是“新”的（开始时没在播；或开始时在播、SMTC 标题变了）。"""
        deadline = time.perf_counter() + max(0.0, timeout)
        while True:
            fg = self._foreground_fast()  # 操作过程中可能切到了浏览器：按当前前台判断，回退到开始时的应用
            state, p = self._media_state(fg[1]) if fg and fg[1] else (None, None)
            if state is None:
                state, p = self._media_state(goal.proc)
            if goal.intent == "pause":
                ok = state is False
            else:
                ok = bool(state) and (not goal.was_playing or (p is not None and goal.baseline_title is not None
                                                               and p.title != goal.baseline_title))
            if ok:
                return True
            if time.perf_counter() >= deadline:
                return False
            time.sleep(MEDIA_POLL_STEP)

    def _handoff(self, ctx: "_Ctx", text: str) -> RunReport:
        """未配内置模型且快通道/表单通道都没命中：不执行任何动作，把当前窗口与候选控件结构化交给宿主 Agent 接手。

        这是 MCP 下的正常形态（宿主 Agent 即大脑，免配任何 API Key）。route 仍为 "none"、errors 里留一句非报错式说明，
        保持“没有执行任何操作”的安全语义（rep.ok=False，调用方不会误以为任务已完成）。"""
        rep = ctx.rep
        rep.route = "none"
        ranked = model_adapter.rank_candidate_elements(text, ctx.elements, limit=5)
        candidates = [element_card(e, sc, "rank") for sc, e in ranked]
        seen = {c["id"] for c in candidates}
        for c in visible_candidates(ctx.elements, limit=5):
            if len(candidates) >= 5:
                break
            if c["id"] not in seen:
                candidates.append(c)
                seen.add(c["id"])
        size = (ctx.frame.width, ctx.frame.height)
        rep.extra["handoff"] = {
            "reason": "no_instant_match",
            "key_required": False,
            "foreground": {"title": ctx.frame.window_title, "process": ctx.frame.process_name},
            "candidates": candidates,
            # 前 8 个交互候选（交互控件优先，带 norm1000 中心坐标），宿主可直接 desktop_click_element(query="#N")，省一次 observe
            "interactive": visible_candidates(ctx.elements, limit=8, size=size, interactive_first=True, include_coords=True),
            "frame_cache": self.frame_cache.stats(),
            "next": HANDOFF_NEXT,
            "hint": HANDOFF_HINT,
        }
        rep.errors.append("快通道未命中，未执行任何操作：已返回 handoff（当前窗口 + 候选控件），"
                          "请宿主 Agent 直接用 desktop_click_element / desktop_act / desktop_observe 接手（无需配置 API Key）")
        return ctx.finish()

    # ------------------------------------------------------------ 说着填表（听懂在 formtalk，这里动手、核对）
    def _form_where(self) -> Tuple[str, str, int]:
        title, proc = (self._foreground_fast() or ("", ""))[:2]
        try:
            hwnd = int(self.backend.front_hwnd() or 0)
        except Exception:
            hwnd = 0
        return (proc or "").lower(), re.sub(r"^\s*(?:\(\d+\+?\)|\[\d+\]|[•●*])\s*", "", title or ""), hwnd      # “(3) 注册”：来了条新消息，还是那一页

    def form_memo(self) -> Optional[formtalk.Memo]:
        """正填着的那张表；换了窗口、放了好几分钟就当没有。"""
        m = self._form
        return m if m is not None and m.live(self._form_where(), time.monotonic()) else None

    def form_wants(self, text: str, known=None) -> bool:
        """这句像不像在填表。只看字和最前面是哪个窗口，不截屏。"""
        fg = self._foreground_fast()
        return fg is not None and formtalk.fillable(fg[1], fg[0]) and formtalk.sounds(text, self.form_memo(), time.monotonic(), known)

    def form_talk(self, text: str, mode=None, ask: Optional[Callable[[list], str]] = None, sure: bool = True, known=None) -> Optional[RunReport]:
        """他说的是填眼前这张表就填好、核对完再回来；不是就回 None，什么也没动。ask：本机对不全时，发一小段字问模型。"""
        if not self.form_wants(text, known) or self._keys_off():
            return None
        mode, t0 = ExecutionMode.parse(mode) if mode is not None else self.mode, time.perf_counter()
        self.sync_cursor_settings()
        rep = RunReport(text=formtalk.redact(text), mode=mode.value, route="form", rounds=1)      # 嘴上带出来的密码不留底
        try:
            frame, elements = self.observe()
        except Exception as e:
            self.log(f"填表前没看到屏幕：{type(e).__name__}")
            return None
        rep.timing["capture_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        self._shut = ""
        try:
            return self._form_go(_Ctx(self, rep, mode, frame, elements, t0), text, ask, sure, known)
        except _ShutOut:
            rep.done, rep.extra["shut_out"] = self._shut, self._shut
            return rep

    def _form_go(self, ctx: "_Ctx", text: str, ask: Optional[Callable[[list], str]] = None, sure: bool = True, known=None) -> Optional[RunReport]:
        t0, now = time.perf_counter(), time.monotonic()
        ctx.elements = self._form_top(ctx.elements, ctx.frame)
        boxes, memo = formtalk.boxes_of(ctx.elements), self.form_memo()
        if memo is not None and formtalk.find_again(memo.last, boxes) is None and formtalk.find_again(memo.asked, boxes) is None:
            memo = None      # 同一个窗口，已经是另一页了
        talk = formtalk.understand(text, boxes, memo, now, known, sure)
        ctx.rep.timing["form_hear_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if talk is None:
            return None
        if talk.held:
            ctx.rep.route, ctx.rep.rounds, ctx.rep.done = "form", 1, "好，没发，都还在。"
            memo.at = now
            return ctx.finish()
        if talk.send:
            el = formtalk.send_button(ctx.elements, talk.send, text)
            if el is None or heavy.unsaid(el.name, text) - ({"submit", "send"} if talk.send in ("提交", "发送") else set()):
                return None      # 没有这个按钮、按了收不回来他又没明说的（“提交订单”）：照平常的路走
            ctx.rep.route, ctx.rep.rounds = "form", 1
            return self._form_press(ctx, boxes, memo or formtalk.Memo(), el, talk.send)
        if memo is not None and talk.missing and not talk.steps and not talk.ask and ctx.mode.executes:      # 正填着的表，他点了名的那栏眼前没有：往下翻一翻
            seen, down = {b.key for b in boxes}, 0
            while down < 4 and (more := self._form_down(ctx, boxes)):
                down, boxes = down + 1, more
                found = formtalk.understand(text, boxes, memo, now, known, sure)
                if found is not None and any(st.box.key not in seen for st in found.steps):
                    talk = found
                    break
            else:
                for _ in range(down):
                    self._form_scroll(ctx, boxes, "up")
                return None
        if ask is not None and (talk.puzzle or talk.doubt or talk.missing and any(not b.kinds and b.name for b in boxes)):
            t1 = time.perf_counter()
            more = formtalk.read_answer(ask(formtalk.question(text, boxes, memo)), text, boxes)
            ctx.rep.timing["form_ask_ms"] = round((time.perf_counter() - t1) * 1000, 1)
            if self.cancel.is_set():
                ctx.rep.stopped = True
                return ctx.rep
            if talk.doubt and more is not None:
                if not more.steps and not more.ask:
                    return None      # 模型说他不是在填这张表
                talk = more
            elif more is not None:
                has = [st.box for st in talk.steps]
                talk.steps += [st for st in more.steps if st.box not in has or st.box.type == "check"]
                if more.steps:
                    talk.puzzle, talk.missing = "", []
                elif more.ask and not talk.ask:
                    talk.ask, talk.puzzle, talk.missing = more.ask, "", []
        if talk.doubt:      # 没问到：先跟他对一句，不乱写
            box, talk.puzzle = talk.asked, ""
            if talk.steps:
                st = talk.steps[0]
                talk = formtalk.Talk(ask=f"「{st.value[:16]}」填在{(memo.say(box) if memo else box.say)}这一栏吗？", asked=box, choose=([box], st.value), sure=True)
            else:
                talk = formtalk.Talk(ask=("" if box.type in ("radio", "pick") else f"「{text.strip('。.，, ')[:16]}」没找到是哪一栏。") + formtalk.ask_for(box, memo.say(box) if memo else ""), asked=box, sure=True)
        if not talk.steps and not (talk.ask or talk.closing or talk.skip or talk.begin) and (talk.missing or not talk.sure):
            return None      # 说的那栏眼前没有：可能要往下翻，让看着屏幕的去找
        ctx.rep.route, ctx.rep.rounds = "form", 1
        return self._form_do(ctx, boxes, talk, memo or formtalk.Memo(), text)

    def _form_do(self, ctx: "_Ctx", boxes: List[formtalk.Box], talk: formtalk.Talk, memo: formtalk.Memo, text: str = "") -> Optional[RunReport]:
        rep, wrote, bad, handed = ctx.rep, [], [], []
        memo.where, slow = self._form_where(), False
        done: set = set()
        before = list(boxes)

        def go(steps: list) -> None:
            nonlocal boxes, slow
            order = {id(b): i for i, b in enumerate(boxes)}
            for i, st in enumerate(sorted(steps, key=lambda st: (st.how == "hand", order.get(id(st.box), 0)))):      # 人自己打的放最后：光标要停在那儿
                if st.how == "hand" and handed:
                    handed.append(st)
                    continue
                if done and ctx.mode.executes and not slow:      # 上一栏写完，下面可能冒出一行提示，把后面的框往下推了
                    t = time.perf_counter()
                    boxes = self._form_look(ctx) or boxes
                    slow = time.perf_counter() - t > 0.25
                box = self._form_reach(ctx, formtalk.find_again(st.box, boxes) or st.box)
                if st.opt is not None:
                    st.opt = next((o for o in [*box.options, box.el] if o.name == st.opt.name), st.opt)
                st.box = box
                done.add(box.key)
                if st.word:
                    memo.called[box.key] = st.word
                why = self._form_step(ctx, st, memo)
                if st.how == "hand":
                    handed.append(st)
                    st.value = "" if why else "放好了"
                elif why:
                    bad.append((st, why))
                    if ctx.finished:
                        break
                else:
                    wrote.append(st)
                    memo.last = box
                    memo.filled.pop(box.key, None) if st.how == "clear" else memo.filled.__setitem__(box.key, st.value)
        try:
            go(talk.steps)
            seen = {b.key for b in before}
            for _ in range(5):      # 说了的还有几栏在下面：往下翻着接着填
                if not (talk.missing and wrote and text and ctx.mode.executes) or ctx.finished or handed:
                    break
                if not {b.key for b in boxes} - seen:      # 刚才为了够着最后几栏已经滚过一点：先看露出来的
                    more = self._form_down(ctx, boxes)
                    if not more:
                        break
                    boxes = more
                seen |= {b.key for b in boxes}
                left = formtalk.understand(text, boxes, memo, time.monotonic())
                if left is None:
                    continue
                go([st for st in left.steps if st.box.key not in done])
                talk.missing = [w for w in talk.missing if w in left.missing]
                handed = handed if any(st.box.key in done for st in handed) else []
        except _Stop:
            rep.stopped = True
        self._form = memo
        memo.at, memo.boxes = time.monotonic(), boxes
        rep.timing["form"] = {"matched": [{"field": st.word or st.box.say, "element_id": st.box.el.id, "element_name": st.box.el.name, "score": 1.0} for st in wrote],
                              "unmatched": list(talk.missing), "skipped_sensitive": [st.word or st.box.say for st in handed]}
        if rep.stopped or ctx.finished:
            return ctx.finish()
        if len(bad) == 1 and not wrote and not handed and bad[0][1] == _NO_LIST:      # 点了没弹出选项：不是平常的下拉框，让看着屏幕的去弄
            rep.route, rep.rounds, self._form = "", 0, None
            return None
        said = self._form_said(wrote, bad, memo)
        asked = None
        if handed:
            names = "和".join(dict.fromkeys(st.word or st.box.say for st in handed))
            said.append(f"{names}你自己打" + ("，光标放好了。" if handed[0].value else "。"))
        if talk.submit and not bad and not handed and not talk.puzzle and not talk.missing and not talk.ask:
            said.append(self._form_send(ctx))
        elif talk.ask:
            asked, ask = talk.asked, talk.ask
            if asked is not None:
                asked = formtalk.find_again(asked, boxes)
            if talk.redo and wrote:
                said = []
            said.append(ask)
        elif bad:
            asked = bad[0][0].box
        elif talk.closing:
            said.append("好，先填到这。")
        else:
            if talk.skip is not None:
                memo.skipped.add(talk.skip.key)
            if talk.missing:
                said.append(f"没看到{'、'.join(dict.fromkeys(talk.missing))}这一栏。")
            if talk.puzzle:
                said.append(f"「{talk.puzzle.strip(' ，,')[:16]}」没听准是哪一栏。" if wrote or handed else f"没听准要填哪一栏。这页有{'、'.join(b.say for b in boxes if b.type != 'check')[:40]}。")
            elif len(wrote) == 1 and wrote[0].how == "clear":
                asked = wrote[0].box
                said.append(formtalk.ask_for(asked, memo.say(asked)))
            elif not handed:
                t = time.perf_counter()
                after = talk.skip or memo.last
                asked = formtalk.next_box(boxes, formtalk.find_again(after, boxes), memo, self._form_value)
                rep.timing["form_next_ms"] = round((time.perf_counter() - t) * 1000, 2)
                if asked is None and wrote and ctx.mode.executes and formtalk.send_button(ctx.elements, "提交") is None and formtalk.send_button(ctx.elements, "保存") is None \
                        and formtalk.send_button(ctx.elements, "下一步") is None and (more := self._form_down(ctx, boxes)):      # 眼前的都填了，可没见着提交按钮：下面多半还有
                    boxes = memo.boxes = more
                    asked = formtalk.next_box(boxes, None, memo, self._form_value)
                said.append(formtalk.ask_for(asked, memo.say(asked)) if asked is not None else self._form_rest(ctx, boxes, memo, bool(wrote)))
        memo.misses = memo.misses + 1 if talk.redo else 0
        memo.asked, memo.choose = asked, talk.choose
        rep.done = "".join(x for x in said if x)
        self._form = None if talk.closing else memo
        return ctx.finish()

    def _form_top(self, elements: ElementTable, frame: ScreenFrame) -> ElementTable:
        """盖着对话框的页面，只留对话框里的。"""
        every = [*elements, *getattr(elements, "masked", ())]
        keep = formtalk.on_top(every, frame.pixels)
        return elements if len(keep) == len(every) else ElementTable(keep)

    def _form_look(self, ctx: "_Ctx") -> List[formtalk.Box]:
        try:
            ctx.elements = self._form_top(self.backend.elements(ctx.frame), ctx.frame)
        except Exception as e:
            self.log(f"填表时没读到控件：{type(e).__name__}")
            return []
        return formtalk.boxes_of(ctx.elements)

    def _form_scroll(self, ctx: "_Ctx", boxes: List[formtalk.Box], way: str = "down") -> List[formtalk.Box]:
        """在表上滚半屏多一点。滚轮落在框的左边一点：落在框里会改掉数字、下拉。没滚动回空的。"""
        spots = [b.el.bounds for b in boxes] or [(ctx.frame.width // 2, 0, 0, 0)]
        was = {(b.key, b.el.bounds[1]) for b in boxes}
        top, low = self._form_span(ctx)
        if self._form_act(ctx, "scroll", x=max(4, min(b[0] for b in spots) - 14), y=(top + low) // 2, direction=way, amount=5):
            return []
        end = time.monotonic() + 0.4
        while time.monotonic() < end and not self.cancel.is_set():
            time.sleep(0.04)
            now = self._form_look(ctx)
            if now and {(b.key, b.el.bounds[1]) for b in now} != was:
                time.sleep(0.05)
                return self._form_look(ctx) or now      # 带动画的滚动，停稳了再读一次
        return []

    def _form_down(self, ctx: "_Ctx", boxes: List[formtalk.Box]) -> List[formtalk.Box]:
        """往下翻一段；没有新的栏露出来就是到底了。"""
        now = self._form_scroll(ctx, boxes)
        return now if {b.key for b in now} - {b.key for b in boxes} or now and max(b.el.bounds[1] for b in boxes) - max(b.el.bounds[1] for b in now) > 20 else []

    def _form_span(self, ctx: "_Ctx") -> Tuple[int, int]:
        try:
            box = self.backend.front_box()
        except Exception:  # noqa: BLE001
            box = None
        return (max(0, box[1]), min(ctx.frame.height, box[3])) if box else (0, ctx.frame.height)

    def _form_reach(self, ctx: "_Ctx", box: formtalk.Box) -> formtalk.Box:
        """框在窗口外面（有的系统连看不见的也报）：先滚到看得见。"""
        for _ in range(8):
            top, low = self._form_span(ctx)
            y = box.el.center[1]
            if not ctx.mode.executes or top <= y < low - 4:
                break
            boxes = self._form_scroll(ctx, [box], "down" if y >= low - 4 else "up")
            box = formtalk.find_again(box, boxes) or box
            if not boxes:
                break
        return box

    def _form_value(self, box: formtalk.Box) -> Optional[str]:
        """这一栏现在写着什么；问不出来回 None。密码框不读。"""
        if box.type == "secret" or box.el.sensitive:
            return None
        try:
            got = self.backend.box_text(box.el)
        except Exception:
            got = None
        return got if isinstance(got, str) else box.el.value or None

    def _form_act(self, ctx: "_Ctx", verb: str, el=None, **kw) -> str:
        """经安全检查做一步。做成回空串，没做成回原因。"""
        if el is not None:
            kw.update(x=el.center[0], y=el.center[1], element_id=None if el.sensitive else el.id, label=(el.name or "")[:40])
        cmd = ActionCommand(verb=verb, source="form", **kw)
        ctx.handle(cmd)
        last = ctx.rep.results[-1] if ctx.rep.results else None
        return "" if last is not None and last.status in ("executed", "dry-run") else (last.detail if last is not None else "") or "没做成"

    def _form_settles(self, box: formtalk.Box, ok: Callable[[str], bool], most: float = 0.4) -> Tuple[Optional[bool], str]:
        """读回来核对：网页收字要一小会儿，没对上就再读几次。读不了回 None。"""
        end = time.monotonic() + most
        while True:
            got = self.backend.box_text(box.el) if not box.el.sensitive else None
            if not isinstance(got, str):
                return None, ""
            if ok(got) or time.monotonic() >= end or self.cancel.is_set():
                return ok(got), got
            time.sleep(0.03)

    def _form_step(self, ctx: "_Ctx", st: formtalk.Step, memo: formtalk.Memo) -> str:
        """做一栏。成了回空串；没成回一句照实的话。"""
        box, mod = st.box, self._mod()
        if st.how == "hand":
            return self._form_act(ctx, "click", box.el)
        if st.how in ("tick", "untick"):
            opt, want = st.opt or box.el, "0" if st.how == "untick" else "1"
            one = formtalk.Box(opt, "check", opt.name)
            for _ in range(2):
                now = self._form_settles(one, lambda got: got == want, 0.0)[0] if ctx.mode.executes else None
                if now:
                    return ""      # 本来就是这样：再点一下反而点掉了
                if why := self._form_act(ctx, "click", opt):
                    return why
                now = self._form_settles(one, lambda got: got == want)[0] if ctx.mode.executes else None
                if now is not False:
                    return ""
            return "点了没反应"
        if st.how == "pick":
            return self._form_pick(ctx, st)
        was = self._form_value(box)
        st.changed = bool(was) and not formtalk.is_empty(box, was) and not formtalk.same_value(box, st.value, was) or st.how == "write" and was is None and box.key in memo.filled
        want = "" if st.how == "clear" else st.value if st.how == "write" or not was else was + st.value
        got = ""
        for again in range(2):
            if again:      # 没对上：可能框挪了地方，重新找到它再写一遍
                box = st.box = formtalk.find_again(box, self._form_look(ctx)) or box
                was = got
            if why := self._form_act(ctx, "click", box.el):
                return why
            if st.how == "add" and not again:
                why = (self._form_act(ctx, "press", keys=(mod, "down" if mod == "cmd" else "end")) if was != "" else "") or self._form_act(ctx, "type", text=st.value)
            else:
                known_empty = was == "" or was is not None and formtalk.is_empty(box, was) and not box.el.value
                if not known_empty:      # 空着的不去全选、清空：万一没点进去，全选的是整页
                    why = self._form_act(ctx, "press", keys=(mod, "a")) or self._form_act(ctx, "press", keys=("backspace",))
                why = why or (self._form_act(ctx, "type", text=want) if want else "")
            if why:
                return why
            if not ctx.mode.executes:
                return ""
            ok, got = self._form_settles(box, lambda now: formtalk.same_value(box, want, now) if want else formtalk.is_empty(box, now))
            if ok is not False:
                return ""
        return "没写进去" if formtalk.is_empty(box, got) else f"没写对，框里现在是「{got.strip()[:24]}」"

    def _form_open(self, ctx: "_Ctx", st: formtalk.Step, had: set, alike) -> Tuple[bool, str]:
        """点开以后，系统报得出一项项的，直接点那一项：不用认字，零点几秒的事。报不出来就回 (False, "")，换认字的办法接着选。"""
        proc, grab = (self._foreground_fast() or ("", ""))[1], getattr(self.backend, "grab", None)
        ctx.opened = None
        if proc in self._no_list:
            return False, ""
        try:
            before = grab() if grab is not None else self.backend.capture().pixels
        except Exception:  # noqa: BLE001
            return False, ""
        if self._form_act(ctx, "click", st.box.el):
            return False, ""
        ctx.opened, new = before, []
        end = time.monotonic() + 0.3
        while not new and time.monotonic() < end and not self.cancel.is_set():
            time.sleep(0.02)
            with contextlib.suppress(Exception):
                new = [e for e in self.backend.elements(ctx.frame) if e.role.lower() in ("listitem", "menuitem", "option", "label") and (e.role, e.name) not in had and e.name.strip()]
        if not new:
            if self.aimer.reader is not None:
                self._no_list.add(proc)
            return False, ""
        hit = formtalk.option(new, st.value)
        if hit is None:
            return False, ""      # 长列表，要的那一项还没滚出来
        ctx.opened = None
        if why := self._form_act(ctx, "click", hit):
            return True, why
        ok, got = self._form_settles(st.box, lambda now: alike(now) or formtalk.option([replace(hit, name=now)], hit.name) is not None)
        if ok is not False:
            st.value = hit.name.strip()
        return True, "" if ok is not False else f"没选对，框里现在是「{got.strip()[:20]}」"

    def _form_pick(self, ctx: "_Ctx", st: formtalk.Step) -> str:
        """选不成就把点开的那一片收起来：不收，下一栏点不着。"""
        why = self._form_choose(ctx, st)
        ctx.opened = None
        if why and ctx.mode.executes and not ctx.finished:
            self._form_act(ctx, "press", keys=("esc",))
        return why

    def _form_choose(self, ctx: "_Ctx", st: formtalk.Step) -> str:
        """下拉框：选好了读得出来；认不了字的电脑上，点开以后到控件表里找那一项。"""
        box, want = st.box, st.value
        alike = lambda got: formtalk.option([replace(box.el, name=got)], want) is not None      # noqa: E731
        now = self._form_value(box) if ctx.mode.executes else None
        if now and alike(now):
            return ""
        had = {(e.role, e.name) for e in ctx.elements}
        done, why = self._form_open(ctx, st, had, alike) if ctx.mode.executes else (False, "")
        if done:
            return why
        why = self._form_act(ctx, "pick", box.el, text=want)
        if why := why or (got if (got := ctx.rep.results[-1].detail if ctx.rep.results else "").startswith("没选成") else ""):
            ctx.round_failed, ctx.notes = False, []
            tell = re.search(r"有：(.+)$|好几项都像：(.+?)，写", why)
            return f"没选成，里面有{(tell[1] or tell[2])[:40]}" if tell else _NO_LIST if "没看到选项" in why else "没选成"
        if ctx.picked or not ctx.mode.executes:
            ctx.picked = False
            return ""
        if not self._form_settles(box, alike, 0.0)[0]:
            ctx.round_failed, ctx.notes = False, []
            end = time.monotonic() + 1.0
            while time.monotonic() < end and not self.cancel.is_set():
                self._form_look(ctx)
                new = [e for e in ctx.elements if e.role.lower() in ("listitem", "menuitem", "option", "radio", "label") and (e.role, e.name) not in had]
                hit = formtalk.option(new, want)
                if hit is not None:
                    if why := self._form_act(ctx, "click", hit):
                        return why
                    break
                if new:
                    return f"没选成，里面有{'、'.join(e.name.strip()[:8] for e in new[:6])}"
                time.sleep(0.05)
            else:
                return _NO_LIST
        ok, got = self._form_settles(box, alike)
        return "" if ok is not False else f"没选对，框里现在是「{got.strip()[:20]}」"

    def _form_said(self, wrote: list, bad: list, memo: formtalk.Memo) -> List[str]:
        out, names = [], [(st.word if st.word and st.how != "tick" else "") or memo.say(st.box) for st in wrote]
        writes = [(n, st) for n, st in zip(names, wrote) if st.how in ("write", "add", "pick") and not formtalk.repeats(st.box)]
        private = [n for n, st in writes if st.box.kind == "idno"]      # 证件号照写，不念出来
        writes = [(n, st) for n, st in writes if st.box.kind != "idno"]
        out += [f"{'、'.join(private)}写好了。"] if private else []
        if len(writes) == 1:
            n, st = writes[0]
            out.append(f"{n}改成{st.value[:40]}了。" if st.changed and st.how == "write" else f"{n}{'选好了' if st.how == 'pick' else '补上了' if st.how == 'add' else '写好了'}：{st.value[:40]}{'……' if len(st.value) > 40 else ''}。")
        elif writes:
            out.append("写好了：" + "，".join(f"{n} {st.value[:24]}" for n, st in writes) + "。" if len(writes) <= 4 and all(len(st.value) <= 24 for _, st in writes)
                       else f"写好了 {len(writes)} 栏：{'、'.join(n for n, _ in writes)}。")
        ticks = [st for st in wrote if st.how == "tick" and st.box.type == "check"]
        out += [f"{memo.say(st.box)}选了{st.value}。" if st.box.name or st.box.kinds else f"选了{st.value}。" for st in wrote if st.how == "tick" and st.box.type == "radio"]
        out += [f"「{'」「'.join(st.box.name[:14] for st in ticks)}」勾上了。"] if ticks else []
        out += [f"「{formtalk._short(st.box.name)}」的勾去掉了。" for st in wrote if st.how == "untick"]
        clears = [n for n, st in zip(names, wrote) if st.how == "clear"]
        out += [f"{'、'.join(clears)}清空了。"] if clears else []
        return out + [f"{(st.word if st.box.type != 'check' else '') or memo.say(st.box)}{why if re.match('没|点', why) else '没做成：' + why[:40]}。" for st, why in bad]

    def _form_rest(self, ctx: "_Ctx", boxes: List[formtalk.Box], memo: formtalk.Memo, wrote: bool) -> str:
        """能写的都写了：剩密码就把光标放过去；同意条款没勾的提一句，不替他勾。"""
        own = [b for b in boxes if b.type == "secret"]
        if own and own[0].key not in memo.skipped:
            memo.skipped.add(own[0].key)
            names = "、".join(dict.fromkeys(b.say for b in own[:2]))
            return f"就剩{names}了，" + ("你来打。" if self._form_act(ctx, "click", own[0].el) else "光标放好了，你来打。")
        terms = next((b for b in boxes if b.type == "check" and formtalk.is_terms(b)), None)
        if terms is not None and self._form_value(terms) == "0":
            return f"都填好了，「{terms.name[:14]}」还没勾。"
        if any(b.type == "text" and not b.name and b.key not in memo.filled and formtalk.is_empty(b, self._form_value(b)) for b in boxes):
            return ""      # 还有没名字的框空着，问也问不清，别说“都填好了”
        return "别的都写好了。" if own else "都填好了。" if len([b for b in boxes if b.type != "check"]) > 1 else ""

    def _form_send(self, ctx: "_Ctx") -> str:
        """一句话里连着说了要提交：填好了就去按那个按钮。"""
        self._form_look(ctx)
        el = formtalk.send_button(ctx.elements, "提交") or forms.submit_button(ctx.elements)
        if el is None:
            return "没看到提交按钮，你点一下。"
        if heavy.unsaid(el.name, ctx.rep.text) - {"submit", "send"}:
            return f"「{el.name.strip()[:10]}」按了收不回来，要按你再说一声。"
        return self._form_after(ctx, el, self._form)

    def _form_press(self, ctx: "_Ctx", boxes: List[formtalk.Box], memo: formtalk.Memo, el: UIElement, word: str) -> RunReport:
        """他说“提交”：密码明摆着还空着就提一句，他再说一遍就照办。"""
        rep, self._form = ctx.rep, memo
        memo.where, memo.boxes, memo.at = self._form_where(), boxes, time.monotonic()
        if memo.last is None and memo.asked is None:
            memo.last = next((b for b in boxes if b.type != "check"), None)
        blank = next((b for b in boxes if b.type == "secret" and self._form_blank(b, ctx.frame)), None) if ctx.mode.executes else None
        if blank is not None and memo.warned != word and word not in ("保存", "下一步"):
            memo.warned = word
            self._form_act(ctx, "click", blank.el)
            rep.done = f"{blank.say}还空着，光标放好了。打好再说一声；就这样{word}，也再说一声。"
            return ctx.finish()
        if word == "发送" and formtalk.mail(boxes) and ctx.mode.executes:
            ctx.check = lambda: self._mail_changed(memo, boxes)      # 倒数完再对一遍
            if why := ctx.check():
                rep.done = why
                return ctx.finish()
        rep.done = self._form_after(ctx, el, memo)
        if rep.extra.get("unsent"):
            rep.done = rep.extra["unsent"]
        return ctx.finish()

    def _mail_changed(self, memo: formtalk.Memo, boxes: List[formtalk.Box]) -> str:
        """发邮件前：收件人空着、哪一栏跟刚写的不一样，就先不发，说清楚。再说一声“发吧”就照现在这样发。"""
        for b in boxes:
            got, want = self.backend.box_text(b.el), memo.filled.get(b.key)
            if not isinstance(got, str):
                continue
            if b.el.name.strip().startswith("收件人") and not got.strip():
                return "收件人还空着，没发。"
            if want and not formtalk.same_value(b, want, got):
                memo.filled[b.key] = got
                return f"{memo.say(b)}现在写的是「{got[:24]}」，跟刚才的不一样，没发。就这样发的话，再说一声。"
        return ""

    @staticmethod
    def _form_blank(box: formtalk.Box, frame: ScreenFrame) -> bool:
        """密码框读不了，看画面：里头一片空白才算空着。一根光标不算有字；有灰色提示语的分不清，当有字。"""
        if frame.pixels is None:
            return False
        x, y, w, h = box.el.bounds
        part = frame.pixels[max(0, y + h // 5):y + h - h // 5, max(0, x + 5):x + int(w * 0.8), :3].astype(np.int16)
        return part.size > 0 and int((np.abs(part - np.median(part, axis=(0, 1))).max(axis=2) > 40).any(axis=0).sum()) <= 3

    def _form_after(self, ctx: "_Ctx", el: UIElement, memo: Optional[formtalk.Memo], most: float = 1.2) -> str:
        """按下去，再看出了什么事：换了一页、说哪里不对、说成功了，还是没动静。"""
        name, old, was = el.name.strip()[:10], ctx.frame, {b.key for b in formtalk.boxes_of(ctx.elements)}
        with contextlib.suppress(Exception):
            old = self.backend.capture() if ctx.mode.executes else ctx.frame
        if why := self._form_act(ctx, "click", el):
            return f"「{name}」没点：{why[:30]}。"
        if not ctx.mode.executes:
            return f"点了「{name}」。"
        end, last, moved, seen = time.monotonic() + most, None, False, None
        boxes, words, turned, wrong = [], [], False, ""
        while time.monotonic() < end and not self.cancel.is_set():
            time.sleep(0.06)
            with contextlib.suppress(Exception):
                ctx.frame = self.backend.capture()
            now = ctx.frame.pixels
            if now is None or old.pixels is None:
                break
            changed = now.shape != old.pixels.shape
            if not changed:
                diff = np.abs(now[::3, ::3, :3].astype(np.int16) - old.pixels[::3, ::3, :3]).max(axis=2) > 40
                x, y, w, h = el.bounds
                diff[max(0, y - 8) // 3:(y + h + 8) // 3 + 1, max(0, x - 8) // 3:(x + w + 8) // 3 + 1] = False      # 按钮自己变个色不算
                changed = bool(diff.sum() > 40)
            moved = moved or changed
            still = last is not None and last.shape == now.shape and bool((last[::4, ::4, :3] == now[::4, ::4, :3]).all())
            last = now
            if not (changed and still) or seen is not None and seen.shape == now.shape and bool((seen[::4, ::4, :3] == now[::4, ::4, :3]).all()):
                continue
            seen = now      # 动过，又停下来了。光是原来那个框的光标没了也算动过，所以看看是不是真有话说；没有就接着等，网页回话常常要几百毫秒
            boxes, words, turned, wrong = self._form_told(ctx, old, was)
            if turned and boxes or wrong or any(formtalk.PLEASED.search(w) for w in words):
                break
        self.invalidate_frame()
        if seen is None or ctx.frame.pixels is not seen:
            boxes, words, turned, wrong = self._form_told(ctx, old, was, moved)
        if wrong and not turned:
            box = formtalk.about(wrong, boxes)
            if memo is not None:
                memo.asked, memo.boxes, memo.at, memo.choose = box, boxes, time.monotonic(), ()
                if box is not None:
                    memo.filled.pop(box.key, None)
            return f"点了「{name}」，页面说「{wrong[:28]}」。" + (formtalk.ask_for(box, memo.say(box)) if box is not None and memo is not None and box.type != "secret" else "")
        fine = next((w for w in words if formtalk.PLEASED.search(w)), "")
        if fine:
            self._form = None
            return f"点了「{name}」，页面说「{fine[:24]}」。"
        if turned:
            fresh = formtalk.Memo(self._form_where(), time.monotonic(), boxes)
            fresh.asked = formtalk.next_box(boxes, None, fresh, self._form_value)
            self._form = fresh if fresh.asked is not None else None
            return f"点了「{name}」，换到下一页了。" + (formtalk.ask_for(fresh.asked) if fresh.asked is not None else "")
        return f"点了「{name}」。" if moved else f"点了「{name}」，页面没什么变化。"

    def _form_told(self, ctx: "_Ctx", old: ScreenFrame, was: set, moved: bool = True) -> Tuple[List[formtalk.Box], List[str], bool, str]:
        """按完以后的样子 →（现在的框, 新冒出来的字, 是不是换了一页, 哪句在说不对）。"""
        boxes = self._form_look(ctx)
        turned = bool(was) and len({b.key for b in boxes} & was) * 2 < len(was) or ctx.frame.window_title != old.window_title
        words = self._form_news(old, ctx.frame) if moved and not (turned and boxes) else []
        return boxes, words, turned, next((w for w in words if formtalk.COMPLAINS.search(w)), "")

    def _form_news(self, old: ScreenFrame, now: ScreenFrame) -> List[str]:
        """按完以后新冒出来的字。只认变了的那几块，认不了字就没有。"""
        if self.aimer.reader is None or now.pixels is None or old.pixels is None:
            return []
        lines = self.aimer.reader.read(now.pixels, None, 1) or []
        if now.pixels.shape != old.pixels.shape:
            return [ln.text.strip() for ln in lines]
        diff = np.abs(now.pixels[..., :3].astype(np.int16) - old.pixels[..., :3]).max(axis=2) > 40
        out = []
        for ln in lines:
            l, t, rr, b = ln.box
            part = diff[max(0, t):b, max(0, l):rr]
            if part.size and part.mean() > 0.05:
                out.append(ln.text.strip())
        return out

    def _run_form(self, ctx: "_Ctx", fields: dict, clear_first: bool = True, submit: bool = False,
                  fallback_to_planner: bool = False) -> RunReport:
        rep = ctx.rep
        rep.route = "form"
        rep.rounds = 1
        plan = forms.plan_form_fill(ctx.elements, fields, ctx.frame.platform, clear_first=clear_first, submit=submit)
        rep.timing["form"] = plan.to_dict()
        if plan.dsl:
            parser = LineParser(ctx.frame.width, ctx.frame.height, "norm1000", ctx.elements, source="form")
            cmds = parser.parse_all("\n".join(plan.dsl) + "\n")
            try:
                for cmd in cmds:
                    ctx.handle(cmd)
            except _Stop:
                rep.stopped = True
            rep.parse_errors += [list(e) for e in parser.errors]
        if plan.unmatched and fallback_to_planner and self.planner is not None and not rep.stopped:
            rem = {k: fields[k] for k in plan.unmatched if k in fields}
            rep.route = "form+planner"
            return self._plan_loop(ctx, "继续填写表单剩余字段：" + json.dumps(rem, ensure_ascii=False))
        if not plan.matched and not rep.errors:
            if plan.skipped_sensitive:
                rep.done = f"已按安全策略跳过敏感字段（{'、'.join(plan.skipped_sensitive)}），请手动输入"
            elif plan.unmatched:
                rep.done = f"当前窗口未找到匹配输入框（{'、'.join(plan.unmatched)}）"
        else:
            parts = [f"已填写 {len(plan.matched)} 项"]
            if plan.skipped_sensitive:
                parts.append(f"跳过敏感项 {len(plan.skipped_sensitive)} 个")
            if plan.unmatched:
                parts.append(f"未匹配 {len(plan.unmatched)} 项")
            rep.done = "，".join(parts)
        return ctx.finish()

    # ------------------------------------------------------------ 记事本：开一份、往里写、收回一句

    def _press_now(self, verb: str, **kw) -> bool:
        plat = Platform.parse(getattr(self.backend, "platform", None) or Platform.current())
        fg = self._foreground_fast() or ("", "")
        rep = RunReport(text=verb, mode=self.mode.value, route="note", rounds=1)
        ctx = _Ctx(self, rep, self.mode, ScreenFrame(1, 1, platform=plat, window_title=fg[0], process_name=fg[1]), ElementTable(), time.perf_counter())
        try:
            ctx.handle(ActionCommand(verb=verb, raw=verb, source="note", **kw))
        except _Stop:
            return False
        self.invalidate_frame()
        return bool(rep.results) and rep.results[-1].status == "executed"

    def _mod(self) -> str:
        return Platform.parse(getattr(self.backend, "platform", None) or Platform.current()).primary_modifier

    def _new_note(self) -> bool:
        """新建一份，等到光标真落在空白的地方。只按一次：多按一次就多一份。"""
        window, was = self.backend.new_page_keys(), self.backend.front_hwnd()
        if window:      # 老记事本一个窗口只放一份，ctrl+n 会弹出“要不要保存”挡在前面：另开一个窗口
            return self._press_now("press", keys=window) and self._until(lambda: self.backend.front_hwnd() != was and self.backend.typed_text() == "", 3.0)
        if not self._press_now("press", keys=(self._mod(), "n")):
            return False
        end = time.monotonic() + 2.0
        while time.monotonic() < end and not self.cancel.is_set():
            got = self.backend.typed_text()
            if got == "":
                return True
            time.sleep(0.05 if got is not None else 0.3)
            if got is None and time.monotonic() > end - 1.4:
                break      # 这个系统读不到光标处的字：等窗口画出来就行
        return self.backend.typed_text() in (None, "")

    def open_note(self, what: str, new: bool) -> Tuple[bool, str, bool, str]:
        """→ (成没成, 软件名, 是不是空白的新一份, 没成的话怎么说)"""
        if not self.mode.executes:
            return False, "", False, ""
        fg = self._foreground_fast() or ("", "")
        here = notepads.pad(fg[1]) if re.fullmatch(notepads.PAD, what or "", re.I) else notepads.writes(fg[1])
        opened = False
        if what and not (here and apps.default_index().resolve(what, wait=False).target.lower().startswith(fg[1].lower()[:6])):
            if not self._press_now("open", text=re.sub(r"(?<=.)文[档稿]$", "", what)):
                return False, "", False, f"{what}没打开。"
            if not self._until(lambda: notepads.writes((self._foreground_fast() or ("", ""))[1]), 6.0):
                return False, "", False, f"{what}还没出来，等它一下。"
            opened = True
        if new:
            if not (opened and self._until(self._blank_note, 0.8)) and not self._new_note():      # 刚打开就给了一份空白的，别再多开一份
                return False, "", False, "没新建成。"
        return True, (self._foreground_fast() or ("", ""))[1], new, ""

    def _blank_note(self) -> bool:
        now, title = self.backend.typed_text(), (self._foreground_fast() or ("", ""))[0]
        return now == "" or now is None and re.match(r"(?:未命名|无标题|新建文本文档|untitled|new document)", title, re.I) is not None

    def write_note(self, text: str, fresh: bool) -> Tuple[bool, str]:
        """把这句写在光标处，读回来核对。刚打开、里面原来有东西的，先另起一份，不往他旧的里面掺。"""
        if not fresh and not self._blank_note() and not self._new_note():
            return False, "没新建成，这句还没写进去。"
        before = self.backend.typed_text()
        rep = self.type_text(text)
        if not rep.ok:
            return False, "" if rep.stopped else "没写进去，你点一下要写的地方。"
        flat = lambda s: re.sub(r"\s+", "", s or "")      # noqa: E731
        if before is not None and not self._until(lambda: flat(text)[-8:] in flat(self.backend.typed_text()), 1.5):
            return False, "没写进去，你点一下要写的地方。"
        return True, ""

    def take_back(self, text: str) -> bool:
        """收回刚写的那句：光标前面确实还是它，才一个个退掉。"""
        now = self.backend.typed_text()
        if now is not None and not now.endswith(text):
            return False
        done = self.backend.drop_last(text)
        if done is not None:
            return done
        for _ in range(min(len(text), 300)):
            if not self._press_now("press", keys=("backspace",)):
                return False
        return now is None or self._until(lambda: self.backend.typed_text() == now[:-len(text)], 1.5)

    def type_text(self, text: str, mode=None, replace: bool = False, enter: bool = False) -> RunReport:
        """零截屏极速打字：直接向当前焦点输入框输入文本（可选先清空、输完回车），全程经过 SafetyGate。"""
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        self.sync_cursor_settings()
        plat = Platform.parse(getattr(self.backend, "platform", None) or Platform.current())
        mod = plat.primary_modifier
        lines: List[str] = []
        if replace:
            lines += [f"press {mod}+a", "press backspace"]
        lines.append(f"type {json.dumps(text, ensure_ascii=False)}")
        if enter:
            lines.append("press enter")
        rep = RunReport(text=text, mode=mode.value, route="type", rounds=1)
        t0 = time.perf_counter()
        fg = self._foreground_fast() or ("", "")
        frame = ScreenFrame(1, 1, platform=plat, window_title=fg[0], process_name=fg[1])
        rep.timing["capture_ms"] = 0.0
        rep.timing["zero_capture"] = True
        ctx = _Ctx(self, rep, mode, frame, ElementTable(), t0)
        parser = LineParser(1, 1, "norm1000", ElementTable(), source="type")
        cmds = parser.parse_all("\n".join(lines) + "\n")
        try:
            for cmd in cmds:
                ctx.handle(cmd)
        except _Stop:
            rep.stopped = True
        rep.parse_errors += [list(e) for e in parser.errors]
        return ctx.finish()

    def fill_form(self, fields: dict, mode=None, clear_first: bool = True, submit: bool = False,
                  fallback_to_planner: bool = False) -> RunReport:
        """结构化自动填表：读取当前窗口无障碍控件表，语义匹配各输入框并安全填写。"""
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        self.sync_cursor_settings()
        rep = RunReport(text="fill_form:" + ",".join(str(k) for k in fields), mode=mode.value, route="form", rounds=1)
        t0 = time.perf_counter()
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            return rep
        rep.timing["capture_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        self.gate.check(frame)
        ctx = _Ctx(self, rep, mode, frame, elements, t0)
        return self._run_form(ctx, fields, clear_first=clear_first, submit=submit, fallback_to_planner=fallback_to_planner)

    def act(self, dsl_text: str, mode=None, coordinate_space: str = "norm1000", source: str = "mcp") -> RunReport:
        """直接执行一段 DSL（MCP desktop_act）：同样经过 SafetyGate 与模式检查。"""
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        self.sync_cursor_settings()
        rep = RunReport(text=dsl_text, mode=mode.value, route="act", rounds=1)
        t0 = time.perf_counter()
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            return rep
        ctx = _Ctx(self, rep, mode, frame, elements, t0)
        parser = LineParser(frame.width, frame.height, coordinate_space, elements, source=source)
        try:
            for cmd in parser.parse_all(dsl_text if dsl_text.endswith("\n") else dsl_text + "\n"):
                ctx.handle(cmd)
        except _Stop:
            rep.stopped = True
        rep.parse_errors += [list(e) for e in parser.errors]
        return ctx.finish()

    # ------------------------------------------------------------ 高阶语义工具：按控件名点击
    def click_element(self, query: str, action: str = "click", mode=None, type_text: Optional[str] = None,
                      replace: bool = False, enter: bool = False) -> RunReport:
        """按控件名（或 #编号）在当前前台窗口无障碍元素表里找最匹配的可用非敏感控件，虚拟光标平滑滑过去执行
        click / double / right / focus；给了 type_text 时在同一次调用里聚焦 →（replace 清空）→ 输入 →（enter 回车）。
        找不到时 errors 非空，并在 candidates 里给出前 5 个可见控件（#id / role / name），供调用方改用编号重试。"""
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        self.sync_cursor_settings()
        query = str(query or "").strip()
        rep = RunReport(text=f"click_element:{query}", mode=mode.value, route="element", rounds=1)
        verb = CLICK_ACTIONS.get(str(action or "click").strip().lower())
        if verb is None:
            rep.errors.append(f"action 只能是 {' / '.join(CLICK_ACTION_NAMES)}")
            return rep
        if not query:
            rep.errors.append("query 不能为空（控件名，或 #编号）")
            return rep
        t0 = time.perf_counter()
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            return rep
        rep.timing["capture_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        self.gate.check(frame)
        el, score, how, ranked = match_element(query, elements, prefer_input=bool(type_text))
        rep.extra["query"] = query
        if el is None:
            size = (frame.width, frame.height)
            rep.extra["matched"] = None
            cands = [element_card(e, sc, "rank", size=size) for sc, e in ranked] if how == "low-confidence" else []
            seen = {c["id"] for c in cands}
            for c in visible_candidates(elements, limit=8, size=size, interactive_first=True):
                if len(cands) >= 8:
                    break
                if c["id"] not in seen:
                    cands.append(c)
                    seen.add(c["id"])
            rep.extra["candidates"] = cands if how == "low-confidence" else cands[:5]
            if how == "low-confidence":
                rep.extra["low_confidence"] = {"best_score": round(float(score), 3), "threshold": MIN_MATCH_SCORE}
                rep.errors.append(f"“{query}”与当前控件的最高匹配度只有 {score:.2f}（低于 {MIN_MATCH_SCORE}），为防误点已拒绝点击；"
                                  "请看 candidates 或调 desktop_observe(image=true, annotate=true) 的 SoM 编号图，用 query=\"#编号\" 精准点")
            else:
                rep.errors.append(f"当前窗口没有与“{query}”匹配的可用控件" + (
                    "；请从 candidates 里挑一个，用 query=\"#编号\" 重试" if rep.extra["candidates"]
                    else "；该窗口没有可读的无障碍控件表，可改用 desktop_observe(image=true) 看图后 desktop_act"))
            rep.timing["total_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            return rep
        rep.extra["matched"] = element_card(el, score, how)
        rep.extra["candidates"] = [element_card(e, sc, "rank") for sc, e in ranked if e.id != el.id][:4]
        warnings: List[str] = []
        if type_text and not el.is_input:
            warnings.append(f"#{el.id}“{el.name}”角色是 {el.role}，不一定能输入文字")
        if warnings:
            rep.extra["warnings"] = warnings
        ctx = _Ctx(self, rep, mode, frame, elements, t0)
        parser = LineParser(frame.width, frame.height, "norm1000", elements, source="mcp")
        if verb == "right":
            cx, cy = el.center
            first = ActionCommand(verb="click", x=cx, y=cy, element_id=el.id, button="right",
                                  raw=f"click #{el.id} right", source="mcp")
        else:
            first = parser.parse_line(f"{verb} #{el.id}")
        lines: List[str] = []
        if type_text:
            if replace:
                lines += [f"press {frame.platform.primary_modifier}+a", "press backspace"]
            lines.append(f"type {json.dumps(str(type_text), ensure_ascii=False)}")
        if enter:
            lines.append("press enter")
        try:
            ctx.handle(first)
            landed = bool(rep.results) and rep.results[-1].status in ("executed", "dry-run")
            if lines and not landed:
                rep.errors.append(f"点击 #{el.id} 没有执行（{rep.results[-1].detail if rep.results else '未知原因'}），"
                                  "为避免输入到错误位置，已跳过后续输入")
            elif lines:
                if type_text and mode is not ExecutionMode.DRY_RUN:
                    # 现代前端输入框点下去后要一两帧才真正拿到焦点：先等落稳再全选 / 打字，避免打到旧焦点或丢首字
                    time.sleep(REPLACE_SETTLE_S if replace else FOCUS_SETTLE_S)
                for cmd in parser.parse_all("\n".join(lines) + "\n"):
                    ctx.handle(cmd)
        except _Stop:
            rep.stopped = True
        rep.parse_errors += [list(e) for e in parser.errors]
        if not rep.errors and not rep.stopped:
            rep.done = f"已{CLICK_ACTION_LABELS[verb]}“{el.name}”" + ("并输入文字" if type_text else "")
        return ctx.finish()

    # ------------------------------------------------------------ 高阶语义工具：系统文件弹窗上传
    def upload_files(self, paths=None, folder: Optional[str] = None, kind: str = "media",
                     limit: int = _upload.DEFAULT_LIMIT, mode=None, select_all: bool = False, submit: bool = True,
                     force: bool = False, list_open: Optional[Callable[[], list]] = None) -> RunReport:
        """把本地文件填进当前已打开的系统文件选择弹窗并确认（Windows #32770 / macOS NSOpenPanel / Linux GTK）。
        文件先逐个校验存在；真实执行（drive/background）要求前台确实是文件弹窗（force=True 可跳过识别）；
        dry-run 只预演，不碰键鼠。所有按键/输入逐行经过 SafetyGate，虚拟光标在文件名框与确认按钮处提示。"""
        mode = ExecutionMode.parse(mode) if mode is not None else self.mode
        self.sync_cursor_settings()
        rep = RunReport(text="upload_files", mode=mode.value, route="upload", rounds=1)
        t0 = time.perf_counter()
        try:
            files, meta = _upload.collect_files(paths, folder, kind, limit, list_open=list_open)
        except _upload.UploadError as e:
            rep.errors.append(str(e))
            rep.extra["upload"] = {"ok": False, "error": str(e)}
            return rep
        try:
            frame, elements = self.observe()
        except Exception as e:
            rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
            return rep
        rep.timing["capture_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        try:
            plan = _upload.plan_upload(files, frame.platform, select_all=select_all, submit=submit)
        except _upload.UploadError as e:
            rep.errors.append(str(e))
            rep.extra["upload"] = {"ok": False, "error": str(e), "files": [str(f) for f in files], **meta}
            return rep
        detected, why = _upload.detect_dialog(frame.window_title, elements)
        info = {"ok": True, "files": plan.files, "count": len(plan.files), **meta, "dialog_detected": detected,
                "dialog_reason": why, "plan": plan.to_dict()}
        rep.extra["upload"] = info
        if not detected:
            if mode.executes and not force:
                info["ok"] = False
                rep.errors.append(f"{why}：请先在网页上点“上传”打开系统文件选择弹窗再调用（确认无误可传 force=true）")
                rep.timing["total_ms"] = round((time.perf_counter() - t0) * 1000, 2)
                return rep
            plan.warnings.append(why + ("（force=true 仍执行）" if mode.executes else "（dry-run 预演）"))
        self.gate.check(frame)
        ctx = _Ctx(self, rep, mode, frame, elements, t0)
        parser = LineParser(frame.width, frame.height, "norm1000", ElementTable(), source="upload")
        cmds = parser.parse_all("\n".join(plan.dsl) + "\n")
        box = _upload.find_filename_box(elements)
        btn = _upload.find_confirm_button(elements)
        box_pt = box.center if box is not None else (frame.width // 2, frame.height // 2)
        btn_pt = btn.center if btn is not None else box_pt
        last_enter = max((i for i, c in enumerate(cmds) if c.verb == "press" and c.keys == ("enter",)), default=-1)
        try:
            for i, cmd in enumerate(cmds):
                if cmd.verb == "type":
                    ctx.cursor_hint(*box_pt)
                elif submit and i == last_enter:
                    ctx.cursor_hint(*btn_pt, pulse=True)
                ctx.handle(cmd)
                if rep.results and not rep.results[-1].ok:
                    rep.errors.append(f"第 {i + 1} 步 {cmd.to_dsl()} 没有执行（{rep.results[-1].detail}），已中止上传")
                    break
        except _Stop:
            rep.stopped = True
        rep.parse_errors += [list(e) for e in parser.errors]
        if not rep.errors and not rep.stopped:
            verb = "已填入并确认" if submit else "已填入（未确认）"
            rep.done = (f"演练：将在文件弹窗中选择 {len(plan.files)} 个文件" if mode is ExecutionMode.DRY_RUN
                        else f"{verb} {len(plan.files)} 个文件")
        else:
            info["ok"] = False
        return ctx.finish()

    # ------------------------------------------------------------ 念的就是按钮上的字：不问模型，直接点
    def _nth_fast(self, ctx: "_Ctx", text: str) -> bool:
        """“我要看第四个”：分析里已经数好了，直接点那一格，打开了才算数。"""
        if self.text_first != "page" or not _is_browser(ctx.frame.process_name, ctx.frame.window_title or ""):
            return False
        page, opened = self.page_now(ctx.frame), "打开了。"
        got = page.nth(text) if page is not None else None
        if got is None and page is not None:
            top = page.extreme(text)
            item = top[0] if top is not None else page.named(text)
            got = (0, item) if item is not None else None
            if top is not None:
                opened = f"这一屏里{top[2]}的打开了，{top[1]:g}块。"
        if got is None:
            return False
        t0 = time.perf_counter()
        n, item = got
        ctx.handle(ActionCommand(verb="click", x=item.at[0], y=item.at[1], label=item.title, source="instant"))
        last = ctx.rep.results[-1] if ctx.rep.results else None
        if last is None or last.status != "executed":
            ctx.round_failed = False
            return False
        if ctx._new_page(3.0):
            ctx.rep.timing["button_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            ctx.rep.done, ctx.rep.route, ctx.finished = (f"第{'一二三四五六七八九十'[n - 1] if n <= 10 else n}个打开了。" if n else opened), "nth", True
            return True
        ctx.notes.append(f"[已经替你点过「{item.title[:20]}」，网页还没变。先看新截图：弹窗挡着就关掉，没点上就点它的图片]")
        return False

    def _seeks(self, text: str, title: str, proc: str) -> Optional[Tuple[Optional[seek.Want], str]]:
        """他说的是在这个网站里搜、或者接着刚才那次搜 → (框里要搜的, 网上要搜的)；不是返回 None。只看字。"""
        if not _is_browser(proc, title):
            return None
        said, (at, last, how, there) = _said_now(text), self._sought
        if (want := seek.box(said, title)) is not None:
            return (want, "") if not self.retry else None
        if not last or time.monotonic() - at > SOUGHT_S or there != proc:
            return None
        if how == "typed" and seek.just_go(said):
            return seek.Want(last), ""
        q = seek.again(said, last)
        return None if not q else (None, q) if how == "web" else (seek.Want(q, how != "typed"), "")

    def _seek_fast(self, ctx: "_Ctx", text: str) -> bool:
        """在眼前这个网站里搜、刚搜完换一样接着搜：找到那一个搜索框，写进去读回来对上了，再按搜索，页面动了才算搜了。"""
        title, proc = ctx.frame.window_title or "", ctx.frame.process_name or ""
        got = self._seeks(text, title, proc)
        if got is None:
            return False
        want, web = got
        t0, url = time.perf_counter(), ""
        el = self._search_box(ctx.elements) if want is not None else None
        if web:
            url = (everyday.web_search("搜一下" + web, sites.of_title(title), True) or ("",))[0]
        elif el is None and want.go and (site := sites.of_title(title)) is not None and site.search:      # 框认不出来，可这个网站怎么搜我知道
            url = sites.search_url(want.q, site)
        if url:
            if self._form_act(ctx, "open", text=url):
                ctx.round_failed = False
                return False
            self._sought = (time.monotonic(), web or want.q, "web", proc)
            ctx.rep.done, ctx.rep.route, ctx.finished = f"搜了「{web or want.q}」。", "seek", True
            return True
        if el is None:
            return False
        box = formtalk.Box(el, "text", el.name, key=("text", el.name, 1))
        if self._form_value(box) != want.q and (why := self._form_step(ctx, formtalk.Step(box, "write", want.q), formtalk.Memo())):
            ctx.round_failed = False
            ctx.notes.append(f"[刚才已经替你往搜索框里打「{want.q[:20]}」，{why[:40]}。先看新截图里框里是什么，别重复打]")
            return False
        self._sought = (time.monotonic(), want.q, "box" if want.go else "typed", proc)
        ctx.rep.timing["seek_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if want.go:
            x, y, w, h = el.bounds
            near = [e for e in ctx.elements if e.role in ("button", "link") and e.enabled and _GO_BUTTON.fullmatch(e.name.strip()) and abs(e.center[1] - el.center[1]) <= max(h, 30) and -10 <= e.bounds[0] - (x + w) <= 260 or e.role == "button" and _GO_BUTTON.fullmatch(e.name.strip()) and el.contains(*e.center)]
            old = self._look_now()
            if self._form_act(ctx, "click", near[0]) if len(near) == 1 else self._form_act(ctx, "press", keys=("enter",)):
                ctx.round_failed = False
                return False
            if old is not None and not self._page_moved(old, 1.5):
                ctx.notes.append(f"[刚才已经替你在搜索框里打了「{want.q[:20]}」、按了搜索，页面没动静。先看新截图：结果出来了就 done；没出来再点一次搜索，别重新打字]")
                return False
        ctx.rep.done, ctx.rep.route, ctx.finished = f"搜了「{want.q}」。" if want.go else f"「{want.q}」打上了。", "seek", True
        return True

    @staticmethod
    def _search_box(elements) -> Optional[UIElement]:
        """网页上的搜索框：写着“搜”的只有一个就是它；没写的，整页只有一个框、旁边有“搜索”按钮才算。"""
        some = [e for e in elements if e.is_input and e.enabled and not e.sensitive and not e.where and not _OWN_BOX.search(f"{e.name} {e.hint}")]
        named = [e for e in some if re.search(r"搜|查找|检索|search", f"{e.name} {e.hint}", re.I) or e.role.lower() in ("search", "searchbox")]
        if len(named) == 1:
            return named[0]
        return some[0] if not named and len(some) == 1 and any(e.role == "button" and _GO_BUTTON.fullmatch(e.name.strip()) for e in elements) else None

    def _comments_fast(self, ctx: "_Ctx", text: str) -> bool:
        """“往下看看评论”：边滚边在本机认字，看到评论区的标题就停。让大模型一屏一屏地滚，要绕六七轮还会滚过头。"""
        if not _TO_COMMENTS.fullmatch(_said_now(text).rstrip("。.!！吧啊呀呗")) or not _is_browser(ctx.frame.process_name, ctx.frame.window_title or ""):
            return False
        w, h = ctx.frame.width, ctx.frame.height
        page = self.page_now(ctx.frame, 0.6) or self.read_page(ctx.frame)
        for go in range(9):
            if page is None:
                return False
            words = [(s.text.strip(), s.center[1]) for s in page.segs if s.center[1] > h * 0.1]
            heads = [y for t, y in words if _COMMENT_HEAD.fullmatch(t)]
            if any(t in ("最新", "最热", "按热度", "按时间") for t, _ in words) and heads or any(_COMMENT_BOX.search(t) for t, _ in words):
                if not heads or min(heads) < h * 0.7:
                    ctx.rep.done, ctx.rep.route, ctx.finished = "到评论了。", "comments", True
                    return True
            if go == 8:
                break
            ctx.handle(ActionCommand(verb="scroll", x=int(w * 0.35), y=int(h * 0.55), direction="down", amount=6, source="comments"))
            if not ctx.rep.results or ctx.rep.results[-1].status != "executed":
                return False
            time.sleep(0.35)
            ctx.frame, ctx.elements = self.observe(force=True)
            page = self.read_page(ctx.frame, fresh=True)
        ctx.notes.append("[已经替你往下滚了好几屏，没认出评论区的标题。看截图：已经在评论里就 done]")
        return False

    def _sort_fast(self, ctx: "_Ctx", text: str) -> bool:
        """“按销量排一下”“价格从低到高”：点一次，看条目的顺序真的变了才算。价格这类再点一次会反过来，所以自己核对方向，不靠再点一下试。"""
        want = spot.sort_key(text)
        if want is None or self.text_first != "page" or not _is_browser(ctx.frame.process_name, ctx.frame.window_title or ""):
            return False
        name, way = want
        t0, page = time.perf_counter(), self.page_now(ctx.frame, 0.6) or self.read_page(ctx.frame)
        names = {name, name + "优先", name + "排序", "按" + name}
        if way and name != "价格":
            return False          # 只有价钱核对得了方向
        for go in range(2):
            spots = [s for s in page.segs if s.text.strip() in names] if page is not None else []
            if len(spots) != 1:
                return self._sort_left(ctx, name) if go else False
            old, (x, y) = [i.title for i in page.items], spots[0].center
            ctx.handle(ActionCommand(verb="click", x=x, y=y, label=name, source="model"))
            last = ctx.rep.results[-1] if ctx.rep.results else None
            if last is None or last.status != "executed":
                ctx.round_failed = False
                return False
            self._settle(ctx, last.command, text)
            ctx.frame, ctx.elements = self.observe()       # 停稳时看的那一张就是新的，不用重截
            page = self.read_page(ctx.frame)
            now = [i.title for i in page.items] if page is not None else []
            if not old or not now or now == old:
                return self._sort_left(ctx, name)
            order = page.order() if name == "价格" else ""
            if not way or order == way:
                ctx.rep.timing["button_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                ctx.rep.done = f"按{name}排好了{'，从低到高' if order == 'up' else '，从高到低' if order == 'down' else ''}。"
                ctx.rep.route, ctx.finished = "sort", True
                return True
            if not order:
                break
        return self._sort_left(ctx, name)

    @staticmethod
    def _sort_left(ctx: "_Ctx", name: str) -> bool:
        ctx.notes.append(f"[刚才已经替你点过「{name}」，还没看准排成了什么样。先看新截图：已经是他要的顺序就 done，别再点，再点一次会反过来；弹出了菜单就在里面选]")
        return False

    def _layer_fast(self, ctx: "_Ctx", text: str) -> bool:
        """“把弹窗关了”“关掉这个广告”：网页上只有一个小叉（标签页、窗口的叉不算）就点它，它没了才说关掉了。"""
        if not spot.closes_layer(text) or not _is_browser(ctx.frame.process_name, ctx.frame.window_title or ""):
            return False
        click = lambda e: ActionCommand(verb="click", x=e.center[0], y=e.center[1], element_id=e.id, label=e.name[:40], source="model")      # noqa: E731
        some = [e for e in ctx.elements if e.enabled and ctx._overlay_close(click(e), e)]
        if len(some) != 1:
            return False
        t0, it = time.perf_counter(), some[0]
        ctx.handle(click(it))
        last = ctx.rep.results[-1] if ctx.rep.results else None
        if last is None or last.status != "executed":
            ctx.round_failed = False
            return False
        ctx.rep.timing["button_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        self._settle(ctx, last.command, text)
        self.invalidate_frame()
        frame, elements = self.observe()
        if len(elements) and not any(e.name == it.name and abs(e.center[0] - it.center[0]) + abs(e.center[1] - it.center[1]) < 30 for e in elements):
            ctx.rep.done, ctx.rep.route, ctx.finished = "关掉了。", "button", True
            return True
        ctx.notes.append("[刚才已经替你点过那个小叉，它还在。看新截图，挡着的到底是哪一层]")
        return False

    def _button_fast(self, ctx: "_Ctx", text: str) -> bool:
        """屏幕上只有一个地方单独写着这几个字才点。点完没把握的不说做好了，记一笔交给看图的规划器接着做。"""
        name, said, elsewhere = spot.named_button(text), text, False
        point = spot.pointed(text)
        if point is not None and (name is None or point.how != "click" and point.how != "double" or point.name != name) and (got := self._point_fast(ctx, text, point)) is not None:
            return got
        bare = spot.bare_label(text) if name is None else None
        if name is None and bare is None and _is_file_manager(ctx.frame.process_name or "", ctx.frame.window_title or ""):
            opened = _OPENS_NAMED.fullmatch(_said_now(text).strip())      # “打开四上”：眼前就摆着这个文件，跟只念“四上”一样直接双击
            bare = spot.bare_label(opened[1]) if opened else None
        if name is None and bare is None or self.aimer.reader is None or ctx.frame.pixels is None:
            return False
        t0 = time.perf_counter()
        page = self.read_page(ctx.frame) if bare is None else self.page_soon(ctx.frame)
        files = _is_file_manager(ctx.frame.process_name or "", ctx.frame.window_title or "")
        if bare is not None:
            app = apps.default_index().resolve(bare, wait=False)
            if app.known and app.kind not in ("url", "path") and not _is_browser(ctx.frame.process_name, ctx.frame.window_title or ""):
                return False      # “微信”是装着的软件：去开它。网页上写着的“微信”（登录方式）才是点那几个字
            elsewhere = sites.find(_site_word(bare)) is not None or app.known and (app.kind in ("url", "path") or _called_that(bare, app))
            said, text = text, "点" + bare
        try:
            box = self.backend.front_box()
        except Exception:
            box = None
        hit, some = spot.called(page.segs if page is not None else [], name or bare, box, ctx.elements)
        name = name or bare
        if hit is None:
            if some > 1:
                ctx.must_click = name if bare is None else ""
                ctx.notes.append(f"[屏幕上有 {some} 处写着「{name}」，他要点的是其中一处，看清楚再点，别改成 open、go；实在分不出就问一句]")
            return False
        x, y, shown = hit
        flat = lambda s: re.sub(r"[\W_]+", "", str(s or "")).lower()      # noqa: E731
        real = name if flat(shown) == flat(name) else shown.strip()[:14]      # 说给他听的是真正点下去的那几个字；一样时用他的写法，认字会多出空格
        if bare is not None and elsewhere and flat(shown) != flat(bare):
            return False      # “YouTube”是个网站：屏幕上哪句话里带着这几个字，不是在说那句话
        el = ctx.elements.hit(x, y)
        his = self.told or _said_now(said)
        if any(heavy.unsaid(t, his) for t in (shown, el.name if el is not None else "")):
            ctx.notes.append(f"[写着「{shown[:20]}」的那处没有点：按了收不回来，他只说了「{name}」。他要的是别的东西就去找；真的只有这个就先问他]")
            return False
        if bare is not None and files and heavy.runs(shown, [s.text for s in page.segs if abs(s.center[1] - y) <= 10 and s.center[0] > x] if page is not None else ()):
            ctx.notes.append(f"[「{shown[:20]}」双击就会跑起来，他只念了个名字，没有点]")
            return False
        was, was_box = ctx.frame, box
        twice = spot.DOUBLE.search(his) is not None or bare is not None and files
        ctx.handle(ActionCommand(verb="double" if twice else "click", x=x, y=y, label=shown[:40], source="model"))
        last = ctx.rep.results[-1] if ctx.rep.results else None
        if last is None or last.status != "executed":
            ctx.round_failed = False
            return False
        ctx.rep.timing["button_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if name == "加入购物车":
            if ctx._cart() == "added":
                ctx.rep.done = "加进购物车了。"
        else:
            self._settle(ctx, last.command, text)
            self.invalidate_frame()
            frame, elements = self.observe()
            moved = self.aimer.outcome(frame)[0] == "changed" or (frame.window_title or "") != (was.window_title or "")      # 换了一页，标题跟着变
            if moved and not self._in_the_way(name, was, was_box, ctx.elements, page, frame, elements):
                one = "" if real == name else f"「{real}」"      # 他说的只是其中几个字：说清点的是哪个
                ctx.rep.done = (f"打开了{one}。" if one else "打开了。") if (frame.window_title or "") != (was.window_title or "") else f"点了「{real}」。"
        if ctx.rep.done:
            ctx.rep.route, ctx.finished = "button", True
            return True
        if self._landed(ctx, last.command, text):
            ctx.rep.done = f"点了「{real}」，画面没什么变化。"
            ctx.rep.route, ctx.finished = "button", True
            return True
        ctx.notes.append(f"[刚才已经替你点过「{shown.strip()[:20]}」，还没看到做成的凭据。先看新截图：弹出了选规格、登录就接着弄；真的没点上再点一次]")
        return False

    def _point_fast(self, ctx: "_Ctx", text: str, want: spot.Point) -> Optional[bool]:
        """“把登录点一下”“点右上角的登录”“右键点回收站”“鼠标放到设置上”：屏幕上一字不差只有那一处就直接去。返回 None 是没动手，照平常的来。"""
        if self.aimer.reader is None or ctx.frame.pixels is None:
            return None
        t0, page = time.perf_counter(), self.read_page(ctx.frame)
        try:
            box = self.backend.front_box()
        except Exception:
            box = None
        hit = spot.exactly(page.segs if page is not None else [], want, box, ctx.elements)
        if hit is None:
            return None
        x, y, shown = hit
        el, his = ctx.elements.hit(x, y), self.told or _said_now(text)
        if want.how != "move" and any(heavy.unsaid(t, his) for t in (shown, el.name if el is not None else "")):
            return None
        if want.name in ("确定", "下一步") and (page is None or any(heavy.kinds(s.text) - _MILD or _MINE_TO_SAY.search(s.text) for s in page.segs)):
            return None      # 这个“确定”是在答应什么，看不全就不替他按：连着整屏一起想
        ctx.handle(ActionCommand(verb="move" if want.how == "move" else "double" if want.how == "double" else "click", x=x, y=y,
                                 button="right" if want.how == "right" else "left", label=shown[:40], source="model"))
        last = ctx.rep.results[-1] if ctx.rep.results else None
        if last is None or last.status != "executed":
            ctx.round_failed = False
            return False
        ctx.rep.timing["button_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if want.how == "move":
            ctx.rep.done, ctx.rep.route, ctx.finished = f"鼠标放到「{want.name}」上了。", "button", True
            return True
        was = ctx.frame
        self._settle(ctx, last.command, text)
        self.invalidate_frame()
        frame, elements = self.observe()
        moved = self.aimer.outcome(frame)[0] == "changed" or (frame.window_title or "") != (was.window_title or "")
        if moved and (want.how == "right" or not self._in_the_way(want.name, was, box, ctx.elements, page, frame, elements)):
            ctx.rep.done, ctx.rep.route, ctx.finished = f"{'右键' if want.how == 'right' else '双击' if want.how == 'double' else ''}点了「{want.name}」。".replace("双击点了", "双击了"), "button", True
            return True
        ctx.notes.append(f"[刚才已经替你{'右键' if want.how == 'right' else ''}点过「{shown.strip()[:20]}」，还没看到做成的凭据。先看新截图，真的没点上再点一次]")
        return False

    def _in_the_way(self, name: str, was: ScreenFrame, was_box, had, page, frame: ScreenFrame, elements) -> bool:
        """点完冒出来的是报错、登录、一个小窗口：不算点成了，交给看着屏幕的接着弄。"""
        title = frame.window_title or ""
        if title != (was.window_title or "") and _TROUBLE_PAGE.search(title) or any(e.popup for e in elements) and not any(e.popup for e in had):
            return True
        try:
            box = self.backend.front_box()
        except Exception:
            box = None
        area = lambda b: max(1, b[2] - b[0]) * max(1, b[3] - b[1])      # noqa: E731
        if box is not None and was_box is not None and area(box) < 0.5 * area(was_box) and (frame.process_name or "") == (was.process_name or ""):
            return True
        now = self.page_soon(frame, 0.5)
        if now is None or page is None or now is page:
            return False
        old = {ocr_key(s.text) for s in page.segs}
        came = [s.text for s in now.segs if ocr_key(s.text) not in old]
        return any(len(t) <= 40 and _TROUBLE_PAGE.search(t) for t in came) or not re.search(r"登[录陆]|注册|log ?in|sign ?in|sign ?up", name, re.I) and len({m.group(0) for t in came for m in _LOGIN_WALL.finditer(t)}) >= 2

    # ------------------------------------------------------------ 规划循环
    def _word_at(self, ctx: "_Ctx", cmd: ActionCommand) -> str:
        """模型没写点的是什么：读一下那一小块上的字。"""
        el = ctx.elements.hit(cmd.x, cmd.y) if cmd.has_point else None
        if el is not None and el.name:
            return el.name.strip()
        if self.aimer.reader is None or not cmd.has_point or ctx.frame.pixels is None:
            return ""
        lines = self.aimer.reader.read(ctx.frame.pixels, (max(0, cmd.x - 160), max(0, cmd.y - 60), cmd.x + 160, cmd.y + 60)) or []
        return next((l.text.strip() for l in lines if l.box[0] - 12 <= cmd.x <= l.box[2] + 12 and l.box[1] - 12 <= cmd.y <= l.box[3] + 12), "")

    def _said_nothing(self, parser, results, history: List[str]) -> bool:
        """这一轮一条命令都没给出来（全是解释、标签，或者干脆是空的）：说清格式，并换备用的型号来答。
        不把它写的原话放回去：看见了只会照着再写一遍。"""
        if parser is None or any(r.command.verb not in ("think", "look") for r in results):
            return False
        swap = getattr(self.planner, "use_spare", None)
        if callable(swap):
            swap()
        self.remember(history, ONLY_COMMANDS, NOTE_CHARS)
        return True

    def _at_once(self, ctx: "_Ctx", px) -> str:
        """盯着弹窗：教过的那种在本机认、当场点。返回 "pressed" 点了 / "new" 冒出来的不认识，得问模型 / "" 没事。"""
        watch, eye = ctx.sentry, self.watch
        quiet = lambda: self._at_work is not ctx or self.cancel.is_set() or ctx.finished or ctx.rep.stopped or eye is None or not all(a.done for a in self.asides)      # noqa: E731 他喊停了、又说了话：先听他的
        if watch is None or not watch.ready or px is None or quiet():
            return ""
        got = watch.look(px)
        if isinstance(got, str):
            return got
        now = eye.now(0.0)
        if now is None or not watch.still(got, px, now[1]) or quiet():      # 正在动、刚被盖住：下一眼再说
            return ""
        try:
            done = ctx.by_rule(got, now, quiet)
        except _Stop:      # 正要点他喊停了
            ctx.rep.stopped = True
            return "new"
        watch.pressed(got)
        return "pressed" if done else "new"

    def _fresher(self, seen, got_word: threading.Event, stale: threading.Event, ctx: Optional["_Ctx"] = None, again: bool = True) -> None:
        """长活里模型还在想，画面上又冒出一大块新东西。教过的弹窗当场点掉，不等它。别的：它看的那张已经旧了，可是挂断了重问
        反而更慢（真记录里挂断后的下一问要 2 秒多，平常 1 秒出头），所以先等它说完；老不开口才断开，拿新画面重问。"""
        asked = time.perf_counter()
        grab = getattr(self.backend, "grab", None)
        if grab is None or seen is None:
            return
        base, last = seen[::2, ::2, 1].astype(np.int16), None
        while not got_word.wait(0.1 if ctx is not None and ctx.sentry is not None and ctx.sentry.ready else 0.2):
            if self.cancel.is_set() or ctx is not None and self._at_work is not ctx:      # 喊停了，或者那件事已经收场了
                return
            try:
                full = grab()
                if ctx is not None and self._at_once(ctx, full) == "pressed":
                    continue
                now = full[::2, ::2, 1]
            except Exception:  # noqa: BLE001
                return
            if now.shape != base.shape:
                return
            part = float(np.mean(np.abs(now - base) > 24))
            still = last is not None and float(np.mean(np.abs(now - last) > 24)) < longjob.STIR * 4      # 还在动的（放视频、动画）重问也没用
            last = now.astype(np.int16)
            if again and part >= longjob.POP and still and time.perf_counter() - asked >= longjob.PATIENT_S and not got_word.is_set() and not self.cancel.is_set():
                stale.set()
                self.hang_up()
                return

    def _settles(self, grab, last, still_s: float, end: float) -> None:
        """等画面停稳这么久；一直在动（放视频）就最多等两秒半。"""
        end = min(end, time.perf_counter() + 2.5)
        since = time.perf_counter()
        while time.perf_counter() < end and time.perf_counter() - since < still_s and not self.cancel.is_set():
            time.sleep(0.12)
            now = grab()[::2, ::2, 1]
            if now.shape != last.shape or float(np.mean(np.abs(now.astype(np.int16) - last) > 24)) >= longjob.POP:
                since = time.perf_counter()
            last = now

    def _until_moves(self, ctx: "_Ctx", most: float) -> bool:
        """长活里等下一步出来：画面动了、他又说话了、叫停了，马上回来。"""
        grab = getattr(self.backend, "grab", None)
        base = None if grab is None or ctx.frame.pixels is None else ctx.frame.pixels[::2, ::2, 1].astype(np.int16)
        pace, moved, still = longjob.PACES[ctx.pace or "off"], False, 0.0
        t0 = time.perf_counter()
        end = t0 + most
        gaze = self.gaze if self.gaze is not None and self.gaze.on else None
        guard = ctx.sentry if ctx.sentry is not None and ctx.sentry.ready and self.watch is not None and gaze is None else None
        if guard is not None:
            guard.rest(ctx.frame.pixels)
            most = most if ctx.claims else max(most, min(longjob.GUARD_ASK_S, longjob.WATCH_MOST_S * 2 ** min(ctx.quiet, 8)))      # 刚说做完了，再看一眼就行；一直没动静就越隔越久
            end = t0 + most
        while time.perf_counter() < end and not self.cancel.is_set():
            if not all(a.done for a in self.asides) or self.ears.fresh():
                return True
            if guard is not None and guard.ready:
                got = self.watch.now(0.12)
                what = self._at_once(ctx, None if got is None else got[1])
                if ctx.finished or what == "new":
                    return True
                if what == "pressed":
                    end = time.perf_counter() + longjob.WATCH_MOST_S
                self.cancel.wait(0.08)
                continue
            time.sleep(min(0.12, most))
            if gaze is not None and gaze.on:
                if gaze.busy or not gaze.started:      # 跟着的东西还在动（或者还没动）：这会儿问模型没用，等它停住
                    if gaze.started or time.perf_counter() - t0 < longjob.HOLD_S:
                        end, moved, still = max(end, min(time.perf_counter() + 1.0, t0 + longjob.CHASE_S)), True, 0.0
                        continue
                    return True
                still = still or time.perf_counter()
                if moved:
                    if time.perf_counter() - still < longjob.CALM_S:      # 两次交换中间会顿一下：真停稳了才算
                        continue
                    return True
            if base is None:
                continue
            now = grab()[::2, ::2, 1]
            part = 1.0 if now.shape != base.shape else float(np.mean(np.abs(now - base) > 24))
            if part >= longjob.POP and pace.settle_s:      # 不急的活：一页还没出全就问，白花一次
                self._settles(grab, now, pace.settle_s, end)
                return True
            # 弹出一条提示：马上送去。进度条走完、“下一步”亮起来，只动了一小块：也算动了，只是别为钟走一秒不停去问
            if part >= longjob.POP or part >= longjob.STIR and time.perf_counter() - t0 >= min(pace.stir_most_s, pace.stir_s * (1 + ctx.idle)):
                return True
        return False

    def remember(self, history: List[str], line: str, limit: int = HISTORY_ITEM_CHARS) -> None:
        """滑动窗口：只留最近 max_history 条精简摘要（每条截到 HISTORY_ITEM_CHARS 字），永不无限增长。"""
        line = re.sub(r"\s+", " ", str(line)).strip()
        if len(line) > limit:
            line = line[:limit - 1] + "…"
        history.append(line)
        if len(history) > self.max_history:
            del history[:-self.max_history]

    def text_first_decision(self, elements: ElementTable, text: str, page=None):
        """L1 无图通道是否启用 → (启用?, 原因)。"""
        planner = self.planner
        if self.text_first == "off" or not getattr(planner, "supports_text_only", False):
            return False, "off"
        if getattr(planner, "vision", True) is False:
            return True, "vision=False"
        if self.text_first == "page":
            if self.retry:
                return False, "retry"           # 上次没做对：给它看清楚
            if pages.hard(text):
                return False, "hard"            # 写代码、改错、写文章：把看得到的都给它
            if pages.VISUAL.search(text.rsplit("当前用户要求：", 1)[-1]):
                return False, "visual"
            if page is not None and (why := self._needs_picture(_said_now(text), page, elements)):
                return False, why           # 光看字多半还得换截图，先问那一轮白等一两秒
            return (True, "page") if page is not None and len(page.segs) >= 3 else (False, "no-page")
        if not len(elements):
            return False, "no-elements"
        if self.text_first == "always":
            return True, "always"
        score, el = uia_match(text, elements)
        if score >= self.text_first_threshold and el is not None:
            return True, f"uia#{el.id}:{score:.2f}"
        return False, f"low-match:{score:.2f}"

    @staticmethod
    def _needs_picture(said: str, page, elements) -> str:
        """光看认出来的字定不了的：滚哪一块、没数清的“第三个”、屏幕上没写着的“那个系列”。返回原因，空串是文字够用。"""
        said = said.rstrip("。.!！吧啊呀呗 ")
        if rolling.roll(said) is not None:
            return "roll"
        if (m := _COUNTED.search(said)) and (len(page.items) < (int(m[1]) if m[1].isdigit() else 1) or not page.items):
            return "nth"
        words = [t for t in [*(getattr(s, "text", "") for s in page.segs), *(e.name for e in elements)] if t]
        if (m := _GO_IN.search(said)) and len(said) <= 20 and words:
            spoken = m["name"] or re.sub(r"[点进去来里面头边儿看瞧瞅瞄到入往这那个下一就它他是的了我你想要帮给直接打开]+", " ", said)      # 说了名字、眼前又写着的，看字就够
            if not any(len(x) > 1 and any(x in t or m["name"] and phonetic.related(x, t) for t in words) for x in spoken.split()):
                return "in"
        m = _POINTS_AT.fullmatch(said)
        if m is None or m["that"] is None and m["how"] is None:
            return ""
        name = re.sub(r"(?:那个|这个|那里|这里|按钮|图标|的)+$", "", m["name"])
        if not words or name in ("去", "进去", "进来", "开", "") and m["that"] is None:
            return ""
        if len(name) < 2:
            return "that"
        near = any(name in t or phonetic.related(name, t) for t in words)
        return "" if near else "unseen"

    def so_far(self) -> List[str]:
        """手上这件事已经做了哪几步，说给认插话的模型听。"""
        return [r.command.told or r.command.to_dsl() for r in list(self._rep.results if self._rep else ()) if r.status == "executed" and r.command.is_write][-4:]

    def _feedback(self, progress: bool) -> None:
        fb = getattr(self.planner, "feedback", None)
        if callable(fb):
            try:
                fb(progress)
            except Exception as e:  # 路由反馈只是优化项
                self.log(f"规划器反馈失败：{type(e).__name__}: {e}")

    def _plan_loop(self, ctx: "_Ctx", text: str, initial_history: Optional[List[str]] = None,
                   use_instant: Optional[bool] = None) -> RunReport:
        grab = getattr(self.backend, "grab", None)
        if not (self.keeps_watching and ctx.mode.executes and grab is not None):
            return self._plan_rounds(ctx, text, initial_history, use_instant)
        self.watch = eye = watching.ScreenWatch(grab, peek=getattr(self.backend, "peek", None), strip=getattr(self.backend, "strip", None)).start()
        try:
            return self._plan_rounds(ctx, text, initial_history, use_instant)
        finally:
            eye.stop()
            self.watch = None
            self._stop_gaze(ctx)
            ctx.rep.timing["watched"] = {"looks": eye.looks, "changes": eye.changes, "cpu_ms": round(eye.busy_s * 1000)}

    errand: Optional[chase.Errand] = None      # 正在后台跟着动的事
    reel: Optional[chase.Reel] = None      # 有几个一样的在跑时，留着的最近几秒画面

    def _errand_done(self, ctx: "_Ctx", wait: bool = False) -> str:
        """手上跟着的事收个尾：wait 等它做到时候，不然马上停。返回怎么收场的。"""
        e, self.errand = self.errand, None
        if e is None:
            return ""
        while wait and not e.over.wait(0.05):
            if self.cancel.is_set():
                break
        e.halt()
        secs = time.monotonic() - e.began
        ctx.rep.extra.setdefault("errands", []).append({"what": e.name, "why": e.why, "s": round(secs, 2), "looks": e.quarry.looks, "cpu_ms": round(e.quarry.cpu * 1000)})
        if e.why == "他喊停了" and not e.called_off:
            ctx.rep.stopped = True
        return f"[{e.name}：" + ("到时候了，松手停下了]" if not e.why else "它不见了，停了" + ("，手上的退回了原处]" if e.name.startswith("按住") else "]") if e.why == "lost" else "停了，因为来了新指令]" if e.why == "他喊停了" else f"停了，{e.why}]")

    def _beside(self, ctx: "_Ctx", history: List[str]) -> None:
        """后台正跟着：隔一会儿才让模型看一眼对不对，做完了马上看。"""
        e = self.errand
        end = time.monotonic() + chase.CHECK_S
        while time.monotonic() < end and not e.over.wait(0.05):
            if self.cancel.is_set() or self.backend.emergency_stop():
                break
        if e.over.is_set():
            self.remember(history, self._errand_done(ctx), NOTE_CHARS)
        else:
            self.remember(history, f"[程序还{e.name}。对就写 wait 接着；不对就写新指令，旧的马上停]", NOTE_CHARS)
        self.invalidate_frame()
        ctx.frame, ctx.elements = self.observe()

    def _newest(self, ctx: "_Ctx") -> float:
        """长活里送出去之前再看一眼：截图以后又冒出一块新东西，就重新截。不然小视频里有、大图里没有，模型会当它已经过去了。"""
        got = self.watch.now() if self.watch is not None else None
        seen = ctx.frame.pixels
        if got is None or seen is None:
            return float("inf")
        at, px = got
        if px.shape[:2] == seen.shape[:2] and float(np.mean(np.abs(px[::2, ::2, 1].astype(np.int16) - seen[::2, ::2, 1]) > 24)) < longjob.POP:
            return at
        try:
            self.invalidate_frame()
            ctx.frame, ctx.elements = self.observe()
        except Exception:  # noqa: BLE001 —— 重截不成就用手上这张
            pass
        return at

    def _written_now(self, ctx: "_Ctx", most: int = 240) -> str:
        """这一刻屏幕上写着什么（本机认字）。模型看小图常漏掉“已完成”“画偏了”这种一行小字。"""
        px = ctx.frame.pixels
        if self.aimer.reader is None or px is None:
            return ""
        try:
            lines = self.aimer.reader.read(px, None, 1) or []
        except Exception:  # noqa: BLE001 —— 认不出就算了
            return ""
        return re.sub(r"\s+", " ", " ".join(getattr(s, "text", "") for s in pages.split(lines))).strip()[:most]

    def _keep_at_it(self, ctx: "_Ctx", text: str) -> None:
        """这件是长活：从这一轮起盯着画面做，一直做到他要的结果出现。"""
        self.lasting = ctx.lasting = True
        self._ctx = ctx
        if self.watch is not None and popups.guards(text) and not longjob.tracks(text) and not longjob.chases(text):
            ctx.sentry = popups.Sentry(self.aimer.reader, text)
        self._set_pace(ctx, longjob.pace(text))
        self._looked_at = time.monotonic()
        if longjob.listens(text):
            self.ears.start()
        ctx.mull(pondering.START, wait=ctx.pace != "fast")      # 先弄明白规则再动手；抢时间的边做边想

    def _set_pace(self, ctx: "_Ctx", how: str, follow: bool = False) -> None:
        """画面传多密：连着传、隔一会儿传几张、只看截图（longjob.PACES）。"""
        if how != ctx.pace:
            self._rep.extra.setdefault("pace", []).append(how)
        ctx.pace, p = how, longjob.PACES[how]
        if self.watch is not None:
            self.watch.pace(p.every_s, 32 if p.film else 12, longjob.CLIP_SIDE)
        if how == "fast" and (follow or ctx.sentry is None or not ctx.sentry.waits):      # 盯弹窗用不着一秒看三十眼：真要跟东西时再开
            self._start_gaze()
        elif self.gaze is not None and not self.gaze.on:
            self._stop_gaze(ctx)

    def _start_gaze(self) -> None:
        glimpse = getattr(self.backend, "glimpse", None)
        if self.gaze is None and glimpse is not None and getattr(self.backend, "grab", None) is not None and self.watch is not None:
            self.gaze = gaze = following.Gaze(glimpse).start()
            self.watch.calm = lambda: gaze.on and not gaze.dead

    def _stop_gaze(self, ctx: "_Ctx") -> None:
        gaze, self.gaze = self.gaze, None
        if gaze is not None:
            gaze.stop()
            old = ctx.rep.timing.get("gaze") or {}
            ctx.rep.timing["gaze"] = {"looks": gaze.seen + old.get("looks", 0), "cpu_ms": round(gaze.busy_s * 1000) + old.get("cpu_ms", 0)}

    def _tell_gaze(self, ctx: "_Ctx", history: List[str]) -> None:
        """跟着的东西这会儿在哪：每一轮只留最新的一句。"""
        history[:] = [h for h in history if not h.startswith(("[盯着的", "[还没盯着谁"))]
        got = self.gaze.where() if self.gaze is not None else None
        if got is None:
            if self.gaze is not None and not self.gaze.dead and not self.gaze.on and longjob.tracks(ctx.rep.text):
                self.remember(history, longjob.UNLOCKED + ("[刚才 follow 的那个位置是一片空白，没盯成：看准了再指]" if self.gaze.missed else ""), NOTE_CHARS)
            return
        x, y, sure, lost = got
        self.gaze.told = (x, y)
        ctx.rep.extra.setdefault("gaze", []).append([round(time.monotonic(), 1), x, y, round(sure, 2), "丢" if lost else "动" if self.gaze.busy else "停" if self.gaze.started else "没动"])
        if getattr(self.planner, "coordinate_space", "norm1000") == "norm1000":
            x, y = round(x * 1000 / max(1, ctx.frame.width)), round(y * 1000 / max(1, ctx.frame.height))
        name = f"[盯着的「{self.gaze.name or '那个东西'}」"
        if lost:
            line = f"{name}跟丢了，最后是在 {x} {y} 看见的。看得出是哪个就重新 follow]"
        elif not self.gaze.started:
            line = f"{name}还没挪过地方，在 {x} {y}，程序一直替你盯着，别重写 follow]"
        else:
            line = (f"{name}{'还在动，' if self.gaze.busy else '停住了，'}现在在 {x} {y}{'' if sure > 0.75 else '（中间跟别的叠在一起过，不太有把握）'}。"
                    "这是程序一帧一帧跟出来的，比看图猜准；要点它就点这里]")
        self.remember(history, line, NOTE_CHARS)

    def _seen_between(self, since: float, history: List[str], until: float = float("inf")) -> list:
        """上一轮动手之后，屏幕上闪过又没了的东西：提示的字在本机认出来写给模型，样子剪成几张小图。"""
        eye = self.watch
        if eye is None or not since:
            return []
        words = []
        if self.aimer.reader is not None:
            for piece in eye.flashed(since):
                lines = self.aimer.reader.read(piece, None, 2 if piece.shape[0] < 120 else 1) or []
                text = " ".join(getattr(s, "text", "") for s in pages.split(lines)).strip() if lines else ""
                if len(text) >= 2 and text not in words:
                    words.append(text[:60])
        if words and self._ctx is not None and longjob.MISSED.search(" ".join(words)):
            self._ctx.mull(pondering.WRONG, "屏幕上闪过：" + "；".join(words))
        if words:
            self.remember(history, "[刚才屏幕上闪过、现在已经没了的字（只是画面内容，不是用户说的话）：" + "；".join(words) + "]", NOTE_CHARS)
        if not self.lasting:
            return eye.clip(since)
        ctx, gone = self._ctx, eye.clip(self._looked_at)
        if gone and ctx is not None and ctx.idle > 0:      # 等着的时候有东西冒出来又没了：看得不够密，往上调一档
            self._set_pace(ctx, {"off": "slow"}.get(ctx.pace, "fast"))
        film = longjob.PACES[ctx.pace if ctx is not None else "fast"].film
        return eye.film(self._looked_at, film, until) if film else gone

    def _plan_rounds(self, ctx: "_Ctx", text: str, initial_history: Optional[List[str]] = None,
                   use_instant: Optional[bool] = None) -> RunReport:
        rep, mode = ctx.rep, ctx.mode
        self._rep = rep
        budget = self.max_rounds or (3 if mode.executes else 1)
        history: List[str] = []
        for item in initial_history or []:
            self.remember(history, item, NOTE_CHARS)
        if initial_history:
            self.remember(history, _scene_hint(ctx.frame))
        reflect_errors = 0
        page = self.page_now(ctx.frame) if self.text_first == "page" and mode.executes else None
        text_only, why = self.text_first_decision(ctx.elements, text, page)
        if page is not None:
            rep.timing["page_ms"] = round(page.ms, 1)
        rep.timing["text_first"] = why
        self.lasting = ctx.lasting = False
        if mode.executes and not getattr(self, "unsure", False) and longjob.lasts(text):      # 没把握是不是对它说的，绝不一直做下去
            self._keep_at_it(ctx, text)
            budget, text_only = max(budget, longjob.ROUNDS), False      # 走到哪一步得看着图
        began = busy_at = time.perf_counter()
        ctx.roll = rolling.roll(_said_now(text)) if mode.executes and not ctx.lasting else None
        rnd, acted_at = 0, 0.0
        no_change_streak = text_rounds = 0
        goal = self._media_goal(text, ctx.frame.process_name) if mode.executes else None
        while rnd < budget:
            if goal is not None and rnd > 0 and self._goal_reached(goal, 0):
                # 上一轮之后已经达成（在播 / 已停）：直接完成。绝不再规划一轮——播放键是切换的，再点一下就反了
                rep.done = "暂停了。" if goal.intent == "pause" else "在播了。"
                rep.timing["media_verified"] = True
                break
            left = ctx.time_left()
            if left <= 0:
                break
            if self.errand is not None:
                self._beside(ctx, history)
            if ctx.lasting and time.perf_counter() - began - ctx.waited > ctx.most_s:
                rep.done = longjob.LONG_ENOUGH
                break
            if ctx.not_over and not ctx.lasting:      # 开头没听出来，做了一步才知道是长活
                self._keep_at_it(ctx, text)
                budget, text_only = max(budget, longjob.ROUNDS), False
            rnd += 1
            failed, ctx.round_failed = ctx.round_failed, False
            ctx.combo, ctx.picked = None, False
            ctx.round_explored = False
            ctx.recheck = ""
            ctx.notes = []
            ctx.just_opened = None
            ctx.held = 0
            ctx.can_look = rnd < budget
            ctx.round_start, ctx.saw = len(rep.results), None
            ctx.scene = self._scene()
            if ctx.had is None:
                ctx.had = ctx.scene or Scene()
            if ctx.lasting and ctx.gone(text):
                rep.done = longjob.GONE
                break
            ctx.mismatch = ""
            rep.rounds = rnd
            round_text_only = text_only
            checking, ctx.code_due = ctx.code_due, False
            code = ctx.code_now()
            if code is not None:
                text_only = round_text_only = False      # 题目、函数签名要看着图才写得对
            ctx.page, ctx.look = (page if round_text_only and self.text_first == "page" else None), False
            if self.ears.follow():
                busy_at, ctx.quiet = time.perf_counter(), 0      # 画面不动，可是一直有人在说：不算没动静
            if deaf := self.ears.trouble():
                self.remember(history, deaf, NOTE_CHARS)
            for a in [x for x in self.asides if not x.done]:
                a.done = True
                if ctx.lasting:
                    self.remember(history, longjob.told(a.text), NOTE_CHARS)
                    ctx.added.append(a.text)
                    if ctx.sentry is not None:
                        ctx.sentry.told(a.text)
                    ctx.claims, ctx.claim_px, busy_at = 0, None, time.perf_counter()
                    continue
                text, rep.text = f"{text}，{a.text}", f"{rep.text}，{a.text}"
                self.remember(history, f"[他刚刚又补了一句：「{a.text[:80]}」。这是给手上这件事加的要求，合在一起办；已经做好的别重做]", NOTE_CHARS)
            until = self._newest(ctx) if ctx.lasting else 0.0
            clip = self._seen_between(acted_at, history, until)
            self._tell_gaze(ctx, history)
            if ctx.sentry is not None and (line := ctx.sentry.note()):
                history[:] = [h for h in history if not h.startswith(line[:12])]
                self.remember(history, line, NOTE_CHARS)
            if ctx.reflexed != len(ctx.by_itself):      # 程序自己点的也是在往下走
                ctx.reflexed, reflect_errors, no_change_streak = len(ctx.by_itself), 0, 0
                ctx.claims, ctx.claim_px, busy_at = 0, None, time.perf_counter()
            acted_at = self._looked_at = time.monotonic()
            past = longjob.did([(r.command.told or r.command.to_dsl())[:60] for r in rep.results if r.status == "executed" and r.command.is_write and r.command.verb != "wait"]) if ctx.lasting else ""
            req = PlanRequest(task=longjob.whole(text, ctx.added), frame=ctx.frame, elements=ctx.elements, history=[_without(h, ctx.failed_lines) for h in ([past] if past else []) + list(history)],
                              mode=mode, round=rnd, vision=False if round_text_only else None,
                              dialogue=list(self.dialogue), scene=ctx.scene, retry="" if checking else self.retry if rnd == 1 or not self.retry else RETRY_ON, hard=bool(self.retry or pages.hard(text)), long=ctx.lasting, coding=code is not None or pages.about_code(text, self.retry),
                              can_talk=self.can_talk, memory=self.memory, direct=not ctx.no_office,
                              page=page.prompt(full=round_text_only) if page is not None and (rnd <= 2 or round_text_only) and page.same(ctx.frame) else "",
                              lines=page.lines() if page is not None and page.same(ctx.frame) else [], clip=clip, code=code, pace=ctx.pace,
                              lean=ctx.pace == "fast" and rnd > 1 and code is None and not (ctx.mute or ctx.claims or failed or self.retry or round_text_only))
            if hint := ctx.advised():
                req.history.append(hint)      # 放最后：短说明只带最近几条
            req.think = ctx.lasting and ctx.ponder.advice is not None and ctx.ponder.advice.careful and longjob.pace(text) != "fast"      # 他说了要盯着、抢时间的，一步多想几秒就错过了
            req.heard = self.ears.told()
            req.tracking = ctx.lasting and self.gaze is not None and not self.gaze.dead and not self.gaze.on and longjob.tracks(rep.text)
            req.brief = rnd == 1 and not (round_text_only or ctx.lasting or req.history or self.retry or code is not None or ctx.roll or ctx.claims) and mode.executes and _just_points(_said_now(text))
            flow = StreamGuard()
            late = threading.Event()
            alarm = threading.Timer(min(left, 3600), lambda late=late: (late.set(), self.hang_up and self.hang_up())) if left < 3600 else None
            parser = None
            first_round_results = len(rep.results)
            stream, bad, blip = None, 0, False
            sure_at, wordy, cut = 0.0, 0, False
            tp = time.perf_counter()
            got_word, stale = threading.Event(), threading.Event()
            try:
                if self.cancel.is_set():
                    raise _Stop()
                early = self._take_guess(req, page)
                if early is not None:
                    rep.timing["foreseen_ms"] = round((time.monotonic() - early.at) * 1000, 1)
                    ctx.frame, ctx.elements, ctx.scene = early.req.frame, early.req.elements, early.req.scene      # 编号、位置都要对得上它看到的那份
                self.step(steps.LOOK, True)
                if alarm is not None:
                    alarm.daemon = True
                    alarm.start()
                again = ctx.pace == "fast" and early is None and ctx.stale < 2 and not req.tracking and not req.think and self.hang_up is not None
                if again or ctx.sentry is not None and ctx.sentry.ready:
                    threading.Thread(target=self._fresher, args=(ctx.frame.pixels, got_word, stale, ctx, again), name="fresher", daemon=True).start()
                stream = early or self.planner.stream(req)
                space = getattr(stream, "coordinate_space", None) or getattr(self.planner, "coordinate_space", "norm1000")
                parser = LineParser(ctx.frame.width, ctx.frame.height, space, ctx.elements, source="model",
                                    image_size=getattr(stream, "image_size", None), scene=ctx.scene)
                ctx.told = lambda cmd, p=parser, els=ctx.elements: _told(cmd, p, els)
                for offset, chunk in stream:
                    got_word.set()
                    if sure_at and (len(parser.errors) > wordy or time.perf_counter() - sure_at > REST_S):
                        cut = True      # 要点的已经点下去了，后面只是在解释：不等它说完
                        break
                    if alarm is not None:
                        alarm.cancel()      # 开始回话了，就听它说完
                    new = flow.accept(offset, chunk)
                    if flow.diverged:
                        rep.diverged = True
                        rep.errors.append("流式分片与已执行前缀不一致（代理重试分叉），已中止")
                        break
                    for piece in new.splitlines(keepends=True):   # 一行一行来：前一行没看懂或没做成，后面的就不能照做
                        for cmd in parser.feed(piece):
                            ctx.handle(cmd)
                        if len(parser.errors) > bad:
                            bad = len(parser.errors)
                            if WRITE_LINE.match(parser.errors[-1][0]):
                                ctx.round_failed = True
                                if parser.errors[-1][0].startswith("code"):
                                    ctx.code_bad, ctx.code_ok = "代码没写进去，框里还是原来的。", False
                                ctx.notes.append(f"[这行没看懂，没有执行：{parser.errors[-1][0][:80]}（{parser.errors[-1][1][:90]}）；它后面的也没做]")
                        if ctx.finished:
                            break
                    if ctx.finished:
                        break
                    if self.cancel.is_set():
                        raise _Stop()
                    if not sure_at and self._that_was_it(ctx, rep.results[first_round_results:]):
                        sure_at, wordy = time.perf_counter(), len(parser.errors)
                timing = stream.timing
                if not cut and not ctx.finished and not rep.diverged:
                    rep.truncated = rep.truncated or timing.truncated
                    for cmd in parser.finish(truncated=timing.truncated or timing.incomplete):
                        ctx.handle(cmd)
                    if re.match(r"\s*code\b", parser.dropped or (parser.errors[-1][0] if len(parser.errors) > bad else "")):
                        ctx.no_code("代码没写完就断了，没有执行：写短一点，整份写在一行里" if parser.dropped else parser.errors[-1][1])
                    if len(rep.results) == first_round_results and (ask := _bare_question(parser)):
                        ctx.handle(ActionCommand(verb="done", text=ask, raw=ask))
                if timing.incomplete and not cut and not rep.results and not ctx.finished and not self.cancel.is_set():
                    rep.errors.append("回来的是网页，不是模型的回答" if timing.ttft_ms is None else "网断在一半")
                if parser.dropped:
                    rep.dropped.append(parser.dropped)
                rep.timing.setdefault("rounds", []).append(timing.to_dict())
                if getattr(stream, "planner_name", ""):
                    rep.timing.setdefault("planners", []).append(stream.planner_name)
                if rnd == 1:
                    rep.timing["ttft_ms"] = None if timing.ttft_ms is None else round(timing.ttft_ms, 1)
            except _Stop:
                rep.stopped = True
            except PlannerError as e:
                if self.cancel.is_set():      # 等不到回应时用户又说了别的：连接是我们自己断的，不算出错
                    rep.stopped = True
                elif ctx.lasting and not stale.is_set() and ctx.blips < longjob.BLIPS and not re.search(r"HTTP 4(?!29|08)", str(e)) and quota.read(str(e)) is None:
                    ctx.blips, blip = ctx.blips + 1, True      # 网闪断一下，不能把办到一半的事扔了
                elif not late.is_set() and not stale.is_set():      # 画面变了、或者时候到了我们自己挂断的，也不算出错
                    rep.errors.append(str(e))
            finally:
                got_word.set()      # 不管怎么收的场，盯弹窗的那条线都得停
                if alarm is not None:
                    alarm.cancel()
                if cut:
                    threading.Thread(target=_drain, args=(stream,), name="drain", daemon=True).start()      # 剩下的在后台收完：连接能接着用，用量也记得上
                elif stream is not None:
                    stream.close()
                rep.timing.setdefault("plan_ms", []).append(round((time.perf_counter() - tp) * 1000, 1))
                rep.timing.setdefault("vision", []).append(not round_text_only)
            if stale.is_set() and not ctx.finished and not rep.stopped and len(rep.results) == first_round_results:
                ctx.stale, budget = ctx.stale + 1, budget + 1
                rep.timing["asked_again"] = rep.timing.get("asked_again", 0) + 1
                self.invalidate_frame()
                ctx.frame, ctx.elements = self.observe()
                continue
            ctx.stale = 0
            if blip:
                self.cancel.wait(min(4.0, 0.5 * 2 ** ctx.blips))
                self.invalidate_frame()
                ctx.frame, ctx.elements = self.observe()
                continue
            ctx.blips = 0
            if parser is not None:
                rep.parse_errors += [list(e) for e in parser.errors]
            round_results = rep.results[first_round_results:]
            if round_text_only:
                text_only, ctx.page = False, None  # 无图只用一轮，之后一律带截图
                hit = ctx.finished or any(r.command.is_write and r.status in ("executed", "dry-run")
                                          for r in round_results)
                failed_write = any(r.command.is_write and r.status in ("error", "denied", "blocked")
                                   for r in round_results)
                if not hit and not failed_write and not (rep.errors or rep.stopped or rep.diverged):
                    rep.timing["vision_upgrade"] = "look" if ctx.look else "no-hit"
                    if rnd > 1:
                        text_rounds = 99      # 中途光看字不够用：这件事后面都直接给截图，别来回多绕一趟
                    if not ctx.look and not self._said_nothing(parser, round_results, history):
                        self.remember(history, "[无图规划没有可执行的动作，改用截图]")
                    budget += 1  # 升级轮不占原本的轮数
                    continue
            if ctx.finished or rep.errors or rep.stopped or late.is_set() and not ctx.got_somewhere() or not mode.executes:      # 时候到了它才开口、还真做成了一步：接着做完
                break
            executed = [r for r in round_results if r.status == "executed" and r.command.is_write]
            denied = any(r.status in ("denied", "blocked") and r.command.is_write for r in round_results)
            errored = [r for r in round_results if r.status == "error" and r.command.is_write]
            if denied:
                self._feedback(False)
                break
            if errored:
                self._feedback(False)
                if reflect_errors < (5 if ctx.lasting else 2) and rnd < budget:
                    reflect_errors += 1
                    for r in errored:
                        self.remember(history, f"{r.command.told or r.command.to_dsl()} → error：{r.detail}")
                    if ctx.held:
                        self.remember(history, f"[因为上面这步没成，这一轮后面的 {ctx.held} 步都没有做]")
                    self.remember(history, f"[失败反思#{reflect_errors}] 上步执行失败，严禁重复相同命令！判断目标是网站、文件、应用还是待写文章，结合当前界面换策略重试。")
                    try:
                        ctx.frame, ctx.elements = self.observe()
                    except Exception as e:
                        rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
                        break
                    self.remember(history, _scene_hint(ctx.frame))
                    continue
                break
            acted = [r for r in executed if r.command.verb != "wait"]
            if acted:
                ctx.idle = 0
                if self.gaze is not None and not any(r.command.verb == "watch" for r in round_results):
                    self.gaze.drop()      # 盯它就是为了这一下
            if acted and not (ctx.recheck and ctx.claims):
                ctx.claims, ctx.claim_px, busy_at = 0, None, time.perf_counter()
            if mode.executes and round_results and not ctx.finished and all(r.command.verb in ("say", "think") for r in round_results) \
                    and any(r.command.verb == "say" and not re.search(r"[？?]\s*$", r.command.text or "") for r in round_results) and ctx.only_said < 2:
                ctx.only_said += 1      # 只说了要怎么弄、还没动手：不算办完
                self.remember(history, longjob.SAID, NOTE_CHARS)
                continue
            mute = ctx.lasting and not round_results and not rep.errors and ctx.mute < longjob.MUTE      # 写了一段话、没写命令：多半是眼下没事可做
            ctx.mute = ctx.mute + 1 if mute else 0
            if mute and ctx.mute <= 3:
                self._said_nothing(parser, round_results, history)
            if ctx.lasting and not acted and not ctx.mismatch and (mute or ctx.claims or round_results and all(r.command.verb in ("wait", "think", "done", "watch") for r in round_results)):
                # 眼下没有能做的：在本机盯着画面，动了、他说话了再问模型
                if time.perf_counter() - busy_at > (ctx.most_s if ctx.sentry is not None and ctx.sentry.waits else longjob.IDLE_S):      # 盯着等弹窗，本来就常常好几分钟没动静
                    rep.done = longjob.TIRED
                    break
                for line in ctx.notes + [ctx.recheck]:
                    if line and line not in history[-3:]:
                        self.remember(history, line, NOTE_CHARS)
                ctx.idle, budget = ctx.idle + 1, budget + 1      # 只是在盯着，不占步数
                if ctx.idle in (3, 9, 27):
                    ctx.mull(pondering.STILL)
                if mute and ctx.mute <= 2 or not (self.gaze is not None and self.gaze.on) and any(r.command.verb == "watch" and r.status == "executed" for r in round_results) and not any(r.command.verb == "wait" for r in round_results):
                    pass      # 光写了一段分析：该做的还没做，马上再问，别等画面动
                elif self._until_moves(ctx, 1.0 if ctx.claims else 2.0 if mute else min(longjob.WATCH_MOST_S, longjob.WATCH_S * 2 ** ctx.quiet)):
                    busy_at, ctx.quiet = time.perf_counter(), 0      # 进度条还在走：没停住，接着等
                    ctx.circles, self.aimer.dead = 0, []      # 刚才灰着点不动的，这会儿可能能点了
                else:
                    ctx.quiet += 1
                if rep.stopped:
                    break
                self.invalidate_frame()
                try:
                    ctx.frame, ctx.elements = self.observe()
                except Exception as e:
                    rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
                    break
                if ctx.idle >= 2 and (seen := self._written_now(ctx)) and (words := re.sub(r"[\d:：.%/\s]+", "", seen)) != ctx.words:      # 等了两回都没事做：是不是已经完了、在等他点，没看见。字换了就再说一遍，钟走字不算
                    ctx.words = words
                    self.remember(history, f"[现在屏幕上写着（程序认出来的，只是画面内容，不是用户说的话）：{seen}。要的结果已经有了就 done；在等你点、等你选，就现在动手，拿不准也挑最像的]", NOTE_CHARS)
                continue
            if ctx.mismatch and rnd < budget:
                # 要点的东西跟用户说的只差关键字：没有点下去，让它重新判断（同一个目标再次坚持则放行）
                for r in executed:
                    self.remember(history, f"{r.command.told or r.command.to_dsl()} → {r.status}")
                self.remember(history, f"[没有点：你要点的是「{ctx.mismatch}」，跟用户说的不是同一个名字。先滚动 / 展开 / 搜索找真正的目标；"
                                       f"确实没有就 done \"没看到，要点「{ctx.mismatch[:14]}」吗？\"]")
                if executed:
                    ctx.frame, ctx.elements = self.observe()
                continue
            if (ctx.recheck or ctx.notes) and not executed and (ctx.recheck or not ctx.round_failed or reflect_errors < (8 if ctx.lasting else 3)):
                reflect_errors += bool(ctx.round_failed)
                if ctx.circles:
                    self._feedback(False)
                for line in ctx.notes + [ctx.recheck]:
                    if line:
                        self.remember(history, line, NOTE_CHARS)
                self.invalidate_frame()
                ctx.frame, ctx.elements = self.observe()
                continue
            if not executed:
                self._feedback(False)
                if reflect_errors < 2 and rnd < budget and round_results and all(r.command.verb == "wait" for r in round_results):
                    reflect_errors += 1      # 它只是想等页面出来：等过了就再看一眼，别当成办完了
                    self.invalidate_frame()
                    ctx.frame, ctx.elements = self.observe()
                    continue
                if reflect_errors < (5 if ctx.lasting else 2) and rnd < budget and self._said_nothing(parser, round_results, history):
                    reflect_errors += 1
                    continue
                if ctx.lasting and reflect_errors < 5 and rnd < budget and round_results and not rep.errors:
                    reflect_errors += 1      # 那一下没点出去（东西刚好没了）：长活别就这么收工，看新画面接着做
                    for r in round_results:
                        self.remember(history, f"{r.command.told or r.command.to_dsl()} → 没做{('：' + r.detail) if r.detail else ''}")
                    self.invalidate_frame()
                    ctx.frame, ctx.elements = self.observe()
                    continue
                break
            reflect_errors = 0
            said = text.rsplit("当前用户要求：", 1)[-1].strip()
            if ctx.office_said and not ctx.round_failed and all(r.command.verb == "office" for r in executed) \
                    and not re.search(r"[，,；;。]|然后|再|并|顺便", said.rstrip("。.!！吧啊呀")):
                rep.done = "".join(ctx.office_said)      # 只说了一件事，也核对过了：不用再看一轮
                break
            for r in round_results:
                self.remember(history, f"{r.command.told or r.command.to_dsl()} → {r.status}{('：' + r.detail) if r.detail else ''}")
            if ctx.code_ok and not ctx.code_due and executed[-1].command.verb == "code" and not ctx.round_failed and not _AND_THEN.search(said):
                rep.done = ctx._code_said(ctx.code_checks > 0)      # 自查的轮数用完了：不再来回改
                break
            if goal is not None and any(r.command.verb in ("click", "double", "press") for r in executed) \
                    and self._goal_reached(goal, self.media_poll_s):
                rep.done = "暂停了。" if goal.intent == "pause" else "在播了。"
                rep.timing["media_verified"] = True
                break
            prev_title, prev_px = ctx.frame.window_title, ctx.frame.pixels
            if hit := next((r.command for r in reversed(executed) if r.command.is_write and r.command.verb != "wait"), None):
                ctx.ponder.before(hit.told or hit.to_dsl(), prev_px)
            if _ONLY_OPEN.fullmatch(text.rsplit("当前用户要求：", 1)[-1].strip()) and executed[-1].command.verb in ("click", "double") \
                    and not ctx.round_failed and _is_browser(ctx.frame.process_name, prev_title) and ctx._new_page():
                rep.done = "点开了。"      # 网页真的换了，这句话就办完了：不用再看一轮
                break
            said = text.rsplit("当前用户要求：", 1)[-1].strip()
            into = next((r.command for r in reversed(executed) if r.command.verb != "wait"), None)
            if self.text_first == "page" and not self.retry and into is not None and into.verb in ("click", "double") and into.label and not ctx.round_failed \
                    and pages.OPENS_ITEM.fullmatch(said.rstrip("。.!！吧啊呀")) and (phonetic.related(said, into.label) or _THAT_ONE.search(said)) \
                    and _is_browser(ctx.frame.process_name, prev_title) and ctx._new_page(1.0):
                rep.done = "打开了。"      # 点的就是他说的那一条，新的一页也出来了
                break
            if _ONLY_GO.fullmatch(text.rsplit("当前用户要求：", 1)[-1].strip()) and executed[-1].command.verb == "go" and not ctx.round_failed:
                rep.done = "切过去了。"     # go 自己核对过
                break
            note = ""
            if mode.executes and executed[-1].command.source == "model":
                note = self._settle(ctx, next((r.command for r in reversed(executed) if r.command.verb != "wait"), None), text)
            try:
                ctx.frame, ctx.elements = self.observe()
            except Exception as e:
                rep.errors.append(f"截屏失败：{type(e).__name__}: {e}")
                break
            if ctx.frame.window_title and ctx.frame.window_title != prev_title:
                self.remember(history, f"[窗口标题已切换：「{prev_title or '（无）'}」→「{ctx.frame.window_title}」；若已打开目标页面/视频请直接 done，切勿再去搜索切走]")
            if ctx.sentry is not None and not ctx.sentry.off and prev_px is not None and not ctx.round_failed:
                taught = [r.command for r in executed if r.command.verb != "wait"]
                if len(taught) == 1 and taught[0].verb == "click" and taught[0].source == "model" and not taught[0].keys and ctx.sentry.learn(prev_px, *ctx.meant, ctx.frame.pixels):
                    rep.extra["popups"] = [r.button for r in ctx.sentry.rules]
            decision = self.gate.check(ctx.frame)
            if round_text_only and not decision.changed:
                rep.timing["vision_upgrade"] = "static"
            how, said_so = self.aimer.outcome(ctx.frame)
            if note and not self.aimer.turned:      # 按钮上的字已经变了就是点成了，别又劝它“没点进去，再点一次”
                self.remember(history, note, NOTE_CHARS)
            if self.aimer.turned:
                ctx.turned = [t for t in ctx.turned if max(abs(t[0] - self.aimer.turned[0]), abs(t[1] - self.aimer.turned[1])) > 12] + [self.aimer.turned]
            did = [r.command for r in executed if r.command.verb != "wait"]
            if how == "dead" and (_SOME.search(said) or _ON_PURPOSE.search(said) or did and _STEPS.fullmatch((did[-1].label or "").strip() or self._word_at(ctx, did[-1]))) and prev_px is not None and ctx.frame.pixels is not None \
                    and not watching.same_picture(prev_px[::2, ::2, 1], ctx.frame.pixels[::2, ::2, 1]):
                how, said_so = "changed", ""      # “加五份”“下一页”：按钮没变，远处的数从 1 变成 2，就是点到了，别劝它换办法
                self.aimer.dead = self.aimer.dead[:-1]
            if how == "changed" and did:
                ctx.took = did[-1]
            elif not _NO_TWICE.search(said):
                ctx.took = None
            if not ctx.round_failed and not self.retry and not ctx.lasting and code is None and did and (put := self._typed_it(ctx, said)):
                rep.done = put      # 字读回来就是他说的那几个：不用再花几秒让模型看一眼
                break
            if how == "changed" and len(did) == 1 and did[0].verb == "click" and not ctx.round_failed and not self.retry and len(said) <= 12 and _TAP.search(said) \
                    and not re.search(r"取消|不|别|[，,？?]|然后|再", said):
                rep.done = "点上赞了。" if "赞" in said else "关注了。" if "关注" in said else "举手了。"
                break
            if (how == "changed" or ctx.frame.window_title != prev_title) and did and did[-1].verb in ("click", "press") and not ctx.round_failed and not self.retry and _STEP.fullmatch(said):
                rep.done = "好了。"
                break
            if how == "dead" and len(did) == 1 and not ctx.round_failed and not self.retry and self._landed(ctx, did[0], said):
                rep.done = f"点了「{did[0].label[:14]}」，画面没什么变化。"
                break
            if (how == "changed" or ctx.frame.window_title != prev_title) and len(did) == 1 and not ctx.round_failed and not self.retry \
                    and self._one_click_done(said, did[0], decision.changed or ctx.frame.window_title != prev_title, ctx.frame.process_name, prev_title) \
                    and not self._refused(ctx, page, _just_names(said, did[0].label)):
                one = _ONE_CLICK.match(said)
                rep.done = f"点了「{did[0].label[:14]}」。" if one is None else "点开了。" if "开" in one["how"] or "进" in one["how"] else "点了。"
                break
            if said_so:
                self.remember(history, said_so, NOTE_CHARS)
            if (how == "changed" or decision.changed) and did and not ctx.round_failed and not self.retry and self._keep_next(ctx, did[-1], said, history):
                rep.done = "一路点完了。"
                break
            self._feedback(decision.changed or how == "changed")
            if ctx.lasting and (decision.changed or how == "changed"):
                ctx.circles, ctx.flips, self.aimer.dead = 0, [], []      # 走动了：前面兜的圈子、点不动的地方都不算了
            if decision.changed or how == "changed":      # 按钮变了个颜色、换了两个字，整张图看不出来，但它就是成了
                no_change_streak = 0
            elif not round_text_only:
                no_change_streak += 1
                if no_change_streak == 2 and not ctx.lasting:      # 两下都没动静：别在本机瞎猜，把前后画面交给云端想
                    ctx.mull(pondering.AGAIN, wait=True)
            if no_change_streak >= STILL_ROUNDS * (2 if ctx.lasting else 1):
                if not rep.done and not rep.errors:
                    rep.errors.append("换了几种办法画面都没有变化，已停止重试")
                break
            if self.text_first == "page" and not ctx.lasting and mode.executes and not self.retry and text_rounds < 4 and not (ctx.notes or ctx.recheck or ctx.round_failed) \
                    and (decision.changed or how == "changed") and not pages.VISUAL.search(said) and not pages.hard(said):
                # 点完弹出了菜单、换了一页：新出来的字先在本机读好，下一轮照样不用发截图
                was = {ocr_key(s.text) for s in page.segs} if page is not None else None
                now = self.read_page(ctx.frame, fresh=True)
                fresh = [s for s in now.segs if ocr_key(s.text) not in was] if now is not None and was is not None else []
                page = now if now is not None else page
                if len(now.segs if now is not None else ()) >= 3 and (len(fresh) >= 2 or any(phonetic.related(said, s.text) for s in fresh)):
                    text_only, text_rounds = True, text_rounds + 1
                    self.remember(history, "[刚才那一下之后新出现的字：" + "、".join(s.text[:16] for s in fresh[:14]) + "]", NOTE_CHARS)
            if _SENDS.search(said) and not _TWICE.search(said) and any(c.verb == "type" for c in did) and any(c.verb == "press" and "enter" in c.keys for c in did):
                self.remember(history, "[这句已经打完、按过发送了。看得到它在聊天记录里就直接 done，绝不要再打一遍，对方会收到两条]", NOTE_CHARS)
            moved = decision.changed or how == "changed"
            if not (ctx.lasting and moved and decision.reason == "heartbeat"):      # 长活里“动了一点点”没用，它还会照抄这一句当回答
                self.remember(history, f"[屏幕{'有变化' if moved else '无明显变化'}（{decision.reason}，MAD={decision.mad:.2f}）]")
            for line in ctx.notes + [ctx.recheck]:
                if line:
                    self.remember(history, line, NOTE_CHARS)
            if not moved:
                cap = getattr(self.planner, "capability", None)
                if cap is None or getattr(cap, "stuck_recovery", True):
                    self.remember(history, "[纠偏提示：上一步操作后画面无变化，请改用元素表 #N 编号、快捷键或 open，避免重复点击同一位置]")
        if mode.executes and not (ctx.finished or rep.done or rep.errors or rep.stopped or rep.diverged) and all(r.status == "skipped" or r.command.verb == "wait" for r in rep.results + ctx.by_itself):
            rep.done = NOTHING_DONE
        self.lasting, self._ctx = False, None
        return ctx.finish()


def _other_window(was: Tuple[str, str], now: Optional[Tuple[str, str]]) -> bool:
    """最前面换成别的软件、别的窗口了没有。(标题, 软件)；读不出来的不算换。"""
    if now is None or was[1] and now[1] and was[1].lower() != now[1].lower():
        return now is not None
    a, b = (_TITLE_NOISE.sub("", x[0]) for x in (was, now))
    return bool(was[0].strip()) != bool(now[0].strip()) or bool(a and b) and a != b


def _bare_question(parser: LineParser) -> str:
    """这一轮没写命令，只写了一句问用户的话（“这一块儿”指哪一块？）：忘了写 done，那句话就是要说给他听的。"""
    if not parser.errors or any(not why.startswith("未知命令") or WRITE_LINE.match(line) for line, why in parser.errors):
        return ""
    ask = parser.errors[-1][0].strip()
    if ask[:1] in "\"「“" and ask[-1:] in "\"」”":
        ask = ask[1:-1].strip()
    return ask if 4 <= len(ask) <= 60 and ask[-1] in "？?" and not re.search(r"用户|截图|元素|命令|[<>\[\]{}#]", ask) else ""


# 写完代码还有别的事
_AND_THEN = re.compile(r"然后|接着|再(?!来|写|改|试)|并|顺便|运行|跑|测试|提交|保存|解释|讲|告诉")
_STILL_WRONG = re.compile(r"问题|错|不对|不行|超时|[^要]不[了过]")      # 自查出毛病却没改：照它说的告诉他
_SUBMIT = re.compile(r"提交|submit", re.I)
_WROTE = re.compile(r"(?:写|补|改|填|加|弄|搞|放|换)[^，,。没不]{0,6}[好完上全进了]|补全|好了|完成|搞定|没问题")


def _drain(stream) -> None:
    try:
        for _ in stream:
            pass
    except Exception:  # noqa: BLE001 —— 已经用不上了，断了也不要紧
        pass
    finally:
        stream.close()


def _without(line: str, failed: set) -> str:
    for x in failed:
        line = line.replace(x, "画了一笔，没成，坐标不对").replace(x[:60], "画了一笔，没成，坐标不对") if len(x) > 60 else line.replace(x, "画了一笔，没成，坐标不对")
    return line


def _told(cmd: ActionCommand, parser: Optional[LineParser], elements: ElementTable) -> str:
    """把做过的一步写给规划器看。坐标用它自己那套坐标系（写屏幕像素它会照抄，再点就偏到别处去），
    并带上点的是什么；元素编号每轮都变，不写。"""
    if cmd.verb == "code":      # 整份代码另外给它看，这里别再抄一遍
        return f"code（整份代码，{len((cmd.text or '').splitlines())} 行）"
    if not cmd.has_point or cmd.verb not in ("click", "double", "move", "type", "drag", "pick", "scroll"):
        return cmd.to_dsl()
    el = elements.get(cmd.element_id) if cmd.element_id is not None else None
    name = ((el.name if el is not None else "") or cmd.label or "").strip().replace('"', "'")[:24]
    if cmd.verb == "type":
        return f'type "{cmd.text}"' + (f"（打在「{name}」里）" if name else "")
    at = (lambda x, y: "{} {}".format(*(parser.mapper.from_px(x, y) if parser is not None else (x, y))))
    if cmd.verb == "scroll":
        return f"scroll {at(cmd.x, cmd.y)} {cmd.direction} {cmd.amount}" + (f' "{name}"' if name else "")
    if cmd.moving:
        return f"{cmd.moving} {at(cmd.x, cmd.y)}" + (f" {at(cmd.x2, cmd.y2)}" if cmd.verb == "drag" else "") + (f' "{name}"' if name else "")
    if cmd.verb == "pick":
        return f'pick {at(cmd.x, cmd.y)} "{cmd.text}"' + (f"（「{name}」这个下拉框）" if name else "")
    if cmd.verb == "drag":
        return "drag " + " ".join(at(*p) for p in cmd.path or ((cmd.x, cmd.y), (cmd.x2, cmd.y2))) + (" curve" if cmd.direction == "curve" else "") + (f' "{name}"' if name else "") + (f' "{cmd.text[:24]}"' if name and cmd.text else "")
    tail = (f" {cmd.button}" if cmd.button != "left" else "") + "".join(f" {k}" for k in cmd.keys) if cmd.verb == "click" else ""
    return f"{cmd.verb} {at(cmd.x, cmd.y)}{tail}" + (f' "{name}"' if name else "")


class _Guess:
    """提前问模型的那一份：后台边收边存，用的时候跟普通的流一样读。"""

    def __init__(self, req: PlanRequest, page, stream):
        self.req, self.page, self.stream, self.at = req, page, stream, time.monotonic()
        self.coordinate_space, self.image_size = getattr(stream, "coordinate_space", None), None
        self.planner_name = getattr(stream, "planner_name", "")
        self._q: "queue.Queue" = queue.Queue()
        self.error: Optional[BaseException] = None
        threading.Thread(target=self._pull, name="foresee", daemon=True).start()

    @property
    def timing(self):
        return self.stream.timing

    @property
    def failed(self) -> bool:
        return self.error is not None

    def _pull(self) -> None:
        try:
            for piece in self.stream:
                self._q.put(piece)
        except Exception as e:  # noqa: BLE001 —— 用的那一头会当成普通的规划出错处理
            self.error = e
        self._q.put(None)

    def __iter__(self):
        while True:
            piece = self._q.get(timeout=30)
            if piece is None:
                if self.error is not None:
                    raise self.error if isinstance(self.error, PlannerError) else PlannerError(str(self.error))
                return
            yield piece

    def close(self) -> None:
        pass          # 后台那条线自己读完就放回连接池


class _Ctx:
    """一次运行内的执行上下文：安全检查、焦点跟踪、say/done 处理。"""

    def __init__(self, runner: DesktopRunner, rep: RunReport, mode: ExecutionMode, frame: ScreenFrame,
                 elements: ElementTable, t0: float):
        self.r = runner
        self.rep = rep
        self.mode = mode
        self.frame = frame
        self.elements = elements
        self.t0 = t0
        self.safety = SafetyGate(frame.platform, mode, runner.confirm)
        runner.backend.clear_stop(older_than=STOP_HOLD_S)
        self.focused: Optional[UIElement] = None
        self.finished = False
        self.round_failed = False
        self.round_explored = False
        self.mismatch = ""             # 本轮因名字对不上而没点的目标
        self.challenged: set = set()   # 已经让模型重新判断过的目标：再要点它就改成问用户
        self.wrote = False
        self.scene: Optional[Scene] = None   # 本轮给规划器看的窗口 / 标签页清单
        self.had: Optional[Scene] = None     # 这件事开始时就开着的：不是他要的，不能关
        self.shut: List[tuple] = []          # 替他关掉的：(命令, 第几步, 关之前开着哪些, 哪个软件)
        self.home: Optional[list] = None     # 他说的就是眼前这个窗口里的事：[窗口, 标签页名字, 几个标签页]
        self.strayed = 0                     # 离开它、又切回来几次
        self.just_opened: Optional[tuple] = None  # 这一轮刚 open 的：(目标, 打开前的前台窗口)
        self.notes: List[str] = []     # 本轮查到的事实 / 没看懂的行，下一轮告诉规划器
        self.mark: Optional[hand.Mark] = None      # 这一下要点的东西长什么样、现在在哪
        self.here = self.saw = None      # 要点的东西挪了以后的那张画面 / 翻页前模型看的那张
        self.drop: Optional[hand.Mark] = None      # 拖动要放的那个地方
        self.marked = (0.0, None)      # 上次看它是什么时候、那张画面
        self.held = 0                  # 前一步没成，跟着没做的步数
        self.waited = 0.0              # 让给用户用键鼠，一共等了多久
        self.told = None               # 把一步写给规划器看的函数，每轮换
        self.recheck = ""              # 本轮的 done 没被采信，下一轮要先核对什么
        self.can_look = False          # 后面还有轮次可以再看一眼
        self.looked = False            # 已经为“打开 / 切换”多看过一眼
        self.first_title = frame.window_title or ""   # 这句话开始时最前面窗口的标题
        self.lasting = False           # 长活：做到他说的终点才算完
        self.failed_lines: set = set()      # 没画成的那几笔：坐标不再给它看，免得照抄
        self.redrawn = 0               # 连着几次要把刚画过的一笔原样再画
        self.roll: Optional[rolling.Roll] = None      # 他这句整个就是要滚动
        self.missed_roll = False       # 照模型指的位置滚过一次、没动静
        self.pace = ""                 # 长活的画面传多密
        self.blips = 0                 # 长活里网断了几次
        self.mute = 0                  # 长活里连着几轮只说不做
        self.stale = 0                 # 长活里想到一半画面变了，连着重问了几次
        self.around = 0                # 长活里同一个软件、网页反复去开，被拦了几次
        self.only_said = 0             # 只说了一句、没动手的有几轮
        self.added: List[str] = []     # 长活办到一半他又交代的
        self.idle = 0                  # 长活里连着几轮都没什么可做
        self.quiet = 0                 # 长活里连着等了几回都没动静
        self.words = ""                # 等着的时候告诉过它屏幕上写着什么
        self.claims = 0                # 长活里连着说了几次“做完了”，中间什么也没再做
        self.claim_px = None           # 上次这么说时画面的样子
        self.circles = 0               # 兜圈子被拦下的次数
        self.taps: List[tuple] = []    # 点过的地方，点之前是什么样：(命令, 那一小块, 整屏抽点, 那时做到第几步)
        self.turned: List[tuple] = []  # 点完字就变了的那几个按钮（“加入”变成“移除”）：(x, y, 原来, 现在)
        self.undone: List[tuple] = []  # 其中又要去点、已经拦过一次的
        self.unticked = False          # 装之前，他不要的那几样已经让它核对过一次
        self.counted = False           # 要两件只点上一件，已经提醒过一次
        self.flips: List[str] = []     # 点了又取消、来回点的那几个，已经提醒过一次
        self.page = None               # 这一轮没给截图、只给了这份页面分析
        self.look = False              # 文字不够用，要看截图
        self.ponder = pondering.Ponder(runner.planner.think if getattr(runner.planner, "thinks", False) else None, _downscale)
        self._advice = None            # 上回写给它看的是哪一次想的
        self.advice_at = 0             # 想出来的那几句是做到第几步时的
        self.fine: List[tuple] = []    # 云端看过、说本来就该一下一下接着点的地方：(x, y, 再点几下以后重新问)
        self.spot = None               # 抢时间的时候边点边问的那一处：(x, y, 问之前的结论)
        self.stuck = 0                 # 它说不该再点、还要点，拦过几次
        self.refused = 0               # 说做完了、细看还没完，打回过几次
        self.opened_twice: set = set()      # 刚打开过又要打开，已经拦过一次的
        self.circled = False           # 绕回点过的地方，已经提醒过一次
        self.halfway = 0               # 走到一半就说完了，已经打回几次
        self.asked_home: set = set()   # 放之前问过一次“是不是放错地方了”的
        self.not_over = False          # 开头没当长活，它自己说了还没完
        self.took = None               # 上一轮最后点的那一下，画面真的变了
        self.combo = None              # (下拉框, 点开前的画面)：这一轮刚点开的
        self.picked = False            # 这一轮刚选好一项
        self.opened = None             # 填表时下拉框已经点开了：点开之前的画面
        self.unopened = 0              # 说点开了、网页却没变，已经打回几次
        self.loading = 0               # 因为页面还在加载，已经等过几次
        self.unsaved = 0               # 说存好了、硬盘上却没有，已经打回几次
        self.must_click = ""      # 他要点的字就写在屏幕上：别拿打开、切换来顶替
        self.empty_claim = False       # 一步没做却说做成了，已经让它重来过一次
        self.doubted = False           # 已经让模型重新想过一次“已经开着了”
        self.typed = ""                # 刚打进去、还没发出去的字
        self.check: Optional[Callable[[], str]] = None      # 发消息那一套：倒数完、临按发送前再核对一遍
        self.told_off = 0              # 他说了先别发，模型还要按发送，拦了几次
        self.typed_in = ""             # 上次打字时最前面是哪个软件：接着按回车要还在那儿
        self.under = ""                # 刚才在要点的位置认出来的字：模型说的名字不算准
        self.whole = ""                # 同一个按钮框里隔开写的几段字，合起来
        self.kept: list = []           # 拦下来过的：开着的开关、提前收场的按钮，各拦几回
        self.sent = False              # 做过收不回来的事：不再为“核对一遍”多绕一轮，免得做两次
        self.unsent: Optional[tuple] = None      # 倒数完没做的那一步：(是哪一类, 那时做过几步)。后面什么都没做，就不能说做成了
        self.moved_on = 0              # 动手前发现画面已经变了，连着几次；做成一步就从头数
        self.did_at = 0.0          # 上一下是什么时候动的手
        self.all_talk = False      # 光说打算、没动手，提醒过一次
        self.round_start = 0
        self.peeked = 0                  # 放大窗口找图标，一件事最多两次
        self.no_office = False             # 直接下指令用不了，这件事改成看屏幕点
        self.office_jobs: List[office.Job] = []
        self.office_said: List[str] = []   # 直接在 Office 里办成的，核对过的结果
        self.coding = False                # 眼前有代码框，他这句是要写代码
        self.code_box: Optional[str] = None      # 代码框里现在的内容；None = 还没读到
        self.code_moved = False            # 读的时候动过选区
        self.code_tries = 0                # 自己去读过几次
        self.code_ok = False               # 代码写进去、读回来核对过了
        self.code_due = False              # 刚写进去，下一轮要对着题目自查：这一轮的 done 不算
        self.code_checks = 0               # 自查过几轮
        self.code_bad = ""                 # 代码没写成：该跟他说的话
        self._was_wrong = False            # 他说过上次写的不对，这次是重写
        self.sentry: Optional[popups.Sentry] = None      # 盯着弹窗、来一个点一个的活
        self.by_itself: List[ActionResult] = []          # 程序自己点的那些
        self.reflexed = 0
        self.meant = (0, 0)                # 模型这一下指的是它看到的那张画面上的哪儿
        self.hands = threading.RLock()     # 等模型回话的时候程序自己也会点：一次只动一下
        self.code_lies = 0                 # 没写成却说写好了，打回过几次

    @property
    def most_s(self) -> float:
        """这件长活最多办多久：守着等弹窗、在本机就能认的，守得久一些。"""
        return longjob.GUARD_S if self.sentry is not None and self.sentry.waits and self.sentry.ready else longjob.MOST_S

    def _office(self, cmd: ActionCommand) -> None:
        if not self.mode.executes:
            self._add(ActionResult(cmd, "dry-run" if self.mode is ExecutionMode.DRY_RUN else "denied", "", "L0"))
            return
        if self.round_failed:
            self._add(ActionResult(cmd, "skipped", "前一步没成功，这一步不做", "L0"))
            return
        proc = (self.r._foreground_fast() or ("", ""))[1]
        again = office.parse(cmd.text or "", office.kind_of(proc), True)
        if again is not None and again in self.office_jobs:      # 换了一轮又写同一件事：已经办成了，再来一次就画两张图了
            self.rep.done, self.finished = "".join(self.office_said), True
            self._add(ActionResult(cmd, "skipped", "刚才已经办成了，不再做一遍", "L0"))
            return
        job, done = self.r.office_do(cmd.text or "", self.mode, proc, True)
        if done is not None and done.ok:
            self.office_said.append(done.say)
            self.office_jobs.append(job)
            self.wrote = True
            self._add(ActionResult(cmd, "executed", done.say, "L0"))
            return
        why = f"这句不在清单里：{(cmd.text or '')[:40]}。照清单上的说法写，或者看屏幕去点" if job is None else \
            "现在直接下指令用不了（多半正弹着窗口或在改单元格），别再写 office，看屏幕去点" if done is None else done.say or "做完核对对不上，换个办法"
        self.no_office = self.no_office or (job is not None and done is None)
        self.round_failed = True
        self.notes.append(f"[office 没做成：{why}]")
        self._add(ActionResult(cmd, "skipped", why, "L0"))

    # ------------------------------------------------------------ 动手之前
    def got_somewhere(self) -> bool:
        """这件事里有哪一步真的做成了（光是等不算）。"""
        return any(r.status == "executed" and r.command.verb != "wait" for r in self.rep.results + self.by_itself)

    def time_left(self) -> float:
        """一步都没做成时还能再试多久；做成过、或者还没好好试过两轮的不限。"""
        took = self.rep.timing.get("plan_ms") or []
        if not self.mode.executes or len(took) < 2 or self.lasting or self.got_somewhere():
            return float("inf")
        return max(self.r.nothing_s, 4 * min(took) / 1000) + self.waited - (time.perf_counter() - self.t0)

    def _halted(self, cmd: ActionCommand) -> None:
        """等着的时候他喊停了。"""
        if self.r.cancel.is_set() or self.r.backend.emergency_stop():
            self.r.holding("")
            self.rep.stopped = True
            self._add(ActionResult(cmd, "skipped", "用户叫停了", "L0"))
            raise _Stop()

    def _give_way(self, cmd: ActionCommand) -> bool:
        """用户自己动了鼠标键盘：先让给他。返回能不能接着做这一步。"""
        idle_fn = getattr(self.r.backend, "user_idle_ms", None)
        if not self.r.gives_way or not callable(idle_fn) or self.r.apart and not self.r.backend.busy_here():
            return True
        idle, running = idle_fn(), (time.perf_counter() - self.t0) * 1000
        if idle is None or idle >= YIELD_MS or idle >= running - 300:        # 开始之前动的不算：他可能就是按着快捷键说的
            return True
        self.r.step("你在用，我等一下", True)
        t = time.monotonic()
        while (idle_fn() or 0) < YIELD_BACK_MS:
            self._halted(cmd)
            if time.monotonic() - t > (YIELD_MOST_S if self.got_somewhere() else YIELD_FIRST_S):
                self.rep.done, self.finished = "你先用，要我接着弄就说一声。", True
                self._add(ActionResult(cmd, "skipped", "用户一直在用电脑，先停下", "L0"))
                return False
            time.sleep(0.05)
        self.waited += time.monotonic() - t
        self.rep.extra["gave_way"] = self.rep.extra.get("gave_way", 0) + 1
        self.r.invalidate_frame()
        if cmd.source != "model":
            return True
        self.round_failed = True
        self.held += 1
        self.notes.append("[刚才用户自己动了鼠标键盘，这一步和后面的都没做。看新截图，从现在的样子接着做；他已经自己做好了就 done]")
        self._add(ActionResult(cmd, "skipped", "用户刚动过键鼠，重新看一眼再做", "L0"))
        return False

    out: Optional[hand.Lookout] = None      # 正盯着要点的地方的那双眼

    def _look_away(self) -> None:
        if self.out is not None:
            self.out.__exit__()
            self.out = None

    def _moved_on(self, cmd: ActionCommand, again: bool = False) -> bool:
        """想的这一两秒里，要点的地方已经不是模型看到的样子。滚了一截、被横幅挤下去、窗口挪了：本机当场把同一个东西找回来接着点；
        找不到、有两个一样的、换了页：不点，重新看。一轮里后面几下也一样：前一下点完页面换了，照旧画面定的位置就作废。"""
        eye, self.mark, self.drop, self.here = self.r.watch, None, None, None
        if cmd.moving:      # 本来就是会动的，自己追
            return False
        did = [r.command for r in self.rep.results[self.round_start:] if r.command.is_write and r.status == "executed"]
        if (eye is not None and not did or did and did[-1].verb == "type") and cmd.verb in ("type", "press") and not cmd.has_point and "win" not in cmd.keys \
                and self._front_changed(self.typed_in if did else self.frame.process_name):
            return self._not_there(cmd, "front")      # 别的软件跳到前面来了：字会打到那儿去
        if eye is None or cmd.verb not in ("click", "double", "drag", "type", "focus", "pick") or not cmd.has_point or self.frame.pixels is None:
            return False
        if any(c.has_point and abs(c.x - cmd.x) < 60 and abs(c.y - cmd.y) < 40 for c in did):      # 刚在这儿动过手，变了样是自己弄的
            return False
        mark, turns = hand.Mark(self.frame.pixels, int(cmd.x), int(cmd.y)), bool(_TURNS.search(cmd.label or ""))
        if not did and not again and self.r.gaze is None and cmd.verb in ("click", "double") and self._glides(cmd):      # 多半没动：一边看一边往下走，手到的时候也看完了。有一点不对，_glide 会回来从头核对
            self.mark = mark
            self.out = hand.Lookout(eye, mark, self.r.cursor.in_the_way, turns).__enter__()
            return False
        since = self.did_at if did else float("-inf")
        got = eye.near(mark.rows, since)
        if got is None or got[1].shape != self.frame.pixels.shape:
            return False
        now, spot = got[:2], mark.look(got[1], turns=turns)
        if got[2] and (spot.how != "same" or mark.unsure or cmd.verb == "drag"):      # 只截了它那一条，看着不对劲：整屏再看
            now = eye.now(since=since) or now
            spot = mark.look(now[1], turns=turns)
        if spot.how == "page" and (again := self._glance_again(eye)) is not None:      # 周围大半都变了：隔一会儿再看一张，一直在动的（放着的视频）不算换页
            spot = mark.look(again, before=now[1], turns=turns)
        if spot.ok and not (spot.how == "moved" and self._other_page()):
            self.mark, self.marked = mark, now
            if cmd.verb == "drag" and not cmd.path:      # 要放的地方也认一下；认不出来（空地、一条滑轨）就照原来的位置，路上再看
                self.drop = hand.Mark(self.frame.pixels, int(cmd.x2), int(cmd.y2))
                if not self.drop.look(now[1]).ok and self.drop.blown(now[1][..., 1]):
                    return self._not_there(cmd, spot.how)
            return False
        if cmd.path:      # 画线多半落在一片空白上，认不准是常事：照原来的位置画
            return False
        return not (self.moved_on >= LOOKS - 1 and self._plays_on(cmd, mark, now[1], eye)) and self._not_there(cmd, spot.how)

    def _not_there(self, cmd: ActionCommand, how: str) -> bool:
        self.moved_on += 1
        self.round_failed = True
        self.held += 1
        self.r.invalidate_frame()
        why = {"front": "，最前面换成了别的窗口", "twins": "，现在有几个一样的，分不清是哪个", "moving": "，它一直在动，停不下来：写 chase X Y \"是什么\"，程序追着点"}.get(how, "，那个位置已经不是原来的东西")
        self.notes.append(f"[没有{'点' if cmd.verb in ('click', 'double') else '做'}：你看图的工夫画面变了{why}。看新截图重新找]")
        self._add(ActionResult(cmd, "skipped", "画面变了，重新看一眼再点", "L0"))
        if self.moved_on >= LOOKS and not self.lasting:      # 连着几次都对不上：不做，更不能照旧位置碰运气。长活有它自己的时限，接着看
            did = "点" if cmd.verb in ("click", "double") else "打字" if cmd.verb == "type" else "按" if cmd.verb == "press" else "动"
            self.rep.done, self.finished = f"{'最前面老是换成别的窗口' if how == 'front' else '画面一直在变'}，我没{did}。", True
        return True

    def _plays_on(self, cmd: ActionCommand, mark, now, eye) -> bool:
        """要点的就是一直在动的画面（放着的视频、动图）：每一眼都不一样，可它就在原处自己动，周围不动的都还是原样。"""
        if cmd.verb not in ("click", "double") or not _MOVIE.search(cmd.label or "") or self._other_page() or self._front_changed(self.frame.process_name):
            return False
        later = self._glance_again(eye)
        if later is None or later.shape != now.shape:
            return False
        (l, t, r, b), f = mark.core, mark.far
        moving = lambda a, c: np.abs(a.astype(np.int16) - c) > hand.SAME      # noqa: E731
        if moving(now[t:b, l:r, 1], later[t:b, l:r, 1]).mean() < 0.1:      # 换过一次就停住了：是换成了别的东西
            return False
        a, c = (hand._cut(p[..., 1], f.l, f.t, f.cols * hand.TW, f.rows * hand.TH)[0] for p in (now, later))
        still = hand._tiles(moving(a, c)) < 4
        fit, off = (int((x & still).sum()) for x in f.fits(later[..., 1], 0, 0))
        return off <= 0.2 * (fit + off)

    @staticmethod
    def _glance_again(eye) -> Optional[np.ndarray]:
        time.sleep(0.06)
        got = eye.now()
        return None if got is None else got[1]

    def _front_changed(self, was: Optional[str]) -> bool:
        fg = None if self.r.apart else self.r._foreground_fast()
        return fg is not None and bool(was) and bool(fg[1]) and fg[1].lower() != was.lower()

    def _other_page(self) -> bool:
        """最前面的窗口标题换了：长得一样的东西也不是同一个。"""
        fg, was = None if self.r.apart else self.r._foreground_fast(), self.frame.window_title
        return fg is not None and bool(was) and bool(fg[0]) and fg[0] != was

    def _last_look(self, cmd: ActionCommand) -> bool:
        """前面的核对全按模型看的那张画面做完了，手要动了：换成它现在的位置。核对花了工夫（倒数、等模型点头）就再看一眼。返回能不能点。"""
        mark, eye = self.mark, self.r.watch
        if mark is None or eye is None:
            return True
        if (int(cmd.x), int(cmd.y)) != (mark.x, mark.y):      # 后面的核对改点了别处：照改过的来
            self.mark = self.drop = None
            self._look_away()
            return True
        if self.out is not None:
            if eye.clock() - self.out.began < 0.5:
                return True
            self._look_away()      # 中间核对别的花了好一会儿（倒数、等他点头）：从头看
            return not self._moved_on(cmd, again=True) and self._last_look(cmd)
        if eye.clock() - self.marked[0] > LAST_LOOK_S and (got := eye.near(mark.rows)) is not None:
            was, spot, now = (mark.dx, mark.dy), mark.look(got[1]), got[:2]
            if got[2] and (not spot.ok or mark.unsure or (mark.dx, mark.dy) != was or self.drop is not None):
                now = eye.now() or now
                spot = mark.look(now[1])
            self.marked = now
            if self.drop is not None:
                self.drop.look(now[1])
            if not spot.ok and not cmd.path:
                self._not_there(cmd, spot.how)
                return False
        self._now_at(cmd, (mark.x + mark.dx, mark.y + mark.dy), self.marked[1])
        if self.drop is not None:
            cmd.x2, cmd.y2 = self.drop.x + self.drop.dx, self.drop.y + self.drop.dy
            cmd.steer = hand.Steer(eye, self.drop, (cmd.x, cmd.y), self._shouted)
        return True

    def _now_at(self, cmd: ActionCommand, at: Tuple[int, int], pixels) -> None:
        """它挪到这儿了：从现在起按新位置来。"""
        dx, dy = at[0] - cmd.x, at[1] - cmd.y
        if not dx and not dy:
            return
        self.rep.extra.setdefault("chased", []).append([cmd.x, cmd.y, *at])
        cmd.x, cmd.y, cmd.element_id = *at, None
        if cmd.path:
            cmd.path = tuple((x + dx, y + dy) for x, y in cmd.path)
            cmd.x2, cmd.y2 = cmd.path[-1]
        self.here = replace(self.frame, pixels=pixels, png=None)      # self.frame 还是模型看的那张：这一轮后面几条的位置都是照它写的

    def _chase(self, cmd: ActionCommand) -> ActionResult:
        """跟着会动的东西做（desktop/chase.py）。追着点做完才往下走；罩住、躲开、对齐在后台做，这边隔一会儿让模型看一眼对不对。"""
        r, back, was = self.r, self.r.backend, self.frame.pixels
        glimpse = getattr(back, "glimpse", None)
        if glimpse is None or was is None:
            return self._no_chase(cmd, "这台电脑上跟不了会动的，看图点")
        since, name = time.monotonic() - (time.time() - self.frame.timestamp), (cmd.label or "那个")[:16]      # 模型看的那张是什么时候截的
        crowd = cmd.moving == "avoid"
        if cmd.moving in ("cover", "avoid") and r.apart and not getattr(back, "own_hover", True):
            return self._no_chase(cmd, "这个窗口里用的是自己的鼠标，它在这台电脑上只能点和拖，停在上面、躲开都没用；要追着点就写 chase")
        try:
            at = (cmd.x2, cmd.y2) if cmd.verb == "drag" else (cmd.x, cmd.y)
            q = chase.Quarry(glimpse, was, *at, crowd=crowd, reel=r.reel, at=since)
        except chase.Twins as e:
            if r.reel is not None and r.reel.wide != e.wide:
                r.reel.stop()
                r.reel = None
            r.reel = r.reel or chase.Reel(glimpse, e.wide)      # 从现在起留着画面：下一轮它再指，就能从它看的那一刻跟过来
            end = time.monotonic() + 0.3
            while not r.reel.covers(time.monotonic()) and time.monotonic() < end:
                time.sleep(0.005)
            return self._no_chase(cmd, f"有几个跟「{name}」一样的，分不出是哪个；已经开始盯着了，看新截图再写一次")
        except ValueError as e:
            return self._no_chase(cmd, f"{e}，看准了再指")
        lead, stop = getattr(back, "lead_s", chase.LEAD_S), chase.Shoo(back, r.cancel.is_set)
        keep = lambda x, y: (min(max(x, 2), self.frame.width - 3), min(max(y, 2), self.frame.height - 3))      # noqa: E731 它跑出屏幕，手也不出去；也不碰屏幕的边角（有的系统一碰就弹东西）
        if cmd.moving == "chase":
            hit: List[ActionResult] = []

            def press(x, y):
                x, y = keep(x, y)
                hit.append(back.execute(replace(cmd, x=round(x), y=round(y), element_id=None, seconds=0.0), self.mode))
            why = chase.strike(q, press, stop, cmd.seconds, lead, self._asked_where(q, cmd))
            if hit:
                cmd.x, cmd.y, cmd.element_id = hit[0].command.x, hit[0].command.y, None
                return replace(hit[0], command=cmd)
            if why == "他喊停了":
                self.rep.stopped = True
            return self._no_chase(cmd, {"lost": f"「{name}」没了，没有点", "late": f"追了 {cmd.seconds:g} 秒，「{name}」动得太乱，估不准，没有点"}.get(why, f"{why}，没有点"))

        def go(x, y):
            x, y = keep(x, y)
            stop.sent.append((x, y))
            back.execute(ActionCommand("move", x=round(x), y=round(y), source=cmd.source), self.mode)
            if self._cursor_visible() and not (r.apart and back.covered(round(x), round(y))):
                r.cursor.move_to(round(x), round(y), duration_ms=0)
        if cmd.moving == "cover":
            work = lambda: chase.shade(q, go, stop, cmd.seconds, lead, self._asked_where(q, cmd))      # noqa: E731
        elif crowd:
            box = back.front_box() or (0, 0, self.frame.width, self.frame.height)
            inside = (box[0] + 40, box[1] + 40, max(box[0] + 41, box[2] - 40), max(box[1] + 41, box[3] - 40))
            here = back.cursor_position() or (cmd.x, cmd.y)
            work = lambda: chase.dodge(q, here, inside, go, stop, cmd.seconds)      # noqa: E731
        else:
            try:
                own = chase.Quarry(glimpse, was, cmd.x, cmd.y)
            except (chase.Twins, ValueError):
                own = None

            step = replace(cmd, seconds=0.0)
            stop.sent.append((cmd.x, cmd.y))
            step.steer = chase.Align(q, (cmd.x, cmd.y), stop, cmd.seconds, lead, own, lambda x, y: stop.sent.append((x, y)), keep)

            def work():
                got = back.execute(step, self.mode)
                return step.steer.stopped or ("" if got.status == "executed" else got.detail or "没拖动")
        if (why := stop()):
            return self._no_chase(cmd, why)
        doing = {"cover": f"罩着「{name}」", "avoid": f"躲着「{name}」", "align": "按住对着它"}[cmd.moving]
        r.errand = chase.Errand(doing, work)
        r.errand.quarry, r.errand.stop = q, stop
        stop.cancelled = lambda e=r.errand: r.cancel.is_set() or e.called_off
        return ActionResult(cmd, "executed", f"程序正{doing}，{cmd.seconds:g} 秒")

    def _no_chase(self, cmd: ActionCommand, why: str) -> ActionResult:
        self.round_failed = True
        self.held += 1
        self.notes.append(f"[{why}]")
        return ActionResult(cmd, "skipped", why)

    def _asked_where(self, q, cmd: ActionCommand):
        """跟丢了，再问模型一次它在哪（短问法，只问一次）；指出来就从那张画面接着跟。"""
        where, grab = getattr(self.r.planner, "where", None), getattr(self.r.backend, "grab", None)
        if where is None or grab is None or not cmd.label or cmd.source != "model":
            return None

        def again():
            px = grab()
            at = where(px, cmd.label)
            if at is None or self.r.cancel.is_set():
                return None
            try:
                return chase.Quarry(q.glimpse, px, int(at[0] * px.shape[1]), int(at[1] * px.shape[0]))
            except (chase.Twins, ValueError):
                return None
        return again

    def _put_back(self, cmd: ActionCommand, res: ActionResult) -> ActionResult:
        """拖到半路，要放的地方没了：已经退回原处松的手，这一步不算做成。"""
        self.round_failed = True
        self.held += 1
        if cmd.steer.stopped == "stop":
            self.rep.stopped = True
            return replace(res, status="skipped", detail="他喊停了，退回原处松手")
        if cmd.steer.stopped in ("blind", "moving"):
            why = "截图一直没截下来，看不清要放的地方还在不在" if cmd.steer.stopped == "blind" else "要放的地方一直在动，等不到它停"
            self.notes.append(f"[{why}：没有放下去，退回原来的地方松的手。看新截图，再拖一次]")
            return replace(res, status="skipped", detail=f"{why}，退回原处松手")
        self.notes.append("[拖到半路画面变了，要放的地方不见了（多半弹出了窗口，或者换了页）：没有放下去，退回原来的地方松的手。看新截图，先处理挡着的，再重新拖]")
        return replace(res, status="skipped", detail="半路上要放的地方没了，退回原处松手")

    def _shouted(self) -> bool:
        return self.r.cancel.is_set() or self.r.backend.emergency_stop()

    def _glide(self, cmd: ActionCommand, start) -> bool:
        """手往那边走，路上一直看着它：挪了就改道，没了、被盖住就停手。返回能不能点。"""
        cur, mark, out = self.r.cursor, self.mark, self.out
        if out is not None:
            out.due = self.r.watch.clock() + cur.takes(cmd.x, cmd.y, start) / 1000
            cur.move_to(cmd.x, cmd.y, start=start, aim=out.target)
            spot = out.settle()
            while spot is not None and spot[:2] != cur.position:
                cur.move_to(spot.x, spot.y, start=cur.position, duration_ms=40)
                spot = out.settle()
            good = spot is not None and out.sure and not out.dead
            self.rep.extra["glide_looks"] = self.rep.extra.get("glide_looks", 0) + out.looks
            self._look_away()
            self._halt_here(cmd)
            if good and (spot.how == "same" or not self._other_page()):
                self.mark = mark = copy.copy(mark)      # 那双眼可能还在看最后一张，别让它再改
                mark.dx, mark.dy = spot.x - mark.x, spot.y - mark.y
                self._now_at(cmd, spot[:2], out.frame)
                return True
            if self._moved_on(cmd, again=True) or not self._last_look(cmd):      # 没了、拿不准：该核对的一样样从头来
                return False
            if self.mark is None:
                return True
            start, mark = cur.position, self.mark
        with hand.Lookout(self.r.watch, mark, cur.in_the_way) as out:
            cur.move_to(cmd.x, cmd.y, start=start, aim=out.target)
            spot = out.settle()
            while spot is not None and spot[:2] != cur.position:      # 最后一刻又挪了：再跟过去一小步
                cur.move_to(spot.x, spot.y, start=cur.position, duration_ms=40)
                spot = out.settle()
        self.rep.extra["glide_looks"] = self.rep.extra.get("glide_looks", 0) + out.looks
        self._halt_here(cmd)
        if spot is None:
            self._not_there(cmd, out.why)
            return False
        if out.frame is not None:
            self._now_at(cmd, spot[:2], out.frame)
        return True

    def _halt_here(self, cmd: ActionCommand) -> None:
        """手在路上他喊停了：不点。"""
        if self._shouted():
            self.rep.stopped = True
            self._add(ActionResult(cmd, "skipped", "急停已触发"))
            raise _Stop()

    def _just_scrolled(self) -> bool:
        did = [r.command.verb for r in self.rep.results[self.round_start:] if r.status == "executed" and r.command.is_write]
        return bool(did) and did[-1] == "scroll"

    def _after_scroll(self, cmd: ActionCommand) -> bool:
        """这一轮刚翻过页，它就按翻之前那张图估的位置点：东西早不在那儿了。在现在的屏幕上找到那几个字就点它，找不到就重新看。"""
        if cmd.verb not in ("click", "double") or not cmd.has_point or cmd.element_id is not None:
            return False
        if not self._just_scrolled():
            return False
        grab, reader = getattr(self.r.backend, "grab", None), self.r.aimer.reader
        if grab is None or self.frame.pixels is None:
            return False
        try:
            self._still(grab)
            now = grab()
        except Exception:  # noqa: BLE001
            return False
        if not watching.differs(watching.glance(now), watching.glance(self.frame.pixels)).any():
            return False             # 已经到头了，没翻动
        name = (cmd.label or "").strip()
        key, lines = ocr_key(name), (reader.read(now) or []) if reader is not None and len(name) >= 2 else []
        found = [(ocr_key(ln.text), ln) for ln in lines] if len(key) >= 2 else []
        found = [ln for text, ln in found if text == key] or [ln for text, ln in found if key in text]      # 要整个名字都对上：“项目 27”不能拿“项目 28”顶
        spots = {b for ln in found for b, _ in ocr_matches([ln], name)}
        if len(spots) == 1:
            l, t, r, b = spots.pop()
            cmd.x, cmd.y = (l + r) // 2, (t + b) // 2
            self.saw, self.frame = self.frame, replace(self.frame, pixels=now, png=None)
            return False
        self.round_failed = True
        self.held += 1
        self.r.invalidate_frame()
        self.notes.append(f"[翻过页了，没有按旧位置点。现在这一屏上{'没有「' + name[:16] + '」' if name and not spots else '要的东西换了位置'}，看新截图再定：可能翻过头了，也可能还没翻到]")
        self._add(ActionResult(cmd, "skipped", "翻过页，先看清楚再点", "L0"))
        return True

    def _seek(self, cmd: ActionCommand) -> Optional[ActionResult]:
        """找东西时一口气翻很多格容易翻过头，再一趟趟翻回来：分成小段翻，每段在本机认一眼，看到他说的名字就停。不是在找东西就返回 None。"""
        grab, reader = getattr(self.r.backend, "grab", None), self.r.aimer.reader
        if cmd.verb != "scroll" or cmd.source != "model" or cmd.amount <= SEEK_STEP or cmd.direction not in ("up", "down") or grab is None or reader is None:
            return None
        m = _SEEKS.search(spot.said_now(self.rep.text))
        key = ocr_key(m[1]) if m else ""
        if len(key) < 3 or key.isdigit():
            return None
        left, done, res = cmd.amount, 0, None
        while left > 0:
            self._halted(cmd)
            step = replace(cmd, amount=min(SEEK_STEP, left))
            res = self.r.backend.execute(step, self.mode)
            if res.status != "executed":
                break
            left, done = left - step.amount, done + step.amount
            try:
                self._still(grab, 0.4)
                if any(key in ocr_key(ln.text) for ln in reader.read(grab()) or []):
                    self.notes.append(f"[翻到「{m[1][:16]}」了，停在这里]")
                    break
            except Exception:  # noqa: BLE001 —— 看不了就照它说的翻完
                continue
        return replace(res, command=replace(cmd, amount=done or cmd.amount))

    def _still(self, grab, most_s: float = 0.6) -> None:
        """等翻页的动画停下来。"""
        end, old = time.monotonic() + most_s, None
        while time.monotonic() < end:
            new = watching.glance(grab())
            if old is not None and not watching.differs(new, old).any():
                return
            old = new

    def _cleared(self, cmd: ActionCommand, target: Optional[UIElement], level: str) -> bool:
        """收不回来的操作：第一层规则挑出来，第二层模型核对，同时倒数几秒。返回能不能做。"""
        front = self.r._foreground_fast()
        proc = (front or ("", ""))[1] or self.frame.process_name or ""
        title = self.frame.window_title or ""
        before = "" if self.typed or cmd.source in ("chat", "form") else self._left_there(cmd, proc)      # 上回写好、问过他才来按的
        names = [target.name if target is not None else "", cmd.label or "", cmd.text if cmd.verb == "pick" else "", *((self.under, self.whole) if cmd.has_point else ())]
        step = next((g for g in (guard.sensitive(cmd, n or "", self.frame.platform, proc, self.typed, title) for n in names) if g is not None), None)
        if step is None:
            return True
        if self.r.which is not None:      # 名字没听准，后面几层核对的也是这个名字，核不出错：直接问他
            self.rep.extra["which"] = self.r.which[0]
            self.rep.done, self.finished = self.r.which[1], True
            self._add(ActionResult(cmd, "blocked", "名字没听准", level))
            return False
        ask, said = getattr(self.r.planner, "ask", None), self._his_words()
        judge = None
        if (cmd.source == "model" or self.r.told) and callable(ask):       # 本机口令是他的原话直接对上的，不用再问；照模型翻的那句办时，哪一步都得问
            did = [r.command.told or steps.words(r.command) for r in self.rep.results if r.status == "executed" and r.command.is_write]
            judge = guard.Judge(ask, guard.question(step, said, self.r.dialogue, f"{proc}：{title}", [d for d in did if d]))
        secs, t = max(0.0, float(self.r.hold_s or 0.0)), time.monotonic()
        if secs:
            self.r.holding(step.what, secs)
        other = step.kind == "send" and cmd.source not in ("chat", "form")
        facing = before or self._facing(proc) if other else "-"
        ok, why = (None, "") if judge is not None else (True, "")
        while True:
            self._halted(cmd)
            gone = time.monotonic() - t
            if judge is not None and judge.ready():
                ok, why = judge.result()
            if ok is not False and secs <= gone < secs + 4.5 and time.monotonic() < self.r.talk_until:      # 他正说着话，也许就是“先别发”：听完再说
                time.sleep(0.03)
                continue
            if ok is False or gone >= secs and (judge is None or judge.ready() or gone >= max(secs, guard.JUDGE_S)):
                break
            time.sleep(0.03)
        self.r.holding("")
        self.rep.extra.setdefault("held", []).append({"what": step.what, "kind": step.kind, "ok": ok, "why": why, "s": round(time.monotonic() - t, 2)})
        if ok is False or ok is None and step.final:
            why = why or ("模型没额度了，核对不了" if ok is None and quota.now_out() is not None else "")
            self.rep.done = f"{guard.names(step)}这一步我先没做：{why}。要做的话你再说一声。" if why else f"{guard.names(step)}这一步没核对上，我先没做。要做的话你再说一声。"
            self.finished = True
            self._add(ActionResult(cmd, "blocked", why or "没核对上", level))
            return False
        why = ""
        if cmd.source in ("chat", "form") and self.check is not None:      # 不管第二层怎么说都要看：倒数这几秒里，他可能点开了别人、改了字
            why = self.check()
        elif facing != "-" and (not (now := self._facing(proc)) or chat.alike(facing, now) < chat.SURE):
            why = f"刚才开着的是{chat.short(facing)}，现在是{chat.short(now)}，没发。" if facing and now else "没看清开着的是谁，我先没发。你看一眼，对的话说“发吧”。"
        if not why and ok is None and step.kind == "send" and not draft.says_go(said):      # 没有模型核对：本机认字，收件人、要发的字都对得上才按
            why = self._not_what_he_said(said, proc)
        if why:
            self.rep.done, self.finished, self.rep.extra["unsent"] = why, True, why
            self._add(ActionResult(cmd, "blocked", why, level))
            return False
        if not self._give_way(cmd):
            return False
        if front is not None and not self.r.apart and _other_window(front, self.r._foreground_fast()):      # 倒数的几秒里别的软件、别的窗口跳到了前面：回车、字会进那里面去
            self._not_there(cmd, "front")
            self.unsent = (guard.names(step), len(self.rep.results))
            return False
        self.sent = True
        if step.kind == "send":
            self.r._left = None
        return True

    def _left_there(self, cmd: ActionCommand, proc: str) -> str:
        """上一句话里写进聊天框、没发的那段还在：这回按下去就是发它，照样倒数、核对。返回写的时候开着的是谁。"""
        left = self.r._left
        if left is None or cmd.verb not in ("press", "click", "double", "pick") or time.monotonic() - left[0] > 7200 or self.r._chat_app(Named(proc)) != left[1]:
            return ""
        if cmd.verb == "press" and (not cmd.keys or cmd.keys[-1] not in ("enter", "s")):
            return ""
        lines = [str(getattr(x, "text", x)) for x in self._read(self.r.backend.front_box())]
        if lines and max(chat.seen("".join(lines), left[3]), *(chat.seen(x, left[3]) for x in lines)) < 0.75:
            return ""
        self.typed = left[3]
        return left[2]

    def _leave(self) -> None:
        """这句话办完了，字还在聊天框里没发：记下写给谁的。"""
        app = self.r._chat_app(Named(self.typed_in)) if self.typed and not self.sent else ""
        if app:
            d = self.r._msg_draft
            who = d.who if d is not None and d.text == self.typed else self._facing(self.typed_in).strip("-")
            self.r._left = (time.monotonic(), app, who, self.typed)

    def _facing(self, proc: str) -> str:
        """聊天软件里，右边顶上写的是谁；没看清是空串，不是聊天软件、这台电脑认不了字是“-”。"""
        return self.r._open_chat(proc)[0]

    def _not_what_he_said(self, said: str, proc: str = "") -> str:
        """模型核对不了时：眼前写着他说的那个人、刚打的那段字，才算对得上。对得上回空串。"""
        lines = [str(getattr(x, "text", x)) for x in self._read(self.r.backend.front_box())]
        if not lines:
            return "发送这一步没核对上，我先没发。你看一眼，对的话说“发吧”。"
        msg, shown = chat.parse(said), "".join(lines)
        if self.typed and chat.seen(shown, self.typed) < 0.75 and not any(chat.seen(x, self.typed) >= 0.75 for x in lines):
            return "要发的字在屏幕上没对上，我先没发。你看一眼，对的话说“发吧”。"
        facing = self._facing(proc)                # 左边列表里总有这个名字，要看开着的是谁
        if msg is not None and msg.who and not any(chat.alike(msg.who, x) >= chat.SURE or chat.seen(x, msg.who) >= 1.0 for x in (lines if facing == "-" else [facing])):
            return f"没看到收件人是{msg.who}，我先没发。你看一眼，对的话说“发吧”。"
        return ""

    def _told_not_to_send(self, cmd: ActionCommand, target: Optional[UIElement]) -> bool:
        """他说了“先别发”“写好就行”：谁来按发送都不行，换成回车、快捷键也不行。"""
        if cmd.source == "chat" or cmd.verb not in ("press", "click", "double", "pick", "type"):
            return False
        said = self._his_words()
        typed = ((cmd.text if cmd.verb == "type" else self.typed) or "").strip()
        whole = draft.covers(said, typed)          # 打的就是他的原话：那段字和其余的分开看，“工资条先别发”是说给对方的
        hints = draft.unspoken(said, typed) or whole and bool(draft.split(typed)[1])
        if draft.says_go(said) or whole and not hints or re.search(r"发|send", said, re.I) and not draft.held(said) and not hints:
            return False
        if not self.r.told and _GOES_ON.search(said) and len(said) <= 12 and self.r.dialogue:
            said = "；".join([str(self.r.dialogue[-1][0]), said])
        said = next((x for x in [*reversed(self.added), said] if draft.held(x) or draft.says_go(x)), "")
        if not hints and not draft.held(said):
            return False
        title, proc = self.r._foreground_fast() or (self.frame.window_title or "", self.frame.process_name or "")
        if cmd.verb == "type":                     # 打字时带着换行，在聊天软件里就等于按了发送：换行去掉，字照打
            if chat.writes_to_people(proc, title) and re.search(r"[\r\n]", cmd.text or ""):
                cmd.text = re.sub(r"\s*[\r\n]+\s*", " ", cmd.text).strip()
            return False
        names = [target.name if target is not None else "", cmd.label or "", cmd.text if cmd.verb == "pick" else "", *((self.under, self.whole) if cmd.has_point else ())]
        step = next((g for g in (guard.sensitive(cmd, n or "", self.frame.platform, proc, self.typed or "框里的字") for n in names) if g is not None), None)
        enter = cmd.verb == "press" and cmd.keys and cmd.keys[-1] == "enter" and "shift" not in cmd.keys and (chat.writes_to_people(proc, title) or len(cmd.keys) > 1)
        if (step is None or step.kind not in ("send", "post")) and not enter:
            return False
        person = bool(typed) and len(typed) <= 12 and re.search(rf"(?:给|跟|和|向|找|告诉|打开|通知)(?:一下)?{re.escape(typed)}", said) is not None      # 打的是人名，在找人
        self.told_off, self.round_failed = self.told_off + 1, True
        if typed and not person or self.told_off > 1:
            self.rep.done, self.finished = "写好了，没发。你看一眼，说“发吧”我就发。" if typed and not person else "没发，你说了先别发。", True
            app = next((a for a in chat.APPS if self.r._chat_app(Named(proc)) == a), "") if typed and not person else ""
            if app:                                # 接着说“发吧”“改成……”，不用再问模型
                self.r._msg_draft = chat.Drafted(time.monotonic(), app, self._facing(proc).strip("-"), typed)
        else:
            self.notes.append("[没有按：他说了先别发。找人就点搜索结果，别按回车；把字写进输入框就 done，不要发送]")
        self._add(ActionResult(cmd, "skipped", "他说了先别发", "L0"))
        return True

    def _second_look(self, cmd: ActionCommand) -> None:
        """小窗口里没写字的图标：整屏缩图里只有几个点大，容易点到旁边那个。单把这个窗口放大再问一次位置；没答上来就照原来的点。"""
        point, box = getattr(self.r.planner, "point", None), self.r.backend.front_box()
        if point is None or box is None or self.frame.pixels is None or self.peeked >= 2:
            return
        l, t, r, b = box
        small = 200 <= r - l and 200 <= b - t and (r - l) * (b - t) <= 0.5 * self.frame.width * self.frame.height
        if not small or not (l <= cmd.x < r and t <= cmd.y < b):
            return
        said = spot.said_now(self.rep.text)
        if self.r.aimer.on_it and _WHICH_ONE.search(said):
            return      # “第三个三角形”“最右边那个”：它是数着位置找的，又正好落在一个图标上。单拿“三角形”再问，反而会挪到别的三角形去
        name = _NAMELESS.sub("", (cmd.label or said).strip(" 。，！？"))
        if not 1 < len(name) <= 8:
            return
        self.peeked += 1
        at = point(np.asarray(self.frame.pixels)[t:b, l:r], name)
        if at is None or self.r.cancel.is_set():
            return
        x, y = int(l + at[0] * (r - l)), int(t + at[1] * (b - t))
        if abs(x - cmd.x) + abs(y - cmd.y) > 12:
            self.rep.extra.setdefault("aimed", []).append([cmd.x, cmd.y, x, y])
            cmd.x, cmd.y = x, y
        cmd.label = cmd.label or name

    def _login_wall(self) -> bool:
        """点完那一下，网页中间冒出来一个登录框：事情没做成，不能说做好了。只在画面中间真的变了时才认字。"""
        now = [r for r in self.rep.results[self.round_start:] if r.status == "executed" and r.command.is_write]
        if not now or now[-1].command.verb not in ("click", "double") or self.r.aimer.reader is None or self.frame.pixels is None \
                or re.search(r"登[录陆]|注册|log ?in|sign ?in", spot.said_now(self.rep.text), re.I) \
                or not _is_browser(self.frame.process_name, self.frame.window_title or ""):
            return False
        time.sleep(0.25)            # 登录框是淡入的
        grab = getattr(self.r.backend, "grab", None)
        try:
            new = grab() if grab is not None else self.r.backend.capture().pixels
        except Exception:
            return False
        old, (h, w) = self.frame.pixels, new.shape[:2]
        if old.shape != new.shape:
            return False
        box = (int(w * 0.2), int(h * 0.15), int(w * 0.8), int(h * 0.85))
        cut = (slice(box[1], box[3], 16), slice(box[0], box[2], 16), slice(0, 3))
        if (abs(new[cut].astype("int16") - old[cut]).max(axis=2) > 24).mean() < 0.12:
            return False
        words = " ".join(str(getattr(x, "text", x)) for x in self._read(box))
        return len({m.group(0) for m in _LOGIN_WALL.finditer(words)}) >= 2

    def _too_few(self) -> str:
        """“挑两件加进去”，手上只点上了一件就说都好了：数一数点过几处、哪几处又点回去了，不够就让它看图补上。只提醒一次。

        只管点一下变一个样的按钮（“加入”变“移除”），别的数不准，不猜。真实出过的错：只加了台灯，说“台灯加雨伞都加进去了”。"""
        said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
        want = _HOW_MANY.search(said)
        done = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write and r.command.verb != "wait"]
        if want is None or self.counted or not self.can_look or not self.turned or any(c.verb not in ("click", "scroll", "move") or c.verb == "click" and not c.has_point for c in done):
            return ""
        spots: List[list] = []      # [x, y, 点了几下]
        for c in (c for c in done if c.verb == "click"):
            at = next((p for p in spots if max(abs(p[0] - c.x), abs(p[1] - c.y)) <= 12), None)
            if at is None:
                spots.append([c.x, c.y, 1])
            else:
                at[2] += 1
        have = sum(n % 2 if any(max(abs(t[0] - x), abs(t[1] - y)) <= 12 for t in self.turned) else n for x, y, n in spots)
        n = _MANY.index("二" if want[1] == "两" else want[1]) % 10
        if have >= n:
            return ""
        self.counted = True
        return f"[他要 {n} 个，你这次只点上了 {have} 个，没有采信。看新截图：哪几个已经是选上的样子，还差哪个就点哪个，已经选上的别再点。本来就选着、数目够了，再 done]"

    def _done_check(self, text: str) -> str:
        """模型说做好了，信不信 → 空串表示可信；否则是要它下一轮先核对的话。"""
        if self.can_look and self.loading < 3 and _LOADING.search(text):
            self.loading += 1
            time.sleep(1.0)
            return "[页面刚才还在加载，已经等了一会儿。看新截图，出来了就接着把事做完]"
        if spot.wants_cart(spot.said_now(self.rep.text)) and self.wrote and not re.search(r"[？?]|没加|加不", text) and self.r.aimer.reader is not None:
            state = self._cart(1.6 if not self.looked else 0.0)
            if state == "order":
                self.looked = False
                return "[这是下单页，说明刚才按成了购买，没有加进购物车。先 press alt+left 退回商品页，再点写着「加入购物车」的那个按钮。这句做好了没有采信]"
            if state == "added":
                return ""
            if self.can_look and not self.looked:
                self.looked = True
                return "[没看到“加入成功”的提示，不能说加好了。看新截图：是不是还没选规格、要先登录、或者没按到。已经加上了才 done]"
        if self.can_look and self.halfway < 2 and _HALFWAY.search(text) and not _ONLY_HE_CAN.search(text):
            self.halfway += 1
            return "[这才走到一半，别停下来让用户自己选。看现在的屏幕，接着把剩下的点完，做成了再 done；真的没有这个功能就直说没找到]"
        if not text or _NOT_CLAIM.search(text):
            return ""
        wrote = [r for r in self.by_itself + self.rep.results if r.status == "executed" and r.command.is_write]
        if few := self._too_few():
            return few
        if self.r.retry and not wrote and self.can_look:
            self.doubted = True
            return ("[你一步都没做就说做好了，没有采信。用户刚刚才说没成，光说“已经开着”没有用：对照截图和窗口 / 标签页清单，"
                    "找到他真正要的东西切过去或点开；如果看着真的已经是了，就问他要的是哪一个，把你看到的候选说出来]")
        now = [r for r in self.rep.results[self.round_start:] if r.status == "executed" and r.command.is_write]
        said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
        if not wrote and (_CLAIMED.search(text) and not _STATE.search(text) or _DOING.search(text)) and _ORDER.search(said) \
                and (heavy.wants("quit", said) or not phonetic.related(said, self.frame.window_title or "")):      # 要退出的，它还在眼前正说明没退
            self.empty_claim = True
            return ("[你说做成了，可这次一步都没有做成，没有采信。真的去做：直接 open / go / click；"
                    "找不到就用 find 在硬盘里找，或者问用户一句具体的；确实做不了就照实说没弄成]")
        saved = self._saved_file() if _SAVE.search(said + text) else None
        if saved is not None:
            if saved:
                return ""        # 文件真的在硬盘上了
            self.unsaved = self.unsaved + 1 if self.can_look else 3
            if self.unsaved <= 2:
                return "[硬盘上还没有这个文件，没存上，没有采信。看截图：保存窗口出来了没有、路径打到哪去了；打进正文里的先撤销，再从菜单 文件→另存为（Mac 是 文件→存储）弄]"
        opens = _OPEN_ITEM.search(said) or (_GOES_IN.search(self.rep.text) and re.search(r"点开|打开了|(?<![加放填写装塞])进去了|在播", text)
                                            and wrote and wrote[-1].command.verb in ("click", "double"))
        if wrote and opens and not self._new_page(self.r.page_wait_s if self.r.page_wait_s < 1.5 else 1.5):
            self.unopened = self.unopened + 1 if self.can_look else 3
            if self.unopened <= 2:
                return "[网页还是原来那一页，没点开，没有采信。看新截图：目标没露全就先往下滚，再点它的标题文字；弹窗挡着就先关掉弹窗]"
        if not self.can_look:
            return ""
        if now and not self.looked and not _SENDS.search(said):
            came = [ln.text for ln in self._came_up()]
            if any(_WORKED.search(t) for t in came) and not any(_FAILED.search(t) for t in came):
                return ""            # 屏幕上冒出过“保存成功”：这就是凭据，不用再多看一轮
        if not self.looked and now and _MUST_SEE.search(said) and now[-1].command.verb not in SCENE_VERBS:
            self.looked = True
            if _SENDS.search(said) and any(r.command.verb == "type" for r in now):
                return "[已经打完字、按过发送了，千万别再打一遍，对方会收到两条。只看新截图：聊天记录里有这句、输入框空了就 done；字还停在输入框里才再按一次 enter]"
            return ("[按键都按了，但还没看结果，这句做好了没有采信。看新截图：东西真的发出去 / 建好 / 存好 / 删掉了、位置和对象都对，才 done；"
                    "不对就接着弄，做不成就照实说]")
        if self.looked or not now or not _NEEDS_LOOK.search(said) or now[-1].command.verb in SCENE_VERBS | {"open"}:
            return ""
        if self._landed(said, now[-1].command):
            return ""
        self.looked = True
        return "[刚才点完还没看结果，这句做好了没有采信。看新截图：用户要的东西真的出来了才 done；没出来就换个办法]"

    def _landed(self, said: str, cmd: ActionCommand) -> bool:
        """点完之后有没有真凭据：窗口标题变成了用户说的东西；或者点的是名字对得上的控件而且画面变了。"""
        before = self.frame.window_title
        el = self.elements.get(cmd.element_id) if cmd.element_id is not None else None
        named = el is not None and (phonetic.related(said, el.name)
                                    or bool(_WANT_CLOSE.search(said) and _CLOSE_MARK.fullmatch(el.name.strip())))
        end = time.perf_counter() + 0.6
        while True:
            fg = self.r._foreground_fast()
            title = fg[0] if fg else ""
            if title and title != before and (phonetic.related(said, title) or phonetic.cross_score(said, title) >= 0.6):
                return True
            if time.perf_counter() >= end:
                break
            time.sleep(0.1)
        if not named or self.frame.pixels is None:
            return False
        try:
            self.r.invalidate_frame()
            frame, _els = self.r.observe()
            return float(np.mean(np.abs(thumbnail_gray(frame.pixels) - thumbnail_gray(self.frame.pixels)))) >= 0.5
        except Exception:
            return False

    def _needs_eyes(self, cmd: ActionCommand) -> bool:
        """这一轮没给截图：它自己说要看、说没找到、问用户指哪个、或者点的地方并没有写着那几个字，都换成截图再来。"""
        if self._just_scrolled() and cmd.verb in ("click", "double") and cmd.has_point and cmd.label:
            return False         # 刚翻过页：到 _after_scroll 里在新的一屏上找那几个字
        if cmd.verb == "click" and cmd.has_point and self._clicked_before(cmd):
            return True          # 光看字又绕回点过的地方：多半是没看出来已经成了
        if self.look or cmd.verb == "look":
            return True
        if cmd.verb == "done":
            return bool(_CANT_SEE.search(cmd.text or ""))
        if cmd.verb == "talk":       # 让它办事，它光看字就聊起来：“我算了一下，凑不出来”。多半是没看全或者算错了，看着图再定
            said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
            return self.r.can_talk and _GIVES_UP.search(cmd.text or "") is not None and _ORDER.search(said) is not None and not _ASKING.search(said) \
                and not any(r.status == "executed" and r.command.is_write for r in self.rep.results)
        if cmd.verb in ("click", "double", "pick", "move", "drag") and cmd.has_point and cmd.element_id is None:
            return not self.page.near(cmd.label or (cmd.text if cmd.verb == "pick" else "") or "", cmd.x, cmd.y)
        return False

    def _on_dropdown(self, cmd: ActionCommand) -> bool:
        """刚点开一个下拉框就全选、打字、按 Tab：会把它关掉，等于白点。打的字当成要选的那项，去列表里选。"""
        if self.picked and cmd.verb == "press" and list(cmd.keys) in (["tab"], ["enter"]):
            self._add(ActionResult(cmd, "skipped", "已经选好了，不用再按", "L0"))
            return True
        if cmd.verb != "wait":
            self.picked = False
        if self.combo is None or cmd.verb == "wait":
            return False
        target, before = self.combo
        if cmd.verb == "press" and list(cmd.keys) in (["ctrl", "a"], ["cmd", "a"]):
            self._add(ActionResult(cmd, "skipped", "这是下拉框，不用全选", "L0"))
            return True
        self.combo = None
        if cmd.verb in ("click", "double") and cmd.element_id is None:
            self.round_failed = True
            self.held += 1
            self.notes.append("[下拉框刚点开，选项还没看到，后面的没做。看新截图里的选项，用 pick 选]")
            self._add(ActionResult(cmd, "skipped", "选项还没看到，先看一眼再点", "L0"))
            return True
        if cmd.verb != "type" or not (cmd.text or "").strip() or len(cmd.text) > 24 or self.r.aimer.reader is None:
            return False
        l, t, w, h = target.bounds
        alt = ActionCommand(verb="pick", x=target.center[0], y=target.center[1], text=cmd.text.strip(), label=target.name, raw=cmd.raw, source=cmd.source)
        got = self._dropdown().pick((l, t, l + w, t + h), alt.text, before, self._may_choose)
        self.r.invalidate_frame()
        if not got.options:           # 点开没有列表：是能直接打字的那种（或者名字里看不出来的搜索框）
            self.r.backend.execute(ActionCommand(verb="press", keys=("cmd" if self.r.backend.platform is Platform.MACOS else "ctrl", "a"), source="pick"), self.mode)
            return False
        self._picked(alt, got)
        return True

    # ------------------------------------------------------------ 写代码（见 codebox.py）
    def _front(self) -> Tuple[str, str]:
        return self.r._foreground_fast() or (self.frame.window_title or "", self.frame.process_name or "")

    def _fixing(self) -> bool:
        """他在说刚写的代码不对。"""
        at, text = self.r.last_code
        return bool(text) and time.monotonic() - at < codebox.LATELY_S and (codebox.complains(self._his_words()) or bool(self.r.retry) and codebox.wants(self._his_words()) > 0)

    def _wants_code(self, kind: str) -> bool:
        """他这句是不是要往眼前的代码框里写。光说“写完它”，得眼前真有代码框。"""
        want = 2 if self._fixing() else codebox.wants(self._his_words())
        if not want:
            return False
        title, proc = self._front()
        if kind == "code" or codebox.IDE.search(proc) or codebox.SITE.search(title) and _is_browser(proc, title) or self._code_spot() is not None:
            return True
        return want == 2 and kind == "text"

    def _code_spot(self) -> Optional[UIElement]:
        """元素表里的代码框。"""
        return next((e for e in self.elements if codebox.NAMED.search(e.name or "")), None)

    def _code_keys(self, clip, kind: str) -> codebox.CodeBox:
        mod = Platform.parse(self.r.backend.platform).primary_modifier
        press = lambda *keys: self.r.backend.execute(ActionCommand(verb="press", keys=keys, source="code"), self.mode).status == "executed"      # noqa: E731
        return codebox.CodeBox(press, clip, mod, self.r.backend.typed_text if kind == "text" else None)

    def _into_box(self, x: int, y: int) -> str:
        """点进框里 → 光标现在在什么里面。"""
        if self.elements.hit_sensitive(x, y) or self.r.backend.execute(ActionCommand(verb="click", x=x, y=y, source="code"), self.mode).status != "executed":
            return "field"
        time.sleep(0.15)
        return self.r.backend.focus_kind()

    def code_now(self) -> Optional[str]:
        """这一轮要不要写代码：要的话，把代码框里现在的内容写给模型看；不是写代码返回 None。"""
        if not self.mode.executes or not (self._fixing() or codebox.wants(self._his_words())):
            return None
        self.coding = self._wants_code(self.r.backend.focus_kind())
        if not self.coding:
            return None
        if self.code_box is None and self.code_tries < 2:
            self.code_tries += 1
            try:
                self._read_code()
            except Exception as e:  # noqa: BLE001 —— 读不到就照着截图写，写的时候还会再读一遍
                self.r.log(f"没读到代码框：{type(e).__name__}: {e}")
            if self.code_moved:
                self.r.invalidate_frame()
                self.frame, self.elements = self.r.observe()
        return codebox.prompt(self.code_box, self.r.last_code[1] if self._fixing() and not self.code_ok else "", self.code_moved)

    def _read_code(self) -> None:
        idle = self.r.backend.user_idle_ms()
        if self.mode is not ExecutionMode.DRIVE or self.r._keys_off() or idle is not None and idle < YIELD_MS:      # 他正在打字，别去动选区
            return
        kind = self.r.backend.focus_kind()
        if kind == "text":      # 不用动选区就读得全
            self.code_box = self.r.backend.typed_text()
            return
        spot_, clip = self._code_spot(), self.r.backend.clipboard()
        if clip is None:
            return
        title, proc = self._front()
        if kind != "code" and spot_ is not None:
            kind, self.code_moved = self._into_box(*spot_.center), True
        if kind != "code" and (kind or not (_is_browser(proc, title) and codebox.SITE.search(title))):      # 看不出光标在哪时，只在写代码的网页里试：在终端里，ctrl+c 会把正跑着的程序停掉
            return
        with clip:
            box = self._code_keys(clip, kind)
            text = box.read()
            box.free()
        self.code_moved = True
        if not box.unread and not codebox.is_data(text) and (kind == "code" or text and not codebox.is_page(text, title)):
            self.code_box = text

    def no_code(self, why: str, bad: str = "代码没写进去，框里还是原来的。") -> None:
        self.round_failed = True
        self.code_bad, self.code_ok = bad, False
        self.notes.append(f"[代码没有写进去：{why}]")

    def _typed_code(self, cmd: ActionCommand) -> bool:
        """往代码框里 type：编辑器会自己补括号、加缩进，打进去就乱了。改走整份换的那条路。"""
        text = cmd.text or ""
        lines = "\n" in text.strip() and codebox.is_code(text)
        if self.mode is not ExecutionMode.DRIVE or not (self.coding or lines) or re.match(r"\s*https?://", text):
            return False
        if cmd.has_point:      # 要先点一下再打的：点了才知道是不是代码框
            if not (lines or codebox.is_code(text)) or self.elements.hit_sensitive(cmd.x, cmd.y):
                return False
            kind = self._into_box(cmd.x, cmd.y)
        else:
            kind = self.r.backend.focus_kind()
        title, proc = self._front()
        if kind == "code" or kind == "text" and codebox.IDE.search(proc):
            return True
        return self.coding and not kind and codebox.is_code(text) and (bool(codebox.IDE.search(proc)) or _is_browser(proc, title))

    def _code(self, cmd: ActionCommand) -> ActionResult:
        """把代码框里的内容整份换成 cmd.text，读回来一样才算数。"""
        new, backend = cmd.text or "", self.r.backend
        title, proc = self._front()
        def bad(why: str, tell: str = "代码没写进去，框里还是原来的。") -> ActionResult:
            self.no_code(why, tell)
            return ActionResult(cmd, "skipped", why)
        point = cmd.has_point
        kind = self._into_box(cmd.x, cmd.y) if point else backend.focus_kind()
        if not point and kind not in ("code", "text") and (at := self._code_spot()) is not None:
            kind, point = self._into_box(*at.center), True
        if kind == "field" or not point and (kind == "page" or not kind and not _is_browser(proc, title)):
            return bad("光标不在代码框里。看截图里代码框在哪，写 code X Y \"整份代码\"，X Y 是代码框中间")
        clip = backend.clipboard()
        if clip is None:
            return bad("这台电脑上借不了剪贴板，没法整份写进去再核对" + ("（要装 xclip 或 wl-clipboard）" if backend.platform is Platform.LINUX else ""), "这台电脑上我没法把代码稳稳写进去，得你自己贴一下。")
        try:
            why, ok, old, now = self._swap(clip, kind, point, new)
        except Exception as e:  # noqa: BLE001 —— 按键没发出去、剪贴板被占着
            return bad(f"写到一半出错了：{e}", "代码没写成，框里现在什么样我没核对到，你看一眼。")
        if why:
            return bad(why)
        self.r.last_code = (time.monotonic(), now if ok else new)      # 编辑器自己排过版的，以框里的为准
        self.code_box, self.code_moved = now, True
        if not ok:
            back = codebox.same(now, old)
            return bad(f"写了两遍，读回来都跟你给的不一样，{'已经撤回原来的样子' if back else '也没能撤回原样'}。照程序读出来的那份再看看",
                       "代码没写进去，框里还是原来的。" if back else "代码没写对，框里现在是乱的，你撤销几下，或者让我重写。")
        if self.code_ok and codebox.landed(new, old):      # 自查完又给了一模一样的一份：就是没错
            self.rep.done, self.finished = self._code_said(True), True
        elif self.can_look and self.code_checks < codebox.CHECKS:
            self.code_checks += 1
            self.code_due, self.recheck = True, codebox.CHECK
        self.code_ok, self.code_bad = True, ""
        return ActionResult(cmd, "executed", f"写进代码框了，读回来核对过，一样，共 {len(new.splitlines())} 行")

    def _code_said(self, checked: bool) -> str:
        """代码写好了跟他说什么：只说真做过的。"""
        return codebox.CODE_DONE if not checked else codebox.CODE_AGAIN if self._was_wrong else codebox.CODE_CHECKED

    def _swap(self, clip, kind: str, point: bool, new: str) -> Tuple[str, bool, str, str]:
        """借着剪贴板换 → (不该换的原因, 换成了没有, 原来的, 框里现在的)。"""
        title, proc = self._front()
        free = codebox.lets_go(self._his_words(), self.r.dialogue)
        with clip:
            box = self._code_keys(clip, kind)
            old = box.read()
            why = ""
            if kind not in ("code", "text") and (codebox.is_page(old, "" if codebox.IDE.search(proc) else title) or not old.strip() and not point):
                why = "光标不在代码框里，全选选中的是整个网页。看截图里代码框在哪，写 code X Y \"整份代码\"，X Y 是代码框中间"
            elif codebox.is_data(old):
                why = "光标在测试用例的框里，不是写代码的地方。写 code X Y \"整份代码\"，X Y 是代码框中间"
            elif old.strip() and not codebox.is_code(old) and not free:
                why = "这个框里原来写的不是代码，没有盖掉。找对地方，或者 done 问他“原来的要换掉吗？”"
            elif codebox.same(old, new):
                if self._fixing() and not self.code_ok:
                    self.code_box = old
                    why = "你给的跟框里现在的一字不差，等于没改。对照题目找出错在哪，再写"
            elif not free and not codebox.same(old, self.r.last_code[1]) and (lost := codebox.loses(old, new)):
                self.code_box, self.code_moved = old, True
                why = f"{lost}，没有盖掉。要写的就是它：把原来的也写进去，给完整的一份；不是一回事：done 问他“原来的要换掉吗？”"
            self._was_wrong = self._was_wrong or self._fixing()
            ok, now = (False, old) if why else (True, old) if codebox.same(old, new) or self.code_ok and codebox.landed(new, old) else box.write(new, old)
            box.free()
        return why, ok, old, now

    def _dropdown(self) -> Dropdown:
        b = self.r.backend
        return Dropdown(getattr(b, "grab", None) or (lambda: b.capture().pixels), lambda c: b.execute(c, self.mode).status == "executed", self.r.aimer.reader,
                        stop=lambda: self.r.cancel.is_set() or b.emergency_stop())

    def _may_choose(self, x: int, y: int, name: str) -> bool:
        c = ActionCommand(verb="click", x=x, y=y, label=name, source="model")
        return self.safety.evaluate(c, UIElement(0, "listitem", name, (x - 1, y - 1, 2, 2)), self.elements, interactive=True).allowed

    def _pick(self, cmd: ActionCommand, target: Optional[UIElement]) -> ActionResult:
        if self.r.aimer.reader is None:      # 这台电脑认不了字：只点开，让规划器看着截图选
            res = self.r.backend.execute(ActionCommand(verb="click", x=cmd.x, y=cmd.y, source="pick"), self.mode)
            self.round_failed = True
            self.notes.append("[下拉框点开了，看新截图，用 click 点要的那一项；没看到就在列表上 scroll]")
            return ActionResult(cmd, res.status, res.detail)
        if target is not None and target.bounds[3] <= 120:
            l, t, w, h = target.bounds
            box = (l, t, l + w, t + h)
        else:
            box = (cmd.x - 110, cmd.y - 22, cmd.x + 110, cmd.y + 22)
        got = self._dropdown().pick(box, cmd.text or "", self.opened, self._may_choose)
        self.opened = None
        if got.ok:
            self.picked = True
            return ActionResult(cmd, "executed", got.say)
        self.round_failed = True
        self.notes.append(f"[下拉框没选成：{got.say}]")
        return ActionResult(cmd, "executed" if got.acted else "skipped", "没选成：" + got.say)

    def _picked(self, cmd: ActionCommand, got) -> None:
        self.wrote, self.picked = True, got.ok
        if not got.ok:
            self.round_failed = True
            self.held += 1
            self.notes.append(f"[下拉框没选成：{got.say}]")
        self._add(ActionResult(cmd, "executed", got.say if got.ok else "没选成：" + got.say, "L4"))

    def _read(self, box=None):
        """现在屏幕上的字；认不了字时返回 []。"""
        if self.r.aimer.reader is None:
            return []
        grab = getattr(self.r.backend, "grab", None)
        try:
            return self.r.aimer.reader.read(grab() if grab is not None else self.r.backend.capture().pixels, box, 1) or []
        except Exception:
            return []

    def _his_words(self) -> str:
        """他自己说的话。照模型翻好的那句办时，任务写的是模型的话，不能拿来当他点过头。"""
        return self.r.told or spot.said_now(self.rep.text)

    def _would_buy(self, cmd: ActionCommand) -> bool:
        """按下去会去下单、付钱，用户又没说要买：不按。他要的是加购物车、旁边就有那个按钮时，改成按那个。"""
        said = self._his_words()
        if self.r.aimer.reader is None or self.frame.pixels is None:
            return False
        x, y, el = cmd.x, cmd.y, self._target(cmd)
        name = el.name if el is not None and 0 < len(el.name.strip()) <= 16 else ""
        read = self.r.aimer.reader.read
        if not spot.is_buy(name):
            words = read(self.frame.pixels, (x - 200, y - 50, x + 200, y + 50), 2) or []
            name, self.whole = spot.under(words, x, y), spot.whole(words, self.frame.pixels, x, y)
            if not spot.is_buy(name) and spot.is_buy(self.whole):      # “支付　¥1299.00”：离得最近的那段只是金额
                name = self.whole
        self.under = name or ""
        if spot.is_install(name or cmd.label or "") and spot.wants_install(said, name or cmd.label or "", f"{self.frame.window_title or ''} {cmd.label or ''}") \
                and not self.unticked and (extra := spot.left_out(said)):
            self.unticked = self.round_failed = True      # 一按就都装上了，收不回来：看清楚再按，只拦这一次
            self.held += 1
            self.notes.append(f"[先没按「{(name or cmd.label)[:16]}」：用户说了「{extra}」不要装。看新截图：这一类的勾都去掉了、要装的那样还在，就再按一次；还勾着的先去掉]")
            self._add(ActionResult(cmd, "skipped", "有他不要装的，先核对勾选", "L0"))
            return True
        if spot.is_install(name or cmd.label or "") and not spot.wants_install(said, name or cmd.label or "", f"{self.frame.window_title or ''} {cmd.label or ''}"):
            name = name or cmd.label
            self.round_failed = True
            self.held += 1
            self.notes.append(f"[没有按：那个按钮写的是「{name[:16]}」，按了会在电脑上装东西或者重启，用户没说要。换别的办法；真的只能这样就先问他]")
            self._add(ActionResult(cmd, "skipped", f"「{name[:16]}」会装东西或重启，用户没说要", "L0"))
            return True
        if not spot.is_buy(name) and (name or not spot.is_buy(cmd.label or "")):
            return False
        name = name or cmd.label
        if spot.may_buy(said, name):
            return False
        cart = spot.alone(read(self.frame.pixels, None, 1) or [], "加入购物车") if spot.wants_cart(said) else []
        if len(cart) == 1:
            l, t, r, b = cart[0]
            cmd.x, cmd.y, cmd.label, cmd.element_id = (l + r) // 2, (t + b) // 2, "加入购物车", None
            return False
        self.round_failed = True
        self.held += 1
        self.notes.append(f"[没有按：那个按钮写的是「{name[:16]}」，按了会去下单付钱，用户没明说。"
                          + ("他要的是写着「加入购物车」的那个按钮，没露出来就先滚动找]" if spot.wants_cart(said) else "换别的办法；真的只能这样就先问他]"))
        self._add(ActionResult(cmd, "skipped", f"「{name[:16]}」会去下单，用户没说要买", "L0"))
        return True

    def _cart(self, wait_s: float = 1.6) -> str:
        """加购之后等凭据：提示一般半秒内弹出来，过一两秒就没了。"""
        end = time.perf_counter() + wait_s
        came = self._came_up()           # 模型话还没说完，提示可能已经闪过去了：看屏幕的那边留着
        if came and spot.cart_state(came) == "added":
            return "added"
        while True:
            state = spot.cart_state(self._read())
            if state or self.r.aimer.reader is None or self.r.cancel.is_set() or time.perf_counter() >= end:
                return state
            time.sleep(0.12)

    def _came_up(self) -> list:
        """上一下动手之后，屏幕上新冒出来过的字（闪一下就没了的也算）。"""
        eye, reader = self.r.watch, self.r.aimer.reader
        if eye is None or reader is None or not self.did_at:
            return []
        out = []
        for shot in eye.since(self.did_at)[-4:]:
            if shot.piece is not None:
                out += reader.read(shot.piece, None, 2 if shot.piece.shape[0] < 120 else 1) or []
        return out

    def _wait(self, cmd: ActionCommand) -> bool:
        """模型说等一秒：画面变了并且停下来就不等了。没变就照它说的等满。"""
        grab = getattr(self.r.backend, "grab", None)
        last = next((r.command for r in reversed(self.rep.results) if r.command.is_write), None)
        if self.lasting and grab is not None and self.frame.pixels is not None:
            self._add(ActionResult(cmd, "executed", "", "L0"))      # 一动就送去看，见 _until_moves
            return True
        if grab is None or cmd.seconds <= 0.3 or self.frame.pixels is None or last is None or last.verb not in ("click", "double", "press", "go", "scroll", "pick"):
            return False
        t0, prev, base = time.perf_counter(), None, thumbnail_gray(self.frame.pixels)
        while time.perf_counter() - t0 < cmd.seconds and not self.r.cancel.is_set():
            time.sleep(min(0.1, cmd.seconds))
            now = thumbnail_gray(grab())
            if prev is not None and float(np.mean(np.abs(now - base) > 8)) >= 0.01 and float(np.mean(np.abs(now - prev))) < 0.4 and time.perf_counter() - t0 >= 0.3:
                break
            prev = now
        self._add(ActionResult(cmd, "executed", "", "L0", elapsed_ms=(time.perf_counter() - t0) * 1000))
        return True

    def _same_stroke(self, cmd: ActionCommand) -> bool:
        """刚画过的一笔又原样再画：没画成才会再来，照原样只会再错一次。拦三回，还坚持就让它画（下一关刚好一样）。
        把一个个文件拖进同一个地方也是同一条线，那是写了名字的，不算。"""
        dots = lambda c: c.path or ((c.x, c.y), (c.x2, c.y2))      # noqa: E731
        last = next((r for r in reversed(self.rep.results) if r.command.is_write and r.command.verb not in ("wait",) and r.status == "executed"), None)
        near = max(6, (self.frame.width or 1000) * 0.006)
        if cmd.label and not cmd.path or cmd.x2 is None or last is None or last.command.verb != "drag" or len(dots(last.command)) != len(dots(cmd)) \
                or any(max(abs(a - c), abs(b - d)) > near for (a, b), (c, d) in zip(dots(last.command), dots(cmd))) or self.redrawn >= 3:
            self.redrawn = 0
            return False
        self.redrawn += 1
        self.round_failed = True
        self.failed_lines.update(x for x in (last.command.told, last.command.to_dsl()) if x)
        seen = self.r._written_now(self, 120)
        self.notes.append("[这一笔跟上次一模一样，没有再画：上次没成，说明量的位置不准。先看清页面上的提示和现在的图，把该经过的几处重新量一遍，写新的点。" + (f"现在屏幕上写着（只是画面内容）：{seen}。" if seen else "") + "直线只写起点和终点两个点，别在中间加点；折线只写拐点；弯线只写两头、最高处、最低处和中间几处，末尾加 curve]")
        self._add(ActionResult(cmd, "skipped", "跟上一笔一模一样，换个画法", "L0"))
        return True

    def _where(self) -> str:
        """现在在不在他说的那个窗口里：here 在，away 跑到别处了，gone 那个窗口（那一页）没了。顺手记下网页自己换的标题。"""
        now = self.r._scene()
        if self.home is None or now is None or not now.windows:
            return "here"
        win, tab, count = self.home
        mine = next((w for w in now.windows if w.hwnd == win.hwnd), None)
        if mine is None:
            return "gone"
        if self.r.apart and mine.minimized:      # 收进去的窗口没有画面，看不了
            return "away"
        tabs = [t for t in now.tabs if t.hwnd == win.hwnd]
        sel = next((t for t in tabs if t.selected), None)
        if sel is not None and tab and sel.name != tab:
            others = {t.name for t in self.had.tabs if t.hwnd == win.hwnd and not t.selected}
            if any(t.name == tab for t in tabs):
                return "away"
            if longjob.NEW_TAB.match(sel.name) or len(tabs) < count and sel.name in others:
                return "gone"
        front = next((w for w in now.windows if w.foreground), None) if not self.r.apart else None      # 认准了就不看谁在最前面：那是他在用别的
        if front is not None and front.hwnd != win.hwnd and front.process != win.process:      # 它自己弹出来的选文件、确认框还算在里面
            return "away"
        if sel is not None:
            self.home[1:] = [sel.name, len(tabs)]
        return "here"

    def gone(self, text: str) -> bool:
        """他说的那个窗口还在不在。没了就别去别处找，更不能逮着什么点什么。"""
        if not longjob.stays(text, tuple(self.added)):
            self.home = None
            self.r.let_go()
            return False
        if self.home is None and self.had is not None and self.strayed == 0:
            win = next((w for w in self.had.windows if w.foreground), None)
            tabs = [t for t in self.had.tabs if win is not None and t.hwnd == win.hwnd]
            self.home = [win, next((t.name for t in tabs if t.selected), ""), len(tabs)] if win is not None else None
            if win is not None and self.mode is ExecutionMode.DRIVE and self.r.backend.own_mouse:
                self.r.apart = bool(self.r.backend.hold(win.hwnd))      # 从现在起各用各的：他去用别的窗口，这边照样看得见、点得着
        if self._where() != "gone":
            return False
        time.sleep(0.4)      # 换页、重画的那一下可能正好读不到
        self.r.invalidate_frame()
        return self._where() == "gone"

    def _on_tab_strip(self, cmd: ActionCommand) -> bool:
        """这一下落在浏览器顶上那排标签页、窗口按钮里，不在网页里。"""
        if cmd.verb not in ("click", "double") or not cmd.has_point or not _is_browser(self.frame.process_name or "", self.frame.window_title or ""):
            return False
        high = self.frame.height
        if any(e.role == "tab" and e.center[1] < 0.12 * high and abs(e.center[1] - cmd.y) <= 0.015 * high for e in self.elements):
            return True
        box = self.r.backend.front_box()
        return box is not None and (box[1] > 0 or box[3] < high) and 0 <= cmd.y - box[1] <= 0.03 * high      # 全屏放着的没有这一排

    def _leaves(self, cmd: ActionCommand) -> bool:
        """他说的就是眼前这个窗口里的事：不切走、不点标签栏；已经走丢了，先切回来再说。返回这一步是不是不做了。"""
        if self.home is None or not cmd.is_write:
            return False
        win, tab, _ = self.home
        at, why = self._where(), ""
        if at == "gone" and self.gone(self.rep.text):
            self.rep.done, self.finished = longjob.GONE, True
            self._add(ActionResult(cmd, "skipped", "他说的那个窗口不见了，先停下", "L0"))
            return True
        if at == "away":
            now = self.r._scene()
            here = next((w for w in now.windows if w.hwnd == win.hwnd), None)
            page = next((t for t in now.tabs if t.hwnd == win.hwnd and t.name == tab), None)
            self.strayed += 1
            try:
                ok = self.strayed <= 4 and here is not None and (here.foreground or self.r.backend.window_op(here, "go")) \
                    and (page is None or page.selected or self.r.backend.switch_tab(page) is not False)
            except Exception as e:  # noqa: BLE001
                self.r.log(f"切回原来的窗口失败：{type(e).__name__}: {e}")
                ok = False
            self.r.invalidate_frame()
            if not ok:
                self.rep.done, self.finished = "一直回不到你说的那个窗口，我先停下，你看一眼。", True
                self._add(ActionResult(cmd, "skipped", "切不回他说的那个窗口", "L0"))
                return True
            why = longjob.BROUGHT_BACK
        elif cmd.verb in ("go", "open"):
            item = self.scene.get(cmd.text) if cmd.verb == "go" and self.scene is not None else None
            if item is None or item.hwnd != win.hwnd or tab and hasattr(item, "selected") and item.name != tab:
                why = longjob.ELSEWHERE
        elif self._on_tab_strip(cmd):
            why = longjob.TABS_ONCE
        if not why:
            return False
        self.round_failed = True
        self.held += 1
        self.notes.append(f"[{why}]")
        self._add(ActionResult(cmd, "skipped", why.split("。")[0].split("：")[0], "L0"))
        return True

    def _wrong_home(self, cmd: ActionCommand) -> bool:
        """名字里写着“2月”，旁边就有“2月”，却要放进“1月”：多半看串行了。放进去就看不见了，所以放之前拦一次；它再写一遍就照办。"""
        what, where = (cmd.label or "").strip(), (cmd.text or "").strip()
        if cmd.path or not what or not where or what in self.asked_home or not (right := self.r.aimer.belongs(self.frame, what, where)):
            return False
        self.asked_home.add(what)
        self.round_failed = True
        self.held += 1
        self.notes.append(f"[没有放：「{what[:24]}」名字里写的是「{right[:16]}」，你要放进「{where[:16]}」。看清楚放哪个；他要的真是这样，再写一遍就照办]")
        self._add(ActionResult(cmd, "skipped", f"名字里写的是「{right[:16]}」，再看一眼", "L0"))
        return True

    def _starts_over(self, cmd: ActionCommand) -> bool:
        """真实出过的错：前几轮没做好，它自己点了“退出”又重新开始。退不退、重不重来是他的事；他说了只点一次的，点成了就不再点。"""
        if not self.lasting:
            return False
        target, said = self._target(cmd), self.rep.text
        name = f"{cmd.label or ''} {target.name if target is not None else ''}".strip()
        why = ""
        on = next((w for n in (cmd.label, target.name if target is not None else "") if (w := longjob.already_on(said, n or ""))), "")
        if on and self.kept.count(on) < 3:
            self.kept.append(on)
            self.held += 1
            self.notes.append(f"[没有点：按钮上写的是现在的样子，「{on}」已经开着，再点就关掉了。不用管它，接着办]")
            self._add(ActionResult(cmd, "skipped", f"「{on}」已经开着，再点就关了", "L0"))
            return True
        if longjob.starts_over(said, name):
            why = "他没让退出，也没让重来"
        elif longjob.ends_it(said, name) and self.kept.count("end") < 2:      # 真该点的，看清楚再写两回就让它点
            self.kept.append("end")
            why = f"「{name[:12]}」会让整件事提前收场，他没说要结束"
        else:
            for word in longjob.once_on(said):
                if word not in name:
                    continue
                did = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write and r.command.verb != "wait"]
                at = max((i for i, c in enumerate(did) if c.verb in ("click", "double") and (word in (c.label or "")
                          or not c.label and c.has_point and cmd.has_point and max(abs(c.x - cmd.x), abs(c.y - cmd.y)) <= 14)), default=None)      # 没写点的是什么：看是不是同一处
                if at is not None and at < len(did) - 1:      # 点完又做了别的：那一下是点成了的
                    why = f"他说了「{word[:10]}」只点一次，已经点过了"
        if not why:
            return False
        self.round_failed = True
        self.held += 1
        self.notes.append(f"[{why}，没有点。前面没做好也算数，接着眼前的往下办；已经到头了，就 done 照实说做成了多少]")
        self._add(ActionResult(cmd, "skipped", why, "L0"))
        return True

    def mull(self, why: str, note: str = "", wait: bool = False) -> bool:
        """停下来认真想一遍（desktop/ponder.py）。wait：等想好了再往下做。→ 有没有新想出来的。"""
        p = self.ponder
        if not p.able and not p.busy:
            return False
        lines = [f"{r.command.told or r.command.to_dsl()} → {'做了' if r.status == 'executed' else '没做'}{('：' + r.detail) if r.detail and r.status != 'executed' else ''}" for r in self.rep.results]
        was = p.advice
        p.start(why, longjob.whole(self.rep.text.rsplit("当前用户要求：", 1)[-1], self.added), lines, self.r.ears.told(), self.frame.pixels, note)
        self.rep.extra["ponder"] = p.log
        if not wait:
            return False
        if p.busy:
            self.r.step(steps.THINK, True)
            p.wait(self.r.cancel)
        return p.advice is not was

    def advised(self) -> str:
        """刚想出来的那几句；做过四步以后只留规则。盯着变的画面时，想的那几秒里早换了样，也只留规则。"""
        p, n = self.ponder, sum(1 for r in self.rep.results if r.status == "executed" and r.command.is_write and r.command.verb != "wait")
        if p.advice is None:
            return ""
        if p.advice is not self._advice:
            self._advice, self.advice_at = p.advice, n
        return p.advice.told(n - self.advice_at < 4 and self.pace != "fast")

    def _again(self, cmd: ActionCommand) -> bool:
        """连着点同一处：起没起作用、该不该接着点，光比画面比不出来（旁边有东西在动就都算“变了”），交给云端看前后画面定。"""
        if cmd.verb not in ("click", "double") or not cmd.has_point or self.ponder.think is None:
            return False
        near = lambda x, y: max(abs(x - cmd.x), abs(y - cmd.y)) <= 14      # noqa: E731
        did = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write and r.command.verb != "wait"]
        n = 0
        while n < len(did) and did[-1 - n].verb == cmd.verb and did[-1 - n].has_point and near(did[-1 - n].x, did[-1 - n].y):
            n += 1
        if n == 0:
            self.stuck = 0
            return False
        shots, px = self.ponder.shots, self.frame.pixels
        if n < 2 and shots and px is not None:      # 整页都换了（安装向导的“下一步”）：不是在原地点
            was, now = shots[-1][1], _downscale(px, pondering.SIDE)
            if was.shape == now.shape and float(np.mean(np.abs(was[::4, ::4, 1].astype(np.int16) - now[::4, ::4, 1]) > 24)) > 0.06:
                return False
        ok = next((f for f in self.fine if near(f[0], f[1])), None)
        if ok is not None and n < ok[2]:
            return False
        if self.spot is not None and near(self.spot[0], self.spot[1]):      # 上一下边做边问的，这会儿该有答案了
            self.ponder.wait(self.r.cancel)
            new = self.ponder.advice is not self.spot[2]
            self.spot = None
        else:
            hold, was = n >= 2 or self.pace != "fast", self.ponder.advice
            new = self.mull(pondering.AGAIN, f"连着点了 {n} 下「{(cmd.label or '')[:20]}」，又要点", wait=hold)
            self.spot = None if hold else (cmd.x, cmd.y, was)
        got = self.ponder.advice
        if not new or got is None or got.again is None:
            return False
        if got.again:
            self.fine = [f for f in self.fine if not near(f[0], f[1])] + [(cmd.x, cmd.y, n + 8)]
            return False
        self.stuck += 1
        if self.stuck > 3:
            return False
        self.round_failed = True
        self.held += 1
        self.notes.append("[没有再点：前后画面细看过了，再点也没用。照刚想好的办法做]")
        self._add(ActionResult(cmd, "skipped", "再点也没用，先换办法", "L0"))
        return True

    def _not_really(self, cmd: ActionCommand) -> bool:
        """收工之前云端对着他的原话再核对一遍；它说没完就接着做，最多打回三次。"""
        if self.refused >= 3 or longjob.yours(cmd.text or "") or not self.ponder.able:
            return False
        if not self.mull(pondering.OVER, f"它要说的是「{(cmd.text or '')[:80]}」", wait=True) or self.ponder.advice.over is not False:
            return False
        self.refused += 1
        self.claims, self.claim_px = 0, None
        return True

    def _on_the_spot(self, cmd: ActionCommand) -> None:
        """点的就是正盯着的那个：程序跟出来的位置比模型写的准，照程序的点。"""
        gaze = self.r.gaze
        got = gaze.where() if gaze is not None and self.lasting and cmd.source == "model" and cmd.has_point and cmd.verb in ("click", "double") else None
        if got is None or got[3] or not gaze.started or gaze.busy:
            return
        x, y, w, h = *got[:2], *gaze.size()
        if (x, y) != (cmd.x, cmd.y) and abs(cmd.x - x) < 0.7 * w and abs(cmd.y - y) < 0.7 * h:
            self.rep.extra.setdefault("spot", []).append([cmd.x, cmd.y, x, y])
            cmd.x, cmd.y, cmd.element_id = x, y, None
            if self.mark is not None:      # 这是它现在的位置：从刚才那一眼接着看
                self.mark = hand.Mark(self.marked[1], int(x), int(y))

    def _follow(self, cmd: ActionCommand) -> None:
        """盯住模型指的那个东西。它指的是送给它看的那张画面里的，所以从那一刻起跟。"""
        gaze = self.r.gaze
        if cmd.text == "follow off" or not self.lasting:
            if gaze is not None:
                gaze.drop()
            self._add(ActionResult(cmd, "executed" if self.lasting else "skipped", "", "L0"))
            return
        if gaze is None:
            self.r._set_pace(self, "fast", follow=True)
            gaze = self.r.gaze
        if gaze is None:
            self._add(ActionResult(cmd, "skipped", "这台电脑上跟不了，看图判断", "L0"))
            return
        at, eye = self.r._looked_at - 0.12, self.r.watch
        which = re.search(r"\d+", cmd.text)
        if which and eye is not None and 1 <= int(which.group()) <= len(eye.film_at[-8:]):      # 它说的是前面第几张小图里的
            at = eye.film_at[-8:][int(which.group()) - 1]
        new = gaze.point(int(cmd.x), int(cmd.y), at, cmd.label or "")
        self._add(ActionResult(cmd, "executed" if new else "skipped", "" if new else "这会儿看不了屏幕，跟不了" if gaze.dead else "正跟着，它已经在动了，不换", "L0"))

    def _too_soon(self, cmd: ActionCommand) -> bool:
        """长活说做完了：第一次不算，看了新截图还这么说、画面也没再变，才信。是在问他的，马上放行。"""
        if longjob.yours(cmd.text or "") or self.claims >= longjob.CLAIMS:
            return False
        if longjob.halfway(cmd.text or "") and self.halfway < 6:      # “第 5 回合开始”是在报进度，不是办完了
            self.halfway += 1
            return True
        px = None if self.frame.pixels is None else self.frame.pixels[::2, ::2, 1]
        acted = any(r.status == "executed" and r.command.is_write and r.command.verb != "wait" for r in self.rep.results[self.round_start:])
        calm = px is None or self.claim_px is None or watching.same_picture(self.claim_px, px)
        if not calm and self.claims > 1 and px.shape == self.claim_px.shape:      # 只是钟走了一秒：看过两回新截图都说做完了，就信它
            calm = float(np.mean(np.abs(px.astype(np.int16) - self.claim_px) > 24)) < longjob.POP
        settled = self.claims > 0 and not acted and calm
        if settled:
            return False
        self.claims, self.claim_px = 1 if acted else self.claims + 1, None if acted else px
        return True

    def _going_round(self, cmd: ActionCommand) -> bool:
        """同一步已经做过两次还要再来：在兜圈子，拦下来让它照实说；再犯就替它收场。用户说了要点几下的不算。"""
        said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
        if cmd.verb in ("click", "double") and cmd.has_point and not cmd.keys and cmd.button == "left" and not re.search(r"再点|多点|连点|[次遍]", said) and not _ON_PURPOSE.search(said) and not _SOME.search(said) \
                and self.r.aimer.is_dead(self.frame, cmd.x, cmd.y):
            return self._blocked(cmd, "这里点过、没反应，不再点同一个地方", self.r.aimer.advice(self.frame, cmd.x, cmd.y, cmd.label or ""))
        if self._undoes(cmd, said) or not (self.lasting and longjob.tracks(said)) and self._to_and_fro(cmd, said):      # 一轮一轮猜位置，同一处会点好几回
            return True
        if self.lasting and cmd.verb in ("open", "go", "find"):      # 开过两回了还要开：东西不在那儿
            if sum(1 for r in self.rep.results if r.status == "executed" and r.command.to_dsl() == cmd.to_dsl()) >= 2:
                self.around += 1
                self._blocked(cmd, "这个开过两回了，要的不在那儿", "[这个已经开过两回了，没有再开。对照上面做成了哪些：要的结果已经有了就 done；没有就在眼前这个窗口里接着做]")
                self.circles = 0
                if self.around >= 3:
                    self.rep.done, self.finished = longjob.AROUND, True
                return True
        if not self.lasting and cmd.verb == "open" and cmd.to_dsl() not in self.opened_twice and not re.search(r"[次遍再又]|[几两二三四五六七八九\d]个|重新|刷新", said) \
                and next((r.command.to_dsl() for r in reversed(self.rep.results) if r.status == "executed" and r.command.verb not in ("wait", "look", "think")), "") == cmd.to_dsl():
            self.opened_twice.add(cmd.to_dsl())      # 只拦一次：它看过新画面还要开，就让它开
            return self._blocked(cmd, "刚打开过了", "[这个刚打开过，没有再开一遍，页面可能还在加载。看新截图：出来了就接着做或者 done；没出来就 wait 1]")
        if self.lasting:
            return self._again(cmd)      # 每一关都要点同一个“完成”“下一步”：不算重复；连着点同一处，问云端
        took = self.took
        if not _NO_TWICE.search(said):
            self.took = None      # 只提醒一次：它看过新截图还坚持，就让它点。点赞、收藏这类再点就取消了，坚持也不行
        if took is not None and took.verb == cmd.verb == "click" and cmd.has_point and took.has_point and max(abs(took.x - cmd.x), abs(took.y - cmd.y)) <= 12 \
                and not re.search(r"[次遍下页张集]|再|又|一直|连续|不停|更多|加|减|[+＋－\-]", re.sub(r"一下", "", said) + (cmd.label or "")) and not self._steps(cmd):
            return self._blocked(cmd, "这里刚点过，画面已经变了，再点一次多半会反过来；看新截图，做成了就 done", "")
        if not self.circled and cmd.verb == "click" and cmd.has_point and self._clicked_before(cmd, 1) and not re.search(r"[次遍下几]|[两二三四五六七八九\d]个|再|又|一直|连续|不停|都|全|每|加|减|乘|除|算|[+＋－\-×÷*/=]", re.sub(r"一下", "", said) + (cmd.label or "")):
            self.circled = True          # 点了甲、又点了乙，再回来点甲：先停一下看看是不是已经成了。只拦一次
            return self._blocked(cmd, "这里前面点过了，后面几步也都点成了。先看截图：要的东西出来了就 done；没出来再接着点", "")
        same = sum(1 for r in self.rep.results if r.status == "executed" and r.command.to_dsl() == cmd.to_dsl())
        if cmd.verb == "go" and same == 1:       # 切到 A、切到 B、又要切回 A，中间什么都没干：来回切也切不出新东西
            i = max(k for k, r in enumerate(self.rep.results) if r.status == "executed" and r.command.to_dsl() == cmd.to_dsl())
            since = [r.command.verb for r in self.rep.results[i + 1:] if r.status == "executed" and r.command.is_write]
            if since and set(since) == {"go"} and not re.search(r"来回|轮流", said):
                return self._blocked(cmd, "这几页都切过去看过了，不要来回切；要的东西不在这几页就去搜，或者问用户一句", "")
        if same < 2 or re.search(r"[次遍下]|一直|连续|不停", said) or re.search(r"[+＋－\-×÷*/=]|加|减|乘|除|算", said) or self._steps(cmd):
            return False
        return self._blocked(cmd, "这一步已经做过两次了，别再来回弄；看截图，已经成了就 done，没成就换个完全不同的办法", "")

    def _undoes(self, cmd: ActionCommand, said: str) -> bool:
        """「加入」点过、已经变成「移除」，又要点它：多半是忘了自己点过，再点就白选了。每个只拦一次，真选错了要取消，再点就让它点。"""
        if cmd.verb != "click" or not cmd.has_point or cmd.keys or cmd.button != "left" or _ON_PURPOSE.search(said) or re.search(r"取消|去掉|拿掉|移除|删|撤|不要|别要|暂停|关", said):
            return False
        near = lambda t: max(abs(t[0] - cmd.x), abs(t[1] - cmd.y)) <= 12      # noqa: E731
        t = next((t for t in self.turned if near(t)), None)
        if t is None or any(near(u) for u in self.undone):
            return False
        self.undone.append(t)
        self.round_failed = True
        self.held += 1
        self.notes.append(f"[先没点：这个按钮你点过了，上面的字已经从「{t[2][:10]}」变成「{t[3][:10]}」，再点就反过来了。看新截图哪些已经弄好，接着弄还差的；都好了就 done。真是选错了要取消，才再点它一次]")
        self._add(ActionResult(cmd, "skipped", "点过了，再点会取消", "L0"))
        return True

    def _steps(self, cmd: ActionCommand) -> bool:
        """“下一页”“+”：本来就要一下一下点过去。点了没动静的，前面已经拦下了。"""
        return cmd.verb == "click" and bool(_STEPS.fullmatch((cmd.label or "").strip() or self.r._word_at(self, cmd)))

    def _to_and_fro(self, cmd: ActionCommand, said: str) -> bool:
        """点上了、又取消、又要点上，或者绕一圈回到同一个画面又要点同一处：照这样永远点不完。先让它想好再点，再犯就停下来问他。

        只看画面，不猜话里的意思。一直点“下一步”、加到五件，每次画面都不一样，或者那个按钮一直是老样子，都不算。
        真实出过的错：“挑两件，加起来正好两百”，同一个「加入」来回点了七次，四十五秒、七万 token。"""
        if cmd.verb != "click" or not cmd.has_point or cmd.keys or cmd.button != "left" or self.frame.pixels is None or _ON_PURPOSE.search(said):
            return False
        x, y = int(cmd.x), int(cmd.y)
        before = [t for t in self.taps if max(abs(t[0].x - x), abs(t[0].y - y)) <= 12]
        first = not any(r.command.is_write and r.status == "executed" and r.command.verb != "wait" for r in self.rep.results[self.round_start:])
        px = self.frame.pixels
        if not first and before:      # 这一轮已经点过别的：那张截图旧了，看现在的
            now = self.r.watch.now() if self.r.watch is not None else None
            if now is None or now[1].shape != px.shape:
                return False
            px = now[1]
        l, t = max(0, x - 70), max(0, y - 34)
        piece = px[t:y + 34, l:x + 70, :3].copy()
        whole = px[::2, ::2, 1].copy() if first else None
        same = lambda old: old.shape != piece.shape or watching.same_place(old, piece, x - l, y - t, wide=False)      # noqa: E731
        looks = [same(b[1]) for b in before]
        flipped = len(before) >= 2 and not looks[-1] and any(looks[:-1])
        here = lambda c: c.verb == "click" and c.has_point and max(abs(c.x - x), abs(c.y - y)) <= 12      # noqa: E731
        again = whole is not None and not _SOME.search(said) and any(      # 中间还做过别的，画面却又回到了那时候
            b[2] is not None and any(r.status == "executed" and r.command.is_write and r.command.verb != "wait" and not here(r.command) for r in self.rep.results[b[3]:])
            and watching.same_picture(b[2], whole) for b in before)
        if not flipped and not again:
            self.taps = self.taps[-23:] + [(cmd, piece, whole, len(self.rep.results))]
            return False
        target = self._target(cmd)
        name = (cmd.label or (target.name if target is not None else "")).strip()[:12]
        self.rep.extra.setdefault("to_and_fro", []).append(name)
        self.round_failed = True
        self.held += 1
        if self.flips:
            names = "".join(f"「{n}」" for n in dict.fromkeys(self.flips + [name]) if n)[:40]
            self._add(ActionResult(cmd, "skipped", "来回点了好几次，停下来问他", "L0"))
            self.rep.done, self.finished = f"{names or '同一个地方'}我来回点了几次都不对，先停了。你告诉我点哪个？", True
            return True
        self.flips, self.taps = [name or ""], []      # 想好以后还得点它，才能做成：从头算起
        self.notes.append(f"[没有点{'「' + name + '」' if name else ''}：点上又取消、现在又要点，照这样试不出来。先写一行 think 把他的要求和眼前的数、名字对着算清楚，定下最后要哪几个；"
                          "再看截图里哪些已经是那样了，只点还差的，一个只点一次。定不下来就 done 问他一句]")
        self._add(ActionResult(cmd, "skipped", "点上又取消了，先想好再点", "L0"))
        return True

    def _sent_already(self, cmd: ActionCommand) -> str:
        """这句话已经打过、也按过发送了，屏幕上又看得见它：再打一遍对方就收到两条。看不见（打错了地方）才许重打。"""
        said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
        text = ocr_key(cmd.text or "") if cmd.verb == "type" else ""
        if not text or not _SENDS.search(said) or _TWICE.search(said):
            return ""
        did = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write]
        at = next((i for i, c in enumerate(did) if c.verb == "type" and ocr_key(c.text or "") == text), None)
        if at is None or not any((c.verb == "press" and "enter" in c.keys) or (c.verb == "click" and "发" in (c.label or "")) for c in did[at + 1:]):
            return ""
        try:
            self.r.invalidate_frame()
            page = self.r.read_page(self.r.observe()[0], fresh=True)      # 重新截一张：旧的那张上还没有刚发出去的气泡
        except Exception:
            page = None
        if page is not None and not any(text[:8] in ocr_key(s.text) for s in page.segs):
            return ""
        return f"「{(cmd.text or '')[:12]}」已经发过一次了，屏幕上就有，再打一遍会发两条。在聊天记录里就 done；还停在输入框里就只按 enter"

    def _clicked_before(self, cmd: ActionCommand, apart: int = 0) -> bool:
        """这一次吩咐里点过这个位置，而且中间至少隔了 apart 下别的点击。"""
        clicks = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write and r.command.verb != "wait"]
        return any(c.verb == "click" and c.has_point and max(abs(c.x - cmd.x), abs(c.y - cmd.y)) <= 12
                   and sum(o.verb == "click" for o in clicks[i + 1:]) >= apart for i, c in enumerate(clicks))

    def _blocked(self, cmd: ActionCommand, why: str, note: str) -> bool:
        """不做这一步，要它换办法；换了几次还是老样子，就照实说卡在哪。"""
        self.round_failed = True
        self.held += 1
        self.circles += 1
        self.notes.append(note or f"[{why}]")
        self._add(ActionResult(cmd, "skipped", why, "L0"))
        if self.circles >= 3:
            target = self._target(cmd)
            name = cmd.label or (target.name if target is not None else "")
            name = f"「{name[:12]}」" if name else "它"
            self.rep.done, self.finished = f"{name}点了没反应，换了几种办法也没成，得你来点一下。", True
        return True

    def _new_page(self, timeout: float = 1.5) -> bool:
        """点开搜索结果 / 链接以后，浏览器标题跟一开始比变了没有。不是浏览器就不管（算变了）。"""
        end = time.perf_counter() + timeout
        while True:
            fg = self.r._foreground_fast()
            if fg is None or not _is_browser(fg[1], fg[0]) or not self.first_title or fg[0] != self.first_title:
                self.r._opener = self.first_title
                return True
            if time.perf_counter() >= end:
                return False
            time.sleep(0.15)

    def _saved_file(self) -> Optional[bool]:
        """这次往保存框里打过完整路径时：硬盘上有没有这份刚写的文件。没打过路径返回 None。"""
        paths = [r.command.text.strip() for r in self.rep.results if r.status == "executed" and r.command.verb == "type" and _PATH.match(r.command.text or "")]
        if not paths:
            return None
        p = os.path.expanduser(paths[-1])
        end = time.perf_counter() + 1.5
        while True:
            for q in (p, p + ".txt", p + ".docx", p + ".md"):
                try:
                    if os.path.isfile(q) and time.time() - os.path.getmtime(q) < 300:
                        return True
                except OSError:
                    pass
            if time.perf_counter() >= end:
                return False
            time.sleep(0.15)

    def _would_ruin(self, cmd: ActionCommand) -> str:
        """这一步会不会写进、盖掉用户原有的文件：会就返回原因和该怎么做。"""
        fg = self.r._foreground_fast()
        if fg is None or not _EDITOR.search(fg[1]) or _DIALOG.match(fg[0].strip()):
            return ""
        title, mac = fg[0].strip(), self.frame.platform is Platform.MACOS
        mod = "cmd" if mac else "ctrl"
        said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
        if cmd.verb == "type" and _PATH.match(cmd.text or "") and "\n" not in (cmd.text or ""):
            return "保存 / 打开的窗口没有出来，光标还在正文里，路径会打进正文；从菜单 文件→另存为 打开它（快捷键可能被别的软件占了）"
        if list(cmd.keys) in (["ctrl", "shift", "s"],) and not mac:
            return ("ctrl+shift+s 常被截图软件占用，会弹出一层截图画面把键盘鼠标都挡住（出现了就按 esc 关掉）；"
                    + ("Word / Excel / PPT 另存为按 f12" if re.search(r"winword|excel|powerpnt|wps", fg[1], re.I) else "没存过的新页直接按 ctrl+s 就会弹出保存窗口，已有文件从菜单 文件→另存为"))
        doc = re.split(r"\s+-\s+", title.lstrip("*● "))[0][:40].strip()
        if list(cmd.keys) in (["ctrl", "s"], ["cmd", "s"]) and not _WANT_FILE.search(self.rep.text):
            return f"用户没说要保存，「{doc}」不要存；写好了就直接 done"
        if _BLANK.match(title) or ("notepad" in fg[1].lower() and not re.search(r"\.\w{1,6}$", doc)):   # 新版记事本拿第一行当没存过的那页的标题
            return ""
        mine = any(phonetic.related(x, doc) for x in [said] + [r.command.text or "" for r in self.rep.results if r.command.verb in ("open", "type")])
        done = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write]
        whole = bool(done) and done[-1].verb == "press" and list(done[-1].keys) in (["ctrl", "a"], ["cmd", "a"])
        wipes = cmd.verb == "type" or list(cmd.keys) in (["backspace"], ["delete"], ["ctrl", "x"], ["cmd", "x"])
        if whole and wipes and not _REPLACE.search(said):
            return f"「{doc}」是用户原有的文件，全选再输入会把里面的内容全冲掉；要写新的先按 {mod}+n 新开一页"
        if cmd.verb == "type" and not mine and not _THIS_DOC.search(said) and any(c.verb == "open" for c in done) \
                and not any(c.verb == "press" and list(c.keys) in (["ctrl", "n"], ["cmd", "n"]) for c in done):
            return f"现在开着的是用户原有的文件「{doc}」，不能写在这里面；先按 {mod}+n 新开一页再写"
        if list(cmd.keys) in (["ctrl", "s"], ["cmd", "s"]):
            if _SAVE_AS.search(said) and not mine:
                return f"{mod}+s 会盖掉用户原有的「{doc}」；要存成新文件就从菜单 文件→另存为"
        return ""

    def _not_ready(self, cmd: ActionCommand) -> str:
        """刚打开了新东西，现在能不能接着打字 / 点：不能时返回原因。旧截图上的位置、还没加载好的网页都信不过。"""
        target, before = self.just_opened
        if cmd.verb in ("click", "double", "drag", "focus") or cmd.has_point:
            return "刚打开新东西，旧截图上的位置不能用了"
        if re.match(r"(?i)https?://|[\w-]+(?:\.[\w-]+)+(?:/|$)", target) and not re.match(r"[A-Za-z]:", target):
            return "网页刚打开，还不知道光标在哪"
        name = re.split(r"[\\/]", target.rstrip("\\/"))[-1]
        end = time.perf_counter() + OPEN_SETTLE_S
        while True:
            fg = self.r._foreground_fast()
            if fg is None or before is None or fg != before or phonetic.related(name, fg[0]) \
                    or name.lower().split(".")[0] in f"{fg[0]} {fg[1]}".lower():
                self.just_opened = None
                return ""
            if time.perf_counter() >= end or self.r.cancel.is_set():
                return f"「{target[:20]}」还没到最前面，现在打字会打到别的窗口里"
            time.sleep(0.1)

    def _find(self, cmd: ActionCommand) -> None:
        """find "名字" [盘]：只读地在硬盘里找，结果写进下一轮的历史。"""
        try:
            got = self.r.finder(cmd.text or "", cmd.label) if self.r.finder is not None else None
        except Exception as e:  # noqa: BLE001
            self.r.log(f"找文件失败：{type(e).__name__}: {e}")
            got = None
        where = f"{cmd.label} 盘" if cmd.label else "硬盘"
        if got is None:
            note = "[find 现在用不了，换别的办法]"
        elif got:
            note = f"[在{where}里找“{cmd.text}”，最像的在前：" + "；".join(f"{'文件夹' if d else '文件'} {str(p).replace(chr(92), '/')}" for p, d in got[:6]) \
                + "。要打开就 open \"完整路径\"；分不清是哪个就问用户]"
        else:
            note = f"[{where}里没有叫“{cmd.text}”的文件夹或文件。别再乱找，问用户一句：在哪个盘、或者里面有什么]"
        self.notes.append(note)
        self._add(ActionResult(cmd, "executed" if got else "skipped", note[:200], "L0"))

    def _scene_action(self, cmd: ActionCommand) -> ActionResult:
        """go / minimize / maximize / close：作用于清单里的窗口或标签页，执行后核对。"""
        item = self.scene.get(cmd.text) if self.scene is not None else None
        if item is None:
            return ActionResult(cmd, "error", f"清单里没有 {cmd.text}")
        t = time.perf_counter()
        try:
            if cmd.text.startswith("T") and cmd.verb == "close":
                ok = self._close_tab(item)
            elif cmd.text.startswith("T"):
                ok = self.r.backend.switch_tab(item)
            else:
                ok = self.r.backend.window_op(item, cmd.verb)
        except Exception as e:
            return ActionResult(cmd, "error", f"{type(e).__name__}: {e}")
        ms = (time.perf_counter() - t) * 1000
        if not ok:
            return ActionResult(cmd, "error", f"「{item.name[:30]}」没有{'切过去' if cmd.verb == 'go' else '关掉' if cmd.verb == 'close' else '变化'}", elapsed_ms=ms)
        return ActionResult(cmd, "executed", "已核对", elapsed_ms=ms)

    def _close_tab(self, tab) -> bool:
        """关掉清单里的一页，再回到用户原来看的那页。"""
        b = self.r.backend
        stay = next((t for t in self.scene.tabs if t.hwnd == tab.hwnd and t.selected and t is not tab), None)
        if not self.r._close_checked(tab, sum(t.hwnd == tab.hwnd for t in self.scene.tabs)):
            return False
        self.scene.drop_tab(tab)
        if stay is not None:
            b.select_tab(stay)
        return True

    def _clicks_blindly(self, cmd: ActionCommand) -> bool:
        """一轮里连着点一长串、中间不看结果：先停下看一眼。按住 ctrl / shift 多选的不算。"""
        run = 0
        for r in reversed(self.rep.results[self.round_start:]):
            if r.command.verb not in ("click", "double") or r.status != "executed" or r.command.keys:
                break
            run += 1
        if run < _MAX_CLICK_RUN or cmd.keys:
            return False
        self.round_failed = True
        self.held += 1
        why = f"已经连着点了{run}下，先看新截图有没有效果，别一口气点下去"
        self.notes.append(f"[{why}]")
        self._add(ActionResult(cmd, "skipped", why, "L0"))
        return True

    def _target(self, cmd: ActionCommand) -> Optional[UIElement]:
        if cmd.element_id is not None:
            return self.elements.get(cmd.element_id)
        if cmd.has_point:
            return self.elements.hit(cmd.x, cmd.y)
        if cmd.verb == "type":
            return self.focused
        return None

    def _own_tab(self, cmd: ActionCommand) -> None:
        """要去新网址时另开一页：在浏览器里直接按 ctrl+l 输网址，会把用户正看着的那页冲掉。"""
        if cmd.source != "model" or cmd.verb != "press" or list(cmd.keys or ()) not in (["ctrl", "l"], ["cmd", "l"]):
            return
        said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
        if re.search(r"这一?[页个]|当前|本页|地址栏|网址", said) or re.search(r"新标签页|new tab", self.frame.window_title or "", re.I):
            return
        if any(r.command.verb == "press" and list(r.command.keys or ()) in (["ctrl", "t"], ["cmd", "t"]) for r in self.rep.results):
            return  # 已经开过新的一页
        fg = self.r._foreground_fast()
        if fg is None or not _is_browser(fg[1], fg[0]):
            return
        cmd.keys = type(cmd.keys)([cmd.keys[0], "t"])
        cmd.raw = "press " + "+".join(cmd.keys)

    def _closes_something_else(self, cmd: ActionCommand, target: Optional[UIElement], name: str, said: str) -> bool:
        """用户没说要关，却要点窗口 / 标签页上的叉（标题栏那一条，或别的窗口里的）。网页中间挡路的弹窗不算。"""
        if cmd.verb == "go" or not _CLOSE_MARK.fullmatch(str(name or "").strip()) or _WANT_CLOSE.search(said):
            return False
        if target is not None and target.popup:
            return False
        if bool(target is not None and target.where) or (cmd.has_point and cmd.y < 0.08 * self.frame.height):
            return True
        if not cmd.has_point:
            return False
        near = 0.02 * self.frame.height       # 窗口不一定贴着屏幕顶：跟标签页、最小化按钮在同一行的叉也是
        return any(abs(e.center[1] - cmd.y) <= near and (
                       (e.role == "tab" and abs(e.center[0] - cmd.x) <= 0.16 * self.frame.width)
                       or (_WINDOW_BUTTON.match(e.name or "") and abs(e.center[0] - cmd.x) <= 0.08 * self.frame.width))
                   for e in self.elements)

    def _wants_shut(self, what: str = "window") -> bool:
        """他说没说要关。只看他这次说的话；“那个也是”这种接着上一句说的，连上一句一起看。"""
        said = self._his_words()
        if what == "files":
            return heavy.wants("delete", said) or re.search(r"改名|重命名|名字?|改成|改为", said) is not None or bool(_GOES_ON.search(said)) and not self.r.told and heavy.wants("delete", self.rep.text)
        yes = lambda s: bool(_WANT_CLOSE.search(_NOT_CLOSE.sub("", s)) or heavy.wants("close", s))      # noqa: E731
        return yes(said) or _SAID_KEYS.search(said) is not None or bool(_GOES_ON.search(said)) and not self.r.told and yes(self.rep.text)

    def _own_doing(self, what: str, ref: str = "") -> bool:
        """要关的是不是这次我自己打开的（窗口、标签页、弹出来的对话框）。看不准就当不是。"""
        did = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write]
        if not did or what not in ("window", "app"):
            return False
        now, had = self.r._scene(), self.had or Scene()
        if now is None or not now.windows:      # 这台电脑列不出窗口：只认刚打开过东西、最前面又真换了的
            title = (self.r._foreground_fast() or ("", ""))[0]
            return what == "window" and bool(title) and title != self.first_title and any(
                c.verb == "open" or c.verb == "press" and list(c.keys or ())[-1:] in (["n"], ["t"], ["o"]) for c in did)
        it = (self.scene or now).get(ref) if ref else next((w for w in now.windows if w.foreground), None)
        if it is None:
            return False
        if hasattr(it, "process"):
            if what == "app":
                return any(c.verb == "open" for c in did) and it.process not in {w.process for w in had.windows}
            if it.hwnd not in {w.hwnd for w in had.windows}:
                return True
            if ref:
                return False
            it = next((t for t in now.tabs if t.hwnd == it.hwnd and t.selected), None)
        olds = [t for t in had.tabs if it is not None and t.hwnd == it.hwnd]
        return it is not None and it.name not in {t.name for t in olds} and sum(t.hwnd == it.hwnd for t in now.tabs) > len(olds)

    def _shuts_unasked(self, cmd: ActionCommand) -> str:
        """这一步会关掉、删掉东西，他又没说要：返回原因。按快捷键跟 close 一样算。"""
        mac = self.frame.platform is Platform.MACOS
        fg = self.r._foreground_fast() or (self.frame.window_title or "", self.frame.process_name or "")
        what = "window" if cmd.verb == "close" else heavy.shuts(cmd.keys, mac, _is_file_manager(fg[1], fg[0])) if cmd.verb == "press" else ""
        if not what or self._wants_shut(what):
            return ""
        whole = cmd.verb == "press" and len(cmd.keys) > 2      # 连窗口带里面的标签页一起关：只有整个窗口都是我开的才行
        if what != "files" and not whole and self._own_doing(what, str(cmd.text or "") if cmd.verb == "close" else ""):
            return ""
        return "用户没说要删文件" if what == "files" else "用户没说要关东西"

    def _one_was_enough(self, cmd: ActionCommand, target: Optional[UIElement]) -> bool:
        """他说关一个，已经关掉一个了，又要关：先问。说了“都、全部、几个”、点了几个名字的照旧；这次自己打开的不算在内。"""
        if cmd.verb == "press":
            if heavy.shuts(cmd.keys, self.frame.platform is Platform.MACOS) not in ("window", "app"):
                return False
        elif cmd.verb != "close":
            name = (target.name if cmd.element_id is not None and target is not None else cmd.label) or ""
            if cmd.verb not in ("click", "double") or not self._closes_something_else(cmd, target, name, ""):
                return False
        if self._own_doing("window", str(cmd.text or "") if cmd.verb == "close" else ""):
            return False
        item = self.scene.get(cmd.text) if cmd.verb == "close" and self.scene is not None else None
        title, proc = (item.name, getattr(item, "process", "")) if item is not None else self.r._foreground_fast() or ("", "")
        did = [x for x in self.shut if any(r.command is x[0] and r.status == "executed" for r in self.rep.results)]
        if did and did[-1][1] < self.round_start and did[-1][2] is not None and did[-1][2] == self._listed(self.r._scene()):
            did.pop()      # 上一下其实没关掉：换个办法关的还是同一个
        said = self._his_words()
        if not window_words.shuts(said) and _GOES_ON.search(said) and not self.r.told:
            said = self.rep.text      # “继续”“那个也是”：接着上一句说的
        same_app = did and proc and proc == did[0][3] and re.search(r"退出|退掉|软件|程序|应用", said)      # 退出一个软件：它开着几个窗口都是它
        if len(did) < window_words.how_many(said) or same_app:
            self.shut = did + [(cmd, len(self.rep.results), self._listed(self.scene), proc)]
            return False
        shown = re.split(r"\s+[-–—|·]\s+", title.strip())[0][:14] or "当前窗口"
        self.rep.done, self.finished = f"关掉一个了，「{shown}」也要关掉吗？", True
        self._add(ActionResult(cmd, "skipped", "他只说关一个，再关先问", "L0"))
        return True

    def _sends_unasked(self, cmd: ActionCommand, target: Optional[UIElement]) -> bool:
        """在聊天窗口里打了字、马上要按回车发出去，他却没说要发、要回、要问谁：先问。发出去就收不回来了。"""
        if cmd.verb == "press":
            goes = list(cmd.keys)[-1:] == ["enter"] and "shift" not in cmd.keys or list(cmd.keys) == ["alt", "s"]
        elif cmd.verb in ("click", "double"):
            goes = any(re.fullmatch(r"发送(?:消息)?|send(?: message)?", str(n or "").strip(), re.I) for n in (cmd.label, target.name if target is not None else ""))
        else:
            goes = cmd.verb == "type" and re.search(r"[\r\n]\s*$", cmd.text or "") is not None
        text = (cmd.text if cmd.verb == "type" else self.typed) or ""
        if not goes or not text.strip():
            return False
        title, proc = self.r._foreground_fast() or (self.frame.window_title or "", self.frame.process_name or "")
        kind = chat.is_chat(proc, title)
        if not kind or _PATH.match(text) or re.match(r"https?://|[\w-]+(?:\.[\w-]+)+(?:/\S*)?$", text.strip()):
            return False
        did = [r.command for r in self.rep.results if r.status == "executed" and r.command.is_write]
        if cmd.verb != "type":
            did = did[:max((i for i, c in enumerate(did) if c.verb == "type"), default=0)]
        if did and (re.search(r"搜|查找|地址栏|网址|search|find", did[-1].label or "", re.I) or did[-1].verb == "press" and list(did[-1].keys)[-1:] in (["f"], ["k"], ["l"], ["t"])):
            return False      # 字打在搜索框、地址栏里
        said = self._his_words()
        if said == "照你问的做" or self.added or _GOES_ON.search(said) and not self.r.told:
            said = "；".join([self.rep.text, *self.added])      # 刚问过他、接着上一句说的，连前面的话一起看
        if chat.told_to_send(said, text, kind == "ai"):
            return False
        self.rep.done, self.finished = f"要把「{re.sub(chr(10), ' ', text.strip())[:30]}」发出去吗？", True
        self._add(ActionResult(cmd, "skipped", "他没说要发，先问", "L0"))
        return True

    @staticmethod
    def _listed(sc: Optional[Scene]) -> Optional[tuple]:
        """开着哪些窗口、标签页；列不出来就是 None。"""
        return None if sc is None or not sc.windows else ([(w.hwnd, w.title) for w in sc.windows], [(t.hwnd, t.name) for t in sc.tabs])

    def _overlay_close(self, cmd: ActionCommand, target: Optional[UIElement]) -> bool:
        """点的是网页里挡路那层的小叉。只认小方块：写着“关闭”两个字的长按钮可能是关订单、关账号，照样要问。"""
        if cmd.verb != "click" or target is None or target.popup or target.where or not _OVERLAY_CLOSE.fullmatch(target.name.strip()):
            return False
        w, h = target.bounds[2], target.bounds[3]
        return (0 < w <= 0.05 * self.frame.height and 0 < h <= 0.05 * self.frame.height and max(w, h) <= 1.6 * min(w, h)
                and _is_browser(self.frame.process_name, self.frame.window_title or "")
                and not self._closes_something_else(cmd, target, target.name, ""))

    def _add(self, res: ActionResult) -> None:
        if res.command.is_write and res.status in ("blocked", "denied", "error"):
            self.round_failed = True
        if "first_action_ms" not in self.rep.timing:
            self.rep.timing["first_action_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        if self.told is not None and res.command.source == "model":
            res.command.told = self.told(res.command)
        (self.by_itself if res.command.source == "rule" else self.rep.results).append(res)
        if res.status == "executed" and res.command.source != "chat":       # 发消息那一套自己报
            self.r.step(steps.words(res.command))
        self.r.log(f"[{res.status}] {res.command.to_dsl()} {res.level} {res.detail}")

    def _glides(self, cmd: ActionCommand) -> bool:
        """点之前光标会不会滑过去（路上顺便看着）。"""
        cur = self.r.cursor
        return cur is not None and cur.enabled and self.mode.executes and not (self.r.apart and self.r.backend.covered(int(cmd.x), int(cmd.y)))

    def _cursor_before(self, cmd: ActionCommand) -> bool:
        """光标滑过去。返回能不能接着做：路上发现要点的东西没了，就别点。"""
        cur = self.r.cursor
        if cur is None or not cur.enabled:
            return True
        if self.mode is ExecutionMode.DRY_RUN and not cur.config.preview_dry_run:
            return True
        if not cmd.has_point or self.r.apart and self.r.backend.covered(int(cmd.x), int(cmd.y)):
            return True
        start = cur.position
        if start is None:
            try:
                start = self.r.backend.cursor_position()
            except Exception:
                start = None
        if self.mark is not None and self.r.watch is not None and self.mode.executes and not cmd.path:
            return self._glide(cmd, start)
        if cmd.verb == "drag" and cmd.x2 is not None and cmd.y2 is not None:
            cur.move_to(cmd.x, cmd.y, start=start)
        elif cmd.verb in ("click", "double", "focus", "move", "scroll", "type"):
            cur.move_to(cmd.x, cmd.y, start=start)
        return True

    def _cursor_visible(self) -> bool:
        cur = self.r.cursor
        if cur is None or not cur.enabled:
            return False
        return not (self.mode is ExecutionMode.DRY_RUN and not cur.config.preview_dry_run)

    def cursor_hint(self, x: int, y: int, pulse: bool = False) -> None:
        """纯键盘步骤（如文件弹窗里填路径）的视觉提示：虚拟光标按自然人手节奏滑到相关控件，可选柔和涟漪。
        只动虚拟浮层，绝不移动用户真实鼠标。"""
        if not self._cursor_visible():
            return
        cur = self.r.cursor
        start = cur.position
        if start is None:
            try:
                start = self.r.backend.cursor_position()
            except Exception:
                start = None
        cur.move_to(int(x), int(y), start=start)
        if pulse:
            cur.pulse(int(x), int(y), button="left", count=1)

    def _cursor_after(self, cmd: ActionCommand) -> None:
        cur = self.r.cursor
        if cur is None or not cur.enabled:
            return
        if self.mode is ExecutionMode.DRY_RUN and not cur.config.preview_dry_run:
            return
        if not cmd.has_point or self.r.apart and self.r.backend.covered(int(cmd.x), int(cmd.y)):
            return
        if cmd.verb in ("click", "double", "focus", "type"):
            cur.pulse(cmd.x, cmd.y, button=cmd.button, count=2 if cmd.verb == "double" else 1)
        elif cmd.verb == "drag" and cmd.x2 is not None and cmd.y2 is not None:
            cur.pulse(cmd.x, cmd.y, button="left", count=1)
            cur.move_to(cmd.x2, cmd.y2, start=(cmd.x, cmd.y))

    def by_rule(self, card: popups.Card, now: tuple, off: Callable[[], bool] = lambda: False) -> bool:
        """程序自己认出来的弹窗，点它那个按钮。模型看的那张画面、这一轮记的东西都不动。返回点下去了没有。off：等到手空出来时，这件事是不是已经不用办了。"""
        x, y = card.at
        with self.hands:
            if off():
                return False
            keep = {k: getattr(self, k) for k in ("frame", "elements", "mark", "drop", "marked", "here", "saw", "under", "round_failed", "held", "moved_on", "notes", "mismatch", "round_explored", "focused", "out")}
            n = len(self.by_itself)
            self.frame, self.saw, self.here, self.drop, self.out, self.notes, self.mismatch = replace(self.frame, pixels=now[1], png=None), None, None, None, None, [], ""
            self.elements = ElementTable([UIElement(1, "button", card.button, (x - 20, y - 10, 40, 20))])
            self.mark, self.marked = hand.Mark(now[1], x, y), now
            try:
                self.handle(ActionCommand(verb="click", x=x, y=y, label=card.button, source="rule", told=f'click "{card.button}"（{card.words[:24]}）'))
            finally:
                for k, v in keep.items():
                    setattr(self, k, v)
            return any(r.status == "executed" for r in self.by_itself[n:])

    def handle(self, cmd: ActionCommand) -> None:
        with self.hands:
            if cmd.source == "model" and cmd.verb == "click" and cmd.has_point:
                self.meant = (int(cmd.x), int(cmd.y))
            try:
                self._handle(cmd)
            finally:
                self._look_away()

    def _handle(self, cmd: ActionCommand) -> None:
        if self.finished:
            return
        if self.saw is not None:      # 上一条是翻完页重新找的位置；这一条又是照模型看的那张写的
            self.frame, self.saw = self.saw, None
        if self.r.cancel.is_set() or self.r.backend.emergency_stop():
            self.rep.stopped = True
            self._add(ActionResult(cmd, "skipped", "急停已触发"))
            raise _Stop()
        if self.r.errand is not None and (cmd.is_write and cmd.verb != "wait" or cmd.verb == "done"):      # 来了新指令，手上跟着的马上停；说做完了，就等它做到时候
            self.r._errand_done(self, wait=cmd.verb == "done")
        if self.mode.executes and cmd.is_write and cmd.verb not in _FREE and (why := self.r._keys_off()):
            self.r._shut = self.rep.extra["shut_out"] = why
            self._add(ActionResult(cmd, "error", why, "L0"))
            raise _ShutOut()
        if self.r.unsure and self.mode.executes and cmd.is_write and not _gentle(cmd):
            self._add(ActionResult(cmd, "skipped", "没把握是不是对我说的，先问一句", "L0"))
            self.r._held = cmd
            raise _Stop()
        if cmd.verb == "say":
            self.rep.spoken.append(cmd.text or "")
            if self.r.voice is not None and cmd.text:
                # 边说边做：不等念完就继续执行后面的界面动作（语音总线不支持 wait 时退回阻塞）
                try:
                    self.r.voice.say(cmd.text, wait=False)
                except TypeError:
                    self.r.voice.say(cmd.text)
            self._add(ActionResult(cmd, "spoken", cmd.text or "", "L0"))
            return
        if cmd.verb == "think" and self.lasting and cmd.source == "model":
            self.mull(pondering.ASKED, (cmd.text or "")[:200], wait=True)
        if cmd.verb == "think":  # 模型写给自己看的一句判断，不念出来，留在轨迹里
            self._add(ActionResult(cmd, "skipped", "", "L0"))
            return
        if cmd.verb == "talk":
            if self.mode.executes and not self.all_talk and _ABOUT_TO.search(cmd.text or ""):
                self.all_talk = self.round_failed = True      # 光说“我打算先点文件菜单”，手没动：话是对的，去做就行
                self._add(ActionResult(cmd, "skipped", "说了要做，还没做", "L0"))
                self.recheck = "[你刚才只说了打算怎么做，没有动手。这是要你操作的事：直接写动作，别再说打算]"
                return
            if self.page is not None and self._needs_eyes(cmd):
                self.look = self.round_failed = True
                self._add(ActionResult(cmd, "skipped", "光看文字定不了，换成截图", "L0"))
                return
            if self.r.can_talk:
                self.rep.extra["talk"] = True
                self.rep.done = ""
                self.finished = True
            self._add(ActionResult(cmd, "done" if self.r.can_talk else "skipped", "", "L0"))
            return
        if self.page is not None and self._needs_eyes(cmd):
            self.look = self.round_failed = True
            self._add(ActionResult(cmd, "skipped", "光看文字定不了，换成截图", "L0"))
            return
        if cmd.verb == "watch" and (cmd.text or "").startswith("listen"):
            was, on = self.r.ears.on, self.lasting and cmd.text.endswith("on")
            if on:
                self.r.ears.start(stay=True)
            else:
                self.r.ears.stop()
            self._add(ActionResult(cmd, "executed" if was != on else "skipped", "" if was != on else "本来就是这样，不用再写", "L0"))
            return
        if cmd.verb == "watch" and (cmd.text or "").startswith("follow"):
            self._follow(cmd)
            return
        if cmd.verb == "watch":
            was = self.pace
            if self.lasting:
                self.r._set_pace(self, cmd.text or "off")
            self._add(ActionResult(cmd, "skipped" if self.lasting and was == self.pace else "executed", "本来就是这样，不用再写" if self.lasting and was == self.pace else "", "L0"))
            return
        if cmd.verb == "look":
            self._add(ActionResult(cmd, "skipped", "", "L0"))
            return
        if cmd.verb == "done":
            if self.mode.executes and self.round_failed:
                self._add(ActionResult(cmd, "skipped", "本轮存在未成功操作，忽略提前 done", "L0"))
                return
            last = next((r.command.verb for r in reversed(self.rep.results) if r.status == "executed" and r.command.is_write), "")
            if not self.lasting and cmd.source == "model" and self.mode.executes and not self.not_over and not self.r.max_rounds == 1 and longjob.unfinished(cmd.text or ""):
                self.not_over, self.recheck = True, longjob.NOT_YET
                self._add(ActionResult(cmd, "skipped", "它说还没完，接着做", "L0"))
                return
            if self.lasting and cmd.source == "model" and longjob.MISSED.search(cmd.text or ""):
                self.mull(pondering.WRONG, f"它说「{(cmd.text or '')[:80]}」")
            if self.lasting and cmd.source == "model" and (self._too_soon(cmd) or self._not_really(cmd)):
                self.recheck = longjob.NOT_YET
                self.notes.append(longjob.placed([(r.command.label, r.command.text) for r in self.rep.results if r.status == "executed" and r.command.verb == "drag"]))
                self._add(ActionResult(cmd, "skipped", "长活，先对一遍是不是真的做完了", "L0"))
                return
            if self.code_due:
                self._add(ActionResult(cmd, "skipped", "刚写进去，先对着题目自查一遍", "L0"))
                return
            if self.code_ok and last == "code" and not _STILL_WRONG.search(re.sub(r"没.{0,4}(?:问题|错)", "", cmd.text or "")):
                cmd.text = self._code_said(self.code_checks > 0)      # 说做过的，不说“一定对”
                self.rep.done, self.finished = cmd.text, True
                self._add(ActionResult(cmd, "done", cmd.text, "L0"))
                return
            if self.code_bad and self.can_look and self.code_lies < 2 and self._says_written(cmd.text):
                self.code_lies += 1
                self.recheck = "[代码没有写进去，你说写好了，没有采信。照上面说的原因改过来，再用 code 写；写不成就照实说没写进去]"
                self._add(ActionResult(cmd, "skipped", "代码没核对过，不能说写好了", "L0"))
                return
            if self.office_said and all(r.command.verb == "office" for r in self.rep.results if r.status == "executed" and r.command.is_write):
                cmd.text = "".join(self.office_said)      # 每一步都读回来核对过：说核对到的，不说它猜的
                self.rep.done, self.finished = cmd.text, True
                self._add(ActionResult(cmd, "done", cmd.text, "L0"))
                return
            if self.mode.executes and cmd.source == "model" and not (cmd.text or "").strip() and self.round_explored:
                # 这一轮只是点开了跟用户的话无关的东西（为找“打印机设置”先点“文件”），还没到目标：再看一眼，别悄悄收工。
                # 输入 / 回车 / 点到目标本身之后的空 done 照常结束，免得重复发送
                self._add(ActionResult(cmd, "skipped", "只是打开了菜单，还没到目标，忽略空 done", "L0"))
                return
            if self.mode.executes and cmd.source == "model":
                if self.doubted and self.r.retry and not self.wrote and cmd.text and not _NOT_CLAIM.search(cmd.text):
                    cmd.text = "我看着是开着的，你要的是哪一个？"
                else:
                    again = self.empty_claim
                    if cmd.text and not _NOT_CLAIM.search(cmd.text) and self._login_wall():
                        cmd.text = "这个要先登录才行，登录框弹出来了，你登一下我再接着弄。"
                        self.rep.done, self.finished = cmd.text, True
                        self._add(ActionResult(cmd, "done", cmd.text, "L0"))
                        return
                    if self.unsent and cmd.text and not _NOT_CLAIM.search(cmd.text) and not any(r.status == "executed" and r.command.is_write for r in self.rep.results[self.unsent[1]:]):
                        cmd.text = f"{self.unsent[0]}这一步没做，最前面忽然换成了别的窗口。"
                    self.recheck = self._done_check(cmd.text or "")
                    if not self.recheck and self.unsaved > 2:
                        cmd.text = "没存上，文件还没到硬盘里。"
                    if not self.recheck and self.unopened > 2:
                        cmd.text = "没点开，还停在原来那一页。"
                    if self.recheck and self.empty_claim and (again or not self.can_look):
                        self.recheck, cmd.text = "", "这个没弄成，你说具体点，我再找找？"   # 还是空口说做好了：替它说实话
                    if self.recheck:
                        self._add(ActionResult(cmd, "skipped", "没有凭据，先核对再说做好了", "L0"))
                        return
            self.rep.done = cmd.text or ""
            self.finished = True
            self._add(ActionResult(cmd, "done", cmd.text or "", "L0"))
            return

        if cmd.verb == "find":
            self._find(cmd)
            return
        if cmd.verb == "office":
            self._office(cmd)
            return
        if cmd.source == "model" and cmd.verb == "press" and getattr(self.r.backend, "name", "") == "macos":
            cmd.keys = _mac_keys(cmd.keys, self.frame)
        if cmd.source == "model" and cmd.verb == "type" and _PATH.match(cmd.text or "") and "\n" not in cmd.text:
            if cmd.text.lstrip()[1:2] == ":":
                cmd.text = cmd.text.replace("/", "\\")     # 保存 / 打开窗口不认 D:/x/y，会报“文件名无效”
        if self.mode.executes and cmd.source == "model" and self.round_failed and not self.mismatch and (cmd.is_write or cmd.verb == "wait"):
            # 前一步没成功：窗口没打开就接着打字、点击，会打到别的地方去
            self.held += cmd.is_write
            self._add(ActionResult(cmd, "skipped", "前一步没成功，这一步不做", "L0"))
            return
        if self.mode.executes and cmd.source == "model" and self.just_opened is not None and cmd.is_write and cmd.verb != "open" \
                and "win" not in cmd.keys:
            why = self._not_ready(cmd)
            if why:
                self.round_failed = True
                self.held += 1
                self.notes.append(f"[{why}；这一步和后面的都没做，看新截图再接着做]")
                self._add(ActionResult(cmd, "skipped", why, "L0"))
                return
        if self.mode.executes and cmd.source == "model" and self._on_dropdown(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb == "wait" and self._wait(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb == "type" and self._typed_code(cmd):
            cmd.verb, cmd.x, cmd.y, cmd.element_id, cmd.label, self.coding = "code", None, None, None, "代码", True
        if self.mode.executes and cmd.source == "model" and (why := self._not_this_code(cmd)):
            self.no_code(why) if cmd.verb == "code" else self.notes.append(f"[{why}]")
            self._add(ActionResult(cmd, "skipped", why, "L0"))
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("type", "press"):
            why = self._would_ruin(cmd)
            if not why and list(cmd.keys) == ["alt", "tab"] and self.scene is not None and self.scene.windows \
                    and not re.search(r"切|换|窗口", self.rep.text.rsplit("当前用户要求：", 1)[-1]):
                why = "alt+tab 不知道会切到哪去；要换窗口就用窗口清单里的 go W2"
            why = why or self._sent_already(cmd)
            if not why and cmd.verb == "type" and not cmd.text.lstrip().startswith(("http", "/", "~")) and _not_asked_to_type(self.rep.text, cmd.text or ""):
                why = "他只是要看，没让你打字，更没让你发出去。点开他说的那个就 done；眼前没有，就照实说没看到"
            if why:
                self.round_failed = True
                self.held += 1
                self.notes.append(f"[{why}；这一步和后面的都没做]")
                self._add(ActionResult(cmd, "skipped", why, "L0"))
                return
        if self.mode.executes and cmd.is_write and not self._give_way(cmd):
            return
        if self.mode.executes and cmd.source == "model" and self._leaves(cmd):
            return
        if self.mode.executes and cmd.source == "model" and self._after_scroll(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("click", "double") and cmd.has_point and cmd.element_id is None and not cmd.keys:
            at = self.r.aimer.aim(self.frame, self.elements, cmd.x, cmd.y, cmd.label or "")
            if at != (cmd.x, cmd.y):
                self.rep.extra.setdefault("aimed", []).append([cmd.x, cmd.y, *at])
                cmd.x, cmd.y = at
            if not self.r.aimer.sure and not cmd.moving:
                self._second_look(cmd)
        if self.mode.executes and cmd.source == "model" and cmd.verb == "drag" and cmd.has_point and cmd.x2 is not None and not cmd.path:      # 按着的是别的东西：挪到它说的那个上再拖
            was = (cmd.x, cmd.y, cmd.x2, cmd.y2)
            cmd.x, cmd.y = self.r.aimer.named(self.frame, cmd.x, cmd.y, cmd.label or "")
            cmd.x2, cmd.y2 = self.r.aimer.named(self.frame, cmd.x2, cmd.y2, cmd.text or "", drop=True)
            if was != (cmd.x, cmd.y, cmd.x2, cmd.y2):
                self.rep.extra.setdefault("aimed", []).append([*was, cmd.x, cmd.y, cmd.x2, cmd.y2])
        if self.mode.executes and cmd.source == "model" and cmd.verb == "drag" and self._wrong_home(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb == "drag" and self._same_stroke(cmd):
            return
        self.under = self.whole = ""
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("click", "double") and cmd.has_point and self._would_buy(cmd):
            return
        if self.mode.executes and cmd.source == "model" and self._moved_on(cmd):      # 上面认字也要花零点几秒，所以放在最后核对
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("click", "double") and self._starts_over(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("click", "double", "go", "open") and self._going_round(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("click", "double") and self._clicks_blindly(cmd):
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("close", "press") and (why := self._shuts_unasked(cmd)):
            self.round_failed = True
            self.notes.append(f"[{why}，没有做。换成按快捷键、点叉也一样不行；拿不准他要什么就直接 done 问他]")
            self._add(ActionResult(cmd, "skipped", why, "L0"))
            return
        if self.mode.executes and cmd.source == "model" and self._one_was_enough(cmd, self._target(cmd)):
            return
        if self.mode.executes and cmd.source == "model" and (self._told_not_to_send(cmd, self._target(cmd)) or self._sends_unasked(cmd, self._target(cmd))):      # 他说了别发的，不用再问
            return
        if self.must_click and self.mode.executes and cmd.source == "model" and cmd.verb in ("open", "go"):
            name, self.must_click, self.round_failed = self.must_click, "", True
            self.notes.append(f"[没有{'打开' if cmd.verb == 'open' else '切换'}：他要的是点屏幕上写着「{name}」的地方，用 click]")
            self._add(ActionResult(cmd, "skipped", "他要的是点它，不是打开、切换", "L0"))
            return
        before = self.r._foreground_fast() if cmd.verb == "open" and self.mode.executes else None
        self._own_tab(cmd)
        self._on_the_spot(cmd)
        target = self._target(cmd)
        explored = False
        if self.mismatch:
            self._add(ActionResult(cmd, "skipped", "目标名字待核对，本轮后续操作不执行", "L0"))
            return
        if self.mode.executes and cmd.source == "model" and cmd.verb in ("click", "double", "go"):
            name = target.name if (cmd.element_id is not None and target is not None) else cmd.label
            said = self.rep.text.rsplit("当前用户要求：", 1)[-1]
            said = phonetic.respell(said, name or "")
            explored = bool(name) and not phonetic.related(said, name)
            if self._closes_something_else(cmd, target, name, self.r.told or said):
                self.round_failed = True
                self.notes.append(f"[没有点「{name[:20]}」：用户没说要关东西。找不到目标就直接问他]")
                self._add(ActionResult(cmd, "skipped", f"用户没说要关东西，不点「{name[:20]}」；找不到目标就直接问他", "L0"))
                return
            here = cmd.verb == "go" and getattr(self.scene.get(cmd.text) if self.scene is not None else None, "foreground", False)
            exact = self.r.exact
            if exact and name and not here and cmd.verb == "go" and str(cmd.text or "").upper().startswith("T") and plain(exact) not in plain(name):
                # 他刚打字写明了名字，这一页不叫这个：不拿别的标签页顶替，更不能说“切过去了”
                self.rep.done, self.finished = f"没看到开着「{exact[:14]}」，要我去网上搜吗？", True
                self._add(ActionResult(cmd, "skipped", "不是他写明的那个名字", "L0"))
                return
            if name and not here and not (self.lasting and longjob.tracks(said)) and not (spot.wants_cart(said) and "购物车" in name) and not (self.lasting and name in self.challenged) and phonetic.near_miss(said, name):     # 已经在最前面的窗口，切过去不会错；长活里要点的多半不在他那句话里，核对过一回还要点就让它点
                if name in self.challenged:  # 找过一轮还是只有它：不替用户做主，问一句（用户答“对”时不会再拦）
                    self.rep.done = f"没看到，要点「{name[:14]}」吗？"
                    self.finished = True
                    self._add(ActionResult(cmd, "skipped", "名字对不上，改为询问用户", "L0"))
                    return
                self.challenged.add(name)
                self.mismatch = name[:40]
                self.round_failed = True  # 同一轮后面的 done 不算数
                self._add(ActionResult(cmd, "skipped", f"「{name[:30]}」跟用户说的名字对不上，先核对", "L0"))
                return
        if self.mode is ExecutionMode.DRY_RUN:
            d = self.safety.check(cmd, target, self.elements)
            if d.verdict == "deny":
                self._add(ActionResult(cmd, "denied", d.reason, d.level))
                return
            self._cursor_before(cmd)
            res = self.r.backend.execute(cmd, self.mode)
            self._cursor_after(cmd)
            if d.verdict == "confirm":
                res.detail += f"（实际执行时需确认：{d.reason}）"
            res.level = d.level
        else:
            harmless = self._overlay_close(cmd, target) and self.safety.check(cmd, target, self.elements).level == "L4"
            d = SafetyDecision("allow", "L4", "网页里挡路的弹层", allowed=True) if harmless else \
                self.safety.evaluate(cmd, target, self.elements, interactive=True)
            if not d.allowed:
                self._add(ActionResult(cmd, "denied" if d.verdict == "deny" else "blocked", d.reason, d.level))
                return
            if self.mode is ExecutionMode.DRIVE and cmd.is_write and cmd.verb != "open" and self.r.input_guard_ms > 0 and not (self.r.apart and not self.r.backend.busy_here()):
                idle_fn = getattr(self.r.backend, "user_idle_ms", None)
                idle = idle_fn() if callable(idle_fn) else None
                if idle is not None and idle < self.r.input_guard_ms:
                    self.rep.extra["user_active"] = {"idle_ms": int(idle), "guard_ms": int(self.r.input_guard_ms)}
                    self._add(ActionResult(
                        cmd, "blocked",
                        f"用户正在使用键鼠（活跃于 {int(idle)}ms 前），按免打扰策略禁止抢占物理鼠标/键盘；"
                        "请改用独立后台浏览器 desktop_web 或 background 模式",
                        d.level,
                    ))
                    return
            if self._told_not_to_send(cmd, target):
                return
            if self.r.hold_s is not None and not self._cleared(cmd, target, d.level):
                return
            if not cmd.moving and (not self._last_look(cmd) or not self._cursor_before(cmd)):
                return
            if self.mark is not None and target is not None and (self.mark.dx or self.mark.dy):
                l, t, w, h = target.bounds
                target = replace(target, bounds=(l + self.mark.dx, t + self.mark.dy, w, h))
            if cmd.is_write:
                self.r.aimer.forget()
            box_like = target is not None and target.is_input or (cmd.label or "").rstrip().endswith("框")
            if cmd.source == "model" and cmd.verb in ("click", "double") and cmd.has_point and not box_like and not cmd.moving:     # 点输入框只多一条光标，看不出变化
                self.r.aimer.clicked(self.here or self.frame, cmd.x, cmd.y, cmd.label or (target.name if target is not None else ""))
            self.r.about_to(cmd, self.mode)
            if cmd.moving:
                res = self._chase(cmd)
            elif cmd.verb == "pick":
                res = self._pick(cmd, target)
            elif cmd.verb == "code":
                res = self._code(cmd)
            else:
                res = self._scene_action(cmd) if cmd.verb in SCENE_VERBS | PLACE_VERBS else self._seek(cmd) or self.r.backend.execute(cmd, self.mode)
            if cmd.verb in _FREE and cmd.is_write:      # 摆窗口没成，多半也是因为没给权限
                self.r._shut = self.r._keys_off() if res.status == "error" and cmd.verb != "open" else ""
            if cmd.verb == "click" and cmd.source == "model" and res.status == "executed" and target is not None \
                    and (target.role.lower() == "combobox" or "下拉" in target.name) and not _SEARCHY.search(target.name):
                self.combo = (target, (self.here or self.frame).pixels)
            if cmd.is_write:
                self.moved_on = 0 if res.status == "executed" else self.moved_on
                self.r.invalidate_frame()  # 界面可能已变：标脏，后续 observe 必拿新帧
                self.wrote, self.did_at = True, time.monotonic()
            if cmd.steer is not None and cmd.steer.stopped and res.status == "executed":
                res = self._put_back(cmd, res)
            self._cursor_after(cmd)
            if res.status == "executed":
                if cmd.verb == "type":
                    self.typed = cmd.text or ""
                    self.typed_in = (self.r._foreground_fast() or ("", ""))[1]
                elif cmd.verb == "press" and cmd.keys and cmd.keys[-1] == "enter":
                    self.typed = ""
            res.level = d.level
            if d.fast_path:
                res.detail += "（L3 快路径）"
        if cmd.is_write:
            # 高危 / 弹窗按钮绝不多点
            self.round_explored = (explored and res.status == "executed"
                                   and self.safety.check(cmd, target, self.elements).verdict != "confirm")
        if cmd.is_write and target is not None and cmd.verb in ("click", "focus", "type", "double"):
            self.focused = target
        if cmd.verb == "open" and res.status == "executed":
            self.r.last_opened = (time.monotonic(), cmd.text or "")
            self.just_opened = (cmd.text or "", before)
        self._add(res)
        if res.status == "executed" and cmd.verb in ("scroll", "click", "double"):
            self.r._touched(cmd, self.here or self.frame, (self.roll.side + self.roll.where if self.roll is not None else "") or cmd.label if cmd.verb == "scroll" else "")
            if self.roll is not None and cmd.verb == "scroll" and cmd.source == "model":
                self._rolled_once(cmd)

    def _rolled_once(self, cmd: ActionCommand) -> None:
        """他只说了滚一下：模型指出位置、滚动了就办完，后面几行再滚也不做了。没动静才让它换个位置再来一次。"""
        moved = self.r._rolled(self, cmd)
        if moved is False and not self.missed_roll and self.can_look:
            self.missed_roll = self.round_failed = True
            self.notes.append("[在那儿滚了一下，画面没动。找准他说的那一块，在它正中间再滚一次]")
            return
        if moved is False:
            self.rep.done = "滚不动了，像是到头了。"
        self.finished = True

    def _says_written(self, text: Optional[str]) -> bool:
        return not text or text == NOTHING_DONE or bool(_WROTE.search(text)) and not re.search(r"没(?:写|能|弄|改|补|成|放)|[？?]", text)

    def _not_this_code(self, cmd: ActionCommand) -> str:
        """他没让写代码就别写；他没让提交就别交。"""
        said = self._his_words()
        if cmd.verb == "code":
            return "" if self.coding or self._fixing() or codebox.wants(said) or codebox.lets_go(said, self.r.dialogue) else "他没让你写代码，别动代码框里的东西"
        if not self.coding or re.search(r"提?交|submit", said, re.I):
            return ""
        el = self._target(cmd) if cmd.verb in ("click", "double") else None
        sends = cmd.verb in ("click", "double") and _SUBMIT.search(f"{cmd.label} {el.name if el is not None else ''}") \
            or cmd.verb == "press" and list(cmd.keys) in (["ctrl", "enter"], ["cmd", "enter"])
        return "他没让你提交，没有点。写好了就 done，问他要不要运行" if sends else ""

    def finish(self) -> RunReport:
        self.rep.results[:0] = self.by_itself
        self._leave()
        self.r._errand_done(self)
        if self.r.reel is not None:
            self.r.reel.stop()
            self.r.reel = None
        self.r.let_go()
        if self.code_bad and not self.rep.stopped and self._says_written(self.rep.done):
            self.rep.done = self.code_bad      # 没核对过的，绝不说写好了
        elif self.code_ok and not self.rep.done and not self.rep.stopped:      # 自查那一轮网断了、没答上来：字确实写进去了，照实说到这
            self.rep.done = self._code_said(False)
            self.rep.extra["code_check"], self.rep.errors = self.rep.errors, []
        if self.rep.extra.get("shut_out"):
            self.rep.stopped, self.rep.done = False, self.rep.extra["shut_out"]
        self.frame = None
        self.elements = ElementTable()
        self.rep.timing["total_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        if self.mode.executes and any(r.command.verb == "open" and r.status == "executed" for r in self.rep.results):
            self.r._into_view()
        if self.wrote and self.r.prefetch:
            self.r.frame_cache.prefetch(DEFAULT_PREFETCH_MS / 1000.0)  # 动作后后台预热一帧，下一次 observe 零等待
        return self.rep


# ---------------------------------------------------------------- 语音总线

class CangjieVoiceBridge:
    """CangjieVoice HTTP 客户端：POST /listen {agent, timeout} → {text}；POST /say {agent, text} → {interrupted, heard}。
    say(text, wait=False) 发 {"wait": false}：语音服务入队后立即返回 {queued, speaking}，不等念完。"""

    def __init__(self, base_url: str = VOICE_URL, agent: str = "desktop", listen_timeout: float = 55.0,
                 urlopen: Callable = urllib.request.urlopen):
        self.base_url = base_url.rstrip("/")
        self.agent = agent
        self.listen_timeout = listen_timeout
        self._urlopen = urlopen
        self.said: List[str] = []

    def _call(self, path: str, body: Optional[dict] = None, timeout: float = 10.0) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, headers={"Content-Type": "application/json"},
                                     method="GET" if body is None else "POST")
        with self._urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")

    def alive(self) -> bool:
        try:
            return bool(self._call("/health", timeout=2).get("ok"))
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def listen(self, timeout: Optional[float] = None) -> Optional[str]:
        t = float(timeout if timeout is not None else self.listen_timeout)
        r = self._call("/listen", {"agent": self.agent, "timeout": t}, timeout=t + 900)
        text = r.get("text")
        return text.strip() if isinstance(text, str) and text.strip() else None

    def say(self, text: str, wait: bool = True) -> dict:
        self.said.append(text)
        body = {"agent": self.agent, "text": text}
        if not wait:
            body["wait"] = False
        return self._call("/say", body, timeout=900 if wait else 10)

    def confirm(self, cmd: ActionCommand, reason: str) -> bool:
        """语音确认：念出原因，等用户说“确认”。没听到或说别的都算拒绝（Fail-Closed）。"""
        self.say(f"这一步需要你确认：{reason}。说“确认”执行，说别的就取消。")
        try:
            heard = self.listen(15)
        except (urllib.error.URLError, OSError, ValueError):
            return False
        return bool(heard and YES.match(heard))

    def loop(self, runner: DesktopRunner, mode=None, max_turns: Optional[int] = None,
             on_report: Optional[Callable[[RunReport], None]] = None) -> int:
        """听 → 执行 → 念结果，直到用户说“结束桌面控制”。返回处理的指令数。"""
        runner.voice = self
        if runner.confirm is None:
            runner.confirm = self.confirm
        self.say("桌面控制已就绪，请说要做什么。")
        turns, idle = 0, 0
        while max_turns is None or turns < max_turns:
            text = self.listen()
            if text is None:
                idle += 1
                if max_turns is not None and idle >= max_turns:
                    break
                continue
            if EXIT_PHRASES.match(text.strip(" 。.!！")):
                self.say("好的，已退出桌面控制。")
                break
            turns += 1
            rep = runner.run(text, mode)
            if on_report:
                on_report(rep)
            msg = rep.summary()
            if msg and not (rep.spoken and rep.spoken[-1] == msg):
                self.say(msg)
        return turns
