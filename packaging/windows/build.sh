#!/bin/bash
# 打包 Windows 版（在 Git Bash 里跑）：./packaging/windows/build.sh [输出目录]
# 需要 Rust、Visual Studio 生成工具和 NSIS。自带 Python 和依赖；语音模型不打进去，第一次打开时下载。
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT="$(mkdir -p "${1:-dist}" && cd "${1:-dist}" && pwd)"; CACHE="$OUT/.build"; mkdir -p "$CACHE"
. packaging/stage.sh
fetch_python x86_64-pc-windows-msvc 8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932 python/python.exe

# C 运行库编进 exe：没装过 Visual C++ 运行库的电脑也打得开
(cd app/src-tauri && RUSTFLAGS="-C target-feature=+crt-static" cargo build --release --locked)
BIN="${CARGO_TARGET_DIR:-app/src-tauri/target}/release/cangjievoice.exe"

DIR="$CACHE/CangjieVoice"; rm -rf "${CACHE:?}/CangjieVoice"; mkdir -p "$DIR"
cp "$BIN" "$DIR/CangjieVoice.exe"; cp app/src-tauri/icons/icon.ico "$DIR/"
cp -R "$CACHE/python" "$DIR/python"
# 用不上的不带
(cd "$DIR/python" && rm -rf ./ok ./include ./libs ./tcl ./Scripts ./share ./Lib/idlelib ./Lib/tkinter ./Lib/turtledemo ./Lib/ensurepip ./Lib/test ./DLLs/_tkinter.pyd ./DLLs/tcl*.dll ./DLLs/tk*.dll)
# 语音识别的库要用 msvcp140 这几个，干净的 Windows 不一定有：微软允许随软件一起发，放在 python.exe 旁边
VS="$("/c/Program Files (x86)/Microsoft Visual Studio/Installer/vswhere.exe" -latest -products '*' -property installationPath | tr -d '\r')"
CRT="$(ls -d "$(cygpath -u "$VS")"/VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT | sort -V | tail -1)"
cp "$CRT"/{msvcp140,msvcp140_1,vcruntime140,vcruntime140_1}.dll "$DIR/python/"
"$DIR/python/python.exe" -I -m compileall -q --invalidation-mode unchecked-hash "$DIR/python/Lib" >/dev/null || true
copy_app "$DIR/app" "$DIR/python/python.exe"

# 少了 WebView2 就画不出窗口：带上微软自己的小安装程序（2 MB，缺了才用），签名是微软的才收
VIEW="$DIR/WebView2Setup.exe"; curl -fL --retry 3 -sS -o "$VIEW" "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
powershell -NoProfile -NonInteractive -Command "\$s = Get-AuthenticodeSignature '$(cygpath -w "$VIEW")'; if (\$s.Status -ne 'Valid' -or \$s.SignerCertificate.Subject -notlike '*O=Microsoft Corporation*') { Write-Host \"WebView2 的签名不对：\$(\$s.Status)\"; exit 1 }"

NSIS="$(command -v makensis || echo "/c/Program Files (x86)/NSIS/makensis.exe")"
EXE="$OUT/CangjieVoice-Windows-x64-setup.exe"; rm -f "$EXE"
MSYS2_ARG_CONV_EXCL='*' "$NSIS" -V2 -INPUTCHARSET UTF8 "-DVERSION=${VERSION:-0.0.0}" "-DSRC=$(cygpath -w "$DIR")" "-DOUT=$(cygpath -w "$EXE")" "-DKB=$(du -sk "$DIR" | cut -f1)" "$(cygpath -w packaging/windows/installer.nsi)"
du -sh "$DIR" "$EXE"; sha256sum "$EXE"
