"""本机统一库。不可变原件 + 每代增量清单是恢复依据，SQLite 与 Markdown 均可丢弃。

Archive 是受信的本地维护入口，失败抛出异常以中止发布。宿主只持有绑定的
Reader，任何校验失败都停读。v1 快照仍由 readgate 独立管理。
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import catalog, readgate, shadow

FAILURES = readgate.FAILURES
_UID = re.compile(r"[A-Za-z0-9_-]{22}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class Conflict(ValueError):
    """同一消息编号出现不同原文。暂停该条，避免每次读取都重放。"""


def new_id():
    """RFC 9562 §5.4，随机 128 位中设置 version 与 variant 后无填充编码。"""
    raw = bytearray(os.urandom(16))
    raw[6] = (raw[6] & 15) | 64
    raw[8] = (raw[8] & 63) | 128
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _now():
    return dt.datetime.now().astimezone().isoformat()


def _check_id(value):
    if not isinstance(value, str) or not _UID.fullmatch(value):
        raise ValueError("invalid memory id")
    return value


def _hosts(values):
    if (not isinstance(values, (list, tuple)) or
            any(not isinstance(v, str) or not shadow.NAME.fullmatch(v) for v in values)):
        raise ValueError("invalid host binding")
    return sorted(set(values))


def atomic(path, data):
    """同卷私有暂存，读端永远看不到半个文件。"""
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("linked output")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "next"
        shadow._write(stage, data)
        os.chmod(stage, 0o600)
        os.replace(stage, path)


def _record(owner, data):
    kind, text = data["kind"], data["text"]
    agent = data.get("agent", owner)
    speaker = data.get("speaker", "summary" if kind == "summary" else "note")
    if (kind not in catalog.KINDS or not isinstance(text, str) or not text.strip()
            or speaker not in ("user", "assistant", "note", "summary")
            or not isinstance(data.get("locator"), str) or not data["locator"]
            or kind == "raw" and speaker not in ("user", "assistant")
            or kind != "raw" and speaker in ("user", "assistant")):
        raise ValueError("missing evidence")
    _hosts([v for v in (agent, owner) if v])
    record = dict(owner=owner, agent=agent, speaker=speaker, kind=kind, text=text,
                  captured_at=data.get("captured_at") or _now(), order=int(data.get("order", 0)),
                  historical=bool(data.get("historical")), private=bool(data.get("private")))
    for field in ("ts", "session", "locator", "subject", "source", "event_at", "project",
                  "title", "until", "relay", "experienced_by", "reported_by", "legacy"):
        val = data.get(field, "")
        if not isinstance(val, str):
            raise ValueError("invalid evidence field")
        if val or field in ("ts", "session", "locator"):
            record[field] = val
    if record.get("until"):
        dt.date.fromisoformat(record["until"])
    if record.get("event_at") and not catalog.timestamp(record["event_at"])[0]:
        raise ValueError("invalid event time")
    if data.get("depends"):
        record["depends"] = sorted({_check_id(uid) for uid in data["depends"]})
    # 有原消息编号只按来源定位，原文冲突需订正；行号必须同时核对原文和时间。
    key = [owner, agent, record["session"], speaker, record["locator"]]
    clock = "" if data.get("capture_clock") else record["ts"]
    record["original"] = shadow._hash(shadow._json([kind, text, clock]))
    if record.get("legacy"):
        key.extend([record["legacy"], record["original"], record.get("until")])
    if record["locator"].startswith("line:"):
        key.append(record["original"])
    record["identity"] = shadow._hash(shadow._json(key))
    return record


class Archive:
    """只打开明确指定的本机目录。创建和恢复必须是独立的显式操作。"""

    def __init__(self, home):
        self.home = Path(home).expanduser().resolve()
        self.root = self.home / "library"
        self.gate = readgate.control(self.root)
        self.index = self.root / "index.sqlite"
        self.versions = self.root / "versions"
        self.state = self.gate / "state.json"

    @classmethod
    def create(cls, home, hosts):
        lib = cls(home)
        hosts = _hosts(hosts)
        if os.path.lexists(lib.root) or os.path.lexists(lib.gate):
            raise ValueError("library already exists")
        lib.home.mkdir(parents=True, mode=0o700, exist_ok=True)
        lib.root.mkdir(mode=0o700)
        lib.gate.mkdir(mode=0o700)
        for directory in (lib.versions, lib.root / "Raw", lib.root / "edits",
                          lib.root / "Daily", lib.gate / "sessions"):
            directory.mkdir(mode=0o700)
        shadow._write(lib.root / ".build.lock", b"")
        with lib.lock(), lib._connect(lib.index, fresh=True) as db:
            lib._commit(db, dict(seq=0, generation="", hosts=hosts), dict(hosts=hosts, added={}))
        return lib

    def lock(self):
        return readgate._locked(self.root)

    def _version(self, seq):
        return self.versions / f"{seq:016d}.json"

    def _binding(self):
        return readgate._binding(self.root) + [readgate._identity(self.versions)]

    def _head(self, *, recovery=False, controls_only=False):
        raw = readgate._regular(self.state)
        witness = readgate._regular(self.root / readgate.WITNESS)
        if witness != shadow._hash(raw).encode():
            if not (recovery or controls_only):
                raise ValueError("authority mismatch")
            raw = readgate._regular(self.gate / "next-state")
            if witness != shadow._hash(raw).encode():
                raise ValueError("unverified recovery state")
        state = json.loads(raw)
        if (state["version"] != 1 or state["binding"] != self._binding()
                or shadow._hash(readgate._regular(self._version(state["seq"]))) != state["generation"]
                or not (recovery or controls_only) and os.path.lexists(self._version(state["seq"] + 1))):
            raise ValueError("incomplete or stale generation")
        if controls_only and os.path.lexists(self._version(state["seq"] + 1)):
            # 未封口时只允许原通道暂存。涉及绑定、授权变更时等待重建。
            successor = readgate._regular(self._version(state["seq"] + 1))
            if (json.loads(readgate._regular(self.gate / "publishing")) != [
                    state["generation"], shadow._hash(successor)]
                    or {"profiles", "hosts"}.intersection(json.loads(successor))):
                raise ValueError("capture route pending")
        if not (recovery or controls_only) and shadow._hash(readgate._regular(self.index)) != state["index"]:
            raise ValueError("rebuild index")
        return state

    def _connect(self, path, *, fresh=False, writing=True):
        """由存储适配器注入，只连接本库索引。"""
        raise NotImplementedError

    @contextmanager
    def view(self, *, write=False):
        if not write and (self.gate / "inbox").is_dir():
            from . import inbox
            inbox.drain(self)
        with self.lock():
            state = self._head()
            with self._connect(self.index, writing=write) as db:
                yield state, db

    def _path(self, uid, revision):
        _check_id(uid)
        folder = self.root / ("edits" if revision else "Raw")
        readgate._identity(folder)
        return folder / (f"{uid}-{revision}.json" if revision else f"{uid}.json")

    def fetch(self, row):
        data = readgate._regular(self._path(row["id"], row["revision"]))
        if shadow._hash(data) != row["digest"]:
            raise ValueError("record changed")
        record = json.loads(data)
        if record["id"] != row["id"]:
            raise ValueError("wrong record")
        return record

    def _project(self, db, days=None):
        directory = self.root / "Daily"
        readgate._identity(directory)
        if days is None:
            days = {r[0] for r in db.execute("SELECT DISTINCT day FROM memory")}
            days.update(p.stem for p in directory.glob("????-??-??.md"))
        for day in days - {""}:
            dt.date.fromisoformat(day)
            target = directory / (day + ".md")
            body = catalog.daily(db, day, self.fetch)
            if body:
                atomic(target, body.encode())
            else:
                target.unlink(missing_ok=True)
        atomic(self.root / "LongTerm.md", catalog.long_term(db, self.fetch).encode())
        atomic(self.root / "Practices.md", catalog.practices(db, self.fetch).encode())

    def _apply(self, db, delta):
        days, subjects = set(), set()
        if "migration" in delta:
            db.execute("INSERT OR REPLACE INTO migrated VALUES(?,?)", delta["migration"])
        for host in delta.get("detach", []):
            db.execute("""DELETE FROM access WHERE id IN
                (SELECT id FROM memory WHERE owner<>access.host AND (owner=? OR access.host=?))""",
                       (host, host))
        for owner, audiences in delta.get("narrow", {}).items():
            # 权限收紧只撤销流授权，显式单条授权独立保留。
            for host in audiences:
                db.execute("""DELETE FROM access WHERE host=? AND basis='channel'
                              AND id IN (SELECT id FROM memory WHERE owner=?)""", (host, owner))
        for uid, digest in delta.get("added", {}).items():
            row = dict(id=uid, digest=digest, revision=0)
            subject, day = catalog.index_record(db, self.fetch(row), digest, 0)
            subjects.add(subject)
            days.add(day)
        for uid, recipients in delta.get("channel", {}).items():
            # 受权的实时消息可能被后台先归档。只允许首次确认，不能复活已撤销的授权。
            db.execute("UPDATE access SET basis='manual' WHERE id=? AND basis='import'", (uid,))
            db.executemany("INSERT OR IGNORE INTO access VALUES(?,?,'channel')",
                           [(uid, h) for h in recipients])
        for change in delta.get("changes", []):
            uid = change["id"]
            old = db.execute("SELECT * FROM memory WHERE id=?", (uid,)).fetchone()
            if not old or old["digest"] != change["before"]:
                raise ValueError("stale revision")
            action = change["action"]
            days.add(old["day"])
            subjects.add(old["subject"])
            if action == "correct":
                record = self.fetch(dict(id=uid, revision=delta["seq"], digest=change["digest"]))
                subject, day = catalog.index_record(db, record, change["digest"], delta["seq"],
                                                    old=self.fetch(old))
                subjects.add(subject)
                days.add(day)
            elif action in ("share", "revoke"):
                db.execute("UPDATE access SET basis='manual' WHERE id=? AND basis='import'", (uid,))
                db.execute("DELETE FROM access WHERE id=? AND host<>?", (uid, old["owner"]))
                db.executemany("INSERT OR IGNORE INTO access(id,host) VALUES(?,?)",
                               [(uid, h) for h in change["hosts"]])
            elif action == "withdraw":
                db.execute("UPDATE memory SET withdrawn=1 WHERE id=?", (uid,))
            else:
                raise ValueError("unknown action")
            if action in ("correct", "withdraw"):
                # 订正使依赖的版本失效。纯授权变化由读取时交集判断，不删去所有者的依据。
                db.execute("""WITH RECURSIVE children(id) AS (
                    SELECT child FROM related WHERE parent=?
                    UNION SELECT child FROM related JOIN children ON parent=children.id)
                    UPDATE memory SET withdrawn=1 WHERE id IN children""", (uid,))
                db.execute("DELETE FROM access WHERE id IN (SELECT id FROM memory WHERE withdrawn)")
                days.update(r[0] for r in db.execute("SELECT day FROM memory WHERE withdrawn"))
        for uid, (digest, value) in delta.get("curate", {}).items():
            saved = db.execute("UPDATE memory SET curated=? WHERE id=? AND digest=? AND NOT withdrawn",
                               (value, uid, digest))
            if not saved.rowcount:
                raise ValueError("stale source for nightly update")
        catalog.update_subjects(db, subjects)
        return days

    def _seal(self, state):
        data = dict(state, version=1, binding=self._binding(),
                    index=shadow._hash(readgate._regular(self.index)))
        encoded = shadow._json(data)
        atomic(self.gate / "next-state", encoded)
        atomic(self.root / readgate.WITNESS, shadow._hash(encoded).encode())
        atomic(self.state, encoded)
        return data

    def _commit(self, db, state, delta):
        seq = state["seq"] + 1
        event = dict(delta, seq=seq, previous=state["generation"], created=_now())
        data = shadow._json(event)
        path = self._version(seq)
        if os.path.lexists(path):
            raise ValueError("unexpected successor")
        days = self._apply(db, event)
        # 先固化不可变版本，再提交可重建派生物。中断留下未封口的新代，读端先停读。
        atomic(self.gate / "publishing", shadow._json([state["generation"], shadow._hash(data)]))
        atomic(path, data)
        db.commit()
        self._project(db, days)
        return self._seal(dict(seq=seq, generation=shadow._hash(data),
                               hosts=delta.get("hosts", state["hosts"]),
                               profiles=delta.get("profiles", state.get("profiles", {}))))

    def bind(self, hosts):
        """由操作者选择启用的宿主。取消绑定立即对常驻读取者生效。"""
        hosts = _hosts(hosts)
        with self.view(write=True) as (state, db):
            if state["hosts"] != hosts:
                profiles, narrow = {}, {}
                for owner, profile in state.get("profiles", {}).items():
                    allowed = sorted(set(profile["share_to"]) & set(hosts)) if owner in hosts else []
                    narrow[owner] = sorted(set(profile["share_to"]) - set(allowed))
                    if owner in hosts:
                        profiles[owner] = dict(profile, share_to=allowed)
                from . import briefing
                plan = briefing.plan(self)
                if plan["receiver"] and plan["receiver"] not in hosts:
                    atomic(self.gate / "plan.json", shadow._json(dict(plan, brief="", receiver="")))
                self._commit(db, state, dict(hosts=hosts, profiles=profiles, narrow=narrow,
                                             detach=sorted(set(state["hosts"]) - set(hosts))))

    def configure(self, host, *, capture, source=None, share_to=(), history=False, actor=""):
        """选定每端唯一采集器及可选的项目决定接收端。默认无跨端权限。"""
        recipients = _hosts(share_to)
        if actor:
            _hosts([actor])
        if capture not in ("hooks", "mcp", "native", "logs", "manual"):
            raise ValueError("invalid capture method")
        if source and Path(source).is_symlink():
            raise ValueError("linked source")
        root = str(Path(source).expanduser().resolve()) if source else ""
        if capture in ("hooks", "logs") and not root:
            raise ValueError("transcript root required")
        with self.view(write=True) as (state, db):
            if host not in state["hosts"] or not set(recipients) <= set(state["hosts"]) - {host}:
                raise ValueError("unselected host")
            profiles = state.get("profiles", {}).copy()
            previous = profiles.get(host, {})
            same = (capture, root, actor) == tuple(previous.get(k) for k in ("capture", "source", "actor"))
            connection = previous.get("connection") if same else None
            since = previous.get("share_from") if same and recipients == previous.get("share_to") else ""
            profiles[host] = dict(capture=capture, source=root, share_to=recipients,
                                  history=bool(history), actor=actor, connection=connection or new_id(),
                                  share_from=(since or _now()) if recipients else "")
            if profiles[host] != previous:
                active = {row[0] for row in db.execute("""SELECT DISTINCT host FROM access a
                    JOIN memory m ON a.id=m.id WHERE a.basis='channel' AND m.owner=?""", (host,))}
                narrow = {host: sorted(active - set(recipients))}
                self._commit(db, state, dict(profiles=profiles, narrow=narrow))

    def profile(self, host):
        with self.lock():
            state = self._head(controls_only=True)
        if host not in state["hosts"]:
            raise ValueError("unbound host")
        return state.get("profiles", {}).get(host, dict(capture="manual", source="", share_to=[]))

    def ingest(self, owner, messages, *, dry_run=False, channel=None, profile=None):
        """单批原子导入。返回各条的稳定编号和是否首次写入，不输出正文。"""
        if owner:
            _hosts([owner])
        with self.view(write=not dry_run) as (state, db):
            if owner and owner not in state["hosts"]:
                raise ValueError("source not selected")
            config = state.get("profiles", {}).get(owner, dict(capture="manual", source="", share_to=[]))
            if ((profile is not None and config != profile)
                    or channel and (profile is None or channel not in ("note", config["capture"]))):
                raise ValueError("stale or duplicate capture route")
            actor = config.get("actor")
            records = [_record(owner, dict(data, agent=actor, relay=owner) if actor else data)
                       for data in messages]
            return self._ingest(state, db, records, dry_run=dry_run, channel=channel, config=config)

    def _ingest(self, state, db, records, *, dry_run=False, channel=None, config=None, event=None):
        """同代核对、去重、落盘。旧库的失效授权也在这次发布内撤销。"""
        ids, fresh, pending, grants = [], [], {}, {}
        recipients = config["share_to"] if channel in ("note", "hooks", "native") else []
        for record in records:
            key = record["identity"]
            known = pending.get(key) or db.execute(
                "SELECT id,original FROM memory WHERE identity=?", (key,)).fetchone()
            if known and known["original"] != record["original"]:
                raise Conflict("source conflict")
            if not known:
                for parent in record.get("depends", ()):
                    if not catalog.allowed(db, parent, record["owner"], dt.date.today().isoformat(),
                                           fetch=self.fetch):
                        raise ValueError("missing source permission")
                record["id"] = new_id()
                pending[key] = record
            uid = (known or record)["id"]
            if recipients and catalog.shareable(record):
                if channel != "hooks":
                    if not known:
                        grants[uid] = recipients
                elif self._confirm_hook(db, record, known, config["share_from"]):
                    grants[uid] = recipients
            ids.append(uid)
            fresh.append(not known)
        if (pending or event or grants) and not dry_run:
            event = event or {}
            additions = event["added"] = {}
            for record in pending.values():
                blob = shadow._json(record)
                uid = record["id"]
                shadow._write(self._path(uid, 0), blob)
                additions[uid] = shadow._hash(blob)
            if grants:
                event["channel"] = grants
            self._commit(db, state, event)
        return dict(added=len(pending), ids=ids, fresh=fresh)

    def _confirm_hook(self, db, record, known, since):
        """仅确认能证明在授权之后的实时时间。旧转录、时间不明和手动撤权均不追授。"""
        _, moment = catalog.timestamp(record["ts"])
        if not moment.endswith("+00:00") or not catalog.timestamp(since)[1] <= moment <= catalog.timestamp(_now())[1]:
            return False
        if not known:
            return True
        row = db.execute("""SELECT m.* FROM memory m JOIN access a ON m.id=a.id AND a.host=m.owner
            WHERE m.id=? AND a.basis='import' AND NOT m.private AND NOT m.withdrawn AND NOT m.revision""",
                         (known["id"],)).fetchone()
        if not row:
            return False
        original = self.fetch(row)
        return (original.get("source") == record.get("source") and not original.get("depends")
                and not original.get("legacy") and not original.get("title"))

    def change(self, uid, action, *, hosts=(), text=None, expected=None, actor=None, generation=None):
        """本机授权按当前版本生效。纠正后不沿用跨宿主授权，不改原话。"""
        uid, hosts = _check_id(uid), _hosts(hosts)
        with self.view(write=True) as (state, db):
            old = db.execute("SELECT * FROM memory WHERE id=?", (uid,)).fetchone()
            if not old or old["withdrawn"] or expected and old["digest"] != expected:
                raise ValueError("unavailable revision")
            if actor is not None and (generation != state["generation"] or actor != old["owner"] or actor not in state["hosts"]
                                      or action not in ("correct", "withdraw")):
                raise ValueError("only owner corrections allowed")
            record = self.fetch(old)
            change = dict(id=uid, before=old["digest"], action=action)
            if action == "share":
                if (old["private"] or not old["owner"] or not hosts
                        or not set(hosts).issubset(state["hosts"])):
                    raise ValueError("no grant for this source")
                change["hosts"] = hosts
            elif action == "revoke":
                change["hosts"] = []
            elif action == "correct":
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("empty correction")
                # 订正文字是新理解，不再冒充原始引语。
                updated = dict(record, text=text, kind="summary" if old["kind"] == "raw" else old["kind"],
                               speaker="summary", corrected_at=_now(), private=bool(old["private"]))
                data = shadow._json(updated)
                destination = self._path(uid, state["seq"] + 1)
                if os.path.lexists(destination):
                    # _head 已排除后继代，只有未发布的残片能占用这个槽位。
                    readgate._regular(destination)
                    destination.rename(destination.with_suffix(".interrupted-" + new_id()))
                shadow._write(destination, data)
                change["digest"] = shadow._hash(data)
            elif action != "withdraw":
                raise ValueError("unknown action")
            self._commit(db, state, dict(changes=[change]))

    def _replay(self, head):
        previous, hosts, profiles = "", None, {}
        seq = head["seq"] + int(self._version(head["seq"] + 1).exists())
        if seq > head["seq"] and json.loads(readgate._regular(self.gate / "publishing")) != [
                head["generation"], shadow._hash(readgate._regular(self._version(seq)))]:
            raise ValueError("untrusted successor")
        if self._version(seq + 1).exists():
            raise ValueError("unverified successors")
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            index = Path(tmp) / "fresh.sqlite"
            with self._connect(index, fresh=True) as db:
                for i in range(1, seq + 1):
                    data = readgate._regular(self._version(i))
                    delta = json.loads(data)
                    if delta["seq"] != i or delta["previous"] != previous:
                        raise ValueError("broken history")
                    previous = shadow._hash(data)
                    if i == head["seq"] and previous != head["generation"]:
                        raise ValueError("wrong generation")
                    if "hosts" in delta:
                        hosts = _hosts(delta["hosts"])
                    profiles = delta.get("profiles", profiles)
                    self._apply(db, delta)
                db.commit()
                self._project(db)
                total = db.execute("SELECT count(*) FROM memory").fetchone()[0]
            os.replace(index, self.index)
            self._seal(dict(seq=seq, generation=previous, hosts=hosts, profiles=profiles))
        return dict(records=total, versions=seq)

    def rebuild(self):
        """仅从全链校验过的原件、订正与授权增量重建，绝不重新分配 ID。"""
        with self.lock():
            return self._replay(self._head(recovery=True))

    def reader(self, host):
        from .readgate import LibraryReader
        return LibraryReader(self, host)

    def upgrade(self, directory):
        from .history import upgrade
        return upgrade(self, directory)

    def _copy_chain(self, target, head):
        """仅按受校验的清单复制，跳过缓存、会话、宿主配置和中断遗留的孤立文件。"""
        previous = ""
        for i in range(1, head["seq"] + 1):
            raw = readgate._regular(self._version(i))
            doc = json.loads(raw)
            if doc["previous"] != previous or doc["seq"] != i:
                raise ValueError("broken version chain")
            previous = shadow._hash(raw)
            files = [(uid, 0, digest) for uid, digest in doc.get("added", {}).items()]
            files.extend((c["id"], i, c["digest"]) for c in doc.get("changes", [])
                         if c["action"] == "correct")
            for uid, revision, digest in files:
                data = readgate._regular(self._path(uid, revision))
                if shadow._hash(data) != digest:
                    raise ValueError("source mismatch")
                shadow._write(target._path(uid, revision), data)
            shadow._write(target._version(i), raw)
        if not previous or previous != head["generation"]:
            raise ValueError("unverified snapshot")

    def snapshot(self, destination):
        """创建与运行库没有共享可变文件的独立副本。返回供离线保管的校验值。"""
        dest = Path(destination).absolute()
        if dest.resolve() != dest or self.home == dest or self.root in dest.parents:
            raise ValueError("invalid snapshot location")
        from . import inbox
        intake = inbox.drain(self)
        if intake["pending"] or intake["conflicts"]:
            raise ValueError("unresolved intake")
        dest.mkdir(mode=0o700, parents=True, exist_ok=False)
        target = type(self)(dest)
        for sub in ("Raw", "edits", "versions"):
            (target.root / sub).mkdir(mode=0o700, parents=True)
        with self.lock():
            state = self._head()
            head = dict(seq=state["seq"], generation=state["generation"])
            self._copy_chain(target, head)
            shadow._write(dest / "snapshot.json", shadow._json(head))
            return head["generation"]

    @classmethod
    def restore(cls, snapshot, home, proof):
        """仅恢复到新目录，同时重建并核对所有索引。不得覆写现有库。"""
        if Path(snapshot).is_symlink():
            raise ValueError("linked snapshot")
        source = cls(snapshot)
        head = json.loads(readgate._regular(source.home / "snapshot.json"))
        if (not isinstance(proof, str) or not _DIGEST.fullmatch(proof) or proof != head["generation"]
                or type(head["seq"]) is not int or head["seq"] < 1 or source.root.is_symlink()
                or source.versions.is_symlink()):
            raise ValueError("invalid recovery proof")
        lib = cls(home)
        if os.path.lexists(lib.home):
            raise ValueError("restore requires a new home")
        lib.home.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=lib.home.parent) as tmp:
            stage = cls(Path(tmp) / "restore")
            for folder in (stage.root, stage.gate, stage.root / "Raw", stage.root / "edits",
                           stage.versions, stage.root / "Daily", stage.gate / "sessions"):
                folder.mkdir(mode=0o700, parents=True)
            shadow._write(stage.root / ".build.lock", b"")
            source._copy_chain(stage, head)
            stage._replay(head)
            data = stage._head()
            if data.get("profiles"):
                # 保留已有可见范围，不在新位置沿用原日志、后台作业或将来消息的共享授权。
                with stage._connect(stage.index) as db:
                    data = stage._commit(db, data, dict(profiles={}))
            data["binding"][0] = str(lib.root)
            encoded = shadow._json(data)
            atomic(stage.root / readgate.WITNESS, shadow._hash(encoded).encode())
            atomic(stage.state, encoded)
            lib.home.mkdir(mode=0o700)
            stage.root.rename(lib.root)
            stage.gate.rename(lib.gate)
        lib._head()
        return lib
