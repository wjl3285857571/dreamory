"""Contract tests for the dreaming pipeline (phase 5): dream_prep / dream_commit.

口径参照 docs/TASK-phase5.md §5（11 条编号契约）。所有用例在隔离 HERMES_HOME
（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin.dream import (  # noqa: E402
    dream_commit,
    dream_prep,
    load_dream_sessions,
)
from repair_fixture import ledger_text  # noqa: E402

DATE = "2026-11-30"
FACT_1 = "测试项目海鸥的部署端口是 18422"

PREV_LEDGER = """# 修复线 · 截至 2026-11-29

## 开项（累计 2 条）

| # | 标签 | 起始 | 状态 | 复发 | 说明 |
|---|---|---|---|---|---|
| 1 | 编造规格 | 11-21 | **开 · 一次** | — | 说明甲。 |
| 2 | 对象搞错 | 11-24 | **开** | — | 说明乙。 |

## 毕业提名（2026-11-29 检查）

```
达标 0 条
```
"""

STAGE_LEDGER = """# 修复线 · 截至 2026-11-30

## 开项（累计 3 条）

| # | 标签 | 起始 | 状态 | 复发 | 说明 |
|---|---|---|---|---|---|
| 1 | 编造规格 | 11-21 | **开 · 一次** | — | 说明甲。 |
| 2 | 对象搞错 | 11-24 | **开 · 一次** | 11-30 | 演示项目灯塔的截图放错目录。 |
| 3 | 报时间不查表 | 11-30 | **开** | — | 说明丙。 |

## 毕业提名（2026-11-30 检查）

```
达标 0 条
```
"""

# 镜像正本（dreams-mirror/repair/2026-11-29.md）里真实出现过的状态词形与行结构：
# 纯「开」（13 条，从未复发）、**开 · 已复发**（#7）、**开 · 二次**（#16）、
# **开 · 模式（五次）**（#2）、**开（最重）**（#12）、**已提名毕业**（README 毕业机制）。
# 这份底稿照实物仿形：状态词形取自正本，标签/说明用中性占位。
MIRROR_PREV_LEDGER = """# 修复线 · 截至 2026-11-29

## 开项（累计 3 条）

| # | 标签 | 起始 | 状态 | 复发 | 说明 |
|---|---|---|---|---|---|
| 3 | 投错平台 | 11-21 | **开** | — | 说明甲。 |
| 7 | 交付的常驻能力没兜住 | 11-23 | **开 · 已复发** | 11-24 | 说明乙。 |
| 16 | 折腾且讲不透 | 11-22 | **开 · 二次** | **11-29** | 说明丙。 |

## 毕业提名（2026-11-29 检查）

```
达标 0 条
```
"""


def _stage_with_ledger(home: Path, prev_ledger: str, stage_ledger: str) -> dict:
    """摆一份合法 staging（外加指定底稿/新台账），返回 dream_commit 的结果。"""
    staging = home / "dreaming" / "dream_staging" / DATE
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {DATE} · 常规夜一\n\n> 轮次 1\n\n今天的事。\n",
                                      encoding="utf-8")
    (staging / "repair.md").write_text(stage_ledger, encoding="utf-8")
    (staging / "SYNTHESIS.md").write_text("# SYNTHESIS 新版\n更新后的内容。\n",
                                          encoding="utf-8")
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    old_syn = "# SYNTHESIS 旧版\n内容。\n"
    (home / "dreams" / "SYNTHESIS.md").write_text(old_syn, encoding="utf-8")
    arc = home / "dreams" / "archive"
    arc.mkdir(parents=True, exist_ok=True)
    (arc / "SYNTHESIS-2026-11-29.md").write_text(old_syn, encoding="utf-8")
    prev = home / "dreams" / "repair"
    prev.mkdir(parents=True, exist_ok=True)
    (prev / "2026-11-29.md").write_text(prev_ledger, encoding="utf-8")
    return dream_commit(DATE, home=home)


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write_raw(home: Path, sid: str, turns: list[tuple[str, str, str]],
               session_end: bool = False) -> Path:
    """turns: [(ts, user, assistant)]。"""
    path = home / "dreaming" / "raw" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for ts, user, assistant in turns:
        lines.append(json.dumps({
            "v": 1, "type": "turn", "ts": ts, "session_id": sid,
            "user": user, "assistant": assistant,
        }, ensure_ascii=False))
    if session_end:
        lines.append(json.dumps({
            "v": 1, "type": "session_end", "ts": turns[-1][0],
            "session_id": sid, "turns": len(turns),
        }, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _journal_lines(home: Path) -> list[dict]:
    path = home / "dreaming" / "journal.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _input_text(home: Path) -> str:
    return (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")


# 契约 1：多会话 raw → 备料包按时间排序、来源标记齐全、重复只留一次
def test_prep_merge_sort_dedupe_source(home):
    t1 = ("2026-11-30T09:00:00+08:00", "灯塔的端口是多少", "28017")
    t2 = ("2026-11-30T10:00:00+08:00", "把截图放哪了", "放进了构建目录")
    dup = ("2026-11-30T10:00:00+08:00", "把截图放哪了", "放进了构建目录")  # 与 t2 同内容
    t3 = ("2026-11-30T09:30:00+08:00", "中午吃什么", "他随便吃了一口")
    _write_raw(home, "local-aaaaaaaa1111", [t1, t2])
    _write_raw(home, "local-bbbbbbbb2222", [dup, t3])
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["duplicates_removed"] == 1
    assert result["turns_raw"] == 4
    assert result["turns_kept"] == 3
    text = _input_text(home)
    # 来源标记齐全
    assert "[来源: aaaaaaaa]" in text and "[来源: bbbbbbbb]" in text
    # 按时间排序：09:00 (aaaa) → 09:30 (bbbb) → 10:00 (去重后只留一次)
    order = [line for line in text.splitlines() if line.startswith("## 第 ")]
    assert len(order) == 3
    assert order[0].startswith("## 第 1 轮 · 09:00:00 · [来源: aaaaaaaa]")
    assert order[1].startswith("## 第 2 轮 · 09:30:00 · [来源: bbbbbbbb]")
    assert order[2].startswith("## 第 3 轮 · 10:00:00 · [来源: aaaaaaaa]")


# 契约 2：覆盖清单里的会话数/轮数/字数 = raw 实物统计
def test_prep_coverage_matches_raw(home):
    turns_a = [("2026-11-30T09:00:00+08:00", "问题甲", "回答甲" * 10),
               ("2026-11-30T09:05:00+08:00", "问题乙", "回答乙" * 10)]
    turns_b = [("2026-11-30T11:00:00+08:00", "问题丙", "回答丙" * 5)]
    _write_raw(home, "local-aaaaaaaa1111", turns_a)
    _write_raw(home, "local-bbbbbbbb2222", turns_b)
    result = dream_prep(DATE, home=home)
    expect_a = sum(len(u) + len(a) for _t, u, a in turns_a)
    expect_b = sum(len(u) + len(a) for _t, u, a in turns_b)
    assert result["sessions"] == 2
    assert result["turns_raw"] == 3
    assert result["chars_raw"] == expect_a + expect_b
    text = _input_text(home)
    assert f"| aaaaaaaa | 1 | 2 | {expect_a} |" in text
    assert f"| bbbbbbbb | 1 | 1 | {expect_b} |" in text
    assert f"| **合计** | **2** | **3** | **{expect_a + expect_b}** |" in text


# 契约 3：空日产空包不报错，注明「本日无本地会话」
def test_prep_empty_day(home):
    result = dream_prep(DATE, home=home)  # 连 raw 目录都没有
    assert result["ok"] is True
    assert result["sessions"] == 0 and result["turns_raw"] == 0
    text = _input_text(home)
    assert "本日无本地会话" in text


# 契约 4：prep 补 session_end 缺口，轮数取 raw 实数
def test_prep_backfills_session_end(home):
    turns = [("2026-11-30T09:00:00+08:00", "u1", "a1"),
             ("2026-11-30T09:01:00+08:00", "u2", "a2"),
             ("2026-11-30T09:02:00+08:00", "u3", "a3")]
    _write_raw(home, "local-cccccccc3333", turns, session_end=True)
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    ends = [ln for ln in _journal_lines(home) if ln["type"] == "session_end"]
    assert len(ends) == 1
    assert ends[0]["session_id"] == "local-cccccccc3333"
    assert ends[0]["text"].startswith("3 turns, ended ")  # raw 实数


# 契约 5：有 raw session_end 时补 journal 并幂等，跑两次只补一次
def test_prep_session_end_idempotent(home):
    _write_raw(home, "local-dddddddd4444",
               [("2026-11-30T09:00:00+08:00", "u1", "a1")],
               session_end=True)
    dream_prep(DATE, home=home)
    dream_prep(DATE, home=home)
    ends = [ln for ln in _journal_lines(home) if ln["type"] == "session_end"]
    assert len(ends) == 1
    assert ends[0]["text"].startswith("1 turns, ended ")


# 边界：活跃 raw 没有收尾时，不得伪造 session_end。
def test_prep_does_not_backfill_active_session(home):
    _write_raw(home, "local-active111111",
               [("2026-11-30T09:00:00+08:00", "u1", "a1")])
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["session_end_backfilled"] == []
    assert not (home / "dreaming" / "journal.jsonl").exists()


# 边界：其它日期的 session_end 不得把旧会话纳入目标日或回填。
def test_prep_ignores_other_day_session_end(home):
    _write_raw(home, "local-old11111111",
               [("2026-11-29T09:00:00+08:00", "u1", "a1")],
               session_end=True)
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["sessions"] == 0
    assert result["turns_raw"] == 0
    assert result["session_end_backfilled"] == []
    assert not (home / "dreaming" / "journal.jsonl").exists()


# 边界：目标日期有 session_end 时，仍按 raw 实数回填。
def test_prep_backfills_only_target_day_session_end(home):
    path = home / "dreaming" / "raw" / "local-cross111111.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([
        json.dumps({"v": 1, "type": "turn", "ts": "2026-11-29T23:59:00+08:00",
                    "session_id": "local-cross111111", "user": "旧", "assistant": "旧答"}),
        json.dumps({"v": 1, "type": "turn", "ts": "2026-11-30T00:01:00+08:00",
                    "session_id": "local-cross111111", "user": "新", "assistant": "新答"}),
        json.dumps({"v": 1, "type": "session_end", "ts": "2026-11-30T00:02:00+08:00",
                    "session_id": "local-cross111111", "turns": 2}),
    ]) + "\n", encoding="utf-8")
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["sessions"] == 1
    assert result["turns_raw"] == 1
    assert result["session_end_backfilled"] == ["local-cross111111"]
    ends = [ln for ln in _journal_lines(home) if ln["type"] == "session_end"]
    assert len(ends) == 1 and ends[0]["text"].startswith("2 turns, ended ")


# 契约 6：commit 白名单——staging 里清单外文件拒收
def _stage_valid(home: Path) -> None:
    """合法三样 + 旧 SYNTHESIS 已归档 + 上一份台账。"""
    staging = home / "dreaming" / "dream_staging" / DATE
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {DATE} · 常规夜一\n\n> 轮次 1\n\n今天的事。\n",
                                      encoding="utf-8")
    (staging / "repair.md").write_text(STAGE_LEDGER, encoding="utf-8")
    (staging / "SYNTHESIS.md").write_text("# SYNTHESIS 新版\n更新后的内容。\n",
                                          encoding="utf-8")
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    old_syn = "# SYNTHESIS 旧版\n内容。\n"
    (home / "dreams" / "SYNTHESIS.md").write_text(old_syn, encoding="utf-8")
    arc = home / "dreams" / "archive"
    arc.mkdir(parents=True, exist_ok=True)
    (arc / "SYNTHESIS-2026-11-29.md").write_text(old_syn, encoding="utf-8")
    prev = home / "dreams" / "repair"
    prev.mkdir(parents=True, exist_ok=True)
    (prev / "2026-11-29.md").write_text(PREV_LEDGER, encoding="utf-8")


def test_commit_rejects_outside_whitelist(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    (staging / "notes.txt").write_text("清单外", encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("notes.txt" in e for e in result["errors"])
    # 产物留在 staging，不进正式目录
    assert (staging / "diary.md").exists()
    assert not (home / "dreams" / f"{DATE}.md").exists()


# 契约 7：commit repair 关闭迁移拒收
def test_commit_rejects_repair_close(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    closed = STAGE_LEDGER.replace("**开 · 一次** | — | 说明甲。",
                                  "**已关闭** | — | 说明甲。")
    (staging / "repair.md").write_text(closed, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("关闭" in e for e in result["errors"])
    assert (staging / "repair.md").exists()


def test_commit_rejects_repair_deletion(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    deleted = "\n".join(line for line in STAGE_LEDGER.splitlines()
                        if not line.startswith("| 2 |"))
    (staging / "repair.md").write_text(deleted, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("删除" in e for e in result["errors"])


def test_commit_rejects_repair_count_jump(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    jumped = STAGE_LEDGER.replace("**开 · 一次** | — | 说明甲。",
                                   "**开 · 99 次** | — | 说明甲。")
    (staging / "repair.md").write_text(jumped, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("非法状态迁移" in e for e in result["errors"])
    assert (staging / "repair.md").exists()


def test_commit_accepts_repair_count_plus_one(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    incremented = STAGE_LEDGER.replace("**开 · 一次** | — | 说明甲。",
                                       "**开 · 二次** | 11-30 | 说明甲再次出现。")
    (staging / "repair.md").write_text(incremented, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result


def test_commit_accepts_repair_graduation_nomination(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    nominated = STAGE_LEDGER.replace("**开 · 一次** | — | 说明甲。",
                                     "**已提名毕业** | — | 说明甲。")
    (staging / "repair.md").write_text(nominated, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result


# 复审第 2 轮 A：镜像正本 20 条里 13 条状态是纯「开」，README 毕业机制要提名的
# 正是这批从未复发的条目。底稿照正本形态（纯「开」行 + 「已复发」行 + 「二次」行），
# 提名纯「开」行必须放行。
def test_commit_accepts_repair_nomination_from_open_status(home):
    stage = MIRROR_PREV_LEDGER.replace(
        "| 3 | 投错平台 | 11-21 | **开** | — | 说明甲。 |",
        "| 3 | 投错平台 | 11-21 | **已提名毕业** | — | 说明甲。 |")
    result = _stage_with_ledger(home, MIRROR_PREV_LEDGER, stage)
    assert result["ok"] is True, result


# 复审第 2 轮 B1：正本 #7 的真实形态是「开 · 已复发」（复发列有日期），
# 把它擦成纯「开」= 抹掉复发记录，必须整单拒收。
def test_commit_rejects_repair_erasing_recurrence(home):
    stage = MIRROR_PREV_LEDGER.replace(
        "| 7 | 交付的常驻能力没兜住 | 11-23 | **开 · 已复发** | 11-24 | 说明乙。 |",
        "| 7 | 交付的常驻能力没兜住 | 11-23 | **开** | — | 说明乙。 |")
    result = _stage_with_ledger(home, MIRROR_PREV_LEDGER, stage)
    assert result["ok"] is False
    assert any("非法状态迁移" in e for e in result["errors"]), result["errors"]
    assert (home / "dreaming" / "dream_staging" / DATE / "repair.md").exists()


# 复审第 2 轮 B2：合法 +1 ——「开 · 已复发」（= 一次）→「开 · 二次」必须放行。
def test_commit_accepts_repair_recurrence_plus_one_after_relapse(home):
    stage = MIRROR_PREV_LEDGER.replace(
        "| 7 | 交付的常驻能力没兜住 | 11-23 | **开 · 已复发** | 11-24 | 说明乙。 |",
        "| 7 | 交付的常驻能力没兜住 | 11-23 | **开 · 二次** | 11-24、11-30 | 说明乙。 |")
    result = _stage_with_ledger(home, MIRROR_PREV_LEDGER, stage)
    assert result["ok"] is True, result


# 结构等价台账当底稿（演化批次一项一：不再读真实镜像，夹具见 tests/repair_fixture.py）。
# 夹具 2026-11-29 里有纯「开」行、「开 · 已复发」行、「开 · 二次」行，与正本形态一致。


def test_fixture_ledger_29_parses_and_migrates(home):
    """拿夹具台账 2026-11-29.md（20 条）当底稿：
    ① 每条状态都要解析出已知种类；② 纯「开」行提名毕业放行；
    ③ 「开 · 已复发」行擦成纯「开」拒收。"""
    from plugin.dream import _parse_repair_ledger, _repair_status_kind

    text = ledger_text("2026-11-29")
    rows = _parse_repair_ledger(text)
    assert rows is not None
    assert len(rows) == 20
    for rid, status in rows:
        assert _repair_status_kind(status) is not None, (rid, status)

    pure_open = [rid for rid, st in rows if st.strip() == "开"]
    assert len(pure_open) == 11, pure_open        # 11 条纯「开」= 毕业候选
    relapsed = [(rid, st) for rid, st in rows if "已复发" in st]
    assert relapsed, "应有「开 · 已复发」形态"

    # 上一晚（11-28）那份里纯「开」有 13 条；11-29 那份有两条已升为「开 · 二次」「开 · 三次」。
    prev_rows = _parse_repair_ledger(ledger_text("2026-11-28"))
    assert prev_rows is not None
    assert len([r for r, s in prev_rows if s.strip() == "开"]) == 13

    # ② 用夹具当底稿，把一条纯「开」提名成「已提名毕业」→ 必须放行
    open_row = next(line for line in text.splitlines()
                    if line.startswith(f"| {pure_open[0]} |"))
    nominated = text.replace(open_row, open_row.replace("**开**", "**已提名毕业**"))
    assert nominated != text
    result = _stage_with_ledger(home, text, nominated)
    assert result["ok"] is True, result

    # ③ 把「开 · 已复发」擦成纯「开」→ 必须整单拒收
    rel_row = next(line for line in text.splitlines()
                   if line.startswith(f"| {relapsed[0][0]} |"))
    erased = text.replace(rel_row, rel_row.replace("**开 · 已复发**", "**开**"))
    assert erased != text
    result = _stage_with_ledger(home, text, erased)
    assert result["ok"] is False
    assert any("非法状态迁移" in e for e in result["errors"]), result["errors"]
    assert (home / "dreaming" / "dream_staging" / DATE / "repair.md").exists()


# 契约 8：commit SYNTHESIS 未归档拒收
def test_commit_rejects_synthesis_not_archived(home):
    _stage_valid(home)
    (home / "dreams" / "archive" / "SYNTHESIS-2026-11-29.md").unlink()
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("归档" in e for e in result["errors"])


# 契约 9：commit 三样不齐拒收
def test_commit_rejects_missing_files(home):
    staging = home / "dreaming" / "dream_staging" / DATE
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {DATE} · 常规夜一\n", encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("repair.md" in e and "SYNTHESIS.md" in e for e in result["errors"])


# 契约 10：journal 候选事实格式与阶段 4 契约一致（梦会话经 dreaming_record 写入）
def test_journal_candidate_format_matches_phase4(home):
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize("dream-night-2026-11-30", agent_identity="default")
    out = p.handle_tool_call("dreaming_record", {"type": "fact", "text": FACT_1})
    assert json.loads(out)["ok"] is True
    lines = _journal_lines(home)
    assert len(lines) == 1
    line = lines[0]
    assert set(line) == {"v", "ts", "session_id", "type", "text"}  # 阶段 4 字段契约
    assert line["v"] == 1
    assert line["session_id"] == "dream-night-2026-11-30"
    assert line["type"] == "fact" and line["text"] == FACT_1
    # prep 跑过之后格式不被破坏（prep 只追加，不改写既有行）
    _write_raw(home, "local-eeeeeeee5555",
               [("2026-11-30T09:00:00+08:00", "u", "a")])
    dream_prep(DATE, home=home)
    assert _journal_lines(home)[0] == line


# 契约 11：梦会话排除——登记在映射里的 session 不进备料；state.db 里的
# dream-night-* 会话会被自动登记进映射
def test_prep_excludes_dream_sessions(home):
    dream_sid = "local-99999999zzzz"
    _write_raw(home, dream_sid,
               [("2026-11-30T04:00:00+08:00", "梦的独白", "梦的产出")])
    _write_raw(home, "local-aaaaaaaa1111",
               [("2026-11-30T09:00:00+08:00", "问题甲", "回答甲")])
    mapping = home / "dreaming" / "dream_sessions.json"
    mapping.parent.mkdir(parents=True, exist_ok=True)
    mapping.write_text(json.dumps({"dream-night-2026-11-30": dream_sid},
                                  ensure_ascii=False), encoding="utf-8")
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["excluded_dream_sessions"] == 1
    assert result["sessions"] == 1 and result["turns_raw"] == 1
    text = _input_text(home)
    assert "梦的独白" not in text and "99999999" not in text
    assert "问题甲" in text
    # state.db 里的 dream-night-* 会话由适配器 session_map 同步进映射（只读查询），
    # 不再由 dream_prep 直接查库（项二：state.db 抽成注入 core 之外）
    db = home / "state.db"
    import sqlite3
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text, title text, display_name text, last_activity_at text)")
    con.execute("insert into sessions values (?, ?, ?, ?)",
                ("local-88888888yyyy", "dream-night-2026-11-29", None, "2026-11-29T04:10:00+08:00"))
    con.commit()
    con.close()
    from adapters.hermes import session_map
    session_map.sync(home)
    assert load_dream_sessions(home) == {
        "dream-night-2026-11-30": dream_sid,
        "dream-night-2026-11-29": "local-88888888yyyy",
    }


# 正例：合法三样 → 搬入正式目录
def test_commit_happy_path(home):
    _stage_valid(home)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert len(result["moved"]) == 3
    assert (home / "dreams" / f"{DATE}.md").read_text(encoding="utf-8").startswith(f"# {DATE}")
    assert (home / "dreams" / "repair" / f"{DATE}.md").exists()
    assert (home / "dreams" / "SYNTHESIS.md").exists()
    # 旧版仍在 archive（版本只增不毁）
    assert (home / "dreams" / "archive" / "SYNTHESIS-2026-11-29.md").exists()
    assert not (home / "dreaming" / "dream_staging" / DATE / "diary.md").exists()


# 补充：repair 缺「毕业提名」区拒收（格式要求）
def test_commit_rejects_repair_without_graduate_section(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    no_grad = "\n".join(line for line in STAGE_LEDGER.splitlines()
                        if "毕业提名" not in line)
    (staging / "repair.md").write_text(no_grad, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("毕业提名" in e for e in result["errors"])


# 补充：diary 超 4KB 硬顶拒收
def test_commit_rejects_oversized_diary(home):
    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    (staging / "diary.md").write_text(f"# {DATE} · 常规夜一\n\n" + "长" * 5000,
                                      encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("硬顶" in e for e in result["errors"])


# 演化批次一 项二：SYNTHESIS 硬顶 48KB（49,152 B）——恰好 49152 放行，49153 拒收
def _synthesis_of_size(total_bytes: int) -> str:
    head = "# SYNTHESIS 新版\n"
    rest = total_bytes - len(head.encode("utf-8"))
    text = head + "字" * (rest // 3) + "x" * (rest % 3)  # 「字」3 B，x 1 B
    assert len(text.encode("utf-8")) == total_bytes
    return text


def test_commit_synthesis_limit_is_49152(home):
    from plugin.dream import SYNTHESIS_MAX_BYTES
    assert SYNTHESIS_MAX_BYTES == 49152
    staging = home / "dreaming" / "dream_staging" / DATE
    _stage_valid(home)
    (staging / "SYNTHESIS.md").write_text(_synthesis_of_size(49152), encoding="utf-8")
    assert dream_commit(DATE, home=home)["ok"] is True
    _stage_valid(home)
    (staging / "SYNTHESIS.md").write_text(_synthesis_of_size(49153), encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("SYNTHESIS.md 超硬顶" in e and "49152" in e for e in result["errors"]), result
    assert (staging / "SYNTHESIS.md").exists()  # 拒收不搬家


# 演化批次一 项二：带索引区的样本走 dream_commit 整份通道通过（样本在 docs/samples/，全部虚构）
SAMPLE_SYNTHESIS = (REPO_ROOT / "docs" / "samples" / "SYNTHESIS-索引区样本.md").read_text(
    encoding="utf-8")


def test_commit_accepts_synthesis_with_index_sample(home):
    from plugin.dream import SYNTHESIS_INDEX_HEADING, parse_synthesis
    assert SAMPLE_SYNTHESIS.startswith("# SYNTHESIS · ")
    assert SAMPLE_SYNTHESIS.index(SYNTHESIS_INDEX_HEADING) < SAMPLE_SYNTHESIS.index("## 一、")
    parsed = parse_synthesis(SAMPLE_SYNTHESIS)
    # 索引区与正文条目一一对应（条目名 = ### 小标题原文）
    assert [name for name, _p in parsed["index"]] == [name for _s, name in parsed["entries"]]
    assert [s for s, _n in parsed["entries"]] == ["一、他是谁", "一、他是谁",
                                                 "二、怎么对他", "二、怎么对他", "三、不能碰的"]
    assert all(p for _n, p in parsed["index"])  # 每条都有一行指针

    _stage_valid(home)
    staging = home / "dreaming" / "dream_staging" / DATE
    (staging / "SYNTHESIS.md").write_text(SAMPLE_SYNTHESIS, encoding="utf-8")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert (home / "dreams" / "SYNTHESIS.md").read_text(encoding="utf-8") == SAMPLE_SYNTHESIS


def test_parse_synthesis_old_format_has_no_index():
    """旧稿没有（精确的）「## 索引」节：索引为空，正文条目照常解析——整份通道不强制索引区。"""
    from plugin.dream import parse_synthesis
    old = ("# SYNTHESIS · 我现在怎么对他\n\n> 头部。\n\n"
           "## 索引（装载先看这 6 行）\n- **旧式一行** — 不是索引区格式\n\n"
           "## 一、他是谁\n\n### 条目甲\n正文。\n\n### 条目乙\n正文。\n")
    parsed = parse_synthesis(old)
    assert parsed["index"] == []
    assert parsed["entries"] == [("一、他是谁", "条目甲"), ("一、他是谁", "条目乙")]


# ---------------------------------------------------------------------------
# 阶段 6a-1：计数口径重做——计数 = 发生次数累计，纯「开」即 1 次；状态统一 (kind, count)。
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status, expected", [
    # 任务书 §一 的表
    ("开", ("open", 1)),
    ("开 · 已复发", ("open", 2)),
    ("开 · 二次", ("open", 2)),
    ("开 · N 次", ("open", None)),  # 占位，下面单独测数字
    ("开 · 模式（五次）", ("open", 5)),
    ("开（最重）", ("open", 1)),
    ("已提名毕业", ("nominated", 1)),
])
def test_repair_status_parses_cumulative_counts(status, expected):
    from plugin.dream import _repair_status_kind
    if status == "开 · N 次":
        for n in (1, 2, 7, 99):
            assert _repair_status_kind(f"开 · {n} 次") == ("open", n), n
        return
    assert _repair_status_kind(status) == expected


def test_repair_status_parses_all_real_mirror_forms():
    """镜像九份台账里实际出现过的全部词形（含任务书没列的早期形态）都要落到 (kind, count)。"""
    from plugin.dream import _repair_status_kind as k
    assert k("开 · 七次（口径已核正）") == ("open", 7)
    assert k("开 · 累计三次") == ("open", 3)
    assert k("开 · 当日两次") == ("open", 2)
    assert k("开 · 模式（四次）") == ("open", 4)
    assert k("开 · 已复发（11-24 升级）") == ("open", 2)
    assert k("开（新）") == ("open", 1)
    assert k("开（反复）") == ("open", 1)   # 没有次数也没有「已复发」，按纯「开」= 1
    assert k("已提名毕业（五次）") == ("nominated", 5)   # 保留计数靠括注
    assert k("关闭") is None
    assert k("已结案") is None


@pytest.mark.parametrize("old, new, allowed, rule", [
    ("开", "开", True, "1 同 kind 原样"),
    ("开 · 已复发", "开 · 二次", True, "1 已复发 ≡ 二次（歧义 1）"),
    ("开", "开 · 一次", True, "1 一次 ≡ 开（歧义 2）"),
    ("开 · 模式（五次）", "开 · 模式（五次）", True, "1"),
    ("开", "开 · 二次", True, "2 +1（首次复发应写二次，歧义 3）"),
    ("开", "开 · 已复发", True, "2 +1"),
    ("开 · 五次", "开 · 六次", True, "2 +1"),
    ("开 · 五次", "开 · 七次（口径已核正）", True, "3 跳变 + 订正注记"),
    ("开 · 七次", "开 · 五次（订正：多记两次）", True, "3 下调 + 订正注记"),
    ("开 · 三次", "开 · 3 次（重算）", True, "3"),
    ("开 · 二次", "开 · 一次（口径统一）", True, "3"),
    ("开", "已提名毕业", True, "4 提名"),
    ("开 · 五次", "已提名毕业", True, "4 任意 count 提名"),
    ("已提名毕业", "已提名毕业（五次）", False, "6 同 kind 跳变无注记"),
    ("已提名毕业（五次）", "开 · 六次", True, "5 被提名条目复发 +1"),
    ("已提名毕业（五次）", "已提名毕业（五次）", True, "1"),
    ("已提名毕业（五次）", "已提名毕业（六次）", True, "2"),
    # 必拒
    ("开", "开 · 三次", False, "6 无注记跳增 +2"),
    ("开 · 五次", "开 · 七次", False, "6 无注记跳增"),
    ("开 · 五次", "开 · 三次", False, "6 无注记下调"),
    ("开 · 已复发", "开", False, "6 擦除复发留痕"),
    ("开 · 二次", "开", False, "6 擦除复发留痕"),
    ("开 · 二次", "开 · 一次", False, "6 下调"),
    ("开 · 模式（五次）", "开 · 模式（八次）", False, "6 「（五次）」是说明性括注，不是订正注记"),
    ("开（最重）", "开（最重）（三次）", False, "6 「（最重）」不是订正注记"),
    ("已提名毕业（五次）", "开 · 五次", False, "6 回退且未 +1"),
    ("已提名毕业（五次）", "开", False, "6 回退且未 +1"),
    ("已提名毕业（五次）", "开 · 七次", False, "6 回退 +2"),
    ("开", "关闭", False, "6 关闭（字面不同）"),
    ("开", "已结案", False, "6 结案"),
])
def test_repair_transition_rules(old, new, allowed, rule):
    from plugin.dream import _repair_transition_allowed
    assert _repair_transition_allowed(old, new) is allowed, rule


@pytest.mark.parametrize("status, is_correction", [
    ("开 · 七次（口径已核正）", True),
    ("开 · 五次（订正）", True),
    ("开 · 五次（重算）", True),
    ("开 · 五次（核正）", True),
    ("开 · 五次（11-30 订正：多记一次）", True),
    ("开 · 模式（五次）", False),
    ("开（最重）", False),
    ("开（新）", False),
    ("开 · 已复发（11-24 升级）", False),
    ("开 · 五次(口径)", False),      # 半角括号不算
    ("开 · 五次（口径", False),        # 括号不闭合不算
    ("开 · 五次 口径", False),         # 括号外不算
])
def test_repair_correction_note_detection(status, is_correction):
    from plugin.dream import _repair_has_correction
    assert _repair_has_correction(status) is is_correction


def test_parse_repair_ledger_accepts_early_format():
    """11-21…11-27 的早期版式：台账表直接放在一级标题下，没有「## 开项」节。"""
    from plugin.dream import _parse_repair_ledger
    early = """# 修复线 · 截至 2026-11-23

| # | 标签 | 起始 | 状态 | 说明 |
|---|---|---|---|---|
| 1 | 标签甲 | 11-21 | **开** | 说明甲。 |
| 2 | 标签乙 | 11-22 | **开 · 已复发** | 说明乙。 |

## 已关

| # | 标签 | 怎么关的 |
|---|---|---|
| — | — | — |

## 观察

| 类 | 条数 |
|---|---|
| 边界 | 1 |
"""
    assert _parse_repair_ledger(early) == [(1, "开"), (2, "开 · 已复发")]
    assert _parse_repair_ledger("# 只有标题\n\n没有表。\n") is None
    assert _parse_repair_ledger("| # | 标签 | 怎么关的 |\n|---|---|---|\n| 1 | 甲 | 乙 |\n") is None


def test_commit_accepts_repair_annotated_recount(home):
    """规则 3：同 kind 计数跳变 + 状态列带订正注记 → 放行。"""
    recounted = STAGE_LEDGER.replace("**开 · 一次** | — | 说明甲。",
                                     "**开 · 四次（口径已重算）** | — | 说明甲。")
    result = _stage_with_ledger(home, PREV_LEDGER, recounted)
    assert result["ok"] is True, result


def test_commit_rejects_repair_unannotated_downgrade(home):
    """无订正注记的计数下调 → 整单拒收（任务书「必拒」）。"""
    downgraded = MIRROR_PREV_LEDGER.replace("**开 · 二次** | **11-29** | 说明丙。",
                                            "**开 · 一次** | — | 说明丙。")
    assert downgraded != MIRROR_PREV_LEDGER
    result = _stage_with_ledger(home, MIRROR_PREV_LEDGER, downgraded)
    assert result["ok"] is False
    assert any("#16" in e and "非法状态迁移" in e for e in result["errors"]), result["errors"]
    assert (home / "dreaming" / "dream_staging" / DATE / "repair.md").exists()


def test_commit_accepts_repair_relapse_after_nomination(home):
    """规则 5：被提名条目复发（nominated → open 且 +1）放行；原样回退拒收。"""
    prev = MIRROR_PREV_LEDGER.replace("**开 · 二次** | **11-29** | 说明丙。",
                                     "**已提名毕业（二次）** | — | 说明丙。")
    relapse = MIRROR_PREV_LEDGER.replace("**开 · 二次** | **11-29** | 说明丙。",
                                         "**开 · 三次** | 11-29、11-30 | 说明丙。")
    assert _stage_with_ledger(home, prev, relapse)["ok"] is True

    back = MIRROR_PREV_LEDGER.replace("**开 · 二次** | **11-29** | 说明丙。",
                                      "**开 · 二次** | 11-29 | 说明丙。")
    result = _stage_with_ledger(home, prev, back)
    assert result["ok"] is False
    assert any("#16" in e and "非法状态迁移" in e for e in result["errors"]), result["errors"]
