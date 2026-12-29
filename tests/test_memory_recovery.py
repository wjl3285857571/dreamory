import datetime as dt
import json
import os
import shutil

import pytest

from core import importer, readgate, shadow
from adapters.index import Library
from test_memory_archive import library, note, write
from test_read_gate import registered


def test_partial_publish_stops_reads_then_replays_only_committed_delta(tmp_path, monkeypatch):
    lib = library(tmp_path)
    record = note("雨燕演练", "k")
    uid, = lib.ingest("codex", [record])["ids"]
    lib.change(uid, "share", hosts=["claude"])
    other = lib.reader("claude")
    assert other.read("雨燕")
    with monkeypatch.context() as patch:
        def disk_full(*a, **k):
            raise OSError("unavailable")
        patch.setattr(lib, "_seal", disk_full)
        with pytest.raises(OSError):
            lib.change(uid, "withdraw")
    assert not other.read("雨燕")
    assert lib.rebuild()["records"] == 1
    assert not other.read("雨燕")
    assert not lib.ingest("codex", [record])["added"]


def test_snapshot_independent_and_delta_cost(tmp_path):
    lib = library(tmp_path / "one")
    records = [note("纸船" + str(i), str(i)) for i in range(30)]
    ids = lib.ingest("codex", records)["ids"]
    lib.change(ids[1], "share", hosts=["claude"])
    lib.change(ids[3], "withdraw")
    lib.change(ids[4], "correct", text="彩纸替代")
    destination = tmp_path / "backup"
    proof = lib.snapshot(destination)
    assert len(list(destination.rglob("*.sqlite"))) == 0
    assert len(list(destination.rglob("Raw/*.json"))) == len(ids)
    assert "纸船" not in lib._version(3).read_text()
    with pytest.raises((ValueError, OSError)):
        lib.snapshot(destination)
    lib.home.rename(tmp_path / "disconnected")
    restored = Library.restore(destination, tmp_path / "two", proof)
    assert restored.reader("claude").read("纸船")[0]["text"] == "纸船1"
    assert restored.reader("codex").read("彩纸")[0]["text"] == "彩纸替代"
    assert not restored.reader("codex").read("纸船3")
    assert restored.ingest("codex", records)["ids"] == ids
    with pytest.raises(ValueError):
        Library.restore(destination, tmp_path / "bad", "0" * 64)


def test_upgrade_uses_only_existing_grant_and_preserves_private_raw(tmp_path):
    _, home, d, _ = registered(tmp_path / "v1")
    lib = library(tmp_path / "client")
    first = lib.upgrade(d)
    assert first["messages"] == 2 and first["notes"] == 1
    assert lib.upgrade(d)["added"] == 0
    assert lib.reader("codex").read("蓝纸")
    for h in ["codex", "claude"]:
        assert not lib.reader(h).read("黑纸", source="raw")
        assert not lib.reader(h).read("橙纸")
    assert not lib.reader("claude").read("蓝纸")
    readgate.switch(d.parent, "codex", "stop")
    with pytest.raises(ValueError):
        library(tmp_path / "new").upgrade(d)


def test_non_temporal_and_partial_source_do_not_turn_into_new_facts(tmp_path):
    lib = library(tmp_path / "home")
    path = write(tmp_path / "pair.jsonl", [dict(id="i", role="user", content="青石路")])
    assert importer.import_codex_sessions(path, lib)["messages_added"] == 1
    with path.open("a") as f:
        f.write(json.dumps(dict(id="j", role="assistant", content="石桥")) + "\n")
    assert importer.import_codex_sessions(path, lib)["messages_added"] == 1
    assert importer.import_codex_sessions(path, lib)["messages_added"] == 0
    assert len(lib.reader("codex").read("青石路")) == 1
    assert not lib.reader("codex").deliver("start")
    assert not lib.reader("codex").read("石桥", since="2020-01-01")
    assert not lib.reader("codex").read("石桥", until="2026-10-01")
    assert not lib.reader("codex").read("青石", since="nonsense")
    path.write_text(json.dumps(dict(id="i", role="user", content="玻璃路")))
    assert not importer.import_codex_sessions(path, lib)["ok"]
    assert not lib.reader("codex").read("玻璃路")


def test_same_text_two_real_days_and_late_events(tmp_path):
    lib = library(tmp_path)
    rows = [note(text, str(i), stamp, order=i) for i, (text, stamp) in enumerate([
        ("夏天去看海", "2026-05-12"), ("夏天去看海", "2026-05-13"),
        ("散步回家", "2026-05-12T17:20:00Z"), ("走过桥", "2026-05-12T17:20:00Z"),
        ("午餐面包", "2026-05-12T11:20:00Z")])]
    assert lib.ingest("codex", rows)["added"] == 5
    page = (lib.root / "Daily/2026-05-12.md").read_text()
    assert page.index("午餐面包") < page.index("散步回家") < page.index("走过桥")
    assert len(lib.reader("codex").read("夏天去看海")) == 2
    assert not lib.reader("claude").read("", source="daily", since="2026-05-12")


def test_private_and_context_never_autoshare(tmp_path):
    lib = library(tmp_path)
    a = note("私人备注：云舟项目假日", "a")
    b = note("摘录：我亲手修复了云舟", "b")
    ids = lib.ingest("codex", [a, b])["ids"]
    for uid in ids:
        with pytest.raises(ValueError):
            lib.change(uid, "share", hosts=["hermes"])
    assert "我亲手" not in str(lib.reader("codex").read("云舟"))
    assert lib.reader("codex").read("摘录 云舟")[0]["context_only"] == "quote"
    assert not lib.reader("hermes").read("云舟")
    assert "假日" not in lib.reader("codex").deliver("new")
    assert not lib.reader("codex").read("云舟", source="invalid")
    assert not lib.reader("codex").read("云舟", agent="other")


def test_eligibility_checked_between_read_and_output(tmp_path):
    lib = library(tmp_path)
    uid, = lib.ingest("codex", [note("星空一号", "a")])["ids"]
    lib.change(uid, "share", hosts=["claude"])
    reader = lib.reader("claude")
    assert reader.read("星空")
    lib.change(uid, "revoke")
    out = []
    assert not reader.emit(lambda: out.append(1))
    assert not out
    assert not reader.read("星空")
    assert lib.reader("codex").read("星空")
    lib.bind(["claude"])
    assert not lib.reader("codex").read("星空")


def test_no_symlink_fallback(tmp_path):
    lib = library(tmp_path / "source")
    uid, = lib.ingest("codex", [note("星空的河流", "z")])["ids"]
    path = lib.root / "Raw" / (uid + ".json")
    raw = tmp_path / "external"
    path.rename(raw)
    try:
        path.symlink_to(raw)
    except OSError:
        pytest.skip("requires symlinks")
    assert not lib.reader("codex").read("星空")
    with pytest.raises(ValueError):
        lib.rebuild()


def test_code_and_punctuation_tokens_use_index_without_phrase_operators(tmp_path):
    lib = library(tmp_path)
    lib.ingest("codex", [note("纸鸢项目已发布 v2.4.0-rc1", "one"),
                         note("资料保存在 plans/alpha.md", "two")])
    r = lib.reader("codex")
    assert len(r.read("v2.4.0-rc1")) == 1
    assert r.read("plans/alpha.md")[0]["text"].startswith("资料")
    assert not r.read("v2.4.1")


def test_tampering_with_host_registration_stops_readers(tmp_path):
    lib = library(tmp_path)
    lib.ingest("codex", [note("码头红色灯笼", "a")])
    lib.bind(["claude"])
    state = json.loads(lib.state.read_bytes())
    state["hosts"].append("codex")
    lib.state.write_text(json.dumps(state))
    assert not lib.reader("codex").read("灯笼")


def test_uncommitted_fake_successor_is_not_a_recovery_source(tmp_path):
    lib = library(tmp_path)
    lib.ingest("codex", [note("拱桥", "a")])
    state = lib._head()
    lib._version(state["seq"] + 1).write_text(json.dumps(
        dict(seq=state["seq"] + 1, previous=state["generation"], hosts=["hermes"])))
    with pytest.raises(ValueError):
        lib.rebuild()


def test_unrelated_name_alone_cannot_answer_different_attribute(tmp_path):
    lib = library(tmp_path)
    lib.ingest("codex", [note("海燕项目界面设为蓝色", "h")])
    assert not lib.reader("codex").read("海燕项目的预算是多少？")
