"""启动器停读和写入分工的回归。所有输入与落点均来自临时目录。"""
import json
import shutil
import subprocess

import pytest

from adapters.mcp.server import DreamingMCPServer
from core import readgate as gate, shadow
from test_read_gate import call, command, library, registered


@pytest.mark.parametrize("defect", ["missing_parent", "altered_parent", "foreign_root", "missing_tip", "damaged_tip"])
def test_incomplete_chain_stops_read_and_late_emission(tmp_path, defect):
    g, home, d, key = registered(tmp_path)
    parent = d.parent / shadow.verify(d)["parent"]
    reader = gate.Reader(d.parent, "codex")
    packet = reader.deliver("queued", "个人")
    assert packet
    if defect == "missing_parent":
        parent.rename(tmp_path / "away")
    elif defect == "altered_parent":
        (parent / "archive/sample/dreams/SYNTHESIS.md").write_text("alteration")
    elif defect == "foreign_root":
        extra = tmp_path / "other"
        (home / "dreams/SYNTHESIS.md").write_text("## 记录\n### 另一组\n无关记录\n")
        other = extra / shadow.build({"sample": home}, extra)["generation"]
        shutil.copytree(other, d.parent / other.name)
    elif defect == "missing_tip":
        d.rename(tmp_path / "away")
    else:
        (d / "archive/sample/dreams/SYNTHESIS.md").write_text("alteration")
    sent = []
    assert not reader.emit(lambda: sent.append(packet))
    assert not sent and not gate.Reader(d.parent, "codex").read("个人")
    assert not (gate.control(d.parent) / "active").exists()


def test_source_change_requires_deliberate_new_snapshot_and_no_resurrection(tmp_path):
    from core import review
    home, d, key = library(tmp_path)
    store = d.parent
    gate.enroll(d, "codex", source=home)
    gate.switch(store, "codex", "candidate", expected=d.name)
    reader = gate.Reader(store, "codex")
    assert reader.read("撤下")
    source = home / "dreams/SYNTHESIS.md"
    prior = source.read_bytes()
    source.write_bytes(prior + b"\n")
    assert not reader.read("撤下")
    source.write_bytes(prior)
    assert not gate.Reader(store, "codex").read("撤下")
    assert gate.status(store, "codex")["mode"] == "stop"
    before = shadow.verify(d)
    assert review.decide(home, "撤下", "withdraw", before["entries"][key]["revision"])["ok"]
    with pytest.raises(ValueError):
        gate.switch(store, "codex", "candidate", expected=d.name, refresh_source=True)
    routes = {k: (r["revision"], "core") for k, r in before["entries"].items() if r["scope"] == "core"}
    stage = shadow.build({"sample": home}, store, previous=d, routes=routes)
    child = store / stage["generation"]
    with pytest.raises(ValueError):
        gate.switch(store, "codex", "fallback", refresh_source=True)
    with pytest.raises(ValueError):
        gate.switch(store, "codex", "candidate", expected=d.name, refresh_source=True)
    assert not gate.Reader(store, "codex").read("巡检")
    args = ["read-gate", store, "candidate", "--host", "codex", "--generation", child.name, "--refresh-source"]
    result = command("cli", args)
    assert result.returncode == 0 and json.loads(result.stdout)["mode"] == "candidate"
    fresh = gate.Reader(store, "codex")
    assert fresh.read("巡检") and not fresh.read("撤下")
    assert not reader.read("巡检")


def test_lost_session_receipt_is_not_a_fresh_session(tmp_path):
    _, _, d, _ = registered(tmp_path)
    assert gate.Reader(d.parent, "codex").deliver("resumed", "巡检")
    gate.switch(d.parent, "codex", "fallback")
    (gate.control(d.parent) / "sessions" / shadow._hash(b"resumed")).unlink()
    assert not gate.Reader(d.parent, "codex").deliver("resumed", "撤下")


def test_opt_in_reminder_survives_empty_hits_and_respects_stopped_state(tmp_path):
    g, home, d, key = registered(tmp_path)
    args = ["--home", home, "--read-store", d.parent, "--read-host", "codex",
            "--event", "UserPromptSubmit", "--with-rules"]
    def send(text, sid="one"):
        p = command("hooks", args, json.dumps({"prompt": text, "session_id": sid}))
        assert p.returncode == 0 and len(p.stdout.encode()) <= 512
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout else ""
    assert "dreaming_record" in send("无关词")
    assert "蓝纸" in send("个人")
    assert "蓝纸" not in send("个人")
    assert not send("个人", "  ")
    gate.switch(d.parent, "codex", "fallback")
    assert not send("巡检")
    assert "dreaming_record" in send("巡检", "two")
    gate.switch(d.parent, "codex", "stop")
    assert not send("巡检", "three")


def test_codex_manual_journal_writes_only_use_bound_old_program(tmp_path, monkeypatch):
    g, home, d, key = registered(tmp_path)
    program = tmp_path / "old writer"
    mcp = DreamingMCPServer(home, reader=g.Reader(d.parent, "codex"), legacy_writer=program)
    instructions = mcp.dispatch("initialize", {})["instructions"]
    assert "dreaming_save_turn" not in instructions and "Stop" in instructions
    assert "dreaming_save_turn" in DreamingMCPServer(tmp_path / "plain").dispatch("initialize", {})["instructions"]
    before = shadow._tree(home)
    journal = []
    def invoke(args, **kw):
        assert args == [str(program), "--home", str(home)]
        assert not kw.get("shell") and kw["timeout"] > 0
        assert kw["env"]["PYTHONDONTWRITEBYTECODE"] == "1" and "PYTHONPATH" not in kw["env"]
        entry = json.loads(kw["input"])
        assert entry["method"] == "tools/call" and entry["params"]["name"] == "dreaming_record"
        journal.append(entry["params"]["arguments"])
        response = {"ok": True, "type": "daily", "recorded": "2026-12-20T00:00:00Z", "unverified": "discard"}
        reply = {"jsonrpc": "2.0", "id": entry["id"], "result": mcp._reply(response)}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(reply))
    monkeypatch.setattr(subprocess, "run", invoke)
    gate.switch(d.parent, "codex", "stop")
    result = call(mcp, "record", text="模拟手记", type="daily", agent="other", session_id="s")
    assert result["ok"] and "unverified" not in result
    assert len(journal) == 1 and journal[0]["agent"] == "codex"
    assert journal[0]["session_id"] == "s"
    assert shadow._tree(home) == before
    names = {t["name"] for t in mcp.dispatch("tools/list", {})["tools"]}
    assert names == {"dreaming_search", "dreaming_get_delivery", "dreaming_record"}


def test_ambiguous_legacy_write_returns_no_false_success_or_automatic_retry(tmp_path, monkeypatch):
    g, home, d, key = registered(tmp_path)
    old = tmp_path / "writer"
    with pytest.raises(ValueError):
        DreamingMCPServer(home, legacy_writer=old)
    mcp = DreamingMCPServer(home, reader=g.Reader(d.parent, "codex"), legacy_writer=old)
    before, calls = shadow._tree(home), []
    def timeout(*args, **kwargs):
        calls.append(1)
        raise subprocess.TimeoutExpired("private command", 1)
    monkeypatch.setattr(subprocess, "run", timeout)
    params = dict(name="dreaming_record", arguments=dict(type="daily", text="text"))
    result = mcp.dispatch("tools/call", params)
    assert result["isError"] and "private command" not in str(result)
    assert len(calls) == 1 and shadow._tree(home) == before


def test_protected_reads_never_initialize_or_write_legacy_home(tmp_path):
    from core import config
    g, home, d, key = registered(tmp_path)
    config.config_path(home).unlink()
    before = shadow._tree(home)
    reader = gate.Reader(d.parent, "codex")
    mcp = DreamingMCPServer(home, reader=reader)
    assert call(mcp, "search", query="巡检")["results"]
    assert call(mcp, "get_delivery", session_id="clean")["delivered"]
    assert not config.config_path(home).exists()
    assert shadow._tree(home) == before


def test_protected_mcp_does_not_charge_twice_for_the_same_passage(tmp_path):
    from adapters import shadow_review
    home, store = tmp_path / "home", tmp_path / "store"
    syn = home / "dreams/SYNTHESIS.md"
    syn.parent.mkdir(parents=True)
    title = "水岸颜料库存"
    text = "水岸颜料库存按蓝色标签盘点，每个架子放四箱。"
    syn.write_text(f"## 记录\n### {title}\n{text}\n", encoding="utf-8")
    base = store / shadow.build({"s": home}, store)["generation"]
    key, row = next(iter(shadow.verify(base)["entries"].items()))
    latest = shadow_review.revise(base, {key: (row["revision"], "core")})
    gate.enroll(latest, "codex", source=home)
    gate.switch(store, "codex", "candidate", expected=latest.name)
    mcp = DreamingMCPServer(home, reader=gate.Reader(store, "codex"))
    packet = mcp._handle_message(dict(method="tools/call", id=35, jsonrpc="2.0",
                                     params=dict(name="dreaming_search", arguments=dict(query=title))))
    wire = json.dumps(packet, ensure_ascii=False) + "\n"
    value = json.loads(packet["result"]["content"][0]["text"])
    assert len(wire.encode()) <= 512 and wire.count(text) == 1
    assert value["returned"] == 1 and not value["truncated"]
    assert value["results"][0]["id"] == key and value["results"][0]["text"] == text


@pytest.mark.parametrize("kind", ["raw", "journal", "offsets"])
def test_legacy_prefix_is_checked_while_new_capture_is_allowed(tmp_path, kind):
    home, latest, key = library(tmp_path)
    store = latest.parent
    offsets = home / "dreaming/codex_capture_offsets.json"
    offsets.write_text("{}")
    doc = shadow.verify(latest)
    routes = {k: (r["revision"], "core") for k, r in doc["entries"].items() if r["scope"] == "core"}
    generated = shadow.build({"sample": home}, store, previous=latest, routes=routes)
    d = store / generated["generation"]
    gate.enroll(d, "codex", source=home)
    gate.switch(store, "codex", "candidate", expected=d.name)
    r = gate.Reader(store, "codex")
    assert r.read("巡检")
    archive = home / ("dreaming/raw/demo.jsonl" if kind == "raw" else "dreaming/journal.jsonl")
    old = archive.read_bytes()
    with archive.open("ab") as stream:
        stream.write(b'{"type": "turn", "turn": 2}\\n')
    assert r.read("巡检")
    if kind == "offsets":
        offsets.write_text('{"other": 1}')
    else:
        archive.write_bytes(archive.read_bytes().replace(b"demo", b"edit", 1))
        assert archive.read_bytes()[:len(old)] != old
    assert not r.read("巡检")
    assert not gate.Reader(store, "codex").read("巡检")
    assert not (gate.control(store) / "active").exists()


def test_after_a_legacy_night_retain_local_withdrawal_and_history(tmp_path):
    from adapters import history
    from test_archived_history import transcript
    from test_read_gate import withdraw
    from core import review

    home, origin, key = library(tmp_path)
    raw = home / "raw/codex/example.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text(json.dumps(dict(type="turn", session_id="example", turn=1,
                                   user="first", assistant="answer")) + "\n")
    copy = shutil.copytree(home, tmp_path / "copy")
    history.prepare(copy, copy / "raw/codex/example.jsonl", transcript(tmp_path / "transcript"))
    store = tmp_path / "gate"
    granted = {k: (r["revision"], "core") for k, r in shadow.verify(origin)["entries"].items()
               if r["scope"] == "core"}
    live = store / shadow.build({"sample": copy}, store, routes=granted)["generation"]
    gate.enroll(live, "codex", source=home)
    gate.switch(store, "codex", "candidate", expected=live.name)
    old = gate.Reader(store, "codex")
    assert old.read("撤下")
    withdrawn = withdraw(live, key)
    gate.switch(store, "codex", "fallback")
    assert gate.Reader(store, "codex").read("巡检")
    syn = home / "dreams/SYNTHESIS.md"
    with syn.open("a") as f:
        f.write("### 下周计划\n新加的纸片\n")
    assert not gate.Reader(store, "codex").read("巡检")
    before = shadow._tree(home)
    args = ["read-gate", store, "stage", "--host", "codex", "--generation"]
    assert command("cli", [*args, live.name]).returncode != 0
    run = command("cli", [*args, withdrawn.name])
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report["ok"] and report["mode"] == "stop" and report["entry_delta"]["added"] == 1
    new = store / report["generation"]
    assert not gate.Reader(store, "codex").read("巡检")
    doc = shadow.verify(new)
    assert doc["parent"] == withdrawn.name and doc["stats"]["sample"]["history_turns"] == 3
    assert doc["entries"][key]["scope"] == "blocked"
    assert shadow._tree(home) == before
    with pytest.raises(ValueError):
        gate.switch(store, "codex", "fallback")
    gate.switch(store, "codex", "candidate", expected=new.name, refresh_source=True)
    reader = gate.Reader(store, "codex")
    assert reader.read("巡检") and not reader.read("下周计划") and not reader.read("撤下")
    assert not old.read("巡检")
    # 正式账本和隔离账本都追加了不同决定，不能覆盖任一边或擅自合并。
    target = review.status(home, syn.read_text(), "巡检")
    assert review.decide(home, "巡检", "withdraw", target["revision"])["ok"]
    saved = shadow._tree(home)
    assert command("cli", [*args, new.name]).returncode != 0
    assert shadow._tree(home) == saved and shadow.verify(new) == doc
    assert not gate.Reader(store, "codex").read("巡检")


def test_restage_does_not_accept_a_changed_raw_prefix(tmp_path):
    home, live, key = library(tmp_path)
    store = live.parent
    gate.enroll(live, "codex", source=home)
    gate.switch(store, "codex", "candidate", expected=live.name)
    raw = home / "dreaming/raw/demo.jsonl"
    raw.write_bytes(raw.read_bytes().replace(b"demo", b"edit"))
    args = ["read-gate", store, "stage", "--host", "codex", "--generation", live.name]
    assert command("cli", args).returncode != 0
    assert not (gate.control(store) / "active").exists()
    assert not gate.Reader(store, "codex").read("巡检")


@pytest.mark.parametrize("request_id,uri", [
    ("长" * 200, "dreaming://synthesis"), (7, "unrecognized" * 100), (["unexpected"], "dreaming://journal")])
def test_oversize_and_invalid_rpc_fields_do_not_echo_or_overrun(tmp_path, request_id, uri):
    g, home, d, _ = registered(tmp_path)
    mcp = DreamingMCPServer(home, reader=g.Reader(d.parent, "codex"))
    result = mcp._handle_message(dict(method="resources/read", params={"uri": uri}, id=request_id))
    text = json.dumps(result, ensure_ascii=False)
    assert "error" in result and len(text.encode()) + 1 <= 512 and "unrecognized" not in text
    assert not mcp._reader.closed
