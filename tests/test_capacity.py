"""Capacity and classification tests on synthetic isolated homes."""
import json

import pytest

from adapters import nightly
from core import dream, shadow
from test_nightly_protocol import SYN
from test_synthesis_increment import DATE, SAMPLE, SAMPLE_ORDER, _stage, home


def large_order():
    op = dict(SAMPLE_ORDER["ops"][0], body="长文本" * 7000)
    return {"date": DATE, "ops": [op]}


def test_spill_and_readback(home):
    order = large_order()
    _stage(home, order)
    result = nightly.commit(home, DATE)
    assert result["ok"] and result["offloaded"] == 1
    assert nightly.original(home, result["receipt"], order["ops"][0]["name"]) == order["ops"][0]["body"]
    syn = home / "dreams/SYNTHESIS.md"
    assert syn.stat().st_size <= dream.SYNTHESIS_MAX_BYTES
    assert not dream.synthesis_health_errors(syn.read_text())
    assert "长文本" not in syn.read_text()
    assert not nightly.commit(home, DATE)["ok"]
    from core import review, search
    query = search.RawSearch(home)
    assert query.search("长文本", source="synthesis")["hits"] == 1
    assert len(query.search("长文本", source="synthesis", max_chars=120)["results"][0]["text"]) <= 120
    name = order["ops"][0]["name"]
    entry = review.status(home, syn.read_text(), name)
    assert review.decide(home, name, "withdraw", entry["revision"])["ok"]
    assert not query.search("长文本", source="synthesis")["hits"]


def test_compact_reference_at_135_bytes(tmp_path):
    from core import capacity
    p = tmp_path / "dreams/SYNTHESIS.md"
    p.parent.mkdir()
    p.write_text(SYN + "a" * (dream.SYNTHESIS_MAX_BYTES - 135 - len(SYN.encode())))
    s = tmp_path / "dreaming/dream_staging" / DATE
    s.mkdir(parents=True)
    (s / "diary.md").write_text("# " + DATE)
    (s / "repair.md").write_text(dream.EMPTY_REPAIR)
    op = dict(op="add", name="容量演练", section="一、记录", body="suffix " * 400,
              source="fixture", reason="pressure")
    (s / "changes.json").write_text(json.dumps(dict(date=DATE, ops=[op])))
    result = nightly.commit(tmp_path, DATE)
    assert result["ok"] and result["offloaded"] == 1
    pointer = capacity._pointer(result["receipt"])
    assert capacity.expand(tmp_path, op["name"], pointer) == op["body"]
    assert p.stat().st_size <= dream.SYNTHESIS_MAX_BYTES


def test_guard_mixed_errors(home):
    staging = _stage(home, large_order())
    (staging / "diary.md").write_text("wrong date")
    assert not nightly.commit(home, DATE)["ok"]
    assert not (home / "dreaming/capacity").exists()
    assert (home / "dreams/SYNTHESIS.md").read_text() == SAMPLE


def test_full_new_only(home):
    text = SAMPLE + "\n### 增加\n" + "大" * 18000
    text = text.replace("## 索引\n", "## 索引\n- **增加** — 新节\n")
    _stage(home, synthesis=text)
    result = nightly.commit(home, DATE)
    assert result["ok"] and result["offloaded"] == 1
    assert nightly.original(home, result["receipt"], "增加") == "大" * 18000


def test_overflow_existing_stays_pending(home):
    text = SAMPLE.replace("结论先行", "新" * 17000 + "结论先行")
    s = _stage(home, synthesis=text)
    one = nightly.commit(home, DATE)
    assert not one["ok"] and one["pending"]
    assert nightly.commit(home, DATE)["receipt"] == one["receipt"]
    assert (s / "SYNTHESIS.md").read_text() == text
    assert not (home / "dreams" / (DATE + ".md")).exists()
    assert (home / "dreams/SYNTHESIS.md").read_text() == SAMPLE


def test_crash_before_retry_and_corrupt_copy(home, monkeypatch):
    s = _stage(home, large_order())
    from core import capacity
    with monkeypatch.context() as patch:
        patch.setattr(capacity, "_compact", lambda *args: None)
        result = nightly.commit(home, DATE)
        receipt = result["receipt"]
    assert not result["ok"]
    capsule = home / "dreaming/capacity" / receipt
    original = (capsule / "changes.json").read_bytes()
    (capsule / "changes.json").write_text("{}")
    assert not nightly.commit(home, DATE)["ok"]
    assert (s / "changes.json").read_bytes() == original
    (capsule / "changes.json").write_bytes(original)
    assert nightly.commit(home, DATE)["ok"]


def test_pending_rejects_baseline_change(home):
    text = SAMPLE.replace("结论先行", "新" * 17000 + "结论先行")
    _stage(home, synthesis=text)
    assert nightly.commit(home, DATE)["pending"]
    root = home / "dreams/SYNTHESIS.md"
    root.write_text(SAMPLE + "\n")
    assert nightly.commit(home, DATE)["errors"] == ["capacity_commit_failed"]
    assert root.read_text() == SAMPLE + "\n"


def test_pinned_full_is_not_offloaded(home):
    text = SAMPLE + "\n### 新条目 📌pinned\n" + "大" * 18000
    text = text.replace("## 索引\n", "## 索引\n- **新条目** — 新节\n")
    _stage(home, synthesis=text)
    result = nightly.commit(home, DATE)
    assert not result["ok"] and result["pending"]
    assert (home / "dreams/SYNTHESIS.md").read_text() == SAMPLE


def test_compaction_preview_cli(tmp_path, capsys):
    from adapters.cli import main
    p = tmp_path / "dreams/SYNTHESIS.md"
    p.parent.mkdir()
    p.write_text(SYN + "x" * 37000)
    old = p.read_bytes()
    assert main(["shadow", "--home", str(tmp_path), "--compact-preview"]) == 0
    assert json.loads(capsys.readouterr().out)["compact"]["global"]["offloaded"] == 1
    assert p.read_bytes() == old


def test_classifier_does_not_grant_access(tmp_path):
    path = tmp_path / "home/dreams/SYNTHESIS.md"
    path.parent.mkdir(parents=True)
    path.write_text(SYN + "\n### 预算\n要不要扩到 64KB？\n### 计划\n已决定保持原限额\n"
                    "### 旧版\n曾经使用旧版\n### 经历\n我参与了调研\n")
    out = tmp_path / "out"
    result = shadow.build({"s": path.parent.parent}, out)
    assert result["summary"]["pending"] == 5
    assert result["summary"]["kinds"] == dict(unknown=1, proposal=1, decision=1, history=1, experience=1)
    assert not shadow.probe(out / result["generation"], "agent", "预算")


def test_conflicting_and_unknown_statements():
    assert shadow.classify("我建议", "已决定升级？") == "proposal"
    assert shadow.classify("限制", "尚未决定，可能以后再改") == "proposal"
    assert shadow.classify("项目", "有待核实") == "unknown"
    assert shadow.classify("项目", "没有确认发布") != "decision"
    assert shadow.classify("工作", "用户偏好简洁汇报") == "preference"


def test_host_budget_and_supplement(tmp_path):
    from adapters.shadow import Session
    root = tmp_path / "src"
    p = root / "dreams/SYNTHESIS.md"
    p.parent.mkdir(parents=True)
    p.write_text(SYN + "\n### private\nalpha secret\n### project\nalpha detail\n### common\nalpha core")
    dest = tmp_path / "trial"
    d = shadow.build({"s": root}, dest)
    rows = shadow.verify(dest / d["generation"])["entries"]
    routes = {}
    for key, row in rows.items():
        title = (dest / d["generation"] / row["parts"][0]).read_text().splitlines()[0]
        scope = {"private": "agents/codex", "project": "topics/demo", "common": "core"}.get(title)
        if scope:
            routes[key] = (row["revision"], scope)
    new = shadow.build({"s": root}, dest, routes=routes)
    def session(host, limit=512):
        return Session(dest / new["generation"], host, ["demo"], count_tokens=len,
                       limit=limit, native=["unrelated\nalpha core"])
    codex = session("codex")
    a = codex.read("alpha")
    assert all(word in a for word in ["secret", "core", "detail"])
    assert codex.read("alpha") == ""
    assert "secret" not in session("antigravity").read("alpha")
    hermes = session("hermes").read("alpha")
    assert "secret" not in hermes and "core" not in hermes and "detail" in hermes
    assert session("codex", 10).read("alpha") == ""
    limited = session("codex", 150)
    assert 0 < len(limited.read("alpha")) <= 150
    assert limited.read("alpha") == ""


def test_explicit_status_replacement_cannot_revive(tmp_path):
    root = tmp_path / "src"
    p = root / "dreams/SYNTHESIS.md"
    p.parent.mkdir(parents=True)
    p.write_text("## project\n### A\nrelease old\n### B\nrelease current")
    out = tmp_path / "snap"
    a = shadow.build({"s": root}, out)
    rows = shadow.verify(out / a["generation"])["entries"]
    old, new = sorted(rows, key=lambda k: rows[k]["start"])
    routes = {k: (r["revision"], "topics/demo") for k, r in rows.items()}
    link = {old: (rows[old]["revision"], new, rows[new]["revision"])}
    b = shadow.build({"s": root}, out, routes=routes, supersede=link)
    d = out / b["generation"]
    hits = shadow.probe(d, "codex", "release", topics=["demo"])
    assert [r["text"] for r in hits] == ["release current"]
    p.write_text("## project\n### A\nrelease old")
    c = shadow.build({"s": root}, out, previous=d, routes=routes)
    assert not shadow.probe(out / c["generation"], "codex", "release", topics=["demo"])
    with pytest.raises(ValueError):
        shadow.build({"s": root}, out, routes=routes, supersede=link)


def test_precompact_keeps_review_and_pinned(tmp_path):
    from core import review
    root = tmp_path / "old"
    path = root / "dreams/SYNTHESIS.md"
    path.parent.mkdir(parents=True)
    value = ("# test\n## 索引\n- **A** — s\n- **B** — s\n- **C** — s\n## s\n"
             "### A 📌pinned\n" + "p" * 1000 + "\n### B\n" + "z" * 6000 +
             "\n### C\n" + "r" * 1200 + "\n")
    path.write_text(value)
    rev = review.status(root, value, "C")["revision"]
    assert review.decide(root, "C", "withdraw", rev)["ok"]
    out = tmp_path / "versions"
    generation = out / shadow.build({"s": root}, out)["generation"]
    dest = tmp_path / "isolated"
    info = shadow.compact_copy(generation, "s", dest, target=3000)
    assert info["checked"] == 3 and info["offloaded"] == 1 and info["target_met"]
    assert path.read_text() == value
    text = (dest / "dreams/SYNTHESIS.md").read_text()
    assert "p" * 1000 in text and "z" * 6000 not in text
    assert "r" * 1200 not in review.visible(dest, text)
    with pytest.raises(ValueError):
        shadow.compact_copy(generation, "s", root)


def test_week_switches_to_full_and_keeps_all_details(tmp_path):
    from core import capacity
    from core.search import RawSearch

    root = tmp_path / "week"
    syn = root / "dreams/SYNTHESIS.md"
    syn.parent.mkdir(parents=True)
    syn.write_text(SYN + "x" * 32000)
    original = syn.read_bytes()
    modes = []
    for day in range(1, 8):
        date = f"2026-12-{day:02d}"
        stage = root / "dreaming/dream_staging" / date
        stage.mkdir(parents=True)
        (stage / "diary.md").write_text("# " + date)
        (stage / "repair.md").write_text(dream.EMPTY_REPAIR)
        op = dict(op="add", section="一、记录", name=f"新增{day}", source="sim",
                  reason="test", body=(f"SYNTHETICDAY{day} ") * 420)
        order = dict(date=date, ops=[op])
        mode = dream.dream_mode(root, date)["mode"]
        modes.append(mode)
        if mode == "full":
            text, errors = dream.apply_change_order(syn.read_text(), order, date, home=root)
            assert not errors
            dream._archive_synthesis_copy(syn.parent, syn, date)
            (stage / "SYNTHESIS.md").write_text(text)
        else:
            (stage / "changes.json").write_text(json.dumps(order))
        result = nightly.commit(root, date)
        assert result["ok"] and syn.stat().st_size <= dream.SYNTHESIS_MAX_BYTES
    assert modes[2] == "full" and modes.count("increment") == 6
    entries = {s["name"]: capacity.expand(root, s["name"], body)
               for s, body in capacity._sections(syn.read_text())}
    assert entries["样例"] == next(capacity._sections(original.decode()))[1]
    for day in range(1, 8):
        assert entries[f"新增{day}"] == (f"SYNTHETICDAY{day} ") * 420
        assert RawSearch(root).search(f"SYNTHETICDAY{day}", source="synthesis")["hits"] == 1
