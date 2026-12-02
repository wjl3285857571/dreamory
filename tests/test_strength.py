"""契约测试 · 项二：记忆强度账与降权提名。

口径参照 docs/TASK-evolution-batch2.md §二。所有用例在隔离 HERMES_HOME
（pytest tmp_path）下运行，绝不触碰生产 ~/.hermes。
"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin.dream import dream_prep  # noqa: E402
from plugin.strength import (  # noqa: E402
    DEFAULT_HALF_LIFE_DAYS,
    StrengthLedger,
    entry_strength,
    half_life_days,
    journal_key,
    looks_like_red_line,
)

DATE = "2026-11-30"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _dt(s: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(s)


def _journal_entry(sid: str, ts: str, text: str, etype: str = "fact") -> dict:
    return {"v": 1, "ts": ts, "session_id": sid, "type": etype, "text": text}


def _write_synthesis(home: Path, text: str) -> None:
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    (home / "dreams" / "SYNTHESIS.md").write_text(text, encoding="utf-8")


SYNTHESIS = (
    "# SYNTHESIS\n\n## 索引\n- **海鸥** — 一\n- **灯塔** — 二\n\n"
    "## 一、怎么对他\n### 海鸥\n海鸥项目部署端口 18422。\n\n"
    "## 二、项目\n### 灯塔\n灯塔项目上线了。\n"
)


def _ledger_data(home: Path) -> dict:
    return json.loads((home / "dreams" / "strength.json").read_text(encoding="utf-8"))


# 契约 1：journal 递送记账——last_used / use_count 各记一次，旁路文件不写正文
def test_journal_delivery_records_use(home):
    ledger = StrengthLedger(home)
    now = _dt("2026-12-02T10:00:00+08:00")
    entry = _journal_entry("sess-a", "2026-11-30T09:00:00+08:00", "海鸥端口 18422")
    ledger.record_journal_delivery([entry], now=now)
    data = _ledger_data(home)
    key = journal_key(entry)
    rec = data["journal"][key]
    assert rec["use_count"] == 1
    assert rec["last_used"] == "2026-12-02T10:00:00+08:00"
    # 旁路文件不含正文（只有 session_id/ts/type 出处，无 text）
    assert "text" not in rec
    # 再递一次 → use_count 累计 2
    ledger.record_journal_delivery([entry], now=now)
    assert _ledger_data(home)["journal"][key]["use_count"] == 2


# 契约 2：SYNTHESIS 递送记账——当前综合稿全部条目记一次被用 + 建账
def test_synth_delivery_records_all_entries(home):
    _write_synthesis(home, SYNTHESIS)
    ledger = StrengthLedger(home)
    ledger.record_synth_delivery(now=_dt("2026-12-02T10:00:00+08:00"))
    data = _ledger_data(home)
    assert set(data["synth"]) == {"海鸥", "灯塔"}
    assert all(r["use_count"] == 1 for r in data["synth"].values())
    assert all(r["first_seen"] for r in data["synth"].values())


# 契约 3：衰减公式——被用回升 + 随时间衰减（半衰期 30 天）
def test_decay_formula():
    now = _dt("2026-12-02T10:00:00+08:00")
    half = 30
    assert entry_strength(0, None, now, half) == 1.0          # 从未用、无基线 → 1
    assert entry_strength(1, now, now, half) == 2.0           # 用过一次、刚用 → 2
    # 用过一次、30 天前 → 2 * 0.5 = 1
    assert entry_strength(1, now - datetime.timedelta(days=30), now, half) == 1.0
    # 用过 3 次、60 天前 → 4 * 0.25 = 1
    assert entry_strength(3, now - datetime.timedelta(days=60), now, half) == 1.0


# 契约 4：强度表按强度升序、含综合稿 + journal 两类
def test_strength_table_sorted(home):
    _write_synthesis(home, SYNTHESIS)
    ledger = StrengthLedger(home)
    now = _dt("2026-12-02T10:00:00+08:00")
    # 海鸥：新建未用（强度 1）；灯塔：用过一次刚用（强度 2）
    ledger.ensure_synth("海鸥", "一、怎么对他", now)
    ledger.ensure_synth("灯塔", "二、项目", now)
    ledger.record_journal_delivery(
        [_journal_entry("s", "2026-11-30T09:00:00+08:00", "灯塔")], now=now)
    rows = ledger.strength_table(now, 30)
    strengths = [r["strength"] for r in rows]
    assert strengths == sorted(strengths)
    kinds = {r["kind"] for r in rows}
    assert kinds == {"synth", "journal"}
    # 最弱的是 journal（新建、刚用、强度 2）还是海鸥（强度 1）取决于排序——断言非空且单调
    assert strengths[0] == min(strengths)


# 契约 5：强度低于阈值 → 提名降级；含出处
def test_build_nominations_below_threshold(home):
    _write_synthesis(home, SYNTHESIS)
    ledger = StrengthLedger(home)
    now = _dt("2026-12-02T10:00:00+08:00")
    ledger.ensure_synth("海鸥", "一、怎么对他", now)
    ledger.ensure_synth("灯塔", "二、项目", now)
    data = _ledger_data(home)
    # 海鸥：用过 1 次、30 天前 → 强度 (1+1)*0.5 = 1.0（不低）
    data["synth"]["海鸥"]["use_count"] = 1
    data["synth"]["海鸥"]["last_used"] = (now - datetime.timedelta(days=30)).isoformat(timespec="seconds")
    # 灯塔：用过 0 次、90 天前 → 强度 1*0.125 = 0.125（低于 0.5）
    data["synth"]["灯塔"]["use_count"] = 0
    data["synth"]["灯塔"]["last_used"] = (now - datetime.timedelta(days=90)).isoformat(timespec="seconds")
    (home / "dreams" / "strength.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    nominations = StrengthLedger(home).build_nominations(now, 30, 0.5, [])
    names = {n["name"] for n in nominations}
    assert "灯塔" in names          # 0.125 < 0.5
    assert "海鸥" not in names      # 1.0 不低
    nom = next(n for n in nominations if n["name"] == "灯塔")
    assert nom["action"] == "nominate_demotion"
    assert nom["red_line_hit"] is False
    assert "SYNTHESIS.md#灯塔" in nom["source"]  # 出处指针


# 契约 6：疑似红线内容降权时被拦下转人工（只提名，不直接降）
def test_red_line_blocked_to_manual_review(home):
    _write_synthesis(home, SYNTHESIS)
    ledger = StrengthLedger(home)
    now = _dt("2026-12-02T10:00:00+08:00")
    ledger.ensure_synth("灯塔", "二、项目", now - datetime.timedelta(days=90))
    data = _ledger_data(home)
    data["synth"]["灯塔"]["last_used"] = (now - datetime.timedelta(days=90)).isoformat(timespec="seconds")
    (home / "dreams" / "strength.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    nominations = StrengthLedger(home).build_nominations(
        now, 30, 0.5, patterns=["健康", "安全"])
    nom = next(n for n in nominations if n["name"] == "灯塔")
    # 灯塔正文「灯塔项目上线了。」不含红线词 → 正常提名降级
    assert nom["action"] == "nominate_demotion"
    # 注入红线词表命中海鸥正文（端口 18422 不含）——用「上线」作红线词验证命中
    nominations2 = StrengthLedger(home).build_nominations(
        now, 30, 0.5, patterns=["上线"])
    noms = {n["name"]: n for n in nominations2}
    assert "灯塔" in noms and noms["灯塔"]["action"] == "manual_review"
    assert noms["灯塔"]["red_line_hit"] is True


# 契约 7：looks_like_red_line 子串匹配、大小写不敏感、空词表恒 False
def test_looks_like_red_line():
    assert looks_like_red_line("这是健康相关的规则", ["健康"]) is True
    assert looks_like_red_line("这是 Health 相关", ["health"]) is True
    assert looks_like_red_line("普通内容", ["健康"]) is False
    assert looks_like_red_line("普通内容", []) is False


# 契约 8：没有自动删除路径——记提名前后 SYNTHESIS / journal 字节不变，且源码无删除操作
def test_no_auto_delete_path(home):
    _write_synthesis(home, SYNTHESIS)
    jpath = home / "dreaming" / "journal.jsonl"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text(json.dumps(_journal_entry("s", "2026-11-30T09:00:00+08:00", "海鸥"),
                                ensure_ascii=False) + "\n", encoding="utf-8")
    syn_before = (home / "dreams" / "SYNTHESIS.md").read_bytes()
    j_before = jpath.read_bytes()

    ledger = StrengthLedger(home)
    now = _dt("2026-12-02T10:00:00+08:00")
    ledger.record_synth_delivery(now=now)
    ledger.record_journal_delivery([_journal_entry("s", "2026-11-30T09:00:00+08:00", "海鸥")], now=now)
    ledger.build_nominations(now, 30, 0.5, ["健康"])
    dream_prep(DATE, home=home)

    assert (home / "dreams" / "SYNTHESIS.md").read_bytes() == syn_before
    assert jpath.read_bytes() == j_before
    # 源码不含删除操作，只写旁路 strength.json（实现已在 core/strength.py）
    src = (REPO_ROOT / "core" / "strength.py").read_text(encoding="utf-8")
    for forbidden in ("unlink(", "os.remove", "shutil.rmtree", "shutil.move", "rmdir("):
        assert forbidden not in src
    assert src.count("write_text") == 1  # 只有 _save 写 tmp
    assert src.count("os.replace") == 1


# 契约 9：provider 集成——prefetch 递送 journal 后记「被用」；原文检索命中记「被用」
def test_provider_prefetch_and_search_record_use(home):
    writer = DreamingMemoryProvider()
    assert writer.is_available()
    writer.initialize("writer", agent_identity="default")
    writer.handle_tool_call("dreaming_record", {"type": "fact", "text": "海鸥端口 18422"})
    reader = DreamingMemoryProvider()
    assert reader.is_available()
    reader.initialize("reader", agent_identity="default")
    out = reader.prefetch("q", session_id="reader")
    assert "海鸥端口 18422" in out
    data = _ledger_data(home)
    assert len(data["journal"]) == 1
    rec = next(iter(data["journal"].values()))
    assert rec["use_count"] == 1  # 递送 = 被用一次
    # 原文检索命中 → 再 +1
    reader.handle_tool_call("dreaming_search", {"query": "海鸥"})
    rec2 = next(iter(_ledger_data(home)["journal"].values()))
    assert rec2["use_count"] == 2


# 契约 10：dream_prep 产出强度表进素材包 + 结果 dict
def test_dream_prep_embeds_strength_table(home):
    _write_synthesis(home, SYNTHESIS)
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert "strength_table" in result
    assert "strength_nominations" in result
    assert result["strength_half_life_days"] == DEFAULT_HALF_LIFE_DAYS
    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "强度表与降权提名" in text
    assert "海鸥" in text and "灯塔" in text


# 附加：config 回填新键（半衰期默认 30）
def test_config_backfills_strength_keys(home):
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(json.dumps({"workspace": str(home / "dreams"), "language": "zh"}),
                        encoding="utf-8")
    from plugin import config
    cfg, err = config.load_config(home)
    assert err == ""
    assert half_life_days(cfg) == 30
    assert cfg["red_line_patterns"] == []
