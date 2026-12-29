"""``python -m adapters.mcp`` 入口。"""

from __future__ import annotations

import sys

if not __package__:
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from adapters.mcp.server import main

if __name__ == "__main__":
    sys.exit(main())
