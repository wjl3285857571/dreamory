"""独立的历史对账视图。原档和已有订正保持不变，仅在隔离副本补齐可复核的问答。"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
from collections import defaultdict, deque
from pathlib import Path

from . import corrections, shadow

_NAME = re.compile(r"(?:dreaming/raw|raw/codex)/([A-Za-z0-9._-]+)\.jsonl")


def _read(home, key):
    path = home / key
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("unsafe archive file")
    return path.read_bytes()


def _prefix(home, key, size):
    match = _NAME.fullmatch(key)
    if not match or type(size) is not int or size <= 0:
        raise ValueError("invalid raw archive")
    data = _read(home, key)[:size]
    if len(data) != size or not data.endswith(b"\n"):
        raise ValueError("incomplete raw prefix")
    text = data.decode()
    proof = dict(path=key, size=size, digest=shadow._hash(data))
    if key.startswith("dreaming/raw/"):
        patch = corrections.path_for(home / key)
        if os.path.lexists(patch):
            blob = _read(home, patch.relative_to(home))
            text = corrections._apply(text, json.loads(blob))
            proof["correction"] = shadow._hash(blob)
    rows = []
    for line in text.split("\n"):
        if not line:
            continue
        entry = json.loads(line)
        if entry.get("type") == "session_end":
            continue
        pair = entry.get("user"), entry.get("assistant")
        if (entry.get("type") != "turn" or entry.get("session_id") != match[1]
                or not all(isinstance(v, str) for v in pair)):
            raise ValueError("unexpected record")
        rows.append(pair)
    return rows, proof


def _file(home, key):
    return home / "dreaming/history" / (shadow._hash(key.encode()) + ".json")


def _replay(home, doc):
    proof = doc["raw"]
    pairs, current = _prefix(home, proof["path"], proof["size"])
    if (proof != current or doc["version"] != 1 or not doc["turns"]
            or not re.fullmatch("[a-f0-9]{64}", doc["source"])):
        raise ValueError("history binding changed")
    used, result, last = set(), [], 0
    for item in doc["turns"]:
        if not isinstance(item, dict):
            raise ValueError("invalid history row")
        lines = item["lines"]
        if (not isinstance(lines, list) or len(lines) < 2 or
                any(type(v) is not int for v in lines) or lines != sorted(set(lines))
                or lines[0] <= last or not dt.datetime.fromisoformat(
                    item["ts"].replace("Z", "+00:00")).tzinfo):
            raise ValueError("invalid source coordinates")
        last = lines[-1]
        if "existing" in item:
            pos = item["existing"]
            if (type(pos) is not int or not 1 <= pos <= len(pairs) or pos in used
                    or "user" in item or "assistant" in item):
                raise ValueError("ambiguous occurrence")
            pair = pairs[pos - 1]
            used.add(pos)
        else:
            pair = item["user"], item["assistant"]
        if (not all(isinstance(t, str) and t.strip() for t in pair)
                or shadow._hash(shadow._json(pair)) != item["digest"]):
            raise ValueError("pair mismatch")
        result.append(dict(user=pair[0], assistant=pair[1], ts=item["ts"], lines=lines))
    if doc["unpaired"] != sorted(set(range(1, len(pairs) + 1)) - used):
        raise ValueError("incomplete accounting")
    return result


def verify(home, path):
    """校验订正、前缀、出现次数及来源位置，返回独立问答序列。供本地维护者核对。"""
    home = Path(home).resolve(strict=True)
    path = Path(path).absolute()
    doc = json.loads(_read(home, path.relative_to(home)))
    if _file(home, doc["raw"]["path"]) != path:
        raise ValueError("misplaced history")
    return _replay(home, doc)


def record(home, raw, source, turns):
    """在工作副本创建一次。只存未逐字匹配的完整对，重复问答按各自出现次数对账。"""
    home = Path(home).resolve(strict=True)
    path = Path(raw).absolute()
    key = path.relative_to(home).as_posix()
    pairs, proof = _prefix(home, key, path.stat().st_size)
    slots = defaultdict(deque)
    for i, pair in enumerate(pairs, 1):
        slots[pair].append(i)
    items, reused = [], 0
    for turn in turns:
        pair = turn["user"], turn["assistant"]
        item = dict(ts=turn["ts"], lines=turn["lines"], digest=shadow._hash(shadow._json(pair)))
        if slots[pair]:
            item["existing"] = slots[pair].popleft()
            reused += 1
        else:
            item.update(user=pair[0], assistant=pair[1])
        items.append(item)
    pending = sorted(i for q in slots.values() for i in q)
    doc = dict(version=1, raw=proof, source=source, turns=items, unpaired=pending)
    if _replay(home, doc) != turns:
        raise ValueError("history round trip failed")
    dest = _file(home, key)
    if dest.parent.is_symlink() or dest.parent.parent.is_symlink():
        raise ValueError("linked history")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = shadow._json(doc)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        stage = Path(temp) / "checked"
        shadow._write(stage, payload)
        try:
            os.link(stage, dest)
        except FileExistsError:
            if _read(home, dest.relative_to(home)) != payload:
                raise ValueError("history exists for another source revision")
    if verify(home, dest) != turns:
        raise ValueError("invalid historical view")
    return dict(completed=len(items), reused=reused, backfilled=len(items)-reused,
                unpaired_old=len(pending))


def _archive_messages(home, files):
    """订正优先。已有对账前缀只采纳验证过的对话，后续新增仍按物理位置接上。"""
    prefixes = {}
    for key in files:
        if not key.startswith("dreaming/history/"):
            continue
        path = home / key
        proof = json.loads(_read(home, key))["raw"]
        source = proof["path"]
        prefixes[source] = proof["size"]
        for turn in verify(home, path):
            yield source, "codex", dict(turn, session_id=Path(source).stem), turn["lines"][-1]
    for key in files:
        if not key.endswith(".jsonl") or not key.startswith(("dreaming/raw/", "dreaming/raw-peer/", "raw/")):
            continue
        start = prefixes.get(key, 0)
        data = _read(home, key)
        offset = data[:start].count(b"\n")
        text = data[start:].decode()
        if not start and key.startswith("dreaming/raw/"):
            patch = corrections.path_for(home / key)
            if patch.exists():
                text = corrections._apply(text, json.loads(_read(home, patch.relative_to(home))))
        for i, line in enumerate(text.split("\n"), offset + 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("type") != "turn":
                continue
            # 旧全局文件没有助手字段时不能凭会话名、项目名或文本推定归属。
            agent = Path(key).parent.name if key.startswith("raw/") else ""
            yield key, agent, row, i


def _archive_notes(home, files):
    """仅抵消时间、会话、类型、正文四者完全相同的 inbox / journal 镜像。"""
    mirrors = defaultdict(int)
    for inbox in (True, False):
        for key in files:
            if not (key.startswith("inbox/") if inbox else key.startswith("dreaming/journal")):
                continue
            for i, line in enumerate(_read(home, key).split(b"\n"), 1):
                if not line.strip():
                    continue
                obj = json.loads(line)
                if obj.get("type") not in ("daily", "decision", "fact", "fix"):
                    continue
                token = tuple(obj.get(k, "") for k in ("ts", "session_id", "type", "text"))
                if inbox:
                    mirrors[token] += 1
                elif mirrors[token]:
                    mirrors[token] -= 1
                    continue
                yield key, Path(key).stem if inbox else "", obj, i


def upgrade(lib, directory):
    """从已核准的 v1 最新代迁入。旧库不动，未获批原话、日记和摘要只归所有者。"""
    from . import readgate, lineage
    directory = Path(directory).absolute()
    result = dict(messages=0, notes=0, summaries=0, approved=0, added=0, gaps=0)
    grouped = defaultdict(list)
    with readgate._locked(directory.parent) as store:
        state = readgate._load(store)
        if state["mode"] != "candidate" or state["generation"] != directory.name:
            raise ValueError("expected the active candidate")
        readgate._source_current(state)
        root, ancestors = readgate._current(directory)
        view = shadow.VerifiedView(directory)
        doc = shadow.verify(directory)
        with lib.lock():
            selected = lib._head()["hosts"]
        host = state["host"]
        for key, row in view.entries():
            if row["scope"] in ("blocked", "superseded"):
                continue
            if lineage.active(row):
                title, body = view.read(key, row)
            else:
                value = b"".join(_read(directory, p) for p in row["parts"]).decode()
                title, _, body = value.partition("\n")
                if shadow._hash(body.encode()) != row["digest"]:
                    raise ValueError("summary mismatch")
            if not body.strip():
                result["gaps"] += 1
                continue
            # 仅保留该宿主实际能读的版本。过期的开场提醒仍可作为未结任务查询。
            probe = {k: v for k, v in row.items() if k != "continuity"}
            active = host in selected and shadow.permitted(probe, host, state["topics"])
            if row.get("depends"):
                active = False
            owner = host if active else ""
            grouped[owner].append(dict(kind="summary", speaker="summary", title=title, text=body,
                ts=row.get("recorded_at") or row.get("effective_at") or "", historical=True,
                until=row.get("until") or "", session="v1/" + row["origin"],
                source=key, locator=key + "/" + row["revision"], private=bool(row.get("personal"))))
            result["summaries"] += 1
            result["approved"] += int(active)
        for origin, files in doc["sources"].items():
            home = directory / "archive" / origin
            for key in files:
                if key.startswith("dreaming/history/"):
                    result["gaps"] += len(json.loads(_read(home, key))["unpaired"])
            for key, agent, row, i in _archive_messages(home, files):
                location = ("history/" if "lines" in row else "") + str(i)
                for role in ("user", "assistant"):
                    text = row.get(role)
                    if not isinstance(text, str) or not text.strip():
                        continue
                    grouped[""].append(dict(kind="raw", agent=agent, speaker=role, text=text,
                        ts=row.get(role + "_ts", row.get("ts")) or "", order=i, historical=True,
                        session=row.get("session_id") or row.get("sid") or Path(key).stem,
                        locator=f"{origin}/{key}/{location}", source=key))
                    result["messages"] += 1
            for key, agent, row, i in _archive_notes(home, files):
                grouped[""].append(dict(kind=row["type"], text=row["text"], ts=row.get("ts", ""),
                    session=row.get("session_id", ""), locator=f"{origin}/{key}/{i}", source=key,
                    agent=agent, order=i, historical=True))
                result["notes"] += 1
        readgate._source_current(state)
        from .memory import _record
        records = [_record(owner, dict(item, legacy=root)) for owner, batch in grouped.items()
                   for item in batch]
        incoming = {r["identity"] for r in records}
        with lib.view(write=True) as (head, db):
            if selected != head["hosts"]:
                raise ValueError("host selection changed during upgrade")
            prior = db.execute("SELECT generation FROM migrated WHERE root=?", (root,)).fetchone()
            if prior and prior[0] not in ancestors:
                raise ValueError("legacy rollback or divergent generation")
            outdated = [dict(id=r["id"], before=r["digest"], action="withdraw")
                        for r in db.execute("SELECT * FROM memory WHERE legacy=? AND NOT withdrawn", (root,))
                        if r["identity"] not in incoming]
            event = {}
            if not prior or prior[0] != directory.name or outdated:
                event = dict(migration=[root, directory.name], changes=outdated)
            result["retracted"] = len(outdated)
            result["added"] = lib._ingest(head, db, records, event=event)["added"]
    return result
