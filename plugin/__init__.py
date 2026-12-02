"""dreaming 插件的向后兼容薄垫片（纯 re-export）。

生产软链 ``~/.hermes/plugins/dreaming -> …/plugin`` 仍在用，本单红线禁止改动
生产软链与生产配置，因此 ``plugin/`` 保留为纯兼容薄垫片：对外重导出
``adapters.hermes`` 的 ``DreamingMemoryProvider`` / ``PROMPT_BLOCK``，并把
``plugin.<子模块>`` 全部指向 ``core.<子模块>``，确保现有调用方与回归测试
零改动通过。核心业务逻辑一律在 ``core/``，Hermes 协议翻译在
``adapters.hermes``。
"""

from __future__ import annotations

from adapters.hermes import PROMPT_BLOCK, DreamingMemoryProvider

__all__ = ["DreamingMemoryProvider", "PROMPT_BLOCK"]
