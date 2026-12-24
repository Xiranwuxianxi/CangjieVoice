"""装好之后真的打开一次，再真的更新一次：

    python packaging/smoke.py old 程序文件夹              # 把装好的这份改成“0.0.0 版”，更新时改问本机这个假的 GitHub
    python packaging/smoke.py run 程序路径 安装包 版本号    # 照新用户走一遍：断网时打开、网好了接着下、又点一次图标，等语音模型载入，再点更新
    python packaging/smoke.py gone 程序文件夹 数据文件夹    # 卸载以后：程序没了，设置和语音模型还在

“断网”是本机一个假的下载站装出来的，不真的动网络，所以这几步不看网速快慢。

只在 GitHub 打包时用（会改掉装好的软件，别在自己电脑上跑）。不用麦克风，也不接大模型。"""
import atexit
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8765"


def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=5) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def wait(what, path, good, limit, app):
    t0 = time.time()
    while time.time() - t0 < limit:
        d = get(path)
        if d is not None and good(d):
            print(f"{what}：{time.time() - t0:.0f} 秒", flush=True)
            return d
        if app is not None and app.poll() is not None:
            sys.exit(f"{what}：程序自己退出了，返回码 {app.returncode}")
        time.sleep(1)
    sys.exit(f"{what}：等了 {limit} 秒没等到，最后一次是 {get(path)}")


def make_old(folder):
    """新装的就是最新版，没得更新：改旧一点。.pyc 不看源码改没改过，要一起删掉。"""
    src = (folder / "updates.py").read_text("utf-8")
    real = "urllib.request.Request(url,"
    assert src.count(real) == 1
    (folder / "updates.py").write_text(src.replace(real, 'urllib.request.Request("http://127.0.0.1:8799/" + url.rsplit("/", 1)[1],'), "utf-8")
    for p in (folder / "__pycache__").glob("updates.*.pyc"):
        p.unlink()
    (folder / "release.json").write_text('{"version": "0.0.0", "repo": "test/CangjieVoice"}', "utf-8")
    (folder / "old-copy").write_text("旧的")


def fake_github(package, version):
    data = package.read_bytes()
    asset = {"name": package.name, "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
             "browser_download_url": f"https://github.com/test/CangjieVoice/releases/download/v{version}/{package.name}"}
    answer = json.dumps({"tag_name": f"v{version}", "draft": False, "prerelease": False, "body": "", "assets": [asset]}).encode()

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = answer if self.path == "/latest" else data
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 8799), Page)
    threading.Thread(target=web.serve_forever, daemon=True).start()


class Downloads:
    """假的模型下载站：先当断网，说一声“网好了”才把人指到真的发布页去。"""

    REAL = "https://github.com/k2-fsa/sherpa-onnx/releases/download"

    def __init__(self):
        self.up, me = False, self

        class Page(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                self.send_response(302 if me.up else 503)
                self.send_header("Content-Length", "0")
                if me.up:
                    self.send_header("Location", me.REAL + self.path)
                self.end_headers()

        web = http.server.ThreadingHTTPServer(("127.0.0.1", 8798), Page)
        threading.Thread(target=web.serve_forever, daemon=True).start()


def guide_window():
    """引导窗口在不在屏幕上。macOS 上要权限才看得到别人的窗口标题，不查。"""
    if sys.platform == "darwin":
        return True
    if sys.platform != "win32":
        return subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "欢迎使用"], capture_output=True, check=False).returncode == 0
    import ctypes
    from ctypes import wintypes
    user, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(h, _):
        name = ctypes.create_unicode_buffer(200)
        user.GetWindowTextW(h, name, 200)
        if user.IsWindowVisible(h) and "欢迎使用" in name.value:
            found.append(name.value)
        return True

    user.EnumWindows(look, 0)
    return bool(found)


def until(what, good, limit):
    t0 = time.time()
    while not good():
        if time.time() - t0 > limit:
            sys.exit(f"{what}：等了 {limit} 秒没等到")
        time.sleep(0.3)
    print(f"{what}：{time.time() - t0:.0f} 秒", flush=True)


def post(path, body):
    ask = urllib.request.Request(BASE + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(ask, timeout=300) as r:
            return json.loads(r.read())
    except OSError:      # 正在换，服务已经退了
        return None


def close():
    """测完把它关掉，不然这一步一直不结束。"""
    for cmd in ([["taskkill", "/F", "/T", "/IM", "CangjieVoice.exe"]] if sys.platform == "win32" else [["pkill", "-x", "cangjievoice"], ["pkill", "-f", "app/server.py"]]):
        subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def kept(data, mark=False):
    """登记过的声音：更新、卸载都不许动。mark：先放一个文件当记号。"""
    f = data / "voices" / "keep.txt"
    if mark:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("留着", "utf-8")
    elif not f.is_file():
        sys.exit("登记过的声音没留住，没问过人")


if sys.argv[1] == "old":
    make_old(Path(sys.argv[2]))
    sys.exit()
if sys.argv[1] == "gone":
    app, data = Path(sys.argv[2]), Path(sys.argv[3])
    until("程序删干净了", lambda: not (app / "app" / "server.py").exists() and not (app / "python").exists(), 60)
    if not any((data / "models").iterdir()):
        sys.exit("卸载把语音模型也删了，没问过人")
    kept(data)
    print("设置、登记过的声音和语音模型还在")
    sys.exit()
if get("/state") is not None:
    sys.exit("8765 端口已经有服务在跑，测不出来")
exe, package, version = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
inside = exe.resolve().parent.parent / "Resources" / "app" if sys.platform == "darwin" else exe.resolve().parent / "app"
assert (inside / "old-copy").is_file()
fake_github(package, version)
atexit.register(close)
site = Downloads()
quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
app = subprocess.Popen([str(exe)], env={**os.environ, "AV_MODEL_BASE": "http://127.0.0.1:8798"}, **quiet)
until("引导窗口出来了", guide_window, 90)
data = Path(wait("服务起来了", "/api/setup", lambda d: "folder" in d["models"], 90, app)["models"]["folder"]).parent
print("断网时说的是：", wait("说清楚了卡在哪", "/api/setup", lambda d: d["models"]["error"], 180, app)["models"]["error"])
again = subprocess.Popen([str(exe)], **quiet)      # 没反应就又点了一次图标
try:
    again.wait(60)
except subprocess.TimeoutExpired:
    sys.exit("开着的时候又点一次图标，开出了第二份")
if app.poll() is not None or get("/api/setup") is None:
    sys.exit("又点一次图标，把开着的那份弄没了")
site.up = True
post("/api/setup", {"action": "download"})
wait("语音模型下好了", "/api/setup", lambda d: d["models"]["ready"], 600, app)
print(wait("语音服务就绪", "/health", lambda d: d.get("ok"), 180, app))
wait("没点什么，自己就准备好了", "/state", lambda d: d.get("state") not in (None, "setup") and not d.get("muted"), 60, app)
print("状态", get("/state"))
kept(data, mark=True)

post("/api/update", {"action": "check"})
print("更新前", wait("新版本下载好了", "/api/update", lambda d: d["ready"] or d["error"], 300, app))
print("点了更新", post("/api/update", {"action": "install"}))
t0 = time.time()


def swapped():
    """新的 updates.py 不会去问本机这个假 GitHub。不看 old-copy 还在不在：Linux 装新包时，不是包里带来的文件不删。"""
    try:
        return "127.0.0.1:8799" not in (inside / "updates.py").read_text("utf-8") and (inside / "server.py").is_file()
    except OSError:
        return False


while not swapped():
    if time.time() - t0 > 300:
        sys.exit(f"五分钟了还没换上，更新页上写的是 {get('/api/update')}")
    time.sleep(1)
print(f"新的换上了：{time.time() - t0:.0f} 秒", flush=True)
print(wait("新版本自己打开了", "/health", lambda d: d.get("ok"), 180, None))
now = get("/api/update")
print("更新后", now)
kept(data)
if (now or {}).get("version") != version:
    sys.exit(f"换上了，可是版本号不是 {version}")
