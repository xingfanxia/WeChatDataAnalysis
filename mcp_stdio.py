#!/usr/bin/env python3
"""MCP server over stdio (fork). See docs/fork/agent-access.md.

    uv run --directory <this repo> --no-sync python mcp_stdio.py
"""

import sys
from pathlib import Path

# Like main.py: run this checkout's src/, not the copy `uv sync --no-editable`
# froze into site-packages.
SRC_DIR = Path(__file__).resolve().parent / "src"
if SRC_DIR.is_dir():
    if str(SRC_DIR) in sys.path:
        sys.path.remove(str(SRC_DIR))
    sys.path.insert(0, str(SRC_DIR))

from wechat_decrypt_tool.agent_api.stdio import main  # noqa: E402

if __name__ == "__main__":
    main()
