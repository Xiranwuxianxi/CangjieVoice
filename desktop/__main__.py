"""python -m desktop …（见 desktop/cli.py）。"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
