"""演化批次一 · 项三：综合稿增量编辑（变更单）+ 深梦兜底（docs/TASK-evolution-batch1.md §三）。

- 常规夜 staging 放 ``changes.json``（add / modify / demote，每条带理由与出处），以现行综合稿为底
  应用，再对整份综合稿体检（上限 / 索引区与正文一一对应 / 受保护条目完整），一项不过整单拒收；
- 整份通道（``SYNTHESIS.md``）保留，专供深梦；
- 深梦触发：定量（条数 / 字节占比双口径）、定期（30 天）、异常（连续拒收）。
全部用例在隔离 HERMES_HOME（tmp_path）下运行；综合稿与变更单样本在 docs/samples/，全部虚构。
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (REPO_ROOT, Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from plugin.dream import (  # noqa: E402
    CHANGES_FILENAME,
    DEMOTE_MARK,
    SYNTHESIS_FILENAME,
    SYNTHESIS_INDEX_HEADING,
    SYNTHESIS_MAX_BYTES,
    SYNTHESIS_STATE_FILENAME,
    apply_change_order,
    dream_commit,
    dream_mode,
    dream_prep,
    load_synthesis_state,
    parse_synthesis,
    synthesis_health_errors,
)
from repair_fixture import ledger_text  # noqa: E402

DATE = "2026-12-02"
SAMPLES = REPO_ROOT / "docs" / "samples"
SAMPLE = (SAMPLES / "SYNTHESIS-索引区样本.md").read_text(encoding="utf-8")
SAMPLE_ORDER = json.loads((SAMPLES / "changes-样本.json").read_text(encoding="utf-8"))


def _op(kind: str, **fields) -> dict:
    op = {"op": kind, "section": "二、怎么对他", "name": "先给结论再给过程",
          "reason": "示例理由", "source": "repair/2026-12-02.md #3"}
    op.update(fields)
    return op


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """现行综合稿 = 样本（旧版已在 archive），上一份台账 = 夹具 11-29。"""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    dreams = tmp_path / "dreams"
    (dreams / "archive").mkdir(parents=True)
    (dreams / "repair").mkdir(parents=True)
    (dreams / SYNTHESIS_FILENAME).write_text(SAMPLE, encoding="utf-8")
    (dreams / "archive" / "SYNTHESIS-2026-11-30.md").write_text(SAMPLE, encoding="utf-8")
    (dreams / "repair" / "2026-11-30.md").write_text(ledger_text("2026-11-29"), encoding="utf-8")
    return tmp_path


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
        (staging / CHANGES_FILENAME).write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
    if synthesis is not None:
        (staging / SYNTHESIS_FILENAME).write_text(synthesis, encoding="utf-8")
    return staging


def _syn(home: Path) -> str:
    return (home / "dreams" / SYNTHESIS_FILENAME).read_text(encoding="utf-8")


def _state(home: Path, **values) -> dict:
    """直接落一份状态文件（模拟历史累计）。"""
    path = home / "dreams" / SYNTHESIS_STATE_FILENAME
    state = {"last_full_date": "2026-11-30", "last_full_bytes": len(SAMPLE.encode("utf-8")),
             "ops_since_full": 0, "bytes_since_full": 0, "reject_streak": 0, "deep_due": ""}
    state.update(values)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return state


def _set_state(home: Path, **values) -> None:
    path = home / "dreams" / SYNTHESIS_STATE_FILENAME
    state = load_synthesis_state(home)
    state.update(values)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- 应用组 -----

def test_increment_applies_add_modify_demote(home):
    """样本变更单（add + modify + demote）过关：新版综合稿、索引同步、旧版归档、变更单留痕。"""
    staging = _stage(home, SAMPLE_ORDER)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert result["mode"] == "increment" and result["applied_ops"] == 3
    assert result["deep_due"] == ""

    new = _syn(home)
    # add：新条目进了「二、怎么对他」节末尾，索引多一行
    assert "### 先问一句「要结论还是要过程」" in new
    assert new.index("### 先问一句「要结论还是要过程」") > new.index("## 二、怎么对他")
    assert new.index("### 先问一句「要结论还是要过程」") < new.index("## 三、不能碰的")
    assert f"- **先问一句「要结论还是要过程」** — 二、怎么对他" in new
    # modify：old 换成 new
    assert "结论先行，过程放后，不铺垫；超过三段先给一行摘要。" in new
    assert "结论先行，过程放后，不铺垫。\n" not in new
    # demote：只标记，条目仍在
    assert f"> 已降权（{DATE}）：" in new
    assert f"- **守时与否先看记录** — {DEMOTE_MARK}" in new
    assert "### 守时与否先看记录" in new
    # 整份体检通过：索引与正文一一对应
    parsed = parse_synthesis(new)
    assert [n for n, _p in parsed["index"]] == [n for _s, n in parsed["entries"]]
    assert len(parsed["entries"]) == 6
    assert synthesis_health_errors(new) == []

    # 留痕与归档：变更单进 dreams/changes/，现行旧版在 archive 里有一份；staging 清空
    assert json.loads((home / "dreams" / "changes" / f"{DATE}.json").read_text(encoding="utf-8")) == SAMPLE_ORDER
    archived = [p.read_text(encoding="utf-8") for p in (home / "dreams" / "archive").glob("*.md")]
    assert archived == [SAMPLE]  # archive 里本就有同内容的旧版，不重复归档
    assert not any(staging.iterdir())

    # 状态：累计 3 条，未到深梦阈值
    state = load_synthesis_state(home)
    assert state["ops_since_full"] == 3 and state["deep_due"] == "" and state["reject_streak"] == 0


def test_increment_on_old_format_generates_index(home):
    """旧格式综合稿（没有索引区）：增量夜机械补出索引区（指针 = 所在节），正文一字不改。"""
    old = ("# SYNTHESIS · 示例\n\n> 头部。\n\n"
           "## 索引（装载先看这 6 行）\n- **旧式一行** — 旧式索引，不是新格式\n\n"
           "## 一、他是谁\n\n### 条目甲\n正文甲。\n\n## 二、怎么对他\n\n### 条目乙\n正文乙。\n")
    (home / "dreams" / SYNTHESIS_FILENAME).write_text(old, encoding="utf-8")
    _stage(home, {"date": DATE, "ops": [_op("modify", section="二、怎么对他", name="条目乙",
                                            old="正文乙。", new="正文乙（已更新）。")]})
    assert dream_commit(DATE, home=home)["ok"] is True
    new = _syn(home)
    assert new.index(SYNTHESIS_INDEX_HEADING) < new.index("## 索引（装载先看这 6 行）")
    assert new.index("## 索引（装载先看这 6 行）") < new.index("## 一、他是谁")
    assert "- **条目甲** — 一、他是谁" in new and "- **条目乙** — 二、怎么对他" in new
    assert "- **旧式一行** — 旧式索引，不是新格式" in new  # 旧式节原样保留，不动内容
    assert "### 条目乙\n正文乙（已更新）。" in new
    assert "正文甲。" in new
    assert parse_synthesis(new)["entries"] == [("一、他是谁", "条目甲"), ("二、怎么对他", "条目乙")]


def test_increment_archives_current_before_replacing(home):
    """archive 里没有现行旧版时，增量提交前先归档一份（版本只增不毁），目标已存在不同内容不覆盖。"""
    (home / "dreams" / "archive" / "SYNTHESIS-2026-11-30.md").unlink()
    (home / "dreams" / "archive" / f"SYNTHESIS-{DATE}-pre-increment.md").write_text("别的", encoding="utf-8")
    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。",
                                            new="结论先行，过程放后。")]})
    assert dream_commit(DATE, home=home)["ok"] is True
    archive = home / "dreams" / "archive"
    assert (archive / f"SYNTHESIS-{DATE}-pre-increment.md").read_text(encoding="utf-8") == "别的"
    assert (archive / f"SYNTHESIS-{DATE}-pre-increment-2.md").read_text(encoding="utf-8") == SAMPLE


def test_apply_change_order_is_pure_on_base_text():
    """纯函数：应用不改入参文本，索引行插在最后一条索引之后。"""
    new, errors = apply_change_order(SAMPLE, SAMPLE_ORDER, DATE)
    assert errors == []
    assert new != SAMPLE and SAMPLE.startswith("# SYNTHESIS · ")
    lines = new.splitlines()
    index_lines = lines[lines.index(SYNTHESIS_INDEX_HEADING) + 1:lines.index("---")]
    assert index_lines.index("- **别替他做取舍** — 二、怎么对他 › 第 4 条；列出选项与代价，由他拍板") \
        < index_lines.index("- **先问一句「要结论还是要过程」** — 二、怎么对他") \
        < index_lines.index("- **不动他的配置文件** — 三、不能碰的 › 第 5 条；改配置前先问")


# ---------------------------------------------------------------- 拒收组 -----

def test_increment_rejected_when_old_mismatch(home):
    """modify 的 old 与现行正文对不上 → 整单拒收，现行综合稿与 staging 原样不动。"""
    order = {"date": DATE, "ops": [_op("modify", old="正文里没有这句", new="新句"),
                                    _op("add", name="新条目", body="正文")]}
    staging = _stage(home, order)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("ops[1] modify" in e and "对不上" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE                     # 整单拒收：同一单里合法的 add 也不落
    assert (staging / CHANGES_FILENAME).exists()   # 产物留在 staging
    assert not (home / "dreams" / "changes").exists()
    state = load_synthesis_state(home)
    assert state["reject_streak"] == 1 and state["deep_due"] == ""


@pytest.mark.parametrize("kind", ["delete", "remove", "drop"])
def test_increment_rejects_delete_operations(home, kind):
    """没有删除操作：变更单里出现 delete / remove / drop 一律拒收（红线：不许自动删记忆）。"""
    order = {"date": DATE, "ops": [{"op": kind, "section": "一、他是谁", "name": "守时与否先看记录",
                                    "reason": "示例", "source": "示例"}]}
    _stage(home, order)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("没有删除操作" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_increment_rejects_unknown_section_and_duplicate_name(home):
    staging = _stage(home, {"date": DATE, "ops": [_op("add", section="九、没有这节", name="新条目", body="正文")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False and any("找不到节" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE

    _stage(home, {"date": DATE, "ops": [_op("add", name="先给结论再给过程", body="正文")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False and any("已存在" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_increment_rejects_schema_violations(home):
    """缺理由 / 出处、date 不符、ops 为空、往索引区本节加条目——都是格式拒收。"""
    cases = [
        ({"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="新", reason="")]}, "缺 reason"),
        ({"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="新", source="")]}, "缺 source"),
        ({"date": "2026-12-01", "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="新")]}, "date 与提交日不符"),
        ({"date": DATE, "ops": []}, "非空数组"),
        ({"date": DATE, "ops": [_op("add", section="索引", name="新条目", body="正文")]}, "索引区本节"),
        ({"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="")]}, "缺 new"),
    ]
    for order, marker in cases:
        _set_state(home, deep_due="", reject_streak=0)
        _stage(home, order)
        result = dream_commit(DATE, home=home)
        assert result["ok"] is False, (marker, result)
        assert any(marker in e for e in result["errors"]), (marker, result)
    assert _syn(home) == SAMPLE


def test_increment_rejects_demote_of_protected_entry(home):
    """关卡体检（第四项未启用，以普通条目模拟受保护）：demote 受保护条目 → 整单拒收，
    同单里其它合法操作也不落；不带保护名单时同一单通过。"""
    order = {"date": DATE, "ops": [
        _op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。"),
        _op("demote", section="一、他是谁", name="守时与否先看记录"),
    ]}
    _stage(home, order)
    result = dream_commit(DATE, home=home, protected_names=["守时与否先看记录"])
    assert result["ok"] is False
    assert any("受保护条目被降权" in e and "守时与否先看记录" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE
    assert "结论先行，过程放后。\n" not in _syn(home)

    # 对照：没有保护名单 → 同一单通过（受保护机制只在给了名单时生效）
    _stage(home, order)
    assert dream_commit(DATE, home=home)["ok"] is True


def test_increment_rejects_when_protected_entry_missing(home):
    """受保护条目在现行综合稿里不存在 → 体检不过（缺失即拒收）。"""
    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。")]})
    result = dream_commit(DATE, home=home, protected_names=["不存在的条目"])
    assert result["ok"] is False
    assert any("受保护条目缺失" in e for e in result["errors"]), result


def test_increment_rejects_oversize_result(home):
    """应用后整份超 48KB → 整单拒收（体检按应用后的整份算，不按增量算）。"""
    pad = "字" * ((SYNTHESIS_MAX_BYTES - len(SAMPLE.encode("utf-8")) - 200) // 3)
    base = SAMPLE.replace("正文甲。", "正文甲。" + pad) if "正文甲。" in SAMPLE else \
        SAMPLE.replace("（据 2026-11-30 梦）\n\n## 二、", "（据 2026-11-30 梦）\n" + pad + "\n\n## 二、", 1)
    assert len(base.encode("utf-8")) <= SYNTHESIS_MAX_BYTES
    (home / "dreams" / SYNTHESIS_FILENAME).write_text(base, encoding="utf-8")
    _stage(home, {"date": DATE, "ops": [_op("add", name="新条目", body="字" * 300)]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("超硬顶" in e and str(SYNTHESIS_MAX_BYTES) in e for e in result["errors"]), result
    assert _syn(home) == base


def test_increment_rejects_broken_index_base_and_streak_turns_deep(home):
    """体检告警：现行综合稿的索引区与正文已经对不上 → 任何增量都拒收；
    连续拒收两次 → 落深梦标记，下一晚转深梦。"""
    broken = SAMPLE.replace("- **别替他做取舍** —", "- **改名后的条目** —")
    (home / "dreams" / SYNTHESIS_FILENAME).write_text(broken, encoding="utf-8")
    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("索引区与正文不对应" in e and "别替他做取舍" in e for e in result["errors"]), result
    assert result["deep_due"] == "" and load_synthesis_state(home)["reject_streak"] == 1

    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert result["deep_due"].startswith("异常：关卡连续拒收 2 次")
    assert dream_mode(home, DATE) == {"mode": "full", "reason": result["deep_due"]}
    assert _syn(home) == broken


def test_commit_rejects_synthesis_and_changes_together_or_neither(home):
    staging = _stage(home, SAMPLE_ORDER, synthesis=SAMPLE)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False and any("只能二选一" in e for e in result["errors"]), result
    (staging / CHANGES_FILENAME).unlink()
    (staging / SYNTHESIS_FILENAME).unlink()
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("SYNTHESIS.md 或 changes.json" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE


def test_increment_rejected_on_deep_dream_night_until_full_commit(home):
    """深梦标记已落：当晚不收变更单，整份提交才放行，放行后标记解除、计数清零。"""
    _state(home, deep_due="定量：示例")
    _stage(home, SAMPLE_ORDER)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("今晚须走整份" in e and "定量：示例" in e for e in result["errors"]), result
    assert _syn(home) == SAMPLE

    new_full = SAMPLE.replace("正文甲", "正文甲（深梦重写）") if "正文甲" in SAMPLE else SAMPLE + "\n## 九、深梦补记\n\n### 补记\n正文。\n"
    (home / "dreams" / "archive").mkdir(exist_ok=True)
    _stage(home, synthesis=new_full)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True and result["mode"] == "full" and result["deep_due"] == "", result
    state = load_synthesis_state(home)
    assert state == {"last_full_date": DATE, "last_full_bytes": len(new_full.encode("utf-8")),
                     "ops_since_full": 0, "bytes_since_full": 0, "reject_streak": 0, "deep_due": ""}


def test_increment_rejected_without_current_synthesis(home):
    """首版没有现行综合稿 → 增量无从应用，拒收并指明走整份。"""
    (home / "dreams" / SYNTHESIS_FILENAME).unlink()
    _stage(home, SAMPLE_ORDER)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False and any("无现行综合稿" in e for e in result["errors"]), result
    assert dream_mode(home, DATE) == {"mode": "full", "reason": "首版：无现行综合稿"}


def test_full_submission_rejects_silent_entry_deletion(home):
    """深梦整份通道也不得静默删除旧条目：缺一条即整单拒收，staging 留存。"""
    old_entry = "### 别替他做取舍\n示例做法丁：涉及取舍时列出选项与代价，不替他选。\n（据 2026-11-30 梦）\n"
    reduced = SAMPLE.replace("- **别替他做取舍** — 二、怎么对他 › 第 4 条；列出选项与代价，由他拍板\n", "")
    reduced = reduced.replace(old_entry, "")
    assert reduced != SAMPLE and "### 别替他做取舍" not in reduced
    staging = _stage(home, synthesis=reduced)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert any("删除了旧条目" in error and "别替他做取舍" in error for error in result["errors"]), result
    assert _syn(home) == SAMPLE
    assert (staging / SYNTHESIS_FILENAME).exists()


# ------------------------------------------------------------- 深梦触发组 -----

def test_deep_dream_trigger_by_ops_count(home):
    """模拟高变更量（条数口径）：累计到 30 条 → 落深梦标记，下一晚 dream_mode = 整份。"""
    _state(home, ops_since_full=29, last_full_bytes=100000, bytes_since_full=0)
    assert dream_mode(home, DATE)["mode"] == "increment"
    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert result["deep_due"].startswith("定量：自上次整份以来累计变更 30 条")
    assert load_synthesis_state(home)["ops_since_full"] == 30
    mode = dream_mode(home, "2026-12-03")
    assert mode == {"mode": "full", "reason": result["deep_due"]}


def test_deep_dream_trigger_by_bytes_ratio(home):
    """字节占比口径：累计新增 ≥ 上次整份字节的 20% → 深梦。条数口径单独不到不触发。"""
    _state(home, last_full_bytes=1000, bytes_since_full=150)   # 已 15%
    assert dream_mode(home, DATE)["mode"] == "increment"
    body = "字" * 20   # 60 B → 累计 210 / 1000 = 21%
    _stage(home, {"date": DATE, "ops": [_op("add", name="新条目", body=body)]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True, result
    assert result["deep_due"].startswith("定量：累计新增 210 B，占上次整份 1000 B 的 21%")
    assert load_synthesis_state(home)["bytes_since_full"] == 210
    assert dream_mode(home, "2026-12-03")["mode"] == "full"


def test_deep_dream_periodic_trigger_at_30_days(home):
    """定期兜底：距上次整份 ≥ 30 天 → 整份；29 天仍是增量。"""
    _state(home, last_full_date="2026-11-02")   # 到 12-02 恰 30 天
    mode = dream_mode(home, DATE)
    assert mode == {"mode": "full", "reason": "定期：距上次整份 30 天 ≥ 30 天"}
    _state(home, last_full_date="2026-11-03")   # 29 天
    assert dream_mode(home, DATE) == {"mode": "increment", "reason": ""}
    # 定期到期的夜晚不收变更单
    _state(home, last_full_date="2026-11-02")
    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。")]})
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False and any("定期" in e for e in result["errors"]), result


def test_state_derives_last_full_from_synthesis_mtime(home):
    """没有状态文件（生产现状）：上次整份日期 / 字节从现行综合稿的 mtime 与体积推出来。"""
    syn = home / "dreams" / SYNTHESIS_FILENAME
    old_ts = datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
    os.utime(syn, (old_ts, old_ts))
    state = load_synthesis_state(home)
    assert state["last_full_bytes"] == len(SAMPLE.encode("utf-8"))
    assert state["last_full_date"] and state["last_full_date"].startswith("2026-11-")
    assert dream_mode(home, DATE)["mode"] == "full"   # 距 11 月已超 30 天


def test_deep_dream_streak_resets_on_success(home):
    _stage(home, {"date": DATE, "ops": [_op("modify", old="没有这句", new="新")]})
    assert dream_commit(DATE, home=home)["ok"] is False
    assert load_synthesis_state(home)["reject_streak"] == 1
    _stage(home, {"date": DATE, "ops": [_op("modify", old="结论先行，过程放后，不铺垫。", new="结论先行，过程放后。")]})
    assert dream_commit(DATE, home=home)["ok"] is True
    assert load_synthesis_state(home)["reject_streak"] == 0


# --------------------------------------------------------- 接口：备料包写明通道 -----

def test_prep_input_states_the_synthesis_channel(home):
    _write_raw(home)
    assert dream_prep(DATE, home=home)["ok"] is True
    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "- 综合稿通道：**增量**——写 `changes.json`" in text

    _set_state(home, deep_due="定量：示例")
    assert dream_prep(DATE, home=home)["ok"] is True
    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "- 综合稿通道：**整份（深梦：定量：示例）**——写 `SYNTHESIS.md`" in text
    assert text.count("- 综合稿通道：") == 1  # 恰好一条通道行（项七分级节只作引用，不算通道行）


def _write_raw(home: Path) -> None:
    path = home / "dreaming" / "raw" / "local-aaaaaaaa1111.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 5 轮（丰盛=完整梦），让「综合稿通道」行反映 dream_mode（增量/整份）而非项七的素材量级别
    lines = []
    for i in range(5):
        lines.append(json.dumps({"v": 1, "type": "turn", "ts": f"{DATE}T09:0{i}:00+08:00",
                                 "session_id": "local-aaaaaaaa1111",
                                 "user": f"问{i}", "assistant": f"答{i}"},
                                ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
