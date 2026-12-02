"""契约测试 · 阶段 6c-A-1：双机互通代码（peer journal + chapter + consolidate）。

所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
私有同步层的专属契约测试不随公开包分发。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin.dream import (  # noqa: E402
    commit_chapter,
    consolidate_input_path,
    dream_commit,
    dream_consolidate,
    dream_prep,
    manifest_path,
)

DATE = "2026-11-30"
PREV_DATE = "2026-11-29"




@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _make_provider(home: Path, session_id: str) -> DreamingMemoryProvider:
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize(session_id, agent_identity="default")
    return p


def _entry(ts: str, sid: str, type_: str, text: str) -> str:
    return json.dumps({"v": 1, "ts": ts, "session_id": sid, "type": type_, "text": text},
                      ensure_ascii=False)


def _journal_path(home: Path, name: str = "journal.jsonl") -> Path:
    path = home / "dreaming" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _write_jsonl(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _state(home: Path) -> dict:
    return json.loads((home / "dreaming" / "journal_state.json").read_text(encoding="utf-8"))


# ===========================================================================
# 契约 1：peer journal 递送与双水位互不干扰
# ===========================================================================

def test_peer_journal_delivered_with_independent_watermarks(home):
    peer = _journal_path(home, "journal-peer.jsonl")
    _write_jsonl(peer, [_entry("2026-11-30T10:00:00+08:00", "beta-sess", "fact", "BETA事实一")])
    writer = _make_provider(home, "writer")
    writer.handle_tool_call("dreaming_record", {"type": "fact", "text": "本机事实一"})
    reader = _make_provider(home, "sess-b")

    first = reader.prefetch("q", session_id="sess-b")
    assert "本机事实一" in first and "BETA事实一" in first
    assert first.index("本机事实一") < first.index("BETA事实一")  # 本机在前、peer 在后
    assert _state(home)["sess-b"] == {"offset": 1, "peer_offset": 1}

    # 本机再写一条，peer 不动 → 只递本机新条；peer 水位原样，不清零
    writer.handle_tool_call("dreaming_record", {"type": "fact", "text": "本机事实二"})
    second = reader.prefetch("q2", session_id="sess-b")
    assert "本机事实二" in second and "BETA事实一" not in second and "本机事实一" not in second
    assert _state(home)["sess-b"] == {"offset": 2, "peer_offset": 1}

    # 同步只推进 peer（journal-peer 追加一行）→ 只递 peer 新条；本机水位原样
    _write_jsonl(peer, [line for line in peer.read_text(encoding="utf-8").splitlines() if line]
                 + [_entry("2026-11-30T11:00:00+08:00", "beta-sess", "fix", "BETA事实二")])
    third = reader.prefetch("q3", session_id="sess-b")
    assert "BETA事实二" in third and "本机事实" not in third
    assert _state(home)["sess-b"] == {"offset": 2, "peer_offset": 2}
    assert reader.prefetch("q4", session_id="sess-b") == ""


def test_plugin_never_writes_the_peer_journal(home):
    peer = _journal_path(home, "journal-peer.jsonl")
    peer.write_text("sentinel\n", encoding="utf-8")
    p = _make_provider(home, "sess-a")
    p.handle_tool_call("dreaming_record", {"type": "fact", "text": "本机事实"})
    p.sync_turn("u", "a")
    p.on_session_end([])
    p.prefetch("q", session_id="sess-a")
    assert peer.read_text(encoding="utf-8") == "sentinel\n"   # 只读
    assert (home / "dreaming" / "journal.jsonl").is_file()      # 唯一写目标


def test_legacy_flat_state_reads_local_offset_and_peer_from_zero(home):
    writer = _make_provider(home, "writer")
    writer.handle_tool_call("dreaming_record", {"type": "fact", "text": "本机事实一"})
    writer.handle_tool_call("dreaming_record", {"type": "fact", "text": "本机事实二"})
    _write_jsonl(_journal_path(home, "journal-peer.jsonl"),
                 [_entry("2026-11-30T10:00:00+08:00", "beta-sess", "fact", "BETA事实")])
    # 老格式：只有 offset（6c 之前写的）
    (home / "dreaming" / "journal_state.json").write_text(
        json.dumps({"sess-a": {"offset": 1}}), encoding="utf-8")
    reader = _make_provider(home, "sess-a")
    out = reader.prefetch("q", session_id="sess-a")
    assert "本机事实二" in out and "BETA事实" in out and "本机事实一" not in out
    assert _state(home)["sess-a"] == {"offset": 2, "peer_offset": 1}


def test_budget_spans_both_files_without_loss_or_dup(home):
    cfg = home / "dreaming" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"journal_max_chars": 120}), encoding="utf-8")
    local_texts = [f"本机事实条目第 {i} 号：端口语义占位内容" for i in range(1, 4)]
    peer_texts = [f"对方事实条目第 {i} 号：端口语义占位内容" for i in range(1, 4)]
    writer = _make_provider(home, "writer")
    for t in local_texts:
        writer.handle_tool_call("dreaming_record", {"type": "fact", "text": t})
    _write_jsonl(_journal_path(home, "journal-peer.jsonl"),
                 [_entry("2026-11-30T10:00:00+08:00", "beta-sess", "fact", t) for t in peer_texts])
    reader = _make_provider(home, "reader")
    rounds: list[str] = []
    for i in range(12):
        chunk = reader.prefetch(f"q{i}", session_id="reader")
        if not chunk:
            break
        rounds.append(chunk)
    assert len(rounds) >= 2
    delivered = [t for t in local_texts + peer_texts for r in rounds if t in r]
    assert sorted(delivered) == sorted(local_texts + peer_texts)  # 不丢不重
    assert _state(home)["reader"] == {"offset": 3, "peer_offset": 3}


# ===========================================================================
# 契约 2：commit_chapter 拒收（章节外文件 / 超 4096B / 首行缺日期或机名）
# ===========================================================================

def _stage_chapter(home: Path, date: str = DATE, head: str = f"# {DATE} · alpha",
                   body: str = "今天的事。", extra: str | None = None,
                   filename: str = "chapter.md") -> Path:
    staging = home / "dreaming" / "dream_staging" / date
    staging.mkdir(parents=True, exist_ok=True)
    (staging / filename).write_text(f"{head}\n\n{body}\n", encoding="utf-8")
    if extra:
        (staging / extra).write_text("清单外", encoding="utf-8")
    return staging


def _sentinels(home: Path) -> tuple[Path, Path]:
    """repair 与 SYNTHESIS 放哨兵，用来证明 commit_chapter 绝不碰它们。"""
    dreams = home / "dreams"
    (dreams / "repair").mkdir(parents=True, exist_ok=True)
    syn = dreams / "SYNTHESIS.md"
    syn.write_text("# SYNTHESIS 哨兵\n", encoding="utf-8")
    rep = dreams / "repair" / f"{PREV_DATE}.md"
    rep.write_text("# repair 哨兵\n", encoding="utf-8")
    return syn, rep


def test_commit_chapter_moves_and_touches_nothing_else(home):
    syn, rep = _sentinels(home)
    staging = _stage_chapter(home)
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is True, result
    assert result["machine"] == "alpha"
    target = home / "dreams" / "chapters" / f"{DATE}-alpha.md"
    assert result["moved"] == [str(target)]
    assert target.read_text(encoding="utf-8").startswith(f"# {DATE} · alpha")
    assert not (staging / "chapter.md").exists()
    # 绝不碰 repair 与 SYNTHESIS；不产整篇日记；不记收口
    assert syn.read_text(encoding="utf-8") == "# SYNTHESIS 哨兵\n"
    assert rep.read_text(encoding="utf-8") == "# repair 哨兵\n"
    assert not (home / "dreams" / f"{DATE}.md").exists()
    assert not (home / "dreams" / "chapters" / "consolidated.json").exists()


def test_commit_chapter_title_machine_name_case_insensitive(home):
    _stage_chapter(home, head=f"# {DATE} · Alpha")
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is True and result["machine"] == "alpha"
    assert (home / "dreams" / "chapters" / f"{DATE}-alpha.md").is_file()


def test_commit_chapter_pinned_machine_must_match_title(home):
    _stage_chapter(home)
    assert commit_chapter(DATE, machine="alpha", home=home)["ok"] is True
    _stage_chapter(home)
    result = commit_chapter(DATE, machine="beta", home=home)   # 本机是 beta，章节却署 alpha
    assert result["ok"] is False
    assert any("未含本机名" in e for e in result["errors"])
    assert (home / "dreaming" / "dream_staging" / DATE / "chapter.md").exists()
    assert commit_chapter(DATE, machine="workstation", home=home)["ok"] is False


@pytest.mark.parametrize("kwargs, needle", [
    ({"extra": "notes.txt"}, "清单外文件"),                                # 章节外文件
    ({"body": "长" * 5000}, "超硬顶"),                                       # > 4096B
    ({"head": "# 常规夜一"}, "缺日期"),                                      # 首行缺日期
    ({"head": f"# {DATE}"}, "机名"),                                        # 首行缺机名
    ({"head": f"# {DATE} · workstation"}, "机名"),                          # 机名不在 beta/alpha
    ({"head": f"{DATE} · alpha"}, "Markdown 标题"),                        # 首行不是标题
])
def test_commit_chapter_rejects(home, kwargs, needle):
    _stage_chapter(home, **kwargs)
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is False
    assert any(needle in e for e in result["errors"]), result["errors"]
    # 产物留在 staging，不进 chapters/
    assert (home / "dreaming" / "dream_staging" / DATE / "chapter.md").exists()
    assert not (home / "dreams" / "chapters").exists() or \
        not any((home / "dreams" / "chapters").iterdir())


def test_commit_chapter_rejects_wrong_filename_and_missing_staging(home):
    _stage_chapter(home, filename=f"{DATE}-alpha.md")  # 不叫 chapter.md → 清单外 + 缺 chapter.md
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is False
    assert any(f"{DATE}-alpha.md" in e for e in result["errors"])
    assert any("缺 chapter.md" in e for e in result["errors"])
    assert commit_chapter(DATE, home=home / "nowhere")["ok"] is False   # staging 不存在


def test_commit_chapter_existing_target_identical_ok_different_rejected(home):
    _stage_chapter(home)
    assert commit_chapter(DATE, home=home)["ok"] is True
    target = home / "dreams" / "chapters" / f"{DATE}-alpha.md"
    _stage_chapter(home, body="今晚重写的另一版。")
    result = commit_chapter(DATE, home=home)   # 目标已存在且内容不同 → 不覆盖
    assert result["ok"] is False
    assert any("不覆盖" in e for e in result["errors"])
    assert "另一版" not in target.read_text(encoding="utf-8")
    _stage_chapter(home)                          # 同内容 → 幂等放行
    assert commit_chapter(DATE, home=home)["ok"] is True


# ===========================================================================
# 契约 3 / 4：consolidate 缺章可跑（manifest 记缺口）；补收口不重复折入（幂等）
# ===========================================================================

PREV_LEDGER = f"""# 修复线 · 截至 {PREV_DATE}

## 开项（累计 2 条）

| # | 标签 | 起始 | 状态 | 复发 | 说明 |
|---|---|---|---|---|---|
| 1 | 编造规格 | 11-21 | **开 · 一次** | — | 说明甲。 |
| 2 | 对象搞错 | 11-24 | **开** | — | 说明乙。 |

## 毕业提名（{PREV_DATE} 检查）

```
达标 0 条
```
"""

STAGE_LEDGER = f"""# 修复线 · 截至 {DATE}

## 开项（累计 3 条）

| # | 标签 | 起始 | 状态 | 复发 | 说明 |
|---|---|---|---|---|---|
| 1 | 编造规格 | 11-21 | **开 · 一次** | — | 说明甲。 |
| 2 | 对象搞错 | 11-24 | **开 · 一次** | {DATE[5:]} | 两章都记了同一条摩擦。 |
| 3 | 报时间不查表 | {DATE[5:]} | **开** | — | 说明丙。 |

## 毕业提名（{DATE} 检查）

```
达标 0 条
```
"""


def _chapter(home: Path, machine: str, text: str, date: str = DATE) -> Path:
    path = home / "dreams" / "chapters" / f"{date}-{machine}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {date} · {machine}\n\n{text}\n", encoding="utf-8")
    return path


def _stage_three(home: Path, date: str = DATE) -> Path:
    """合法三样 + 旧 SYNTHESIS 已归档 + 上一份台账（与 phase 5 夹具同形）。"""
    staging = home / "dreaming" / "dream_staging" / date
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "diary.md").write_text(f"# {date} · 常规夜一\n\n> 轮次 1\n\n今天的事。\n",
                                      encoding="utf-8")
    (staging / "repair.md").write_text(STAGE_LEDGER, encoding="utf-8")
    (staging / "SYNTHESIS.md").write_text("# SYNTHESIS 新版\n更新后的内容。\n", encoding="utf-8")
    dreams = home / "dreams"
    old_syn = "# SYNTHESIS 旧版\n内容。\n"
    syn = dreams / "SYNTHESIS.md"
    old = syn.read_text(encoding="utf-8") if syn.is_file() else old_syn
    if not syn.is_file():
        syn.parent.mkdir(parents=True, exist_ok=True)
        syn.write_text(old, encoding="utf-8")
    arc = dreams / "archive"
    arc.mkdir(parents=True, exist_ok=True)
    (arc / f"SYNTHESIS-{PREV_DATE}.md").write_text(old, encoding="utf-8")
    rep = dreams / "repair" / f"{PREV_DATE}.md"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text(PREV_LEDGER, encoding="utf-8")
    return staging


def _consolidated(home: Path) -> dict:
    return json.loads((home / "dreams" / "chapters" / "consolidated.json").read_text(encoding="utf-8"))


def test_consolidate_runs_with_one_chapter_missing_and_manifest_records_gap(home):
    path = _chapter(home, "alpha", "ALPHA章正文：把截图放错了目录。")
    result = dream_consolidate(DATE, home=home)
    assert result["ok"] is True, result
    assert result["fold"] == ["alpha"]
    assert result["missing"] == ["beta"]
    manifest = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
    assert manifest["missing"] == ["beta"]
    assert [x["machine"] for x in manifest["fold"]] == ["alpha"]
    assert manifest["fold"][0]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    package = Path(result["output"]).read_text(encoding="utf-8")
    assert package.count("ALPHA章正文") == 1
    assert "缺章" in package and "beta" in package
    # 收口会话据它写三样 → 走现有 dream_commit 校验搬入
    _stage_three(home)
    assert dream_commit(DATE, home=home)["ok"] is True
    record = _consolidated(home)[DATE]
    assert record["machines"] == ["alpha"] and record["missing"] == ["beta"]
    assert record["consolidated_at"]


def test_consolidate_rerun_folds_only_the_newly_arrived_chapter(home):
    _chapter(home, "alpha", "ALPHA章正文")
    first = dream_consolidate(DATE, home=home)
    assert first["fold"] == ["alpha"]
    _stage_three(home)
    commit = dream_commit(DATE, home=home)
    assert commit["ok"] is True and commit["consolidated"] == ["alpha"]
    # 补收口（beta 章到了）：只折 beta，alpha 不再折入
    _chapter(home, "beta", "BETA章正文")
    second = dream_consolidate(DATE, home=home)
    assert second["ok"] is True, second
    assert second["fold"] == ["beta"] and second["missing"] == []
    package = Path(second["output"]).read_text(encoding="utf-8")
    assert "BETA章正文" in package and "ALPHA章正文" not in package
    _stage_three(home)
    commit = dream_commit(DATE, home=home)
    assert commit["ok"] is True and commit["consolidated"] == ["beta"]
    assert _consolidated(home)[DATE]["machines"] == ["alpha", "beta"]
    # 第三次重跑：两章都已收口 → 无可折入，consolidated.json 不变（幂等）
    before = _consolidated(home)
    third = dream_consolidate(DATE, home=home)
    assert third["ok"] is False and any("无可折入" in e for e in third["errors"])
    assert _consolidated(home) == before


def test_consolidate_no_chapters_fails_without_manifest(home):
    result = dream_consolidate(DATE, home=home)
    assert result["ok"] is False
    assert not manifest_path(home, DATE).exists()
    assert not consolidate_input_path(home, DATE).exists()


def test_failed_commit_marks_nothing(home):
    _chapter(home, "beta", "BETA章正文")
    assert dream_consolidate(DATE, home=home)["ok"] is True
    staging = _stage_three(home)
    (staging / "diary.md").write_text(f"# {DATE}\n" + "长" * 5000, encoding="utf-8")  # 超硬顶
    result = dream_commit(DATE, home=home)
    assert result["ok"] is False
    assert not (home / "dreams" / "chapters" / "consolidated.json").exists()  # 失败不标记，章节不丢


def test_plain_commit_without_manifest_marks_nothing(home):
    _stage_three(home)
    result = dream_commit(DATE, home=home)
    assert result["ok"] is True and result["consolidated"] == []
    assert not (home / "dreams" / "chapters" / "consolidated.json").exists()


def test_consolidate_package_lists_both_journals_for_the_date_only(home):
    _chapter(home, "beta", "BETA章正文")
    _write_jsonl(_journal_path(home), [
        _entry(f"{DATE}T10:00:00+08:00", "s1", "fact", "本机当日通气"),
        _entry(f"{PREV_DATE}T10:00:00+08:00", "s1", "fact", "本机前日通气不该出现"),
        _entry(f"{DATE}T11:00:00+08:00", "s1", "session_end", "3 turns, ended 机械条目不该出现"),
    ])
    _write_jsonl(_journal_path(home, "journal-peer.jsonl"), [
        _entry(f"{DATE}T12:00:00+08:00", "beta-sess", "fix", "对方当日通气"),
    ])
    result = dream_consolidate(DATE, home=home)
    assert result["ok"] is True
    package = Path(result["output"]).read_text(encoding="utf-8")
    assert "本机当日通气" in package and "对方当日通气" in package
    # 「当日通气」节只列当日条目；项三的「晋升提名参考」节会跨天列全部记事做被引用/跨天检测，
    # 前日记事只许出现在晋升表、不许出现在「当日通气」节。
    before_promotion = package.partition("## 晋升提名参考")[0]
    assert "本机前日通气不该出现" not in before_promotion
    assert "本机前日通气不该出现" in package
    assert "机械条目不该出现" not in package  # session_end 在当日通气和晋升表里都被排除
    assert "journal-peer.jsonl" in package


# ===========================================================================
# 契约 5：sync 前缀三态（缺失 / 前缀 / 冲突）+ 方向 + 归档 + mirror 不碰
# ===========================================================================



def _sync_log(home: Path) -> list[str]:
    return (home / "dreaming" / "sync.log").read_text(encoding="utf-8").splitlines()


def _put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path




















# ===========================================================================
# 契约 6：raw-peer 不进 prep
# ===========================================================================

def test_prep_ignores_raw_peer_dir(home):
    _write_jsonl(home / "dreaming/raw/local-aaaaaaaa1111.jsonl", [
        json.dumps({"v": 1, "type": "turn", "ts": f"{DATE}T09:00:00+08:00",
                    "session_id": "local-aaaaaaaa1111", "user": "本机问题", "assistant": "本机回答"}),
    ])
    _write_jsonl(home / "dreaming/raw-peer/local-peer111111.jsonl", [
        json.dumps({"v": 1, "type": "turn", "ts": f"{DATE}T09:30:00+08:00",
                    "session_id": "local-peer111111", "user": "PEER镜像问题", "assistant": "PEER镜像回答"}),
    ])
    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert result["sessions"] == 1 and result["turns_kept"] == 1
    text = (home / "dreaming/dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "本机问题" in text and "PEER镜像问题" not in text and "peer111111" not in text


# ===========================================================================
# 提示词两份：占位符与硬约束
# ===========================================================================

@pytest.mark.parametrize("name, placeholders, musts", [
    ("dream_prompt_chapter.md", ("{{DATE}}", "{{HERMES_HOME}}", "{{MACHINE}}"),
     ("dream_staging/{{DATE}}/chapter.md", "# {{DATE}} · {{MACHINE}}", "4096",
      "不写台账", "不动 SYNTHESIS", "第一人称", "dreaming_record")),
    ("dream_prompt_consolidate.md", ("{{DATE}}", "{{HERMES_HOME}}"),
     ("dream_input/{{DATE}}-consolidate.md", "manifest", "缺", "dreaming_record",
      "repair.md", "SYNTHESIS.md", "diary.md", "archive/")),
])
def test_prompt_templates_carry_placeholders_and_constraints(name, placeholders, musts):
    text = (REPO_ROOT / "plugin" / name).read_text(encoding="utf-8")
    for token in placeholders + musts:
        assert token in text, (name, token)
