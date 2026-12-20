// AgentVoice 悬浮窗：置顶小窗 + 拉起本地语音服务（全机只跑一份）
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::net::{SocketAddr, TcpStream};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;

use tauri::{Manager, RunEvent};

const PORT: u16 = 8765;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

static SPAWNED_PID: AtomicU32 = AtomicU32::new(0);

fn addr() -> SocketAddr {
    SocketAddr::from(([127, 0, 0, 1], PORT))
}

fn server_up() -> bool {
    TcpStream::connect_timeout(&addr(), Duration::from_millis(300)).is_ok()
}

/// AGENTVOICE_HOME，或从 exe 所在目录往上找 server.py
fn find_root() -> Option<PathBuf> {
    if let Ok(h) = std::env::var("AGENTVOICE_HOME") {
        return Some(PathBuf::from(h));
    }
    let mut dir = std::env::current_exe().ok()?.parent()?.to_path_buf();
    loop {
        if dir.join("server.py").exists() {
            return Some(dir);
        }
        dir = dir.parent()?.to_path_buf();
    }
}

fn spawn_server() {
    if server_up() {
        return;
    }
    let Some(root) = find_root() else { return };
    let py = root.join(".venv").join("Scripts").join("python.exe");
    let log = std::fs::OpenOptions::new().create(true).append(true).open(root.join("server.log"));
    let (out, err) = match log {
        Ok(f) => (Stdio::from(f.try_clone().unwrap()), Stdio::from(f)),
        Err(_) => (Stdio::null(), Stdio::null()),
    };
    if let Ok(child) = Command::new(py)
        .args(["-X", "faulthandler"])
        .arg(root.join("server.py"))
        .current_dir(&root)
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null())
        .stdout(out)
        .stderr(err)
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
    {
        SPAWNED_PID.store(child.id(), Ordering::SeqCst);
    }
}

fn stop_spawned_server() {
    let pid = SPAWNED_PID.swap(0, Ordering::SeqCst);
    if pid != 0 {
        // venv 的 python.exe 是启动器，真正的解释器是子进程，所以连进程树一起结束
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }
}

fn main() {
    let app = tauri::Builder::default()
        // 全机只跑一份：再次启动时只把已有窗口调到前面
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .setup(|_app| {
            std::thread::spawn(spawn_server);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("failed to build app");

    app.run(|_h, ev| {
        if let RunEvent::Exit = ev {
            stop_spawned_server();
        }
    });
}
