import json
from adapters.cli import main
from core import corrections


def call(home, capsys, *args):
    code = main([*args, "--home", str(home)])
    return code, json.loads(capsys.readouterr().out)


def seed(home):
    raw = home / "dreaming/raw/private-session.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text(json.dumps(dict(type="turn", session_id="private-session", turn=1,
                                   ts="2026-11-01T10:00:00+08:00", user="private-question",
                                   assistant="sampleanswer")) + "\n")
    return raw


def test_empty_home_is_unknown(tmp_path, capsys):
    h = tmp_path / "absent"
    code, report = call(h, capsys, "doctor")
    assert not h.exists() and report["status"] == "unknown"


def test_doctor_private_read_only(tmp_path, capsys):
    raw = seed(tmp_path)
    target = corrections.path_for(raw)
    target.parent.mkdir()
    target.write_text("not json")
    before = {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}
    code, report = call(tmp_path, capsys, "doctor")
    assert code == 1 and report["checks"]["corrections"]["status"] == "error"
    assert report["checks"]["capture"]["turns"] == 1
    assert "private" not in str(report) and "sampleanswer" not in str(report)
    assert before == {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}


def test_trace_corrected_and_stale(tmp_path, capsys):
    raw = seed(tmp_path)
    _, result = call(tmp_path, capsys, "search", "sampleanswer", "--source", "raw")
    ref = result["results"][0]["source_ref"]
    code, info = call(tmp_path, capsys, "trace", ref)
    assert code == 0 and info["turn"] == 1 and "sampleanswer" not in str(info)
    corrections.install(raw, 1, corrections.fingerprint(raw.read_text(), 1),
                        [dict(first=1, last=1, source_line=9, user="private-question",
                              assistant="correctanswer", ts="2026-11-01T10:02:00+08:00")])
    assert call(tmp_path, capsys, "trace", ref)[0] == 1
    _, updated = call(tmp_path, capsys, "search", "correctanswer", "--source", "raw")
    ref = updated["results"][0]["source_ref"]
    _, info = call(tmp_path, capsys, "trace", ref, "--show-text")
    assert info["source_line"] == 9 and info["text"] == "correctanswer"
    assert "private-question" not in str(info)
    raw.unlink()
    assert call(tmp_path, capsys, "trace", ref)[0] == 1
    assert call(tmp_path, capsys, "trace", "../../other")[0] == 1


def test_invalid_files_and_symlinks(tmp_path, capsys):
    home = tmp_path / "local"
    raw = seed(home)
    other = tmp_path / "outside"
    raw.rename(other)
    raw.symlink_to(other)
    (home / "dreams").mkdir()
    (home / "dreams/SYNTHESIS.md").write_text("# private\n### broken")
    (home / "evolution").mkdir()
    (home / "evolution/ledger.jsonl").write_text("not json")
    code, result = call(home, capsys, "doctor")
    assert code == 1 and "private" not in str(result)
    for name in ("capture", "synthesis", "ledger"):
        assert result["checks"][name]["status"] == "error"


def test_turn_filter_excludes_journal(tmp_path, capsys):
    seed(tmp_path)
    (tmp_path / "dreaming/journal.jsonl").write_text(json.dumps({
        "type": "fact", "text": "sampleanswer", "ts": "2026-11-01T10:00:00+08:00"}) + "\n")
    _, data = call(tmp_path, capsys, "search", "sampleanswer", "--source", "turns")
    assert len(data["results"]) == 1 and data["results"][0]["source_ref"]
