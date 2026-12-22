"""“把重复的标签页关掉”“一样的全都删掉”：听懂是要清理重复标签页就直接做，不截图、不让模型去点标签栏。

竖排标签栏只有当前那一页才显示关闭按钮，看图点叉根本点不到，只会一页页乱切。这里只管听懂，拿不准返回 False。
"""
from __future__ import annotations

import re
from typing import Dict, List, Tuple

_DUP = re.compile(r"重复|重样|一样的|一模一样|同样|相同|多余|多出来|(?<![太很好最更么])多的")
_TAB = re.compile(r"标签|网页|页面|浏览器|\btabs?\b", re.I)
_CLOSE = re.compile(r"关|删|清|去掉|去重|取消|叉|合并|干掉|留一个|留一页")
# “打开了三个，保留一个就行”（“保留”常被听成“保佑”）
KEEP_ONE = re.compile(r"(?:只要?|就|要)?(?:保留|保佑|留下?|剩下?)了?一[个页张]")
_MANY = re.compile(r"开了?(?:[两二三四五六七八九十几\d]|好几|好多|很多|多)+[个页张]")
_NOT = re.compile(r"(?:别|不要|不用|不许|先不|没让你?|谁让你?)(?:给我|帮我|再|去)?(?:把.{0,8})?(?:关|删|清|叉)|[了过]吗|了没|有没有|干嘛|干什么")
_OTHER = re.compile(r"文件(?!夹)|文档|图片|照片|视频|文字|内容|消息|窗口|软件|程序")
# “我说让你删标签页”“直接点叉关掉就行了呀”：没有新的对象，说的还是上一句那件事
_BARE = re.compile(r"(?:我说|我是说|让你|叫你|直接|帮我|给我|请|麻烦|你|就|点|叉|关闭|关掉|关了|关|删掉|删除|删了|删|标签页?|网页|页面|行|可以|"
                   r"全部|全都|都|把|它们?|这些|那些|掉|的|吧|呀|啊|了|一下|不就)+")


def wants_dedupe(text: str) -> bool:
    before, _, said = str(text or "").rpartition("当前用户要求：")
    if KEEP_ONE.search(said) and _MANY.search(said) and not _OTHER.search(said):
        return True
    if not _CLOSE.search(said) or _NOT.search(said) or _OTHER.search(said):
        return False
    if _DUP.search(said):
        return bool(_TAB.search(said) or _TAB.search(before))
    first = re.split(r"[，,。.!！?？；;\s]+", said.strip())[0]
    return bool(before and _DUP.search(before) and _TAB.search(before) and _BARE.fullmatch(first))


def groups(tabs) -> List[Tuple[object, List[object]]]:
    """[(留下的那一页, [跟它同名的其他页])]，只在同一个浏览器窗口里比；正看着的那页优先留下，否则留最前面的。"""
    by: Dict[tuple, list] = {}
    for t in tabs:
        if t.name:
            by.setdefault((t.hwnd, t.name), []).append(t)
    out = []
    for same in by.values():
        if len(same) > 1:
            keep = next((t for t in same if t.selected), same[0])
            out.append((keep, [t for t in same if t is not keep]))
    return out
