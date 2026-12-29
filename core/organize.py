"""Local project associations. A topic link never grants read access."""
from __future__ import annotations

import re
from collections import defaultdict

from . import triage

_NAME = r"[A-Za-z][a-zA-Z0-9_-]{1,63}"
_NAMES = re.compile(
    r"(?<![a-zA-Z0-9_-])(" + _NAME + r")\s*项目"
    r"|(?:项目\s*[:：]\s*|[Pp]roject\s+)(?![a-zA-Z0-9_-]{65})(" + _NAME + r"|[\u4e00-\u9fff]{2,16})"
    r"|(?:项目|专题)\s*[「《]([^」》\n]{2,32})[」》]")
_PRIVATE = re.compile(r"仅自己可见|仅限本人|私人备注|禁止共享|不要共享|不可共享|只让你知道|别告诉其他助手|仅限本助手|\bprivate[ -]only\b", re.I)


def restricted(text):
    return bool(_PRIVATE.search(text) or triage.personal(text))


def project_ids(projects):
    from .lineage import alias_id
    if (not isinstance(projects, (list, tuple))
            or any(not isinstance(p, str) or not re.fullmatch(_NAME, p) for p in projects)):
        raise ValueError("invalid project names")
    return sorted({alias_id(name) for name in projects})


def catalog(rows, bodies, known=()):
    """Rebuild from the current projection. Preserve one body and one route per item."""
    from .lineage import alias_id
    known = set(known)
    index = defaultdict(set)
    texts = {k: bodies[k] for k, row in rows.items() if row["scope"] not in ("blocked", "superseded")}
    names = {name.strip().casefold() for text in texts.values() for group in _NAMES.findall(text)
             for name in group if name.strip() and name.isprintable()}
    for key, text in texts.items():
        scope = rows[key]["scope"]
        if scope.startswith("topics/") and scope != "topics/overflow":
            index[alias_id(scope.split("/")[1])].add(key)
        for token in re.findall(r"[a-z0-9_-]+", text.casefold()):
            if token in names or (known and 2 <= len(token) <= 64 and alias_id(token) in known):
                index[alias_id(token)].add(key)
        for group in _NAMES.findall(text):
            for name in group:
                if name.strip().casefold() in names:
                    index[alias_id(name)].add(key)
    return {group: sorted(keys) for group, keys in sorted(index.items())}


def extract(records, suggestion):
    """Accept only bounded indices from an untrusted nightly selector. Labels are advisory."""
    if not isinstance(suggestion, dict) or set(suggestion) != {"keep", "labels"}:
        raise ValueError("invalid nomination")
    labels, keep = suggestion["labels"], suggestion["keep"]
    if (not isinstance(labels, list) or len(labels) != len(records)
            or any(label not in ("decision", "daily", "fact", "fix") for label in labels)
            or not isinstance(keep, list) or len(keep) > 2):
        raise ValueError("invalid nomination data")
    items, seen = [], set()
    for i in keep:
        if type(i) is not int or not 0 <= i < len(records):
            raise ValueError("unknown nomination")
        text = records[i].get("text")
        if (not isinstance(text, str) or not text.strip() or not text.isprintable()
                or text.strip().startswith("#") or records[i].get("type") not in ("daily", "decision", "fact", "fix")):
            raise ValueError("invalid journal text")
        if text not in seen:
            items.append((i, text))
            seen.add(text)
    return items


def _statements(home):
    """Use verified historical turns, then only later appends. Never reread the replaced prefix."""
    import json
    from . import corrections, lineage, history
    prefixes = {}
    for path in (home / "dreaming/history").glob("*.json"):
        turns = history.verify(home, path)
        proof = json.loads(path.read_bytes())["raw"]
        prefixes[proof["path"]] = proof["size"]
        for turn in turns:
            yield turn["user"], lineage._stamp(turn["ts"])
    for folder in ("dreaming/raw", "raw/codex"):
        for path in (home / folder).glob("*.jsonl"):
            offset = prefixes.get(path.relative_to(home).as_posix(), 0)
            with path.open("rb") as stream:
                stream.seek(offset)
                text = stream.read().decode()
            if not offset:
                text = corrections.view(path, text)
            for line in text.split("\n"):
                if not line.strip():
                    continue
                turn = json.loads(line)
                if (turn.get("type") != "turn" or turn.get("session_id") != path.stem
                        or not isinstance(turn.get("user"), str)):
                    continue
                try:
                    stamp = lineage._stamp(turn.get("ts"))
                except ValueError:
                    continue
                yield turn["user"], stamp


def _preference(text):
    """Only a single direct statement can contradict a previously matched preference."""
    from . import review
    if review.QUOTE.search(text) or triage.context_only("", text):
        return None
    match = review.PREF.fullmatch(text.removesuffix("。"))
    if match and not re.search(r"[?？!！;；。]", text.removesuffix("。")):
        negative, verb, obj = match.groups()
        return negative, verb, obj.strip()
    return None


def evidence(archive, rows, bodies):
    """An exact, later user reversal can pause an old grant, never create a new one."""
    from . import lineage
    wanted = defaultdict(set)
    for key, row in rows.items():
        if row["scope"] not in ("blocked", "superseded") and not row.get("context_only"):
            wanted[row["origin"]].add(bodies[key].partition("\n")[2].strip())
    matched, withdrawn = {}, {}
    for origin, targets in wanted.items():
        for text, stamp in _statements(archive / origin):
            text = text.strip()
            if not text:
                continue
            if text in targets:
                token = origin, text
                matched[token] = max(stamp, matched.get(token, stamp))
            if "不再" in text:
                pref = _preference(text)
                if pref and pref[0] == "不再":
                    token = origin, pref[1:]
                    withdrawn[token] = max(stamp, withdrawn.get(token, stamp))
    proven = set()
    for key, row in rows.items():
        body = bodies[key].partition("\n")[2].strip()
        stamp = matched.get((row["origin"], body))
        if stamp is None or row.get("context_only"):
            continue
        proven.add(key)
        pref = _preference(body)
        if pref and not pref[0] and withdrawn.get((row["origin"], pref[1:]), stamp) > stamp:
            if lineage.active(row):
                row["scope"] = "pending"
            if row["scope"] == "pending":
                row["reason"] = "retracted"
    return proven


def reconcile(rows, proven):
    """Maintenance labels stay separate from grants, even for exact matches."""
    groups, outcomes, seen = defaultdict(list), {}, set()
    for key, row in sorted(rows.items()):
        identity = row["origin"], row["scope"], row["digest"], row["kind"], row.get("personal")
        if row["scope"] in ("superseded", "blocked") or row.get("reason") == "closed":
            state = "expired" if row.get("review") == "expired" else "inactive"
        elif row.get("reason") == "retracted":
            state = "retracted"
        elif row["scope"] == "conflict":
            state = "disputed"
            groups[row["conflict"]].append(key)
        elif identity in seen:
            state = "duplicate"
        elif row.get("context_only"):
            state = "context"
        elif row.get("personal"):
            state = "owner"
        elif key in proven:
            state = "matched_user"
        else:
            state = "unverified"
        outcomes[key] = state
        seen.add(identity)
    resolved = {r.get("conflict") for k, r in rows.items() if outcomes[k] == "retracted"}
    for group, keys in groups.items():
        if len(keys) == 1 and keys[0] in proven and group in resolved:
            outcomes[keys[0]] = "matched_user"
    return outcomes


_TASK = re.compile(
    r"(?:待办[:：]|未完成[:：]|(?:我|我们)?(?:今天|明天|后天|今晚|下周|下次|回头|稍后)?"
    r"(?:还得|还要|还需要|记得|记着|别忘了?|提醒我|计划)|"
    r"(?:我|我们)?(?:今天|明天|后天|今晚|下周|下次|回头|稍后)要)\s*([^？?。\n]+)[。！!]?"
)
_END = re.compile(r"(?:我|我们)?(已(?:经)?完成|已(?:经)?取消|已关闭|取消待办)[:：]?\s*([^？?。\n]+)[。！!]?")


def task_event(text):
    """从完整的直接陈述提取状态。建议、转述、问句不改变任务。"""
    if triage.context_only("", text):
        return None
    done = _END.fullmatch(text.strip())
    if done:
        return ("cancelled" if "取消" in done[1] else "done"), done[2].strip()
    name = task(text)
    return ("open", name) if name else None


def task(text):
    match = _TASK.fullmatch(text.strip()) if not triage.context_only("", text) else None
    return match[1].strip() if match else None


def current(row):
    """A task can age out between builds. A future note cannot describe the present."""
    import datetime as dt
    from . import lineage
    kind = row.get("continuity")
    if not kind:
        return True
    age = dt.datetime.now(dt.timezone.utc) - lineage._stamp(row["recorded_at"])
    return age >= dt.timedelta() and (kind != "open" or age < dt.timedelta(days=7))


def continuity(archive, rows, bodies):
    """Index only an approved, byte-equivalent daily note. Completion wins ties."""
    import json
    from . import lineage
    notes, closed = {}, {}
    for origin in {r["origin"] for r in rows.values() if lineage.active(r)}:
        journal = archive / origin / "dreaming/journal.jsonl"
        if not journal.exists():
            continue
        for line in journal.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            record = json.loads(line)
            text = record.get("text")
            if record.get("type") != "daily" or not isinstance(text, str) or not text.strip():
                continue
            try:
                stamp = lineage._stamp(record.get("ts"))
            except ValueError:
                continue
            done = re.fullmatch(r"(?:已完成|已取消|已关闭)[:：]\s*(.+)", text)
            table, key = (closed, (origin, done[1].strip())) if done else (notes, (origin, text))
            table[key] = max(stamp, table.get(key, stamp))
    for key, row in rows.items():
        if (not lineage.active(row) or row["scope"] == "core" or row.get("context_only")
                or row.get("personal") or row.get("review") == "correct"):
            continue
        body = bodies[key].partition("\n")[2]
        stamp = notes.get((row["origin"], body))
        if stamp is None:
            continue
        name = task(body)
        if name:
            end = closed.get((row["origin"], name))
            if end and end >= stamp:
                row.update(scope="pending", reason="closed")
                continue
        row.update(continuity="open" if name else "recent", recorded_at=stamp.isoformat())
