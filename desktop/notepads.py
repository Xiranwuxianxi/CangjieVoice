"""哪些软件是用来记东西的。"""
from __future__ import annotations

import re

PAD = r"记事本|备忘录|便签|便笺|便利贴|文本编辑(?:器)?|写字板|笔记本?(?!电脑)|notepad|text\s*edit|notes"
_PAD_PROC = re.compile(r"^(?:notepad|textedit|文本编辑|notes|备忘录|stickies|便笺|microsoft\.notes|gedit|org\.gnome\.texteditor|gnome-text-editor|gnome-text-ed|kate|kwrite|mousepad|xed|pluma|featherpad|leafpad|wordpad)$", re.I)
_DOC_PROC = re.compile(r"^(?:winword|microsoft word|pages(?: 文稿)?|wps|wps office|wpsoffice|soffice(?:\.bin)?|libreoffice)$", re.I)


def pad(proc: str) -> bool:
    return _PAD_PROC.match(re.sub(r"\.exe$", "", str(proc or "").strip(), flags=re.I)) is not None


def writes(proc: str) -> bool:
    """这个软件里能新建一份来写。"""
    return pad(proc) or _DOC_PROC.match(re.sub(r"\.exe$", "", str(proc or "").strip(), flags=re.I)) is not None
