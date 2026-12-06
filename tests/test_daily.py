"""v0.2.3 daily 条目类型、daily 段组装与三处记事引导面契约测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adapters.hooks.hooks import deliver as hooks_deliver  # noqa: E402
from adapters.mcp.server import DreamingMCPServer  # noqa: E402
from adapters.native import DreamingMemoryProvider  # noqa: E402
from core import config as cfg_mod  # noqa: E402
from core.dream import dream_prep  # noqa: E402
from core.journal import (  # noqa: E402
    DAILY_HEADER,
    ENTRY_TYPES,
    JOURNAL_HEADER,
    Journal,
    TOOL_SCHEMA,
)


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


def _write_journal_rows(home: Path, rows: list[dict]) -> None:
    jpath = home / "dreaming" / "journal.jsonl"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def test_daily_section_window_dedupe_and_same_session_increment(tmp_path):
    import datetime

    home = tmp_path / "home"
    tz = datetime.timezone(datetime.timedelta(hours=8))
    now = datetime.datetime(2026, 12, 6, 18, 0, 0, tzinfo=tz)
    t_old = (now - datetime.timedelta(hours=30)).isoformat()
    t_in1 = (now - datetime.timedelta(hours=5)).isoformat()
    t_in2 = (now - datetime.timedelta(hours=2)).isoformat()
    t_in3 = (now - datetime.timedelta(hours=1)).isoformat()

    _write_journal_rows(home, [
        {"v": 1, "ts": t_old, "session_id": "writer", "type": "fact", "text": "超过24小时的旧事实"},
        {"v": 1, "ts": t_in1, "session_id": "writer", "type": "daily", "text": "下午去操场慢跑"},
        {"v": 1, "ts": t_in2, "session_id": "writer", "type": "decision", "text": "接口超时统一设为15秒"},
        {"v": 1, "ts": t_in3, "session_id": "writer", "type": "fix", "text": "修复空指针边界"},
    ])

    j = Journal(home)
    cfg, _ = cfg_mod.load_config(home)
    assert cfg["daily_max_chars"] == 2000

    # 新会话 sess-a 首次递送：daily 段含 24h 内 daily/decision，增量段含旧 fact 与 fix，互不重复
    first = j.deliver("sess-a", cfg, now=now)
    assert DAILY_HEADER in first and JOURNAL_HEADER in first
    daily_part, inc_part = first.split(JOURNAL_HEADER, 1)
    assert "下午去操场慢跑" in daily_part
    assert "接口超时统一设为15秒" in daily_part
    assert "超过24小时的旧事实" not in daily_part
    assert "修复空指针边界" not in daily_part

    assert "超过24小时的旧事实" in inc_part
    assert "修复空指针边界" in inc_part
    assert "下午去操场慢跑" not in inc_part
    assert "接口超时统一设为15秒" not in inc_part

    # 同会话 sess-a 第二次递送（无新条目）→ 空串，绝不重发
    assert j.deliver("sess-a", cfg, now=now) == ""

    # 期间 writer 新增一条 daily → sess-a 仅补发这一条新条目
    t_new = (now - datetime.timedelta(minutes=5)).isoformat()
    with (home / "dreaming" / "journal.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(
            {"v": 1, "ts": t_new, "session_id": "writer", "type": "daily", "text": "晚饭吃了番茄炒蛋"},
            ensure_ascii=False,
        ) + "\n")
    third = j.deliver("sess-a", cfg, now=now)
    assert DAILY_HEADER in third
    assert "晚饭吃了番茄炒蛋" in third
    assert "下午去操场慢跑" not in third
    assert JOURNAL_HEADER not in third

    # 另一个全新会话 sess-b → 拿到完整 24h 窗口（3 条）
    fresh = j.deliver("sess-b", cfg, now=now)
    assert "下午去操场慢跑" in fresh
    assert "接口超时统一设为15秒" in fresh
    assert "晚饭吃了番茄炒蛋" in fresh


def test_daily_section_drops_oldest_explicitly_when_over_budget(tmp_path):
    import datetime

    home = tmp_path / "home"
    tz = datetime.timezone(datetime.timedelta(hours=8))
    now = datetime.datetime(2026, 12, 6, 18, 0, 0, tzinfo=tz)
    rows = [
        {
            "v": 1,
            "ts": (now - datetime.timedelta(hours=5 - i)).isoformat(),
            "session_id": "writer",
            "type": "daily",
            "text": f"动态条目第{i}条：这里是一段用于触发字符上限的占位内容文本",
        }
        for i in range(1, 6)
    ]
    _write_journal_rows(home, rows)

    j = Journal(home)
    out = j.deliver("reader", {"daily_max_chars": 160, "journal_max_chars": 4000}, now=now)
    assert DAILY_HEADER in out
    assert "动态条目第5条" in out  # 最新的必须保留
    assert "动态条目第1条" not in out  # 最旧的先丢
    assert "条更早的未显示）" in out  # 明示丢弃，绝不静默截断
    assert JOURNAL_HEADER not in out  # 被丢弃的 daily 条目也不得泄漏进增量段


def test_daily_section_omitted_when_no_daily_entries(tmp_path):
    home = tmp_path / "home"
    _write_journal_rows(home, [
        {"v": 1, "ts": "2026-12-06T12:00:00+08:00", "session_id": "writer", "type": "fix", "text": "仅有一条修复"},
    ])
    out = Journal(home).deliver("reader", {"daily_max_chars": 2000, "journal_max_chars": 4000})
    assert DAILY_HEADER not in out
    assert JOURNAL_HEADER in out
    assert "仅有一条修复" in out


def test_all_three_delivery_surfaces_include_daily_section(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    Journal(home).append("writer", "daily", "下午完成了单元测试重构")

    # 1) 原生 prefetch
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize("native-reader", agent_identity="default")
    native_out = p.prefetch("q", session_id="native-reader")
    assert DAILY_HEADER in native_out and "下午完成了单元测试重构" in native_out

    # 2) MCP dreaming_get_delivery
    srv = DreamingMCPServer(home)
    mcp_out = srv._tool_get_delivery({"session_id": "mcp-reader"})
    assert mcp_out["delivered"] is True
    assert DAILY_HEADER in mcp_out["text"] and "下午完成了单元测试重构" in mcp_out["text"]

    # 3) Hooks deliver 原语
    hooks_out = hooks_deliver("hooks-reader", home)
    assert DAILY_HEADER in hooks_out and "下午完成了单元测试重构" in hooks_out


def test_three_guidance_surfaces_share_recording_rules(tmp_path):
    from adapters.native import PROMPT_BLOCK
    from core.journal import RECORDING_RULES

    srv = DreamingMCPServer(tmp_path / "mcp-home")
    mcp_desc = srv._tools["dreaming_record"]["description"]
    guide_text = (REPO_ROOT / "docs" / "HOOK_SELF_ADAPT.md").read_text(encoding="utf-8")

    for surface_name, text in (
        ("native PROMPT_BLOCK", PROMPT_BLOCK),
        ("MCP dreaming_record", mcp_desc),
        ("docs/HOOK_SELF_ADAPT.md", guide_text),
    ):
        assert RECORDING_RULES in text, f"{surface_name} 缺少统一的记事触发规则"
        assert "daily" in text and "过期不沉淀" in text, surface_name
        assert "fact" in text and "decision" in text and "fix" in text, surface_name
