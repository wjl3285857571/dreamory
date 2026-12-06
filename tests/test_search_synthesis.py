"""v0.3.0 项 4：dreaming_search 扩展到综合稿（按节/按条目返回全文与出处）测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.search import RawSearch  # noqa: E402

SAMPLE_SYN = (
    "# SYNTHESIS · 长期理解综合稿\n\n"
    "## 索引\n"
    "- **1. 部署端口约定** — 二、怎么对他｜示例服务固定用 18080\n\n"
    "---\n\n"
    "## 二、怎么对他\n\n"
    "### 1. 部署端口约定\n"
    "**示例服务固定用 18080 端口。** 避免与本地其他服务冲突。（据 2026-12-06）\n\n"
    "## 附、去哪查\n\n"
    "- 接口规范见 docs/CORE_API.md。\n"
)


def test_search_synthesis_by_entry_and_section_alongside_raw(tmp_path):
    home = tmp_path / "home"
    (home / "dreams").mkdir(parents=True)
    (home / "dreams" / "SYNTHESIS.md").write_text(SAMPLE_SYN, encoding="utf-8")

    raw_dir = home / "dreaming" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "s1.jsonl").write_text(
        json.dumps({
            "v": 1, "type": "turn", "ts": "2026-12-06T10:00:00+08:00",
            "sid": "s1", "user": "18080 端口已经通了吗", "assistant": "通了",
        }, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    rs = RawSearch(home)
    # 1) 默认 all：同时命中综合稿条目全文 + raw 原文，来源层清晰区分
    res = rs.run({"query": "18080"})
    assert res["ok"] is True
    kinds = [r["kind"] for r in res["results"]]
    assert "synthesis" in kinds and "raw" in kinds
    syn_hit = next(r for r in res["results"] if r["kind"] == "synthesis")
    assert syn_hit["layer"] == "综合稿"
    assert syn_hit["section"] == "二、怎么对他"
    assert syn_hit["entry"] == "1. 部署端口约定"
    assert syn_hit["entry_id"] == "1"
    assert "避免与本地其他服务冲突" in syn_hit["text"]
    assert "SYNTHESIS.md" in syn_hit["citation"]

    # 2) 按节检索无子条目的附节
    sec_res = rs.run({"query": "CORE_API", "source": "synthesis"})
    assert sec_res["ok"] is True and len(sec_res["results"]) == 1
    assert sec_res["results"][0]["section"] == "附、去哪查"
    assert "docs/CORE_API.md" in sec_res["results"][0]["text"]
