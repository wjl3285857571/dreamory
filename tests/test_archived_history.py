"""补录只在隔离历史视图内生效，不能覆盖原始记录、跳过旧订正或授予权限。"""
import json

import pytest

from core import shadow
from test_shadow import source


def data(tmp_path):
    home = source(tmp_path / "copy")
    raw = home / "raw/codex/example.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text("".join(json.dumps(dict(session_id="example", turn=i+1, type="turn", user=q,
                                            assistant=a)) + "\n"
                           for i, (q, a) in enumerate([("first", "answer"), ("old", "progress")])))
    return home, raw


def transcript(path):
    lines = [dict(type="session_meta", payload=dict(id="example", source="desktop"))]

    def event(kind, i, **k):
        lines.append(dict(type="event_msg", payload=dict(type=kind, turn_id=str(i), **k)))

    def message(role, text, phase=None):
        lines.append(dict(type="response_item", timestamp="2026-12-25T03:01:00Z",
                          payload=dict(type="message", role=role, phase=phase,
                                       content=[dict(type="input_text" if role == "user" else "output_text", text=text)])))
    event("task_started", 1)
    message("user", "first")
    message("assistant", "comment", "commentary")
    message("assistant", "answer", "final_answer")
    event("task_complete", 1, last_agent_message="answer")
    event("task_started", 2)
    message("user", "aborted")
    event("turn_aborted", 2)
    event("task_started", 3)
    message("user", "<environment_context>machine</environment_context>")
    message("user", "real")
    message("assistant", "progress")
    message("user", "more")
    message("assistant", "final", "final_answer")
    event("task_complete", 3, last_agent_message="final")
    event("task_started", 4)
    message("user", "first")
    message("assistant", "answer", "final_answer")
    event("task_complete", 4, last_agent_message="answer")
    event("task_started", 5)
    message("user", "not yet")
    path.write_text("".join(json.dumps(row) + "\n" for row in lines))
    return path


def test_global_archive_and_offsets_are_backed_up_without_visibility(tmp_path):
    home, raw = data(tmp_path)
    offset = home / "dreaming/codex_capture_offsets.json"
    offset.parent.mkdir()
    offset.write_text("{}")
    out = tmp_path / "backup"
    result = shadow.build({"global": home}, out)
    d = out / result["generation"]
    for p in (raw, offset):
        copied = d / "archive/global" / p.relative_to(home)
        assert copied.is_file() and copied.read_bytes() == p.read_bytes()
    assert result["sources"]["global"]["global_raw"] == 2
    assert not shadow.probe(d, "codex", "first")


def test_history_is_occurrence_bound_and_idempotent(tmp_path):
    from adapters import history
    home, raw = data(tmp_path)
    src = transcript(tmp_path / "source.jsonl")
    before = raw.read_bytes()
    result = history.prepare(home, raw, src)
    assert result["completed"] == 3 and result["reused"] == 1 and result["backfilled"] == 2
    assert result["unpaired_old"] == 1 and result["aborted"] == 1 and result["incomplete"] == 1
    assert result == history.prepare(home, raw, src)
    assert "progress" not in str(result) and "first" not in str(result)
    assert raw.read_bytes() == before
    view = history.verify(home, next((home / "dreaming/history").glob("*.json")))
    assert [(r["user"], r["assistant"]) for r in view] == [
        ("first", "answer"), ("real\n\nmore", "final"), ("first", "answer")]
    out = tmp_path / "store"
    first = shadow.build({"global": home}, out)
    d = out / first["generation"]
    assert first["sources"]["global"]["history_turns"] == 3
    assert not shadow.probe(d, "codex", "real")
    assert len(list((d / "archive/global/dreaming/history").glob("*.json"))) == 1
    with raw.open("a") as f:
        f.write(json.dumps(dict(type="turn", turn=3, session_id="example", user="q", assistant="a")) + "\n")
    subsequent = shadow.build({"global": home}, out, previous=d)
    assert subsequent["delta"]["appended_records"] == 1
    raw.write_bytes(raw.read_bytes().replace(b"progress", b"tampered"))
    with pytest.raises(ValueError):
        shadow.build({"global": home}, out, previous=d)


@pytest.mark.parametrize("case", ["wrong_actor", "wrong_id", "wrong_final", "bad_json", "duplicate",
                                  "wrong_turn", "linked", "nonlocal", "changed", "truncated"])
def test_reject_ambiguous_or_changed_input(tmp_path, case):
    from adapters import history
    home, raw = data(tmp_path)
    src = transcript(tmp_path / "source.jsonl")
    lines = src.read_text().splitlines()
    if case == "wrong_actor":
        lines[0] = lines[0].replace("desktop", "worker")
    if case == "wrong_id":
        lines[0] = lines[0].replace("example", "somebody")
    if case == "wrong_final":
        lines[5] = lines[5].replace("answer", "different")
    if case == "bad_json":
        lines[3] = "{"
    if case == "duplicate":
        lines.insert(5, lines[4])
    if case == "wrong_turn":
        lines[5] = lines[5].replace('"1"', '"2"')
    if case == "nonlocal":
        raw = tmp_path / "elsewhere.jsonl"
        raw.write_text("{}\n")
    if case == "changed":
        history.prepare(home, raw, src)
        lines[2] = lines[2].replace("first", "changed")
    src.write_text("\n".join(lines) + ("" if case == "truncated" else "\n"))
    if case == "linked":
        alias = tmp_path / "link"
        alias.symlink_to(src)
        src = alias
    with pytest.raises((ValueError, FileExistsError)):
        history.prepare(home, raw, src)


def test_sealed_history_rejects_removed_sidecar(tmp_path):
    from adapters import history
    home, raw = data(tmp_path)
    history.prepare(home, raw, transcript(tmp_path / "source.jsonl"))
    out = tmp_path / "out"
    parent = out / shadow.build({"global": home}, out)["generation"]
    next((home / "dreaming/history").glob("*.json")).unlink()
    with pytest.raises(ValueError):
        shadow.build({"global": home}, out, previous=parent)
