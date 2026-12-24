//! macOS 和 Windows 共用的“外壳”：菜单栏 / 任务栏图标、全局快捷键、各页面自己的窗口、引导窗口该怎么摆。
//! 小窗怎么露面、怎么收起，两个系统各有各的做法，在 mac.rs 和 glass_win.rs 里。

use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use super::pages::ask;
#[cfg(windows)]
use super::glass_win::{appear, vanish};
#[cfg(target_os = "macos")]
use super::mac::{appear, vanish};
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{TrayIcon, TrayIconBuilder};
use tauri::{App, AppHandle, Emitter, LogicalSize, Manager, PhysicalPosition, WebviewUrl, WebviewWindow, WebviewWindowBuilder, Wry};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

/// 按下到松开不到这么久，算点了一下（开 / 关收音）；更久算按住说话
const TAP: Duration = Duration::from_millis(350);

/// 开成自己窗口的几个页面
pub const PAGES: [&str; 3] = ["welcome", "update", "settings"];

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

/// 引导开着、还没弄好：小窗先不出来。一个灰白的小圆球摆在旁边，没人知道那是什么
pub static QUIET: AtomicBool = AtomicBool::new(false);

/// 引导、设置、更新开成自己的窗口，不去占用浏览器。页面在本机服务上，没有调用系统功能的权限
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
    #[cfg(windows)]
    let (w, h) = super::pages::fit(app, w, h);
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
        let size = (640.0, 720.0);
        #[cfg(windows)]
        let size = super::pages::fit(win.app_handle(), size.0, size.1);
        let _ = win.set_size(LogicalSize::new(size.0, size.1));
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
        #[cfg(target_os = "macos")]
        let _ = t.icon.set_icon_templated(Some(mic_icon(off)));
        #[cfg(windows)]
        let _ = t.icon.set_icon(Some(mic_icon(off)));
    }
}

/// 任务栏有深有浅，黑色的话筒在深色上看不见：用软件自己的图标，关着时变灰
#[cfg(windows)]
fn mic_icon(off: bool) -> Image<'static> {
    let on = Image::from_bytes(include_bytes!("../icons/32x32.png")).expect("内置图标");
    let mut px = on.rgba().to_vec();
    if off {
        for p in px.chunks_exact_mut(4) {
            let grey = ((u32::from(p[0]) * 3 + u32::from(p[1]) * 6 + u32::from(p[2])) / 10) as u8;
            (p[0], p[1], p[2], p[3]) = (grey, grey, grey, (u32::from(p[3]) * 3 / 5) as u8);
        }
    }
    Image::new_owned(px, on.width(), on.height())
}

#[cfg(target_os = "macos")]
fn mic_icon(off: bool) -> Image<'static> {
    let png: &[u8] = if off { include_bytes!("../icons/tray-off.png") } else { include_bytes!("../icons/tray-on.png") };
    Image::from_bytes(png).expect("内置图标")
}

const KEY: &str = if cfg!(windows) { "Ctrl+Alt+空格" } else { "⌃⌥空格" };

pub fn setup(app: &mut App) -> tauri::Result<()> {
    #[cfg(windows)]
    if super::pages::first_time() {
        quiet(app.handle(), true); // 先只看见引导，弄好了小圆环才出来
    }
    let listen = CheckMenuItem::with_id(app, "listen", format!("收音（{KEY}）"), false, false, None::<&str>)?;
    let hold = MenuItem::with_id(app, "hold", format!("按住 {KEY} 可以直接说一句"), false, None::<&str>)?;
    let show = MenuItem::with_id(app, "show", "显示小窗", true, None::<&str>)?;
    let typing = MenuItem::with_id(app, "type", "打字给它…", true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", "设置…", true, None::<&str>)?;
    let guide = MenuItem::with_id(app, "welcome", if cfg!(windows) { "接模型…" } else { "权限和模型…" }, true, None::<&str>)?;
    let update = MenuItem::with_id(app, "update", "检查更新…", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出 CangjieVoice", true, None::<&str>)?;
    let (a, b) = (PredefinedMenuItem::separator(app)?, PredefinedMenuItem::separator(app)?);
    let menu = Menu::with_items(app, &[&listen, &hold, &a, &show, &typing, &guide, &settings, &update, &b, &quit])?;
    let icon = TrayIconBuilder::with_id("main");
    #[cfg(target_os = "macos")]
    let icon = icon.icon_templated(mic_icon(true));
    #[cfg(windows)]
    let icon = icon.icon(mic_icon(true));
    let icon = icon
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
    #[cfg(windows)]
    let no_key = (listen.clone(), hold);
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
        eprintln!("快捷键 {KEY} 没注册上，可能被别的软件占了：{e}");
        #[cfg(windows)]
        {
            let _ = no_key.0.set_text("收音");
            let _ = no_key.1.set_text(format!("{KEY} 被别的软件占着，用不了"));
        }
    }
    Ok(())
}
