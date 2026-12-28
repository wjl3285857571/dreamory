"""Private offline receipts. Don't retain prompts, session identifiers, aliases or bodies."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path

from core import lineage, shadow

HOSTS = ("codex", "antigravity", "hermes")
NIGHTS = ("changed", "unchanged", "failed", "not_started")
FILTERS = ("scope", "expired", "context", "ambiguous", "duplicate", "budget", "stale", "repeat")


def _valid_count(value):
    return type(value) is int and 0 <= value < 2**63


def _valid(item):
    if not isinstance(item, dict) or not re.fullmatch("[0-9a-f]{64}", item["generation"]):
        return False
    if item["kind"] == "night":
        return (item.keys() <= {"kind", "generation", "date", "status", "sources", "reason", "outcomes"}
                and item["status"] in NIGHTS
                and item.get("reason") in (None, "timeout", "pending", "rejected")
                and ("date" not in item or dt.date.fromisoformat(item["date"]).isoformat() == item["date"])
                and isinstance(item.get("sources", []), list)
                and all(shadow.NAME.fullmatch(s) for s in item.get("sources", []))
                and all(k in item["sources"] and s in ("changed", "unchanged")
                        for k, s in item.get("outcomes", {}).items()))
    if (item.keys() != {"kind", "host", "generation", "at", "ids", "counts", "matches", "tokens"}
            or item["kind"] != "candidate" or item["host"] not in HOSTS
            or not _valid_count(item["tokens"]) or not isinstance(item["matches"], list)):
        return False
    lineage._stamp(item["at"])
    for hit in item["matches"]:
        if (hit.keys() != {"id", "reason", "outcome", "bytes"}
                or not re.fullmatch("[0-9a-f]{64}", hit["id"])
                or hit["reason"] not in ("alias", "title", "body")
                or hit["outcome"] not in ("returned", "repeat", "budget")
                or not _valid_count(hit["bytes"])):
            return False
    ids = [r["id"] for r in item["matches"] if r["outcome"] == "returned"]
    return (item["ids"] == ids and bool(ids) == bool(item["tokens"])
            and all(k in FILTERS and _valid_count(v) for k, v in item["counts"].items()))


def checked(records):
    try:
        if not isinstance(records, list) or not all(_valid(item) for item in records):
            raise ValueError("invalid records")
    except (ValueError, TypeError, AttributeError, KeyError) as error:
        raise ValueError("invalid trial receipt") from error
    return records


def save_records(path, records):
    """Operator-only, exclusive file in an existing private directory. Never overwrite a log."""
    path = Path(path)
    parent = path.parent
    if path.is_symlink() or parent.is_symlink() or not parent.is_dir():
        raise ValueError("private directory required")
    if os.name == "posix" and (parent.stat().st_mode & 0o077 or parent.stat().st_uid != os.getuid()):
        raise ValueError("private directory required")
    data = shadow._json(checked(records))
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)


def load_records(path):
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise ValueError("expected a receipt file")
    return checked(json.loads(p.read_bytes()))


def matches(directory, records, *, entry=None, agent=None, topic=None, since=None, until=None):
    """Use the sealed generation to name the scope. Receipts are never grants."""
    directory = Path(directory)
    doc = shadow.verify(directory)
    shadow.require_current(directory)
    start = lineage._stamp(since) if since else None
    end = lineage._stamp(until) if until else None
    if start and end and start > end:
        raise ValueError("invalid time range")
    if (topic is not None and not shadow.NAME.fullmatch(topic)) or (agent and agent not in HOSTS):
        raise ValueError("invalid filter")
    result = []
    for r in checked(records):
        if r["generation"] != directory.name or r["kind"] != "candidate" or agent and r["host"] != agent:
            continue
        stamp = lineage._stamp(r["at"])
        if (start and stamp < start) or (end and stamp > end):
            continue
        for hit in r["matches"]:
            row = doc["entries"][hit["id"]]
            if not lineage.active(row) or row["scope"].startswith("agents/") and row["scope"] != "agents/" + r["host"]:
                raise ValueError("invalid record binding")
            if (entry and hit["id"] != entry) or (topic and row["scope"] != "topics/" + topic):
                continue
            result.append(dict(hit, host=r["host"], at=r["at"], scope=row["scope"],
                               revision=row["revision"], until=row["until"], total_tokens=r["tokens"]))
    return result


def overview(directory, trials=(), *, origins=None, sessions=None):
    """Show source-level capacity only with an explicit mapping; never add shared sources twice."""
    directory = Path(directory)
    doc = shadow.verify(directory)
    shadow.require_current(directory)
    trials = [r for r in checked(list(trials)) if r["generation"] == directory.name]
    origins = origins if origins is not None else {"codex": "global", "antigravity": "global",
                                                  "hermes": "supplement"}
    sources = doc["stats"]
    prev = directory.parent / doc["parent"] if doc.get("parent") else None
    baseline = shadow.verify(prev)["stats"] if prev and prev.is_dir() else {}
    latest = next((r for r in reversed(trials) if r["kind"] == "night"), doc.get("night", {}))
    status = latest.get("status", "completed" if latest else "unobserved")
    hosts = {}
    times = {}
    if sessions:
        for src in set(origins.values()) & sources.keys():
            keys = {host: ids for host, ids in sessions.items() if origins.get(host) == src}
            times.update(shadow.source_hints(directory, src, keys)["last"])
    for host in HOSTS:
        src = origins.get(host)
        subset = [r for r in trials if r["kind"] == "candidate" and r["host"] == host]
        info = dict(live="unobserved", collected_at=times.get(host), attempts=len(subset),
                    delivered=sum(len(r["ids"]) for r in subset),
                    duplicates=sum(r["counts"].get("repeat", 0) for r in subset),
                    filtered={k: sum(r["counts"].get(k, 0) for r in subset) for k in FILTERS},
                    tokens=sum(r["tokens"] for r in subset), synthesis_bytes=None, delta=None,
                    shared=None, pending=None, night="unobserved")
        if src in sources:
            size = sources[src]["synthesis_bytes"]
            info["synthesis_bytes"] = size
            info["shared"] = list(origins.values()).count(src) > 1
            if src in baseline:
                info["delta"] = size - baseline[src]["synthesis_bytes"]
            info["pending"] = sum(r["origin"] == src and r["scope"] == "pending"
                                  for r in doc["entries"].values())
            if src in latest.get("sources", latest.get("inputs", {})):
                info["night"] = status if status == "failed" else latest.get("outcomes", {}).get(src, status)
            elif status == "not_started":
                info["night"] = status
        hosts[host] = info
    stats = doc["summary"]
    size = sum(r["synthesis_bytes"] for r in sources.values())
    delta = size - sum(r["synthesis_bytes"] for r in baseline.values()) if baseline else None
    return dict(mode="offline", hosts=hosts, night=status, synthesis_bytes=size, delta=delta,
                pending=stats.get("pending", 0), conflicts=stats.get("conflict", 0),
                copies=stats.get("duplicate_groups", 0), blocked=stats.get("blocked", 0),
                core_bytes=stats["core_bytes"])
