"""plugin.storage —— 薄 re-export 垫片，指向 ``core.storage``。

保留 ``plugin/storage.py`` 仅为了兼容现有调用方，不复制任何逻辑。
真正实现见 ``core/storage.py``。
"""

from __future__ import annotations

import sys as _sys

from core import storage as _core_module

_sys.modules[__name__] = _core_module
