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
from pathlib import Path
from typing import Any, Optional

from .inbox import safe_agent_name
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


def _parse_jsonl_turns(path: Path, agent: str) -> list[dict[str, Any]]:
    """Parse a Codex or Claude Code JSONL transcript into normalized user/assistant turns."""
    turns: list[dict[str, Any]] = []
    pending_user = ""
    pending_ts = ""
    session_id = path.stem
    cwd = ""

    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return turns

    for raw_line in raw_lines:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            obj = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        # Capture metadata if present
        if obj.get("sessionId"):
            session_id = str(obj["sessionId"])
        elif obj.get("session_id"):
            session_id = str(obj["session_id"])
        if obj.get("cwd"):
            cwd = str(obj["cwd"])
        elif isinstance(obj.get("payload"), dict) and obj["payload"].get("cwd"):
            cwd = str(obj["payload"]["cwd"])

        # Case 1: Already paired turn object
        if obj.get("type") == "turn" and ("user" in obj or "assistant" in obj):
            u = _extract_text_from_content(obj.get("user"))
            a = _extract_text_from_content(obj.get("assistant"))
            if u or a:
                turns.append({
                    "session_id": session_id,
                    "ts": str(obj.get("ts") or obj.get("timestamp") or _now_iso()),
                    "user": u,
                    "assistant": a,
                    "path": cwd or str(obj.get("path") or ""),
                })
            continue

        # Case 2: Role-based message (Codex response_item / message OR Claude Code user/assistant)
        role = ""
        content: Any = None
        message = obj
        ts = str(obj.get("timestamp") or obj.get("ts") or "")

        if obj.get("type") == "response_item" and isinstance(obj.get("payload"), dict):
            payload = obj["payload"]
            if payload.get("type") == "message":
                message = payload
                role = str(payload.get("role") or "").lower()
                content = payload.get("content")
        elif isinstance(obj.get("message"), dict):
            message = obj["message"]
            role = str(message.get("role") or obj.get("type") or "").lower()
            content = message.get("content")
        elif obj.get("role") in ("user", "assistant"):
            role = str(obj.get("role")).lower()
            content = obj.get("content")

        if role not in ("user", "assistant"):
            continue
        if agent == "codex" and role == "assistant":
            if message.get("phase", obj.get("phase")) not in (None, "final_answer"):
                continue
        text = _extract_text_from_content(content)
        if not text:
            continue

        if role == "user":
            if agent == "codex":
                if text.startswith("# AGENTS.md instructions") and "<INSTRUCTIONS>" in text:
                    continue
                if pending_user:
                    pending_user += "\n\n" + text
                    continue
            if pending_user:
                turns.append({
                    "session_id": session_id,
                    "ts": pending_ts or ts or _now_iso(),
                    "user": pending_user,
                    "assistant": "",
                    "path": cwd,
                })
            pending_user = text
            pending_ts = ts
        elif role == "assistant":
            turns.append({
                "session_id": session_id,
                "ts": ts or pending_ts or _now_iso(),
                "user": pending_user,
                "assistant": text,
                "path": cwd,
            })
            pending_user = ""
            pending_ts = ""

    if pending_user:
        turns.append({
            "session_id": session_id,
            "ts": pending_ts or _now_iso(),
            "user": pending_user,
            "assistant": "",
            "path": cwd,
        })
    return turns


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
    home: Path | str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import historical JSONL sessions for ``agent`` into ``<home>/raw/<agent>/``."""
    agent_id = safe_agent_name(agent)
    src = Path(source_dir).expanduser()
    if not src.exists():
        return {"ok": False, "error": f"源目录不存在: {src}", "agent": agent_id}

    files = [src] if src.is_file() else sorted(src.rglob("*.jsonl"))
    out_dir = Path(home) / "raw" / agent_id

    files_scanned = 0
    turns_imported = 0
    turns_skipped = 0

    for fpath in files:
        files_scanned += 1
        parsed = _parse_jsonl_turns(fpath, agent_id)
        if not parsed:
            continue
        sid = parsed[0]["session_id"] or fpath.stem
        stem = safe_stem(sid)
        target_file = out_dir / f"{stem}.jsonl"
        seen, turn_num = _existing_hashes(target_file)
        to_write: list[dict[str, Any]] = []
        for item in parsed:
            h = _turn_hash(agent_id, sid, item["ts"], item["user"], item["assistant"])
            if h in seen:
                turns_skipped += 1
                continue
            seen.add(h)
            turn_num += 1
            rec: dict[str, Any] = {
                "v": FORMAT_VERSION,
                "type": "turn",
                "ts": item["ts"],
                "agent": agent_id,
                "session_id": sid,
                "file": stem,
                "turn": turn_num,
                "user": item["user"],
                "assistant": item["assistant"],
                "user_chars": len(item["user"]),
                "assistant_chars": len(item["assistant"]),
                "imported_from": str(fpath),
                "import_hash": h,
            }
            if item.get("path"):
                rec["path"] = item["path"]
            to_write.append(rec)
            turns_imported += 1

        if to_write and not dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
            with target_file.open("a", encoding="utf-8") as fh:
                for rec in to_write:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "agent": agent_id,
        "source_dir": str(src),
        "target_dir": str(out_dir),
        "files_scanned": files_scanned,
        "turns_imported": turns_imported,
        "turns_skipped": turns_skipped,
        "dry_run": dry_run,
    }


def import_codex_sessions(
    source_dir: Optional[Path | str],
    home: Path | str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    src = Path(source_dir) if source_dir else (Path.home() / ".codex" / "sessions")
    return import_agent_sessions("codex", src, home, dry_run=dry_run)


def import_claude_sessions(
    source_dir: Optional[Path | str],
    home: Path | str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    src = Path(source_dir) if source_dir else (Path.home() / ".claude" / "projects")
    return import_agent_sessions("claude", src, home, dry_run=dry_run)
