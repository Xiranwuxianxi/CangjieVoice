# dmgbuild 的设置：安装窗口长什么样。app / here 由 build.sh 传进来
import os

app, here = defines["app"], defines["here"]  # noqa: F821
files = [app, os.path.join(here, "安装说明.txt")]
symlinks = {"应用程序": "/Applications"}
icon = os.path.join(app, "Contents/Resources/icon.icns")
icon_locations = {os.path.basename(app): (150, 190), "应用程序": (450, 190), "安装说明.txt": (120, 325)}
background = os.path.join(here, "background.png")
window_rect = ((240, 240), (600, 420))
default_view = "icon-view"
show_toolbar = show_sidebar = show_status_bar = show_tab_view = show_pathbar = False
icon_size, text_size = 104, 13
format, filesystem = "ULFO", "HFS+"
