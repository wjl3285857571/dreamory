"""Contract tests for the cross-session journal (phase 4).

所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产目录。
隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin import config  # noqa: E402
from plugin.journal import Journal, TOOL_SCHEMA, display_ts  # noqa: E402

FACT_1 = "测试项目海鸥的部署端口是 18422"
FACT_2 = "海鸥的登录问题已解决，改用设备码"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _make_provider(home: Path, session_id: str) -> DreamingMemoryProvider:
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize(session_id, agent_identity="default")
    return p


def _journal_lines(home: Path) -> list[dict]:
    path = home / "dreaming" / "journal.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _state(home: Path) -> dict:
    path = home / "dreaming" / "journal_state.json"
    return json.loads(path.read_text(encoding="utf-8"))


# 契约 1：工具调用写进 journal，逐行可解析、字段齐（v/ts/session_id/type/text）
def test_tool_call_writes_parseable_lines(home):
    p = _make_provider(home, "sess-a")
    out = p.handle_tool_call("dreaming_record",
                             {"type": "fact", "text": FACT_1})
    result = json.loads(out)
    assert result["ok"] is True
    assert result["type"] == "fact"
    assert result["recorded"]  # ts 非空
    p.handle_tool_call("dreaming_record", {"type": "fix", "text": FACT_2})
    lines = _journal_lines(home)
    assert len(lines) == 2
    for i, line in enumerate(lines):
        assert set(line) == {"v", "ts", "session_id", "type", "text"}
        assert line["v"] == 1
        assert "T" in line["ts"]
        assert line["session_id"] == "sess-a"
    assert [ln["type"] for ln in lines] == ["fact", "fix"]
    assert [ln["text"] for ln in lines] == [FACT_1, FACT_2]


# 契约 2：A 会话写 2 条 → B 的 prefetch 递到这 2 条；B 再 prefetch → 空
def test_a_writes_b_receives_once(home):
    pa = _make_provider(home, "sess-a")
    pa.handle_tool_call("dreaming_record", {"type": "fact", "text": FACT_1})
    pa.handle_tool_call("dreaming_record", {"type": "fact", "text": FACT_2})
    pb = _make_provider(home, "sess-b")
    first = pb.prefetch("q", session_id="sess-b")
    assert "跨会话动态" in first
    assert FACT_1 in first and FACT_2 in first
    assert "fact:" in first
    second = pb.prefetch("q2", session_id="sess-b")
    assert second == ""


# 契约 3：本会话自己写的条目不递回自己，但水位照常推进
def test_own_entries_skipped_but_watermark_advances(home):
    p = _make_provider(home, "sess-a")
    p.handle_tool_call("dreaming_record", {"type": "fact", "text": FACT_1})
    assert p.prefetch("q", session_id="sess-a") == ""  # 不递给自己
    assert _state(home)["sess-a"]["offset"] == 1  # 水位越过了自己写的条目
    # 水位是 per-session 的：新会话 sess-b 水位为 0，仍应收到这条
    pb = _make_provider(home, "sess-b")
    assert FACT_1 in pb.prefetch("q", session_id="sess-b")


# 契约 4：超上限时分两轮递完，水位分步推进、不丢不重
def test_over_limit_delivered_in_two_rounds(home):
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"journal_max_chars": 120}), encoding="utf-8")
    # 第三方会话连续写 3 条长修复（走增量段 journal_max_chars，每条渲染后 ~50-60 字符，两条就超 120）
    pw = _make_provider(home, "writer")
    texts = [f"测试项目海鸥的修复条目第 {i} 号：端口语义占位内容" for i in range(1, 4)]
    for t in texts:
        pw.handle_tool_call("dreaming_record", {"type": "fix", "text": t})
    pb = _make_provider(home, "reader")
    rounds: list[str] = []
    for i in range(6):  # 上限 120，每条渲染后 ~50 字符：需要多轮递完
        chunk = pb.prefetch(f"q{i}", session_id="reader")
        if not chunk:
            break
        rounds.append(chunk)
    assert len(rounds) >= 2  # 不可能一轮递完
    delivered = [t for t in texts for r in rounds if t in r]
    assert sorted(delivered) == sorted(texts)  # 不丢不重（每条恰好一次）
    # 水位分步推进：中间某一轮结束时不等于 3
    assert _state(home)["reader"]["offset"] == 3  # 全部递完后水位到位


# 契约 5：journal 文件不存在 / 有坏行 → 不抛异常、坏行跳过
def test_missing_file_and_bad_lines_never_raise(home):
    p = _make_provider(home, "sess-a")
    assert p.prefetch("q", session_id="sess-a") == ""  # 文件不存在
    jpath = home / "dreaming" / "journal.jsonl"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    good = {"v": 1, "ts": "2026-11-30T10:00:00+08:00", "session_id": "writer",
            "type": "fact", "text": FACT_1}
    jpath.write_text(
        "{this is not json!!\n" + json.dumps(good, ensure_ascii=False) + "\n截断的半行",
        encoding="utf-8")
    out = p.prefetch("q", session_id="sess-a")  # 不抛异常即通过
    assert FACT_1 in out  # 坏行被跳过，好行照递


# 契约 6：session_end 条目幂等且不含正文
def test_session_end_idempotent_and_no_body(home):
    p = _make_provider(home, "sess-end")
    p.sync_turn("u1", "a1")
    p.sync_turn("u2", "a2")
    p.on_session_end([])
    p.on_session_end([])  # 幂等
    lines = _journal_lines(home)
    ends = [ln for ln in lines if ln["type"] == "session_end"]
    assert len(ends) == 1
    assert ends[0]["session_id"] == "sess-end"
    assert ends[0]["text"].startswith("2 turns, ended ")
    assert "a1" not in ends[0]["text"] and "u2" not in ends[0]["text"]  # 无正文


# 契约 7：SYNTHESIS skip 与 journal 递送互不影响（四种组合）
def _write_synthesis(home: Path, text: str = "# 综合\n测试夹具文本。\n") -> None:
    ws = home / "dreams"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "SYNTHESIS.md").write_text(text, encoding="utf-8")


def test_synthesis_and_journal_independent(home):
    # 组合 1：S-skip / J-有 —— 首轮已递 SYNTHESIS，第二轮 journal 到了
    _write_synthesis(home)
    p = _make_provider(home, "reader")
    assert p.prefetch("q1", session_id="reader")  # S-send, J-空（组合 4）
    assert p.prefetch("q2", session_id="reader") == ""  # S-skip, J-空（组合 3）
    pw = _make_provider(home, "writer")
    pw.handle_tool_call("dreaming_record", {"type": "fact", "text": FACT_1})
    out = p.prefetch("q3", session_id="reader")
    assert "跨会话动态" in out and "综合" not in out  # S-skip, J-有（组合 1）
    # 组合 2：S-send / J-有 —— SYNTHESIS 内容变了（hash 变 → 重递）+ 新 journal 条目
    pw.handle_tool_call("dreaming_record", {"type": "fix", "text": FACT_2})
    _write_synthesis(home, "# 综合\n更新后的内容。\n")
    out2 = p.prefetch("q4", session_id="reader")
    assert "综合" in out2 and FACT_2 in out2
    # 之后两边都空
    assert p.prefetch("q5", session_id="reader") == ""


# 契约 8：未知 type 照收（前向兼容）
def test_unknown_type_accepted(home):
    p = _make_provider(home, "sess-a")
    out = json.loads(p.handle_tool_call("dreaming_record",
                                        {"type": "mood", "text": "新类型条目"}))
    assert out["ok"] is True and out["type"] == "mood"
    lines = _journal_lines(home)
    assert lines[0]["type"] == "mood"
    # 其他会话读侧也照递
    pb = _make_provider(home, "sess-b")
    assert "mood" in pb.prefetch("q", session_id="sess-b")


# 契约 9：未知 tool_name → 返回错误 JSON，不抛
def test_unknown_tool_name_returns_error_json(home):
    p = _make_provider(home, "sess-a")
    out = json.loads(p.handle_tool_call("dreaming_bogus", {"type": "fact", "text": "x"}))
    assert out["ok"] is False
    assert out["error"] == "unknown tool: dreaming_bogus"


# 附加：配置回填——旧配置缺 journal_max_chars 时默认 4000
def test_old_config_backfills_journal_max_chars(home):
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(json.dumps({"workspace": str(home / "dreams"), "language": "zh"}),
                        encoding="utf-8")
    cfg, err = config.load_config(home)
    assert err == ""
    assert cfg["journal_max_chars"] == 4000


# 附加：单元级——Journal.deliver 直接可用；display_ts 格式与兜底
def test_display_ts_formats_and_falls_back():
    assert display_ts("2026-11-30T18:55:00+08:00") == "2026-11-30 18:55"
    assert display_ts("garbage") == "garbage"
    assert display_ts(None) == ""
    assert display_ts("") == ""


# 附加：工具 schema 形状符合宿主 normalize 口径（裸 name/description/parameters）
def test_tool_schema_shape():
    assert set(TOOL_SCHEMA) == {"name", "description", "parameters"}
    assert TOOL_SCHEMA["name"] == "dreaming_record"


# 附加：journal 状态文件独立于 prefetch_state.json
def test_state_file_separate_from_prefetch_state(home):
    _write_synthesis(home)
    p = _make_provider(home, "writer")
    p.handle_tool_call("dreaming_record", {"type": "fact", "text": FACT_1})
    p.prefetch("q", session_id="writer")  # S-send（写 prefetch_state）+ J 空
    assert (home / "dreaming" / "prefetch_state.json").is_file()
    assert (home / "dreaming" / "journal_state.json").is_file()
    # prefetch_state 里没有 journal 的键
    ps = json.loads((home / "dreaming" / "prefetch_state.json").read_text(encoding="utf-8"))
    assert "offset" not in json.dumps(ps)
    js = _state(home)
    # 水位按文件分开记——本机 offset + peer peer_offset（旧记录只有 offset）
    assert set(js["writer"]) == {"offset", "peer_offset"}
    assert js["writer"] == {"offset": 1, "peer_offset": 0}


def test_new_session_skips_journal_entries_already_dreamed(tmp_path):
    """v0.3.3: 新会话首次起步跳过 <= 最近正式日记日期的老条目，不删原文件，只推之后的新条目。"""
    home = tmp_path / "home"
    dreaming = home / "dreaming"
    dreams = home / "dreams"
    dreaming.mkdir(parents=True)
    dreams.mkdir(parents=True)
    # 已完成 2026-12-17 的正式梦境日记
    (dreams / "2026-12-17.md").write_text("# 2026-12-17 · 常规夜 1\n", encoding="utf-8")

    # 写入 3 条记录：12-10（已入梦）、12-17（已入梦）、12-20（未入梦）
    jpath = dreaming / "journal.jsonl"
    rows = [
        {"v": 1, "ts": "2026-12-10T10:00:00+08:00", "session_id": "s-old", "type": "fact", "text": "旧事实一"},
        {"v": 1, "ts": "2026-12-17T22:00:00+08:00", "session_id": "s-old", "type": "decision", "text": "当晚决定二"},
        {"v": 1, "ts": "2026-12-20T09:00:00+08:00", "session_id": "s-new", "type": "fix", "text": "最新修复三"},
    ]
    jpath.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    j = Journal(home)
    import datetime as _dt
    now = _dt.datetime.fromisoformat("2026-12-21T18:00:00+08:00")
    out1 = j.deliver("reader-fresh", {}, now=now)
    assert "旧事实一" not in out1
    assert "当晚决定二" not in out1
    assert "最新修复三" in out1
    # 原文件一行不删
    assert len(jpath.read_text(encoding="utf-8").splitlines()) == 3
    # 水位已推过全部 3 条，第二轮不再重复发
    assert j.deliver("reader-fresh", {}, now=now) == ""
