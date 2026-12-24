"""把“下载哪一个”放到发布说明最前面，已经有的换成新的：python release_notes.py 现在的说明 名字/仓库 标签"""
import re
import sys
from pathlib import Path


def join(body: str, guide: str, repo: str, tag: str) -> str:
    rest = re.sub(r"<!-- install -->.*?<!-- /install -->", "", body, flags=re.S).strip()
    return guide.replace("{REPO}", repo).replace("{TAG}", tag).strip() + ("\n\n" + rest if rest else "") + "\n"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(join(Path(sys.argv[1]).read_text("utf-8"), Path(__file__).with_name("release-notes.md").read_text("utf-8"), *sys.argv[2:4]), end="")
