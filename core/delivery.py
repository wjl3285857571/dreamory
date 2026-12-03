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
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Optional

SYNTHESIS_FILENAME = "SYNTHESIS.md"
STATE_FILENAME = "prefetch_state.json"
DEV_LOG_FILENAME = "dev.log"

STRATEGY_ON_CHANGE = "on_change"
STRATEGY_EVERY_TURN = "every_turn"
DEFAULT_STRATEGY = STRATEGY_ON_CHANGE
DEFAULT_MAX_PREFETCH_CHARS = 40000


def _now() -> str:
    """ISO-8601 timestamp with local offset, seconds precision."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _local_date(mtime_epoch: float) -> str:
    """Local calendar date (YYYY-MM-DD) of a file mtime."""
    return datetime.datetime.fromtimestamp(mtime_epoch).strftime("%Y-%m-%d")


def coerce_strategy(value: Any) -> str:
    """Unknown/missing strategy values fall back to ``on_change``."""
    return value if value in (STRATEGY_ON_CHANGE, STRATEGY_EVERY_TURN) else DEFAULT_STRATEGY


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
        try:
            key = str(session_id or "")
            with self._lock:
                cached = self._prepared.get(key)
                if cached is not None and not cached["consumed"]:
                    fingerprint = self._fingerprint(self._synthesis_path(config))
                    if fingerprint is not None and fingerprint == cached["fingerprint"]:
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

    def _prepare(self, session_id: str, config: dict) -> tuple[str, Optional[tuple[int, int]], Optional[dict[str, Any]]]:
        """Read + hash + state-machine decision (read-only). Returns (text_to_send, fingerprint, pending_record)."""
        path = self._synthesis_path(config)
        fingerprint = self._fingerprint(path)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._log(f"SYNTHESIS missing: {path} (returning empty this turn)")
            return "", fingerprint, None
        except (OSError, UnicodeDecodeError) as exc:
            self._log(f"SYNTHESIS unreadable at {path}: {exc!r}")
            return "", fingerprint, None
        if not isinstance(raw, str):  # pragma: no cover - read_text returns str
            return "", fingerprint, None

        limit = _int_config(config.get("max_prefetch_chars"), DEFAULT_MAX_PREFETCH_CHARS)
        strategy = coerce_strategy(config.get("prefetch_strategy"))

        if strategy == STRATEGY_EVERY_TURN:
            text = truncate_for_prefetch(raw, limit) + self._missed_dream_notice()
            self._log(f"send session={session_id!r} strategy=every_turn chars={len(text)} (no state written)")
            return text, fingerprint, None

        # on_change: decide against the persisted per-session record.
        date = _local_date(fingerprint[0] / 1e9) if fingerprint else ""
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        record = self._load_state().get(str(session_id or ""))
        if isinstance(record, dict) and record.get("date") == date and record.get("hash") == digest:
            self._log(f"skip session={session_id!r} strategy=on_change date={date} hash={digest} (unchanged)")
            return "", fingerprint, None
        text = truncate_for_prefetch(raw, limit) + self._missed_dream_notice()
        pending_record = {
            "date": date,
            "hash": digest,
            "sent_at": _now(),
            "reason": "first" if record is None else "date-or-hash-changed",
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
            "sent_at": pending_record["sent_at"],
        }
        self._write_state(session_id, record)
        self._log(
            f"send session={session_id!r} strategy=on_change date={record['date']} "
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
