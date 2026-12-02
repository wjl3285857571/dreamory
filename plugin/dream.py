"""plugin.dream —— 薄 re-export 垫片，指向 ``core.dream``。

保留 ``plugin/dream.py`` 仅为了兼容现有调用方（含 ``python -m plugin.dream``
CLI 入口与 cron 脚本的 ``from plugin.dream import dream_prep/…``），不复制任何
逻辑。真正实现见 ``core/dream.py``。
"""

from __future__ import annotations

import sys as _sys

from core import dream as _core_module

_sys.modules[__name__] = _core_module
