# Everyday Computer Actions

**English** | [简体中文](EVERYDAY.zh-CN.md)

This page lists the things people do on a computer every day, grouped by type: what to say, how the assistant does it, and how far it has been verified. The assistant understands Chinese speech, so commands are shown in Chinese with an English meaning.

There are five levels of verification. Each section says which one applies:

- **Real machine**: done on a real Windows 11 computer, with the result checked.
- **Cloud machine**: the phrase was really spoken to it and really carried out on GitHub's Windows Server 2022 / 2025 and Ubuntu 22.04 machines, then checked against the windows, the files and screenshots. Those machines have no sound card, monitor or Bluetooth.
- **Offline**: automated tests cover understanding the phrase and choosing the right key. The keys have not been pressed one by one on a real machine.
- **Simulated**: we built mock app screens, had a real vision model look at them and click, and checked whether it clicked the right thing. The screens are drawn to resemble the real apps and are not exactly the same.
- **By looking at the screen**: there is no fixed method. The vision model looks at the screen and clicks step by step. App interfaces vary enormously, so it is not guaranteed to work every time. If it fails, it says so.

## Opening things

| You can say | How it works |
|---|---|
| “打开微信” (open WeChat), “打开B站” (open Bilibili) | Looks for an installed app first. If there is one, opens it (or switches to it if it is already running). If not, opens the website |
| “打开B站网页版” (open the web version of Bilibili), “在浏览器打开B站” (open Bilibili in the browser), “打开B站官网” (open the Bilibili website) | Opens the website directly |
| “打开B站客户端” (open the Bilibili desktop app) | Looks for the app only |
| “打开 E 盘的 OPC 文件夹” (open the OPC folder on drive E), “打开毕业论文” (open my thesis) | Searches the hard drive directly, and asks if it is not sure |
| With a folder window in front: “打开四上” (open 四上), “打开人教课本封面这个文件” (open the file 人教课本封面) | If it can see the name and only one thing has it, double-clicks it directly |
| “打开打印机设置” (open printer settings), “打开显示设置” (open display settings) | Goes straight to that page in system settings |

The same rule applies to all of the roughly 140 services registered in `desktop/sites.py` (video, music, shopping, office, chat, AI and so on). The reply makes clear whether it opened a “网页” (web page) or an app.
Common apps that are not installed all have a web page to go to. Word, Excel and PPT go to Microsoft's web versions, and WPS goes to Kingsoft Docs (金山文档). WeChat, QQ, WeCom, Tencent Meeting, NetEase Cloud Music, QQ Music, iQIYI, Youku, Tencent Video, Jianying (剪映), Dida (滴答清单), Youdao Dictionary, Ele.me, 1688 and others go to their own official sites (some of these only offer a download or require you to log in).
Short names work too: “PS”, “PR”, “AE”, “闹钟” (alarm clock). “打开第三页” (open page three), “打开考研群” (open the postgraduate exam group chat) and “切到二班那个表” (switch to the Class 2 sheet) refer to things in the app in front of you, so they are not treated as app names to look up.
Verified: the choice between app and website was checked on a real machine with the apps installed there; the tests include offline cases.

## Saying less is fine

| You can say | How it works |
|---|---|
| “观看历史” (watch history), “作业本那个” (the homework one) | Just the name, no “点击” (click) needed. If only one button or title in front of you has that name, it clicks it; in a folder window it opens it |
| “微信” (WeChat), “浏览器” (browser) | An installed app, an open window or tab, or a known website: switches to it or opens it |
| “蓝牙设置” (Bluetooth settings) | Goes straight to that page in system settings |
| “滑到旁边那个桌子上” (slide to that table next door), “声音有点吵” (the sound is a bit loud) | A short phrase the local rules do not understand is first turned into one clear command by the model, then done locally |

If several places carry the name, it does not just click one: it looks more closely first, and asks if it cannot tell them apart. Names that cannot be undone, such as 删除 (delete), 发送 (send), 确认 (confirm), 退出登录 (log out) and 付款 (pay), are not clicked from the name alone; say “点击某某” (click …) in full.
For a minute and a half after you last used it, the name of an app, a website or something in front of you needs no wake word.
It asks you only when the model is unsure too. If the model thinks it has to look at the screen, or has not answered within 1.6 seconds, it works by looking at the screen instead. The model may not add closing, deleting, sending or paying that you did not say. This step sends your phrase, the last few exchanges and the names of the windows and buttons in front of you to the model you connected.
Verified: Offline, not yet tried on a real machine. On 2026-12-24, 46 made-up phrases were tried with qwen3.8-flash and 42 were understood correctly, with a median of about 0.8 seconds. That covers only turning the phrase into a command, not carrying it out.

## Searching

| You can say | How it works |
|---|---|
| “在B站搜王者荣耀” (search Bilibili for Honor of Kings), “去淘宝搜机械键盘” (search Taobao for mechanical keyboards) | Opens that site's search results page directly |
| “百度一下天气预报” (look up the weather forecast on Baidu), “用谷歌搜 OpenAI” (search Google for OpenAI) | Uses the search engine you named |
| “搜一下哈尼斯是什么” (search for what 哈尼斯 is) | If you are on a site that has search, searches there. Otherwise uses Bing |

If you say “搜一下某某” (search for something) when you are not in a browser, you may mean searching inside the current app, so the decision goes to the part that works by looking at the screen. Verified: Offline.

## Watching videos and listening to music

| You can say | How it works |
|---|---|
| “暂停” (pause), “播放” (play), “继续播放” (resume playing) | Finds out whether it is playing before acting, so it never toggles the wrong way. If it is already paused and you say “暂停” again, it presses nothing |
| “不看了” (I'm done watching), “不想听了” (I don't want to listen any more), “别放了” (stop playing) | Pauses if something is playing. If it is already paused and you say it again, closes the web page |
| “不看了关掉” (I'm done watching, close it) | Closes the web page directly |
| “第十六分钟” (minute sixteen), “跳到两分三十” (jump to 2:30), “快进三十秒” (forward thirty seconds), “快退一分钟” (back one minute), “从头放” (play from the start) | Tells the player to jump there, then reads the position to check |
| “下一首” (next song), “上一首” (previous song), “切歌” (skip this song) | Changes the song, then checks that the title changed |
| “全屏” (full screen), “退出全屏” (exit full screen), “静音” (mute) | Presses the matching key when a browser or player is in front |
| “点开第二个视频” (open the second video), “我想看那个讲猫的视频” (I want to watch the one about cats) | Looks at the screen and clicks once, then waits for the new page before judging the result. It does not click repeatedly |

If the page title looks like writing a document, writing an email, a meeting or answering a quiz, “不看了” (I'm done watching) will not close it.
Verified: pause, resume, jump and next song were done in Chrome on a real machine. “点一次等结果” (click once and wait for the result) is Offline and has not been retested on Bilibili.
For a video in a browser on a Mac, it judges by whether there is sound and whether the picture moves, and presses Space at most once. It does not press it while the cursor is in a text box. If nothing seems to change, it looks at the screen and clicks once. Verified: Offline.

## Windows and tabs

| You can say | How it works |
|---|---|
| “把当前窗口最小化” (minimize this window), “关掉记事本” (close Notepad), “把计算器放到右边” (put Calculator on the right) | Moves or closes the window directly and checks the result |
| “切到我的队伍那个标签” (switch to the "My Team" tab), “关掉这个标签页” (close this tab), “把重复的标签页关掉” (close duplicate tabs) | Works directly on the tab bar and checks the result |
| “现在开着哪些窗口” (which windows are open) | Reads out their names |
| “把窗口居中” (center the window), “窗口挪到左上角” (move it to the top left), “窗口调大一点” (a bit bigger), “窗口全屏” (full screen), “窗口移到另一个屏幕” (move it to the other screen) | Places the window directly and checks it |
| “左右分屏” (split the screen), “把微信放左边文档放右边” (WeChat on the left, the document on the right) | Puts two windows side by side |
| “把其他窗口都收起来” (minimize the other windows), “退出微信” (quit WeChat) | Leaves only the current one (say “都放回来”, put them all back, to undo it); quits normally, so an app with unsaved work asks by itself |
| “滑到左边的桌面” (slide to the desktop on the left), “下一个桌面” (next desktop), “第二个桌面” (the second desktop), “最后一个桌面” (the last desktop) | Switches, then checks that the desktop really changed. At the end of the row it says there is none further that way |
| “三指左滑” (three-finger swipe left) | Same as the trackpad gesture: fingers go left, so you land on the desktop to the right |
| Right after switching: “再往左” (further left), “切回来” (switch back) | Moves one more; moves one back |

Verified: minimizing, switching and tabs are Real machine. Centering, corners, resizing, side by side and minimizing the others were done on a Cloud machine (Windows and Linux). Full screen, the other screen and switching desktops are Offline.
It can count the desktops on Mac, on Windows, and on Linux X11 with `wmctrl` installed. Where it cannot, “下一个桌面” just presses the keys once and cannot be checked, and “第二个桌面” is done by looking at the screen.
On Linux this needs an X11 desktop with `wmctrl` installed. Wayland does not let programs place other windows, so it falls back to looking at the screen.

## The computer itself

| You can say | How it works |
|---|---|
| “电脑音量调到五十” (set the computer volume to fifty), “电脑声音调到最大” (turn the computer sound up to maximum) | Changes the system volume and reads it back to check (if you don't say “电脑” (computer), it adjusts the assistant's own voice, unless a song or video is playing: then the computer volume is meant) |
| “亮度调到 50” (set brightness to 50), “屏幕亮一点” (make the screen a bit brighter), “屏幕太刺眼” (the screen is too glaring) | Changes the screen brightness and checks it |
| “打开深色模式” (turn on dark mode), “换成浅色模式” (switch to light mode) | Changes the system theme |
| “打开蓝牙” (turn on Bluetooth), “关闭 WiFi” (turn off WiFi) | Switches it directly. Turning off WiFi would cut the assistant off from the network, so it asks first |
| “清空回收站” (empty the recycle bin) | Tells you how many items are in it, and empties it only after you agree |
| “强制关闭某某” (force quit an app) | Warns that unsaved work will be lost, and ends the app only after you agree |
| “锁屏” (lock the screen), “睡眠” (sleep), “关机” (shut down), “重启” (restart) | Asks first for shut down and restart, and leaves 20 seconds to change your mind |
| “半小时后关机” (shut down in half an hour), “晚上十一点半关机” (shut down at 11:30 tonight), “取消定时关机” (cancel the scheduled shutdown) | Asks once before scheduling. The assistant has to stay open for it to happen |
| “静音” (mute), “取消静音” (unmute) | Mutes the whole computer. In a meeting or a video it means the one in front of you |
| “别让电脑睡觉” (keep the computer awake), “十分钟内别锁屏” (don't lock for ten minutes), “恢复自动睡眠” (allow sleep again) | Holds sleep off; it is released when the assistant quits |
| “关掉显示器” (turn the display off), “隐藏桌面图标” (hide desktop icons), “把鼠标调快一点” (make the mouse faster) | Done directly |
| “打开勿扰” (Do Not Disturb), “关掉夜览” (night light off), “打开省电模式” (low power mode) | Changed directly where the system allows it. Where it does not (Do Not Disturb and Night Shift on a Mac), it opens that page and tells you there is one click left |
| “声音切到音箱” (send sound to the speakers), “连接我的耳机” (connect my headphones), “弹出U盘” (eject the USB drive) | Finds the device by name, or tells you what is available |
| “打开声音设置” (sound settings), “打开隐私设置” (privacy settings), “换个壁纸” (change the wallpaper) | Goes straight to that page in system settings |

Applications, Downloads, Desktop, Documents, Pictures, Movies, Music, the Trash (recycle bin) and your home folder open at once, without searching the disk. On a Mac you can eject a disk or an installer image by its name: with two of the same name it asks which, and if an app is running from the disk it says to quit that first. If the running copy of an app comes from an installer disk while another copy is installed, it asks whether to switch over. These have only offline tests.

Verified: the write interfaces for volume, brightness and Bluetooth were tried on a real machine by “改成现在的值” (setting them to their current value). Dark mode, turning off WiFi, emptying the recycle bin and force quitting have only offline tests and have never actually been carried out.
Mute, dark and light mode, keeping awake and settings pages were done on a Cloud machine. (The Linux one has no login session, so keeping awake failed; the Windows ones have no sound card, so mute failed. It said so both times.) Scheduled shutdown, headphones and speakers, ejecting a drive, Do Not Disturb and night light are Offline.

## Telling it to stop listening, or to quit

| You can say | How it works |
|---|---|
| “别听了” (stop listening), “把收音关掉” (turn listening off), “收音关一下” (listening off, please), “你自己静音” (mute yourself) | Turns listening off at once, without a reply |
| “电脑，你先休息吧” (computer, take a rest), “仓颉，休息吧” (Cangjie, take a rest), “电脑，静音一会儿” (computer, mute for a while) | Also turns listening off, but you have to call it first. “休息吧” (take a rest) on its own does not count, because videos often say things like that |
| “跟你没关系” (nothing to do with you), “你别吵” (be quiet, you), “没跟你说话” (I wasn't talking to you) | Stops talking at once, says one warm line, then stays quiet. Listening stays on, so just speak when you need it. Counts only right after it did or said something, or after its name; the same words on TV do not |
| “把你自己关掉” (shut yourself down), “自我关闭” (self-close), “退出仓颉” (quit Cangjie) | Says goodbye, then quits completely |

It can also turn listening off by itself: under 「声音和鼠标」 (sound and pointer) on the settings page, set 「多久没叫它，就自己关掉收音」 (turn listening off when not called for) to 10 minutes, 30 minutes or 1 hour. Unless you choose one, it keeps listening.
Once listening is off it cannot hear you, so calling it does nothing. Click the ring or press Ctrl+Alt+Space (⌃⌥Space on a Mac) to turn it back on. The ring stays on the desktop and turns gray while listening is off; to have it hide then, switch on 「关掉收音时把圆环藏起来」 (hide the ring when listening is off) on the settings page.
Verified: Offline.

## Quick questions

“现在几点了” (what time is it), “今天星期几” (what day is it today), “还有多少电” (how much battery is left), “D盘还剩多少空间” (how much space is left on drive D), “内存用了多少” (how much memory is in use), “电脑怎么这么卡” (why is the computer so slow), “连的是哪个 WiFi” (which WiFi am I on), “网络正常吗” (is the network working), “电脑开机多久了” (how long has the computer been on), “电脑音量是多少” (what is the computer volume). All of these read real data from the computer and do not ask a model. Verified: Real machine.

“今天花了多少 token” (how many tokens today), “这个月用了多少 token” (how many this month), “最近七天花了多少 token” (how many in the last seven days), and then just “昨天呢” (and yesterday?). This is what its own questions to the model used; “大约” (about) means the provider gave no number for some calls and those were estimated from their length. Once you have entered a price you can also ask “token 花了多少钱” (what did the tokens cost). Work handed to other agents is not included. Verified: Offline.

Also “我的IP地址是多少” (my IP address), “这台电脑什么配置” (this computer's specs), “系统版本” (system version), “电池健康” (battery health), “哪些软件在运行” (what is running) and “浏览器占多少内存” (how much memory the browser uses): Real machine (Mac) and Cloud machine. “念一下剪贴板” (read the clipboard), “把剪贴板清空” (clear the clipboard) and “生成一个密码” (make a password): Offline. The password only goes to the clipboard; it is not read out or stored.

## Sums, units and dates

“三百二十五乘以十八是多少” (325 times 18), “三百块打八折是多少” (20% off 300), “五公斤是多少斤” (5 kg in jin), “二十五摄氏度是多少华氏度” (25 °C in °F), “离春节还有几天” (days until Spring Festival), “三天后是星期几” (what weekday is it in three days), “今天农历几号” (today's lunar date), “纽约现在几点” (time in New York), “抛个硬币” (flip a coin), “开始秒表” (start a stopwatch). Worked out on the computer, with no network and no model. Exchange rates change daily and are not included. Verified: Offline, with every answer checked.

## Files and folders

| You can say | How it works |
|---|---|
| “在桌面建个文件夹叫考研资料” (make a folder on the desktop called …), “在桌面新建一个文本文件” (new text file on the desktop) | Creates it. If the name is taken it adds a 2 and never overwrites |
| “打开刚下载的那个” (open what I just downloaded), “打开刚才的截图” (open the last screenshot) | Opens the newest one. Installers are only shown in their folder, not run for you |
| Select files, then say “把这个文件移到桌面” (move this file to the desktop), “把这个文件改名叫总结” (rename this file to …), “压缩这个文件” (zip this), “解压这个文件” (unzip this), “这个文件多大” (how big is this) | Works on what is selected |
| “删除这个文件” (delete this file), “把桌面上的截图都删掉” (delete all screenshots on the desktop) | Only moves things to the recycle bin. For several at once it says how many and asks. Where there is no recycle bin (USB sticks, network drives) it says the file cannot be brought back and deletes only after a yes |
| “把桌面整理一下” (tidy the desktop) | Says how many files there are and how it would sort them, and starts after you agree. Your own folders are left alone |
| “撤销删除” (undo the delete), “撤销移动” (undo the move), “撤销整理” (undo the tidying) | Puts everything from the latest one of that kind back |
| “看看桌面上有什么” (what is on the desktop), “这个文件夹里有几个文件” (how many files are in this folder), “找出最大的文件” (find the largest files), “有没有重复的文件” (any duplicates) | Only looks |

Verified: making a folder, looking at the desktop, tidying and undoing it were done on a Cloud machine (Windows and Linux). Deleting one file and bringing it back was done on a real Mac. The rest was really carried out in a temporary folder, which counts as Offline.

## Small things while typing

“删三个字” (delete three characters), “删除这一行” (delete this line), “光标往左移两个字” (move the cursor left two), “加个逗号” (add a comma), “加个书名号” (add title marks), “空两行” (two blank lines), “插入今天的日期” (insert today's date), “撤销两次” (undo twice), “按 Command 加 C” (press Command+C), “右键” (right click), “往下滚三下” (scroll down three times). In a spreadsheet or a folder, “删除这一行” means something else, so it does not press keys blindly and looks at the screen instead. Verified: Offline.

## Reminders and alarms

| You can say | How it works |
|---|---|
| “十分钟后提醒我喝水” (remind me to drink water in ten minutes), “明天早上八点叫我起床” (wake me at eight tomorrow morning), “周五下午三点提醒我交作业” (remind me to hand in my homework at three on Friday afternoon) | Reads it out when the time comes |
| “每天九点提醒我打卡” (remind me to clock in at nine every day), “工作日早上七点叫我起床” (wake me at seven on workdays) | Repeating reminder |
| “定个十分钟的闹钟” (set a ten-minute alarm), “倒计时三分钟” (count down three minutes) | Tells you when time is up |
| “我有哪些提醒” (what reminders do I have), “取消喝水的提醒” (cancel the water reminder), “把所有提醒都取消” (cancel all reminders) | Lists and cancels reminders |

Reminders are stored in `reminders.json` in the config folder and survive a restart. They do not go off while CangjieVoice is closed; it tells you about the missed ones the next time you open it. Verified: Offline.

## Writing code while you chat

| You can say | How it works |
|---|---|
| “帮我写个番茄钟网页” (write me a Pomodoro timer web page), “写一个批量改文件名的脚本” (write a script to rename files in bulk) | Creates a new folder inside “语音写的代码” (code written by voice) on the desktop and writes in the background. You can keep chatting right away |
| “在 E 盘写个 C++ 的二叉树算法，用 VS Code” (write a C++ binary tree algorithm on drive E, using VS Code) | Writes it on drive E and opens it in VS Code at the same time, so you can watch it being written |
| “在 autoPost 项目里加个重试功能” (add a retry feature to the autoPost project) | Finds the folder, asks whether it is the right one, then starts |
| “写得怎么样了” (how is the code going), “别写了” (stop writing) | Reports progress; stops |
| “再加个暂停按钮” (add a pause button too), “打开看看” (open it and let me see) | Keeps editing the same project; opens it |

You need to install Claude Code and log in first, and it uses your own quota. It cannot run commands, so the finished code has not been run, and it tells you so. The code in the folder is sent to Claude. Verified: writing something new and continuing to edit it are Real machine; the rest is Offline.

## Putting other agents to work (the steward)

| You can say | What happens |
|---|---|
| “你手下有哪些 agent” (which agents work for you?), “你能不能指挥别的 AI 帮我干活” (can you get other AIs to work for me?) | Lists the agents on this computer that can take work, and those that only have a window and can't |
| “让 Claude 去查一下最近的显卡行情” (have Claude look up recent graphics card prices) | Hands it over and works in the background, so you can keep talking; reads out a short result when done |
| “让 Claude 查资料，让 Codex 写一篇介绍” (have Claude do the research and Codex write an introduction) | They work at the same time, and you get one report when both are done |
| “安排几个 agent，帮我做一份露营攻略” (get a few agents to put together a camping guide) | Splits the work first: independent parts run together, parts that need another's result wait for it |
| “它们干得怎么样了” (how are they doing?), “让 Claude 停下” (tell Claude to stop), “都停下” (stop them all) | Reports progress or stops them; the floating window also shows who is doing what, and for how long |
| “再让它加上预算” (have it add a budget), “结果念给我听” (read me the result), “打开看看” (open it) | Continues the same piece of work, reads more of it, or opens it |
| “让 Claude 看看 autoPost 项目有什么问题” (have Claude look for problems in the autoPost project) | Asks whether this is the right folder, and starts only after you agree |

Work can go to Claude Code, Codex, Gemini CLI and Qwen Code. Install them and sign in first; they use your own quota. At most three work at once, for up to half an hour each. Results are in the “管家派的活” folder on the desktop.
None of them can run commands, write outside the folder they are given, or send and pay for you. When they look at an existing project they get no web access. The request and the contents of the folder are sent to the company behind that agent.
Apps that only have a window, such as Doubao and Kimi, can't take background work; it opens them and asks there, as before.
Verified: Claude Code on a real computer (research, writing, splitting and combining, continuing, being stopped at the boundary). Codex, Gemini CLI and Qwen Code follow their official documentation and have not been tried on a real computer yet.

## One phrase, one shortcut

None of the phrases below ask a model. The key is pressed as soon as you finish speaking. Verified: Offline (a few have been pressed on a real machine).

### In the browser

| You can say | Keys actually pressed |
|---|---|
| “恢复标签页”, “恢复刚才的标签页”, “把刚才关掉的网页找回来”, “重新打开刚关的标签页”, “刚才那页关错了” (reopen the tab I just closed) | `ctrl+shift+t` |
| “打开无痕窗口”, “开个无痕模式”, “新建隐私窗口” (open a private window) | `ctrl+shift+n` |
| “新开一个浏览器窗口”, “新建窗口” (open a new browser window) | `ctrl+n` |
| “收藏这个网页”, “把这页加到书签”, “加个书签” (bookmark this page) | `ctrl+d` |
| “打开收藏夹”, “看看我的书签” (open my bookmarks) | `ctrl+shift+o` |
| “打开历史记录”, “看看浏览记录” (open browsing history) | `ctrl+h` |
| “打开下载记录”, “看看下载列表” (open the download list), “刚才下载的在哪” (where is the file I just downloaded) | `ctrl+j` |
| “点地址栏”, “光标放到地址栏” (go to the address bar) | `ctrl+l` |
| “复制网址”, “把这个网页的链接复制下来”, “复制一下当前网址” (copy this page's address) | `ctrl+l`, then `ctrl+c`, then `esc` |
| “强制刷新” (force refresh), “清缓存刷新” (clear the cache and refresh) | `ctrl+shift+r` |
| “切到最后一个标签页” (switch to the last tab) | `ctrl+9` |
| “浏览器全屏”, “网页全屏显示” (make the browser full screen), “退出浏览器全屏” (exit browser full screen) | `f11` |
| “打开开发者工具” (open developer tools), “打开控制台” (open the console) | `f12` |

### Anywhere

| You can say | Keys actually pressed |
|---|---|
| “打印”, “把这个打印出来”, “打印一下这页” (print this) | `ctrl+p` |
| “全屏截图”, “把整个屏幕截下来”, “截一张全屏” (take a screenshot of the whole screen) | `win+printscreen` |
| “截图”, “截个图”, “截一下屏” (take a screenshot) | `win+shift+s` |
| “录屏”, “录一下屏幕”, “录制屏幕” (record the screen) | `win+shift+r` |
| “打开剪贴板” (open the clipboard), “看看剪贴板历史” (show clipboard history), “看看我之前复制的” (show what I copied earlier) | `win+v` |
| “打开表情面板” (open the emoji panel), “发个表情” (send an emoji), “插入表情” (insert an emoji) | `win+.` |
| “打开通知中心” (open the notification center), “看看系统通知” (show system notifications), “打开日历” (open the calendar) | `win+n` |
| “打开快捷设置” (open quick settings), “打开控制中心” (open the control center) | `win+a` |
| “打开开始菜单”, “点一下开始菜单” (open the Start menu) | `win` |
| “打开系统搜索”, “打开Windows搜索” (open Windows search) | `win+s` |
| “打开任务视图” (open Task View), “看看所有窗口” (show all windows) | `win+tab` |
| “切换窗口” (switch windows), “切到上一个窗口”, “回到刚才的窗口” (go back to the previous window) | `alt+tab` |
| “新建一个桌面”, “新建虚拟桌面” (create a new virtual desktop) | `win+ctrl+d` |
| “切到下一个桌面”, “下一个虚拟桌面” (next virtual desktop) | `win+ctrl+right` |
| “切到上一个桌面”, “上一个虚拟桌面” (previous virtual desktop) | `win+ctrl+left` |
| “关掉这个虚拟桌面” (close this virtual desktop) | `win+ctrl+f4` |
| “投屏设置” (projection settings), “切换投影模式” (change the projection mode), “外接屏幕怎么显示” (how should the external display be used) | `win+p` |
| “投屏到电视” (cast to the TV), “无线投屏” (cast wirelessly), “连接无线显示器” (connect to a wireless display) | `win+k` |
| “切换输入法”, “换个输入法” (switch input method) | `win+space` |
| “切换中英文” (switch between Chinese and English), “切成英文输入” (switch to English input), “换成中文输入” (switch to Chinese input) | `shift` |
| “打开运行窗口”, “打开运行框” (open the Run box) | `win+r` |
| “打开系统菜单” (open the system menu) | `win+x` |
| “打开放大镜”, “屏幕放大镜” (open Magnifier) | `win+=` |
| “关闭放大镜”, “关掉放大镜” (close Magnifier) | `win+esc` |
| “打开实时字幕” (turn on live captions), “关掉实时字幕” (turn off live captions) | `win+ctrl+l` |
| “打开右键菜单” (open the right-click menu) | `shift+f10` |
| “剪切”, “剪切一下” (cut) | `ctrl+x` |
| “只粘贴文字”, “无格式粘贴”, “纯文本粘贴” (paste as plain text) | `ctrl+shift+v` |
| “光标到行首” (cursor to the start of the line) | `home` |
| “光标到行尾” (cursor to the end of the line) | `end` |
| “切换音频输出设备” (switch the audio output device), “换个扬声器” (use a different speaker), “声音换到耳机” (move the sound to my headphones) | `win+ctrl+v` |

### In Word, Excel, PPT and WPS

| You can say | Keys actually pressed |
|---|---|
| “另存为” (save as), “另存一份” (save a copy) | `f12` |
| “加粗” (bold), “把这段加粗” (make this paragraph bold) | `ctrl+b` |
| “斜体”, “改成斜体” (italic) | `ctrl+i` |
| “加下划线” (underline) | `ctrl+u` |
| “在文档里查找” (find in the document), “查找文字” (find text) | `ctrl+f` |
| “打开替换” (open Replace), “查找替换” (find and replace) | `ctrl+h` |
| “新建一个文档” (new document), “新建空白文档” (new blank document), “新建一个表格” (new spreadsheet) | `ctrl+n` |
| “打开一个文档” (open a document), “打开别的文件” (open another file) | `ctrl+o` |
| “插入超链接”, “加个链接” (insert a link) | `ctrl+k` |
| “到文档开头”, “跳到最前面” (go to the start of the document) | `ctrl+home` |
| “到文档末尾”, “跳到文档最后” (go to the end of the document) | `ctrl+end` |

### In Word and PPT

| You can say | Keys actually pressed |
|---|---|
| “居中” (center), “把标题居中” (center the title) | `ctrl+e` |
| “左对齐” (align left) | `ctrl+l` |
| “右对齐” (align right) | `ctrl+r` |
| “字号调大”, “字体调大一点” (make the text bigger) | `ctrl+]` |
| “字号调小”, “字体调小一点” (make the text smaller) | `ctrl+[` |

### In Word and WPS Writer

| You can say | Keys actually pressed |
|---|---|
| “两端对齐” (justify) | `ctrl+j` |
| “插入分页符” (insert a page break), “另起一页” (start a new page) | `ctrl+enter` |
| “设成一级标题”, “改成标题一” (make it Heading 1) | `ctrl+alt+1` |
| “设成二级标题”, “改成标题二” (make it Heading 2) | `ctrl+alt+2` |
| “设成三级标题”, “改成标题三” (make it Heading 3) | `ctrl+alt+3` |
| “改成正文”, “设成正文” (make it body text) | `ctrl+shift+n` |
| “单倍行距” (single line spacing) | `ctrl+1` |
| “行距调成1.5倍”, “一点五倍行距” (1.5 line spacing) | `ctrl+5` |
| “两倍行距”, “行距调成2倍” (double line spacing) | `ctrl+2` |

### In Microsoft Word

| You can say | Keys actually pressed |
|---|---|
| “加个批注”, “插入批注” (add a comment) | `ctrl+alt+m` |

### In Excel and WPS Spreadsheets

| You can say | Keys actually pressed |
|---|---|
| “求和” (sum), “自动求和” (AutoSum) | `alt+=` |
| “加个筛选”, “打开筛选” (turn on the filter), “取消筛选” (remove the filter) | `ctrl+shift+l` |
| “新建工作表”, “加一个工作表” (add a worksheet) | `shift+f11` |
| “下一个工作表” (next worksheet) | `ctrl+pagedown` |
| “上一个工作表” (previous worksheet) | `ctrl+pageup` |

### In Microsoft Excel

| You can say | Keys actually pressed |
|---|---|
| “单元格居中” (center the cell) | `alt+h`, then `a`, then `c` |
| “单元格左对齐” (align the cell left) | `alt+h`, then `a`, then `l` |
| “单元格右对齐” (align the cell right) | `alt+h`, then `a`, then `r` |
| “单元格字号调大” (make the cell text bigger) | `alt+h`, then `f`, then `g` |
| “单元格字号调小” (make the cell text smaller) | `alt+h`, then `f`, then `k` |

### In PPT

| You can say | Keys actually pressed |
|---|---|
| “开始放映” (start the slide show), “从头放映幻灯片” (play the slides from the beginning) | `f5` |
| “从当前页放映” (play from the current slide) | `shift+f5` |
| “新建一页”, “新建幻灯片”, “加一页” (add a slide) | `ctrl+m` |
| “结束放映”, “退出放映” (end the slide show) | `esc` |

### In a folder window

| You can say | Keys actually pressed |
|---|---|
| “新建文件夹”, “建个文件夹” (create a new folder) | `ctrl+shift+n` |
| “上一级”, “回到上级目录” (go up one level) | `alt+up` |
| “后退” (back), “返回上一个文件夹” (go back to the previous folder) | `alt+left` |
| “重命名”, “改个名字” (rename) | `f2` |
| “看看属性” (show properties), “这个文件多大” (how big is this file) | `alt+enter` |
| “刷新” (refresh) | `f5` |

There are also: copy, paste, select all, undo, redo, save, new line, clear the input box, Enter and any key combination, scrolling and paging, zooming in and out, forward and back, opening and switching tabs, find in page, show desktop, and maximizing and minimizing windows. See `desktop/instant.py`.

## Done directly in Microsoft Word, Excel and PPT

These do not look at the screen or hunt through menus. The command goes straight to the document in front, and the result is read back and checked, usually in under a second. Roundabout wording is fine too: a large language model works out what you mean first, then the same path is used, which takes 2–5 seconds. WPS does not use this path; it is still clicked by looking at the screen.

| App | What you can say (examples) |
|---|---|
| Word | 字号改成小四 (set the font size to 小四, 12 pt), 第二段居中 (center the second paragraph), 全文改成宋体 (change the whole document to SimSun), 正文首行缩进两个字符 (indent the first line of body text by two characters), 行距调成两倍 (set double line spacing), 改成二级标题 (make it Heading 2), 标成黄色 (highlight it in yellow), 插入三行四列的表格 (insert a table with three rows and four columns), 插入页码 (insert page numbers), 页眉写上课程论文 (put "课程论文" (course paper) in the header), 纸张改成横向 (change the page to landscape), 分成两栏 (split into two columns), 把评价都换成考核 (replace every "评价" (evaluation) with "考核" (assessment)), 生成目录 (generate a table of contents), 跳到第三页 (go to page three), 这篇有多少字 (how many words are in this document), 导出成 PDF (export as PDF) |
| Excel | 做个柱状图 (make a column chart), 冻结首行 (freeze the top row), 按总分从高到低排 (sort by total score, high to low), 筛选一下 (apply a filter), 删除重复的行 (delete duplicate rows), 把这一行标成黄色 (mark this row yellow), 点一下李四的数学 (click Li Si's math score), 算一下总分的平均值 (work out the average total score), 谁的总分最高 (who has the highest total score), 在下面加一行孙七语文90 (add a row below: Sun Qi, Chinese 90), 切到二班那个表 (switch to the Class 2 sheet), 自动调整列宽 (auto-fit column width) |
| PPT | 打开第三页 (open slide three), 结论那一页 (the conclusion slide), 复制这一页 (duplicate this slide), 标题改成研究现状 (change the title to "研究现状" (current state of research)), 标题居中 (center the title), 正文字号改成20号 (set the body text to size 20), 插入一个文本框 (insert a text box), 换个深色的主题 (switch to a dark theme), 加个飞入的动画 (add a Fly In animation), 全部切换效果都用淡入 (use the Fade transition on every slide), 一共几页 (how many slides are there) |

Verified: Real machine. On 2026-12-22, 17 phrases were run in each of the three Microsoft Office apps on newly created files, and the results of all 51 were checked. When this was done by looking at the screen and clicking, only 8 of the 17 Word phrases worked. Another 20 phrases with more roundabout wording were also tried, and all of them worked.

These actions can be undone: say “撤销” (undo) to go back. The exceptions are Excel fill colors and changing the chart type, which clear the undo history once done. It does not save on its own, and it does not close your documents.

## Sending QQ and WeChat messages

| You can say | How it works |
|---|---|
| “给小雨发消息，今晚吃啥” (message Xiaoyu: what's for dinner tonight), “微信跟妈妈说我到了” (tell Mom on WeChat that I've arrived) | Finds the person, checks the name, types, sends, and checks that it was sent |
| “给第一个好友发你好” (send "hello" to the first friend) | Counts from the top of the chat list |
| “你没发出去” (you didn't send it) | Checks the chat history first and resends only if the message is not there, so it is never sent twice |
| “给小雨发微信说我到楼下了，先别发我看一眼” (tell Xiaoyu I'm downstairs, don't send yet, let me look) | Only writes the text and leaves it there, without the second half |
| Then “发吧” (send it), “把楼下改成楼上” (change "downstairs" to "upstairs"), “后面再补一句……” (add another sentence), “删掉最后一句” (delete the last sentence), “算了” (never mind) | Works on the text in the box. Before sending, checks that it is still the same person and text. “算了” leaves what you wrote yourself |

If you don't say which app to use, it uses the one open in front of you. If several names are similar, it reads them out and lets you choose. Once you say it clearly, it sends right away and does not ask “确定吗” (are you sure); it asks first only when people are talking nearby or a word was not heard well. If it cannot see whose chat is open, it does not send.

Verified: Simulated. All 18 scenarios were done correctly, at 2–4 seconds per message. It has not been systematically tested on real accounts.

## Done step by step by looking at the screen

Filling in forms, clicking buttons on web pages, finding menus in apps, renaming, moving and organizing files, writing documents, editing a piece of text, unzipping, annotating a screenshot after taking it, installing software, changing settings inside apps, and comparing the contents of two windows. Verified: By looking at the screen.

The 49 phrases below were run on simulated screens with a real model. In the latest round, 48 of them clicked the right thing. The average is about 5 seconds: 1–3 seconds for simple ones, and 8–13 seconds for those that go through two levels of menus:

| App | Phrases tried |
|---|---|
| Video sites | 关弹幕 (turn off the on-screen scrolling comments), 调倍速 (change the playback speed), 调清晰度 (change the video quality), 点赞 (like), 收藏 (add to favorites), 投币 (give a coin), 看第五集 (watch episode five), 下一集 (next episode), 看评论 (show the comments), 评论按最新排 (sort comments by newest), “看那个做红烧肉的” (watch the one about making braised pork belly) |
| Word | 插入表格 (insert a table), 插入页码 (insert page numbers), 改字体 (change the font), 改字号 (change the font size), 生成目录 (generate a table of contents), 导出 PDF (export as PDF), 纸张横向 (landscape page), 两倍行距 (double line spacing), “这篇有多少字” (how many words are in this document) |
| Excel | 做柱状图 (make a column chart), 冻结首行 (freeze the top row), 切到二班那个表 (switch to the Class 2 sheet), 按总分从高到低排 (sort by total score, high to low), 查某人的分 (look up someone's score), 谁最高 (who scored highest), 点某一格 (click a certain cell), 删除重复的行 (delete duplicate rows) |
| PPT | 打开第三页 (open slide three), 插入文本框 (insert a text box), 换深色主题 (switch to a dark theme), 飞入动画 (Fly In animation), 切换效果 (transition effect), “结论那一页” (the conclusion slide) |
| WeChat | 打开某个群 (open a group chat), 点开某个人 (open a person's chat), 搜索 (search), 回复一句 (send a reply), 打视频 (make a video call), 发文件 (send a file; it asks which file), “妈妈发什么了” (what did Mom send) |
| Tencent Meeting | 关麦克风 (turn off the microphone), 开摄像头 (turn on the camera), 共享屏幕 (share the screen), 举手 (raise hand), 看成员 (show participants), 录制 (record), 打开聊天 (open the chat), 退出会议 (leave the meeting) |

Two more things were checked on a real machine:

- **Bilibili** (in a browser that was not logged in): pause, resume, turning off the on-screen scrolling comments, full screen, fast forward, showing the comments, going back to the top, and asking what the video is about all worked. Playback speed and video quality can only be changed after logging in, and it says so.
- **Tencent Meeting main window**: we only looked at where it intended to click, without actually clicking. It pointed to the right place for joining a meeting, scheduling a meeting, sharing the screen, contacts and settings. It pointed to the wrong place for “打开消息” (open messages). The buttons inside a meeting have not been tried on a real machine.

DingTalk, WeCom and WPS have not been tried on a real machine.

If you say “字体改成黑体” (change the font to SimHei) with no text selected, it changes the whole document and tells you that it did.

## What it can't do, or deliberately doesn't do

- Entering passwords and verification codes, or confirming payments: please do these yourself.
- Hardware you don't have (no Bluetooth, no battery): it tells you it isn't there.
- Looking something up online and then explaining it to you: for now it can only open the search results for you.
- Pop-ups that need administrator approval: Windows does not let ordinary programs click them.
- Multiple monitors: when it looks at the screen it only sees the main one, but it can move windows to the other screen.
- Switches the system does not let programs change: it opens that page and leaves the last click to you.
- A Mac without the Accessibility permission: the system blocks clicking and switching desktops. It says so and tells you to turn on CangjieVoice under System Settings › Privacy & Security › Accessibility, instead of trying again and again.

## Adding a new one

If one phrase maps to one shortcut, add it to the table in `desktop/everyday.py`: name, where it applies, keys, what to say when done, example phrases, and matching rules. Tests check every example phrase, and each one must also appear in this document, so the two always match. Add new websites in `desktop/sites.py`.
