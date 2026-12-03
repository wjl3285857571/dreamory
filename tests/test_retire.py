"""冷热分层 · 批次 1（判定层）契约测试。

覆盖：关键词抽取 / 命中判定（1 词 1 会话不算、≥2 词算、≥2 会话算）/ zero_streak
累加与清零 / 冷启动 / retire_state.json 读写 / dream_prep 新增字段与备料包两节。

所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.dream import dream_prep  # noqa: E402
from core.retire import (  # noqa: E402
    HIT_MIN_KEYWORDS,
    HIT_MIN_SESSIONS,
    KEYWORDS_VERSION,
    RETIRE_STREAK_THRESHOLD,
    analyze,
    build_day_material,
    extract_keywords,
    load_retire_state,
    load_retired_entries,
    parse_retired,
    retire_state_path,
    save_retire_state,
    score_hits,
)

DATE = "2026-12-04"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write_raw(home: Path, sid: str, turns: list[tuple[str, str, str]]) -> Path:
    """turns: [(ts, user, assistant)]。"""
    path = home / "dreaming" / "raw" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"v": 1, "type": "turn", "ts": ts, "session_id": sid,
                         "user": user, "assistant": assistant}, ensure_ascii=False)
             for ts, user, assistant in turns]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_synthesis(home: Path, text: str) -> None:
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    (home / "dreams" / "SYNTHESIS.md").write_text(text, encoding="utf-8")


def _turns(sid: str, text: str, ts: str = f"{DATE}T10:00:00+08:00") -> list[dict]:
    return [{"ts": ts, "user": text, "assistant": "", "sid": sid}]


# ---------------------------------------------------------------------------
# 1. 关键词抽取
# ---------------------------------------------------------------------------

def test_extract_keywords_returns_ordered_dedup_words():
    name = "编造自传"
    body = "他在「自传」里编造学历，这是编造自传的老毛病，虚假成分不少。"
    words = extract_keywords(name, body)
    assert 3 <= len(words) <= 6, words
    assert len(set(words)) == len(words), f"关键词有重复：{words}"
    # 「」短语优先
    assert "自传" in words
    # 停用词不得入选
    assert not (set(words) & {"他", "在", "里", "这是", "的", "了", "就是"}), words
    # 确定性：同一输入两次抽取结果一致
    assert extract_keywords(name, body) == words


def test_extract_keywords_excludes_stopword_only_text():
    words = extract_keywords("就是", "他我你这就是已经所以但是")
    assert all(w not in {"就是", "已经", "所以", "但是"} for w in words)
    assert len(words) <= 6


# ---------------------------------------------------------------------------
# 1b. 关键词抽取（批次 2 附加要求）：去 Markdown 标记 / 不产截断词 / 泛词剔除 / 版本重抽
# ---------------------------------------------------------------------------

_MARK_RE = re.compile(r"[*`#「」『』“”‘’]")


def _strip_marks(text: str) -> str:
    return _MARK_RE.sub("", text)


def _assert_clean_keywords(words: list[str], name: str, body: str) -> None:
    assert 3 <= len(words) <= 6, words
    assert len(set(words)) == len(words), f"关键词有重复：{words}"
    clean_text = _strip_marks(name + "\n" + body)
    for w in words:
        assert not (set(w) & set("**`#「」『』“”‘’")), f"关键词带 Markdown 标记：{w}"
        # 不产截断词：每个词都必须是原文（去标记后）里的完整片段
        assert w in clean_text, f"关键词 {w!r} 在原文里找不到 → 截断词"


def test_keywords_strip_markdown_and_never_truncate():
    """带 ** / 「」 的正文与长名字：关键词不带标记、不产截断词、泛词不进结果。"""
    name = "1. 他一直在防虚假：为什么每次都要独立验证"
    body = ("**不能靠撒谎制造亲密**，收藏和摘抄不是自传；从第一天防到现在，"
            "「独立验收官」这个说法一直没变。先加一条规则，再加一条规则。")
    words = extract_keywords(name, body)
    _assert_clean_keywords(words, name, body)
    # 截断词 / 泛词一律不进结果
    for bad in ("第一天防到现", "一样重", "先加", "一直在防", "**不能靠撒谎制造亲密**"):
        assert bad not in words, f"坏关键词进了结果：{bad} / {words}"


def test_keywords_keep_quoted_phrase_and_latin_proper_noun():
    name = "10. 「做在哪一层」为什么重要"
    body = "fastapi 与 redis 都踩过超时墙，postgres 走连接池。"
    words = extract_keywords(name, body)
    _assert_clean_keywords(words, name, body)
    assert "fastapi" in words and "redis" in words
    assert "做在哪一层" in words  # 引号内短语（去「」后）整条保留


def test_keywords_reextracted_when_version_mismatch(home):
    """旧数据（无 keywords_version / 坏关键词）在读到时重新抽并覆盖。"""
    state = {"version": 1, "entries": {"海鸥": {
        "section": "一、项目", "keywords": ["**坏的**", "第一天防到现"],
        "first_seen": "2026-12-01", "zero_streak": 3,
        "last_checked": "2026-12-03", "last_hit": "",
    }}}
    save_retire_state(home, state)  # 无 keywords_version → 读回 0
    entries = [{"name": "海鸥", "section": "一、项目",
                "body": "海鸥项目的部署端口是 18422，日志在「构建目录」。"}]
    info = analyze(home, "2026-12-04", entries, [])
    rec = info["state"]["entries"]["海鸥"]
    assert rec["keywords_version"] == KEYWORDS_VERSION
    assert "**坏的**" not in rec["keywords"] and "第一天防到现" not in rec["keywords"]
    assert rec["zero_streak"] == 4, "重抽关键词不能动 streak 账"
    assert rec["first_seen"] == "2026-12-01", "重抽关键词不能改 first_seen"


def test_keywords_on_real_synthesis_are_clean():
    """真实综合稿上跑一遍抽取（只读）：不带标记、不产截断词、泛词不进结果。"""
    real = Path.home() / ".hermes" / "dreams" / "SYNTHESIS.md"
    if not real.is_file():
        pytest.skip("本机没有真实 SYNTHESIS.md")
    sys.path.insert(0, str(REPO_ROOT))
    from core.dream import _synth_entry_items  # noqa: E402

    text = real.read_text(encoding="utf-8", errors="replace")
    items = _synth_entry_items(text)
    assert items, "真实综合稿里没有条目"
    for item in items:
        words = extract_keywords(item["name"], item["body"])
        _assert_clean_keywords(words, item["name"], item["body"])
        for bad in ("先加", "一直在防", "一样重"):
            assert bad not in words, f"{item['name']}: 泛词进了结果 {bad}"


# ---------------------------------------------------------------------------
# 2. 命中判定（任务书 3.3）
# ---------------------------------------------------------------------------

def _material(*sources: tuple[str, str]) -> dict:
    return {"date": DATE, "sources": [{"source": s, "text": t} for s, t in sources]}


def test_single_keyword_single_session_is_not_a_hit():
    entry = {"name": "编造自传", "keywords": ["编造", "自传", "虚假"]}
    result = score_hits(entry, _material(("session:a", "他编造了一个故事")))
    assert result["name"] == "编造自传"
    assert result["hits"] == ["编造"]
    assert result["sessions"] == 1
    assert result["hit"] is False


def test_two_keywords_in_one_session_is_a_hit():
    entry = {"name": "编造自传", "keywords": ["编造", "自传", "虚假"]}
    result = score_hits(entry, _material(("session:a", "编造自传，虚假学历")))
    assert len(result["hits"]) >= HIT_MIN_KEYWORDS
    assert result["sessions"] == 1
    assert result["hit"] is True


def test_one_keyword_across_two_sessions_is_a_hit():
    entry = {"name": "编造自传", "keywords": ["编造", "自传", "虚假"]}
    result = score_hits(entry, _material(("session:a", "又是编造"),
                                        ("session:b", "编造的事")))
    assert result["hits"] == ["编造"]
    assert result["sessions"] >= HIT_MIN_SESSIONS
    assert result["hit"] is True


def test_score_hits_counts_journal_as_one_source():
    entry = {"name": "编造自传", "keywords": ["编造", "自传", "虚假"]}
    result = score_hits(entry, _material(("journal", "编造 自传")))
    assert result["sessions"] == 1
    assert result["hit"] is True  # 2 词 → 实义命中


# ---------------------------------------------------------------------------
# 3. zero_streak 累加 / 清零 / 同晚幂等 / 冷启动
# ---------------------------------------------------------------------------

SYNTH = (
    "# SYNTHESIS\n\n## 索引\n- **海鸥** — 一\n\n"
    "## 一、项目\n### 海鸥\n海鸥项目的部署端口是 18422，日志在「构建目录」。\n"
)


def test_zero_streak_accumulates_resets_and_is_idempotent(home):
    entries = [{"name": "海鸥", "section": "一、项目",
                "body": "海鸥项目的部署端口是 18422，日志在「构建目录」。"}]

    # 冷启动第 1 晚：零命中 → streak = 1，first_seen = 当晚（不回溯）
    info = analyze(home, "2026-12-01", entries, [])
    rec = info["state"]["entries"]["海鸥"]
    assert rec["first_seen"] == "2026-12-01"
    assert rec["zero_streak"] == 1
    assert rec["last_checked"] == "2026-12-01"
    assert rec["keywords"], "冷启动须自动抽关键词"

    # 同晚重复跑 prep：幂等，不再累加
    info = analyze(home, "2026-12-01", entries, [])
    assert info["state"]["entries"]["海鸥"]["zero_streak"] == 1

    # 第 2 晚仍零命中 → +1
    info = analyze(home, "2026-12-02", entries, [])
    assert info["state"]["entries"]["海鸥"]["zero_streak"] == 2

    # 第 3 晚命中 → 清零并记 last_hit
    turns = _turns("local-1", "海鸥的部署端口 18422 对不上", "2026-12-03T10:00:00+08:00")
    info = analyze(home, "2026-12-03", entries, turns)
    rec = info["state"]["entries"]["海鸥"]
    assert rec["zero_streak"] == 0
    assert rec["last_hit"] == "2026-12-03"

    # 状态落盘可回读
    on_disk = json.loads(retire_state_path(home).read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["entries"]["海鸥"]["zero_streak"] == 0


def test_cold_start_first_seen_is_launch_day_not_backfilled(home):
    """本功能上线时已有的条目：first_seen 一律记上线当天，不回溯猜历史。"""
    entries = [{"name": "海鸥", "section": "一、项目", "body": "海鸥项目。"}]
    info = analyze(home, "2026-12-04", entries, [])
    assert info["state"]["entries"]["海鸥"]["first_seen"] == "2026-12-04"


# ---------------------------------------------------------------------------
# 4. 退休候选（zero_streak ≥ 25，且当晚命中过的排除）
# ---------------------------------------------------------------------------

def test_retire_candidate_appears_at_threshold_only(home):
    state = {"version": 1, "entries": {"海鸥": {
        "section": "一、项目", "keywords": ["海鸥", "部署"],
        "first_seen": "2026-11-01", "zero_streak": RETIRE_STREAK_THRESHOLD - 1,
        "last_checked": "2026-12-03", "last_hit": "",
    }}}
    save_retire_state(home, state)
    entries = [{"name": "海鸥", "section": "一、项目", "body": "海鸥项目。",
                "keywords": ["海鸥", "部署"]}]

    info = analyze(home, "2026-12-04", entries, [])  # 24 + 1 = 25 → 候选
    assert info["state"]["entries"]["海鸥"]["zero_streak"] == RETIRE_STREAK_THRESHOLD
    names = [c["name"] for c in info["retire_candidates"]]
    assert names == ["海鸥"]
    cand = info["retire_candidates"][0]
    assert cand["section"] == "一、项目"
    assert cand["keywords"] == ["海鸥", "部署"]
    assert cand["zero_streak"] == RETIRE_STREAK_THRESHOLD


def test_below_threshold_is_not_a_candidate(home):
    entries = [{"name": "海鸥", "section": "一、项目", "body": "海鸥项目。"}]
    info = analyze(home, "2026-12-04", entries, [])  # streak 1
    assert info["retire_candidates"] == []


def test_entry_hit_tonight_is_never_a_candidate(home):
    state = {"version": 1, "entries": {"海鸥": {
        "section": "一、项目", "keywords": ["海鸥", "部署"],
        "first_seen": "2026-01-01", "zero_streak": 40,
        "last_checked": "2026-12-03", "last_hit": "",
    }}}
    save_retire_state(home, state)
    entries = [{"name": "海鸥", "section": "一、项目", "body": "海鸥项目。",
                "keywords": ["海鸥", "部署"]}]
    info = analyze(home, "2026-12-04", entries,
                   _turns("local-1", "海鸥部署又出问题"))
    assert info["state"]["entries"]["海鸥"]["zero_streak"] == 0
    assert info["retire_candidates"] == []


# ---------------------------------------------------------------------------
# 5. 状态文件读写与 RETIRED.md 只读解析
# ---------------------------------------------------------------------------

def test_load_state_tolerates_corrupt_file(home):
    path = retire_state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    assert load_retire_state(home) == {"version": 1, "entries": {}}


def test_parse_retired_keeps_body_verbatim():
    text = (
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n### 编造自传\n"
        "- 原节：一、他是谁\n- 退休：2026-12-15（连续 25 晚零命中）\n"
        "- 关键词：编造、自传、虚假\n- 最近命中：无\n\n"
        "他在「自传」里编造学历。\n第二行原文。\n"
    )
    entries = parse_retired(text)
    assert len(entries) == 1
    e = entries[0]
    assert e["name"] == "编造自传"
    assert e["section"] == "一、他是谁"
    assert e["keywords"] == ["编造", "自传", "虚假"]
    assert e["last_hit"] == "无"
    assert e["body"] == "他在「自传」里编造学历。\n第二行原文。"


def test_load_retired_entries_missing_file_is_empty_and_readonly(home):
    assert load_retired_entries(home) == []
    assert not (home / "dreams" / "RETIRED.md").exists(), "批次 1 不得创建 RETIRED.md"


# ---------------------------------------------------------------------------
# 6. dream_prep 集成：新增字段 + 备料包两节 + 只读约束
# ---------------------------------------------------------------------------

def test_dream_prep_emits_retire_fields_and_sections(home):
    _write_synthesis(home, SYNTH)
    _write_raw(home, "local-aaaaaaaa1111",
               [(f"{DATE}T09:00:00+08:00", "今天聊了别的事", "嗯")])
    syn_before = (home / "dreams" / "SYNTHESIS.md").read_bytes()

    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    assert "retired_hits" in result and isinstance(result["retired_hits"], list)
    assert "retire_candidates" in result and isinstance(result["retire_candidates"], list)

    text = (home / "dreaming" / "dream_input" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "## 退休库命中" in text
    assert "## 退休候选" in text

    # 只读约束：综合稿一字未动、没有 RETIRED.md
    assert (home / "dreams" / "SYNTHESIS.md").read_bytes() == syn_before
    assert not (home / "dreams" / "RETIRED.md").exists()

    # retire_state.json 按 3.4 结构落盘，且条目来自综合稿正文
    state = json.loads(retire_state_path(home).read_text(encoding="utf-8"))
    assert state["version"] == 1
    assert "海鸥" in state["entries"]
    rec = state["entries"]["海鸥"]
    assert set(rec) == {"section", "keywords", "keywords_type", "auto_retire_eligible",
                        "keywords_version", "first_seen", "zero_streak", "last_checked",
                        "last_hit"}
    assert rec["keywords_version"] == KEYWORDS_VERSION
    assert rec["auto_retire_eligible"] is True
    assert set(rec["keywords_type"]) == set(rec["keywords"])
    assert set(rec["keywords_type"].values()) <= {"specific", "generic"}
    assert rec["first_seen"] == DATE


def test_dream_prep_scores_retired_entries(home):
    _write_synthesis(home, SYNTH)
    (home / "dreams" / "RETIRED.md").write_text(
        "# RETIRED · 退休条目库\n\n## 退休条目\n\n### 编造自传\n"
        "- 原节：一、他是谁\n- 退休：2026-12-15（连续 25 晚零命中）\n"
        "- 关键词：编造、自传、虚假\n- 最近命中：无\n\n"
        "他在「自传」里编造学历。\n",
        encoding="utf-8",
    )
    _write_raw(home, "local-bbbbbbbb2222",
               [(f"{DATE}T09:00:00+08:00", "别再编造自传了", "记住了")])

    result = dream_prep(DATE, home=home)
    assert result["ok"] is True
    hits = {h["name"]: h for h in result["retired_hits"]}
    assert "编造自传" in hits
    assert hits["编造自传"]["hit"] is True
    assert hits["编造自传"]["sessions"] == 1
    assert len(hits["编造自传"]["hits"]) >= 2


def test_build_day_material_groups_sessions_and_journal(home):
    turns = (_turns("s1", "甲") + _turns("s2", "乙"))
    journal = home / "dreaming" / "journal.jsonl"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("\n".join([
        json.dumps({"v": 1, "ts": f"{DATE}T11:00:00+08:00", "session_id": "s1",
                    "type": "fact", "text": "通气事实"}, ensure_ascii=False),
        json.dumps({"v": 1, "ts": "2026-12-03T11:00:00+08:00", "session_id": "s9",
                    "type": "fact", "text": "昨天的"}, ensure_ascii=False),
    ]) + "\n", encoding="utf-8")
    material = build_day_material(home, DATE, turns)
    sources = {s["source"] for s in material["sources"]}
    assert sources == {"session:s1", "session:s2", "journal"}
    journal_text = [s["text"] for s in material["sources"] if s["source"] == "journal"][0]
    assert "通气事实" in journal_text
    assert "昨天的" not in journal_text


# ---------------------------------------------------------------------------
# 7. 批次 4：关键词分型 + 实义命中收紧（泛词防护）
# ---------------------------------------------------------------------------

from core.retire import (  # noqa: E402
    GENERIC,
    SPECIFIC,
    classify_keyword,
    keyword_types,
)


def test_classify_keyword_specific_vs_generic():
    # 标识符 / 英文词 / 引号短语里的专有中文名词 → specific
    for word in ("SOUL.md", "ECONNRESET", "my-service", "fastapi", "夸克", "闲鱼",
                 "杜比视界", "自传"):
        assert classify_keyword(word) == SPECIFIC, word
    # 抽象/高频词 → generic
    for word in ("成功", "包含", "实际", "失败", "回答", "回声", "半天", "切换类操作",
                 "hermes", "token", "skill", "agent", "session", "ok", "ai"):
        assert classify_keyword(word) == GENERIC, word
    assert keyword_types(["ECONNRESET", "成功"]) == {"ECONNRESET": SPECIFIC, "成功": GENERIC}


def test_generic_only_hits_are_not_a_hit():
    """泛词场景：只有「成功」「实际」「包含」「hermes」命中 → 不算命中。"""
    entry = {"name": "11. 切换类操作的「成功」要包含「现在实际在跑哪个」",
             "keywords": ["成功", "包含", "实际", "hermes"]}
    result = score_hits(entry, _material(
        ("session:a", "hermes 这边切换成功了，实际在跑的是别的"),
        ("session:b", "实际跑的是 spark，成功了"),
    ))
    assert len(result["hits"]) >= 2 and result["sessions"] == 2
    assert result["specific_hits"] == []
    assert result["hit"] is False, result


def test_specific_plus_generic_hit_is_a_hit():
    """专有词场景：「ECONNRESET」+「成功」同会话命中 → 实义命中。"""
    entry = {"name": "通道切换", "keywords": ["ECONNRESET", "成功", "实际"]}
    result = score_hits(entry, _material(("session:a", "又是 ECONNRESET，切换算成功吗")))
    assert result["hits"] == ["ECONNRESET", "成功"]
    assert result["specific_hits"] == ["ECONNRESET"]
    assert result["sessions"] == 1
    assert result["hit"] is True, result


def test_single_specific_hit_in_one_session_is_still_not_a_hit():
    entry = {"name": "通道切换", "keywords": ["ECONNRESET", "成功"]}
    result = score_hits(entry, _material(("session:a", "又是 ECONNRESET")))
    assert result["specific_hits"] == ["ECONNRESET"]
    assert result["hit"] is False


def test_entry_without_specific_keywords_never_hits():
    entry = {"name": "只有泛词", "keywords": ["成功", "实际"]}
    result = score_hits(entry, _material(("session:a", "成功 实际"),
                                        ("session:b", "成功 实际")))
    assert result["hit"] is False


def _generic_only_synth() -> str:
    return ("# SYNTHESIS\n\n## 索引\n- **切换类操作的「成功」** — 九、杂\n\n"
            "## 九、杂\n### 切换类操作的「成功」\n成功、实际、包含这三类词每晚都在。\n")


def test_entry_without_specific_keywords_never_becomes_candidate(home):
    """无 specific 词的条目：streak 早已超门槛，也不进 retire_candidates。"""
    _write_synthesis(home, _generic_only_synth())
    name = "切换类操作的「成功」"
    state = {"version": 1, "entries": {name: {
        "section": "九、杂", "keywords": ["成功", "实际", "包含"],
        "keywords_version": KEYWORDS_VERSION, "first_seen": "2026-01-01",
        "zero_streak": 40, "last_checked": "2026-12-03", "last_hit": "",
    }}}
    save_retire_state(home, state)
    info = analyze(home, DATE, [{"name": name, "section": "九、杂",
                                "body": "成功、实际、包含这三类词每晚都在。"}], [])
    rec = info["state"]["entries"][name]
    assert rec["auto_retire_eligible"] is False
    assert set(rec["keywords_type"].values()) == {"generic"}
    assert rec["keywords"] == ["成功", "实际", "包含"]  # 关键词本身不删，只是不算命中
    assert info["retire_candidates"] == []


def test_retire_state_records_keywords_type_and_eligible(home):
    entries = [{"name": "海鸥", "section": "一、项目",
                "body": "海鸥项目的部署端口是 18422，日志在「构建目录」。"}]
    analyze(home, DATE, entries, [])
    state = json.loads(retire_state_path(home).read_text(encoding="utf-8"))
    rec = state["entries"]["海鸥"]
    assert rec["keywords_type"]["海鸥"] == SPECIFIC
    assert rec["auto_retire_eligible"] is True


def test_real_synthesis_entry_11_is_no_longer_hit_by_generic_words():
    """真实第 11 条回归：只有泛词命中 → 不判当天命中（批次 4 的起因）。"""
    real = Path.home() / ".hermes" / "dreams" / "SYNTHESIS.md"
    if not real.is_file():
        pytest.skip("本机没有真实 SYNTHESIS.md")
    from core.dream import _synth_entry_items  # noqa: E402

    items = _synth_entry_items(real.read_text(encoding="utf-8", errors="replace"))
    target = next((it for it in items if it["name"].startswith("11. ")), None)
    if target is None:
        pytest.skip("真实综合稿里没有第 11 条")
    assert target is not None
    words = extract_keywords(target["name"], target["body"])
    types = keyword_types(words)
    assert types.get("成功") == GENERIC and types.get("实际") == GENERIC
    assert "ECONNRESET" in words and types["ECONNRESET"] == SPECIFIC
    # 素材里只有成功/实际/hermes 这类泛词 → 不命中
    result = score_hits({"name": target["name"], "keywords": words,
                         "keywords_type": types},
                        _material(("session:a", "hermes 这边切换成功了，实际在跑别的"),
                                  ("session:b", "成功了，实际跑的是 spark")))
    assert result["specific_hits"] == []
    assert result["hit"] is False
