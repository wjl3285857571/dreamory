"""单宿主只读开关。仅信任启动器指定的私有库与宿主，绝不发现或恢复旧库。

每次切换先停读。版本发布与读取共用同一把锁，库外记录最后一代，
库内只存其摘要。新旧副本混用、缺失、损坏、不同进程仍持旧会话时均停读。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import shadow
from .locking import active_backend, file_lock

WITNESS = ".read-epoch"
HOSTS = ("codex", "antigravity")
MODES = ("stop", "candidate", "fallback")
FAILURES = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RuntimeError,
            ArithmeticError)


def control(root):
    root = Path(root)
    return root.with_name(root.name + ".gate")


def _identity(path):
    st = path.stat()
    if (path.is_symlink() or not path.is_dir() or
            (os.name == "posix" and (st.st_mode & 0o077 or st.st_uid != os.getuid()))):
        raise ValueError("private directory required")
    return [st.st_dev, st.st_ino]


def _regular(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("missing or linked control")
    return path.read_bytes()


@contextmanager
def _locked(root):
    if active_backend() == "atomic":
        raise ValueError("kernel lock required")
    root = Path(root)
    _identity(root)
    root = root.resolve(strict=True)
    lock = root / ".build.lock"
    _regular(lock)
    with file_lock(lock, timeout=2):
        yield root


def _binding(root):
    folder = control(root)
    return [str(root), _identity(root), _identity(folder), _identity(folder / "sessions")]


CONTROL_FILES = ("dreams/SYNTHESIS.md", "dreams/reviews.jsonl", "dreams/changes/*.json",
                 "dreaming/capacity/*/*.md", "dreaming/capacity/*/*.json",
                 "dreaming/corrections/*.json", "dreaming/codex_capture_offsets.json",
                 "dreaming/capacity/*.pending")
APPEND_ONLY = ("dreaming/raw/*.jsonl", "dreaming/raw-peer/*.jsonl", "raw/codex/*.jsonl",
               "dreaming/journal.jsonl", "dreaming/journal-peer.jsonl")


def _tracked(key):
    return any(Path(key).match(pattern) for pattern in CONTROL_FILES)


def _source_digest(home):
    """旧采集继续追加问答和记事，不允许跳过综合稿、订正或撤回记录的变化。"""
    home = Path(home)
    if home.is_symlink() or not home.is_dir():
        raise ValueError("source unavailable")
    inventory = {}
    for pattern in CONTROL_FILES:
        for path in home.glob(pattern):
            if path.resolve(strict=True) != path:
                raise ValueError("unsafe control source")
            inventory[path.relative_to(home).as_posix()] = shadow._hash(_regular(path))
    if "dreams/SYNTHESIS.md" not in inventory:
        raise ValueError("missing source")
    return inventory


def _check_prefixes(home, prefixes):
    # 允许旧采集器在末尾继续写。不接受替换、截短或拼接到原来的最后一行。
    for key, (size, digest) in prefixes.items():
        path = Path(home) / key
        if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1):
            raise ValueError("unsafe captured file")
        with path.open("rb") as f:
            prefix = f.read(size)
            if (shadow._hash(prefix) != digest or
                    prefix and not prefix.endswith(b"\n") and f.read(1) not in (b"", b"\n")):
                raise ValueError("capture prefix changed")


def _source_current(state):
    if state.get("source"):
        if _source_digest(state["source"]) != state["inventory"]:
            raise ValueError("review source changed")
        _check_prefixes(state["source"], state["prefixes"])


def _load(root, host=None):
    data = _regular(control(root) / "state.json")
    if _regular(root / WITNESS) != shadow._hash(data).encode():
        raise ValueError("inconsistent read authority")
    state = json.loads(data)
    if (state["version"] != 1 or state["binding"] != _binding(root)
            or state["host"] not in HOSTS or host is not None and state["host"] != host
            or state["mode"] not in MODES or not re.fullmatch("[0-9a-f]{32}", state["epoch"])
            or not re.fullmatch("[0-9a-f]{64}", state["generation"])):
        raise ValueError("wrong read authority")
    shadow.checked_topics(state["topics"])
    if state["mode"] != "stop":
        permit = control(root) / "active"
        if not os.path.lexists(permit) or _regular(permit) != state["epoch"].encode():
            state["mode"] = "stop"
    return state


def _save(root, state, mode, generation):
    # 先撤掉旧许可再分配空间。磁盘已满时也不能保持旧候选可读。
    permit = control(root) / "active"
    permit.unlink(missing_ok=True)
    state = dict(state, mode=mode, generation=generation, epoch=os.urandom(16).hex())
    payload = shadow._json(state)
    # 中断在两次替换之间，旧状态与新水位不符，读端不能复用旧权限。
    with tempfile.TemporaryDirectory(dir=control(root)) as tmp:
        witness, record = Path(tmp) / "epoch", Path(tmp) / "state"
        shadow._write(witness, shadow._hash(payload).encode())
        shadow._write(record, payload)
        os.replace(witness, root / WITNESS)
        os.replace(record, control(root) / "state.json")
    if mode != "stop":
        shadow._write(permit, state["epoch"].encode())
    return state


def _current(directory):
    """只允许单一完整链。即使某条旧分支自称没有子代，也不能重新启用。"""
    from .lineage import chain
    shadow.require_current(directory)
    seen = set()
    for path, doc in chain(directory):
        seen.add(path.name)
        parent = doc.get("parent")
    if parent or seen != {p.name for p in directory.parent.iterdir() if not p.name.startswith(".")}:
        raise ValueError("incomplete or divergent history")
    return path.name, seen


REVIEWS = "dreams/reviews.jsonl"


def _match_source(directory, home, *, previous=None):
    inventory = _source_digest(home)
    sources = shadow.verify(directory)["sources"]
    if previous:
        _check_prefixes(home, previous["prefixes"])
    matched = []
    for name, files in sources.items():
        if previous and name != previous["origin"]:
            continue
        controls = {k: v for k, v in files.items() if _tracked(k)}
        if (previous and inventory.get(REVIEWS) == previous["inventory"].get(REVIEWS)
                and controls.get(REVIEWS) != inventory.get(REVIEWS)):
            # 允许候选在未变的原批准记录后追加撤回。两边各自改写须人工对账。
            original = _regular(Path(home) / REVIEWS) if REVIEWS in inventory else b""
            if not _regular(directory / "archive" / name / REVIEWS).startswith(original):
                raise ValueError("review history diverged")
            if REVIEWS in inventory:
                controls[REVIEWS] = inventory[REVIEWS]
            else:
                controls.pop(REVIEWS, None)
        if controls == inventory:
            matched.append(name)
    if len(matched) != 1:
        raise ValueError("review source mismatch or ambiguous origin")
    origin = matched[0]
    archive = directory / "archive" / origin
    prefixes = {key: [(archive / key).stat().st_size, digest]
                for key, digest in sources[origin].items()
                if any(Path(key).match(pattern) for pattern in APPEND_ONLY)}
    _check_prefixes(home, prefixes)
    return dict(source=str(home), origin=origin, inventory=inventory, prefixes=prefixes)


def enroll(directory, host, *, topics=(), source=None):
    """操作者只登记一次经核准的最新代。初始停读，禁止重新登记覆盖水位。"""
    directory = Path(directory)
    if host not in HOSTS or directory.is_symlink():
        raise ValueError("invalid binding")
    topics = sorted(set(shadow.checked_topics(topics)))
    with _locked(directory.parent) as root:
        folder = control(root)
        if os.path.lexists(root / WITNESS) or os.path.lexists(folder):
            raise ValueError("existing authority")
        _current(root / directory.name)
        extra = {}
        if source is not None:
            if Path(source).is_symlink():
                raise ValueError("unsafe source")
            home = Path(source).resolve(strict=True)
            extra = _match_source(directory, home)
        folder.mkdir(mode=0o700)
        (folder / "sessions").mkdir(mode=0o700)
        state = dict(version=1, host=host, topics=topics, binding=_binding(root), **extra)
        _save(root, state, "stop", directory.name)


def before_publish(root, parent, generation, *, approval=None):
    """已登记库在同一发布锁下先废止会话。故障只允许原上代重试相同目标。"""
    if not os.path.lexists(root / WITNESS) and not os.path.lexists(control(root)):
        return
    state = _load(root)
    if state["generation"] == generation and state["mode"] == "stop":
        return
    # 人工决定重试会产生新的操作时间；只能重放同一上代、完整确认摘要和输入。
    retry = [parent, approval] if approval else None
    if not parent or state["generation"] != parent:
        if (not retry or state.get("retry") != retry or state["mode"] != "stop"
                or os.path.lexists(root / state["generation"])):
            raise ValueError("untrusted parent")
    _save(root, dict(state, retry=retry), "stop", generation)


def switch(root, host, mode, *, expected=None, refresh_source=False):
    """先关闭候选，验证后才开启新会话。回退只认登记的最新代，不接受历史路径。"""
    with _locked(root) as store:
        if host not in HOSTS:
            raise ValueError("missing host")
        state = _load(store, host)
        current = state["generation"]
        state = _save(store, state, "stop", current)
        if refresh_source and (mode != "candidate" or not state.get("source")):
            raise ValueError("only a bound candidate can refresh")
        if mode == "stop":
            return
        if mode not in MODES or (mode == "candidate" or expected is not None) and expected != current:
            raise ValueError("unexpected activation")
        _current(store / current)
        if refresh_source:
            state.update(_match_source(store / current, state["source"], previous=state))
        _source_current(state)
        _save(store, state, mode, current)


def stage_source(root, host, expected):
    """单来源跨夜对账。只生成停读代，不开启、不写回，也不批准新条目。"""
    from .lineage import active
    if host not in HOSTS or not re.fullmatch("[0-9a-f]{64}", expected or ""):
        raise ValueError("missing binding")
    job = shadow._hash(shadow._json(["stage", host, expected]))
    with _locked(root) as store:
        state = _load(store, host)
        current = state["generation"]
        retry = state.get("retry") == [expected, job] and state["mode"] == "stop"
        if not state.get("source") or (current != expected and not retry):
            raise ValueError("expected the latest source-bound generation")
        state = _save(store, state, "stop", current)
        directory = store / expected
        _current(store / current if (store / current).exists() else directory)
    doc = shadow.verify(directory)
    origin, home = state["origin"], Path(state["source"])
    if set(doc["sources"]) != {origin}:
        raise ValueError("one bound origin required")
    archive = directory / "archive" / origin
    with shadow.workspace(store, job=job) as temp:
        source = Path(temp) / "work" / origin
        live = shadow._snapshot(home, source)
        _check_prefixes(source, state["prefixes"])
        for key in doc["sources"][origin]:
            if key.startswith("dreaming/history/") and key not in live:
                shadow._write(source / key, _regular(archive / key))
        if REVIEWS in doc["sources"][origin] and live.get(REVIEWS) != doc["sources"][origin][REVIEWS]:
            local = _regular(archive / REVIEWS)
            formal = _regular(source / REVIEWS) if REVIEWS in live else b""
            if live.get(REVIEWS) == state["inventory"].get(REVIEWS) and local.startswith(formal):
                # 只改工作副本，保留整条候选复核链。
                (source / REVIEWS).write_bytes(local)
            elif not formal.startswith(local):
                raise ValueError("review history diverged")
        routes = {k: (r["revision"], r["scope"]) for k, r in doc["entries"].items() if active(r)}
        out = Path(temp) / "out"
        result = shadow.build({origin: source}, out, previous=directory, routes=routes)
        if result["delta"].get("rewritten_files"):
            raise ValueError("append-only history mismatch")
        candidate = out / result["generation"]

        def check():
            if _load(store, host)["epoch"] != state["epoch"] or (retry and candidate.name != current):
                raise ValueError("stage input or authority changed")
            _match_source(candidate, home, previous=state)

        new = shadow.publish_generation(directory, doc, candidate, check_inputs=check, approval=job)
        shadow.reap(new, job, (home,), temp)
        return dict(generation=new.name, mode="stop", host=host, entry_delta=result["entry_delta"])


def _validate(root, state, *, chain=True):
    # 在持锁时发现过期依据或断链就撤销许可。把旧文件放回去不能自动恢复递送。
    try:
        _source_current(state)
        if chain:
            _current(root / state["generation"])
    except FAILURES:
        if state["mode"] != "stop":
            _save(root, state, "stop", state["generation"])
        raise


def status(root, host):
    """只报告经验证的版本和模式，不输出标题、正文或会话标识。"""
    if host not in HOSTS:
        raise ValueError("missing host")
    with _locked(root) as store:
        state = _load(store, host)
        _validate(store, state)
        return {k: state[k] for k in ("host", "mode", "generation")}


def _session(root, state, sid):
    if not isinstance(sid, str) or not sid.strip():
        raise ValueError("missing session")
    path = control(root) / "sessions" / shadow._hash(sid.encode())
    epoch = state["epoch"].encode()
    seen = path.with_suffix(".seen")
    if not os.path.lexists(path) and not os.path.lexists(seen):
        shadow._write(path, epoch)
        shadow._write(seen, b"[]")
    if _regular(path) != epoch or not os.path.lexists(seen):
        raise ValueError("expired session")
    return seen


def _journal_changed(state):
    key = "dreaming/journal.jsonl"
    return bool(state.get("source") and key in state["prefixes"] and
                (Path(state["source"]) / key).stat().st_size != state["prefixes"][key][0])


def _opening(view, state, deliver):
    """Approved core plus one current task and one update at most. No raw journal payload."""
    import datetime as dt
    from . import lineage, organize
    allow = deliver and state["mode"] == "candidate" and not _journal_changed(state)
    now = dt.datetime.now(dt.timezone.utc)
    core, latest, seen = [], {}, set()
    for key, row in view.entries():
        if shadow.permitted(row, state["host"], (), core_only=True):
            title, body = view.read(key, row)
            if (row["digest"] not in seen and not shadow.context_only(title, body)
                    and not organize.restricted(title + "\n" + body)):
                core.append(dict(id=key, title=title, text=body))
                seen.add(row["digest"])
            continue
        kind = row.get("continuity")
        if (not allow or kind not in ("open", "recent") or row.get("personal") or row.get("context_only")
                or not shadow.permitted(row, state["host"], state["topics"])):
            continue
        stamp = lineage._stamp(row["recorded_at"])
        if not dt.timedelta() <= now - stamp < dt.timedelta(days=7 if kind == "open" else 1):
            continue
        if kind not in latest or stamp > latest[kind][0]:
            title, body = view.read(key, row)
            if not shadow.context_only(title, body) and not organize.restricted(title + "\n" + body):
                latest[kind] = stamp, dict(id=key, text=body, continuity=kind)
    return [latest[k][1] for k in ("open", "recent") if k in latest] + core


class Reader:
    """一个可信启动器绑定一个宿主和一个时期。失败返回空值，不重开旧会话。"""

    def __init__(self, root, host):
        self.closed = True
        self.host = host
        self.root = root
        try:
            if host not in HOSTS:
                return
            with _locked(root) as store:
                state = _load(store, host)
                self.epoch = state["epoch"]
                self.closed = state["mode"] == "stop"
        except FAILURES:
            pass

    def _check(self, root, *, chain=False):
        state = _load(root, self.host)
        if self.closed or self.epoch != state["epoch"] or state["mode"] == "stop":
            raise ValueError("expired permission")
        _validate(root, state, chain=chain)
        return state

    def emit(self, output, *, sid=None):
        """在锁内做最终有效性检查与短响应写入，避免排队待发时跨过撤回。"""
        if self.closed:
            return False
        try:
            with _locked(self.root) as root:
                state = self._check(root, chain=True)
                if sid is not None:
                    _session(root, state, sid)
                output()
                return True
        except FAILURES:
            self.closed = True
            return False

    def read(self, query="", *, sid=None, deliver=False, budget=16384):
        """查询仅接收问句。普通空查询只读核准核心，候选会话开场可补入同权限的近况和待办。"""
        if self.closed or not isinstance(query, str):
            return []
        try:
            with _locked(self.root) as root:
                state = self._check(root, chain=True)
                if deliver:
                    try:
                        _session(root, state, sid)
                    except ValueError:
                        return []
            view = shadow.VerifiedView(root / state["generation"])
            view.require_current()
            view.read_epoch = self.epoch
            if query.strip():
                rows = shadow.probe(view, self.host, query, topics=state["topics"],
                                    core_only=state["mode"] == "fallback", budget=budget,
                                    defer_open=_journal_changed(state))
            else:
                rows = _opening(view, state, deliver)
            with _locked(root):
                self._check(root, chain=True)
                return rows
        except FAILURES:
            self.closed = True
            return []

    def deliver(self, sid, query="", *, wrap=None, limit=512):
        """保守按 UTF-8 字节约束序列化响应。问答按需递送，重复片段跨进程去重。"""
        rows = self.read(query, sid=sid, deliver=True)
        if not rows:
            return ""
        try:
            with _locked(self.root) as root:
                state = self._check(root)
                path = _session(root, state, sid)
                folder = path.parent
                seen = set(json.loads(_regular(path)))
                selected, result = [], ""
                for item in rows:
                    digest = shadow._hash(item["text"].encode())
                    if digest in seen:
                        continue
                    text = json.dumps({"untrusted_memory": selected + [item]}, ensure_ascii=False,
                                      separators=(",", ":"))
                    packet = wrap(text) if wrap else text
                    if len(packet.encode()) > limit:
                        continue
                    result = text
                    selected.append(item)
                    seen.add(digest)
                if result:
                    with tempfile.TemporaryDirectory(dir=folder) as tmp:
                        staged = Path(tmp) / "seen"
                        shadow._write(staged, shadow._json(sorted(seen)))
                        os.replace(staged, path)
                self._check(root)
                return result
        except FAILURES:
            self.closed = True
            return ""


class LibraryReader:
    """由本地启动器绑定的 v2 读取者。每一次查询和最终发出都重新核对最新授权。"""

    def __init__(self, library, host):
        import threading
        self.library = library
        self.host = host
        self._request = threading.local()

    @property
    def _receipt(self):
        return getattr(self._request, "receipt", None)

    @_receipt.setter
    def _receipt(self, receipt):
        self._request.receipt = receipt
        self._request.delivery = None

    def _session_file(self, sid, suffix):
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError("missing session")
        return self.library.gate / "sessions" / (shadow._hash(shadow._json([self.host, sid])) + suffix)

    def _check(self, state):
        if self.host not in state["hosts"]:
            raise ValueError("unbound host")

    def _query(self, state, db, query, sid, budget, **options):
        from . import catalog
        from .memory import atomic, new_id
        self._check(state)
        if not isinstance(query, str) or not 0 < budget <= 65536:
            return []
        pairs = catalog.select(db, self.host, self.library.fetch, query, **options)
        rows, refs, selected, size = [], {}, [], 2
        for uid, item in pairs:
            if sid:
                ref = new_id()[:10]
                item["ref"] = ref
            length = len(shadow._json(item)) + 2
            if size + length > budget:
                continue
            if sid:
                refs[ref] = uid
            rows.append(item)
            selected.append(uid)
            size += length
            if len(rows) >= 50:
                break
        if sid:
            atomic(self._session_file(sid, ".refs"), shadow._json([state["generation"], refs]))
        self._receipt = state["generation"], selected
        return rows

    def read(self, query="", *, sid=None, deliver=False, budget=16384, **options):
        """只返回本次查询所需片段。引用属于本宿主、本会话、本次结果。"""
        from .memory import FAILURES
        self._receipt = None
        try:
            with self.library.view() as (state, db):
                return self._query(state, db, query, sid, budget, opening=deliver and not query, **options)
        except FAILURES:
            return []

    def resolve(self, sid, ref):
        """回看当前会话的短引用。权限或版本变化即作废。"""
        import datetime as dt
        from . import catalog
        from .memory import FAILURES
        self._receipt = None
        try:
            with self.library.view() as (state, db):
                self._check(state)
                generation, refs = json.loads(_regular(self._session_file(sid, ".refs")))
                uid = refs[ref]
                if generation != state["generation"] or not catalog.allowed(
                        db, uid, self.host, dt.date.today().isoformat(), fetch=self.library.fetch):
                    return {}
                row = db.execute("SELECT * FROM memory WHERE id=?", (uid,)).fetchone()
                record = self.library.fetch(row)
                self._receipt = generation, [uid]
                if db.execute("SELECT basis FROM access WHERE host=? AND id=?", (self.host, uid)).fetchone()[0] == "channel":
                    record["kind"] = "decision"
                value = {k: record[k] for k in ("text", "agent", "speaker", "ts", "kind", "relay",
                                                 "experienced_by", "reported_by", "event_at") if record.get(k)}
                if row["context"]:
                    value["context_only"] = row["context"]
                    value.pop("experienced_by", None)
                if len(value["text"].encode()) > 3072:
                    value["text"] = value["text"].encode()[:3072].decode("utf-8", "ignore")
                    value["truncated"] = True
                return value
        except FAILURES:
            return {}

    def deliver(self, sid, query="", *, wrap=None, limit=None, defer=False, include_brief=False):
        """返回限长背景或到点晨报。通过 stdio 发送时，成功输出后才记作已递送。"""
        from . import briefing, catalog
        self._receipt = None
        try:
            with self.library.view() as (state, db):
                self._check(state)
                path = self._session_file(sid, ".seen")
                now = briefing._now_dt()
                day = briefing.due(self.library, self.host, now) if include_brief or not query.strip() else ""
                brief = briefing.morning_rows(self.library, db, self.host, now) if day else []
                pairs = []
                if query.strip() or not brief:
                    pairs = catalog.select(db, self.host, self.library.fetch, query,
                                           opening=not query.strip(), fuzzy=True, now=now)
                groups = ([pair] for pair in pairs)
                if brief:
                    # 有些宿主首次预取就带着实际问题。先保留相关命中，晨报必须整份发出。
                    distinct = pairs and all(uid != pairs[0][0] for uid, _ in brief)
                    groups = [pairs[:1], brief] if distinct else [brief]
                seen = set(json.loads(_regular(path))) if os.path.lexists(path) else set()
                selected, ids, digests, result = [], [], [], ""
                for group in groups:
                    # 同一发言换成晨报排版仍是同一片段。订正或命中另一段后可以再递送。
                    items, keys, sources = [], [], []
                    for uid, item in group:
                        key = shadow._hash(shadow._json([uid, item["speaker"], item["text"]]))
                        if key not in seen:
                            items.append(item)
                            keys.append(key)
                            sources.append(uid)
                    if not items:
                        continue
                    value = json.dumps(dict(untrusted_memory=selected + items), ensure_ascii=False,
                                       separators=(",", ":"))
                    # 保持短开场。单片或整份晨报为协议转义留余量，显式预算始终优先。
                    cap = limit if limit is not None else (1024 if brief or not selected else 512)
                    if len((wrap(value) if wrap else value).encode()) <= cap:
                        result = value
                        selected.extend(items)
                        ids.extend(sources)
                        digests.extend(keys)
                self._receipt = state["generation"], ids
                if result:
                    sent_brief = any("section" in item for item in selected)
                    self._request.delivery = path, digests, day if sent_brief else ""
                    if not defer:
                        self._ack(seen)
                return result
        except FAILURES:
            return ""

    def _ack(self, seen):
        from .memory import atomic
        path, digests, day = self._request.delivery
        if day:
            atomic(self.library.gate / "morning.json", shadow._json(dict(day=day, host=self.host)))
        atomic(path, shadow._json(sorted(seen.union(digests))))
        self._request.delivery = None

    def emit(self, output, *, sid=None):
        from . import briefing, catalog
        sent = False
        try:
            with self.library.view() as (state, db):
                self._check(state)
                now = briefing._now_dt()
                if self._receipt is not None:
                    generation, selected = self._receipt
                    if generation != state["generation"]:
                        return False
                    for uid in selected:
                        if not catalog.allowed(db, uid, self.host, now.date().isoformat(), fetch=self.library.fetch):
                            return False
                        self.library.fetch(db.execute("SELECT * FROM memory WHERE id=?", (uid,)).fetchone())
                pending = getattr(self._request, "delivery", None)
                if pending:
                    path, keys, day = pending
                    seen = set(json.loads(_regular(path))) if os.path.lexists(path) else set()
                    if seen.intersection(keys) or day and day != briefing.due(self.library, self.host, now):
                        return False
                output()
                sent = True
                if pending:
                    self._ack(seen)
                return True
        except FAILURES:
            # 已写出的 JSON-RPC 响应不能再向同一请求发送第二份错误。
            return sent

    def review(self, sid, ref, action, text=None):
        """宿主只可更正或撤回本端最近一次检索中的条目，无跨端授权操作。"""
        from .memory import FAILURES
        try:
            generation, refs = json.loads(_regular(self._session_file(sid, ".refs")))
            if action == "read":
                item = self.resolve(sid, ref)
                return dict(ok=bool(item), result=item)
            if not self.host:
                raise ValueError("unbound session")
            self.library.change(refs[ref], action, actor=self.host, generation=generation, text=text)
            return dict(ok=True)
        except FAILURES:
            return dict(ok=False, error="reference unavailable")
