"""Version-bound provenance in sealed rehearsal generations. Never infer identity by text."""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import provenance, shadow


def active(row):
    scope = row["scope"]
    return scope == "core" or scope.startswith(("agents/", "topics/"))


def _stamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp required")
    stamp = dt.datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp


def alias_id(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 128:
        raise ValueError("invalid alias")
    return shadow._hash(" ".join(value.casefold().split()).encode())


def annotate(rows, previous, annotations):
    """Metadata comes from the operator. Only exact, reviewed aliases participate in lookup."""
    for key, row in rows.items():
        old = previous.get(key, {})
        if old.get("revision") == row["revision"]:
            for field in ("proposed_at", "effective_at", "aliases"):
                if field in old:
                    row[field] = old[field]
    for key, (revision, meta) in annotations.items():
        row = rows.get(key)
        if (not row or revision != row["revision"] or not isinstance(meta, dict)
                or not meta.keys() <= {"proposed_at", "effective_at", "aliases"}):
            raise ValueError("invalid annotation")
        if "aliases" in meta:
            if not isinstance(meta["aliases"], list):
                raise ValueError("expected a list of aliases")
            row["aliases"] = sorted({alias_id(a) for a in meta["aliases"]})
        for field in ("proposed_at", "effective_at"):
            if field in meta:
                _stamp(meta[field])
                row[field] = meta[field]
        if ("proposed_at" in row and "effective_at" in row
                and _stamp(row["proposed_at"]) > _stamp(row["effective_at"])):
            raise ValueError("reversed dates")
    now = dt.datetime.now(dt.timezone.utc)
    for row in rows.values():
        if active(row) and row.get("effective_at") and _stamp(row["effective_at"]) > now:
            row.update(scope="pending", reason="future")


def hold_copies(rows, previous, held, held_refs):
    """Exact copies are not independent evidence. Retain holds even if a title disappears."""
    ends = {}
    for k, row in rows.items():
        if row["until"]:
            for token in (row["digest"], row.get("source_ref")):
                if token:
                    ends[token] = min(row["until"], ends.get(token, row["until"]))
        if row["scope"] == "blocked":
            held.add(row["digest"])
            if row.get("source_ref"):
                held_refs.add(row["source_ref"])
        prior = previous.get(k)
        if prior and prior["revision"] != row["revision"] and row.get("review") in (
                "withdraw", "correct", "expired", "changed"):
            held.add(prior["digest"])
            if prior.get("source_ref"):
                held_refs.add(prior["source_ref"])
    for row in rows.values():
        for token in (row["digest"], row.get("source_ref")):
            if token in ends and (not row["until"] or ends[token] < row["until"]):
                row["until"] = ends[token]
        if ((row["digest"] in held or row.get("source_ref") in held_refs)
                and row["scope"] not in ("blocked", "superseded")
                and row.get("review") not in ("restore", "correct")):
            row.update(scope="blocked", reason="copy")


def bind(rows, graph, additions):
    """Trusted operator edges are immutable for a given child revision; grants never flow up."""
    for key, (revision, refs) in additions.items():
        tag = key + ":" + revision
        if (not refs or not isinstance(refs, dict) or rows.get(key, {}).get("revision") != revision
                or any(p not in rows or rows[p]["revision"] != v for p, v in refs.items())
                or (tag in graph and graph[tag] != refs)):
            raise ValueError("stale or conflicting dependency")
        graph[tag] = dict(refs)
    # Resolve ancestors before their summaries. A stale edge blocks the whole derived entry.
    pending = {k: graph[k + ":" + r["revision"]] for k, r in rows.items()
               if k + ":" + r["revision"] in graph}
    while pending:
        ready = sorted(k for k, refs in pending.items() if pending.keys().isdisjoint(refs))
        if not ready:
            raise ValueError("circular dependency")
        for key in ready:
            row = rows[key]
            refs = pending.pop(key)
            row["depends"] = refs
            for parent, rev in refs.items():
                src = rows.get(parent)
                if (not src or rev != src["revision"] or not active(src)
                        or src["scope"] not in ("core", row["scope"])
                        or src["kind"] in ("proposal", "history", "quote")
                        or src.get("context_only")):
                    if row["scope"] != "superseded":
                        row.update(scope="blocked", reason="dependency")
                    break
                if src["until"] and (not row["until"] or src["until"] < row["until"]):
                    row["until"] = src["until"]


def propagate(rows, graph, additions, held, held_refs):
    """A copy can itself feed another summary. Iterate until visibility and deadlines settle."""
    bind(rows, graph, additions)
    while True:
        before = [(r["scope"], r["until"]) for r in rows.values()]
        hold_copies(rows, {}, held, held_refs)
        if graph:
            bind(rows, graph, {})
        # Both operations only narrow visibility or move a deadline earlier.
        if before == [(r["scope"], r["until"]) for r in rows.values()]:
            return


def validate(doc):
    """Check the references used by new readers even in a newly copied directory."""
    def identifier(value):
        if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError("invalid metadata identifier")

    if "parent" in doc:
        identifier(doc["parent"])
    for key in ("held", "held_refs", "personal_digests"):
        for token in doc.get(key, []):
            identifier(token)
    for tag, target in doc["superseded"].items():
        identifier(target["id"])
        identifier(target["revision"])
        for value in tag.split(":"):
            identifier(value)
    graph = doc.get("dependencies", {})
    for tag, refs in graph.items():
        child, revision = tag.split(":")
        identifier(child)
        identifier(revision)
        for parent, rev in refs.items():
            identifier(parent)
            identifier(rev)
    rows = doc["entries"]
    if "maintenance" in doc and (doc["maintenance"].keys() != rows.keys()
                                 or dict(Counter(doc["maintenance"].values())) != doc["summary"]["maintenance"]):
        raise ValueError("invalid evidence index")
    for project in doc.get("projects", ()):
        identifier(project)
    for group, members in doc.get("catalog", {}).items():
        identifier(group)
        if (not members or sorted(set(members)) != members
                or any(k not in rows or not rows[k]["parts"] for k in members)):
            raise ValueError("invalid project reference")
    for key, row in rows.items():
        identifier(row["revision"])
        identifier(row["digest"])
        for value in row.get("aliases", []):
            identifier(value)
        if "continuity" in row:
            if row["continuity"] not in ("open", "recent"):
                raise ValueError("invalid continuity")
            _stamp(row["recorded_at"])
        if "source_ref" in row:
            identifier(row["source_ref"])
        for date in ("proposed_at", "effective_at"):
            if date in row:
                _stamp(row[date])
        tag = key + ":" + row["revision"]
        if row.get("depends") != graph.get(tag) or row.get("superseded_by") != doc["superseded"].get(tag):
            raise ValueError("inconsistent relationship")
    if graph or doc.get("held") or doc.get("held_refs"):
        # Reapply the graph to metadata only. A derived row cannot outlive or
        # broaden the scope of its input, even when a manifest has been rehashed.
        checked = {k: dict(row) for k, row in rows.items()}
        propagate(checked, graph, {}, set(doc.get("held", ())), set(doc.get("held_refs", ())))
        if checked != rows:
            raise ValueError("unsafe dependency")


def chain(directory):
    """Old copies may be incomplete. Never follow an arbitrary path from a manifest."""
    path = Path(directory)
    visited = set()
    while True:
        if path.name in visited:
            raise ValueError("cyclic history")
        doc = shadow.verify(path)
        visited.add(path.name)
        yield path, doc
        parent = doc.get("parent")
        if not parent:
            return
        if not re.fullmatch("[0-9a-f]{64}", parent):
            raise ValueError("invalid parent")
        path = path.parent / parent
        if not path.exists():
            return


def recorded_refs(home):
    """Only inspect explicit change pointers. Never invent evidence from title matches."""
    import json

    latest = {}
    for path in sorted((home / "dreams/changes").glob("????-??-??.json")):
        order = json.loads(path.read_bytes())
        if not isinstance(order, dict) or not isinstance(order.get("ops"), list):
            raise ValueError("invalid recorded changes")
        for op in order["ops"]:
            if not isinstance(op, dict):
                raise ValueError("invalid recorded change")
            if op.get("name"):
                latest[op["name"]] = op.get("source_ref")
    return latest


def evidence(directory, row):
    """Metadata only. Links and summaries do not by themselves confirm a decision."""
    from .search import RawSearch
    if (not active(row) or (row["until"] and dt.date.fromisoformat(row["until"]) < dt.date.today())):
        return {"status": "hidden"}
    content = "".join((directory / p).read_text(encoding="utf-8") for p in row["parts"])
    name, _, body = content.partition("\n")
    home = directory / "archive" / row["origin"]
    proof = provenance.trace_entry(home, name)
    out = {"status": proof["status"], "assertion": "unconfirmed"}
    if proof.get("history"):
        out["changes"] = proof["history"]
    if proof["ok"]:
        src = proof["source"]
        ref = src["source_ref"]
        actual = RawSearch(home).trace(ref, show_text=True)
        if not actual["ok"] or not isinstance(actual.get("text"), str) or not actual["text"].strip():
            return {"status": "missing_or_changed", "assertion": "unconfirmed"}
        out.update(ref=ref, field=src["field"], line=src["view_line"],
                   kind=proof["source_kind"], coverage=proof["scope"])
        try:
            _stamp(src.get("ts"))
            out["recorded_at"] = src["ts"]
        except ValueError:
            out["recorded_at"] = None
        if (proof["scope"] == "entry" and proof["source_kind"] == "statement"
                and src["field"] == "user" and body.strip() == actual["text"].strip()
                and not row.get("context_only") and row["kind"] == "decision"):
            out["assertion"] = "direct_statement"
    return out


def distinct_sources(directory, keys):
    """Collapse exact mirrors. A remaining reference is a pointer, never an independent vote."""
    directory = Path(directory)
    rows = shadow.verify(directory)["entries"]
    shadow.require_current(directory)
    refs = {}
    for key in sorted(keys):
        row = rows[key]
        proof = evidence(directory, row)
        if "ref" in proof:
            refs.setdefault(row["digest"], proof["ref"])
    return sorted(set(refs.values()))


def _successor(rows, history, key):
    """Follow only version-matching replacements. Missing titles need one unambiguous link."""
    seen = set()
    while key not in seen:
        seen.add(key)
        row = rows.get(key)
        if row is None:
            candidates = [v for tag, v in history.items() if tag.split(":")[0] == key]
            if len(candidates) != 1:
                return None
            target = candidates[0]
        elif row["scope"] == "superseded":
            target = row["superseded_by"]
        else:
            return key
        key = target["id"]
        if rows.get(key, {}).get("revision") != target["revision"]:
            return None
    return None


def _version_at(directory, doc, cursor, stamp):
    """Require a dated, unambiguous chain of previously visible versions in this same scope."""
    if stamp > dt.datetime.now(dt.timezone.utc):
        return None
    row = doc["entries"][cursor]
    scope = row["scope"]
    if not row.get("effective_at"):
        return None
    start = _stamp(row["effective_at"])
    if start <= stamp:
        return directory, cursor, row

    previous = defaultdict(list)
    for tag, target in doc["superseded"].items():
        previous[target["id"], target["revision"]].append(tag.split(":"))
    # Walk backwards once. Never read past withdrawn or corrected authority.
    for path, past in chain(directory):
        parents = previous[cursor, row["revision"]]
        if len(parents) != 1 or row.get("review") in ("correct", "restore"):
            return None
        key, revision = parents[0]
        prior = past["entries"].get(key)
        if not prior or (key == cursor and prior["revision"] == row["revision"]):
            continue
        if prior["revision"] != revision:
            return None
        if prior["scope"] == "superseded":
            continue
        if (prior["scope"] != scope or not prior.get("effective_at") or prior.get("depends")
                or prior.get("context_only") or prior["digest"] in doc.get("held", ())
                or prior.get("source_ref") in doc.get("held_refs", ())
                or (prior["until"] and dt.date.fromisoformat(prior["until"]) < dt.date.today())):
            return None
        then = _stamp(prior["effective_at"])
        if then >= start:
            return None
        if then <= stamp:
            return path, key, prior
        cursor, row, start = key, prior, then
    return None


def lookup(directory, key, *, agent, topics=(), when=None):
    """Offline, scoped as-of lookup. Use the current grant even for historical requests."""
    if not isinstance(agent, str) or not shadow.NAME.fullmatch(agent):
        raise ValueError("invalid agent")
    topics = shadow.checked_topics(topics)
    directory = Path(directory)
    doc = shadow.verify(directory)
    shadow.require_current(directory)
    rows = doc["entries"]
    if shadow.managed(directory):
        return None
    cursor = _successor(rows, doc["superseded"], key)
    if not cursor:
        return None
    live = rows[cursor]
    if not shadow.permitted(live, agent, topics) or live.get("context_only"):
        return None
    result = (directory, cursor, live) if when is None else _version_at(directory, doc, cursor, _stamp(when))
    if result is None:
        return None
    path, item, row = result
    from .organize import restricted
    title, body = shadow.VerifiedView(path).read(item, row)
    personal = row.get("personal") or restricted(title + "\n" + body)
    if shadow.context_only(title, body) or not shadow.permitted(row, agent, topics):
        return None
    if personal and row["scope"] != "agents/" + agent:
        return None
    shadow.require_current(directory)
    return dict(id=item, revision=row["revision"], text=body, **({"owner": agent} if personal else {}),
                context_only="history" if when is not None else None, effective_at=row.get("effective_at"))


def timeline(directory, key):
    """Only explicit replacement links connect different titles. Never return past bodies."""
    directory = Path(directory)
    doc = shadow.verify(directory)
    shadow.require_current(directory)
    links = defaultdict(set)
    for old, target in doc["superseded"].items():
        previous = old.split(":")[0]
        links[previous].add(target["id"])
        links[target["id"]].add(previous)
    family = set()
    todo = [key]
    while todo:
        node = todo.pop()
        if node not in family:
            family.add(node)
            todo.extend(links[node] - family)
    events, last = [], {}
    # Keep only the requested fields, not every generation's archive and receipt catalog.
    versions = []
    for path, doc_at_time in chain(directory):
        versions.append((path, {k: doc_at_time["entries"].get(k) for k in family},
                         doc_at_time.get("night", {}).get("date")))
        complete = not doc_at_time.get("parent")
    for path, rows, night in reversed(versions):
        for item in sorted(family):
            row = rows[item]
            state = None if not row else {k: row.get(k) for k in (
                "revision", "kind", "scope", "until", "origin", "superseded_by", "depends", "reason",
                "proposed_at", "effective_at", "review")}
            if state == last.get(item):
                continue
            last[item] = state
            events.append(dict(id=item, generation=path.name, night=night, state=state))
    if not events:
        raise ValueError("unknown item")
    refs = distinct_sources(directory, family & doc["entries"].keys())
    return dict(family=sorted(family), events=events, evidence=refs,
                complete=complete)


def impact(doc, key):
    """Conservative preview includes copies, conflicts, and transitive derivatives."""
    rows = doc["entries"]
    if key not in rows:
        raise ValueError("unknown item")
    keys = {key}
    while True:
        digests = {rows[k]["digest"] for k in keys}
        groups = {rows[k]["conflict"] for k in keys if rows[k].get("conflict")}
        refs = {rows[k]["source_ref"] for k in keys if rows[k].get("source_ref")}
        more = {k for k, r in rows.items() if r["digest"] in digests or r.get("conflict") in groups
                or r.get("source_ref") in refs or keys.intersection(r.get("depends", {}))}
        if more <= keys:
            break
        keys.update(more)
    return [dict(id=k, **{f: rows[k][f] for f in ("revision", "scope", "origin")}) for k in sorted(keys)]


def plan(before, after, parent, *, usage=None):
    """Deterministic nightly diff; suggestions never grant a route or erase an original."""
    old, rows = before["entries"], after["entries"]
    changes, queue = [], []
    counts = Counter(r["digest"] for r in rows.values())
    topics = defaultdict(set)
    for row in rows.values():
        if row["scope"].startswith("topics/"):
            topics[row["group"]].add(row["scope"])
    for key in sorted(old.keys() | rows.keys()):
        a, b = old.get(key), rows.get(key)
        if not b:
            reason = "removed"
        elif not a:
            reason = "added"
        elif a["revision"] != b["revision"]:
            reason = "revised"
        elif a["scope"] != b["scope"] or a["until"] != b["until"]:
            reason = "visibility"
        elif any(a.get(k) != b.get(k) for k in ("proposed_at", "effective_at", "aliases", "depends", "source_ref",
                                                        "continuity", "recorded_at")):
            reason = "metadata"
        else:
            reason = None
        if reason:
            changes.append(dict(id=key, reason=reason, previous=a and a["revision"],
                                previous_scope=a and a["scope"], current=b and b["revision"],
                                scope=b and b["scope"]))
        if not b:
            continue
        hints = []
        if b["scope"] in ("pending", "conflict", "blocked"):
            hints.append(b.get("reason", b["scope"]))
        if counts[b["digest"]] > 1:
            hints.append("duplicate")
        if b["until"] and dt.date.fromisoformat(b["until"]) < dt.date.today():
            hints.append("expired")
        if usage is not None and key in usage and active(b):
            count = usage[key]
            if type(count) is not int or count < 0:
                raise ValueError("invalid observation count")
            if count <= 1:
                hints.append("unused" if not count else "single_use")
        if hints:
            scopes = topics[b["group"]]
            eligible = b["scope"] == "pending" and not b.get("reason") and not b.get("personal")
            hint = next(iter(scopes)) if eligible and len(scopes) == 1 else None
            suggestions = {"pending": "review_scope", "conflict": "compare_sources",
                           "duplicate": "verify_copy", "expired": "review_expiry",
                           "unused": "consider_archive", "single_use": "check_frequency"}
            queue.append(dict(id=key, revision=b["revision"], reasons=hints,
                              check=after.get("maintenance", {}).get(key, "unverified"),
                              suggestions=sorted({suggestions.get(h, "review_source") for h in hints}),
                              topic=b["group"], suggested_scope=hint))
    unchanged = all(files["dreams/SYNTHESIS.md"] == before["sources"][name]["dreams/SYNTHESIS.md"]
                    for name, files in after["sources"].items())
    return dict(rollback=parent, unchanged=unchanged, changes=changes, queue=queue)
