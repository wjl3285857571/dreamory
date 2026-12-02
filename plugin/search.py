"""plugin.search —— 薄 re-export 垫片，指向 ``core.search``。

保留 ``plugin/search.py`` 仅为了兼容现有调用方，不复制任何逻辑。
真正实现见 ``core/search.py``。
"""

from __future__ import annotations

import sys as _sys

from core import search as _core_module

_sys.modules[__name__] = _core_module
