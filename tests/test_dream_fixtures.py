"""正本夹具测试（阶段 6a-1，docs/TASK-phase6a.md §四；演化批次一 · 项一改为自带夹具）。

夹具 = ``tests/repair_fixture.py`` 渲染的九份**结构等价**台账（11-21 … 11-29）：条目号、
状态词形、相邻日关系、版式照镜像正本仿形，标签/说明用中性占位，**不读真实镜像**，
两台机器跑出同一结果。
- 断言与失败信息里只出现条目编号与判定，不出现台账内容。
- 校验只比「旧状态 → 新状态」迁移是否合法，**不拿复发列对账**。
- 本机有镜像时另有 ``test_real_mirror_matches_fixture``（skipif）把正本与夹具逐份对结构，
  是本机增强项，不是唯一覆盖。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for p in (REPO_ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from plugin.dream import (  # noqa: E402
    REPAIR_GRADUATE_SECTION,
    _check_repair,
    _markdown_tables,
    _parse_repair_ledger,
    _repair_has_correction,
    _repair_status_kind,
    _repair_transition_allowed,
)
from repair_fixture import MIRROR_DATES, MIRROR_ROW_COUNTS, ledger_text  # noqa: E402

MIRROR_REPAIR_DIR = Path.home() / ".hermes" / "dreams-mirror" / "repair"

_graduate_shim = f"\n## {REPAIR_GRADUATE_SECTION}（夹具补齐格式区）\n\n```\n达标 0 条\n```\n"


def _mirror_text(date: str) -> str:
    """夹具台账（函数名沿用旧测试，含义不变：某一天的台账全文）。"""
    return ledger_text(date)


def _with_graduate_section(text: str) -> str:
    """早期台账没有「毕业提名」区；补齐只为过格式要求，不影响迁移判定。"""
    return text if REPAIR_GRADUATE_SECTION in text else text + _graduate_shim


def _check_pair(tmp_path: Path, prev_date: str, new_text: str) -> list[str]:
    """以 prev_date 那份为上一份台账，跑 commit 的校验 4，返回错误列表。"""
    dreams_dir = tmp_path / "dreams"
    (dreams_dir / "repair").mkdir(parents=True, exist_ok=True)
    (dreams_dir / "repair" / f"{prev_date}.md").write_text(_mirror_text(prev_date),
                                                           encoding="utf-8")
    repair_path = tmp_path / "repair.md"
    repair_path.write_text(_with_graduate_section(new_text), encoding="utf-8")
    return _check_repair(tmp_path, "2099-01-01", repair_path, dreams_dir)


def _rejected_ids(errors: list[str]) -> set[int]:
    ids: set[int] = set()
    for err in errors:
        if "非法状态迁移" in err:
            ids.add(int(re.search(r"#(\d+)", err).group(1)))
        elif "删除了旧条目" in err:
            ids.update(int(x) for x in re.findall(r"\d+", err.split(":", 1)[1]))
        elif "关闭/结案" in err:
            ids.add(int(re.search(r"#(\d+)", err).group(1)))
    return ids


def _replace_status(text: str, rid: int, new_status: str) -> str:
    """把编号 rid 那一行的状态列换成 new_status（其余列原样）。"""
    header = next(l for l in text.splitlines() if l.strip().startswith("| # |"))
    status_col = [c.strip() for c in header.strip().strip("|").split("|")].index("状态")
    out = []
    hit = False
    for line in text.splitlines():
        cells = [c for c in line.split("|")]
        if line.strip().startswith("|") and len(cells) > status_col + 1 \
                and cells[1].strip() == str(rid):
            cells[status_col + 1] = f" **{new_status}** "
            line = "|".join(cells)
            hit = True
        out.append(line)
    assert hit, f"没有找到第 {rid} 行"
    return "\n".join(out) + "\n"


def _drop_row(text: str, rid: int) -> str:
    out = [l for l in text.splitlines() if not re.match(rf"^\|\s*{rid}\s*\|", l)]
    assert len(out) == len(text.splitlines()) - 1, f"没有找到第 {rid} 行"
    return "\n".join(out) + "\n"


def test_fixture_nine_ledgers_all_parse():
    """九份台账（早期版式 7 份 + 「## 开项」版式 2 份）都要解析出开项表，状态词全部可解析。"""
    counts = []
    for date in MIRROR_DATES:
        rows = _parse_repair_ledger(_mirror_text(date))
        assert rows is not None, f"{date} 解析不出开项表"
        counts.append(len(rows))
        for rid, status in rows:
            parsed = _repair_status_kind(status)
            assert parsed is not None and parsed[0] == "open", (date, rid, status)
    assert counts == MIRROR_ROW_COUNTS == [5, 8, 10, 14, 16, 18, 8, 20, 20]


def test_fixture_covers_six_real_status_forms():
    """夹具的状态词形要覆盖任务书点名的六种。"""
    forms = set()
    for d in MIRROR_DATES:
        rows = _parse_repair_ledger(_mirror_text(d))
        assert rows is not None, d
        forms.update(status for _rid, status in rows)
    for form in ("开", "开 · 已复发", "开 · 模式（五次）", "开（最重）"):
        assert form in forms, form
    assert any(re.fullmatch(r"开 · [零一二三四五六七八九十\d]+次", f) for f in forms)
    # 「已提名毕业」不在九份开项表里，毕业机制靠它；提名一行后才出现
    nominated = _parse_repair_ledger(_replace_status(_mirror_text("2026-11-25"), 3, "已提名毕业"))
    assert nominated is not None and dict(nominated)[3] == "已提名毕业"


# 8 对相邻日按卡面六条规则（docs/TASK-phase6a.md §二）的判定。
# 裁决（小默 2026-12-01，A 规则优先）：正本是手工台账、不是规则生成的产物；4 对拒收是规则在正确工作。
ADJACENT_PAIRS = [
    ("2026-11-21", "2026-11-22", "放行", set()),
    ("2026-11-22", "2026-11-23", "放行", set()),
    ("2026-11-23", "2026-11-24", "放行", set()),
    ("2026-11-24", "2026-11-25", "放行", set()),
    ("2026-11-25", "2026-11-26", "拒收", {1, 2}),          # #1 擦除复发 2→1，#2 无注记跳变 2→4
    ("2026-11-26", "2026-11-27", "拒收", set(range(9, 19)) | {2, 7}),  # 删条目 9–18，#2/#7 擦除
    ("2026-11-27", "2026-11-28", "拒收", {1, 2, 4}),       # 无注记跳变 1→5 / 1→5 / 1→3
    ("2026-11-28", "2026-11-29", "拒收", {17}),            # #17 无注记跳变 1→3
]


@pytest.mark.parametrize("prev_date, new_date, verdict, rejected", ADJACENT_PAIRS,
                         ids=[f"{a[5:]}→{b[5:]}" for a, b, _, _ in ADJACENT_PAIRS])
def test_fixture_adjacent_pair_verdict(tmp_path, prev_date, new_date, verdict, rejected):
    errors = _check_pair(tmp_path, prev_date, _mirror_text(new_date))
    if verdict == "放行":
        assert errors == [], errors
    else:
        assert errors, "应当拒收"
        assert _rejected_ids(errors) == rejected, errors
        assert all(any(k in e for k in _MUST_REJECT_MARKERS) for e in errors), errors

_PARSE_FAILURE_MARKERS = ("无法解析", f"缺「{REPAIR_GRADUATE_SECTION}」区")
_MUST_REJECT_MARKERS = ("非法状态迁移", "删除了旧条目", "关闭/结案")


def test_fixture_rejected_pairs_reject_on_must_reject_items(tmp_path):
    """裁决 A 第 5 条：8 对里被拒的每一对，拒收理由必须落在卡面「必拒项」上
    （删条目 / 非法迁移 / 关闭结案），**不能是因为台账解析不出来**。

    防的是阶段 5 那种情形：解析器不认版式 → 整单拒收 → 看起来像「规则拦住了」。
    每一条拒收都用纯函数独立复现一遍，且非法迁移一律没有订正注记（不是规则 3 漏放）。
    """
    rejected_pairs = [(a, b) for a, b, verdict, _ in ADJACENT_PAIRS if verdict == "拒收"]
    assert len(rejected_pairs) == 4
    for prev_date, new_date in rejected_pairs:
        prev_rows = _parse_repair_ledger(_mirror_text(prev_date))
        new_rows = _parse_repair_ledger(_with_graduate_section(_mirror_text(new_date)))
        assert prev_rows is not None, f"{prev_date} 解析不出开项表"
        assert new_rows is not None, f"{new_date} 解析不出开项表"
        # 状态词全部可解析——不走「字面相同才放行」的兜底
        for date, rows in ((prev_date, prev_rows), (new_date, new_rows)):
            for rid, status in rows:
                assert _repair_status_kind(status) is not None, (date, rid)

        errors = _check_pair(tmp_path, prev_date, _mirror_text(new_date))
        assert errors, (prev_date, new_date)
        assert not any(m in e for e in errors for m in _PARSE_FAILURE_MARKERS), errors
        assert all(any(k in e for k in _MUST_REJECT_MARKERS) for e in errors), errors

        # 用纯函数把拒收名单独立算一遍：删掉的 + 迁移非法的，必须与 commit 校验的名单一致
        prev_by_id, new_by_id = dict(prev_rows), dict(new_rows)
        deleted = set(prev_by_id) - set(new_by_id)
        illegal = {rid for rid in prev_by_id.keys() & new_by_id.keys()
                   if not _repair_transition_allowed(prev_by_id[rid], new_by_id[rid])}
        for rid in illegal:
            assert not _repair_has_correction(new_by_id[rid]), (new_date, rid)
        assert illegal, f"{prev_date}→{new_date} 没有任何非法迁移，拒收来源可疑"
        assert _rejected_ids(errors) == deleted | illegal, (prev_date, new_date, errors)


def test_fixture_phase5_rejected_entries_10_16_17():
    """阶段 5 被拒的 #10 / #16 / #17（11-28 → 11-29）按新口径逐条点名。

    #10：五次 → 七次（口径已核正）——规则 3，带订正注记的口径重算，转绿。
    #16：开 → 开 · 二次——新口径纯「开」= 1，规则 2 的 +1，转绿。
    #17：开 → 开 · 三次——是 1 → 3，无注记跳变 +2，按规则 6 **仍是拒收**；
         补上订正注记后放行。
    """
    prev_rows = dict(_parse_repair_ledger(_mirror_text("2026-11-28")))
    new_rows = dict(_parse_repair_ledger(_mirror_text("2026-11-29")))

    assert _repair_transition_allowed(prev_rows[10], new_rows[10]) is True
    assert _repair_has_correction(new_rows[10]) is True
    assert _repair_transition_allowed(prev_rows[16], new_rows[16]) is True

    assert _repair_status_kind(prev_rows[17]) == ("open", 1)
    assert _repair_status_kind(new_rows[17]) == ("open", 3)
    assert _repair_transition_allowed(prev_rows[17], new_rows[17]) is False
    assert _repair_transition_allowed(prev_rows[17], new_rows[17] + "（口径订正）") is True


def test_fixture_phase5_triples_through_commit_check(tmp_path):
    """把 11-28 → 11-29 这对迁移单独喂给 commit 校验：#10 与 #16 不在拒收名单里，
    拒收名单只剩 #17。"""
    errors = _check_pair(tmp_path, "2026-11-28", _mirror_text("2026-11-29"))
    assert _rejected_ids(errors) == {17}, errors
    assert len(errors) == 1 and "#17" in errors[0], errors


# 以 11-24 → 11-25（放行的一对）为底稿做负例：每一类「必拒」都要在结构等价台账上整单拒收。
# 负例改的都是新版（11-25）里**两版都有的**旧条目，这样比对的是真实迁移。
def test_fixture_negative_delete_entry(tmp_path):
    deleted = _drop_row(_mirror_text("2026-11-25"), 14)
    errors = _check_pair(tmp_path, "2026-11-24", deleted)
    assert any("删除了旧条目: [14]" in e for e in errors), errors


def test_fixture_negative_unannotated_downgrade(tmp_path):
    # #10：11-24「当日两次」(2) → 11-25「累计三次」(3)；改成纯「开」(1) = 无注记下调
    downgraded = _replace_status(_mirror_text("2026-11-25"), 10, "开")
    errors = _check_pair(tmp_path, "2026-11-24", downgraded)
    assert _rejected_ids(errors) == {10}, errors


def test_fixture_negative_close_entry(tmp_path):
    closed = _replace_status(_mirror_text("2026-11-25"), 3, "关闭")
    errors = _check_pair(tmp_path, "2026-11-24", closed)
    assert any("关闭/结案" in e and "#3" in e for e in errors), errors


def test_fixture_negative_erase_recurrence(tmp_path):
    # #1：两版都是「开 · 已复发」(2)；擦成纯「开」(1)
    erased = _replace_status(_mirror_text("2026-11-25"), 1, "开")
    errors = _check_pair(tmp_path, "2026-11-24", erased)
    assert _rejected_ids(errors) == {1}, errors


def test_fixture_negative_descriptive_paren_is_not_a_correction(tmp_path):
    """「（五次）」是说明性括注：带括号不能放行任意跳变。"""
    jumped = _replace_status(_mirror_text("2026-11-25"), 2, "开 · 模式（五次）")
    errors = _check_pair(tmp_path, "2026-11-24", jumped)
    assert _rejected_ids(errors) == {2}, errors


# 本机增强项：真镜像存在时，把正本与夹具逐份对结构（小节标题序列、各表表头、解析出的开项表）。
# 不是唯一覆盖——上面 18 个用例不依赖它。镜像在别的机器上不存在时 skip。
@pytest.mark.skipif(
    not all((MIRROR_REPAIR_DIR / f"{d}.md").is_file() for d in MIRROR_DATES),
    reason="本机没有完整的 dreams-mirror 九份正本（~/.hermes/dreams-mirror/repair/）",
)
def test_real_mirror_matches_fixture():
    for date in MIRROR_DATES:
        real = (MIRROR_REPAIR_DIR / f"{date}.md").read_text(encoding="utf-8")
        fake = ledger_text(date)
        assert _parse_repair_ledger(real) == _parse_repair_ledger(fake), f"{date} 开项表结构不一致"
        assert ([t[0].strip() for t in _markdown_tables(real)]
                == [t[0].strip() for t in _markdown_tables(fake)]), f"{date} 表头不一致"
        # 小节标题去括注后比对——括注里的内容夹具做了中性化（占位不进仓库）
        def heads(text: str) -> list[str]:
            return [re.sub(r"（.*?）", "", l) for l in text.splitlines() if l.startswith("#")]
        assert heads(real) == heads(fake), f"{date} 小节标题不一致"
