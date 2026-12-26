# Windows 和 Linux 打包共用的几步（macOS 有自己的 macos/build.sh）。由各自的 build.sh 引入，不单独运行。
#   VERSION=1.2.3 RELEASE_REPO=名字/仓库   正式发布时由 GitHub 填上；自己打包可以不填
PY_VER="3.13.18+20261215"; PY_TAG="20261215"
VERSION="${VERSION:-}"; RELEASE_REPO="${RELEASE_REPO:-}"
[ -z "$VERSION" ] || [[ "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || { echo "版本号要写成 1.2.3 这样"; exit 1; }

# fetch_python 平台名 SHA-256 python可执行文件 → 解开并装好依赖，放在 $CACHE/python
fetch_python() {
  local tgz="${CACHE:?}/python.tar.gz" key
  if ! echo "$2 *$tgz" | sha256sum -c - >/dev/null 2>&1; then
    curl -fL --retry 3 -sS -o "$tgz" "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_TAG/cpython-${PY_VER/+/%2B}-$1-install_only_stripped.tar.gz"
    echo "$2 *$tgz" | sha256sum -c -
  fi
  key="$(cat requirements.txt packaging/stage.sh | sha256sum | cut -c1-16)"      # 依赖没变就用上次装好的
  if [ "$(cat "$CACHE/python/ok" 2>/dev/null)" = "$key" ]; then return; fi
  rm -rf "${CACHE:?}/python"; tar xzf "$tgz" -C "$CACHE"
  "$CACHE/$3" -I -m pip install --no-cache-dir --only-binary :all: --disable-pip-version-check -q -r requirements.txt
  "$CACHE/$3" -I -m pip uninstall -y -q pip
  find "$CACHE/python" -path '*/site-packages/numpy/*' -type d -name tests -prune -exec rm -rf {} +      # 它自己的测试，占了一半文件：装得慢，杀毒软件也要一个个查
  echo "$key" > "$CACHE/python/ok"
}

# copy_app 目标文件夹 python可执行文件 → 程序本体，跟 .app 里的一样
copy_app() {
  local to="${1:?}"
  mkdir -p "$to/app" "$to/attention_data"
  cp ./*.py LICENSE "$to/"; rm -f "$to/bench.py" "$to/install.py"
  cp -R desktop assets "$to/"; cp -R app/ui "$to/app/ui"; cp attention_data/model.json attention_data/video.json attention_data/openers.json "$to/attention_data/"
  if [ -n "$VERSION" ] && [ -n "$RELEASE_REPO" ]; then printf '{"version": "%s", "repo": "%s"}\n' "$VERSION" "$RELEASE_REPO" > "$to/release.json"; fi
  find "$to" -name '*.pyc' -type f -delete
  "$2" -I -m compileall -q --invalidation-mode unchecked-hash "$to" >/dev/null
}
