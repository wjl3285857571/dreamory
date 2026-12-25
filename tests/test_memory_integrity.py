"""Public, synthetic transcript and nightly integrity regressions."""
import json

import pytest

from core import dream, importer

DAY = "2026-12-25"
EMPTY = "## 开项（累计 0 条）\n无开项\n\n## 毕业提名\n达标 0 条"
LEDGER = "## 开项\n| # | 状态 |\n|---|---|\n| 1 | 开 |\n\n## 毕业提名\n达标 0 条"
SYN = "# SYNTHESIS\n## 索引\n- **样例** — 摘要\n## 一、记录\n### 样例\n正文\n"


def test_codex_progress_and_followup(tmp_path):
    path = tmp_path / "session.jsonl"
    lines = []
    for role, text, phase in [
        ("user", "# AGENTS.md instructions\n<INSTRUCTIONS>system</INSTRUCTIONS>", None),
        ("user", "第一问", None), ("assistant", "进度", "commentary"),
        ("user", "补充", None), ("assistant", "答复", "final_answer"),
        ("user", "第二问", None), ("assistant", "兼容旧版", None),
    ]:
        lines.append(json.dumps({"type": "response_item", "payload": {
            "type": "message", "role": role, "content": text, "phase": phase}}))
    path.write_text("\n".join(lines))
    rows = importer._parse_jsonl_turns(path, "codex")
    assert [(r["user"], r["assistant"]) for r in rows] == [
        ("第一问\n\n补充", "答复"), ("第二问", "兼容旧版")]


def stage(home, ledger=LEDGER):
    s = home / "dreaming/dream_staging" / DAY
    s.mkdir(parents=True)
    (s / "diary.md").write_text("# " + DAY)
    (s / "repair.md").write_text(ledger)
    return s


def test_first_empty_then_real(tmp_path):
    s = stage(tmp_path, EMPTY)
    (s / "SYNTHESIS.md").write_text(SYN)
    assert dream.dream_commit(DAY, home=tmp_path)["ok"]
    p = tmp_path / "next.md"
    p.write_text(LEDGER)
    assert not dream._check_repair(tmp_path, "2026-12-26", p, tmp_path / "dreams")


def test_bad_index_rejected(tmp_path):
    s = stage(tmp_path)
    (s / "SYNTHESIS.md").write_text(SYN.replace("### 样例", "### 1. 样例"))
    assert not dream.dream_commit(DAY, home=tmp_path)["ok"]
    assert (s / "diary.md").exists()


@pytest.mark.parametrize("case", ["valid", "changed", "missing", "implicit", "deleted", "full"])
def test_no_change(tmp_path, case):
    dreams = tmp_path / "dreams"
    (dreams / "repair").mkdir(parents=True)
    (dreams / "repair/2026-12-24.md").write_text(LEDGER)
    syn = dreams / "SYNTHESIS.md"
    syn.write_text(SYN)
    if case != "missing":
        raw = tmp_path / "dreaming/raw/sample.jsonl"
        raw.parent.mkdir(parents=True)
        raw.write_text("\n".join(json.dumps({
            "type": "turn", "session_id": "sample", "ts": f"{DAY}T12:0{i}:00+08:00",
            "user": f"q{i}", "assistant": f"a{i}"}) for i in range(6)))
        assert dream.dream_prep(DAY, home=tmp_path)["level"] == "full"
    s = stage(tmp_path, EMPTY if case == "deleted" else LEDGER)
    order = {"date": DAY, "ops": []}
    if case != "implicit":
        order["no_change"] = True
    (s / "changes.json").write_text(json.dumps(order))
    if case == "changed":
        syn.write_text(SYN + "新增")
    if case == "full":
        dream._write_synthesis_state(tmp_path, {"deep_due": "forced"})
    before = syn.stat().st_mtime_ns, syn.read_bytes()
    result = dream.dream_commit(DAY, home=tmp_path)
    assert result["ok"] == (case == "valid"), result
    assert before == (syn.stat().st_mtime_ns, syn.read_bytes())


def test_capture_rejects_shifted_prefix(tmp_path):
    from adapters.hooks.hooks import capture
    first = [("one", "answer")]
    assert capture("sample", first, tmp_path) == 1
    raw = next((tmp_path / "dreaming/raw").glob("*.jsonl"))
    old = raw.read_bytes()
    assert capture("sample", [("wrong", "prefix"), ("two", "next")], tmp_path) == 0
    assert raw.read_bytes() == old
    assert capture("sample", first + [("two", "next")], tmp_path) == 1
    assert capture("sample", first, tmp_path) == 0


def test_capture_concurrent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from adapters.hooks.hooks import capture
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: capture("same", [("a", "b")], tmp_path), range(4)))
    assert sum(results) == 1


def test_reject_duplicate_index():
    assert dream.synthesis_health_errors(SYN + "## 索引\n")


def test_stop_preserves_codex_final_text():
    from adapters.hooks.hooks import extract_turns
    answer = "code " + "a" * 800
    lines = [json.dumps({"type": "response_item", "payload": {
        "type": "message", "role": role, "phase": phase,
        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}]
    }}) for role, phase, text in [
        ("user", None, "# AGENTS.md instructions\n<INSTRUCTIONS>skip</INSTRUCTIONS>"),
        ("user", None, "q"), ("assistant", "commentary", "progress"),
        ("user", None, "more"), ("assistant", "final_answer", answer)]]
    assert extract_turns(lines) == [("q\n\nmore", answer)]
