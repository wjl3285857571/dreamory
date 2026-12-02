"""plugin.config —— 薄 re-export 垫片，指向 ``core.config``。

保留 ``plugin/config.py`` 仅为了兼容现有调用方（``from plugin import config``
等）与生产软链，不复制任何逻辑。真正实现见 ``core/config.py``。
"""

from __future__ import annotations

import sys as _sys

from core import config as _core_module

_sys.modules[__name__] = _core_module
