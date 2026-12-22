"""常见的软件 / 网站：叫什么、网页在哪、站内怎么搜。

“打开 B 站”像人一样办：先看电脑上装没装它的软件，装了就开软件，没装才开网页；说了“网页版 / 官网 / 在浏览器里”就直接开网页。
“在 B 站搜 XX”直接开站内搜索结果页，不去页面上找搜索框。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Optional, Tuple
from urllib.parse import quote, urlsplit

WEB_SEARCH = "https://www.bing.com/search?q={}"


@dataclass(frozen=True)
class Site:
    names: Tuple[str, ...]      # 都按 key() 规范化后比对；第一个是说给用户听的名字
    home: str
    search: str = ""

    @property
    def host(self) -> str:
        return re.sub(r"^www\.", "", urlsplit(self.home).hostname or "")


_RAW = """
B站|哔哩哔哩|bilibili|哔哩|毕站|壁站|小破站 https://www.bilibili.com https://search.bilibili.com/all?keyword={}
抖音|douyin https://www.douyin.com https://www.douyin.com/search/{}
快手|kuaishou https://www.kuaishou.com https://www.kuaishou.com/search/video?searchKey={}
小红书|xiaohongshu|红书 https://www.xiaohongshu.com https://www.xiaohongshu.com/search_result?keyword={}
微博|weibo|新浪微博 https://weibo.com https://s.weibo.com/weibo?q={}
知乎|zhihu https://www.zhihu.com https://www.zhihu.com/search?type=content&q={}
豆瓣|douban https://www.douban.com https://www.douban.com/search?q={}
贴吧|百度贴吧 https://tieba.baidu.com https://tieba.baidu.com/f/search/res?qw={}
优酷|youku https://www.youku.com https://so.youku.com/search_video/q_{}
爱奇艺|iqiyi https://www.iqiyi.com https://so.iqiyi.com/so/q_{}
腾讯视频 https://v.qq.com https://v.qq.com/x/search/?q={}
芒果tv|芒果 https://www.mgtv.com https://so.mgtv.com/so?k={}
西瓜视频 https://www.ixigua.com https://www.ixigua.com/search/{}
斗鱼|斗鱼直播 https://www.douyu.com https://www.douyu.com/search/?kw={}
虎牙|虎牙直播 https://www.huya.com https://www.huya.com/search?hsk={}
网易云音乐|网易云|cloudmusic https://music.163.com https://music.163.com/#/search/m/?s={}
QQ音乐|qqmusic https://y.qq.com https://y.qq.com/n/ryqq/search?w={}
酷狗|酷狗音乐 https://www.kugou.com
酷我|酷我音乐 https://www.kuwo.cn https://www.kuwo.cn/search/list?key={}
喜马拉雅 https://www.ximalaya.com https://www.ximalaya.com/so/{}
spotify|声田 https://open.spotify.com https://open.spotify.com/search/{}
淘宝|taobao https://www.taobao.com https://s.taobao.com/search?q={}
天猫|tmall https://www.tmall.com https://list.tmall.com/search_product.htm?q={}
京东|jd|京东商城 https://www.jd.com https://search.jd.com/Search?keyword={}
拼多多|pinduoduo https://www.pinduoduo.com
闲鱼|咸鱼 https://www.goofish.com https://www.goofish.com/search?q={}
亚马逊|amazon https://www.amazon.com https://www.amazon.com/s?k={}
美团|meituan https://www.meituan.com
大众点评 https://www.dianping.com
携程|ctrip https://www.ctrip.com
12306|铁路12306 https://www.12306.cn
百度|baidu https://www.baidu.com https://www.baidu.com/s?wd={}
必应|bing https://www.bing.com https://www.bing.com/search?q={}
google|谷歌搜索 https://www.google.com https://www.google.com/search?q={}
搜狗 https://www.sogou.com https://www.sogou.com/web?query={}
youtube|油管|优兔 https://www.youtube.com https://www.youtube.com/results?search_query={}
x|twitter|推特|xcom|xco https://x.com https://x.com/search?q={}
instagram|ins|照片墙 https://www.instagram.com
facebook|脸书 https://www.facebook.com https://www.facebook.com/search/top?q={}
tiktok https://www.tiktok.com https://www.tiktok.com/search?q={}
reddit|红迪 https://www.reddit.com https://www.reddit.com/search/?q={}
netflix|奈飞|网飞 https://www.netflix.com https://www.netflix.com/search?q={}
twitch https://www.twitch.tv https://www.twitch.tv/search?term={}
linkedin|领英 https://www.linkedin.com
pinterest https://www.pinterest.com https://www.pinterest.com/search/pins/?q={}
维基百科|wikipedia|维基 https://zh.wikipedia.org https://zh.wikipedia.org/w/index.php?search={}
百度百科 https://baike.baidu.com https://baike.baidu.com/search/word?word={}
github https://github.com https://github.com/search?q={}
gitee|码云 https://gitee.com https://search.gitee.com/?q={}
stackoverflow https://stackoverflow.com https://stackoverflow.com/search?q={}
csdn https://www.csdn.net https://so.csdn.net/so/search?q={}
掘金|稀土掘金 https://juejin.cn https://juejin.cn/search?query={}
力扣|leetcode https://leetcode.cn https://leetcode.cn/search/?q={}
魔搭|魔搭社区|modelscope https://www.modelscope.cn
huggingface|抱抱脸 https://huggingface.co https://huggingface.co/search/full-text?q={}
chatgpt https://chatgpt.com
gemini https://gemini.google.com
claude https://claude.ai
deepseek|深度求索 https://chat.deepseek.com
豆包|doubao https://www.doubao.com
kimi https://www.kimi.com
通义千问|千问|qwen https://chat.qwen.ai
腾讯元宝|元宝 https://yuanbao.tencent.com
智谱清言|智谱 https://chatglm.cn
gmail|谷歌邮箱 https://mail.google.com https://mail.google.com/mail/u/0/#search/{}
QQ邮箱 https://mail.qq.com
163邮箱|网易邮箱 https://mail.163.com
outlook|微软邮箱 https://outlook.live.com
谷歌云盘|谷歌云端硬盘|googledrive https://drive.google.com https://drive.google.com/drive/search?q={}
谷歌文档|googledocs https://docs.google.com
谷歌翻译|googletranslate https://translate.google.com https://translate.google.com/?text={}
百度翻译 https://fanyi.baidu.com
有道翻译|有道|网易有道 https://fanyi.youdao.com
deepl https://www.deepl.com/translator
谷歌地图|googlemaps https://www.google.com/maps https://www.google.com/maps/search/{}
高德地图|高德 https://www.amap.com https://www.amap.com/search?query={}
百度地图 https://map.baidu.com
百度网盘|百度云 https://pan.baidu.com
阿里云盘 https://www.alipan.com
夸克网盘|夸克 https://pan.quark.cn
腾讯文档 https://docs.qq.com
金山文档 https://www.kdocs.cn
石墨文档|石墨 https://shimo.im
语雀 https://www.yuque.com
notion https://www.notion.so
figma https://www.figma.com
canva|可画 https://www.canva.cn
飞书|feishu|lark https://www.feishu.cn
钉钉|dingtalk https://www.dingtalk.com
微信|wechat|weixin https://web.wechat.com
telegram|电报 https://web.telegram.org
discord https://discord.com/app
slack https://app.slack.com
whatsapp https://web.whatsapp.com
zoom https://app.zoom.us/wc
微信读书 https://weread.qq.com
起点|起点中文网 https://www.qidian.com https://www.qidian.com/so/{}.html
steam https://store.steampowered.com https://store.steampowered.com/search/?term={}
今日头条|头条 https://www.toutiao.com https://so.toutiao.com/search?keyword={}
虎扑 https://www.hupu.com
什么值得买 https://www.smzdm.com https://search.smzdm.com/?s={}
学习通|超星学习通|超星 https://i.chaoxing.com
中国大学mooc|慕课|中国大学慕课 https://www.icourse163.org https://www.icourse163.org/search.htm?search={}
知网|中国知网 https://www.cnki.net
Word|微软word https://word.cloud.microsoft
Excel|微软excel https://excel.cloud.microsoft
PPT|powerpoint|幻灯片软件 https://powerpoint.cloud.microsoft
WPS|wps office|wpsoffice https://www.kdocs.cn
QQ|腾讯qq https://im.qq.com
企业微信 https://work.weixin.qq.com
腾讯会议 https://meeting.tencent.com
印象笔记|evernote https://app.yinxiang.com
有道云笔记 https://note.youdao.com
有道词典|网易有道词典 https://dict.youdao.com https://dict.youdao.com/result?word={}&lang=en
滴答清单|ticktick https://dida365.com
迅雷 https://pan.xunlei.com
向日葵|向日葵远程 https://sunlogin.oray.com
剪映 https://www.jianying.com
即梦|即梦ai https://jimeng.jianying.com
美图秀秀|美图 https://www.meitu.com
稿定设计|稿定 https://www.gaoding.com
墨刀 https://modao.cc
processon https://www.processon.com
问卷星 https://www.wjx.cn
百度文库 https://wenku.baidu.com https://wenku.baidu.com/search?word={}
央视网|cctv|央视 https://tv.cctv.com
acfun|a站 https://www.acfun.cn https://www.acfun.cn/search?keyword={}
番茄小说 https://fanqienovel.com https://fanqienovel.com/search/{}
4399|4399小游戏 https://www.4399.com
1688|阿里巴巴 https://www.1688.com
唯品会 https://www.vip.com https://category.vip.com/suggest.php?keyword={}
苏宁|苏宁易购 https://www.suning.com https://search.suning.com/{}/
得物 https://www.dewu.com
饿了么 https://www.ele.me
飞猪 https://www.fliggy.com
去哪儿|去哪儿网|去哪 https://www.qunar.com
boss直聘 https://www.zhipin.com https://www.zhipin.com/web/geek/job?query={}
智联招聘|智联 https://www.zhaopin.com
懂车帝 https://www.dongchedi.com https://www.dongchedi.com/search?keyword={}
谷歌学术|googlescholar https://scholar.google.com https://scholar.google.com/scholar?q={}
"""


def key(text: str) -> str:
    return re.sub(r"[\s_\-·.。\"'“”「」()（）]+", "", str(text or "").lower())


SITES = tuple(Site(tuple(p[0].split("|")), *p[1:]) for p in (ln.rsplit(" ", ln.count(" https://")) for ln in _RAW.strip().splitlines()))
_BY_NAME: Dict[str, Site] = {key(n): s for s in SITES for n in s.names}
NAMES = tuple(sorted(_BY_NAME, key=len, reverse=True))

# “B 站网页版”“B 站的官网”“网页版 B 站”“网页上的抖音”
_WEB_TAIL = re.compile(r"\s*(?:的|那个|这个)?\s*(?:网页版?|网页端|网站|官网|官方网站|主页|web\s*版?)$", re.I)
_WEB_HEAD = re.compile(r"^(?:网页版(?:的)?|(?:在|用)?(?:浏览器|网页)(?:上|里|中|里面)?(?:的|打开)?|网站)\s*", re.I)
_APP_TAIL = re.compile(r"\s*(?:的)?\s*(?:软件|客户端|桌面版|电脑版|桌面端|应用|程序|app)$", re.I)


_TITLE_TAIL = re.compile(r"(?:站内|商品)?搜索(?:结果)?$|网$|首页$|官网$")


def find(name: str) -> Optional[Site]:
    return _BY_NAME.get(key(name))


def split(target: str) -> Tuple[str, str]:
    """→ (名字, "web" 点名要网页 / "app" 点名要软件 / "")。"""
    t = str(target or "").strip()
    if find(t) is not None:
        return t, ""
    for pat, kind in ((_WEB_TAIL, "web"), (_WEB_HEAD, "web"), (_APP_TAIL, "app")):
        rest = pat.sub("", t, count=1).strip()
        if rest and rest != t and (kind == "app" or find(rest) is not None):
            return rest, kind
    return t, ""


def of_url(url: str) -> Optional[Site]:
    """这个网址是哪个站的（地址栏里常常没有 https://）。"""
    host = urlsplit(url if "://" in url else "https://" + url).hostname or ""
    best = None
    for s in SITES:
        base = s.host
        if (host == base or host.endswith("." + base)) and (best is None or len(base) > len(best.host)):
            best = s
    return best


def of_title(title: str) -> Optional[Site]:
    """看窗口标题认出现在停在哪个站：“某某视频_哔哩哔哩_bilibili - Chrome”。认不出返回 None。"""
    parts = [p for p in re.split(r"\s*[-–—_|·｜]\s*", re.sub(r"^\(\d+\+?\)\s*", "", str(title or ""))) if p.strip()]
    for p in reversed(parts):
        # “纸巾_淘宝搜索”“洗洁精-淘宝网”“京东(JD.COM)”：站名后面常带着搜索、网、首页
        s = find(p) or find(_TITLE_TAIL.sub("", re.sub(r"[(（][^)）]*[)）]|^\S+\.com(?=[\u4e00-\u9fff])", "", p)))
        if s is not None:
            return s
    return None


def search_url(query: str, site: Optional[Site] = None) -> str:
    return (site.search if site is not None and site.search else WEB_SEARCH).format(quote(query.strip(), safe=""))
