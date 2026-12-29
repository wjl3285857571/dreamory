"""Offline v1 shadow builds. No live host hooks, config or production pointers."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from . import corrections, review
from .locking import file_lock
from .scratch import reap, workspace
from .search import tokenize_text
from .triage import classify, context_only, requested_context

CORE_LIMIT = 16 * 1024
PART_LIMIT = 20 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# Dedicated memory trees only. Never copy the host's home/config or follow links.
PATTERNS = (
    "dreams/**/*.md", "dreams/**/*.json", "dreams/**/*.jsonl",
    "dreaming/raw/*.jsonl", "dreaming/raw-peer/*.jsonl", "raw/codex/*.jsonl",
    "dreaming/codex_capture_offsets.json", "dreaming/history/*.json",
    "dreaming/corrections/*.json", "dreaming/journal.jsonl",
    "dreaming/journal-peer.jsonl", "dreaming/evolution/*.jsonl",
    "dreaming/dream_input/*.synthesis.sha256", "dreaming/section_state.json",
    "dreaming/capacity/*.pending", "dreaming/capacity/*/*.md", "dreaming/capacity/*/*.json",
    "inbox/*.jsonl", "dreams-mirror/**/*.md", "dreams-mirror/**/*.jsonl",
)


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode()


def _write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _files(home):
    for pattern in PATTERNS:
        for path in sorted(home.glob(pattern)):
            rel = path.relative_to(home)
            if any((home / p).is_symlink() for p in (rel, *rel.parents)):
                raise ValueError("unsafe source")
            if not path.is_file():
                raise ValueError("invalid source")
            yield rel.as_posix(), path


def _inventory(home):
    return {key: _hash(p.read_bytes()) for key, p in _files(home)}


def _snapshot(home, dest):
    before = _inventory(home)
    if "dreams/SYNTHESIS.md" not in before:
        raise ValueError("missing synthesis")
    for key, digest in before.items():
        data = (home / key).read_bytes()
        if _hash(data) != digest:
            raise ValueError("source changed")
        _write(dest / key, data)
    if _inventory(dest) != before:
        raise ValueError("copy mismatch")
    return before


def _records(home, files):
    """Retain physical line receipts even when the corrected view has fewer turns."""
    stats = Counter()
    receipts = {}
    for key in files:
        path = home / key
        if key.startswith("dreaming/history/"):
            from . import history
            stats["history_turns"] += len(history.verify(home, path))
            stats["history_files"] += 1
        if key.startswith("dreaming/corrections/"):
            if not (home / "dreaming/raw" / (path.stem + ".jsonl")).is_file():
                raise ValueError("orphan correction")
        if not key.endswith(".jsonl"):
            continue
        raw = path.read_text(encoding="utf-8")
        lines = [line for line in raw.split("\n") if line.strip()]
        receipts[key] = [_hash(line.encode()) for line in lines]
        kind = "global_raw" if key.startswith("raw/") else key.split("/")[-2]
        for line in lines:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("invalid record")
            stats["records"] += 1
            if kind in ("raw", "raw-peer", "global_raw") and "turns" in row:
                stats["session_ends"] += 1
            if kind in ("raw", "raw-peer", "global_raw") and "user" in row:
                stats[kind] += 1
                stats["unassigned_turns"] += 1
            if path.name in ("journal.jsonl", "journal-peer.jsonl"):
                stats[path.stem] += 1
        if key.startswith("dreaming/raw/"):
            patch = corrections.path_for(path)
            if patch.exists():
                fixed = corrections._apply(raw, json.loads(patch.read_text(encoding="utf-8")))
                stats["corrected_files"] += 1
                stats["corrected_view_turns"] += sum(
                    1 for line in fixed.splitlines() if line and "user" in json.loads(line))
    return receipts, stats


def _chunks(text, limit):
    offset = 0
    while offset < len(text):
        piece = text[offset:offset + limit].encode()[:limit].decode("utf-8", errors="ignore")
        if not piece:
            raise ValueError("invalid chunk size")
        yield piece
        offset += len(piece)


def _conflicts(rows, bodies):
    """Group divergent same-title versions and direct opposite preference statements."""
    by_title = defaultdict(list)
    polarities = defaultdict(lambda: defaultdict(set))
    for key, row in rows.items():
        title, _, body = bodies[key].partition("\n")
        by_title[title].append(key)
        if row["kind"] not in ("blocked", "quote", "proposal", "history"):
            for verb, obj, negative in review._preferences(body):
                polarities[verb, obj][negative].add(key)

    groups = []
    for keys in by_title.values():
        if len({rows[k]["digest"] for k in keys}) > 1 and not any(rows[k]["scope"] == "blocked" for k in keys):
            groups.append(set(keys))
    for sides in polarities.values():
        if sides[True] and sides[False]:
            groups.append(sides[True] | sides[False])
    # A shared item can connect two disagreements. Keep such groups pending.
    merged = []
    for group in groups:
        for existing in merged[:]:
            if existing & group:
                group.update(existing)
                merged.remove(existing)
        merged.append(group)
    return merged


def _apply_conflicts(rows, bodies, history, choices):
    groups = _conflicts(rows, bodies)
    used = set()
    for keys in groups:
        group = _hash(_json(sorted((k, rows[k]["revision"]) for k in keys)))
        for k in keys:
            rows[k]["conflict"] = group
        selectable = [k for k in keys if rows[k]["scope"] not in ("superseded", "blocked")]
        if len(selectable) == 1 and len(keys) > 1:
            continue
        chosen = choices.get(group)
        if not chosen:
            for k in selectable:
                rows[k]["scope"] = "conflict"
            continue
        # Only a pair can be resolved with one choice. Larger overlaps need a source review.
        if (len(selectable) != 2 or chosen not in selectable
                or rows[chosen]["scope"] in ("blocked", "pending", "superseded")
                or context_only(*bodies[chosen].split("\n", 1))):
            raise ValueError("ambiguous conflict resolution")
        used.add(group)
        for k in selectable:
            if k != chosen:
                link = {"id": chosen, "revision": rows[chosen]["revision"]}
                history[k + ":" + rows[k]["revision"]] = link
                rows[k].update(scope="superseded", superseded_by=link)
    if set(choices) != used:
        raise ValueError("stale conflict")
    return len(groups)


def _project(stage, doc, previous, routes, supersede, choices, dependencies, annotations):
    """Project reviewed revisions into an isolated, version-bound view."""
    from . import lineage
    sources = doc["sources"]
    history = doc["superseded"]
    graph = dict(previous.get("dependencies", {}))
    prior_rows = previous.get("entries", {})
    rows = {}
    bodies = {}
    titles = defaultdict(list)
    blocked = set()
    for origin in sources:
        home = stage / "archive" / origin
        text = (home / "dreams/SYNTHESIS.md").read_text(encoding="utf-8")
        records = review._load(home)
        refs = lineage.recorded_refs(home)
        latest = {r["key"]: r for r in records}
        entries = list(review._entries(home, text, records))
        if not entries and text.strip():
            raise ValueError("unrecognized synthesis format")
        for entry in entries:
            key = _hash(_json([origin, entry["key"]]))
            if key in rows:
                raise ValueError("ambiguous title in one source")
            from .capacity import expand
            visible = entry["state"] in ("original", "link", "correct", "expire", "restore")
            body = expand(home, entry["name"], entry["body"]) if visible else entry["body"]
            digest = _hash(body.encode())
            if not visible:
                blocked.add(entry["key"])
            titles[entry["key"]].append(key)
            # Group by source section for offline review only. Never infer visibility from a heading.
            group = _hash(_json([origin, entry["section"]]))
            rows[key] = dict(origin=origin, group=group, revision=entry["revision"], digest=digest,
                             kind=classify(entry["name"], body) if visible else "blocked",
                             start=entry["start"], end=entry["end"], until=entry["until"],
                             scope="pending" if visible else "blocked", parts=[])
            if entry["state"] != "original":
                rows[key]["review"] = entry["state"]
            elif (latest.get(entry["key"], {}).get("action") == "restore"
                  and latest[entry["key"]].get("base") == entry["base"]):
                rows[key]["review"] = "restore"
            if visible and (entry["ref"] or (not entry["corrected"] and refs.get(entry["name"]))):
                from .provenance import trace_entry
                proof = trace_entry(home, entry["name"])
                if not proof["ok"]:
                    rows[key].update(scope="blocked", reason="source_unavailable")
                    blocked.add(entry["key"])
                else:
                    rows[key]["source_ref"] = proof["source"]["source_ref"]
            if visible and context_only(entry["name"], body):
                rows[key]["context_only"] = True
            bodies[key] = entry["name"] + "\n" + body
    stats = Counter()
    for title, keys in titles.items():
        if len(keys) > 1 and len({rows[k]["digest"] for k in keys}) == 1:
            stats["duplicate_groups"] += 1
        for key in keys:
            row = rows[key]
            if title in blocked:
                row["scope"] = "blocked"
            elif key in routes:
                revision, scope = routes[key]
                if revision == row["revision"]:
                    if scope != "core" and not re.fullmatch(
                            r"(topics|agents)/[a-z0-9][a-z0-9_-]{0,63}", scope):
                        raise ValueError("invalid scope")
                    row["scope"] = scope
    # Carry exclusions forward even if the successor is later withdrawn or removed.
    for key, row in rows.items():
        link = history.get(key + ":" + row["revision"])
        if link:
            row.update(scope="superseded", superseded_by=link)
    from . import organize
    private_digests = set(previous.get("personal_digests", ()))
    private_digests.update(row["digest"] for key, row in rows.items() if organize.restricted(bodies[key]))
    if private_digests:
        doc["personal_digests"] = sorted(private_digests)
    for key, row in rows.items():
        if row["digest"] in private_digests:
            row["personal"] = True
            if row["scope"] == "core" or row["scope"].startswith("topics/"):
                row.update(scope="pending", reason="owner_required")
        if row["scope"] == "core" and organize.task(bodies[key].partition("\n")[2]):
            row.update(scope="pending", reason="temporary")
    lineage.annotate(rows, prior_rows, annotations)
    held = set(previous.get("held", []))
    held_refs = set(previous.get("held_refs", []))
    lineage.hold_copies(rows, prior_rows, held, held_refs)
    proven = organize.evidence(stage / "archive", rows, bodies)
    stats["conflict_groups"] = _apply_conflicts(rows, bodies, history, choices)
    for key, (prior, target, current) in supersede.items():
        old = prior_rows.get(key) if key == target else rows.get(key, prior_rows.get(key))
        new = rows.get(target)
        link = {"id": target, "revision": current}
        if history.get(key + ":" + prior) == link and new and new["revision"] == current:
            continue
        if (not old or not new or (key == target and current == prior)
                or (target != key and target in supersede) or key + ":" + prior in history
                or new.get("review") in ("correct", "restore")
                or old["revision"] != prior or new["revision"] != current
                or old["scope"] != new["scope"] or old["scope"] in
                ("conflict", "pending", "blocked", "superseded")
                or context_only(*bodies[target].split("\n", 1))):
            raise ValueError("unresolved replacement")
        history[key + ":" + prior] = link
        if key != target and key in rows:
            old.update(scope="superseded", superseded_by=history[key + ":" + prior])
    # Reserve space first. Overflow narrows scope, so propagate after placement
    # and only materialise the final, still-approved blocks.
    blocks = {}
    reserved = 0
    for key, row in rows.items():
        if row["scope"] == "core":
            block = ("### " + bodies[key] + "\n\n").encode()
            if block not in blocks and reserved + len(block) > CORE_LIMIT:
                row["scope"] = "topics/overflow"
                stats["overflow"] += 1
            elif block not in blocks:
                blocks[block] = key
                reserved += len(block)
    organize.continuity(stage / "archive", rows, bodies)
    lineage.propagate(rows, graph, dependencies, held, held_refs)
    if held_refs:
        doc["held_refs"] = sorted(held_refs)
    if held:
        doc["held"] = sorted(held)
    if graph:
        doc["dependencies"] = graph
    core = b"".join(block for block, key in blocks.items() if rows[key]["scope"] == "core")
    for key, row in rows.items():
        content = bodies[key]
        scope = row["scope"]
        stats[scope.split("/")[0]] += 1
        if scope in ("blocked", "superseded"):
            continue
        for i, piece in enumerate(_chunks(content, PART_LIMIT)):
            folder = "pending/" + row["group"] if scope == "pending" else scope
            rel = f"{folder}/{key}-{i}.md"
            _write(stage / rel, piece.encode())
            row["parts"].append(rel)
        if b"".join((stage / p).read_bytes() for p in row["parts"]) != content.encode():
            raise ValueError("projection mismatch")
    maintenance = organize.reconcile(rows, proven)
    if maintenance:
        doc["maintenance"] = maintenance
        stats["maintenance"] = dict(Counter(maintenance.values()))
    catalog = organize.catalog(rows, bodies, doc.get("projects", ()))
    if catalog:
        doc["catalog"] = catalog
        stats["project_groups"] = len(catalog)
    _write(stage / "CORE.md", core)
    stats.update(entries=len(rows), core_bytes=len(core),
                 pending_groups=len({r["group"] for r in rows.values() if r["scope"] == "pending"}))
    return rows, {**stats, "kinds": dict(Counter(row["kind"] for row in rows.values()))}


def _tree(directory):
    files = {}
    for p in directory.rglob("*"):
        if p.is_symlink():
            raise ValueError("unsafe shadow file")
        if p.is_file():
            files[p.relative_to(directory).as_posix()] = _hash(p.read_bytes())
    return files


def verify(directory):
    directory = Path(directory)
    if directory.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}", directory.name):
        raise ValueError("invalid generation")
    tree = _tree(directory)
    if _hash(_json(tree)) != directory.name:
        raise ValueError("damaged generation")
    doc = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if doc["version"] != 1:
        raise ValueError("unsupported generation")
    for origin, files in doc["sources"].items():
        if not NAME.fullmatch(origin) or not isinstance(files, dict):
            raise ValueError("invalid source")
        for rel, digest in files.items():
            if (not rel or Path(rel).is_absolute() or ".." in Path(rel).parts
                    or Path(rel).as_posix() != rel
                    or tree.get(f"archive/{origin}/{rel}") != digest or not digest):
                raise ValueError("invalid archive reference")
    for key, row in doc["entries"].items():
        scope = row["scope"]
        if (row["origin"] not in doc["sources"] or not re.fullmatch(r"[0-9a-f]{64}", key)
                or not re.fullmatch(r"[0-9a-f]{64}", row["group"])
                or not isinstance(row["parts"], list)):
            raise ValueError("invalid entry")
        if scope in ("blocked", "superseded"):
            if row["parts"]:
                raise ValueError("hidden entry has parts")
            continue
        if scope not in ("pending", "core", "conflict") and not re.fullmatch(
                r"(topics|agents)/[a-z0-9][a-z0-9_-]{0,63}", scope):
            raise ValueError("invalid scope")
        folder = "pending/" + row["group"] if scope == "pending" else scope
        if not row["parts"] or any(rel != f"{folder}/{key}-{i}.md" or rel not in tree
                                   for i, rel in enumerate(row["parts"])):
            raise ValueError("invalid part reference")
    from .lineage import validate
    validate(doc)
    return doc


def _control(path):
    return (path.name in (".build.lock", ".read-epoch") and not path.is_symlink()
            and path.is_file() and path.stat().st_nlink == 1)


def _scratch(path):
    return (path.name.startswith(".work-") and not path.is_symlink() and path.is_dir())


def _size(folder):
    size = 0
    for p in folder.rglob("*"):
        if p.is_symlink():
            raise ValueError("unsafe store")
        if p.is_file():
            size += p.stat().st_size
    return size


def storage_usage(root, *, _exclude=None):
    """File bytes, excluding filesystem overhead. Never open or delete abandoned inputs."""
    result = dict(generations=0, retained_bytes=0, scratch_dirs=0, scratch_bytes=0)
    for p in Path(root).iterdir():
        if _control(p) or p == _exclude:
            continue
        if _scratch(p):
            result["scratch_dirs"] += 1
            result["scratch_bytes"] += _size(p)
        elif not p.is_symlink() and p.is_dir() and re.fullmatch(r"[0-9a-f]{64}", p.name):
            result["generations"] += 1
            result["retained_bytes"] += _size(p)
        else:
            raise ValueError("invalid store")
    return result


class SnapshotLimit(ValueError):
    """An offline snapshot would exceed the requested retention limit."""


def _check_budget(root, stage, max_bytes):
    if max_bytes is None:
        return
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("invalid retention limit")
    work = next((p for p in stage.parents if p.parent == root and _scratch(p)), None)
    usage = storage_usage(root, _exclude=work)
    if usage["retained_bytes"] + usage["scratch_bytes"] + _size(stage) > max_bytes:
        raise SnapshotLimit("snapshot limit exceeded")


def require_current(directory):
    """Refuse a session whose reviewed generation has been superseded in this store."""
    if any(before == directory.name for before, _ in _children(directory.parent)):
        raise ValueError("superseded generation")


def _children(root):
    # Called under the write lock. Manifests index the sealed generations,
    # so publication needs only one same-filesystem directory rename.
    for folder in root.iterdir():
        if _control(folder) or _scratch(folder):
            continue
        path = folder / "manifest.json"
        if (folder.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}", folder.name)
                or path.is_symlink() or not path.is_file()):
            raise ValueError("invalid store")
        parent = json.loads(path.read_bytes()).get("parent")
        if parent:
            yield parent, folder.name


def publish_generation(directory, doc, stage, *, check_inputs=None, max_bytes=None, approval=None):
    """Publish a complete, verified rehearsal beside its parent. No live pointer changes."""
    root = directory.resolve().parent
    if os.name == "posix" and (root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid()):
        raise ValueError("private output required")
    if (root / ".build.lock").is_symlink():
        raise ValueError("invalid lock")
    with file_lock(root / ".build.lock"):
        if verify(directory) != doc:
            raise ValueError("source changed")
        child = verify(stage)
        target = root / stage.name
        if stage.name != directory.name and child.get("parent") != directory.name:
            raise ValueError("unexpected parent")
        for before, after in _children(root):
            if before == stage.name or (before == directory.name and after != stage.name):
                raise ValueError("stale parent")
        if not target.exists():
            _check_budget(root, stage, max_bytes)
        if check_inputs is not None:
            check_inputs()
        if not target.exists():
            from .readgate import before_publish
            before_publish(root, child.get("parent"), stage.name, approval=approval)
            stage.rename(target)
        verify(target)
    return target


def _delta(previous, current):
    counts = Counter()
    for name in current.keys() | previous.keys():
        old, new = previous.get(name, []), current.get(name, [])
        if new[:len(old)] != old:
            counts["rewritten_files"] += 1
        else:
            counts["appended_records"] += len(new) - len(old)
    return dict(counts)


def build(sources, output, *, previous=None, routes=None, supersede=None, choices=None,
          max_bytes=None, _night=None, dependencies=None, annotations=None, projects=None):
    """Return metadata only. Each output is a sealed rehearsal, never a live home."""
    roots = {}
    for name, p in sources.items():
        if not NAME.fullmatch(name) or Path(p).is_symlink() or not Path(p).is_dir():
            raise ValueError("invalid source")
        roots[name] = Path(p).resolve(strict=True)
    output = Path(output)
    if not roots or output.is_symlink():
        raise ValueError("invalid output")
    output = output.resolve()
    paths = [*roots.values(), output]
    if len(set(paths)) != len(paths) or any(a in b.parents for a in paths for b in paths):
        raise ValueError("overlapping paths")
    old = verify(previous) if previous is not None else {}
    if old and set(old["sources"]) != set(roots):
        raise ValueError("source set changed")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and (output.stat().st_mode & 0o077 or output.stat().st_uid != os.getuid()):
        raise ValueError("private output required")
    if (output / ".build.lock").is_symlink():
        raise ValueError("invalid lock")
    job = _hash(_json(["build", {n: str(p) for n, p in roots.items()},
                       str(previous) if previous is not None else None]))
    with file_lock(output / ".build.lock"), workspace(output, job=job) as temp:
        if any(not _control(p) and not _scratch(p)
               and not re.fullmatch(r"[0-9a-f]{64}", p.name) for p in output.iterdir()):
            raise ValueError("dedicated output required")
        stage = Path(temp) / "generation"
        doc = dict(version=1, sources={}, receipts={}, stats={})
        for name, home in sorted(roots.items()):
            dest = stage / "archive" / name
            files = _snapshot(home, dest)
            receipts, stats = _records(dest, files)
            doc["receipts"].update({name + "/" + k: v for k, v in receipts.items()})
            doc["sources"][name] = files
            stats.update(files=len(files), bytes=sum((dest / k).stat().st_size for k in files),
                         synthesis_bytes=(dest / "dreams/SYNTHESIS.md").stat().st_size)
            doc["stats"][name] = dict(stats)
        for name, files in old.get("sources", {}).items():
            for rel, digest in files.items():
                if rel.startswith("dreaming/history/") and doc["sources"][name].get(rel) != digest:
                    raise ValueError("history rollback")
        for name, lines in old.get("receipts", {}).items():
            if name.endswith("/dreams/reviews.jsonl") and doc["receipts"].get(name, [])[:len(lines)] != lines:
                raise ValueError("review history rollback")
        from .organize import project_ids
        known = old.get("projects") if projects is None else project_ids(projects)
        if known:
            doc["projects"] = known
        doc["superseded"] = dict(old.get("superseded", {}))
        doc["entries"], stats = _project(stage, doc, old, routes or {}, supersede or {},
                                         choices or {}, dependencies or {}, annotations or {})
        doc["summary"] = stats
        if _night is not None:
            doc["night"] = _night
        if old:
            # Identical rebuilds keep the original parent; a changed decision
            # (even with identical JSONL logs) must name its predecessor.
            prior = {k: v for k, v in old.items() if k not in ("parent", "night")}
            if doc == prior:
                doc = old
            elif (_night or managed(Path(previous)) or doc["entries"] != old["entries"]
                  or doc["receipts"] == old["receipts"] or doc.get("projects") or old.get("projects")
                  or any(doc.get(k) != old.get(k) for k in ("catalog", "maintenance"))
                  or any(old["summary"].get(k) for k in ("core", "topics", "agents"))):
                # While any grant is active, even a log-only append must close
                # the previous view. A later withdrawal may follow that append.
                doc["parent"] = Path(previous).name
        _write(stage / "manifest.json", _json(doc))
        if any(_inventory(home) != doc["sources"][name] for name, home in roots.items()):
            raise ValueError("source changed during build")
        generation = _hash(_json(_tree(stage)))
        target = output / generation
        if (previous is None and any(stats.get(k) for k in ("core", "topics", "agents"))
                and any(_children(output))):
            raise ValueError("reviewed store needs current parent")
        if previous is not None:
            prev = Path(previous)
            # Rebuilding the exact same child is safe for an idempotent night.
            for before, after in _children(prev.parent):
                if before == prev.name and after != generation:
                    raise ValueError("stale parent")
                if before == generation:
                    raise ValueError("superseded generation")
        if not target.exists():
            _check_budget(output, stage, max_bytes)
            from .readgate import before_publish
            before_publish(output, doc.get("parent"), generation)
            stage.rename(target)
        if verify(target) != doc:
            raise ValueError("manifest mismatch")
        reap(target, job, roots.values(), temp)
        past, now = old.get("entries", {}), doc["entries"]
        entry_delta = dict(added=len(now.keys() - past.keys()), removed=len(past.keys() - now.keys()),
                           changed=sum(now[k]["revision"] != past[k]["revision"]
                                       for k in now.keys() & past.keys()))
        replaced = {k: {"before": past[k]["revision"], "after": now[k]["revision"]}
                    for k in now.keys() & past.keys() if past[k]["revision"] != now[k]["revision"]}
        return dict(ok=True, generation=generation, sources=doc["stats"], summary=stats,
                    revisions=replaced,
                    entry_delta=entry_delta,
                    delta=_delta(old["receipts"], doc["receipts"]) if old else {})


def _terms(text):
    # Single-character matches in multi-character questions produce false positives.
    words = tokenize_text(text)
    return [w for w in words if len(w) > 1 or len(text.strip()) == 1]


def _passages(text):
    """Fit a short line or overlapping windows in 512 bytes, independent of file boundaries."""
    for line in text.splitlines():
        line = line.strip()
        if len(line.encode()) <= 512:
            if line:
                yield line
            continue
        # Four bytes per Unicode code point in the worst case.
        for start in range(0, len(line), 104):
            yield line[start:start + 128]
            if start + 128 >= len(line):
                break


def _only_prefix(subject, title, part, overlap):
    """仅名称相同、后面另问具体事项时，宁缺毋滥。保留短口语和有依据的属性。"""
    # 比较词面前缀，斜杠等标点也只是文本。Python 3.15 已弃用路径模块的 commonprefix。
    folded = title.casefold()
    length = 0
    for left, right in zip(subject, folded):
        if left != right:
            break
        length += 1
    prefix = subject[:length]
    if (len(prefix) < 2 or prefix == folded or not prefix[-1:].isalpha()
            or overlap - set(_terms(prefix))):
        return False
    tail = subject[len(prefix):]
    tail = re.sub(r"^(?:那边|这边|一般|现在|后来|最多|最少|那个|这个|的|先)+", "", tail)
    focus = re.split(r"什么|怎么|哪|多久|多少|多[宽高长远]|谁|几|啥|咋", tail, maxsplit=1)[0]
    focus = re.sub(r"(?:要|该|得)?(?:用|看|写|填|找|拿|带|去|在|有|查|给)$", "", focus)
    if len(focus) < 2:
        return False
    # 比已定位主题短的属性可借助量词/中心词对应（如“第一行”和“首行”）。
    return not (len(focus) < len(prefix) and focus[-1] in title[len(prefix):] + part)


def _rank(query, material):
    """Score within the allowed subset only. An exact title retrieves the first useful passage."""
    from .search import bm25_scores

    query = re.sub(r"^(?:请问|请帮我|告诉我|查一下|帮我查|怎么|关于|what is\s+)+", "", query.strip(), flags=re.I)
    query = re.sub(r"(?:怎么做|是什么|有哪些|在哪里|怎么样|[呢吗吧？?。！!])+\s*$", "", query)
    tokens = _terms(query)
    if not tokens:
        return
    terms = set(tokens)
    phrase = query.casefold().strip()
    # A short spoken question may have just one discriminating Chinese bigram.
    # Only relax for a unique term inside the already-filtered set of sources.
    conversational = re.search(r"什么|哪|多久|干嘛|为啥|怎么|谁|几[一-鿿]|啥|咋|多少", query)
    # A rare pair of characters anywhere in a sentence is poor evidence on its own.
    # Keep the leading subject after common spoken introductions.
    subject = re.sub(r"^(?:[我你]的?|希望你?写?|[这那]一?[个盆只件台本部条种份篇项]|上[次回]说的?)+", "", phrase)
    frequency = Counter()
    if conversational:
        for _, title, body in material:
            frequency.update(set(_terms(title)) | set(_terms(body)))
    weak = {"已经", "决定", "确认", "目前", "现在", "哪个", "什么", "记录", "内容", "工具", "现行"}
    candidates = []
    documents = []
    for key, title, body in material:
        label = _terms(title)
        title_match = terms.intersection(label)
        for position, part in enumerate(_passages(body)):
            words = _terms(part)
            found = terms.intersection(words)
            if not found and (not title_match or position):
                continue
            # A title-only match cannot supply an answer from the heading itself.
            overlap = found | title_match
            support = len(overlap)
            if len(terms) > 1 and phrase not in (title.casefold(), part.casefold()):
                if not overlap - weak:
                    continue
                # 同一动作在标题、正文各写一次仍只有一份证据。两边都明确写了
                # 不同的开头时，不能仅凭后半段相同而认作同一主题。
                starts_here = any(subject.startswith(word) for word in overlap)
                if starts_here and _only_prefix(subject, title, part, overlap):
                    continue
                lead = title.casefold()[:2]
                if (conversational and not starts_here and title_match & found
                        and re.fullmatch(r"[一-鿿]{2}", lead)
                        and lead in part.casefold() and lead not in phrase):
                    continue
                if not title_match and support >= 2 and not starts_here and len(terms) > 3:
                    # 同一段连续短语产生的相邻双字只有一个出处，不能独立支持陌生主题。
                    offsets = [phrase.find(word) for word in found if len(word) == 2]
                    if len(offsets) == support and max(offsets) - min(offsets) == support - 1:
                        continue
                if support == 1:
                    term = next(iter(overlap))
                    anchored = term in title_match and term in found
                    if (not conversational or not re.fullmatch(r"[一-鿿]{2}", term)
                            or not starts_here or (not anchored and frequency[term] != 1)):
                        continue
            coverage = support / len(terms)
            boost = 4 * coverage + (2 if phrase in part.casefold() else 0)
            if phrase in title.casefold():
                boost += 2
            if title_match and found:
                boost += 1
            candidates.append((boost, position, key, title, part, overlap))
            documents.append(label + words)
    scores = bm25_scores(tokens, documents)
    ordered = sorted(zip(scores, candidates),
                     key=lambda hit: (-(hit[0] + hit[1][0]), hit[1][1], hit[1][2]))
    # 同一主题下，只命中上位条目部分词的相邻条目不再跟送。
    # 并列证据、同条不同段和包含另一问题关键词的条目仍保留。
    # 同一组命中词只需记住它属于哪一条，或已有多条，避免常见词逐条两两比较。
    covered = {}
    multiple = object()
    for _, (_, _, key, title, part, overlap) in ordered:
        if any(overlap < stronger and other != key for stronger, other in covered.items()):
            continue
        signature = frozenset(overlap)
        if covered.setdefault(signature, key) != key:
            covered[signature] = multiple
        yield key, title, part


class VerifiedView:
    """Pin one immutable generation. Check its manifest and each selected part on warm reads."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self._doc = verify(self.directory)
        self._manifest = _hash(_json(self._doc))
        self._checked_store = None

    def require_current(self):
        # Recheck only after publication. A warm read still validates its own parts.
        store = frozenset(p.name for p in self.directory.parent.iterdir() if not p.name.startswith("."))
        if store != self._checked_store:
            require_current(self.directory)
            self._checked_store = store

    def entries(self):
        path = self.directory / "manifest.json"
        if (self.directory.is_symlink() or path.is_symlink()
                or _hash(path.read_bytes()) != self._manifest):
            raise ValueError("snapshot changed")
        return self._doc["entries"].items()

    def read(self, key, row):
        parts = []
        for index, rel in enumerate(row["parts"]):
            if not re.fullmatch(r"[0-9a-f]{64}", key) or rel != f"{row['scope']}/{key}-{index}.md":
                raise ValueError("invalid part")
            path = self.directory / rel
            if any((self.directory / p).is_symlink() for p in (Path(rel), *Path(rel).parents)):
                raise ValueError("linked part")
            parts.append(path.read_bytes())
        title, sep, body = b"".join(parts).decode().partition("\n")
        if (not sep or _hash(body.encode()) != row["digest"]
                or _hash(_json([row["origin"], _hash(title.encode())])) != key):
            raise ValueError("projection changed")
        return title, body


def checked_topics(topics):
    if isinstance(topics, (str, bytes)):
        raise ValueError("expected a collection of topics")
    names = tuple(topics)
    if any(not isinstance(t, str) or not NAME.fullmatch(t) for t in names):
        raise ValueError("invalid topic")
    return names


def managed(directory):
    from .readgate import WITNESS, control
    root = directory.parent
    return os.path.lexists(root / WITNESS) or os.path.lexists(control(root))


def permitted(row, agent, topics, *, core_only=False):
    """所有查询均在匹配前收窄范围。安全读本只容纳核准、无时限的普通核心条目。"""
    from .organize import current
    if not current(row):
        return False
    if (row.get("personal") or row.get("kind") == "experience") and row["scope"] != "agents/" + agent:
        return False
    if core_only:
        return row["scope"] == "core" and not row.get("context_only") and not row["until"]
    if row["until"] and dt.date.fromisoformat(row["until"]) < dt.date.today():
        return False
    return row["scope"] in {"core", "agents/" + agent, *("topics/" + t for t in topics)}


def probe(directory, agent, query, *, topics=(), budget=2048, native=(), audit=None, matches=None,
          core_only=False, defer_open=False):
    """Offline simulation only. Scope is fixed by the harness, never by memory text."""
    from . import lineage
    topics = checked_topics(topics)
    if not isinstance(agent, str) or not NAME.fullmatch(agent):
        raise ValueError("invalid test scope")
    if not 2 <= budget <= 65536:
        raise ValueError("bad byte budget")
    seen = {_hash(part.encode()) for s in native for part in _passages(s)}
    material = []
    contexts = {}
    owners = set()
    aliases = set()
    alias = lineage.alias_id(query) if query.strip() and query.isprintable() and len(query) <= 128 else None

    def note(reason):
        if audit is not None:
            audit[reason] = audit.get(reason, 0) + 1

    view = directory if isinstance(directory, VerifiedView) else VerifiedView(directory)
    if managed(view.directory) and not getattr(view, "read_epoch", None):
        note("scope")
        return []
    for key, row in view.entries():
        if defer_open and row.get("continuity") == "open":
            note("pending")
            continue
        if not permitted(row, agent, topics, core_only=core_only):
            note("expired" if row["until"] and dt.date.fromisoformat(row["until"]) < dt.date.today()
                 else "scope")
            continue
        title, body = view.read(key, row)
        from .organize import restricted
        if row.get("personal") or restricted(title + "\n" + body):
            if row["scope"] != "agents/" + agent:
                continue
            owners.add(key)
        context = context_only(title, body)
        if context:
            if core_only or not requested_context(context, query):
                note("context")
                continue
            contexts[key] = context
        if alias is not None and alias in row.get("aliases", ()):
            aliases.add(key)
        material.append((key, title, body))
    if aliases:
        # Don't allow a nickname to shadow another visible item's actual title.
        aliases.update(k for k, t, _ in material if t.strip().casefold() == query.strip().casefold())
        if len(aliases) != 1:
            note("ambiguous")
            return []
        material = [(k, query, body) for k, _, body in material if k in aliases]
    selected = []
    question_terms = set(_terms(query))
    for key, title, part in _rank(query, material):
        digest = _hash(part.encode())
        if digest in seen:
            note("duplicate")
            continue
        item = {"id": key, "text": part}
        if key in owners:
            item["owner"] = agent
        if key in contexts:
            item["context_only"] = contexts[key]
        if not aliases and title and question_terms.intersection(_terms(title)):
            item["title"] = title[:80]
        if len(_json(selected + [item])) > budget:
            note("budget")
            continue
        seen.add(digest)
        selected.append(item)
        if matches is not None:
            reason = "alias" if aliases else "title" if "title" in item else "body"
            matches.append(dict(id=key, reason=reason, outcome="returned", bytes=len(part.encode())))
    if selected:
        try:
            view.require_current()
        except ValueError:
            if matches is not None:
                matches.clear()
            note("stale")
            return []
    return selected


def source_hints(directory, origin, session_sets):
    """Match session file identifiers only. Hints do not authorize access or route memories."""
    doc = verify(directory)
    if origin not in doc["sources"] or any(not NAME.fullmatch(n) for n in session_sets):
        raise ValueError("unknown source")
    counts = Counter()
    from .lineage import _stamp
    last = {}
    by_file = {}
    for key in doc["sources"][origin]:
        if not key.startswith("dreaming/raw/"):
            continue
        path = Path(directory) / "archive" / origin / key
        matches = [name for name, ids in session_sets.items() if path.stem in ids]
        hint = matches[0] if len(matches) == 1 else None
        turns = 0
        latest = None
        with path.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                if "user" not in row:
                    continue
                turns += 1
                ids = {row[k] for k in ("session_id", "sid") if k in row}
                if ids != {path.stem}:
                    hint = None
                try:
                    stamp = _stamp(row.get("ts")).astimezone(dt.timezone.utc).isoformat()
                except (ValueError, OverflowError):
                    continue
                if latest is None or stamp > latest:
                    latest = stamp
        if hint is not None and latest:
            last[hint] = max(last.get(hint, ""), latest)
        counts[hint or "unresolved"] += turns
        by_file[_hash(key.encode())] = dict(candidate=hint, turns=turns)
    return {"counts": dict(counts), "files": by_file, "last": last}


class Rehearsal:
    """Per-host cutover drill. No host config writes and no fallback to stale generations."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.doc = verify(directory)
        self.enabled = set()

    def switch(self, agent, enabled):
        if not NAME.fullmatch(agent):
            raise ValueError("invalid agent")
        if enabled:
            verify(self.directory)
            self.enabled.add(agent)
        else:
            self.enabled.discard(agent)

    def catch_up(self, directory):
        # Pause shadow reads on prefix mismatch, corruption or source removal.
        try:
            new = verify(directory)
            if set(new["sources"]) != set(self.doc["sources"]):
                raise ValueError("source set changed")
            delta = _delta(self.doc["receipts"], new["receipts"])
            if delta.get("rewritten_files"):
                raise ValueError("manual reconciliation required")
            if Path(directory).name != self.directory.name and new.get("parent") != self.directory.name:
                # Unrouted log growth stays content-addressed even on a cold rebuild.
                if (new.get("parent") or not delta.get("appended_records")
                        or any(self.doc["summary"].get(k) for k in ("core", "topics", "agents"))
                        or new["entries"] != self.doc["entries"]
                        or new["superseded"] != self.doc["superseded"]):
                    raise ValueError("stale or unrelated generation")
        except Exception:
            self.enabled.clear()
            raise
        self.directory, self.doc = Path(directory), new
        return delta

    def read(self, agent, query, **options):
        # None means legacy only. [] means shadow only, no hits.
        if agent not in self.enabled:
            return None
        try:
            require_current(self.directory)
            return probe(self.directory, agent, query, **options)
        except (ValueError, OSError):
            self.enabled.discard(agent)
            raise


def compact_copy(directory, origin, destination, *, target=32768):
    """Materialize an offline working copy; a snapshot or live home is never rewritten."""
    import shutil
    from . import capacity, dream

    doc = verify(directory)
    if origin not in doc["sources"] or not 1 <= target <= dream.SYNTHESIS_MAX_BYTES:
        raise ValueError("invalid origin or byte target")
    dest = Path(destination)
    source = Path(directory) / "archive" / origin
    if dest.exists() or dest.is_symlink() or Path(directory).resolve() in dest.resolve().parents:
        raise ValueError("new isolated destination required")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        home = Path(temp) / "copy"
        shutil.copytree(source, home)
        home.chmod(0o700)
        if _inventory(home) != doc["sources"][origin]:
            raise ValueError("working copy mismatch")
        path = home / "dreams/SYNTHESIS.md"
        data = path.read_bytes()
        text = data.decode()
        pinned = set(dream.load_pinned(home))
        pinfile = dream.pinned_path(home)
        if pinfile.exists():
            pins = json.loads(pinfile.read_text(encoding="utf-8"))
            if not isinstance(pins, dict) or not isinstance(pins.get("entries"), list):
                raise ValueError("invalid pin metadata")
            if any(not isinstance(r, dict) or not str(r.get("name") or "").strip()
                   for r in pins["entries"]):
                raise ValueError("invalid pin entry")
        if dream.synthesis_health_errors(text, pinned):
            raise ValueError("invalid original")
        rows = list(review._entries(home, text, review._load(home)))
        lines = text.splitlines(keepends=True)
        sizes = {}
        for row in rows:
            if (row["state"] != "original" or row["until"] or row["name"] in pinned
                    or dream.PINNED_MARK in lines[row["start"]]
                    or row["body"].startswith("〔详见归档 ")):
                continue
            sizes[row["start"]] = len(row["body"].encode())
        selected = set()
        remaining = len(data)
        if remaining > target:
            receipt = capacity._save(home, {dream.SYNTHESIS_FILENAME: data})
            pointer = capacity._pointer(receipt)
            for start in sorted(sizes, key=sizes.get, reverse=True):
                if remaining <= target:
                    break
                gain = sizes[start] - len(pointer.encode()) - 2
                if gain > 0:
                    selected.add(start)
                    remaining -= gain
            for row in reversed(rows):
                if row["start"] in selected:
                    lines[row["start"]+1:row["end"]] = [pointer + "\n\n"]
            updated = "".join(lines)
            if dream.synthesis_health_errors(updated, pinned):
                raise ValueError("invalid compacted view")
            path.write_bytes(updated.encode())
        # Resolve through the archive and compare every body, in order.
        def resolved(value):
            return [(span["section"], span["name"], capacity.expand(home, span["name"], body))
                    for span, body in capacity._sections(value)]
        if resolved(text) != resolved(path.read_bytes().decode()):
            raise ValueError("roundtrip failed")
        size = path.stat().st_size
        if dest.exists() or dest.is_symlink():
            raise ValueError("destination appeared during build")
        home.rename(dest)
    return dict(before=len(data), after=size, offloaded=len(selected),
                checked=len(rows), target_met=size <= target)
