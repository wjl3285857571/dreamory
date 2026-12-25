"""Replay seven successive nights with deterministic, non-personal inputs."""
import json

import pytest

from adapters import nightly
from core import dream

SYN = "# SYNTHESIS\n## 索引\n- **样例** — 摘要\n## 一、记录\n### 样例\n正文\n"
LEDGER = "## 开项\n| # | 状态 |\n|---|---|\n| 1 | 开 |\n\n## 毕业提名\n达标 0 条"


def seed(home, day):
    date = f"2026-11-{day:02d}"
    raw = home / "dreaming/raw" / f"day{day}.jsonl"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text("\n".join(json.dumps({
        "type": "turn", "session_id": raw.stem, "ts": f"{date}T12:0{i}:00+08:00",
        "user": f"q{i}", "assistant": f"a{i}"}) for i in range(1 if day in (4, 5, 6) else 6)))
    return date


def response(day, date, files):
    data = dict.fromkeys(files, "")
    data["diary.md"] = "# " + date
    if "repair.md" in files:
        data["repair.md"] = {1: "@EMPTY@", 3: LEDGER}.get(day, "@UNCHANGED@")
    if "SYNTHESIS.md" in files:
        data["SYNTHESIS.md"] = SYN
    if "changes.json" in files:
        order = {"date": date, "ops": []}
        if day == 3:
            order["ops"].append(dict(op="modify", section="一、记录", name="样例",
                                     old="正文", new="新正文", reason="修订", source="sample"))
        elif day != 6:
            order["no_change"] = True
        data["changes.json"] = json.dumps(order)
    return data


def test_week(tmp_path):
    syn = tmp_path / "dreams/SYNTHESIS.md"
    previous = None
    for day, level in enumerate(["full", "full", "full", "light", "light", "maintenance", "full"], 1):
        date = seed(tmp_path, day)
        prep = dream.dream_prep(date, home=tmp_path)
        assert prep["level"] == level
        files = nightly.outputs(tmp_path, date, level)
        data = nightly.normalize(response(day, date, files), files, date, previous)
        staging = tmp_path / "dreaming/dream_staging" / date
        staging.mkdir(parents=True, exist_ok=True)
        for name, content in data.items():
            (staging / name).write_text(content)
        result = dream.dream_commit(date, home=tmp_path)
        assert result["ok"], result
        if level != "light":
            previous = (syn.parent / "repair" / f"{date}.md").read_text()
        assert previous == (dream.EMPTY_REPAIR if day < 3 else LEDGER)
        assert syn.read_text() == (SYN if day < 3 else SYN.replace("正文", "新正文"))


@pytest.mark.parametrize("invalid", ["reset", "implicit", "wrong_date", "extra", "missing"])
def test_protocol_rejects(tmp_path, invalid):
    files = ["diary.md", "repair.md", "changes.json", "DREAM.md", "reconcile.md"]
    data = response(2, "2026-11-02", files)
    if invalid == "reset":
        data["repair.md"] = "@EMPTY@"
    elif invalid == "implicit":
        data["changes.json"] = '{"date":"2026-11-02","ops":[]}'
    elif invalid == "wrong_date":
        data["changes.json"] = '{"date":"2026-11-03","ops":[],"no_change":true}'
    elif invalid == "extra":
        data["extra"] = "bad"
    with pytest.raises(ValueError):
        nightly.normalize(data, files, "2026-11-02", None if invalid == "missing" else LEDGER)
