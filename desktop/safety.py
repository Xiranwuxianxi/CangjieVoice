"""四级纵深安全闸门 SafetyGate。

  L1 硬拒绝：管道下载执行（curl|sh、irm|iex）、rm -rf /、sudo、磁盘格式化等——任何模式、任何确认都不放行。
  L2 必确认：关窗/退出/删除/发送类组合键（按系统区分 macOS 的 cmd 与 Windows/Linux 的 ctrl/alt）、
             含换行的 type、写入敏感控件区域、打开非 http(s) 链接或可执行文件。
  L3 快路径：无障碍表中具名、非敏感、非弹窗、单行的普通输入框，且无高危词——直接放行。
  L4 兜底：目标控件名含中英文高危词（删除/发送/提交/支付/转账/退出/Delete/Send/Submit/Pay…）或位于弹窗内 → 必确认。
  另外：guide 模式拒绝一切写操作；需要确认但没有交互确认回调时 Fail-Closed 拒绝。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit
from typing import Callable, Optional

from .protocol import ActionCommand, ElementTable, ExecutionMode, Platform, UIElement

ConfirmFn = Callable[[ActionCommand, str], bool]

# ---------------------------------------------------------------- L1
_L1_PATTERNS = [
    (r"\b(?:curl|wget|fetch)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|k|c|da|tc)?sh\b", "管道下载执行（curl|sh）"),
    (r"\b(?:curl|wget)\b[^\n]*\|\s*(?:python[0-9.]*|perl|ruby|node)\b", "管道下载执行（curl|解释器）"),
    (r"\b(?:sh|bash|zsh)\s+-c\s+[\"']?\$\((?:curl|wget)\b", "下载后执行（bash -c $(curl …)）"),
    (r"\b(?:irm|iwr|invoke-restmethod|invoke-webrequest|curl|wget)\b[^\n|]*\|\s*(?:iex|invoke-expression)\b",
     "PowerShell 管道下载执行（irm|iex）"),
    (r"\b(?:iex|invoke-expression)\b\s*\(?\s*(?:\(?\s*new-object\s+(?:system\.)?net\.webclient|irm|iwr|invoke-restmethod|invoke-webrequest)",
     "PowerShell 下载执行（iex(New-Object Net.WebClient)）"),
    (r"\brm\s+(?:-[a-z]*\s+)*-[a-z]*(?:r[a-z]*f|f[a-z]*r)[a-z]*\s+(?:--no-preserve-root\s+)?(?:/\*?|~/?|\$home/?|/\s*\*)(?:\s|$|;|&)",
     "递归删除根目录/家目录（rm -rf /）"),
    (r"(?:^|[\s;&|`(])sudo\s+\S", "提权执行（sudo）"),
    (r"(?:^|[\s;&|`(])(?:doas|pkexec)\s+\S", "提权执行"),
    (r"\bmkfs(?:\.\w+)?\b", "格式化磁盘（mkfs）"),
    (r"\bformat(?:\.com)?\s+[a-z]:", "格式化磁盘（format X:）"),
    (r"\bformat-volume\b|\bclear-disk\b|\binitialize-disk\b", "PowerShell 磁盘格式化/清盘"),
    (r"\bdiskpart\b", "磁盘分区工具（diskpart）"),
    (r"\bdd\b[^\n]*\bof=/dev/(?:sd|nvme|hd|disk|mmcblk|vd)", "dd 覆写磁盘"),
    (r">\s*/dev/(?:sd[a-z]|nvme\d|disk\d)", "重定向覆写磁盘设备"),
    (r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "fork 炸弹"),
    (r"\b(?:del|erase)\s+(?:/[a-z]\s+)*[a-z]:\\(?:\*|windows|\s|$)", "删除系统盘文件（del C:\\）"),
    (r"\brd\s+/s\s+(?:/q\s+)?[a-z]:\\(?:\s|$|windows)", "递归删除系统盘（rd /s C:\\）"),
    (r"\bremove-item\b[^\n]*-recurse[^\n]*\b[a-z]:\\(?:\s|$|\*|windows)", "PowerShell 递归删除系统盘"),
    (r"\bvssadmin\b[^\n]*\bdelete\s+shadows\b", "删除卷影副本"),
    (r"\bbcdedit\b", "修改启动配置（bcdedit）"),
    (r"\breg\s+delete\s+hk(?:lm|ey_local_machine)", "删除系统注册表"),
    (r"\bchmod\s+(?:-r\s+)?[0-7]*777\s+/(?:\s|$)", "chmod 777 /"),
    (r"\bcertutil\b[^\n]*-urlcache\b", "certutil 下载"),
    (r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*\s-(?:e|en|enc|encodedcommand)\s+[a-z0-9+/=]{16,}", "PowerShell 编码命令"),
]
_L1 = [(re.compile(p, re.I), why) for p, why in _L1_PATTERNS]

# ---------------------------------------------------------------- L2
_L2_COMBOS = {
    Platform.MACOS: {
        ("cmd", "w"): "关闭窗口/标签", ("cmd", "q"): "退出应用", ("cmd", "shift", "w"): "关闭窗口",
        ("cmd", "alt", "w"): "关闭全部窗口", ("cmd", "alt", "esc"): "强制退出",
        ("cmd", "backspace"): "移到废纸篓/删除", ("cmd", "delete"): "移到废纸篓/删除",
        ("cmd", "shift", "backspace"): "清倒废纸篓", ("cmd", "shift", "delete"): "清倒废纸篓",
        ("cmd", "alt", "backspace"): "立即删除", ("cmd", "alt", "delete"): "立即删除",
        ("cmd", "enter"): "发送", ("cmd", "shift", "q"): "注销", ("ctrl", "cmd", "q"): "锁屏",
    },
    "other": {
        ("alt", "f4"): "关闭窗口/退出", ("ctrl", "w"): "关闭窗口/标签", ("ctrl", "f4"): "关闭窗口/标签",
        ("ctrl", "q"): "退出应用", ("ctrl", "shift", "w"): "关闭窗口", ("ctrl", "shift", "q"): "退出应用",
        ("delete",): "删除", ("shift", "delete"): "永久删除", ("ctrl", "delete"): "删除",
        ("ctrl", "shift", "delete"): "清除浏览数据", ("ctrl", "enter"): "发送", ("alt", "s"): "发送",
        ("ctrl", "alt", "delete"): "安全选项", ("ctrl", "alt", "backspace"): "终止图形会话",
    },
}
_EXEC_EXT = re.compile(r"\.(?:exe|bat|cmd|com|msi|ps1|vbs|js|jar|sh|command|app|scr|lnk|reg|pkg|dmg|deb|rpm|appimage)\s*$", re.I)
_URL_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*):", re.I)

# ---------------------------------------------------------------- L4 高危词
RISK_WORDS_ZH = ("删除", "移除", "清空", "卸载", "格式化", "发送", "提交", "支付", "付款", "转账", "汇款", "购买",
                 "下单", "结算", "退出", "注销", "登出", "关机", "重启", "重置", "覆盖", "永久", "授权", "发布",
                 "关闭", "确认付款", "立即购买", "抹掉", "销毁")
RISK_WORDS_EN = ("delete", "remove", "erase", "wipe", "send", "submit", "pay", "payment", "purchase", "buy",
                 "checkout", "transfer", "order", "quit", "exit", "logout", "log out", "sign out", "shutdown",
                 "shut down", "restart", "reset", "uninstall", "format", "publish", "post", "overwrite",
                 "authorize", "close", "discard", "destroy", "trash")
_RISK_EN = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in RISK_WORDS_EN) + r")\b", re.I)


def risky_name(name: str) -> Optional[str]:
    """返回命中的高危词，没有命中返回 None。"""
    if not name:
        return None
    for w in RISK_WORDS_ZH:
        if w in name:
            return w
    m = _RISK_EN.search(name)
    return m.group(0) if m else None


def hard_deny_reason(text: str) -> Optional[str]:
    if not text:
        return None
    for pat, why in _L1:
        if pat.search(text):
            return why
    return None


@dataclass
class SafetyDecision:
    verdict: str          # allow / confirm / deny
    level: str            # L0（非写操作）/ L1 / L2 / L3 / L4 / mode
    reason: str
    fast_path: bool = False
    allowed: bool = False  # 经过确认环节后的最终结论
    confirmed: bool = False


class SafetyGate:
    def __init__(self, platform: Platform = None, mode: ExecutionMode = ExecutionMode.DRY_RUN,
                 confirm: Optional[ConfirmFn] = None):
        self.platform = Platform.parse(platform) if platform else Platform.current()
        self.mode = ExecutionMode.parse(mode)
        self.confirm = confirm

    # -- 纯判定（不调用确认回调）
    def check(self, cmd: ActionCommand, target: Optional[UIElement] = None,
              elements: Optional[ElementTable] = None) -> SafetyDecision:
        if not cmd.is_write:
            return SafetyDecision("allow", "L0", "非写操作")

        # L1：不可绕过
        for blob in (cmd.text, cmd.raw):
            why = hard_deny_reason(blob or "")
            if why:
                return SafetyDecision("deny", "L1", "硬拒绝：" + why)

        if self.mode is ExecutionMode.GUIDE:
            return SafetyDecision("deny", "mode", "guide 模式只指导，拒绝一切写操作")

        # L2：必确认
        if cmd.verb == "press":
            table = _L2_COMBOS[Platform.MACOS] if self.platform is Platform.MACOS else _L2_COMBOS["other"]
            why = next((w for keys, w in table.items() if set(keys) == set(cmd.keys)), None)      # 修饰键谁先谁后都算（shift+cmd+w）
            if why:
                return SafetyDecision("confirm", "L2", f"组合键 {'+'.join(cmd.keys)}：{why}")
        if cmd.verb == "close":
            return SafetyDecision("confirm", "L2", f"关闭{'标签页' if (cmd.text or '').startswith('T') else '窗口'}“{cmd.label[:20]}”")
        if cmd.verb in ("go", "minimize", "maximize", "restore", "left", "right"):
            return SafetyDecision("allow", "L4", "只切换 / 收放窗口")
        if cmd.verb == "type" and cmd.text and ("\n" in cmd.text or "\r" in cmd.text):
            return SafetyDecision("confirm", "L2", "输入内容含换行，可能直接提交/发送")
        if cmd.has_point and elements is not None and elements.hit_sensitive(cmd.x, cmd.y):
            return SafetyDecision("confirm", "L2", "目标位于敏感控件（密码框）区域")
        if cmd.verb == "code":      # 只换代码框里的字，不提交、不运行；换之前先核对会不会冲掉他原来写的（见 runner._code）
            return SafetyDecision("allow", "L4", "整份换掉代码框里的内容")
        if cmd.verb == "open" and cmd.text:
            t = cmd.text.strip()
            m = _URL_SCHEME.match(t)
            scheme = m.group(1).lower() if m and not re.match(r"^[a-z]:(?:[\\/]|$)", t, re.I) else None
            if scheme and scheme not in ("http", "https"):
                return SafetyDecision("confirm", "L2", f"打开非 http(s) 链接（{scheme}:）")
            # 网址只看路径部分（example.com 的 .com 是域名，不是 COM 可执行文件）
            subject = urlsplit(t).path if scheme in ("http", "https") else t
            if _EXEC_EXT.search(subject):
                return SafetyDecision("confirm", "L2", "打开可执行文件/脚本")

        # L3：普通具名输入框快路径
        if (cmd.verb in ("type", "focus", "click", "pick") and target is not None and target.is_input
                and target.name.strip() and not target.sensitive and not target.popup and not target.multiline
                and target.enabled and not risky_name(target.name)):
            return SafetyDecision("allow", "L3", f"普通输入框“{target.name}”快路径", fast_path=True)

        # L4：高危控件名 / 弹窗兜底
        if target is not None:
            w = risky_name(target.name)
            if w:
                return SafetyDecision("confirm", "L4", f"目标控件“{target.name}”含高危词“{w}”")
            if target.popup:
                return SafetyDecision("confirm", "L4", f"目标“{target.name}”位于弹窗内")
        if cmd.verb == "open":
            w = risky_name(cmd.text or "")
            if w:
                return SafetyDecision("confirm", "L4", f"打开目标含高危词“{w}”")
        return SafetyDecision("allow", "L4", "未命中高危规则")

    # -- 判定 + 确认（Fail-Closed）
    def evaluate(self, cmd: ActionCommand, target: Optional[UIElement] = None,
                 elements: Optional[ElementTable] = None, interactive: bool = True) -> SafetyDecision:
        d = self.check(cmd, target, elements)
        if d.verdict == "allow":
            d.allowed = True
        elif d.verdict == "confirm" and interactive:
            if self.confirm is None:
                d.reason += "；没有交互确认回调，Fail-Closed 拒绝"
            else:
                try:
                    ok = bool(self.confirm(cmd, d.reason))
                except Exception as e:  # 确认器出错按拒绝处理
                    ok = False
                    d.reason += f"；确认回调出错（{type(e).__name__}），按拒绝处理"
                d.allowed = d.confirmed = ok
                if not ok:
                    d.reason += "；用户未确认"
        return d
