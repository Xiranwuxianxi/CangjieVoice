//! 只在 macOS 上用的部分：不抢焦点地显示 / 收起小窗、系统玻璃、键盘菜单。菜单栏图标和快捷键在 shell.rs 里。
//!
//! 小窗一直露着；选了“关掉收音时藏起来”的，接了活才出来。显示时不能抢走键盘焦点，否则它要操作的那个软件就不在最前面了。

use std::sync::atomic::{AtomicPtr, Ordering};
use std::sync::Mutex;

use objc2::rc::Retained;
use objc2::runtime::{AnyClass, AnyObject, MessageReceiver, Sel};
use objc2::msg_send;
use objc2_foundation::{NSPoint, NSRect, NSSize, NSString};
use super::shell::{PAGES, QUIET};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::{ActivationPolicy, App, Manager, WebviewWindow};

fn ns_window(window: &WebviewWindow) -> Option<&AnyObject> {
    // SAFETY: tauri 给的是本进程自己的 NSWindow，窗口活着它就活着；下面都在主线程用
    window.ns_window().ok().and_then(|p| unsafe { p.cast::<AnyObject>().as_ref() })
}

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
            // 圆环贴着哪个角，照窗口现在的大小重新算：展开后他可能拉过大小，拿旧位置会在圆环外面多出一个白圆
            let was = SMALL.lock().ok().and_then(|p| *p).unwrap_or(NSPoint::new(0.0, b.size.height - BALL));
            let at = NSPoint::new(if was.x > 0.0 { b.size.width - BALL } else { 0.0 }, if was.y > 0.0 { b.size.height - BALL } else { 0.0 });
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

/// 正拉着窗口的边改大小：鼠标跑到外面也别收，不然收到一半又被拉大
pub fn sizing(window: &WebviewWindow) -> bool {
    // SAFETY: 只读窗口的状态
    ns_window(window).is_some_and(|w| unsafe { msg_send![w, inLiveResize] })
}

/// 位置和大小一次改好。传进来的是左上角为原点的物理像素，换成 macOS 左下角为原点的点
pub fn place(window: &WebviewWindow, x: i32, y: i32, w: u32, h: u32) -> Result<(), String> {
    let k = window.scale_factor().map_err(|e| e.to_string())?;
    let top = window.primary_monitor().ok().flatten().map(|m| f64::from(m.size().height) / m.scale_factor()).ok_or("没有显示器")?;
    let (w, h) = (f64::from(w) / k, f64::from(h) / k);
    let frame = NSRect::new(NSPoint::new(f64::from(x) / k, top - f64::from(y) / k - h), NSSize::new(w, h));
    let win = ns_window(window).ok_or("没有窗口")?;
    // 收着时不许拉大小：圆环就这么点，想拖它走常常按在边上，一拉窗口就成了一大块看不见的
    let (least, most) = if w <= BALL + 1.0 { (NSSize::new(BALL, BALL), NSSize::new(BALL, BALL)) } else { (NSSize::new(390.0, 220.0), NSSize::new(960.0, 900.0)) };
    let _: () = unsafe { msg_send![win, setContentMinSize: least] };
    let _: () = unsafe { msg_send![win, setContentMaxSize: most] };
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
    super::shell::setup(app)
}
