"""Reviewed corrections for a frozen raw prefix. Capture always sees the original."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
from pathlib import Path


def path_for(raw: Path) -> Path:
    if raw.parent.name != "raw" or raw.parent.parent.name != "dreaming":
        raise ValueError("only local raw sessions can be corrected")
    return raw.parent.parent / "corrections" / (raw.stem + ".json")


def _prefix(text: str, count: int):
    if type(count) is not int or count < 1:
        raise ValueError("invalid prefix length")
    prefix = []
    for line in text.splitlines():
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError("invalid record")
        if row.get("type") == "turn":
            if row.get("turn") != len(prefix) + 1:
                raise ValueError("nonsequential raw turns")
            prefix.append(line)
            if len(prefix) == count:
                return prefix
    raise ValueError("truncated raw prefix")


def fingerprint(text: str, count: int) -> str:
    return hashlib.sha256("\n".join(_prefix(text, count)).encode()).hexdigest()


def _apply(text: str, doc: dict) -> str:
    count = doc["count"]
    if doc["version"] != 1 or fingerprint(text, count) != doc["sha256"]:
        raise ValueError("raw prefix changed")
    edits = doc["edits"]
    if not isinstance(edits, list) or not edits:
        raise ValueError("missing edits")
    replacements = {}
    end = source = 0
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {
            "first", "last", "source_line", "ts", "user", "assistant"
        }:
            raise ValueError("invalid correction")
        first, last, line = edit["first"], edit["last"], edit["source_line"]
        if (any(type(v) is not int for v in (first, last, line))
                or not end < first <= last <= count or line <= source):
            raise ValueError("invalid correction order")
        if any(not isinstance(edit[k], str) or not edit[k].strip()
               for k in ("user", "assistant", "ts")):
            raise ValueError("missing source content")
        if dt.datetime.fromisoformat(edit["ts"].replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("timestamp requires timezone")
        replacements[first] = edit
        end, source = last, line
    out = []
    end = seen = 0
    for line in text.splitlines():
        if seen >= count:
            out.append(line)
            continue
        row = json.loads(line)
        if row.get("type") != "turn":
            out.append(line)
            continue
        seen += 1
        if seen <= end:
            continue
        edit = replacements.get(seen)
        if edit:
            end = edit["last"]
            for k in ("user", "assistant", "ts", "source_line"):
                row[k] = edit[k]
            row["corrected_through"] = end
            row["user_chars"], row["assistant_chars"] = len(row["user"]), len(row["assistant"])
            line = json.dumps(row, ensure_ascii=False)
        out.append(line)
    return "\n".join(out)


def install(raw: Path, count: int, expected: str, edits: list[dict]) -> bool:
    """Create once, refuse conflicting reviews. The original file is never opened for writing."""
    target = path_for(raw)
    doc = dict(version=1, count=count, sha256=expected, edits=edits)
    if target.parent.is_symlink() or target.is_symlink() or raw.is_symlink():
        raise ValueError("refuse symlink")
    _apply(raw.read_text(encoding="utf-8"), doc)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(json.dumps(doc, ensure_ascii=False).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(name, target)
            except FileExistsError:
                if json.loads(target.read_text(encoding="utf-8")) == doc:
                    return False
                raise
        finally:
            name.unlink(missing_ok=True)
    return True


def view(raw: Path, text: str) -> str:
    if raw.parent.name != "raw" or raw.parent.parent.name != "dreaming":
        return text
    target = path_for(raw)
    if raw.is_symlink() or target.parent.is_symlink() or target.is_symlink() or not target.is_file():
        return text
    try:
        return _apply(text, json.loads(target.read_text(encoding="utf-8")))
    except (ValueError, KeyError, TypeError, OSError):
        return text
