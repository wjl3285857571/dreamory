"""File contract for a structured nightly generator. Scheduling stays with the host."""
import json
import math
from time import monotonic as _clock
from pathlib import Path
from typing import Optional

from core import dream
from core.capacity import commit as commit, original as original

INSTRUCTIONS = (
    "有历史台账且完全不变时，repair.md 可返回 @UNCHANGED@。没有台账且无真实开项时"
    "返回 @EMPTY@。新增开项必须返回完整台账，不编造。"
    '普通增量夜没有综合稿变动时，changes.json 返回字符串化的'
    '{"date":"{{DATE}}","ops":[],"no_change":true}。'
    "变更单有实质变化时必须列出操作。维护夜无操作时只返回日期和空 ops。"
    "整份通道须完整输出综合稿，不准以无变更跳过。"
)


def outputs(home: Path, date: str, level: str) -> list[str]:
    files = ["diary.md"]
    if level == dream.LEVEL_LIGHT:
        return files
    if level not in (dream.LEVEL_FULL, dream.LEVEL_MAINTENANCE):
        raise ValueError("unknown dream level")
    full = level == dream.LEVEL_FULL
    rewrite = full and dream.dream_mode(home, date)["mode"] == "full"
    files.extend(["repair.md", "SYNTHESIS.md" if rewrite else "changes.json"])
    if full:
        files.extend(["DREAM.md", "reconcile.md"])
    return files


def normalize(data: dict, files: list[str], date: str, previous: Optional[str]) -> dict:
    """Expand only explicit markers. The commit gate still verifies the complete output."""
    if not isinstance(data, dict) or set(data) != set(files):
        raise ValueError("unexpected files")
    if any(not isinstance(value, str) for value in data.values()):
        raise ValueError("non-text output")
    result = data.copy()
    ledger = result.get("repair.md", "").strip()
    if ledger == "@UNCHANGED@":
        if not previous:
            raise ValueError("missing previous ledger")
        result["repair.md"] = previous
    elif ledger == "@EMPTY@":
        if previous is not None:
            raise ValueError("cannot reset ledger")
        result["repair.md"] = dream.EMPTY_REPAIR
    if "changes.json" in result:
        order = json.loads(result["changes.json"])
        if not isinstance(order, dict) or order.get("date") != date:
            raise ValueError("wrong change date")
        ops = order.get("ops")
        maintenance = "DREAM.md" not in files
        if not isinstance(ops, list):
            raise ValueError("missing ops")
        if maintenance and any(not isinstance(op, dict) or op.get("op") not in ("add", "demote")
                               for op in ops):
            raise ValueError("invalid maintenance operation")
        if not ops and not maintenance and order.get("no_change") is not True:
            raise ValueError("explicit no_change required")
    if any(not result[k].strip() for k in files if k not in ("DREAM.md", "reconcile.md")):
        raise ValueError("empty required file")
    return {key: value for key, value in result.items() if value.strip()}


def nominations(directory, origin, date, positions, suggestion):
    """Return exact local excerpts by zero-based journal record number. Never grant a scope."""
    from core import lineage, organize, shadow
    directory = Path(directory)
    doc = shadow.verify(directory)
    shadow.require_current(directory)
    key = "dreaming/journal.jsonl"
    if (shadow.managed(directory) or not isinstance(positions, list) or not positions
            or not isinstance(date, str) or not date
            or dream._resolve_date(date)[1] or key not in doc["sources"].get(origin, {})):
        raise ValueError("missing journal")
    blob = (directory / "archive" / origin / key).read_bytes()
    if shadow._hash(blob) != doc["sources"][origin][key]:
        raise ValueError("journal changed")
    records = [json.loads(line) for line in blob.split(b"\n") if line.strip()]
    if any(type(i) is not int or not 0 <= i < len(records) or
           lineage._stamp(records[i].get("ts")).date().isoformat() != date for i in positions):
        raise ValueError("unknown journal record")
    selected = organize.extract([records[i] for i in positions], suggestion)
    shadow.require_current(directory)
    return [(positions[i], body) for i, body in selected]


def replay(directory, origin, date, products):
    """Run one source via the same isolated transaction as multi-source replays."""
    result = replay_batch(directory, date, {origin: products})
    if result["ok"]:
        result.update(result["origins"][origin])
    return result


def replay_batch(directory, date, products, *, max_bytes=None, timeout=None, audit=None, usage=None):
    """Try one atomic batch. A timeout stops publication, never forcibly interrupts a write."""
    if timeout is not None and (type(timeout) not in (float, int) or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("invalid time limit")
    if audit is not None and type(audit) is not list:
        raise ValueError("private trial list required")
    deadline = None if timeout is None else _clock() + timeout
    event = dict(kind="night", generation=Path(directory).name, status="not_started")
    try:
        result = _replay(directory, date, products, max_bytes, deadline, event, usage)
        if result["ok"]:
            event.update(generation=result["generation"], status="unchanged" if result["review"]["unchanged"]
                         else "changed")
        else:
            event["reason"] = "pending" if result.get("pending") else "rejected"
        return result
    except TimeoutError:
        event["reason"] = "timeout"
        raise
    finally:
        if audit is not None:
            audit.append(event)


def _replay(directory, date, products, max_bytes, deadline, event, usage):
    """Apply one night per source to private copies. Publish all or none.

    The snapshot directory identifies the expected parent. Retain the original
    inputs for retry and pass all sources for this night together. No live writes.
    """
    import shutil
    from core import capacity, shadow

    directory = Path(directory)
    doc = shadow.verify(directory)
    if (not products or not isinstance(products, dict) or not isinstance(date, str)
            or not date or dream._resolve_date(date)[1] or not products.keys() <= doc["sources"].keys()):
        raise ValueError("invalid source or date")
    folders = {name: Path(path) for name, path in products.items()}
    if len({p.resolve() for p in folders.values()}) != len(folders):
        raise ValueError("one input per source")
    data = {name: capacity._read_files(path) for name, path in folders.items()}

    event.update(status="failed", date=date, sources=sorted(data))

    def check_time():
        if deadline is not None and _clock() >= deadline:
            raise TimeoutError("nightly trial timed out")

    def check_inputs():
        check_time()
        if any(capacity._read_files(p) != data[n] for n, p in folders.items()):
            raise ValueError("staging changed during replay")

    receipts = {name: capacity._receipt(files) for name, files in data.items()}
    job = shadow._hash(shadow._json(["night", directory.name, date, receipts]))
    with shadow.workspace(directory.resolve().parent, job=job) as temp:
        tmp = Path(temp)
        roots = {name: directory / "archive" / name for name in doc["sources"]}
        results = {}
        for name in sorted(data):
            check_time()
            home = tmp / "work" / name
            shutil.copytree(roots[name], home, symlinks=True)
            if shadow._inventory(home) != doc["sources"][name]:
                raise ValueError("working copy mismatch")
            if any(p.stem >= date for p in (home / "dreams").glob("????-??-??.md")):
                raise ValueError("stale night")
            roots[name] = home
            staging = home / "dreaming" / dream.STAGING_DIRNAME / date
            staging.mkdir(parents=True, mode=0o700)
            capacity._write(staging, data[name])
            current = home / "dreams" / dream.SYNTHESIS_FILENAME
            if dream.SYNTHESIS_FILENAME in data[name]:
                dream._archive_synthesis_copy(current.parent, current, date + "-pre-full")
            result = commit(home, date)
            if not result.get("ok"):
                return dict(ok=False, pending=bool(result.get("pending")), generation=directory.name)
            # The legacy writer tolerates an index save failure. A trial must
            # not offer that partial night as a complete generation.
            if dream.SYNTHESIS_FILENAME in data[name] or result.get("applied_ops"):
                state = dream.load_section_state(home)
                if not any(n.get("date") == date for n in state["nights"] if isinstance(n, dict)):
                    return dict(ok=False, pending=False, generation=directory.name,
                                errors=["missing_section_index"])
            results[name] = dict(mode=result["mode"], offloaded=result.get("offloaded", 0))
        check_inputs()
        routes = {k: (r["revision"], r["scope"]) for k, r in doc["entries"].items()
                  if r["scope"] == "core" or r["scope"].startswith(("topics/", "agents/"))}
        states = {}
        for name in sorted(data):
            current = shadow._hash((roots[name] / "dreams/SYNTHESIS.md").read_bytes())
            states[name] = "unchanged" if current == doc["sources"][name]["dreams/SYNTHESIS.md"] else "changed"
        unchanged = all(s == "unchanged" for s in states.values())
        event["outcomes"] = states
        built = shadow.build(roots, tmp / "out", previous=directory, routes=routes,
                             _night={"date": date, "inputs": receipts, "outcomes": states,
                                     "status": "unchanged" if unchanged else "changed"})
        if built["delta"].get("rewritten_files"):
            raise ValueError("append-only history mismatch")
        from core import lineage
        staged = shadow.verify(tmp / "out" / built["generation"])
        report = lineage.plan(doc, staged, directory.name, usage=usage)
        output = shadow.publish_generation(directory, doc, tmp / "out" / built["generation"],
                                           check_inputs=check_inputs, max_bytes=max_bytes)
        shadow.reap(output, job, folders.values(), temp)
        return dict(ok=True, generation=output.name, parent=directory.name, origins=results, review=report)
