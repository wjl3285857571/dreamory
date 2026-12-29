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
import os
from pathlib import Path
from typing import Any, Optional

try:
    from agent.memory_provider import MemoryProvider
except ImportError:  # 公开/CI 环境未装 Hermes 宿主时提供最小协议占位基类
    class MemoryProvider:  # type: ignore[no-redef]
        pass

from core import config, delivery, inbox, journal, search, storage, strength
from adapters import health
from adapters.index import Library
from core.memory import FAILURES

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
        self._reader = None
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
        home = os.environ.get("DREAMORY_HOME")
        if home and config.managed(home):
            try:
                return Library(home).profile("hermes")["capture"] == "native"
            except FAILURES:
                self._unavailable_reason = "protected memory unavailable"
                return False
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
        bound = kwargs.get("dreamory_home") or os.environ.get("DREAMORY_HOME")
        self._reader = None
        if kwargs.get("dreamory_home") or bound and config.managed(bound) or self._home and config.managed(self._home):
            self._home = Path(bound or self._home)
            self._reader = Library(self._home).reader("hermes")
            self._storage = self._journal = self._delivery = self._strength = None
            self._search = search.RawSearch(self._home, reader=self._reader)
            health.observe(self._reader, "native")
            return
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
        # MemoryManager 注册工具早于 initialize。只从启动环境识别已明确绑定的原生库。
        home = os.environ.get("DREAMORY_HOME")
        if self._reader is not None or (not self._session_id and home and config.managed(home)
                                        and self.is_available()):
            from adapters.readgate import tool_schemas
            return tool_schemas(session=False)
        return [journal.TOOL_SCHEMA, search.TOOL_SCHEMA]

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs) -> str:
        """``dreaming_record`` → append one journal entry; ``dreaming_search`` →
        read-only 原文检索（命中 journal 条目时记「被用」到旁路强度账）。Always a
        JSON string, never raises."""
        if self._reader is not None:
            if not isinstance(args, dict):
                return json.dumps(dict(ok=False, error="invalid arguments"))
            args = dict(args, session_id=self._session_id)
            if tool_name == journal.TOOL_NAME:
                return json.dumps(inbox.record(self._reader.library, "hermes", args.get("type"), args.get("text"),
                                               session=self._session_id, event_id=args.get("event_id", "")))
            if tool_name == "dreaming_review":
                return json.dumps(self._reader.review(self._session_id, args.get("ref"), args.get("action"),
                                                      args.get("text")), ensure_ascii=False)
        if tool_name == search.TOOL_NAME:
            if self._search is None:
                return f'{{"ok": false, "error": "unknown tool: {tool_name}"}}'
            result = self._search.run(args)
            if self._reader is not None and result.get("ok"):
                health.observe(self._reader, "query")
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
        if self._reader is not None:
            return "Dreamory 仅补充已授权的记忆。引用注明来源，勿把转述当亲历。" + journal.RECORDING_RULES
        return PROMPT_BLOCK

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Per-turn delivery: unified 5-section briefing (index / recent changes /
        DREAM / daily / journal increment). Returns ``""`` when nothing changed."""
        if self._reader is not None:
            health.observe(self._reader, "opening")
            return self._reader.deliver(session_id or self._session_id, query, include_brief=True)
        if self._delivery is None and self._journal is None:
            return ""
        sid = session_id or self._session_id
        home = self._home if self._home is not None else config.hermes_home()
        return delivery.assemble_delivery(
            home,
            sid,
            self._config,
            query=query,
            delivery_obj=self._delivery,
            journal_obj=self._journal,
            strength_obj=self._strength,
        )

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
        if self._reader is not None:
            latest = next((m for m in reversed(messages or []) if isinstance(m, dict) and m.get("id")), {})
            result = inbox.turn(self._reader.library, "hermes", "native", session_id or self._session_id,
                                user_content, assistant_content, event_id=str(latest.get("id", "")))
            if result["ok"] and not result.get("queued"):
                health.observe(self._reader, "capture")
            return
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
