"""Local, human-reviewed synthesis overrides. Raw turns and the base draft stay intact."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .locking import file_lock

ACTIONS = ("correct", "withdraw", "expire", "restore", "link")
PREF = re.compile(r"(?:我|本人|用户)(?:现在|已经|目前)?(不再|不|没)?(喜欢|需要|使用|接受)([^，。！？、；\n]{1,32})")
QUOTE = re.compile(r"[《「“\"：]|引用|摘录|转述|收藏|他说|她说|原文")
DATE = dt.date.fromisoformat


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _dir(home):
    base = home / "dreams"
    if base.is_symlink():
        raise ValueError("unsafe workspace")
    return base


def _load(home):
    path = _dir(home) / "reviews.jsonl"
    if path.is_symlink():
        raise ValueError("unsafe review file")
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if not isinstance(event, dict) or event.get("action") not in ACTIONS:
            raise ValueError("bad review file")
        if not isinstance(event.get("body"), str) or any(c in event["body"] for c in "\r\n"):
            raise ValueError("invalid review content")
        records.append(event)
    return records


def _expiries(home):
    changes = _dir(home) / "changes"
    expiry = {}
    if changes.is_symlink():
        raise ValueError("unsafe changes")
    for path in sorted(changes.glob("????-??-??.json")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for op in data["ops"]:
                if op.get("op") == "add":
                    expiry[op["name"]] = (op.get("valid_until"), op["body"].strip())
                elif op.get("op") == "modify" and op.get("valid_until"):
                    expiry[op["name"]] = (op["valid_until"], op["new"].strip())
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return expiry


def _entries(home, raw, records):
    from . import dream
    lines = raw.splitlines()
    deadlines = _expiries(home)
    latest = {e["key"]: e for e in records}
    for span in dream._synthesis_spans(lines)["entries"]:
        name = span["name"]
        key = _hash(name)
        body = "\n".join(dream._entry_body_lines(lines, span))
        base = _hash(json.dumps([span["section"], name, body], ensure_ascii=False))
        event = latest.get(key, {})
        state = "original"
        until, fragment = deadlines.get(name, (None, ""))
        if until and fragment and body.startswith("〔详见归档 ") and fragment not in body:
            from .capacity import expand
            if fragment not in expand(home, name, body):
                until = None
        elif not fragment or fragment not in body:
            until = None
        corrected = False
        if event and event["action"] != "restore":
            if event["base"] != base:
                state = "changed"
            else:
                state = event["action"]
                if event["body"]:
                    corrected = True
                    body = "〔人工订正〕" + event["body"]
                until = event.get("until")
        if until and DATE(until) < dt.date.today() and state not in ("changed", "withdraw"):
            state = "expired"
        revision = _hash(base + json.dumps([event, state, until], sort_keys=True))
        yield dict(span, corrected=corrected, key=key, base=base, revision=revision, state=state, body=body,
                   until=until, ref=event.get("ref", "") if state not in ("changed", "original") else "")


def status(home, raw, name):
    rows = [r for r in _entries(home, raw, _load(home)) if r["name"] == name]
    return rows[0] if len(rows) == 1 else None


def visible(home, raw):
    """Filter both index pointers and content. Never re-inject withdrawn text on a failed read."""
    from . import dream
    try:
        lines = raw.splitlines()
        changes = {}
        for row in _entries(home, raw, _load(home)):
            state = row["state"]
            if state in ("original", "link", "expire") and not row["corrected"]:
                continue
            corrected = state in ("correct", "link", "expire")
            replacement = row["body"] if corrected else ""
            changes[row["name"]] = replacement
            lines[row["start"]:row["end"]] = [None] * (row["end"] - row["start"])
            if corrected:
                lines[row["start"]] = "### " + row["name"] + "\n" + replacement
        if not changes:
            return raw
        out = []
        for line in lines:
            if line is None:
                continue
            match = dream._INDEX_ITEM_RE.match(line)
            if match and dream._entry_base_name(match[1]) in changes:
                value = changes[dream._entry_base_name(match[1])]
                if value:
                    out.append(f"- **{match[1]}** — {value}")
                continue
            out.append(line)
        return "\n".join(out)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _preferences(text):
    if QUOTE.search(text):
        return set()
    return {(verb, obj.strip(), bool(negative)) for negative, verb, obj in PREF.findall(text)}


def scan(home, name=None):
    from . import dream, search
    path = _dir(home) / "SYNTHESIS.md"
    if not path.exists():
        return []
    if path.is_symlink():
        raise ValueError("unsafe synthesis")
    raw = path.read_text(encoding="utf-8")
    entries = list(_entries(home, raw, _load(home)))
    engine = search.RawSearch(home)
    sources = []
    for path in sorted((home / "dreaming/raw").glob("*.jsonl")):
        if path.is_symlink() or not path.resolve().is_relative_to(home.resolve()):
            continue
        for item, text in engine._collect_raw(path, "raw", None, None, None, None):
            if item["field"] == "user":
                anchor = dream._short_sid(item["session_id"]) + "@" + item["ts"][:10]
                sources.append((item["source_ref"], text, _preferences(text), anchor))
    result = []
    for row in entries:
        if name and row["name"] != name:
            continue
        old = _preferences(row["body"])
        conflicts, candidates, anchors = [], [], []
        for ref, text, prefs, anchor in sources:
            if any((v, obj, not neg) in prefs for v, obj, neg in old):
                conflicts.append(ref)
            elif old & prefs or (len(row["name"]) >= 3 and row["name"] in text):
                candidates.append(ref)
            elif anchor in row["body"]:
                anchors.append(ref)
        result.append({k: row[k] for k in ("revision", "state", "until", "ref")} |
                      {"entry": row["name"], "candidates": candidates[:5], "session_hints": anchors[:5], "conflicts": conflicts[:5]})
    return result


def decide(home, name, action, revision, *, ref="", text="", until=None):
    from . import search
    base = _dir(home)
    path = base / "reviews.jsonl"
    if action not in ACTIONS or (base / "SYNTHESIS.md").is_symlink() or not (base / "SYNTHESIS.md").is_file():
        return {"ok": False, "error": "invalid_action_or_workspace"}
    with file_lock(base / ".review.lock"):
        records = _load(home)
        raw = (base / "SYNTHESIS.md").read_text(encoding="utf-8")
        rows = [r for r in _entries(home, raw, records) if r["name"] == name]
        if len(rows) != 1 or rows[0]["revision"] != revision:
            return {"ok": False, "error": "missing_ambiguous_or_stale"}
        row = rows[0]
        body = row["body"][len("〔人工订正〕"):] if row["corrected"] else ""
        if action == "correct":
            if not text.strip() or len(text) > 1000 or "\n" in text or "\r" in text or len(text.splitlines()) != 1:
                return {"ok": False, "error": "single_line_required"}
            body = text.strip()
        elif action == "link":
            source = search.RawSearch(home).trace(ref, show_text=True)
            if not source["ok"]:
                return {"ok": False, "error": "invalid_ref"}
            prefs = _preferences(source["text"])
            if any((v, obj, not neg) in prefs for v, obj, neg in _preferences(row["body"])):
                return {"ok": False, "error": "conflicting_source"}
        elif action == "expire":
            try:
                valid = isinstance(until, str) and DATE(until).isoformat() == until
            except ValueError:
                valid = False
            if not valid:
                return {"ok": False, "error": "invalid_date"}
        if row["state"] in ("withdraw", "changed") and action not in ("restore", "withdraw", "correct"):
            return {"ok": False, "error": "restore_or_correct_first"}
        event = dict(key=row["key"], base=row["base"], action=action, ts=dt.datetime.now().astimezone().isoformat(),
                     body=body if action in ("correct", "expire", "link") else "",
                     ref=ref if action == "link" else row["ref"] if action == "expire" else "",
                     until=until if action == "expire" else row["until"] if action == "link" else None)
        with tempfile.NamedTemporaryFile(dir=base, delete=False) as f:
            tmp = Path(f.name)
            try:
                for record in records + [event]:
                    f.write((json.dumps(record, ensure_ascii=False) + "\n").encode())
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return {"ok": True, "action": action}
