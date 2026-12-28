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
