"""v0.3.0 项 6：双模式（understanding / full）备料差异与 ## 事实区 豁免退休测试。"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core import config as cfg_mod  # noqa: E402
from core.dream import dream_prep  # noqa: E402
from core.retire import FACTS_SECTION_TITLE, update_entries  # noqa: E402


def test_understanding_mode_attaches_host_facts_marked_do_not_copy(tmp_path):
    home = tmp_path / "home"
    (home / "memories").mkdir(parents=True)
    (home / "memories" / "USER.md").write_text("# 用户档案\n常驻时区 UTC+8。\n", encoding="utf-8")
    assert cfg_mod.detect_host_synthesis_mode(home) == "understanding"

    res = dream_prep("2026-12-06", home=home)
    assert res["ok"] is True
    assert res["synthesis_mode"] == "understanding"
    pack = Path(res["output"]).read_text(encoding="utf-8")
    assert "已有，不许抄" in pack
    assert "常驻时区 UTC+8" in pack


def test_full_mode_prompts_facts_section_and_disables_reconcile(tmp_path):
    home = tmp_path / "home"
    assert cfg_mod.detect_host_synthesis_mode(home) == "full"
    cfg = cfg_mod.default_config(home)
    cfg["synthesis_mode"] = "full"
    cfg_mod.write_config(cfg, home)

    res = dream_prep("2026-12-06", home=home)
    assert res["ok"] is True
    assert res["synthesis_mode"] == "full"
    assert res["reconcile"]["skipped"] is True
    assert "本体模式" in res["reconcile"]["reason"]
    pack = Path(res["output"]).read_text(encoding="utf-8")
    assert "## 事实区" in pack
    assert "豁免零命中退休" in pack


def test_facts_section_is_exempt_from_25_night_auto_retire():
    state: dict = {"version": 1, "entries": {}}
    synth_entries = [
        {"section": "一、他是谁", "name": "普通条目", "body": "讨论过 postgres 与 redis 连接池。"},
        {"section": FACTS_SECTION_TITLE, "name": "常用路径", "body": "| 项目 | 路径 | 日期 |\n| demo | /opt/demo | 2026-12-06 |"},
    ]
    empty_material = {"date": "2026-12-06", "sources": []}
    start = datetime.date(2026, 11, 1)
    candidates: list[dict] = []
    for offset in range(26):
        day = (start + datetime.timedelta(days=offset)).isoformat()
        state, candidates = update_entries(state, synth_entries, empty_material, day)

    cand_names = [c["name"] for c in candidates]
    assert "普通条目" in cand_names
    assert "常用路径" not in cand_names
    assert state["entries"]["常用路径"]["auto_retire_eligible"] is False
