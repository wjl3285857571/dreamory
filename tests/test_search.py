"""契约测试 · 项六：醒时原文检索工具（只读）。

口径参照 docs/TASK-evolution-batch2.md §六。所有用例在隔离 HERMES_HOME
（pytest tmp_path）下运行，绝不触碰生产 ~/.hermes。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin.search import RawSearch, TOOL_NAME, TOOL_SCHEMA  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write_jsonl(path: Path, objs: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs),
                    encoding="utf-8")


def _raw_turn(sid: str, ts: str, user: str, assistant: str, turn: int = 1) -> dict:
    return {"v": 1, "type": "turn", "ts": ts, "session_id": sid,
            "user": user, "assistant": assistant, "turn": turn}


def _journal_entry(sid: str, ts: str, text: str, etype: str = "fact") -> dict:
    return {"v": 1, "ts": ts, "session_id": sid, "type": etype, "text": text}


def _make_search(home: Path) -> RawSearch:
    return RawSearch(home)


# 契约 1：raw 命中 → 带会话 id + ts + 片段；结果来源标注「原文检索」
def test_raw_hit_returns_provenance(home):
    _write_jsonl(home / "dreaming" / "raw" / "sess-a.jsonl", [
        _raw_turn("sess-a", "2026-11-30T09:00:00+08:00",
                  "测试项目海鸥的部署端口是多少", "是 18422，记一下", turn=1),
    ])
    r = _make_search(home).search("海鸥")
    assert r["ok"] is True
    assert r["source"] == "原文检索"
    assert r["hits"] == 1 and r["returned"] == 1
    hit = r["results"][0]
    assert hit["kind"] == "raw"
    assert hit["session_id"] == "sess-a"
    assert hit["ts"] == "2026-11-30T09:00:00+08:00"
    assert hit["field"] in ("user", "assistant")
    assert "海鸥" in hit["snippet"]


# 契约 2：journal 命中（本机 + peer），出处正确
def test_journal_and_peer_hit(home):
    _write_jsonl(home / "dreaming" / "journal.jsonl", [
        _journal_entry("sess-j", "2026-11-30T10:00:00+08:00", "测试项目海鸥的部署端口是 18422"),
    ])
    _write_jsonl(home / "dreaming" / "journal-peer.jsonl", [
        _journal_entry("beta-sess", "2026-11-30T11:00:00+08:00", "BETA 侧海鸥登录已解决"),
    ])
    r = _make_search(home).search("海鸥")
    assert r["hits"] == 2
    kinds = {h["kind"] for h in r["results"]}
    assert kinds == {"journal", "journal_peer"}
    by_kind = {h["kind"]: h for h in r["results"]}
    assert by_kind["journal"]["session_id"] == "sess-j"
    assert by_kind["journal_peer"]["session_id"] == "beta-sess"


# 契约 3：raw-peer 命中（peer 同步来的副本）
def test_raw_peer_hit(home):
    _write_jsonl(home / "dreaming" / "raw-peer" / "beta-aaaa.jsonl", [
        _raw_turn("beta-aaaa", "2026-11-30T08:00:00+08:00",
                  "灯塔项目今天上线", "部署到了 18422 端口", turn=1),
    ])
    r = _make_search(home).search("灯塔")
    assert r["hits"] == 1
    assert r["results"][0]["kind"] == "raw_peer"
    assert r["results"][0]["session_id"] == "beta-aaaa"


# 契约 4：时间范围过滤（since / until 含边界）
def test_time_range_filter(home):
    _write_jsonl(home / "dreaming" / "journal.jsonl", [
        _journal_entry("s1", "2026-11-29T10:00:00+08:00", "海鸥部署在旧端口"),
        _journal_entry("s2", "2026-11-30T10:00:00+08:00", "海鸥部署端口改为 18422"),
        _journal_entry("s3", "2026-12-01T10:00:00+08:00", "海鸥又迁了一次"),
    ])
    r = _make_search(home).search("海鸥", since="2026-11-30", until="2026-11-30")
    assert r["hits"] == 1
    assert r["results"][0]["session_id"] == "s2"
    # ISO 边界（含）：只取 11-30 当天
    r2 = _make_search(home).search("海鸥", since="2026-11-30T00:00:00+08:00",
                                   until="2026-11-30T23:59:59+08:00")
    assert r2["hits"] == 1


# 契约 5：多关键词 = AND，大小写不敏感
def test_multi_keyword_and_and_case_insensitive(home):
    _write_jsonl(home / "dreaming" / "journal.jsonl", [
        _journal_entry("s1", "2026-11-30T10:00:00+08:00", "Port 18422 fixed"),
        _journal_entry("s2", "2026-11-30T11:00:00+08:00", "18422 port changed"),
    ])
    r = _make_search(home).search("PORT 18422")
    assert r["hits"] == 2  # 大小写不敏感，两个都含 port 与 18422
    r2 = _make_search(home).search("port 99999")
    assert r2["hits"] == 0


# 契约 6：双限（条数 + 总字符）截断
def test_double_limit_truncates(home):
    entries = [_journal_entry(f"s{i}", "2026-11-30T10:00:00+08:00",
                              f"海鸥事实第 {i} 号：" + "长内容" * 40)
               for i in range(30)]
    _write_jsonl(home / "dreaming" / "journal.jsonl", entries)
    r = _make_search(home).search("海鸥", max_results=5, max_chars=500)
    assert r["hits"] == 30
    assert r["returned"] <= 5
    assert r["truncated"] is True
    total = sum(len(h["snippet"]) for h in r["results"])
    assert total <= 500


# 契约 7：搜不到 → ok=True、空结果、note 提示「不知道」，绝不编造
def test_not_found_returns_empty_with_note(home):
    _write_jsonl(home / "dreaming" / "journal.jsonl", [
        _journal_entry("s1", "2026-11-30T10:00:00+08:00", "与关键词无关的内容"),
    ])
    r = _make_search(home).search("不存在的关键词xyz")
    assert r["ok"] is True
    assert r["hits"] == 0 and r["returned"] == 0 and r["results"] == []
    assert "不知道" in r["note"]


# 契约 8：只读——检索前后 home 全树哈希快照一致（不写文件、不改状态）
def _home_snapshot(root: Path) -> dict:
    snap = {}
    if not root.is_dir():
        return snap
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        data = p.read_bytes()
        snap[str(p.relative_to(root))] = (len(data), hashlib.sha256(data).hexdigest(),
                                          p.stat().st_mtime_ns)
    return snap


def test_search_is_read_only(home):
    _write_jsonl(home / "dreaming" / "raw" / "sess-a.jsonl", [
        _raw_turn("sess-a", "2026-11-30T09:00:00+08:00", "海鸥端口", "18422", turn=1),
    ])
    _write_jsonl(home / "dreaming" / "journal.jsonl", [
        _journal_entry("sess-j", "2026-11-30T10:00:00+08:00", "海鸥已部署"),
    ])
    before = _home_snapshot(home)
    s = _make_search(home)
    s.search("海鸥")
    s.search("找不到")
    s.handle_tool_call(TOOL_NAME, {"query": "海鸥", "since": "2026-11-30"})
    after = _home_snapshot(home)
    assert after == before  # 没有任何文件新增/被改/被删


# 附加：工具 schema 形状 + 未知工具名 + 缺 query
def test_tool_schema_shape():
    assert set(TOOL_SCHEMA) == {"name", "description", "parameters"}
    assert TOOL_SCHEMA["name"] == TOOL_NAME


def test_handle_tool_call_unknown_and_missing_query(home):
    s = _make_search(home)
    out = json.loads(s.handle_tool_call("dreaming_bogus", {"query": "x"}))
    assert out["ok"] is False and out["error"] == "unknown tool: dreaming_bogus"
    out2 = json.loads(s.handle_tool_call(TOOL_NAME, {}))
    assert out2["ok"] is False and "query" in out2["error"]


# 附加：provider 集成——schema 注册两个工具，handle_tool_call 路由检索
def test_provider_registers_search_tool(home):
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize("sess-x", agent_identity="default")
    schemas = p.get_tool_schemas()
    assert {s["name"] for s in schemas} == {"dreaming_record", TOOL_NAME}
    _write_jsonl(home / "dreaming" / "journal.jsonl", [
        _journal_entry("writer", "2026-11-30T10:00:00+08:00", "海鸥端口 18422"),
    ])
    out = json.loads(p.handle_tool_call(TOOL_NAME, {"query": "海鸥"}))
    assert out["ok"] is True and out["source"] == "原文检索"
    assert out["hits"] == 1
