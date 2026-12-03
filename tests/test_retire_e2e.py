"""冷热分层 · 批次 3 端到端契约测试：prep → retire → prep → restore 全链路。

链路（任务书第四批次 3）：

1. 造 26 晚零命中：综合稿条目连续 26 晚素材不命中 → 第 25 / 26 晚 prep 出 ``retire_candidates``
2. ``retire`` 变更单提交：正文与索引行从综合稿消失，``RETIRED.md`` 收到逐字正文与元信息，
   ``retire_state`` 摘掉该条目的账
3. 次日素材命中：prep 出 ``retired_hits``（实义命中 = 是），且 ``RETIRED.md`` 正文不进注入
4. ``restore`` 变更单提交：正文回到原节末尾、索引补行、``RETIRED.md`` 只加「恢复」标记不删条目

全部用例在隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import datetime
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
    dream_prep,
    parse_synthesis,
    synthesis_health_errors,
)
from core.retire import (  # noqa: E402
    RETIRE_STREAK_THRESHOLD,
    load_retire_state,
    parse_retired,
    retired_path,
)
from repair_fixture import ledger_text  # noqa: E402

# 台账底稿：夹具里唯一带「毕业提名」区的版式（2026-11-29），换日期复用（结构等价）
BASE_LEDGER = ledger_text("2026-11-29")

SID = "local-e2e00001"
FIRST_NIGHT = datetime.date(2026, 11, 1)
NIGHTS = 26
RETIRE_DATE = (FIRST_NIGHT + datetime.timedelta(days=NIGHTS - 1)).isoformat()   # 2026-11-26
RESTORE_DATE = (FIRST_NIGHT + datetime.timedelta(days=NIGHTS)).isoformat()      # 2026-11-27
PREV_DATE = (FIRST_NIGHT + datetime.timedelta(days=NIGHTS - 2)).isoformat()     # 2026-11-25

TARGET = "编造自传"
TARGET_SECTION = "一、他是谁"
TARGET_BODY = "他在「自传」里编造学历，这是老毛病。\n（据 2026-11-01 梦）"
OTHER = "旁条"

SYNTH = (
    "# SYNTHESIS · 长期理解综合稿\n"
    "> 更新：2026-11-01\n\n"
    "## 索引\n"
    f"- **{TARGET}** — {TARGET_SECTION}｜他讲自己时不许编造\n"
    f"- **{OTHER}** — 二、怎么对他｜旁条定位\n\n"
    "---\n\n"
    f"## {TARGET_SECTION}\n\n"
    f"### {TARGET}\n{TARGET_BODY}\n\n"
    "## 二、怎么对他\n\n"
    f"### {OTHER}\n旁条正文原样。\n"
)

# 零命中素材：纯 ASCII 片段，不含条目关键词（中文 / 引号短语里都不会出现）
NEUTRAL = "qqqq wwww zzzz"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    dreams = tmp_path / "dreams"
    (dreams / "repair").mkdir(parents=True)
    (dreams / SYNTHESIS_FILENAME).write_text(SYNTH, encoding="utf-8")
    (dreams / "repair" / f"{PREV_DATE}.md").write_text(
        BASE_LEDGER.replace("2026-11-29", PREV_DATE), encoding="utf-8")
    return tmp_path


def _write_raw(home: Path, date: str, texts: list[str], sid: str = SID) -> None:
    """把当天的 raw 轮次写成该会话的 jsonl（每轮 user 不同，避免被当作重复轮次去掉）。"""
    path = home / "dreaming" / "raw" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps({"v": 1, "type": "turn", "ts": f"{date}T{10 + i:02d}:00:00+08:00",
                    "session_id": sid, "user": text, "assistant": ""}, ensure_ascii=False)
        for i, text in enumerate(texts)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _full_night_raw(home: Path, date: str, extra: str = "") -> None:
    """完整梦级别（保留轮数 ≥ 5）的当天素材；extra 用来放命中词。"""
    texts = [f"{NEUTRAL} {i}" for i in range(5)]
    if extra:
        texts[0] = extra
    _write_raw(home, date, texts)


def _stage(home: Path, date: str, ops: list[dict]) -> Path:
    staging = home / "dreaming" / "dream_staging" / date
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {date} · 常规夜一\n\n> 轮次 5 · 会话 1\n\n今天回顾了一下。\n",
                                      encoding="utf-8")
    (staging / "repair.md").write_text(
        BASE_LEDGER.replace("2026-11-29", date), encoding="utf-8")
    (staging / CHANGES_FILENAME).write_text(
        json.dumps({"date": date, "ops": ops}, ensure_ascii=False), encoding="utf-8")
    return staging


def _syn(home: Path) -> str:
    return (home / "dreams" / SYNTHESIS_FILENAME).read_text(encoding="utf-8")


def _input_text(home: Path, date: str) -> str:
    return (home / "dreaming" / "dream_input" / f"{date}.md").read_text(encoding="utf-8")


def _retired(home: Path) -> str:
    return retired_path(home).read_text(encoding="utf-8")


def test_end_to_end_retire_then_restore(home):
    """26 晚零命中 → 候选 → retire → 次日命中 → retired_hits → restore 全链路。"""
    # -- ① 造 26 晚零命中：每晚都跑一次真实 prep --------------------------------
    nights = [FIRST_NIGHT + datetime.timedelta(days=i) for i in range(NIGHTS)]
    candidate_names_by_night: list[set[str]] = []
    last_prep = None
    for i, night in enumerate(nights):
        date = night.isoformat()
        if i == NIGHTS - 1:
            _full_night_raw(home, date)          # 退休当晚要完整梦级别，才允许写 changes.json
        else:
            _write_raw(home, date, [f"{NEUTRAL} {i}"])
        result = dream_prep(date, home=home)
        assert result["ok"] is True, (date, result)
        last_prep = result
        candidate_names_by_night.append({c["name"] for c in result["retire_candidates"]})

    # 阈值未到之前不进候选；第 25、26 晚进入候选
    assert TARGET not in candidate_names_by_night[RETIRE_STREAK_THRESHOLD - 2], "24 晚不该进候选"
    assert TARGET in candidate_names_by_night[RETIRE_STREAK_THRESHOLD - 1], "25 晚必须进候选"
    assert TARGET in candidate_names_by_night[-1]

    # prep 只读：26 晚跑完综合稿一字未动、还没有 RETIRED.md
    assert _syn(home) == SYNTH
    assert not retired_path(home).exists()

    assert last_prep is not None
    state = load_retire_state(home)
    assert state["entries"][TARGET]["zero_streak"] == NIGHTS
    keywords = state["entries"][TARGET]["keywords"]
    assert len(keywords) >= 2, f"关键词不足以判定实义命中：{keywords}"
    target_candidate = next(c for c in last_prep["retire_candidates"] if c["name"] == TARGET)
    assert target_candidate["section"] == TARGET_SECTION

    # -- ② retire 提交 -----------------------------------------------------------
    _stage(home, RETIRE_DATE, [{
        "op": "retire", "section": target_candidate["section"], "name": TARGET,
        "reason": f"连续 {NIGHTS} 晚零命中",
        "source": f"dreaming/dream_input/{RETIRE_DATE}.md#退休候选",
    }])
    retired = dream_commit(RETIRE_DATE, home=home)
    assert retired["ok"] is True, retired
    assert retired["applied_ops"] == 1

    new_syn = _syn(home)
    assert f"### {TARGET}" not in new_syn, "退休后正文必须从综合稿消失"
    assert f"- **{TARGET}** —" not in new_syn, "退休后索引行必须从综合稿消失"
    parsed = parse_synthesis(new_syn)
    assert [n for n, _p in parsed["index"]] == [n for _s, n in parsed["entries"]]
    assert synthesis_health_errors(new_syn) == []

    entries = parse_retired(_retired(home))
    assert [e["name"] for e in entries] == [TARGET]
    only = entries[0]
    assert only["body"] == TARGET_BODY, "搬进 RETIRED.md 的正文必须逐字一致"
    assert only["section"] == TARGET_SECTION
    assert only["retired_on"].startswith(RETIRE_DATE)
    assert only["keywords"] == keywords
    assert only["restored"] is False
    assert TARGET not in load_retire_state(home)["entries"], "搬出综合稿后要摘掉 retire_state 的账"

    # -- ③ 次日素材命中：prep 出 retired_hits ------------------------------------
    hit_text = f"今天又说起{keywords[0]}和{keywords[1]}的事，别再犯。"
    _full_night_raw(home, RESTORE_DATE, extra=hit_text)
    prep2 = dream_prep(RESTORE_DATE, home=home)
    assert prep2["ok"] is True, prep2
    hits = {h["name"]: h for h in prep2["retired_hits"]}
    assert TARGET in hits
    assert hits[TARGET]["hit"] is True
    assert hits[TARGET]["sessions"] == 1
    assert len(hits[TARGET]["hits"]) >= 2, hits[TARGET]

    # 备料包有「退休库命中」表且标「是」；但 RETIRED.md 的正文不进注入
    input_text = _input_text(home, RESTORE_DATE)
    assert "## 退休库命中" in input_text
    assert TARGET in input_text
    assert TARGET_BODY not in input_text, "RETIRED.md 的正文不许进注入"

    # -- ④ restore 提交 ----------------------------------------------------------
    _stage(home, RESTORE_DATE, [{
        "op": "restore", "name": TARGET,
        "reason": f"命中 {len(hits[TARGET]['hits'])} 词：{'、'.join(hits[TARGET]['hits'])}；跨 1 会话",
        "source": f"dreaming/dream_input/{RESTORE_DATE}.md#退休库命中",
    }])
    restored = dream_commit(RESTORE_DATE, home=home)
    assert restored["ok"] is True, restored
    assert restored["applied_ops"] == 1

    final = _syn(home)
    assert f"### {TARGET}\n{TARGET_BODY}" in final, "恢复必须原样搬回正文"
    assert f"- **{TARGET}** — {TARGET_SECTION}" in final
    # 回到原节末尾：在本节下一个 `## ` 节之前
    assert final.index(f"### {TARGET}") < final.index("## 二、怎么对他")
    parsed = parse_synthesis(final)
    # 索引行按既有 add 规则追加在末尾，集合 1:1 即可（顺序与正文不同是既有契约）
    index_names = [n for n, _p in parsed["index"]]
    body_names = [n for _s, n in parsed["entries"]]
    assert len(index_names) == len(body_names) == 2
    assert set(index_names) == set(body_names) == {TARGET, OTHER}
    assert synthesis_health_errors(final) == []

    # RETIRED.md：条目已移除，不留底稿；账也摘掉
    entries = parse_retired(_retired(home))
    assert entries == []
    assert TARGET not in _retired(home)
    assert TARGET not in load_retire_state(home)["entries"]

    # RETIRED.md 是运行期数据，不跟着 commit 搬进 staging / dreams 以外的位置
    assert (home / "dreams" / "RETIRED.md").is_file()
    assert not (home / "dreaming" / "dream_staging" / RESTORE_DATE / "RETIRED.md").exists()


def test_consolidate_includes_retired_hits_and_candidates(tmp_path):
    """双机收口备料包同样产出「退休库命中」与「退休候选」两节。"""
    from core.dream import dream_consolidate

    home = tmp_path / "hermes"
    (home / "dreams" / "chapters").mkdir(parents=True)
    (home / "dreams" / "SYNTHESIS.md").write_text(SYNTH, encoding="utf-8")
    (home / "dreams" / "RETIRED.md").write_text(
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n"
        "### 冷库旧事\n- 原节：一、他是谁\n- 退休：2026-11-01\n"
        "- 关键词：海鸥、码头\n- 最近命中：无\n\n"
        "冷库旧事正文。\n",
        encoding="utf-8",
    )
    (home / "dreams" / "chapters" / "2026-12-03-alpha.md").write_text(
        "# 2026-12-03 alpha 章节\n\n今天去了码头看海鸥。\n", encoding="utf-8",
    )
    res = dream_consolidate("2026-12-03", home=home)
    assert res["ok"] is True, res
    hits = {h["name"]: h for h in res["retired_hits"]}
    assert hits["冷库旧事"]["hit"] is True
    assert "海鸥" in hits["冷库旧事"]["specific_hits"]
    text = Path(res["output"]).read_text(encoding="utf-8")
    assert "## 退休库命中" in text
    assert "## 退休候选" in text
    assert "冷库旧事" in text
