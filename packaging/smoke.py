"""装好之后真的打开一次，看它能不能用：python packaging/smoke.py 程序路径

悬浮窗要能拉起语音服务，第一次用的引导要给得出来，语音模型要能自动下好、载入。只在 GitHub 打包时用，不用麦克风，也不接大模型。"""
import json
import subprocess
import sys
import time
import urllib.request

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
        if app.poll() is not None:
            sys.exit(f"{what}：程序自己退出了，返回码 {app.returncode}")
        time.sleep(1)
    sys.exit(f"{what}：等了 {limit} 秒没等到，最后一次是 {get(path)}")


if get("/state") is not None:
    sys.exit("8765 端口已经有服务在跑，测不出来")
app = subprocess.Popen([sys.argv[1]])
wait("服务起来了", "/api/setup", lambda d: "models" in d, 60, app)
wait("语音模型下好了", "/api/setup", lambda d: d["models"]["ready"], 600, app)
print(wait("语音服务就绪", "/health", lambda d: d.get("ok"), 180, app))
print("状态", get("/state"))
