"""Raw capture storage: append-only jsonl, one file per session.

Contract:
- directory ``<hermes_home>/dreaming/raw/<safe-stem>.jsonl``, one file per session
- one line per turn + one ``session_end`` line (idempotent) per session
- append-only; a write failure NEVER propagates into the conversation turn —
  it is swallowed and noted in ``<hermes_home>/dreaming/dev.log``
- no threads, no LLM, no processing: pure mechanical persistence.

The turn counter survives process restarts by reading the tail of the
session's existing file (max ``turn`` among the last parseable lines + 1).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

RAW_DIRNAME = "raw"
DEV_LOG_FILENAME = "dev.log"
FILENAME_SUFFIX = ".jsonl"
FORMAT_VERSION = 1

# Only these characters survive into a filename stem; everything else becomes "-".
_UNSAFE_STEM_CHARS = re.compile(r"[^A-Za-z0-9._-]")

# How much of an existing file's tail we scan for the last turn number.
_TAIL_BYTES = 65536
# How many trailing lines of that window we try to parse (a torn final line
# from a mid-write crash fails json.loads and is skipped).
_TAIL_LINES = 8

_EMPTY_AUTHOR: dict[str, Any] = {"id": "", "name": "", "is_bot": False}


def _now() -> str:
    """ISO-8601 timestamp with local offset, e.g. 2026-11-30T14:20:00+08:00."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def safe_stem(session_id: str) -> str:
    """Filename-safe stem for a session id (pure function; the storage layer
    caches per-session results so the same id always maps to the same file).

    Keeps only ``[A-Za-z0-9._-]``, replaces everything else with ``-``; an id
    that sanitizes to empty falls back to ``sha256(session_id)[:16]``.
    """
    sid = str(session_id or "")
    stem = _UNSAFE_STEM_CHARS.sub("-", sid)
    if not stem:
        stem = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:16]
    return stem


class RawStorage:
    """Append-only raw capture. Every public method swallows its own failures."""

    def __init__(self, home: Path | str) -> None:
        dreaming_dir = Path(home) / "dreaming"
        self._dreaming_dir = dreaming_dir
        self._raw_dir = dreaming_dir / RAW_DIRNAME
        self._dev_log = dreaming_dir / DEV_LOG_FILENAME
        self._stems: dict[str, str] = {}  # session_id -> filename stem (cached mapping)
        self._turns: dict[str, int] = {}  # stem -> highest turn written this process

    # -- public API (never raises) -------------------------------------------

    def record_turn(
        self, session_id: str, user_content: str, assistant_content: str, *,
        turn_author: Optional[dict[str, Any]] = None,
        messages: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        """Append one turn line. Full text, no truncation."""
        try:
            stem = self._stem_for(session_id)
            turn = self._next_turn(stem)
            line = {
                "v": FORMAT_VERSION,
                "type": "turn",
                "ts": _now(),
                "session_id": str(session_id or ""),
                "file": stem,
                "turn": turn,
                "user": user_content,
                "assistant": assistant_content,
                "user_chars": len(user_content),
                "assistant_chars": len(assistant_content),
                "author": turn_author if isinstance(turn_author, dict) else dict(_EMPTY_AUTHOR),
                "n_messages": len(messages) if messages is not None else None,
            }
            self._append(stem, line)
            self._turns[stem] = turn
        except Exception as exc:  # never into the conversation turn
            self._log_error(f"record_turn failed for session {session_id!r}: {exc!r}")

    def record_session_end(self, session_id: str) -> Optional[int]:
        """Append the ``session_end`` line once per session (idempotent). Returns
        the turn count written (for the journal's mechanical entry), or ``None``
        when the line already existed or the write failed."""
        try:
            stem = self._stem_for(session_id)
            if self._has_session_end(stem, str(session_id or "")):
                return None
            turns = self._turns.get(stem)
            if turns is None:  # process restarted after the last write
                turns = self._last_turn_in_file(stem)
            line = {
                "v": FORMAT_VERSION,
                "type": "session_end",
                "ts": _now(),
                "session_id": str(session_id or ""),
                "file": stem,
                "turns": turns,
            }
            self._append(stem, line)
            return turns
        except Exception as exc:
            self._log_error(f"record_session_end failed for session {session_id!r}: {exc!r}")
            return None

    def on_switch(self, new_session_id: str, *, reset: bool = False, rewound: bool = False) -> None:
        """Rebind after ``on_session_switch``: ``reset`` restarts numbering at 1
        for the (genuinely new) session; ``rewound`` re-syncs the counter from
        the file and keeps appending — never truncates, never rolls back."""
        try:
            stem = self._stem_for(new_session_id)  # primes the filename cache
            if reset:
                self._turns[stem] = 0
            elif rewound:
                self._turns[stem] = self._last_turn_in_file(stem)
            # plain switch: keep any cached counter; otherwise the next write
            # lazily continues from the file tail
        except Exception as exc:
            self._log_error(f"on_switch failed for session {new_session_id!r}: {exc!r}")

    # -- internals ------------------------------------------------------------

    def _stem_for(self, session_id: str) -> str:
        sid = str(session_id or "")
        stem = self._stems.get(sid)
        if stem is None:
            stem = safe_stem(sid)
            self._stems[sid] = stem
        return stem

    def _next_turn(self, stem: str) -> int:
        turn = self._turns.get(stem)
        if turn is None:  # first write to this session in this process
            turn = self._last_turn_in_file(stem)
        return turn + 1

    def _append(self, stem: str, line: dict[str, Any]) -> None:
        self._raw_dir.mkdir(parents=True, exist_ok=True)
        path = self._raw_dir / (stem + FILENAME_SUFFIX)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _last_turn_in_file(self, stem: str) -> int:
        """Max ``turn`` among the last parseable lines of the session file; 0
        when the file is missing or unreadable."""
        path = self._raw_dir / (stem + FILENAME_SUFFIX)
        try:
            with path.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - _TAIL_BYTES))
                tail = fh.read().decode("utf-8", errors="replace")
        except OSError:
            return 0
        best = 0
        for raw_line in tail.splitlines()[-_TAIL_LINES:]:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                continue  # torn final line from a crash mid-write
            if isinstance(obj, dict) and obj.get("type") == "turn" \
                    and isinstance(obj.get("turn"), int):
                best = max(best, obj["turn"])
        if best > 0 or size <= _TAIL_BYTES:
            return best
        # 尾部窗口内若未找到有效 turn（例如单轮输出超过 _TAIL_BYTES 被从中间截断），
        # 回退到逐行流式扫描完整文件，避免重启后 turn 计数归零。
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for raw_line in fh:
                    raw_line = raw_line.strip()
                    if not raw_line:
                        continue
                    try:
                        obj = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict) and obj.get("type") == "turn" \
                            and isinstance(obj.get("turn"), int):
                        best = max(best, obj["turn"])
        except OSError:
            return 0
        return best

    def _has_session_end(self, stem: str, session_id: str) -> bool:
        path = self._raw_dir / (stem + FILENAME_SUFFIX)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        for raw_line in text.splitlines():
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("type") == "session_end" \
                    and obj.get("session_id") == session_id:
                return True
        return False

    def _log_error(self, message: str) -> None:
        """Best-effort append to dev.log; failure here is silent by design."""
        try:
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            with self._dev_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{_now()} [storage] {message}\n")
        except OSError:
            pass
