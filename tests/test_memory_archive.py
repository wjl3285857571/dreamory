"""公开、虚构的记录。旧代仍保留停读、过期策略，迁入统一库后单独核对。"""
import base64
import datetime as dt
import json
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from core import importer, organize, search


def write(path, rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    return path


def library(home):
    from adapters.index import Library
    return Library.create(home, ["codex", "claude", "hermes"])


def note(text, key, when="2026-04-08T10:07:00+08:00", **more):
    return dict(kind="decision", text=text, ts=when, session="page", locator=key, **more)


def test_unknown_time_reimport_is_independent_of_wall_clock(tmp_path, monkeypatch):
    path = write(tmp_path / "past.jsonl", [{"role": "user", "content": "渡口就定周一"}])
    home = tmp_path / "home"
    for year, count in [(2024, 1), (2025, 0)]:
        monkeypatch.setattr(importer, "_now_iso", lambda: f"{year}-01-01T00:00:00Z")
        assert importer.import_codex_sessions(path, home)["turns_imported"] == count
    row = json.loads((home / "raw/codex/past.jsonl").read_text())
    assert not row["ts"] and row["captured_at"].startswith("2024")


def test_midnight_and_followup_keep_individual_clocks(tmp_path):
    times = ["2026-03-02T23:57:00+08:00", "2026-03-03T00:01:00+08:00",
             "2026-03-03T00:04:00+08:00"]
    rows = [dict(role=role, timestamp=stamp, content=text, id=str(i))
            for i, (role, stamp, text) in enumerate(zip(["user", "user", "assistant"], times,
                                                       ["北港", "南河", "木桥"]))]
    path = write(tmp_path / "trip.jsonl", rows)
    turn, = importer._parse_jsonl_turns(path, "codex")
    assert [m["ts"] for m in turn.get("messages", [])] == times
    lib = library(tmp_path / "home")
    assert importer.import_codex_sessions(path, lib)["messages_added"] == 3
    first, second = [(lib.root / f"Daily/2026-03-0{i}.md").read_text() for i in (2, 3)]
    assert "23:57" in first and "北港" in first and "南河" not in first
    assert "南河" in second and "木桥" in second and "北港" not in second
    assert "用户" in first and "codex" in second


@pytest.mark.parametrize("text", ["明天记得核对船票。", "还得核对船票", "下周要核对船票",
                                  "提醒我核对船票", "待办：核对船票"])
def test_natural_open_items(text):
    assert organize.task(text) == "核对船票"


@pytest.mark.parametrize("text", ["摘录：明天记得核对船票。", "明天记得核对船票吗？", "我已核对船票",
                                  "已取消：核对船票", "建议下周要核对船票"])
def test_not_a_user_commitment(text):
    assert organize.task(text) is None


def test_old_task_remains_searchable_but_does_not_nag(tmp_path):
    from test_organize import opening
    old, directory, _ = opening(tmp_path / "legacy", days=8)
    assert not old.read("联查接线")  # v1 没有显式的长期未结查询
    lib = library(tmp_path / "new")
    lib.upgrade(directory)
    reader = lib.reader("codex")
    assert reader.read("联查接线")[0]["state"] == "open"
    assert "联查接线" not in reader.deliver("start")
    lib.ingest("codex", [dict(text="已完成：联查接线", kind="daily", ts=dt.datetime.now().astimezone().isoformat(),
                              locator="later", session="next")])
    assert not any(r.get("state") == "open" for r in reader.read("联查接线"))


def test_protected_raw_is_bound_to_speaker_and_source(tmp_path):
    lib = library(tmp_path)
    path = write(tmp_path / "short.jsonl", [dict(role="user", content="星湾吊桥用青砖", id="a"),
                                            dict(role="assistant", content="收到，记下了", id="b")])
    importer.import_codex_sessions(path, lib)
    def hits(host):
        return search.RawSearch(tmp_path, reader=lib.reader(host)).search("星湾吊桥", source="raw")["results"]
    assert not hits("claude")
    hit, = hits("codex")
    assert hit["text"] == "星湾吊桥用青砖"
    assert hit["agent"] == "codex" and hit["speaker"] == "user" and not hit.get("ts")
    assert not list((lib.root / "Daily").glob("*.md"))


def test_distinct_occurrences_rebuild_and_current_history(tmp_path):
    lib = library(tmp_path)
    a = note("东桥项目的面漆决定用蓝色", "1", subject="bridge-colour")
    b = note("东桥项目的面漆改用橙色", "2", "2026-04-11", subject="bridge-colour")
    c = dict(a, locator="3", ts="2026-04-09")
    ids = lib.ingest("codex", [b, a, c])["ids"]
    assert len(set(ids)) == 3
    for uid in ids:
        assert len(uid) == 22 and uuid.UUID(bytes=base64.urlsafe_b64decode(uid + "==")).version == 4
        assert (lib.root / "Raw" / (uid + ".json")).is_file()
    assert lib.ingest("codex", [a, b, c])["added"] == 0
    assert lib.ingest("claude", [a])["added"] == 1
    r = lib.reader("codex")
    assert [i["text"] for i in r.read("东桥 面漆")] == [b["text"]]
    assert not r.read("蓝色")
    assert {i["ts"] for i in r.read("东桥 面漆", history=True)} == {a["ts"], b["ts"], c["ts"]}
    assert "00:00" not in (lib.root / "Daily/2026-04-11.md").read_text()
    assert "蓝色" not in (lib.root / "LongTerm.md").read_text().split("## codex")[-1].split("## ")[0]
    before = r.read("东桥 面漆", history=True)
    with sqlite3.connect(lib.index) as db:
        assert db.execute("select tokens from terms limit 1").fetchone() == (None,)
    lib.index.unlink()
    assert not r.read("东桥")
    lib.rebuild()
    assert r.read("东桥 面漆", history=True) == before
    assert lib.ingest("codex", [b, a, c])["ids"] == ids


def test_grant_correction_withdraw_and_ephemeral_reference(tmp_path):
    lib = library(tmp_path)
    uid, = lib.ingest("codex", [note("白桦项目决定用纸质校样", "source")])["ids"]
    other = lib.reader("claude")
    assert not other.read("白桦")
    lib.change(uid, "share", hosts=["claude"])
    hit, = other.read("白桦", sid="first")
    assert uid not in json.dumps(hit)
    assert other.resolve("first", hit["ref"])["text"].endswith("纸质校样")
    assert not other.resolve("next", hit["ref"])
    assert not lib.reader("hermes").resolve("first", hit["ref"])
    lib.change(uid, "correct", text="白桦项目改用电子校样")
    assert not other.resolve("first", hit["ref"])
    assert not other.read("白桦")
    assert not lib.reader("codex").read("纸质校样", history=True)
    lib.change(uid, "share", hosts=["claude"])
    lib.rebuild()
    assert other.read("电子校样")[0]["text"].endswith("电子校样")
    lib.change(uid, "withdraw")
    lib.rebuild()
    assert not other.read("白桦", history=True)
    assert not lib.reader("codex").read("白桦", history=True)
    assert "白桦" not in (lib.root / "LongTerm.md").read_text()


def test_corruption_does_not_fallback_and_edits_are_not_sql_only(tmp_path):
    lib = library(tmp_path)
    uid, = lib.ingest("codex", [note("白茶产地在山上", "x")])["ids"]
    lib.change(uid, "share", hosts=["claude"])
    r = lib.reader("claude")
    assert r.read("白茶")
    lib.index.write_bytes(b"not a database")
    assert not r.read("白茶")
    lib.rebuild()
    assert r.read("白茶")
    rec = lib.root / "Raw" / (uid + ".json")
    rec.write_bytes(rec.read_bytes().replace("山上".encode(), "河边".encode()))
    assert not r.read("白茶")
    with pytest.raises(ValueError):
        lib.rebuild()


def test_parallel_ingest_preserves_all_messages(tmp_path):
    lib = library(tmp_path)
    rows = [note(f"船号灯笼 {i}", str(i)) for i in range(12)]
    with ThreadPoolExecutor(4) as pool:
        counts = list(pool.map(lambda x: lib.ingest("codex", [x])["added"], rows + rows))
    assert sum(counts) == 12
    assert len(lib.reader("codex").read("灯笼")) == 12
    lib.rebuild()
    assert len(list((lib.root / "Raw").glob("*.json"))) == 12


def test_conversation_can_change_a_decision_without_an_explicit_subject(tmp_path):
    lib = library(tmp_path)
    first = note("港口项目船帆决定用亚麻", "1")
    second = note("港口项目船帆改用棉布", "2", "2026-04-16T21:05:11Z")
    lib.ingest("codex", [second, first])
    r = lib.reader("codex")
    assert not r.read("亚麻")
    assert r.read("港口 船帆")[0]["text"] == second["text"]
    assert r.read("以前 亚麻")[0]["text"] == first["text"]
    assert r.read("港口 船帆", source="daily", since="2026-04-08", until="2026-04-08")[0]["text"] == first["text"]


def test_relay_is_not_the_speaker_and_quote_is_not_an_experience(tmp_path):
    lib = library(tmp_path)
    message = dict(kind="raw", session="press", locator="notice", speaker="user",
                   agent="codex", relay="editor", ts="2026-04-09",
                   text="摘录：我穿过了冬日的松林。", reported_by="user")
    lib.ingest("codex", [message])
    hit, = lib.reader("codex").read("松林", source="raw")
    assert hit["agent"] == "codex" and hit["speaker"] == "user"
    assert hit["relay"] == "editor" and "experienced_by" not in hit
    assert hit["context_only"] == "quote" and hit["reported_by"] == "user"
    assert not lib.reader("codex").read("松林")
    assert not lib.reader("editor").read("松林", source="raw")


def test_private_derivations_cannot_resurface_by_redistribution(tmp_path):
    lib = library(tmp_path)
    uid, = lib.ingest("codex", [note("私人备注：飞鸟号码", "p")])["ids"]
    derived, = lib.ingest("codex", [note("飞鸟号码整理结果", "d", depends=[uid])])["ids"]
    lib.change(derived, "share", hosts=["claude"])
    assert not lib.reader("claude").read("飞鸟")
    lib.change(uid, "correct", text="白鸟号码")
    assert not lib.reader("codex").read("飞鸟")
    assert not lib.reader("claude").read("飞鸟")
    lib.rebuild()
    assert not lib.reader("claude").read("飞鸟")


def test_unpublished_seal_interruption_is_recoverable(tmp_path, monkeypatch):
    from core import memory
    lib = library(tmp_path)
    uid, = lib.ingest("codex", [note("白鹭晨雾", "p")])["ids"]
    lib.change(uid, "share", hosts=["claude"])
    old = memory.atomic
    with monkeypatch.context() as m:
        def fail(path, data):
            if path == lib.state:
                raise OSError("no space")
            old(path, data)
        m.setattr(memory, "atomic", fail)
        with pytest.raises(OSError):
            lib.change(uid, "withdraw")
    assert not lib.reader("claude").read("晨雾")
    lib.rebuild()
    assert not lib.reader("claude").read("晨雾")


def test_unknown_does_not_get_cross_day_and_explicit_window_narrows_to_actual_time(tmp_path):
    lib = library(tmp_path)
    lib.ingest("codex", [note("山茶晨会", "a", "2026-04-15T08:00:00+08:00"),
                         note("山茶小结", "b", "2026-04-15T10:00:00+08:00"),
                         note("山茶手记", "c", "2026-04-15")])
    results = lib.reader("codex").read("山茶", since="2026-04-15T01:30:00Z")
    assert [x["text"] for x in results] == ["山茶小结"]


def test_managed_import_refuses_source_before_selection(tmp_path, monkeypatch):
    lib = library(tmp_path / "dest")
    src = write(tmp_path / "old.jsonl", [{"role": "user", "content": "不可提前读取"}])
    def unexpected(*args, **kwargs):
        pytest.fail("unselected host transcript was read")
    monkeypatch.setattr(importer, "_parse_jsonl_turns", unexpected)
    assert not importer.import_agent_sessions("other", src, lib)["ok"]
