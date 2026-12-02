"""dreaming MCP 适配层（薄壳：只做 MCP 协议翻译，业务逻辑全部委托 ``core.*``）。"""

from __future__ import annotations

from .server import (SERVER_NAME, SERVER_VERSION, SYNTHESIS_URI, JOURNAL_URI,
                     DreamingMCPServer, main, resolve_home)

__all__ = [
    "SERVER_NAME", "SERVER_VERSION", "SYNTHESIS_URI", "JOURNAL_URI",
    "DreamingMCPServer", "main", "resolve_home",
]
