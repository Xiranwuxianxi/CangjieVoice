"""电脑本身更多的事：静音、别睡、关屏幕、屏保、夜览、勿扰、省电、程序坞、桌面图标、耳机音箱、U 盘、配置和版本、定时关机、各个设置页。

pc.py 认不出来的话来这里认（parse），办的时候也由 pc.run 转过来（run）。三个平台各走各的系统接口。
系统不让程序直接改的（比如 Mac 的勿扰），就把那一页设置打开，并且说清楚还差他点一下，绝不说成已经弄好。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_LEAD = r"(?:(?:那|好|嗯|行|你|请|麻烦|给我|帮我|帮忙|现在|直接|就|再|先|能不能|可以|，|,|\s)*(?:把|将)?)"
_TAIL = r"(?:一下|吧|啊|呀|呗|了|吗|么|呢|\s)*"
_PC = r"(?:(?:这台|我的?)?(?:电脑|系统|windows|mac|笔记本)(?:上|里)?(?:的)?)"
_ON, _OFF = r"(?:打开|开启|启用|开一?下|开|进入|切换?到)", r"(?:关闭|关掉|关了|关上|停用|禁用|取消|退出|关一?下|关)"

# ---------------------------------------------------------------- 设置页：名字 → 各平台的那一页

_MACP = "x-apple.systempreferences:com.apple."
_PAGES: Tuple[Tuple[str, str, str, str], ...] = (      # 说法 | Mac | Windows | Linux（GNOME 设置的面板名）
    ("勿扰|免打扰|专注|勿扰模式|专注模式", "Focus-Settings.extension", "quiethours", "notifications"),
    ("夜览|夜灯|护眼|护眼模式|夜间模式", "Displays-Settings.extension", "nightlight", "display"),
    ("显示|显示器|屏幕|分辨率|屏幕镜像|镜像屏幕|外接显示器|刷新率|投屏", "Displays-Settings.extension", "display", "display"),
    ("声音|音量|音频|扬声器|输出设备", "Sound-Settings.extension", "sound", "sound"),
    ("蓝牙", "BluetoothSettings", "bluetooth", "bluetooth"),
    ("wifi|无线|无线网|无线网络", "wifi-settings-extension", "network-wifi", "wifi"),
    ("网络|网线|以太网", "Network-Settings.extension", "network-status", "network"),
    ("代理", "Network-Settings.extension", "network-proxy", "network"),
    ("vpn", "NetworkExtensionSettingsUI.NESettingsUIExtension", "network-vpn", "network"),
    ("热点|个人热点|移动热点", "Sharing-Settings.extension", "network-mobilehotspot", "wifi"),
    ("电池|电源|省电|低电量|低电量模式|省电模式|节能", "Battery-Settings.extension", "powersleep", "power"),
    ("睡眠|休眠|锁屏|自动锁屏|息屏", "Lock-Screen-Settings.extension", "powersleep", "power"),
    ("屏保|屏幕保护|屏幕保护程序", "Wallpaper-Settings.extension", "lockscreen", "background"),
    ("壁纸|桌面背景|桌面壁纸|背景", "Wallpaper-Settings.extension", "personalization-background", "background"),
    ("外观|主题|个性化|颜色", "Appearance-Settings.extension", "personalization", "background"),
    ("程序坞|dock|任务栏|桌面与程序坞|桌面", "Desktop-Settings.extension", "taskbar", "ubuntu"),
    ("键盘|快捷键", "Keyboard-Settings.extension", "easeofaccess-keyboard", "keyboard"),
    ("输入法|语言|地区|语言和地区", "Localization-Settings.extension", "regionlanguage", "region"),
    ("鼠标|鼠标速度|光标速度", "Mouse-Settings.extension", "mousetouchpad", "mouse"),
    ("触控板|触摸板", "Trackpad-Settings.extension", "devices-touchpad", "mouse"),
    ("打印机|打印|扫描仪|打印机与扫描仪", "Print-Scan-Settings.extension", "printers", "printers"),
    ("通知|消息通知", "Notifications-Settings.extension", "notifications", "notifications"),
    ("隐私|隐私与安全性|隐私和安全|权限|安全", "settings.PrivacySecurity.extension", "privacy", "privacy"),
    ("辅助功能|无障碍|轻松使用", "Accessibility-Settings.extension", "easeofaccess", "universal-access"),
    ("更新|系统更新|软件更新", "Software-Update-Settings.extension", "windowsupdate", "info-overview"),
    ("存储|存储空间|磁盘空间|储存空间", "settings.Storage", "storagesense", "info-overview"),
    ("开机启动|启动项|开机启动项|自启动|登录项", "LoginItems-Settings.extension", "startupapps", "applications"),
    ("默认软件|默认应用|默认程序|默认浏览器", "Desktop-Settings.extension", "defaultapps", "default-apps"),
    ("时间|日期|日期和时间|时区", "Date-Time-Settings.extension", "dateandtime", "datetime"),
    ("用户|账户|账号|用户和群组", "Users-Groups-Settings.extension", "yourinfo", "user-accounts"),
    ("密码|锁屏密码|指纹|触控id", "Touch-ID-Settings.extension", "signinoptions", "user-accounts"),
    ("共享", "Sharing-Settings.extension", "crossdevice", "sharing"),
    ("屏幕使用时间", "Screen-Time-Settings.extension", "about", "info-overview"),
    ("siri|语音助手", "Siri-Settings.extension", "privacy-speech", "search"),
    ("关于|关于本机|系统信息|电脑信息", "SystemProfiler.AboutExtension", "about", "info-overview"),
)
PAGES: Dict[str, Tuple[str, str, str]] = {k: (m, w, x) for ks, m, w, x in _PAGES for k in ks.split("|")}
# 光说名字、不带“设置”二字也肯定是要去那一页的。“打开键盘 / 鼠标 / 屏幕”太含糊，不算
_BARE = {"勿扰", "免打扰", "勿扰模式", "专注", "专注模式", "辅助功能", "分辨率", "热点", "个人热点", "移动热点", "开机启动项", "启动项", "登录项", "镜像屏幕", "屏幕镜像",
         "低电量模式", "省电模式"}


def page(name: str) -> str:
    """这一页设置的地址；没有返回空串。"""
    got = PAGES.get(re.sub(r"\s", "", name).lower())
    if got is None:
        return ""
    return _MACP + got[0] if MAC else "ms-settings:" + got[1] if WIN else got[2]


def open_page(name: str) -> bool:
    at = page(name)
    if not at:
        return False
    if MAC:
        return subprocess.run(["/usr/bin/open", at], capture_output=True, timeout=8).returncode == 0
    if WIN:
        os.startfile(at)      # type: ignore[attr-defined]
        return True
    for exe in ("gnome-control-center", "systemsettings"):
        if shutil.which(exe):
            subprocess.Popen([exe] + ([at] if exe.startswith("gnome") else []), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True
    return False


# ---------------------------------------------------------------- 听懂

_SPAN = r"(?P<n>\d+(?:\.\d+)?|半|[零一二两三四五六七八九十百]+)(?:个)?(?P<half>半)?(?P<u>秒钟?|分钟|分|小时|钟头|刻钟)"
_OFFS = r"(?P<w>关机|关电脑|(?<=电脑)关(?:掉|了|上)|重启|重新启动|睡眠|休眠|锁屏)"


def _seconds(m: "re.Match") -> float:
    from calc import number
    n = 0.5 if m["n"] == "半" else float(number(m["n"]) or 0)
    n += 0.5 if m["half"] else 0
    return n * {"秒": 1, "分": 60, "刻": 900}.get(m["u"][0], 3600)


def _kind(w: str) -> str:
    return "restart" if w.startswith("重") else "sleep" if w in ("睡眠", "休眠") else "lock" if w == "锁屏" else "off"


def _later(s: str, now: Optional[float] = None) -> Optional[Tuple[str, float]]:
    """“半小时后关机”“晚上十一点关机”“定时关机晚上十一点” → (做什么, 几秒之后)。"""
    now = time.time() if now is None else now
    m = re.fullmatch(rf"{_LEAD}(?:过|等)?{_SPAN}(?:之后|以后|后)?(?:自动|再|就|给我|帮我|把电脑)*{_OFFS}{_TAIL}", s) \
        or re.fullmatch(rf"{_LEAD}(?:定时|设置?(?:一?个)?定时)?{_OFFS}(?:，|,|在|到)?{_SPAN}(?:之后|以后|后){_TAIL}", s)
    if m:
        sec = _seconds(m)
        return (_kind(m["w"]), sec) if 1 <= sec <= 86400 else None
    part = r"(?P<p>今晚|今天晚上|晚上|夜里|凌晨|早上|上午|中午|下午)?(?P<h>\d{1,2}|[零一二两三四五六七八九十]+)点(?:钟|整)?(?P<mi>半|一刻|三刻|\d{1,2}分?|[零一二三四五六七八九十]+分?)?"
    m = re.fullmatch(rf"{_LEAD}(?:今天)?{part}(?:的时候)?(?:自动|准时|再|就|给我|帮我|把电脑)*{_OFFS}{_TAIL}", s) \
        or re.fullmatch(rf"{_LEAD}(?:定时|设置?(?:一?个)?定时){_OFFS}(?:，|,|在|到)?{part}{_TAIL}", s)
    if not m:
        return None
    from calc import number
    h = int(number(m["h"]) or 0)
    raw = (m["mi"] or "").rstrip("分")
    mi = {"": 0, "半": 30, "一刻": 15, "三刻": 45}.get(raw)
    mi = int(number(raw) or 0) if mi is None else mi
    if h > 24 or mi > 59:
        return None
    p = m["p"] or ""
    t = time.localtime(now)
    at = lambda hh: time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mi, 0, 0, 0, -1))
    if p in ("今晚", "今天晚上", "晚上", "夜里") and h == 12:
        h = 24
    elif p in ("今晚", "今天晚上", "晚上", "下午", "夜里") and h < 12 and not (p == "夜里" and h < 6):
        h += 12
    when = at(h)
    if not p and h <= 12 and when <= now:      # 没说上午下午：取接下来最近的那个
        when = at(h + 12)
    if when <= now:
        when = at(h + 24)
    return _kind(m["w"]), when - now


def parse(text: str) -> Optional[Tuple[str, object]]:
    s = re.sub(r"[\s。.!！?？~～]+$", "", str(text or "").strip()).lower()
    if not s or len(s) > 30 or re.search(r"怎么|如何|为什么|什么意思|是什么$", s) or re.match(r"(?:不要|别|先别|不用)(?!让|休眠|睡|锁|自动|息|黑)", s):
        return None
    full = lambda pat: re.fullmatch(_LEAD + rf"(?:{pat})" + _TAIL, s, re.I)
    got = _later(s)
    if got is not None:
        return "later", got
    if full(r"(?:取消|别|不要|停掉?)(?:刚才的?)?(?:定时|自动)(?:关机|重启|睡眠|锁屏)|(?:刚才的?)?(?:定时|自动)(?:关机|重启)(?:取消|不要)"):
        return "later-off", None
    if full(rf"{_PC}?(?:取消|关掉|关闭|解除)静音|{_PC}?(?:取消|关掉|解除)(?:一下)?静音|{_PC}静音(?:取消|关掉|关了)|{_PC}?(?:打开|恢复)声音"):
        return "mute", False
    if full(rf"{_PC}?静音|{_PC}?(?:的)?(?:声音|音量)(?:给我)?(?:关掉|关了|关闭|静音)|(?:关掉|关闭|关了){_PC}的?声音|{_PC}?(?:打开|开启)静音"):
        return "mute", True
    # 别睡 / 恢复
    m = re.fullmatch(_LEAD + rf"(?:(?:接下来|未来)?{_SPAN}(?:之内|以内|内|里)?)?(?:不要|别|不准|禁止|不)(?:让|叫)?{_PC}?(?:屏幕)?(?:自动)?(?:休眠|睡眠|睡觉|睡着?|锁屏|息屏|熄屏|黑屏|黑|关屏幕?|变黑){_TAIL}", s) \
        or re.fullmatch(_LEAD + rf"(?:保持|让)?{_PC}?(?:屏幕)?(?:一直)?(?:保持)?(?:常亮|亮着|唤醒|别睡|醒着)(?:{_SPAN})?{_TAIL}", s)
    if m:
        return "awake", _seconds(m) if m["n"] else 0.0
    if full(rf"(?:恢复|打开|允许){_PC}?(?:的)?(?:自动)?(?:休眠|睡眠|锁屏|息屏)|{_PC}?可以(?:休眠|睡觉?|锁屏)|取消(?:常亮|保持唤醒|防休眠)|不用(?:一直)?亮着"):
        return "awake-off", None
    if full(r"(?:关掉?|关闭|关上|熄灭|熄)(?:一下)?(?:电脑)?(?:的)?(?:显示器|屏幕)|(?:电脑)?(?:显示器|屏幕)(?:给我)?(?:关掉|关了|关上|关一下|关闭|熄了|熄灭)|息屏|熄屏|黑屏"):
        return "screen-off", None
    if full(r"(?:打开|启动|开始|进入|开)(?:屏保|屏幕保护(?:程序)?)|屏保(?:打开|开)"):
        return "saver", None
    for name, what in (("night", r"夜览|夜灯|护眼(?:模式)?|夜间护眼"), ("dnd", r"勿扰(?:模式)?|免打扰(?:模式)?|专注(?:模式)?"),
                       ("lowpower", r"低电量模式|省电模式|节电模式|节能模式"), ("dock", r"程序坞|dock栏?|任务栏"), ("icons", r"桌面(?:上)?的?(?:图标|文件)")):
        on, off = (r"(?:显示|打开|恢复|别隐藏|不要隐藏)", r"(?:自动)?(?:隐藏|藏起来|收起来?|关掉)") if name in ("dock", "icons") else (_ON, _OFF)
        if full(rf"{on}(?:一下)?(?:{what})|(?:{what})(?:给我)?{on}"):
            return name, True
        if full(rf"{off}(?:一下)?(?:{what})|(?:{what})(?:给我)?(?:都)?{off}"):
            return name, False
    # 耳机音箱
    m = full(r"(?:声音|音频|音乐)(?:给我)?(?:切换?|换|改|放|输出)?(?:到|成|用|从)(?P<a>.{1,16}?)(?:里|上)?(?:出来|放|输出|播放?)?|(?:用|换成?|切换?到)(?P<b>[^，,]{0,8}(?:耳机|音箱|扬声器|喇叭|音响))(?:放|听|播放?|输出|出声)?")
    if m and not re.search(r"\d|[最大小高低]|百分", m["a"] or ""):
        return "output", (m["a"] or m["b"]).strip()
    if full(r"(?:换|切换?)(?:一?个|一下)?(?:声音|音频)?的?(?:输出|播放)设备|(?:有|能用|可以用)(?:哪些|什么)(?:声音|音频)?(?:输出)?(?:设备|音箱|耳机)"):
        return "output", ""
    m = full(r"(?P<v>连接|连上|连一?下|连(?=我的?|蓝牙|耳机|音箱|音响|airpods)|断开|断掉)(?:一下)?(?:我的?)?(?:蓝牙)?(?:的)?(?P<a>[^，,]{0,10}?(?:耳机|音箱|音响|鼠标|键盘|手柄|airpods[^，,]{0,6}))")
    if m:
        return "link", (m["a"], m["v"].startswith("连"))
    if full(r"(?:安全)?(?:弹出|推出|拔掉|退出|移除)(?:一下)?(?:我的?)?(?:u盘|优盘|移动硬盘|外接硬盘|外接盘)|(?:u盘|优盘|移动硬盘|外接硬盘)(?:给我)?(?:安全)?(?:弹出|推出|退出)(?:来|去)?"):
        return "eject", None
    if MAC and (m := full(r"(?:安全)?(?:弹出|推出)(?:一下)?(?P<a>.{2,26}?)(?:的)?(?:安装盘|磁盘|映像)?|(?P<b>.{2,26}?)(?:的)?(?:安装盘|磁盘|映像)?(?:给我)?(?:安全)?(?:弹出|推出)(?:来|去)?")):
        got = disks_like(m["a"] or m["b"])
        if got:      # 真有叫这个名字的盘才算；“弹出菜单”不归这里
            return ("eject" if len(got) == 1 else "eject-which"), tuple(got)
    m = full(r"(?:打开|启动|运行)(?:一下)?(?P<a>.{2,26}?)|(?P<b>.{2,26}?)(?:给我)?打开")
    if m and (got := from_installer(m["a"] or m["b"])) is not None:
        return "swap-copy", got
    # 问一句就答
    ask = r"(?:你|看看?|看一?下|查一?下|查看|告诉我|我想知道|请问|帮我|\s)*"
    q = lambda pat: re.fullmatch(ask + rf"(?:{pat})" + r"(?:了|啊|呀|呢|吗|来着|\s)*", s, re.I)
    if q(rf"(?:{_PC}|我的?|本机的?)?(?:的)?ip(?:地址)?(?:是)?(?:多少|什么|啥)?"):
        return "ip", None
    if q(rf"(?:有|附近有|能连|搜到)(?:哪些|什么|几个)(?:wi-?\s?fi|无线网络?|网络)|(?:附近的?)(?:wi-?\s?fi|无线网络?)(?:列表)?"):
        return "wifis", None
    if q(rf"(?:测|测试|测一?下|跑一?下)(?:一下)?{_PC}?的?(?:网速|网络速度)|(?:现在)?网速(?:多少|怎么样|多快|快不快)"):
        return "speed", None
    if q(rf"{_PC}?(?:的)?(?:系统)?版本(?:号)?(?:是)?(?:多少|什么|哪个|几)?|{_PC}(?:是)?(?:什么|哪个)(?:系统|版本)"):
        return "version", None
    if q(rf"{_PC}(?:的)?(?:配置|型号|参数|硬件)(?:信息)?(?:是)?(?:什么|怎么样|多少|啥)?|(?:这|{_PC})(?:电脑)?(?:是)?(?:什么|啥|多大)(?:配置|型号|牌子|处理器|芯片|内存)|(?:什么|啥)(?:配置|型号)的?电脑"):
        return "specs", None
    if q(rf"{_PC}?(?:的)?电池(?:的)?(?:健康度?|损耗|寿命|好不好|状况|循环次数)(?:怎么样|多少|如何|好吗)?"):
        return "battery-health", None
    if q(rf"(?:现在)?(?:有)?(?:哪些|什么)(?:软件|程序|应用)(?:正在|在|还)?(?:运行|开着|跑)|(?:现在)?(?:都)?开(?:着|了)(?:哪些|什么)(?:软件|程序|应用)?"):
        return "running", None
    m = q(r"(?P<a>[^，,]{1,14}?)(?:现在)?(?:占|用|吃)(?:了|用)?(?:多少|多大)(?:的)?(?:内存|运存)")
    if m and not re.search(r"电脑|系统|一共|总共", m["a"]):
        return "memory-of", m["a"]
    if q(rf"(?:检查|看看|查|有没有)(?:一下)?{_PC}?(?:的)?(?:有没有)?(?:系统|软件)?更新"):
        return "page", "系统更新"
    # 剪贴板
    clip = r"(?:剪贴板|剪切板|粘贴板|我?(?:刚才?|刚刚)?复制(?:的|了)(?:东西|内容|文字)?)"
    if q(rf"(?:念|读|念出来|读出来|朗读)(?:一下|一遍|给我听)?{clip}(?:里的?|上的?)?(?:内容|文字|东西)?|{clip}(?:里|上)?(?:的)?(?:内容)?(?:现在)?(?:有|是|都有)?(?:什么|啥)(?:内容|东西)?|我?(?:刚才?|刚刚)复制了?(?:什么|啥)"):
        return "clip", None
    if full(r"(?:清空|清除|清掉|清理)(?:一下)?(?:剪贴板|剪切板|粘贴板)|(?:剪贴板|剪切板|粘贴板)(?:给我)?(?:清空|清掉|清了)"):
        return "clip-clear", None
    from calc import number
    m = full(r"(?:随机)?(?:生成|来|给我|弄|想|起)(?:一?个)?(?:(?P<n>\d{1,2}|[一二三四五六七八九十]{1,3})位的?)?(?:随机|新|安全|强|复杂)?的?密码")
    if m:
        return "password", max(8, min(64, int(number(m["n"] or "16") or 16)))
    # 鼠标快慢
    m = full(r"(?:鼠标|光标|指针)(?:的)?(?:速度)?(?:给我)?(?:再)?(?:调|变|弄|移动|走)?(?:得|的)?(?P<d>快|慢)(?:一?点儿?|一?些)?|(?:鼠标|光标)太(?P<e>快|慢)")
    if m:
        return "mouse-speed", 1 if m["d"] == "快" or m["e"] == "慢" else -1
    if full(r"(?:分辨率)(?:给我)?(?:调|改|换|设|设置)?(?:成|到|为)?.{0,12}|(?:改|调|换)(?:一下)?分辨率.{0,8}|(?:屏幕)?镜像(?:屏幕|显示)?|(?:换|改)(?:一?[张个]|一下)?(?:桌面)?(?:的)?(?:壁纸|桌面背景)|连(?:上|接)?(?:一下)?(?:家里的?|公司的?|别的|其他)?(?:wi-?\s?fi|无线网)|wi-?\s?fi密码(?:是)?(?:多少|什么)"):
        for k, name in (("分辨率", "分辨率"), ("镜像", "镜像屏幕"), ("壁纸", "壁纸"), ("背景", "壁纸")):
            if k in s:
                return "page", name
        return "page", "wifi"
    if full(r"(?:打开|开启|开)(?:摄像头|相机|照相机)|拍(?:一?[张个]|一下)?(?:照片?|自拍)|录(?:一?[段个])?(?:录)?音|打开录音机?"):
        return "tool", "录音" if "音" in s else "相机"
    m = full(r"(?:打开|去|到|进入?|切到|看看?|调出来?)(?:一下)?(?:电脑的?|系统的?)?(?P<a>.{1,10}?)(?:的)?(?:设置|选项|偏好设置)(?:页面?|界面|那一?页)?|(?:打开|开启|开)(?P<b>.{2,8})|设置一?下?(?P<c>.{2,8})")
    if m:
        name = re.sub(r"\s|的$", "", m["a"] or m["b"] or m["c"] or "")
        if name in PAGES and (m["a"] or m["c"] or name in _BARE):
            return "page", name
    return None


RISKY = ("later", "eject-which", "swap-copy")


def question(name: str, v) -> str:
    if name == "eject-which":
        return f"有 {len(v)} 张盘都像：{'、'.join(d + ('（上面的软件正开着）' if on_disk(d) else '') for d in v)}。弹哪张？说第几张，或者说都弹。"
    if name == "swap-copy":
        return f"现在开着的{v[0]}是从安装盘里直接开的，不是装好的那份{'（' + v[3] + '）' if v[3] else ''}。要退掉它，换成装好的吗？"
    if name == "later":
        return f"{say_wait(v[1])}{NAMES[v[0]]}，到时候没保存的可能会丢，要定吗？" if v[0] in ("off", "restart") else ""
    return ""


NAMES = {"off": "关机", "restart": "重启", "sleep": "睡眠", "lock": "锁屏"}


def say_wait(sec: float) -> str:
    n = round(sec / 60)
    if n < 1:
        return f"{round(sec)} 秒后"
    if n < 60:
        return f"{n} 分钟后"
    t = time.localtime(time.time() + sec)
    day = "明天" if t.tm_yday != time.localtime().tm_yday else ""
    return f"{day}{t.tm_hour} 点{f' {t.tm_min} 分' if t.tm_min else ''}"


# ---------------------------------------------------------------- 动手

def _sh(*args: str, timeout: float = 8.0) -> str:
    p = subprocess.run(list(args), capture_output=True, timeout=timeout, creationflags=_HIDDEN)
    if p.returncode:
        raise OSError(p.stderr.decode("utf-8", "replace").strip()[:200] or f"{args[0]} 失败")
    return p.stdout.decode("utf-8", "replace").strip()


_timers: List[threading.Timer] = []
_awake: List[subprocess.Popen] = []


def set_later(what: str, sec: float, do: Optional[Callable[[], object]] = None) -> None:
    drop_later()

    def go():
        import power
        power.run(what)      # 关机、重启：到点了还会再留 20 秒，说“取消关机”就不关
    t = threading.Timer(sec, do or go)
    t.daemon = True
    _timers.append(t)
    t.start()


def drop_later() -> bool:
    had = any(t.is_alive() for t in _timers)
    while _timers:
        _timers.pop().cancel()
    return had


def _awake_off() -> bool:
    had = any(p.poll() is None for p in _awake)
    while _awake:
        p = _awake.pop()
        if p.poll() is None:
            p.terminate()
    return had


# 守着我的进程：我退出了它也跟着退，不会让电脑从此不睡（跟 Mac 上的 -w 一样）
_WIN_AWAKE = ("import ctypes,sys\nk=ctypes.windll.kernel32\nk.OpenProcess.restype=ctypes.c_void_p\nk.SetThreadExecutionState(0x80000003)\n"
              "h=k.OpenProcess(0x100000,False,int(sys.argv[2]))\nk.WaitForSingleObject(ctypes.c_void_p(h),int(float(sys.argv[1])*1000))")


def _awake_on(sec: float) -> None:
    _awake_off()
    if MAC:      # -w：我退出了它也跟着退，不会让电脑从此不睡
        _awake.append(subprocess.Popen(["/usr/bin/caffeinate", "-di", "-w", str(os.getpid())] + (["-t", str(int(sec))] if sec else [])))
    elif WIN:
        _awake.append(subprocess.Popen([sys.executable, "-I", "-c", _WIN_AWAKE, str(sec or 86400), str(os.getpid())], creationflags=_HIDDEN))
    else:
        import linuxsys
        _awake.append(linuxsys.awake(int(sec)))
    time.sleep(0.15)
    if _awake[-1].poll() is not None:
        raise OSError("没让它保持醒着")


def mute(on: bool) -> bool:
    if MAC:
        import macsys
        got = macsys.script(f"set volume output muted {'true' if on else 'false'}\nreturn output muted of (get volume settings)")
        return got == ("true" if on else "false")
    if WIN:
        import pc
        return pc.win_mute(on) is on
    import linuxsys
    return linuxsys.mute(on)


def _night(on: bool) -> Optional[bool]:
    """夜览。None = 这个系统不让程序开。"""
    if MAC:
        try:
            import objc
            ns: dict = {}
            objc.loadBundle("CoreBrightness", ns, "/System/Library/PrivateFrameworks/CoreBrightness.framework")
            c = ns["CBBlueLightClient"].alloc().init()
            return bool(c.setEnabled_(on))
        except Exception:  # noqa: BLE001 私有接口，系统升级后可能没了
            return None
    if WIN:
        return None
    import linuxsys
    return linuxsys.gnome("org.gnome.settings-daemon.plugins.color", "night-light-enabled", "true" if on else "false") == ("true" if on else "false")


def _dnd(on: bool) -> Optional[bool]:
    if MAC or WIN:
        return None
    import linuxsys
    return linuxsys.gnome("org.gnome.desktop.notifications", "show-banners", "false" if on else "true") == ("false" if on else "true")


def _lowpower(on: bool) -> Optional[bool]:
    if MAC or WIN:
        return None
    import linuxsys
    linuxsys.sh("powerprofilesctl", "set", "power-saver" if on else "balanced")
    return linuxsys.sh("powerprofilesctl", "get") == ("power-saver" if on else "balanced")


def _dock(show: bool) -> bool:
    if MAC:
        import macsys
        got = macsys.script(f'tell application "System Events" to tell dock preferences\nset autohide to {"false" if show else "true"}\nreturn autohide\nend tell')
        return got == ("false" if show else "true")
    if WIN:
        import ctypes
        from ctypes import wintypes

        class Data(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT), ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]
        d = Data()
        d.cbSize = ctypes.sizeof(Data)
        d.hWnd = ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None)
        d.lParam = 2 if show else 1      # ABS_ALWAYSONTOP / ABS_AUTOHIDE
        call = ctypes.windll.shell32.SHAppBarMessage
        call(10, ctypes.byref(d))
        return bool(call(4, ctypes.byref(d)) & 1) is not show
    import linuxsys
    key = ("org.gnome.shell.extensions.dash-to-dock", "dock-fixed")
    return linuxsys.gnome(*key, "true" if show else "false") == ("true" if show else "false")


def _icons(show: bool) -> bool:
    if MAC:
        _sh("/usr/bin/defaults", "write", "com.apple.WindowManager", "StandardHideDesktopIcons", "-bool", "false" if show else "true")
        return _sh("/usr/bin/defaults", "read", "com.apple.WindowManager", "StandardHideDesktopIcons") == ("0" if show else "1")
    if WIN:
        import ctypes
        u = ctypes.windll.user32
        u.FindWindowW.restype = u.FindWindowExW.restype = ctypes.c_void_p
        u.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        u.IsWindowVisible.argtypes = [ctypes.c_void_p]
        view = u.FindWindowExW(u.FindWindowW("Progman", None), None, "SHELLDLL_DefView", None)
        top = None
        while not view:      # 换过壁纸之后它会搬到 WorkerW 下面
            top = u.FindWindowExW(None, top, "WorkerW", None)
            if not top:
                raise OSError("没找到桌面")
            view = u.FindWindowExW(top, None, "SHELLDLL_DefView", None)
        icons = u.FindWindowExW(view, None, "SysListView32", None)
        if bool(u.IsWindowVisible(icons)) is not show:
            u.SendMessageW(view, 0x0111, 0x7402, 0)
            time.sleep(0.2)
        return bool(u.IsWindowVisible(icons)) is show
    raise OSError("这个桌面不让程序藏图标")


def _screen_off() -> None:
    if MAC:
        _sh("/usr/bin/pmset", "displaysleepnow")
    elif WIN:
        import ctypes
        ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
    else:
        import linuxsys
        linuxsys.screen_off()


def _saver() -> None:
    if MAC:
        _sh("/usr/bin/open", "-a", "ScreenSaverEngine")
    elif WIN:
        import ctypes
        ctypes.windll.user32.PostMessageW(ctypes.windll.user32.GetDesktopWindow(), 0x0112, 0xF140, 0)
    else:
        import linuxsys
        linuxsys.first(("xdg-screensaver", "activate"), ("gnome-screensaver-command", "-a"))


# ---------------------------------------------------------------- 耳机音箱

def outputs() -> List[Tuple[object, str, bool]]:
    if MAC:
        import macaudio
        return macaudio.outputs()
    if WIN:
        raise OSError("Windows 不让程序换输出设备")
    import linuxsys
    return linuxsys.outputs()


def use_output(key) -> bool:
    if MAC:
        import macaudio
        return macaudio.use(key)
    import linuxsys
    return linuxsys.use_output(key)


_BUILTIN = re.compile(r"扬声器|音箱|喇叭|外放|内置|speaker|built-?in|internal", re.I)
_PHONES = re.compile(r"耳机|headphone|headset|airpod|buds|earpod|beats|耳麦", re.I)


def pick(said: str, names: List[str]) -> Optional[int]:
    """说的是哪一个。认不准返回 None。"""
    low = re.sub(r"\s|的|我", "", said).lower()
    hit = [i for i, n in enumerate(names) if low and (low in n.lower().replace(" ", "") or n.lower().replace(" ", "") in low)]
    if len(hit) != 1:
        for kind, word in ((_PHONES, r"耳机|耳麦|airpod"), (_BUILTIN, r"音箱|扬声器|喇叭|外放|电脑|内置")):
            if re.search(word, low):
                hit = [i for i, n in enumerate(names) if kind.search(n)]
                break
    return hit[0] if len(hit) == 1 else None


def _output(said: str) -> str:
    if WIN:
        open_page("声音")
        return "Windows 不让我直接换，声音设置打开了，在“输出”里点一下就行。"
    got = outputs()
    names = [n for _k, n, _on in got]
    if not said:
        now = next((n for _k, n, on in got if on), "")
        rest = [n for _k, n, on in got if not on]
        return f"现在用的是{now}，" + (f"还能换成{'、'.join(rest)}，说一个就行。" if rest else "没有别的可以换。")
    i = pick(said, names)
    if i is None:
        return f"没看到{said}，现在能用的有{'、'.join(names)}。"
    if got[i][2]:
        return f"本来就是从{names[i]}出声。"
    if not use_output(got[i][0]):
        raise OSError("没换过去")
    return f"声音换到{names[i]}了。"


_MAC_BT = r"""
import sys, time
import objc
ns = {}
objc.loadBundle("IOBluetooth", ns, "/System/Library/Frameworks/IOBluetooth.framework")
D = ns["IOBluetoothDevice"]
if len(sys.argv) == 1:
    for d in D.pairedDevices() or []:
        print(f"{d.addressString()}\t{d.name()}\t{int(bool(d.isConnected()))}")
else:
    d, on = D.deviceWithAddressString_(sys.argv[1]), sys.argv[2] == "1"
    d.openConnection() if on else d.closeConnection()
    end = time.monotonic() + 6
    while time.monotonic() < end and bool(d.isConnected()) is not on:
        time.sleep(0.2)
    print(int(bool(d.isConnected())))
"""


def _mac_bt(*args: str) -> str:
    p = subprocess.run([sys.executable, "-c", _MAC_BT, *args], capture_output=True, timeout=15)
    if p.returncode:      # 没有蓝牙权限时系统会直接杀掉这个小进程
        raise OSError("没有蓝牙权限：系统设置 › 隐私与安全性 › 蓝牙 里打开 CangjieVoice")
    return p.stdout.decode("utf-8", "replace").strip()


def _link(said: str, on: bool) -> str:
    if WIN:
        open_page("蓝牙")
        return f"Windows 不让我直接{'连' if on else '断'}，蓝牙设置打开了，点一下它就行。"
    if MAC:
        rows = [ln.split("\t") for ln in _mac_bt().splitlines() if ln.count("\t") == 2]
        paired = {r[1]: r[0] for r in rows}
    else:
        import linuxsys
        paired = linuxsys.paired()
    if not paired:
        return "这台电脑还没有配对过蓝牙设备。"
    names = list(paired)
    i = pick(said, names)
    if i is None and re.fullmatch(r"(?:蓝牙)?(?:耳机|音箱|音响)", said) and len(names) == 1:
        i = 0
    if i is None:
        return f"没认出是哪个，配对过的有{'、'.join(names[:5])}，说名字就行。"
    if MAC:
        ok = _mac_bt(paired[names[i]], "1" if on else "0").endswith("1") is on
    else:
        import linuxsys
        ok = linuxsys.link(paired[names[i]], on)
    if ok:
        return f"{names[i]}{'连上' if on else '断开'}了。"
    return f"{names[i]}没{'连上，看看它开着没、在不在旁边' if on else '断开'}。"


def disks() -> List[str]:
    """接着的盘、打开的安装盘叫什么（Mac）。只看名字，不进去翻：一翻系统就弹窗问权限。"""
    try:
        return sorted(d for d in os.listdir("/Volumes") if not d.startswith(".") and not os.path.islink("/Volumes/" + d) and os.path.ismount("/Volumes/" + d))
    except OSError:
        return []


def _flat(s: str) -> str:
    return re.sub(r"[\W_]+", "", str(s or "")).lower()


def disks_like(name: str) -> List[str]:
    """他说的是哪张盘。同名的第二张，系统会叫它“X 1”：光说 X，两张都算。"""
    k, have = _flat(name), disks()
    return [d for d in have if k and k in (_flat(d), _flat(re.sub(r" \d+$", "", d)))] or [d for d in have if len(k) >= 3 and k in _flat(d)]


def pick_disk(text: str, options) -> Optional[Tuple[str, ...]]:
    """问了“弹哪张”之后他答的：第几张、全名、都弹。答的不是这个就返回 None。"""
    s = re.sub(r"[\s。.!！]+$", "", str(text or "").strip())
    if re.fullmatch(r"(?:两|二|三|几|这)?(?:张|个)?(?:全部|全|都)(?:给我)?(?:弹出?|推出|要)?(?:来|去|了|吧|掉)*", s):
        return tuple(options)
    m = re.fullmatch(r"(?:弹出?|推出)?第([一二两三四五1-5])[张个]?(?:盘)?(?:吧|啊)?", s)
    if m:
        i = "一二三四五".find(m[1].replace("两", "二")) if not m[1].isdigit() else int(m[1]) - 1
        return (options[i],) if 0 <= i < len(options) else None
    k = _flat(re.sub(r"^(?:弹出?|推出|就|是)+|(?:那张|那个|这张|这个)?(?:吧|啊|呀)*$", "", s))
    return next(((d,) for d in options if _flat(d) == k), None)


def on_disk(disk: str) -> List[str]:
    """正从这张盘上开着的软件。"""
    try:
        out = _sh("/bin/ps", "-axo", "comm=")
    except (OSError, subprocess.SubprocessError):
        return []
    return list(dict.fromkeys(re.findall(rf"^/Volumes/{re.escape(disk)}/(?:.*/)?([^/]+)\.app/Contents/MacOS/", out, re.M)))


def _eject_disks(names) -> str:
    done, busy = [], []
    for d in names:
        using = on_disk(d)
        if using:
            busy.append(f"{d}没弹：{'、'.join(using)}正从这张盘上开着，先退出它")
            continue
        try:
            _sh("/usr/sbin/diskutil", "eject", "/Volumes/" + d, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass      # 成没成只看盘还在不在
        if d in disks():
            busy.append(f"{d}没弹出来，还有东西在用它")
        else:
            done.append(d)
    return "；".join(([f"{'、'.join(done)}弹出来了"] if done else []) + busy) + "。"


def from_installer(name: str) -> Optional[Tuple[str, str, str, str]]:
    """开着的是安装盘里的那份，而电脑上另有装好的 → (名字, 开着的那份, 装好的那份, 装好的版本)；不是这种情况返回 None。"""
    if not MAC or re.search(r"(?:文件夹|目录|设置)$", name):
        return None
    from desktop import apps
    from desktop.backends.macos import native
    app, n = apps.default_index().resolve(name, wait=False), native()
    if not app.path or n is None or not n.trusted():
        return None
    there = [at for _, at in n.copies(app.path)]
    if not there or not all(at.startswith("/Volumes/") for at in there):
        return None
    try:
        import plistlib
        with open(os.path.join(app.path, "Contents", "Info.plist"), "rb") as f:
            version = str(plistlib.load(f).get("CFBundleShortVersionString") or "")
    except Exception:  # noqa: BLE001 —— 读不到版本就不说版本
        version = ""
    return app.label or name, there[0], app.path, version


def _swap_copy(name: str, old: str, new: str, _version: str) -> str:
    """正常退掉安装盘里的那份，等它真没了，再开装好的。它不肯退（在问保存）就不硬来。"""
    from desktop.backends.macos import native
    n = native()
    if not all([n.quit_app(pid, 6.0) for pid, at in n.copies(new) if at.startswith("/Volumes/")]):
        return f"{name}还没退，看看它是不是在问保存。退了再跟我说打开{name}。"
    _sh("/usr/bin/open", new)
    front = n.bring_app(new, 8.0)
    if not any(os.path.realpath(at) == os.path.realpath(new) for _, at in n.copies(new)):
        return f"旧的退掉了，装好的{name}还没开起来，再说一次打开{name}。"
    return f"换好了，现在开着的是装好的{name}{'。' if front else '，不过窗口没到最前面。'}"


def _eject() -> str:
    if MAC:
        import macsys
        got = macsys.script('tell application "Finder"\nset n to name of every disk whose ejectable is true\n'
                            'repeat with d in n\neject disk d\nend repeat\nset AppleScript\'s text item delimiters to "\t"\nreturn n as text\nend tell', timeout=30)
        names = [x for x in got.split("\t") if x]
    elif WIN:
        import pc
        got = pc._ps("$s=New-Object -ComObject Shell.Application;$l=@(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=2');"
                     "foreach($d in $l){$s.Namespace(17).ParseName($d.DeviceID).InvokeVerb('Eject')};Start-Sleep 2;"
                     "$left=@(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=2').DeviceID;($l|?{$left -notcontains $_.DeviceID}).DeviceID -join \"`t\";if($left){'!'}", 20.0)
        if got.endswith("!"):
            raise OSError("还有东西在用它")
        names = [x + "盘" for x in got.split("\t") if x]
    else:
        import linuxsys
        names = linuxsys.eject_all()
    return f"{'、'.join(names)}弹出来了，可以拔了。" if names else "没看到插着的 U 盘。"


# ---------------------------------------------------------------- 问一句就答

def ip() -> str:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("223.5.5.5", 53))      # UDP 的 connect 不发包，只是看系统会从哪个网口出去
            got = s.getsockname()[0]
        except OSError:
            return "现在没连网，没有 IP 地址。"
    return f"内网 IP 是 {got}。"


def version() -> str:
    if MAC:
        return f"macOS {platform.mac_ver()[0]}。"
    if WIN:
        build = int(platform.version().split(".")[-1])
        return f"Windows {'11' if build >= 22000 else platform.release()}，内部版本 {build}。"
    try:
        got = re.search(r'^PRETTY_NAME="?(.+?)"?$', open("/etc/os-release", encoding="utf-8").read(), re.M)
    except OSError:
        got = None
    return f"{got[1] if got else 'Linux'}，内核 {platform.release().split('-')[0]}。"


def specs() -> str:
    import psutil
    ram, total = round(psutil.virtual_memory().total / 1024 ** 3), shutil.disk_usage(os.path.expanduser("~")).total
    model, cpu = "", platform.processor()
    if MAC:
        cpu = _sh("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string")
        m = re.search(r"Model Name: (.+)", _sh("/usr/sbin/system_profiler", "SPHardwareDataType"))
        model = m[1] if m else "Mac"
    elif WIN:
        import pc
        cpu, _, model = pc._ps("(Get-CimInstance Win32_Processor|select -First 1).Name.Trim()+'|'+((Get-CimInstance Win32_ComputerSystem)|%{$_.Manufacturer+' '+$_.Model})").partition("|")
    else:
        for at in ("/sys/class/dmi/id/product_name",):
            try:
                model = open(at, encoding="utf-8").read().strip()
            except OSError:
                pass
        try:
            m = re.search(r"model name\s*:\s*(.+)", open("/proc/cpuinfo", encoding="utf-8").read())
            cpu = m[1] if m else cpu
        except OSError:
            pass
    disk = f"{total / 1000 ** 4:.1f} T" if total >= 1000 ** 4 else f"{round(total / 1000 ** 3)} G"
    return "，".join(x for x in (model, cpu and f"处理器 {cpu}", f"内存 {ram} G", f"硬盘 {disk}") if x) + "。"


def battery_health() -> str:
    pct = times = None
    if MAC:
        raw = _sh("/usr/sbin/system_profiler", "SPPowerDataType", timeout=15)
        a, b = re.search(r"Maximum Capacity: (\d+)%", raw), re.search(r"Cycle Count: (\d+)", raw)
        pct, times = a and int(a[1]), b and int(b[1])
    elif WIN:
        import pc
        got = pc._ps("$f=(Get-CimInstance -Namespace root/wmi BatteryFullChargedCapacity|select -First 1).FullChargedCapacity;"
                     "$d=(Get-WmiObject -Namespace root/wmi BatteryStaticData|select -First 1).DesignedCapacity;"
                     "$c=(Get-CimInstance -Namespace root/wmi BatteryCycleCount -EA SilentlyContinue|select -First 1).CycleCount;\"$f|$d|$c\"")
        f, d, c = (got.split("|") + ["", "", ""])[:3]
        pct = round(int(f) * 100 / int(d)) if f.isdigit() and d.isdigit() and int(d) else None
        times = int(c) if c.isdigit() and int(c) else None
    else:
        import linuxsys
        pct, times = linuxsys.battery_health()
    if pct is None:
        return "读不到电池的健康情况，这台电脑可能没有电池。"
    return f"电池还能充到新的时候的百分之 {pct}" + (f"，充了 {times} 次" if times else "") + ("，该考虑换了。" if pct < 80 else "，还挺好。")


def running() -> List[str]:
    if MAC:
        from desktop.backends.macnative import running_apps
        return [str(a.localizedName()) for a in running_apps() if a.activationPolicy() == 0]
    if WIN:
        import pc
        return [x for x in pc._ps("(Get-Process|?{$_.MainWindowTitle}|%{if($_.Description){$_.Description}else{$_.Name}}|select -Unique) -join \"`n\"").splitlines() if x]
    import linuxsys
    try:
        return sorted({ln.split(None, 4)[3 - 1].split(".")[-1] for ln in linuxsys.sh("wmctrl", "-lx").splitlines() if len(ln.split(None, 4)) > 3})
    except FileNotFoundError:
        raise OSError("要装 wmctrl 才看得到开着哪些窗口") from None


def _memory_of(said: str) -> str:
    import pc
    by = pc.memory_by_app()
    from desktop import apps
    want = {said.lower(), *(str(x).lower() for x in apps.candidate_names(said))}
    got = {k: v for k, v in by.items() if any(w and (w in k.lower() or k.lower() in w and len(k) > 2) for w in want)}
    if re.search("浏览器", said) and not got:
        got = {k: v for k, v in by.items() if re.search(r"chrome|msedge|edge|firefox|safari|brave", k, re.I)}
    if not got:
        return f"没看到{said}在运行。"
    n = sum(got.values()) / 1024 ** 3
    return f"{said}占了 {n:.1f} G 内存。" if n >= 0.95 else f"{said}占了 {round(n * 1024)} 兆内存。"


def _wifis() -> str:
    if MAC:
        open_page("wifi")
        return "WiFi 列表打开了，附近的都在里面。"
    if WIN:
        raw = subprocess.run(["netsh", "wlan", "show", "networks"], capture_output=True, timeout=8, creationflags=_HIDDEN).stdout.decode("utf-8", "replace")
        names = re.findall(r"^SSID \d+\s*:\s*(\S.*?)\s*$", raw, re.M)
    else:
        import linuxsys
        names = [x.replace("\\:", ":") for x in linuxsys.sh("nmcli", "-t", "-f", "SSID", "device", "wifi", "list", timeout=15).splitlines() if x.strip()]
    names = list(dict.fromkeys(names))
    return f"附近有 {len(names)} 个：{'、'.join(names[:6])}{'等等' if len(names) > 6 else ''}。" if names else "没搜到 WiFi，看看开着没。"


def _mouse(by: int) -> str:
    if WIN:
        import ctypes
        u, now = ctypes.windll.user32, ctypes.c_int()
        u.SystemParametersInfoW(0x0070, 0, ctypes.byref(now), 0)
        want = max(1, min(20, now.value + 3 * by))
        u.SystemParametersInfoW(0x0071, 0, ctypes.c_void_p(want), 3)
        u.SystemParametersInfoW(0x0070, 0, ctypes.byref(now), 0)
        if now.value != want:
            raise OSError("鼠标速度没变")
    elif MAC:      # 写进去要重新登录才生效，不如带他去拖一下
        open_page("鼠标")
        return f"鼠标设置打开了，把“跟踪速度”往{'右' if by > 0 else '左'}拖一点就行。"
    else:
        import linuxsys
        key = ("org.gnome.desktop.peripherals.mouse", "speed")
        linuxsys.gnome(*key, str(max(-1.0, min(1.0, round(float(linuxsys.gnome(*key)) + 0.25 * by, 2)))))
    return f"鼠标{'快' if by > 0 else '慢'}了一点。"


def _clip_text() -> str:
    if MAC:
        return subprocess.run(["/usr/bin/pbpaste"], capture_output=True, timeout=5, env={**os.environ, "LC_CTYPE": "UTF-8"}).stdout.decode("utf-8", "replace")
    if WIN:
        import pc
        return pc._ps("Get-Clipboard -Raw")
    args = ["wl-paste", "-n"] if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste") else ["xclip", "-o", "-selection", "clipboard"]
    return subprocess.run(args, capture_output=True, timeout=5).stdout.decode("utf-8", "replace")


def _password(n: int) -> str:
    """大小写、数字、符号都有；不用容易看混的 0 O 1 l I。"""
    import secrets
    kinds = ("abcdefghijkmnpqrstuvwxyz", "ABCDEFGHJKLMNPQRSTUVWXYZ", "23456789", "!@#$%*-_+=")
    while True:
        got = "".join(secrets.choice("".join(kinds)) for _ in range(n))
        if all(set(got) & set(k) for k in kinds):
            return got


_TOOLS = {"相机": (("Photo Booth",), "microsoft.windows.camera:", ("snapshot", "cheese", "kamoso", "guvcview")),
          "录音": (("Voice Memos", "QuickTime Player"), "ms-callrecording:", ("gnome-sound-recorder", "vocalis", "audacity"))}


def _tool(what: str) -> str:
    mac, win, lin = _TOOLS[what]
    if MAC:
        ok = any(subprocess.run(["/usr/bin/open", "-a", a], capture_output=True, timeout=8).returncode == 0 for a in mac)
    elif WIN:
        try:
            os.startfile(win if what == "相机" else r"shell:AppsFolder\Microsoft.WindowsSoundRecorder_8wekyb3d8bbwe!App")      # type: ignore[attr-defined]
            ok = True
        except OSError:
            ok = False
    else:
        exe = next((x for x in lin if shutil.which(x)), "")
        ok = bool(exe) and subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True) is not None
    if not ok:
        return f"这台电脑上没找到{what}软件。"
    return "相机打开了，说“按空格”或者点一下按钮就拍。" if what == "相机" else "录音机打开了，点一下红色按钮就开始录。"


def _or_page(got: Optional[bool], cn: str, on: bool, where: str) -> str:
    """系统让改就改好了说一声；不让改就带他到那一页，说清楚还差一下。"""
    if got:
        return f"{cn}{'开了' if on else '关了'}。"
    if got is None and open_page(where):
        return f"系统不让我直接{'开' if on else '关'}{cn}，那一页打开了，你点一下就行。"
    raise OSError(f"{cn}没改成")


def run(name: str, v) -> str:
    """办事，返回要说的话。办不成抛异常。"""
    if name == "later":
        what, sec = v
        set_later(what, sec)
        return f"好，{say_wait(sec)}{NAMES[what]}，反悔就说取消定时{NAMES[what]}。"
    if name == "later-off":
        had = drop_later()
        import power
        also = power.run("cancel") or ""
        return "取消了，到点不关了。" if had or also.startswith("取消了") else "本来就没有定时。"
    if name == "mute":
        if not mute(bool(v)):
            raise OSError("静音没改成")
        return "电脑静音了。" if v else "声音开了。"
    if name == "awake":
        _awake_on(float(v or 0))
        return f"好，{say_wait(v).replace('后', '内') if v and v < 3600 else say_wait(v) + '之前' if v else ''}不会自己睡，说恢复自动睡眠就还原。"
    if name == "awake-off":
        return "好，又会自己睡了。" if _awake_off() else "本来就会自己睡。"
    if name == "screen-off":
        _screen_off()
        return ""
    if name == "saver":
        _saver()
        return ""
    if name == "night":
        return _or_page(_night(bool(v)), "夜览", bool(v), "夜览")
    if name == "dnd":
        return _or_page(_dnd(bool(v)), "勿扰", bool(v), "勿扰")
    if name == "lowpower":
        return _or_page(_lowpower(bool(v)), "省电模式", bool(v), "省电")
    if name == "dock":
        if not _dock(bool(v)):
            raise OSError("没改成")
        cn = "任务栏" if WIN else "程序坞"
        return f"{cn}显示出来了。" if v else f"{cn}藏起来了，鼠标移到屏幕边上就出来。"
    if name == "icons":
        if not _icons(bool(v)):
            raise OSError("没改成")
        return "桌面图标都回来了。" if v else "桌面图标藏起来了，东西都还在。"
    if name == "output":
        return _output(str(v or ""))
    if name == "link":
        return _link(*v)
    if name in ("eject", "eject-which"):
        return _eject() if v is None else _eject_disks(v) if name == "eject" else question(name, v)
    if name == "swap-copy":
        return _swap_copy(*v)
    if name == "ip":
        return ip()
    if name == "wifis":
        return _wifis()
    if name == "speed":
        import webbrowser
        webbrowser.open("https://fast.com/zh/cn/")
        return "测速的网页打开了，它自己会开始测。"
    if name == "version":
        return version()
    if name == "specs":
        return specs()
    if name == "battery-health":
        return battery_health()
    if name == "running":
        got = running()
        return f"开着 {len(got)} 个：{'、'.join(got[:8])}{'等等' if len(got) > 8 else ''}。" if got else "没有开着的软件。"
    if name == "memory-of":
        return _memory_of(str(v))
    if name == "mouse-speed":
        return _mouse(int(v))
    if name == "clip":
        got = re.sub(r"\s+", " ", _clip_text()).strip()
        return "剪贴板里没有文字。" if not got else got if len(got) <= 120 else f"{got[:100]}……后面还有，一共 {len(got)} 个字。"
    if name in ("clip-clear", "password"):
        import filejobs
        filejobs._clip("" if name == "clip-clear" else _password(int(v)))
        return "剪贴板清空了。" if name == "clip-clear" else f"{v} 位的密码复制好了，直接粘贴就行。我没有存，你自己记一份。"
    if name == "tool":
        return _tool(str(v))
    if name == "page":
        if not open_page(str(v)):
            raise OSError("没打开设置")
        return f"{v}设置打开了。"
    raise OSError("不认识：" + name)
