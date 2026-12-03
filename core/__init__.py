"""dreaming 核心记忆能力（宿主无关，零 Hermes 依赖）。

本包承载 dreaming provider 的全部核心业务逻辑，可在脱离 ``hermes-agent``
宿主仓库（无 ``PYTHONPATH`` 指向宿主、不依赖 ``agent.*``）的环境独立导入并
运行核心单测。任何 ``import agent`` / ``from agent`` 的引用都不允许出现在
``core/`` 内。

模块一览：

- ``core.config``   — 私有配置（``<home>/dreaming/config.json``），读写与默认值
- ``core.storage``  — 逐轮 raw 原文捕获（``raw/``、``raw-peer/``）
- ``core.delivery`` — SYNTHESIS 逐轮递送（哈希水位 + 截断策略）
- ``core.journal``  — 跨会话通气日志（``journal.jsonl``）与 ``dreaming_record`` 工具
- ``core.search``   — 醒时原文检索（只读，``dreaming_search`` 工具）
- ``core.strength`` — 记忆强度账（旁路 ``strength.json``）与晋升/降权提名
- ``core.retire``   — 冷热分层判定（关键词抽取 / 退休状态 / 命中打分，只读判定）
- ``core.dream``    — 做梦流水线与关卡（prep / commit / 章节 / 收口）

Hermes 协议翻译（``DreamingMemoryProvider`` / ``PROMPT_BLOCK``）在
``adapters.native``，不在此包内。
"""
