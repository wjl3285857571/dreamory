"""dreaming hooks 适配层（薄壳：只做 Claude Code 钩子协议翻译，业务逻辑全部委托 ``core.*``）。

首发两个钩子事件：

- ``SessionStart`` — 开场递送综合稿 + 跨会话通气日志增量（stdout 进上下文）
- ``Stop``（SessionStop）— 结束捕获原文落盘 + 机械 ``session_end``（幂等去重）

安装/卸载见 ``adapters/hooks/install.py``（或 ``python -m adapters.hooks.install``）；
用法与能力降级见 ``adapters/hooks/README.md``。
"""

from __future__ import annotations

from .hooks import (
    EVENT_SESSION_START,
    EVENT_STOP,
    extract_turns,
    main,
    resolve_home,
    run_hook,
    session_start,
    stop,
)
from .install import (
    COMMAND_MARKER,
    build_command,
    install,
    uninstall,
)

__all__ = [
    "EVENT_SESSION_START", "EVENT_STOP",
    "extract_turns", "main", "resolve_home", "run_hook",
    "session_start", "stop",
    "COMMAND_MARKER", "build_command", "install", "uninstall",
]
