"""契约测试：做梦深浅分级（dream_prep 输出当夜素材量分级 + 关卡按级别验收）。

所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ~/.hermes。
素材量口径 = 保留轮数（turns_kept，去重后）或保留字数（chars_kept，去重后）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.dream import (  # noqa: E402
    dream_commit,
    dream_level,
    dream_prep,
)

DATE = "2026-11-30"

PREV_LEDGER = """# 修复线 · 截至 2026-11-29

## 开项（累计 1 条）

| # | 标签 | 起始 | 状态 | 复发 | 说明 |
|---|---|---|---|---|---|
| 1 | 编造规格 | 11-21 | **开** | — | 说明甲。 |

## 毕业提名（2026-11-29 检查）

```
达标 0 条
```
"""

STAGE_LEDGER = PREV_LEDGER.replace("截至 2026-11-29", "截至 2026-11-30")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write_raw(home: Path, sid: str, turns: list[tuple[str, str, str]]) -> Path:
    path = home / "dreaming" / "raw" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(
        json.dumps({"v": 1, "type": "turn", "ts": ts, "session_id": sid,
                    "user": u, "assistant": a}, ensure_ascii=False)
        for ts, u, a in turns) + "\n", encoding="utf-8")
    return path


def _set_prior_lean_days(home: Path, *days: str) -> None:
    path = home / "dreams" / "dream_levels.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "days": {d: "lean" for d in days}}),
                    encoding="utf-8")


def _staging(home: Path) -> Path:
    s = home / "dreaming" / "dream_staging" / DATE
    s.mkdir(parents=True, exist_ok=True)
    return s


def _diary_text() -> str:
    return f"# {DATE} · 轻梦\n\n> 轮次 1\n\n留痕。\n"


def _input_text(home: Path) -> str:
    return (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")


# 契约 1：素材丰盛（保留轮数 ≥ 阈值 5）→ 完整梦
def test_level_full_when_abundant(home):
    _write_raw(home, "local-ffffffff", [
        (f"{DATE}T09:0{i}:00+08:00", f"q{i}", f"a{i}") for i in range(5)
    ])
    result = dream_prep(DATE, home=home)
    assert result["level"] == "full"
    assert result["lean_streak"] == 0
    assert "完整梦" in _input_text(home)
    assert "当夜素材量分级" in _input_text(home)


# 契约 2：素材清淡（保留轮数 < 5，连续 < 3）→ 轻梦
def test_level_light_when_lean(home):
    _write_raw(home, "local-llllllll", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    result = dream_prep(DATE, home=home)
    assert result["level"] == "light"
    assert result["lean_streak"] == 1
    assert "轻梦" in _input_text(home)


# 契约 3：连续清淡（前两日 lean + 当日 lean → 连续 3 天）→ 旧账维护
def test_level_maintenance_when_lean_streak(home):
    _set_prior_lean_days(home, "2026-11-28", "2026-11-29")
    _write_raw(home, "local-mmmmmmmm", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    result = dream_prep(DATE, home=home)
    assert result["level"] == "maintenance"
    assert result["lean_streak"] == 3
    assert "旧账维护" in _input_text(home)


# 契约 4：dream_prep 把当日级别记入 dreams/dream_levels.json（供次日算连续清淡）
def test_prep_records_day_level(home):
    _write_raw(home, "local-llllllll", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)
    levels = json.loads((home / "dreams" / "dream_levels.json").read_text(encoding="utf-8"))
    assert levels["days"][DATE] == "lean"
    # dream_level 与 dream_prep 同口径（同一天、同一素材量 → 同级别）
    assert dream_level(home=home, date=DATE)["level"] == "light"


# 契约 5：关卡——轻梦只许 diary.md，产出 repair → 整单拒收（越界产物被拦下）
def test_light_gate_rejects_repair(home):
    _write_raw(home, "local-llllllll", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)  # 记下当日清淡级别，关卡据此验收
    s = _staging(home)
    (s / "diary.md").write_text(_diary_text(), encoding="utf-8")
    (s / "repair.md").write_text(STAGE_LEDGER, encoding="utf-8")  # 越界
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("轻梦" in e for e in result["errors"])
    assert (s / "diary.md").exists()  # 拒收不搬家


# 契约 6：关卡——轻梦只许 diary.md，产出 changes.json → 整单拒收
def test_light_gate_rejects_changes(home):
    _write_raw(home, "local-llllllll", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)
    s = _staging(home)
    (s / "diary.md").write_text(_diary_text(), encoding="utf-8")
    (s / "changes.json").write_text('{"date": "' + DATE + '", "ops": []}', encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("轻梦" in e for e in result["errors"])


# 契约 7：关卡——轻梦只写 diary.md 通过，只搬 diary 不进 dreams/repair 与 SYNTHESIS
def test_light_gate_accepts_diary_only(home):
    _write_raw(home, "local-llllllll", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)
    s = _staging(home)
    (s / "diary.md").write_text(_diary_text(), encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert result["mode"] == "light"
    assert (home / "dreams" / f"{DATE}.md").exists()
    assert not (s / "diary.md").exists()          # 已搬走
    assert not (home / "dreams" / "SYNTHESIS.md").exists()
    assert not (home / "dreams" / "repair" / f"{DATE}.md").exists()


# 契约 8：关卡——旧账维护产出整份 SYNTHESIS.md → 整单拒收（不重写综合稿）
def test_maintenance_gate_rejects_full_synthesis(home):
    _set_prior_lean_days(home, "2026-11-28", "2026-11-29")
    _write_raw(home, "local-mmmmmmmm", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)
    s = _staging(home)
    (s / "diary.md").write_text(f"# {DATE} · 旧账维护\n\n> 轮次 1\n", encoding="utf-8")
    (s / "repair.md").write_text(STAGE_LEDGER, encoding="utf-8")
    (s / "SYNTHESIS.md").write_text("# SYNTHESIS 整份\n", encoding="utf-8")  # 越界
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("旧账维护" in e for e in result["errors"])


# 契约 9：config 回填分级阈值键（默认 5 / 3）
def test_config_backfills_level_keys(home):
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"workspace": str(home / "dreams"), "language": "zh"}),
                        encoding="utf-8")
    from plugin import config
    cfg, err = config.load_config(home)
    assert err == ""
    assert cfg["dream_full_turns_threshold"] == 5
    assert cfg["dream_lean_streak_threshold"] == 3


# 回归：旧账维护夜允许无 changes.json（或 ops 为空数组），只交 diary + repair
def test_maintenance_gate_allows_no_synthesis_changes(home):
    _set_prior_lean_days(home, "2026-11-28", "2026-11-29")
    _write_raw(home, "local-mmmmmmmm", [(f"{DATE}T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)
    s = _staging(home)
    (s / "diary.md").write_text(f"# {DATE} · 旧账维护\n\n> 轮次 1\n", encoding="utf-8")
    (s / "repair.md").write_text(STAGE_LEDGER, encoding="utf-8")
    res = dream_commit(DATE, home=home)
    assert res["ok"] is True, res
    assert not (home / "dreams" / "SYNTHESIS.md").exists()


# 回归：轮数不足 5 轮但保留字数 ≥ 2000 字时，仍判定为完整梦
def test_level_full_when_chars_abundant(home):
    _write_raw(home, "local-cccccccc", [
        (f"{DATE}T09:00:00+08:00", "需求分析", "x" * 2100),
    ])
    result = dream_prep(DATE, home=home)
    assert result["level"] == "full"
    assert result["turns_kept"] == 1
    assert result["chars_kept"] >= 2000
