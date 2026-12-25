import json
import sys

import pytest

from adapters.cli import main
from core import dream, linker


def run(home, capsys, *args):
    code = main([*args, "--home", str(home)])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_host_checks(tmp_path, capsys, monkeypatch, host):
    home = tmp_path / "memory"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DREAMORY_HOME", raising=False)
    assert linker.link_agent(home, host, user_home=tmp_path)["ok"]
    def check():
        return run(home, capsys, "doctor", "--hosts")[1]["hosts"][host]
    if host == "codex" and sys.version_info < (3, 11):
        assert check()["status"] == "unknown"
        return
    assert check()["status"] == "ok"
    if host == "claude":
        cfg = tmp_path / ".claude/settings.json"
        data = json.loads(cfg.read_text())
        data["hooks"]["SessionStart"] *= 2
        cfg.write_text(json.dumps(data))
        assert "duplicate_hook" in check()["issues"]
    else:
        cfg = tmp_path / ".codex/config.toml"
        cfg.write_text(cfg.read_text().replace(str(home), "unrelated-directory"))
        assert "home_mismatch" in check()["issues"]
    assert "unrelated-directory" not in str(check())


def test_entry_timeline(tmp_path, capsys):
    raw = tmp_path / "dreaming/raw/demo.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text(json.dumps(dict(type="turn", session_id="demo", ts="2026-12-02T10:00:00+08:00",
                                   user="secret123", assistant="sample", turn=1)) + "\n")
    _, hits = run(tmp_path, capsys, "search", "secret123", "--source", "turns")
    ref = hits["results"][0]["source_ref"]
    assert dream.dream_prep("2026-12-02", home=tmp_path)["ok"]
    assert ref in (tmp_path / "dreaming/dream_input/2026-12-02.md").read_text()
    syn = tmp_path / "dreams/SYNTHESIS.md"
    syn.write_text("## 索引\n- **alpha** — test\n## notes\n### alpha\nversion one\n")
    changes = syn.parent / "changes"
    changes.mkdir()
    ops = [dict(op="add", name="alpha", section="notes", body="version one", source="daily")]
    def trace():
        (changes / "2026-12-02.json").write_text(json.dumps({"date": "2026-12-02", "ops": ops}))
        result = run(tmp_path, capsys, "trace", "--entry", "alpha")[1]
        assert "secret123" not in str(result)
        return result["status"]
    assert trace() == "unverified"
    ops[0].update(source_ref=ref, source_kind="quote")
    assert trace() == "linked"
    ops[0]["valid_until"] = "2000-01-01"
    assert trace() == "expired"
    del ops[0]["valid_until"]
    syn.write_text(syn.read_text().replace("version one", "different"))
    assert trace() == "content_changed"
    syn.write_text(syn.read_text().replace("different", "version one"))
    raw.unlink()
    assert trace() == "missing_or_changed"


def test_inconsistent_history_requires_review(tmp_path, capsys):
    changes = tmp_path / "dreams/changes"
    changes.mkdir(parents=True)
    (changes.parent / "SYNTHESIS.md").write_text("## notes\n### alpha\nthird\n")
    ops = [dict(op="add", section="notes", name="alpha", body="first"),
           dict(op="modify", section="notes", name="alpha", old="second", new="third")]
    (changes / "2026-12-02.json").write_text(json.dumps(dict(date="2026-12-02", ops=ops)))
    code, report = run(tmp_path, capsys, "trace", "--entry", "alpha")
    assert code and report["status"] == "history_conflict"
    assert len(report["history"]) == 2 and "third" not in str(report)


def test_source_gate(tmp_path):
    raw = tmp_path / "dreaming/raw/sample.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text(json.dumps(dict(type="turn", ts="2026-11-01T10:00:00+08:00",
                                   session_id="sample", turn=1, user="question", assistant="answer")) + "\n")
    from core.search import RawSearch
    search = RawSearch(tmp_path)
    op = dict(op="add", name="entry", section="notes", reason="demo", body="text",
              source="demo", source_kind="statement", source_ref="0" * 64)
    assert dream._source_errors(tmp_path, [op])
    op["source_ref"] = search.search("answer", source="turns")["results"][0]["source_ref"]
    assert dream._source_errors(tmp_path, [op])
    op["source_kind"] = "inference"
    assert not dream._source_errors(tmp_path, [op])
    op["valid_until"] = "not a date"
    assert dream._source_errors(tmp_path, [op])


def test_preparation_commit_and_trace(tmp_path, capsys):
    date = "2026-12-02"
    raw = tmp_path / "dreaming/raw/demo.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text("\n".join(json.dumps(dict(type="turn", session_id="demo", turn=i,
                                  ts=f"{date}T10:0{i}:00+08:00", user=f"note{i}", assistant="ok"))
                              for i in range(1, 7)))
    dreams = tmp_path / "dreams"
    dreams.mkdir()
    syn = dreams / "SYNTHESIS.md"
    syn.write_text("## 索引\n- **alpha** — test\n## notes\n### alpha\nold\n")
    assert dream.dream_prep(date, home=tmp_path)["level"] == "full"
    packet = (tmp_path / f"dreaming/dream_input/{date}.md").read_text()
    ref = packet.split("来源指针 user=")[1].split()[0]
    stage = tmp_path / "dreaming/dream_staging" / date
    stage.mkdir(parents=True, exist_ok=True)
    (stage / "diary.md").write_text("# " + date)
    (stage / "repair.md").write_text(dream.EMPTY_REPAIR)
    op = dict(op="modify", name="alpha", section="notes", old="old", new="updated",
              reason="test", source="demo", source_ref="0" * 64, source_kind="statement")
    path = stage / "changes.json"
    path.write_text(json.dumps(dict(date=date, ops=[op])))
    assert not dream.dream_commit(date, home=tmp_path)["ok"]
    assert "updated" not in syn.read_text()
    op["source_ref"] = ref
    path.write_text(json.dumps(dict(date=date, ops=[op])))
    assert dream.dream_commit(date, home=tmp_path)["ok"]
    code, report = run(tmp_path, capsys, "trace", "--entry", "alpha")
    assert code == 0 and report["scope"] == "fragment" and report["source"]["turn"] == 1
