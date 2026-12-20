"""把 agent-voice skill 安装到本机各个 agent 的 skills 目录（只装到已存在的 agent）。

  python install_skill.py            # 安装/更新
  python install_skill.py --remove   # 卸载
  python install_skill.py --list     # 只看会装到哪里

skill 里只有说明和命令入口；语音引擎和模型留在本目录，只有一份。
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "skill" / "agent-voice"
HOME = Path.home()

# agent 名 → (判断已安装的目录, skills 目录)
TARGETS = {
    "Claude Code": (HOME / ".claude", HOME / ".claude" / "skills"),
    "pi": (HOME / ".pi" / "agent", HOME / ".pi" / "agent" / "skills"),
    "opencode": (HOME / ".config" / "opencode", HOME / ".config" / "opencode" / "skills"),
    "Codex": (HOME / ".codex", HOME / ".codex" / "skills"),
    "Gemini CLI": (HOME / ".gemini", HOME / ".gemini" / "skills"),
}


def main():
    remove, only_list = "--remove" in sys.argv, "--list" in sys.argv
    text = (SRC / "SKILL.md").read_text("utf-8")
    text = text.replace("{{AV_SH}}", (ROOT / "av").as_posix()).replace("{{AV_CMD}}", str(ROOT / "av.cmd"))
    for name, (home, skills) in TARGETS.items():
        dst = skills / "agent-voice"
        if not home.exists():
            print(f"跳过 {name}：未安装（{home} 不存在）")
            continue
        if only_list:
            print(f"{name}: {dst}{'（已安装）' if dst.exists() else ''}")
        elif remove:
            if dst.exists():
                shutil.rmtree(dst)
                print(f"已从 {name} 卸载：{dst}")
        else:
            dst.mkdir(parents=True, exist_ok=True)
            (dst / "SKILL.md").write_text(text, "utf-8")
            print(f"已安装到 {name}：{dst}")


if __name__ == "__main__":
    main()
