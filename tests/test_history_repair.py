import json

import pytest

from core import corrections, dream, search


def test_independent_repair(tmp_path):
    raw = tmp_path / "dreaming/raw/s.jsonl"
    raw.parent.mkdir(parents=True)
    def line(n, text):
        return json.dumps(dict(type="turn", turn=n, session_id="s", user="q",
                               assistant=text, ts="2026-12-25T09:00:00+08:00")) + "\n"
    original = line(1, "progress") + line(2, "injected")
    raw.write_text(original)
    change = dict(first=1, last=2, source_line=10, ts="2026-12-25T09:01:00+08:00",
                  user="actual question", assistant="finalanswer")
    digest = corrections.fingerprint(raw.read_text(), 2)
    with pytest.raises(ValueError):
        corrections.install(raw, 2, "wrong", [change])
    with pytest.raises(ValueError):
        corrections.install(raw, 2, digest, [change, change])
    assert corrections.install(raw, 2, digest, [change])
    assert not corrections.install(raw, 2, digest, [change])
    with pytest.raises(FileExistsError):
        corrections.install(raw, 2, digest, [dict(change, assistant="other")])
    assert raw.read_text() == original
    raw.write_text(original + line(3, "new"))
    assert [r["assistant"] for r in dream._parse_raw_file(raw)["turns"]] == ["finalanswer", "new"]
    results = search.RawSearch(tmp_path)._collect_raw(raw, "raw", None, None, None, None)
    assert [s for _, s in results] == ["actual question", "finalanswer", "q", "new"]
    assert results[1][0]["source_line"] == 10
    assert results[1][0]["corrected_through"] == 2
    hits = search.RawSearch(tmp_path).search("finalanswer", source="raw")
    assert hits["hits"] == 1
    assert search.RawSearch(tmp_path).search("injected", source="raw")["hits"] == 0
    raw.write_text(line(1, "different") + line(2, "injected"))
    assert dream._parse_raw_file(raw)["turns"][0]["assistant"] == "different"
    assert corrections.path_for(raw).exists()


def test_truncated_and_corrupt_sidecar_fall_back(tmp_path):
    raw = tmp_path / "dreaming/raw/sample.jsonl"
    raw.parent.mkdir(parents=True)
    text = json.dumps(dict(type="turn", turn=1, user="q", assistant="a")) + "\n"
    raw.write_text(text)
    target = corrections.path_for(raw)
    target.parent.mkdir()
    for content in ("{", "[]", '{"count":2,"version":1,"sha256":"bad"}'):
        target.write_text(content)
        assert corrections.view(raw, text) == text
        assert raw.read_text() == text
