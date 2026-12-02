"""Cross-session journal (phase 4): append-only jsonl + per-session watermark delivery.

Contract (docs/通气格式-v1.md and docs/TASK-phase4.md):
- storage ``<hermes_home>/dreaming/journal.jsonl``: append-only, one entry per line
  ``{"v":1,"ts":...,"session_id":...,"type":...,"text":...}``; unknown ``type``
  values are accepted (forward compatibility); bad lines are skipped on read;
  write failures are swallowed into dev.log and never reach the turn.
- write channel 1 — the ``dreaming_record`` tool (main channel); write channel 2 —
  a mechanical ``session_end`` entry (turn count + time only, no conversation
  text, idempotent). Night-time extraction is phase 5, not here.
- read side: ``deliver`` runs synchronously inside ``prefetch`` (NOT in
  ``queue_prefetch``), independent of the SYNTHESIS decision. The watermark
  ``<hermes_home>/dreaming/journal_state.json`` keeps ``{"<session_id>":
  {"offset": N, "peer_offset": M}}`` — one watermark *per file* (phase 6c):
  ``offset`` counts entries in the local ``journal.jsonl`` (N = 1-based index of
  the last entry consumed), ``peer_offset`` counts entries in the read-only
  ``journal-peer.jsonl`` (a copy synced from another machine). A legacy record
  ``{"offset": N}`` is read as
  ``(N, 0)``. Entries the session wrote itself are skipped but the watermark
  still passes them. The char budget (``journal_max_chars``, default 4000)
  applies old→new across both files (local first, then peer); each watermark
  only advances to the last entry actually delivered, the rest waits for the
  next turn. The peer file is never written by the plugin — the local journal
  stays the single write target.

No threads: every call is synchronous microseconds on the caller's thread.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Any, Optional

from .strength import StrengthLedger  # 项二：prefetch 递送时记「被用」

JOURNAL_FILENAME = "journal.jsonl"
PEER_JOURNAL_FILENAME = "journal-peer.jsonl"
STATE_FILENAME = "journal_state.json"
# (file, watermark key in journal_state.json) — 本机在前、peer 在后；peer 文件只读
SOURCES = ((JOURNAL_FILENAME, "offset"), (PEER_JOURNAL_FILENAME, "peer_offset"))
DEV_LOG_FILENAME = "dev.log"
FORMAT_VERSION = 1
DEFAULT_JOURNAL_MAX_CHARS = 4000

TOOL_NAME = "dreaming_record"
ENTRY_TYPES = ("fact", "decision", "fix", "session_end")

# Red-line description, verbatim from docs/TASK-phase4.md (交付物 2). This line is
# what keeps credentials out of the journal — do not rephrase it.
TOOL_DESCRIPTION = (
    "记录一条跨会话的操作事实，让别的会话下一轮就能知道。"
    "只记操作事实（登录已解决、端口已改、决定已下、文件已迁这类）。"
    "绝不记录任何凭证、密钥、密码、token、cookie 或个人信息。"
    "一句话说清即可。"
)

TOOL_SCHEMA: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": TOOL_DESCRIPTION,
    "parameters": {
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "enum": list(ENTRY_TYPES),
                "description": "条目类型：fact=事实 / decision=决定 / fix=修复 / session_end=会话收尾",
            },
            "text": {
                "type": "string",
                "description": "一句话事实（一行），不含凭证、密钥、密码、token、cookie 或个人信息",
            },
        },
        "required": ["type", "text"],
    },
}

JOURNAL_HEADER = "## 跨会话动态（journal）"


def _now() -> str:
    """ISO-8601 timestamp with local offset, seconds precision."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def display_ts(ts: Any) -> str:
    """``2026-11-30T18:55:00+08:00`` → ``2026-11-30 18:55`` (local wall clock);
    anything unparsable comes back as ``str(ts)`` so delivery never dies on a
    weird timestamp."""
    raw = str(ts or "")
    try:
        parsed = datetime.datetime.fromisoformat(raw)
    except ValueError:
        return raw
    return parsed.strftime("%Y-%m-%d %H:%M")


def _int_config(value: Any, default: int) -> int:
    """Positive-int config read with a default fallback (bad/absent → default)."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _offsets_of(record: Any) -> dict[str, int]:
    """Per-file watermarks of one session's state record. Legacy records
    ``{"offset": N}`` (local only) read as ``peer_offset = 0``: everything
    delivered before phase 6c came from the local file, the peer file starts
    from its head. Anything unparsable reads as 0 (redeliver, never lose)."""
    offsets = {key: 0 for _filename, key in SOURCES}
    if isinstance(record, dict):
        for key in offsets:
            value = record.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                offsets[key] = value
    return offsets


class Journal:
    """Append-only journal store + per-session watermark delivery.

    Every public method swallows its own failures (``None`` / ``""`` / error
    JSON + dev.log) and never raises into the conversation turn.
    """

    def __init__(self, home: Path | str) -> None:
        dreaming_dir = Path(home) / "dreaming"
        self._dreaming_dir = dreaming_dir
        self._journal_path = dreaming_dir / JOURNAL_FILENAME
        self._state_path = dreaming_dir / STATE_FILENAME
        self._dev_log = dreaming_dir / DEV_LOG_FILENAME
        self._strength = StrengthLedger(dreaming_dir.parent)  # 项二：递送记被用

    # -- write side (never raises) -------------------------------------------

    def append(self, session_id: str, entry_type: str, text: str) -> Optional[str]:
        """Append one entry; returns its timestamp on success, ``None`` on failure."""
        try:
            ts = _now()
            line = {
                "v": FORMAT_VERSION,
                "ts": ts,
                "session_id": str(session_id or ""),
                "type": str(entry_type or ""),
                "text": str(text or ""),
            }
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            with self._journal_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            return ts
        except Exception as exc:
            self._log(f"append failed for session {session_id!r}: {exc!r}")
            return None

    def handle_tool_call(self, tool_name: str, args: Any, *,
                         session_id: str = "") -> str:
        """Route a provider tool call. Returns a JSON string (host hard requirement);
        never raises."""
        if tool_name != TOOL_NAME:
            return json.dumps({"ok": False, "error": f"unknown tool: {tool_name}"},
                              ensure_ascii=False)
        if not isinstance(args, dict):
            return json.dumps({"ok": False, "error": "args must be an object"},
                              ensure_ascii=False)
        entry_type = args.get("type")
        text = args.get("text")
        if not isinstance(entry_type, str) or not entry_type:
            return json.dumps({"ok": False, "error": "missing required arg: type"},
                              ensure_ascii=False)
        if not isinstance(text, str) or not text:
            return json.dumps({"ok": False, "error": "missing required arg: text"},
                              ensure_ascii=False)
        ts = self.append(session_id, entry_type, text)
        if ts is None:
            return json.dumps({"ok": False, "error": "journal write failed"},
                              ensure_ascii=False)
        return json.dumps({"ok": True, "type": entry_type, "recorded": ts},
                          ensure_ascii=False)

    def record_session_end(self, session_id: str, turns: Optional[int]) -> None:
        """Append the mechanical ``session_end`` entry once per session (idempotent).
        ``text`` carries only the turn count and end time — never conversation text."""
        try:
            sid = str(session_id or "")
            if self._has_session_end(sid):
                return
            text = f"{turns if isinstance(turns, int) else 0} turns, ended {_now()}"
            self.append(sid, "session_end", text)
        except Exception as exc:
            self._log(f"record_session_end failed for session {session_id!r}: {exc!r}")

    # -- read side (synchronous in prefetch, never raises) --------------------

    def deliver(self, session_id: str, config: dict) -> str:
        """New entries since this session's per-file watermarks, capped at
        ``journal_max_chars`` (old→new; local file first, then peer), as one
        rendered block; ``""`` when nothing to deliver. Own entries are skipped
        but the watermarks pass them. Each file's watermark advances on its own."""
        try:
            sid = str(session_id or "")
            limit = _int_config(config.get("journal_max_chars"), DEFAULT_JOURNAL_MAX_CHARS)
            state = self._load_state()
            offsets = _offsets_of(state.get(sid))
            new_offsets = dict(offsets)

            lines: list[str] = []
            delivered: list[dict[str, Any]] = []  # 项二：实际递出的条目，记「被用」
            used = len(JOURNAL_HEADER)
            for filename, key in SOURCES:
                offset = offsets[key]
                new_offset = offset
                for index, entry in self._read_entries(self._dreaming_dir / filename):
                    if index <= offset:
                        continue
                    entry_sid = str(entry.get("session_id") or "")
                    if entry_sid == sid:
                        new_offset = index  # never deliver to the writer itself; still advance
                        continue
                    line = f"- [{display_ts(entry.get('ts'))}] {entry.get('type')}: {entry.get('text')}"
                    if lines and used + 1 + len(line) > limit:
                        break  # budget full: watermark stops at the last delivered entry
                    lines.append(line)
                    delivered.append(entry)
                    used += len(line) + 1
                    new_offset = index
                new_offsets[key] = new_offset
            if not lines:
                if new_offsets != offsets:
                    self._write_state(sid, new_offsets)
                return ""
            self._write_state(sid, new_offsets)
            self._strength.record_journal_delivery(delivered)  # 项二：递送 = 被用
            text = JOURNAL_HEADER + "\n" + "\n".join(lines)
            self._log(f"deliver session={sid!r} entries={len(lines)} offsets "
                      f"{offsets}->{new_offsets} chars={len(text)}")
            return text
        except Exception as exc:
            self._log(f"deliver failed for session {session_id!r}: {exc!r}")
            return ""

    # -- internals ------------------------------------------------------------

    def read_entries(self, filename: str = JOURNAL_FILENAME) -> list[tuple[int, dict[str, Any]]]:
        """Public read of one journal file (local or peer); used by the
        consolidate prep to list the day's通气 entries. Read-only."""
        return self._read_entries(self._dreaming_dir / filename)

    def _read_entries(self, path: Optional[Path] = None) -> list[tuple[int, dict[str, Any]]]:
        """All parseable entries as (1-based index, dict); bad lines are skipped
        (counted and noted in dev.log), the file being missing is just empty."""
        if path is None:
            path = self._journal_path
        entries: list[tuple[int, dict[str, Any]]] = []
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return entries
        except OSError as exc:
            self._log(f"{path.name} unreadable, treating as empty: {exc!r}")
            return entries
        bad = 0
        for raw_line in raw.splitlines():
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                bad += 1  # torn final line or garbage: skip, never fail the read
                continue
            if isinstance(obj, dict):
                entries.append((len(entries) + 1, obj))
        if bad:
            self._log(f"{path.name}: skipped {bad} bad line(s) on read")
        return entries

    def _has_session_end(self, session_id: str) -> bool:
        return any(entry.get("type") == "session_end"
                   and str(entry.get("session_id") or "") == session_id
                   for _, entry in self._read_entries())

    def _load_state(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except FileNotFoundError:
            return {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            self._log(f"journal_state.json unreadable, treating as empty: {exc!r}")
            return {}

    def _write_state(self, session_id: str, offsets: dict[str, int]) -> None:
        """Merge-write the per-session, per-file offsets; failure only logs
        (next turn redelivers). ``offset`` keeps its legacy key so an older
        build still reads the local watermark."""
        try:
            state = self._load_state()
            state[str(session_id or "")] = {
                key: int(offsets.get(key) or 0) for _filename, key in SOURCES}
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, self._state_path)
        except Exception as exc:
            self._log(f"failed to write journal_state.json: {exc!r}")

    def _log(self, message: str) -> None:
        """Best-effort append to dev.log; failure here is silent by design."""
        try:
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            with self._dev_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{_now()} [journal] {message}\n")
        except OSError:
            pass
