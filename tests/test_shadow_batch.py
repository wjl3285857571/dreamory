"""Atomic publication of *offline* candidates with two origins. No production files."""
import json
import shutil
from concurrent.futures import ThreadPoolExecutor

import pytest

from adapters import nightly, shadow_review
from core import dream, shadow
from test_nightly_protocol import SYN

DAY = "2026-11-02"


def seed(root):
    sources = {}
    work = {}
    for origin in ("both", "supplement"):
        home = root / origin
        (home / "dreams").mkdir(parents=True)
        (home / "dreams/SYNTHESIS.md").write_text(SYN, encoding="utf-8")
        sources[origin] = home
        staged = home / "night"
        staged.mkdir()
        (staged / "diary.md").write_text("# " + DAY, encoding="utf-8")
        (staged / "repair.md").write_text(dream.EMPTY_REPAIR, encoding="utf-8")
        change = dict(op="modify", section="一、记录", name="样例", old="正文",
                      new="新记录", source="trial", reason="update")
        (staged / "changes.json").write_text(json.dumps(dict(date=DAY, ops=[change])))
        work[origin] = staged
    store = root / "store"
    parent = store / shadow.build(sources, store)["generation"]
    return parent, work


def change_body(stage, value):
    path = stage / "changes.json"
    data = json.loads(path.read_bytes())
    data["ops"][0]["new"] = value
    path.write_text(json.dumps(data))


def test_simultaneous_identical_batch_and_conflicts(tmp_path):
    parent, work = seed(tmp_path)
    before = shadow.verify(parent)
    with ThreadPoolExecutor(4) as pool:
        jobs = list(pool.map(lambda _: nightly.replay_batch(parent, DAY, work), range(4)))
    assert all(x["ok"] for x in jobs)
    assert len({x["generation"] for x in jobs}) == 1
    after = parent.parent / jobs[0]["generation"]
    doc = shadow.verify(after)
    assert doc["summary"]["duplicate_groups"] == 1
    assert doc["summary"]["pending"] == 2
    for origin in work:
        assert (after / "archive" / origin / "dreams" / (DAY + ".md")).is_file()
        assert (work[origin] / "diary.md").is_file()
    assert shadow.verify(parent) == before
    change_body(work["supplement"], "迟到的不同版本")
    with pytest.raises(ValueError):
        nightly.replay_batch(parent, DAY, work)
    assert len([p for p in parent.parent.iterdir() if p.is_dir()]) == 2


def test_unresolved_conflict_is_never_routed(tmp_path):
    parent, work = seed(tmp_path)
    change_body(work["supplement"], "不同主张")
    result = nightly.replay_batch(parent, DAY, work)
    after = parent.parent / result["generation"]
    assert shadow.verify(after)["summary"]["conflict"] == 2
    assert not shadow.probe(after, "codex", "新记录")


@pytest.mark.parametrize("step", range(1, 9))
def test_interrupted_move_preserves_both_origins(tmp_path, monkeypatch, step):
    parent, work = seed(tmp_path)
    before = shadow._tree(tmp_path)
    original = shutil.move
    moved = []
    def fail(src, dst, *args, **kwargs):
        result = original(src, dst, *args, **kwargs)
        moved.append(dst)
        if len(moved) == step:
            raise OSError("interrupted")
        return result
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "move", fail)
        result = nightly.replay_batch(parent, DAY, work)
    assert len(moved) == step
    assert not result["ok"] and result["generation"] == parent.name
    assert shadow._tree(tmp_path) == before
    clean, others = seed(tmp_path / "clean")
    retry = nightly.replay_batch(parent, DAY, work)
    reference = nightly.replay_batch(clean, DAY, others)
    assert retry["ok"] and retry["generation"] == reference["generation"]


def test_change_during_replay_and_storage_budget(tmp_path, monkeypatch):
    parent, work = seed(tmp_path)
    commit = nightly.commit
    def alter(home, date):
        result = commit(home, date)
        change_body(work["both"], "source changed")
        return result
    with monkeypatch.context() as patch:
        patch.setattr(nightly, "commit", alter)
        with pytest.raises(ValueError):
            nightly.replay_batch(parent, DAY, work)
    with pytest.raises(ValueError):
        nightly.replay_batch(parent, DAY, work, max_bytes=1)
    assert [p for p in parent.parent.iterdir() if p.is_dir()] == [parent]
    assert nightly.replay_batch(parent, DAY, work, max_bytes=1000000)["ok"]


def test_no_reverse_or_stale_catch_up_even_with_identical_logs(tmp_path):
    parent, work = seed(tmp_path)
    entry = shadow_review.inventory(parent)[0]
    action = {entry["id"]: (entry["revision"], "core")}
    approved = shadow_review.revise(parent, action)
    held = shadow_review.revise(approved, {entry["id"]: (entry["revision"], "pending")})
    trial = shadow.Rehearsal(approved)
    trial.switch("codex", True)
    trial.catch_up(held)
    assert not trial.read("codex", "正文")
    with pytest.raises(ValueError):
        trial.catch_up(approved)
    assert trial.read("codex", "正文") is None
    with pytest.raises(ValueError):
        nightly.replay_batch(approved, DAY, work)


def test_uniqueness_of_partial_writers(tmp_path):
    parent, work = seed(tmp_path)
    # Competing partial batches are not silently merged or delivered twice.
    def replay_one(item):
        name, products = item
        try:
            return nightly.replay(parent, name, DAY, products)["ok"]
        except ValueError as exc:
            assert "stale parent" in str(exc)
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(replay_one, work.items())) == [False, True]
    assert len(list(parent.parent.glob("*/manifest.json"))) == 2


def test_section_index_failure_aborts_batch(tmp_path, monkeypatch):
    parent, work = seed(tmp_path)
    before = shadow._tree(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(dream, "save_section_state", lambda *args: False)
        assert not nightly.replay_batch(parent, DAY, work)["ok"]
    assert shadow._tree(tmp_path) == before
    assert nightly.replay_batch(parent, DAY, work)["ok"]


@pytest.mark.parametrize("where", ["write", "publish", "after_publish"])
def test_snapshot_failure_and_uncertain_success(tmp_path, monkeypatch, where):
    from pathlib import Path
    parent, work = seed(tmp_path)
    write = shadow._write
    rename = Path.rename

    def interrupt_write(path, data):
        write(path, data)
        if path.name == "manifest.json":
            raise OSError(28, "fixture storage full")

    def interrupt_rename(src, dst):
        if dst.parent == parent.parent:
            if where == "after_publish":
                rename(src, dst)
            raise OSError("interrupted")
        return rename(src, dst)

    with monkeypatch.context() as patch:
        if where == "write":
            patch.setattr(shadow, "_write", interrupt_write)
        else:
            patch.setattr(Path, "rename", interrupt_rename)
        with pytest.raises(OSError):
            nightly.replay_batch(parent, DAY, work)
    expect = 2 if where == "after_publish" else 1
    assert len(list(parent.parent.glob("*/manifest.json"))) == expect
    for p in parent.parent.glob("*/manifest.json"):
        shadow.verify(p.parent)
    assert nightly.replay_batch(parent, DAY, work)["ok"]
    assert len(list(parent.parent.glob("*/manifest.json"))) == 2


def test_three_hosts_two_sources_append_then_truncation(tmp_path):
    from adapters.hooks.hooks import capture
    from core.journal import Journal
    from core.storage import RawStorage
    parent, _ = seed(tmp_path)
    roots = {name: tmp_path / name for name in ("both", "supplement")}

    def append(host):
        home = roots["supplement" if host == "hermes" else "both"]
        for i in range(12):
            assert Journal(home).append(host, "daily", f"update {i}")
        turns = [("same project", f"{host}-{i}") for i in range(12)]
        if host == "hermes":
            raw = RawStorage(home)
            for prompt, answer in turns:
                raw.record_turn(host, prompt, answer)
        else:
            assert capture(host, turns, home) == 12
            assert capture(host, turns, home) == 0

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(append, ["codex", "antigravity", "hermes"]))
    built = shadow.build(roots, parent.parent, previous=parent)
    assert built["delta"] == {"appended_records": 72}
    latest = parent.parent / built["generation"]
    trial = shadow.Rehearsal(parent)
    trial.switch("codex", True)
    trial.catch_up(latest)
    path = roots["both"] / "dreaming/journal.jsonl"
    assert len({(r["session_id"], r["text"]) for r in map(json.loads, path.read_bytes().splitlines())}) == 24
    path.write_bytes(path.read_bytes().splitlines()[0] + b"\n")
    older = shadow.build(roots, parent.parent, previous=latest)
    assert older["delta"]["rewritten_files"] == 1
    with pytest.raises(ValueError):
        trial.catch_up(parent.parent / older["generation"])
    assert not trial.enabled


def test_budget_and_interrupted_scratch_are_accounted_separately(tmp_path):
    parent, _ = seed(tmp_path)
    store = parent.parent
    usage = shadow.storage_usage(store)
    assert usage == dict(generations=1, scratch_dirs=0, scratch_bytes=0,
                         retained_bytes=sum(p.stat().st_size for p in parent.rglob("*") if p.is_file()))
    orphan = store / ".work-abcd1234"
    orphan.mkdir(mode=0o700)
    (orphan / "unpublished").write_bytes(b"scratch")
    size = shadow.storage_usage(store)
    assert size["scratch_dirs"] == 1 and size["scratch_bytes"] == 7
    roots = {name: tmp_path / name for name in ("both", "supplement")}
    same = shadow.build(roots, store)
    assert same["generation"] == parent.name
    (tmp_path / "both/dreams/extra.md").write_text("another night")
    with pytest.raises(ValueError):
        shadow.build(roots, store, max_bytes=size["retained_bytes"] + 7)
    assert shadow.storage_usage(store) == size
    assert (orphan / "unpublished").read_bytes() == b"scratch"


def test_warm_reader_refuses_old_approval(tmp_path):
    from adapters.shadow import BoundSession
    parent, _ = seed(tmp_path)
    entry = shadow_review.inventory(parent)[0]
    key = entry["id"]
    d = shadow_review.revise(parent, {key: (entry["revision"], "core")})
    session = BoundSession(d, "hermes", "test", [], count_tokens=len, limit=512)
    shadow_review.revise(d, {key: (entry["revision"], "pending")})
    assert not session.prefetch("正文", session_id="test")
    assert session.closed


def test_source_withdrawal_plus_new_log_invalidates_earlier_session(tmp_path):
    from adapters.shadow import BoundSession
    from core import review

    parent, _ = seed(tmp_path)
    store = parent.parent
    roots = {name: tmp_path / name for name in ("both", "supplement")}
    entry = next(r for r in shadow_review.inventory(parent) if r["origin"] == "both")
    routes = {entry["id"]: (entry["revision"], "core")}
    d = store / shadow.build(roots, store, previous=parent, routes=routes)["generation"]
    session = BoundSession(d, "hermes", "trial", [], count_tokens=len, limit=512)
    trial = shadow.Rehearsal(d)
    trial.switch("hermes", True)
    journal = roots["both"] / "dreaming/journal.jsonl"
    journal.parent.mkdir()
    journal.write_text('{"event":1}\n')
    later = store / shadow.build(roots, store, previous=d, routes=routes)["generation"]
    trial.catch_up(later)
    assert review.decide(roots["both"], "样例", "withdraw", entry["revision"])["ok"]
    with journal.open("a") as f:
        f.write('{"event":2}\n')
    held = store / shadow.build(roots, store, previous=later, routes=routes)["generation"]
    assert not session.prefetch("正文", session_id="trial")
    assert session.closed
    trial.catch_up(held)
    assert trial.read("hermes", "正文") == []
    with pytest.raises(ValueError):
        trial.catch_up(later)


def test_budget_blocks_review_and_cli_without_private_output(tmp_path, capsys):
    from adapters.cli import main
    parent, _ = seed(tmp_path)
    store = tmp_path / "cap"
    assert main(["shadow", "--home", str(tmp_path / "both"), "--output", str(store),
                 "--max-bytes", "1"]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure == {"ok": False, "error": "snapshot_limit_exceeded"}
    assert not list(store.glob("*/manifest.json"))
    item = shadow_review.inventory(parent)[0]
    with pytest.raises(shadow.SnapshotLimit):
        shadow_review.revise(parent, {item["id"]: (item["revision"], "core")}, max_bytes=1)
    assert not list(parent.parent.glob(".work-*"))
    assert shadow.storage_usage(parent.parent)["generations"] == 1


def test_snapshot_and_exact_limit_reuse(tmp_path):
    parent, _ = seed(tmp_path)
    size = shadow.storage_usage(parent.parent)["retained_bytes"]
    roots = {k: tmp_path / k for k in ("both", "supplement")}
    exact = tmp_path / "exact"
    for _ in range(2):
        assert shadow.build(roots, exact, max_bytes=size)["generation"] == parent.name
    with pytest.raises(shadow.SnapshotLimit):
        shadow.build(roots, tmp_path / "short", max_bytes=size - 1)
