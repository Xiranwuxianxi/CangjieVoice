//! 引导窗口：第一次打开，马上就有一个窗口告诉人它在忙什么，不等语音服务起来。
//! 服务起来之前先摆 starting.html，起来了换成引导页。macOS 和 Windows 上窗口怎么摆由 shell.rs 管，这里只管“马上出来”。

use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

/// 问语音服务一件事；没起来、没答上来就是 None
pub fn ask(path: &str, wait: u64) -> Option<serde_json::Value> {
    let mut s = TcpStream::connect_timeout(&super::addr(), Duration::from_millis(500)).ok()?;
    s.set_read_timeout(Some(Duration::from_secs(wait))).ok()?;
    write!(s, "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n", super::PORT).ok()?;
    let mut got = String::new();
    s.read_to_string(&mut got).ok()?;
    serde_json::from_str(got.split_once("\r\n\r\n")?.1).ok()
}

fn guide_url() -> Option<tauri::Url> {
    format!("http://127.0.0.1:{}/welcome", super::PORT).parse().ok()
}

/// 小屏幕、放大到 150% 的屏幕上也得整个露出来
pub fn fit(app: &AppHandle, w: f64, h: f64) -> (f64, f64) {
    app.primary_monitor().ok().flatten().map_or((w, h), |m| {
        let (a, k) = (m.work_area().size, m.scale_factor());
        (w.min(f64::from(a.width) / k - 16.0), h.min((f64::from(a.height) / k - 48.0).max(420.0)))
    })
}

/// 语音模型还没下：第一次用
pub fn first_time() -> bool {
    super::data_dir().is_some_and(|d| !d.join("models").join("silero_vad.onnx").is_file())
}

/// 开出引导窗口；已经开着就叫到前面。ready：服务已经能答话，直接开引导页
pub fn open(app: &AppHandle, ready: bool) -> Result<WebviewWindow, String> {
    if let Some(w) = app.get_webview_window("welcome") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
        return Ok(w);
    }
    let url = guide_url().filter(|_| ready).map_or_else(|| WebviewUrl::App("starting.html".into()), WebviewUrl::External);
    let (wide, high) = fit(app, 640.0, 720.0);
    let w = WebviewWindowBuilder::new(app, "welcome", url)
        .title("欢迎使用 CangjieVoice")
        .inner_size(wide, high)
        .center()
        .build()
        .map_err(|e| e.to_string())?;
    let _ = w.set_focus();
    Ok(w)
}

/// 软件一打开就叫：第一次用，立刻开窗口；以前用过，等服务起来问一声，还差东西才开
pub fn greet(app: AppHandle) {
    if super::data_dir().is_none() {
        return; // 从源码跑的不管
    }
    let first = first_time();
    std::thread::spawn(move || {
        if first {
            if let Err(e) = open(&app, false) {
                eprintln!("引导窗口没打开：{e}");
            }
        }
        let began = Instant::now();
        let mut told = false;
        let state = loop {
            if super::LEAVING.load(Ordering::SeqCst) {
                return;
            }
            if let Some(r) = ask("/api/setup", 20).filter(|r| r["models"].is_object()) {
                break r;
            }
            // 等了很久还没有：端口通却答非所问，是别的程序占着；不通，是服务起不来
            if first && !told && began.elapsed() > Duration::from_secs(40) {
                told = true;
                let why = if super::server_up() { "taken" } else { "slow" };
                if let Some(w) = app.get_webview_window("welcome") {
                    let _ = w.eval(format!("window.why && why('{why}')"));
                }
            }
            std::thread::sleep(Duration::from_millis(250));
        };
        if first {
            if let (Some(w), Some(url)) = (app.get_webview_window("welcome"), guide_url()) {
                let _ = w.navigate(url);
            }
        } else if cfg!(not(target_os = "macos")) && state["done"] == false {
            let _ = open(&app, true);
        }
    });
}

/// 程序开着时又点了一次图标：还没弄好就把引导叫到前面，不然看着像没反应
#[cfg(target_os = "linux")]
pub fn reopen(app: &AppHandle) {
    let app = app.clone();
    std::thread::spawn(move || {
        if app.get_webview_window("welcome").is_some() || ask("/api/setup", 10).is_some_and(|r| r["done"] == false) {
            let _ = open(&app, true);
        }
    });
}

#[cfg(target_os = "linux")]
#[tauri::command]
pub async fn open_page(app: AppHandle, name: String) -> Result<(), String> {
    if name != "welcome" {
        return Err("没有这个页面".into());
    }
    open(&app, true).map(|_| ())
}

#[cfg(target_os = "linux")]
#[tauri::command]
pub fn close_page(app: AppHandle, name: String) {
    if let Some(w) = (name == "welcome").then(|| app.get_webview_window("welcome")).flatten() {
        let _ = w.close();
    }
}
