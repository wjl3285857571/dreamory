"""Local read-only diagnostics. Never return memory text, identifiers or exception messages."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import corrections, dream, evolution, review


def _local(home, path):
    if path.is_symlink() or not path.resolve().is_relative_to(home.resolve()):
        raise ValueError("outside data directory")
    return path


def _capture(home):
    latest = None
    turns = 0
    for raw in _local(home, home / "dreaming/raw").glob("*.jsonl"):
        _local(home, raw)
        parsed = dream._parse_raw_file(raw)
        if parsed["bad_lines"] or parsed["error"]:
            raise ValueError
        for row in parsed["turns"]:
            ts = dt.datetime.fromisoformat(row["ts"].replace("Z", "+00:00")).astimezone()
            latest = ts if latest is None else max(latest, ts)
            turns += 1
    return {"status": "ok" if turns else "unknown", "turns": turns,
            "latest": latest.isoformat() if latest else None}


def _corrections(home):
    count = 0
    for path in _local(home, home / "dreaming/corrections").glob("*.json"):
        raw = home / "dreaming/raw" / (path.stem + ".jsonl")
        _local(home, raw)
        _local(home, path)
        corrections._apply(raw.read_text(encoding="utf-8"), json.loads(path.read_text(encoding="utf-8")))
        count += 1
    return {"status": "ok", "verified_files": count}


def _synthesis(home):
    path = _local(home, home / "dreams/SYNTHESIS.md")
    if not path.is_file():
        return {"status": "unknown"}
    errors = dream.synthesis_health_errors(path.read_text(encoding="utf-8"))
    return {"status": "error" if errors else "ok", "issues": len(errors)}


def _nightly(home):
    dates = []
    for p in _local(home, home / "dreams").glob("????-??-??.md"):
        _local(home, p)
        date = dt.date.fromisoformat(p.stem)
        if not p.read_text(encoding="utf-8").lstrip().startswith("# " + p.stem):
            raise ValueError
        dates.append(date)
    for path in _local(home, home / "dreaming/raw").glob("*.jsonl"):
        _local(home, path)
    missed = dream.missed_dream_dates(home, today=dt.date.today())
    return {"status": "error" if missed else ("ok" if dates else "unknown"),
            "latest_diary": max(dates).isoformat() if dates else None, "missing": missed}


def _ledger(home):
    entries = 0
    for path in evolution._ledger_files(home):
        _local(home, path)
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                if not isinstance(json.loads(line), dict):
                    raise ValueError
                entries += 1
    return {"status": "ok" if entries else "unknown", "events": entries}


def _reviews(home):
    records = review._load(home)
    path = _local(home, home / "dreams/SYNTHESIS.md")
    if not path.is_file():
        return {"status": "error" if records else "unknown"}
    rows = list(review._entries(home, path.read_text(encoding="utf-8"), records))
    changed = sum(r["state"] == "changed" for r in rows)
    return {"status": "error" if changed else "ok", "changed": changed,
            "withdrawn": sum(r["state"] == "withdraw" for r in rows),
            "expired": sum(r["state"] == "expired" for r in rows)}


def doctor(home: Path) -> dict:
    checks = {}
    for name, inspect in (("capture", _capture), ("corrections", _corrections),
                          ("synthesis", _synthesis), ("nightly", _nightly), ("ledger", _ledger), ("reviews", _reviews)):
        try:
            checks[name] = inspect(home)
        except (ValueError, OSError, TypeError, KeyError, OverflowError, RuntimeError):
            checks[name] = {"status": "error"}
    statuses = {v["status"] for v in checks.values()}
    status = "error" if "error" in statuses else "unknown" if "unknown" in statuses else "ok"
    return {"status": status, "checks": checks}
