"""v0.2.3 daily 条目类型、daily 段组装与三处记事引导面契约测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adapters.mcp.server import DreamingMCPServer  # noqa: E402
from core.dream import dream_prep  # noqa: E402
from core.journal import ENTRY_TYPES, Journal, TOOL_SCHEMA  # noqa: E402


def test_daily_type_in_schema_and_writable_via_native_and_mcp(tmp_path):
    assert "daily" in ENTRY_TYPES
    assert "daily" in TOOL_SCHEMA["parameters"]["properties"]["type"]["enum"]

    home = tmp_path / "home"
    j = Journal(home)
    out = json.loads(
        j.handle_tool_call("dreaming_record", {"type": "daily", "text": "下午去公园跑了五公里"}, session_id="s1")
    )
    assert out["ok"] is True and out["type"] == "daily"

    srv = DreamingMCPServer(home)
    mcp_res = srv._tool_record({"type": "daily", "text": "示例服务部署刚通过冒烟测试", "session_id": "s2"})
    assert mcp_res["ok"] is True and mcp_res["type"] == "daily"

    entries = [e for _i, e in j.read_entries()]
    assert [e["type"] for e in entries] == ["daily", "daily"]
    assert entries[0]["text"] == "下午去公园跑了五公里"
    assert entries[1]["text"] == "示例服务部署刚通过冒烟测试"


def test_dream_prep_includes_same_day_daily_entries_and_omits_when_empty(tmp_path):
    home = tmp_path / "home"
    # 无 daily 时不出现空节
    r_empty = dream_prep("2026-12-05", home=home)
    assert r_empty["ok"] is True
    assert r_empty["daily_entries"] == []
    assert "## 当日动态（daily）" not in Path(r_empty["output"]).read_text(encoding="utf-8")

    # 写入 12-05 当日 daily 与 12-04 隔日 daily（只应纳入 12-05 当日）
    jpath = home / "dreaming" / "journal.jsonl"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"v": 1, "ts": "2026-12-04T20:00:00+08:00", "session_id": "s1", "type": "daily", "text": "前一天晚饭吃了面"},
        {"v": 1, "ts": "2026-12-05T14:30:00+08:00", "session_id": "s1", "type": "daily", "text": "下午去健身房练背"},
        {"v": 1, "ts": "2026-12-05T15:00:00+08:00", "session_id": "s1", "type": "fact", "text": "测试端口为 18080"},
    ]
    jpath.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    r_hit = dream_prep("2026-12-05", home=home)
    assert r_hit["ok"] is True
    assert len(r_hit["daily_entries"]) == 1
    assert r_hit["daily_entries"][0]["text"] == "下午去健身房练背"
    pack = Path(r_hit["output"]).read_text(encoding="utf-8")
    assert "## 当日动态（daily）" in pack
    assert "下午去健身房练背" in pack
    assert "前一天晚饭吃了面" not in pack
