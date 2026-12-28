"""Offline fixture homes only. No adapters installed and no external models."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from adapters.cli import main
from core import review, shadow


def source(root, text="alpha"):
    path = root / "dreams/SYNTHESIS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("## notes\n### test\n" + text + "\n", encoding="utf-8")
    return root


def run(tmp_path, sources, **params):
    dest = tmp_path / "out"
    result = shadow.build(sources, dest, **params)
    directory = dest / result["generation"]
    return directory, result, shadow.verify(directory)["entries"]


def test_private_denied_by_default_and_injection_bound(tmp_path):
    roots = {"main": source(tmp_path / "a", "alpha secret\n### other\nalpha public")}
    first, result, entries = run(tmp_path, roots)
    assert result["summary"]["pending"] == 2
    assert result["summary"]["pending_groups"] == 1
    assert shadow.probe(first, "one", "alpha") == []
    routes = {k: (v["revision"], "agents/one" if v["start"] == 1 else "topics/demo")
              for k, v in entries.items()}
    d, _, _ = run(tmp_path, roots, routes=routes)
    assert not shadow.probe(d, "two", "alpha")
    assert shadow.probe(d, "one", "alpha")[0]["text"] == "alpha secret"
    assert shadow.probe(d, "two", "alpha", topics=["demo"])[0]["text"] == "alpha public"
    assert not shadow.probe(d, "one", "alpha", native=["alpha secret"])
    assert not shadow.probe(d, "one", "alpha", budget=40)
    with pytest.raises(ValueError):
        shadow.probe(d, "../one", "alpha")
    source(roots["main"], "alpha changed")
    d, _, _ = run(tmp_path, roots, routes=routes)
    assert not shadow.probe(d, "one", "alpha")


def test_integrity_and_delta(tmp_path):
    root = source(tmp_path / "a")
    f = root / "dreaming/raw/a.jsonl"
    f.parent.mkdir(parents=True)
    row = '{"sid":"x","user":"same"}\n'
    f.write_text(row)
    d, _, _ = run(tmp_path, {"s": root})
    e, info, _ = run(tmp_path, {"s": root}, previous=d)
    assert d == e and not info["delta"]["appended_records"]
    f.write_text(row * 2)
    d2, info, _ = run(tmp_path, {"s": root}, previous=d)
    assert info["delta"]["appended_records"] == 1
    assert (d2 / "archive/s/dreaming/raw/a.jsonl").read_text() == row * 2
    f.write_text(row)
    _, info, _ = run(tmp_path, {"s": root}, previous=d2)
    assert info["delta"]["rewritten_files"] == 1
    f.write_text("{")
    with pytest.raises(ValueError):
        run(tmp_path, {"s": root})
    shadow.verify(d)
    (d / "CORE.md").write_text("changed")
    with pytest.raises(ValueError):
        shadow.verify(d)


def test_fail_closed(tmp_path):
    root = source(tmp_path / "a")
    with pytest.raises(ValueError):
        shadow.build({"s": root}, root / "nested")
    with pytest.raises(ValueError):
        shadow.build({"../x": root}, tmp_path / "out")
    (root / "dreams/bad.md").symlink_to(root / "dreams/SYNTHESIS.md")
    with pytest.raises(ValueError):
        run(tmp_path, {"s": root})


def test_conflict_and_withdrawn(tmp_path):
    a, b = source(tmp_path / "a"), source(tmp_path / "b", "beta")
    roots = {"a": a, "b": b}
    _, info, _ = run(tmp_path, roots)
    assert info["summary"]["conflict"] == 2
    source(b)
    _, info, rows = run(tmp_path, roots)
    assert info["summary"]["duplicate_groups"] == 1
    assert info["summary"]["pending_groups"] == 2
    routes = {k: (row["revision"], "core") for k, row in rows.items()}
    d, _, _ = run(tmp_path, roots, routes=routes)
    assert len(shadow.probe(d, "one", "alpha")) == 1
    revision = next(r["revision"] for r in rows.values() if r["origin"] == "a")
    assert review.decide(a, "test", "withdraw", revision)["ok"]
    d2, info, _ = run(tmp_path, roots, previous=d, routes=routes)
    assert info["summary"]["blocked"] == 2
    assert not shadow.probe(d2, "one", "alpha")
    assert not (d2 / "CORE.md").read_bytes()


def test_overflow_roundtrip(tmp_path):
    text = "测试" * 10000
    roots = {"s": source(tmp_path / "a", text)}
    _, _, rows = run(tmp_path, roots)
    routes = {k: (r["revision"], "core") for k, r in rows.items()}
    d, info, entries = run(tmp_path, roots, routes=routes)
    assert info["summary"]["overflow"] == 1
    row = next(iter(entries.values()))
    assert b"".join((d / p).read_bytes() for p in row["parts"]).decode() == "test\n" + text
    assert all((d / p).stat().st_size <= shadow.PART_LIMIT for p in row["parts"])


def test_concurrent_rebuild(tmp_path):
    roots = {"s": source(tmp_path / "a")}
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: run(tmp_path, roots)[0], range(4)))
    assert len(set(results)) == 1


def test_cli(tmp_path, capsys):
    root = source(tmp_path / "a", "SENSITIVE_FIXTURE")
    args = ["shadow", "--home", str(root)]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "SENSITIVE_FIXTURE" not in out
    assert json.loads(out)["summary"]["pending"] == 1
    assert main(args + ["--output", str(root)]) == 1


def test_seven_hosts_half_year(tmp_path):
    # Replay 180 daily checkpoints, including one replacement and an identical retry.
    roots = {"s": source(tmp_path / "a", "daily accepted")}
    log = roots["s"] / "dreaming/journal.jsonl"
    log.parent.mkdir()
    d, _, rows = run(tmp_path, roots)
    routes = {k: (r["revision"], "core") for k, r in rows.items()}
    for day in range(180):
        with log.open("a") as f:
            for n in range(7):
                f.write(json.dumps(dict(day=day, agent=str(n))) + "\n")
        if day == 90:
            source(roots["s"], "daily superseded")
        d, result, _ = run(tmp_path, roots, previous=d, routes=routes)
        assert result["delta"] == {"appended_records": 7}
        assert result["sources"]["s"]["records"] == 7 * (day + 1)
        if day in (0, 89, 90, 179):
            assert bool(shadow.probe(d, "one", "daily")) == (day < 90)
    assert run(tmp_path, roots, routes=routes)[0] == d


def test_switch_catchup_rollback(tmp_path):
    home = source(tmp_path / "s")
    roots = {"s": home}
    log = home / "dreaming/journal.jsonl"
    log.parent.mkdir()
    log.write_text('{"v":1}\n')
    _, _, entries = run(tmp_path, roots)
    routes = {k: (r["revision"], "core") for k, r in entries.items()}
    d, _, _ = run(tmp_path, roots, routes=routes)
    rehearsal = shadow.Rehearsal(d)
    for agent in ["codex", "antigravity", "hermes"]:
        assert rehearsal.read(agent, "alpha") is None
        rehearsal.switch(agent, True)
        assert rehearsal.read(agent, "alpha")
    assert rehearsal.read("hermes", "alpha", native=["alpha"]) == []
    log.write_text('{"v":1}\n{"v":2}\n')
    d2, _, _ = run(tmp_path, roots, previous=d, routes=routes)
    assert rehearsal.catch_up(d2) == {"appended_records": 1}
    rehearsal.switch("codex", False)
    assert rehearsal.read("codex", "alpha") is None
    assert rehearsal.read("antigravity", "alpha")
    with pytest.raises(ValueError):
        rehearsal.catch_up(d)
    assert rehearsal.read("hermes", "alpha") is None
    assert len(log.read_text().splitlines()) == 2


def test_changed_source_rejected(tmp_path, monkeypatch):
    root = source(tmp_path / "a")
    original = shadow._project

    def mutate(*args):
        result = original(*args)
        source(root, "concurrent update")
        return result

    monkeypatch.setattr(shadow, "_project", mutate)
    with pytest.raises(ValueError, match="source changed"):
        run(tmp_path, {"s": root})
    assert not any(p.is_dir() for p in (tmp_path / "out").iterdir())


def test_source_hints_never_grant_access(tmp_path):
    home = source(tmp_path / "a")
    folder = home / "dreaming/raw"
    folder.mkdir(parents=True)
    for name, sid in (("a", "a"), ("b", "b"), ("c", "a")):
        (folder / (name + ".jsonl")).write_text(json.dumps({"sid": sid, "user": "alpha"}))
    d, _, _ = run(tmp_path, {"src": home})
    hints = shadow.source_hints(d, "src", {"one": {"a", "b", "c"}, "two": {"b"}})
    assert hints["counts"] == {"one": 1, "unresolved": 2}
    assert not shadow.probe(d, "one", "alpha")


def test_pending_revision_replaced(tmp_path):
    roots = {"src": source(tmp_path / "a")}
    d, _, _ = run(tmp_path, roots)
    source(roots["src"], "later")
    d2, result, _ = run(tmp_path, roots, previous=d)
    assert result["entry_delta"]["changed"] == 1
    assert shadow.verify(d2)["entries"] != shadow.verify(d)["entries"]


def test_corrected_expired_and_bad_sidecar(tmp_path):
    home = source(tmp_path / "a")
    roots = {"s": home}
    _, _, entries = run(tmp_path, roots)
    rev = next(iter(entries.values()))["revision"]
    assert review.decide(home, "test", "correct", rev, text="newer")["ok"]
    d, _, entries = run(tmp_path, roots)
    row = next(iter(entries.values()))
    assert "newer" in (d / row["parts"][0]).read_text(encoding="utf-8")
    assert review.decide(home, "test", "expire", row["revision"], until="2000-01-01")["ok"]
    _, info, _ = run(tmp_path, roots)
    assert info["summary"]["blocked"] == 1
    correction = home / "dreaming/corrections/test.json"
    correction.parent.mkdir(parents=True)
    correction.write_text("{}")
    with pytest.raises(ValueError, match="orphan"):
        run(tmp_path, roots)
