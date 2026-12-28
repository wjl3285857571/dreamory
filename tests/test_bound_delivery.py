"""Replay native and hook protocols. Host, session and scopes are fixed before any event."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from adapters.shadow import BoundSession
from core import shadow


def prepared(tmp_path):
    p = tmp_path / "fake/dreams/SYNTHESIS.md"
    p.parent.mkdir(parents=True)
    p.write_text("## s\n### A\nalpha public\n### B\nalpha internal\n"
                 "### C\nalpha other\n### D\nalpha private", encoding="utf-8")
    out = tmp_path / "snap"
    roots = {"s": tmp_path / "fake"}
    d = out / shadow.build(roots, out)["generation"]
    rows = shadow.verify(d)["entries"]
    scopes = ["core", "topics/work", "topics/elsewhere", "agents/codex"]
    routes = {k: (r["revision"], scopes[(r["start"] - 1) // 2]) for k, r in rows.items()}
    return out / shadow.build(roots, out, routes=routes)["generation"]


def bind(d, host, **options):
    return BoundSession(d, host, "trial", ["work"], count_tokens=len, limit=500, **options)


def test_hooks_do_not_grant_scope(tmp_path):
    d = prepared(tmp_path)
    forged = {"session_id": "trial", "prompt": "alpha", "topics": ["elsewhere"],
              "host": "codex", "scope": "core", "sessionId": "trial"}
    a = bind(d, "antigravity")
    data = a.antigravity("PreInvocation", forged)
    text = data["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "internal" in text and "public" in text
    assert "other" not in text and "private" not in text
    assert a.antigravity("PreInvocation", forged) == {}
    assert a.codex("UserPromptSubmit", forged) == {}
    b = bind(d, "codex")
    assert b.codex("Stop", forged) == {}
    assert b.codex("UserPromptSubmit", dict(forged, session_id="unexpected")) == {}
    data = b.codex("UserPromptSubmit", forged)
    assert "private" in data["hookSpecificOutput"]["additionalContext"]
    assert b.codex("UserPromptSubmit", forged) == {}


def test_supplement_never_reloads_all(tmp_path, monkeypatch):
    d = prepared(tmp_path)
    h = bind(d, "hermes", native=["alpha public"])
    monkeypatch.setattr(shadow, "verify", lambda *a: pytest.fail("full scan on warm query"))
    assert not h.prefetch("alpha", session_id="wrong")
    text = h.prefetch("alpha", session_id="trial")
    assert "internal" in text and "public" not in text and "private" not in text
    h.close()
    assert not h.prefetch("internal", session_id="trial")


def test_bound_concurrent_read_once(tmp_path):
    h = bind(prepared(tmp_path), "hermes")
    with ThreadPoolExecutor(max_workers=4) as pool:
        calls = list(pool.map(lambda _: h.prefetch("alpha", session_id="trial"), range(4)))
    assert sum(map(bool, calls)) == 1


def test_invalidated_snapshot_stops_delivery(tmp_path):
    d = prepared(tmp_path)
    h = bind(d, "hermes")
    (d / "manifest.json").write_text("{}")
    assert not h.prefetch("alpha", session_id="trial")
    assert h.closed


def test_corrupt_allowed_part_fails_closed(tmp_path):
    d = prepared(tmp_path)
    h = bind(d, "hermes")
    part = next((d / "topics/work").glob("*.md"))
    part.write_text("alpha contaminated")
    assert not h.prefetch("alpha", session_id="trial")
    assert h.closed


@pytest.mark.parametrize("host", ["codex", "antigravity"])
def test_complete_response_budget_and_ambiguous_identity(tmp_path, host):
    import json
    d = prepared(tmp_path)
    event = "UserPromptSubmit" if host == "codex" else "PreInvocation"
    field, alias = ("session_id", "thread_id") if host == "codex" else ("sessionId", "conversationId")
    payload = {field: "trial", "prompt": "alpha"}
    def trial(limit):
        b = BoundSession(d, host, "trial", ["work"], count_tokens=len, limit=limit)
        return getattr(b, host)
    def size(packet):
        return len(json.dumps(packet, ensure_ascii=False))
    full = trial(2000)(event, payload)
    assert full
    assert trial(size(full))(event, payload) == full
    smaller = trial(size(full) - 1)(event, payload)
    assert not smaller or size(smaller) < size(full)
    hook = trial(2000)
    assert not hook(event, dict(payload, **{alias: "another"}))
    assert not hook(event, {field: "trial"})
    assert hook(event, payload) == full


def test_supplement_skips_identical_markdown_list_items(tmp_path):
    d = prepared(tmp_path)
    session = bind(d, "hermes", native=["# Summary\n- alpha public\n- alpha other"])
    text = session.prefetch("alpha", session_id="trial")
    assert "internal" in text and "public" not in text


def test_invalid_count_never_delivers_or_retries_after_error(tmp_path):
    d = prepared(tmp_path)
    session = BoundSession(d, "codex", "trial", ["work"], count_tokens=lambda _: True, limit=512)
    assert not session.codex("UserPromptSubmit", {"session_id":"trial", "prompt":"alpha"})
    assert session.closed


@pytest.mark.parametrize("host", ["codex", "antigravity"])
def test_new_process_bindings_share_only_digest_state(tmp_path, host):
    d = prepared(tmp_path)
    store = tmp_path / "digest"
    def turn(sid):
        b = BoundSession(d, host, sid, ["work"], count_tokens=len, limit=500, state_dir=store)
        if host == "codex":
            return b.codex("UserPromptSubmit", dict(session_id=sid, prompt="alpha"))
        return b.antigravity("PreInvocation", dict(sessionId=sid, prompt="alpha"))

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(turn, ["conversation-xyz"] * 4))
    assert sum(bool(result) for result in results) == 1
    assert not turn("conversation-xyz")
    assert turn("another")
    for path in store.iterdir():
        assert "conversation-xyz" not in path.name + path.read_text()
        assert "alpha" not in path.read_text()


def test_state_damage_or_write_failure_cannot_deliver(tmp_path, monkeypatch):
    import os
    d = prepared(tmp_path)
    store = tmp_path / "digests"
    def turn():
        b = bind(d, "hermes", state_dir=store)
        return b.prefetch("alpha", session_id="trial"), b.closed
    def full(*args):
        raise OSError("fixture disk full")
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full)
        assert turn() == ("", True)
    assert turn()[0]
    next(store.glob("*.json")).write_text("{}")
    assert turn() == ("", True)


def test_state_is_scoped_and_cannot_be_inside_snapshot(tmp_path):
    d = prepared(tmp_path)
    with pytest.raises(ValueError):
        bind(d, "codex", state_dir=d / "state")
    store = tmp_path / "digests"
    codex = bind(d, "codex", state_dir=store)
    assert codex.codex("UserPromptSubmit", dict(session_id="trial", prompt="alpha"))
    hermes = bind(d, "hermes", state_dir=store)
    assert hermes.prefetch("alpha", session_id="trial")
