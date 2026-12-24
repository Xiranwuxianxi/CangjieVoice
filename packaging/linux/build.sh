#!/bin/bash
# 打包 Linux 版（.deb，Debian / Ubuntu，x86_64）：./packaging/linux/build.sh [输出目录]
# 需要 Rust 和 libwebkit2gtk-4.1-dev。自带 Python 和依赖；语音模型不打进去，第一次打开时下载。
set -euo pipefail
cd "$(dirname "$0")/../.."
[ "$(uname -m)" = x86_64 ] || { echo "现在只打 x86_64 的包"; exit 1; }
OUT="$(mkdir -p "${1:-dist}" && cd "${1:-dist}" && pwd)"; CACHE="$OUT/.build"; mkdir -p "$CACHE"
. packaging/stage.sh
fetch_python x86_64-unknown-linux-gnu ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7 python/bin/python3

(cd app/src-tauri && cargo build --release --locked)
BIN="${CARGO_TARGET_DIR:-app/src-tauri/target}/release/cangjievoice"

PKG="$CACHE/deb"; DIR="$PKG/usr/lib/cangjievoice"; rm -rf "${CACHE:?}/deb"
mkdir -p "$DIR" "$PKG"/{DEBIAN,usr/bin,usr/share/applications,usr/share/metainfo,usr/share/doc/cangjievoice}
cp "$BIN" "$DIR/"; ln -s ../lib/cangjievoice/cangjievoice "$PKG/usr/bin/cangjievoice"
cp -R "$CACHE/python" "$DIR/python"
# 用不上的不带
(cd "$DIR/python" && rm -rf ./ok ./share ./include ./lib/tcl* ./lib/tk* ./lib/itcl* ./lib/thread* ./lib/libtcl* ./lib/libtk* \
  ./lib/python3.13/idlelib ./lib/python3.13/tkinter ./lib/python3.13/turtledemo ./lib/python3.13/ensurepip ./lib/python3.13/test ./lib/python3.13/lib-dynload/_tkinter*)
"$DIR/python/bin/python3" -I -m compileall -q --invalidation-mode unchecked-hash "$DIR/python/lib/python3.13" >/dev/null || true
copy_app "$DIR/app" "$DIR/python/bin/python3"
cp LICENSE "$PKG/usr/share/doc/cangjievoice/copyright"
for s in 32x32:32x32 128x128:128x128 128x128@2x:256x256; do
  install -Dm644 "app/src-tauri/icons/${s%:*}.png" "$PKG/usr/share/icons/hicolor/${s#*:}/apps/cangjievoice.png"
done
cat > "$PKG/usr/share/applications/cangjievoice.desktop" <<'D'
[Desktop Entry]
Type=Application
Name=CangjieVoice
Comment=Control your computer by talking to it
Comment[zh_CN]=用说话操作电脑
Exec=cangjievoice
Icon=cangjievoice
Categories=Utility;Accessibility;
Keywords=voice;speech;assistant;语音;助手;说话;仓颉;
StartupNotify=true
D
# 软件中心里显示的名字和介绍
cat > "$PKG/usr/share/metainfo/io.github.xiranwuxianxi.CangjieVoice.metainfo.xml" <<D
<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>io.github.xiranwuxianxi.CangjieVoice</id>
  <name>CangjieVoice</name>
  <name xml:lang="zh_CN">CangjieVoice 仓颉</name>
  <summary>Control your computer by talking to it</summary>
  <summary xml:lang="zh_CN">用说话操作电脑</summary>
  <metadata_license>CC0-1.0</metadata_license>
  <project_license>Apache-2.0</project_license>
  <description>
    <p>Say what you want done and it does it. Listening and speaking happen on your own computer. The first launch downloads about 270 MB of speech models and takes you through the setup.</p>
    <p xml:lang="zh_CN">想做什么，直接说，它替你做。听和说都在自己的电脑上完成。第一次打开会下载约 270 MB 的语音模型，再一步一步带你弄好。</p>
  </description>
  <launchable type="desktop-id">cangjievoice.desktop</launchable>
  <url type="homepage">https://github.com/Xiranwuxianxi/CangjieVoice</url>
  <developer id="io.github.xiranwuxianxi"><name>CangjieVoice contributors</name></developer>
  <content_rating type="oars-1.1"/>
  <releases><release version="${VERSION:-0.0.0}" date="$(date -u +%F)"/></releases>
</component>
D
cat > "$PKG/DEBIAN/control" <<D
Package: cangjievoice
Version: ${VERSION:-0.0.0}
Architecture: amd64
Maintainer: CangjieVoice contributors <noreply@github.com>
Installed-Size: $(du -sk "$PKG/usr" | cut -f1)
Depends: libwebkit2gtk-4.1-0, libgtk-3-0, libportaudio2, xdotool, xdg-utils
Recommends: python3-gi, gir1.2-atspi-2.0, wmctrl, x11-utils, pulseaudio-utils, fonts-wqy-microhei | fonts-noto-cjk | fonts-wqy-zenhei | fonts-droid-fallback
Suggests: ydotool, grim, pkexec | policykit-1
Section: utils
Priority: optional
Homepage: https://github.com/Xiranwuxianxi/CangjieVoice
Description: Control your computer by talking to it
 Say what you want done and it does it. Speech recognition and speech
 synthesis run locally. The speech models (about 270 MB) are downloaded on
 first launch.
 .
 用说话操作电脑。听和说都在自己的电脑上完成。第一次打开会下载约 270 MB 的
 语音模型，再一步一步带你弄好。
D
# 正开着的话，换之前先退出（悬浮窗，和它拉起的语音服务）
printf '#!/bin/sh\npkill -x cangjievoice || true\npkill -f "^/usr/lib/cangjievoice/" || true\n' > "$PKG/DEBIAN/prerm"; chmod 755 "$PKG/DEBIAN/prerm"
chmod -R u+rwX,go+rX,go-w "$PKG"
DEB="$OUT/CangjieVoice-Linux-x64.deb"; rm -f "$DEB"
dpkg-deb --build --root-owner-group -Zxz "$PKG" "$DEB" >/dev/null
du -sh "$DIR" "$DEB"; sha256sum "$DEB"
