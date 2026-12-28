"""Write through a compacted pointer, never through an unverified receipt."""
import json

import pytest

from adapters import nightly
from core import capacity, dream, provenance, review, search
from test_nightly_protocol import SYN

DATE = "2026-12-02"
NAME = "样例"


def install(root, *, body="短语甲 今天", old=False):
    folder = root / "dreams"
    folder.mkdir()
    data = {dream.SYNTHESIS_FILENAME: SYN.replace("正文", body).encode()}
    receipt = capacity._save(root, data)
    ptr = capacity._pointer(receipt)
    syn = folder / "SYNTHESIS.md"
    syn.write_text(SYN.replace("正文", ptr), encoding="utf-8")
    if old:
        d = folder / "changes"
        d.mkdir()
        prior = {"op": "add", "section": "一、记录", "name": NAME, "body": body}
        (d / "2026-12-01.json").write_text(json.dumps(dict(date="2026-12-01", ops=[prior])))
    return syn, receipt


def stage(root, **overrides):
    s = root / "dreaming/dream_staging" / DATE
    s.mkdir(parents=True)
    (s / "diary.md").write_text("# " + DATE)
    (s / "repair.md").write_text(dream.EMPTY_REPAIR)
    op = dict(op="modify", name=NAME, section="一、记录", old="短语甲", new="词语乙",
              source="fixture", reason="revised")
    op.update(overrides)
    (s / "changes.json").write_text(json.dumps({"date": DATE, "ops": [op]}))
    return s


def test_write_through_and_withdraw(tmp_path):
    p, receipt = install(tmp_path, old=True)
    assert provenance.trace_entry(tmp_path, NAME)["status"] == "unverified"
    stage(tmp_path)
    assert nightly.commit(tmp_path, DATE)["ok"]
    text = p.read_text(encoding="utf-8")
    assert "词语乙" not in text and capacity._pointer(receipt) not in text
    assert capacity.original(tmp_path, receipt, NAME) == "短语甲 今天"
    assert capacity.expand(tmp_path, NAME, next(capacity._sections(text))[1]) == "词语乙 今天"
    engine = search.RawSearch(tmp_path)
    assert engine.search("词语乙", source="synthesis")["hits"] == 1
    assert engine.search("短语甲", source="synthesis")["hits"] == 0
    assert provenance.trace_entry(tmp_path, NAME)["status"] == "unverified"
    row = review.status(tmp_path, text, NAME)
    assert review.decide(tmp_path, NAME, "withdraw", row["revision"])["ok"]
    assert engine.search("词语乙", source="synthesis")["hits"] == 0


def test_archived_expiry(tmp_path):
    p, _ = install(tmp_path)
    stage(tmp_path, valid_until="2000-01-01")
    assert nightly.commit(tmp_path, DATE)["ok"]
    assert review.status(tmp_path, p.read_text(encoding="utf-8"), NAME)["state"] == "expired"
    assert not search.RawSearch(tmp_path).search("词语乙", source="synthesis")["hits"]


@pytest.mark.parametrize("fault", ["corrupt", "wrong", "duplicate", "heading", "withdraw", "diary", "internal"])
def test_no_unsafe_edits(tmp_path, fault):
    p, receipt = install(tmp_path, body="短语甲" * (2 if fault == "duplicate" else 1))
    before = p.read_bytes()
    old = "不匹配" if fault == "wrong" else "短语甲"
    s = stage(tmp_path, old=old, new="a\n### extra\n" if fault == "heading" else "词语乙")
    root = tmp_path / "dreaming/capacity"
    if fault == "corrupt":
        (root / receipt / "SYNTHESIS.md").write_text("tampered")
    if fault == "withdraw":
        r = review.status(tmp_path, before.decode(), NAME)
        review.decide(tmp_path, NAME, "withdraw", r["revision"])
    if fault == "diary":
        (s / "diary.md").write_text("bad")
    if fault == "internal":
        data = json.loads((s / "changes.json").read_text())
        data["_retired_staged"] = {"text": "invalid"}
        (s / "changes.json").write_text(json.dumps(data))
    assert not nightly.commit(tmp_path, DATE)["ok"]
    assert p.read_bytes() == before
    assert len(list(root.iterdir())) == 1
    assert not (tmp_path / "dreams/RETIRED.md").exists()


def test_demote_preserves_search(tmp_path):
    p, _ = install(tmp_path)
    stage(tmp_path, op="demote")
    assert nightly.commit(tmp_path, DATE)["ok"]
    assert dream.DEMOTE_MARK in p.read_text(encoding="utf-8")
    assert search.RawSearch(tmp_path).search("短语甲", source="synthesis")["hits"] == 1


def test_night_interrupted_after_diary_no_partial_publish(tmp_path, monkeypatch):
    import shutil
    from core import shadow
    home = tmp_path / "base"
    home.mkdir()
    install(home)
    products = stage(home)
    dest = tmp_path / "versions"
    parent = dest / shadow.build({"s": home}, dest)["generation"]
    original = shutil.move
    moved = []

    def interrupted(src, dst, *args, **kwargs):
        result = original(src, dst, *args, **kwargs)
        moved.append(dst)
        if len(moved) == 1:
            raise OSError("power-loss fixture")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "move", interrupted)
        failed = nightly.replay(parent, "s", DATE, products)
        assert failed["ok"] is False and failed["generation"] == parent.name
    assert len(moved) == 1 and moved[0].endswith(DATE + ".md")
    assert (products / "diary.md").is_file()
    assert not (parent / "archive/s/dreams" / (DATE + ".md")).exists()
    assert not (home / "dreams" / (DATE + ".md")).exists()
    assert [p for p in dest.iterdir() if p.is_dir()] == [parent]
    result = nightly.replay(parent, "s", DATE, products)
    assert result["ok"] and result["generation"] != parent.name
    working = dest / result["generation"] / "archive/s/dreams"
    assert (working / (DATE + ".md")).is_file()
    assert (working / "repair" / (DATE + ".md")).is_file()
    assert (working / "changes" / (DATE + ".json")).is_file()
    assert search.RawSearch(working.parent).search("词语乙", source="synthesis")["hits"] == 1
    shadow.verify(parent)
    shadow.verify(dest / result["generation"])


def test_replay_rejection_never_changes_parent(tmp_path):
    from core import shadow
    home = tmp_path / "base"
    home.mkdir()
    install(home)
    products = stage(home, old="no match")
    out = tmp_path / "versions"
    parent = out / shadow.build({"s": home}, out)["generation"]
    assert not nightly.replay(parent, "s", DATE, products)["ok"]
    assert not (home / "dreams/synthesis_state.json").exists()
    assert shadow.verify(parent)["summary"]["entries"] == 1
