"""Dreaming memory provider — Hermes 薄适配层（只做协议翻译，不重复造系统）。

本模块是 Hermes ``MemoryProvider`` 协议到 ``core.*`` 的薄壳翻译：把宿主的
``initialize`` / ``is_available`` / ``get_tool_schemas`` / ``handle_tool_call`` /
``system_prompt_block`` / ``prefetch`` / ``queue_prefetch`` / ``sync_turn`` /
``on_session_end`` / ``on_session_switch`` / ``on_pre_compress`` / ``shutdown``
逐条映射到 ``core.config`` / ``core.storage`` / ``core.delivery`` /
``core.journal`` / ``core.search`` / ``core.strength``，本身不含任何存储格式、
递送策略、记事解析、检索、强度或做梦业务逻辑。

对外行为与抽取前（``plugin/`` 原实现）100% 一致。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

try:
    from agent.memory_provider import MemoryProvider
except ImportError:  # 公开/CI 环境未装 Hermes 宿主时提供最小协议占位基类
    class MemoryProvider:  # type: ignore[no-redef]
        pass

from core import config, delivery, journal, search, storage, strength

# STATIC system-prompt pointer text (rebuilt only at session start and after each
# compression commit). Pure static bytes — no timestamps, no variables, or the
# per-turn byte difference would break the prompt cache.
PROMPT_BLOCK = (
    "## 记忆（dreamory）\n"
    "- 综合（对用户的理解）：<HERMES_HOME>/dreams/SYNTHESIS.md —— 需要判断用户偏好与背景时读\n"
    "- 通气日志（跨会话动态与事实）：<HERMES_HOME>/dreaming/journal.jsonl —— 需要知道别的会话发生了什么时读\n"
    "- 回答前先查记忆再行动。\n"
    + journal.RECORDING_RULES
)


class DreamingMemoryProvider(MemoryProvider):
    """Storage capture (phase 2) + SYNTHESIS prefetch delivery (phase 3).

    No threads of its own — the host runs ``prefetch``/``queue_prefetch`` on
    its own context threads (``spawn_context_thread``); delivery work here is
    synchronous microseconds (local file read + sha256).
    """

    # Opt in to the fail-closed v2 pre-compress checkpoint contract (declaration only;
    # the host-side switch is untouched this phase).
    pre_compress_checkpoint_api_version = 2

    def __init__(self) -> None:
        self._session_id: str = ""
        self._agent_identity: str = ""
        self._home: Optional[Path] = None  # bound from initialize()'s hermes_home
        self._config: dict = {}
        self._unavailable_reason: str = ""
        self._storage: Optional[storage.RawStorage] = None
        self._delivery: Optional[delivery.SynthesisDelivery] = None
        self._journal: Optional[journal.Journal] = None
        self._search: Optional[search.RawSearch] = None
        self._strength: Optional[strength.StrengthLedger] = None

    @property
    def name(self) -> str:
        return "dreamory"

    def is_available(self) -> bool:
        """Config readable/creatable? No network, no threads. Failure reason goes
        into ``unavailable_reason()``."""
        cfg, err = config.load_config()
        if err:
            self._unavailable_reason = err
            self._config = {}
            return False
        self._unavailable_reason = ""
        self._config = cfg
        return True

    def unavailable_reason(self) -> str:
        return self._unavailable_reason

    def initialize(self, session_id: str, **kwargs) -> None:
        """Bind the session; load private config. NO background threads here."""
        self._session_id = session_id
        self._agent_identity = str(kwargs.get("agent_identity") or "")
        home = kwargs.get("hermes_home")
        self._home = Path(home) if home else None
        cfg, err = config.load_config(self._home)
        self._config = cfg if not err else {}
        if self._home is not None:
            try:
                from . import session_map  # 惰性导入，避免 python -m 入口重复加载
                session_map.sync(self._home)  # state.db → dream_sessions.json（只增不删，静默）
            except Exception:
                pass  # 同步失败不阻断会话启动（core 只读 dream_sessions.json 的现状兜底）
        self._storage = storage.RawStorage(self._home or config.hermes_home())
        self._delivery = delivery.SynthesisDelivery(self._home or config.hermes_home())
        self._journal = journal.Journal(self._home or config.hermes_home())
        self._search = search.RawSearch(self._home or config.hermes_home())
        self._strength = strength.StrengthLedger(self._home or config.hermes_home())

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [journal.TOOL_SCHEMA, search.TOOL_SCHEMA]

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs) -> str:
        """``dreaming_record`` → append one journal entry; ``dreaming_search`` →
        read-only 原文检索（命中 journal 条目时记「被用」到旁路强度账）。Always a
        JSON string, never raises."""
        if tool_name == search.TOOL_NAME:
            if self._search is None:
                return f'{{"ok": false, "error": "unknown tool: {tool_name}"}}'
            result = self._search.run(args)
            if result.get("ok") and self._strength is not None:
                hits = [h for h in result.get("results", [])
                        if h.get("kind") in ("journal", "journal_peer")]
                self._strength.record_search_hits(hits)  # 原文检索命中 = 被用
            return json.dumps(result, ensure_ascii=False)
        if self._journal is None:
            return f'{{"ok": false, "error": "unknown tool: {tool_name}"}}'
        return self._journal.handle_tool_call(tool_name, args,
                                              session_id=self._session_id)

    def system_prompt_block(self) -> str:
        return PROMPT_BLOCK

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Per-turn delivery: SYNTHESIS (per the configured strategy) plus the
        cross-session journal increment (independent of the SYNTHESIS decision,
        watermark-based). Returns ``""`` only when BOTH are empty; all failures
        are swallowed inside SynthesisDelivery/Journal."""
        sid = session_id or self._session_id
        parts: list[str] = []
        if self._delivery is not None:
            synth = self._delivery.prefetch(query, session_id=sid, config=self._config)
            if synth:
                parts.append(synth)
                if self._strength is not None:
                    self._strength.record_synth_delivery()  # SYNTHESIS 递送 = 全部条目被用
        if self._journal is not None:
            parts.append(self._journal.deliver(sid, self._config))
        return "\n\n".join(part for part in parts if part)

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        """Warm the delivery cache for the next turn (runs on the host's own
        background thread; synchronous prepare here, no thread spawned)."""
        if self._delivery is None:
            return
        self._delivery.queue_prefetch(query, session_id=session_id or self._session_id,
                                      config=self._config)

    def sync_turn(self, user_content: str, assistant_content: str, *,
                  session_id: str = "", messages: Optional[list[dict[str, Any]]] = None,
                  turn_author: Optional[dict[str, Any]] = None) -> None:
        """Append the full turn (user + assistant, untruncated) to
        ``<home>/dreaming/raw/<session>.jsonl``. Failures are swallowed inside
        RawStorage (dev.log only) and never reach the conversation turn."""
        if self._storage is not None:
            self._storage.record_turn(
                session_id or self._session_id, user_content, assistant_content,
                turn_author=turn_author, messages=messages,
            )

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        """Append the idempotent ``session_end`` line to the current session's
        file, plus the mechanical journal entry (turn count + time only)."""
        turns = None
        if self._storage is not None:
            turns = self._storage.record_session_end(self._session_id)
        if self._journal is not None:
            self._journal.record_session_end(self._session_id, turns)

    def on_session_switch(self, new_session_id: str, *, parent_session_id: str = "",
                          reset: bool = False, rewound: bool = False, **kwargs) -> None:
        """Rebind per-session raw capture to ``new_session_id`` (host really
        calls this via memory_manager with ``reset=True`` and ``reason=...``;
        ``reason`` lands in ``**kwargs``). ``rewound`` keeps appending to the
        same file without rollback or truncation."""
        self._session_id = new_session_id
        if self._storage is not None:
            self._storage.on_switch(new_session_id, reset=reset, rewound=rewound)

    def on_pre_compress(self, messages: list[dict[str, Any]]) -> str:
        return ""  # no pre-compress extraction in this phase; str return per v2 contract

    def shutdown(self) -> None:
        pass  # nothing to flush in phase 2 (writes are synchronous, append-only)
