"""Cold-start historical session importer for external agents (Codex / Claude Code).

Contract:
- Read-only against source session directories (never modifies source files).
- Strips tool call / tool output payloads so only human-agent natural language
  turns are archived into ``<home>/raw/<agent>/<safe-stem>.jsonl``.
- Idempotent via deterministic ``import_hash`` deduplication: re-running import
  on the same directory appends 0 duplicate turns.
- Zero third-party dependencies (standard library only).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from .inbox import safe_agent_name
from .memory import Archive
from .locking import file_lock
from .search import strip_tool_noise
from .storage import FORMAT_VERSION, safe_stem

SUPPORTED_IMPORTERS = ("codex", "claude")


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _extract_text_from_content(content: Any) -> str:
    """Extract plain natural-language text from string or structured content blocks,
    skipping tool_use / tool_result / function_call payloads."""
    if isinstance(content, str):
        return strip_tool_noise(content).strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                cleaned = strip_tool_noise(block).strip()
                if cleaned:
                    parts.append(cleaned)
            elif isinstance(block, dict):
                btype = str(block.get("type") or "").lower()
                if btype in ("tool_use", "tool_result", "function_call", "function_call_output", "thinking"):
                    continue
                txt = block.get("text") or block.get("input_text") or block.get("output_text")
                if isinstance(txt, str):
                    cleaned = strip_tool_noise(txt).strip()
                    if cleaned:
                        parts.append(cleaned)
        return "\n".join(parts).strip()
    return ""


def _parse_jsonl_turns(path: Path, agent: str, *, diagnostics=None) -> list[dict[str, Any]]:
    """保留旧的问答对接口，逐条发言的来源、行号、原时区单独保存。"""
    turns, pending = [], []
    sid, cwd = path.stem, ""

    def flush():
        if pending:
            turns.append(dict(session_id=sid, path=cwd, messages=list(pending),
                              ts=pending[-1]["ts"],
                              user="\n\n".join(m["text"] for m in pending if m["role"] == "user"),
                              assistant="\n\n".join(m["text"] for m in pending if m["role"] == "assistant")))
            pending.clear()

    def gap(reason):
        if diagnostics is not None:
            diagnostics[reason] = diagnostics.get(reason, 0) + 1

    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, UnicodeError):
                gap("malformed")
                continue
            if not isinstance(obj, dict):
                gap("unsupported")
                continue
            payload = obj.get("payload")
            message = obj.get("message")
            if not isinstance(message, dict):
                message = payload if isinstance(payload, dict) else obj
            session = obj.get("sessionId") or obj.get("session_id") or obj.get("sid")
            if obj.get("type") == "session_meta":
                session = message.get("id") or session
            if session and str(session) != sid:
                flush()
                sid = str(session)
            cwd = str(obj.get("cwd") or message.get("cwd") or obj.get("path") or cwd)
            ts = str(obj.get("timestamp") or obj.get("ts") or message.get("timestamp") or "")
            original = str(obj.get("uuid") or obj.get("id") or message.get("id") or "")
            if obj.get("type") == "turn":
                flush()
                for role in ("user", "assistant"):
                    text = _extract_text_from_content(obj.get(role))
                    if text:
                        pending.append(dict(role=role, text=text, line=line, id=original,
                                            ts=str(obj.get(role + "_ts", ts) or "")))
                flush()
                continue
            if obj.get("type") == "response_item" and message.get("type") != "message":
                continue
            role = str(message.get("role") or obj.get("type") or "").lower()
            if role not in ("user", "assistant"):
                if not obj.get("type") and not role:
                    gap("unsupported")
                continue
            if agent == "codex" and role == "assistant" and message.get(
                    "phase", obj.get("phase")) not in (None, "final_answer"):
                continue
            text = _extract_text_from_content(message.get("content"))
            if not text or (agent == "codex" and (
                    (text.startswith("# AGENTS.md instructions") and "<INSTRUCTIONS>" in text)
                    or re.fullmatch(r"<(environment_context|turn_aborted)>.*</\1>", text, re.S))):
                continue
            if role == "user" and agent != "codex":
                flush()
            pending.append(dict(role=role, text=text, ts=ts, line=line, id=original))
            if role == "assistant":
                flush()
    flush()
    return turns


def messages(turns, *, source="", history=True):
    """历史和实时钩子共享消息身份，文件移动、补答和跨日不改变已采集的发言。"""
    for turn in turns:
        for item in turn["messages"]:
            locator = ("id:" + item["id"]) if item["id"] else "line:" + str(item["line"])
            yield dict(kind="raw", session=turn["session_id"], locator=locator,
                       speaker=item["role"], ts=item["ts"], text=item["text"],
                       order=item["line"], source=source, historical=history)


def _turn_hash(agent: str, session_id: str, ts: str, user: str, assistant: str) -> str:
    payload = f"{agent}|{session_id}|{ts}|{user}|{assistant}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def _existing_hashes(target_file: Path) -> tuple[set[str], int]:
    hashes: set[str] = set()
    max_turn = 0
    if not target_file.is_file():
        return hashes, max_turn
    try:
        for line in target_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if isinstance(obj.get("import_hash"), str):
                hashes.add(obj["import_hash"])
            if isinstance(obj.get("turn"), int):
                max_turn = max(max_turn, obj["turn"])
    except OSError:
        pass
    return hashes, max_turn


def import_agent_sessions(
    agent: str,
    source_dir: Path | str,
    home: Path | str | Archive,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import historical JSONL sessions for ``agent`` into ``<home>/raw/<agent>/``."""
    agent_id = safe_agent_name(agent)
    managed = isinstance(home, Archive)
    if managed:
        try:
            if agent_id != agent or agent_id not in home._head()["hosts"]:
                return dict(ok=False, error="source not selected")
        except (KeyError, OSError, ValueError, TypeError):
            return dict(ok=False, error="source unavailable")
    src = Path(source_dir).expanduser()
    if not src.exists():
        return {"ok": False, "error": f"源目录不存在: {src}", "agent": agent_id}

    if src.is_symlink() or not (src.is_dir() or src.is_file()):
        return dict(ok=False, error="unsafe source")
    files = [src] if src.is_file() else sorted(src.rglob("*.jsonl"),
                                               key=lambda p: (-p.stat().st_mtime_ns, str(p)))
    lib = home if managed else None
    home = lib.home if managed else Path(home)
    out_dir = home / "raw" / agent_id
    if not managed and (os.path.lexists(home / "library.gate") or os.path.lexists(home / "library")):
        return dict(ok=False, error="managed archive requires its bound index")
    counts = dict(files_scanned=0, turns_imported=0, turns_skipped=0, messages_added=0)
    gaps = {}
    for path in files:
        if path.is_symlink() or not path.is_file() or path.resolve() != path.absolute():
            gaps["unsafe"] = gaps.get("unsafe", 0) + 1
            continue
        counts["files_scanned"] += 1
        try:
            parsed = _parse_jsonl_turns(path, agent_id, diagnostics=gaps)
            if not parsed:
                gaps["no_messages"] = gaps.get("no_messages", 0) + 1
                continue
            if managed:
                result = lib.ingest(agent_id, messages(parsed, source=path.name), dry_run=dry_run)
                counts["messages_added"] += result["added"]
                start = 0
                for turn in parsed:
                    n = len(turn["messages"])
                    added = any(result["fresh"][start:start + n])
                    start += n
                    counts["turns_imported" if added else "turns_skipped"] += 1
            else:
                _legacy_import(out_dir, path, parsed, agent_id, counts, dry_run)
        except (OSError, ValueError, RuntimeError):
            gaps["unavailable"] = gaps.get("unavailable", 0) + 1
    return dict(ok=not gaps, agent=agent_id, source_dir=str(src), gaps=gaps,
                target_dir=str(lib.root / "Raw" if managed else out_dir), dry_run=dry_run, **counts)


def _legacy_import(out_dir, path, parsed, agent_id, counts, dry_run):
    from contextlib import nullcontext

    if out_dir.is_symlink() or out_dir.parent.is_symlink():
        raise ValueError("linked archive")
    groups = {}
    for turn in parsed:
        groups.setdefault(turn["session_id"], []).append(turn)
    for sid, turns in groups.items():
        stem = safe_stem(sid)
        target = out_dir / (stem + ".jsonl")
        if target.is_symlink():
            raise ValueError("linked archive")
        with nullcontext() if dry_run else file_lock(out_dir / (stem + ".lock")):
            seen, sequence = _existing_hashes(target)
            batch = []
            for item in turns:
                old = _turn_hash(agent_id, sid, item["ts"], item["user"], item["assistant"])
                coords = [(m["id"] or m["line"], m["role"], m["ts"]) for m in item["messages"]]
                key = _turn_hash(agent_id, sid, json.dumps(coords), item["user"], item["assistant"])
                if key in seen or old in seen:
                    counts["turns_skipped"] += 1
                    continue
                seen.add(key)
                sequence += 1
                rec = dict(item, v=FORMAT_VERSION, type="turn", captured_at=_now_iso(),
                           agent=agent_id, file=stem, turn=sequence, import_hash=key,
                           user_chars=len(item["user"]), assistant_chars=len(item["assistant"]),
                           imported_from=str(path))
                batch.append(json.dumps(rec, ensure_ascii=False) + "\n")
            if batch and not dry_run:
                with target.open("a", encoding="utf-8") as fh:
                    fh.writelines(batch)
            counts["turns_imported"] += len(batch)


def import_codex_sessions(
    source_dir: Optional[Path | str],
    home: Path | str | Archive,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    src = Path(source_dir) if source_dir else (Path.home() / ".codex" / "sessions")
    return import_agent_sessions("codex", src, home, dry_run=dry_run)


def import_claude_sessions(
    source_dir: Optional[Path | str],
    home: Path | str | Archive,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    src = Path(source_dir) if source_dir else (Path.home() / ".claude" / "projects")
    return import_agent_sessions("claude", src, home, dry_run=dry_run)
