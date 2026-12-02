"""plugin.journal —— 薄 re-export 垫片，指向 ``core.journal``。

保留 ``plugin/journal.py`` 仅为了兼容现有调用方，不复制任何逻辑。
真正实现见 ``core/journal.py``。
"""

from __future__ import annotations

import sys as _sys

from core import journal as _core_module

_sys.modules[__name__] = _core_module
