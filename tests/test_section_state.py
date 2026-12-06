"""v0.3.0 项 2：section_state.json 与实质变化条目机制测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.dream import (  # noqa: E402
    CHANGES_FILENAME,
    COMMIT_META_FILENAME,
    SYNTHESIS_FILENAME,
    dream_commit,
    load_section_state,
    recent_substantive_changes,
)
from repair_fixture import ledger_text  # noqa: E402

SYNTH_BASE = (
    "# SYNTHESIS · 长期理解综合稿\n\n"
    "## 索引\n"
    "- **条一** — 一、他是谁｜结论一\n"
    "- **条二** — 一、他是谁｜结论二\n"
    "- **条三** — 二、怎么对他｜结论三\n"
    "- **条四** — 三、我的毛病｜结论四\n\n"
    "---\n\n"
    "## 一、他是谁\n\n"
    "### 条一\n**结论一。** 理由一。\n\n"
    "### 条二\n**结论二。** 理由二。\n\n"
    "## 二、怎么对他\n\n"
    "### 条三\n**结论三。** 理由三。\n\n"
    "## 三、我的毛病\n\n"
    "### 条四\n**结论四。** 理由四。\n"
)


def _stage(home: Path, date: str, *, synthesis: str | None = None,
           changes: dict | None = None, meta: dict | None = None) -> None:
    st = home / "dreaming" / "dream_staging" / date
    st.mkdir(parents=True, exist_ok=True)
    (st / "diary.md").write_text(f"# {date} 日记\n\n测试日记内容。\n", encoding="utf-8")
    (st / "repair.md").write_text(ledger_text("2026-11-29"), encoding="utf-8")
    if synthesis is not None:
        (st / SYNTHESIS_FILENAME).write_text(synthesis, encoding="utf-8")
    if changes is not None:
        (st / CHANGES_FILENAME).write_text(json.dumps(changes, ensure_ascii=False), encoding="utf-8")
    if meta is not None:
        (st / COMMIT_META_FILENAME).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def _archive_current(home: Path, tag: str) -> None:
    cur = home / "dreams" / SYNTHESIS_FILENAME
    arc = home / "dreams" / "archive"
    arc.mkdir(parents=True, exist_ok=True)
    (arc / f"SYNTHESIS-{tag}.md").write_text(cur.read_text(encoding="utf-8"), encoding="utf-8")


def test_incremental_updates_section_state_and_recent_3_nights(tmp_path):
    home = tmp_path / "home"
    # 第 1 晚：首版整份建基线
    _stage(home, "2026-12-01", synthesis=SYNTH_BASE)
    assert dream_commit("2026-12-01", home=home)["ok"] is True
    st1 = load_section_state(home)
    assert set(st1["entries"]) == {"条一", "条二", "条三", "条四"}
    assert st1["entries"]["条一"]["path"] == "一、他是谁 > 条一"

    # 连续 4 晚增量改动，验证 recent_substantive_changes 只取最近 3 晚
    for d, name in (
        ("2026-12-02", "条一"),
        ("2026-12-03", "条二"),
        ("2026-12-04", "条三"),
        ("2026-12-05", "条四"),
    ):
        _stage(home, d, changes={
            "date": d,
            "ops": [{
                "op": "modify",
                "section": st1["entries"][name]["section"],
                "name": name,
                "old": "理由",
                "new": f"{d} 新理由",
                "reason": "更新",
                "source": f"dream_input/{d}.md",
            }],
        })
        res = dream_commit(d, home=home)
        assert res["ok"] is True, res

    recent = recent_substantive_changes(home, nights=3)
    assert [r["date"] for r in recent] == ["2026-12-05", "2026-12-04", "2026-12-03"]
    assert [r["changed"] for r in recent] == [["条四"], ["条三"], ["条二"]]


def test_full_dream_commit_meta_excludes_pure_polish_and_warns_when_unannotated(tmp_path):
    home = tmp_path / "home"
    _stage(home, "2026-12-01", synthesis=SYNTH_BASE)
    assert dream_commit("2026-12-01", home=home)["ok"] is True

    # 1) 深梦改了 4 条字句，但 commit_meta 只标注「条二」为实质变更 → 纯润色的 3 条不计入
    _archive_current(home, "1201")
    polished = (
        SYNTH_BASE
        .replace("理由一。", "润色后的理由一。")
        .replace("理由二。", "实质改写后的理由二。")
        .replace("理由三。", "润色后的理由三。")
        .replace("理由四。", "润色后的理由四。")
    )
    _stage(home, "2026-12-02", synthesis=polished, meta={"substantive_changes": ["条二"]})
    res1 = dream_commit("2026-12-02", home=home)
    assert res1["ok"] is True, res1
    recent1 = recent_substantive_changes(home, nights=3)
    assert recent1[0] == {"date": "2026-12-02", "changed": ["条二"]}
    assert load_section_state(home)["entries"]["条一"]["last_changed"] == ""
    assert load_section_state(home)["entries"]["条二"]["last_changed"] == "2026-12-02"

    # 2) 深梦再次大改 4 条但无 commit_meta.json → 不拦提交，仅更新基线不计入变化，并在当晚日记留提示
    _archive_current(home, "1202")
    polished2 = polished.replace("理由", "再次调整的理由")
    _stage(home, "2026-12-03", synthesis=polished2)
    res2 = dream_commit("2026-12-03", home=home)
    assert res2["ok"] is True, res2
    recent2 = recent_substantive_changes(home, nights=3)
    assert recent2[0] == {"date": "2026-12-03", "changed": []}
    diary_text = (home / "dreams" / "2026-12-03.md").read_text(encoding="utf-8")
    assert "未附 commit_meta.json 实质变更标注" in diary_text
