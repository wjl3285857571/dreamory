"""对账（只读）契约测试。

覆盖：隔离 HOME 构造重复/冲突样本准确列出；预演前后宿主两文件 sha256 一致（零改动）；
宿主文件不可读时静默降级；reconcile.md 进白名单可提交、目标已存在拒收（只许新建）。
全部用例在隔离 HERMES_HOME（tmp_path）下运行，绝不触碰生产 ~/.hermes 与真实记忆文件。
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for p in (REPO_ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core import reconcile  # noqa: E402
from plugin.dream import (  # noqa: E402
    RECONCILE_DIRNAME,
    RECONCILE_FILENAME,
    dream_commit,
    dream_prep,
)
from repair_fixture import ledger_text  # noqa: E402

DATE = "2026-12-02"
DUP_LINE = "用户偏好结论先行，不铺垫。"
CONFLICT_HOST = "opencode 桥端口 4600"
CONFLICT_DREAM = "opencode 桥端口 5577"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _host_memory_file(home: Path) -> Path:
    return home / "memories" / "MEMORY.md"


def _host_user_file(home: Path) -> Path:
    return home / "memories" / "USER.md"


def _write_host_files(home: Path) -> None:
    mem = _host_memory_file(home)
    usr = _host_user_file(home)
    mem.parent.mkdir(parents=True, exist_ok=True)
    mem.write_text(f"# 长期记忆\n\n{DUP_LINE}\n{CONFLICT_HOST}\n", encoding="utf-8")
    usr.write_text("# 用户\n\n用户喜欢直接沟通。\n", encoding="utf-8")


def _write_synthesis(home: Path) -> None:
    syn = home / "dreams" / "SYNTHESIS.md"
    syn.parent.mkdir(parents=True, exist_ok=True)
    syn.write_text(
        "# SYNTHESIS\n\n## 索引\n\n## 一、\n\n"
        f"### 结论先行\n{DUP_LINE}\n\n"
        f"### 端口\n{CONFLICT_DREAM}\n",
        encoding="utf-8",
    )


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------- 单元 ------

def test_build_reconcile_candidates_lists_duplicate_and_conflict():
    host = {"MEMORY.md": f"{DUP_LINE}\n{CONFLICT_HOST}\n"}
    synth = f"# S\n## 一\n\n### 结论先行\n{DUP_LINE}\n\n### 端口\n{CONFLICT_DREAM}\n"
    # v0.3.0 默认降级口径：只报真矛盾，重复/小出入不进对账单
    cands = reconcile.build_reconcile_candidates(host, synth)
    types = {(c["type"], c["host"]["text"], c["dream"]["text"]) for c in cands}
    assert ("conflict", CONFLICT_HOST, CONFLICT_DREAM) in types
    assert not any(c["type"] == "duplicate" for c in cands)
    # 肯否定相反说法也判为真矛盾
    cands_neg = reconcile.build_reconcile_candidates(
        {"MEMORY.md": "代理服务默认启用缓存"},
        "# S\n## 一\n\n### 缓存\n代理服务禁止使用缓存\n",
    )
    assert len(cands_neg) == 1 and cands_neg[0]["type"] == "conflict"


def test_build_reconcile_candidates_no_shared_content_is_empty():
    cands = reconcile.build_reconcile_candidates(
        {"MEMORY.md": "完全不相关的句子。"}, "另一句毫不相干的话。")
    assert cands == []


def test_load_host_memory_skips_when_missing(tmp_path):
    res = reconcile.load_host_memory(tmp_path, {})
    assert res["skipped"] is True
    assert "不可读" in res["reason"]
    assert res["texts"] == {}


# ---------------------------------------------------------------- 集成 ------

def test_prep_reconcile_lists_and_sha256_unchanged(home):
    """预演：构造重复+冲突样本，dream_prep 的对账节准确列出；宿主两文件 sha256 前后一致。"""
    _write_host_files(home)
    _write_synthesis(home)
    mem_before = _sha256(_host_memory_file(home))
    usr_before = _sha256(_host_user_file(home))

    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    rec = result["reconcile"]
    assert rec["skipped"] is False
    assert str(_host_memory_file(home)) in [str(x) for x in rec["host_files_read"]]
    pairs = {(c["type"], c["host"]["text"], c["dream"]["text"]) for c in rec["candidates"]}
    assert ("conflict", CONFLICT_HOST, CONFLICT_DREAM) in pairs
    assert not any(c["type"] == "duplicate" for c in rec["candidates"])

    # 零改动证据：预演前后宿主两文件哈希一致
    assert _sha256(_host_memory_file(home)) == mem_before
    assert _sha256(_host_user_file(home)) == usr_before

    # 备料包里有对账节（v0.3.0 降级口径：只报真矛盾）
    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "## 对账" in text
    assert "真矛盾" in text and "疑似冲突" in text


def test_prep_reconcile_degrades_silently_when_host_missing(home):
    """宿主两文件不可读 → 静默降级：prep 不报错，对账节写「跳过对账」。"""
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["reconcile"]["skipped"] is True
    assert "不可读" in result["reconcile"]["reason"]
    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "跳过对账" in text


# ---------------------------------------------------------------- commit -----

def _stage_full(home: Path, *, reconcile_text: str | None = None) -> Path:
    staging = home / "dreaming" / "dream_staging" / DATE
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {DATE} · 常规夜一\n\n今天的事。\n", encoding="utf-8")
    (staging / "repair.md").write_text(ledger_text("2026-11-29").replace("2026-11-29", DATE),
                                       encoding="utf-8")
    (staging / "SYNTHESIS.md").write_text("# SYNTHESIS 新版\n\n## 索引\n- **条目** — 正文\n\n## 一、\n\n### 条目\n正文。\n",
                                           encoding="utf-8")
    if reconcile_text is not None:
        (staging / RECONCILE_FILENAME).write_text(reconcile_text, encoding="utf-8")
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    old = "# SYNTHESIS 旧版\n\n## 索引\n\n## 一、\n\n### 条目\n正文。\n"
    (home / "dreams" / "SYNTHESIS.md").write_text(old, encoding="utf-8")
    (home / "dreams" / "archive").mkdir(parents=True, exist_ok=True)
    (home / "dreams" / "archive" / "SYNTHESIS-2026-11-30.md").write_text(old, encoding="utf-8")
    (home / "dreams" / "repair").mkdir(parents=True, exist_ok=True)
    (home / "dreams" / "repair" / "2026-11-30.md").write_text(ledger_text("2026-11-29"),
                                                               encoding="utf-8")
    return staging


def test_commit_moves_reconcile_new(home):
    """reconcile.md 进白名单后随整份提交搬到 dreams/reconcile/<date>.md（只许新建）。"""
    _stage_full(home, reconcile_text="# 对账单\n\n一条待裁决。\n")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    target = home / "dreams" / RECONCILE_DIRNAME / f"{DATE}.md"
    assert target.is_file()
    assert target.read_text(encoding="utf-8").startswith("# 对账单")
    assert str(target) in result["moved"]


def test_commit_rejects_reconcile_overwrite(home):
    """对账单目标已存在 → 只许新建，拒收不覆盖。"""
    target_dir = home / "dreams" / RECONCILE_DIRNAME
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / f"{DATE}.md").write_text("# 已有对账单\n", encoding="utf-8")
    _stage_full(home, reconcile_text="# 新对账单\n")
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("只许新建" in e for e in result["errors"]), result
    assert (target_dir / f"{DATE}.md").read_text(encoding="utf-8") == "# 已有对账单\n"
