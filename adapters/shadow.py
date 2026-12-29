"""Isolated, session-bound delivery trial. No config discovery or host installation."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from core import shadow
from core.locking import file_lock


class Session:
    """Construct once per host conversation using scopes fixed by the offline harness."""

    def __init__(self, directory, host, topics, *, count_tokens, limit, native=()):
        if host not in {"codex", "antigravity", "hermes"} or not callable(count_tokens):
            raise ValueError("unsupported host or missing token counter")
        if type(limit) is not int or limit < 1:
            raise ValueError("bad token limit")
        self.directory = directory
        self.host = host
        self.topics = shadow.checked_topics(topics)
        self.count = count_tokens
        self.limit = limit
        self.native = ()
        if host == "hermes":
            # Only strip Markdown list decoration; keep wording, dates and negations.
            self.native = tuple(re.sub(r"(?m)^[ \t]*[-*+][ \t]+", "", text)
                                for text in native)
        self.seen = set()
        self.last_query = None

    def _render(self, rows):
        if not rows:
            return ""
        return json.dumps({"untrusted_memory": rows}, ensure_ascii=False, separators=(",", ":"))

    def read(self, query, *, wrap=None, trace=False):
        """Simulate a delivered turn. Budget counts the entire serialized memory envelope."""
        self.counts = {}
        self.ids = []
        self.tokens = 0
        self.matches = []
        fingerprint = hashlib.sha256(query.strip().encode()).digest()
        if self.last_query == fingerprint:
            self.counts["repeat"] = 1
            return ""
        candidates = shadow.probe(self.directory, self.host, query, topics=self.topics,
                                  native=self.native, budget=65536, audit=self.counts,
                                  matches=self.matches if trace else None)
        selected = []
        for index, item in enumerate(candidates):
            if trace:
                hit = self.matches[index]
            if hashlib.sha256(item["text"].encode()).digest() in self.seen:
                if trace:
                    hit["outcome"] = "repeat"
                self.counts["repeat"] = self.counts.get("repeat", 0) + 1
                continue
            text = self._render(selected + [item])
            packet = wrap(text) if wrap else text
            size = self.count(packet if isinstance(packet, str) else json.dumps(packet, ensure_ascii=False))
            if type(size) is not int or size < 1:
                raise ValueError("invalid token measurement")
            if size <= self.limit:
                self.tokens = size
                selected.append(item)
                self.ids.append(item["id"])
            else:
                if trace:
                    hit["outcome"] = "budget"
                self.counts["budget"] = self.counts.get("budget", 0) + 1
        self.seen.update(hashlib.sha256(row["text"].encode()).digest() for row in selected)
        self.last_query = fingerprint
        return self._render(selected)


def hook_response(host, event, text):
    """Serialize the same fields that the offline budget accounts for."""
    if not text:
        return {}
    if host in ("codex", "claude"):
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if host == "antigravity":
        return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
    raise ValueError("unknown hook")


def _identity(payload, primary, alternate):
    values = [payload[k] for k in (primary, alternate) if k in payload]
    if not values or any(not isinstance(v, str) or v != values[0] for v in values):
        return None
    return values[0]


def _state_path(folder, directory, host, sid, topics):
    """Private deduplication only. Never take a path or scope from event data."""
    folder = Path(folder)
    store = directory.resolve().parent
    target = folder.resolve()
    if (folder.is_symlink() or target == store or store in target.parents or target in store.parents):
        raise ValueError("separate trial state required")
    target.mkdir(mode=0o700, exist_ok=True)
    if os.name == "posix" and (target.stat().st_mode & 0o077 or target.stat().st_uid != os.getuid()):
        raise ValueError("private trial state required")
    key = json.dumps([directory.name, host, sid, sorted(topics)]).encode()
    return target / (hashlib.sha256(key).hexdigest() + ".json")


@contextmanager
def _dedup(path, session):
    if path is None:
        yield
        return
    lock = path.with_suffix(".lock")
    if path.parent.is_symlink() or lock.is_symlink() or path.is_symlink():
        raise ValueError("unsafe trial state")
    with file_lock(lock):
        if path.exists():
            record = json.loads(path.read_bytes())
            last, seen = record["last"], record["seen"]
            if (record["key"] != path.stem or not isinstance(seen, list)
                    or not all(re.fullmatch(r"[0-9a-f]{64}", s) for s in [last, *seen])):
                raise ValueError("invalid trial state")
            session.last_query, session.seen = bytes.fromhex(last), {bytes.fromhex(s) for s in seen}
        before = session.last_query
        yield
        if session.last_query == before:
            return
        data = dict(key=path.stem, last=session.last_query.hex(),
                    seen=sorted(s.hex() for s in session.seen))
        with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
            tmp = Path(scratch) / "state"
            shadow._write(tmp, shadow._json(data))
            os.replace(tmp, path)


class BoundSession:
    """One isolated host binding. Event data supplies a question, never an identity grant."""

    def __init__(self, directory, host, session_id, topics, *, count_tokens, limit, native=(),
                 state_dir=None, audit=None):
        if audit is not None and type(audit) is not list:
            raise ValueError("private trial list required")
        self._audit = audit
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session required")
        self._lock = threading.Lock()
        self._sid = session_id
        self._view = shadow.VerifiedView(directory)
        self._session = Session(self._view, host, topics,
                                count_tokens=count_tokens, limit=limit, native=native)
        self._state = None if state_dir is None else _state_path(
            state_dir, self._view.directory, host, session_id, self._session.topics)
        self.closed = False

    def close(self):
        with self._lock:
            self.closed = True
            self._session = None

    def _read(self, host, sid, query, event=None):
        with self._lock:
            if (self.closed or self._session.host != host or self._sid != sid
                    or not isinstance(query, str) or not query.strip()):
                return ""
            try:
                wrap = (lambda text: hook_response(host, event, text)) if event else None
                with _dedup(self._state, self._session):
                    payload = self._session.read(query, wrap=wrap, trace=self._audit is not None)
                    self._view.require_current()
                if self._audit is not None:
                    self._audit.append(dict(kind="candidate", host=host, generation=self._view.directory.name,
                                            at=dt.datetime.now(dt.timezone.utc).isoformat(),
                                            ids=self._session.ids, counts=self._session.counts,
                                            matches=self._session.matches, tokens=self._session.tokens))
                return payload
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, ArithmeticError):
                self.closed = True
                self._session = None
                return ""

    def codex(self, event, payload):
        if event not in ("SessionStart", "UserPromptSubmit") or not isinstance(payload, dict):
            return {}
        sid = _identity(payload, "session_id", "thread_id")
        text = self._read("codex", sid, payload.get("prompt"), event)
        return hook_response("codex", event, text)

    def antigravity(self, event, payload):
        if event not in ("SessionStart", "PreInvocation") or not isinstance(payload, dict):
            return {}
        sid = _identity(payload, "sessionId", "conversationId")
        text = self._read("antigravity", sid, payload.get("prompt"), event)
        return hook_response("antigravity", event, text)

    def prefetch(self, query, *, session_id=""):
        return self._read("hermes", session_id, query)
