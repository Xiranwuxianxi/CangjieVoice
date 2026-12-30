"""CangjieVoice 语音服务：常驻后台，管麦克风和扬声器，任何 agent 通过本机 HTTP（或 av 命令）来“听”和“说”。

  .venv/Scripts/python.exe server.py [--port 8765] [--mic N] [--barge-in]
测试：--wav 录音.wav 代替麦克风，--out 回复.wav 代替扬声器。

接口（只监听 127.0.0.1）：
  GET  /health                        → {"ok":true}
  GET  /state                         → 当前状态
  GET  /events                        → SSE 事件流（悬浮窗用；大脑用其中的 hear 事件提前做准备）
  POST /say     {"text","agent"}      → 说完才返回 {"interrupted":bool,"heard":str|null}
  POST /say     {"text","agent","wait":false}
                                      → 校验后入后台播报队列立即返回 {"queued":true,"speaking":true,...}，
                                        让 agent 边说“好的马上点”边开始干活；按入队顺序播报，
                                        之后的同步 /say、/reply 会先等队列播完；播报被打断时插话转入待听队列
  POST /listen  {"agent","timeout"}   → 听到一句才返回 {"text":str|null}
  POST /reply   {"text","agent","timeout"} = say + listen
  POST /control {"action": mute|unmute|stop|ptt_down|ptt_up|mode|media_duck|new_session|clear_history|open_settings,
                 "value":...}
                                        ear（value 是进程号）：只听这个软件放出来的声音，返回刚听到的几句；0 是不听了（ear.py）
  GET  /history?limit=&agent=&session=&format=json|md
                                      → 对话记录（session=current 表示当前会话）

本地配置后台（只允许本机页面访问，密钥一律脱敏）：
  GET  /settings                      → app/ui/settings.html
  GET  /api/settings                  → 脱敏配置 + 预设 + 配置文件路径 + 服务状态
  POST /api/settings                  → 校验并保存，热更新拟人承接 / 媒体避让 / 音量 / 清理策略
  POST /api/settings/words {"text","words"} → 一次加一批词：收了哪些、没收哪些和为什么（不存盘）
  POST /api/settings/test             → 测试 URL + Key + Model 连通与首响延迟；带 "look": true 再出一道看图题，看不了图的 unfit=true
  POST /api/settings/models           → 检测该地址可用模型列表并校验当前填入的模型
  POST /api/settings/preview_ack      → 试一句 AI 实时承接
  POST /api/settings/profiles {"action":"save|switch","name"} / DELETE /api/settings/profiles {"name"}

AI 实时拟人承接（smart_ack.py）：listen() 把用户的话交给 agent 的瞬间在后台并行生成一句紧扣话题的承接，
agent 超过 smart_ack.delay_s（默认 0.85 秒，环境变量 AV_THINK_ACK_S 优先）还没开口就播出来；agent 先开口、
用户插话或静音时立即取消。AV_THINK_ACK=0 关闭。

对话记录：真正进入对话的用户发言和 agent 回复写到 history/YYYY-MM-DD.jsonl 与 .md
（--history-dir 换目录，--no-history 只留在内存不落盘）。

插话（全双工）：
  AV_BARGE_DELAY   开口后多少秒开始判插话（默认 0.25；旧版是 2.0 秒盲区）
  AV_BARGE_WINDOW  连续检测到多长人声才去识别（默认 0.22 秒），识别轮询间隔 0.15 秒
  快词秒断：“停 / 等等 / 不对 / 取消 / stop / wait / cancel …”单字单词也能立即打断；
  打断后 INTERRUPT_GRACE 秒内落地的整句都归属这次打断（交给 /say 的 heard 或进待听队列），不会丢。
麦克风线程只做采样、回声消除、VAD 和 O(1) 环形缓冲写入；ASR 解码在独立工作线程里做。
SSE 订阅队列有界（SSE_MAX 条，满了丢最旧的事件）。
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import collections
import itertools
import json
import os
import queue
import re
import socket
import socketserver
import sys
import threading
import time
import traceback
import subprocess
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import numpy as np
import sounddevice as sd

import attention
import callname
import careful
import dictation
import asr_context
import engine
from ear import Ear
from history import HistoryStore
from housekeeper import Housekeeper, chosen as chosen_days
import certs
import first_run
import voices
import heard as names
import quota
import settings_store
import usage
import agents
import smart_ack
import habits
import memory as longterm
from memory import SECRET
import warmcopy
import where
import spell_word
import wordbook
from media_duck import MediaDucker, NoopAudioDucker
from settings_store import SettingsError, SettingsStore
from smart_ack import SmartAckEngine
from talk import Player, open_voice, wav_source

DIRECT_AGENT = "CangjieVoice"
MAX_PENDING = 5  # 最多缓存几句话
ACTIVE_WINDOW = 60  # agent 最近一次来听之后多少秒内，算“对话进行中”，用户的话才排队
UNCLEAR = -2.0  # “关、退、删、发”这个字的把握（对数概率）低过它，就当没听准。合成的 900 句里：说清楚的 0/155，很吵的 1/69
MAX_AGE = 90  # 排队超过多少秒的话直接丢弃（长任务执行期间不轻易丢用户追问）
UNFINISHED_WAIT_S = 1.6  # 话明显没说完（“帮我把这个”“然后”）时，最多再等多少秒的下半句
COALESCE_GAP = 12.0  # 队列里连续多条短停顿切碎的用户话合并为一句完整指令（秒）
MAX_ASYNC_SAY = 20  # wait=false 的后台播报最多排多少句
ASYNC_DRAIN_TIMEOUT = 600  # 同步 say/reply 最多等后台播报队列多少秒
SILENT_S = 30  # 出过声的麦克风全是 0 这么久，才说它没声音
SSE_MAX = 256  # 每个 SSE 订阅者最多积压多少条事件（满了丢最旧的）
INTERRUPT_GRACE = 4.0  # 打断后多少秒内落地的用户整句都归属这次打断
BARGE_POLL = 0.15  # 插话识别的最小间隔（秒）
PROBE_MAX_S = 6.0  # 插话探测最多送多长的音频去识别
PRE_ROLL_S = 0.3  # 每句话前面补多少秒（VAD 起点略晚）


_UNFINISHED = re.compile(
    r"(?:然后|还有|就是|因为|所以|但是|不过|如果|或者|以及|并且|而且|那么|比如|帮我|给我|麻烦你?|请你?|我想要?|我要|"
    r"能不能|可不可以|(?:把|将)(?:这个|那个|它|他|她)?|打开一?个?|点一?下?那?个?|切换?到|跳到|搜索?一?下?|"
    r"发给|告诉|跟|和|在|从|向|对|的|第)$")
# “小一点”“快点”“三点”里的“点”不是“点一下”的点：说完了，别等
_FINISHED = re.compile(r"(?:[一有几早快晚慢大小高低多少差半零两二三四五六七八九十\d]点|点一?下|搜一?下|搜索|是的|好的|对的|真的|目的|有的|打开|不对|求和)$")

# “打开刚才的”“关掉其他的”：多半已经说完了，少等一会儿。“打开我昨天的”后面还有话，照旧等
_MAYBE_DONE = re.compile(r"(?:打开|点开?|播放?|关掉?|切到|选|换|看).{0,8}(?:刚才|刚刚|上面|下面|左边|右边|中间|前面|后面|旁边|其[他它]|别|剩下|多余|最新|复制|选中)的$")


def unfinished_wait(text: str) -> float:
    return 0.7 if _MAYBE_DONE.search(re.sub(r"[\s，,。.、…!！]+$", "", str(text or ""))) else UNFINISHED_WAIT_S


def looks_unfinished(text: str) -> bool:
    """这句话是不是明显只说了一半（停顿被当成说完了）。拿不准就当说完了：宁可不等，也不拖慢正常的话。"""
    t = re.sub(r"[\s，,。.、…!！]+$", "", str(text or ""))
    if len(t) < 2 or re.search(r"[?？]\s*$", str(text or "")) or _FINISHED.search(t):
        return False
    return bool(_UNFINISHED.search(t))


def env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return min(hi, max(lo, v))


BARGE_DELAY = env_float("AV_BARGE_DELAY", 0.25, 0.0, 5.0)
BARGE_WINDOW = env_float("AV_BARGE_WINDOW", 0.22, 0.05, 2.0)
BARGE_RMS = env_float("AV_BARGE_RMS", 0.004, 0.0, 1.0)
HUSH_THR = env_float("AV_HUSH_THR", 0.2, 0.05, 0.95)     # 先闭嘴（暂停）：有多像人声才算。比真打断松，因为停错了还能接着说
HUSH_RMS = env_float("AV_HUSH_RMS", 0.001, 0.0, 1.0)      # 同上：要多大的声音
ECHO_TAIL_S = 8.0      # 说完这么久之内，还可能把自己刚说的话听回来（一段录音里前半是它、后半是人）
LEAK_START, LEAK_OVER, LEAK_PCT, LEAK_KEEP = 0.12, 1.2, 90, 250      # 自己的声音漏回来占多少：没量过之前先按这个；要比量到的大这么多倍才算有人开口；记最近多少块（一块 0.032 秒）
HUSH_AGAIN = 1.5      # 刚停错过一次：这几秒里要有真打断那么大的声音才再停，免得一卡一卡
YIELD_MAX = 4.0       # 要开口时他正在说：最多等他这么久
HUSH_CONFIRM = env_float("AV_HUSH_CONFIRM", 0.45, 0.05, 2.0)  # 闭嘴之后还听得到他说话这么久，就是真插话：不再接着说
HUSH_RESUME = env_float("AV_HUSH_RESUME", 0.3, 0.1, 3.0)     # 闭嘴之后安静了这么久、也没听出话来：接着说
EARLY_SILENCE = env_float("AV_EARLY_SILENCE", 0.12, 0.05, 2.0)  # 停顿多久就先识别着；不小于断句静音时等于关掉
SHORT_SPEECH = 0.15      # “对”“停”这么短的，主断句（至少 0.25 秒）不收：有这么长就单独看看，要够响、听得准才算
SHORT_RMS, SHORT_SURE = 0.015, -0.4      # 要这么响；每个字的把握（对数概率）都不低于它
SHORT_WORD = re.compile(r"(?![嗯啊哦呃额唉哎呀噢喔哼哈嘿呵唔诶欸]+$)[\u4e00-\u9fff]{1,4}")
EARLY_SLACK = int(engine.SR * 0.1)  # 提前识别的那段和最终断出来的句子，起止相差在这以内才算同一句
THINK_ACK_S = 0.85  # 默认承接延迟（秒）；实际取 settings.smart_ack.delay_s，环境变量 AV_THINK_ACK_S 优先
# 兼容旧名：现在是话题感知兜底的通用短语池（不再是固定套话）
THINK_ACK_PHRASES = smart_ack.GENERIC_PHRASES
PREWARM_PHRASES = ("不客气，随时叫我。", "我在，你说。", "好的，回头聊。") + smart_ack.all_fallback_phrases()
DIRECT_PHRASES = PREWARM_PHRASES[:3] + ("打开了。", "好了。", "弄好了。", "暂停了。", "继续播了。", "在播了。", "关掉了。", "收起来了。", "放大了。", "切过去了。",
                                        "点开了。", "复制了。", "贴上了。", "存了。", "撤回去了。", "刷新了。")      # 直连模式常说的；它用不上承接的话
TTS_CACHE_MAX = max(64, len(PREWARM_PHRASES) + 24)  # 短句 TTS 缓存条数（预热短语 + 常用短回复）
ACK_SYNTH_MARGIN = 0.35  # 承接超时后再给合成留的余量（秒）
SETTINGS_ORIGINS = ("tauri://localhost", "http://tauri.localhost", "https://tauri.localhost")

# 单字 / 单词秒断：命中就立即停播，不受“至少 2 个汉字 / 2 个英文词”门槛限制
QUICK_STOP_ZH = frozenset({"停", "停下", "停一下", "停停", "等", "等等", "等下", "等一下", "不对", "别", "别说了",
                           "换", "换一个", "住手", "取消", "打住", "暂停"})
QUICK_STOP_EN = frozenset({"stop", "wait", "no", "cancel", "pause", "hold"})
# 倒数的那几秒里，这样开头的短话都算叫停：宁可白停一次
HOLD_STOP = re.compile(r"(?:啊|哎|诶|欸|哦|嗯|呃|不行)*(?:停|别|不要|不对|不是|不用|不发|不删|不付|先别|先不|等|慢着|住手|算了|取消|打住|暂停|stop|wait|no\b|cancel|hold)", re.I)
NOISE_EN = frozenset({"the", "a", "an", "i", "oh", "ah", "uh", "um", "hmm", "mm", "er", "en", "and", "to", "is", "it"})
# 视频/环境低音量漏音常见英文单词：仅当实测 RMS 极低（0 < rms < 0.012）且整句只有这 1 个词时滤除
LOW_RMS_BLEED_EN = frozenset({"yeah", "okay", "ok", "yes", "opt", "thank", "thanks", "right", "well", "so", "hey"})

_COURTESY_THANKS = re.compile(
    r"^(?:(?:好的?|行|不用了?|没事了?|算了|不需要了?|可以了?)\s*[，,、。]?\s*)?"
    r"(?:谢谢(?:你|啦|哈|啊|哦|了)?|多谢(?:啦|了)?|非常感谢|太感谢了?|感谢(?:你|啦)?|辛苦了?|麻烦(?:你)?了?|"
    r"thanks?(?:\s+a\s+lot|\s+so\s+much)?|thank\s+you(?:\s+very\s+much|\s+so\s+much)?|thx|appreciate\s+it)$",
    re.I,
)
_COURTESY_HELLO = re.compile(
    r"^(?:你好(?:呀|啊|吗)?|哈喽|嗨|在吗|在不在|hello|hi(?:\s+there)?|hey(?:\s+there)?)$",
    re.I,
)
_COURTESY_BYE = re.compile(
    r"^(?:拜拜|再见|回头聊|先这样(?:吧|了)?|bye(?:\s*bye)?|goodbye|see\s+you)$",
    re.I,
)


def courtesy_reply(text: str) -> str:
    """识别单纯的礼貌致谢 / 问候 / 道别短句，返回简短自然的本地回应；非纯寒暄返回空串。"""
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


VOLUME_MIN = 0.0
VOLUME_MAX = 1.5
VOLUME_STEP = 0.15
_OTHER_AUDIO_RE = re.compile(r"电脑|系统|全局|主音量|视频|音乐|网页|游戏|浏览器|微信|歌曲|system|computer|pc", re.I)
_VOL_SET_RE = re.compile(
    r"(?:把?(?:你(?:的)?|语音|播报|助手)?(?:音量|声音)?(?:调|设|改|降|升)?(?:到|成|为)?\s*百分之\s*(\d{1,3})|"
    r"(?:把?(?:你(?:的)?|语音|播报|助手)?(?:音量|声音)(?:调|设|改|降|升)?(?:到|成|为)?|volume(?:\s+to)?)\s*(\d{1,3})\s*%?)",
    re.I,
)
# 光说“大一点”才算；“放大一点”“字小一点”“窗口弄大一点”说的是屏幕上的东西
_BARE_VOL = r"^(?:再|稍微|请|麻烦|给我|能不能|可以|你|说话?|讲话?|说得?|调|开|弄|，|,|\s)*"
_VOL_UP_RE = re.compile(
    r"(?:(?:你(?:的)?|语音|播报)?(?:声音|音量).{0,4}(?:大|高|响|调大|调高|提高|加)|" + _BARE_VOL + r"(?:大声|大|高|响)一[点些](?:声)?(?:吧|啊|呀|呗)?$|"
    r"volume\s*up|louder|turn\s+(?:your\s+)?volume\s+up)",
    re.I,
)
_VOL_DOWN_RE = re.compile(
    r"(?:(?:你(?:的)?|语音|播报)?(?:声音|音量).{0,4}(?:小|低|轻|调小|调低|降低|减)|" + _BARE_VOL + r"(?:小声|小|低|轻)一[点些](?:声)?(?:吧|啊|呀|呗)?$|"
    r"volume\s*down|quieter|softer|turn\s+(?:your\s+)?volume\s+down)",
    re.I,
)
# “声音太大了”“声音有点小”“别那么大声”“声音不够大”是在嫌：往反方向调
_VOL_TOO_RE = re.compile(r"(?:太|有一?点儿?|这么|那么)(?P<big>大|高|响|吵)|(?:太|有一?点儿?|这么|那么)(?P<small>小|低|轻)|不够(?P<want>大|高|响)|小了|听不[见清到]")
_VOL_MUTE_RE = re.compile(r"(?:(?:你(?:的)?|语音|播报)(?:声音|音量)?(?:静音|关掉|闭嘴)|mute\s+(?:your\s+)?voice)", re.I)
_VOL_UNMUTE_RE = re.compile(r"(?:恢复(?:你(?:的)?|语音|播报)?(?:声音|音量)|取消(?:语音|播报)静音|unmute\s+(?:your\s+)?voice)", re.I)


def clamp_volume(v: float) -> float:
    return round(min(VOLUME_MAX, max(VOLUME_MIN, float(v))), 2)


def parse_volume_value(value, current: float = 1.0) -> float | None:
    """解析独立音量参数：支持 0..1.5 浮点、2..150 整数百分比、'60%'、'+10' / '-15%'。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        x = float(value)
        return clamp_volume(x / 100.0 if x > 1.5 else x)
    s = str(value).strip()
    if not s:
        return None
    rel = s[0] in ("+", "-")
    pct = s.endswith("%")
    num_s = s[:-1].strip() if pct else s
    try:
        x = float(num_s)
    except ValueError:
        return None
    if pct or abs(x) > 1.5:
        x = x / 100.0
    return clamp_volume(current + x if rel else x)


def parse_voice_volume_cmd(text: str) -> tuple[str, float] | None:
    """识别口语中仅针对 CangjieVoice 自身的独立调音指令；涉及电脑/系统/其他软件音量返回 None。"""
    s = re.sub(r"[。.!！?？~～]+$", "", (text or "").strip())
    if not s or len(s) > 32 or _OTHER_AUDIO_RE.search(s):
        return None
    if re.fullmatch(r"(?:请|麻烦)?你?小点声(?:音)?(?:说)?(?:吧|啊|呀)?", s):
        return ("delta", -VOLUME_STEP)
    too = _VOL_TOO_RE.search(s) if re.search(r"声|音量", s) else None
    if too:
        return ("delta", -VOLUME_STEP if too["big"] else VOLUME_STEP)
    if _VOL_MUTE_RE.search(s):
        return ("set", 0.0)
    if _VOL_UNMUTE_RE.search(s):
        return ("unmute", 0.0)
    m = _VOL_SET_RE.search(s)
    if m and any(k in s.lower() for k in ("音量", "声音", "volume")):
        raw = m.group(1) or m.group(2)
        if raw is not None:
            return ("set", clamp_volume(int(raw) / 100.0))
    if m := re.search(r"(?:声音|音量).{0,4}最(?:(大|高|响)|小|低|轻)", s):      # “调到最大”是一步到头，不是大一点
        return ("set", VOLUME_MAX if m[1] else 0.1)
    if _VOL_DOWN_RE.search(s):
        return ("delta", -VOLUME_STEP)
    if _VOL_UP_RE.search(s):
        return ("delta", VOLUME_STEP)
    return None


def split_speech(text: str) -> list[str]:
    """自然流利分句（配合 ~100ms 极速 TTS）：
    - 句号、问号处总是分开（句间停顿由 pause_after 给），逗号处能一口气说完就不切；
    - 长段先在首个自然气口切出短首句（压低首字出声延迟到 ~100ms），后续按整句（。！？；\\n）流畅朗读。"""
    t = (text or "").strip()
    if not t:
        return []
    sents: list[str] = []
    for p in (p.strip() for p in re.split(r"(?<=[。！？!?；;\n])(?![”’」』）)])", t)):
        if p and sents and len(re.sub(r"\W", "", sents[-1])) <= 2:      # “好。”太短，单独合成发飘，跟后面连着说
            sents[-1] += p
        elif p:
            sents.append(p)
    out: list[str] = []
    for idx, s in enumerate(sents):
        limit = 28 if len(t) <= 28 else 22 if idx == 0 else 55
        if len(s) <= limit:
            out.append(s)
            continue
        clauses = [c.strip() for c in re.split(r"(?<=[，,、：:])", s) if c.strip()]
        buf = ""
        for c in clauses:
            if buf and len(buf) + len(c) > limit:
                out.append(buf)
                buf = c
            else:
                buf += c
        if buf:
            out.append(buf)
    # 合并过短尾片（<=4 字），防止最后蹦出孤立两字
    merged: list[str] = []
    for p in out:
        if merged and len(merged) > 1 and len(p) <= 4:
            merged[-1] += p
        else:
            merged.append(p)
    return merged


def pause_after(piece: str) -> float:
    """这一小段说完停多久（秒）。每段首尾本来就留着约 0.11 秒，这里只补差的：句末合起来约 0.26 秒，逗号约 0.14 秒。"""
    end = re.sub(r"[”’」』）)\s]+$", "", piece)[-1:]
    return 0.15 if end in "。！？!?；;…." else 0.03


def is_quick_stop(text: str) -> bool:
    """整句只有快词（可重复，如“停停停”“stop stop”“hold on”）才算。"""
    t = (text or "").strip().lower()
    if not t:
        return False
    zh = re.sub(r"[\W_]+", "", t)
    if zh and not re.search(r"[a-z]", zh):
        if zh in QUICK_STOP_ZH:
            return True
        for w in sorted(QUICK_STOP_ZH, key=len, reverse=True):  # 重复的快词：停停停 / 等等等
            if len(zh) % len(w) == 0 and zh == w * (len(zh) // len(w)):
                return True
        return False
    words = re.findall(r"[a-z]+", t)
    if not words or len(words) > 3 or re.search(r"[\u4e00-\u9fff]", t):
        return False
    return all(w in QUICK_STOP_EN or (w == "on" and "hold" in words) for w in words)


class RingBuffer:
    """固定容量的环形采样缓冲：写入 O(块长)，与容量无关（替代每块都整体搬动 30 秒数据的 np.roll）。
    位置用“累计写入样本数”的绝对下标表示，read(a0, a1) 取绝对区间 [a0, a1) 中仍在缓冲里的部分。"""

    def __init__(self, capacity: int):
        self.cap = int(capacity)
        self.buf = np.zeros(self.cap, np.float32)
        self.total = 0  # 累计写入的样本数

    def write(self, x: np.ndarray) -> None:
        x = np.asarray(x, np.float32)
        n = len(x)
        if n == 0:
            return
        if n > self.cap:  # 比容量还长：只保留最后 cap 个
            self.total += n - self.cap
            x, n = x[-self.cap:], self.cap
        i = self.total % self.cap
        first = min(n, self.cap - i)
        self.buf[i:i + first] = x[:first]
        if first < n:
            self.buf[:n - first] = x[first:]
        self.total += n

    @property
    def oldest(self) -> int:
        return max(0, self.total - self.cap)

    def read(self, a0: int, a1: int) -> np.ndarray:
        a0, a1 = max(int(a0), self.oldest), min(int(a1), self.total)
        if a1 <= a0:
            return np.zeros(0, np.float32)
        i, n = a0 % self.cap, a1 - a0
        if i + n <= self.cap:
            return self.buf[i:i + n].copy()
        return np.concatenate([self.buf[i:], self.buf[:i + n - self.cap]])

    def last(self, n: int) -> np.ndarray:
        return self.read(self.total - int(n), self.total)


def offer(q: queue.Queue, item) -> None:
    """往有界队列里放；满了先丢最旧的一条再放（SSE 订阅者断线或太慢时不让内存无限增长）。"""
    while True:
        try:
            q.put_nowait(item)
            return
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass


def change_memory(store, body: dict) -> dict:
    """设置页对长期记忆的增、改、删、清空。大脑那边下次用到时会看到文件变了。"""
    what, text, n = body.get("action"), re.sub(r"\s+", " ", str(body.get("text") or "")).strip(), body.get("id")
    try:
        error = _change_memory(store, body, what, text, n)
    except OSError:
        error = "存记忆的文件这会儿动不了，没改成，过一会儿再试"
    return {"ok": not error, "items": store.sync().facts, **({"error": error} if error else {})}


def _change_memory(store, body: dict, what, text: str, n) -> str:
    error = ""
    if what in ("add", "edit"):
        if SECRET.search(text):
            error = "像是密码、证件或卡号，这类不存"
        elif not 3 <= len(text) <= longterm.MAX_FACT_CHARS:
            error = f"写 3 到 {longterm.MAX_FACT_CHARS} 个字"
        elif what == "add" and not store.add([text], str(body.get("kind") or "fact")) or what == "edit" and not store.edit(n, text):
            error = "这条已经有了，或者刚被删掉"
    elif what == "remove":
        store.remove([n])
    elif what == "wipe":
        store.wipe()
    else:
        error = "不认识的操作"
    return error


def change_habits(store, body: dict) -> dict:
    """设置页对“他常做的事”的改、删、清空。"""
    what, error = body.get("action"), ""
    try:
        if what == "edit":
            if SECRET.search(str(body.get("name") or "")):
                error = "像是密码、证件或卡号，这类不存"
            elif not store.edit(body.get("id"), str(body.get("name") or "")):
                error = f"写名字就行，2 到 {habits.MAX_NAME} 个字"
        elif what == "remove":
            store.remove([body.get("id")])
        elif what == "wipe":
            store.wipe()
        else:
            error = "不认识的操作"
    except OSError:
        error = "习惯文件这会儿动不了，没改成，过一会儿再试"
    return {"ok": not error, "items": store.items(), **({"error": error} if error else {})}


def flag(value, default: bool = True) -> bool:
    """宽松解析 JSON 里的布尔开关：false/0/"false"/"no"/"off" 为假，缺省取 default。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    v = str(value).strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    return default


class VoiceService:
    typed = ""      # 刚打进来、还没交出去的那句
    talk = None     # 刚聊过的词，帮识别选对字
    raws: dict = {}      # 刚认出来的几句：改好的字 → (识别器原样写的, 当时的名单)
    tag: tuple = (False, "")      # 刚收下的这句：(没把握是不是对它说的, 哪儿不对劲)
    handed = None        # 刚交给大脑的那句的 tag；排队里没带着的是 None
    swaps: tuple = ()    # 名字改过字、还没交给大脑的：(那句话, asr_context.swapped 说的)
    def __init__(self, a):
        self.init_state(a, realtime=not a.out)
        if getattr(a, "brain", False) and self.settings.get("brain_mode") == "direct":      # 大脑和模型一起载入，它会等我开好门
            try:
                self.set_brain_mode("direct")
            except Exception as e:
                print(f"启动极速直连模式失败（不影响语音服务）：{e!r}", flush=True)
        t = time.perf_counter()
        threading.Thread(target=dictation.warm, name="warm", daemon=True).start()
        with ThreadPoolExecutor(2) as pool:  # 听和说的模型同时载入：实测 8~10 秒 → 4.5 秒
            rec = pool.submit(self._load_asr, a.threads)
            voice = pool.submit(open_voice, a.tts, a.threads, None, rec)      # 听的先好就先听着，说的随后到
            self.vad = engine.FreshVad(engine.make_vad())
            self.barge_vad = engine.make_vad(0.1, 0.06, HUSH_THR)
            self.early_vad = engine.FreshVad(engine.make_vad(EARLY_SILENCE, SHORT_SPEECH)) if EARLY_SILENCE < engine.MIN_SILENCE else None
            self.rec, self.voice = rec.result(), voice.result()
        self.load_s = time.perf_counter() - t
        if not a.no_aec and not a.out:
            from loopback import Listener
            self.aec = Listener()      # 回声消除；收音开着时还对照电脑正在放的声音，放视频不当成有人说话
        self.player = Player(self.voice.sr, a.out, on_played=self._played if self.aec else None, volume=self.volume)
        if not a.out:
            threading.Thread(target=self._prewarm_cache, name="tts-prewarm", daemon=True).start()

    @staticmethod
    def _load_asr(threads: int):
        rec = engine.make_asr(threads)
        if str(getattr(rec, "name", "")).startswith("local_"):  # 先空跑一次，第一句话不用多等；云端识别不发
            engine.transcribe(rec, np.zeros(engine.SR // 2, np.float32))
        return rec

    def _prewarm_cache(self):
        """后台预热礼貌与思考过渡短语缓存，命中时 0ms 即时出声，不拖慢启动时间。"""
        if self.voice is None:
            return
        for phrase in DIRECT_PHRASES if self._is_direct_mode() else PREWARM_PHRASES:
            try:
                self._synth_piece(phrase)
            except Exception:
                break

    def init_state(self, a, *, realtime=False):
        """不涉及模型和音频设备的状态（测试可以只调用这一步）。"""
        self.a = a
        self.ducker = MediaDucker(backend=None if realtime and not a.out else NoopAudioDucker())
        self.load_s = 0.0
        self.aec = None
        self.ear = Ear(self.recognize_window, lambda: engine.make_vad(0.4, max_speech=8), self._ear_changed)      # 办长活时听一个窗口在说什么
        self.history = HistoryStore(getattr(a, "history_dir", "") or None, persist=not getattr(a, "no_history", False),
                                    on_change=self._history_changed)
        self.last_agent = ""  # 最近一个来听的 agent：排队的话记在它名下
        self.utter: queue.Queue = queue.Queue()
        self._direct_utter: queue.Queue = queue.Queue()
        self.subs: list[queue.Queue] = []
        self.lock = threading.Lock()
        self.say_lock = threading.Lock()  # 同一时间只有一个 agent 在说
        self.listeners: dict[str, int] = {}  # agent → 正在等待的 listen 数
        self.speaking_agent = ""
        self.user_speaking = False
        self.hold_until = 0.0        # 收不回来的操作正在倒数，到什么时候为止
        self.used_at = time.monotonic()      # 上次有人用它：说话、打字、办事、回话
        self.muted = self.quiet_turn = False
        self.doubts: dict[str, str] = {}      # 刚收下、会让他丢东西的那几句有哪儿不对劲：交给大脑时一起带过去，它先问一句再做
        self._clear, self._rename, self.judged = ("", True), (-1e9, ""), ("", False, False)
        self._levels = careful.levels if realtime else dict      # 电脑此刻谁在出声：只在有人叫它关、删、发的时候看一眼
        self.mic_lock = threading.Lock()
        self.gate = attention.Gate(in_chat=attention.chat_in_front, own=parse_voice_volume_cmd, seen=lambda: self.seen,
                                   talking=lambda: bool(self.speaking_agent))      # 听到的话是不是对电脑说的
        self.mode = "vad"  # vad=自动断句；ptt=按住说话
        self.ptt_buf: list[np.ndarray] | None = None
        self.interrupt = threading.Event()
        self.heard_during_say: str | None = None
        self.last_user_end = 0.0
        self.crew: list = []      # 派出去的 agent 各在干什么
        self.turn_at = time.perf_counter()      # 他这句话说完的时刻，步骤用时从这儿算
        self.last_listen = 0.0
        self.say_text, self.say_end, self.say_start = "", 0.0, 0.0
        self.played_s = 0.0  # 累计播放秒数（回声消除收敛前放宽打断判定）
        self.say_queue: queue.Queue = queue.Queue()  # wait=false 的后台播报（按入队顺序）
        self.say_worker: threading.Thread | None = None
        self.async_pending = 0
        self.async_cv = threading.Condition()
        # 打断归属：trigger_interrupt() 记下被打断的 agent 和截止时间，窗口内落地的整句都归它
        self.heard_lock = threading.Lock()
        self.interrupt_epoch = 0
        self.interrupt_deadline = 0.0
        self.interrupt_agent = ""
        self.say_waiting = False  # say() 还没取走 heard_during_say
        self.ptt_interrupted = False  # 这次按住说话打断了 agent（松开时延长归属窗口）
        # 麦克风状态（process_chunk 用）与 ASR 工作线程
        self.ring = RingBuffer(engine.SR * 30)
        self.speech_run = 0
        self.barge_vad = None     # 只管“是不是有人开口了”的断句器：0.06 秒就给信号，专门用来先闭嘴
        self.voice_hot = False    # 它此刻听到人声没有
        self.far_rms = collections.deque(maxlen=16)            # 最近播出去的声音有多大 (时刻, 大小)
        self.leaks = collections.deque(maxlen=LEAK_KEEP)       # 说话时麦克风里剩下的，占播出去的几成
        self.false_stops = 0      # 这句话里停错了几次
        self.words_n = 0          # 收下了他几句话：等他说完以后，看有没有新的话
        self.resumed_at = -99.0   # 上一次停错了、又接着说，是什么时候
        self.hushed_at = self.hot_at = 0.0    # 什么时候闭的嘴、最近一次听到人声
        self.last_check = 0.0
        self.level_t = 0.0
        self.asr_q: queue.PriorityQueue = queue.PriorityQueue()
        self.asr_seq = itertools.count()
        self.rec_lock = threading.Lock()      # 听窗口（ear.py）和听他说话用的是同一个识别器
        self.asr_worker: threading.Thread | None = None
        self.probe_pending = False
        self.early_vad = None     # 更灵敏的断句：停顿一下就先识别着，确认说完时结果已经在手里
        self.early_start = None   # 这句话（主断句还没结束的那句）在环形缓冲里的起点
        self.early_job = None     # 最近一次提前识别 {start, end, text, done}
        self.short = None         # 太短、主断句不收的一声：(起点, 终点)
        self.typed = ""                # 刚打进来、还没交出去的那句
        self.writing: tuple = ("", 0.0)      # (正往哪个软件里记, 从什么时候起)
        self.talk = asr_context.Talk()
        self.chatting = False          # 大脑正在陪他聊，不是在办事
        self.voices = voices.Voices(persist=realtime, pick=lambda: self.settings.get("preferences").get("download_from") or "auto",
                                    tell=lambda t: self.say_async("CangjieVoice", t))      # 是谁在说话；没人登记就什么都不做
        self.seen = attention.Seen()   # 眼前的窗口、标签页、按钮、写着的字：他光念一个名字时用来对，只留在内存里
        self.screen_words: tuple = ()  # 直连大脑报来的屏幕上的名字，帮识别选对字
        self.asr_errors = 0
        self.voice = None
        self.player = None
        self._tts_lock = threading.Lock()
        self._tts_cache: dict[tuple[str, float], np.ndarray] = {}
        self._tts_ahead: dict[tuple[str, float], np.ndarray] = {}      # 排着队的下一句，先合成好第一段
        self.last_courtesy = 0.0
        self.last_hello = 0.0
        self.renamed_at = -1e9    # 上次说给文件改名，是什么时候
        self.said_hello = False   # 刚收下的这句只是在试它听不听得到
        self.sent_off = False     # 刚收下的这句是让它别吵
        self.away_at, self.away_line = 0.0, ""      # 上次让它别吵的时刻、它回的那句
        self.housekeeper: Housekeeper | None = None
        # 本地配置中心：真实运行时用用户配置目录（AV_CONFIG_PATH / --config 可改）；测试 / --out 离线模式只在内存里，
        # 绝不读写用户真实的 %APPDATA%\AgentVoice\config.json
        self.port = int(getattr(a, "port", 8765) or 8765)
        self.settings = self._make_settings(a, realtime)
        self._take_name()
        self.settings_transport = None  # 测试连接用的传输层（测试可注入 mock）
        if self.settings.persist or getattr(a, "config", ""):
            resolver = None  # 环境变量 → 配置中心 → opencode.json
        else:
            st = self.settings
            resolver = lambda: settings_store.resolve_chat_endpoint(st, env={}, opencode_cfg=False)  # noqa: E731
        self.smart_ack = SmartAckEngine(self.settings, resolver=resolver)
        # AI 实时拟人承接（反冷场）：把用户话交给外部 agent 的瞬间并行生成紧扣话题的承接，
        # agent 超过 delay_s 仍未开口才播放（不污染 history，不打断真正回复）
        self._ack_lock = threading.Lock()
        self._ack_seq = 0
        self._ack_cancel: threading.Event | None = None
        # CangjieVoice 独立播报音量（仅缩放本应用输出，绝不改动系统主音量），持久化到 prefs.json
        self.volume = self._load_volume()
        self._last_nonzero_volume = self.volume if self.volume > 0 else 1.0
        self._apply_startup_prefs()
        if realtime:
            self.muted = self._load_muted()      # 上次关了收音，这次打开还是关着

    def _load_muted(self) -> bool:
        p = self._prefs_path()
        try:
            return bool(p and p.is_file() and json.loads(p.read_text(encoding="utf-8")).get("muted") is True)
        except (OSError, ValueError, AttributeError):
            return False

    @staticmethod
    def _make_settings(a, realtime: bool) -> SettingsStore:
        explicit = str(getattr(a, "config", "") or "").strip()
        if explicit:
            return SettingsStore(Path(explicit).expanduser(), persist=True)
        if realtime and not getattr(a, "out", ""):
            try:
                return SettingsStore.default()
            except Exception as e:  # 配置目录不可用时退回内存，服务照常启动
                print(f"配置中心不可用，改用内存配置：{type(e).__name__}", flush=True)
        return SettingsStore.memory()

    def _apply_startup_prefs(self) -> None:
        """启动时套用后台保存的偏好（只有用户在配置页里明确设置过的项才生效）。"""
        prefs = self.settings.get("preferences")
        duck = self._duck_patch(prefs)
        if duck:
            try:
                self.ducker.configure(duck)
            except (TypeError, ValueError):
                pass

    @staticmethod
    def _duck_patch(prefs: dict) -> dict:
        mode, level = prefs.get("media_duck_mode"), prefs.get("media_duck_level")
        out: dict = {}
        if mode == "off":
            out["enabled"] = False
        elif mode:
            out.update(enabled=True, mode=mode)
        if level is not None:
            out["level"] = float(level)
        return out

    def _prefs_path(self) -> Path | None:
        env_p = (os.environ.get("AV_PREFS_PATH") or "").strip()
        if env_p:
            return Path(env_p)
        if self.history.persist and self.history.dir:
            return Path(self.history.dir) / "prefs.json"
        return None

    def _load_volume(self) -> float:
        p = self._prefs_path()
        if p and p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                v = parse_volume_value(data.get("volume"))
                if v is not None:
                    return v
            except Exception:
                pass
        settings = getattr(self, "settings", None)
        if settings is not None:  # 配置后台保存过的音量（prefs.json 没有时才用）
            v = parse_volume_value(settings.get("preferences").get("volume"))
            if v is not None:
                return v
        env_v = parse_volume_value(os.environ.get("AV_VOLUME"))
        return env_v if env_v is not None else 1.0

    def _save_volume(self) -> None:
        p = self._prefs_path()
        if not p:
            return
        try:
            data = {}
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            data["volume"], data["muted"] = round(self.volume, 2), self.muted and not getattr(self, "rested", False)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    def set_volume(self, value) -> float:
        v = parse_volume_value(value, current=self.volume)
        if v is None:
            return self.volume
        self.volume = v
        if v > 0:
            self._last_nonzero_volume = v
        if self.player is not None and hasattr(self.player, "set_volume"):
            self.player.set_volume(v)
        self._save_volume()
        return self.volume

    def apply_voice_volume(self, text: str) -> str:
        cmd = parse_voice_volume_cmd(text)
        if not cmd:
            return ""
        kind, val = cmd
        if kind == "set":
            v = self.set_volume(val)
        elif kind == "delta":
            v = self.set_volume(self.volume + val)
        else:
            v = self.set_volume(self._last_nonzero_volume or 1.0)
        self.emit_state()
        pct = round(v * 100)
        return "我的声音已静音。" if pct == 0 else f"好的，我的音量已调到百分之{pct}。"

    _to_16k = None

    def _played(self, x: np.ndarray):
        """扬声器回调：把实际播出的声音降到 16k 交给回声消除。"""
        if self._to_16k is None:
            from aec import Resampler
            self._to_16k = Resampler(self.voice.sr, engine.SR)
        self.aec.far(self._to_16k(x))
        self.far_rms.append((time.perf_counter(), float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0))

    def _own_voice(self, now: float) -> float:
        """它自己的声音这会儿漏回麦克风的，大概会有多大。比这明显响的才是别人在说话。

        喇叭离话筒近、音量大、房间有回响时，回声消不干净；拿固定的门槛去比，就会把自己当成别人，说一下停一下。"""
        far = max((r for t, r in list(self.far_rms) if now - t < 0.4), default=0.0)
        part = float(np.percentile(self.leaks, LEAK_PCT)) if len(self.leaks) >= 12 else LEAK_START
        return far * part * LEAK_OVER

    @property
    def full_duplex(self) -> bool:
        return bool(self.aec) or self.a.barge_in

    # ---------- 对话记录 ----------
    def _history_changed(self, kind: str, item):
        if kind == "add":
            self.emit("history_item", item=item)
        else:  # 新会话 / 清空：让悬浮窗整体刷新
            self.emit("history", **self.history_event_body())

    def history_event_body(self) -> dict:
        snap = self.history.snapshot(limit=200, session="current")
        return {"session_id": snap["session_id"], "file_md": snap["file_md"], "items": snap["items"]}

    # ---------- 事件 ----------
    def emit(self, type_: str, **kw):
        if type_ == "user":
            self.turn_at = time.perf_counter()
        elif type_ == "agent" and self.talk:
            self.talk.note(str(kw.get("text") or ""), time.monotonic())
        if type_ in ("user", "agent", "step", "ptt", "ask_name", "crew"):
            self.used_at = time.monotonic()
        ev = {"type": type_, "t": time.time(), **kw}
        for q in list(self.subs):
            offer(q, ev)

    def quiet_for(self) -> float:
        """多久没人用了（秒）：没说话、没打字、没在办事。正在听、在想、在说、派出去的活没干完，都算有人用。"""
        if self.user_speaking or self.speaking_agent or self.ptt_buf is not None or self.crew or self._queue_for_active_mode().qsize():
            return 0.0
        return time.monotonic() - self.used_at

    def rest_if_idle(self) -> bool:
        """设置里定了“多久没叫它就自己关掉收音”，到点就关。没设过就一直听着。"""
        mins = self.settings.get("preferences").get("rest_min") or 0
        if not mins or self.muted or self.mode != "vad" or self.quiet_for() < mins * 60:
            return False
        print(f"{mins} 分钟没叫它，自己关掉收音了", flush=True)
        self.set_listening(False, rested=True)
        self.emit_state()
        return True

    def _rest_loop(self) -> None:
        while True:
            time.sleep(15)
            with contextlib.suppress(Exception):
                self.rest_if_idle()

    def tell_update(self, type_: str, **kw) -> None:
        """新版本下好了。macOS 和 Windows 的悬浮窗自己会开小窗口问；Linux 用浏览器打开更新页。"""
        self.emit(type_, **kw)
        if sys.platform not in ("darwin", "win32"):
            self.open_page("update")

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=SSE_MAX)
        self.subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        if q in self.subs:
            self.subs.remove(q)

    def _is_direct_mode(self) -> bool:
        return self.settings.get("brain_mode") == "direct"

    def _direct_brain_alive(self) -> bool:
        proc = getattr(self, "_brain_process", None)
        return proc is not None and proc.poll() is None

    def _direct_routing_active(self) -> bool:
        return self._is_direct_mode() and (DIRECT_AGENT in self.listeners or self._direct_brain_alive())

    def _active_listener(self) -> bool:
        recent = time.time() - self.last_listen < ACTIVE_WINDOW
        if not self._is_direct_mode() or (not self._direct_routing_active() and getattr(self, "_brain_process", None) is None):
            return bool(self.listeners) or recent
        active = DIRECT_AGENT in self.listeners or self._direct_brain_alive() or recent
        proc = getattr(self, "_brain_process", None)
        if not active and proc is not None and proc.poll() is not None:
            try:
                self.set_brain_mode("direct")
            except Exception:
                pass
            active = DIRECT_AGENT in self.listeners or self._direct_brain_alive() or time.time() - self.last_listen < ACTIVE_WINDOW
        return active

    def _queue_for_active_mode(self):
        return self._direct_utter if self._direct_routing_active() else self.utter

    def state(self) -> dict:
        if self._direct_routing_active():
            listening = [DIRECT_AGENT] if self.listeners.get(DIRECT_AGENT) else []
        else:
            listening = sorted(self.listeners)
        if self.muted:
            s = "muted"
        elif self.speaking_agent:
            s = "speaking"
        elif listening:
            s = "listening"
        elif self._is_direct_mode() and self._direct_brain_alive():
            s = "thinking"
        else:
            s = "idle"
        return {"brain_mode": self.settings.get("brain_mode"), "limit": self.limit(), "state": s, "mode": self.mode, "muted": self.muted, "speaking": self.speaking_agent,
                "listening": listening, "pending": self._queue_for_active_mode().qsize(), "full_duplex": self.full_duplex,
                "aec": bool(self.aec), "session_id": self.history.session_id,
                "media_duck": self.ducker.status(),
                "tts": getattr(self.voice, "engine_name", getattr(self.a, "tts", "")),
                "volume": round(self.volume, 2), "volume_pct": round(self.volume * 100), "crew": self.crew,
                "hide_ring": bool(self.settings.get("preferences").get("hide_ring"))}

    def limit(self) -> str:
        """听得见，可是还不能照着做：差在哪。都齐了是空串（“在听”和“会动手”是两回事，得让他看得出来）。"""
        if self.mic_problem and not self.muted:
            return self.mic_problem
        if not self._is_direct_mode():
            return "" if self.listeners else "听得到，还没有程序来接活"
        if not self._direct_brain_alive() and not self.listeners.get(DIRECT_AGENT):
            return "听得到，动手的部分没在运行"
        why, until = getattr(self, "_cloud", ("", 0.0))      # 大脑报来的；它和这边各问各的，哪边先碰到都算
        if why := why if not 0 < until < time.time() else "":
            return why
        if why := quota.status():
            return why
        at, was = getattr(self, "_limit", (-1e9, ""))
        if time.monotonic() - at < 5.0:
            return was
        why = ""
        try:
            ep = self.settings.endpoint_for("chat")
            bad = getattr(self, "_unfit", None)
            if not (ep.get("base_url") and ep.get("model") and (ep.get("api_key") or ep.get("auth") == "none")):
                why = "" if first_run.later(self.settings) and not getattr(self.settings, "load_error", "") else "设置文件坏了，密钥要重新填一下" if getattr(self.settings, "load_error", "") else "听得到，还没接模型：只会做简单的事"
            elif bad and bad == (ep.get("base_url"), ep.get("model")):
                why = first_run.UNFIT
            elif sys.platform == "darwin" and not getattr(self.a, "no_mic", False):
                got = first_run.permissions()
                why = "听得到，还不能替你点和打字：差“辅助功能”" if not got.get("ax", True) else "听得到，还看不见屏幕：差“屏幕录制”" if not got.get("screen", True) else ""
        except Exception:  # noqa: BLE001 —— 查不出来就不乱说
            why = ""
        self._limit = (time.monotonic(), why)
        return why

    def quota_changed(self) -> None:
        """这边问模型时发现额度没了、或者又有了：显示跟着变；有了也告诉大脑，它不用等到下回放行。"""
        if quota.status():
            self.emit_state()
        else:
            self.quota_back()

    def quota_back(self) -> None:
        self._cloud = ("", 0.0)
        quota.clear()
        self.emit("cloud_ok")
        self.emit_state()

    def emit_state(self):
        self.emit("state", **self.state())

    def exam_model(self) -> None:
        """直连模式：看看现在用的型号能不能看图（配置里直接改的、切换来的也算）。考过的记一个月，不重考；没连上的不下结论。"""
        ep = dict(self.settings.endpoint_for("chat"))
        if not self.settings.persist or self.settings.get("brain_mode") != "direct" or ep.get("wire_format") == "custom_http" \
                or not (ep.get("base_url") and ep.get("model") and (ep.get("api_key") or ep.get("auth") == "none")):
            return
        path, who = where.DATA / "model-exam.json", (ep["base_url"], ep["model"])

        def go():
            try:
                old = json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                old = {}
            was = old.get("|".join(who)) or {}
            fit = was.get("fit") if time.time() - float(was.get("at") or 0) < 30 * 86400 else None
            if fit is None:
                e = first_run.exam(ep, self.settings_transport)
                if not e["ok"] and not e["unfit"]:
                    return
                fit = e["ok"]
                with contextlib.suppress(OSError):
                    path.write_text(json.dumps({**old, "|".join(who): {"fit": fit, "at": time.time()}}, ensure_ascii=False), "utf-8")
            self._unfit = None if fit else who
            self._limit = (-1e9, "")
            if not fit:
                print(f"{who[1]}：{first_run.UNFIT}", flush=True)
                self.emit_state()
        threading.Thread(target=go, name="exam-model", daemon=True).start()

    def restart_brain(self) -> None:
        """换了模型或密钥：大脑只在启动时读一次，重开它才用得上。没在跑就不用管。"""
        proc = getattr(self, "_brain_process", None)
        if self.settings.get("brain_mode") != "direct" or proc is None or proc.poll() is not None:
            return
        quota.clear()
        self.exam_model()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        self._brain_process = None
        with self.lock:
            gone = self.listeners.get(DIRECT_AGENT, 0)
        for _ in range(gone):         # 它留下的那次“等用户说话”还挂着，会把下一句话吞掉：叫它散了
            self._direct_utter.put((time.time(), None))
        self.set_brain_mode("direct")

    def set_brain_mode(self, value):
        if value not in ("direct", "external"):
            raise SettingsError("brain_mode 必须是 direct 或 external")
        proc = getattr(self, "_brain_process", None)
        if value == "direct" and (proc is None or proc.poll() is not None):
            kwargs = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "fast_chat.py"),
                                     "--agent", "CangjieVoice", "--url", f"http://127.0.0.1:{getattr(self.a, 'port', 0) or 8765}"],
                                    env={**os.environ, "AV_CHILD": "1"}, **kwargs)
            self._brain_process, self._cloud = proc, ("", 0.0)      # 换了密钥、型号也走这里：有没有额度重新算
            quota.clear()
        elif value == "external" and proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            self._brain_process = None
            self.crew = []      # 它派的活跟着它一起停了
        self.settings.update({"brain_mode": value})
        if value == "external":
            while True:
                try:
                    self._direct_utter.get_nowait()
                except queue.Empty:
                    break
        self.emit_state()

    def watch_brain(self) -> None:
        """大脑自己没了（不是我关的，也不是他说了再见）：补开一个，告诉他刚才那件没办完。"""
        died: list = []
        while True:
            time.sleep(1.0)
            proc = getattr(self, "_brain_process", None)
            if proc is None or not proc.poll():
                continue
            time.sleep(0.5)
            if self._brain_process is not proc:      # 正在换模型、切模式
                continue
            print(f"大脑意外退出：{proc.returncode}", flush=True)
            self._brain_process = None
            with self.lock:
                gone = self.listeners.get(DIRECT_AGENT, 0)
            for _ in range(gone):      # 它留下的那次“等用户说话”会把下一句吞掉
                self._direct_utter.put((time.time(), None))
            self.emit_state()
            died = [t for t in died if time.monotonic() - t < 60] + [time.monotonic()]
            if len(died) > 3:
                self.emit("mic_error", text="动手的部分一直起不来，把我退出再打开试试。")
                died = []
                continue      # 不再硬开；换了模型或模式会另开一个，照样接着看着
            try:
                self.set_brain_mode("direct")
            except Exception as e:  # noqa: BLE001
                print(f"补开大脑没成：{e!r}", flush=True)
                continue
            self.say_async(DIRECT_AGENT, "我刚才断了一下，没办完的那件你再说一遍。")

    # ---------- 麦克风 ----------
    mic_problem = ""      # 听不见的原因；空串 = 正常
    mic_at = 0.0          # 最近一次开麦克风或收到声音

    def _mic_trouble(self, why: str) -> None:
        if why != self.mic_problem:
            self.mic_problem = why
            self.emit("mic_error", text=why or "麦克风好了，说吧。", guide=first_run.FLOW.here())
            self.emit_state()

    def _audio_reset(self) -> None:
        """声音设备拔了、换了：系统的设备表只在启动时读一次，得全关掉重来。"""
        with self.mic_lock:
            mic, self.mic_stream = getattr(self, "mic_stream", None), None
            for s in (mic, getattr(self.player, "stream", None)):
                with contextlib.suppress(Exception):
                    if s is not None:
                        s.close()
            with contextlib.suppress(Exception):
                sd._terminate()
                sd._initialize()
            if hasattr(self.player, "reopen") and not self.a.out:
                self.player.reopen()
        self._mic_on()

    def mic_loop(self):
        q: queue.Queue = queue.Queue()
        done = threading.Event()
        if self.a.wav:
            threading.Thread(target=wav_source, args=(self.a.wav, q, done), daemon=True).start()
        else:
            self.mic_q = q
            self._mic_on()
        self.start_asr_worker()
        quiet, wait, heard = 0, 4.0, False
        while True:
            try:
                chunk = q.get(timeout=1.0)
            except queue.Empty:
                if not self.a.wav and (not self.muted or self.ptt_buf is not None) and time.monotonic() - self.mic_at > wait:
                    if not self.mic_problem:
                        self._mic_trouble("麦克风断开了，我在等它接回来。先打字也行。")
                    if self.player.busy(0):      # 重开要连喇叭一起关：先让它把话说完
                        continue
                    self._audio_reset()
                    heard = False
                    self.mic_at, wait = time.monotonic(), min(30.0, wait * 1.5)
                continue
            self.mic_at, wait = time.monotonic(), 4.0
            quiet = 0 if chunk.any() else quiet + len(chunk)      # 没给权限时系统照样来声音，只是全是 0
            heard = heard or not quiet
            if quiet > engine.SR * (SILENT_S if heard else 3):      # 带降噪的麦克风，没人说话时就是全 0：出过声的多等一会儿，别人家一停口就说坏了
                self._mic_trouble("麦克风一点声音都没有。看看它是不是静音了，或者系统设置里没允许我用。")
            elif not quiet:
                self._mic_trouble("")
            try:
                self.process_chunk(chunk)
            except Exception:  # noqa: BLE001 一块没处理好，不能从此听不见
                traceback.print_exc()

    # ---------- 收音开关 ----------
    def _mic_power(self) -> None:
        """收音关着就真的把麦克风放掉（系统的麦克风指示灯会灭），打开时再接上。按住说话时临时接上。"""
        q = getattr(self, "mic_q", None)
        if q is None:
            return
        with self.mic_lock:
            want, stream = not self.muted or self.ptt_buf is not None, getattr(self, "mic_stream", None)
            if want == (stream is not None):
                return
            if stream is not None:
                self.mic_stream = None
                stream.close()
                self._hear_computer(False)
                return
            # 必须保留引用，否则流对象被回收后麦克风会静默停止
            stream = sd.InputStream(samplerate=engine.SR, channels=1, dtype="float32", blocksize=512,
                                    device=self.a.mic, callback=lambda d, *_: q.put(d[:, 0].copy()))
            try:
                stream.start()
            except Exception:
                stream.close()
                raise
            self.mic_stream, self.mic_at = stream, time.monotonic()
            self._hear_computer(True)

    def _hear_computer(self, on: bool) -> None:
        """跟着麦克风开关：收音关了，电脑放的声音也不拿。"""
        if hasattr(self.aec, "listen"):
            self.aec.listen(on and (self._wants_computer() or self.ear.on) and flag(os.environ.get("AV_LOOPBACK"), True))      # 设置里和环境变量，关了哪个都算关

    def hear_app(self, pid) -> dict:
        """大脑办的活要听着一个窗口（ear.py）：只听这个进程的，0 是不听了；返回刚听到的几句。收音关着就什么都不听。"""
        why = ("他把收音关了" if self.muted else "设置里“电脑放的声音，不当成有人说话”没开" if self._sound_not_allowed()
               else "对照电脑声音的功能关掉了" if not flag(os.environ.get("AV_LOOPBACK"), True)
               else "" if str(getattr(getattr(self, "rec", None), "name", "local_")).startswith("local_") else "识别用的是云端的，窗口里的声音不往外送")
        return {"ok": True, **self.ear.aim(0 if why or type(pid) is not int else max(0, pid)), **({"why": why} if why else {})}

    def _sound_not_allowed(self) -> bool:
        """Mac 上录电脑放的声音要他点过头：那个开关没开，就一点都不录。"""
        return sys.platform == "darwin" and not self._wants_computer()

    def _ear_changed(self) -> None:
        """听着窗口时，麦克风这边一直对照电脑放的声音：窗口里的话不当成他说的，他说的照样听得到。听完了照设置里的来。"""
        with self.mic_lock:
            self._hear_computer(getattr(self, "mic_stream", None) is not None)

    def recognize_window(self, seg: np.ndarray) -> str:
        """窗口里说的一句：他的话先认，这个等着。不进他说话排的那条队，也就不会被当成口令。"""
        end = time.monotonic() + 5.0
        while self.asr_q.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.02)
        return self.recognize(seg)

    def _wants_computer(self) -> bool:
        """设置里的开关。没设过：Mac 上算关着（系统要问一次能不能录），别的系统算开着。"""
        want = self.settings.get("preferences").get("ignore_playback")
        return sys.platform != "darwin" if want is None else want

    def _ask_mac_sound(self) -> None:
        """Mac 上用户刚打开这个开关：系统这时候问他一次。答应了马上用上；没答应就跟没开一样。"""
        import macloop
        try:
            macloop.ask()
        except Exception as e:  # noqa: BLE001 问不成就当没有
            print(f"没问成能不能录系统声音：{e!r}", flush=True)
        finally:
            self.asking_sound = False
        with self.mic_lock:
            self._hear_computer(False)
            self._hear_computer(getattr(self, "mic_stream", None) is not None)

    def _mac_sound(self) -> str:
        """给设置页看的：Mac 上开了这个开关以后，录不录得到。别的情况是空的。"""
        if sys.platform != "darwin" or not self._wants_computer():
            return ""
        import macloop
        return "asking" if getattr(self, "asking_sound", False) else macloop.state()

    def _only_computer(self, start: int, end: int) -> bool:
        """这一段（ring 里的位置）是不是只有电脑放的声音，没有人在说话。"""
        return hasattr(self.aec, "only_playback") and self.aec.only_playback(self.ring.total - start, self.ring.total - end)

    def _mic_on(self) -> None:
        try:
            self._mic_power()
        except Exception as e:  # noqa: BLE001 没有麦克风、没给权限
            print(f"麦克风没打开：{e!r}", flush=True)
            self._mic_trouble("麦克风没打开。看看插好没有、是不是别的软件占着，或者系统设置里没允许我用。")

    def set_listening(self, on: bool, rested: bool = False) -> None:
        """开 / 关收音。关了以后什么都听不到，也就不会接话；记住这个选择，下次打开还是这样。
        rested：没人叫它才自己关的，不是他选的，不记：下次打开照样在听。"""
        self.rested = rested and not on
        self._cancel_think_ack()
        if on and self.muted:
            self.gate.opened()      # 刚打开：他多半会先试一句“听得到吗”
        if on:
            self.used_at = time.monotonic()
        self.muted = not on
        if self.muted:
            self.ear.aim(0)
        self.voice_hot = self.user_speaking = False
        self.early_start = self.early_job = self.short = None
        if getattr(self.player, "paused", False):
            self.player.resume()
        self._mic_on()
        self._save_volume()

    def process_chunk(self, chunk: np.ndarray, now: float | None = None):
        """处理一块麦克风采样：回声消除 → 环形缓冲 → VAD → 插话探测/整句识别都只“投递”给 ASR 线程，绝不在这里解码。"""
        if self.aec:
            self.aec.far_cap(engine.SR // 2)
            chunk = self.aec.near(chunk)
            if not len(chunk):
                return
        if self.muted or self.ptt_buf is not None or self.mode == "ptt":
            self.voice_hot = self.user_speaking = False
            if self.player is not None and self.player.paused:
                self.player.resume()
        if self.muted and self.ptt_buf is None:
            return
        now = time.perf_counter() if now is None else now
        if now - self.level_t > 0.1:  # 音量给悬浮窗做动画
            self.level_t = now
            self.emit("level", rms=round(float(np.sqrt(np.mean(chunk ** 2))), 4))
        if self.ptt_buf is not None:  # 按住说话中：只录音，松开后整段识别
            self.ptt_buf.append(chunk)
            return
        if self.mode == "ptt":
            return
        speaking = self.player.busy() and not self.a.out
        if speaking and not self.full_duplex:
            return  # 半双工（关了回声消除时）：agent 说话时不听，避免把它自己的声音当输入
        self.ring.write(chunk)
        self.vad.hold = speaking
        self.vad.accept_waveform(chunk)
        speech = self.vad.is_speech_detected()
        if speech and not self.user_speaking and (not self.selective() or self.gate.engaged()):
            self.emit("hear", stage="speech")   # 大脑借这段时间先连好模型服务。没在跟它打交道时先不动，听出是对它说的再说
        self.user_speaking = bool(speech)
        if speech:
            self._cancel_think_ack()
            if not self.speaking_agent and self.player.busy(0):
                self.player.stop()
        if speech and (self.listeners or self._direct_brain_alive() or time.time() - self.last_listen < ACTIVE_WINDOW or self.ducker.config.idle):
            self.ducker.touch("user_vad", ttl_s=0.2)
        self._hush(chunk, speaking, now)
        self.speech_run = self.speech_run + len(chunk) if speaking and speech else 0
        if (self.full_duplex and speaking and not self.interrupt.is_set() and self.speech_run > engine.SR * BARGE_WINDOW
                and time.time() - self.say_start > BARGE_DELAY):
            win = self.ring.last(min(self.speech_run, int(engine.SR * 0.25)))
            win_rms = float(np.sqrt(np.mean(win ** 2))) if len(win) else 0.0
            if self.aec is not None and win_rms >= max(BARGE_RMS, self._own_voice(now)):
                if self.barge_vad is None:
                    self.trigger_interrupt("vad")
                elif not self.player.paused:
                    self._pause_for_user(now)      # 先闭嘴再确认：闭嘴以后还听得到，才是真的有人在说
            elif now - self.last_check > BARGE_POLL:
                self.last_check = now
                self.submit_probe(self.ring.last(min(self.speech_run, int(engine.SR * PROBE_MAX_S))))
        pre = int(engine.SR * PRE_ROLL_S)
        if self.early_vad is not None:
            self._recognize_early(chunk, pre, speaking)
        while not self.vad.empty():
            seg = np.asarray(self.vad.front.samples, np.float32)
            start = self.vad.front.start
            self.vad.pop()
            early, end = self.early_job, start + len(seg)
            self.early_start = self.early_job = None
            if self._only_computer(start, end):
                self.emit("ignored", why="playback")
                continue
            pre_from = max(start - pre, self.ring.oldest)
            if pre_from < start:
                seg = np.concatenate([self.ring.read(pre_from, start), seg])
            same = early is not None and abs(early["start"] - start) <= EARLY_SLACK and abs(early["end"] - end) <= EARLY_SLACK
            self.submit_segment(seg, engine.MIN_SILENCE, early if same else None)
        if self.short and self.ring.total - self.short[1] >= engine.SR * engine.MIN_SILENCE:
            start, end = self.short
            self.short = None
            if not self._only_computer(start, end):
                self.start_asr_worker()
                self.asr_q.put((1, next(self.asr_seq), ("short", self.ring.read(start - pre, end), end - start, time.perf_counter() - engine.MIN_SILENCE)))

    def _hush(self, chunk: np.ndarray, speaking: bool, now: float):
        """正说着，一听到有人开口就先闭嘴（暂停）。闭嘴后没有回声了，还听得到人声就是真插话；只是咳一声、碰一下，就接着说。"""
        if self.barge_vad is None:
            return
        self.barge_vad.accept_waveform(chunk)
        while not self.barge_vad.empty():
            self.barge_vad.pop()
        near = self.ring.last(int(engine.SR * 0.1))
        rms = float(np.sqrt(np.mean(near ** 2))) if len(near) else 0.0
        hot = bool(self.barge_vad.is_speech_detected())
        self.voice_hot = hot and rms >= max(BARGE_RMS, 0.0 if self.player.paused else self._own_voice(now))
        if self.voice_hot:
            self.hot_at = now
        if self.player.paused:      # 这时候自己没出声：还有动静，就只能是他
            if self.voice_hot and now - self.hushed_at >= HUSH_CONFIRM and self.speaking_agent and not self.interrupt.is_set():
                self.trigger_interrupt("vad")
            elif (not self.voice_hot and now - max(self.hot_at, self.hushed_at) >= HUSH_RESUME and not self.user_speaking
                    and self.vad.empty() and not self.asr_q.unfinished_tasks):
                self.resumed_at = now
                self.false_stops += 1
                self.player.resume()
            return
        need = BARGE_RMS if now - self.resumed_at < HUSH_AGAIN else HUSH_RMS
        need = max(need, self._own_voice(now) * (1 + 0.6 * self.false_stops))      # 这句里停错过，就要更响才再停
        far = max((r for t, r in list(self.far_rms) if now - t < 0.4), default=0.0)
        if speaking and far > 0.01:
            self.leaks.append(rms / far)
        if hot and rms >= need and speaking and self.full_duplex and self.speaking_agent and not self.interrupt.is_set():
            self._pause_for_user(now)

    def _pause_for_user(self, now: float):
        self.player.pause()
        self.hushed_at = now
        self.emit("hush")

    def _yield_to_user(self, text: str) -> bool:
        """要开口时他正在说：等他说完。等到了新的话，手上这句就过时了，返回 False（不念）。"""
        def talking():
            return not self.muted and self.ptt_buf is None and (self.user_speaking or self.voice_hot)
        if not talking():
            return True
        n, end = self.words_n, time.monotonic() + YIELD_MAX
        self._synth_ahead(text)      # 等的时候先合成好，他一停就能接上
        while talking() and time.monotonic() < end:
            time.sleep(0.02)
        end = time.monotonic() + 1.0
        while self.asr_q.unfinished_tasks and self.words_n == n and time.monotonic() < end:
            time.sleep(0.02)
        return self.words_n == n

    def _recognize_early(self, chunk: np.ndarray, pre: int, speaking: bool):
        """停顿 EARLY_SILENCE 秒就把“到目前为止的这句”先识别一遍；真说完了直接用结果，没说完就作废，不影响断句。"""
        self.early_vad.hold = speaking
        self.early_vad.accept_waveform(chunk)
        if speaking or self.user_speaking:      # 后面接着说了：不是单独一声
            self.short = None
        while not self.early_vad.empty():
            start, n = self.early_vad.front.start, len(self.early_vad.front.samples)
            self.early_vad.pop()
            if not self.user_speaking and self.vad.empty():      # 主断句没当成一句话
                self.short = None if speaking else (start, start + n)
                continue
            if self.early_start is None or self.early_start < self.ring.oldest:
                self.early_start = start
            if speaking or not self.asr_q.empty() or self._only_computer(self.early_start, start + n):
                self.early_job = None  # 正在播报（可能是回声）或识别忙不过来：不抢算力
                continue
            job = {"start": self.early_start, "end": start + n, "text": None, "done": threading.Event()}
            self.early_job = job
            if not self.selective():
                self.emit("hear", stage="pause")    # 停顿了、多半说完了：大脑先看一眼屏幕
            self.start_asr_worker()
            self.asr_q.put((2, next(self.asr_seq), ("early", self.ring.read(self.early_start - pre, job["end"]), job)))

    # ---------- ASR 工作线程 ----------
    def start_asr_worker(self):
        with self.lock:
            if self.asr_worker is None or not self.asr_worker.is_alive():
                self.asr_worker = threading.Thread(target=self._asr_loop, name="asr", daemon=True)
                self.asr_worker.start()

    def submit_probe(self, samples: np.ndarray):
        """插话探测：同一时间只排一个（优先级高于整句识别），跟不上就跳过这次。"""
        if self.probe_pending:
            return
        self.probe_pending = True
        self.start_asr_worker()
        self.asr_q.put((0, next(self.asr_seq), ("probe", samples, self.say_start)))

    def submit_segment(self, seg: np.ndarray, waited: float, early: dict | None = None, sure: bool = False):
        """sure：按住说话录的，一定是对它说的，不用再判断。"""
        self.start_asr_worker()
        self.asr_q.put((1, next(self.asr_seq), ("seg", seg, waited, time.perf_counter() - waited, early, sure)))

    def _asr_loop(self):
        while True:
            _, _, job = self.asr_q.get()
            try:
                self.run_asr_job(job)
            except Exception as e:  # 一次识别失败不能让线程退出
                self.asr_errors += 1
                print(f"识别出错：{e!r}", flush=True)
            finally:
                self.asr_q.task_done()

    def run_asr_job(self, job):
        if job[0] == "probe":
            self.probe_pending = False
            self.handle_probe(job[1], job[2])
        elif job[0] == "early":
            if job[2] is self.early_job:  # 已经又接着说了：这份作废，不白算
                job[2]["text"] = self.recognize(job[1])
                job[2]["done"].set()
                heard = self.known_names(job[2]["text"])
                fresh = job[2] is self.early_job and self.meaningful(heard) and not self.looks_like_noise(heard)
                if fresh and self.selective() and not self.taking_notes():
                    v = self.gate.judge(heard, peek=True)
                    fresh, heard = v.ok and v.why not in ("hello", "away", "name-me") and not attention.sent_away(v.text) and not callname.parse(v.text, True), v.text      # 打招呼、让它别吵，在本机就回了，不用惊动大脑
                    if fresh:                    # 是对电脑说的，大脑这才开始准备
                        if not self.gate.engaged():
                            self.emit("hear", stage="speech")
                        self.emit("hear", stage="pause")
                if fresh and self._direct_routing_active():
                    self.emit("hear", stage="guess", text=heard)      # 多半就是这句了：大脑可以先算着
                self.voices.ahead(job[1], job[2]["text"], fresh, self.gate)      # 趁还没断句，先听是谁说的
                if fresh and careful.ask(heard):
                    self._clear = (job[2]["text"], self.heard_well(job[1]))
        elif job[0] == "short":
            text = self.recognize(job[1])
            if self.short_word(job[1], job[2], text):
                self.got_speech(job[1], engine.MIN_SILENCE, ended_at=job[3], ready=text)
        else:
            early = job[4] if len(job) > 4 else None
            ready = early["text"] if early is not None and early["done"].is_set() else None
            self.got_speech(job[1], job[2], ended_at=job[3], ready=ready, sure=len(job) > 5 and job[5])

    def short_word(self, seg: np.ndarray, n: int, text: str) -> bool:
        """不到 0.25 秒的一声（seg 的最后 n 个点）是不是一个词。清嗓子、椅子响、远处的人说半个字也这么短，所以要：够响、每个字都听得准、
        不带热词听也是这几个字、不是“嗯啊”；会丢东西的（关、删、发）这么短一律不收，再说一遍就是了。"""
        words = re.sub(r"[\W_]", "", text)
        if not SHORT_WORD.fullmatch(words) or careful.ask(text) or float(np.sqrt(np.mean(seg[-n:] ** 2))) < SHORT_RMS:
            return False
        if not hasattr(getattr(self, "rec", None), "_hear"):
            return False
        with self.rec_lock:
            r = self.rec._hear(np.asarray(seg, np.float32), engine.SR, "")
        got = asr_context.doubts(r.tokens, r.ys_log_probs)
        return "".join(c for c, _ in got) == words and min(p for _, p in got) > SHORT_SURE

    def heard_well(self, seg) -> bool:
        """“关、退、删、发”那个字听准了没有。不带热词再听一遍（八九十毫秒，只有会丢东西的那几句才听）：旁人一句“管道了没”听成“关掉了没”，把握只有平常的几分之一。"""
        if not hasattr(getattr(self, "rec", None), "_hear"):
            return True
        try:
            with self.rec_lock:
                r = self.rec._hear(np.asarray(seg, np.float32), engine.SR, "")
            got = [p for c, p in asr_context.doubts(r.tokens, r.ys_log_probs) if c in "关退删清卸发"]
        except Exception as e:  # noqa: BLE001 —— 看不出把握就照老样子办
            print(f"没看出听得准不准：{type(e).__name__}", flush=True)
            return True
        return not got or min(got) > UNCLEAR

    def computer_sounds(self) -> bool:
        """电脑正在放别的声音（助手自己的不算）。对照着听的时候直接知道；没开的（Mac 平常不开）当场问一声系统，最多等 0.2 秒。"""
        if getattr(self.aec, "live", False):
            return self.aec.others > 0
        if self.speaking_agent or time.time() - self.say_end < 1.0:      # 在响的多半是它自己（Windows 上分不出来）
            return False
        return careful.playing(self._levels)

    def odd(self, text: str, why: str, crowd: bool, used: bool = False, seg=None, ready: str | None = None) -> str:
        """这句有哪儿不对劲：不像在用的人说的、电脑正放着声音、关键的字没听准、刚有人在旁边聊天、是从长句里抠出来的。没有就是空串。"""
        called = why == "called"
        voice = self.voices.last.get("kind", "") if self.voices.on else ""
        clear = True if seg is None else self._clear[1] if ready is not None and self._clear[0] == ready else self.heard_well(seg)
        return careful.doubts(text, called=called, near=why in ("answer", "follow", "again", "rest", "name") or used, crowd=crowd, voice="stranger" if voice == "other" else voice,
                              sound=not called and voice != "known" and self.computer_sounds(), heard=clear)

    def known_names(self, text: str) -> str:
        """登记过、学到过的名字：听错的写法换回来，字不一样但读音对得上的也换。"""
        words = self.settings.get("hotwords")
        if not text:
            return ""
        text = names.said_address(text, words or {}, names.pinyin())      # 念出来的网址：“西雅亚点 C N”
        if not words:
            return text
        # 屏幕上的名字不在这里换：到了这一步只剩文字，不知道哪个字没听准。识别器那边看着把握换过了（asr_context.settle）
        text = names.swap_object(text, words, names.common_word)
        firm = {k: v for k, v in words.items() if k == v or not names.loose(k, names.common_word)}
        return names.apply(settings_store.apply_hotwords(text, firm), words, names.pinyin(), names.common_word, leave=self.screen_words)

    def swaps_in(self, text: str) -> list:
        """交给大脑的这句里，哪几个名字不是识别器原样写的（见 asr_context.swapped）：发送、删除之前它要先问一句。"""
        got = [s for t, ss in self.swaps if t in text for s in ss]
        self.swaps = tuple(x for x in self.swaps if x[0] not in text)
        return got

    def learn_name(self, v: dict) -> dict:
        """大脑学到一个名字：{"heard": 听成的, "word": 正确的}；{"forget": 名字} 是忘掉。存进配置的 hotwords，设置页看得到。"""
        self.settings.catch_up()      # “av hotword add” 是另一个进程加的：接着它的改
        words = self.settings.get("hotwords")
        wrong, word, forget = (str(v.get(k) or "").strip() for k in ("heard", "word", "forget"))
        new = words
        if forget:
            new = {k: x for k, x in words.items() if names.plain(forget) not in (names.plain(k), names.plain(x))}
        elif word:
            if len(word) > names.MAX_WORD or len(wrong) > names.MAX_WORD or re.search(r"[=\n]", word + wrong) or not names.plain(word) or SECRET.search(word):
                return {"error": "这个不能当名字记"}
            new = names.merge(words, wrong, word, names.common_word)
        if new != words:
            try:
                self.settings.update({"hotwords": new})
            except (SettingsError, OSError) as exc:
                return {"error": str(exc)}
        return {"ok": True, "words": new, "changed": new != words}

    def recognize(self, samples: np.ndarray) -> str:
        """识别一段声音；用户登记的热词、刚聊过的词和屏幕上的名字一起交给识别器参考。"""
        near: tuple = ()
        with self.rec_lock:
            if hasattr(self.rec, "set_name"):
                self.rec.set_name(callname.current())
            if hasattr(self.rec, "set_words"):
                said = self.talk.words(time.monotonic()) if self.talk else ()
                own = tuple((self.settings.get("hotwords") or {}).values())
                near = (*own, *said, *self.screen_words)
                self.rec.set_words(near, own=own)
                if hasattr(self.rec, "set_more"):
                    self.rec.set_more(wordbook.words(self.settings.get("word_packs")), wordbook.command)
            text = engine.transcribe(self.rec, samples)
            raw = getattr(self.rec, "raw", "")
            if raw and isinstance(raw, str):
                self.raws = {**dict([*self.raws.items()][-7:]), text: (raw, near)}
            return text

    def handle_probe(self, samples: np.ndarray, say_start: float):
        if self.interrupt.is_set() or not self.speaking_agent or say_start != self.say_start:
            return  # 已经打断过 / 这句已经说完 / 已经换了一句
        with self.rec_lock:
            probe = engine.transcribe(self.rec, samples)
        if not probe:
            return
        if self.quick_stop_hit(probe) or (self.meaningful(probe) and not self.is_echo(probe)):
            self.trigger_interrupt(probe)

    # ---------- AI 实时拟人承接（防冷场） ----------
    def _cancel_think_ack(self):
        with self._ack_lock:
            self._ack_seq += 1
            ev, self._ack_cancel = self._ack_cancel, None
        if ev is not None:
            ev.set()

    def _ack_conf(self) -> dict | None:
        """当前承接参数；关闭时返回 None。环境变量 AV_THINK_ACK=0 关闭、AV_THINK_ACK_S 覆盖延迟。"""
        if not flag(os.environ.get("AV_THINK_ACK"), True):
            return None
        cfg = self.settings.get("smart_ack")
        if not cfg.get("enabled", True):
            return None
        delay = float(cfg.get("delay_s", THINK_ACK_S))
        if (os.environ.get("AV_THINK_ACK_S") or "").strip():
            delay = env_float("AV_THINK_ACK_S", delay, 0.2, 15.0)
        return {"delay": delay, "timeout": float(cfg.get("timeout_s", 1.8)), "ai": bool(cfg.get("ai_enabled", True))}

    def _arm_think_ack(self, agent: str, text: str):
        """listen() 交付用户话的瞬间调用：立刻在后台并行生成承接，本函数零等待返回。"""
        if self._direct_routing_active():
            return
        conf = self._ack_conf()
        if conf is None:
            return
        if self.voice is None or self.player is None or self.muted:
            return
        if len((text or "").strip()) < 4:
            return
        ev = threading.Event()
        with self._ack_lock:
            self._ack_seq += 1
            seq = self._ack_seq
            old, self._ack_cancel = self._ack_cancel, ev
        if old is not None:
            old.set()
        threading.Thread(target=self._think_ack_worker, args=(seq, ev, agent, text, conf), name="smart-ack",
                         daemon=True).start()

    def _ack_blocked(self, seq: int, ev: threading.Event) -> bool:
        return (ev.is_set() or seq != self._ack_seq or self.muted or bool(self.speaking_agent)
                or getattr(self, "user_speaking", False) or self.interrupt.is_set() or self.voice is None or self.player is None)

    def _think_ack_worker(self, seq: int, ev: threading.Event, agent: str, text: str, conf: dict):
        t0 = time.monotonic()
        box: dict = {}
        done = threading.Event()

        def gen():
            try:
                if conf["ai"]:
                    box["r"] = self.smart_ack.generate(text, timeout_s=conf["timeout"])
                else:
                    box["r"] = (self.smart_ack.fallback(text), "fallback")
                if not ev.is_set():  # 等待期间先把音频合成好，到点 0ms 出声
                    box["x"] = self._synth_piece(box["r"][0])
            except Exception as e:  # noqa: BLE001 - 承接失败绝不影响主流程
                box["err"] = e
            finally:
                done.set()

        threading.Thread(target=gen, name="smart-ack-gen", daemon=True).start()
        if ev.wait(conf["delay"]):  # agent 在 delay 内开口 / 用户插话 / 静音：取消
            return
        hard = t0 + max(conf["delay"], conf["timeout"]) + ACK_SYNTH_MARGIN
        while not done.is_set():
            left = hard - time.monotonic()
            if left <= 0:
                break
            if ev.wait(min(0.03, left)):
                return
        if self._ack_blocked(seq, ev):
            return
        r, x = box.get("r"), box.get("x")
        if r is None:  # 超时仍未返回：话题本地兜底
            r, x = (self.smart_ack.fallback(text), "fallback"), None
        phrase, source = r
        if x is None:
            try:
                x = self._synth_piece(phrase)
            except Exception:
                return
        if self.player.busy(0):
            return
        with self._ack_lock:  # say()/打断/静音都会先拿这把锁取消：这里检查通过后才推送，绝不抢话
            if self._ack_blocked(seq, ev):
                return
            self.player.push(x)
        self.emit("backchannel", agent=agent, text=phrase, source=source)

    # ---------- 本地配置后台 ----------
    def settings_payload(self) -> dict:
        pub = self.settings.public_dict()
        pub["preferences"] = {**pub["preferences"], "volume": round(self.volume, 2)}
        duck = self.ducker.status()
        if pub["preferences"].get("media_duck_mode") is None:
            pub["preferences"]["media_duck_mode"] = duck.get("mode") if duck.get("enabled") else "off"
        if pub["preferences"].get("media_duck_level") is None:
            pub["preferences"]["media_duck_level"] = duck.get("level")
        if pub["preferences"].get("history_keep_days") is None and self.housekeeper is not None:
            pub["preferences"]["history_keep_days"] = self.housekeeper.history_keep_days
        pub["preferences"]["ignore_playback"] = self._wants_computer()
        ep = self.smart_ack.endpoint() or settings_store.resolve_chat_endpoint(
            self.settings, env={}, opencode_cfg=False)
        found = agents.installed()
        return {
            "settings": pub,
            "presets": copy.deepcopy(settings_store.PROVIDER_PRESETS),
            "wire_formats": list(settings_store.WIRE_FORMATS),
            "word_packs": wordbook.listed(),
            "config_path": str(self.settings.path) if self.settings.path else "",
            "persist": self.settings.persist,
            "load_error": self.settings.load_error,
            "agents": [{"name": k.name, "good": k.good, "here": k.id in found} for k in agents.KINDS],
            "status": {**self.state(), "chat_endpoint": settings_store.public_endpoint(ep),
                       "smart_ack": {"ai_available": self.smart_ack.ai_available(),
                                     "last_phrase": self.smart_ack.last_phrase,
                                     "last_source": self.smart_ack.last_source, "stats": dict(self.smart_ack.stats)},
                       "mac_sound": self._mac_sound(), "port": self.port},
        }

    def apply_settings(self, patch: dict) -> dict:
        """POST /api/settings：校验落盘后热更新运行状态（拟人承接每次读取最新配置，无需额外处理）。"""
        before = [self.settings.get(k) for k in settings_store.ENDPOINT_SECTIONS]
        wanted = self._wants_computer()
        name = callname.tidy(patch["preferences"].get("own_name")) if isinstance(patch.get("preferences"), dict) else ""
        if name == callname.DEFAULT:      # 改回仓颉，就是没改过
            patch = {**patch, "preferences": {**patch["preferences"], "own_name": None}}
        elif name and name != callname.current() and (why := callname.trouble(name)):
            raise SettingsError(why + "换一个吧。")
        hk, sent = self.housekeeper, patch.get("preferences")
        if hk is not None and not hk.said_so and isinstance(sent, dict) and str(sent.get("history_keep_days")) == str(hk.history_keep_days):
            patch = {**patch, "preferences": {k: v for k, v in sent.items() if k != "history_keep_days"}}      # 页面上填的那个默认天数原样带了回来：他改的是别的，不算他定过
        self.settings.update(patch)
        self._take_name()
        if before != [self.settings.get(k) for k in settings_store.ENDPOINT_SECTIONS]:
            self.restart_brain()
        prefs_patch = patch.get("preferences") if isinstance(patch.get("preferences"), dict) else {}
        prefs = self.settings.get("preferences")
        if "volume" in prefs_patch and prefs.get("volume") is not None:
            self.set_volume(prefs["volume"])
        if {"media_duck_mode", "media_duck_level"} & set(prefs_patch):
            duck = self._duck_patch(prefs)
            if duck:
                self.ducker.configure(duck)
        if "ignore_playback" in prefs_patch:
            with self.mic_lock:
                self._hear_computer(getattr(self, "mic_stream", None) is not None)
            if sys.platform == "darwin" and self._wants_computer() and not wanted and not getattr(self, "asking_sound", False):
                self.asking_sound = True
                threading.Thread(target=self._ask_mac_sound, name="ask-mac-sound", daemon=True).start()
        if "history_keep_days" in prefs_patch and prefs.get("history_keep_days") is not None \
                and self.housekeeper is not None:
            self.housekeeper.keep(prefs["history_keep_days"])
        self.emit_state()
        self.emit("settings", **self.settings.public_dict())
        return self.settings_payload()

    # ---------- 他给它起的名字 ----------
    def _take_name(self) -> None:
        callname.use(self.settings.get("preferences").get("own_name"))

    def naming(self, text: str, odd=None) -> str:
        """“以后你就叫小鱼”“你叫什么”“改回原来的名字”：当场办好，返回要回他的话；不是说它的名字就返回空串。
        odd()：这句有哪儿不对劲（旁边的人、电视里说的也会是“以后你就叫小鱼”），有就先问一句，他点了头才改。"""
        (at, before), self._rename = self._rename, (-1e9, "")
        if before and time.monotonic() - at < careful.WAIT_S:
            if careful.yes(text):
                text, odd = before, None
            elif careful.no(text):
                return "好，不改。"
        said = text.strip()
        n = attention.called(said) or (m.end() if (m := attention._PC_CALL.match(said)) else 0)
        if not n and (self.taking_notes() or not self._direct_routing_active() and self._active_listener()):
            return ""      # 正记着东西，或者在跟外部 agent 说话：没叫它，就是说给别人的
        said = said[n:]
        got, was = callname.parse(said, True, self.gate._asked_name()), callname.current()
        if got is None:
            self.renamed_at = time.monotonic() if re.search(r"重命名|改.{0,3}名|名字?改|改成", said) else self.renamed_at
            return ""
        what, name = got
        if what == "who":
            return f"我叫{was}。"
        if what == "wants":
            return f"好啊，{callname.ASK[5:]}"
        if what == "back" and not n and not re.search(r"你|仓颉", said) and time.monotonic() - self.renamed_at < 120:
            return ""      # 刚给文件改过名：“改回原来的名字”说的是它
        if name and name == was:
            return f"我就叫{was}呀。"
        if name and (why := callname.trouble(name)):
            return why if callname.reserved(name) else why + callname.ASK
        if odd is not None and not n and (name or was) and odd():
            self._rename = (time.monotonic(), text)
            return f"要给我改名叫{name}吗？" if name else "要改回仓颉这个名字吗？"
        try:
            self.apply_settings({"preferences": {"own_name": name or None}})
        except (SettingsError, OSError) as e:
            print(f"名字没存上：{type(e).__name__}", flush=True)
            return "名字没存上，你去设置页改一下试试。"
        callname.named()
        return f"好，以后我就叫{name}，叫一声我就在。" if name else "好，改回来了，还叫我仓颉。" if was else "我本来就叫仓颉。"

    def _resolve_settings_cfg(self, body: dict):
        """按表单优先 + 空的 / 掩码的密钥沿用已保存配置组装接入段（不含任何界面相关字样）。"""
        saved = self.settings.endpoint_for(str(body.get("target") or "chat"))
        cfg = dict(saved)
        for k in ("base_url", "model", "wire_format", "auth", "thinking"):
            v = body.get(k)
            if isinstance(v, str) and v.strip():
                cfg[k] = v.strip().rstrip("/") if k == "base_url" else v.strip()
        for k in ("extra_headers", "extra_body"):
            if k in body:
                cfg[k] = settings_store._as_dict(body[k], k)
        key = body.get("api_key")
        if isinstance(key, str) and key.strip() and settings_store.MASK not in key:
            cfg["api_key"] = key.strip()
        settings_store.leave_secrets(saved, cfg, key)
        if body.get("use_resolved") and not cfg.get("base_url"):
            ep = self.smart_ack.endpoint()
            if ep:
                cfg.update(ep)
        return cfg, saved

    def test_settings_connection(self, body: dict) -> dict:
        """POST /api/settings/test：表单里的值优先，空的 / 掩码的密钥沿用已保存的（结果一律脱敏）。"""
        try:
            cfg, saved = self._resolve_settings_cfg(body)
        except SettingsError as e:
            return {"ok": False, "latency_ms": 0.0, "reply": "", "error": str(e)}
        with quota.anyway():      # 他点了测试：没额度时也真去问一次，好了就全都恢复
            r = settings_store.test_connection(cfg, transport=self.settings_transport)
        if r["ok"] and all(cfg.get(k) == saved.get(k) for k in ("base_url", "api_key")) and "额度" in self.limit():
            self.quota_back()
        if body.get("look") and cfg.get("wire_format") != "custom_http" and (r["ok"] or r["error"].startswith("HTTP 4")):      # 要它看屏幕办事的：连得上还不够，得真能看图
            e = first_run.exam(cfg, self.settings_transport)
            r.update(ok=e["ok"], unfit=e["unfit"], error=e["error"] if e["unfit"] or r["ok"] else r["error"], look_ms=e["ms"])
        secrets = tuple(x for x in (str(cfg.get("api_key") or ""), str(saved.get("api_key") or "")) if x)
        return {k: (settings_store.redact(v, secrets) if isinstance(v, str) else v) for k, v in r.items()}

    def list_settings_models(self, body: dict) -> dict:
        """POST /api/settings/models：检测可用模型列表并按需校验当前模型（表单优先，结果一律脱敏）。"""
        try:
            cfg, saved = self._resolve_settings_cfg(body)
        except SettingsError as e:
            return {"ok": False, "error": str(e), "models": [], "count": 0, "current_model": "",
                    "current_in_list": None, "suggested_model": "", "warning": "", "verified": None,
                    "verify_reply": "", "latency_ms": 0.0, "base_url": "", "models_endpoint_supported": False}
        r = settings_store.list_models(cfg, transport=self.settings_transport,
                                       verify_current=bool(body.get("verify_current")))
        secrets = tuple(x for x in (str(cfg.get("api_key") or ""), str(saved.get("api_key") or "")) if x)
        out = {}
        for k, v in r.items():
            if isinstance(v, str):
                out[k] = settings_store.redact(v, secrets)
            elif isinstance(v, list):
                out[k] = [settings_store.redact(x, secrets) if isinstance(x, str) else x for x in v]
            else:
                out[k] = v
        return out

    def open_settings(self) -> str:
        return self.open_page("settings")

    def open_page(self, name: str) -> str:
        url = f"http://127.0.0.1:{self.port}/{name}"

        def _open():
            try:
                webbrowser.open(url, new=2)
            except Exception as e:  # noqa: BLE001
                print(f"打开网页失败：{type(e).__name__}", flush=True)

        threading.Thread(target=_open, name="open-settings", daemon=True).start()
        return url

    # ---------- 打断 ----------
    def _clear_say_queue(self):
        while True:
            try:
                self.say_queue.get_nowait()
            except queue.Empty:
                break
            with self.async_cv:
                self.async_pending = max(0, self.async_pending - 1)
                self.async_cv.notify_all()

    # ---------- 是不是对电脑说的 ----------
    def selective(self) -> bool:
        """要不要挑着听。接着外部 agent（Claude Code 等）对话时他说什么都是说给它听的，不挑。"""
        if self.settings.get("attention") != "requests" or (os.environ.get("AV_ATTENTION") or "").strip().lower() in ("everything", "all", "0", "off"):
            return False
        return self._direct_routing_active() or not (self.listeners or self.speaking_agent or self.say_waiting or time.time() - self.last_listen < ACTIVE_WINDOW)

    def for_me(self, text: str) -> str:
        """是对电脑说的就返回要办的话（去掉开头叫它的名字），不是就返回空串：不显示、不记录、不交给大脑。"""
        self.sent_off, self.judged = False, ("", False, False)      # judged：(门口凭什么放它进来的, 那会儿旁边是不是正聊着, 是不是正用着)
        if not self.selective():
            self.sent_off = self._sends_off(text) and self.gate.meant()
            return text
        if self.taking_notes():
            self.said_hello = False
            self.writing = (self.writing[0], time.monotonic())
            self.gate.took(text)
            self.quiet_turn = False
            return text
        crowd, used = self.gate.crowd(text), self.gate.in_use()      # 收下这句就会记成“刚用过”，得先看
        v = self.gate.judge(text)
        self.judged = (v.why, crowd, used)
        if not v.ok and spell_word.about_words(text, self.settings.get("hotwords")):      # “记住，图鸭是图画的图、鸭子的鸭”“忘掉图鸭”
            v = attention.Verdict(True, "words", text)
        if not v.ok and quota.AGAIN.fullmatch(text.strip()) and "额度" in self.limit():      # “再试试”“充好了”：是我请他这么说的
            v = attention.Verdict(True, "again", text)
        if not v.ok:
            self.emit("ignored", why=v.why)      # 只说有一句没理，不带内容
            return ""
        self.said_hello = v.why == "hello"
        self.sent_off = v.why == "away" or v.why == "called" and attention.sent_away(v.text)
        self.gate.took(v.text, v.sure or v.why == "hello")
        self.gate.half = self.gate.half or (text if spell_word.half(text) else "")      # 还差一个字没说，下半句也收
        self.quiet_turn = not v.sure and v.why != "answer"      # 没把握：悬浮窗先别出来，真动手了再说
        return v.text

    def _sends_off(self, text: str) -> bool:
        """这句是让它别吵，不是说给外部 agent 的，也不是正要写下来的内容。"""
        return attention.sent_away(text) and (self._direct_routing_active() or not self._active_listener()) and not self.taking_notes() and not self.gate.wants_words()

    def be_quiet(self, text: str, **seen) -> None:
        """“跟你没关系”“你别吵”：马上住嘴，回一句暖的，然后真的安静。收音不关；一分钟里又说，就一个字也不回。"""
        self.trigger_interrupt(text, grace=0.0)
        self.interrupt_deadline = 0.0      # 刚打断的那句不用再等他说什么了
        self.words_n += 1                  # 正要开口的那句也作废
        self.gate.leave()
        again, self.away_at = time.time() - self.away_at < 60, time.time()
        self.emit("user", text=text, queued=False, **seen)
        self.history.add("user", text, agent="CangjieVoice")
        self.emit_state()
        if not again and self.voice is not None and self.player is not None:
            threading.Thread(target=self._warm_word, args=(text, (self.words_n, self.muted)), name="warm-word", daemon=True).start()

    def _warm_word(self, text: str, then: tuple) -> None:
        line, _ = self.smart_ack.away(text, known=lambda: longterm.Memory().lines(kind="me") if self.settings.persist else "")
        if then != (self.words_n, self.muted) or self.user_speaking or self.speaking_agent:      # 想的工夫他又说话了：那就不说了
            return
        self.away_line = line
        self.say_async("CangjieVoice", line)

    def taking_notes(self) -> bool:
        """他开着记事本在记东西：最前面还是那个软件，说的就是要写进去的。"""
        app, at = self.writing
        return bool(app) and time.monotonic() - at < dictation.IDLE_S and attention.front_process() == app

    def trigger_interrupt(self, probe: str = "", grace: float = INTERRUPT_GRACE):
        """立即停播并开一个归属窗口：grace 秒内落地的用户整句都交给被打断的 agent。"""
        self._cancel_think_ack()
        agent = self.speaking_agent
        self.interrupt.set()      # 先立牌子再清空：反过来的话，正好这一瞬间推进来的下一句会漏网、整句念完
        self.player.stop()
        self._clear_say_queue()
        with self.heard_lock:
            self.interrupt_epoch += 1
            if agent:
                self.interrupt_agent = agent
                self.interrupt_deadline = time.time() + grace
        self.emit("interrupted", agent=agent, probe=probe, epoch=self.interrupt_epoch)

    def interrupt_owner(self) -> str:
        """当前这句话该归属哪个被打断的 agent；不在打断窗口里返回空串。"""
        if self.interrupt.is_set() and self.speaking_agent:
            return self.speaking_agent
        if self.interrupt_agent and time.time() < self.interrupt_deadline:
            return self.interrupt_agent
        return ""

    def stops_hold(self, text: str, **how) -> bool:
        """倒数的时候喊停：不管是不是像回声、是不是在跟电脑说话，先停下来再说。"""
        if time.monotonic() >= self.hold_until:
            return False
        if not attention.unsend(text) and (len(re.sub(r"\W", "", text)) > 12 or not HOLD_STOP.match(text.strip())):
            return False
        self.hold_until = 0.0
        self.trigger_interrupt(text, grace=0.0)
        if attention.unsend(text, True):      # 停下来，后半句照样当吩咐听
            self.emit("halt")
            return False
        self.emit("user", text=text, queued=False, **how)
        self.emit("halt")
        self.history.add("user", text, agent=DIRECT_AGENT if self._direct_routing_active() else (self.last_agent or "agent"), **how)
        return True

    def quick_stop_hit(self, text: str) -> bool:
        """快词，并且不是 agent 自己正在说的词的回声（agent 的话里含这个词时不走快通道）。"""
        if not is_quick_stop(text):
            return False
        said = re.sub(r"[\W_]+", "", self.say_text).lower()
        word = re.sub(r"[\W_]+", "", text).lower()
        return not (said and word and word[:2] in said)

    def deliver_interrupt_text(self, text: str) -> str:
        """打断窗口里的整句：被打断的 say() 还在等就交给它（heard），否则进待听队列。返回去向。"""
        with self.heard_lock:
            if self.interrupt.is_set() and (self.speaking_agent or self.say_waiting):
                self.heard_during_say = text if not self.heard_during_say else self.heard_during_say + " " + text
                return "heard"
        self.queue_utterance(text)
        return "queue"

    def got_speech(self, seg: np.ndarray, waited: float, ended_at: float | None = None, ready: str | None = None, sure: bool = False):
        t0 = time.perf_counter()
        if self.settings.persist:
            self.settings.reload()
            self._take_name()
        text = self.recognize(seg) if ready is None else ready
        raw, near = self.raws.get(text, ("", ()))
        text = self.known_names(text)
        swaps = asr_context.swapped(raw, text, near, names.pinyin())
        if not text or re.fullmatch(r"[\W_]*", text) or self.voices.taking(seg, text):      # 正在登记声音：念的不是吩咐
            return
        if self.stops_hold(text):
            return
        quick = self.quick_stop_hit(text)  # 快词，且不是 agent 自己话里的词（否则可能是回声）
        if self.speaking_agent and quick and not self.interrupt.is_set():
            self.trigger_interrupt(text)  # 探测没赶上（太短）：整句识别出快词也立即打断
        owner = self.interrupt_owner()
        if not (quick or owner) and self.looks_like_noise(text):
            return
        asr_ms = round((time.perf_counter() - t0) * 1000)
        rms = round(float(np.sqrt(np.mean(seg ** 2))), 4)
        if not (quick or owner) and 0.0 < rms < 0.012 and self.looks_like_low_rms_bleed(text):
            return
        near_say = self.speaking_agent or time.time() - self.say_end < 1.5
        if near_say and not (quick or owner) and not self.meaningful(text):
            return  # agent 说话时冒出的单字/单词，多半是残留回声或杂音
        mine, text = text, text if quick else self.without_echo(text)
        if not text or near_say and not quick and self.is_echo(text):
            self.emit("echo", text=mine)  # 识别结果几乎都是 agent 自己刚说的话：残留回声，丢弃
            return
        if self.speaking_agent and not self.interrupt.is_set():
            self.trigger_interrupt(text)      # 前面没赶上停（短、或被回声盖住），现在听懂了他在说话：马上停
            owner = self.interrupt_owner()
        self.sent_off = False
        if sure:
            self.quiet_turn, self.sent_off = False, self._sends_off(text)
            self.gate.took(text)
        elif not (quick and owner):
            self.voices.last = {}
            if not self.voices.allows(seg, text, self.gate, ready, self.taking_notes() or not self.selective()):
                self.emit("ignored", why="voice")      # 听得出不是该听的人
                return
            text = self.for_me(text)
            if not text:
                return
        if self.sent_off:
            self.be_quiet(text, asr_ms=asr_ms, rms=rms)
            return
        checks = not (sure or quick or not self.judged[0] or self.judged[0] == "answer" and (careful.yes(text, self.gate.ask) or careful.no(text)))      # 按着说的、给它刚问的点头摇头，不用再看
        known = self.voices.hello(seg, text) or self.naming(text, (lambda: self.odd(text, "name", self.judged[1])) if checks else None)      # “记住我的声音，我是小王”“以后你就叫小鱼”
        doubt = self.odd(text, *self.judged, seg, ready) if checks and not known and careful.ask(text) else ""
        self.doubts = {**dict(list(self.doubts.items())[-7:]), text: doubt} if doubt else self.doubts
        self.tag = (self.quiet_turn, doubt)      # 跟着这一句进队：它正忙时排着两句，各是各的
        if known:
            self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True, courtesy=True)
            self.history.add("user", text, agent="CangjieVoice", asr_ms=asr_ms)
            self.say_async("CangjieVoice", known)
            return
        if attention.wants_quiet(text) or attention.wants_quiet(mine):      # “别听了”“电脑，你先休息吧”（名字在 mine 里）“把收音关掉”：马上关，不用回话
            self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=False)
            self.set_listening(False)
            self.emit_state()
            return
        self.words_n += 1
        if swaps:
            self.swaps = (*self.swaps[-7:], (text, swaps))
        if self.said_hello and self.voice is not None and self.player is not None:      # 刚打开收音，试它听不听得到
            self.said_hello = False
            self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True, courtesy=True)
            self.history.add("user", text, agent="CangjieVoice", asr_ms=asr_ms)
            ago, self.last_hello = time.time() - self.last_hello, time.time()
            if ago < 4:      # “喂，听得到吗”中间一停就成了两句：答一次就够
                self.emit("ignored", why="unsure")
                return
            self.say_async("CangjieVoice", "在呢，要做什么直接说。" if ago < 60 else attention.hello_reply(text))      # 连着试两声，别一字不差地重复
            return
        if owner and (not self._direct_routing_active() or owner == DIRECT_AGENT):
            where = self.deliver_interrupt_text(text)  # 打断窗口内：交给被打断的 agent，绝不丢
            self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True, interrupt=where, **({"doubt": doubt} if doubt else {}))
            self.history.add("user", text, agent=DIRECT_AGENT if self._direct_routing_active() else owner, interrupted=True, asr_ms=asr_ms)
            return
        active = self._active_listener()
        if not active:
            vol_reply = self.apply_voice_volume(text)
            if vol_reply:
                self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True, courtesy=True)
                self.history.add("user", text, agent="CangjieVoice", asr_ms=asr_ms)
                if self.voice is not None and self.player is not None and self.volume > 0:
                    self.say_async("CangjieVoice", vol_reply)
                return
            reply = self.maybe_courtesy_reply(text)
            if reply:
                self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True, courtesy=True)
                self.history.add("user", text, agent="CangjieVoice", asr_ms=asr_ms)
                self.say_async("CangjieVoice", reply)
                return
            self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=False)
            return  # 没有 agent 在对话：不排队，免得把环境里的说话声交给下一个 agent
        self.emit("user", text=text, asr_ms=asr_ms, rms=rms, queued=True, sure=sure or not self.quiet_turn, **({"doubt": doubt} if doubt else {}))
        self._cancel_think_ack()
        self.last_user_end = ended_at if ended_at is not None else t0 - waited; self.turn_at = self.last_user_end  # 只对真正交给 agent 的话计算“说完→开口”
        listeners = sorted(self.listeners)
        self.history.add("user", text, agent=DIRECT_AGENT if self._direct_routing_active() else (listeners[0] if len(listeners) == 1 else (self.last_agent or "agent")),
                         asr_ms=asr_ms)
        q = self._queue_for_active_mode()
        while q.qsize() >= MAX_PENDING:
            q.get_nowait()
        q.put((time.time(), text, *self.tag))
        self.emit_state()

    def maybe_courtesy_reply(self, text: str) -> str:
        """空闲态收到单纯致谢 / 问候时本地即时礼貌回应（AV_COURTESY=0 可关）；有活跃 agent 时不抢话。"""
        if not flag(os.environ.get("AV_COURTESY"), True):
            return ""
        if self.voice is None or self.player is None or self.speaking_agent:
            return ""
        now = time.time()
        if now - self.last_courtesy < 2.5:
            return ""
        reply = courtesy_reply(text)
        if reply:
            self.last_courtesy = now
        return reply

    def submit_text(self, text: str, interrupt: bool = True) -> dict:
        """同一对话窗口里的文字输入通道：与语音共用队列、打断归属、历史记录与 SSE，静音时同样可用。"""
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "text 不能为空"}
        if self.stops_hold(text, source="text"):      # 倒数时打字喊停，跟说的一样当场停
            return {"ok": True, "queued": False, "interrupted": True}
        self.quiet_turn, self.tag = False, (False, "")
        if self.talk:
            self.talk.note(text, time.monotonic())
        if self._sends_off(text):
            self.be_quiet(text, asr_ms=0, rms=0.0, source="text")
            return {"ok": True, "queued": False, "interrupted": True}
        if named := self.naming(text):
            self.gate.took(text)
            self.emit("user", text=text, asr_ms=0, rms=0.0, queued=True, source="text", courtesy=True)
            self.history.add("user", text, agent="CangjieVoice", asr_ms=0, source="text")
            if self.voice is not None and self.player is not None:
                self.say_async("CangjieVoice", named)
            return {"ok": True, "queued": False, "interrupted": False, "reply": named}
        self.typed = text      # 打出来的字是准的：大脑拿它对照刚才听错的那句
        self.gate.took(text)
        if interrupt and self.speaking_agent:
            self.trigger_interrupt(text)
        owner = self.interrupt_owner()
        if owner and (not self._direct_routing_active() or owner == DIRECT_AGENT):
            where = self.deliver_interrupt_text(text)
            self.emit("user", text=text, asr_ms=0, rms=0.0, queued=True, source="text", interrupt=where)
            self.history.add("user", text, agent=DIRECT_AGENT if self._direct_routing_active() else owner, interrupted=True, asr_ms=0, source="text")
            return {"ok": True, "queued": True, "interrupted": True, "where": where}
        active = self._active_listener()
        if not active:
            vol_reply = self.apply_voice_volume(text)
            if vol_reply:
                self.emit("user", text=text, asr_ms=0, rms=0.0, queued=True, source="text", courtesy=True)
                self.history.add("user", text, agent="CangjieVoice", asr_ms=0, source="text")
                if self.voice is not None and self.player is not None and self.volume > 0:
                    self.say_async("CangjieVoice", vol_reply)
                return {"ok": True, "queued": False, "interrupted": False, "volume": round(self.volume, 2), "reply": vol_reply}
            reply = self.maybe_courtesy_reply(text)
            if reply:
                self.emit("user", text=text, asr_ms=0, rms=0.0, queued=True, source="text", courtesy=True)
                self.history.add("user", text, agent="CangjieVoice", asr_ms=0, source="text")
                self.say_async("CangjieVoice", reply)
                return {"ok": True, "queued": False, "interrupted": False, "courtesy": reply}
        self.emit("user", text=text, asr_ms=0, rms=0.0, queued=True, source="text")
        self.last_user_end = time.perf_counter()
        listeners = sorted(self.listeners)
        agent_name = DIRECT_AGENT if self._direct_routing_active() else (listeners[0] if len(listeners) == 1 else (self.last_agent or "agent"))
        self.history.add("user", text, agent=agent_name, asr_ms=0, source="text")
        self.queue_utterance(text)
        return {"ok": True, "queued": True, "interrupted": False, "active": active}

    @staticmethod
    def looks_like_noise(text: str) -> bool:
        """没有汉字时：英文只有一个无意义的虚词（如“The.”）或不足 2 个字母，多半是杂音；
        单个有意义的英文词（yes / Python / okay）和完整英文句子保留。"""
        if re.search(r"[\u4e00-\u9fff]", text):
            return False
        words = re.findall(r"[A-Za-z][A-Za-z']*", text)
        if len(words) >= 2:
            return False
        if len(words) == 1:
            w = words[0].lower()
            return len(w) < 2 or w in NOISE_EN
        return not re.search(r"\d", text)  # 只有符号 / 孤立外文字符；纯数字（如报验证码“3 7 5”）保留

    @staticmethod
    def looks_like_low_rms_bleed(text: str) -> bool:
        """环境/视频低音量漏进麦克风的孤立英文口头禅（Yeah./Okay./Opt./Thank.），真实大声说时不会误滤。"""
        if re.search(r"[\u4e00-\u9fff]", text):
            return False
        words = re.findall(r"[A-Za-z][A-Za-z']*", text)
        return len(words) == 1 and words[0].lower() in LOW_RMS_BLEED_EN

    @staticmethod
    def meaningful(text: str) -> bool:
        """至少 2 个汉字或 2 个英文单词才算“有人在说话”。"""
        return len(re.findall(r"[\u4e00-\u9fff]", text)) >= 2 or len(re.findall(r"[A-Za-z]{2,}", text)) >= 2

    def is_echo(self, text: str) -> bool:
        said = re.sub(r"\W", "", self.say_text)
        t = re.sub(r"\W", "", text)
        if not t or not said:
            return False
        grams = {said[i:i + 2] for i in range(len(said) - 1)}
        hits = sum(t[i:i + 2] in grams for i in range(len(t) - 1))
        return len(t) < 2 or hits / max(len(t) - 1, 1) >= 0.6

    def without_echo(self, text: str) -> str:
        """它自己刚说的话又被话筒收了回来，后面还接着用户的话：去掉前面那句。整句都是它自己说的，返回空串。
        真实出过的错：它说“有什么需要帮忙的吗？”，记下来的是用户在说“有什么需要帮忙的吗？ 你为什么要输入两次？”。"""
        if time.time() - self.say_end > ECHO_TAIL_S and not self.speaking_agent:
            return text
        norm = lambda t: re.sub(r"[\W_]", "", t).lower()
        said, rest = norm(self.say_text), text
        while said:
            m = re.match(r"[^。！？!?；;，,]*[。！？!?；;，,]*\s*", rest)
            head = norm(m.group(0)) if m else ""
            if len(head) < 5 or head not in said:
                break
            rest = rest[m.end():]
        return rest if norm(rest) or rest == text else ""

    # ---------- 对 agent 的接口 ----------
    def listen(self, agent: str, timeout: float) -> str | None:
        with self.lock:
            self.listeners[agent] = self.listeners.get(agent, 0) + 1
            if not self._direct_routing_active() or agent == DIRECT_AGENT:
                self.last_agent = agent
        self.emit_state()
        try:
            q = self._direct_utter if agent == DIRECT_AGENT and self._direct_routing_active() else self.utter
            deadline = time.time() + timeout
            while True:
                ts, text, *tag = q.get(timeout=max(0.01, deadline - time.time()))
                if text is None:        # 来听的那个已经被关掉了（换模型时重开）：别把后面的话交给它
                    return None
                if time.time() - ts <= MAX_AGE:
                    break
            # 若用户在 agent 干活期间连说了两三小段，合并成一句完整语义交付，避免指令被切碎
            parts, tags = [text], [tag]
            last_ts = ts
            while True:
                try:
                    ts2, text2, *tag2 = q.get_nowait()
                except queue.Empty:
                    break
                now = time.time()
                if text2 is None or now - ts2 > MAX_AGE:
                    continue
                if ts2 - last_ts <= COALESCE_GAP:
                    parts.append(text2)
                    tags.append(tag2)
                    last_ts = ts2
                else:
                    q.put((ts2, text2, *tag2))
                    break
            # 只说了半句（停顿 0.3 秒就会断句）：等一等下半句再交付；用户还在说就继续等，最多多等 6 秒
            wait_until = min(deadline, time.time() + unfinished_wait(parts[-1]))
            hard_stop = min(deadline, time.time() + 6.0)
            while looks_unfinished(parts[-1]) or spell_word.half(" ".join(parts)):
                now = time.time()
                if now >= hard_stop or (now >= wait_until and not getattr(self, "user_speaking", False)):
                    break
                try:
                    _, more, *tag2 = q.get(timeout=0.1)
                    parts.append(more or "")
                    tags.append(tag2)
                    wait_until = min(deadline, time.time() + unfinished_wait(parts[-1]))
                except queue.Empty:
                    continue
            text = " ".join(parts)
            tags = [t for t in tags if t]
            self.handed = (any(t[0] for t in tags), " ".join(dict.fromkeys(d for t in tags for d in t[1].split()))) if tags else None
            self.emit("delivered", agent=agent, text=text)
            self._arm_think_ack(agent, text)
            return text
        except queue.Empty:
            return None
        finally:
            self.last_listen = time.time()
            with self.lock:
                self.listeners[agent] -= 1
                if self.listeners[agent] <= 0:
                    del self.listeners[agent]
            self.emit_state()

    @staticmethod
    def speakable(text: str) -> str:
        text = re.sub(r"```.*?```", "（代码略）", text, flags=re.S)
        text = re.sub(r"`([^`]*)`", r"\1", text)
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # 链接只念文字
        text = re.sub(r"https?://\S+", "（链接）", text)
        text = re.sub(r"^\s*([-*+]|\d+\.)\s+", "", text, flags=re.M)
        return text.strip()

    def _synth_piece(self, piece: str) -> np.ndarray:
        speed = float(getattr(self.a, "speed", 1.15))
        key = (piece, speed)
        with self._tts_lock:
            cached = self._tts_cache.get(key)
            if cached is None:
                cached = self._tts_ahead.pop(key, None)
            if cached is not None:
                return cached
            x = self.voice.say(piece, speed)
            if len(piece) <= 24:
                if len(self._tts_cache) >= TTS_CACHE_MAX:
                    self._tts_cache.pop(next(iter(self._tts_cache)))
                self._tts_cache[key] = x
            return x

    _said_end = " "      # 上一句的最后一个字符

    def _synth_ahead(self, text: str) -> None:
        """前一句还在念，后一句先合成好第一段：接上去就没有空档。"""
        pieces = split_speech(self.speakable(text))
        if not pieces or self.interrupt.is_set():
            return
        key = (pieces[0], float(getattr(self.a, "speed", 1.15)))
        if key in self._tts_cache or key in self._tts_ahead:
            return
        try:
            x = self._synth_piece(pieces[0])
        except Exception as e:  # 正式念的时候会再合成一次，到那时再报
            print(f"预先合成没成：{type(e).__name__}", flush=True)
            return
        if key not in self._tts_cache:
            while len(self._tts_ahead) >= 4:
                self._tts_ahead.pop(next(iter(self._tts_ahead)))
            self._tts_ahead[key] = x

    def say(self, agent: str, text: str, record: bool = True) -> dict:
        self._cancel_think_ack()
        if (self.quiet_turn if self.handed is None else self.handed[0]) and agent == DIRECT_AGENT and attention.only_confused(text):
            self.emit("ignored", why="unsure")      # 本来就没把握是不是对它说的，又没听懂：当没听见，不反问
            self.emit_state()
            return {"interrupted": False, "heard": None}
        raw = text
        text = self.speakable(text)
        pieces = split_speech(text)
        if hasattr(self.voice, "ready"):      # 刚打开，嗓子还在载入：先等它，别占着“正在说”
            self.voice.ready()
        with self.say_lock:
            if not self._yield_to_user(raw):      # 他又说了新的：这句不念了，窗口和记录里还看得到
                self.emit("agent", agent=agent, text=text)
                if record:
                    self.history.add("agent", raw, agent=agent)
                return {"interrupted": True, "heard": None}
            self.interrupt.clear()
            with self.heard_lock:
                self.heard_during_say = None
                self.say_waiting = True
            self.speaking_agent = agent
            self.false_stops = 0
            self.say_text = text
            self.say_start = time.time()
            self.last_listen = time.time()
            self.emit_state()
            self.emit("agent", agent=agent, text=text)
            self.last_agent = agent
            if record:
                self.history.add("agent", raw, agent=agent)  # 记原文（念出来的是去掉 Markdown 的版本）
            first = True
            if time.time() - self.say_end < 0.25 and self._said_end in "。！？!?；;…":      # 紧接着上一句：句子之间喘口气
                self.player.push(np.zeros(int(self.voice.sr * 0.1), np.float32))
            # 单线程预合成流水线：播放当前句的同时后台合成下一句，消除句间停顿；被打断立即停产
            synth_q: queue.Queue = queue.Queue(maxsize=2)

            def _producer():
                try:
                    for p in pieces:
                        if self.interrupt.is_set():
                            break
                        x = self._synth_piece(p)
                        if self.interrupt.is_set():
                            break
                        if p is not pieces[-1]:
                            x = np.concatenate([x, np.zeros(int(self.voice.sr * pause_after(p)), np.float32)])
                        synth_q.put(("ok", x))
                except Exception as exc:
                    synth_q.put(("err", exc))
                finally:
                    synth_q.put(("eof", None))

            prod = threading.Thread(target=_producer, name="tts-prefetch", daemon=True)
            prod.start()
            self.ducker.acquire("agent_say")
            try:
                while True:
                    kind, payload = synth_q.get()
                    if kind == "eof":
                        break
                    if kind == "err":
                        raise payload
                    if self.interrupt.is_set():
                        break
                    x = payload
                    if not first and self.aec is not None and self.user_speaking and self.voice_hot and not self.interrupt.is_set():
                        self.trigger_interrupt("vad")
                        break
                    if first and self.last_user_end and time.perf_counter() - self.last_user_end < 120:
                        self.emit("latency", agent=agent, s=round(time.perf_counter() - self.last_user_end, 2))
                        self.last_user_end = 0.0
                    if first and self.aec is not None and self.voice_hot:      # 合成的工夫他开口了：先按住，听清是不是真的
                        self._pause_for_user(time.perf_counter())
                    first = False
                    self.player.push(x)
                    self.played_s += len(x) / self.voice.sr
                again = False
                while self.player.busy(0) and not self.interrupt.is_set() and not self.a.out:
                    if getattr(self.player, "stuck", bool)():
                        if again:      # 重开了还是没人来取：这句只看字
                            self.player.stop()
                            break
                        again = True
                        self._audio_reset()
                        if getattr(self.player, "mute_only", False):
                            self.emit("mic_error", text="没有能出声的设备了，先看字。接上音箱或耳机，再把我退出重开。")
                    time.sleep(0.03)
            finally:
                if self.interrupt.is_set():
                    self.player.stop()
                self.ducker.release("agent_say")
                self.speaking_agent = ""
                self.say_end = time.time()
                if self.say_start >= self.away_at and raw != self.away_line:      # 他让它别吵：被打断的那句、回他的那句，都不开“接着说”的口子
                    self.gate.replied(raw, chat=self.chatting)
                self._said_end = text.strip()[-1:] or " "
                self.emit_state()
                prod.join(timeout=0.5)
            interrupted = self.interrupt.is_set()
            if interrupted:  # 等打断的那句话识别完（截止时间可能被 ptt_up 延长，每轮重读）
                t_end = time.time() + INTERRUPT_GRACE + 1.0
                while not self.heard_during_say and time.time() < min(self.interrupt_deadline, t_end):
                    time.sleep(0.03)
            with self.heard_lock:  # 取走之后再落地的话由 deliver_interrupt_text 送进待听队列
                heard, self.say_waiting = self.heard_during_say, False
            return {"interrupted": interrupted, "heard": heard}

    # ---------- 非阻塞播报 ----------
    def say_async(self, agent: str, text: str, record: bool = True) -> dict:
        """入后台队列立即返回；调用方已校验过文本非空。"""
        self._cancel_think_ack()
        with self.async_cv:
            if self.async_pending >= MAX_ASYNC_SAY:
                return {"error": f"后台播报队列已满（{MAX_ASYNC_SAY} 句）", "queued": False}
            self.async_pending += 1
            pending = self.async_pending
        self.say_queue.put((agent, text, record))
        if pending > 1:
            threading.Thread(target=self._synth_ahead, args=(text,), name="tts-ahead", daemon=True).start()
        with self.lock:
            if self.say_worker is None or not self.say_worker.is_alive():
                self.say_worker = threading.Thread(target=self._say_worker_loop, name="say-async", daemon=True)
                self.say_worker.start()
        return {"queued": True, "speaking": True, "interrupted": False, "heard": None, "pending": pending}

    def _say_worker_loop(self):
        while True:
            item = self.say_queue.get()
            agent, text = item[0], item[1]
            record = item[2] if len(item) > 2 else True
            try:
                r = self.say(agent, text, record=record)
                if r.get("heard"):  # 没人在等这次播报的结果：用户插的话交给下一次 listen
                    self.queue_utterance(r["heard"])
            except Exception as e:  # 播报失败不能让后台线程退出
                print(f"后台播报出错：{e!r}", flush=True)
            finally:
                with self.async_cv:
                    self.async_pending -= 1
                    self.async_cv.notify_all()

    def wait_async_idle(self, timeout: float | None = ASYNC_DRAIN_TIMEOUT) -> bool:
        """等后台播报队列说完（同步 say/reply 前调用，保证先说的先念）。"""
        with self.async_cv:
            return self.async_cv.wait_for(lambda: self.async_pending == 0, timeout)

    def queue_utterance(self, text: str):
        self._cancel_think_ack()
        q = self._queue_for_active_mode()
        while q.qsize() >= MAX_PENDING:
            q.get_nowait()
        q.put((time.time(), text, *self.tag))
        self.emit_state()

    def control(self, action: str, value=None) -> dict:
        if action == "brain_mode":
            try:
                self.set_brain_mode(value)
            except (SettingsError, OSError) as exc:
                return {"error": str(exc)}
            return self.state()
        if action == "learn":
            return self.learn_name(value if isinstance(value, dict) else {})
        if action == "ask_name":      # 名字没听准：让悬浮窗把打字框打开，等他写
            v = value if isinstance(value, dict) else {"heard": value}
            self.emit("ask_name", heard=str(v.get("heard") or "")[:names.MAX_WORD], **({"draft": str(v["draft"] or "")[:names.MAX_WORD]} if "draft" in v else {}))
            return {"ok": True}
        if action == "writing":      # 记事本开着，大脑在替他记：说的都算数
            self.writing = (str(value or "")[:80], time.monotonic())
            return {"ok": True}
        if action == "chat":      # 接下来说的是聊天还是办事：聊天里的反问，不能让旁边随便一句话都成了回答
            self.chatting = value is True
            return {"ok": True}
        if action == "ear":
            return self.hear_app(value)
        if action == "words":  # 直连大脑在前台窗口变化时报来：屏幕上的名字（只留在内存里）
            words = value if isinstance(value, list) else []
            self.screen_words = tuple(w.strip() for w in words[:200] if isinstance(w, str) and 2 <= len(w.strip()) <= 40)
            return {"ok": True, "words": len(self.screen_words)}
        if action == "seen":
            self.seen = attention.Seen(value, words=lambda: self.screen_words)
            return {"ok": True}
        if action == "mute":
            self.set_listening(False)
        elif action == "unmute":
            self.set_listening(True)
        elif action == "toggle_listen":
            self.set_listening(self.muted)
        elif action == "stop":
            talking = bool(self.speaking_agent)
            doing = self._is_direct_mode() and self._direct_brain_alive() and not self.listeners.get(DIRECT_AGENT)
            waiting = self._queue_for_active_mode().qsize()
            self.trigger_interrupt("", grace=0.0)  # 按钮急停：不等用户接着说话
            self.emit("halt")                      # 正在动手的也停
            self.emit_state()
            return {**self.state(), "ok": True, "stopped": {"talking": talking, "doing": doing, "waiting": waiting}}
        elif action == "mode":
            self.mode = "ptt" if value == "ptt" else "vad"
        elif action == "media_duck":
            try:
                self.ducker.configure(value)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"error": str(exc)}
        elif action == "ptt_down":
            if self.ptt_buf is not None:  # 键盘自动重复，忽略
                return self.state()
            self.ptt_interrupted = bool(self.speaking_agent)
            if self.speaking_agent:  # 按下说话即打断
                self.trigger_interrupt("ptt")
            self.ptt_buf = []
            self._mic_on()      # 收音关着也能按住说一句；松开又关上
            if getattr(self, "mic_stream", None) is None and getattr(self, "mic_q", None) is not None:
                self.emit("mic_error", text=self.mic_problem)
            self.ducker.acquire("ptt")
            self.emit("ptt", down=True)
        elif action == "ptt_up":
            buf, self.ptt_buf = self.ptt_buf, None
            self.ducker.release("ptt")
            self.emit("ptt", down=False)
            with contextlib.suppress(Exception):
                self._mic_power()
            if value == "tap":        # 只是点了一下快捷键，不是要说话
                buf = None
            if self.ptt_interrupted and self.interrupt_agent:
                self.ptt_interrupted = False
                with self.heard_lock:  # 按住说了很久：松开时把打断归属窗口延长到识别完
                    self.interrupt_deadline = max(self.interrupt_deadline, time.time() + INTERRUPT_GRACE)
            if buf:
                seg = np.concatenate(buf)
                if len(seg) > engine.SR * 0.3:
                    self.submit_segment(seg, 0.0, sure=True)
        elif action == "save":  # 测试用：把 --out 录到的回复写盘
            self.player.save()
        elif action == "clear":
            while not self.utter.empty():
                self.utter.get_nowait()
        elif action == "volume":
            if parse_volume_value(value, current=self.volume) is None:
                return {"error": f"无效音量值 {value!r}（支持 0~1.5 或 0%~150%）"}
            self.set_volume(value)
        elif action == "volume_up":
            step = parse_volume_value(value, current=0.0) if value is not None else VOLUME_STEP
            self.set_volume(self.volume + (step if step and step > 0 else VOLUME_STEP))
        elif action == "volume_down":
            step = parse_volume_value(value, current=0.0) if value is not None else VOLUME_STEP
            self.set_volume(self.volume - (step if step and step > 0 else VOLUME_STEP))
        elif action == "volume_mute":
            self.set_volume(0.0 if self.volume > 0 else (self._last_nonzero_volume or 1.0))
        elif action == "new_session":
            sid = self.history.new_session()
            self.talk.clear()
            return {**self.state(), "ok": True, "session_id": sid}
        elif action == "clear_history":
            n = self.history.clear_memory()
            self.talk.clear()
            return {**self.state(), "ok": True, "cleared": n}
        elif action == "step":      # 直连大脑每做一步报一声，悬浮窗显示做到哪了、花了几秒
            v = value if isinstance(value, dict) else {}
            text = str(v.get("text") or "").strip()[:24]
            if text:
                self.emit("step", text=text, live=bool(v.get("live")), s=round(max(0.0, time.perf_counter() - self.turn_at), 1))
            return {"ok": True}
        elif action == "crew":      # 派出去的 agent 各在干什么；空的就是都干完了
            jobs = [j for j in value[:6] if isinstance(j, dict)] if isinstance(value, list) else []
            now = time.time()
            self.crew = [{**{k: str(j.get(k) or "")[:24] for k in ("id", "who", "name", "state", "doing")}, "since": now - float(j.get("s") or 0)} for j in jobs]
            self.emit("crew", jobs=self.crew)
            return {"ok": True}
        elif action == "crew_stop":      # 悬浮窗上点了派出去那一行的 ×
            self.emit("crew_stop", id=str(value or "")[:24])
            return {"ok": True}
        elif action == "plan":      # 动手之前：准备做什么、会不会切窗口或改眼前的文档
            v = value if isinstance(value, dict) else {}
            text = str(v.get("text") or "").strip()[:28]
            if text:
                self.emit("plan", text=text, effect=str(v.get("effect") or "")[:16])
            return {"ok": True}
        elif action == "outcome":      # 这件事收在哪一种；要他选的，把候选也带上
            v = value if isinstance(value, dict) else {}
            if v.get("kind") in ("done", "part", "stopped", "yours", "failed", "ask"):
                picks = [{k: str(c[k])[:200 if k == "say" else 16] for k in ("label", "say", "do") if c.get(k)} for c in (v.get("choices") or [])[:4] if isinstance(c, dict)]
                self.emit("outcome", kind=v["kind"], note=str(v.get("note") or "")[:120], choices=picks)
            return {"ok": True}
        elif action == "hold":      # 收不回来的操作要做了：悬浮窗倒数，能点停；秒数为 0 表示倒数完了
            v = value if isinstance(value, dict) else {}
            try:
                secs = min(10.0, max(0.0, float(v.get("s") or 0)))
            except (TypeError, ValueError):
                secs = 0.0
            self.hold_until = time.monotonic() + secs + 5.0 if secs > 0 else 0.0      # 倒数完可能还在等核对
            self.emit("hold", text=str(v.get("text") or "").strip()[:24], s=secs)
            return {"ok": True}
        elif action == "cloud":      # 模型的额度没了 / 又有了：圆环和设置页上看得出来
            v = value if isinstance(value, dict) else {}
            self._cloud = (str(v.get("why") or "")[:60], float(v["until"]) if isinstance(v.get("until"), (int, float)) else 0.0)
            if not self._cloud[0]:
                quota.clear()
        elif action == "quit":      # 用户说“把你自己关掉”：让悬浮窗自己关，它关的时候会把服务一起停掉
            self.emit("quit")
            return {**self.state(), "ok": True}
        elif action == "open_settings":
            return {**self.state(), "ok": True, "url": self.open_settings()}
        else:
            return {"error": f"unknown action {action}"}
        self.emit_state()
        return self.state()


class Starting:
    """第一次用、语音模型还没下好时顶着端口的：只管引导页、设置和进度。"""

    starting = True
    load_s = 0.0

    def __init__(self, port: int, settings: SettingsStore, models):
        self.port, self.settings, self.models = port, settings, models

    def state(self) -> dict:
        return {"state": "setup", "mode": "vad", "muted": False, "speaking": "", "listening": [], "pending": 0, "brain_mode": self.settings.get("brain_mode")}

    def subscribe(self) -> queue.Queue:
        return queue.Queue(maxsize=SSE_MAX)

    def unsubscribe(self, q) -> None:
        pass

    def history_event_body(self) -> dict:
        return {"session_id": "", "file_md": None, "items": []}


def make_handler(svc: VoiceService):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _cors(self):
            origin = (self.headers.get("Origin") or "").strip()
            if origin and self._settings_allowed():      # 只有悬浮窗和自己的页面能读到结果，别的网站不行
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")

        def end_headers(self):      # 每个回应都带：别的网页不许把这些页面放进框里骗他点（框里的请求算自己的页面，来源核对拦不住）
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            super().end_headers()

        def _send(self, b: bytes, ctype: str, code=200):
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _json(self, obj, code=200):
            self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", code)

        def _ui(self, name: str):
            ui_file = Path(__file__).resolve().parent / "app" / "ui" / name
            if ui_file.is_file():
                return self._send(ui_file.read_bytes(), "text/html; charset=utf-8")
            return self._json({"error": "ui not found"}, 404)

        def _settings_allowed(self) -> bool:
            """接口只给本机程序和自己的页面用（不然随便打开一个网页，它就能替你给电脑下指令、看对话记录）：Host 必须是回环地址（防 DNS rebinding），带 Origin 时必须是本服务自己的页面
            或 Tauri 悬浮窗（防任意网站跨域改掉 Base URL 骗走已保存的密钥）。"""
            host = (self.headers.get("Host") or "").strip().lower()
            hostname = urlsplit("//" + host).hostname if host else ""
            if host and hostname not in ("127.0.0.1", "localhost", "::1"):
                return False
            origin = (self.headers.get("Origin") or "").strip().lower()
            if not origin:
                return True
            if origin in SETTINGS_ORIGINS:
                return True
            o = urlsplit(origin)
            return o.scheme in ("http", "https") and o.hostname in ("127.0.0.1", "localhost", "::1") \
                and (o.port or 80) == svc.port

        def _settings_get(self, path: str):
            if not self._settings_allowed():
                return self._json({"error": "forbidden"}, 403)
            if path == "/api/settings":
                return self._json(svc.settings_payload())
            if path == "/api/settings/usage":
                return self._json(usage.view(prices=svc.settings.get("preferences").get("token_prices")))
            return self._json({"error": "not found"}, 404)

        def _settings_post(self, path: str, body: dict):
            if not self._settings_allowed():
                return self._json({"error": "forbidden"}, 403)
            try:
                if path == "/api/settings":
                    patch = body.get("settings") if isinstance(body.get("settings"), dict) else body
                    return self._json({"ok": True, **svc.apply_settings(patch)})
                if path == "/api/settings/usage":
                    if body.get("action") != "clear":
                        return self._json({"ok": False, "error": "unknown action"}, 400)
                    usage.clear()
                    return self._json({"ok": True, **usage.view(prices=svc.settings.get("preferences").get("token_prices"))})
                if path == "/api/settings/words":      # 一次加一批词：只算出收哪些、不收哪些，点保存才存
                    return self._json({"ok": True, **wordbook.take(str(body.get("text") or "")[:400000], settings_store._validate_hotwords(body.get("words") or {}))})
                if path == "/api/settings/test":
                    return self._json(svc.test_settings_connection(body))
                if path == "/api/settings/models":
                    return self._json(svc.list_settings_models(body))
                if path == "/api/settings/preview_ack":
                    text = str(body.get("text") or "").strip()[:300]
                    if not text:
                        return self._json({"error": "text 不能为空"}, 400)
                    timeout = body.get("timeout_s")
                    r = svc.smart_ack.preview(text, timeout_s=float(timeout) if timeout else None)
                    return self._json({"ok": True, **r})
                if path == "/api/settings/profiles":
                    action = str(body.get("action") or "save")
                    name = str(body.get("name") or "").strip()
                    if action in ("switch", "activate"):
                        svc.settings.switch_profile(name)
                    elif action == "delete":
                        svc.settings.delete_profile(name)
                    elif action == "save":
                        data = {k: body[k] for k in settings_store.ENDPOINT_SECTIONS if isinstance(body.get(k), dict)}
                        svc.settings.save_profile(name, label=str(body.get("label") or ""), data=data or None,
                                                  activate=flag(body.get("activate"), True))
                    else:
                        return self._json({"error": f"unknown action {action}"}, 400)
                    svc.restart_brain()
                    svc.emit("settings", **svc.settings.public_dict())
                    return self._json({"ok": True, **svc.settings_payload()})
            except SettingsError as e:
                return self._json({"ok": False, "error": str(e)}, 400)
            except (TypeError, ValueError) as e:
                return self._json({"ok": False, "error": settings_store.redact(e)}, 400)
            return self._json({"error": "not found"}, 404)

        def _history(self, query: str):
            qs = {k: v[-1] for k, v in parse_qs(query).items()}
            limit = None
            if qs.get("limit"):
                try:
                    limit = int(qs["limit"])
                except ValueError:
                    return self._json({"error": "limit 必须是整数"}, 400)
                if limit < 0:
                    return self._json({"error": "limit 不能为负"}, 400)
            fmt = qs.get("format", "json")
            if fmt not in ("json", "md"):
                return self._json({"error": "format 只能是 json 或 md"}, 400)
            agent, session = qs.get("agent") or None, qs.get("session") or None
            if fmt == "md":
                return self._send(svc.history.markdown(limit, agent, session).encode("utf-8"),
                                  "text/markdown; charset=utf-8")
            snap = svc.history.snapshot(limit, agent, session)
            snap["count"] = len(snap["items"])
            return self._json(snap)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path in ("/", "/index.html"):
                return self._ui("index.html")
            if path in ("/settings", "/settings.html"):
                return self._ui("settings.html")
            if path == "/update":
                return self._ui("update.html")
            if path == "/api/update":
                return self._json(svc.updater.status() if getattr(svc, "updater", None) else {"can": False})
            if path in ("/welcome", "/welcome.html"):
                first_run.FLOW.trying = False      # 重新打开：从头来，不接着上回试到一半的
                return self._ui("welcome.html")
            if not self._settings_allowed():
                return self._json({"error": "forbidden"}, 403)
            if path == "/api/setup":
                first_run.FLOW.looked = first_run.FLOW.clock()
                return self._json(first_run.status(svc.settings, getattr(svc, "models", None)))
            if path == "/api/setup/window":
                return self._json(first_run.FLOW.window(svc.settings, getattr(svc, "models", None)))
            if getattr(svc, "starting", False) and path not in ("/state", "/events"):
                return self._json({"error": "语音模型还没下好"}, 503)
            if path.startswith("/api/settings"):
                return self._settings_get(path)
            if path == "/api/memory":
                return self._json({"items": longterm.Memory().facts})
            if path == "/api/habits":
                return self._json({"items": habits.Habits().items()})
            if path == "/api/voices":
                return self._json(svc.voices.status())
            if path == "/health":
                return self._json({"ok": True, "load_s": round(svc.load_s, 1)})
            if path == "/state":
                return self._json(svc.state())
            if path == "/history":
                return self._history(url.query)
            if path == "/events":
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = svc.subscribe()  # 有界：满了丢最旧的事件
                offer(q, {"type": "state", **svc.state()})
                offer(q, {"type": "history", "t": time.time(), **svc.history_event_body()})
                try:
                    while True:
                        try:
                            ev = q.get(timeout=15)
                            self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    svc.unsubscribe(q)
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._settings_allowed():
                self.close_connection = True
                return self._json({"error": "forbidden"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:  # 含 JSON 语法错误和非 UTF-8 编码
                return self._json({"error": "bad json"}, 400)
            if not isinstance(body, dict):
                return self._json({"error": "body 必须是 JSON 对象"}, 400)
            path = urlsplit(self.path).path
            if path == "/api/setup":
                if body.get("action") == "finish" and not getattr(svc, "starting", False):      # 引导页上点了“开始用”
                    was = svc.muted
                    first_run.FLOW.finish()
                    svc.control("unmute")
                    svc.emit("guide_done")
                    if was and svc.voice is not None and svc.player is not None:
                        svc.say_async(DIRECT_AGENT, "我在呢，你说。")
                    return self._json({"ok": True})
                r = first_run.act(svc.settings, body, getattr(svc, "models", None))
                if r.get("model") and not getattr(svc, "starting", False):
                    svc.restart_brain()
                    svc.set_brain_mode("direct")
                    svc.emit("settings", **svc.settings.public_dict())
                return self._json(r)
            if getattr(svc, "starting", False):
                return self._json({"error": "语音模型还没下好"}, 503)
            if path == "/api/memory":
                r = change_memory(longterm.Memory(), body)
                return self._json(r, 200 if r["ok"] else 400)
            if path == "/api/habits":
                r = change_habits(habits.Habits(), body)
                return self._json(r, 200 if r["ok"] else 400)
            if path == "/api/voices":
                return self._json(svc.voices.act(body))
            if path == "/api/update":
                up, what = getattr(svc, "updater", None), body.get("action")
                if up is None or what not in ("check", "install"):
                    return self._json({"ok": False, "error": "现在不能更新"}, 400)
                if what == "install":
                    return self._json(up.install())
                threading.Thread(target=up.check, kwargs={"tell": False}, name="update-check", daemon=True).start()
                return self._json({"ok": True})
            agent = str(body.get("agent") or "agent")[:40]
            timeout = float(body.get("timeout") or 100)
            if path == "/say":
                text = str(body.get("text", ""))
                record = flag(body.get("record"), True)
                if not flag(body.get("wait"), True):
                    if not svc.speakable(text):
                        return self._json({"error": "text 不能为空"}, 400)
                    r = svc.say_async(agent, text, record=record)
                    return self._json(r, 200 if r.get("queued") else 429)
                svc.wait_async_idle()
                return self._json(svc.say(agent, text, record=record))
            if path == "/history":
                text = str(body.get("text", "")).strip()
                if not text:
                    return self._json({"error": "text 不能为空"}, 400)
                role = "user" if str(body.get("role", "agent")) == "user" else "agent"
                item = svc.history.add(role, text, agent=agent)
                return self._json({"ok": True, "item": item})
            if path == "/listen":
                text = svc.listen(agent, timeout)
                typed, svc.typed = svc.typed, ""
                typed = bool(text) and text.strip() == typed
                swaps = [] if typed else svc.swaps_in(text or "")
                quiet, doubt = svc.handed if text and isinstance(svc.handed, tuple) else (svc.quiet_turn, "")
                mine = {said: d for said, d in list(svc.doubts.items()) if text and said in text}
                svc.doubts = {said: d for said, d in list(svc.doubts.items()) if said not in mine}      # 只去掉这次取走的，后面排着的还得问
                doubt = " ".join(dict.fromkeys([*doubt.split(), *" ".join(mine.values()).split()]))
                return self._json({"text": text, "typed": typed, "sure": not quiet, "doubt": doubt, **({"swaps": swaps} if swaps else {})})
            if path == "/reply":
                svc.wait_async_idle()
                r = svc.say(agent, str(body.get("text", "")))
                if r["heard"]:
                    return self._json({"text": r["heard"], "interrupted": True})
                return self._json({"text": svc.listen(agent, timeout), "interrupted": r["interrupted"]})
            if path == "/input":
                r = svc.submit_text(str(body.get("text", "")), interrupt=flag(body.get("interrupt"), True))
                return self._json(r, 200 if r.get("ok") else 400)
            if path == "/control":
                return self._json(svc.control(str(body.get("action")), body.get("value")))
            if path.startswith("/api/settings"):
                return self._settings_post(path, body)
            self._json({"error": "not found"}, 404)

        def do_PATCH(self):
            if urlsplit(self.path).path != "/api/settings":
                return self._json({"error": "not found"}, 404)
            return self.do_POST()

        def do_DELETE(self):
            if not self._settings_allowed():
                self.close_connection = True
                return self._json({"error": "forbidden"}, 403)
            url = urlsplit(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            if not isinstance(body, dict):
                return self._json({"error": "body 必须是 JSON 对象"}, 400)
            if url.path != "/api/settings/profiles":
                return self._json({"error": "not found"}, 404)
            qs = {k: v[-1] for k, v in parse_qs(url.query).items()}
            name = str(body.get("name") or qs.get("name") or "").strip()
            return self._settings_post(url.path, {"action": "delete", "name": name})

    return H


def utf8_stdio():
    """Windows 下输出被重定向到文件时默认用系统代码页（GBK），server.log 里的中文会乱码：统一改成 UTF-8。"""
    for s in (sys.stdout, sys.stderr):
        if s is not None and hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


class LocalServer(ThreadingHTTPServer):
    def __init__(self, *a, **k):
        self.lines: set = set()      # 还连着的
        super().__init__(*a, **k)

    def process_request(self, request, client_address):
        self.lines.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        self.lines.discard(request)
        super().shutdown_request(request)

    def server_close(self):
        """关门时把还连着的都挂断：引导页和小圆环会自己重连，连到接班的那个；不挂，它们一直跟旧的说话，刚贴的密钥新的不知道。"""
        super().server_close()
        for s in list(self.lines):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def server_bind(self):
        """标准库在这里会去查“127.0.0.1 叫什么名字”，有的电脑上一查就是几秒；用不着，跳过。"""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def main():
    certs.use_system()
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--tts", default=engine.default_tts(), choices=["auto"] + engine.TTS_NAMES)
    ap.add_argument("--speed", type=float, default=1.15)
    ap.add_argument("--threads", type=int, default=engine.threads())
    ap.add_argument("--mic", type=int, default=None)
    ap.add_argument("--barge-in", action="store_true", help="关闭回声消除时仍允许打断（戴耳机时用）")
    ap.add_argument("--log", default="", help="把输出写到文件（无控制台启动时用）")
    ap.add_argument("--no-aec", action="store_true", help="关闭回声消除，退回半双工")
    ap.add_argument("--wav", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--history-dir", default="", help="对话记录目录（默认环境变量 AV_HISTORY_DIR 或项目下 history/）")
    ap.add_argument("--no-history", action="store_true", help="对话记录不落盘，只在本次运行的内存里保留")
    ap.add_argument("--config", default="", help="配置文件路径（默认 AV_CONFIG_PATH / AV_CONFIG_DIR 或系统用户配置目录）")
    a = ap.parse_args()
    utf8_stdio()
    log_path = Path(a.log) if a.log else where.LOG
    if a.log:
        import faulthandler
        f = open(a.log, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stderr = f
        faulthandler.enable(f)
    if not (a.wav or a.out):
        usage.start()
        if first_run.wait_for_models(a.port, VoiceService._make_settings(a, True),
                                     lambda store, models: make_handler(Starting(a.port, store, models)), LocalServer):
            if os.name == "posix":      # 有些东西启动时就按“有哪些模型”定下来了：下好以后从头来一遍（还是这个进程号）
                usage.stop()
                os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
            elif not any(x.startswith("--tts") for x in sys.argv):
                a.tts = engine.default_tts()
    class Server(LocalServer):
        allow_reuse_address = os.name != "nt"      # Windows 上开着它，两份能占同一个端口
        request_queue_size = 32                    # 载入模型的工夫里来的都先排着

        def handle_error(self, request, client_address):
            if isinstance(sys.exc_info()[1], ConnectionError):
                return  # 客户端断开（悬浮窗重连、agent 被中断）属正常，不刷日志
            super().handle_error(request, client_address)

    try:      # 先占住门再载入模型、开大脑：晚来的那一份到这里就该走
        srv = Server(("127.0.0.1", a.port), BaseHTTPRequestHandler)
    except OSError as e:
        sys.exit(f"端口 {a.port} 被占着，这一份不开了：{e}")
    a.brain = True
    svc = VoiceService(a)
    keep_days = svc.settings.get("preferences").get("history_keep_days")
    svc.housekeeper = Housekeeper(history_dir=svc.history.dir if svc.history.persist else None, log_path=log_path,
                                  history_keep_days=chosen_days(keep_days))
    svc.housekeeper.start()
    if not svc.muted:
        svc.gate.opened()
    import updates
    svc.updater = updates.Updater(svc.tell_update, mode=lambda: svc.settings.get("preferences").get("update_mode") or "ask", quiet_for=svc.quiet_for,
                                  pick=lambda: svc.settings.get("preferences").get("download_from") or "auto")
    threading.Thread(target=svc.updater.watch, name="update-watch", daemon=True).start()
    threading.Thread(target=svc.mic_loop, daemon=True).start()
    threading.Thread(target=svc.watch_brain, name="brain-watch", daemon=True).start()
    quota.listeners.append(svc.quota_changed)
    svc.exam_model()
    threading.Thread(target=svc._rest_loop, name="rest", daemon=True).start()
    warmcopy.start(svc.quiet_for)
    first_run.ScreenWords.quietly(first_run._from(svc.settings))
    srv.RequestHandlerClass = make_handler(svc)
    srv.daemon_threads = True
    print(f"CangjieVoice 就绪 http://127.0.0.1:{a.port}（模型加载 {svc.load_s:.1f}s）", flush=True)
    print(f"对话记录：{svc.history.file_path('md') or '只留在内存（--no-history）'}", flush=True)
    print(f"配置后台：http://127.0.0.1:{a.port}/settings（配置文件 {svc.settings.path or '仅内存'}）", flush=True)
    first_run.greet(a.port, svc.settings)
    threading.Thread(target=first_run.FLOW.resume, name="setup-resume", daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        proc, svc._brain_process = getattr(svc, "_brain_process", None), None      # 是我关的，别又补开一个
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        svc.ducker.close()
        svc.player.save()


if __name__ == "__main__":
    main()
