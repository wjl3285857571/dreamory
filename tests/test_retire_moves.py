"""冷热分层 · 批次 2（关卡层）契约测试：retire / restore 搬移。

覆盖（任务书 3.6 + 批次 2 单测要求）：
- 退休后综合稿正文与索引都消失，索引与正文仍 1:1
- RETIRED.md 里的正文与原稿逐字一致（元信息带原节 / 退休 / 关键词 / 最近命中）
- 恢复后条目回到原节末尾、索引补行、RETIRED.md 只加「恢复」标记不删条目
- 同名重复退休不产生重复条目（且恢复标记会被清掉，否则删除校验不认）
- 原节在综合稿里不存在时 restore 拒收，不自造节
- 整份提交通道：只有已搬进 RETIRED.md（且未恢复）的删除才放行，其它删除照旧拒收
- 变更单 schema：retire 必填 section、restore 不需要 section、未知 op 仍拒收
- 整单任一 op 不过 → RETIRED.md 一个字都不落（搬移是暂存后统一落盘）

全部用例在隔离 HERMES_HOME（tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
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

from plugin.dream import (  # noqa: E402
    CHANGES_FILENAME,
    SYNTHESIS_FILENAME,
    dream_commit,
    parse_synthesis,
    synthesis_health_errors,
)
from core.retire import (  # noqa: E402
    load_retire_state,
    parse_retired,
    retired_path,
    save_retire_state,
)
from repair_fixture import ledger_text  # noqa: E402

DATE = "2026-12-02"
DATE2 = "2026-12-03"
SAMPLES = REPO_ROOT / "docs" / "samples"
SAMPLE = (SAMPLES / "SYNTHESIS-索引区样本.md").read_text(encoding="utf-8")

# 样本条目（docs/samples/SYNTHESIS-索引区样本.md）——正文一字不改是本批次的红线
TARGET = "守时与否先看记录"
TARGET_SECTION = "一、他是谁"
TARGET_BODY = "示例判断甲：他判断一件事是否发生过，只认记录，不认印象。\n（据 2026-11-30 梦）"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    dreams = tmp_path / "dreams"
    (dreams / "archive").mkdir(parents=True)
    (dreams / "repair").mkdir(parents=True)
    (dreams / SYNTHESIS_FILENAME).write_text(SAMPLE, encoding="utf-8")
    (dreams / "archive" / "SYNTHESIS-2026-11-30.md").write_text(SAMPLE, encoding="utf-8")
    (dreams / "repair" / "2026-11-30.md").write_text(ledger_text("2026-11-29"), encoding="utf-8")
    return tmp_path


def _stage(home: Path, order=None, synthesis: str | None = None, date: str = DATE) -> Path:
    staging = home / "dreaming" / "dream_staging" / date
    if staging.exists():
        import shutil
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {date} · 常规夜一\n\n> 轮次 1\n\n今天的事。\n",
                                      encoding="utf-8")
    (staging / "repair.md").write_text(ledger_text("2026-11-29").replace("2026-11-29", date),
                                       encoding="utf-8")
    if order is not None:
        (staging / CHANGES_FILENAME).write_text(json.dumps(order, ensure_ascii=False),
                                               encoding="utf-8")
    if synthesis is not None:
        (staging / SYNTHESIS_FILENAME).write_text(synthesis, encoding="utf-8")
    return staging


def _syn(home: Path) -> str:
    return (home / "dreams" / SYNTHESIS_FILENAME).read_text(encoding="utf-8")


def _retired(home: Path) -> str:
    return retired_path(home).read_text(encoding="utf-8")


def _retire_op(name: str = TARGET, section: str = TARGET_SECTION, **extra) -> dict:
    op = {"op": "retire", "section": section, "name": name,
          "reason": "连续 25 晚零命中", "source": "dreaming/dream_input/2026-12-02.md#退休候选"}
    op.update(extra)
    return op


def _restore_op(name: str = TARGET, **extra) -> dict:
    op = {"op": "restore", "name": name,
          "reason": "命中 2 词：记录、印象；跨 2 会话", "source": "dreaming/dream_input/2026-12-03.md#退休库命中"}
    op.update(extra)
    return op


# ------------------------------------------------------------------ 退休 -----

def test_retire_moves_body_verbatim_and_removes_entry_and_index(home):
    """退休：正文与索引行都从综合稿消失；RETIRED.md 正文与原稿逐字一致；1:1 仍成立。"""
    _stage(home, {"date": DATE, "ops": [_retire_op()]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result

    new = _syn(home)
    assert f"### {TARGET}" not in new, "退休后条目正文必须从综合稿消失"
    assert f"- **{TARGET}** —" not in new, "退休后索引行必须从综合稿消失"
    # 其它条目一个字都没动
    assert "示例判断乙：任何方案先回答「怎么验证」，再谈好坏。" in new
    assert synthesis_health_errors(new) == []
    parsed = parse_synthesis(new)
    assert [n for n, _p in parsed["index"]] == [n for _s, n in parsed["entries"]]
    assert len(parsed["entries"]) == 4

    # RETIRED.md：正文与综合稿原稿逐字一致（不 strip 以外的任何改动）
    entries = parse_retired(_retired(home))
    assert [e["name"] for e in entries] == [TARGET]
    only = entries[0]
    assert only["body"] == TARGET_BODY
    assert only["section"] == TARGET_SECTION
    assert only["retired_on"].startswith(DATE)
    assert only["keywords"], "RETIRED.md 必须带关键词"
    assert only["restored"] is False
    assert "## 退休条目" in _retired(home)

    # RETIRED.md 不进综合稿，也不进 staging 白名单（不会跟着 commit 搬走）
    assert (home / "dreams" / "RETIRED.md").is_file()
    assert not (home / "dreaming" / "dream_staging" / DATE / "RETIRED.md").exists()


def test_retire_takes_keywords_and_streak_from_retire_state(home):
    """退休元信息取 retire_state 的关键词与 streak；摘掉该条目的账（账只跟综合稿条目走）。"""
    save_retire_state(home, {"version": 1, "entries": {
        TARGET: {"section": TARGET_SECTION, "keywords": ["记录", "印象", "守时"],
                 "keywords_version": 1, "first_seen": "2026-11-01",
                 "zero_streak": 26, "last_checked": "2026-12-01", "last_hit": "2026-11-02"},
        "别替他做取舍": {"section": "二、怎么对他", "keywords": ["取舍"], "keywords_version": 1,
                    "first_seen": "2026-11-01", "zero_streak": 3,
                    "last_checked": "2026-12-01", "last_hit": ""},
    }})
    _stage(home, {"date": DATE, "ops": [_retire_op()]})
    assert dream_commit(DATE, home=home)["ok"] is True

    only = parse_retired(_retired(home))[0]
    assert only["keywords"] == ["记录", "印象", "守时"]
    assert "26" in only["retired_on"]
    assert only["last_hit"] == "2026-11-02"
    state = load_retire_state(home)
    assert TARGET not in state["entries"], "搬出去的条目要从 retire_state 摘账"
    assert "别替他做取舍" in state["entries"], "没搬的条目账不许动"


def test_restore_puts_entry_back_at_section_end_with_index(home):
    """恢复：正文回到原节末尾、索引补一行、RETIRED.md 只加「恢复」标记且条目仍在。"""
    _stage(home, {"date": DATE, "ops": [_retire_op()]})
    assert dream_commit(DATE, home=home)["ok"] is True
    retired_after_retire = _retired(home)

    _stage(home, {"date": DATE2, "ops": [_restore_op()]}, date=DATE2)
    result = dream_commit(DATE2, home=home)
    assert result["ok"] is True, result

    new = _syn(home)
    assert f"### {TARGET}\n{TARGET_BODY}" in new, "恢复必须原样搬回正文"
    assert f"- **{TARGET}** — {TARGET_SECTION}" in new
    # 回到原节末尾：「一、他是谁」里在「先问「能不能验证」」之后，「二、怎么对他」之前
    assert new.index(f"### {TARGET}") > new.index("### 先问「能不能验证」")
    assert new.index(f"### {TARGET}") < new.index("## 二、怎么对他")
    assert synthesis_health_errors(new) == []

    # RETIRED.md：条目没被删，正文不动，只多了一行「恢复」
    entries = parse_retired(_retired(home))
    assert len(entries) == 1 and entries[0]["name"] == TARGET
    assert entries[0]["body"] == TARGET_BODY
    assert entries[0]["restored"] is True
    assert f"- 恢复：{DATE2}" in _retired(home)
    assert len(_retired(home)) > len(retired_after_retire)


def test_retire_again_after_restore_does_not_duplicate(home):
    """同名重复退休：RETIRED.md 仍只有一条，恢复标记被清掉（否则删除校验不认）。"""
    _stage(home, {"date": DATE, "ops": [_retire_op()]})
    assert dream_commit(DATE, home=home)["ok"] is True
    _stage(home, {"date": DATE2, "ops": [_restore_op()]}, date=DATE2)
    assert dream_commit(DATE2, home=home)["ok"] is True

    date3 = "2026-12-04"
    _stage(home, {"date": date3, "ops": [_retire_op()]}, date=date3)
    result = dream_commit(date3, home=home)
    assert result["ok"] is True, result

    entries = parse_retired(_retired(home))
    assert len(entries) == 1, f"同名重复退休不得新增重复条目：{[e['name'] for e in entries]}"
    assert entries[0]["restored"] is False, "再次退休必须清掉恢复标记"
    assert "- 恢复：" not in _retired(home)
    assert entries[0]["retired_on"].startswith(date3)
    assert entries[0]["body"] == TARGET_BODY


# ------------------------------------------------------------------ 拒收 -----

def test_restore_rejected_when_original_section_missing(home):
    """原节在综合稿里不存在 → restore 拒收，不许自己造节；综合稿一字不动。"""
    (home / "dreams" / "RETIRED.md").write_text(
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n### 幽灵条目\n"
        "- 原节：九、没有这节\n- 退休：2026-12-01\n- 关键词：幽灵、条目\n- 最近命中：无\n\n"
        "幽灵正文原样一行。\n",
        encoding="utf-8",
    )
    retired_before = _retired(home)
    _stage(home, {"date": DATE, "ops": [_restore_op("幽灵条目")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("不存在" in e and "不许自己造节" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE
    assert "## 九、没有这节" not in _syn(home), "不得凭空造节"
    assert _retired(home) == retired_before, "拒收时 RETIRED.md 不许被改"


def test_restore_rejected_when_entry_not_in_retired(home):
    _stage(home, {"date": DATE, "ops": [_restore_op("根本没退休过")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("RETIRED.md 里没有条目" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_retire_rejected_when_entry_missing_and_no_retired_written(home):
    """整单里 retire 找不到条目 / 另一个 op 出错 → RETIRED.md 一个字都不落。"""
    _stage(home, {"date": DATE, "ops": [
        _retire_op(),
        _retire_op(name="根本没这条", section=TARGET_SECTION),
    ]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("找不到条目" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE
    assert not retired_path(home).exists(), "整单拒收时 RETIRED.md 不许半途落盘"


@pytest.mark.parametrize("kind", ["delete", "remove", "drop"])
def test_delete_ops_still_rejected(home, kind):
    """仍然没有删除操作：delete / remove / drop 照旧拒收。"""
    _stage(home, {"date": DATE, "ops": [{"op": kind, "section": TARGET_SECTION,
                                        "name": TARGET, "reason": "x", "source": "y"}]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("没有删除操作" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_schema_requires_section_for_retire_but_not_for_restore(home):
    _stage(home, {"date": DATE, "ops": [{"op": "retire", "name": TARGET,
                                        "reason": "x", "source": "y"}]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("retire 缺 section" in e for e in result["errors"]), result

    # restore 不需要 section（原节从 RETIRED.md 元信息取）：这里只校验 schema 放行，走业务拒收
    _stage(home, {"date": DATE, "ops": [{"op": "restore", "name": TARGET,
                                        "reason": "x", "source": "y"}]})
    result = dream_commit(DATE, home=home)
    assert not any("restore 缺 section" in e for e in result["errors"]), result
    assert any("RETIRED.md 里没有条目" in e for e in result["errors"]), result


def test_retire_and_restore_keep_bullet_body_verbatim(home):
    """正文里以「- 」开头的列表行也算正文（元信息只认小标题后第一段）——搬家往返逐字一致。"""
    body = "- 第一条：记录优先\n- 第二条：印象不算\n（据 2026-12-01 梦）"
    syn = ("# SYNTHESIS\n\n## 索引\n- **列表条目** — 一、项目\n- **旁条** — 二、其它\n\n---\n\n"
           "## 一、项目\n\n### 列表条目\n" + body + "\n\n## 二、其它\n\n### 旁条\n旁条正文。\n")
    (home / "dreams" / SYNTHESIS_FILENAME).write_text(syn, encoding="utf-8")

    _stage(home, {"date": DATE, "ops": [_retire_op("列表条目", "一、项目")]})
    assert dream_commit(DATE, home=home)["ok"] is True
    got = parse_retired(_retired(home))[0]
    assert got["body"] == body, f"列表正文被改写：{got['body']!r}"

    _stage(home, {"date": DATE2, "ops": [_restore_op("列表条目")]}, date=DATE2)
    assert dream_commit(DATE2, home=home)["ok"] is True
    new = _syn(home)
    assert f"### 列表条目\n{body}" in new
    assert synthesis_health_errors(new) == []


# ------------------------------------------------------------------ 同晚 -----

def test_same_night_restore_then_retire_in_one_order(home):
    """同一晚先复活再退休：一张变更单里两个 op 都要生效，索引与正文仍 1:1。"""
    (home / "dreams" / "RETIRED.md").write_text(
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n### 搬到冷的条目\n"
        "- 原节：三、不能碰的\n- 退休：2026-12-01（连续 25 晚零命中）\n"
        "- 关键词：冷条目、原样\n- 最近命中：无\n\n"
        "冷条目正文原样。\n",
        encoding="utf-8",
    )
    _stage(home, {"date": DATE, "ops": [_restore_op("搬到冷的条目"), _retire_op()]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert result["applied_ops"] == 2

    new = _syn(home)
    assert "### 搬到冷的条目\n冷条目正文原样。" in new
    assert f"### {TARGET}" not in new
    parsed = parse_synthesis(new)
    assert [n for n, _p in parsed["index"]] == [n for _s, n in parsed["entries"]]
    assert synthesis_health_errors(new) == []

    entries = {e["name"]: e for e in parse_retired(_retired(home))}
    assert entries["搬到冷的条目"]["restored"] is True
    assert entries[TARGET]["restored"] is False
    assert len(entries) == 2, "恢复不删条目 + 退休新增一条 = 2 条"


# ------------------------------------------------------- 整份通道删除校验 -----

def _syn_without_target() -> str:
    lines = SAMPLE.split("\n")
    out: list[str] = []
    skip_body = False
    for line in lines:
        if line.strip() == f"### {TARGET}":
            skip_body = True
            continue
        if skip_body:
            if line.startswith("### ") or line.startswith("## "):
                skip_body = False
            else:
                continue
        if line.startswith(f"- **{TARGET}** —"):
            continue
        out.append(line)
    return "\n".join(out)


def test_full_submission_rejects_deletion_not_in_retired(home):
    """整份提交删掉旧条目，但它没进 RETIRED.md → 照旧拒收。"""
    _stage(home, synthesis=_syn_without_target())
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("删除了旧条目" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_full_submission_allows_legal_retirement(home):
    """整份提交删掉的旧条目已在 RETIRED.md 且未标记恢复 → 放行为合法退休。"""
    new_full = _syn_without_target()
    (home / "dreams" / "RETIRED.md").write_text(
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n"
        f"### {TARGET}\n- 原节：{TARGET_SECTION}\n- 退休：2026-12-01（连续 25 晚零命中）\n"
        "- 关键词：记录、印象\n- 最近命中：无\n\n"
        f"{TARGET_BODY}\n",
        encoding="utf-8",
    )
    _stage(home, synthesis=new_full)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert _syn(home) == new_full


def test_full_submission_still_rejects_entry_marked_restored(home):
    """RETIRED.md 里标了「恢复」的条目再被删 → 不算合法退休，照旧拒收。"""
    (home / "dreams" / "RETIRED.md").write_text(
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n"
        f"### {TARGET}\n- 原节：{TARGET_SECTION}\n- 退休：2026-12-01\n"
        "- 关键词：记录、印象\n- 最近命中：无\n- 恢复：2026-12-02（命中 2 词）\n\n"
        f"{TARGET_BODY}\n",
        encoding="utf-8",
    )
    _stage(home, synthesis=_syn_without_target())
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("删除了旧条目" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE
