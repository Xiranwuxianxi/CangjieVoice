//! Linux 的玻璃：KDE（X11）能让窗口后面变糊，照它的规矩说一声就行；GNOME 这些没有这个能力，界面自己画半透明的底。
//! 桌面没开合成（窗口透明不了，会露出黑块）时，把窗口裁成圆的 / 圆角的。

use gtk::prelude::*;
use gtk::{cairo, gdk};
use std::time::Duration;
use tauri::WebviewWindow;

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

/// 改完大小后核对几次。GTK 发出改大小的请求后会先停下不画，等桌面回信；刚启动时 KDE 的回信有时对不上，
/// 窗口外框变大了、里面还是原来那么小，就一直空着。里外对不上时，绕过 GTK 直接改一次大小再改回来，它就接着画了。
/// 位置也直接说一遍：GTK 以为已经在那儿了，就不会再去跟桌面说。
pub fn settle(window: &WebviewWindow, x: i32, y: i32) {
    let Ok(win) = window.gtk_window() else { return };
    if let Some(surface) = win.window().filter(on_x11) {
        let k = surface.scale_factor();
        surface.move_(x / k, y / k);
    }
    for ms in [250, 700, 1500, 3000] {
        let win = win.clone();
        gtk::glib::timeout_add_local_once(Duration::from_millis(ms), move || {
            let Some(surface) = win.window().filter(on_x11) else { return };
            let (w, h) = (surface.width(), surface.height());
            if (win.allocated_width(), win.allocated_height()) == (w, h) {
                return;
            }
            surface.resize(w + 1, h + 1);
            gtk::glib::timeout_add_local_once(Duration::from_millis(60), move || surface.resize(w, h));
        });
    }
}

fn on_x11(surface: &gdk::Window) -> bool {
    surface.display().type_().name() == "GdkX11Display"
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
    let kde = std::env::var("XDG_CURRENT_DESKTOP").is_ok_and(|d| d.to_uppercase().contains("KDE"));
    if !kde || !on_x11(&surface) {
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
