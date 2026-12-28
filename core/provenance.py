"""Read-only evidence from recorded changes. A link never certifies a claim."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import dream, review, search



def _history(home, name):
    directory = home / "dreams" / dream.CHANGES_DIRNAME
    if directory.is_symlink():
        raise ValueError
    events = []
    for path in sorted(directory.glob("????-??-??.json")):
        if path.is_symlink() or not path.is_file():
            raise ValueError
        date = dt.date.fromisoformat(path.stem).isoformat()
        order = json.loads(path.read_text(encoding="utf-8"))
        if order["date"] != date or not isinstance(order["ops"], list):
            raise ValueError
        for op in order["ops"]:
            if not isinstance(op, dict):
                raise ValueError
            if op.get("name") == name:
                events.append((date, op))
    return events


def trace_entry(home: Path, name: str) -> dict:
    """Require an exact current title and explicit evidence. Do not infer from prose."""
    try:
        syn = home / "dreams" / dream.SYNTHESIS_FILENAME
        if syn.is_symlink() or syn.parent.is_symlink():
            raise ValueError
        raw = syn.read_text(encoding="utf-8")
        lines = raw.splitlines()
        matches = [e for e in dream._synthesis_spans(lines)["entries"] if e["name"] == name]
        if len(matches) != 1:
            return {"ok": False, "status": "ambiguous" if matches else "not_found"}
        entry = matches[0]
        body = "\n".join(dream._entry_body_lines(lines, entry))
        events = _history(home, name)
        timeline = []
        for date, op in events:
            action = op["op"]
            if action not in dream.CHANGES_OPS:
                raise ValueError
            timeline.append({"date": date, "op": action})
        report = {"ok": False, "status": "unverified", "history": timeline,
                  "has_latest_ref": bool(events and events[-1][1].get("source_ref"))}
        reviewed = review.status(home, raw, name)
        if reviewed and reviewed["state"] in ("changed", "withdraw", "expired"):
            return dict(report, status=reviewed["state"])
        if reviewed and reviewed["ref"]:
            result = search.RawSearch(home).trace(reviewed["ref"])
            if not result["ok"]:
                return dict(report, status=result["error"])
            return dict(report, ok=True, status="linked", source=result, scope="manual",
                        source_kind="unknown", has_latest_ref=True)
        if reviewed and reviewed["corrected"]:
            return dict(report, status="corrected")
        if not events:
            return report
        from .capacity import expand
        body = expand(home, name, body)
        # Compare the recorded edit chain. A full rewrite can also explain a gap.
        known = None
        for _, change in events:
            if change["op"] == "add":
                if known is not None:
                    return dict(report, status="history_conflict")
                known = expand(home, name, change["body"])
            elif change["op"] == "modify" and known is not None:
                if not change["old"] or change["old"] not in known:
                    return dict(report, status="history_conflict")
                known = known.replace(change["old"], change["new"], 1)
            elif change["op"] != "modify":
                known = None
        if known is not None and known.strip() != body.strip():
            return dict(report, status="content_changed")
        _, op = events[-1]
        if op["op"] not in ("add", "modify"):
            report["status"] = "review_required"
            return report
        expected = op.get("body" if op["op"] == "add" else "new")
        if op["op"] == "add" and expected:
            expected = expand(home, name, expected)
        if op.get("section") != entry["section"] or not expected or expected.strip() not in body:
            report["status"] = "content_changed"
            return report
        if op.get("valid_until") and dt.date.fromisoformat(op["valid_until"]) < dt.date.today():
            return dict(report, status="expired")
        ref = op.get("source_ref")
        if not ref:
            return report
        result = search.RawSearch(home).trace(ref)
        if not result["ok"]:
            return dict(report, status=result["error"])
        kind = op.get("source_kind", "unknown")
        if kind not in dream.SOURCE_KINDS or (kind == "statement" and result["field"] != "user"):
            return dict(report, status="review_required")
        return dict(report, ok=True, status="linked", source_kind=kind, source=result,
                    scope="entry" if op["op"] == "add" else "fragment")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return {"ok": False, "status": "unreadable"}
