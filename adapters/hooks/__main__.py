"""``python -m adapters.hooks`` / ``python adapters/hooks/__main__.py`` 入口：跑一个钩子。

从 stdin 读 Claude Code 钩子 JSON，按 ``hook_event_name`` 分发到 SessionStart / Stop，
结果写到 stdout（SessionStart 的递送文本会被 Claude Code 加入上下文）。
"""

from __future__ import annotations

import os
import sys

# 无论从哪运行、cwd 在哪，都把仓库根加入 sys.path，使 core / adapters.hooks 可导入。
# （Claude Code 以 shell 命令拉起本脚本时，cwd 是项目目录，并非本仓库。）
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from adapters.hooks.hooks import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
