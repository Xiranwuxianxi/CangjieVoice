#!/bin/bash
# 打包 macOS 版：./packaging/macos/build.sh [输出目录]
# 需要 Rust（cargo）和 Xcode 命令行工具。自带的 Python 和依赖都装进 .app；语音模型不打进去，第一次打开时下载。
# 没有苹果开发者证书，默认只做本机临时签名（ad-hoc），第一次打开要用户自己放行。
#   VERSION=1.2.3 RELEASE_REPO=名字/仓库   正式发布时由 GitHub 填上：软件据此检查新版本。自己打包不填，就不会自动更新
#   SIGN_IDENTITY=证书名                   用固定的证书签（自己做的也行）：以后更新不用重新允许权限
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT="$PWD"; OUT="$(mkdir -p "${1:-dist}" && cd "${1:-dist}" && pwd)"; CACHE="$OUT/.build"; mkdir -p "$CACHE"     # 中间产物藏起来，外面只留一个安装包
PY_VER="3.13.18+20261215"; PY_TAG="20261215"
PY_SHA="d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8"
PY_TGZ="$CACHE/python.tar.gz"
VERSION="${VERSION:-}"; RELEASE_REPO="${RELEASE_REPO:-}"; SIGN="${SIGN_IDENTITY:--}"
[ -z "$VERSION" ] || [[ "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || { echo "版本号要写成 1.2.3 这样"; exit 1; }
[ "$(uname -m)" = arm64 ] || { echo "现在只打苹果芯片的包"; exit 1; }

if ! echo "$PY_SHA  $PY_TGZ" | shasum -a 256 -c - >/dev/null 2>&1; then
  curl -fL --retry 3 -o "$PY_TGZ" "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_TAG/cpython-${PY_VER/+/%2B}-aarch64-apple-darwin-install_only_stripped.tar.gz"
  echo "$PY_SHA  $PY_TGZ" | shasum -a 256 -c -
fi
# 依赖没变就用上次装好的
KEY="$(cat requirements.txt "$0" | shasum -a 256 | cut -c1-16)"
if [ ! -f "$CACHE/python-$KEY/ok" ]; then
  rm -rf "$CACHE"/python-*; mkdir -p "$CACHE/python-$KEY"
  tar xzf "$PY_TGZ" -C "$CACHE/python-$KEY"
  P="$CACHE/python-$KEY/python"
  "$P/bin/python3" -I -m pip install --no-cache-dir --only-binary :all: --disable-pip-version-check -q -r requirements.txt
  "$P/bin/python3" -I -m pip uninstall -y -q pip
  rm -rf "$P"/lib/python3.13/{idlelib,tkinter,turtledemo,ensurepip,test,lib2to3} "$P"/lib/{tcl*,tk*,itcl*,thread*,libtcl*,libtk*} "$P"/share "$P"/include "$P"/lib/python3.13/lib-dynload/_tkinter*
  find "$P" -path '*/site-packages/numpy/*' -type d -name tests -prune -exec rm -rf {} +
  find "$P" -name __pycache__ -type d -prune -exec rm -rf {} +
  "$P/bin/python3" -I -m compileall -q --invalidation-mode unchecked-hash "$P/lib/python3.13" >/dev/null || true
  touch "$CACHE/python-$KEY/ok"
fi

(cd app/src-tauri && cargo build --release)
BIN="${CARGO_TARGET_DIR:-$ROOT/app/src-tauri/target}/release/cangjievoice"

APP="$CACHE/CangjieVoice.app"; RES="$APP/Contents/Resources"
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS" "$RES/app/app" "$RES/app/attention_data"
cp "$BIN" "$APP/Contents/MacOS/cangjievoice"
cp packaging/macos/Info.plist "$APP/Contents/Info.plist"; cp app/src-tauri/icons/icon.icns "$RES/icon.icns"
if [ -n "$VERSION" ]; then
  plutil -replace CFBundleShortVersionString -string "$VERSION" "$APP/Contents/Info.plist"; plutil -replace CFBundleVersion -string "$VERSION" "$APP/Contents/Info.plist"
fi
cp -R "$CACHE/python-$KEY/python" "$RES/python"
cp ./*.py LICENSE CHANGES-macOS.md "$RES/app/"; rm -f "$RES/app/bench.py" "$RES/app/install.py"
if [ -n "$VERSION" ] && [ -n "$RELEASE_REPO" ]; then printf '{"version": "%s", "repo": "%s"}\n' "$VERSION" "$RELEASE_REPO" > "$RES/app/release.json"; fi
cp -R desktop assets "$RES/app/"; cp -R app/ui "$RES/app/app/ui"; cp attention_data/model.json attention_data/video.json attention_data/openers.json "$RES/app/attention_data/"
find "$RES/app" -name __pycache__ -type d -prune -exec rm -rf {} +
"$RES/python/bin/python3" -I -m compileall -q --invalidation-mode unchecked-hash "$RES/app" >/dev/null

# 先签里面的库，再签外壳
find "$RES/python" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 | while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q Mach-O; then printf '%s\0' "$f"; fi; done | xargs -0 -n 40 -P 4 codesign --force --sign "$SIGN" 2>/dev/null
codesign --force --sign "$SIGN" "$APP"
codesign --verify --deep --strict "$APP"

# 安装窗口（底图、箭头、图标位置）用 dmgbuild 做，单独装在缓存里，不进软件
if [ ! -x "$CACHE/dmg/bin/dmgbuild" ]; then
  python3 -m venv "$CACHE/dmg"
  "$CACHE/dmg/bin/python3" -m pip install -q --disable-pip-version-check --only-binary :all: "dmgbuild==2.0.0"
fi
DMG="$OUT/CangjieVoice-macOS-arm64.dmg"; rm -f "$DMG"
"$CACHE/dmg/bin/dmgbuild" -s packaging/macos/dmg_settings.py -D app="$APP" -D here="$ROOT/packaging/macos" CangjieVoice "$DMG" >/dev/null
du -sh "$APP" "$DMG"; shasum -a 256 "$DMG"
