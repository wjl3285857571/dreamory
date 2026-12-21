"""Cross-session journal: append-only jsonl + per-session watermark delivery.

Contract:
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
import re
from pathlib import Path
from typing import Any, Optional

from .strength import StrengthLedger  # prefetch 递送时记「被用」

_DIARY_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")


def _latest_dream_date(dreams_dir: Path) -> Optional[str]:
    """Return the latest YYYY-MM-DD diary date in ``dreams_dir``, or None."""
    try:
        if not dreams_dir.is_dir():
            return None
        dates = [
            m.group(1)
            for p in dreams_dir.iterdir()
            if p.is_file() and (m := _DIARY_DATE_RE.match(p.name))
        ]
        return max(dates) if dates else None
    except OSError:
        return None

JOURNAL_FILENAME = "journal.jsonl"
PEER_JOURNAL_FILENAME = "journal-peer.jsonl"
STATE_FILENAME = "journal_state.json"
DAILY_STATE_FILENAME = "daily_state.json"
# (file, watermark key in journal_state.json) — 本机在前、peer 在后；peer 文件只读
SOURCES = ((JOURNAL_FILENAME, "offset"), (PEER_JOURNAL_FILENAME, "peer_offset"))
DEV_LOG_FILENAME = "dev.log"
FORMAT_VERSION = 1
DEFAULT_JOURNAL_MAX_CHARS = 4000
DEFAULT_DAILY_MAX_CHARS = 2000
DAILY_WINDOW_HOURS = 24
DAILY_WINDOW_TYPES = ("daily", "fact", "decision")
DAILY_SOURCES = ((JOURNAL_FILENAME, "daily_offset"), (PEER_JOURNAL_FILENAME, "daily_peer_offset"))

TOOL_NAME = "dreaming_record"
ENTRY_TYPES = ("daily", "fact", "decision", "fix", "session_end")

# 记事触发规则（原生 PROMPT_BLOCK / MCP dreaming_record / HOOK_SELF_ADAPT.md 三处同源）
RECORDING_RULES = (
    "何时调用 dreaming_record（一句话记清，绝不记录任何凭证、密钥、密码、token、cookie 或个人信息）：\n"
    "- daily：生活与工作动态（去了哪、做了什么、哪个项目刚有进展），供近一日跨会话通气，过期不沉淀；\n"
    "- fact：跨会话需共享的新事实（端口、路径、环境或状态变更）；\n"
    "- decision：已拍板的决定或方案变更；\n"
    "- fix：刚修完的问题或排障结论。"
)

# Red-line description. Keep this constraint intact so credentials never enter the journal.
TOOL_DESCRIPTION = (
    "记录一条跨会话动态或操作事实，让别的会话下一轮就能知道。\n"
    + RECORDING_RULES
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
                "description": "条目类型：daily=生活与工作动态（过期不沉淀） / fact=事实 / decision=决定 / fix=修复 / session_end=会话收尾",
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
DAILY_HEADER = "## 跨会话动态 · 近 24 小时（daily）"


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


def _parse_ts(ts: Any) -> Optional[datetime.datetime]:
    """解析 ISO 时间戳为带时区的 datetime；解析失败返回 None。"""
    raw = str(ts or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)
    return dt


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


def _daily_offsets_of(daily_record: Any, inc_offsets: dict[str, int]) -> dict[str, int]:
    """daily 段同会话水位：新会话（两边都无记录）从 0 开始拿完整 24h 窗口；
    已存在的老会话首次升级时继承其增量水位，避免重复重发已看过的旧条目。"""
    if isinstance(daily_record, dict):
        out: dict[str, int] = {}
        for _fn, key in DAILY_SOURCES:
            val = daily_record.get(key)
            out[key] = val if (isinstance(val, int) and not isinstance(val, bool) and val > 0) else 0
        return out
    return {
        d_key: inc_offsets[inc_key]
        for (_fn1, inc_key), (_fn2, d_key) in zip(SOURCES, DAILY_SOURCES)
    }


def _skipped_of(daily_record: Any) -> dict[str, set[int]]:
    """本会话已在 daily 段展示、但增量水位尚未越过的行号集合（按文件名分）。"""
    out: dict[str, set[int]] = {fn: set() for fn, _k in SOURCES}
    if not isinstance(daily_record, dict):
        return out
    raw = daily_record.get("daily_skipped")
    if isinstance(raw, dict):
        for fn in out:
            vals = raw.get(fn)
            if isinstance(vals, list):
                out[fn] = {v for v in vals if isinstance(v, int) and not isinstance(v, bool) and v > 0}
    return out


def _format_daily_block(rendered_lines: list[str], limit: int) -> tuple[str, int]:
    """按 daily_max_chars 组装 daily 段：超长时按最旧先丢，并明示「还有 N 条更早的未显示」。

    返回 ``(完整块文本, 被丢弃条数)``。至少保留最新 1 条完整显示，绝不静默截断。
    """
    if not rendered_lines:
        return "", 0
    full = DAILY_HEADER + "\n" + "\n".join(rendered_lines)
    if len(full) <= limit:
        return full, 0

    total = len(rendered_lines)
    # 从最新往前尽量多保留条目，留出头部与尾部「还有 N 条更早的未显示」提示的空间
    for drop in range(1, total):
        kept = rendered_lines[drop:]
        notice = f"（还有 {drop} 条更早的未显示）"
        block = DAILY_HEADER + "\n" + "\n".join(kept) + "\n" + notice
        if len(block) <= limit:
            return block, drop
    # 极端情况：连最新 1 条单独都超 limit → 仍完整保留最新 1 条，绝不静默截断
    drop = total - 1
    if drop > 0:
        notice = f"（还有 {drop} 条更早的未显示）"
        return DAILY_HEADER + "\n" + rendered_lines[-1] + "\n" + notice, drop
    return DAILY_HEADER + "\n" + rendered_lines[-1], 0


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
        self._daily_state_path = dreaming_dir / DAILY_STATE_FILENAME
        self._dev_log = dreaming_dir / DEV_LOG_FILENAME
        self._strength = StrengthLedger(dreaming_dir.parent)  # 递送记被用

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

    def deliver(self, session_id: str, config: dict, *,
                now: Optional[datetime.datetime] = None) -> str:
        """Assemble the cross-session journal delivery (daily 24h window +
        per-file watermark increment) in one place for all three tiers
        (native prefetch / MCP / hooks).

        - daily 段：最近 24 小时内的 daily / fact / decision 条目，按时间升序；
          每个新会话拿全窗口（不受增量水位影响），同一会话内仅补发窗口内新条目；
          超 ``daily_max_chars``（默认 2000）时按最旧先丢并明示「还有 N 条更早的未显示」。
        - 增量段：书签之后、且未在 daily 段出现过的未读条目，受 ``journal_max_chars`` 约束。
        - 无内容时整段不出现，返回 ``""``。本会话自己写的条目不递回给自己。
        """
        try:
            sid = str(session_id or "")
            limit = _int_config(config.get("journal_max_chars"), DEFAULT_JOURNAL_MAX_CHARS)
            daily_limit = _int_config(config.get("daily_max_chars"), DEFAULT_DAILY_MAX_CHARS)
            ref_now = now or datetime.datetime.now().astimezone()
            cutoff = ref_now - datetime.timedelta(hours=DAILY_WINDOW_HOURS)

            state = self._load_state()
            rec = state.get(sid)
            offsets = _offsets_of(rec)
            new_offsets = dict(offsets)

            daily_state = self._load_daily_state()
            daily_rec = daily_state.get(sid)
            daily_offsets = _daily_offsets_of(daily_rec, offsets)
            new_daily_offsets = dict(daily_offsets)
            skipped_by_file = _skipped_of(daily_rec)

            # 预读两个文件，保证 daily 段与增量段看到同一份快照
            all_rows: dict[str, list[tuple[int, dict[str, Any]]]] = {
                filename: self._read_entries(self._dreaming_dir / filename)
                for filename, _key in SOURCES
            }

            # -- 1) daily 段：最近 24h 的 daily / fact / decision --------------
            daily_candidates: list[tuple[datetime.datetime, int, str, int, dict[str, Any]]] = []
            seq = 0
            for (filename, _inc_key), (_fn2, d_key) in zip(SOURCES, DAILY_SOURCES):
                d_off = daily_offsets[d_key]
                new_d_off = d_off
                for index, entry in all_rows[filename]:
                    if index <= d_off:
                        continue
                    new_d_off = index
                    entry_sid = str(entry.get("session_id") or "")
                    if entry_sid == sid:
                        continue
                    if entry.get("type") not in DAILY_WINDOW_TYPES:
                        continue
                    ts_dt = _parse_ts(entry.get("ts"))
                    if ts_dt is None or ts_dt < cutoff:
                        continue
                    seq += 1
                    daily_candidates.append((ts_dt, seq, filename, index, entry))
                new_daily_offsets[d_key] = new_d_off

            daily_candidates.sort(key=lambda item: (item[0], item[1]))
            daily_lines: list[str] = []
            daily_entries_delivered: list[dict[str, Any]] = []
            daily_covered: set[tuple[str, int]] = set()
            for _ts_dt, _seq, filename, index, entry in daily_candidates:
                daily_lines.append(
                    f"- [{display_ts(entry.get('ts'))}] {entry.get('type')}: {entry.get('text')}"
                )
                daily_entries_delivered.append(entry)
                daily_covered.add((filename, index))

            daily_block, daily_dropped = _format_daily_block(daily_lines, daily_limit)
            if daily_dropped:
                daily_entries_delivered = daily_entries_delivered[daily_dropped:]

            # -- 2) 记事增量段：跳过已在 daily 段出现过的条目 ------------------
            # 新会话首次起步时，若已有成功做梦的日记，直接越过该日及之前已入梦的历史条目
            # （不删 journal.jsonl，也不影响 daily 24h 窗口或进行中的老会话）。
            last_dream_date = (
                _latest_dream_date(self._dreaming_dir.parent / "dreams")
                if rec is None
                else None
            )
            inc_lines: list[str] = []
            inc_delivered: list[dict[str, Any]] = []
            used = len(JOURNAL_HEADER)
            for filename, key in SOURCES:
                offset = offsets[key]
                new_offset = offset
                skipped = skipped_by_file[filename]
                for index, entry in all_rows[filename]:
                    if index <= offset:
                        continue
                    if (filename, index) in daily_covered or index in skipped:
                        new_offset = index  # 已在 daily 段覆盖，不再重复递送；水位照常越过
                        skipped.discard(index)
                        continue
                    if last_dream_date and offset == 0:
                        ts_dt = _parse_ts(entry.get("ts"))
                        if ts_dt is not None and ts_dt.date().isoformat() <= last_dream_date:
                            new_offset = index  # 已在最近夜梦中消化，新会话不再重灌
                            continue
                    entry_sid = str(entry.get("session_id") or "")
                    if entry_sid == sid:
                        new_offset = index  # never deliver to the writer itself; still advance
                        continue
                    line = f"- [{display_ts(entry.get('ts'))}] {entry.get('type')}: {entry.get('text')}"
                    if inc_lines and used + 1 + len(line) > limit:
                        break  # budget full: watermark stops at the last delivered entry
                    inc_lines.append(line)
                    inc_delivered.append(entry)
                    used += len(line) + 1
                    new_offset = index
                new_offsets[key] = new_offset
                # 若增量预算提前截停，把尚未越过的 daily 覆盖行号记进 skipped，防下轮重复
                for fn, idx in daily_covered:
                    if fn == filename and idx > new_offset:
                        skipped.add(idx)

            inc_block = (JOURNAL_HEADER + "\n" + "\n".join(inc_lines)) if inc_lines else ""
            blocks = [b for b in (daily_block, inc_block) if b]

            if new_offsets != offsets:
                self._write_state(sid, new_offsets)
            if new_daily_offsets != daily_offsets or any(skipped_by_file.values()):
                self._write_daily_state(sid, new_daily_offsets, skipped_by_file)
            if not blocks:
                return ""
            all_delivered = daily_entries_delivered + inc_delivered
            if all_delivered:
                self._strength.record_journal_delivery(all_delivered)  # 递送 = 被用
            text = "\n\n".join(blocks)
            self._log(
                f"deliver session={sid!r} daily={len(daily_entries_delivered)} "
                f"daily_dropped={daily_dropped} inc={len(inc_lines)} "
                f"offsets {offsets}->{new_offsets} chars={len(text)}"
            )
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

    def _load_daily_state(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._daily_state_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except FileNotFoundError:
            return {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            self._log(f"daily_state.json unreadable, treating as empty: {exc!r}")
            return {}

    def _write_daily_state(self, session_id: str, daily_offsets: dict[str, int],
                           skipped_by_file: Optional[dict[str, set[int]]] = None) -> None:
        try:
            state = self._load_daily_state()
            entry: dict[str, Any] = {
                key: int(daily_offsets.get(key) or 0) for _filename, key in DAILY_SOURCES
            }
            if skipped_by_file:
                cleaned = {fn: sorted(idxs) for fn, idxs in skipped_by_file.items() if idxs}
                if cleaned:
                    entry["daily_skipped"] = cleaned
            state[str(session_id or "")] = entry
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._daily_state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, self._daily_state_path)
        except Exception as exc:
            self._log(f"failed to write daily_state.json: {exc!r}")

    def _log(self, message: str) -> None:
        """Best-effort append to dev.log; failure here is silent by design."""
        try:
            self._dreaming_dir.mkdir(parents=True, exist_ok=True)
            with self._dev_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{_now()} [journal] {message}\n")
        except OSError:
            pass
