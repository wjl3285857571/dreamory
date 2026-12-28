"""Operator-only reporting. Synthetic data cannot grant scopes or authorize writes."""
import json

import pytest

from adapters import audit
from adapters.cli import main
from adapters.shadow import BoundSession
from core import lineage, shadow
from test_lineage import series


def approved(d, plan, **params):
    digest = shadow._hash(shadow._json([plan, params.get("text", ""), params.get("until")]))
    return audit.apply_preview(d, plan, confirm=digest, **params)


@pytest.mark.parametrize("action,params", [
    ("correct", {"text": "revised limit"}), ("expire", {"until": "2000-01-01"}),
    ("withdraw", {}), ("route", {"target": "pending"}),
])
def test_preview_apply_and_recovery(tmp_path, action, params):
    home, store, d, (a, b, c), routes = series(tmp_path)
    initial = shadow._inventory(home)
    plan = audit.preview(d, a, action, params.pop("target", None))
    assert {r["id"] for r in plan["affected"]} == {a, b, c}
    with pytest.raises(ValueError):
        audit.apply_preview(d, plan, confirm="", **params)
    with pytest.raises(shadow.SnapshotLimit):
        approved(d, plan, max_bytes=1, **params)
    assert len(list(store.glob("*/manifest.json"))) == 2
    new = approved(d, plan, **params)
    assert not shadow.probe(new, "codex", "gamma", topics=["demo"])
    assert shadow._inventory(home) == initial
    with pytest.raises(ValueError):
        approved(d, plan, **params)
    if action != "route":
        with pytest.raises(ValueError, match="rollback"):
            shadow.build({"main": home}, store, previous=new, routes=routes)
        restored = approved(new, audit.preview(new, a, "restore"))
        assert shadow.verify(restored)["entries"][a]["scope"] == "pending"
        assert not shadow.probe(restored, "codex", "gamma", topics=["demo"])


def test_audit_is_private_and_counts_emitted_results(tmp_path, capsys):
    home, store, d, (a, b, c), routes = series(tmp_path)
    records = []
    for host in audit.HOSTS:
        s = BoundSession(d, host, "fake-session", ["demo"], count_tokens=len, limit=999,
                         audit=records)
        for _ in range(2):
            if host == "codex":
                s.codex("UserPromptSubmit", {"thread_id": "fake-session", "prompt": "gamma"})
            elif host == "antigravity":
                s.antigravity("PreInvocation", {"sessionId": "fake-session", "prompt": "gamma"})
            else:
                s.prefetch("gamma", session_id="fake-session")
        assert records[-2]["ids"] == [c] and records[-2]["tokens"] > 0
        assert records[-1]["tokens"] == 0
    report = audit.overview(d, records)
    assert all(r["duplicates"] == 1 and r["attempts"] == 2 for r in report["hosts"].values())
    assert not any(w in json.dumps(records) for w in ("gamma", "fake-session", "alpha", "demo"))
    assert main(["shadow-audit", str(d), "--html"]) == 0
    page = capsys.readouterr().out
    assert "Dreamory" in page and "<script" not in page
    assert not any(x in page for x in [a, b, c, "private_x7b2", "gamma", "alpha", str(home)])
    assert main(["shadow-audit", str(d), "--entry", a]) == 0
    assert json.loads(capsys.readouterr().out)["source"]["status"] == "unverified"
    assert main(["shadow-audit", str(d), "--entry", a, "--action", "withdraw"]) == 0
    assert len(json.loads(capsys.readouterr().out)["affected"]) == 3


def test_limited_and_hidden(tmp_path):
    _, _, d, keys, _ = series(tmp_path)
    for topics, reason in (([], "scope"), (["demo"], "budget")):
        records = []
        s = BoundSession(d, "hermes", "s", topics, count_tokens=len, limit=1, audit=records)
        assert not s.prefetch("gamma", session_id="other") and not records
        assert not s.prefetch("gamma", session_id="s")
        assert records[0]["counts"][reason] > 0 and not records[0]["ids"]


def test_candidate_receipt_round_trip_and_explanation(tmp_path, capsys):
    from test_bound_delivery import prepared
    d = prepared(tmp_path)
    records = []
    for host in ["codex", "hermes"]:
        s = BoundSession(d, host, "secret-session", ["work"], count_tokens=len, limit=800, audit=records)
        if host == "codex":
            s.codex("UserPromptSubmit", dict(prompt="internal", session_id="secret-session"))
        else:
            s.prefetch("internal", session_id="secret-session")
    record = records[0]
    assert record["matches"][0]["reason"] == "body"
    assert not any(x in str(record) for x in ["internal", "secret-session", "alpha", "work"])
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    file = private / "sessions.json"
    audit.save_records(file, records)
    with pytest.raises(FileExistsError):
        audit.save_records(file, records)
    args = ["shadow-audit", str(d), "--records", str(file)]
    assert main(args + ["--topic", "work", "--agent", "hermes"]) == 0
    receipt, = json.loads(capsys.readouterr().out)["matches"]
    assert receipt["host"] == "hermes" and receipt["scope"] == "topics/work"
    assert receipt["id"] == record["ids"][0]
    assert main(args + ["--since", "2100-01-01T00:00:00Z"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == []
    assert main(args + ["--entry", receipt["id"]]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["matches"]) == 2 and "internal" not in str(out)
    assert main(args + ["--html"]) == 0
    public = capsys.readouterr().out
    assert "work" not in public and receipt["id"] not in public
    assert main(args + ["--entry", receipt["id"], "--show-source"]) == 1
    assert str(tmp_path) not in capsys.readouterr().err


def test_unknowns_failures_and_night_by_source(tmp_path, monkeypatch):
    from adapters import nightly
    from test_shadow_batch import seed, DAY
    d, products = seed(tmp_path)
    orig = {"codex": "both", "antigravity": "both", "hermes": "supplement"}
    assert audit.overview(d)["night"] == "unobserved"
    logs = []
    with pytest.raises(ValueError):
        nightly.replay_batch(d, DAY, {}, audit=logs)
    assert audit.overview(d, logs, origins=orig)["night"] == "not_started"
    with monkeypatch.context() as patch:
        patch.setattr(nightly, "commit", lambda *a: {"ok": False})
        assert not nightly.replay_batch(d, DAY, products, audit=logs)["ok"]
    assert audit.overview(d, logs, origins=orig)["night"] == "failed"
    result = nightly.replay_batch(d, DAY, products, audit=logs)
    new = d.parent / result["generation"]
    for receipts in [logs, []]:
        report = audit.overview(new, receipts, origins=orig)
        assert report["night"] == "changed"
        for row in report["hosts"].values():
            assert row["synthesis_bytes"] > 0 and row["delta"] > 0
            assert row["pending"] == 1 and row["night"] == "changed"
            assert row["collected_at"] is None and row["live"] == "unobserved"
    assert audit.overview(new)["hosts"]["codex"]["synthesis_bytes"] is None


def test_untrusted_inputs_do_not_become_permissions(tmp_path, capsys):
    _, _, d, keys, _ = series(tmp_path)
    file = tmp_path / "data"
    file.write_text(json.dumps([dict(generation=d.name, host="codex", tokens="<script>")]))
    assert main(["shadow-audit", str(d), "--records", str(file), "--html"]) == 1
    error = capsys.readouterr()
    assert "<script>" not in str(error) and not error.out
    for args in (["--target", "core"], ["--action", "withdraw"], ["--entry", keys[0], "--apply"],
                 ["--show-source"], ["--action", "correct", "--entry", keys[0], "--apply"]):
        assert main(["shadow-audit", str(d)] + args) == 1
        assert "gamma" not in str(capsys.readouterr())
    shadow.require_current(d)


def test_racing_previews_publish_at_most_one_state(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    _, store, d, (a, b, c), _ = series(tmp_path)
    plans = [audit.preview(d, a, "withdraw"), audit.preview(d, a, "route", "agents/codex")]
    def use(plan):
        try:
            return approved(d, plan)
        except ValueError:
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(use, plans))
    assert sum(bool(x) for x in results) == 1
    assert len(list(store.glob("*/manifest.json"))) == 3
    assert not shadow.probe(d, "codex", "gamma", topics=["demo"])


def test_invalid_or_modified_confirmation_not_accepted(tmp_path):
    _, _, d, (a, b, c), _ = series(tmp_path)
    plan = audit.preview(d, a, "correct")
    confirm = audit.confirmation(plan, text="alpha revision")
    with pytest.raises(ValueError):
        audit.apply_preview(d, plan, confirm=confirm, text="unexpected")
    with pytest.raises(ValueError):
        approved(d, dict(plan, affected=[]), text="alpha revision")
    with pytest.raises(ValueError):
        approved(d, audit.preview(d, a, "route", "core"), text="unrelated")
    shadow.require_current(d)


def test_tty_confirmation_and_stale_form(tmp_path, capsys, monkeypatch):
    import sys
    _, store, d, (a, b, c), _ = series(tmp_path)
    plan = audit.preview(d, a, "withdraw")
    args = ["shadow-audit", str(d), "--entry", a, "--action", "withdraw", "--apply"]
    answers = iter(["no", "withdraw " + audit.confirmation(plan)[:12]])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdin, "readline", lambda: next(answers))
    assert main(args) == 1
    assert "gamma" not in str(capsys.readouterr())
    assert main(args) == 0
    output = capsys.readouterr()
    child = store / json.loads(output.out)["generation"]
    assert a in output.err and c in output.err
    assert not shadow.probe(child, "codex", "gamma", topics=["demo"])
    assert main(args) == 1


def test_stale_report_and_retracted_evidence(tmp_path, monkeypatch, capsys):
    import sys
    from test_lineage import evidence_seed
    from adapters import shadow_review
    h, _ = evidence_seed(tmp_path / "one")
    store = tmp_path / "store"
    d = store / shadow.build({"global": h}, store)["generation"]
    row, = shadow_review.inventory(d)
    new = shadow_review.revise(d, {row["id"]: (row["revision"], "core")})
    args = ["--entry", row["id"], "--show-source"]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert main(["shadow-audit", str(new), *args]) == 0
    first = capsys.readouterr()
    assert "蓝色" not in first.out and "蓝色" in first.err
    withdrawn = approved(new, audit.preview(new, row["id"], "withdraw"))
    for path in [new, withdrawn]:
        assert main(["shadow-audit", str(path), *args]) == 1
        assert "蓝色" not in str(capsys.readouterr())
    assert main(["shadow-audit", str(withdrawn), "--queue"]) == 0
    assert json.loads(capsys.readouterr().out)["changes"][0]["scope"] == "blocked"


def test_capture_hints_require_unambiguous_file_and_session_id(tmp_path):
    from test_lineage import evidence_seed
    h, _ = evidence_seed(tmp_path / "one")
    store = tmp_path / "store"
    d = store / shadow.build({"global": h}, store)["generation"]
    result = audit.overview(d, sessions={"codex": {"test"}})
    assert result["hosts"]["codex"]["collected_at"] == "2026-06-05T03:00:00+00:00"
    assert result["hosts"]["antigravity"]["collected_at"] is None
    ambiguous = audit.overview(d, sessions={"codex": {"test"}, "antigravity": {"test"}})
    assert all(not r["collected_at"] for r in ambiguous["hosts"].values())
    assert ambiguous["hosts"]["codex"]["shared"]
