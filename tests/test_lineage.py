"""Only synthetic sources. No live settings or providers."""
import datetime as dt
import json
import shutil

import pytest

from adapters import nightly, shadow_review
from core import dream, lineage, review, shadow
from test_shadow import source
from test_shadow_batch import seed, DAY


def sample(root):
    h = source(root / "input", "alpha budget 48\n### second\nbeta draft\n### third\ngamma private_x7b2")
    store = root / "store"
    d = store / shadow.build({"main": h}, store)["generation"]
    rows = shadow.verify(d)["entries"]
    ids = sorted(rows, key=lambda k: rows[k]["start"])
    routes = {k: (rows[k]["revision"], "topics/demo") for k in ids}
    return h, store, d, ids, routes


def series(root):
    h, store, d, keys, routes = sample(root)
    a, b, c = keys
    links = {k: (routes[k][0], {p: routes[p][0]}) for k, p in [(b, a), (c, b)]}
    latest = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                                  dependencies=links)["generation"]
    return h, store, latest, keys, routes


def test_explicit_rename_and_ambiguous_evidence(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    new = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                               supersede={a: (routes[a][0], b, routes[b][0])})["generation"]
    for key in (a, b):
        t = lineage.timeline(new, key)
        assert set(t["family"]) == {a, b} and t["complete"]
        assert t["events"][0]["generation"] == d.name
        assert "alpha" not in json.dumps(t)
        assert not t["evidence"]
    assert lineage.timeline(new, c)["family"] == [c]
    with pytest.raises(ValueError):
        lineage.timeline(new, "not-present")


@pytest.mark.parametrize("action", ["withdraw", "correct", "expire", "remove", "narrow"])
def test_inherited_limits_and_no_stale_copies(tmp_path, action):
    h, store, d, (a, b, c), routes = series(tmp_path)
    assert shadow.probe(d, "codex", "gamma", topics=["demo"])
    if action == "remove":
        (h / "dreams/SYNTHESIS.md").write_text("## notes\n### second\nbeta draft\n### third\ngamma private_x7b2")
    elif action == "narrow":
        routes[a] = (routes[a][0], "agents/codex")
    else:
        assert review.decide(h, "test", action, routes[a][0], text="new budget", until="2000-01-01")["ok"]
    new = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    for key in (b, c):
        row = shadow.verify(new)["entries"][key]
        assert row["scope"] == "blocked" and not row["parts"]
    assert not shadow.probe(new, "codex", "gamma", topics=["demo"])
    assert not (new / "CORE.md").read_bytes()
    assert not shadow.probe(new, "codex", "beta", topics=["demo"])


def test_cycle_and_stale_parent_refused(tmp_path):
    h, store, d, (a, b, c), routes = series(tmp_path)
    for rev in (routes[c][0], "bad"):
        with pytest.raises(ValueError):
            shadow.build({"main": h}, store, previous=d, routes=routes,
                         dependencies={a: (routes[a][0], {c: rev})})


def test_three_weeks(tmp_path):
    d, products = seed(tmp_path)
    for offset in range(22):
        date = (dt.date.fromisoformat(DAY) + dt.timedelta(days=offset)).isoformat()
        if offset:
            roots = {}
            for origin, path in products.items():
                home = tmp_path / date / origin
                shutil.copytree(d / "archive" / origin, home)
                roots[origin] = home
                syn = (home / "dreams/SYNTHESIS.md").read_bytes()
                base = home / "dreaming/dream_input" / (date + ".synthesis.sha256")
                base.parent.mkdir(parents=True, exist_ok=True)
                base.write_text(shadow._hash(syn))
                (path / "diary.md").write_text("# " + date)
                (path / "changes.json").write_text(json.dumps(dict(date=date, ops=[], no_change=True)))
                if dream.dream_mode(home, date)["mode"] == "full":
                    (path / "changes.json").unlink()
                    (path / "SYNTHESIS.md").write_bytes(syn)
                elif (path / "SYNTHESIS.md").exists():
                    (path / "SYNTHESIS.md").unlink()
            d = d.parent / shadow.build(roots, d.parent, previous=d)["generation"]
        params = (d, date, products)
        result = nightly.replay_batch(*params)
        assert result["ok"], (date, result)
        assert result == nightly.replay_batch(*params)
        d = d.parent / result["generation"]
        assert len(result["review"]["changes"]) == (2 if offset == 0 else 0)
        assert result["review"]["unchanged"] == bool(offset)
        assert result["review"]["rollback"] == result["parent"]
    assert len(list(d.parent.glob("*/manifest.json"))) == 44


def test_recalled_through_direct_and_warm_read(tmp_path):
    from adapters.shadow import Session
    h, store, d, (a, b, c), routes = series(tmp_path)
    reader = Session(shadow.VerifiedView(d), "codex", ["demo"], count_tokens=len, limit=400)
    assert reader.read("alpha")
    assert review.decide(h, "test", "withdraw", routes[a][0])["ok"]
    fresh = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    assert not shadow.probe(fresh, "codex", "beta", topics=["demo"])
    assert not shadow.probe(d, "codex", "beta", topics=["demo"])
    assert not reader.read("gamma")
    with pytest.raises(ValueError):
        shadow.build({"main": d / "archive" / "main"}, tmp_path / "copy",
                     previous=d, routes=routes)


@pytest.mark.parametrize("action", ["correct", "withdraw", "expire"])
def test_copies_cannot_reappear_under_different_titles(tmp_path, action):
    h, store, base, (a, b, c), routes = sample(tmp_path)
    source(h, "alpha budget 48\n### renamed\nalpha budget 48\n### another\nother filler")
    roots = {"main": h}
    current = store / shadow.build(roots, store, previous=base)["generation"]
    entries = shadow.verify(current)["entries"]
    routes = {k: (r["revision"], "core") for k, r in entries.items()}
    d = store / shadow.build(roots, store, previous=current, routes=routes)["generation"]
    assert review.decide(h, "test", action, routes[a][0], text="revised", until="2000-01-01")["ok"]
    updated = store / shadow.build(roots, store, previous=d, routes=routes)["generation"]
    assert not shadow.probe(updated, "codex", "alpha")
    assert b"alpha" not in (updated / "CORE.md").read_bytes()
    assert shadow.probe(updated, "codex", "filler")
    # A later nightly rewrite drops the original title. Its previously refused copy stays hidden.
    (h / "dreams/SYNTHESIS.md").write_text("## notes\n### renamed\nalpha budget 48\n")
    again = store / shadow.build(roots, store, previous=updated, routes=routes)["generation"]
    assert not shadow.probe(again, "codex", "alpha")


def test_narrow_core_after_overflow(tmp_path, monkeypatch):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    monkeypatch.setattr(shadow, "CORE_LIMIT", 10)
    routes[a] = (routes[a][0], "core")
    new = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                               dependencies={b: (routes[b][0], {a: routes[a][0]})})["generation"]
    rows = shadow.verify(new)["entries"]
    assert rows[a]["scope"] == "topics/overflow"
    assert not shadow.probe(new, "codex", "beta", topics=["demo"])


def test_scoped_reviewed_aliases_and_time(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    meta = dict(aliases=["预算上限", "限额"], proposed_at="2026-01-01T10:00:00+08:00",
                effective_at="2026-01-03T12:00:00+08:00")
    new = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                               annotations={a: (routes[a][0], meta)})["generation"]
    assert not shadow.probe(new, "codex", "预算上限")
    assert shadow.probe(new, "codex", "预算上限", topics=["demo"])[0]["id"] == a
    state = lineage.timeline(new, a)["events"][-1]["state"]
    assert state["effective_at"] == meta["effective_at"]
    assert state["proposed_at"] == meta["proposed_at"]
    assert "预算上限" not in json.dumps(state, ensure_ascii=False)
    source(h, "new price\n### second\nbeta draft\n### third\ngamma private_x7b2")
    latest = store / shadow.build({"main": h}, store, previous=new, routes=routes)["generation"]
    assert not shadow.probe(latest, "codex", "限额", topics=["demo"])


@pytest.mark.parametrize("meta", [
    {"proposed_at": "someday"}, {"effective_at": "2020-01-01T00:00:00"},
    {"aliases": "bad"}, {"aliases": [""]}, {"scope": "core"},
    {"effective_at": "2026-01-01T00:00:00Z", "proposed_at": "2026-01-02T00:00:00Z"},
])
def test_annotations_fail_closed(tmp_path, meta):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    with pytest.raises(ValueError):
        shadow.build({"main": h}, store, previous=d, routes=routes, annotations={a: (routes[a][0], meta)})


def test_when_is_distinct_from_today_and_from_correction(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    roots = {"main": h}
    annotations = {k: (routes[k][0], {"effective_at": "2026-01-0"+str(i)+"T00:00:00Z"})
                   for i, k in enumerate((a, b), 1)}
    first = store / shadow.build(roots, store, previous=d, routes=routes,
                                 annotations=annotations)["generation"]
    now = store / shadow.build(roots, store, previous=first, routes=routes,
                               supersede={a: (routes[a][0], b, routes[b][0])})["generation"]
    view = dict(agent="codex", topics=["demo"])
    then = "2026-01-01T20:00:00Z"
    assert lineage.lookup(now, a, **view)["id"] == b
    assert lineage.lookup(now, a, when=then, **view)["id"] == a
    assert lineage.lookup(now, b, when=then, **view)["context_only"] == "history"
    assert lineage.lookup(now, c, when=then, **view) is None
    assert lineage.lookup(now, b, when=then, agent="codex") is None
    assert lineage.lookup(now, b, when=then, **view)["text"] == "alpha budget 48"
    assert review.decide(h, "test", "correct", routes[a][0], text="retracted")["ok"]
    latest = store / shadow.build(roots, store, previous=now, routes=routes)["generation"]
    assert lineage.lookup(latest, a, when=then, **view) is None
    assert not shadow.probe(latest, "codex", "alpha", topics=["demo"])


def evidence_seed(tmp_path, name="test", user="用户明确同意采用蓝色"):
    from core import search
    h = source(tmp_path, user)
    raw = h / "dreaming/raw" / (name + ".jsonl")
    raw.parent.mkdir(parents=True)
    line = json.dumps(dict(type="turn", user=user, assistant="ok", turn=1,
                           session_id=name, ts="2026-06-05T11:00:00+08:00"))
    raw.write_text(line + "\n")
    ref = search.RawSearch(h)._source_ref(raw, line, "user")
    path = h / "dreams/changes/2026-06-06.json"
    path.parent.mkdir()
    path.write_text(json.dumps(dict(date=path.stem, ops=[dict(op="add", section="notes", name="test",
                    body=user, source_ref=ref, source_kind="statement")])))
    return h, raw


def test_exact_evidence_and_missing_source(tmp_path):
    h, raw = evidence_seed(tmp_path / "h")
    store = tmp_path / "store"
    roots = {"main": h}
    d = store / shadow.build(roots, store)["generation"]
    a, = shadow.verify(d)["entries"]
    revision = shadow.verify(d)["entries"][a]["revision"]
    routes = {a: (revision, "core")}
    new = store / shadow.build(roots, store, previous=d, routes=routes)["generation"]
    proof = lineage.evidence(new, shadow.verify(new)["entries"][a])
    assert proof["status"] == "linked" and proof["field"] == "user"
    assert proof["assertion"] == "direct_statement"
    assert proof["recorded_at"] == "2026-06-05T11:00:00+08:00"
    assert "蓝色" not in str(proof)
    raw.unlink()
    held = store / shadow.build(roots, store, previous=new, routes=routes)["generation"]
    assert not shadow.probe(held, "codex", "蓝色")
    assert shadow.verify(held)["entries"][a]["reason"] == "source_unavailable"


def test_manual_audit_references_are_not_independent_votes(tmp_path):
    left, _ = evidence_seed(tmp_path / "one", "file-one")
    right, _ = evidence_seed(tmp_path / "two", "file-two")
    roots = {"left": left, "right": right}
    store = tmp_path / "store"
    d = store / shadow.build(roots, store)["generation"]
    rows = shadow.verify(d)["entries"]
    routes = {k: (v["revision"], "core") for k, v in rows.items()}
    new = store / shadow.build(roots, store, previous=d, routes=routes)["generation"]
    assert len(lineage.distinct_sources(new, rows)) == 1
    assert all(len(lineage.timeline(new, k)["family"]) == 1 for k in rows)


def test_ambiguous_and_future_aliases_do_not_leak(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    annotations = {k: (routes[k][0], {"aliases": ["测试别名"]}) for k in (a, b)}
    annotations[c] = (routes[c][0], dict(effective_at="2099-01-01T00:00:00Z"))
    now = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                               annotations=annotations)["generation"]
    assert not shadow.probe(now, "codex", "测试别名", topics=["demo"])
    assert not shadow.probe(now, "codex", "gamma", topics=["demo"])


def test_chain_three_changes_and_parent_scope(tmp_path):
    h, store, d, ids, routes = sample(tmp_path)
    roots = {"main": h}
    a, b, c = ids
    annotations = {k: (routes[k][0], {"effective_at": f"2025-01-0{i}T00:00:00Z"})
                   for i, k in enumerate(ids, 1)}
    d = store / shadow.build(roots, store, previous=d, routes=routes, annotations=annotations)["generation"]
    for old, new in [(a, b), (b, c)]:
        d = store / shadow.build(roots, store, previous=d, routes=routes,
                                 supersede={old: (routes[old][0], new, routes[new][0])})["generation"]
    for i, k in enumerate(ids, 1):
        assert lineage.lookup(d, c, agent="codex", topics=["demo"],
                              when=f"2025-01-0{i}T10:00:00Z")["id"] == k
    assert lineage.lookup(d, a, agent="codex", topics=["demo"])["id"] == c
    assert lineage.lookup(d, c, agent="codex", topics=["demo"], when="2024-01-01T00:00:00Z") is None
    changed = shadow_review.revise(d, {c: (routes[c][0], "agents/other")})
    assert lineage.lookup(changed, c, agent="other", when="2025-01-01T05:00:00Z") is None


def test_replacement_after_title_disappears(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    d = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    (h / "dreams/SYNTHESIS.md").write_text("## notes\n### second\nbeta draft\n### third\ngamma private_x7b2")
    new = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                               supersede={a: (routes[a][0], b, routes[b][0])})["generation"]
    assert lineage.timeline(new, a)["family"] == sorted([a, b])
    assert lineage.lookup(new, a, agent="one", topics=["demo"])["id"] == b
    assert lineage.lookup(new, a, agent="one") is None


def test_no_implicit_fact_from_proposal(tmp_path):
    h, raw = evidence_seed(tmp_path / "s", user="建议把额度提高到64 KB？")
    roots = {"s": h}
    store = tmp_path / "store"
    d = store / shadow.build(roots, store)["generation"]
    k, = shadow.verify(d)["entries"]
    new = shadow_review.revise(d, {k: (shadow.verify(d)["entries"][k]["revision"], "core")})
    assert lineage.lookup(new, k, agent="codex") is None
    evidence = lineage.evidence(new, shadow.verify(new)["entries"][k])
    assert evidence["status"] == "linked" and evidence["assertion"] == "unconfirmed"


def test_expiration_window_keeps_content_until_cutoff(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    end = (dt.date.today() + dt.timedelta(days=40)).isoformat()
    assert review.decide(h, "test", "expire", routes[a][0], until=end)["ok"]
    d = store / shadow.build({"main": h}, store, previous=d)["generation"]
    rows = shadow.verify(d)["entries"]
    routes[a] = (rows[a]["revision"], "topics/demo")
    live = store / shadow.build({"main": h}, store, previous=d, routes=routes,
                                dependencies={b: (routes[b][0], {a: routes[a][0]})})["generation"]
    assert shadow.verify(live)["entries"][b]["until"] == end
    assert shadow.probe(live, "codex", "alpha", topics=["demo"])


def test_missing_prior_ledger_prohibits_rebuild(tmp_path):
    h, store, d, (a, b, c), routes = series(tmp_path)
    assert review.decide(h, "test", "withdraw", routes[a][0])["ok"]
    new = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    (h / "dreams/reviews.jsonl").unlink()
    with pytest.raises(ValueError, match="rollback"):
        shadow.build({"main": h}, tmp_path / "rebuild", previous=new, routes=routes)


def test_night_deadline_no_half_result_and_status(tmp_path, monkeypatch):
    d, products = seed(tmp_path)
    current = [1.0]
    monkeypatch.setattr(nightly, "_clock", lambda: current[0])
    original = nightly.commit
    def slow(*args):
        current[0] += 4
        return original(*args)
    log = []
    before = shadow.verify(d)
    with monkeypatch.context() as patch:
        patch.setattr(nightly, "commit", slow)
        with pytest.raises(TimeoutError):
            nightly.replay_batch(d, DAY, products, timeout=5, audit=log)
    assert log[0]["status"] == "failed" and log[0]["reason"] == "timeout"
    assert shadow.verify(d) == before and list(d.parent.glob("*/manifest.json")) == [d / "manifest.json"]
    assert all((path / "changes.json").is_file() for path in products.values())
    with pytest.raises(ValueError):
        nightly.replay_batch(d, DAY, {}, audit=log)
    assert log[-1]["status"] == "not_started"
    result = nightly.replay_batch(d, DAY, products, timeout=10, audit=log)
    assert log[-1]["status"] == "changed"
    assert result["ok"] and len(log) == 3
    assert str(tmp_path) not in str(log) and "正文" not in str(log)
    assert all("duplicate" in r["reasons"] for r in result["review"]["queue"])
    assert all(r["reason"] == "revised" for r in result["review"]["changes"])


def test_usage_hints_do_not_invent_unobserved_entries(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    active = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    doc = shadow.verify(active)
    assert not lineage.plan(doc, doc, active.name)["queue"]
    plan = lineage.plan(doc, doc, active.name, usage={a: 0, b: 1})
    queue = {r["id"]: r for r in plan["queue"]}
    assert set(queue) == {a, b}
    assert queue[a]["reasons"] == ["unused"] and queue[a]["suggestions"] == ["consider_archive"]
    assert queue[b]["suggestions"] == ["check_frequency"]
    with pytest.raises(ValueError):
        lineage.plan(doc, doc, active.name, usage={c: -1})
    assert shadow.probe(active, "codex", "alpha", topics=["demo"])


def test_fresh_topic_hint_does_not_share(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    active = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    syn = h / "dreams/SYNTHESIS.md"
    syn.write_text(syn.read_text() + "### extra\nnewly proposed work\n")
    new = store / shadow.build({"main": h}, store, previous=active, routes=routes)["generation"]
    plan = lineage.plan(shadow.verify(active), shadow.verify(new), active.name)
    item, = plan["queue"]
    assert item["suggested_scope"] == "topics/demo"
    assert plan["changes"][0]["scope"] == "pending"
    assert not shadow.probe(new, "codex", "newly", topics=["demo"])


@pytest.mark.parametrize("field", ["parent", "dependency", "index", "effective_at", "aliases"])
def test_resealed_out_of_sync_metadata_is_rejected(tmp_path, field):
    _, store, d, (a, b, c), _ = series(tmp_path)
    doc = shadow.verify(d)
    if field == "parent":
        doc["parent"] = "../../" + doc["parent"]
    elif field == "dependency":
        doc["entries"][b]["depends"][a] = "0" * 64
    elif field == "index":
        doc["dependencies"].clear()
    elif field == "effective_at":
        doc["entries"][a][field] = "unknown"
    else:
        doc["entries"][a][field] = ["alias"]
    (d / "manifest.json").write_bytes(shadow._json(doc))
    forged = d.rename(store / shadow._hash(shadow._json(shadow._tree(d))))
    with pytest.raises(ValueError):
        shadow.verify(forged)


def test_no_branch_from_older_snapshot_or_fresh_stale_grants(tmp_path):
    h, store, d, (a, b, c), routes = series(tmp_path)
    backup = tmp_path / "backup"
    shutil.copytree(h, backup)
    assert review.decide(h, "test", "withdraw", routes[a][0])["ok"]
    tip = store / shadow.build({"main": h}, store, previous=d, routes=routes)["generation"]
    (backup / "dreams/late.md").write_text("later")
    # A new root must not bypass the existing review ledger in the same dedicated store.
    with pytest.raises(ValueError):
        shadow.build({"main": backup}, store, routes=routes)
    with pytest.raises(ValueError):
        shadow.build({"main": backup}, store, routes=routes, previous=d)
    with pytest.raises(ValueError):
        shadow.build({"main": backup}, store, routes=routes, previous=tip)
    assert not shadow.probe(tip, "codex", "gamma", topics=["demo"])


def test_withdrawal_propagates_to_distinct_summary_using_same_ref(tmp_path):
    from core import search
    h, raw = evidence_seed(tmp_path / "one")
    syn = h / "dreams/SYNTHESIS.md"
    syn.write_text(syn.read_text() + "### mirror\nsapphire alternative\n")
    ref = search.RawSearch(h)._source_ref(raw, raw.read_text().strip(), "user")
    rows = review.scan(h)
    assert review.decide(h, "mirror", "link", rows[1]["revision"], ref=ref)["ok"]
    store = tmp_path / "store"
    roots = {"main": h}
    d = store / shadow.build(roots, store)["generation"]
    old = shadow.verify(d)["entries"]
    routes = {k: (r["revision"], "core") for k, r in old.items()}
    approved = store / shadow.build(roots, store, previous=d, routes=routes)["generation"]
    assert shadow.probe(approved, "one", "sapphire")
    key = min(old, key=lambda k: old[k]["start"])
    assert len(lineage.impact(shadow.verify(approved), key)) == 2
    assert review.decide(h, "test", "withdraw", routes[key][0])["ok"]
    tip = store / shadow.build(roots, store, previous=approved, routes=routes)["generation"]
    assert not shadow.probe(tip, "one", "sapphire")
    assert b"sapphire" not in (tip / "CORE.md").read_bytes()


def test_dependency_with_early_deadline_and_proposal(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    source(h, "建议额度改到 64 KB\n### second\nbeta draft\n### third\ngamma private_x7b2")
    d = store / shadow.build({"main": h}, store, previous=d)["generation"]
    routes[a] = (shadow.verify(d)["entries"][a]["revision"], "core")
    now = store / shadow.build({"main": h}, store, previous=d, routes=routes, dependencies={
        b: (routes[b][0], {a: routes[a][0]}),
        c: (routes[c][0], {a: routes[a][0], b: routes[b][0]})})["generation"]
    assert not shadow.probe(now, "codex", "beta", topics=["demo"])
    assert not shadow.probe(now, "codex", "gamma", topics=["demo"])


def test_same_heading_needs_an_explicit_version_link(tmp_path):
    h, store, d, (a, b, c), routes = sample(tmp_path)
    roots = {"main": h}
    def annotated(day):
        return {a: (routes[a][0], dict(effective_at=f"2025-01-{day:02d}T00:00:00Z"))}
    old = store / shadow.build(roots, store, previous=d, routes=routes, annotations=annotated(1))["generation"]
    prior = routes[a][0]
    source(h, "new figure 54")
    rev = review.scan(h)[0]["revision"]
    routes = {a: (rev, "topics/demo")}
    date = "2025-01-03T12:00:00Z"
    isolated = tmp_path / "separate"
    unlinked = isolated / shadow.build(roots, isolated, routes=routes, annotations=annotated(4))["generation"]
    assert not lineage.lookup(unlinked, a, agent="codex", topics=["demo"], when=date)
    now = store / shadow.build(roots, store, previous=old, routes=routes, annotations=annotated(4),
                               supersede={a: (prior, a, rev)})["generation"]
    assert lineage.lookup(now, a, agent="codex", topics=["demo"], when=date)["text"] == "alpha budget 48"
    assert lineage.lookup(now, a, agent="codex", topics=["demo"])["text"] == "new figure 54"
    assert review.decide(h, "test", "withdraw", rev)["ok"]
    hidden = store / shadow.build(roots, store, previous=now, routes=routes)["generation"]
    assert lineage.lookup(hidden, a, agent="codex", topics=["demo"], when=date) is None


def test_withdrawal_crosses_alternating_copy_and_dependency_edges(tmp_path):
    h = source(tmp_path / "h", "alpha record\n### one\nbeta note\n### mirror\nbeta note"
               "\n### two\ngamma derivative\n### last\ngamma derivative\n### keep\ndelta unrelated")
    store = tmp_path / "store"
    d = store / shadow.build({"main": h}, store)["generation"]
    rows = shadow.verify(d)["entries"]
    a, b, c, e, f, keep = sorted(rows, key=lambda k: rows[k]["start"])
    routes = {k: (r["revision"], "core") for k, r in rows.items()}
    links = {k: (routes[k][0], {p: routes[p][0]}) for k, p in [(b, a), (e, c)]}
    current = shadow_review.revise(d, routes, dependencies=links)
    assert shadow.probe(current, "codex", "gamma")
    assert len(lineage.impact(shadow.verify(current), a)) == 5
    assert review.decide(h, "test", "withdraw", routes[a][0])["ok"]
    child = store / shadow.build({"main": h}, store, previous=current, routes=routes)["generation"]
    assert not shadow.probe(child, "codex", "beta")
    assert not shadow.probe(child, "codex", "gamma")
    assert shadow.verify(child)["summary"]["blocked"] == 5
    assert shadow.probe(child, "codex", "delta")[0]["id"] == keep
    assert (child / "CORE.md").read_bytes().strip() == b"### keep\ndelta unrelated"
