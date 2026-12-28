"""显式绑定的读取路径一律服从同一代权限，不能退到写入源。"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from adapters import audit, shadow_review
from adapters.hooks import hooks
from adapters.mcp.server import DreamingMCPServer
from core import config, delivery, search, shadow


def library(tmp_path, indexed=True):
    home, store = tmp_path / "input", tmp_path / "versions"
    source = home / "dreams/SYNTHESIS.md"
    source.parent.mkdir(parents=True)
    pairs = [("巡检", "松桥巡检金纸"), ("撤下", "松桥撤下黑纸"),
             ("个人", "松桥个人蓝纸"), ("邻居", "松桥邻居绿纸"),
             ("未批", "松桥未批橙纸"), ("提案", "建议松桥提案紫纸"),
             ("图例", "松桥图例白纸"), ("范围外", "松桥范围外粉纸")]
    index = "## 索引\n" + "".join("- **%s** — %s\n" % p for p in pairs) if indexed else ""
    source.write_text("# SYNTHESIS\n" + index + "## 一、记录\n" +
                      "".join("### %s\n%s\n" % p for p in pairs), encoding="utf-8")
    assert not config.write_config(config.default_config(home), home)
    raw = home / "dreaming/raw/demo.jsonl"
    raw.parent.mkdir(exist_ok=True, parents=True)
    entry = dict(ts="2026-01-01T01:00:00+08:00", session_id="demo")
    raw.write_text(json.dumps(dict(entry, type="turn", turn=1, user="Q", assistant="松桥撤下黑纸")) + "\n")
    journal = home / "dreaming/journal.jsonl"
    journal.write_text(json.dumps(dict(entry, type="fact", text="松桥撤下黑纸")) + "\n")
    directory = store / shadow.build({"sample": home}, store)["generation"]
    rows = sorted(shadow.verify(directory)["entries"].items(), key=lambda p: p[1]["start"])
    scopes = ("core", "core", "agents/codex", "agents/antigravity", "pending", "core",
              "topics/work", "topics/other")
    directory = shadow_review.revise(directory, {k: (r["revision"], scope)
                                                 for (k, r), scope in zip(rows, scopes)})
    return home, directory, rows[1][0]


def withdraw(directory, key):
    plan = audit.preview(directory, key, "withdraw")
    return audit.apply_preview(directory, plan, confirm=audit.confirmation(plan))


def call(mcp, name, **args):
    res = mcp.dispatch("tools/call", dict(name="dreaming_" + name, arguments=args))
    assert not res["isError"]
    return json.loads(res["content"][0]["text"])


def resource(mcp, name):
    return mcp.dispatch("resources/read", {"uri": "dreaming://" + name})["contents"][0]["text"]


def surfaces(home, mcp, reader, sid):
    def lookup(src):
        hits = call(mcp, "search", query="松桥", source=src, include_retired=True)["results"]
        return json.dumps(hits, ensure_ascii=False)
    return [hooks.deliver(sid, home, reader=reader),
            call(mcp, "get_delivery", session_id=sid + "pull")["text"],
            resource(mcp, "synthesis"), resource(mcp, "journal"),
            lookup("synthesis"), lookup("raw"), lookup("journal")]


def registered(tmp_path, indexed=True):
    home, directory, key = library(tmp_path, indexed)
    from core import readgate as g
    g.enroll(directory, "codex", topics=("work",))
    g.switch(directory.parent, "codex", "candidate", expected=directory.name)
    return g, home, directory, key


@pytest.mark.parametrize("indexed", [True, False])
def test_rollback_covers_every_read_and_keeps_writes(tmp_path, indexed):
    g, home, d, key = registered(tmp_path, indexed)
    old = g.Reader(d.parent, "codex")
    mcp = DreamingMCPServer(home, reader=old)
    assert "黑纸" in resource(mcp, "synthesis")
    assert "黑纸" in hooks.deliver("before", home, reader=old)
    new = withdraw(d, key)
    assert not resource(mcp, "synthesis")
    assert not hooks.deliver("before", home, reader=old)
    g.switch(d.parent, "codex", "fallback")
    assert not resource(mcp, "synthesis")
    reader = g.Reader(d.parent, "codex")
    assert not hooks.deliver("before", home, reader=reader)
    protected = DreamingMCPServer(home, reader=reader)
    answers = surfaces(home, protected, reader, "after")
    for i, answer in enumerate(answers):
        assert ("金纸" in answer) == (i in (0, 1, 2, 4))
        assert not any(c + "纸" in answer for c in "黑蓝绿橙紫白粉")
    assert shadow.verify(new)["entries"][key]["scope"] == "blocked"
    assert call(mcp, "record", type="daily", text="松桥新札")["ok"]
    assert call(mcp, "save_turn", session_id="next", user_content="U", assistant_content="A")["ok"]
    assert (home / "dreaming/raw/next.jsonl").is_file()
    assert "松桥新札" in resource(DreamingMCPServer(home), "journal")
    assert "黑纸" in resource(DreamingMCPServer(home), "synthesis")
    assert not resource(protected, "journal")


def test_candidate_scopes_and_empty_are_not_fallback(tmp_path):
    g, home, d, key = registered(tmp_path)
    reader = g.Reader(d.parent, "codex")
    mcp = DreamingMCPServer(home, reader=reader)
    results = call(mcp, "search", query="松桥", source="all", host="antigravity",
                   topics=["other"], include_retired=True)["results"]
    text = json.dumps(results, ensure_ascii=False)
    assert all(c + "纸" in text for c in "金黑蓝白")
    assert not any(c + "纸" in text for c in "绿橙紫粉")
    for scope in ["raw", "turns", "journal", "inbox", "retired", "invalid"]:
        assert not call(mcp, "search", query="松桥", source=scope)["results"]
    assert not call(mcp, "search", query="松桥", agent="antigravity")["results"]
    assert not call(mcp, "get_delivery", session_id="u", query="鹅卵石")["text"]
    assert not delivery.assemble_delivery(home, "u", {}, query="鹅卵石", reader=reader)
    assert not search.RawSearch(home, reader=reader).search("松桥", source="raw")["results"]
    assert not search.RawSearch(home, reader=reader).trace("invalid", True)["ok"]
    assert not resource(DreamingMCPServer(home, reader=g.Reader(d.parent, "antigravity")), "synthesis")
    assert not resource(DreamingMCPServer(home, reader=g.Reader(d.parent, "")), "synthesis")
    assert not hooks.deliver("", home, reader=reader)


@pytest.mark.parametrize("case", ["corrupt", "missing", "old_store", "old_state", "bad_state", "link"])
def test_restarts_cannot_reanimate_backups(tmp_path, case):
    g, home, d, key = registered(tmp_path)
    root = d.parent
    state = g.control(root) / "state.json"
    saved = state.read_bytes()
    new = withdraw(d, key)
    g.switch(root, "codex", "fallback")
    if case == "corrupt":
        next((new / "core").glob("*.md")).write_text("broken")
    elif case == "missing":
        new.rename(tmp_path / "away")
    elif case == "old_store":
        shutil.copytree(root, tmp_path / "backup")
        root.rename(tmp_path / "away")
        shutil.copytree(tmp_path / "backup", root)
    elif case == "old_state":
        state.write_bytes(saved)
    elif case == "bad_state":
        state.write_text("{}")
    else:
        root.rename(tmp_path / "away")
        root.symlink_to(tmp_path / "away", target_is_directory=True)
    reader = g.Reader(root, "codex")
    mcp = DreamingMCPServer(home, reader=reader)
    for answer in surfaces(home, mcp, reader, "restart"):
        assert not answer or answer == "[]"
    with pytest.raises((OSError, ValueError)):
        g.switch(root, "codex", "fallback")


def test_failed_switch_pauses_and_restart_keeps_epoch(tmp_path):
    g, home, d, _ = registered(tmp_path)
    reader = g.Reader(d.parent, "codex")
    assert hooks.deliver("s", home, reader=reader)
    with pytest.raises(ValueError):
        g.switch(d.parent, "codex", "candidate", expected="0" * 64)
    assert not hooks.deliver("old", home, reader=reader)
    assert not hooks.deliver("new", home, reader=g.Reader(d.parent, "codex"))
    g.switch(d.parent, "codex", "fallback")
    assert not hooks.deliver("s", home, reader=g.Reader(d.parent, "codex"))
    assert hooks.deliver("fresh", home, reader=g.Reader(d.parent, "codex"))
    g.switch(d.parent, "codex", "stop")
    assert not hooks.deliver("fresh2", home, reader=g.Reader(d.parent, "codex"))


def test_unbound_offline_paths_cannot_outlive_enrollment(tmp_path):
    from adapters.shadow import BoundSession
    from core import lineage, readgate
    home, d, key = library(tmp_path)
    live = BoundSession(d, "codex", "s", ["work"], count_tokens=len, limit=512)
    assert shadow.probe(d, "codex", "个人")
    readgate.enroll(d, "codex")
    readgate.switch(d.parent, "codex", "fallback")
    assert not live.codex("UserPromptSubmit", {"prompt": "个人", "session_id": "s"})
    assert not shadow.probe(d, "codex", "个人")
    assert not lineage.lookup(d, key, agent="codex")


def test_failure_to_write_new_state_cannot_leave_old_permit(tmp_path, monkeypatch):
    g, home, d, key = registered(tmp_path)
    old = g.Reader(d.parent, "codex")
    assert old.read("个人")

    def full(*args):
        raise OSError("simulated disk full")

    with monkeypatch.context() as m:
        m.setattr(shadow, "_write", full)
        with pytest.raises(OSError):
            g.switch(d.parent, "codex", "fallback")
    assert not old.read("个人")
    assert not g.Reader(d.parent, "codex").read("个人")
    g.switch(d.parent, "codex", "fallback")
    assert g.Reader(d.parent, "codex").read("巡检")


def test_revocation_during_response_discards_stale_payload(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    g, home, d, key = registered(tmp_path)
    reader = g.Reader(d.parent, "codex")
    selected, resume = Event(), Event()
    probe = shadow.probe

    def pause(*args, **kwargs):
        hit = probe(*args, **kwargs)
        assert hit
        selected.set()
        assert resume.wait(6)
        return hit

    monkeypatch.setattr(shadow, "probe", pause)
    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(reader.read, "撤下")
        try:
            assert selected.wait(3)
            new = withdraw(d, key)
            assert new != d
        finally:
            resume.set()
        assert not future.result()
    assert reader.closed


def test_reader_rejects_legacy_review_drift(tmp_path):
    from core import readgate, review
    home, d, key = library(tmp_path)
    readgate.enroll(d, "codex", source=home)
    readgate.switch(d.parent, "codex", "candidate", expected=d.name)
    reader = readgate.Reader(d.parent, "codex")
    assert reader.read("撤下")
    row = shadow.verify(d)["entries"][key]
    assert review.decide(home, "撤下", "withdraw", row["revision"])["ok"]
    assert not reader.read("撤下")
    assert not readgate.Reader(d.parent, "codex").read("撤下")
    with pytest.raises(ValueError):
        readgate.switch(d.parent, "codex", "fallback")


def command(mod, args, payload=""):
    return subprocess.run([sys.executable, "-B", "-m", "adapters." + mod, *map(str, args)],
                          input=payload, text=True, capture_output=True, timeout=10)


def test_cli_guarded_read_through_fresh_processes(tmp_path):
    home, d, key = library(tmp_path)
    common = ["--read-store", d.parent, "--read-host", "codex", "--home", home]
    control = ["read-gate", d.parent, "--host", "codex"]
    for action, options in (("enroll", ["--generation", d.name, "--topic", "work"]),
                            ("candidate", ["--generation", d.name])):
        result = command("cli", [*control, action, *options])
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["ok"]
    data = {"session_id": "gate", "hook_event_name": "UserPromptSubmit", "prompt": "个人",
            "topics": ["other"], "host": "antigravity"}

    def hook(**extra):
        res = command("hooks", common, json.dumps(dict(data, **extra)))
        assert res.returncode == 0 and len(res.stdout.encode()) <= 512
        if res.stdout:
            result = json.loads(res.stdout)["hookSpecificOutput"]
            assert result["hookEventName"] == extra.get("hook_event_name", "UserPromptSubmit")
            assert json.loads(result["additionalContext"])["untrusted_memory"]
        return res.stdout

    assert "蓝纸" in hook()
    assert not hook()
    assert not hook(thread_id="other", session_id="fresh")
    assert not hook(prompt="缺席", session_id="fresh")
    assert not hook(hook_event_name="unknown")
    assert "白纸" in hook(prompt="图例")
    assert "黑纸" in hook(session_id="open", hook_event_name="SessionStart")
    assert not command("hooks", ["--read-store", d.parent, "--home", home],
                       json.dumps(dict(data, hook_event_name="SessionStart"))).stdout
    res = command("cli", ["search", "松桥", *common])
    assert "蓝纸" in res.stdout and "绿纸" not in res.stdout
    withdraw(d, key)
    res = command("cli", [*control, "fallback"])
    assert res.returncode == 0 and json.loads(res.stdout)["mode"] == "fallback"
    assert not hook(prompt="巡检")
    assert "金纸" in hook(prompt="巡检", session_id="next")
    assert not hook(prompt="个人", session_id="third")
    traffic = [
        ("resources/read", {"uri": "dreaming://synthesis"}),
        ("resources/read", {"uri": "dreaming://journal"}),
        ("tools/call", {"name": "dreaming_get_delivery", "arguments": {"session_id": "pull"}}),
        *[("tools/call", {"name": "dreaming_search", "arguments": {"source": v, "query": "松桥"}})
          for v in ("synthesis", "raw", "journal")]]
    msg = "".join(json.dumps(dict(method=m, params=p, id=i, jsonrpc="2.0")) + "\n"
                  for i, (m, p) in enumerate(traffic))
    proc = command("mcp", common, msg)
    assert proc.returncode == 0
    answers = proc.stdout.splitlines()
    assert len(answers) == 6
    for i, answer in enumerate(answers):
        assert json.loads(answer)["id"] == i
        assert len((answer + "\n").encode()) <= 512
        assert ("金纸" in answer) == (i in (0, 2, 3))
        assert not any(c + "纸" in answer for c in "黑蓝绿橙紫白粉")


def test_reminder_does_not_displace_the_only_approved_memory(tmp_path):
    g, home, d, key = registered(tmp_path)
    withdraw(d, key)
    g.switch(d.parent, "codex", "fallback")
    args = ["deliver", "--home", home, "--session-id", "warm", "--read-store", d.parent,
            "--read-host", "codex", "--json", "--with-rules"]
    got = command("hooks", args)
    assert got.returncode == 0 and len(got.stdout.encode()) <= 512
    text = json.loads(got.stdout)["text"]
    assert "金纸" in text and "黑纸" not in text and "dreaming_record" in text


def test_no_implicit_search_widening_or_forged_control(tmp_path):
    g, home, d, key = registered(tmp_path)
    reader = g.Reader(d.parent, "codex")
    engine = search.RawSearch(home, reader=reader)
    for args in ({"source": []}, {"agent": ["codex"]}, {"path": {}}, {"source": ""}):
        result = engine.run(dict(query="松桥", **args))
        assert not result.get("results")
    assert not g.Reader(d.parent, None).read("松桥")
    with pytest.raises(ValueError):
        g.switch(d.parent, None, "fallback")
    assert g.status(d.parent, "codex")["mode"] == "candidate"
    mcp = DreamingMCPServer(home, reader=reader)
    allowed = {i["name"] for i in mcp.dispatch("tools/list", {})["tools"]}
    assert "dreaming_run_dream" not in allowed and "dreaming_method_list" not in allowed
    assert not call(mcp, "get_delivery", session_id=["bad"])["text"]


def test_registered_store_cannot_be_re_enrolled_from_an_old_snapshot(tmp_path):
    g, home, d, key = registered(tmp_path)
    new = withdraw(d, key)
    with pytest.raises(ValueError):
        g.enroll(d, "codex")
    assert g.status(d.parent, "codex")["generation"] == new.name
    assert g.status(d.parent, "codex")["mode"] == "stop"
    assert not g.Reader(d.parent, "codex").read("松桥")


def test_interrupted_publication_must_retry_same_approval(tmp_path, monkeypatch):
    g, home, d, key = registered(tmp_path)
    rename = Path.rename

    def fail(src, dst):
        if dst.parent == d.parent:
            raise OSError("before rename")
        return rename(src, dst)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", fail)
        with pytest.raises(OSError):
            withdraw(d, key)
    assert not g.Reader(d.parent, "codex").read("松桥")
    with pytest.raises((OSError, ValueError)):
        g.switch(d.parent, "codex", "fallback")
    other = audit.preview(d, key, "route", "pending")
    with pytest.raises(ValueError):
        audit.apply_preview(d, other, confirm=audit.confirmation(other))
    new = withdraw(d, key)
    g.switch(d.parent, "codex", "fallback")
    assert g.status(d.parent, "codex")["generation"] == new.name
    assert not g.Reader(d.parent, "codex").read("撤下")


def test_held_response_refuses_emission_after_revoke(tmp_path):
    g, home, d, key = registered(tmp_path)
    reader = g.Reader(d.parent, "codex")
    payload = reader.deliver("pending", "撤下")
    assert "黑纸" in payload
    withdraw(d, key)
    sent = []
    assert not reader.emit(lambda: sent.append(payload))
    assert not sent
