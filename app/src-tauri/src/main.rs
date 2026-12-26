// CangjieVoice 悬浮窗：置顶小窗 + 拉起本地语音服务（全机只跑一份）
// Windows / macOS / Linux 通用：平台相关部分用 #[cfg(windows)] / #[cfg(unix)] 隔离。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::Duration;

#[cfg(windows)]
use std::os::windows::process::CommandExt;
#[cfg(unix)]
use std::os::unix::process::CommandExt;

#[cfg(target_os = "macos")]
mod mac;
#[cfg(target_os = "linux")]
mod glass_linux;
#[cfg(windows)]
mod glass_win;
mod pages;
#[cfg(any(windows, target_os = "macos"))]
mod shell;

#[cfg(target_os = "linux")]
use tauri::{Emitter, Manager};
use tauri::{RunEvent, WebviewWindow};

const PORT: u16 = 8765;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

static SPAWNED_PID: AtomicU32 = AtomicU32::new(0);
static LEAVING: AtomicBool = AtomicBool::new(false);

fn addr() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], PORT))
}

fn server_up() -> bool {
    TcpStream::connect_timeout(&addr(), Duration::from_millis(300)).is_ok()
}

/// 那头答不答话。只看端口通不通不够：卡死的程序端口也是通的
fn answers() -> bool {
    let Ok(mut s) = TcpStream::connect_timeout(&addr(), Duration::from_secs(3)) else { return false };
    let _ = s.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = s.set_write_timeout(Some(Duration::from_secs(5)));
    let mut got = [0u8; 16];
    s.write_all(b"GET /health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n").is_ok() && matches!(s.read(&mut got), Ok(n) if n > 0)
}

/// 守到它退出为止。答过话以后连着半分多钟一声不吭，就是卡死了：结束它，外面会重开
fn watch(child: &mut std::process::Child) {
    let (mut alive, mut silent) = (false, 0u32);
    loop {
        for _ in 0..10 {
            match child.try_wait() {
                Ok(None) => std::thread::sleep(Duration::from_secs(1)),
                _ => return,
            }
        }
        if answers() {
            alive = true;
            silent = 0;
        } else if alive {
            silent += 1;
            if silent >= 4 && !LEAVING.load(Ordering::SeqCst) {
                let _ = child.kill();
                let _ = child.wait();
                return;
            }
        }
    }
}

/// 从 start 开始逐级向上找含 server.py 的目录
fn search_up(start: &Path) -> Option<PathBuf> {
    let mut dir = start.to_path_buf();
    loop {
        if dir.join("server.py").is_file() {
            return Some(dir);
        }
        dir = dir.parent()?.to_path_buf();
    }
}

/// 项目根目录：
/// 1. 环境变量 AGENTVOICE_HOME（目录里有 server.py 才采用）；
/// 2. 从 exe 所在目录往上找 server.py。macOS 的 exe 在 `CangjieVoice.app/Contents/MacOS/` 里，
///    向上会依次经过 Contents、CangjieVoice.app 以及 .app 所在目录，同样能找到仓库根目录；
/// 3. 从当前工作目录往上找（exe 被复制到仓库外、又在仓库目录里启动时）。
fn find_root() -> Option<PathBuf> {
    if let Some(h) = std::env::var_os("AGENTVOICE_HOME") {
        let h = PathBuf::from(h);
        if h.join("server.py").is_file() {
            return Some(h);
        }
    }
    if let Some(r) = bundled_root() {
        return Some(r);
    }
    if let Some(found) = exe_dir().as_deref().and_then(search_up) {
        return Some(found);
    }
    std::env::current_dir().ok().and_then(|d| search_up(&d))
}

/// 安装包里自带的那份：macOS 在 Contents/Resources/app，Windows 和 Linux 在 exe 旁边的 app。旁边还得有自带的 Python 才算
fn bundled_root() -> Option<PathBuf> {
    let base = if cfg!(target_os = "macos") { exe_dir()?.parent()?.join("Resources") } else { exe_dir()? };
    let r = base.join("app");
    (r.join("server.py").is_file() && base.join("python").is_dir()).then_some(r)
}

/// 装好的软件不往自己里面写东西（会弄坏签名、没有权限，更新时也会丢）：模型、记录、日志都放这里
fn data_dir() -> Option<PathBuf> {
    bundled_root()?;
    let env = |k: &str| std::env::var_os(k).filter(|v| !v.is_empty()).map(PathBuf::from);
    let d = if cfg!(windows) {
        env("LOCALAPPDATA")?.join("AgentVoice")
    } else if cfg!(target_os = "macos") {
        env("HOME")?.join("Library/Application Support/AgentVoice")
    } else {
        env("XDG_DATA_HOME").or_else(|| env("HOME").map(|h| h.join(".local/share")))?.join("agentvoice")
    };
    std::fs::create_dir_all(&d).ok()?;
    Some(d)
}

/// exe 所在目录。Unix 上先解析符号链接（如 /usr/local/bin 下的软链接）；
/// Windows 保持原样，避免 canonicalize 产生 `\\?\` 前缀路径传给 Python。
fn exe_dir() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    #[cfg(unix)]
    let exe = exe.canonicalize().unwrap_or(exe);
    exe.parent().map(Path::to_path_buf)
}

/// 安装包自带的 Python；从源码跑时用虚拟环境里的
#[cfg(windows)]
fn find_python(root: &Path) -> PathBuf {
    if let Some(p) = root.parent().map(|d| d.join("python").join("python.exe")).filter(|p| p.is_file()) {
        return p;
    }
    root.join(".venv").join("Scripts").join("python.exe")
}

/// 虚拟环境里的 Python 解释器；没有虚拟环境时用系统 python3
#[cfg(unix)]
fn find_python(root: &Path) -> PathBuf {
    // 安装包：Python 就在 app 旁边的 python 里
    if let Some(p) = root.parent().map(|d| d.join("python").join("bin").join("python3")).filter(|p| p.is_file()) {
        return p;
    }
    let bin = root.join(".venv").join("bin");
    ["python3", "python"]
        .iter()
        .map(|n| bin.join(n))
        .find(|p| p.is_file())
        .unwrap_or_else(|| PathBuf::from("python3"))
}

/// 日志文件同时接 stdout 和 stderr；打不开或复制句柄失败就丢弃输出，不 panic
fn log_stdio(root: &Path) -> (Stdio, Stdio) {
    let log = std::fs::OpenOptions::new().create(true).append(true).open(root.join("server.log"));
    match log {
        Ok(f) => match f.try_clone() {
            Ok(f2) => (Stdio::from(f2), Stdio::from(f)),
            Err(_) => (Stdio::null(), Stdio::from(f)),
        },
        Err(_) => (Stdio::null(), Stdio::null()),
    }
}

/// 语音服务没了就补开；刚开就退的，越等越久（最多一分钟）
fn keep_server() {
    let mut quick = 0u32;
    while !LEAVING.load(Ordering::SeqCst) {
        let began = std::time::Instant::now();
        if let Some(mut child) = spawn_server() {
            watch(&mut child);
            SPAWNED_PID.store(0, Ordering::SeqCst);
            quick = if began.elapsed() > Duration::from_secs(60) { 0 } else { (quick + 1).min(6) };
        } else {
            quick = 3; // 别人开着的：隔几秒看一眼就行
        }
        std::thread::sleep(Duration::from_secs(2u64.pow(quick).min(60)));
    }
}

fn spawn_server() -> Option<std::process::Child> {
    if server_up() {
        return None;
    }
    let root = find_root()?;
    let data = data_dir();
    let (out, err) = log_stdio(data.as_deref().unwrap_or(&root));
    let mut cmd = Command::new(find_python(&root));
    cmd.args(["-X", "faulthandler"])
        .arg(root.join("server.py"))
        .current_dir(&root)
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null())
        .stdout(out)
        .stderr(err);
    if let Some(d) = &data {
        cmd.env("AV_GREETED", "1"); // 引导由这边开成自己的窗口，不用服务再去开浏览器
        cmd.env("AV_DATA_DIR", d).env("PYTHONDONTWRITEBYTECODE", "1").env("PYTHONNOUSERSITE", "1");
        cmd.env_remove("PYTHONHOME").env_remove("PYTHONPATH");
    }
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    // 独立进程组：退出时可以按组结束服务及其子进程，终端的 Ctrl+C 也不会直接打到它
    #[cfg(unix)]
    cmd.process_group(0);
    let child = cmd.spawn().ok()?;
    SPAWNED_PID.store(child.id(), Ordering::SeqCst);
    Some(child)
}

#[cfg(windows)]
fn kill_server(pid: u32) {
    // venv 的 python.exe 是启动器，真正的解释器、大脑都在它下面，要一起结束。
    // 不能连整棵进程树：用语音打开的记事本、浏览器也挂在树上，会跟着没掉，没存的字就丢了
    let all = processes();
    let mut ours = vec![pid];
    let mut i = 0;
    while i < ours.len() {
        for (id, parent, name) in &all {
            if *parent == ours[i] && name.eq_ignore_ascii_case("python.exe") && !ours.contains(id) {
                ours.push(*id);
            }
        }
        i += 1;
    }
    let mut cmd = Command::new("taskkill");
    for id in &ours {
        cmd.args(["/PID", &id.to_string()]);
    }
    let _ = cmd.arg("/F").creation_flags(CREATE_NO_WINDOW).status();
}

#[cfg(windows)]
#[repr(C)]
struct ProcessEntry {
    size: u32,
    usage: u32,
    pid: u32,
    heap: usize,
    module: u32,
    threads: u32,
    parent: u32,
    priority: i32,
    flags: u32,
    exe: [u16; 260],
}

#[cfg(windows)]
#[link(name = "kernel32")]
extern "system" {
    fn CreateToolhelp32Snapshot(flags: u32, pid: u32) -> isize;
    fn Process32FirstW(snapshot: isize, entry: *mut ProcessEntry) -> i32;
    fn Process32NextW(snapshot: isize, entry: *mut ProcessEntry) -> i32;
    fn CloseHandle(handle: isize) -> i32;
}

/// 现在开着的进程：（自己的号，谁开的它，文件名）
#[cfg(windows)]
fn processes() -> Vec<(u32, u32, String)> {
    let mut out = Vec::new();
    // SAFETY: ProcessEntry 和系统的 PROCESSENTRY32W 布局一致，全零是合法初值；句柄用完就关
    unsafe {
        let snap = CreateToolhelp32Snapshot(2, 0);
        if snap == -1 {
            return out;
        }
        let mut e: ProcessEntry = std::mem::zeroed();
        e.size = std::mem::size_of::<ProcessEntry>() as u32;
        let mut more = Process32FirstW(snap, &mut e);
        while more != 0 {
            let end = e.exe.iter().position(|c| *c == 0).unwrap_or(e.exe.len());
            out.push((e.pid, e.parent, String::from_utf16_lossy(&e.exe[..end])));
            more = Process32NextW(snap, &mut e);
        }
        CloseHandle(snap);
    }
    out
}

#[cfg(unix)]
fn kill_server(pid: u32) {
    // spawn 时 process_group(0)，进程组号就是 pid：先按组结束，失败再只结束该进程
    let group = Command::new("kill")
        .args(["-TERM", &format!("-{pid}")])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    if !matches!(group, Ok(s) if s.success()) {
        let _ = Command::new("kill")
            .args(["-TERM", &pid.to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

fn stop_spawned_server() {
    LEAVING.store(true, Ordering::SeqCst);
    let pid = SPAWNED_PID.swap(0, Ordering::SeqCst);
    if pid != 0 {
        kill_server(pid);
    }
}

#[cfg(windows)]
#[link(name = "user32")]
extern "system" {
    fn SetWindowPos(hwnd: isize, after: isize, x: i32, y: i32, w: i32, h: i32, flags: u32) -> i32;
    fn GetAsyncKeyState(key: i32) -> i16;
}

/// 位置和大小一次改好（物理像素）：分两次改，光球会跳一下
#[tauri::command]
fn place(window: WebviewWindow, x: i32, y: i32, w: u32, h: u32) -> Result<(), String> {
    #[cfg(windows)]
    {
        const NO_ZORDER_NO_ACTIVATE: u32 = 0x0004 | 0x0010;
        let hwnd = window.hwnd().map_err(|e| e.to_string())?.0 as isize;
        // SAFETY: 句柄来自本进程自己的窗口，参数都是普通整数
        if unsafe { SetWindowPos(hwnd, 0, x, y, w as i32, h as i32, NO_ZORDER_NO_ACTIVATE) } == 0 {
            return Err("SetWindowPos 失败".into());
        }
        Ok(())
    }
    #[cfg(target_os = "macos")]
    {
        mac::place(&window, x, y, w, h)
    }
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        window.set_size(tauri::PhysicalSize::new(w, h)).map_err(|e| e.to_string())?;
        window.set_position(tauri::PhysicalPosition::new(x, y)).map_err(|e| e.to_string())?;
        #[cfg(target_os = "linux")]
        glass_linux::move_to(&window, x, y);
        Ok(())
    }
}

/// 展开时在底下铺系统的玻璃，收起时撤掉。返回铺上的是哪种："mac"、"win"、"blur"、"solid"；空的是没有，界面自己画
#[tauri::command]
fn glass(window: WebviewWindow, on: bool) -> &'static str {
    #[cfg(target_os = "macos")]
    return if mac::glass(&window, on) { "mac" } else { "" };
    #[cfg(windows)]
    return glass_win::set(&window, on);
    #[cfg(target_os = "linux")]
    return glass_linux::set(&window, on);
    #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
    return "";
}

/// 鼠标是不是还在窗口上；按着左键（正在拖动、缩放）也算在
#[tauri::command]
fn pointer_inside(window: WebviewWindow) -> Result<bool, String> {
    #[cfg(windows)]
    // SAFETY: 只读按键状态
    if unsafe { GetAsyncKeyState(0x01) } < 0 && window.is_focused().unwrap_or(false) {
        return Ok(true);
    }
    #[cfg(target_os = "macos")]
    if mac::sizing(&window) {
        return Ok(true);
    }
    let c = window.cursor_position().map_err(|e| e.to_string())?;
    let p = window.outer_position().map_err(|e| e.to_string())?;
    let s = window.outer_size().map_err(|e| e.to_string())?;
    let (dx, dy) = (c.x - f64::from(p.x), c.y - f64::from(p.y));
    Ok(dx >= 0.0 && dy >= 0.0 && dx < f64::from(s.width) && dy < f64::from(s.height))
}

#[cfg(windows)]
#[link(name = "user32")]
extern "system" {
    fn MessageBoxW(hwnd: isize, text: *const u16, title: *const u16, kind: u32) -> i32;
}

/// 少了微软的 WebView2，一个窗口都画不出来：说清楚，再打开微软的下载页。不说的话，双击完什么都不发生
#[cfg(windows)]
fn need_webview() -> bool {
    if tauri::webview_version().is_ok() {
        return false;
    }
    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
    let (text, title) = (wide("这台电脑少一个微软的组件（WebView2），CangjieVoice 的窗口画不出来。\n\n点“确定”，会打开微软的下载页。装好它，再打开 CangjieVoice。"), wide("CangjieVoice"));
    // SAFETY: 两个字符串都以 0 结尾，调用期间一直活着；1 = 确定和取消
    if unsafe { MessageBoxW(0, text.as_ptr(), title.as_ptr(), 0x40 | 1) } == 1 {
        let _ = Command::new("explorer.exe").arg("https://developer.microsoft.com/microsoft-edge/webview2/").status();
    }
    true
}

fn main() {
    #[cfg(windows)]
    if need_webview() {
        return;
    }
    #[cfg(target_os = "linux")]
    glass_linux::wait_for_desktop();
    let app = tauri::Builder::default()
        // 全机只跑一份：再次启动时只把已有窗口调到前面
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            #[cfg(any(windows, target_os = "macos"))]
            shell::reopen(app);
            #[cfg(target_os = "linux")]
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
                let _ = w.emit("tray", "reopen"); // 圆环可能藏着：露出来多待几秒，好点它
            }
            #[cfg(target_os = "linux")]
            pages::reopen(app);
        }))
        .invoke_handler(tauri::generate_handler![
            place,
            pointer_inside,
            glass,
            #[cfg(target_os = "macos")]
            mac::appear,
            #[cfg(target_os = "macos")]
            mac::vanish,
            #[cfg(windows)]
            glass_win::appear,
            #[cfg(windows)]
            glass_win::vanish,
            #[cfg(target_os = "linux")]
            glass_linux::appear,
            #[cfg(target_os = "linux")]
            glass_linux::vanish,
            #[cfg(any(windows, target_os = "macos"))]
            shell::tray_state,
            #[cfg(any(windows, target_os = "macos"))]
            shell::open_page,
            #[cfg(any(windows, target_os = "macos"))]
            shell::close_page,
            #[cfg(target_os = "linux")]
            pages::open_page,
            #[cfg(target_os = "linux")]
            pages::close_page
        ])
        .setup(|_app| {
            #[cfg(target_os = "macos")]
            mac::setup(_app)?;
            #[cfg(windows)]
            shell::setup(_app)?;
            std::thread::spawn(keep_server);
            pages::greet(_app.handle().clone());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("failed to build app");

    app.run(|_h, ev| {
        #[cfg(target_os = "macos")]
        if let RunEvent::Reopen { .. } = ev {
            shell::reopen(_h);
        }
        // 小窗没了就是退出：设置、引导还开着的话，不这样会剩下一个没有小窗的程序
        #[cfg(windows)]
        if let RunEvent::WindowEvent { label, event: tauri::WindowEvent::Destroyed, .. } = &ev {
            if label == "main" {
                _h.exit(0);
            }
        }
        if let RunEvent::Exit = ev {
            stop_spawned_server();
        }
    });
}
