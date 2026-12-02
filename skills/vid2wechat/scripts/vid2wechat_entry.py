"""Vid2WeChat 便携 Skill 安全入口：锁定 Skill 内部包路径，防止被用户当前目录的同名 src/ 遮蔽。"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
script_str = str(SCRIPT_DIR)

# 强制将 Skill 自身的 scripts/ 目录置于 sys.path 首位，避免 cwd/src 冲突
sys.path = [script_str] + [p for p in sys.path if p != script_str]

from src.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
