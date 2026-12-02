"""dreaming 插件的向后兼容薄垫片（纯 re-export）。

``plugin/`` 保留为向后兼容垫片：对外重导出 ``adapters.native`` 的
``DreamingMemoryProvider`` / ``PROMPT_BLOCK``，并把 ``plugin.<子模块>`` 全部指向
``core.<子模块>``，确保既有调用方零改动兼容。核心业务逻辑一律在 ``core/``，
Hermes 协议翻译在 ``adapters.native``。
"""

from __future__ import annotations

from adapters.native import PROMPT_BLOCK, DreamingMemoryProvider

__all__ = ["DreamingMemoryProvider", "PROMPT_BLOCK"]
