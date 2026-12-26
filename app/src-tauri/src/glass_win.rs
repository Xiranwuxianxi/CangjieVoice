//! Windows 的玻璃：系统自带的亚克力毛玻璃，后面的画面真的透过来、是糊的。
//!
//! 用的是 `SetWindowCompositionAttribute`：官方新接口（系统背景材质）在窗口不是当前窗口时会变成一块纯色，
//! 而这个小窗平时恰恰不能抢焦点。小圆球不铺（窗口是方的，铺了会露出四个角），展开了才铺。

use std::ffi::c_void;
use std::sync::atomic::Ordering;
use tauri::{Theme, WebviewWindow};

#[repr(C)]
struct Accent {
    state: u32,
    flags: u32,
    color: u32, // AABBGGRR
    animation: u32,
}
#[repr(C)]
struct Attribute {
    id: u32,
    data: *mut c_void,
    size: usize,
}

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleW(name: *const u16) -> isize;
    fn GetProcAddress(module: isize, name: *const u8) -> *const c_void;
}
#[link(name = "dwmapi")]
extern "system" {
    fn DwmSetWindowAttribute(hwnd: isize, attr: u32, value: *const c_void, size: u32) -> i32;
}
#[link(name = "advapi32")]
extern "system" {
    fn RegGetValueW(key: isize, sub: *const u16, name: *const u16, flags: u32, kind: *mut u32, data: *mut c_void, size: *mut u32) -> i32;
}

#[link(name = "user32")]
extern "system" {
    fn ShowWindow(hwnd: isize, how: i32) -> i32;
}

/// 露出来（最小化了也还原），不抢键盘焦点
#[tauri::command]
pub fn appear(window: WebviewWindow) {
    let main = window.label() == "main";
    if main && super::shell::QUIET.load(Ordering::SeqCst) {
        return;
    }
    const NOACTIVATE: i32 = 4;
    const NOSIZE_NOMOVE_NOACTIVATE: u32 = 0x0001 | 0x0002 | 0x0010;
    if let Ok(h) = window.hwnd().map(|h| h.0 as isize) {
        // SAFETY: 句柄来自本进程自己的窗口；-1 是“一直在最上面”，0 是“放到前面”
        unsafe {
            ShowWindow(h, NOACTIVATE);
            super::SetWindowPos(h, if main { -1 } else { 0 }, 0, 0, 0, 0, NOSIZE_NOMOVE_NOACTIVATE);
        }
    }
}

/// 收起来，不退出
#[tauri::command]
pub fn vanish(window: WebviewWindow) {
    if let Ok(h) = window.hwnd().map(|h| h.0 as isize) {
        // SAFETY: 同上；0 是隐藏
        unsafe { ShowWindow(h, 0) };
    }
}

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}

/// 用户在“个性化 → 颜色”里关了透明效果，就听他的
fn wanted() -> bool {
    const HKCU: isize = 0x8000_0001_u32 as i32 as isize;
    const DWORD: u32 = 0x10;
    let (mut v, mut n) = (1u32, 4u32);
    let (sub, name) = (wide(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"), wide("EnableTransparency"));
    // SAFETY: 缓冲区是本地的 4 字节整数，大小写对；读不到时 v 保持 1
    let rc = unsafe { RegGetValueW(HKCU, sub.as_ptr(), name.as_ptr(), DWORD, std::ptr::null_mut(), (&raw mut v).cast(), &raw mut n) };
    rc != 0 || v != 0
}

/// 铺上 / 撤掉。返回 "win"（Windows 11，圆角）、"win10"（那代系统的毛玻璃切不了圆角，窗口本来也都是直角）或空（没铺）
pub fn set(window: &WebviewWindow, on: bool) -> &'static str {
    let Ok(hwnd) = window.hwnd().map(|h| h.0 as isize) else { return "" };
    let on = on && wanted() && build() >= 17134; // 更老的 Windows 10 没有这种毛玻璃，界面自己画底色
    // SAFETY: 取系统库里的函数地址；签名是公开已久的那一个，取不到就算没有
    let apply = unsafe {
        let p = GetProcAddress(GetModuleHandleW(wide("user32.dll").as_ptr()), c"SetWindowCompositionAttribute".as_ptr().cast());
        if p.is_null() {
            return "";
        }
        std::mem::transmute::<*const c_void, extern "system" fn(isize, *mut Attribute) -> i32>(p)
    };
    const ACRYLIC: u32 = 4;
    let dark = window.theme().is_ok_and(|t| t == Theme::Dark);
    let mut accent = Accent { state: if on { ACRYLIC } else { 0 }, flags: 0, color: if dark { 0x991C_170A } else { 0x99FD_FBF7 }, animation: 0 };
    let mut attr = Attribute { id: 19, data: (&raw mut accent).cast(), size: size_of::<Accent>() };
    let ok = apply(hwnd, &raw mut attr) != 0;
    round(hwnd, on && ok);
    match (on && ok, build() >= 22000) {
        (true, true) => "win",
        (true, false) => "win10",
        _ => "",
    }
}

/// 系统的内部版本号：22000 起是 Windows 11
fn build() -> u32 {
    #[repr(C)]
    struct Info {
        size: u32,
        major: u32,
        minor: u32,
        build: u32,
        rest: [u16; 134],
    }
    #[link(name = "ntdll")]
    extern "system" {
        fn RtlGetVersion(info: *mut Info) -> i32;
    }
    let mut i = Info { size: size_of::<Info>() as u32, major: 0, minor: 0, build: 0, rest: [0; 134] };
    // SAFETY: 结构和系统的 OSVERSIONINFOW 一样大（276 字节），大小写在 size 里
    unsafe { RtlGetVersion(&raw mut i) };
    i.build
}

/// Windows 11 让系统切圆角（边是平滑的）
fn round(hwnd: isize, on: bool) {
    const CORNER: u32 = 33;
    let how: u32 = if on { 2 } else { 1 };
    // SAFETY: 传的是本地 4 字节整数；老系统不认，返回错误，不影响别的
    unsafe { DwmSetWindowAttribute(hwnd, CORNER, (&raw const how).cast(), 4) };
}
