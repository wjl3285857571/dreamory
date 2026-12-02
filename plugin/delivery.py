"""plugin.delivery —— 薄 re-export 垫片，指向 ``core.delivery``。

保留 ``plugin/delivery.py`` 仅为了兼容现有调用方，不复制任何逻辑。
真正实现见 ``core/delivery.py``。
"""

from __future__ import annotations

import sys as _sys

from core import delivery as _core_module

_sys.modules[__name__] = _core_module
