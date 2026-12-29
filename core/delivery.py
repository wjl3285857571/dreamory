"""SYNTHESIS delivery: deterministic per-turn injection via prefetch.

Contract:
- deliver the full text of ``<workspace>/SYNTHESIS.md`` (workspace from config)
- strategy A ``on_change`` (default): send on first sight of a session, or when
  the SYNTHESIS mtime local date is newer, or when the content hash changed;
  otherwise ``""``. The per-session (date, hash) record is PERSISTED to
  ``<hermes_home>/dreaming/prefetch_state.json`` — ``-z`` oneshot runs are
  separate processes, so in-memory state alone would resend every turn.
- strategy B ``every_turn``: send every turn (still size-guarded), never writes state.
- missing file → ``""`` + dev.log, never raises.
- over ``max_prefetch_chars`` (default 40000) → truncate + trailing marker line,
  never breaching the host's 100000 spill ceiling.

Host reality this module is built around (probed 2026-11-30): every turn the
host calls ``provider.prefetch`` (``agent/memory_manager.py:_prefetch_provider``,
on a ``spawn_context_thread`` with an 8 s timeout and a 4-strikes circuit
breaker); ``queue_prefetch`` is also called for the next turn
(``memory_manager.py:450`` via ``_submit_background``). Therefore ``prefetch``
prefers a fingerprint-checked result
prepared by ``queue_prefetch`` when one is fresh. All work happens synchronously
on the caller's thread — this module spawns no threads at all (the host spawns
the prefetch thread itself via ``spawn_context_thread``).
"""

from __future__ import annotations

import datetime
from . import review, config as home_config
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

SYNTHESIS_FILENAME = "SYNTHESIS.md"
DREAM_FILENAME = "DREAM.md"
STATE_FILENAME = "prefetch_state.json"
DELIVERY_WARNINGS_FILENAME = "delivery_warnings.json"
DEV_LOG_FILENAME = "dev.log"

STRATEGY_INDEX_PLUS_CHANGES = "index_plus_changes"
STRATEGY_ON_CHANGE = "on_change"  # legacy alias → mapped to index_plus_changes
STRATEGY_EVERY_TURN = "every_turn"
DEFAULT_STRATEGY = STRATEGY_INDEX_PLUS_CHANGES
DEFAULT_MAX_PREFETCH_CHARS = 40000
DEFAULT_CHANGES_MAX_CHARS = 6800
RECENT_CHANGES_NIGHTS = 3

CHANGES_HEADER = "## 近期变化条目（最近 3 晚）"
DREAM_HEADER = "## 昨晚反思（DREAM）"

_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")
_INDEX_LINE_RE = re.compile(r"^-\s*\*\*(.+?)\*\*\s*(?:—|--|-)\s*(.+?)\s*$")
_PINNED_SUFFIX_RE = re.compile(r"\s*📌pinned\s*$")


def _base_name(raw_title: str) -> str:
    return _PINNED_SUFFIX_RE.sub("", str(raw_title or "").strip()).strip()


def _sha16(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]


def _extract_index_section(text: str) -> tuple[str, dict[str, str]]:
    """提取 ``## 索引`` 节全文及 ``{条目名: 整行文本}`` 映射；无索引节返回 ``("", {})``。"""
    lines = text.splitlines()
    start = -1
    for i, line in enumerate(lines):
        if line.rstrip() == "## 索引":
            start = i
            break
    if start < 0:
        return "", {}
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if _H2_RE.match(lines[j]) or lines[j].strip() == "---":
            end = j
            break
    block_lines = list(lines[start:end])
    while block_lines and not block_lines[-1].strip():
        block_lines.pop()
    index_map: dict[str, str] = {}
    for ln in block_lines[1:]:
        m = _INDEX_LINE_RE.match(ln.strip())
        if m:
            index_map[_base_name(m.group(1))] = ln.strip()
    return "\n".join(block_lines), index_map


def _extract_entry_map(text: str) -> dict[str, dict[str, str]]:
    """解析综合稿全部 ``###`` 条目 → ``{条目名: {section, full_block, body_hash}}``。"""
    lines = text.splitlines()
    n = len(lines)
    section = ""
    entries: dict[str, dict[str, str]] = {}
    for i, line in enumerate(lines):
        m2 = _H2_RE.match(line)
        if m2:
            section = m2.group(1).strip()
            continue
        m3 = _H3_RE.match(line)
        if not m3:
            continue
        j = i + 1
        while j < n and not (_H2_RE.match(lines[j]) or _H3_RE.match(lines[j])):
            j += 1
        body_lines = list(lines[i + 1:j])
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        name = _base_name(m3.group(1))
        body = "\n".join(body_lines).strip()
        entries[name] = {
            "section": section,
            "full_block": f"### {m3.group(1).strip()}\n{body}" if body else f"### {m3.group(1).strip()}",
            "body_hash": _sha16(body),
        }
    return entries


def _build_changes_section(
    recent_nights: list[dict[str, Any]],
    entry_map: dict[str, dict[str, str]],
    index_map: dict[str, str],
    delivered_entries: dict[str, str],
    changes_limit: int,
) -> tuple[str, dict[str, str]]:
    """按新鲜度由近到远组装最近 3 晚实质变化条目：
    - 条目级同会话去重：本会话已递送且正文哈希未变的条目不重发；
    - 昨晚（最新一晚）全部保全文，绝不砍；
    - 更早夜晚若超 ``changes_max_chars``，超出条目退回索引结论行，并在段尾明示未附条数。
    """
    seen_names: set[str] = set()
    # 按夜晚分组（recent_nights 已按日期倒序：index 0 为最新一晚）
    grouped: list[tuple[str, list[tuple[str, dict[str, str]]]]] = []
    for night in recent_nights:
        dt = str(night.get("date") or "")
        items: list[tuple[str, dict[str, str]]] = []
        for raw_name in night.get("changed") or []:
            nm = _base_name(raw_name)
            if not nm or nm in seen_names or nm not in entry_map:
                continue
            seen_names.add(nm)
            info = entry_map[nm]
            if delivered_entries.get(nm) == info["body_hash"]:
                continue  # 本会话已递过且正文未变 → 跳过
            items.append((nm, info))
        if items:
            grouped.append((dt, items))

    if not grouped:
        return "", {}

    out_parts: list[str] = [CHANGES_HEADER]
    used = len(CHANGES_HEADER)
    newly_delivered: dict[str, str] = {}
    fallback_lines: list[str] = []

    for night_idx, (dt, items) in enumerate(grouped):
        is_latest_night = (night_idx == 0)
        for nm, info in items:
            block = f"<!-- {dt} -->\n{info['full_block']}" if False else info["full_block"]
            add_len = len(block) + 2
            if is_latest_night or used + add_len <= changes_limit:
                out_parts.append(block)
                used += add_len
                newly_delivered[nm] = info["body_hash"]
            else:
                idx_line = index_map.get(nm) or f"- **{nm}** — {info['section']}"
                fallback_lines.append(idx_line)
                # 已向本会话递出索引结论行，记入已送达，避免下一轮重复补发全文
                newly_delivered[nm] = info["body_hash"]

    if fallback_lines:
        out_parts.append(
            "\n".join(fallback_lines)
            + f"\n（另有 {len(fallback_lines)} 条较早变化仅附索引结论，可按需用 dreaming_search 取全文）"
        )
    return "\n\n".join(out_parts), newly_delivered


def _now() -> str:
    """ISO-8601 timestamp with local offset, seconds precision."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _local_date(mtime_epoch: float) -> str:
    """Local calendar date (YYYY-MM-DD) of a file mtime."""
    return datetime.datetime.fromtimestamp(mtime_epoch).strftime("%Y-%m-%d")


def coerce_strategy(value: Any) -> str:
    """``on_change`` 兼容映射至 ``index_plus_changes``；未知值亦回退默认策略。"""
    if value == STRATEGY_EVERY_TURN:
        return STRATEGY_EVERY_TURN
    return STRATEGY_INDEX_PLUS_CHANGES


def _int_config(value: Any, default: int) -> int:
    """Positive-int config read with a default fallback (bad/absent → default)."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def truncate_for_prefetch(text: str, limit: int) -> str:
    """Cap ``text`` at ``limit`` chars, appending one marker line when cut.

    Total length is always ``<= limit + len(marker)``; with the default limit
    (40000) and a ~100-char marker this stays far below the host's 100000
    spill ceiling. ``limit <= 0`` disables truncation (no marker, no cut).
    """
    text = str(text or "")
    if limit <= 0 or len(text) <= limit:
        return text
    marker = (
        f"\n\n[SYNTHESIS 截断标记：原文共 {len(text)} 字符，超过上限 {limit}，"
        f"本次仅递前 {limit} 字符；完整内容以 {SYNTHESIS_FILENAME} 为准]\n"
    )
    return text[:limit] + marker


class SynthesisDelivery:
    """Per-turn SYNTHESIS delivery with the persisted on_change state machine.

    Every public method swallows its own failures (``""`` / no-op + dev.log) and
    never raises into the conversation turn.
    """

    def __init__(self, home: Path | str) -> None:
        dreaming_dir = Path(home) / "dreaming"
        self._dreaming_dir = dreaming_dir
        self._state_path = dreaming_dir / STATE_FILENAME
        self._dev_log = dreaming_dir / DEV_LOG_FILENAME
        self._lock = threading.Lock()  # guards _prepared only; state file I/O is self-consistent
        self._prepared: dict[str, Any] = {}  # session_id -> {"fingerprint": (st_ns, size), "text": str}

    # -- public API (never raises) -------------------------------------------

    def queue_prefetch(self, query: str, *, session_id: str, config: dict) -> None:
        """Warm up: prepare the delivery text for this session in the background.

        Result is cached behind a (mtime_ns, size) fingerprint so a later
        ``prefetch`` reuses it only if the file has not changed since. The
        cached entry is single-use: once ``prefetch`` has returned it, later
        ``prefetch`` calls re-run the authoritative state machine (the entry's
        decision may no longer hold — the state record now exists). State is
        persisted only when ``prefetch`` actually delivers the text.
        """
        if home_config.managed(self._dreaming_dir.parent):
            return
        try:
            text, fingerprint, pending_record = self._prepare(session_id, config)
            with self._lock:
                self._prepared[str(session_id or "")] = {
                    "fingerprint": fingerprint, "text": text,
                    "record": pending_record, "consumed": False,
                }
        except Exception as exc:
            self._log(f"queue_prefetch failed for session {session_id!r}: {exc!r}")

    def prefetch(self, query: str, *, session_id: str, config: dict) -> str:
        """Deliver SYNTHESIS for this turn: full text per the state machine, else ``""``."""
        if home_config.managed(self._dreaming_dir.parent):
            return ""
        try:
            key = str(session_id or "")
            with self._lock:
                cached = self._prepared.get(key)
                if cached is not None and not cached["consumed"]:
                    fingerprint = self._fingerprint(self._synthesis_path(config))
                    if (fingerprint is not None and fingerprint == cached["fingerprint"]
                            and not (self._dreaming_dir.parent / "dreams/reviews.jsonl").exists()
                            and not (self._dreaming_dir.parent / "dreams/changes").exists()):
                        cached["consumed"] = True
                        if cached.get("record") is not None:
                            self._commit_state(key, cached["record"], len(cached["text"]))
                        return cached["text"]
            text, _, pending_record = self._prepare(session_id, config)
            if pending_record is not None:
                self._commit_state(key, pending_record, len(text))
            return text
        except Exception as exc:
            self._log(f"prefetch failed for session {session_id!r}: {exc!r}")
            return ""

    # -- internals ------------------------------------------------------------

    def _synthesis_path(self, config: dict) -> Path:
        workspace = str(config.get("workspace") or "")
        return Path(workspace) / SYNTHESIS_FILENAME if workspace \
            else self._dreaming_dir.parent / "dreams" / SYNTHESIS_FILENAME

    def _fingerprint(self, path: Path) -> Optional[tuple[int, int]]:
        try:
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _dream_path(self, config: dict) -> Path:
        workspace = str(config.get("workspace") or "")
        return Path(workspace) / DREAM_FILENAME if workspace \
            else self._dreaming_dir.parent / "dreams" / DREAM_FILENAME

    def _record_size_warning(self, session_id: str, chars: int, limit: int) -> None:
        """max_prefetch_chars 降级为告警：记录到 dev.log 与 delivery_warnings.json，不截断递送。"""
        msg = f"简报超告警线: {chars} chars > {limit} (session={session_id!r})"
        self._log(msg)
        wpath = self._dreaming_dir / DELIVERY_WARNINGS_FILENAME
        try:
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            items: list[dict[str, Any]] = []
            if wpath.is_file():
                raw = json.loads(wpath.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    items = raw
            items.append({"ts": _now(), "date": _now()[:10], "session_id": session_id,
                          "chars": chars, "limit": limit})
            items = items[-50:]
            tmp = wpath.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, wpath)
        except Exception:
            pass

    def _prepare(self, session_id: str, config: dict) -> tuple[str, Optional[tuple[int, int]], Optional[dict[str, Any]]]:
        """Read + hash + state-machine decision (read-only). Returns (text_to_send, fingerprint, pending_record)."""
        path = self._synthesis_path(config)
        fingerprint = self._fingerprint(path)
        raw_strategy = config.get("prefetch_strategy")
        if raw_strategy == STRATEGY_ON_CHANGE:
            self._log(f"prefetch_strategy=on_change 已兼容映射为 {STRATEGY_INDEX_PLUS_CHANGES}")
        strategy = coerce_strategy(raw_strategy)
        limit = _int_config(config.get("max_prefetch_chars"), DEFAULT_MAX_PREFETCH_CHARS)
        changes_limit = _int_config(config.get("changes_max_chars"), DEFAULT_CHANGES_MAX_CHARS)

        syn_exists = path.is_file()
        raw = ""
        if syn_exists:
            try:
                raw = review.visible(self._dreaming_dir.parent, path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                self._log(f"SYNTHESIS unreadable at {path}: {exc!r}")
                return "", fingerprint, None
        dream_path = self._dream_path(config)
        dream_text = ""
        if dream_path.is_file():
            try:
                dream_text = dream_path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                dream_text = ""

        if not syn_exists and not dream_text:
            self._log(f"SYNTHESIS missing: {path} (returning empty this turn)")
            return "", fingerprint, None

        if strategy == STRATEGY_EVERY_TURN:
            text = truncate_for_prefetch(raw, limit) + self._missed_dream_notice()
            self._log(f"send session={session_id!r} strategy=every_turn chars={len(text)} (no state written)")
            return text, fingerprint, None

        # 新制：index_plus_changes（老稿子无「## 索引」节时平滑降级为全文 on_change）
        record = self._load_state().get(str(session_id or ""))
        if not isinstance(record, dict):
            record = {}
        date = _local_date(fingerprint[0] / 1e9) if fingerprint else ""
        digest = _sha16(raw) if raw else ""
        dream_hash = _sha16(dream_text) if dream_text else ""

        index_block, index_map = _extract_index_section(raw) if raw else ("", {})
        parts: list[str] = []
        delivered_entries = dict(record.get("delivered_entries") or {}) if isinstance(record.get("delivered_entries"), dict) else {}
        changed_anything = False
        new_index_hash = str(record.get("index_hash") or "")
        new_dream_hash = str(record.get("dream_hash") or "")

        if raw and index_block:
            # 1) 索引段（按 index_hash 去重）
            cur_index_hash = _sha16(index_block)
            if cur_index_hash != new_index_hash:
                parts.append(index_block)
                new_index_hash = cur_index_hash
                changed_anything = True

            # 2) 变化条目段（最近 3 晚实质变化 + 条目级去重 + 新鲜度兜底）
            try:
                from .dream import recent_substantive_changes
                recent = recent_substantive_changes(self._dreaming_dir.parent, nights=RECENT_CHANGES_NIGHTS)
            except Exception:
                recent = []
            entry_map = _extract_entry_map(raw)
            changes_block, newly_delivered = _build_changes_section(
                recent, entry_map, index_map, delivered_entries, changes_limit,
            )
            if changes_block:
                parts.append(changes_block)
                delivered_entries.update(newly_delivered)
                changed_anything = True
        elif raw:
            # 老稿子降级路径：无 ## 索引节 → 全文按 on_change 去重，绝不截断
            if not (record.get("date") == date and record.get("hash") == digest):
                parts.append(raw)
                changed_anything = True

        # 3) DREAM.md 段（变化时才递，同会话不重发）
        if dream_text and dream_hash != new_dream_hash:
            parts.append(f"{DREAM_HEADER}\n\n{dream_text}")
            new_dream_hash = dream_hash
            changed_anything = True

        if not changed_anything or not parts:
            self._log(f"skip session={session_id!r} strategy={strategy} date={date} hash={digest} (unchanged)")
            return "", fingerprint, None

        text = "\n\n".join(parts) + self._missed_dream_notice()
        if limit > 0 and len(text) > limit:
            self._record_size_warning(str(session_id or ""), len(text), limit)

        pending_record = {
            "date": date,
            "hash": digest,
            "index_hash": new_index_hash,
            "dream_hash": new_dream_hash,
            "delivered_entries": delivered_entries,
            "sent_at": _now(),
            "reason": "first" if not record else "changed",
        }
        return text, fingerprint, pending_record

    def _missed_dream_notice(self) -> str:
        """若近 7 天有 raw 对话但尚未产出日记，附一行轻量提示；异常静默。"""
        try:
            from .dream import missed_dream_dates
            missed = missed_dream_dates(self._dreaming_dir.parent)
        except Exception:
            return ""
        if not missed:
            return ""
        return (
            f"\n\n> [dreamory 提示] 以下日期有对话原文但尚未完成做梦：{', '.join(missed)}"
            "（可按需用 dream_prep / dream_commit 补跑）"
        )

    def _commit_state(self, session_id: str, pending_record: dict[str, Any], chars: int) -> None:
        reason = pending_record.get("reason", "first")
        record = {
            "date": pending_record["date"],
            "hash": pending_record["hash"],
            "index_hash": pending_record.get("index_hash", ""),
            "dream_hash": pending_record.get("dream_hash", ""),
            "delivered_entries": pending_record.get("delivered_entries") or {},
            "sent_at": pending_record["sent_at"],
        }
        self._write_state(session_id, record)
        self._log(
            f"send session={session_id!r} strategy={STRATEGY_INDEX_PLUS_CHANGES} date={record['date']} "
            f"hash={record['hash']} chars={chars} (reason={reason})"
        )

    # -- state file ------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except FileNotFoundError:
            return {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            self._log(f"prefetch_state.json unreadable, treating as empty: {exc!r}")
            return {}

    def _write_state(self, session_id: str, record: dict[str, Any]) -> None:
        """Merge-write the per-session record; failure only logs (next turn resends)."""
        try:
            state = self._load_state()
            state[str(session_id or "")] = record
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self._state_path)
        except Exception as exc:
            self._log(f"failed to write prefetch_state.json: {exc!r}")

    # -- logging -----------------------------------------------------------------

    def _log(self, message: str) -> None:
        """Best-effort append to dev.log; failure here is silent by design."""
        try:
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            with self._dev_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{_now()} [prefetch] {message}\n")
        except OSError:
            pass


def assemble_delivery(
    home: Path | str,
    session_id: str,
    config: dict,
    *,
    query: str = "",
    delivery_obj: Optional[SynthesisDelivery] = None,
    journal_obj: Optional[Any] = None,
    strength_obj: Optional[Any] = None,
    reader=None,
) -> str:
    """三档递送统一入口（原生 prefetch / MCP / hooks 共用一处组装）：
    顺序固定：索引 / 变化条目 / DREAM / daily 段 / 记事增量。
    """
    if reader is not None:
        return reader.deliver(session_id, query)
    base = Path(home)
    if home_config.managed(base):
        return ""
    d = delivery_obj if delivery_obj is not None else SynthesisDelivery(base)
    parts: list[str] = []
    synth_brief = d.prefetch(query, session_id=session_id, config=config)
    if synth_brief:
        parts.append(synth_brief)
        if strength_obj is not None:
            strength_obj.record_synth_delivery()
        else:
            from .strength import StrengthLedger
            StrengthLedger(base).record_synth_delivery()
    if journal_obj is None:
        from .journal import Journal
        journal_obj = Journal(base)
    jdeliv = journal_obj.deliver(session_id, config)
    if jdeliv:
        parts.append(jdeliv)
    return "\n\n".join(p for p in parts if p)
