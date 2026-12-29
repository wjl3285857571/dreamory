import datetime as dt
import json
import os
import plistlib

from adapters import connect, schedule
from adapters.index import Library
from test_memory_archive import write


def test_sync_resumes_recent_first_without_reopening_completed_files(tmp_path, monkeypatch):
    home = tmp_path / "my"
    source = tmp_path / "export"
    files = []
    for i, name in enumerate(("松叶", "山花", "春汛"),1):
        file = write(source / (name+".jsonl"), [dict(role="user",content=name)])
        os.utime(file, (100+i, 100+i))
        files.append(file)
    lib = Library.create(home, [])
    connect.setup(home, ["observer"], logs={"observer":source})
    report = schedule.sync(lib, batch=1)
    assert report["added"] == 1 and report["remaining"] == 2
    assert lib.reader("observer").read("春汛")
    assert not lib.reader("observer").read("山花")
    original = type(file).open
    def guard(path, *a, **kw):
        assert path != files[-1]
        return original(path, *a, **kw)
    with monkeypatch.context() as patch:
        patch.setattr(type(file), "open", guard)
        assert schedule.sync(Library(home), batch=2)["added"] == 2
        assert schedule.sync(lib)["scanned"] == 0
    with files[-1].open("a") as f:
        print(json.dumps(dict(role="assistant",content="白鹭")),file=f)
    report = schedule.sync(lib)
    assert report["scanned"] == report["added"] == 1
    assert report["remaining"] == 0 and report["ok"]
    assert lib.reader("observer").read("白鹭")


def test_sync_reports_gaps_retries_and_respects_unlink(tmp_path):
    lib = Library.create(tmp_path / "notes", [])
    root = tmp_path / "files"
    a = write(root / "a.jsonl", [dict(unknown=True)])
    b = write(root / "b.jsonl", [dict(role="user",content="蓝梅")])
    (root/"link.jsonl").symlink_to(b)
    connect.setup(lib.home, ["export"], logs={"export":root})
    result = schedule.sync(lib)
    assert result["added"] == 1 and not result["ok"]
    assert result["gaps"]["export"]["unsafe"] == 1
    assert result["gaps"]["export"]["unsupported"] == 1
    write(a, [dict(role="user",content="圆杏")])
    assert schedule.sync(lib)["added"] == 1
    connect.unlink(lib,"export")
    write(a, [dict(role="user",content="紫藤")])
    assert not schedule.sync(lib)["scanned"]
    assert not lib.reader("export").read("紫藤")


def test_discovery_staggers_advice_but_does_not_enable_it(tmp_path,monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / "memory"
    base = schedule.recommend(home)
    root = tmp_path/"Library/LaunchAgents"
    root.mkdir(parents=True)
    when = [dict(zip(("Hour","Minute"),map(int, base[k].split(":")))) for k in ("dream","brief")]
    (root/"job.plist").write_bytes(plistlib.dumps(dict(StartCalendarInterval=when)))
    advice = schedule.recommend(home)
    assert all(advice[k] != base[k] for k in ("dream","brief"))
    assert not advice["enabled"] and advice["timezone"] and not home.exists()
    assert advice["visible_slots"] == 2


def test_retryable_source_cannot_starve_another_file(tmp_path, monkeypatch):
    from core import importer
    lib = Library.create(tmp_path / "local", ["source"])
    root = tmp_path / "logs"
    older = write(root / "stable.jsonl", [dict(role="user", content="大雁北归")])
    newer = write(root / "retry.jsonl", [dict(role="user", content="白鹤南飞")])
    os.utime(older, (50, 50))
    os.utime(newer, (100, 100))
    lib.configure("source", capture="logs", source=root, history=True)
    original = importer._parse_jsonl_turns
    def unavailable(path, *args, **kwargs):
        if path == newer:
            raise OSError("offline")
        return original(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(importer, "_parse_jsonl_turns", unavailable)
        first = schedule.sync(lib, batch=1)
        assert not first["ok"] and first["remaining"] == 2
        again = schedule.sync(lib, batch=1)
        assert not again["ok"] and again["remaining"] == 1
        assert lib.reader("source").read("大雁")
    retry = schedule.sync(lib, batch=1)
    assert retry["ok"] and retry["added"] == 1 and not retry["remaining"]
    assert lib.reader("source").read("白鹤")


def test_worker_finishes_current_batch_before_shutdown(tmp_path, monkeypatch):
    import threading
    lib = Library.create(tmp_path / "local", ["source"])
    schedule.configure(lib, dream="08:00")
    ready, finish, done = threading.Event(), threading.Event(), threading.Event()
    def sync(current):
        ready.set()
        finish.wait(3)
        done.set()
        return dict(remaining=0, gaps={})
    monkeypatch.setattr(schedule, "sync", sync)
    close = schedule.listen(lib)
    try:
        assert ready.wait(3)
        finish.set()
        close()
        assert done.is_set()
    finally:
        finish.set()
        if hasattr(close, "set"):
            close.set()


def test_explicit_import_refuses_links_and_reports_gaps(tmp_path):
    from core import importer
    lib = Library.create(tmp_path / "book", ["source"])
    root = tmp_path / "logs"
    root.mkdir()
    outside = write(tmp_path / "private.jsonl", [dict(role="user", content="玉石戒面")])
    (root / "broken.jsonl").symlink_to(tmp_path / "missing")
    os.link(outside, root / "linked.jsonl")
    report = importer.import_agent_sessions("source", root, lib)
    assert not report["ok"] and report["gaps"]["unsafe"] == 2
    assert not lib.reader("source").read("玉石")
