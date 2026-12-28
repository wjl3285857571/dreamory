"""Review a sealed snapshot locally. No writes to the source or live delivery switch."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from core import lineage, provenance, shadow


def _text(directory, row):
    return b"".join((directory / p).read_bytes() for p in row["parts"]).decode()


def inventory(directory):
    """Metadata only. Even the heading can be sensitive."""
    directory = Path(directory)
    doc = shadow.verify(directory)
    items = []
    for key, row in sorted(doc["entries"].items()):
        state = row["scope"]
        trace = "hidden"
        if state not in ("blocked", "superseded"):
            name = _text(directory, row).partition("\n")[0]
            trace = provenance.trace_entry(directory / "archive" / row["origin"], name)["status"]
        items.append(dict(id=key, revision=row["revision"], origin=row["origin"],
                          scope=state, kind=row["kind"], trace=trace,
                          check=doc.get("maintenance", {}).get(key, "unverified"),
                          conflict=row.get("conflict"), until=row["until"]))
    return items


def revise(directory, actions, *, max_bytes=None, annotations=None, supersede=None, dependencies=None):
    """Rebuild beside a frozen snapshot. Only explicit operator choices enter this API."""
    directory = Path(directory)
    doc = shadow.verify(directory)
    root = directory.resolve().parent
    rows = doc["entries"]
    routes = {k: (r["revision"], r["scope"]) for k, r in rows.items()
              if r["scope"] == "core" or r["scope"].startswith(("topics/", "agents/"))}
    choices = {}
    for key, (revision, scope) in actions.items():
        row = rows.get(key)
        if not row or row["revision"] != revision or row["scope"] in ("blocked", "superseded"):
            raise ValueError("stale or unavailable entry")
        if scope == "pending":
            routes.pop(key, None)
            continue
        if row["scope"] == "conflict":
            group = row["conflict"]
            if group in choices:
                raise ValueError("conflicting choices")
            choices[group] = key
        routes[key] = (revision, scope)

    sources = {s: directory / "archive" / s for s in doc["sources"]}
    # Fresh build validates every file. No links to the writable source or mutable policy.
    with shadow.workspace(root) as temp:
        result = shadow.build(sources, Path(temp) / "out", previous=directory, routes=routes,
                              choices=choices, annotations=annotations, supersede=supersede,
                              dependencies=dependencies)
        stage = Path(temp) / "out" / result["generation"]
        updated = shadow.verify(stage)
        if updated["sources"] != doc["sources"]:
            raise ValueError("copy mismatch")
        for key, (_, scope) in actions.items():
            target = updated["entries"][key]
            if scope != "pending" and target["scope"] != scope:
                raise ValueError("requested placement not possible")
        if not (annotations or supersede or dependencies):
            allowed = {r["id"] for key in actions for r in lineage.impact(doc, key)}
            delta = lineage.plan(doc, updated, directory.name)["changes"]
            if any(r["id"] not in allowed for r in delta):
                raise ValueError("additional impact requires review")
        return shadow.publish_generation(directory, doc, stage, max_bytes=max_bytes)


def _interactive(directory, items, max_bytes):
    """Keep controls separate from untrusted documents and require the full action on stdin."""
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("terminal required")
    entries = shadow.verify(directory)["entries"]
    choices = {}
    displayed = {i: item for i, item in enumerate(items, 1)
                 if item["scope"] not in ("blocked", "superseded")}
    for i, item in displayed.items():
        print(i, item["origin"], item["scope"], item["kind"], item["trace"],
              (item["conflict"] or "")[:12], file=sys.stderr)
    while True:
        print("输入序号查看条目，输入 save 生成新副本，输入 quit 放弃。", file=sys.stderr)
        reply = sys.stdin.readline().strip()
        if not reply or reply == "quit":
            return directory
        if reply == "save":
            return revise(directory, choices, max_bytes=max_bytes) if choices else directory
        item = displayed[int(reply)]
        key = item["id"]
        shadow.require_current(directory)
        text = _text(directory, entries[key])
        # Escape terminal controls and bidirectional formatting in untrusted material.
        safe = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)
        print("仅供核对的记忆内容", json.dumps(safe, ensure_ascii=False), file=sys.stderr)
        print("输入 core、topics/英文名、agents/英文名 或 pending。回车跳过。", file=sys.stderr)
        target = sys.stdin.readline().strip()
        if not target:
            continue
        from .audit import preview
        print(json.dumps(preview(directory, key, "route", target), indent=2), file=sys.stderr)
        confirm = key[:12] + " " + target
        print("确认此次选择请输入", confirm, file=sys.stderr)
        if sys.stdin.readline().strip() != confirm:
            raise ValueError("not confirmed")
        choices[key] = (item["revision"], target)


def command(args):
    try:
        directory = Path(args.generation)
        items = inventory(directory)
        if args.interactive:
            directory = _interactive(directory, items, args.max_bytes)
            items = inventory(directory)
        print(json.dumps(dict(ok=True, generation=directory.name, items=items)))
        return 0
    except shadow.SnapshotLimit:
        print(json.dumps({"ok": False, "error": "snapshot_limit_exceeded"}))
        return 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, EOFError):
        print(json.dumps({"ok": False, "error": "review_unavailable_or_not_confirmed"}))
        return 1
