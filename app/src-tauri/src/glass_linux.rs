//! Linux 的玻璃：KDE（X11）能让窗口后面变糊，照它的规矩说一声就行；GNOME 这些没有这个能力，界面自己画半透明的底。
//! 桌面没开合成（窗口透明不了，会露出黑块）时，把窗口裁成圆的 / 圆角的。

use gtk::prelude::*;
use gtk::{cairo, gdk};
use std::sync::Mutex;
use tauri::{PhysicalPosition, WebviewWindow};

const RADIUS: f64 = 26.0;

/// 圆角矩形拆成一条条横的：桌面和裁剪都只认矩形
fn rounded(w: i32, h: i32, r: f64) -> Vec<(i32, i32, i32, i32)> {
    let cut = |y: i32| {
        let d = (r - f64::from(y) - 0.5).max(r - f64::from(h - y) + 0.5);
        if d <= 0.0 { 0 } else { (r - (r * r - d * d).max(0.0).sqrt()).round() as i32 }
    };
    let mut out: Vec<(i32, i32, i32, i32)> = Vec::new();
    for y in 0..h {
        let x = cut(y);
        match out.last_mut() {
            Some(last) if last.0 == x => last.3 += 1,
            _ => out.push((x, y, (w - 2 * x).max(0), 1)),
        }
    }
    out
}

/// 位置直接跟桌面说一遍：GTK 以为已经在那儿了，就不会再去说。刚启动时 KDE 会把窗口放到屏幕角上，GTK 却不知道
pub fn move_to(window: &WebviewWindow, x: i32, y: i32) {
    if let Some(surface) = window.gtk_window().ok().and_then(|w| w.window()).filter(on_x11) {
        let k = surface.scale_factor();
        surface.move_(x / k, y / k);
    }
}

/// 藏起来之前在哪儿：再出来时桌面不一定记得
static SPOT: Mutex<Option<PhysicalPosition<i32>>> = Mutex::new(None);

/// 露出来，不抢键盘焦点
#[tauri::command]
pub fn appear(window: WebviewWindow) {
    if let Ok(w) = window.gtk_window() {
        w.set_focus_on_map(false);
    }
    let _ = window.show();
    if let Some(p) = SPOT.lock().ok().and_then(|mut s| s.take()) {
        let _ = window.set_position(p);
        move_to(&window, p.x, p.y);
    }
}

/// 收起来，不退出
#[tauri::command]
pub fn vanish(window: WebviewWindow) {
    if let (Ok(p), Ok(mut s)) = (window.outer_position(), SPOT.lock()) {
        *s = Some(p);
    }
    let _ = window.hide();
}

fn on_x11(surface: &gdk::Window) -> bool {
    surface.display().type_().name() == "GdkX11Display"
}

/// 开窗口之前：KDE 开机自启时，桌面特效可能还没起来。窗口先开、特效后起，窗口就再也不画了（收起再显示也没用，
/// 只有重开才行），所以先等它，最多 20 秒（慢机器实测要 10 秒）。用户自己关了特效的、桌面早就起好了的，不等。
pub fn wait_for_desktop() {
    if !kde() || gtk::init().is_err() {
        return;
    }
    let off = std::env::var("HOME").ok().and_then(|h| std::fs::read_to_string(format!("{h}/.config/kwinrc")).ok()).is_some_and(|t| {
        t.split("[Compositing]").nth(1).is_some_and(|part| part.lines().skip(1).take_while(|l| !l.starts_with('[')).any(|l| l.trim() == "Enabled=false"))
    });
    let Some(screen) = gdk::Screen::default().filter(|s| !off && s.display().type_().name() == "GdkX11Display") else { return };
    let start = std::time::Instant::now();
    while !screen.is_composited() && start.elapsed().as_secs() < 20 && kwin_age().is_none_or(|age| age < 30.0) {
        while gtk::events_pending() {
            gtk::main_iteration();
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
}

/// KWin 起来多少秒了；没找到就是还没起
fn kwin_age() -> Option<f64> {
    let up: f64 = std::fs::read_to_string("/proc/uptime").ok()?.split(' ').next()?.parse().ok()?;
    std::fs::read_dir("/proc").ok()?.flatten().find_map(|p| {
        let stat = std::fs::read_to_string(p.path().join("stat")).ok()?;
        let (name, rest) = stat.rsplit_once(") ")?;
        if !name.ends_with("(kwin_x11") {
            return None;
        }
        Some(up - rest.split(' ').nth(19)?.parse::<f64>().ok()? / 100.0)
    })
}

fn kde() -> bool {
    std::env::var("XDG_CURRENT_DESKTOP").is_ok_and(|d| d.to_uppercase().contains("KDE"))
}

/// 铺上 / 撤掉。返回 "blur"（后面真的是糊的）、"solid"（桌面透明不了）或空
pub fn set(window: &WebviewWindow, on: bool) -> &'static str {
    let Ok(win) = window.gtk_window() else { return "" };
    let Some(surface) = win.window() else { return "" };
    let (w, h) = (surface.width(), surface.height());
    if !WidgetExt::screen(&win).is_some_and(|s| s.is_composited()) {
        let rows = if on { rounded(w, h, RADIUS) } else { rounded(w - 8, h - 8, f64::from(w - 8) / 2.0).into_iter().map(|(x, y, a, b)| (x + 4, y + 4, a, b)).collect() };
        let rects: Vec<_> = rows.into_iter().map(|(x, y, a, b)| cairo::RectangleInt::new(x, y, a, b)).collect();
        surface.shape_combine_region(Some(&cairo::Region::create_rectangles(&rects)), 0, 0);
        return "solid";
    }
    if !kde() || !on_x11(&surface) {
        return "";
    }
    let name = gdk::Atom::intern("_KDE_NET_WM_BLUR_BEHIND_REGION");
    if !on {
        gdk::property_delete(&surface, &name);
        return "";
    }
    let k = surface.scale_factor();
    let data: Vec<std::ffi::c_ulong> = rounded(w * k, h * k, RADIUS * f64::from(k)).into_iter().flat_map(|(x, y, a, b)| [x, y, a, b]).map(|v| v as std::ffi::c_ulong).collect();
    gdk::property_change(&surface, &name, &gdk::Atom::intern("CARDINAL"), 32, gdk::PropMode::Replace, gdk::ChangeData::ULongs(&data));
    "blur"
}
