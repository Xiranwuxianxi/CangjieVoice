//! 只在 macOS 上用的部分：不抢焦点地显示 / 收起小窗、菜单栏图标、全局快捷键。
//!
//! 小窗平时不出现，接了活才出来。显示时不能抢走键盘焦点，否则它要操作的那个软件就不在最前面了。

use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::mpsc::{channel, Sender};
use std::sync::atomic::{AtomicBool, AtomicPtr, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use objc2::rc::Retained;
use objc2::runtime::{AnyClass, AnyObject, MessageReceiver, Sel};
use objc2::msg_send;
use objc2_foundation::{NSPoint, NSRect, NSSize, NSString};
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{TrayIcon, TrayIconBuilder};
use tauri::{ActivationPolicy, App, AppHandle, Emitter, LogicalSize, Manager, PhysicalPosition, WebviewUrl, WebviewWindow, WebviewWindowBuilder, Wry};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

/// 按下到松开不到这么久，算点了一下（开 / 关收音）；更久算按住说话
const TAP: Duration = Duration::from_millis(350);

/// 开成自己窗口的几个页面
const PAGES: [&str; 3] = ["welcome", "update", "settings"];

struct Tray {
    icon: TrayIcon<Wry>,
    listen: CheckMenuItem<Wry>,
    muted: Mutex<Option<bool>>,
}

/// 发给语音服务的命令按顺序一条一条发，不卡界面
fn post(action: &'static str, value: &'static str) {
    static OUT: OnceLock<Mutex<Sender<(&'static str, &'static str)>>> = OnceLock::new();
    let tx = OUT.get_or_init(|| {
        let (tx, rx) = channel::<(&'static str, &'static str)>();
        std::thread::spawn(move || {
            for (action, value) in rx {
                let body = serde_json::json!({ "action": action, "value": value }).to_string();
                if let Ok(mut s) = TcpStream::connect_timeout(&super::addr(), Duration::from_millis(500)) {
                    let _ = s.set_read_timeout(Some(Duration::from_secs(3)));
                    let _ = write!(
                        s,
                        "POST /control HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        super::PORT,
                        body.len(),
                        body
                    );
                    let _ = s.read_to_end(&mut Vec::new());
                }
            }
        });
        Mutex::new(tx)
    });
    if let Ok(tx) = tx.lock() {
        let _ = tx.send((action, value));
    }
}

/// 问语音服务一件事；没起来、没答上来就是 None
fn ask(path: &str, wait: u64) -> Option<serde_json::Value> {
    let mut s = TcpStream::connect_timeout(&super::addr(), Duration::from_millis(500)).ok()?;
    s.set_read_timeout(Some(Duration::from_secs(wait))).ok()?;
    write!(s, "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n", super::PORT).ok()?;
    let mut got = String::new();
    s.read_to_string(&mut got).ok()?;
    serde_json::from_str(got.split_once("\r\n\r\n")?.1).ok()
}

fn ns_window(window: &WebviewWindow) -> Option<&AnyObject> {
    // SAFETY: tauri 给的是本进程自己的 NSWindow，窗口活着它就活着；下面都在主线程用
    window.ns_window().ok().and_then(|p| unsafe { p.cast::<AnyObject>().as_ref() })
}

/// 引导开着、还没弄好：小窗先不出来。一个灰白的小圆球摆在旁边，没人知道那是什么
static QUIET: AtomicBool = AtomicBool::new(false);

/// 出现，但不抢键盘焦点
#[tauri::command]
pub fn appear(window: WebviewWindow) {
    if QUIET.load(Ordering::SeqCst) && window.label() == "main" {
        return;
    }
    if let Some(w) = ns_window(&window) {
        // SAFETY: 主线程上对自己的窗口发普通消息
        let _: () = unsafe { msg_send![w, orderFrontRegardless] };
    }
}

/// 收起来，不退出
#[tauri::command]
pub fn vanish(window: WebviewWindow) {
    if let Some(w) = ns_window(&window) {
        let none: Option<&AnyObject> = None;
        // SAFETY: 同上
        let _: () = unsafe { msg_send![w, orderOut: none] };
    }
}

/// 小窗底下那层系统玻璃。只有 macOS 26 起才有；更老的系统是空的，界面自己画底色
static GLASS: AtomicPtr<AnyObject> = AtomicPtr::new(std::ptr::null_mut());
/// 玻璃外面套的一层，照着玻璃的形状裁：玻璃自带的影子会被窗口的边切断，在四个角外留下淡淡的方块
static HOLD: AtomicPtr<AnyObject> = AtomicPtr::new(std::ptr::null_mut());
const BALL: f64 = 64.0; // 收起时窗口多大；里面的圆四周各空 4 点，和 index.html 里的 .rest .orb 对着
const RADIUS: f64 = 26.0;

/// 展开（on）时玻璃从小圆球长成整块，收起时缩回去，和界面同一个节奏。返回这台电脑有没有
pub fn glass(window: &WebviewWindow, on: bool) -> bool {
    let Some(win) = ns_window(window) else { return false };
    // SAFETY: 主线程上对自己的窗口和新建的视图发普通消息；视图交给窗口后一直留着，不释放
    unsafe {
        let Some(root): Option<Retained<AnyObject>> = msg_send![win, contentView] else { return false };
        let b: NSRect = msg_send![&*root, bounds];
        if GLASS.load(Ordering::Acquire).is_null() {
            let Some(cls) = AnyClass::get(c"NSGlassEffectView") else { return false };
            let Some(view): Option<Retained<AnyObject>> = msg_send![cls, new] else { return false };
            let Some(hold): Option<Retained<AnyObject>> = AnyClass::get(c"NSView").and_then(|c| msg_send![c, new]) else { return false };
            const FILL: usize = 2 | 16; // 宽高都跟着外面变
            const BELOW: isize = -1;
            let none: Option<&AnyObject> = None;
            let _: () = msg_send![&*root, setWantsLayer: true];
            let _: () = msg_send![&*hold, setWantsLayer: true];
            let _: () = msg_send![&*hold, setClipsToBounds: true];
            let layer: Option<Retained<AnyObject>> = msg_send![&*hold, layer];
            if let Some(l) = layer {
                let _: () = msg_send![&*l, setMasksToBounds: true];
            }
            let _: () = msg_send![&*hold, setAutoresizingMask: FILL];
            let _: () = msg_send![&*view, setAutoresizingMask: FILL];
            let _: () = msg_send![&*hold, addSubview: &*view];
            let _: () = msg_send![&*root, addSubview: &*hold, positioned: BELOW, relativeTo: none];
            HOLD.store(Retained::into_raw(hold), Ordering::Release);
            let _: () = msg_send![win, setHasShadow: true]; // 影子交给窗口：照着看得见的形状落在外面，不会被边切断
            GLASS.store(Retained::into_raw(view), Ordering::Release);
            shape(b.size, None, false);
            return true;
        }
        if b.size.width <= BALL + 1.0 {
            shape(b.size, None, false);
        } else {
            let at = SMALL.lock().ok().and_then(|p| *p).unwrap_or(NSPoint::new(0.0, b.size.height - BALL));
            if on {
                shape(b.size, Some(at), false);
            }
            shape(b.size, (!on).then_some(at), true);
        }
        let _: () = msg_send![win, invalidateShadow];
        let none: Option<&AnyObject> = None;
        let _: () = msg_send![win, performSelector: Sel::register(c"invalidateShadow"), withObject: none, afterDelay: 0.26_f64]; // 长开了，照新的样子再算一次
    }
    true
}

/// 展开后，小圆球在窗口里的左下角
static SMALL: Mutex<Option<NSPoint>> = Mutex::new(None);

/// 玻璃现在该什么样：small 有值（或窗口就那么大）是个圆，没有是圆角的一整块。整块上蒙一层淡淡的底，后面再花字也看得清
fn shape(size: NSSize, small: Option<NSPoint>, slowly: bool) {
    // SAFETY: 只在主线程调；指针由 glass() 存进来，永不释放
    unsafe {
        let (Some(view), Some(hold)) = (GLASS.load(Ordering::Acquire).as_ref(), HOLD.load(Ordering::Acquire).as_ref()) else { return };
        let layer: Option<Retained<AnyObject>> = msg_send![hold, layer];
        let rest = size.width <= BALL + 1.0;
        let at = if rest { Some(NSPoint::new(0.0, 0.0)) } else { small };
        let (frame, radius) = match at {
            Some(p) => (NSRect::new(NSPoint::new(p.x + 4.0, p.y + 4.0), NSSize::new(BALL - 8.0, BALL - 8.0)), (BALL - 8.0) / 2.0),
            None => (NSRect::new(NSPoint::new(0.0, 0.0), size), RADIUS),
        };
        let fill = NSRect::new(NSPoint::new(0.0, 0.0), frame.size);
        let ctx = AnyClass::get(c"NSAnimationContext");
        if let (true, Some(ctx)) = (slowly, ctx) {
            let _: () = msg_send![ctx, beginGrouping];
            let now: Option<Retained<AnyObject>> = msg_send![ctx, currentContext];
            if let Some(now) = now {
                let _: () = msg_send![&*now, setDuration: if at.is_none() { 0.22_f64 } else { 0.18_f64 }];
                let _: () = msg_send![&*now, setAllowsImplicitAnimation: true];
                // 和 index.html 里 unfold() 同一条曲线，不然字先长开、玻璃在后面追
                let curve = AnyClass::get(c"CAMediaTimingFunction").and_then(|c| {
                    let made: *mut AnyObject = c.send_message(Sel::register(c"functionWithControlPoints::::"), (0.16_f32, 1.0_f32, 0.3_f32, 1.0_f32));
                    Retained::retain(made)
                });
                let _: () = msg_send![&*now, setTimingFunction: curve.as_deref()];
            }
            let (outer, inner): (Option<Retained<AnyObject>>, Option<Retained<AnyObject>>) = (msg_send![hold, animator], msg_send![view, animator]);
            if let (Some(o), Some(i)) = (outer, inner) {
                let _: () = msg_send![&*o, setFrame: frame];
                let _: () = msg_send![&*i, setFrame: fill];
                let _: () = msg_send![&*i, setCornerRadius: radius];
            }
            if let Some(l) = &layer {
                let _: () = msg_send![&**l, setCornerRadius: radius];
            }
            let _: () = msg_send![ctx, endGrouping];
        } else {
            let _: () = msg_send![hold, setFrame: frame];
            let _: () = msg_send![view, setFrame: fill];
            let _: () = msg_send![view, setCornerRadius: radius];
            if let Some(l) = &layer {
                let _: () = msg_send![&**l, setCornerRadius: radius];
            }
        }
        let (Some(color), Some(ap)): (Option<&AnyClass>, Option<Retained<AnyObject>>) = (AnyClass::get(c"NSColor"), msg_send![view, effectiveAppearance]) else { return };
        let name: Option<Retained<NSString>> = msg_send![&*ap, name];
        let dark = name.is_some_and(|n| n.to_string().contains("Dark"));
        let (r, g, b, a): (f64, f64, f64, f64) = if at.is_some() { (1.0, 1.0, 1.0, 0.0) } else if dark { (0.04, 0.09, 0.11, 0.5) } else { (1.0, 1.0, 1.0, 0.52) };
        let tint: Option<Retained<AnyObject>> = msg_send![color, colorWithSRGBRed: r, green: g, blue: b, alpha: a];
        let _: () = msg_send![view, setTintColor: tint.as_deref()];
    }
}

/// 位置和大小一次改好。传进来的是左上角为原点的物理像素，换成 macOS 左下角为原点的点
pub fn place(window: &WebviewWindow, x: i32, y: i32, w: u32, h: u32) -> Result<(), String> {
    let k = window.scale_factor().map_err(|e| e.to_string())?;
    let top = window.primary_monitor().ok().flatten().map(|m| f64::from(m.size().height) / m.scale_factor()).ok_or("没有显示器")?;
    let (w, h) = (f64::from(w) / k, f64::from(h) / k);
    let frame = NSRect::new(NSPoint::new(f64::from(x) / k, top - f64::from(y) / k - h), NSSize::new(w, h));
    let win = ns_window(window).ok_or("没有窗口")?;
    // SAFETY: 同上
    let was: NSRect = unsafe { msg_send![win, frame] };
    let _: () = unsafe { msg_send![win, setFrame: frame, display: true] };
    let small = |s: NSSize| s.width <= BALL + 1.0;
    if small(was.size) && !small(frame.size) {      // 刚撑开：玻璃先留在圆球那儿，等界面一起长开
        let at = NSPoint::new(was.origin.x - frame.origin.x, was.origin.y - frame.origin.y);
        if let Ok(mut p) = SMALL.lock() {
            *p = Some(at);
        }
        shape(frame.size, Some(at), false);
    } else {
        shape(frame.size, None, false);
    }
    let _: () = unsafe { msg_send![win, invalidateShadow] };
    Ok(())
}

/// 引导和设置开成自己的窗口，不去占用浏览器。页面在本机服务上，没有调用系统功能的权限
#[tauri::command]
pub async fn open_page(app: AppHandle, name: String) -> Result<(), String> {
    show_page(&app, &name)
}

fn show_page(app: &AppHandle, name: &str) -> Result<(), String> {
    let (title, w, h) = match name {
        "welcome" => ("欢迎使用 CangjieVoice", 640.0, 720.0),
        "update" => ("CangjieVoice 更新", 520.0, 420.0),
        "settings" => ("CangjieVoice 设置", 1080.0, 780.0),
        _ => return Err("没有这个页面".into()),
    };
    if let Some(win) = app.get_webview_window(name) {
        let _ = win.unminimize();
        let _ = win.show();
        if name == "welcome" {
            raise(&win);
        }
        return win.set_focus().map_err(|e| e.to_string());
    }
    let url = format!("http://127.0.0.1:{}/{}", super::PORT, name).parse().map_err(|_| "地址不对")?;
    let win = WebviewWindowBuilder::new(app, name, WebviewUrl::External(url))
        .title(title)
        .inner_size(w, h)
        .center()
        .build()
        .map_err(|e| e.to_string())?;
    if name == "welcome" {
        raise(&win);
    }
    win.set_focus().map_err(|e| e.to_string())
}

/// 叫到最前面，不动键盘焦点。系统设置在前面时，macOS 14 起不一定肯让出焦点，这样叫也看得见
fn raise(win: &WebviewWindow) {
    let w = win.clone();
    let _ = win.run_on_main_thread(move || appear(w));
}

/// 开权限的时候：引导靠到屏幕右边、收窄一点、一直在最上面，中间让给系统设置和系统的弹窗。开完了放回中间
fn aside(win: &WebviewWindow, on: bool) {
    let _ = win.set_always_on_top(on);
    let _ = win.set_visible_on_all_workspaces(on); // 系统设置可能开在别的桌面上
    if !on {
        let _ = win.set_size(LogicalSize::new(640.0, 720.0));
        let _ = win.center();
        return;
    }
    let Ok(Some(m)) = win.current_monitor() else { return };
    let (k, a) = (m.scale_factor(), m.work_area());
    let (wide, high) = (f64::from(a.size.width) / k, f64::from(a.size.height) / k);
    let w = ((wide - 730.0) / 2.0).clamp(400.0, 640.0); // 系统设置大约 715 宽
    let _ = win.set_size(LogicalSize::new(w, (high - 48.0).min(720.0)));
    let _ = win.set_position(PhysicalPosition::new(a.position.x + ((wide - w - 8.0) * k) as i32, a.position.y + (12.0 * k) as i32));
}

/// 小窗先收着（on）/ 可以出来了
fn quiet(app: &AppHandle, on: bool) {
    if QUIET.swap(on, Ordering::SeqCst) == on {
        return;
    }
    let Some(w) = app.get_webview_window("main") else { return };
    let _ = app.run_on_main_thread(move || {
        if on {
            vanish(w);
        } else {
            appear(w.clone());
            let _ = w.emit("tray", "back");
        }
    });
}

/// 引导开着的时候，隔一会儿问一次语音服务该怎么摆。不靠网页来叫：收着的、被盖住的网页，系统会让它慢下来甚至停住
fn watch_guide(app: &AppHandle) {
    let (mut on, mut top, mut had, mut front, mut over) = (false, false, false, 0, 0);
    loop {
        std::thread::sleep(Duration::from_millis(600));
        let win = app.get_webview_window("welcome");
        if win.is_none() {
            quiet(app, false); // 提前关了引导：小窗得在，不然屏幕上什么都没有
            (top, had) = (false, false);
            if !on {
                continue;
            }
        }
        let Some(r) = ask("/api/setup/window", 5) else { continue };
        let yes = |k: &str| r[k].as_bool().unwrap_or(false);
        let count = |k: &str| r[k].as_u64().unwrap_or(0);
        on = yes("on");
        let ended = had && count("over") > over;
        over = count("over");
        if let (true, Some(w)) = (ended, &win) {
            let _ = w.close();
            quiet(app, false);
            continue;
        }
        if count("front") != front {
            front = count("front");
            match &win {
                Some(w) if front > 0 => {
                    let _ = w.unminimize();
                    raise(w);
                }
                None if front > 0 => drop(show_page(app, "welcome")),
                _ => {}
            }
        }
        let Some(w) = app.get_webview_window("welcome") else { continue };
        had = true;
        if yes("top") != top {
            top = !top;
            aside(&w, top);
            if !top {
                let _ = show_page(app, "welcome"); // 开完了：这时才把键盘也交给它，只这一次
            }
        }
        quiet(app, yes("left"));
    }
}

#[tauri::command]
pub fn close_page(app: AppHandle, name: String) {
    if let Some(w) = PAGES.contains(&name.as_str()).then(|| app.get_webview_window(&name)).flatten() {
        let _ = w.close();
    }
}

/// 程序开着时又点了一次它的图标：把小窗叫出来，不然看着像没反应。引导开着、或者还没弄好，就把引导叫到前面
pub fn reopen(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main").filter(|_| !QUIET.load(Ordering::SeqCst)) {
        // 又开了一份时，是在别的线程上叫到这里的：窗口只能在主线程动，不然整个程序会崩
        let _ = app.run_on_main_thread(move || {
            appear(w.clone());
            let _ = w.emit("tray", "reopen");
        });
    }
    let app = app.clone();
    std::thread::spawn(move || {
        let left = || ask("/api/setup", 10).is_some_and(|r| r["done"] == false || r["again"] == true);
        if app.get_webview_window("welcome").is_some() || left() {
            let _ = show_page(&app, "welcome");
        }
    });
}

/// 键盘快捷键：复制粘贴照旧；⌘W、⌘Q 只关眼前这个页面。真要退出在菜单栏图标里，免得在引导页按一下整个就没了
fn app_menu(app: &App) -> tauri::Result<()> {
    let close = MenuItem::with_id(app, "close_page", "关闭窗口", true, Some("Cmd+W"))?;
    let close_q = MenuItem::with_id(app, "close_page_q", "关闭这个窗口", true, Some("Cmd+Q"))?;
    let edit = Submenu::with_items(
        app,
        "编辑",
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;
    app.set_menu(Menu::with_items(app, &[&Submenu::with_items(app, "CangjieVoice", true, &[&close, &close_q])?, &edit])?)?;
    app.on_menu_event(|app, ev| {
        if ev.id().as_ref().starts_with("close_page") {
            for name in PAGES {
                if let Some(w) = app.get_webview_window(name).filter(|w| w.is_focused().unwrap_or(false)) {
                    let _ = w.close();
                }
            }
        }
    });
    Ok(())
}

/// 界面告诉这边现在是什么状态：菜单栏图标跟着变
#[tauri::command]
pub fn tray_state(app: AppHandle, muted: bool, offline: bool) {
    let Some(t) = app.try_state::<Tray>() else { return };
    let tip = if offline { "CangjieVoice：正在启动" } else if muted { "CangjieVoice：收音已关" } else { "CangjieVoice：在听" };
    let _ = t.icon.set_tooltip(Some(tip));
    let _ = t.listen.set_checked(!muted && !offline);
    let _ = t.listen.set_enabled(!offline);
    let off = muted || offline;
    let was = t.muted.lock().map(|mut m| m.replace(off)).unwrap_or(None);
    if was != Some(off) {
        let _ = t.icon.set_icon_templated(Some(mic_icon(off)));
    }
}

fn mic_icon(off: bool) -> Image<'static> {
    let png: &[u8] = if off { include_bytes!("../icons/tray-off.png") } else { include_bytes!("../icons/tray-on.png") };
    Image::from_bytes(png).expect("内置图标")
}

pub fn setup(app: &mut App) -> tauri::Result<()> {
    app.set_activation_policy(ActivationPolicy::Accessory); // 不占程序坞，只在菜单栏
    app_menu(app)?;
    if let Some(w) = app.get_webview_window("main") {
        if let Some(ns) = ns_window(&w) {
            // 跟着换桌面、全屏软件上面也能出现、不进窗口切换列表
            const JOIN_ALL: usize = 1 << 0;
            const STATIONARY: usize = 1 << 4;
            const IGNORES_CYCLE: usize = 1 << 6;
            const FULLSCREEN_AUX: usize = 1 << 8;
            // SAFETY: 同上，参数是系统定义的位标志
            let _: () = unsafe { msg_send![ns, setCollectionBehavior: JOIN_ALL | STATIONARY | IGNORES_CYCLE | FULLSCREEN_AUX] };
        }
    }

    let listen = CheckMenuItem::with_id(app, "listen", "收音（⌃⌥空格）", false, false, None::<&str>)?;
    let hold = MenuItem::with_id(app, "hold", "按住 ⌃⌥空格 可以直接说一句", false, None::<&str>)?;
    let show = MenuItem::with_id(app, "show", "显示小窗", true, None::<&str>)?;
    let typing = MenuItem::with_id(app, "type", "打字给它…", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "设置…", true, None::<&str>)?;
    let guide = MenuItem::with_id(app, "welcome", "权限和模型…", true, None::<&str>)?;
    let update = MenuItem::with_id(app, "update", "检查更新…", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出 CangjieVoice", true, None::<&str>)?;
    let (a, b) = (PredefinedMenuItem::separator(app)?, PredefinedMenuItem::separator(app)?);
    let menu = Menu::with_items(app, &[&listen, &hold, &a, &show, &typing, &guide, &settings, &update, &b, &quit])?;
    let icon = TrayIconBuilder::with_id("main")
        .icon_templated(mic_icon(true))
        .tooltip("CangjieVoice：正在启动")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, ev| match ev.id().as_ref() {
            "listen" => post("toggle_listen", ""),
            id @ ("settings" | "welcome" | "update") => {
                let (app, id) = (app.clone(), id.to_string());
                tauri::async_runtime::spawn(async move {
                    if let Err(e) = show_page(&app, &id) {
                        eprintln!("页面没打开：{e}");
                    }
                });
            }
            "quit" => app.exit(0),
            "show" => {      // 只管把小窗叫出来：有的人本来就不开录屏权限，别每次都把引导翻出来
                if let Some(w) = app.get_webview_window("main") {
                    appear(w.clone());
                    let _ = w.emit("tray", "reopen");
                }
            }
            "type" => {
                if let Some(w) = app.get_webview_window("main") {
                    appear(w.clone());
                    let _ = w.set_focus();
                    let _ = w.emit("tray", "type");
                }
            }
            _ => {}
        })
        .build(app)?;
    app.manage(Tray { icon, listen, muted: Mutex::new(None) });
    let handle = app.handle().clone();
    std::thread::spawn(move || watch_guide(&handle));

    // 点一下：开 / 关收音。按住：说一句，松开就办（收音关着也行）
    let key = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::Space);
    let down: Mutex<Option<Instant>> = Mutex::new(None);
    app.handle().plugin(
        tauri_plugin_global_shortcut::Builder::new()
            .with_handler(move |_app, k, ev| {
                if *k != key {
                    return;
                }
                let Ok(mut down) = down.lock() else { return };
                match ev.state() {
                    ShortcutState::Pressed => {
                        if down.is_none() {
                            *down = Some(Instant::now());
                            post("ptt_down", "");
                        }
                    }
                    ShortcutState::Released => {
                        if down.take().is_some_and(|t| t.elapsed() < TAP) {
                            post("ptt_up", "tap");
                            post("toggle_listen", "");
                        } else {
                            post("ptt_up", "");
                        }
                    }
                }
            })
            .build(),
    )?;
    if let Err(e) = app.global_shortcut().register(key) {
        eprintln!("快捷键 ⌃⌥空格 没注册上，可能被别的软件占了：{e}");
    }
    Ok(())
}
