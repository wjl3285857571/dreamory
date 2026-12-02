"""契约测试 · 项三：晋升明规则（记事 → 综合稿）。

口径参照 docs/TASK-evolution-batch2.md §三。所有用例在隔离 HERMES_HOME（pytest tmp_path）
下运行，绝不触碰生产 ~/.hermes。晋升候选计算只读，不写任何文件。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.dream import dream_prep  # noqa: E402
from plugin.strength import (  # noqa: E402
    StrengthLedger,
    promote_cross_day_threshold,
    promote_cross_session_threshold,
    promote_use_count_threshold,
    promotion_candidates,
)

DATE = "2026-11-30"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _journal_entry(sid: str, ts: str, text: str, etype: str = "fact") -> dict:
    return {"v": 1, "ts": ts, "session_id": sid, "type": etype, "text": text}


def _write_journal(home: Path, entries: list[dict]) -> Path:
    p = home / "dreaming" / "journal.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries),
                 encoding="utf-8")
    return p


def _by_text(cands: list[dict], text: str) -> dict:
    return next(c for c in cands if c["text"] == text)


# 契约 1：同一事实跨天、跨会话被分组，被引用次数求和，跨天/跨会话达标 → 提名
def test_promotion_groups_same_fact_across_days_and_sessions(home):
    e1 = _journal_entry("sess-a", "2026-11-29T09:00:00+08:00", "海鸥端口 18422")
    e2 = _journal_entry("sess-b", "2026-11-30T10:00:00+08:00", "海鸥端口 18422")
    _write_journal(home, [e1, e2])
    ledger = StrengthLedger(home)
    ledger.record_journal_delivery([e1, e2], now=_dt("2026-12-02T10:00:00+08:00"))
    c = _by_text(promotion_candidates(home), "海鸥端口 18422")
    assert c["use_count"] == 2
    assert c["distinct_days"] == 2
    assert c["distinct_sessions"] == 2
    assert c["meets_cross_day"] is True
    assert c["nominated"] is True
    assert len(c["sources"]) == 2           # 出处：两个会话/两条原文指针
    assert {s["session_id"] for s in c["sources"]} == {"sess-a", "sess-b"}


# 契约 2：被引用次数单独达标（单天单会话但被递送 ≥2 次）→ 提名
def test_promotion_use_count_alone(home):
    e = _journal_entry("sess-a", "2026-11-30T09:00:00+08:00", "被反复引用的事实")
    _write_journal(home, [e])
    ledger = StrengthLedger(home)
    now = _dt("2026-12-02T10:00:00+08:00")
    ledger.record_journal_delivery([e], now=now)
    ledger.record_journal_delivery([e], now=now)
    ledger.record_journal_delivery([e], now=now)
    c = _by_text(promotion_candidates(home), "被反复引用的事实")
    assert c["use_count"] == 3
    assert c["distinct_days"] == 1
    assert c["meets_use_count"] is True
    assert c["meets_cross_day"] is False
    assert c["nominated"] is True


# 契约 3：误升抽查——只出现一次、从未被引用的事实不得提名（避免误升）
def test_promotion_no_false_promotion_single_use(home):
    e = _journal_entry("sess-a", "2026-11-30T09:00:00+08:00", "一次性事实")
    _write_journal(home, [e])
    c = _by_text(promotion_candidates(home), "一次性事实")
    assert c["use_count"] == 0
    assert c["distinct_days"] == 1
    assert c["distinct_sessions"] == 1
    assert c["meets_use_count"] is False
    assert c["meets_cross_day"] is False
    assert c["nominated"] is False


# 契约 4：session_end 条目被排除（机械条目不参与晋升）
def test_promotion_excludes_session_end(home):
    _write_journal(home, [
        _journal_entry("sess-a", "2026-11-30T09:00:00+08:00", "3 turns, ended", "session_end"),
    ])
    assert promotion_candidates(home) == []


# 契约 5：晋升候选计算只读，不写任何文件、不建 strength.json
def test_promotion_candidates_read_only(home):
    e = _journal_entry("sess-a", "2026-11-30T09:00:00+08:00", "只读事实")
    jpath = _write_journal(home, [e])
    before = jpath.read_bytes()
    promotion_candidates(home)
    assert jpath.read_bytes() == before
    assert not (home / "dreams" / "strength.json").exists()


# 契约 6：dream_prep 把「晋升提名参考」写进备料包 + 结果 dict 带晋升字段
def test_dream_prep_renders_promotion_section(home):
    _write_journal(home, [_journal_entry("sess-a", "2026-11-30T09:00:00+08:00", "海鸥端口 18422")])
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert "promotion_candidates" in result
    assert result["promote_use_count_threshold"] == 2
    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "晋升提名参考" in text
    assert "海鸥端口 18422" in text


# 契约 7：config 回填晋升阈值键（默认 2/2/2）
def test_config_backfills_promotion_keys(home):
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"workspace": str(home / "dreams"), "language": "zh"}),
                        encoding="utf-8")
    from plugin import config
    cfg, err = config.load_config(home)
    assert err == ""
    assert promote_use_count_threshold(cfg) == 2
    assert promote_cross_day_threshold(cfg) == 2
    assert promote_cross_session_threshold(cfg) == 2
    assert cfg["promote_use_count_threshold"] == 2


# 契约 8：晋升明规则写进两个做梦写作提示
def test_prompt_files_contain_promotion_rules():
    for name in ("dream_prompt.md", "dream_prompt_consolidate.md"):
        text = (REPO_ROOT / "plugin" / name).read_text(encoding="utf-8")
        assert "晋升明规则" in text
        assert "满足其一可提名" in text
        assert "给出处" in text


def _dt(s: str):
    import datetime
    return datetime.datetime.fromisoformat(s)
