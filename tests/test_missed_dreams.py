"""漏梦检测（missed_dream_dates）、醒时轻量提示与备料包待补跑清单测试。"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.delivery import SynthesisDelivery  # noqa: E402
from core.dream import dream_prep, missed_dream_dates  # noqa: E402


def _write_raw(home: Path, sid: str, dates: list[str]) -> None:
    raw_dir = home / "dreaming" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps({"ts": f"{d}T12:00:00+08:00", "sid": sid, "user": f"msg {d}", "assistant": "ok"})
        for d in dates
    ]
    (raw_dir / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_missed_dream_dates_detects_gaps_within_window(tmp_path):
    home = tmp_path / "home"
    today = datetime.date(2026, 12, 4)
    # 12-04 今天不算；12-03 / 12-02 缺日记；12-01 已有日记；11-20 超出 7 天窗口不算
    _write_raw(home, "s1", ["2026-12-04", "2026-12-03", "2026-12-02", "2026-12-01", "2026-11-20"])
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    (home / "dreams" / "2026-12-01.md").write_text("# 2026-12-01\n", encoding="utf-8")

    assert missed_dream_dates(home, lookback_days=7, today=today) == ["2026-12-02", "2026-12-03"]


def test_missed_dream_dates_ignores_corrupt_jsonl(tmp_path):
    home = tmp_path / "home"
    raw_dir = home / "dreaming" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "bad.jsonl").write_text("{not-json\n\n", encoding="utf-8")
    assert missed_dream_dates(home, today=datetime.date(2026, 12, 4)) == []


def test_delivery_appends_notice_only_when_missed_dreams_exist(tmp_path):
    home = tmp_path / "home"
    dreams = home / "dreams"
    dreams.mkdir(parents=True, exist_ok=True)
    syn = "# SYNTHESIS\n\n## 索引\n- **条一** — 一、节\n\n## 一、节\n\n### 条一\n正文。\n"
    (dreams / "SYNTHESIS.md").write_text(syn, encoding="utf-8")

    delivery = SynthesisDelivery(home)
    cfg = {"workspace": str(dreams), "prefetch_strategy": "every_turn"}

    # 无漏梦：返回原文一字不变
    assert delivery.prefetch("hi", session_id="s1", config=cfg) == syn

    # 造一条昨天的 raw 原文但无日记 → 递送末尾带轻量提示
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    _write_raw(home, "s1", [yesterday])
    out = delivery.prefetch("hi", session_id="s1", config=cfg)
    assert out.startswith(syn)
    assert "[dreamory 提示]" in out
    assert yesterday in out

    # 补上日记后提示自动消失
    (dreams / f"{yesterday}.md").write_text(f"# {yesterday}\n", encoding="utf-8")
    assert delivery.prefetch("hi", session_id="s1", config=cfg) == syn


def test_dream_prep_surfaces_earlier_missed_dates(tmp_path):
    home = tmp_path / "home"
    today = datetime.date.today()
    d1 = (today - datetime.timedelta(days=1)).isoformat()
    d2 = (today - datetime.timedelta(days=2)).isoformat()
    _write_raw(home, "s1", [d2, d1])

    res = dream_prep(d1, home=home)
    assert res["ok"] is True, res
    assert res["missed_dates"] == [d2]
    pack = Path(res["output"]).read_text(encoding="utf-8")
    assert "漏梦待补跑" in pack
    assert d2 in pack
