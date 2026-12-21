"""v0.3.0 项 3：五段简报组装、新鲜度兜底、条目级去重、告警降级与旧配置兼容测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core import config as cfg_mod  # noqa: E402
from core.delivery import (  # noqa: E402
    CHANGES_HEADER,
    DELIVERY_WARNINGS_FILENAME,
    DREAM_HEADER,
    assemble_delivery,
)
from core.dream import save_section_state  # noqa: E402
from core.journal import DAILY_HEADER, JOURNAL_HEADER, Journal  # noqa: E402

SYNTH_NEW = (
    "# SYNTHESIS · 长期理解综合稿\n\n"
    "## 索引\n"
    "- **条一** — 一、他是谁｜结论一\n"
    "- **条二** — 二、怎么对他｜结论二\n"
    "- **条三** — 三、我的毛病｜结论三\n"
    "- **条四** — 四、悬着的事｜结论四\n\n"
    "---\n\n"
    "## 一、他是谁\n\n"
    "### 条一\n**结论一。** " + "甲" * 120 + "\n\n"
    "## 二、怎么对他\n\n"
    "### 条二\n**结论二。** " + "乙" * 120 + "\n\n"
    "## 三、我的毛病\n\n"
    "### 条三\n**结论三。** " + "丙" * 120 + "\n\n"
    "## 四、悬着的事\n\n"
    "### 条四\n**结论四。** " + "丁" * 120 + "\n"
)


def _setup_home(home: Path) -> None:
    dreams = home / "dreams"
    dreams.mkdir(parents=True, exist_ok=True)
    (dreams / "SYNTHESIS.md").write_text(SYNTH_NEW, encoding="utf-8")
    (dreams / "DREAM.md").write_text(
        "# 2026-12-06 反思\n\n## 察觉\n状态良好。\n\n## 自省\n无新复发。\n\n## 进展\n推进顺利。\n\n## 悬着的\n待验收。\n",
        encoding="utf-8",
    )
    save_section_state(home, {
        "version": 1,
        "entries": {},
        "nights": [
            {"date": "2026-12-04", "changed": ["条一"]},
            {"date": "2026-12-05", "changed": ["条二"]},
            {"date": "2026-12-06", "changed": ["条三"]},
        ],
    })


def test_five_sections_order_and_entry_level_dedupe(tmp_path):
    home = tmp_path / "home"
    _setup_home(home)
    j = Journal(home)
    j.append("writer", "daily", "下午完成了模块测试")
    j.append("writer", "fix", "修复了边界问题")
    cfg, _ = cfg_mod.load_config(home)

    out1 = assemble_delivery(home, "sess-1", cfg)
    # 五段顺序：索引 → 变化条目 → DREAM → daily → 记事增量
    p_idx = out1.index("## 索引")
    p_chg = out1.index(CHANGES_HEADER)
    p_drm = out1.index(DREAM_HEADER)
    p_dly = out1.index(DAILY_HEADER)
    p_inc = out1.index(JOURNAL_HEADER)
    assert p_idx < p_chg < p_drm < p_dly < p_inc
    # 未变化的「条四」正文不在简报中，只在索引里出现
    assert "丁" * 50 not in out1
    assert "**条四**" in out1
    # 3 晚变化条目都在变化段
    assert "### 条三" in out1 and "### 条二" in out1 and "### 条一" in out1

    # 同会话第二轮无变化 → 返回空
    assert assemble_delivery(home, "sess-1", cfg) == ""

    # 同一会话期间新增一条实质变化（条四）→ 只补发「条四」，不重发索引、DREAM 和已发过的条一~三
    save_section_state(home, {
        "version": 1,
        "entries": {},
        "nights": [
            {"date": "2026-12-05", "changed": ["条二"]},
            {"date": "2026-12-06", "changed": ["条三"]},
            {"date": "2026-12-07", "changed": ["条四"]},
        ],
    })
    out2 = assemble_delivery(home, "sess-1", cfg)
    assert "### 条四" in out2
    assert "### 条三" not in out2 and "### 条二" not in out2
    assert "## 索引" not in out2
    assert DREAM_HEADER not in out2


def test_changes_freshness_fallback_keeps_latest_night_and_announces_older(tmp_path):
    home = tmp_path / "home"
    _setup_home(home)
    cfg, _ = cfg_mod.load_config(home)
    # 设很紧的 changes_max_chars：最新一晚（条三）必须保全文，最旧一晚（条一）退回索引结论行并明示
    cfg["changes_max_chars"] = 220

    out = assemble_delivery(home, "sess-tight", cfg)
    assert "### 条三" in out and "丙" * 100 in out  # 昨晚全保，绝不砍
    assert "### 条一" not in out  # 最旧一晚退回索引行
    assert "条较早变化仅附索引结论" in out  # 明示未附条数
    # v0.3.3：已退回索引结论的条目同样计入已送达，下一轮不再重复补推全文
    assert assemble_delivery(home, "sess-tight", cfg) == ""


def test_max_prefetch_chars_warns_without_truncating_and_legacy_on_change_maps(tmp_path):
    home = tmp_path / "home"
    _setup_home(home)
    cfg, _ = cfg_mod.load_config(home)
    cfg["prefetch_strategy"] = "on_change"  # 旧配置兼容映射
    cfg["max_prefetch_chars"] = 200  # 故意小于简报长度：只告警不截断

    out = assemble_delivery(home, "sess-legacy", cfg)
    assert "截断标记" not in out
    assert "### 条三" in out and DREAM_HEADER in out
    # 告警已写入 delivery_warnings.json 与 dev.log
    wpath = home / "dreaming" / DELIVERY_WARNINGS_FILENAME
    assert wpath.is_file()
    warnings = json.loads(wpath.read_text(encoding="utf-8"))
    assert any(w["session_id"] == "sess-legacy" and w["chars"] > 200 for w in warnings)
    dev_log = (home / "dreaming" / "dev.log").read_text(encoding="utf-8")
    assert "on_change 已兼容映射为 index_plus_changes" in dev_log
