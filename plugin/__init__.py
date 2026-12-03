"""dreamory 插件的向后兼容薄垫片（纯 re-export）。

正式安装走 pip（entry point `hermes_agent.memory_providers`）；本目录仅在
「目录插件」这一旧安装方式下被 Hermes 直接导入，故先把仓库根补进 sys.path，
否则 `from adapters.native import …` 会报 No module named 'adapters'。
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent
for _cand in (_ROOT.parent, _ROOT):
    if (_cand / "adapters" / "native" / "__init__.py").is_file():
        if str(_cand) not in sys.path:
            sys.path.insert(0, str(_cand))
        break

from adapters.native import PROMPT_BLOCK, DreamingMemoryProvider

__all__ = ["DreamingMemoryProvider", "PROMPT_BLOCK"]
