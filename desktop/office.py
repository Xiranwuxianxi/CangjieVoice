"""在 Word / Excel / PPT 里直接办事：换字体、插表格、转横向、按某列排序、画图、切页……

真机实测（2026-12）：看着截图去点功能区，真 Word 里 17 句只成 8 句，还把正文打成过“小四”。Office 自己有一套操作接口，
按窗口取到“眼前这份文档”，下指令、再读回来核对，零点几秒就完。说法对得上就直接做；说得绕的由大模型改写成下面这些
标准说法（office "……" 这条指令），走的是同一套。WPS 不走这里，还是看屏幕点。

规矩：
- 只动最前面那个窗口里的文档；不保存、不关闭、不删页。
- 能撤销：Word 的一句话合成一步撤销。Excel 里直接改数据会清空撤销记录，所以改内容一律按它自己的功能按钮或键盘，
  接口只用来选中、读数和核对。
- 说做好了，一定是读回来核对过的。
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from . import com, spoken

TIMEOUT_S = 6.0
EXPORT_S = 60.0


class Sorry(Exception):
    """做不了，把这句话说给用户听。"""


class Unsure(Exception):
    """名字对不上（没有这一列、这张表）：多半没听对，或者说的根本不是这份文档，交给大模型再看看。"""


@dataclass
class Done:
    ok: bool
    say: str
    unsure: bool = False


# ---------------------------------------------------------------- 听懂

_SIZES = {"初号": 42, "小初": 36, "一号": 26, "小一": 24, "二号": 22, "小二": 18, "三号": 16, "小三": 15, "四号": 14, "小四": 12,
          "五号": 10.5, "小五": 9, "六号": 7.5, "小六": 6.5, "七号": 5.5, "八号": 5}
_FONTS = {"黑体": "黑体", "宋体": "宋体", "楷体": "楷体", "仿宋": "仿宋", "微软雅黑": "微软雅黑", "雅黑": "微软雅黑", "等线": "等线", "隶书": "隶书", "幼圆": "幼圆",
          "华文楷体": "华文楷体", "华文宋体": "华文宋体", "华文细黑": "华文细黑", "times new roman": "Times New Roman", "新罗马": "Times New Roman", "罗马字体": "Times New Roman",
          "arial": "Arial", "calibri": "Calibri", "consolas": "Consolas", "times": "Times New Roman"}
_COLORS = {"红": 0x0000FF, "大红": 0x0000FF, "深红": 0x0000C0, "橙": 0x0080FF, "橘": 0x0080FF, "黄": 0x00FFFF, "绿": 0x50B000, "浅绿": 0x50D092, "蓝": 0xFF0000, "浅蓝": 0xF0B000, "天蓝": 0xF0B000,
           "深蓝": 0x602000, "紫": 0xA03070, "粉": 0xCBC0FF, "灰": 0x808080, "浅灰": 0xD9D9D9, "黑": 0x000000, "白": 0xFFFFFF}
_MARKS = {"黄": 7, "绿": 4, "浅绿": 4, "红": 6, "蓝": 2, "浅蓝": 3, "天蓝": 3, "粉": 5, "紫": 12, "灰": 16, "浅灰": 16}
_SIZE = "|".join(sorted(_SIZES, key=len, reverse=True))
_FONT = "|".join(sorted(_FONTS, key=len, reverse=True))
_COLOR = "(?:" + "|".join(sorted(_COLORS, key=len, reverse=True)) + ")"
_N = r"[零〇一二两三四五六七八九十百\d]+"
_TO = r"(?:都|全|全部)?(?:给我)?(?:改|设|调|换|变|弄|用|转|设置|标|涂|填|排)?(?:成|为|到|用|上)?"
_ADD = r"(?:帮我)?(?:插入?|加|添加|加上|插上|来|放|做|画|生成|弄|建|新建|创建)(?:一?[个张条页块份]|上|一下)?"
_WHAT = r"(?:的)?(?:文字|字体?|内容)?(?:的)?"

_LEAD = re.compile(r"^(?:你|请|麻烦|帮我|给我|帮忙|再|现在|然后|接着|那|就|把|将|\s)+")
_TAIL = re.compile(r"(?:一下(?!子)|吧|呗|哈|啊|呀|谢谢|好吗|行吗|可以吗|好不好|行不行)+$")
_HERE = re.compile(r"(?:这个|这篇|这份|当前)?(?:word|文档|文章|excel|表格|ppt|幻灯片)(?:里头|里面|里|中)(?:的)?", re.I)
_TARGET = re.compile(rf"^(?:把|将)?(?:(?P<nth>第(?P<n>{_N})(?:个)?(?:段落?|自然段))|(?P<last>最后一段)|(?P<first>第一行|(?:文章|文档|论文|最上面的?)?(?:大标题|题目|标题)(?![一二三123]))"
                     r"|(?P<all>全文|全篇|整篇(?:文章|文档)?|整个文档|所有(?:的)?(?:文字|字|内容|段落)?|全部(?:的)?(?:文字|字|内容|段落)?|通篇)|(?P<body>正文)|(?P<sel>选中的?(?:文字|内容|部分|这段|这些)?|这个|这一?段话?|这些字?|这句话?|这一?行|这几段))"
                     r"(?:标题)?(?:的)?")


def _clean(text: str) -> str:
    s = str(text or "").rsplit("当前用户要求：", 1)[-1].strip()
    s = re.sub(r"[。.!！?？~～\s]+$", "", s)
    s = _TAIL.sub("", _LEAD.sub("", s))
    return _HERE.sub("", s).strip()


def _num(s: str) -> Optional[float]:
    try:
        return float(s)
    except (TypeError, ValueError):
        return spoken.number(s)


def _size(s: str) -> Optional[float]:
    if s in _SIZES:
        return float(_SIZES[s])
    n = _num(re.sub(r"[号磅]$", "", s))
    return float(n) if n and 4 <= n <= 200 else None


def _color(word: str) -> int:
    return _COLORS[re.sub(r"色$", "", word)]


# 每条：名字、整句的样子、从匹配里取参数。三种软件各一张表，前面的先试
Rule = Tuple[str, "re.Pattern", Callable]


def _r(name: str, pattern: str, args: Callable = lambda m: {}) -> Rule:
    return name, re.compile(pattern, re.I), args


_STYLE: List[Rule] = [
    _r("size", rf"{_WHAT}(?:字号|大小|字体大小|字号大小|字)?{_TO}(?P<v>{_SIZE}|(?:{_N})(?:\.5)?[号磅])(?:字|字号|大小)?", lambda m: {"v": m["v"]}),
    _r("font", rf"{_WHAT}{_TO}(?P<v>{_FONT})(?:字体)?", lambda m: {"v": _FONTS[m["v"].lower()]}),
    _r("color", rf"(?:字体?|文字)?(?:的)?(?:颜色)?{_TO}(?P<v>{_COLOR})(?:色)?(?:的)?(?:字|字体)?", lambda m: {"v": m["v"]}),
]
WORD: List[Rule] = [
    _r("mark", rf"(?:用)?(?:标|涂|突出显示|高亮|划)(?:出来)?(?:成|为|上|个)?(?P<v>{_COLOR})?(?:色)?(?:高亮|底色|荧光笔?)?|(?:加|加上|用)(?:个|一个)?(?P<w>{_COLOR})?(?:色)?(?:的)?(?:高亮|底色|荧光笔?|突出显示)", lambda m: {"v": m["v"] or m["w"] or "黄"}),
    *_STYLE,
    _r("spacing", rf"(?:的)?(?:行距|行间距)?{_TO}(?P<v>单|双|一|两|二|三|[123]|1\.5|一点五|1\.25|2\.5|1\.0|2\.0|3\.0)倍?(?:行距|行间距)?(?<=[倍距])|(?:行距|行间距){_TO}(?P<w>1\.5|2|1|1\.0|2\.0)|(?:行距|行间距){_TO}(?:固定值?)?(?P<pt>{_N})磅", lambda m: {"v": m["v"] or m["w"], "pt": m["pt"]}),
    _r("align", rf"(?:的)?{_TO}(?P<v>居中|左对齐|右对齐|两端对齐|靠左|靠右)(?:对齐)?", lambda m: {"v": m["v"]}),
    _r("heading", rf"{_TO}(?:(?P<a>[一二三四123])级标题|标题(?P<b>[一二三四1234]))(?:样式)?", lambda m: {"v": int(_num(m["a"] or m["b"]))}),
    _r("normal", rf"{_TO}(?:正文|普通文字)(?:样式|格式)?", lambda m: {}),
    _r("indent", rf"(?:每段|段落|段首)?(?:的)?(?:首行|开头|段首)?(?:缩进|空)(?:{_TO})?(?:(?P<n>{_N})个?(?:字符?|格))?|(?:每段)?(?:首行|开头)缩进", lambda m: {"n": _num(m["n"] or "") or 2}),
    _r("table", rf"{_ADD}(?:(?P<r>{_N})行(?P<c>{_N})列|(?P<c2>{_N})列(?P<r2>{_N})行|(?P<r3>{_N})(?:乘以?|x|×|\*)(?P<c3>{_N}))?(?:的)?(?:空白?)?表格?(?P<tail>[，,]?(?P<r4>{_N})行(?P<c4>{_N})列)?",
       lambda m: {"rows": int(_num(m["r"] or m["r2"] or m["r3"] or m["r4"] or "") or 0), "cols": int(_num(m["c"] or m["c2"] or m["c3"] or m["c4"] or "") or 0)}),
    _r("pagenum", rf"(?:{_ADD}|显示|底部加上?)(?:底部|页脚|页面底部)?(?:的)?(?:页码|页号)"),
    _r("toc", rf"(?:{_ADD}|自动生成)(?:一?个)?(?:自动)?目录"),
    _r("toc-update", r"(?:更新|刷新|重新生成)(?:一下)?目录"),
    _r("orient", rf"(?:纸张?|页面|方向|纸张方向|页面方向|版面)?(?:的)?(?:方向)?{_TO}(?P<v>横|纵|竖)(?:向|着|版|过来)(?:的)?(?:排版|打印|显示)?", lambda m: {"v": m["v"]}),
    _r("margins", rf"(?:页边距|边距){_TO}(?:更|再)?(?P<v>窄|宽|适中|普通|正常|常规)(?:一?点|一些|的)?", lambda m: {"v": m["v"]}),
    _r("columns", rf"(?:分|排|改|变|分成|排成|改成|变成)+(?P<n>[一二两三123])(?:栏|列)(?:排版)?", lambda m: {"n": int(_num(m["n"]))}),
    _r("count", r"(?:这篇|这个|这份|现在|全文|一共|总共|共|里|文档|文章|数一?下|统计一?下|统计|看看|有|的)*(?:多少|几)(?:个)?(?:字数?|页)(?:了)?|(?:全文|文档|这篇)?(?:的)?(?:字数|页数)(?:统计)?(?:是多少|有多少)?|(?:统计|数)(?:一下|下)?(?:字数|有多少字)"),
    _r("replace", r"(?:全文|全部|所有|文中|里头|里面|里)*(?:的)?(?:凡是|只要)?(?:写着?|出现|提到|是)?(?:了)?(?:的)?[“\"「']?(?P<a>.{1,30}?)[”\"」']?(?:的地方|这个词|这?两个字|这几个字|的字样)?(?:都|全都?|全部|统统|统一)(?:给我)?(?:替换|换|改|替)(?:成|为|掉用)[“\"「']?(?P<b>.{1,30}?)[”\"」']?"
                  r"|(?:用[“\"「']?(?P<b2>.{1,30}?)[”\"」']?)替换(?:掉)?(?:所有的?|全部的?|全文的?)?[“\"「']?(?P<a2>.{1,30}?)[”\"」']?"
                  r"|(?:全部|全文)?(?:查找)?替换[“\"「'](?P<a3>.{1,30}?)[”\"」']?(?:成|为|换成)[“\"「']?(?P<b3>.{1,30}?)[”\"」']?", lambda m: {"a": m["a"] or m["a2"] or m["a3"], "b": m["b"] or m["b2"] or m["b3"]}),
    _r("append", r"(?:光标)?(?:放|移|跳|到|在|往)*(?:到|在)?(?:文档|文章|全文)?(?:的)?(?:最后面?|末尾|结尾|文末|最下面)(?:面|处)?[，,]?(?:再)?(?:另起一行|新起一段|换行)?[，,]?(?:写上?|加上?|打上?|输入|添上?)(?:一句|一行|一段)?[:：]?[“\"「']?(?P<v>.{1,300}?)[”\"」']?", lambda m: {"v": m["v"]}),
    _r("page", rf"(?:跳|翻|转|去|到)+第(?P<n>{_N})页", lambda m: {"n": int(_num(m["n"]))}),
    _r("header", rf"(?:{_ADD})?页眉(?:上)?(?:写上|写成|写|加上|改成|改为|换成|设成)[“\"「']?(?P<v>.{{1,60}}?)[”\"」']?", lambda m: {"v": m["v"]}),
    _r("bold", r"(?P<no>取消|去掉|不要)?(?:设为|改成)?加粗(?:显示)?", lambda m: {"no": bool(m["no"])}),
    _r("list", rf"(?:{_ADD}|{_TO})(?P<v>项目符号|编号|数字编号|圆点)(?:列表)?", lambda m: {"v": m["v"]}),
    _r("pdf", r"(?:另?存|导出|转|保存|输出|转换|生成|弄)+(?:成|为|一?份|一?个)*(?:pdf)(?:文件|格式|版)?(?:到桌面|放桌面|放到桌面)?"),
]
_CHART = {"柱": 51, "柱状": 51, "柱形": 51, "条形": 57, "折线": 65, "饼": 5, "饼状": 5, "扇形": 5, "面积": 1, "散点": -4169}
_CELL = r"(?P<cell>[a-z]{1,2}\s*\d{1,5}(?:\s*(?:[:：到至]|-)\s*[a-z]{1,2}\s*\d{1,5})?)(?:这个)?(?:单元格|格子?)?"
_PART = rf"(?:(?P<part>(?:这一?|第{_N}|[a-z])(?:行|列)|第{_N}(?:行|列)|表头|标题行)|选中的?(?:格子|单元格|部分)?|这些|这个|这里|这格|单元格)?(?:的)?"
EXCEL: List[Rule] = [
    _r("goto", rf"(?:跳转?|去|到|点|选中?|选择|点击|点一?下|定位)+(?:到)?{_CELL}", lambda m: {"cell": m["cell"]}),
    _r("who", r"(?:看看|找找|找出)?(?:谁的?|哪个(?:人|学生|同学)?的?)(?P<k>[^\s，,]{1,10}?)(?:是)?(?:考得|考的)?(?P<f>最高|最多|最大|最好|最低|最少|最小|最差)(?:分)?", lambda m: {"k": m["k"], "top": m["f"] in ("最高", "最多", "最大", "最好")}),
    _r("chart", rf"(?:用这些数据|根据(?:这个)?(?:表格?|数据)|把(?:这些)?数据)?(?:{_ADD}|{_TO}|画成|做成)(?P<v>柱状|柱形|柱|条形|折线|饼状|扇形|饼|面积|散点)(?:统计)?图", lambda m: {"v": m["v"]}),
    _r("freeze", r"(?P<no>取消|解除|解开|去掉)?(?:冻结|锁定|固定)(?:住)?(?P<v>首行|第一行|标题行|表头|首列|第一列|窗格|窗口)?", lambda m: {"v": m["v"] or "", "no": bool(m["no"])}),
    _r("sheet", r"(?:切|切换|换|去|跳|打开|看看?|转)(?:到|去|成)?(?P<v>.{1,16}?)(?:那个|这个|那张|那一张|的)?(?:工作表|表格?|sheet|那个?页)|(?:切|切换|跳)(?:到|去)(?P<w>第.个|.{1,16})", lambda m: {"v": m["v"] or m["w"]}),
    _r("sort", r"(?:按照?|用|以)?(?P<k>.{1,12}?)(?:这一?列|那一?列|列)?(?:的)?(?:(?P<d>从高到低|从大到小|由高到低|由大到小|降序|倒序|从多到少|高的在前面?|从新到旧|从晚到早)|(?P<u>从低到高|从小到大|由低到高|由小到大|升序|正序|从少到多|从旧到新|从早到晚))(?:的顺序)?(?:来)?(?:排一?下|排个?序|排列|排)?"
                  r"|(?:按照?)(?P<k2>.{1,12}?)(?:这一?列)?(?:来)?(?:排一?下|排个?序|排列)", lambda m: {"k": m["k"] or m["k2"], "up": bool(m["u"]) or not m["d"]}),
    _r("dedupe", r"(?:删除|删掉|去掉|去除|清掉|清除)(?:所有|全部)?(?:的)?重复(?:的)?(?:行|项|值|数据|内容|的)?|去重"),
    _r("filter", rf"(?P<no>取消|关掉|关闭|去掉|不要)?(?:{_ADD}|打开|开启|开)?(?:自动)?筛选(?:按钮|功能)?", lambda m: {"no": bool(m["no"])}),
    _r("calc", r"(?:算|求|计算|看看?|统计)?(?:一?下|出|个)?(?:所有|全部|大家)?(?:的)?(?P<k>[^\s，,]{1,10}?)(?:这一?列)?(?:的)?(?P<f>平均值?分?|平均|均值|总和|合计|求和|最大值|最高分?|最小值|最低分?)(?:是多少|是几|有多少|是啥)?"
                  r"(?P<w>[，,]?(?:写|填|放)(?:在|到)?(?:下面|底下|最下面|末尾))?", lambda m: {"k": m["k"], "f": m["f"], "write": bool(m["w"])}),
    _r("find-cell", r"(?:点|选中?|选择|点击|定位|跳)(?:一?下|到)?(?P<a>[^\s，,的]{1,10})的(?P<b>[^\s，,的]{1,10})(?:那格|那个格子|单元格)?", lambda m: {"a": m["a"], "b": m["b"]}),
    _r("write", rf"{_CELL}(?:里|的内容|的值)?(?:都)?(?:改成|改为|写上?|填上?|输入|换成|填成|设成)[“\"「']?(?P<v>.{{1,80}}?)[”\"」']?", lambda m: {"cell": m["cell"], "v": m["v"]}),
    _r("addrow", r"(?:在)?(?:最?下面|最后|末尾|底下|表格?(?:最后|下面))?(?:再)?(?:加|添加|新增|增加|插入?)(?:上)?一?行(?:数据|记录)?[:：，,\s]*(?P<v>.{1,120})", lambda m: {"v": m["v"]}),
    _r("fill", rf"{_PART}(?:底色|背景色?|颜色)?(?:{_TO})(?P<v>{_COLOR})(?:色)?(?:底|背景|底色)?", lambda m: {"v": m["v"], "part": m["part"] or ""}),
    _r("autofit", r"(?:自动)?(?:调整|调)(?:一下)?(?:所有|全部)?(?:的)?(?:列宽|行高列宽|宽度)|列宽(?:自动)?(?:自适应|自动调整|调整一?下|调合适)|(?:让)?(?:列宽)(?:刚好|正好|适应内容)"),
    _r("cells", rf"{_PART}(?:内容|文字|数字)?{_TO}(?P<v>居中|左对齐|右对齐|靠左|靠右|自动换行|加粗|百分比|百分数|千位分隔)(?:对齐|显示|格式|样式)?", lambda m: {"v": m["v"], "part": m["part"] or ""}),
    _r("merge", r"合并(?:这几个|这些|选中的?)?(?:单元格|格子)?(?:并?居中)?"),
    _r("pdf", WORD[-1][1].pattern),
]
PPT: List[Rule] = [
    _r("slide-copy", r"(?:复制|拷贝)(?:一份|一下)?(?:这一?|当前|本)[页张](?:幻灯片|ppt)?(?:一份)?|(?:这一?|当前|本)[页张](?:幻灯片)?(?:再)?(?:复制|拷贝)(?:一份|一下)?"),
    _r("bold", r"(?P<no>取消|去掉|不要)?(?:设为|改成)?加粗(?:显示)?", lambda m: {"no": bool(m["no"])}),
    _r("slide", rf"(?:跳|翻|转|去|到|打开|看|切|切换|回)*(?:到)?(?:第(?P<n>{_N})[页张]|(?P<last>最后一[页张])|(?P<first>第一[页张]|首页))(?:幻灯片|ppt)?", lambda m: {"n": 1 if m["first"] else -1 if m["last"] else int(_num(m["n"]))}),
    _r("slide-named", r"(?:跳|翻|转|去|打开|看|切|切换|回)*(?:到)?(?P<v>(?!删|复制|拷贝|隐藏|移动|保存|关|放映|导出|打印|把|给|在).{2,16}?)(?:那一?|这一?)[页张]", lambda m: {"v": m["v"]}),
    _r("theme", rf"(?:{_TO})(?:个|一个|套|一套)?(?P<v>深色|暗色|黑色|浅色|亮色|简洁|简约|白色|商务|环保|红色|彩色|默认)(?:一?点|一些)?(?:的)?(?:主题|背景|模板|风格|配色)", lambda m: {"v": m["v"]}),
    _r("transition", r"(?P<all>全部|所有|每一?页|都)?(?:页面?|的|幻灯片)*(?:切换|转场|翻页|过渡)(?:效果|动画|方式)?(?P<all2>全部|都)?(?:换|改|用|设|弄|变|加|调)?(?:成|为|个)?(?P<v>推入|推进|推|淡入淡出|淡入|淡出|擦除|切入|分割|揭开|覆盖|随机|无)(?:的)?(?:效果)?|(?P<v2>推入|淡入淡出|淡入|淡出|擦除)(?:的)?(?:切换|转场)(?:效果)?", lambda m: {"v": m["v"] or m["v2"], "all": bool(m["all"] or m["all2"])}),
    _r("animate", rf"(?:{_ADD}|{_TO}|动画)*(?:动画)?(?:一?个)?(?:从.边)?(?P<v>飞入|淡入|淡出|出现|擦除|缩放|旋转|弹跳)(?:进来)?(?:的)?(?:动画)?(?:效果)?", lambda m: {"v": m["v"]}),
    _r("textbox", rf"{_ADD}文本框(?:[，,]?(?:里面?)?(?:写上?|内容是?|写着)[“\"「']?(?P<v>.{{1,200}}?)[”\"」']?)?", lambda m: {"v": m["v"] or ""}),
    _r("title", r"(?:这一?页的?|当前页的?)?标题(?:改|换|写|设)(?:成|为|上)?[“\"「']?(?P<v>.{1,60}?)[”\"」']?", lambda m: {"v": m["v"]}),
    _r("slides", r"(?:这个|这份|现在|一共|总共|有|ppt)*(?:多少|几)[页张](?:幻灯片|ppt)?(?:了)?|(?:一共|总)(?:的)?页数"),
    *_STYLE,
    _r("align", rf"(?:的)?{_TO}(?P<v>居中|左对齐|右对齐|两端对齐|靠左|靠右)(?:对齐)?", lambda m: {"v": m["v"]}),
    _r("pdf", WORD[-1][1].pattern),
]
KINDS = {"winword": "word", "excel": "excel", "powerpnt": "ppt"}
RULES = {"word": WORD, "excel": EXCEL, "ppt": PPT}
_PANE = {"word": "_WwG", "excel": "EXCEL7", "ppt": "mdiClass"}
# 告诉模型能说哪些；它把用户的话改写成其中一句
MENU = {
    "word": "字体改成黑体、字号改成小四、颜色改成红色、标黄、加粗、居中、左对齐、右对齐、行距1.5倍、首行缩进2字符、二级标题、改成正文、插入3行4列的表格、插入页码、生成目录、更新目录、纸张横向、页边距窄、分两栏、页眉写XX、XX都换成YY、最后写上XX、跳到第3页、加项目符号、多少字、导出pdf。前面可以加对象，用户说“这段、这里”就写“这一段”（光标在哪段程序知道，不要反问是哪段）：第二段、第一行、最后一段、正文、全文、选中的（例：第二段字号改成小四）",
    "excel": "柱状图（折线图、饼图、条形图）、冻结首行、冻结首列、取消冻结、切到XX工作表、按总分降序、按姓名升序、删除重复行、筛选、取消筛选、总分的平均值（总和、最高、最低；要写进表里就加“写在下面”）、跳到B5、选中李四的数学、B3改成95、加一行：孙七，90，80、选中A1:D3、底色黄色、列宽自适应、居中、右对齐、加粗、自动换行、百分比、合并单元格、导出pdf。底色、居中这些前面可以加对象：表头、这一行、第3行、C列（例：表头底色黄色）",
    "ppt": "复制这一页、加粗、第3页、结论那一页、深色主题、切换效果推入（前面加“全部”就是每一页）、飞入动画、插入文本框写XX、标题改成XX、字体改成黑体、字号改成28磅、颜色改成红色、居中、几页、导出pdf。字体字号颜色前面可以加“标题”或“正文”（例：标题字号改成48磅）",
}


def kind_of(proc: str) -> str:
    return KINDS.get(re.sub(r"\.exe$", "", str(proc or "").lower()), "")


@dataclass
class Job:
    kind: str
    op: str
    args: Dict
    target: str = ""          # nth / last / first / all / body / sel / ""（没说）
    n: int = 0


def parse(text: str, kind: str, sure: bool = False) -> Optional[Job]:
    """整句对得上才算；多说了一件事、说得绕的都交给大模型。sure：是大模型改写好的标准说法，逗号后面也是要写进去的字。"""
    s = _clean(text)
    if not s or kind not in RULES or len(s) > 340:
        return None
    ways = []
    m = _TARGET.match(s) if kind == "word" else None
    p = re.match(r"(?:这一?页的?)?(?:(?P<first>标题)|(?P<body>正文|内容))(?:的)?", s) if kind == "ppt" else None
    if p and p.end() < len(s):
        ways.append((s[p.end():], "first" if p["first"] else "body", 0))
    if m and m.end() < len(s):
        target = next(k for k in ("nth", "last", "first", "all", "body", "sel") if m[k])
        ways.append((s[m.end():], target, int(_num(m["n"]) or 0) if m["n"] else 0))
    ways.append((s, "", 0))
    for rest, target, n in ways:
        for name, pat, args in RULES[kind]:
            hit = pat.fullmatch(rest)
            if hit and not sure and name in _FREE and _MORE.search(rest):
                continue                      # “标题换成研究现状，字改大到48磅”：是两件事，别把后半句也写进去
            if hit:
                if target and name not in _ON_TEXT:
                    continue
                try:
                    return Job(kind, name, args(hit), target, n)
                except (TypeError, ValueError, KeyError):
                    continue
    return None


_FREE = {"append", "header", "title", "textbox", "write", "replace"}      # 参数是用户要写进去的原话
_MORE = re.compile(r"[，,；;。]\s*(?:再(?!见)|然后|并|顺便|接着|字(?!数)|把|居中|加粗|颜色|字号|字体|标题|保存|存|导出|大小|用)")
_ON_TEXT = {"size", "font", "color", "mark", "spacing", "align", "heading", "normal", "indent", "bold", "list"}
_BROAD = {"size", "font", "color", "spacing", "indent"}     # 没选中、也没说哪段时改全文；其余只改光标这一段


# ---------------------------------------------------------------- Word

def _word_range(doc, sel, job: Job):
    """(范围, 说给用户听的名字)。"""
    t = job.target
    if not t and sel.Start != sel.End or t == "sel" and sel.Start != sel.End:
        return sel.Range, "选中的"
    if t == "all" or (not t and job.op in _BROAD):
        return doc.Content, "全文"
    if t in ("", "sel"):
        return sel.Paragraphs("Item", 1).Range, "这一段"
    paras = doc.Paragraphs
    total = paras.Count
    if t == "body":
        return None, "正文"
    order = range(total, 0, -1) if t == "last" else range(1, total + 1)
    want, seen = (job.n if t == "nth" else 1), 0
    for i in order:
        r = paras("Item", i).Range
        if r.End - r.Start > 1:
            seen += 1
            if seen == want:
                return r, {"last": "最后一段", "first": "第一行"}.get(t, f"第{want}段")
    raise Sorry(f"这篇只有{seen}段，没有第{want}段。")


def _body(doc) -> List:
    paras, out = doc.Paragraphs, []
    if paras.Count > 600:
        raise Sorry("这篇太长，你先选中要改的那部分，我再改。")
    for i in range(1, paras.Count + 1):
        p = paras("Item", i)
        if p.OutlineLevel == 10 and p.Range.End - p.Range.Start > 1:
            out.append(p.Range)
    if not out:
        raise Sorry("没找到正文。")
    return out


_ALIGN = {"居中": 1, "左对齐": 0, "靠左": 0, "右对齐": 2, "靠右": 2, "两端对齐": 3}
_SPACING = {"单": 1, "一": 1, "1": 1, "1.0": 1, "双": 2, "两": 2, "二": 2, "2": 2, "2.0": 2, "1.5": 1.5, "一点五": 1.5, "三": 3, "3": 3, "3.0": 3, "1.25": 1.25, "2.5": 2.5}
_EDGE = {"窄": (36, 36, 36, 36), "适中": (72, 72, 54, 54), "宽": (72, 72, 144, 144)}


def _word_text(job: Job, r) -> Tuple[Callable[[], bool], str]:
    """改一块文字；返回 (核对, 改成了什么)。"""
    a, op, pf = job.args, job.op, r.ParagraphFormat
    if op == "size":
        v = _size(a["v"])
        if v is None:
            raise Sorry("没听清字号，说小四、三号或者 12 磅都行。")
        r.Font.put("Size", v)
        return (lambda: abs(r.Font.Size - v) < 0.3), f"{a['v']}"
    if op == "font":
        v = a["v"]
        r.Font.put("Name", v)
        if not v.isascii():
            r.Font.put("NameFarEast", v)
        return (lambda: (r.Font.NameAscii if v.isascii() else r.Font.NameFarEast) == v), v
    if op == "color":
        v = _color(a["v"])
        r.Font.put("Color", v)
        return (lambda: r.Font.Color == v), a["v"] + "色"
    if op == "mark":
        v = _MARKS.get(a["v"], 7)
        r.put("HighlightColorIndex", v)
        return (lambda: r.HighlightColorIndex == v), f"标上{a['v'] if a['v'] in _MARKS else '黄'}色"
    if op == "bold":
        v = 0 if a["no"] else 1
        r.Font.put("Bold", v)
        return (lambda: bool(r.Font.Bold) == bool(v)), "取消加粗" if a["no"] else "加粗"
    if op == "spacing":
        if a.get("pt"):
            v = float(_num(a["pt"]))
            pf.put("LineSpacingRule", 4)
            pf.put("LineSpacing", v)
            return (lambda: pf.LineSpacingRule == 4 and abs(pf.LineSpacing - v) < 0.3), f"固定{v:g}磅行距"
        v = _SPACING[a["v"]]
        rule = {1: 0, 1.5: 1, 2: 2}.get(v)
        if rule is not None:
            pf.put("LineSpacingRule", rule)
            return (lambda: pf.LineSpacingRule == rule), {1: "单倍行距", 1.5: "1.5倍行距", 2: "两倍行距"}[v]
        pf.put("LineSpacingRule", 5)
        pf.put("LineSpacing", 12.0 * v)
        return (lambda: abs(pf.LineSpacing - 12 * v) < 0.3), f"{v:g}倍行距"
    if op == "align":
        v = _ALIGN[a["v"]]
        pf.put("Alignment", v)
        return (lambda: pf.Alignment == v), a["v"]
    if op == "heading":
        r.put("Style", -1 - a["v"])
        return (lambda: pf.OutlineLevel == a["v"]), f"{'零一二三四'[a['v']]}级标题"
    if op == "normal":
        r.put("Style", -1)
        return (lambda: pf.OutlineLevel == 10), "正文"
    if op == "indent":
        n = float(a["n"])
        pf.put("CharacterUnitFirstLineIndent", n)
        return (lambda: abs(pf.CharacterUnitFirstLineIndent - n) < 0.1), f"首行缩进{n:g}个字"
    if op == "list":
        f = r.ListFormat
        want = 3 if "编号" in a["v"] else 2
        if f.ListType != want:
            f("ApplyNumberDefault" if want == 3 else "ApplyBulletDefault")
        return (lambda: f.ListType == want), "加上" + ("编号" if want == 3 else "项目符号")
    raise Sorry("这个我还不会。")


def _word(job: Job, win, keys) -> Done:
    app, doc, sel, a = win.Application, win.Document, win.Selection, job.args
    if job.op == "count":
        chars, pages = doc("ComputeStatistics", 0), doc("ComputeStatistics", 2)
        return Done(True, f"{chars}个字，{pages}页。")
    if job.op == "page":
        pages = doc("ComputeStatistics", 2)
        if not 1 <= a["n"] <= pages:
            raise Sorry(f"一共才{pages}页。")
        sel("GoTo", 1, 1, a["n"])
        return Done(sel("Information", 3) == a["n"], f"到第{a['n']}页了。")
    if job.op == "pdf":
        return _export(doc.Name, doc.Path, lambda p: doc("ExportAsFixedFormat", p, 17))
    if doc.ReadOnly:
        raise Sorry("这份是只读的，改不了。")
    if doc.ProtectionType != -1:
        raise Sorry("这份文档锁着编辑，要先解除保护。")
    if job.op == "replace":        # 自己就是一步撤销。和 UndoRecord 套在一起，重新打开过的文件上必崩（2026-12 实测，Word 16.0.20625）
        return _word_do(job, app, doc, sel)
    undo = app.UndoRecord
    undo("StartCustomRecord", "仓颉")
    try:
        return _word_do(job, app, doc, sel)
    finally:
        undo("EndCustomRecord")


def _word_do(job: Job, app, doc, sel) -> Done:
    op, a = job.op, job.args
    if op in _ON_TEXT:
        r, name = _word_range(doc, sel, job)
        blocks = _body(doc) if r is None else [r]
        checks = [_word_text(job, b) for b in blocks]
        what = checks[0][1]
        return Done(all(c() for c, _ in checks), f"{name}{'' if what[0] in '标加取首' else '改成'}{what}了。")
    if op == "table":
        rows, cols = a["rows"] or 3, a["cols"] or 3
        if rows > 200 or cols > 40:
            raise Sorry("这也太大了，说小一点的行列数？")
        before = doc.Tables.Count
        r = sel.Range
        if sel.Start != sel.End:
            r("Collapse", 0)
        if sel("Information", 12):
            raise Sorry("光标在一个表格里，先点到表格外面。")
        p = r.Paragraphs("Item", 1).Range
        if p.End - p.Start > 1:            # 光标在一段字中间：插在这段后面，不把字劈开
            p("InsertParagraphAfter")
            r = doc("Range", p.End - 1, p.End - 1) if p.End >= doc.Content.End else doc("Range", p.End, p.End)
            if p.End < doc.Content.End:
                r("InsertParagraphBefore")
                r = doc("Range", p.End, p.End)
        t = doc.Tables("Add", r, rows, cols, 1)
        t("Cell", 1, 1)("Select")
        sel("Collapse", 1)
        return Done(doc.Tables.Count == before + 1, f"{rows}行{cols}列的表格插好了。" + ("" if a["rows"] else "要别的大小就说几行几列。"))
    if op == "pagenum":
        for i in range(1, doc.Sections.Count + 1):
            pn = doc.Sections("Item", i).Footers("Item", 1).PageNumbers
            if not pn.Count:
                pn("Add", 1)
        return Done(doc.Sections("Item", 1).Footers("Item", 1).PageNumbers.Count > 0, "页码加在底部中间了。")
    if op == "toc":
        if doc.TablesOfContents.Count:
            doc.TablesOfContents("Item", 1)("Update")
            return Done(True, "本来就有目录，更新好了。")
        if not any(doc.Paragraphs("Item", i).OutlineLevel <= 3 for i in range(1, min(doc.Paragraphs.Count, 600) + 1)):
            raise Sorry("文里还没设标题，目录生不出来。先告诉我哪几行是标题。")
        doc("Range", 0, 0)("InsertParagraphBefore")
        first = doc.Paragraphs("Item", 1).Range
        first.put("Style", -1)
        doc.TablesOfContents("Add", doc("Range", 0, 0), True, 1, 3)
        return Done(doc.TablesOfContents.Count == 1, "目录放在最前面了。")
    if op == "toc-update":
        if not doc.TablesOfContents.Count:
            raise Sorry("这篇还没有目录，要生成一个吗？")
        doc.TablesOfContents("Item", 1)("Update")
        return Done(True, "目录更新了。")
    ps = doc.PageSetup
    if op == "orient":
        v = 1 if a["v"] == "横" else 0
        ps.put("Orientation", v)
        return Done(ps.Orientation == v, "纸张横过来了。" if v else "纸张竖过来了。")
    if op == "margins":
        t, b, l, r_ = _EDGE.get(a["v"], (72, 72, 90, 90))
        for k, v in (("TopMargin", t), ("BottomMargin", b), ("LeftMargin", l), ("RightMargin", r_)):
            ps.put(k, float(v))
        return Done(abs(ps.LeftMargin - l) < 1, "页边距调好了。")
    if op == "columns":
        ps.TextColumns("SetCount", a["n"])
        return Done(ps.TextColumns.Count == a["n"], f"分成{a['n']}栏了。" if a["n"] > 1 else "改回一栏了。")
    if op == "replace":
        old, new = a["a"], a["b"]
        n = str(doc.Content.Text).count(old)
        if not n:
            raise Unsure(f"文里没有“{old}”。")
        f = doc.Content.Find
        f("ClearFormatting")
        f.Replacement("ClearFormatting")
        f("Execute", old.replace("^", "^^"), True, False, False, False, False, True, 0, False, new.replace("^", "^^"), 2)
        left = str(doc.Content.Text).count(old)
        return Done(left == (n if old == new else n * new.count(old)), f"{n}处“{old}”都换成“{new}”了。")
    if op == "append":
        end = doc.Content
        blank = doc.Paragraphs("Item", doc.Paragraphs.Count).Range
        if blank.End - blank.Start > 1:
            end("InsertParagraphAfter")
        doc("Range", doc.Content.End - 1, doc.Content.End - 1)("InsertAfter", a["v"])
        doc("Range", doc.Content.End - 1, doc.Content.End - 1)("Select")
        return Done(str(doc.Content.Text).rstrip("\r").endswith(a["v"]), "写在最后了。")
    if op == "header":
        for i in range(1, doc.Sections.Count + 1):
            h = doc.Sections("Item", i).Headers("Item", 1).Range
            h.put("Text", a["v"])
        return Done(str(doc.Sections("Item", 1).Headers("Item", 1).Range.Text).strip() == a["v"], "页眉写好了。")
    raise Sorry("这个我还不会。")


# ---------------------------------------------------------------- Excel

def _norm(s) -> str:
    return re.sub(r"[\s（）()“”\"'：:]", "", str(s if s is not None else "")).lower()


def _wait(ok: Callable[[], bool], timeout: float = 1.5) -> bool:
    end = time.monotonic() + timeout
    while True:
        try:
            if ok():
                return True
        except com.ComError:
            pass
        if time.monotonic() > end:
            return False
        time.sleep(0.05)


class _Sheet:
    """眼前这张表：从光标所在的那片数据读表头、找行列。"""

    def __init__(self, win, keys):
        self.win, self.app, self.keys = win, win.Application, keys
        self.s = win.ActiveSheet
        cell = win.ActiveCell
        if cell is None:
            raise Sorry("现在不在表格上。")
        r = cell.CurrentRegion
        if r.Rows.Count < 2 or not self.app.WorksheetFunction("CountA", r):
            used = self.s.UsedRange
            if not self.app.WorksheetFunction("CountA", used):
                r = used
            else:
                r = next((c.CurrentRegion for c in (used("Cells", 1, k) for k in range(1, min(used.Columns.Count, 30) + 1)) if c.Text), used)
        self.r, self.top, self.left, self.rows, self.cols = r, r.Row, r.Column, r.Rows.Count, r.Columns.Count

    def cell(self, row: int, col: int):
        return self.s("Cells")("Item", self.top + row - 1, self.left + col - 1)

    def headers(self) -> List[str]:
        return [str(self.cell(1, c).Text) for c in range(1, min(self.cols, 60) + 1)]

    def column(self, name: str) -> int:
        """第几列（从 1 数）。名字对不上返回 0。"""
        m = re.fullmatch(rf"第({_N})", name) or re.fullmatch(r"([a-z])", name.lower())
        if m:
            k = ord(m[1]) - 96 - self.left + 1 if m[1].isascii() and m[1].isalpha() else int(_num(m[1]) or 0)
            return k if 1 <= k <= self.cols else 0
        heads, want = [_norm(h) for h in self.headers()], _norm(re.sub(r"(?:这|那)?一?列$", "", name))
        if want in heads:
            return heads.index(want) + 1
        near = [i for i, h in enumerate(heads, 1) if h and want and (want in h or h in want)]
        return near[0] if len(near) == 1 else 0

    def need(self, name: str) -> int:
        c = self.column(name)
        if not c:
            raise Unsure(f"没找到“{name}”这一列，表头有：{'、'.join(h for h in self.headers() if h)[:40]}。")
        return c

    def values(self, col: int) -> List:
        return [self.cell(r, col).Value2 for r in range(2, min(self.rows, 2000) + 1)]

    def button(self, name: str) -> None:
        self.app.CommandBars("ExecuteMso", name)      # 等于按功能区那个按钮：能撤销


def _select_part(t: _Sheet, part: str) -> None:
    """“这一行”“第二列”“表头”：只选有数据的那一段，不把整行整列一万多格都刷上。"""
    cur, m = t.win.ActiveCell, re.search(_N, part)
    if part in ("表头", "标题行"):
        row = 1
    elif part.endswith("行"):
        row = int(_num(m[0])) - t.top + 1 if m and part[0] == "第" else cur.Row - t.top + 1
    else:
        row = 0
    col = 0 if row or part.endswith("行") else ord(part[0].lower()) - 96 - t.left + 1 if part[0].isascii() else int(_num(m[0])) if m and part[0] == "第" else cur.Column - t.left + 1
    if not (1 <= row <= t.rows or 1 <= col <= t.cols):
        raise Sorry("那里没有数据。")
    a, b = (t.cell(row, 1), t.cell(row, t.cols)) if row else (t.cell(1, col), t.cell(t.rows, col))
    t.s("Range", a, b)("Select")


def _type_cell(keys, text: str, after: str) -> None:
    keys("type", str(text))
    keys("press", "delete")       # 去掉 Excel 自动补上来的半截字
    keys("press", after)


def _excel(job: Job, win, keys) -> Done:
    app, op, a = win.Application, job.op, job.args
    book = win.Parent
    if op == "sheet":
        names = [book.Sheets("Item", i).Name for i in range(1, book.Sheets.Count + 1)]
        want = _norm(a["v"])
        m = re.fullmatch(rf"第({_N})(?:个|张)?", want)
        k = int(_num(m[1]) or 0) if m else 0
        hits = [names[k - 1]] if 1 <= k <= len(names) else [n for n in names if _norm(n) == want] or [n for n in names if want and (want in _norm(n) or _norm(n) in want)]
        if len(hits) != 1:
            raise Unsure(f"没有叫“{a['v']}”的表，有：{'、'.join(names)[:50]}。")
        book.Sheets("Item", hits[0])("Activate")
        return Done(book.ActiveSheet.Name == hits[0], f"到{hits[0]}了。")
    if op == "pdf":
        return _export(book.Name, book.Path, lambda p: book("ExportAsFixedFormat", 0, p))
    if op == "freeze":
        if a["no"]:
            win.put("FreezePanes", False)
            return Done(not win.FreezePanes, "取消冻结了。")
        side = a["v"] in ("首列", "第一列")
        if a["v"] in ("窗格", "窗口"):
            win.put("FreezePanes", True)
            return Done(bool(win.FreezePanes), "从光标这儿冻结了。")
        win.put("FreezePanes", False)
        win.put("ScrollRow", 1)
        win.put("ScrollColumn", 1)
        win.put("SplitRow", 0 if side else 1)
        win.put("SplitColumn", 1 if side else 0)
        win.put("FreezePanes", True)
        return Done(bool(win.FreezePanes), ("第一列" if side else "第一行") + "冻住了。")
    if op == "goto":
        ref = re.sub(r"[：到至-]", ":", re.sub(r"\s", "", a["cell"])).upper()
        win.ActiveSheet("Range", ref)("Select")
        return Done(True, f"选中{ref}了。")
    if op == "write":
        ref = re.sub(r"\s", "", a["cell"]).upper()
        c = win.ActiveSheet("Range", ref)
        c("Select")
        _type_cell(keys, a["v"], "enter")
        return Done(_wait(lambda: _norm(a["v"]) in (_norm(c.Text), _norm(c.Formula))), f"{ref}改成{a['v']}了。")
    if op in ("cells", "fill") and a["part"]:
        _select_part(_Sheet(win, keys), a["part"])
    if op == "cells":
        sel, v = app.Selection, a["v"]
        name = {"居中": "AlignCenter", "左对齐": "AlignLeft", "靠左": "AlignLeft", "右对齐": "AlignRight", "靠右": "AlignRight", "自动换行": "WrapText",
                "加粗": "Bold", "百分比": "PercentStyle", "百分数": "PercentStyle", "千位分隔": "CommaStyle"}[v]
        look = {"AlignCenter": lambda: sel.HorizontalAlignment == -4108, "AlignLeft": lambda: sel.HorizontalAlignment == -4131, "AlignRight": lambda: sel.HorizontalAlignment == -4152,
                "WrapText": lambda: sel.WrapText is True, "Bold": lambda: sel.Font.Bold is True}.get(name, lambda: "%" in str(sel.NumberFormat) if name == "PercentStyle" else True)
        if name in ("AlignCenter", "AlignLeft", "AlignRight", "WrapText", "Bold") and look():
            return Done(True, f"已经是{v}的了。")
        app.CommandBars("ExecuteMso", name)
        return Done(_wait(look), f"{v}好了。")
    if op == "fill":
        sel, v = app.Selection, _color(a["v"])
        sel.Interior.put("Color", v)
        return Done(sel.Interior.Color == v, f"底色改成{a['v']}色了。")
    if op == "merge":
        sel = app.Selection
        if sel("Count") < 2:
            raise Sorry("先选中要合并的那几格。")
        if sel.MergeCells is not True and app.WorksheetFunction("CountA", sel) > 1:
            raise Sorry("这几格里不止一格有字，合并会只剩左上角那个，我先没动。")
        app.CommandBars("ExecuteMso", "MergeCenter")
        return Done(_wait(lambda: app.Selection.MergeCells is True), "合并好了。")
    t = _Sheet(win, keys)
    if op == "who":
        col = t.need(a["k"])
        vals = [(v, r) for r, v in enumerate(t.values(col), 2) if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not vals:
            raise Unsure(f"{a['k']}这一列没有数字。")
        best = (max if a["top"] else min)(v for v, _ in vals)
        names = [str(t.cell(r, 1).Text) for v, r in vals if v == best]
        return Done(True, f"{'、'.join(names[:4])}，{best:g}。")
    if op == "find-cell":
        col, want = t.need(a["b"]), _norm(a["a"])
        rows = [r for r in range(2, min(t.rows, 2000) + 1) if any(_norm(t.cell(r, c).Text) == want for c in range(1, min(t.cols, 3) + 1))]
        if not rows:
            raise Unsure(f"没找到{a['a']}。")
        c = t.cell(rows[0], col)
        c("Select")
        return Done(True, f"选中了，{a['a']}的{a['b']}是{c.Text}。" + (f"叫{a['a']}的有{len(rows)}行，这是第一行。" if len(rows) > 1 else ""))
    if op == "sort":
        col = t.need(a["k"])
        t.cell(1, col)("Select")
        t.button("SortAscendingExcel" if a["up"] else "SortDescendingExcel")

        def sorted_now():
            v = [x for x in t.values(col) if x not in (None, "")]
            if not all(isinstance(x, (int, float)) for x in v):
                return True                       # 文字按拼音排，核对不了大小
            return v == sorted(v, reverse=not a["up"])
        return Done(_wait(sorted_now), f"按{t.cell(1, col).Text}{'从低到高' if a['up'] else '从高到低'}排好了。")
    if op == "filter":
        on = bool(t.s.AutoFilterMode)
        if on != a["no"]:
            return Done(True, "本来就开着筛选。" if on else "本来就没开筛选。")
        if not on:
            t.cell(1, 1)("Select")
        t.button("Filter")
        return Done(_wait(lambda: bool(t.s.AutoFilterMode) != on), "筛选关了。" if on else "筛选加上了，点表头的小箭头就能挑。")
    if op == "autofit":
        old = app.Selection
        t.r("Select")
        t.button("ColumnWidthAutoFit")
        old("Select")
        return Done(True, "列宽调好了。")
    if op == "calc":
        col = t.need(a["k"])
        nums = [x for x in t.values(col) if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if not nums:
            raise Sorry(f"{a['k']}这一列没有数字。")
        f = a["f"]
        name, v = ("AVERAGE", sum(nums) / len(nums)) if "均" in f else ("SUM", sum(nums)) if f in ("总和", "合计", "求和") else ("MAX", max(nums)) if "最大" in f or "最高" in f else ("MIN", min(nums))
        label = {"AVERAGE": "平均", "SUM": "总和", "MAX": "最高", "MIN": "最低"}[name]
        head = t.cell(1, col).Text
        if not a["write"]:
            return Done(True, f"{head}{label}{round(v, 2):g}。")
        below = t.cell(t.rows + 1, col)
        ref = f"{t.cell(2, col)('Address', False, False)}:{t.cell(t.rows, col)('Address', False, False)}"
        below("Select")
        _type_cell(keys, f"={name}({ref})", "enter")
        return Done(_wait(lambda: isinstance(below.Value2, (int, float)) and abs(below.Value2 - v) < 1e-6), f"{head}{label}{round(v, 2):g}，写在下面了。")
    if op == "addrow":
        heads = [_norm(h) for h in t.headers()]
        parts = [p.strip() for p in re.split(r"[，,、；;]+", a["v"]) if p.strip()]
        if len(parts) == 1:
            parts = a["v"].split()
        row: Dict[int, str] = {}
        for p in parts:
            hit = next(((i, h) for i, h in sorted(enumerate(heads, 1), key=lambda x: -len(x[1])) if h and _norm(p).startswith(h)), None)
            if hit:
                row[hit[0]] = re.sub(r"^\s*(?:是|为|：|:)?\s*", "", p[len(hit[1]):])
            else:
                free = next((i for i in range(1, t.cols + 1) if i not in row), 0)
                if not free:
                    raise Sorry(f"这张表只有{t.cols}列，你说了{len(parts)}项。")
                row[free] = p
        n = t.rows + 1
        for c, v in sorted(row.items()):
            t.cell(n, c)("Select")
            _type_cell(keys, v, "tab")
        said = "，".join(row[c] for c in sorted(row))
        return Done(_wait(lambda: all(_norm(t.cell(n, c).Text) == _norm(v) for c, v in row.items())), f"加上了：{said}。")
    if op == "chart":
        v = _CHART[a["v"]]
        charts = t.s("ChartObjects")
        before = charts.Count
        t.r("Select")
        keys("press", "alt+f1")
        if not _wait(lambda: t.s("ChartObjects").Count == before + 1, 3):
            return Done(False, "图没画出来。")
        o = t.s("ChartObjects", before + 1)
        if v != 51:
            o.Chart.put("ChartType", v)
        return Done(o.Chart.ChartType == v, f"{a['v'].replace('状', '').replace('形', '') if a['v'] not in ('条形', '扇形') else a['v']}图画好了。")
    if op == "dedupe":
        rows = [tuple(str(t.cell(r, c).Text) for c in range(1, t.cols + 1)) for r in range(2, min(t.rows, 1000) + 1)]
        extra = len(rows) - len(set(rows))
        if not extra:
            return Done(True, "没有重复的行。")
        t.r("Select")
        raise _Dialog("RemoveDuplicates", lambda s: s.r.CurrentRegion.Rows.Count == t.rows - extra, f"删掉了{extra}行重复的。")
    raise Sorry("这个我还不会。")


class _Dialog(Exception):
    """要弹一个窗口按两次回车的：按钮会一直占着线程，放到外面处理。"""

    def __init__(self, button: str, check: Callable, say: str):
        super().__init__(button)
        self.button, self.check, self.say = button, check, say


# ---------------------------------------------------------------- PPT

_TRANS = {"推入": 3855, "推进": 3855, "推": 3855, "淡入淡出": 3849, "淡入": 3849, "淡出": 3849, "擦除": 2817, "切入": 257, "分割": 3587, "揭开": 2049, "覆盖": 1281, "随机": 513, "无": 0}
_ANIM = {"飞入": 2, "淡入": 10, "淡出": 10, "出现": 1, "擦除": 22, "缩放": 23, "旋转": 19, "弹跳": 26}
_THEMES = {"深色": "Ion", "暗色": "Ion", "黑色": "Ion", "浅色": "Office Theme", "亮色": "Office Theme", "白色": "Office Theme", "默认": "Office Theme", "简洁": "Retrospect", "简约": "Retrospect",
           "商务": "Integral", "环保": "Facet", "红色": "Ion Boardroom", "彩色": "Gallery"}


def _slide_text(s) -> str:
    out = []
    for i in range(1, s.Shapes.Count + 1):
        sh = s.Shapes("Item", i)
        if sh.HasTextFrame:
            out.append(str(sh.TextFrame.TextRange.Text))
    return "\n".join(out)


def _ppt(job: Job, win, keys) -> Done:
    app, op, a = win.Application, job.op, job.args
    pres = win.Presentation
    slides = pres.Slides
    if op == "slides":
        return Done(True, f"一共{slides.Count}页。")
    if op == "pdf":
        return _export(pres.Name, pres.Path, lambda p: pres("SaveCopyAs", p, 32))
    if op in ("slide", "slide-named"):
        if op == "slide":
            n = slides.Count if a["n"] == -1 else a["n"]
            if not 1 <= n <= slides.Count:
                raise Sorry(f"一共才{slides.Count}页。")
        else:
            want = _norm(a["v"])
            hits = [i for i in range(1, slides.Count + 1) if want in _norm(_slide_text(slides("Item", i)).split("\n")[0])] \
                or [i for i in range(1, slides.Count + 1) if want in _norm(_slide_text(slides("Item", i)))]
            if not hits:
                raise Unsure(f"没有哪页写着“{a['v']}”。")
            n = hits[0]
        win.View("GotoSlide", n)
        return Done(win.View.Slide.SlideIndex == n, f"第{n}页。")
    if pres.ReadOnly:
        raise Sorry("这份是只读的，改不了。")
    app("StartNewUndoEntry")
    if op == "theme":
        folder = os.path.join(os.path.dirname(str(app.Path).rstrip("\\")), "Document Themes 16")
        path = os.path.join(folder, _THEMES[a["v"]] + ".thmx")
        if not os.path.exists(path):
            return Done(False, "")
        pres("ApplyTheme", path)
        return Done(True, f"换成{a['v']}的主题了。")
    slide = win.View.Slide
    if op == "transition":
        v = _TRANS[a["v"]]
        todo = [slides("Item", i) for i in range(1, slides.Count + 1)] if a["all"] else [slide]
        for s in todo:
            s.SlideShowTransition.put("EntryEffect", v)
        return Done(all(s.SlideShowTransition.EntryEffect == v for s in todo), ("每一页" if a["all"] else "这一页") + ("的切换效果去掉了。" if not v else f"的切换用{a['v']}了。") + ("" if a["all"] else "要全都用就说全部。"))
    if op == "slide-copy":
        before, here = slides.Count, slide.SlideIndex
        slide("Duplicate")
        win.View("GotoSlide", here + 1)
        return Done(slides.Count == before + 1, f"复制好了，新的是第{here + 1}页。")
    if op == "textbox":
        before = slide.Shapes.Count
        w, h = pres.PageSetup.SlideWidth, pres.PageSetup.SlideHeight
        box = slide.Shapes("AddTextbox", 1, w * 0.25, h * 0.42, w * 0.5, 50.0)
        if a["v"]:
            box.TextFrame.TextRange.put("Text", a["v"])
            box("Select")
        else:
            box.TextFrame.TextRange("Select")
        return Done(slide.Shapes.Count == before + 1, "文本框放在中间了。" if a["v"] else "文本框加好了，写什么？")
    if op == "title":
        if not slide.Shapes.HasTitle:
            raise Sorry("这一页没有标题框。")
        t = slide.Shapes.Title.TextFrame.TextRange
        t.put("Text", a["v"])
        return Done(str(t.Text) == a["v"], f"标题改成{a['v']}了。")
    sel = win.Selection
    picked = sel.ShapeRange if sel.Type in (2, 3) else None
    if op == "animate":
        shapes = [picked("Item", i) for i in range(1, picked.Count + 1)] if picked is not None else [slide.Shapes("Item", i) for i in range(1, slide.Shapes.Count + 1)]
        shapes = [s for s in shapes if not s.HasTextFrame or s.TextFrame.HasText] or shapes
        if not shapes:
            raise Sorry("这一页上没有东西可以加动画。")
        seq = slide.TimeLine.MainSequence
        before = seq.Count
        for s in shapes:
            seq("AddEffect", s, _ANIM[a["v"]])
        return Done(seq.Count >= before + len(shapes), ("选中的" if picked is not None else "这一页的内容都") + f"加上{a['v']}动画了。")
    # 字体、字号、颜色、对齐：选中的字 > 选中的框 > 这一页所有的字
    title = slide.Shapes.Title if job.target and slide.Shapes.HasTitle else None
    if job.target:
        if job.target == "first" and title is None:
            raise Sorry("这一页没有标题框。")
        pool = [title] if job.target == "first" else [s for s in (slide.Shapes("Item", i) for i in range(1, slide.Shapes.Count + 1)) if title is None or s.Id != title.Id]
        ranges, name = [s.TextFrame.TextRange for s in pool if s.HasTextFrame and s.TextFrame.HasText], "标题" if job.target == "first" else "正文"
    elif sel.Type == 3 and sel.TextRange.Length:
        ranges, name = [sel.TextRange], "选中的"
    else:
        pool = [picked("Item", i) for i in range(1, picked.Count + 1)] if picked is not None else [slide.Shapes("Item", i) for i in range(1, slide.Shapes.Count + 1)]
        ranges, name = [s.TextFrame.TextRange for s in pool if s.HasTextFrame and s.TextFrame.HasText], "选中的" if picked is not None else "这一页"
    if not ranges:
        raise Sorry("没找到要改的字，先点一下它。")
    checks = [_ppt_text(job, r) for r in ranges]
    return Done(all(c() for c, _ in checks), f"{name}{'' if job.op == 'bold' else '改成'}{checks[0][1]}了。")


def _ppt_text(job: Job, r):
    a = job.args
    if job.op == "bold":
        v = 0 if a["no"] else -1
        r.Font.put("Bold", v)
        return (lambda: r.Font.Bold == v), "取消加粗" if a["no"] else "加粗"
    if job.op == "size":
        v = _size(a["v"])
        if v is None:
            raise Sorry("没听清字号，说 28 磅这样就行。")
        r.Font.put("Size", v)
        return (lambda: abs(r.Font.Size - v) < 0.3), a["v"]
    if job.op == "font":
        r.Font.put("Name", a["v"])
        if not a["v"].isascii():
            r.Font.put("NameFarEast", a["v"])
        return (lambda: a["v"] in (r.Font.NameFarEast, r.Font.Name)), a["v"]
    if job.op == "color":
        v = _color(a["v"])
        r.Font.Color.put("RGB", v)
        return (lambda: r.Font.Color.RGB == v), a["v"] + "色"
    v = {0: 1, 1: 2, 2: 3, 3: 4}[_ALIGN[a["v"]]]
    r.ParagraphFormat.put("Alignment", v)
    return (lambda: r.ParagraphFormat.Alignment == v), a["v"]


# ---------------------------------------------------------------- 导出

def _export(name: str, folder: str, save: Callable[[str], object]) -> Done:
    """放在原文件旁边；没存过的、在网盘地址上的放桌面。重名就加序号，不覆盖。"""
    from .explorer import known_folder
    if not folder or not os.path.isdir(folder):
        folder = str(known_folder("Desktop"))
    stem = os.path.splitext(name)[0]
    path, k = os.path.join(folder, stem + ".pdf"), 2
    while os.path.exists(path):
        path, k = os.path.join(folder, f"{stem} ({k}).pdf"), k + 1
    save(path)
    where = "桌面" if os.path.normcase(folder) == os.path.normcase(str(known_folder("Desktop"))) else "原文件旁边"
    return Done(_wait(lambda: os.path.getsize(path) > 0 if os.path.exists(path) else False, 5), f"PDF 导好了，在{where}，{'重名了，这份叫' + os.path.splitext(os.path.basename(path))[0] if k > 2 else ''}".rstrip("，") + "。")


# ---------------------------------------------------------------- 入口

_DO = {"word": _word, "excel": _excel, "ppt": _ppt}


def run(job: Job, hwnd: int, keys: Callable[[str, str], None]) -> Optional[Done]:
    """在最前面的窗口 hwnd 里做。返回 None：接口用不上（正弹着窗口、在编辑单元格、没有文档），该看屏幕去点。"""
    def go():
        win = com.window_object(hwnd, _PANE[job.kind])
        return None if win is None else _DO[job.kind](job, win, keys)

    try:
        return com.in_thread(go, EXPORT_S if job.op == "pdf" else TIMEOUT_S)
    except Sorry as e:
        return Done(True, str(e))
    except Unsure as e:
        return Done(False, str(e), unsure=True)
    except _Dialog as d:
        return _through_dialog(d, hwnd, keys)
    except (com.ComError, TimeoutError, AttributeError, TypeError, OSError):
        return None


def _through_dialog(d: _Dialog, hwnd: int, keys) -> Optional[Done]:
    import threading

    def press():
        win = com.window_object(hwnd, "EXCEL7")
        win.Application.CommandBars("ExecuteMso", d.button)

    def look():
        win = com.window_object(hwnd, "EXCEL7")
        return d.check(_Sheet(win, keys))

    threading.Thread(target=lambda: _quiet(lambda: com.in_thread(press, 10)), daemon=True).start()
    if not _wait(lambda: com.front_window() not in (hwnd, 0), 3):
        return None
    first = com.front_window()
    time.sleep(0.25)
    for combo in ("shift+tab", "shift+tab", "enter"):     # 焦点一开始在“全选”上，往回两格才是“确定”
        keys("press", combo)
        time.sleep(0.05)
    if _wait(lambda: com.front_window() not in (first, hwnd, 0), 2):
        time.sleep(0.15)
        keys("press", "enter")            # “删掉了几行”的提示
        _wait(lambda: com.front_window() == hwnd, 2)
    try:
        if com.in_thread(look, TIMEOUT_S):
            return Done(True, d.say)
    except (com.ComError, TimeoutError, OSError, AttributeError):
        pass
    if com.front_window() == first:       # 没成也别把窗口晾在那儿
        keys("press", "esc")
    return Done(False, "")


def _quiet(f) -> None:
    try:
        f()
    except Exception:
        pass
