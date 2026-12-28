"""Opt-in capacity fallback. Resolve archived content only through a visible entry."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from . import dream
from .locking import file_lock


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _read_files(folder):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("invalid directory")
    result = {}
    for path in folder.iterdir():
        if path.name not in dream.STAGING_FILES or path.is_symlink() or not path.is_file():
            raise ValueError("unsafe staged product")
        result[path.name] = path.read_bytes()
    return result


def _write(folder, data):
    for name, raw in data.items():
        with (folder / name).open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())


def _receipt(data):
    return _hash(json.dumps({k: _hash(v) for k, v in data.items()}, sort_keys=True).encode())


def _read(home, receipt):
    if not re.fullmatch(r"[0-9a-f]{64}", receipt):
        raise ValueError("invalid receipt")
    root = home / "dreaming" / "capacity"
    if root.is_symlink() or root.parent.is_symlink():
        raise ValueError("unsafe store")
    data = _read_files(root / receipt)
    if _receipt(data) != receipt:
        raise ValueError("damaged original")
    return data


def _save(home, data):
    root = home / "dreaming" / "capacity"
    if root.is_symlink():
        raise ValueError("unsafe store")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    receipt = _receipt(data)
    dest = root / receipt
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=root) as temp:
            _write(Path(temp), data)
            Path(temp).rename(dest)
    if _read(home, receipt) != data:
        raise ValueError("receipt mismatch")
    return receipt


def _sections(text):
    lines = text.splitlines()
    for span in dream._synthesis_spans(lines)["entries"]:
        yield span, "\n".join(dream._entry_body_lines(lines, span))


def original(home, receipt, name):
    """Privileged offline audit only. Never use this to bypass the visibility filter."""
    data = _read(Path(home), receipt)
    if dream.CHANGES_FILENAME in data:
        for op in json.loads(data[dream.CHANGES_FILENAME])["ops"]:
            if op["op"] == "add" and op["name"] == name:
                return op["body"]
    else:
        for span, body in _sections(data[dream.SYNTHESIS_FILENAME].decode()):
            if span["name"] == name:
                return body
    raise ValueError("entry not found")


def expand(home, title, body):
    """Resolve the exact first-line pointer plus any generated demotion note."""
    if not body.startswith("〔详见归档 "):
        return body
    ref, sep, suffix = body.partition("\n")
    if sep and not suffix.startswith("> 已降权（"):
        raise ValueError("unrecognized archive suffix")
    match = re.fullmatch(r"〔详见归档 ([A-Za-z0-9_-]{43})〕", ref)
    if not match:
        if ref.startswith("〔详见归档 "):
            raise ValueError("invalid reference")
        return body
    receipt = base64.urlsafe_b64decode(match[1] + "=").hex()
    if _pointer(receipt) != ref:
        raise ValueError("invalid reference")
    return original(home, receipt, dream._entry_base_name(title)) + sep + suffix


def _pointer(receipt):
    encoded = base64.urlsafe_b64encode(bytes.fromhex(receipt)).decode("ascii").rstrip("=")
    return "〔详见归档 " + encoded + "〕"


def plan_edits(home, baseline, order):
    """Resolve literal edits against archived originals. Do not write before all gates pass."""
    from . import review
    translations, planned = [], {}
    if "〔详见归档 " not in baseline or not any(op["op"] == "modify" for op in order["ops"]):
        return order, planned
    originals = {span["name"]: body for span, body in _sections(baseline)}
    for op in order["ops"]:
        name = op["name"].strip()
        body = originals.get(name, "")
        if op["op"] != "modify" or not body.startswith("〔详见归档 "):
            translations.append(op)
            continue
        row = review.status(home, baseline, name)
        if not row or row["state"] not in ("original", "link", "expire") or row["corrected"]:
            raise ValueError("review required for archived entry")
        ref = body.split("\n", 1)[0]
        old, new = op["old"], op["new"]
        if name in planned or "〔详见归档 " in new or re.search(r"(?m)^#{2,3}\s", new):
            raise ValueError("ambiguous or structural edit")
        previous = expand(home, name, ref)
        if previous == ref or previous.count(old) != 1:
            raise ValueError("stale or ambiguous fragment")
        updated = previous.replace(old, new, 1)
        # Roundtrip through the parser before accepting any transformed document.
        synthetic = f"## {row['section']}\n### {name}\n{updated}"
        if [(s["name"], b) for s, b in _sections(synthetic)] != [(name, updated)]:
            raise ValueError("unrepresentable edit")
        payload = {dream.SYNTHESIS_FILENAME: synthetic.encode()}
        translations.append(dict(op, old=ref, new=_pointer(_receipt(payload))))
        planned[name] = payload
    return dict(order, ops=translations), planned


def publish_edits(home, planned):
    for name, data in planned.items():
        receipt = _save(home, data)
        if original(home, receipt, name) != next(_sections(data[dream.SYNTHESIS_FILENAME].decode()))[1]:
            raise ValueError("archive readback failed")


def _compact(data, current, receipt, pinned):
    """Only new, unpinned bodies may move. No edits to existing facts or ledger fields."""
    skip = pinned | {span["name"] for span, _ in _sections(current.decode())}
    pointer = _pointer(receipt)
    moved = {}
    candidate = data.copy()
    if dream.CHANGES_FILENAME in data:
        order = json.loads(data[dream.CHANGES_FILENAME])
        if any(op["op"] != "add" for op in order["ops"]):
            return None
        for op in order["ops"]:
            body = op["body"]
            if (op["name"] not in skip and dream.PINNED_MARK not in op["name"]
                    and len(body.encode()) > len(pointer.encode())):
                moved[op["name"]] = body
                op["body"] = pointer
        candidate[dream.CHANGES_FILENAME] = json.dumps(order, ensure_ascii=False).encode()
    else:
        text = data[dream.SYNTHESIS_FILENAME].decode()
        lines = text.splitlines(keepends=True)
        for span, body in reversed(list(_sections(text))):
            if (span["name"] in skip or dream.PINNED_MARK in lines[span["start"]]
                    or len(body.encode()) <= len(pointer.encode())):
                continue
            moved[span["name"]] = body
            lines[span["start"]+1:span["end"]] = [pointer + "\n\n"]
        candidate[dream.SYNTHESIS_FILENAME] = "".join(lines).encode()
    return (candidate, moved) if moved else None


def _baseline(home):
    p = home / "dreams" / dream.SYNTHESIS_FILENAME
    if p.is_symlink():
        raise ValueError("unsafe baseline")
    return p.read_bytes() if p.exists() else b""


def _commit(home, date):
    stage = home / "dreaming" / dream.STAGING_DIRNAME / date
    diary = home / "dreams" / (date + ".md")
    if diary.exists() or diary.is_symlink() or stage.parent.is_symlink():
        raise ValueError("already committed or unsafe path")
    data = _read_files(stage)
    base = _baseline(home)
    guard = home / "dreaming" / "capacity" / (date + ".pending")
    stamp = (_receipt(data) + ":" + _hash(base)).encode()
    if guard.is_symlink() or guard.parent.is_symlink():
        raise ValueError("unsafe checkpoint")
    if guard.exists():
        if guard.read_bytes() != stamp or _read(home, _receipt(data)) != data:
            raise ValueError("stale pending operation")
    result = dream._dream_commit(home, date, defer_capacity=True)
    if not result.get("capacity_only"):
        return result
    receipt = _save(home, data)
    if not guard.exists():
        _write(guard.parent, {guard.name: stamp})
    pending = dict(ok=False, pending=True, date=date, receipt=receipt, errors=["capacity"])
    compact = _compact(data, base, receipt, set(dream.load_pinned(home)))
    if not compact:
        return pending
    candidate, moved = compact
    for name, body in moved.items():
        if original(home, receipt, name) != body:
            raise ValueError("cannot recover detail")
    with tempfile.TemporaryDirectory(dir=stage.parent) as temp:
        trial = Path(temp)
        _write(trial, candidate)
        if base != _baseline(home) or data != _read_files(stage) or diary.exists():
            raise ValueError("input changed")
        result = dream._dream_commit(home, date, defer_capacity=True, trial=trial)
    if result.get("capacity_only"):
        return pending
    if result.get("ok"):
        result.update(receipt=receipt, offloaded=len(moved))
        try:
            guard.unlink()
        except OSError:
            result["cleanup_required"] = True
    return result


def commit(home, date):
    """Run under one host writer. Identical retries reuse a verified receipt."""
    home = Path(home)
    try:
        if not date or dream._resolve_date(date)[1]:
            raise ValueError("invalid date")
        lock = home / "dreaming" / "capacity.lock"
        if any(p.is_symlink() for p in (home, lock.parent, lock, home / "dreams")):
            raise ValueError("unsafe workspace")
        with file_lock(lock):
            return _commit(home, date)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError):
        return {"ok": False, "errors": ["capacity_commit_failed"]}
