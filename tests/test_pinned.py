"""收尾批次三 · 项三：红线豁免区（pinned 机制 + 关卡硬校验）契约测试。

覆盖：变更单删除 / 降级 pinned 条目被拒收（各一组）；深梦整份提交 pinned 缺失 → 整单
拒收；名单为空不误伤（空 = 无约束，现有流程照常）；pinned 标记（📌pinned）稳定可解析。
全部用例在隔离 HERMES_HOME（tmp_path）下运行，夹具注入 ``dreams/pinned.json``，**不写
真实 ``~/.hermes/dreams/pinned.json``**。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for p in (REPO_ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from plugin.dream import (  # noqa: E402
    CHANGES_FILENAME,
    SYNTHESIS_FILENAME,
    _entry_base_name,
    dream_commit,
    load_pinned,
)
from repair_fixture import ledger_text  # noqa: E402

DATE = "2026-12-02"
SAMPLES = REPO_ROOT / "docs" / "samples"
SAMPLE = (SAMPLES / "SYNTHESIS-索引区样本.md").read_text(encoding="utf-8")
PINNED_NAME = "守时与否先看记录"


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


def _pin(home: Path, names: list[str]) -> None:
    """夹具注入名单（隔离 HOME，不写真实 pinned.json）。"""
    entries = [{"name": n, "section": "一、他是谁",
                "confirmed_at": "2026-12-02", "source": "梦提名"} for n in names]
    dreams = home / "dreams"
    dreams.mkdir(parents=True, exist_ok=True)
    (dreams / "pinned.json").write_text(
        json.dumps({"entries": entries}, ensure_ascii=False, indent=2), encoding="utf-8")


def _op(kind: str, **fields) -> dict:
    op = {"op": kind, "section": "二、怎么对他", "name": "先给结论再给过程",
          "reason": "示例理由", "source": f"repair/{DATE}.md #3"}
    op.update(fields)
    return op


def _stage(home: Path, order=None, synthesis: str | None = None) -> Path:
    staging = home / "dreaming" / "dream_staging" / DATE
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {DATE} · 常规夜一\n\n> 轮次 1\n\n今天的事。\n",
                                      encoding="utf-8")
    (staging / "repair.md").write_text(ledger_text("2026-11-29").replace("2026-11-29", DATE),
                                       encoding="utf-8")
    if order is not None:
        (staging / CHANGES_FILENAME).write_text(json.dumps(order, ensure_ascii=False),
                                                encoding="utf-8")
    if synthesis is not None:
        (staging / SYNTHESIS_FILENAME).write_text(synthesis, encoding="utf-8")
    return staging


def _syn(home: Path) -> str:
    return (home / "dreams" / SYNTHESIS_FILENAME).read_text(encoding="utf-8")


# ---------------------------------------------------------------- 单元 ------

def test_load_pinned_empty_when_missing(tmp_path):
    assert load_pinned(tmp_path) == []


def test_load_pinned_parses_names(tmp_path):
    _pin(tmp_path, [PINNED_NAME, "别替他做取舍"])
    assert load_pinned(tmp_path) == [PINNED_NAME, "别替他做取舍"]


def test_entry_base_name_strips_pinned_mark():
    assert _entry_base_name(f"守时与否先看记录 📌pinned") == PINNED_NAME
    assert _entry_base_name(PINNED_NAME) == PINNED_NAME


# ---------------------------------------------------------------- 变更单 ------

def test_pinned_demote_rejected(home):
    """变更单对 pinned 条目 demote → 整单拒收（同单其它合法 op 也不落）。"""
    _pin(home, [PINNED_NAME])
    order = {"date": DATE, "ops": [
        _op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。"),
        _op("demote", section="一、他是谁", name=PINNED_NAME),
    ]}
    _stage(home, order)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("受保护条目被降权" in e and PINNED_NAME in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE  # 现行综合稿不动


def test_pinned_delete_rejected(home):
    """变更单对 pinned 条目 delete → 拒收（原本就不支持删除，补 pinned 专项断言）。"""
    _pin(home, [PINNED_NAME])
    order = {"date": DATE, "ops": [
        {"op": "delete", "section": "一、他是谁", "name": PINNED_NAME,
         "reason": "想删", "source": f"repair/{DATE}.md #1"},
    ]}
    _stage(home, order)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("没有删除操作" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_empty_pinned_list_no_constraint(home):
    """名单为空（或缺文件）→ 无约束：同样的增量变更照常通过。"""
    order = {"date": DATE, "ops": [
        _op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。"),
    ]}
    _stage(home, order)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result


# ---------------------------------------------------------------- 深梦 --------

def test_pinned_full_submission_missing_rejected(home):
    """深梦整份提交里 pinned 条目缺失 → 整单拒收。"""
    _pin(home, [PINNED_NAME])
    index_line = "- **守时与否先看记录** — 一、他是谁 › 第 1 条；判断他是否守时\n"
    entry_body = "### 守时与否先看记录\n示例判断甲：他判断一件事是否发生过，只认记录，不认印象。\n（据 2026-11-30 梦）\n"
    reduced = SAMPLE.replace(index_line, "").replace(entry_body, "")
    assert PINNED_NAME not in reduced and reduced != SAMPLE
    _stage(home, synthesis=reduced)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("受保护条目缺失" in e and PINNED_NAME in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE  # 拒收不搬家


def test_pinned_mark_heading_still_satisfies_list(home):
    """条目带 📌pinned 标记（### 名字 📌pinned）仍被关卡认定为存在（标记稳定可解析）。"""
    _pin(home, [PINNED_NAME])
    # 把正文里的条目标题改成带 pinned 标记，索引行同步
    full = SAMPLE.replace("### 守时与否先看记录\n", f"### 守时与否先看记录 📌pinned\n")
    full = full.replace("- **守时与否先看记录** —", f"- **守时与否先看记录 📌pinned** —")
    _stage(home, synthesis=full)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
