"""日常电脑动作：一句话就是一个快捷键的，都登记在这张表里，不问模型，说完就做。

一行：名字 | 在哪用 | 按键（多步用空格隔开） | 做完怎么说 | 例句（；隔开） | 整句匹配的正则
在哪用：any 随时；web 浏览器；files 文件夹窗口；office Word / Excel / PPT / WPS 都一样的；
  word 写字的、sheet 表格、ppt 幻灯片、text 前两种里能排版文字的（word + ppt）；msword / msexcel 只有微软的那个是这个键。
同一个键在不同软件里不是一回事：Ctrl+R 在 Word 是右对齐，在 Excel 是向右填充，会盖掉数据。所以分不清是哪种就不按。
例句都会被测试逐条核对，也是 docs/EVERYDAY.md（英文）和 docs/EVERYDAY.zh-CN.md（中文）里写给人看的说法，一起改。
“关掉、删除、清空”这类收不回来的不放这里：那些要认准目标或先问一句。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

_PAGE = r"(?:这个|当前|这一?)?(?:网页|页面|网站|页)"
_SEL = r"(?:把)?(?:这个|这段|这些|这句|这行|这里|这几个|选中的?|单元格|整个表格?)?(?:的)?(?:文字|字|标题|内容|单元格)?(?:给我)?"
_TO = r"(?:设|设置|改|变|弄|换|调)(?:成|为|到)"
_SPACE = r"(?:行距)?(?:给我)?(?:(?:设|设置|改|变|弄|调)(?:成|为|到))?"
_O = r"(?:打开|看看?|显示|调出来?|查看|进入?)?(?:一下)?"

_TABLE = [
    # ---- 浏览器
    ("reopen-tab", "web", "ctrl+shift+t", "找回来了。", "恢复标签页；恢复刚才的标签页；把刚才关掉的网页找回来；重新打开刚关的标签页；刚才那页关错了",
     r"(?:恢复|找回|撤销关闭|重新打开|再打开)(?:一下)?(?:我)?(?:刚刚?才?|上一?个)?(?:关掉?|误关|关闭)?(?:了)?(?:的)?(?:那个|那一?)?(?:标签页?|网页|页面)|(?:把)?(?:我)?刚刚?才?(?:关掉?|误关|关闭|不小心关)(?:了)?的?(?:那个|那一?)?(?:标签页?|网页|页面|页)(?:给我)?(?:找|恢复|打开|弄)?回?来?|刚刚?才?(?:那|这)?(?:个|一)?(?:标签页?|网页|页面|页)(?:关错|误关)了?"),
    ("incognito", "web", "ctrl+shift+n", "无痕窗口开好了。", "打开无痕窗口；开个无痕模式；新建隐私窗口",
     r"(?:打开|开|新建|用)(?:一?个|一下)?(?:新的?)?(?:无痕|隐身|隐私)(?:浏览)?(?:窗口|模式|标签页?)?"),
    ("new-window", "web", "ctrl+n", "新窗口开好了。", "新开一个浏览器窗口；新建窗口", r"(?:新开|新建|再开|开|打开)(?:一?个)?(?:新的?)?(?:浏览器)?窗口"),
    ("bookmark", "web", "ctrl+d", "收藏了。", "收藏这个网页；把这页加到书签；加个书签",
     r"(?:收藏|加入收藏夹?|存)(?:一下)?" + _PAGE + r"|(?:把)?" + _PAGE + r"(?:给我)?(?:收藏(?:起来|一下)?|(?:加|存|设)[到入进成为]?(?:书签|收藏夹?))|(?:加|添加)(?:一?个|到)?(?:书签|收藏夹)"),
    ("bookmarks", "web", "ctrl+shift+o", "书签都在这儿。", "打开收藏夹；看看我的书签", _O + r"(?:我的?|浏览器的?)?(?:书签|收藏夹)(?:管理器?|列表)?"),
    ("history", "web", "ctrl+h", "浏览记录在这儿。", "打开历史记录；看看浏览记录", _O + r"(?:我的?|浏览器的?)?(?:历史|浏览|网页|上网)(?:的)?(?:历史)?记录"),
    ("downloads", "web", "ctrl+j", "下载的东西在这儿。", "打开下载记录；看看下载列表；刚才下载的在哪", _O + r"(?:我的?|浏览器的?)?下载(?:记录|列表|管理|内容|进度)|刚刚?才?下载的(?:文件|东西)?在哪(?:里|儿)?"),
    ("address", "web", "ctrl+l", "地址栏选中了，说网址就行。", "点地址栏；光标放到地址栏", r"(?:点|点击|选中|跳到|去|到|光标放?到)(?:一下)?(?:浏览器)?(?:的)?(?:地址|网址)栏"),
    ("copy-url", "web", "ctrl+l ctrl+c esc", "网址复制了。", "复制网址；把这个网页的链接复制下来；复制一下当前网址",
     r"(?:复制|拷贝)(?:一下)?(?:这个|当前|这一?)?(?:网页|页面|页|视频)?(?:的)?(?:网址|链接|地址)|(?:把)?(?:这个|当前|这一?)?(?:网页|页面|页|视频)?(?:的)?(?:网址|链接|地址)(?:给我)?(?:复制|拷贝)(?:一下|下来)?"),
    ("hard-reload", "web", "ctrl+shift+r", "重新拉了一遍。", "强制刷新；清缓存刷新", r"(?:强制|强行|强力|彻底|清(?:空|除|理)?缓存)(?:重新)?刷新(?:网页|页面)?"),
    ("last-tab", "web", "ctrl+9", "到最后一个了。", "切到最后一个标签页", r"(?:打开|切到|切换到|跳到|去|到|回到)?最后(?:面)?(?:的)?(?:那)?一?个(?:标签页?|网页|页面)"),
    ("page-full", "web", "f11", "网页全屏了，再说一遍就退出。", "浏览器全屏；网页全屏显示；退出浏览器全屏", r"(?:把)?(?:浏览器|网页)(?:给我)?全屏(?:显示)?|(?:退出|取消)(?:浏览器|网页)(?:的)?全屏"),
    ("source", "web", "f12", "开发者工具打开了。", "打开开发者工具；打开控制台", _O + r"(?:浏览器的?)?(?:开发者|开发人员)(?:工具|模式)|" + _O + r"(?:浏览器的?|网页的?)?控制台"),
    # ---- 打印、保存
    ("print", "any", "ctrl+p", "打印窗口出来了，确认没问题再点打印。", "打印；把这个打印出来；打印一下这页", r"打印(?:一下|出来)?(?:" + _PAGE + r"|(?:这个|这份|当前)?(?:文件|文档|文章|东西)|这个)?|(?:把)?(?:" + _PAGE + r"|(?:这个|这份|当前)?(?:文件|文档|文章)|这个)(?:给我)?打印(?:一下|出来)?"),
    ("save-as", "office", "f12", "另存为窗口出来了。", "另存为；另存一份", r"另存(?:为|一份|一下)?|(?:把)?(?:这个|文件|文档)另存(?:为|一份)?"),
    # ---- 截图录屏
    ("shot-full", "any", "win+printscreen", "整个屏幕截下来了，要看就说打开刚才的截图。", "全屏截图；把整个屏幕截下来；截一张全屏", r"(?:全屏|整个屏幕|整屏)(?:的)?(?:截图|截屏|截一?张|截个图|截下来)|(?:把)?(?:整个|全部)屏幕(?:都|给我)?截(?:下来|一?张|个?图|屏)(?:保存|存起来)?|截(?:一?张|一?个|个|一?下)?(?:全屏|整屏|整个屏幕)(?:的图|图)?"),
    ("shot", "any", "win+shift+s", "拖一下框出要截的地方。", "截图；截个图；截一下屏", r"(?:帮我)?(?:截一?[张个]?图|截[个一]?下?屏|截图|截屏|屏幕截图)"),
    ("record", "any", "win+shift+r", "框一下要录的地方，再点开始。", "录屏；录一下屏幕；录制屏幕", r"录(?:一下|制|个)?屏幕?|屏幕录制|开始录屏"),
    # ---- Windows
    ("clipboard", "any", "win+v", "复制过的都在这儿，点一个就贴上。", "打开剪贴板；看看剪贴板历史；看看我之前复制的", _O + r"(?:我的?)?(?:剪贴板|剪切板|粘贴板)(?:的)?(?:历史|记录|历史记录)?|" + _O + r"(?:我)?(?:之前|刚才|以前)复制(?:过)?的(?:东西|内容)?"),
    ("emoji", "any", "win+.", "表情面板出来了。", "打开表情面板；发个表情；插入表情", r"(?:打开|调出|发|插入|加|来)(?:一?个|一下)?(?:表情|emoji|颜文字)(?:面板|符号)?"),
    ("notifications", "any", "win+n", "通知都在这儿。", "打开通知中心；看看系统通知；打开日历", _O + r"(?:系统的?|电脑的?|windows的?)通知(?:中心|栏)?|" + _O + r"通知(?:中心|栏)|" + _O + r"(?:系统)?日历"),
    ("quick-settings", "any", "win+a", "快捷设置出来了。", "打开快捷设置；打开控制中心", _O + r"(?:快捷设置|快速设置|控制中心)"),
    ("start-menu", "any", "win", "开始菜单出来了。", "打开开始菜单；点一下开始菜单", r"(?:打开|点|点击|点开|调出|关闭|关掉|收起)(?:一下)?开始(?:菜单|按钮)"),
    ("search-pc", "any", "win+s", "搜索框出来了，说要搜什么。", "打开系统搜索；打开Windows搜索", _O + r"(?:系统|电脑|windows|开始菜单)(?:的)?搜索(?:框|栏)?"),
    ("task-view", "any", "win+tab", "开着的窗口都在这儿。", "打开任务视图；看看所有窗口", r"(?:打开|显示|看看?|列出)(?:一下)?(?:所有|全部)(?:开着的?|打开的?)?(?:的)?窗口|" + _O + r"(?:任务视图|多任务(?:视图|界面)?)"),
    ("switch-app", "any", "alt+tab", "换过去了。", "切换窗口；切到上一个窗口；回到刚才的窗口", r"切换(?:一下)?窗口|(?:切|切换|回|返回)(?:到|回)?(?:刚刚?才?(?:的)?|上一?|前一?)(?:那)?个?(?:的)?(?:窗口|软件|程序|应用)|换个窗口"),
    ("desk-new", "any", "win+ctrl+d", "新桌面开好了。", "新建一个桌面；新建虚拟桌面", r"(?:新建|新开|再开|开)(?:一?个)?(?:新的?)?(?:虚拟)?桌面"),
    ("desk-next", "any", "win+ctrl+right", "到右边的桌面了。", "切到下一个桌面；下一个虚拟桌面", r"(?:切|切换|换|去|到)*(?:到)?(?:下一?个|右边的?|后一个)(?:虚拟)?桌面"),
    ("desk-prev", "any", "win+ctrl+left", "到左边的桌面了。", "切到上一个桌面；上一个虚拟桌面", r"(?:切|切换|换|回|到)*(?:到)?(?:上一?个|左边的?|前一个)(?:虚拟)?桌面"),
    ("desk-close", "any", "win+ctrl+f4", "这个桌面收掉了，窗口都挪到旁边那个了。", "关掉这个虚拟桌面", r"(?:关掉|关闭|删掉|删除)(?:这个|当前)?虚拟桌面"),
    ("project", "any", "win+p", "投影方式选一下。", "投屏设置；切换投影模式；外接屏幕怎么显示", r"(?:打开)?(?:投屏|投影)(?:设置|模式|方式)|切换(?:投屏|投影|显示)(?:模式|方式)|(?:外接|第二个?|外面的?)(?:屏幕|显示器)(?:怎么|如何)?显示(?:设置|模式)?"),
    ("cast", "any", "win+k", "在找能投的设备。", "投屏到电视；无线投屏；连接无线显示器", r"(?:无线)?投屏(?:到|给)?(?:电视|投影仪?|大屏)?|连接?(?:一下)?无线(?:显示器|屏幕|投屏)"),
    ("ime", "any", "win+space", "输入法换了。", "切换输入法；换个输入法", r"(?:切换?|换)(?:一下|一?个)?输入法"),
    ("ime-mode", "any", "shift", "中英文切了一下。", "切换中英文；切成英文输入；换成中文输入", r"(?:切换?|换)(?:一下|成|到|为)?(?:中英文|英中文|(?:中文|英文|英语)(?:输入|输入法|模式|状态))(?:模式)?"),
    ("run-box", "any", "win+r", "运行框出来了。", "打开运行窗口；打开运行框", _O + r"运行(?:窗口|框|对话框|命令)"),
    ("power-menu", "any", "win+x", "菜单出来了。", "打开系统菜单", _O + r"(?:系统|高级用户|电源用户)菜单"),
    ("magnify", "any", "win+=", "放大镜开了。", "打开放大镜；屏幕放大镜", _O + r"(?:屏幕)?放大镜"),
    ("magnify-off", "any", "win+esc", "放大镜关了。", "关闭放大镜；关掉放大镜", r"(?:关闭|关掉|退出|收起)(?:屏幕)?放大镜"),
    ("caption", "any", "win+ctrl+l", "实时字幕切了一下。", "打开实时字幕；关掉实时字幕", r"(?:打开|开启|开|关闭|关掉)(?:系统)?实时字幕"),
    ("menu-key", "any", "shift+f10", "右键菜单出来了。", "打开右键菜单", _O + r"(?:右键|快捷)菜单"),
    ("cut", "any", "ctrl+x", "剪下来了。", "剪切；剪切一下", r"剪切(?:一下|这个|这段|下来)?"),
    ("paste-plain", "any", "ctrl+shift+v", "按纯文本贴上了。", "只粘贴文字；无格式粘贴；纯文本粘贴", r"(?:只|仅)粘贴(?:文字|文本)|(?:无格式|不带格式|去格式|纯文本|纯文字)(?:的)?粘贴|粘贴(?:成|为)?(?:纯文本|无格式)"),
    ("line-start", "any", "home", "到行首了。", "光标到行首", r"(?:光标)?(?:跳|移|回|移动|放)?到(?:这一?)?(?:行首|行的?开头|这一?行(?:的)?(?:开头|最前面))"),
    ("line-end", "any", "end", "到行尾了。", "光标到行尾", r"(?:光标)?(?:跳|移|回|移动|放)?到(?:这一?)?(?:行尾|行末|行的?末尾|这一?行(?:的)?(?:末尾|最后面?))"),
    ("volume-panel", "any", "win+ctrl+v", "声音面板出来了。", "切换音频输出设备；换个扬声器；声音换到耳机", r"(?:切换|换|选)(?:一下|一?个)?(?:音频|声音)?(?:的)?(?:输出(?:设备)?|扬声器|音响|播放设备)|(?:把)?声音(?:换|切)(?:到|成)(?:耳机|音响|扬声器|电视)"),
    # ---- 写文档
    ("bold", "office", "ctrl+b", "加粗切了一下。", "加粗；把这段加粗", r"(?:把)?(?:这个|这段|这些|这句|这行|这几个|选中的?)?(?:文字|字|标题|内容)?(?:取消)?加粗(?:一下)?"),
    ("italic", "office", "ctrl+i", "斜体切了一下。", "斜体；改成斜体", r"(?:把)?(?:这个|这段|这些|这句|这行|选中的?)?(?:文字|字|内容)?(?:变|改|弄|设|调)?(?:成|为)?斜体"),
    ("underline", "office", "ctrl+u", "下划线切了一下。", "加下划线", r"(?:把)?(?:这个|这段|这些|这句|这行|选中的?)?(?:加|加上|添加|画|取消)(?:个|上)?下划线"),
    ("center", "text", "ctrl+e", "居中了。", "居中；把标题居中", r"(?:把)?(?:这个|这段|这些|这句|这行|选中的?)?(?:文字|字|标题|内容)?居中(?:一下|对齐)?"),
    ("align-left", "text", "ctrl+l", "靠左了。", "左对齐", r"(?:把)?(?:这段|这行)?(?:左对齐|靠左(?:对齐)?)"),
    ("align-right", "text", "ctrl+r", "靠右了。", "右对齐", r"(?:把)?(?:这段|这行)?(?:右对齐|靠右(?:对齐)?)"),
    ("font-up", "text", "ctrl+]", "字大了一号。", "字号调大；字体调大一点", r"(?:把)?(?:字号|字体|文字|字)(?:给我)?(?:调|变|弄|改|放)?大(?:一?点|一?号|些)?"),
    ("font-down", "text", "ctrl+[", "字小了一号。", "字号调小；字体调小一点", r"(?:把)?(?:字号|字体|文字|字)(?:给我)?(?:调|变|弄|改|缩)?小(?:一?点|一?号|些)?"),
    ("doc-find", "office", "ctrl+f", "查找框出来了。", "在文档里查找；查找文字", r"(?:在文档里)?查找(?:文字|内容|一下)?"),
    ("doc-replace", "office", "ctrl+h", "替换窗口出来了。", "打开替换；查找替换", r"(?:打开)?(?:查找(?:和|并)?)?替换(?:窗口|功能)?"),
    ("slide-show", "ppt", "f5", "开始放映了。", "开始放映；从头放映幻灯片", r"(?:从头)?(?:开始)?(?:全屏)?(?:放映|播放)(?:一下)?(?:幻灯片|ppt|演示文稿)?|(?:从头)?(?:开始|全屏)(?:演示|放映)"),
    ("slide-here", "ppt", "shift+f5", "从这一页开始放了。", "从当前页放映", r"从(?:这一?|当前)[页张](?:开始)?(?:往[后下])?(?:放映|播放|演示|放)"),
    # ---- 只在 Word 这类写字的软件里（Excel 里同样的键是别的意思，会改坏数据）
    ("justify", "word", "ctrl+j", "两端对齐了。", "两端对齐", _SEL + r"两端对齐"),
    ("page-break", "word", "ctrl+enter", "从新的一页开始了。", "插入分页符；另起一页", r"(?:插入|加)(?:一?个)?分页符?|另起一页|从新的?一页开始"),
    ("comment", "msword", "ctrl+alt+m", "批注框出来了，说内容就行。", "加个批注；插入批注", r"(?:加|插入|添加|写)(?:一?[个条])?批注"),
    ("heading-1", "word", "ctrl+alt+1", "一级标题了。", "设成一级标题；改成标题一", _SEL + _TO + r"(?:一级标题|标题[一1])"),
    ("heading-2", "word", "ctrl+alt+2", "二级标题了。", "设成二级标题；改成标题二", _SEL + _TO + r"(?:二级标题|标题[二2])"),
    ("heading-3", "word", "ctrl+alt+3", "三级标题了。", "设成三级标题；改成标题三", _SEL + _TO + r"(?:三级标题|标题[三3])"),
    ("body-text", "word", "ctrl+shift+n", "改成正文了。", "改成正文；设成正文", _SEL + _TO + r"(?:正文|普通文字)(?:样式|格式)?"),
    ("spacing-1", "word", "ctrl+1", "单倍行距了。", "单倍行距", _SEL + _SPACE + r"(?:单倍|1倍|一倍)(?:行距)?"),
    ("spacing-15", "word", "ctrl+5", "1.5 倍行距了。", "行距调成1.5倍；一点五倍行距", _SEL + _SPACE + r"(?:1\.5|一点五)倍?(?:行距)?"),
    ("spacing-2", "word", "ctrl+2", "两倍行距了。", "两倍行距；行距调成2倍", _SEL + _SPACE + r"(?:双倍|两倍|2倍|二倍)(?:行距)?"),
    # ---- Office 都一样的
    ("doc-new", "office", "ctrl+n", "新的一份开好了。", "新建一个文档；新建空白文档；新建一个表格", r"(?:新建|新开|创建|建)(?:一?[个份])?(?:新的?)?(?:空白的?)?(?:word)?(?:文档|文件|表格|工作簿|演示文稿|ppt)"),
    ("doc-open", "office", "ctrl+o", "选一个文件吧。", "打开一个文档；打开别的文件", r"打开(?:一?[个份]|别的|其他的?|另一?[个份])(?:文档|文件|表格|ppt)"),
    ("doc-link", "office", "ctrl+k", "链接窗口出来了。", "插入超链接；加个链接", r"(?:插入|加|添加)(?:一?个)?(?:超)?链接"),
    ("doc-top", "office", "ctrl+home", "到开头了。", "到文档开头；跳到最前面", r"(?:光标)?(?:跳|回|移|翻|滚)?到(?:文档|文章|表格|全文|最)的?(?:最?开头|最?前面|顶部|最上面|第一页)|(?:跳|回)到最前面"),
    ("doc-end", "office", "ctrl+end", "到末尾了。", "到文档末尾；跳到文档最后", r"(?:光标)?(?:跳|移|翻|滚)?到(?:文档|文章|表格|全文|最)的?(?:最?末尾|最?后面?|结尾|底部|最下面|最后一页)"),
    # ---- 表格
    ("sum", "sheet", "alt+=", "求和公式填上了，范围没错就说回车。", "求和；自动求和", r"(?:自动)?求(?:一?下|个)?和|(?:算|加)(?:一?[下个])?总和"),
    ("filter", "sheet", "ctrl+shift+l", "筛选切了一下。", "加个筛选；打开筛选；取消筛选", r"(?:加|加上|打开|开启|开|取消|关掉|关闭|去掉)(?:一?个|一下)?(?:自动)?筛选"),
    ("sheet-new", "sheet", "shift+f11", "新工作表建好了。", "新建工作表；加一个工作表", r"(?:新建|新加|加|插入|添加)(?:一?[个张])?(?:新的?)?(?:工作表|sheet)"),
    ("sheet-next", "sheet", "ctrl+pagedown", "到下一个工作表了。", "下一个工作表", r"(?:切|切换|去|到)*(?:到)?(?:下一?[个张]|右边的?)(?:工作表|sheet)"),
    ("sheet-prev", "sheet", "ctrl+pageup", "到上一个工作表了。", "上一个工作表", r"(?:切|切换|回|到)*(?:到)?(?:上一?[个张]|左边的?)(?:工作表|sheet)"),
    ("cell-center", "msexcel", "alt+h a c", "居中了。", "单元格居中", _SEL + r"居中(?:一下|对齐)?"),
    ("cell-left", "msexcel", "alt+h a l", "靠左了。", "单元格左对齐", _SEL + r"(?:左对齐|靠左(?:对齐)?)"),
    ("cell-right", "msexcel", "alt+h a r", "靠右了。", "单元格右对齐", _SEL + r"(?:右对齐|靠右(?:对齐)?)"),
    ("cell-font-up", "msexcel", "alt+h f g", "字大了一号。", "单元格字号调大", _SEL + r"(?:字号|字体|字)?(?:给我)?(?:调|变|弄|改|放)大(?:一?点|一?号|些)?"),
    ("cell-font-down", "msexcel", "alt+h f k", "字小了一号。", "单元格字号调小", _SEL + r"(?:字号|字体|字)?(?:给我)?(?:调|变|弄|改|缩)小(?:一?点|一?号|些)?"),
    # ---- 幻灯片
    ("slide-new", "ppt", "ctrl+m", "新加了一页。", "新建一页；新建幻灯片；加一页", r"(?:新建|新加|再加|加|插入|添加)(?:一?[个张页])?(?:新的?)?(?:幻灯片|空白页|页|ppt)?(?<=[片页t])"),
    ("slide-end", "ppt", "esc", "放映停了。", "结束放映；退出放映", r"(?:结束|退出|停止|关掉|别)(?:放映|播放|演示)(?:了)?"),
    # ---- 文件夹
    ("folder-new", "files", "ctrl+shift+n", "新文件夹建好了，名字还没改。", "新建文件夹；建个文件夹", r"(?:在这里?|在这儿)?(?:新建|创建|建)(?:一?个)?(?:新的?)?(?:空)?文件夹"),
    ("folder-up", "files", "alt+up", "回到上一级了。", "上一级；回到上级目录", r"(?:返回|回到?|到|去|打开)?(?:上一?[级层]|上级)(?:目录|文件夹)?"),
    ("folder-back", "files", "alt+left", "退回去了。", "后退；返回上一个文件夹", r"后退|返回(?:上一?个?文件夹)?|退回去?"),
    ("folder-rename", "files", "f2", "名字可以改了，说新名字。", "重命名；改个名字", r"重命名(?:一下|这个)?(?:文件夹?)?|(?:给它|给这个)?改(?:一?个|一下)?名字?"),
    ("folder-props", "files", "alt+enter", "属性窗口出来了。", "看看属性；这个文件多大", r"(?:打开|看看?|查看)(?:一下)?(?:这个|文件夹?|它)?(?:的)?属性|(?:这个|它)(?:文件夹?)?(?:有)?多大"),
    ("folder-refresh", "files", "f5", "刷新了。", "刷新", r"刷新(?:一下)?(?:文件夹|这里|列表)?"),
]


@dataclass(frozen=True)
class Move:
    label: str
    where: str
    keys: Tuple[str, ...]
    reply: str
    says: Tuple[str, ...]
    pattern: "re.Pattern"

    @property
    def dsl(self) -> List[str]:
        return ["press " + k for k in self.keys]


MOVES = tuple(Move(n, w, tuple(k.split()), r, tuple(s.split("；")), re.compile(p, re.I)) for n, w, k, r, s, p in _TABLE)
REPLIES = {m.label: m.reply for m in MOVES}
WHERE = {"any": "随时", "web": "浏览器里", "office": "Word、Excel、PPT、WPS 里都行", "text": "Word、PPT 里", "word": "Word、WPS 文字里",
         "msword": "微软 Word 里", "sheet": "Excel、WPS 表格里", "msexcel": "微软 Excel 里", "ppt": "PPT 里", "files": "文件夹窗口里"}
_KIND = {"winword": "word", "word": "word", "excel": "sheet", "et": "sheet", "powerpnt": "ppt", "wpp": "ppt"}
_BY_TITLE = (("sheet", r"\.(?:xlsx?|xlsm|csv|et)\b|工作簿\s*\d"), ("ppt", r"\.(?:pptx?|ppsx?|dps)\b|演示文稿\s*\d"), ("word", r"\.(?:docx?|wps|rtf)\b|文字文稿\s*\d|文档\s*\d"))


# 同一件事在 Mac 上按什么。没写的就是 Mac 上没有对应的键（或拿不准），交给看屏幕的那条路，不硬按
_MAC = {
    "reopen-tab": "cmd+shift+t", "incognito": "cmd+shift+n", "new-window": "cmd+n", "bookmark": "cmd+d", "bookmarks": "cmd+alt+b",
    "history": "cmd+y", "downloads": "cmd+shift+j", "address": "cmd+l", "copy-url": "cmd+l cmd+c esc", "hard-reload": "cmd+shift+r",
    "last-tab": "cmd+9", "page-full": "ctrl+cmd+f", "source": "cmd+alt+i", "print": "cmd+p", "save-as": "cmd+shift+s",
    "shot-full": "cmd+shift+3", "shot": "cmd+shift+4", "record": "cmd+shift+5", "emoji": "ctrl+cmd+space", "search-pc": "cmd+space",
    "task-view": "ctrl+up", "switch-app": "cmd+tab", "desk-next": "ctrl+right", "desk-prev": "ctrl+left", "ime": "ctrl+space",
    "ime-mode": "ctrl+space", "cut": "cmd+x", "paste-plain": "cmd+alt+shift+v", "line-start": "cmd+left", "line-end": "cmd+right",
    "bold": "cmd+b", "italic": "cmd+i", "underline": "cmd+u", "center": "cmd+e", "align-left": "cmd+l", "align-right": "cmd+r",
    "font-up": "cmd+shift+.", "font-down": "cmd+shift+,", "doc-find": "cmd+f", "doc-replace": "ctrl+h", "slide-show": "cmd+shift+enter",
    "slide-here": "cmd+enter", "justify": "cmd+j", "page-break": "cmd+enter", "comment": "cmd+alt+a", "heading-1": "cmd+alt+1",
    "heading-2": "cmd+alt+2", "heading-3": "cmd+alt+3", "body-text": "cmd+shift+n", "spacing-1": "cmd+1", "spacing-15": "cmd+5",
    "spacing-2": "cmd+2", "doc-new": "cmd+n", "doc-open": "cmd+o", "doc-link": "cmd+k", "doc-top": "cmd+home", "doc-end": "cmd+end",
    "sum": "cmd+shift+t", "filter": "cmd+shift+f", "sheet-new": "shift+f11", "sheet-next": "alt+right", "sheet-prev": "alt+left",
    "slide-new": "cmd+shift+n", "slide-end": "esc", "folder-new": "cmd+shift+n", "folder-up": "cmd+up", "folder-back": "cmd+[",
    "folder-rename": "enter", "folder-props": "cmd+i",
}
# Linux（按 GNOME 默认的键）。win 开头的键是 Windows 自己的，在这儿不是没反应就是别的意思：没写在这里的都不按
_LINUX = {"shot": "printscreen", "shot-full": "shift+printscreen", "record": "ctrl+shift+alt+r", "ime": "win+space", "run-box": "alt+f2", "start-menu": "win",
          "task-view": "win", "notifications": "win+v", "quick-settings": "win+s", "search-pc": "win", "project": "win+p", "emoji": "ctrl+."}
_SAFARI = {"downloads": "cmd+alt+l", "hard-reload": "cmd+alt+r"}


def mac_dsl(label: str, proc: str = "") -> List[str]:
    """这个动作在 Mac 上按哪些键；没有对应的返回空列表。"""
    keys = (_SAFARI.get(label) if "safari" in (proc or "").lower() else None) or _MAC.get(label, "")
    return ["press " + k for k in keys.split()]


def linux_dsl(move: "Move") -> List[str]:
    """这个动作在 Linux 上按哪些键；没有对应的返回空列表，交给看屏幕的那条路。"""
    if move.label in _LINUX:
        return ["press " + k for k in _LINUX[move.label].split()]
    return [] if any(k.split("+")[0] == "win" for k in move.keys) else move.dsl


def place(proc: str, browser: bool, files: bool, title: str = "") -> Tuple[str, ...]:
    """前台能用哪几类动作。WPS 几种文件共用一个程序，看标题里的扩展名；认不出是哪种就只给都一样的。"""
    p = re.sub(r"\.exe$", "", (proc or "").lower())
    p = {"microsoft word": "winword", "microsoft excel": "excel", "microsoft powerpoint": "powerpnt", "wps office": "wps"}.get(p, p)      # Mac 上的软件名
    if browser or files:
        return ("web",) if browser else ("files",)
    if p not in _KIND and p != "wps":
        return ()
    kind = _KIND.get(p) or next((k for k, pat in _BY_TITLE if re.search(pat, title or "", re.I)), "")
    return tuple(x for x in ("office", kind, "text" if kind in ("word", "ppt") else "", {"winword": "msword", "excel": "msexcel"}.get(p, "")) if x)


def find(low: str, where=()) -> Optional[Move]:
    """where：place() 给的那几类；也可以只写一类的名字。"""
    ok = ("any", where) if isinstance(where, str) else ("any", *where)
    return next((m for m in MOVES if m.where in ok and m.pattern.fullmatch(low)), None)


# “打开字幕”“打开筛选”“打开购物车”：是眼前这个软件 / 网页里的东西，不是一个软件的名字
IN_APP = re.compile(r"(?:这个|那个|一下)?(?:视频|直播)?(?:的)?(?:字幕|弹幕|评论区?|筛选|排序|购物车|订单|我的订单|朋友圈|公众号|小程序|文件传输助手|麦克风|摄像头|美颜|共享屏幕|屏幕共享|聊天(?:记录|窗口|面板|框|区)?|成员(?:列表)?|参会人|群聊|"
                    r"第.{1,3}[页个张条集行列节章篇]|侧边栏|工具栏|导航窗格|目录|大纲|批注|修订|歌词|播放列表|收藏|历史|详情|更多|选项|菜单|登录|客服|消息|私信|通知|个人中心|我的)(?:按钮|开关|功能|面板)?|"
                    r"(?:一?[个份张]|别的|其他的?|另一?[个份张])(?:新的?)?.{1,8}|.{1,10}(?:那个|这个|那张|这张)(?:表格?|工作表|群|人|视频|链接|页面)|.{1,10}(?<!微信)群")


# ---------------------------------------------------------------- 上网搜

_ON = r"(?:(?:在|去|上|到|用|打开)\s*(?P<site>[^\s，,。]{1,12}?)\s*(?:里|上|中|里面|上面|网站)?\s*(?:帮我|给我|去|再)?\s*)?"
_BELOW = r"(?!周(?:[的一二三四五六日天末会有]|$)|个[月星礼学]|午|班|载|雨[天时了就]|雪|棋|厨|楼|学期|半[年场夜身]|一[个次站季集]|水道|巴|肢|酒菜|饭|辈子|身)"      # “搜下周的电影”搜的是“下周的电影”
_ONCE = rf"(?:一下(?!子)|下{_BELOW})"
SEARCH = rf"(?:搜索{_ONCE}|搜一?搜|搜{_ONCE}|搜索|搜)"
LOOK_UP = rf"查{_ONCE}"
_FIND = re.compile(rf"(?:你|请|麻烦|帮我|给我|再|去|来|\s)*{_ON}(?:{SEARCH}|{LOOK_UP}|查查|查(?!找))(?:一下(?!子))?(?:关于|有关|看看)?\s*[:：]?\s*(?P<q>.{{1,40}})", re.I)
_SITE_FIRST = re.compile(rf"(?:你|请|麻烦|帮我|给我|\s)*(?P<site>[^\s，,。]{{1,8}}?)(?:里|上|上面)?{SEARCH}\s*[:：]?\s*(?P<q>.{{1,40}})", re.I)      # “B站搜罗翔”：前面真是个网站才算
_VIA = re.compile(rf"(?:你|请|麻烦|帮我|给我|\s)*(?P<site>百度|谷歌|google|必应|bing)(?:一下|{SEARCH}|{LOOK_UP})\s*[:：]?\s*(?P<q>.{{1,40}})", re.I)
_NOT_WEB = re.compile(r"文件|文件夹|[a-z]\s*盘|硬盘|本地|电脑里|桌面上|聊天记录|群里|消息|联系人|好友|邮件|标签页|这个?(?:页面|网页|文档|表格)里|页面里|文档里|屏幕|设置|软件|搜索[框栏]|余额|快递|电量|内存|几点|现在几|"
                      r"这个(?:$|是)|那个$|它|第.{1,2}[个条]|(?:搜到|搜出来|结果)", re.I)


_SHOPS = ("淘宝", "天猫", "京东", "闲鱼", "亚马逊", "什么值得买")
# 停在购物网站上问的却不是商品：还是去网上搜
_NOT_GOODS = re.compile(r"天气|气温|新闻|是什么|什么是|什么意思|的意思|为什么|怎么|如何|是谁|谁是|教程|攻略|官网|股价|汇率|热搜|比分|几号|多少度")


def _asks(text: str) -> Optional[re.Match]:
    from . import apps, sites
    s = re.sub(r"[。.!！?？~\s]+$", "", str(text or "").rsplit("当前用户要求：", 1)[-1].strip())
    m = _SITE_FIRST.fullmatch(s)
    m = m if m and (m["site"] in ("网上", "上网", "网") or sites.find(m["site"])) else _VIA.fullmatch(s) or _FIND.fullmatch(s)
    if m is None and (v := re.fullmatch(r"(百度|谷歌|google|必应|bing)\s*([a-z0-9_.-]+)(?:/\S*)?", s, re.I)) and apps.is_domain(v[2]):      # “百度 xiranya.cn”
        m = _VIA.fullmatch(f"{v[1]}一下{s[v.end(1):]}")
    return m


def looked_for(text: str) -> str:
    """叫它去网上搜的是哪几个字；不是叫它搜的是空串。"""
    m = _asks(text)
    q = re.sub(r"(?:一下|吧|呗|好吗|可以吗|行吗)$", "", m.group("q").strip(" “”\"'「」")).strip() if m is not None else ""
    return "" if _NOT_WEB.search(q) else q


def web_search(text: str, front_site=None, web_front: bool = False) -> Optional[Tuple[str, str]]:
    """“在B站搜猫”“搜一下哈尼斯是什么”→ (网址, 在哪搜)。说的是本机文件、聊天记录之类的返回 None。
    没说在哪搜：前台网页自己能搜就在那儿搜，否则用搜索引擎；前台根本不是网页时也返回 None，让看屏幕的那一路判断。"""
    from . import apps, sites
    m = _asks(text)
    if m is None:
        return None
    q = re.sub(r"(?:一下|吧|呗|好吗|可以吗|行吗)$", "", m.group("q").strip(" “”\"'「」")).strip()
    name = (m.group("site") or "").strip()
    name = "网上" if name == "网" else name
    if name.lower() in ("谷歌", "google"):
        return "https://www.google.com/search?q=" + sites.quote(q, safe=""), "谷歌"
    if not q or re.match(r"[这那框栏]", q) or _NOT_WEB.search(q) or (name and _NOT_WEB.search(name)) or re.fullmatch(r"(?:一下|东西|这个|那个|它|索|网页?|视频|资料)", q):
        return None
    if re.search(r"[\u4e00-\u9fff]\s*点\s*c\W?\s*(?:n|o\W?\s*m)$", q, re.I):      # “西雅亚点 C N”：念的是网址，记着的里面又没有。照字面搜准错，让模型想想是哪个
        return None
    if name in ("网上", "网", "浏览器", "网络", "搜索引擎", "上网"):
        return sites.search_url(q), "网上"
    if name:
        site = sites.find(name) or sites.find(sites.split(name)[0])
        if site is None or not site.search:
            return None
        return sites.search_url(q, site), site.names[0]
    if apps.is_domain(q):      # “搜索 xiranya.cn”：搜的是一个网址，在B站里搜没有用，也不管前面是哪个窗口
        return sites.search_url(q), "网上"
    if not web_front:
        return None
    if front_site is not None and front_site.search and front_site.names[0] not in ("ChatGPT", "chatgpt") \
            and not (front_site.names[0] in _SHOPS and _NOT_GOODS.search(q)):
        return sites.search_url(q, front_site), front_site.names[0]
    return sites.search_url(q), "网上"
