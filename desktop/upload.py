"""通用系统文件选择弹窗上传助手（纯标准库，Windows / macOS / Linux）。

网页（小红书创作中心、任意 <input type=file>）点“上传”后弹出的是系统原生文件对话框，浏览器自动化够不着，
弱模型 Agent 也常在里面盲点。这里把“挑文件 → 校验 → 填路径 → 确认”做成确定性的键盘流程：

  Windows  #32770 打开对话框：Alt+N 聚焦“文件名”框；单文件直接填完整路径；同目录多文件先填目录回车切过去，
           再填 "a.jpg" "b.jpg" 这种带引号的空格分隔文件名，回车确认。
  macOS    NSOpenPanel：Cmd+Shift+G 打开“前往文件夹”，填完整路径回车定位，再回车“打开”；
           多文件先前往所在目录再 Cmd+A 全选（面板只能这样多选，需要目录里恰好就是这些文件或显式 select_all）。
  Linux    GTK 文件选择器：Ctrl+L 打开位置栏填路径回车；多文件同 macOS（前往目录后 Ctrl+A）。

本模块只做纯函数：挑文件 / 校验 / 识别弹窗 / 生成 DSL 计划；真正执行由 DesktopRunner.upload_files 逐行交给
SafetyGate 与后端，dry-run 下只预演不碰键鼠。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

from . import explorer
from .protocol import ElementTable, Platform, UIElement

KINDS: Dict[str, Optional[frozenset]] = {
    "images": explorer.IMAGE_EXTS,
    "videos": explorer.VIDEO_EXTS,
    "media": explorer.IMAGE_EXTS | explorer.VIDEO_EXTS,
    "all": None,
}
DEFAULT_LIMIT = 9
MAX_LIMIT = 50
OPEN_FOLDER_WORDS = ("open", "current", "当前", "当前文件夹", "已打开", "打开的文件夹")

# 文件对话框标题（中英文主流浏览器 / 系统）
DIALOG_TITLE_RE = re.compile(
    r"^\s*(?:打开|打开文件|选择文件|选择要上传的文件|文件上传|上传文件|上传|"
    r"open|open files?|file upload|upload files?|choose files?(?: to upload)?|select files?(?: to upload)?|"
    r"选取文件|请选择文件)\s*$", re.I)
FILENAME_BOX_RE = re.compile(r"文件名|file\s*name|^名称|^name$|location|位置|路径", re.I)
CONFIRM_BTN_RE = re.compile(r"^\s*(?:打开|上传|选择|确定|open|upload|choose|select|ok)\b", re.I)
_BOX_ROLES = ("edit", "combobox", "textbox", "text", "textfield", "searchbox", "input")
_BTN_ROLES = ("button", "splitbutton")


class UploadError(ValueError):
    """上传参数或文件校验失败（消息可直接展示给用户）。"""


def _is_hidden(p: Path) -> bool:
    return p.name.startswith(".") or p.name.lower() in ("desktop.ini", "thumbs.db")


def _as_list(paths: Union[str, Sequence[str], None]) -> List[str]:
    if paths is None:
        return []
    if isinstance(paths, (str, os.PathLike)):
        return [str(paths)]
    return [str(p) for p in paths if p is not None and str(p).strip()]


def list_folder_files(folder: Path, kind: str = "media") -> List[Path]:
    """目录内（不递归）符合类型的可见普通文件，按文件名排序。"""
    exts = KINDS[kind]
    try:
        entries = sorted(folder.iterdir(), key=lambda x: x.name.casefold())
    except OSError as e:
        raise UploadError(f"无法读取目录 {folder}：{e.strerror or e}") from None
    return [e for e in entries if e.is_file() and not _is_hidden(e) and (exts is None or e.suffix.lower() in exts)]


def collect_files(paths: Union[str, Sequence[str], None] = None, folder: Optional[str] = None, kind: str = "media",
                  limit: int = DEFAULT_LIMIT,
                  list_open: Optional[Callable[[], List[dict]]] = None) -> Tuple[List[Path], dict]:
    """按 paths（文件列表）或 folder（目录 / "open" = 当前已打开的第一个文件夹）挑出要上传的文件。

    文件必须真实存在且是普通文件，任何一个不存在都整体报错（绝不静默填错误路径）。返回 (文件列表, 元信息)。"""
    kind = str(kind or "media").strip().lower()
    if kind not in KINDS:
        raise UploadError(f"kind 只能是 {' / '.join(KINDS)}")
    try:
        limit = int(limit if limit is not None else DEFAULT_LIMIT)
    except (TypeError, ValueError):
        raise UploadError("limit 必须是整数") from None
    limit = max(1, min(MAX_LIMIT, limit))
    plist = _as_list(paths)
    meta: dict = {"kind": kind, "limit": limit}
    if plist:
        files: List[Path] = []
        missing: List[str] = []
        not_file: List[str] = []
        for raw in plist:
            p = Path(os.path.expanduser(raw.strip().strip("\"'“”")))
            if not p.exists():
                missing.append(str(p))
            elif not p.is_file():
                not_file.append(str(p))
            else:
                files.append(p.resolve())
        if missing:
            raise UploadError("以下文件不存在，已取消上传：" + "；".join(missing))
        if not_file:
            raise UploadError("以下路径不是文件（上传整个目录请用 folder 参数）：" + "；".join(not_file))
        seen, uniq = set(), []
        for f in files:
            k = os.path.normcase(str(f))
            if k not in seen:
                seen.add(k)
                uniq.append(f)
        meta.update(source="paths", total_matched=len(uniq), truncated=len(uniq) > limit)
        return uniq[:limit], meta
    if folder is None or not str(folder).strip():
        raise UploadError("需要 paths（文件路径列表）或 folder（目录路径，或 \"open\" 表示当前已打开的文件夹）")
    fq = str(folder).strip()
    if fq.lower() in OPEN_FOLDER_WORDS:
        wins = (list_open or explorer.list_open_folders)()
        if not wins:
            raise UploadError("当前没有已打开的文件夹窗口（folder=\"open\" 需要先在资源管理器 / Finder 里打开素材文件夹）")
        target = Path(str(wins[0]["path"]))
        meta["open_folder"] = {"title": wins[0].get("title", ""), "path": str(target)}
    else:
        target = explorer.resolve_folder_path(fq)
        if target is None:
            raise UploadError(f"找不到目录：{fq}")
    if not target.is_dir():
        raise UploadError(f"目录不存在：{target}")
    found = list_folder_files(target, kind)
    if not found:
        raise UploadError(f"目录 {target} 里没有符合 kind={kind} 的文件")
    meta.update(source="folder", folder=str(target.resolve()), total_matched=len(found), truncated=len(found) > limit)
    return [f.resolve() for f in found[:limit]], meta


def quote_windows_names(names: Sequence[str]) -> str:
    """Windows 打开对话框多选格式："a.jpg" "b.jpg"（文件名本身不能含双引号）。"""
    out = []
    for n in names:
        n = str(n)
        if '"' in n:
            raise UploadError(f"文件名含双引号，Windows 对话框无法多选：{n}")
        out.append(f'"{n}"')
    return " ".join(out)


def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


@dataclass
class UploadPlan:
    platform: str
    files: List[str]
    strategy: str                 # single-path / win-multi / select-all
    dsl: List[str] = field(default_factory=list)
    typed: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"platform": self.platform, "files": self.files, "strategy": self.strategy, "dsl": self.dsl,
                "typed": self.typed, "warnings": self.warnings}


def plan_upload(files: Sequence[Path], platform, select_all: bool = False, submit: bool = True) -> UploadPlan:
    """生成在已打开的系统文件对话框里填入并确认这些文件的 DSL 计划（纯函数）。"""
    files = [Path(f) for f in files]
    if not files:
        raise UploadError("没有要上传的文件")
    plat = Platform.parse(platform)
    dirs = {os.path.normcase(str(f.parent)) for f in files}
    plan = UploadPlan(plat.value, [str(f) for f in files], "single-path")
    if len(files) > 1 and len(dirs) > 1:
        raise UploadError("系统文件对话框一次只能多选同一个目录下的文件；请先把素材放进同一个文件夹，或分多次上传")
    folder = files[0].parent
    if plat is Platform.WINDOWS:
        if len(files) == 1:
            plan.typed = [str(files[0])]
            plan.dsl = ["press alt+n", "press ctrl+a", f"type {_q(str(files[0]))}"]
        else:
            names = quote_windows_names([f.name for f in files])
            plan.strategy = "win-multi"
            plan.typed = [str(folder), names]
            plan.dsl = ["press alt+n", "press ctrl+a", f"type {_q(str(folder))}", "press enter", "wait 0.6",
                        "press alt+n", "press ctrl+a", f"type {_q(names)}"]
            if len(names) > 1000:
                plan.warnings.append("多选文件名总长度较长，个别应用的对话框缓冲区可能放不下，必要时分批上传")
        if submit:
            plan.dsl.append("press enter")
        return plan
    go = ["press cmd+shift+g", "wait 0.5", "press cmd+a"] if plat is Platform.MACOS else ["press ctrl+l", "press ctrl+a"]
    sel_all = "press cmd+a" if plat is Platform.MACOS else "press ctrl+a"
    if len(files) == 1:
        plan.typed = [str(files[0])]
        plan.dsl = go + [f"type {_q(str(files[0]))}"]
        if submit:
            plan.dsl += ["press enter", "wait 0.6", "press enter"] if plat is Platform.MACOS else ["press enter"]
        return plan
    everything = {os.path.normcase(str(p.resolve())) for p in list_folder_files(folder, "all")}
    chosen = {os.path.normcase(str(f.resolve())) for f in files}
    if chosen != everything and not select_all:
        raise UploadError(f"{plat.value} 的文件面板无法按文件名多选，只能前往目录后全选；目录 {folder} 里还有其他文件。"
                          "请把要上传的文件单独放进一个文件夹，或传 select_all=true 全选该目录（网页会按自身 accept 类型过滤）")
    if chosen != everything:
        plan.warnings.append(f"select_all=true：将全选目录 {folder} 中的全部 {len(everything)} 个文件")
    plan.strategy = "select-all"
    d = str(folder).rstrip("/\\") + "/"
    plan.typed = [d]
    plan.dsl = go + [f"type {_q(d)}", "press enter", "wait 0.8", sel_all]
    if submit:
        plan.dsl.append("press enter")
    return plan


def detect_dialog(window_title: str, elements: Optional[ElementTable] = None) -> Tuple[bool, str]:
    """前台是否像系统文件选择弹窗：标题命中常见名称，或元素表里有“文件名 / File name / 位置”输入框。"""
    title = str(window_title or "")
    if DIALOG_TITLE_RE.match(title):
        return True, f"标题“{title}”"
    if elements is not None:
        box = find_filename_box(elements)
        if box is not None:
            return True, f"找到文件名输入框 #{box.id}“{box.name}”"
    return False, f"前台窗口“{title or '未知'}”不像文件选择弹窗"


def find_filename_box(elements: Optional[ElementTable]) -> Optional[UIElement]:
    if not elements:
        return None
    for e in elements:
        if e.enabled and e.role.lower() in _BOX_ROLES and FILENAME_BOX_RE.search(e.name or ""):
            return e
    return None


def find_confirm_button(elements: Optional[ElementTable]) -> Optional[UIElement]:
    if not elements:
        return None
    for e in elements:
        if e.enabled and e.role.lower() in _BTN_ROLES and CONFIRM_BTN_RE.match(e.name or ""):
            return e
    return None


__all__ = ["DEFAULT_LIMIT", "KINDS", "MAX_LIMIT", "UploadError", "UploadPlan", "collect_files", "detect_dialog",
           "find_confirm_button", "find_filename_box", "list_folder_files", "plan_upload", "quote_windows_names"]
