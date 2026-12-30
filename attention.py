"""这句话是不是对电脑说的。全在本机判断，不问模型：不是对电脑说的就当没听见，不显示、不记录、不发出去、不出声。

麦克风一直开着，听到的大多不是口令：跟人聊天、讲解录屏、打电话、自言自语、旁边的视频。原来每句都交给大模型去想
“是不是在跟我说”，既花钱，又常常想错了蹦出来接话。这里反过来：**像是在让电脑做事，才放行**，拿不准就不理。

放行的四种情况：
1. 明明白白在叫它：“仓颉，……”“电脑，……”，或者他起的名字（callname.py）。这时说什么都行，聊天、提问也行。
2. 整句是让电脑做的事：“打开微信”“声音小一点”“把这段翻译成英文”。
3. 它刚办完事或刚问了一句，接着说的短话：“不是这个”“下一个”“对”“发给王伟”。这些话平时单独听到不算。
   办事时问的（“要哪一个？”），答什么都收；闲聊时反问的、没把握的一句引出来的，得真像在答那句才收：
   不然旁边的视频放进来一句，它反问一句，后面句句都成了“回答”。
4. 刚打开收音的一分钟里，打招呼、问听不听得到：“你好”“听得到吗”。这时候多半是在试它；过了这一分钟就不算了。

挡掉的线索主要看“是在让谁做”：讲给观众听的（我们、大家、接下来）、说过去的事（昨天、已经、的时候）、
聊看法（觉得、其实、好像）、问人的（吗、呢、怎么）、让人搭把手的（帮我拿一下杯子）。

按住说话、打字、点名叫它都不经过这里。
"""
from __future__ import annotations

import itertools
import json
import math
import re
import time
import zlib
from array import array
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

import callname

NEXT_S = 30.0          # 刚打过交道：接着来的整句口令不再挑说法
FOLLOW_S = 15.0        # 办完一件事之后这么久内，短的接话算数
ANSWER_S = 25.0        # 它问了一句之后，等回答的时间
CROWD_S = 12.0         # 旁边刚有人说过话（聊天、电话、视频）的这么久内，话里得说到电脑上的东西才算对它说的
CHAT_S = 10.0          # 聊天时它反问了一句，这么久内的短话还当成在答
HELLO_S = 60.0         # 刚打开收音这么久内，“你好”“听得到吗”是在试它
BUSY_S = 90.0          # 交给它一件事之后最多当它还在忙这么久（忙的时候“停”“不对”都算数）
MAX_PLAIN = 48         # 没点名、又没有明确说法的长句，多半是在跟人说话

_PUNCT = r"[\s，,。.、！!？?；;：:~～…“”\"'‘’（）()]"
_FILL = re.compile(rf"^(?:(?:[嗯呃额啊哦噢唉哎诶欸喂]|好了?|行了?|对了?|ok|okay|那个|那就?|然后|现在|麻烦了?|再){_PUNCT}*)+(?=\S{{2}})", re.I)      # 里面别再写 嗯+：“嗯嗯嗯……”会有无数种拆法，越长越慢
_END = re.compile(rf"{_PUNCT}+$")
_ER = re.compile(r"[，,]\s*(?:呃+|额+|嗯+|那个)(?=[，,])[，,]\s*(?=\S{2})")      # “把这张图，呃，转成 PDF”

# ---------------------------------------------------------------- 点名

_NAME = re.compile(rf"^(?:嘿|嗨|喂|hey|hi|你好|哎|诶)?{_PUNCT}*(?:仓颉|苍颉|仓杰|苍杰|仓结|藏颉|cang\s*jie)(?:助手|语音|同学)?(?!创造|造(?:字|了|出)|发明|输入法|是(?:谁|黄帝|古代|传说)|的(?:传说|故事)|庙){_PUNCT}*", re.I)
_PC_CALL = re.compile(rf"^(?:嘿|嗨|喂|hey|hi|你好|哎|诶)?{_PUNCT}*电脑(?:助手)?(?:{_PUNCT}+|(?=(?:你|帮我|给我|请)))(?!.{{0,4}}(?:坏|卡|慢|死机|太|好|真))", re.I)



# 话说到一半才叫它：“电话打完了，电脑，把会议软件关掉”。两边都有停顿，后面又是一句吩咐才算
_MID = re.compile(rf"[，,。；;]\s*(?:电脑|仓颉|苍颉)[，,]\s*(?=(?:把|将|帮我|给我|打开|关|退出|搜|播放|暂停|切|删|发|放))")


def called(text: str) -> int:
    """开头叫了它一声，叫到第几个字为止；没叫就是 0。“电脑”不在这里：它后面得像在吩咐才算（_PC_CALL）。"""
    m = _NAME.match(text)
    if m or (n := callname.starts(text)) == 0 and (m := _MID.search(text)):
        return m.end()
    return n


# 试它在不在、听不听得到。只在刚打开收音时算数
_HI = r"(?:喂|嘿|嗨|哈喽|哈[啰罗]|你好|您好|早上好|下午好|晚上好|hello|hi|hey)"
_HEAR = (r"(?:(?:你|您)?(?:现在)?(?:能不能|可不可以|能|可以)?(?:听得到|听不听得到|听到|听得见|听见|听得清|听清楚?|在听|在不在|在)(?:了)?(?:我)?(?:在)?(?:说话|讲话|说的?话|的?声音)?(?:了)?(?:吗|么|嘛|没有?|不)?"
         r"|can you hear me|are you there|(?:你)?(?:怎么|为什么|为啥|咋)(?:还)?(?:没反应|没有反应|不说话|不理我|听不到我?(?:说话)?)|(?:说话|回答我?)(?:呀|啊))")
_HELLO = re.compile(rf"^(?!(?:在|听到|听见)$)(?:{_HI}(?:呀|啊|吗)?{_PUNCT}*)+{_HEAR}?$|^(?!(?:在|听到|听见)$){_HEAR}$", re.I)
_MISHEARD_HI = re.compile(r"^(?:wait|way|wei)$", re.I)      # 单独一声“喂”常被听成 Wait
_CAN_HEAR = re.compile(r"听|hear", re.I)


def hello_reply(text: str) -> str:
    return "听得到，你说。" if _CAN_HEAR.search(text or "") else "我在，你说。"


# ---------------------------------------------------------------- 不是对电脑说的

_VIEWERS = re.compile(
    r"我们|咱们|咱(?!俩)|大家|各位|观众|朋友们|同学们|宝子们|家人们|屏幕前|弹幕里|评论区(?:告诉|留言|见|扣)|这节课|这期|本期|下期|这一步|第[一二三四五]步|首先|"
    r"(?:接下来|这时候|这个时候)(?!打开|关|把|帮)|可以看到|就能看到|会看到|看到没有?|演示|给你们|教你们?|你们|就可以了|就行了|就好了|就会|就能|就出来|是这样|这样子?(?:的话|就|呢)|"
    r"的话(?!筒|题|费|剧)|也就是说|换句话说|需要注意|注意一下|记得(?!提醒)|千万|一定要|点赞|关注一下|一键三连|如果你|假如|要是你")
_PAST = re.compile(
    r"昨天|前天|昨晚|上次|上回|那天|那次|当时|后来|以前|从前|之前(?!那|的)|刚刚我|刚才我|去年|上周|上个月|小时候|的时候|已经|早就|一直(?!往|向|到|按|播|放|翻|滚)|老是|总是|每次|每天都|经常|有时候|"
    r"本来|结果(?!页|里|按|导|发|放|保存|复制|贴)|原来是|从来|没想到|差点|终于|居然|竟然|果然|过(?:了)?(?:一次|几次|吧|啊|的|没有?|吗|呢)?$|(?:打开|关|发|删|点|存|搜|下载|装|写|改|弄|看|听|说|买|做|用)过")
_TALKING = re.compile(
    r"觉得|感觉|认为|以为|听说|据说|其实|反正|毕竟|所以说|因为|不然|要不然|否则|说实话|老实说|说白了|就是说|我是说你|怪不得|难怪|好像|似乎|估计|可能|应该|说不定|大概是|"
    r"哈哈|呵呵|嘿嘿|天哪|天啊|我的天|哎呀|哎哟|妈呀|卧槽|我去|牛[逼啊]|真的假的|不会吧|是吧|对吧|对不对|好不好$|行不行$|懂不懂|知道吗|知道不|你说呢|"
    r"(?:真|太|好|挺|蛮|超|特别|非常|这么|那么)(?:好[看吃玩用听]|难|贵|便宜|累|烦|慢|快|热|冷|吵|厉害|可爱|离谱|搞笑|麻烦|方便|复杂|简单|多|久)(?:了|啊|呀|的|吧|哦)*$|(?:吧|嘛|呗|啦|咯|哦|喔|耶|哟)$")
_ASKING = re.compile(r"(?:吗|呢|么|不|没有|没)$|什么|怎么|咋|为啥|为什么|干嘛|干吗|谁|哪[里儿个些天种]|哪$|几[点号个次岁]|多少|多[大久长高远]|是不是|有没有|要不要|会不会|能不能(?!帮|把|给|打|关|再|调|放|切)|可不可以(?!帮|把|给|打|关)|行吗|好吗|对吗")
# 主语是别人，或在说自己的事
_WHO = re.compile(
    r"^(?:他|她|它们?|他们|她们|人家|有人|别人|老板|老师|经理|客户|医生|妈妈?|爸爸?|老公|老婆|宝宝|宝贝|孩子|哥|姐|弟|妹|爷爷|奶奶|阿姨|叔叔|师傅|小[^\s把将点说搜红]{1,2}(?=你|，|,|帮|把|在|说|去|来)|老[王李张刘陈杨赵黄周吴](?=你|，|,|\S))"
    r"|^我(?!想?要?(?:打开|关掉|听|看|搜|查|放|切)|要(?:搜|看|听|打开|用)|想(?:听|看|搜|查|打开|用))(?!的?(?:电脑|桌面|屏幕|文档|下载))"
    r"|^(?:这|那)(?:是|不是|都|就|才|也|种|时|样|么|边(?!的)|家|位|事|天|会儿|玩意|东西(?!删|关|发))|^(?:不是|没有|没事|没关系|不用|不要|不行|不好|不过|但是|可是|而且|虽然|还是|就是|只是|因为|所以|除了|到底|究竟)(?!这个$|那个$)")
# “你……”：叫得出具体动作、又不是在催人、问人，才可能是对电脑说的
_YOU_PERSON = re.compile(r"^你(?!帮|给我(?:打开|放|搜|关|切|找|调)|把|打开|关掉|关了|关闭|搜|点|切|放大|缩小|播放|暂停|往[上下]|翻)|^你.{0,12}(?:没|不|是|在|有|去|来|吃|说|想|知道|看见|记得|别|先|快|自己|回头|待会|等会|等下|明天|晚上|下午|到家|有空)")

# 让人搭把手：东西是摸得着的，或动作电脑做不了
_THINGS = re.compile(
    r"门(?!户|店|票)|窗户|窗帘|灯(?!片)|空调|风扇|暖气|冰箱|洗衣机|电视|水龙头|水壶|杯子?|碗|筷|盘子|锅|火(?!狐|车|山|绒)|煤气|饭|菜(?!单|谱|鸟)|汤|水果|苹果(?=给|洗|拿|切|递)|牛奶|咖啡|奶茶|外卖(?!平台|软件)|零食|"
    r"衣服|裤子|鞋|袜|外套|帽子|伞|包包|书包|袋子|箱子|椅子|凳子|桌子|沙发|床|被子|枕头|毛巾|纸巾|垃圾(?!邮件|箱|桶|文件|短信)|地(?:扫|拖)|拖把|扫把|钥匙|钱包|手机(?!版|号|壁纸|网|投|照片)|充电器|充电宝|数据线|耳机(?!音量)|快递|包裹|药|孩子|(?<!酷)狗|猫(?!眼)|花浇|(?<!购物)车(?!票|型|载|次)|作业本|笔(?!记)|本子|鸡蛋|酱油|生抽|老抽|盐(?!城)|面粉|面团|葱花|烤箱|剪刀|胶水|尺子|盒|瓶|吸管|勺|刀")
_HANDS = re.compile(r"(?:帮我|给我|替我|你|把.{1,8}|去|来|顺便|麻烦)*(?:拿|递|端|倒(?!序|计|放|退)|捡|抱|背(?!景)|扶|搬|抬|洗|擦|扫(?!描|码)|拖(?!到|进|动|拽)|叠|晾|晒|煮|炒|烧|热一下|喂|哄|浇|修|按摩|捶|签(?:个|一下)?(?:字|收)|取(?!消|色)|送(?!达)|接(?:一下)?(?:孩子|人|电话)|叫(?:一下|醒|他|她|个车)|喊|等(?:我|一下我|会儿)|让(?:一下|开)|过来|过去|坐|站|走|跑|睡(?!眠)|起床|吃|喝|尝|穿|脱|戴)")

# ---------------------------------------------------------------- 是对电脑说的

_WHEN = r"(?:[\d一两二三四五六七八九十半几]+个?(?:半)?(?:秒钟?|分钟|小时|钟头|刻钟)(?:之后|以后|后)?|今晚|明天|明早|待会儿?|等会儿?|(?:早上|上午|中午|下午|晚上)?[\d一两二三四五六七八九十]+点(?:半|钟|整|[\d一二三四五六七八九十]+分)?)"
_APPS = r"(?:微信|qq|钉钉|飞书|抖音|快手|小红书|微博|知乎|淘宝|京东|拼多多|美团|b站|哔哩哔哩|优酷|爱奇艺|腾讯视频|网易云(?:音乐)?|qq音乐|酷狗|百度|必应|谷歌|google|chrome|safari|edge|浏览器|word|excel|ppt|powerpoint|wps|文档|表格|访达|finder|备忘录|邮件|邮箱|日历|地图|电脑|网页|桌面|地址栏|搜索框|输入框|文件夹|剪贴板)"
_LEAD = r"(?:你|请|麻烦你?|劳驾|帮忙|帮我|帮(?=[^\s我]{0,3}把)|给我|替我|直接|马上|赶紧|快点?|立刻|现在|就|再|先|往[上下左右]边?|重新|继续|接着|顺便|自动|强制|定时|稍微|慢一?点儿?|快一?点儿?|一直|全部|都|让电脑|让它|" + _WHEN + r"|" + _APPS + r"(?:上面?|里面?|中|这边)?(?!的)|能不能|能|可以|可不可以|我(?:想|要|想要)|我(?=[看听]?一?下)|听我说|把它|，|,|\s)*"
_ACT = (
    r"打开|进(?:入|一?下|到)|降(?:低|到)|升(?:高|到)|起草|拟(?:一|个)|回绝|婉拒|睡眠|截(?:取|下)|注册|申请(?:一?下|一?个|个)|登[录陆]|签(?:个|一?下)?到|求(?:个|一下)?(?:和|平均)|不要(?:自动|休眠|锁屏|息屏|弹)|关(?=微信|qq|浏览器|窗口|标签)|连(?=wifi|蓝牙|热点)|开启|启动|开(?:一?下|个|一个|到|始(?:录|播|放|计时|共享|下载)|弹幕|字幕|声音|静音|麦|摄像头|会员|评论)|关(?:闭|掉|了|上|一下|弹幕|字幕|声音|静音|麦|摄像头|评论)|共享屏幕|联系客服|组合|退出|退回|切换?(?:到|回|成|一下)|切[^，。]{0,8}(?:窗口|标签|输入法|模式|桌面)|跳(?:到|转|过)|回到|返回|后退|前进|刷新|重新加载|"
    r"(?:往|向|朝)[上下左右](?:翻|滚|滑|拉|划|移|挪|一点)|(?:往|向)[前后](?:跳|倒|快进|快退)|滚(?:动)?(?:到|一下)?|翻(?:到|页|译|一[页下])|上翻|下翻|放大|缩小|调[大小高低亮暗到成整一]|最[小大]化|全屏|分屏|靠[左右]|置顶|"
    r"点(?:一?下|击|开|那个|这个|第|左|右|上|下|最|中间|确定|取消|保存|登录|发送|关闭|播放|暂停|赞|(?=[「“\"\w]))|单击|双击|右键|右击|选(?:中|择|上|第|那个|这个|一下)|全选|勾(?:选|上)|取消(?:勾选|静音|全屏|选中|关机|收藏|关注|订阅)?|拖(?:动|到|进|拽)|"
    r"输入|打字|打上|写上|写(?:一|个|封|段|篇|份|条|句)|填(?:上|写|入|一下|到)|粘贴|贴(?:到|上|过去)|复制|拷贝|剪切|撤销|撤回|重做|恢复|保存|另存|存(?:到|成|为|一下|个|进)|删(?:除|掉|了|一下|去)|清(?:空|除|理|掉)|重命名|改(?:成|为|名|一下|到)|换(?:成|到|个|一[个首集张])|替换|"
    r"新建|新开|新增|创建|建(?:一?个|好)|截(?:图|屏|个|一[张个下])|录(?:屏|个屏|一段)|搜(?:索|一?下|搜|个|到)?|百度(?:一下|搜)|谷歌(?:一下|搜)|查(?:找|询|看|一?下|查|个)?|找(?:一?下|到|出|找|个|出来)?|"
    r"播放|播(?:一?下|第|个)|放(?:一?[首下个集段]|点|到|大|歌|音乐|第|周杰伦)|暂停|停(?:止|一下|掉|了)|继续(?:播|放|往|读|写)?|下[一]?[首集个页张](?!说|讲|人)|上[一]?[首集个页张](?!说|讲|人)|快进|快退|倒退|倍速|静音|循环|单曲|随机|收藏|点赞|关注|订阅|"
    r"加(?:粗|个|一[行列页个]|上|到|入|大|购)|斜体|下划线|居中|(?:左|右|两端|垂直|水平)对齐|插入|排序|按.{1,10}(?:排|分)|筛选|求和|合并|拆分|冻结|标(?:红|黄|成|注|记|一下|出)|设(?:置|成|为|一下|个|到)|"
    r"发(?:给|送|到|一[条个份封下]|个|条|封|消息|邮件|微信)|回(?:复|一下|他|她)|转发|写(?:邮件|信)|翻译|总结|概括|整理|归类|归档|汇总|提取|列(?:出|个|一下)|对比|比较一下|计算|算(?!了|是|不)(?:一?下|出|个)?|统计|检查|校对|润色|改写|生成|画(?:个|一)|做(?:个|成|一[个张份])|"
    r"导出|导入|下载|上传|安装|卸载|更新|升级|解压|压缩|打包|打印|扫描|连(?:接|上|一下)|断开|锁(?:屏|定|上)|关机|重启|注销|睡眠|休眠|待机|息屏|熄屏|投屏|提醒|定(?:个|一个)|设(?:个|一个)?(?:闹钟|提醒)|倒计时|记(?:住|下|一下|录)|读(?:一?下|出|给)|念(?:一?下|出|给)|看(?:一?下|看)?|显示|隐藏|展开|收起|折叠|移(?:动|到|走)|挪(?:到)?|登录|提交|确认|同意|接受|拒绝|允许|签到|播报")
_ORDER = re.compile(rf"^{_LEAD}(?:{_ACT})", re.I)
_BA = re.compile(rf"^{_LEAD}(?:把|将)(?P<o>.{{1,24}}?)(?:都|全部?|全都|给我|再|重新|往[上下左右]|从.{{1,10}})*(?:{_ACT}|弄|搞|做|变|合|调|发|存|放|排|关|开|删|改|贴|填|写|移|拉|读|念|算|标|去掉|叉掉|拿掉|切|换|转|收|拖|传|加|缩|放|(?:给\s*)?(?:quit|close|delete|open|copy|save|send|share|download|mute))", re.I)
_IN = re.compile(rf"^{_LEAD}(?:在|用|去|到|从|给|按|对|跟|和|以|照着?|根据)(?P<o>.{{1,20}}?)(?:里面?|上面?|中|那里|这里|里头|旁边|下面|后面|前面|最后|开头|末尾)?(?:帮我|给我|再|都|直接|重新)*(?:{_ACT}|发|写|填|打|存|放|贴)", re.I)
# 东西放前面说的：“声音小一点”“微信关掉”“字体大一号”
_ABOUT = (r"声音|音量|亮度|屏幕|字(?:体|号)?|页面|网页|窗口|画面|视频|弹幕|字幕|倍速|速度|播放|歌|音乐|背景|颜色|行距|间距|格式|标题|正文|表格|单元格|这[一]?[行列页段张个句]|第.{1,3}[行列页段张个条集首章]|"
          r"标签页?|文件夹?|文档|桌面|壁纸|输入法|麦克风|摄像头|蓝牙|wi-?\s?fi|网络|热点|勿扰|深色|浅色|夜间|暗色|模式|截图|微信|浏览器|软件|程序|应用|清晰度|画质|分辨率|缩进|电脑|鼠标|光标|回收站|废纸篓|剪贴板|亮|暗|价格|日期|图片|照片")
_CHANGE = (r"(?:再|都|全|给我|帮我|稍微|往[上下左右]|调|改|变|弄|换|开|关|放|设|切|搞|点|得|到|成|为)*(?:打开|关掉|关了|关闭|关上|不要.{1,6}|别.{1,6}|降.{0,5}|升.{0,5}|加.{1,6}|写.{1,16}|开|关|大|小|高|低|亮|暗|快|慢|粗|细|宽|窄|深|浅|停|满|最大|最小|居中|加粗|删掉|删了|删除|隐藏|清空|"
           r"去掉|成.{1,8}|到.{1,8}|为.{1,8}|.{1,4}个?字符|收藏|复制|保存|撤销|放大|缩小|刷新|切换|静音|暂停|继续|全屏|合并|排序|对齐|标红|标黄|翻译|导出|打印|连上|断开|\d+(?:\.\d+)?倍?%?|百分之.{1,4}|[一两二三四五六七八九十]+(?:倍|号|成)?)(?:速|频|色|体|键|来|去)?(?:一?点儿?|一?些|一下|一号|一倍|两号|一行|一格)?")
_THING_FIRST = re.compile(rf"^(?:把|将|这个|那个|当前|现在的?|电脑的?(?=.)|系统的?|整个|所有的?|全部的?)*(?:.{{0,8}}?)(?:{_ABOUT})(?:的)?(?:声音|音量|颜色|大小|亮度|字体|窗口|页面)?{_CHANGE}(?:了|吧|来|啊)?$", re.I)
_SHORT = re.compile(
    r"^(?:全屏|退出全屏|截图|截屏|截个[图屏]|录屏|静音|取消静音|暂停|播放|继续播放?|锁屏|撤销|重做|全选|复制|粘贴|剪切|保存|刷新|后退|前进|返回|回车|确认|删除|换行|空格|退格|加粗|斜体|居中|下划线|倍速|求和|分屏|"
    r"(?:下|上)一?(?:页|首|集|个视频|首歌|个标签页?|张|曲|步)|往[上下左右](?:翻|滚|滑|拉|划)?(?:一?点儿?|一?下|一?页|一?些)?|(?:大|小)声一?点儿?|(?:再)?(?:大|小|响|轻)一?点儿?声|(?:翻|滚|回|跳|拉|划)到(?:最)?(?:顶部?|底部?|上面|下面|开头|末尾)|(?:两|一点五|一点二五|二|三|\d(?:\.\d+)?)倍速?(?:播放)?|点赞|投币|收藏|关注|举手|自动换行|全部(?:删除|关掉|关闭|选中|展开)|到[a-z]\d+|(?:快|慢)一?点放?|"
    r"(?:深色|浅色|夜间|暗色|勿扰|专注|飞行)模式|(?:双|单)击|右键|新标签页?|显示桌面|回到桌面|不看了|别放了|别播了)(?:一下|吧|了)?$", re.I)
_DONE_WITH = re.compile(rf"^(?:这|那)?(?:个|些|几个)?(?:{_ABOUT}|{_APPS}).{{0,3}}不(?:看|用|要|听)了[，,\s]*(?:把?它?们?)?(?:关|退|删)(?:掉|了|闭)?(?:它们?)?(?:吧)?$", re.I)
# 写给别人的话、要写的内容里什么词都可能有：动作已经说清楚了，后面的内容不拿来判断
_CARRIES = re.compile(rf"^{_LEAD}(?:用(?:微信|qq|钉钉|飞书|邮件))?(?:(?:给|跟|向|和|回复?|发给|通知|告诉)(?P<w>(?!你|咱)[^，,。：:的]{{1,8}}?)(?:发|回|写|打|留|说|讲)(?:一?[个条封句声下]|微信|消息|信息|邮件|qq|短信|私信|语音|说)*|在.{{1,10}}?群里?面?发(?:一?[句条个段]|消息|信息)|(?:起草|拟|回绝|婉拒|回复)|(?:在.{{1,8}})?加(?:上)?一[句段行]|(?:标题|正文|主题|内容|备注)(?:写|改成|填|就写)|(?:输入|打字|写上|打上|填上|写入|记下|记一下|搜索|翻译(?:一下)?|百度(?:一下)?|(?:微信|qq|钉钉|飞书)(?:上|里)?(?:给|跟|告诉|回复?).{{1,8}}?(?:说|发|讲)))", re.I)

# 接着上一件事说的短话
_FOLLOW = re.compile(
    r"^(?:不|不对|不是(?:这个|那个|的|这样)?.{0,10}|错了|点错了.{0,8}|弄错了|不要这个|换一?个|换别的|另一?个.{0,4}|另外.{0,8}|(?:再|还要?)(?:来|往|大|小|多|少|快|慢|高|低|亮|暗|试|找|看|点|翻).{0,8}|"
    r"不要(?:这|那)个[，,\s]*(?:点|选|要|换|打开|放).{2,12}|(?:弄|放|切|换|退)回(?:来|去)|第.{1,3}[个条行页张集首项](?:.{0,6})?|(?:上|下|左|右|前|后|中间|最)(?:面|边|一)?(?:的)?(?:那?一?个|那?一?条)?|就?(?:这|那)个(?:吧|就行)?|继续|接着(?:来|做|弄)?|然后.{2,16}|"
    r"没(?:有)?(?:打开|关掉|成功|反应|点到|弄好|发出去|变|看到|保存).{0,6}|(?:还是|又)(?:没|不|错).{0,8}|(?:大|小|多|少|快|慢|高|低)(?:一?点儿?|一?些)|多了|少了|太(?:大|小|快|慢|亮|暗|响|吵)了?|够了|可以了|"
    r"(?:不对|不是|错了|点错了)[，,\s]+(?:是|要|我要|我说的是)?(?!.*[他她们]).{2,14}|取消|算了.{0,4}|不用了|别(?:发|关|删|点|弄|动|放|开|写|搜)了?.{0,4}|撤回来?|改回(?:来|去)|还原|关掉|关了|打开它?|发(?:吧|出去)?|删(?:了|掉)吧?|都要|都不要|全部|(?:不用了?[，, ]?)?(?:多?谢谢?|辛苦)(?:你|啦|了)?)$")
_ANSWER = re.compile(r"^(?:是的?|对的?|好的?|行|可以|嗯+|没错|要|要的|确认|确定|发吧|删吧|关吧|不是?|不要|不用|不行|先不|别|取消|算了|第.{1,3}[个条]|.{1,24})$")
_STOP = re.compile(r"^(?:停|停下|停一下|停停停|别说了|别念了|闭嘴|安静|等等|等一下|取消|不对|不是|错了|别|算了|别动|别弄了|够了|stop|wait|cancel|no)(?:吧|了|啊)?$", re.I)
_STOP_THEN = re.compile(r"^(?:(?:停|等等|等一下|不对|错了|别弄了?|别动)[，,。\s]*)+(?:先|别|不|是|我(?:要|说)的?是|换|要).{1,12}$")
# 半句话的后半截：“的关键一环”“也在最后关头”“而另一支队伍”。口令不这么起头
_TORN = re.compile(r"^(?:的(?!确|话|士)|们|而(?!且[把打关])|却|则|以及|并(?!排|列|[把且])|所(?!有)|也(?=在|是|有|就|不|没|许|能|会|曾|都|让|从)|是(?=(?:整个|这个|那个|一|他|她|我|最|因为|由|当).{4}))")
# 问的是要写、要说、要找的内容：答什么都可能，长一点也收
_WHAT_TO = re.compile(r"(?:说|写|发|搜|查|找|填|输入|打|记|叫|提醒|标题|内容|名字|备注)[^，,。？?]{0,4}(?:什么|啥|哪几个字|几点)|几点|多久|存(?:到|在)哪|发给谁")
_WH = re.compile(r"什么|啥|哪|谁|怎么|咋|为何|多少|多久|几(?=[点号次岁天楼]|个人)")
_NOD = re.compile(r"^(?:是的?呀?|对[的啊呀]?|嗯+|好[的啊呀吧]?|行[啊吧]?|可以[啊的]?|没错|要[的啊]?|想[听看要]?|确认|确定|不是?|不对|不要|不行|不想|没有|有|先不要?|先别|别|再?来(?:一个|吧)|继续|来|yes|no|ok(?:ay)?|sure)(?:[，,\s].{1,16})?$", re.I)
_SURE_ASK = re.compile(r"^(?:刚才那句[，,]?是)?要.{2,40}吗$")      # 会丢东西、没把握的，动手前问的那一句
_SHRUG = re.compile(r"^(?:随便|都行|都可以|无所谓|不知道|不清楚|算了|不用了?|没事|不说了|你定|你决定|你看着办|取消)(?:吧|了|啊|呀|啦)*$")
_PICKS = re.compile(r"^(?:就|要|是|选)?(?:第.{1,3}[个条张份]|[左右上下前后中]面?边?(?:的)?那?[一个]+|最.{1,2}(?:的?那[个份张条封首集本篇]|的)|这个|那个|两个都要?|都要|都不是?|全部)(?:吧|的)?$|^(?!.*[你他她]).{2,14}(?:那|这)一?个$")
# 办事时问了一句，答话该像什么样。问的是谁、哪个、几点、放哪儿，答的就该是个名字、时间、地方；视频里随便一句多半对不上
_ASKED = re.compile(r"^.*[？?]|(?:吗|呢|哪个|哪一个|谁)[。.]?$")                 # “是哪个文件夹？说名字就行。”问在前半句
_BRIEF = re.compile(r"^(?:先)?(?:不(?!过|管|仅|但|得不|知不觉|好意思|可思议|愧|得)|别(?!人|的)|算了|取消|停(?!车)|等(?:等|一下|会)|对(?!面|方|于|手)|是(?!因为|由|当|整个)|好的|好像是|行|可以|要(?!是|求|知道)|没错|确[认定]|(?:两个|三个)?都|随便|只|重|教我|你(?:直接|来|定|做|看着|帮我)|"
                    r"我也?(?:不记得|不知道|忘了|自己)|就(?:要|用|是|叫|写|说|按|发|去|放|这|那|它|默认|最|桌面|[上下前后左右第])|第.{1,3}[个张条份列行首]|最(?:后|新|近|左|右|上|下|大|小)|[上下前后左右中]面|倒数第|留|先|还是|没(?!想|有人)|全|一个都|一样|加|往|另|换(?!上)|再(?!见)|改|做|跟(?:上次|上周|刚才|原来|之前|系统)|直接|除了|现在|定时)")
_BE = re.compile(r"^(?:就)?(?:我(?:说的?|要的|是说|想要)|叫|是|用|按|放(?!技能|开)|存|保存到|导|翻成|发给?(?!布)|给|找|去|在|从|选|点(?!亮)|打开|写|交给|弹|标题|名字|主题|内容|备注)")
_CROWD = re.compile(r"家人们|同学们|宝宝们|兄弟们|姐妹们|老铁|各位|观众|一键三连|直播间|弹幕|评论区|小黄车")
_WHEN = re.compile(r"[\d零一二两三四五六七八九十半几](?:点|号|分|刻|个?(?:小时|钟头|月|星期|礼拜|周)|天|秒)|今[天晚早]|明[天晚早]|后天|周[一二三四五六日天末]|星期|礼拜|[上下]个?(?:周|月)|早上|上午|中午|下午|晚上|午[饭休]|马上|待会|一会|月底|年底|初[一二三四五六七八九十]")
_NUMBER = re.compile(r"[\d零一二两三四五六七八九十百千半]")
_PLACE = re.compile(r"[里上]$|里面?|盘|桌面|文件夹|目录|下载|文档|[上下左右中]面|旁边|这儿|那儿|当前")
_CHATTY = re.compile(r"[你您他她我咱了吗呢啊呀哦啦嘛哈嘿哎]|怎么|什么|为啥|真|太|吧.|快|^(?:这|那)(?!个|张|份|首|种)|好[^\s]{1,2}$")

_COMMON = re.compile(r"什么|怎么|哪[一个种些里]*|今天|昨天|明天|现在|时候|情况|一[个下种些]|这[个种些]|那[个种些]|没有|不是|还是|可以|[你我他她它的了吗呢吧啊呀是在有说要不就都也还很最这那和跟把给让会能]")


def _chars(s: str) -> str:
    return re.sub(r"[\W_]+", " ", _COMMON.sub(" ", s.lower()))


def _on_topic(s: str, asked: str) -> bool:
    """答话里有问话里的词：“热闹还是安静？”“安静一点的”；或者接着那个动作说：“在写什么？”“在写一个网站”。"""
    a, b = _chars(s), _chars(asked)
    two = lambda t: {t[i:i + 2] for i in range(len(t) - 1) if " " not in t[i:i + 2]}      # noqa: E731
    if two(a) & two(b) or len((set(a) & set(b)) - {" "}) >= 2:
        return True
    return any(v not in "是有说" and v in s[:3] for v in re.findall(r"([\u4e00-\u9fff])(?:什么|啥|哪|谁)", asked))


# 话没说完，或者说到一半不要了：“关了之后”“发给那个谁”“往下面再”“放那个，算了”
_HALFWAY = re.compile(r"(?:之后|以后|的时候|的话|那个谁|什么来着\S{0,3}|就是(?:那个)?|[，,]\s*(?:取消|算了|呃+|嗯+))$|^(?:往|向|到).{1,4}再$|^(?:打开|关掉?|点|选|切到)那个就是")
_NO_VERB = re.compile(rf"^{_LEAD}(?:把|将)[^，,]{{0,6}}?(?:{_ABOUT}|{_APPS}|[那这]个)$", re.I)      # “把那个窗口”
_GLUED = re.compile(r"(?:然后|还有|接着|帮我|给我|把|声音|音量|亮度|这个|那个|当前|打开|搜索?|发给|告诉|跟|和|到|在|输入|写)$")


_front_backend = None


_QUIET = re.compile(rf"^{_LEAD}(?:把)?(?:你的?|你自己的?)?(?:(?:关掉|关闭|关了|关上|停止|停掉)(?:一下)?(?:你的?)?(?:收音|听音|接收声音|声音接收|听写功能|耳朵)(?:功能)?|(?:收音|声音接收|耳朵)(?:功能)?(?:给我)?(?:关掉|关闭|关了|关上|停掉)|(?:先|都)?(?:别|不要|不用)(?:再)?听(?:我说话?|我们说话?)?|静音(?:你的)?麦克风|(?:关掉|关闭|关了)你的?麦克风)(?:了|吧|啦)*$")


# 说得再随口也只可能是对它说的：“你自己静音”“收音关一下”。“休息吧”“退下吧”电视剧里常有，叫了名字才算
_QUIET_SELF = re.compile(r"^(?:那|请|就)?(?:你先?自己|把你?自己)(?:先|给我)?(?:静音|闭麦|关(?:掉|了|上)?(?:收音|麦克风|耳朵))(?:一下|一会儿?)?(?:了|吧|啦)*$|^(?:把)?(?:你的?)?收音(?:先)?关一下(?:吧)?$")
_QUIET_NAMED = re.compile(r"^(?:你)?(?:现在|可以|先|去)*(?:休息|歇着|歇|退下|静音|闭麦|睡觉|待命)(?:一下|一会儿?|会儿)?(?:去)?(?:了|吧|啦)*$")


def wants_quiet(text: str) -> bool:
    """“别听了”“把收音关掉”“电脑，你先休息吧”：他要它把耳朵关上。“关闭麦克风”不算，那多半说的是会议软件。"""
    s = _END.sub("", str(text or "").strip())
    if _QUIET.match(s) or _QUIET_SELF.match(s):
        return True
    rest = next((s[m.end():] for m in (_NAME.match(s), re.match(rf"^电脑{_PUNCT}+", s)) if m), None)
    if rest is None and (n := callname.starts(s, whole=True)):
        rest = s[n:]
    return rest is not None and _QUIET_NAMED.match(rest) is not None


# “跟你没关系，你别吵”：不是要它做事，也不是关收音，是让它先别出声。整句就是这个意思才算；“停”“闭嘴”“安静”照旧归 _STOP
_NOT_YOU = (r"(?:(?:这|那)(?:件)?(?:事儿?|话)?)?(?:又|真|都|可)?(?:(?:跟|和|与|关)你(?:又|可)?(?:没有?|无)(?:什么|啥|半点)?关(?:系)?的?|不关你的?事儿?|没你的?(?:什么|啥)?事儿?|"
            r"(?:我们?)?(?:又|真)?(?:没有?|不是|没在|不是在)(?:跟|和|对|同)你(?:说话?|讲话?|聊天?)?的?|(?:我们?)?(?:又)?(?:没|不是)(?:叫|喊|问)你的?)")
_HUSH = (r"你?(?:先|就|给我|能不能|可以|快)*(?:(?:别|不要|不许|甭)(?:再|在(?:这儿?|那儿?|旁边)?|给我)*(?:吵|闹|插嘴|插话|出声|吱声|吭声|说话|搭话|接话|搭腔)(?:我们?|人)?|"
         r"安静(?:一会儿?|一下|会儿|一?点儿?|一?些))|你(?:先|就|给我|快)*(?:安静|闭嘴)")
_AWAY = re.compile(rf"^(?:哎|呀|诶|欸|喂|嗯|啊|那|好了?|行了?|没事|仓颉|电脑(?=[，,。\s])|{_PUNCT})*(?:{_NOT_YOU}|{_HUSH})(?:(?:了|啦|啊|呀|吧|哈|哦|嘛|行吗|好吗|行不行|好不好|{_PUNCT})*(?:{_NOT_YOU}|{_HUSH})){{0,3}}(?:了|啦|啊|呀|吧|哈|哦|嘛|行吗|好吗|行不行|好不好)*$")
# 问的是要写什么、说什么，或者就在问“热闹还是安静”：这时“安静一点”是在答话
_CONTENT = re.compile(r"(?:说|写|发|回|输入|打|记|提醒|搜|标题)[^，,。？?]{0,4}(?:什么|啥)|内容|正文|安静|吵|闹")


def sent_away(text: str) -> bool:
    """“跟你没关系”“你别吵”“没跟你说话”：让它先别出声。是不是冲着它说的，要看 Gate.meant。"""
    s = _END.sub("", str(text or "").strip())
    return len(s) <= 30 and _AWAY.match(callname.plain(s)) is not None


USED_S = 120.0          # 这么久以内用过它，就算正用着
_ERRAND = re.compile(r"搜|查|提醒|闹钟|计时|定时|翻译|撤销|恢复|滚|翻[到页]|发(?:送|给|到|过去|我)|回复|抄送|转发|打开|点开|登[录上陆]|签到|注册|申请|保存|复制|粘贴|已读|写[一到个上]|另起|接着放|放(?:完|几|首|一[遍首])|"
                     r"听一遍|第.{1,3}[个行页列段句]|几[点号]|星期几|下一?[屏页个]|再往[上下左右]|找(?:一?下|找|几|出|到)|看(?:一?下|看)[^你我他她]{2,}|有没有|好友|(?:回|退|前进|往前|往后).{0,4}[页步秒]|改[成为]|[倍秒]")
_I_SAID = re.compile(r"^(?:我(?:刚才?|是|都|就)*(?:是)?(?:说|讲)(?:的?是|了)?|我说的?是)[，,：:\s]*(?=\S{2})")
_BLAMES = re.compile(r"^(?:不是|不对|错了|哎|诶|欸|喂|[，,\s])*(?:谁让你|谁叫你|我?(?:又|可|都)?没(?:让|叫)你|不是(?:让|叫|要)你|不是我.{1,8}你就|你(?:怎么|干嘛|干吗|为什么|为啥)(?:又|老|就|给我){1,2}(?:关|点|打开|搜|删|切|跳|换|放|停|翻|退|发|输|写|填).{0,3}$|我说的不是(?:这|那))")


def _judged_order(why: str) -> bool:
    return why not in ("talk", "asking", "name-me", "quiet")


_HUH = re.compile(r"没(?:听|找|看)准|没(?:弄|选)成|没看到结果|(?:指|说)的?是(?:什么|啥|哪)|(?:要|想让?)我(?:做|干)(?:什么|啥|嘛)|听不(?:太|大)?(?:清|懂|明白)|没(?:太)?听(?:清|懂|明白)|听不(?:清|懂)|没(?:太)?(?:明白|懂)|再说一[遍次]|^你(?:是|这)(?:想|要|说|指).{0,40}[？?吗呢]")


def only_confused(said: str) -> bool:
    """它这句只是在说“没听清，你是要……？”。本来就没把握是不是对它说的，这种话就不要说出来了。"""
    return _HUH.search(str(said or "").strip()) is not None


def _front() -> tuple:
    """(最前面窗口的标题, 软件)；查不了都是空串。"""
    try:
        from desktop import backends
        global _front_backend
        _front_backend = _front_backend or backends.create_backend()
        with backends.tidy():
            title, proc = _front_backend.foreground_info()[:2]
        return title or "", proc or ""
    except Exception:  # noqa: BLE001
        return "", ""


def front_process() -> str:
    """最前面是哪个软件；查不了返回空串。"""
    return _front()[1]


def front_title() -> str:
    """最前面那个窗口的标题；查不了返回空串。"""
    return _front()[0]


def is_chat(process: str) -> bool:
    from desktop import deepseek
    return bool(deepseek._CHAT.search(process or ""))


def chat_in_front() -> bool:
    """最前面是不是微信、QQ 这类聊天软件。只在听到“跟他说……”时才查；查不了就当不是。"""
    try:
        return is_chat(front_process())
    except Exception:  # noqa: BLE001
        return False


@dataclass(frozen=True)
class Verdict:
    ok: bool
    why: str
    text: str           # 去掉“仓颉，”（或他起的名字）之后真正要办的话
    sure: bool = True   # 很有把握。没把握的先不露面，真动手了再出来


# ---------------------------------------------------------------- 小分类器
# 规则认得准但认不全，说法一变就漏，所以由一个很小的模型拿主意（attention_data/train.py 训练，128 KB，一句一毫秒上下），规则怎么看只是它的线索。
# 门槛是在 selftest.txt（整类没练过的句子）上挑的，零分是一半一半。

PASS = 1.1              # 过了这个分才放行
USED = 1.0              # 两分钟里他明白吩咐过：松一点
TALK = 2.0              # 旁边正有人聊天，话里又没说到电脑上的东西：严一点
SURE, FIRM = 2.0, 2.8   # 有把握：规则也认得的；规则没认出来的
LOSES = 1.4             # 照做会丢东西（关、退、删、清、发），规则又没认出来：高一点才收
CLEAR, PLAIN = 2.3, 2.8 # 会丢东西的，不到这个分就先问一句（why 是 faint，见 careful.doubts）：规则也认得的；规则没认出来的
PIECE = 3.5             # 短短半句、一件事的描述，没有一个动作：分数再高一截才信
AGAIN = -0.5            # 差一点没放行的，十几秒内又说一遍：多半真是对它说的
_STATES = re.compile(r"^.{1,6}是.{1,6}的$|^(?:再|往里|慢慢|先)*(?:深)?(?:吸[气进]|呼[气出]|憋[住气])|^忘[掉了]")      # “标签是红色的”“再吸进去一点”“忘掉她”：在说一件事、教人练操，不是要它做
_TAP = re.compile(r"^点(?:击|一下)[^，,\s他她你]{2,6}$")      # “点击个性化”：引导里就是教他这么说的；教程里的一句长得多
_model: Optional[tuple] = None
_DOES = re.compile(r"[打开关翻放停调改换删选填抄写转发存搜查找点按播切传导缩分移拖拉加减设录截读念听看用算排并标画贴拷复建做弄搞办叫讲说问告帮给请把让去来回退进出连断锁静暂继取消撤恢安装卸整理清空提醒总结译访屏音亮暗响剪裁领润比求刷投挪往拆]|(?:星期|礼拜|周)几")
# 字里有那个动作、说的不是动手：“关键”“部分”“分钟”“关头”
_NO_ACT = re.compile(r"关(?=键|于|系|头|乎|心|怀|联)|[有相无机海公难]关|部分|百分|分(?=钟(?!之?后)|之|别|明|外)|打(?=野|算|工|扮)|开(?=心|始|创|辟)|公开|离开|展(?=现|示)|发(?=生|展|现|明|布会)|领(?=域|先|袖|导)|力量|组合|结合|配合|进(?=步|程|攻)|改变|回(?=忆|应|合)|传(?=说|统|奇|球)|标(?=准|志)|计算机|设计|设备|调查|数据|分数|提(?=升|高|醒市)|退(?=役|休)")
_TALK_EN = re.compile(r"\b(?:he|she|they|we|you guys|yesterday|was|were|did|think|guess|maybe|because|today we|in this video)\b|[?？]$", re.I)
# 一听就是在讲故事、教别的事
_STORY_EN = re.compile(r"[.!?]\s+\w+\s+\w+|,\s*(?:and|but|or|there|it|we|they|he|she|i|you|this is|let's|man|boys|guys)\b|\b(?:make sure|go ahead|go on|go together|go home|look at|take (?:a look|care|your|my)|find out|turns? (?:out|around)|there(?:'s| is)|their|his|her|your (?:mind|time|team|hands?|eyes)|never|somebody|someone|everybody|everyone)\b", re.I)
_HAN = re.compile(r"[\u4e00-\u9fff]")
# 整句英文：得是以动作开头的，才像在让电脑做事；旁边的声音常被听成零碎英文（“John.”“Ooh,”）
_DO_EN = re.compile(r"^(?:(?:please|now|then|and|just|can you|could you|would you|will you|help me(?: to)?|i want(?: you)? to|let'?s|ok(?:ay)?|hey)[\s,]+)*"
                    r"(?:open|close|quit|exit|launch|start|run|play|pause|resume|stop|skip|next|previous|search|google|find|look up|click|double|right|press|tap|select|scroll|swipe|page|zoom|turn|volume|mute|unmute|"
                    r"copy|paste|cut|undo|redo|save|delete|remove|rename|move|create|new|add|insert|type|write|send|reply|email|translate|summari[sz]e|read|show|hide|go|switch|back|forward|refresh|reload|"
                    r"minimi[sz]e|maximi[sz]e|full ?screen|lock|sleep|restart|shut|download|upload|print|set|remind|take|make|change|increase|decrease|lower|raise|louder|quieter|bookmark|screenshot|sort|fill|format|bold)\b", re.I)

# 这些词打头的英文句子多半是在讲故事：“Go together…”“Make sure…”。得说到电脑上的东西，或者就两三个词，才算口令
_WEAK_EN = re.compile(r"^(?:\W*(?:please|now|then|and|just|let'?s|okay|ok|hey)\W+)*(?:go|run|play|make|take|set|turn|find|look up|show|hide|read|write|stop|skip|next|previous|back|forward|move|change|add|cut|fill|lower|raise|lock|"
                      r"start|open|close|send|create|remove|right|press|switch|print|google|select|sleep|shut|create|double|bold|sort|format|copy|paste|drop|exit|increase|decrease|page|delete|type|translate|launch|insert|save|zoom|tap)\b", re.I)
_PC_EN = re.compile(r"\b(?:tabs?|pages?|windows?|browser|desktop|screen|screenshot|apps?|files?|folders?|documents?|downloads?|volume|brightness|sound|music|songs?|tracks?|video|movie|episode|playlist|bluetooth|wi-?fi|dark mode|settings?|"
                    r"alarm|timer|reminder|calendar|calculator|email|message|note|menu|button|bookmarks?|wallpaper|font|text|paragraph|row|column|table|line|link|cursor|mouse|keyboard|computer|laptop|terminal|website|"
                    r"full ?screen|chrome|safari|firefox|edge|youtube|google|github|photoshop|word|excel|spotify|slack|zoom|wechat|\w+\.(?:com|org|net|io|cn)|"
                    r"ahead|seconds?|minutes?|events?|forms?|louder|quieter|bigger|smaller|up|down|back|forward|again|playing|this|that|it)\b", re.I)


def _order_en(s: str) -> bool:
    """整句英文是不是在让电脑做事。"""
    if not _DO_EN.match(s) or _TALK_EN.search(s) or _STORY_EN.search(s):
        return False
    n, weak = len(s.split()), _WEAK_EN.match(s)
    return not weak or n <= 3 or n <= 12 and _PC_EN.search(s, weak.end()) is not None


_TELL_ME = re.compile(r"[你您]|讲|说说|聊|介绍|告诉|解释|推荐|建议|翻译|总结|概括|分析|念|读|查|搜|看看|帮|给我|教我|想知道|想问")


def wants_answer(text: str) -> bool:
    """是不是在问它、要它说点什么。没有的话，就只是一句评论或叙述。"""
    s = _END.sub("", str(text or "").strip())
    return re.search(r"[?？]", str(text or "")) is not None or (_ASKING.search(s) or _TELL_ME.search(s) if _HAN.search(s) else re.match(r"(?:what|why|how|who|where|when|which|can|could|do|does|is|are|tell|explain|hi|hello|hey)\b", s, re.I)) is not None


def _does(s: str) -> bool:
    return _DOES.search(_NO_ACT.sub("", s)) is not None


BITS = 17               # 特征散进多少个格子里：13 万格，每格一个字节
# 撑起句子的字：谁、做没做、什么口气，加上最常见的动作。别的字都抹掉，剩下的骨架最看得出是吩咐还是闲聊
_BONES = frozenset("你我他她它咱们把将给让叫跟被了过着的吗呢吧啊呗嘛就都也还又再先别不没要会能得可想说是有这那谁啥哪怎为因所但然后点开关删退发搜放调改换找看写填选存打来去到在上下一")


@lru_cache(maxsize=16)
def _ruled(s: str, name: str) -> "Verdict":
    """光看规则怎么说。门口和小分类器都要看，一句只算一遍；name 是它现在叫什么，改了名就不算数了。"""
    return Gate().plain(s)


@lru_cache(maxsize=16)
def features(s: str) -> tuple:
    """一句话的特征散到哪些格子：一到三个字的片段、整句和每小句的头尾、长短、句子的骨架、规则怎么看。"""
    t = "^" + re.sub(r"[\s，,。.、！!？?；;：:~…“”\"']+", " ", s.lower()).strip() + "$"
    f = {t[i:i + n] for n in (1, 2, 3) for i in range(len(t) - n + 1)}
    f |= {"H:" + t[1:1 + n] for n in (1, 2, 3, 4)} | {"T:" + t[-1 - n:-1] for n in (1, 2, 3)} | {f"L:{min(8, len(t) // 4)}"}
    parts = t[1:-1].split(" ")
    if len(parts) > 1:
        f |= {"B:" + p[:n] for p in parts for n in (1, 2, 3)} | {"E:" + p[-n:] for p in parts for n in (1, 2)} | {f"P:{min(5, len(parts))}"}
    core = _END.sub("", _FILL.sub("", s)).strip() or s
    v = _ruled(core, callname.current())
    hits = [k for k, pat in _CLUES.items() if pat.search(core)]
    f |= {"R:" + v.why, "OK" if v.ok else "NO"} | {"X:" + k for k in hits} | {"XX:" + a + b for a, b in itertools.combinations(hits, 2)}
    w = re.sub(r"[^\w]+", "", s.lower())
    bones = [c for c in w if c in _BONES]
    f |= {"S:" + a + b for i, a in enumerate(bones) for b in bones[i + 1:i + 4]} | {f"P:{min(i // 2, 6)}{c}" for i, c in enumerate(w) if c in _BONES}
    t = "^" + re.sub("_+", "_", "".join(c if c in _BONES else "_" for c in w)) + "$"
    f |= {"F:" + t[i:i + n] for n in (3, 4, 5) for i in range(len(t) - n + 1)}
    return tuple({zlib.crc32(x.encode()) & ((1 << BITS) - 1) for x in f})


def _load_gate() -> tuple:
    """(每格的分, 一分顶多少, 底分)；文件不在、坏了是空的，只按规则来。"""
    try:
        head, _, body = (Path(__file__).resolve().parent / "attention_data" / "gate.bin").read_bytes().partition(b"\n")
        head = json.loads(head)
        return (array("b", body), head["scale"], head["base"]) if len(body) == 1 << BITS == 1 << head["bits"] else ()
    except (OSError, ValueError, KeyError, TypeError):
        return ()


def score(s: str) -> Optional[float]:
    """有多像对电脑说的，零分是一半一半。模型文件不在就返回 None，只按规则来。"""
    global _model
    if _model is None:
        _model = _load_gate()
    if not _model:
        return None
    f, (w, scale, base) = features(s), _model
    return base + scale * sum(w[i] for i in f) / math.sqrt(len(f))


def _a_desk(s: str, lately: bool = False) -> bool:
    from desktop import desks
    return desks.parse(s, lately) is not None


def _to_a_desk(s: str, lately: bool = False) -> bool:
    """这句是真的换到别的桌面去，不是看看都开着什么。"""
    from desktop import desks
    return (desks.parse(s, lately) or ("overview",))[0] not in ("overview", "windows")


_flat = lambda t: re.sub(r"[\W_]+", "", str(t)).lower()      # noqa: E731
_same_title = lambda t: re.sub(r"[\W\d_]+", "", str(t)).lower()      # noqa: E731 —— 未读数、播放时间一直在变，不算换了窗口


class Seen:
    """眼前有哪些名字，只在内存里。窗口、标签页、按钮的名字（names）说半截也算；页面上写着的字（lines）要整行都对上：
    字幕、聊天记录里什么词都有，说半截也算的话，旁边随便一句话都成了名字。

    value 是大脑报来的：{"names": […], "lines": […], "title": 这些字是哪个窗口里的}；只给一串字的当成 lines，
    名字就用 words()（帮识别选字的那一份）。换了窗口，lines 就不算数了；不知道是哪个窗口的，过 KEEP_S 作废。"""
    KEEP_S = 90.0      # 跟 NAME_S 一样长：隔得更久，光念名字本来也不理了

    def __init__(self, value=(), words: Callable[[], object] = tuple, clock: Callable[[], float] = time.monotonic, front: Callable[[], str] = lambda: front_title()):
        apart = isinstance(value, dict)
        clean = lambda xs: tuple(x for x in (_flat(w[:40]) for w in (xs if isinstance(xs, (list, tuple)) else ())[:500] if isinstance(w, str)) if len(x) >= 2)
        self.names = clean(value.get("names")) if apart else None
        self.lines = frozenset(clean(value.get("lines") if apart else value))
        self.title = _same_title(value.get("title") or "") if apart else ""
        self.words, self.clock, self.front, self.at = words, clock, front, clock()

    def has(self, name: str) -> bool:
        n = _flat(name)
        if len(n) < 2:
            return False
        names = self.names if self.names is not None else tuple(map(_flat, self.words()))
        if any(n == w or len(n) >= 3 and n in w for w in names):
            return True
        if n not in self.lines:
            return False
        now = _same_title(self.front()) if self.title else ""      # 对上了才去看一眼最前面是谁
        return now == self.title if now else self.clock() - self.at < self.KEEP_S


def _a_name(s: str, seen=()) -> bool:
    """整句就是一个名字：装得上名号的软件、网站，或者眼前正写着的窗口、标签页、按钮。seen：一份 Seen，或者一串窗口、标签页、按钮的名字。"""
    from desktop import apps, sites, spot
    name = spot.bare_label(s)
    if name is None:
        return False
    if apps.norm_key(name) in apps.APP_ALIAS_TABLE or sites.find(name) is not None:
        return True
    return (seen if isinstance(seen, Seen) else Seen({"names": list(seen)})).has(name)


def _parsed(s: str) -> str:
    """现成的口令解析器认得整句的，就是口令。返回是哪一类；都不认得返回空串。"""
    import pc
    import power
    import reminders
    from desktop import everyday, window_words
    from desktop.instant import InstantRouter
    if (do := pc.parse(s)) is not None and do.name not in ("time", "date"):      # “几点了”“今天几号”多半是问人的
        return "pc"
    if power.parse(s):
        return "power"
    if window_words.parse(s) is not None:
        return "window"
    if _a_desk(s):
        return "desk"
    if re.search(r"提醒|^(?:帮我|给我|请)*(?:倒?计个?时|定时)", s) and reminders.parse(s) is not None or re.search(r"(?:点|后).{0,3}叫我", s) and reminders.parse(s) is not None:
        return "remind"
    if everyday.find(s.lower(), ("web", "files", "office", "word", "sheet", "ppt", "text")) is not None:
        return "key"
    for proc in ("Safari", ""):
        m = InstantRouter().route(s, "macos", proc, "")
        if m is not None and m.label not in ("web-search", "click-here", "type-text", "replace-text", "press", "clear-field", "scroll-repeat"):
            return m.label
    return ""


# 刚用过它，接着来的一句：外面裹着的客气话、“我想”先剥掉，剩下的整句就是一条办得了的事，就接。
# 这些话单独听见时多半是问旁边的人（“几点了”“三公里是多少米”），所以只在刚打过交道时才算数。
_WRAP = re.compile(r"^(?:(?:嗯+|呃+|诶|哎|那个|就是|现在|麻烦你?|请你?|劳驾|你(?=给|帮|让|叫|声音|说话声|小点声|小声)|我(?:想|要)(?=改|关机|重启|锁屏|关电脑)|我想(?:让|请)你|我想知道|帮我|给我)[，,\s]*)+(?=\S{2})")
def _anyone(s: str) -> bool:
    """问时间、日子、换算的：没在用它的时候，多半是在问旁边的人。"""
    import calc
    import pc
    return calc.knows(s) or getattr(pc.parse(s), "name", "") in ("time", "date")


_AGENT = r"(?:claude|code?x|gemini|opencode|openclaw|cursor|agent|克劳德)"
_HAND_OVER = re.compile(rf"^(?:让|叫|派|请)\s*(?:一个|几个|两个|它们)?\s*{_AGENT}\s*(?:们)?(?:去|来|帮|写|做|查|搜|整理|看|改|停)|(?:交给|派给)\s*{_AGENT}|{_AGENT}.{{0,4}}(?:有哪些|有几个|在干|干得|进度|弄好)", re.I)
_OF_PC = re.compile(r"^(?:这台)?(?:电脑|电池|剪贴板|回收站|内存|硬盘|磁盘|蓝牙|wi-?fi|网(?=是不是|断|还|好像|怎么|速|络)|窗口).{0,10}(?:吗|什么|多少|怎么.{1,6}|够|是不是.{1,4}|几个)$", re.I)
_REMIND_ME = re.compile(r"(?:提醒|叫|喊)(?:我|一下我)|叫醒我|(?<!怎么)(?:定|设)个?闹钟|(?:闹钟|提醒)(?:不要了|取消|有哪些|吗$)|有(?:没有|什么)(?:定)?(?:闹钟|提醒)")


_OF_IT = re.compile(r"^(?:你(?!.{0,4}(?:关掉|关了))|声音|说话|别|小点?声|大点?声|小声|大声)")


def _exact(s: str) -> str:
    """整句就是一条办得了的事。返回是哪一类，不是返回空串。"""
    import calc
    import habits
    import pc
    import reminders
    t = _WRAP.sub("", s)
    if (got := habits.wants(t)) is not None and got.plainly or habits.wants_wipe(t) or habits.wants_drop(t):      # “老样子”“忘掉我的习惯”
        return "usual"
    if re.match(r"^(?:他|她|你们|我们|老[师板]|领导|同事|朋友)", t):
        return ""
    if len(t) > 3 and calc.knows(t):
        return "ask"
    if pc.parse(t) is not None:
        return "pc"
    if _HAND_OVER.search(t):
        return "crew"
    if _REMIND_ME.search(t) and not re.search(r"(?:他|她|你|人家|朋友|老师|老板|领导|妈|爸|同事)(?:让|叫|喊|提醒)", t) and (reminders.parse(t) is not None or "闹钟" in t and len(t) <= 9 or re.fullmatch(r"有(?:什么|没有)提醒吗?", t)):
        return "remind"
    if _OF_PC.match(t):
        return "lookup"
    if _a_desk(t):
        return "desk"
    return _parsed(t) if len(t) <= 14 and not re.search(r"怎么|为什么|错误|就是|让它|一点[^儿]", t) else ""


def _alike(a: str, b: str) -> bool:
    from difflib import SequenceMatcher
    a, b = re.sub(r"\W", "", a), re.sub(r"\W", "", b)
    return min(len(a), len(b)) >= 3 and SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.7


# 旁边正有人聊天时，这几种凭样子收的才要再看一眼。叫了名字、在答它的话、喊停的，照旧
_LOOSE = {"wrong", "order", "do", "adjust", "in", "short", "likely", "faint", "again", "window", "key", "open", "lookup", "follow", "rest", "name", "close-tab", "undo"}
_THING = re.compile(rf"{_ABOUT}|{_APPS}|群里|闹钟|倒计时|下一步|账号|密码|会员|浏览记录|快进|快退|暂停|播放|截图|截屏|录屏|全屏|广告|软件|会议|课件|附件|链接|代码|幻灯片|播放器|回车|按钮|菜单|对话框|弹窗|滑块|网址|网站|朋友圈|历史记录|收件人|单元格|首页|分享|搜|替换|备忘录|缓存|草稿|[a-z]{{3,}}|最(?:底|顶)", re.I)
_DIAL = re.compile(r"^(?:往[前后](?:快进|快退|跳|倒)|往[上下](?:翻|滚|滑)|(?:换|切|跳过|静音|取消静音|声音|音量|字幕|弹幕|倍速))")
# 光有动作，没说是什么：对人对电脑都说得通
_VAGUE = re.compile(r"^(?:把|将)?(?:(?:它|这|那)(?:们|些|边)?|再|都|全|快|赶紧|直接|先|给我|帮我|你|一下|来|(?:收|关|删|退|撤|拿|放|发|打|点|停|开|藏|弄|搞|换|倒|挂|扔|踢|按|推|拉|切|翻|滚|继续|重)(?:起|掉|了|出|上|下|回|过|闭|除|送|走|到)?(?:去|始)?|不要|吧|啊|呀|一点|一?[张个次]|[，,\s])+$")      # 每个字只归一处，不然“那个那个……”越长越慢

# 哪几条规则碰上了，也告诉小分类器：“像在讲过去的事”只算一条线索，不是一票否决
_CLUES = {"VIEWERS": _VIEWERS, "PAST": _PAST, "TALKING": _TALKING, "ASKING": _ASKING, "WHO": _WHO, "YOU_PERSON": _YOU_PERSON, "THINGS": _THINGS, "HANDS": _HANDS, "SHORT": _SHORT, "BA": _BA, "ORDER": _ORDER,
          "THING_FIRST": _THING_FIRST, "IN": _IN, "THING": _THING, "ERRAND": _ERRAND, "TORN": _TORN, "HALFWAY": _HALFWAY, "VAGUE": _VAGUE, "CARRIES": _CARRIES, "FOLLOW": _FOLLOW, "CROWD": _CROWD}


def _of_pc(s: str, v: "Verdict") -> bool:
    """旁边有人在聊天时，这句还算不算对电脑说的：是一句完整明白的吩咐，说了要动的是什么。"""
    if _VAGUE.match(s):
        return False
    if v.sure or _THING.search(s) or _DIAL.match(s):
        return True
    return _ERRAND.search(s) is not None and not re.search(r"发|过去", s) or re.match(rf"^{_LEAD}(?:搜|查(?!岗|房|完)|播放|暂停|截[图屏]|快[进退])", s) is not None


NAME_S = 90.0       # 他明明白白吩咐过一句，这么久以内，光念一个眼前就有的名字也算叫它点
AWAY_S = 25.0       # 它刚办完事、刚说过话这么久以内，“你别吵”才当成冲着它说的
DESK_S = 20.0       # 刚切过桌面这么久以内，“左边那个”“再往左”说的是桌面（跟办事那边记的一样长）


def unsend(text: str, more: bool = False) -> bool:
    """正倒数着要发出去，这句是不是叫停：“先别发”“等一下”“我再看看”。more：叫停的同时还说了要怎么改。"""
    from desktop import draft
    return draft.more(text) if more else draft.stops(text)


class Gate:
    """一句话进来，判断要不要理。clock 可注入，方便离线测试。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic, in_chat: Callable[[], bool] = lambda: False, own: Callable[[str], object] = lambda s: None,
                 seen: Callable[[], object] = tuple, talking: Callable[[], bool] = lambda: False):
        self.talking = talking        # 它这会儿是不是正在出声
        self.seen = seen              # 眼前有哪些名字（窗口、标签页、按钮）
        self.own = own                # 说的是不是它自己（“你声音小一点”）
        self.clock, self.in_chat = clock, in_chat      # in_chat：最前面是不是聊天软件（“跟他说……”要看这个）
        self.acted_at = -1e9          # 最近一次放行
        self.replied_at = -1e9        # 它最近一次说完话
        self.sure = True              # 最近放行的那句有没有把握
        self.sure_at = -1e9           # 最近一次有把握的吩咐，或它办完那件事说完话
        self.surely = False           # 最近放行的那句，放行时就有把握（sure 会因为办成了事改成 True，这个不会）
        self.desk = False             # 最近放行的那句是在切桌面
        self.asked = False            # 它最后那句是不是在问
        self.open_ask = False         # 问的是“要说什么”这种，答什么都行
        self.ask = ""                 # 问话原文
        self.loose = True             # 只收真像在答那句的：闲聊时的反问、没把握的一句引出来的问
        self.chat = False             # 它最后那句是在聊天
        self.bare = False             # 最近放行的那句，是凭“正等着回答”收的，看不出真在答
        self.called_at = -1e9         # 最近一次点名叫它
        self.opened_at = -1e9         # 收音是什么时候打开的
        self.half = ""                # 上一句放行的话只说了一半
        self.tail = (-1e9, "")        # 上一句没放行、但明显没说完的（“帮我把”停一下“音量调小”）
        self.near = (-1e9, "")        # 上一句没放行的，看他是不是又说了一遍
        self.drafted = False          # 它刚说“写好了，没发”：接着的“发出去吧”“后面再补一句……”说的就是那条
        self.dropped = 0
        self.beside = []              # 最近听到的、不像在跟它说的话：(时刻, 那句)。只在内存里，用来看是不是有人在旁边聊天
        self.mine = False
        self.vouched = False          # 下一句听声音就认得出是该听的人（voices.py 说的），只管一句

    # -- 外面告诉它发生了什么
    def engaged(self, within: float = 60.0) -> bool:
        """正跟它打着交道：刚让它做过事，或它刚说过话。"""
        return self.clock() - max(self.acted_at, self.replied_at) < within

    def meant(self) -> bool:
        """“你别吵”是不是冲着它说的：它正在出声、刚说过话，或刚照他明白的吩咐办了事。电视剧里也常有这句，别的时候一概不理。"""
        now = self.clock()
        return self.talking() or now - self.replied_at < AWAY_S or self.surely and now - self.acted_at < AWAY_S

    def wants_words(self) -> bool:
        """正等着他说要写、要发的内容，或者上一句才说了一半：这时说的“你别吵”是内容，不是说它。"""
        now = self.clock()
        return self.asked and now - self.replied_at < ANSWER_S and _CONTENT.search(self.ask) is not None or bool(self.half) and now - self.acted_at < 6.0 \
            or bool(self.tail[1]) and now - self.tail[0] < 4.0

    def leave(self) -> None:
        """他让它别吵：当成没打过交道，不等回答、不收接话。叫名字、明白的口令照样马上管用。"""
        self.acted_at = self.replied_at = self.sure_at = self.called_at = -1e9
        self.asked = self.open_ask = self.surely = self.desk = self.bare = self.chat = False
        self.half, self.ask, self.tail, self.near = "", "", (-1e9, ""), (-1e9, "")

    def crowd(self, s: str = "") -> bool:
        """旁边刚有人在说话，而且那以后他没有明明白白吩咐过。s 是眼下这句：刚才没听进去、他又说了一遍的，不算旁人。"""
        now = self.clock()
        return any(now - t < CROWD_S and t > self.sure_at and not _alike(was, s) for t, was in self.beside)

    def _asked_name(self) -> bool:
        """它刚问了叫什么好，正等着。"""
        return self.ask.endswith(callname.ASK) and self.clock() - self.replied_at < ANSWER_S

    def _on_desks(self) -> bool:
        """上一句就是在切桌面，而且刚切完。"""
        return self.desk and self.clock() - self.acted_at < DESK_S

    def opened(self) -> None:
        """收音刚打开。"""
        self.opened_at = self.clock()

    def took(self, text: str, sure: bool = True) -> None:
        self.desk = _to_a_desk(text, self._on_desks())      # 要先看上一句是不是在切桌面，再记这一句的时刻
        self.sure = self.surely = sure
        self.acted_at, self.asked, self.open_ask, self.tail = self.clock(), False, False, (-1e9, "")
        if sure:
            self.sure_at = self.acted_at
        self.half = text if _GLUED.search(_END.sub("", text)) else ""

    def replied(self, said: str, chat: bool = False) -> None:
        """chat：这句是在聊天，不是在办事。"""
        self.replied_at = self.clock()
        if self.surely and self.replied_at - self.acted_at < 300:
            self.sure_at = self.replied_at
        s = str(said or "").strip()
        if not only_confused(s):      # 接上话了：放进来的那句不算旁人的
            self.beside = [x for x in self.beside if x[0] < self.acted_at - 0.5]
        asks = re.search(r"[？?]$", s) is not None
        self.sure = self.sure or not (chat or asks or only_confused(s))      # 真办成了事，说明就是对它说的；陪着聊一句、反问一句不算
        self.drafted = not chat and ("没发" in s and "清掉" not in s and "没有那段字" not in s or s.startswith("写好了，在"))
        # 没把握的一句引出来的反问：没听清的不算数，别的也只收真像在答那句的。不然旁边随便一句话都成了“回答”，越接越远
        self.chat, self.ask = chat, s
        self.asked = (self.sure or not chat and not only_confused(s)) and bool(re.search(r"[？?]$|(?:吗|呢|哪个|哪一个|谁)[。.]?$" if chat else r"[？?][^？?]{0,16}$|(?:吗|呢|哪个|哪一个|谁)[。.]?$", s)) \
            and self.clock() - self.acted_at < 300
        self.open_ask = self.asked and re.search(r"什么|哪|谁|怎么", s) is not None
        self.loose = chat or not self.sure and not _WHAT_TO.search(s)

    def _answers(self, s: str) -> bool:
        """真像在答它刚问的那句：点头摇头、挑一个、话里有问话里的词。"""
        if len(s) > 24 or _VIEWERS.search(s):
            return False
        last = re.split(r"[。！!？?]", self.ask.rstrip("？?。. "))[-1]
        if _SURE_ASK.match(last):      # “要关掉微信吗？”：“对”“关吧”“对，关吧”
            import careful
            if careful.yes(s) or careful.no(s):
                return True
        if last.endswith("吗") and len(s) == 1 and s in "发删关退点搜" and s in last:      # “现在发给王伟吗？”“嗯，发”
            return True
        if "还是" in last and len(s) >= 2 and s in last:      # “爱看小说还是历史？”“小说”
            return True
        if last.endswith("吗") and len(s) <= 6 and re.match(r"有点|不太?|挺|还|很", s) and s[-1] in last:      # “跑完腿酸吗？”“有点酸”
            return True
        if _SHRUG.match(s) or _NOD.match(s) and (re.search(r"要不要|是不是|好不好|行不行|吗$", last) or not _WH.search(last)):
            return True
        return bool(_PICKS.match(s) and re.search(r"哪|还是|谁", last)) or _on_topic(s, self.ask if "还是" in self.ask or "「" in self.ask else last)

    @staticmethod
    def _costs(s: str) -> bool:
        """照做会让他丢东西的。"""
        import careful
        return bool(careful.ask(s))

    def in_use(self) -> bool:
        """这两分钟里，他明明白白叫它办过事：接着一句“关掉它”就是在说眼前的。"""
        return self.clock() - self.sure_at < USED_S

    def _to_others(self, s: str) -> bool:
        """刚问完“要关掉微信吗？”，旁边又聊起来了：光一声“对”“好的”多半是在答别人。得说出是关还是删才算。"""
        if not _SURE_ASK.match(re.split(r"[。！!？?]", self.ask.rstrip("？?。. "))[-1]) or not any(at > self.replied_at for at, _ in self.beside):
            return False
        import careful
        return careful.yes(s) and not careful.acts(s)

    def _fits(self, s: str) -> bool:
        """它办事时问了一句，这句话的样子对不对得上那个问题。只凭“正等着回答”就什么都收，旁边视频里十句能进来六七句。"""
        q = (_ASKED.search(self.ask) or re.search(".*", self.ask)).group().rstrip("？?。.，, ")
        q = re.split(r"[。！!？?]", q)[-1]
        if re.search(r"(?:写|说|发|回|输入|记|提醒|搜|查)[^，,？?]{0,4}(?:什么|啥)|内容|正文|具体点|哪几件", q):      # 要写进去、说出去的话，什么样都有
            return True
        part = [re.sub(r"(?:吧|啊|呀|哦|呗)+$", "", c) for c in re.split(r"[，,。\s]+(?![a-z])", re.sub(r"^(?:那个|这个|就)[，,\s]+", "", s), flags=re.I)]
        t = next((c for c in part if len(c) > 1), s)      # 头一小句最说明问题，后半句多半是解释
        if len(s) > 26 or _CROWD.search(s):
            return False
        if _BRIEF.match(t) and len(t) <= 8 or _BE.match(t) and len(t) <= 12 and not _CHATTY.search(t[3:]):
            return True
        if _on_topic(s, q) and len(t) <= 14:
            return True
        if re.search(r"什么时候|几点|哪[一]?天|多久|几分钟|时间", q):
            return _WHEN.search(t) is not None and len(t) <= 9 and not re.search(r"了$", t)
        if re.search(r"几|多少", q) and _NUMBER.search(t) and len(t) <= 9:
            return True
        if re.search(r"哪里|哪儿|哪个盘|哪个文件夹|什么地方|位置|里面有什么", q) and _PLACE.search(t) and len(t) <= 9 and not _CHATTY.search(t):
            return True
        if re.search(r"吗$|对吧$|要不要|是不是|行不行|好不好", q):      # 是或不是的问题：点头摇头之外的，前面几条都对不上就算了
            return False
        return len(t) <= 10 and not _CHATTY.search(t) and (len(t) <= 6 or re.search(r"(?:的|[那这]个|版|群)$|[a-z\d]", t, re.I) is not None)      # 名字、软件、格式：短短一个词，没有聊天的口气

    # -- 判断
    def judge(self, text: str, peek: bool = False, mine: bool = False) -> Verdict:
        """peek：话还没说完，先看一眼，不留记录。mine：听声音就知道是登记过、该听他的人（voices.py），正等他回答时答什么都收。"""
        text = str(text or "").strip()
        self.mine = mine or self.vouched
        self.vouched = self.vouched and peek
        v, now = self._judge(text), self.clock()
        if not v.ok and self.tail[1] and now - self.tail[0] < 4.0:      # 跟上半句接起来再看
            v2 = self._judge(self.tail[1] + text)
            v = v2 if v2.ok else v
        s = _END.sub("", _FILL.sub("", text)).strip()
        if v.ok and v.why in _LOOSE and self.crowd(s) and not _of_pc(s, v) and (_VAGUE.match(s) or (score(text) or 0.0) < TALK):      # 旁边正聊着：“收起来”“关了吧”多半是说给人听的
            v = Verdict(False, "beside", text)
        if not peek:
            self.tail = (now, _END.sub("", text)) if not v.ok and len(text) < 20 and _GLUED.search(_END.sub("", text)) else (-1e9, "")
            self.dropped += not v.ok
            self.bare = v.why == "answer" and not self._answers(_END.sub("", _FILL.sub("", text)).strip())
            self.near = (-1e9, "") if v.ok else (now, _END.sub("", _FILL.sub("", text)).strip())
            if v.why == "called":
                self.called_at = now
            if not (v.ok and v.sure) and len(re.findall(r"[\u4e00-\u9fff]|[a-z]{2,}", s, re.I)) >= 2:
                self.beside = [*self.beside[-5:], (now, s)]
        return v

    def _judge(self, raw: str) -> Verdict:
        now = self.clock()
        m = _PC_CALL.match(raw)
        if at := called(raw) or (m.end() if m else 0):
            return Verdict(True, "called", raw[at:].strip() or "在吗")
        if callname.parse(raw, self.engaged(), self._asked_name()):      # “以后你就叫小鱼”“你叫什么”
            return Verdict(True, "name-me", raw)
        if now - self.opened_at < HELLO_S and _HELLO.match(_END.sub("", raw)):
            return Verdict(True, "hello", raw)
        s = re.sub(r"那个什么(?=[^么\W]{2})", "那个", _ER.sub("", _END.sub("", _FILL.sub("", raw)))).strip()
        if not s:
            return Verdict(False, "empty", raw)
        busy = self.replied_at < self.acted_at and now - self.acted_at < BUSY_S
        if not busy and now - self.opened_at < HELLO_S and _MISHEARD_HI.match(s):
            return Verdict(True, "hello", raw)
        if (busy or now - self.replied_at < FOLLOW_S and self.replied_at > 0) and _STOP.match(s):
            return Verdict(True, "stop", raw)
        if (busy or self.sure and now - self.replied_at < FOLLOW_S) and _STOP_THEN.match(s) and len(s) <= 18 and not _VIEWERS.search(s):      # “停，先别弄了”“不对不对，是另外一个文件夹”
            return Verdict(True, "stop", raw)
        if sent_away(s) and not self.wants_words():
            return Verdict(self.meant(), "away", raw, sure=False)
        # 问了一句，听到的却是一整串不像吩咐的英文：多半是旁边的声音
        noise = not _HAN.search(s) and len(s.split()) > 3 and not _DO_EN.match(s)
        if noise and self.asked:
            return Verdict(False, "piece", raw)
        waits, torn = self.asked and now - self.replied_at < ANSWER_S, _TORN.match(s) is not None or _HALFWAY.search(s) is not None or _NO_VERB.match(s) is not None and _BA.match(s) is None
        if waits and self._to_others(s):
            return Verdict(False, "beside", raw)
        if waits and self._answers(s):
            return Verdict(True, "answer", raw)
        fits = self.mine or waits and not self.loose and self._fits(s)
        if waits and not self.loose and self.open_ask and fits and not (_CROWD if _WHAT_TO.search(self.ask) else _VIEWERS).search(s) and (len(s) <= 60 if _WHAT_TO.search(self.ask) else len(s) <= 24 and not torn):
            return Verdict(True, "answer", raw, sure=not self.bare)
        if now - self.called_at < 120 and self.engaged(20.0) and len(s) <= 30 and _ASKING.search(s) and not _VIEWERS.search(s) and not re.match(r"^(?:他|她|你们)", s):
            return Verdict(True, "talk", raw)          # 点名聊起来了，接着问不用再叫
        if re.match(r"^(?:你?(?:跟|给|对|向|告诉|回复?|发给))(?:他|她)", s) and not re.search(r"[吗呢吧]$", s) and (self.engaged(30.0) or self.in_chat()):
            return Verdict(True, "message", raw)
        if self.half and now - self.acted_at < 6.0 and (self.surely or not self._costs(s)):      # 上半句本来就没把握，跟着的一句“删了”不能白放
            return Verdict(True, "rest", raw)
        if waits and not self.loose and fits and not torn and len(s) <= (24 if self.mine else 16) and _ANSWER.match(s) and not _VIEWERS.search(s) and not re.search(r"[吗呢吧]$", s):
            return Verdict(True, "answer", raw, sure=not self.bare)
        if (self.sure or self.asked and not self.chat) and now - max(self.acted_at, self.replied_at) < FOLLOW_S and len(s) <= 18 and _FOLLOW.match(s) and not _VIEWERS.search(s):
            return Verdict(True, "follow", raw)
        if waits and self.near[1] and now - self.near[0] < 12.0 and _alike(self.near[1], s) and len(s) <= 24:      # 刚才没收，他又说了一遍：那就是在答
            return Verdict(True, "answer", raw)
        if re.match(r"^(?:帮我|给我|请)*(?:倒?计个?时|定时)", s) and _parsed(s) == "remind":      # “计时八分钟”：话短，分数低，可只会是对它说的
            return Verdict(True, "remind", raw)
        if (m := _I_SAID.match(s)) and (v := self.plain(s[m.end():])).ok and not re.search(r"[他她]|结果|人家|没人", s) and _judged_order(v.why):      # “我说把这页关掉”：刚才没听见，他又说了一遍
            return Verdict(True, "again", s[m.end():])
        if now - self.sure_at < USED_S and len(s) <= 24 and _BLAMES.match(s) and not re.search(r"[他她]", s):      # 刚办过事，在说它做得不对
            return Verdict(True, "wrong", raw)
        if (v := replace(_ruled(s, callname.current()), text=raw)).why == "quiet":
            return v
        if self.drafted and now - self.replied_at < NAME_S and not noise and not _VIEWERS.search(s):
            from desktop import draft
            if (go := draft.follow(raw, "那段字")) is not None and (go.do in ("go", "set", "clear") and not go.weak or draft.held(raw)):
                return Verdict(True, "draft", raw)
        import habits
        if habits.wants_wipe(s) or habits.wants_drop(s):      # “忘掉我的习惯”：只会是对它说的。没叫它就先问一声再清
            return Verdict(True, "usual", raw, sure=False)
        got = Verdict(False, "piece", raw) if torn else replace(self.weigh(s, re.sub(r"那个什么(?=[^么\W]{2})", "那个", _ER.sub("", raw)), v), text=raw)
        if not got.ok and waits and self.chat and self.surely and now - self.replied_at < CHAT_S and not noise and not torn and not _VIEWERS.search(s) and not _NOD.match(s) \
                and (re.match(r"^我(?!们)[^你他她它们]{2,15}$", s) or 2 <= len(s) <= 5 and _HAN.search(s) and _WH.search(self.ask) and not re.search(r"[你他她了啊呀]", s)):
            return Verdict(True, "answer", raw, sure=False)      # 他叫着名字聊的，紧接着的“红烧肉”“我在改一个问题”；只松这一句，不接着松
        if not got.ok and got.why != "told" and self.engaged(NEXT_S) and not noise and not _VIEWERS.search(s):
            if len(s) <= 12 and _OF_IT.match(s) and self.own(s) is not None:
                return Verdict(True, "own", raw)
            if not re.match(r"^我.{0,3}[说讲]", s) and (kind := _exact(s)):      # “我说他昨天把窗口关了”是在讲一件事
                return Verdict(True, kind, raw, sure=False)
            if self._on_desks() and _a_desk(s, True):      # 刚切过桌面，“再往左”“切回来”
                return Verdict(True, "desk", raw, sure=False)
        if not got.ok and now - self.sure_at < NAME_S and not noise and len(s) <= 24 and _a_name(s, self.seen()):
            return Verdict(True, "name", raw, sure=False)
        return got

    def weigh(self, s: str, raw: str, v: Verdict) -> Verdict:
        """小分类器拿主意，规则怎么看已经算在分里了。"""
        n = score(raw)
        if n is None:
            return v
        if not _HAN.search(s) and len(s.split()) >= 2:
            return Verdict(True, "order", raw, sure=n >= PASS) if _order_en(s) and n >= AGAIN else Verdict(False, "piece", raw)
        if not _HAN.search(s) and not v.ok and not _DO_EN.match(s):
            return replace(v, why="piece")
        need, why = USED if self.in_use() else PASS, v.why if v.ok else "likely"
        if v.ok and _TAP.match(s):
            need = 0.0
        if _STATES.match(s) or not v.ok and len(s) <= 6 and _HAN.search(s) and not _does(s):      # “雅思作文”“会议室当中”：短短一个名字、半句话，没说要干什么
            need = PIECE
        if not v.ok and not self.in_use() and (_FOLLOW.match(s) or v.why == "asking" and _anyone(s)):      # “不是这个”“换一个”是接着上一件事说的，没用过它就是在跟人说；“下周三是几号”也一样
            need = math.inf
        if self._costs(s):
            need, why = need if v.ok else LOSES, "faint" if n < (CLEAR if v.ok else PLAIN) else why
        if n >= need:
            return Verdict(True, why, raw, sure=why != "faint" and n >= (SURE if v.ok else FIRM))
        if n >= AGAIN and self.near[1] and self.clock() - self.near[0] < 15.0 and _alike(self.near[1], s):
            return Verdict(True, "again", raw)
        return replace(v, ok=False, why=v.why if not v.ok else "told" if n < AGAIN else "unlikely")      # told：样子像口令，其实在讲别的：“打开了两国合作的新局面”

    def plain(self, s: str, raw: str = "") -> Verdict:
        """不看上下文，光看这一句。"""
        raw = raw or s
        if wants_quiet(s):
            return Verdict(True, "quiet", raw)
        # “打开勿扰模式，我要开会了”“页面放大一点看不清”：要做的事在前半句，后半句是为什么，不拿来判断
        head = re.split(r"[，,。；;！!]|(?<=[^\s]{4})\s+", s)[0].strip()
        if head != s and len(head) >= 3 and not _VIEWERS.search(s) and not re.search(r"^(?:你|那|这(?![几些个张份条].{0,8}(?:删|关|打印|保存|复制))|他|她|我)", head):
            v = self.one(head, raw)
            if v.ok and (v.why != "short" or len(head) >= 4):
                return v
        return self.one(s, raw)

    def one(self, s: str, raw: str) -> Verdict:
        no = lambda why: Verdict(False, why, raw)      # noqa: E731
        m = _CARRIES.match(s)
        if m and not re.match(r"^(?:你|让|叫)", s) and not re.fullmatch(r"他|她|你|我|他们|她们|你们|大家|人家|别人", m.group("w") or ""):
            return Verdict(True, "message", raw)
        if _DONE_WITH.match(s):      # “这个网页不看了，关掉它”
            return Verdict(True, "order", raw)
        if s in ("点赞", "三连", "一键三连"):
            return Verdict(True, "short", raw)
        if re.search(r"叫我|提醒我", s) and _parsed(s) == "remind":
            return Verdict(True, "remind", raw)
        if _VIEWERS.search(s):
            return no("viewers")
        if _PAST.search(re.sub(r"(?:昨天|前天|昨晚|上次|上回|上周|上个月|去年|刚刚?才?|之前|以前|当时).{0,6}的(?!时候)", "", s) if _ORDER.match(s) or _BA.match(s) else s):
            return no("past")
        soft = re.sub(r"(?:吧|哦|啊|呗|嘛)$", "", s)       # “把它关了吧”的“吧”只是语气
        if _TALKING.search(s) and not (soft != s and not _TALKING.search(soft) and (_SHORT.match(re.sub(r"^先", "", soft)) or _BA.match(soft) or _ORDER.match(soft))):
            return no("talking")
        if _WHO.search(s) or _YOU_PERSON.search(s):
            return no("person")
        if _THINGS.search(s) and not re.search(r"搜|查|播|下载|图片|视频|表格|文档|文件|网页|淘宝|京东|外卖平台", s):
            return no("things")
        if _HANDS.match(s):
            return no("hands")
        if re.match(r"^(?:算了.{0,3}不|说点|点击(?:此处|这里|下方|下面|链接)|下一个(?:同学|人|问题|话题|环节|节目|是)|你把那|.{0,12}(?:黑板|同学|领取|老铁|下单|直播间))", s):
            return no("others")
        kind = _parsed(s)
        if kind:
            return Verdict(True, kind, raw)
        if _SHORT.match(s):
            return Verdict(True, "short", raw)
        asks = _ASKING.search(s)
        if asks and not re.match(rf"^(?:在|用|去)?{_APPS}(?:上|里)?(?:看|搜|查|找)|^{_LEAD}(?:帮我|给我|搜|查|用.{{1,6}}(?:搜|查)|看看?(?:屏幕|这|是?哪个(?:软件|程序|文件|窗口|标签)|电脑|内存|硬盘|磁盘|电量)|(?:这台|我的?)?电脑(?:的)?(?:ip|内存|硬盘|电量|系统|型号|配置))", s, re.I):
            return no("asking")
        if re.search(r"了(?:没有?|吗|呢|啊|呀|吧|哦)?$", s) and not re.search(r"(?:关|删|退|停|撤|去掉|别.{0,3}|不.{0,2})(?:掉)?了$|^(?:帮我|给我|请)*把[^我他她你]*[^好完吗]了吧?$", s):
            return no("past")
        if len(s) > MAX_PLAIN and not re.match(r"^(?:请|麻烦|帮我|把)", s):
            return no("long")
        if asks:
            return Verdict(True, "lookup", raw)
        for pat, why in ((_BA, "do"), (_ORDER, "order"), (_THING_FIRST, "adjust"), (_IN, "in")):
            if pat.match(s):
                return Verdict(True, why, raw)
        return no("plain")
