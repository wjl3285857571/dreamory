import datetime as dt
import json
from pathlib import Path

import pytest

from adapters import health
from core import evolution, review, search

SYN = "# SYNTHESIS\n## 索引\n- **口味** — 喜欢红茶\n## 偏好\n### 口味\n我喜欢红茶。\n"


def seed(home):
    p = home / "dreams/SYNTHESIS.md"
    p.parent.mkdir()
    p.write_text(SYN)
    raw = home / "dreaming/raw/session.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text(json.dumps(dict(type="turn", turn=1, ts="2026-12-01T08:30:00+08:00",
                                    session_id="session", user="我不喜欢红茶。", assistant="ok")) + "\n")
    return p


def test_review_lifecycle(tmp_path):
    p = seed(tmp_path)
    row, = review.scan(tmp_path)
    assert row["conflicts"] and "红茶" not in str(row)
    ref = row["conflicts"][0]
    assert not review.decide(tmp_path, "口味", "link", "stale", ref=ref)["ok"]
    assert review.decide(tmp_path, "口味", "correct", row["revision"], text="现在喝白茶。")["ok"]
    assert "红茶" not in review.visible(tmp_path, SYN)
    assert search.RawSearch(tmp_path).search("白茶", source="synthesis")["hits"] == 1
    assert not review.decide(tmp_path, "口味", "withdraw", row["revision"])["ok"]
    row, = review.scan(tmp_path)
    assert review.decide(tmp_path, "口味", "withdraw", row["revision"])["ok"]
    assert "白茶" not in review.visible(tmp_path, SYN)
    assert p.read_text() == SYN
    row, = review.scan(tmp_path)
    assert review.decide(tmp_path, "口味", "restore", row["revision"])["ok"]
    assert review.visible(tmp_path, SYN) == SYN


def test_review_expiry_and_changed_body(tmp_path):
    p = seed(tmp_path)
    row, = review.scan(tmp_path)
    assert review.decide(tmp_path, "口味", "expire", row["revision"], until="2020-01-01")["ok"]
    assert "红茶" not in review.visible(tmp_path, SYN)
    p.write_text(SYN.replace("红茶", "咖啡"))
    assert "咖啡" not in review.visible(tmp_path, p.read_text())
    assert review.scan(tmp_path)[0]["state"] == "changed"


def test_runtime_failed_despite_diary(tmp_path):
    seed(tmp_path)
    (tmp_path / "dreaming/nightly.log").write_text(
        "[2026-12-02 03:30:05] Codex start 2026-12-01: full\n"
        "[2026-12-02 03:30:17] Codex 2026-12-01 failed: private\n")
    (tmp_path / "dreams/2026-12-01.md").write_text("# 2026-12-01")
    info = health.runtime(tmp_path)
    assert info["status"] == "error" and info["diary_present"]
    assert "private" not in str(info)


def test_proof_change_and_duplicate(tmp_path):
    mid = "M-demo-001"
    evolution.record_method(tmp_path, mid, "method", agent="demo")
    folder = tmp_path / "evolution/evidence"
    folder.mkdir()
    def success(family, proof):
        return evolution.record_outcome(tmp_path, mid, ok=True, attempt_family=family,
                                        evidence="report", proof=proof)["ok"]
    assert not success("a", "../outside")
    assert not success("a", "a.log")
    for n in "ab":
        (folder / f"{n}.log").write_text("identical")
        assert success(n, f"{n}.log")
    assert not evolution.evaluate_promotion(tmp_path, mid)["eligible"]
    (folder / "b.log").write_text("independent")
    assert success("b", "b.log")
    assert evolution.evaluate_promotion(tmp_path, mid)["eligible"]
    (folder / "a.log").unlink()
    assert not evolution.evaluate_promotion(tmp_path, mid)["eligible"]


def test_withdrawal_across_delivery(tmp_path):
    from core.delivery import SynthesisDelivery
    from adapters.mcp.server import DreamingMCPServer
    seed(tmp_path)
    provider = SynthesisDelivery(tmp_path)
    server = DreamingMCPServer(tmp_path)
    cfg = {"prefetch_strategy": "every_turn"}
    provider.queue_prefetch("", session_id="s", config=cfg)
    row, = review.scan(tmp_path)
    assert review.decide(tmp_path, "口味", "withdraw", row["revision"])["ok"]
    assert "红茶" not in server._read_synthesis()
    assert "红茶" not in provider.prefetch("", session_id="s", config=cfg)
    assert not search.RawSearch(tmp_path).search("红茶", source="synthesis")["hits"]


def test_link_and_explicit_review(tmp_path):
    from core import provenance
    seed(tmp_path)
    row, = review.scan(tmp_path)
    ref = row["conflicts"][0]
    assert not review.decide(tmp_path, "口味", "link", row["revision"], ref=ref)["ok"]
    ref = search.RawSearch(tmp_path).search("ok", source="turns")["results"][0]["source_ref"]
    assert review.decide(tmp_path, "口味", "link", row["revision"], ref=ref)["ok"]
    assert provenance.trace_entry(tmp_path, "口味")["status"] == "linked"
    (tmp_path / "dreaming/raw/session.jsonl").unlink()
    assert provenance.trace_entry(tmp_path, "口味")["status"] == "missing_or_changed"


def test_explicit_date_and_quote(tmp_path):
    p = seed(tmp_path)
    p.write_text(SYN.replace("我喜欢红茶。", "摘录：我喜欢红茶。"))
    row, = review.scan(tmp_path)
    assert not row["conflicts"]
    changes = p.parent / "changes"
    changes.mkdir()
    (changes / "2026-12-01.json").write_text(json.dumps({"ops": [
        dict(op="add", name="口味", body="摘录：我喜欢红茶。", valid_until="2020-01-01")]}))
    assert "红茶" not in review.visible(tmp_path, p.read_text())


def test_runtime_stale_and_invalid_label(tmp_path):
    logs = tmp_path / "dreaming/nightly.log"
    logs.parent.mkdir()
    logs.write_text("[2020-01-01 03:30:00] no missed dream dates, nothing to do")
    assert health.runtime(tmp_path)["stale"]
    assert health.runtime(tmp_path, "-bad")["status"] == "error"


def test_review_pipe_refused(tmp_path):
    from adapters.cli import main
    seed(tmp_path)
    assert main(["review", "withdraw", "--home", str(tmp_path),
                 "--entry", "口味", "--revision", "x"]) == 1
    assert not (tmp_path / "dreams/reviews.jsonl").exists()


def test_45_days_across_deep_rewrite(tmp_path):
    from adapters import nightly
    from core import dream
    first = dt.date(2026, 1, 1)
    rewrites = []
    previous = None
    syn = tmp_path / "dreams/SYNTHESIS.md"
    for i in range(45):
        date = (first + dt.timedelta(days=i)).isoformat()
        raw = tmp_path / "dreaming/raw" / (date + ".jsonl")
        raw.parent.mkdir(exist_ok=True, parents=True)
        raw.write_text("\n".join(json.dumps(dict(
            session_id=date, type="turn", turn=j + 1, ts=f"{date}T10:0{j}:00+08:00",
            user=f"q{i}-{j}", assistant="ok")) for j in range(6)))
        prep = dream.dream_prep(date, home=tmp_path)
        assert prep["level"] == "full"
        files = nightly.outputs(tmp_path, date, prep["level"])
        data = dict.fromkeys(files, "")
        data["diary.md"] = "# " + date
        data["repair.md"] = "@UNCHANGED@" if previous else "@EMPTY@"
        if "SYNTHESIS.md" in files:
            rewrites.append(i)
            if i:
                dream._archive_synthesis_copy(syn.parent, syn, date)
            data["SYNTHESIS.md"] = SYN
        else:
            data["changes.json"] = json.dumps(dict(date=date, no_change=True, ops=[]))
        staged = tmp_path / "dreaming/dream_staging" / date
        staged.mkdir(parents=True, exist_ok=True)
        for key, text in nightly.normalize(data, files, date, previous).items():
            (staged / key).write_text(text)
        result = dream.dream_commit(date, home=tmp_path)
        assert result["ok"], result
        previous = (syn.parent / "repair" / (date + ".md")).read_text()
        assert syn.read_text() == SYN
        if i == 2:
            row, = review.scan(tmp_path)
            assert review.decide(tmp_path, "口味", "withdraw", row["revision"])["ok"]
        if i >= 2:
            assert "红茶" not in review.visible(tmp_path, SYN)
    assert rewrites == [0, 30]
    assert len(list(syn.parent.glob("????-??-??.md"))) == 45


def test_proof_no_symlinks_and_blank(tmp_path):
    folder = tmp_path / "evolution/evidence"
    folder.mkdir(parents=True)
    external = tmp_path / "outside"
    external.write_text("example")
    (folder / "link").symlink_to(external)
    (folder / "empty").write_text("   ")
    for name in ("link", "empty", "../outside", str(external)):
        assert not evolution._proof_digest(tmp_path, name)


def test_stale_review_concurrent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    seed(tmp_path)
    row, = review.scan(tmp_path)
    def decide(i):
        return review.decide(tmp_path, "口味", "correct", row["revision"], text=f"edit {i}")
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(x["ok"] for x in pool.map(decide, range(4))) == 1
