"""Dreaming pipeline: deterministic prep + commit around one dream session.

Contract:
- ``dream_prep(date)`` — merge, sort by time, source-mark and dedupe all raw
  sessions of ``date`` into ``dreaming/dream_input/<date>.md`` with a coverage
  manifest that reconciles against the raw files; empty days produce an empty
  package marked as such. Also backfills the ``session_end`` gap (a
  raw ``session_end`` present for the target date but missing its mechanical
  journal entry gets one, turn count taken from raw; idempotent via the journal
  check). Excludes dream
  sessions (``dream-night-<date>``) via ``dreaming/dream_sessions.json``.
- ``dream_commit(date)`` — validate staged products and move them into the official
  ``dreams/`` tree. Whitelist-only paths; a full submission has diary / repair /
  SYNTHESIS, while an incremental submission has diary / repair / changes.json.
  Incremental changes are applied to the current SYNTHESIS and the whole result is
  checked (48KB / index-to-body correspondence / protected-entry integrity); a full
  submission remains the deep-dream channel. Both modes keep staging untouched on
  rejection and return ``{"ok": false, "errors": [...]}`` + dev.log. Repair changes
  still allow only legal transitions (add / count+1 / annotated recount / nominate /
  relapse after nomination — close, deletion, or an unannotated count jump rejects).

Chapter & consolidate modes (multi-machine), all on top of the two above:
- ``commit_chapter(date)`` — chapter mode: validate only the staged
  ``chapter.md`` (whitelist / ≤4KB / first line a title with date + machine
  name) and move it into ``dreams/chapters/<date>-<machine>.md``; never touches
  repair or SYNTHESIS.
- ``dream_consolidate(date)`` — consolidate prep: both machines' chapters of
  ``date`` (a missing one is recorded in the manifest, not fatal), skipping
  chapters already listed in ``dreams/chapters/consolidated.json``; renders
  ``dream_input/<date>-consolidate.md`` plus ``chapters/manifest-<date>.json``.
  A successful ``dream_commit`` then folds the manifest's chapters into
  ``consolidated.json`` (a failed commit marks nothing).

Dream-session pollution: dream sessions
are non-interactive too, so their raw turns would pollute the next day's prep. The
``dream-night-<date>`` name → session_id mapping is resolved by the Hermes
adapter (``adapters/native/session_map.py``) into ``dreaming/dream_sessions.json``;
``dream_prep`` accepts the mapping directly (``dream_session_map``) and otherwise
reads it read-only from that file, excluding every session_id in it. core/ never
opens the host session database (that query lives in the adapter).

No threads; pure file work on the caller's thread. Failures of the *provider*
contract never apply here — prep/commit are operator-facing tools and return
structured results instead of raising.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Optional

from . import corrections, search
from . import config
from . import reconcile
from .journal import FORMAT_VERSION, Journal, PEER_JOURNAL_FILENAME, display_ts
from .retire import (RETIRE_STREAK_THRESHOLD, analyze as retire_analyze,
                     drop_retire_state_entry, extract_keywords, load_retired_entries,
                     load_retired_text, load_retire_state, parse_retired,
                     remove_retired, upsert_retired, write_retired_text)
from .strength import (StrengthLedger, demote_threshold, half_life_days,
                       promote_cross_day_threshold, promote_cross_session_threshold,
                       promote_use_count_threshold, promotion_candidates, red_line_patterns)

DREAM_INPUT_DIRNAME = "dream_input"
STAGING_DIRNAME = "dream_staging"
DREAM_SESSIONS_FILENAME = "dream_sessions.json"
DREAM_SESSION_PREFIX = "dream-night-"
DEV_LOG_FILENAME = "dev.log"

DIARY_FILENAME = "diary.md"
REPAIR_FILENAME = "repair.md"
SYNTHESIS_FILENAME = "SYNTHESIS.md"
# 增量夜 staging 放变更单 changes.json（与整份 SYNTHESIS.md 二选一）；
# 过关的变更单搬到 dreams/changes/<日期>.json 留痕；深梦触发的计数落在 dreams/synthesis_state.json
CHANGES_FILENAME = "changes.json"
STAGING_FILES = (DIARY_FILENAME, REPAIR_FILENAME, SYNTHESIS_FILENAME, CHANGES_FILENAME)
# 梦在 staging 写对账单 reconcile.md，commit 搬到 dreams/reconcile/<date>.md
RECONCILE_FILENAME = "reconcile.md"
RECONCILE_DIRNAME = "reconcile"
# 深梦整份提交可选元信息（标注实质变更条目）；变化状态落盘在 dreaming/section_state.json
COMMIT_META_FILENAME = "commit_meta.json"
DREAM_FILENAME = "DREAM.md"
DREAM_ARCHIVE_DIRNAME = "dream"
DREAM_MAX_BYTES = 6144     # 6KB 硬顶（裁定③）
DREAM_REQUIRED_SECTIONS = ("察觉", "自省", "进展", "悬着的")
SECTION_STATE_FILENAME = "section_state.json"
RECENT_CHANGES_NIGHTS = 3
STAGING_FILES = STAGING_FILES + (RECONCILE_FILENAME, COMMIT_META_FILENAME, DREAM_FILENAME)
DIARY_MAX_BYTES = 6144     # 6KB 硬顶
SYNTHESIS_MAX_BYTES = 49152  # 48KB 硬顶
CHANGES_DIRNAME = "changes"
SYNTHESIS_STATE_FILENAME = "synthesis_state.json"
CHANGES_OPS = ("add", "modify", "demote", "retire", "restore")
# 变更单各 op 的必填字段：restore 的原节从 RETIRED.md 元信息取，不要求 op 里带 section。
# 仍然**没有删除操作**：retire 是「原样搬进 RETIRED.md」的搬移，不是删除；restore 是搬回。
CHANGES_OP_FIELDS = {
    "add": ("section", "name", "reason", "source", "body"),
    "modify": ("section", "name", "reason", "source", "old", "new"),
    "demote": ("section", "name", "reason", "source"),
    "retire": ("section", "name", "reason", "source"),
    "restore": ("name", "reason", "source"),
}
DEMOTE_MARK = "〔已降权〕"
# 受保护条目（pinned 机制）。名单落盘 dreams/pinned.json（初始为空）；
# 综合稿条目带 pinned 标记（### 名字 📌pinned，稳定可解析）；关卡按名单+标记双重校验，
# pinned 缺失/降级即整单拒收。名单初始为空，条目由做梦提名、用户确认后才入列。
PINNED_FILENAME = "pinned.json"
PINNED_MARK = "📌pinned"
# 深梦触发口径默认值：
#   定量为主——自上次整份以来累计变更 ≥ 30 条，或新增字节 ≥ 上次整份字节的 20%（双口径任一）；
#   定期兜底——距上次整份 ≥ 30 天；异常强制——关卡连续拒收 ≥ 2 次 → 下一晚转深梦。
DEEP_DREAM_OPS_THRESHOLD = 30
DEEP_DREAM_BYTES_RATIO = 0.20
DEEP_DREAM_MAX_DAYS = 30
DEEP_DREAM_REJECT_STREAK = 2

# 做梦深浅分级：当夜素材量分级——丰盛=完整梦 / 清淡=轻梦 / 连续清淡=旧账维护。
# 素材量口径 = 保留轮数（turns_kept，去重后）或 保留字数（chars_kept，去重后）。
DREAM_LEVELS_FILENAME = "dream_levels.json"
DREAM_FULL_TURNS_THRESHOLD = 5
DREAM_FULL_CHARS_THRESHOLD = 2000
DREAM_LEAN_STREAK_THRESHOLD = 3
LEVEL_FULL = "full"
LEVEL_LIGHT = "light"
LEVEL_MAINTENANCE = "maintenance"

# 综合稿文首索引区：`## 索引` 节在正文之前，一条 `- **<条目名>** — <一行指针>`。
# 条目名 = 正文 `### ` 小标题原文；索引与正文条目一一对应（整份与增量共用校验，
# 旧综合稿在下一次深梦时迁移到新格式）。标题须精确等于「## 索引」——旧稿的
# 「## 索引（装载先看这 6 行…）」是另一节，不认。
SYNTHESIS_INDEX_TITLE = "索引"
SYNTHESIS_INDEX_HEADING = f"## {SYNTHESIS_INDEX_TITLE}"
_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")
_INDEX_ITEM_RE = re.compile(r"^- \*\*(.+?)\*\*\s*—\s*(.*?)\s*$")

# 多机协同：章节模式 + 收口
CHAPTER_FILENAME = "chapter.md"
CHAPTERS_DIRNAME = "chapters"
CHAPTER_MAX_BYTES = 4096    # 4KB 硬顶，与 diary 同
# 机器名不是常量：读配置键 `machines`（默认 beta / alpha，见 config.DEFAULT_MACHINES），
# 统一走下面的 machine_names(home)。
CONSOLIDATED_FILENAME = "consolidated.json"
MANIFEST_PREFIX = "manifest-"
CONSOLIDATE_SUFFIX = "-consolidate"

# repair 台账的合法状态不含这些标记（「只许提名不许结案」）；只查状态列，不看说明列
REPAIR_CLOSE_MARKERS = ("关闭", "closed", "结案")
REPAIR_GRADUATE_SECTION = "毕业提名"
EMPTY_REPAIR = "## 开项（累计 0 条）\n无开项\n\n## 毕业提名\n达标 0 条"
_REPAIR_COUNT_RE = re.compile(r"(?:第\s*)?(\d+|零|一|二|两|三|四|五|六|七|八|九|十)\s*次")
_REPAIR_COUNT_WORDS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
# 订正注记：状态列中文括号「（…）」内含这些词之一才算（「（五次）」「（最重）」是说明性括注，不算）
_REPAIR_CORRECTION_WORDS = ("核正", "订正", "口径", "重算")
_REPAIR_PAREN_RE = re.compile(r"（[^（）]*）")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _resolve_date(date: Optional[str]) -> tuple[str, str]:
    """Validate/normalize the date argument. Returns (date, error)."""
    if date is None or date == "":
        date = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    if not _DATE_RE.match(date):
        return "", f"invalid date {date!r}: expected YYYY-MM-DD"
    try:
        datetime.date.fromisoformat(date)
    except ValueError as exc:
        return "", f"invalid date {date!r}: {exc}"
    return date, ""


def _short_sid(session_id: str) -> str:
    sid = str(session_id or "")
    if sid.startswith("local-"):
        sid = sid[len("local-"):]
    return sid[:8] or "unknown"


def _log(home: Path, message: str) -> None:
    """Best-effort append to dev.log ([dream] prefix); failure is silent."""
    try:
        dev_log = Path(home) / "dreaming" / DEV_LOG_FILENAME
        dev_log.parent.mkdir(parents=True, exist_ok=True)
        with dev_log.open("a", encoding="utf-8") as fh:
            fh.write(f"{_now()} [dream] {message}\n")
    except OSError:
        pass


# 配置回退提示只在同一进程内记一次（每次 commit / consolidate 都读配置，不必重复刷 dev.log）
_MACHINE_HINT_SHOWN: set[tuple[str, str]] = set()


def machine_names(home: Path) -> tuple[str, ...]:
    """收口认的机器名元组——读配置键 ``machines``，缺失 / 非法回退 beta、alpha。

    ``config.machine_names`` 返回 ``(机名元组, 提示)``；提示非空说明没用上配置值，
    在 dev.log 里记一次（同进程同 home 同提示只记一次）。"""
    home = Path(home)
    names, hint = config.machine_names(home)
    if hint:
        key = (str(home), hint)
        if key not in _MACHINE_HINT_SHOWN:
            _MACHINE_HINT_SHOWN.add(key)
            _log(home, hint)
    return names


# ---------------------------------------------------------------------------
# dream-session mapping (主对话补充设计 §四)
# ---------------------------------------------------------------------------

def dream_sessions_path(home: Path) -> Path:
    return Path(home) / "dreaming" / DREAM_SESSIONS_FILENAME


def load_dream_sessions(home: Path) -> dict[str, str]:
    """Registered dream sessions: {``dream-night-<date>``: session_id}."""
    path = dream_sessions_path(home)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        _log(home, f"dream_sessions.json unreadable, treating as empty: {exc!r}")
        return {}
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def write_dream_sessions(home: Path, mapping: dict[str, str]) -> None:
    path = dream_sessions_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def dream_register(home: Path, name: str, session_id: str) -> dict[str, str]:
    """Manually register one dream session in the mapping (merge-write)."""
    mapping = load_dream_sessions(home)
    mapping[str(name)] = str(session_id)
    write_dream_sessions(home, mapping)
    return mapping


def _resolve_dream_session_map(home: Path,
                               dream_session_map: Optional[dict[str, str]] = None) -> dict[str, str]:
    """dream_prep 的梦会话映射来源：显式传入则用传入（core 只收映射，不碰宿主库），
    缺省只读 ``dreaming/dream_sessions.json``。"""
    if dream_session_map is not None:
        return {str(k): str(v) for k, v in dict(dream_session_map).items()}
    return load_dream_sessions(home)


# ---------------------------------------------------------------------------
# raw parsing
# ---------------------------------------------------------------------------

def _iter_raw_files(home: Path) -> list[Path]:
    raw_dir = Path(home) / "dreaming" / "raw"
    if not raw_dir.is_dir():
        return []
    return sorted(raw_dir.glob("*.jsonl"))


def _parse_raw_file(path: Path, *, refs_date: Optional[str] = None) -> dict[str, Any]:
    """Parse one raw session file. Returns {session_id, turns, has_session_end,
    bad_lines}; turns = [{ts, user, assistant}] in file order (bad lines skipped)."""
    turns: list[dict[str, Any]] = []
    session_id = ""
    has_session_end = False
    session_end_ts = ""
    bad = 0
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"session_id": "", "turns": [], "has_session_end": False,
                "session_end_ts": "", "bad_lines": 0, "error": repr(exc)}
    text = corrections.view(path, text)
    resolver = search.RawSearch(path.parents[2]) if refs_date else None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if not isinstance(obj, dict):
            bad += 1
            continue
        sid = str(obj.get("session_id") or "")
        if sid and not session_id:
            session_id = sid
        if obj.get("type") == "session_end":
            has_session_end = True
            session_end_ts = str(obj.get("ts") or "")
            continue
        if obj.get("type") == "turn":
            turns.append({
                "ts": str(obj.get("ts") or ""),
                "user": str(obj.get("user") or ""),
                "assistant": str(obj.get("assistant") or ""),
            })
            if resolver and _local_date(turns[-1]["ts"]) == refs_date:
                turns[-1]["refs"] = " ".join(
                    f"{field}={resolver._source_ref(path, line, field)}"
                    for field in ("user", "assistant") if obj.get(field))
    return {"session_id": session_id or path.stem, "turns": turns,
            "has_session_end": has_session_end, "session_end_ts": session_end_ts,
            "bad_lines": bad, "error": ""}


def _local_date(ts: str) -> str:
    try:
        return datetime.datetime.fromisoformat(ts).date().isoformat()
    except ValueError:
        return ""


# ---------------------------------------------------------------------------
# dream_prep
# ---------------------------------------------------------------------------

def dream_prep(date: Optional[str] = None, home: Optional[Path | str] = None,
               dream_session_map: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Deterministic备料 for the dream session of ``date`` (default yesterday).

    ``dream_session_map`` = ``{dream-night-<date>: session_id}`` 映射；core 只收映射
    （不碰宿主库）。缺省只读 ``dreaming/dream_sessions.json``。"""
    home = Path(home) if home else config.hermes_home()
    date, err = _resolve_date(date)
    if err:
        return {"ok": False, "errors": [err]}
    try:
        return _dream_prep(home, date, dream_session_map)
    except Exception as exc:  # operator-facing tool: structured failure, not a raise
        _log(home, f"dream_prep({date}) failed: {exc!r}")
        return {"ok": False, "errors": [f"dream_prep failed: {exc!r}"]}


def _gather_day(home: Path, date: str,
                dream_session_map: Optional[dict[str, str]] = None, *, with_refs: bool = False) -> dict[str, Any]:
    """Parse raw for ``date`` and return merged/deduped material + coverage.

    ``{sessions, rows, total_raw_turns, total_raw_chars, kept, kept_chars, dup,
    excluded_hit}`` —— ``dream_prep`` 与 ``dream_level`` 共用同一份数字，所以素材量
    分级和备料包的「保留轮数」口径完全一致（去重后）。"""
    mapping = _resolve_dream_session_map(home, dream_session_map)
    excluded_ids = {sid for sid in mapping.values() if sid}

    sessions: list[dict[str, Any]] = []
    excluded_hit: list[str] = []
    for path in _iter_raw_files(home):
        parsed = _parse_raw_file(path, refs_date=date if with_refs else None)
        sid = parsed["session_id"]
        if sid in excluded_ids:
            excluded_hit.append(sid)
            continue
        day_turns = [t for t in parsed["turns"] if _local_date(t["ts"]) == date]
        has_day_session_end = (
            parsed["has_session_end"]
            and _local_date(parsed["session_end_ts"]) == date
        )
        if not day_turns and not has_day_session_end:
            continue  # nothing from this session on ``date``
        sessions.append({
            "session_id": sid,
            "path": path,
            "day_turns": day_turns,
            "raw_turn_count": len(parsed["turns"]),
            "has_session_end": has_day_session_end,
        })

    # -- coverage manifest numbers (straight from raw, for对账) ---------------
    rows: list[tuple[str, int, int]] = []
    total_raw_turns = 0
    total_raw_chars = 0
    for s in sorted(sessions, key=lambda x: (x["day_turns"][0]["ts"] if x["day_turns"] else "")):
        chars = sum(len(t["user"]) + len(t["assistant"]) for t in s["day_turns"])
        total_raw_turns += len(s["day_turns"])
        total_raw_chars += chars
        rows.append((s["session_id"], len(s["day_turns"]), chars))

    # -- merge, sort, dedupe --------------------------------------------------
    all_turns: list[dict[str, Any]] = []
    for s in sessions:
        for t in s["day_turns"]:
            all_turns.append({"ts": t["ts"], "user": t["user"],
                              "assistant": t["assistant"],
                              "sid": s["session_id"], "refs": t.get("refs", "")})
    all_turns.sort(key=lambda t: t["ts"])
    seen: set[tuple[str, str]] = set()
    kept: list[dict[str, Any]] = []
    dup = 0
    for t in all_turns:
        key = (t["user"], t["assistant"])
        if key in seen:
            dup += 1
            continue
        seen.add(key)
        kept.append(t)
    kept_chars = sum(len(t["user"]) + len(t["assistant"]) for t in kept)
    return {"sessions": sessions, "rows": rows,
            "total_raw_turns": total_raw_turns, "total_raw_chars": total_raw_chars,
            "kept": kept, "kept_chars": kept_chars, "dup": dup,
            "excluded_hit": excluded_hit}


# ---------------------------------------------------------------------------
# 做梦深浅分级
# ---------------------------------------------------------------------------

def _day_full_turns_threshold(home: Path) -> int:
    cfg, _ = config.load_config(home)
    value = cfg.get("dream_full_turns_threshold", DREAM_FULL_TURNS_THRESHOLD)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DREAM_FULL_TURNS_THRESHOLD
    return parsed if parsed > 0 else DREAM_FULL_TURNS_THRESHOLD


def _day_full_chars_threshold(home: Path) -> int:
    cfg, _ = config.load_config(home)
    value = cfg.get("dream_full_chars_threshold", DREAM_FULL_CHARS_THRESHOLD)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DREAM_FULL_CHARS_THRESHOLD
    return parsed if parsed > 0 else DREAM_FULL_CHARS_THRESHOLD


def _day_lean_streak_threshold(home: Path) -> int:
    cfg, _ = config.load_config(home)
    value = cfg.get("dream_lean_streak_threshold", DREAM_LEAN_STREAK_THRESHOLD)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DREAM_LEAN_STREAK_THRESHOLD
    return parsed if parsed > 0 else DREAM_LEAN_STREAK_THRESHOLD


def dream_levels_path(home: Path) -> Path:
    return Path(home) / "dreams" / DREAM_LEVELS_FILENAME


def load_dream_levels(home: Path) -> dict[str, Any]:
    """``{"version":1, "days": {date: "full"|"lean"}}``；缺失/损坏 → 空。"""
    path = dream_levels_path(home)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "days": {}}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        _log(home, f"dream_levels.json unreadable, treating as empty: {exc!r}")
        return {"version": 1, "days": {}}
    days = raw.get("days") if isinstance(raw, dict) else None
    if not isinstance(days, dict):
        days = {}
    return {"version": 1,
            "days": {str(k): str(v) for k, v in days.items() if str(v) in ("full", "lean")}}


def _prev_date(date: str) -> str:
    return (datetime.date.fromisoformat(date) - datetime.timedelta(days=1)).isoformat()


def _day_level(turns_kept: int, chars_kept: int, home: Path) -> str:
    """当日素材量级别（不是做梦级别）：turns_kept ≥ 轮数阈值 或 chars_kept ≥ 字数阈值 → full，否则 lean。"""
    if turns_kept >= _day_full_turns_threshold(home) or chars_kept >= _day_full_chars_threshold(home):
        return "full"
    return "lean"


def _record_day_level(home: Path, date: str, level: str) -> None:
    """记录当日素材量级别（供次日算连续清淡天数）；失败静默（宁丢状态不阻塞做梦）。"""
    try:
        levels = load_dream_levels(home)
        levels["days"][date] = level
        path = dream_levels_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(levels, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _lean_streak_for(home: Path, date: str) -> int:
    """连续清淡天数（把当日算在内）：当日视为 lean，往前数连续的 lean 日。"""
    levels = load_dream_levels(home)
    streak = 1
    d = _prev_date(date)
    while levels["days"].get(d) == "lean":
        streak += 1
        d = _prev_date(d)
    return streak


def _classify_level(turns_kept: int, chars_kept: int, home: Path, date: str) -> dict[str, Any]:
    """按保留轮数/字数 + 连续清淡天数给出做梦级别：full / light / maintenance。"""
    full_th = _day_full_turns_threshold(home)
    chars_th = _day_full_chars_threshold(home)
    streak_th = _day_lean_streak_threshold(home)
    if turns_kept >= full_th:
        return {"level": LEVEL_FULL,
                "reason": f"素材丰盛：保留 {turns_kept} 轮 ≥ {full_th} 轮",
                "turns_kept": turns_kept, "lean_streak": 0}
    if chars_kept >= chars_th:
        return {"level": LEVEL_FULL,
                "reason": f"素材丰盛：保留 {chars_kept} 字 ≥ {chars_th} 字（轮数 {turns_kept}）",
                "turns_kept": turns_kept, "lean_streak": 0}
    streak = _lean_streak_for(home, date)
    if streak >= streak_th:
        return {"level": LEVEL_MAINTENANCE,
                "reason": f"连续清淡 {streak} 天 ≥ {streak_th} 天",
                "turns_kept": turns_kept, "lean_streak": streak}
    return {"level": LEVEL_LIGHT,
            "reason": f"素材清淡：保留 {turns_kept} 轮 < {full_th} 轮且 {chars_kept} 字 < {chars_th} 字（连续清淡 {streak} 天）",
            "turns_kept": turns_kept, "lean_streak": streak}


def _gate_level(home: Path, date: str) -> str:
    """关卡用级别：读 dream_prep 当日记下的素材量级别（未记/丰盛 → full，无级别约束）。"""
    material = load_dream_levels(home)["days"].get(date)
    if material is None or material == "full":
        return LEVEL_FULL
    if _lean_streak_for(home, date) >= _day_lean_streak_threshold(home):
        return LEVEL_MAINTENANCE
    return LEVEL_LIGHT


def dream_level(home: Optional[Path | str] = None, date: Optional[str] = None) -> dict[str, Any]:
    """今晚做梦级别（只读，不写状态）：``{level, reason, turns_kept, chars_kept, lean_streak}``。
    与 ``dream_prep`` 同口径（去重后保留轮数）。"""
    home = Path(home) if home else config.hermes_home()
    date, err = _resolve_date(date)
    if err:
        return {"level": LEVEL_FULL, "reason": err, "turns_kept": 0,
                "chars_kept": 0, "lean_streak": 0}
    g = _gather_day(home, date)
    info = _classify_level(len(g["kept"]), g["kept_chars"], home, date)
    info["chars_kept"] = g["kept_chars"]
    return info


def _synth_entry_items(text: str) -> list[dict[str, Any]]:
    """综合稿正文的每条 ``###`` 条目 → ``[{name, section, body}]``（正文原样，不清理）。"""
    items: list[dict[str, Any]] = []
    lines = text.splitlines()
    n = len(lines)
    section = ""
    for i, line in enumerate(lines):
        m2 = _H2_RE.match(line)
        if m2:
            section = m2.group(1)
            continue
        m3 = _H3_RE.match(line)
        if not m3:
            continue
        j = i + 1
        while j < n and not (_H2_RE.match(lines[j]) or _H3_RE.match(lines[j])):
            j += 1
        items.append({"name": _entry_base_name(m3.group(1)), "section": section,
                      "body": "\n".join(lines[i + 1:j]).strip()})
    return items


def missed_dream_dates(home: Optional[Path | str] = None, *,
                       lookback_days: int = 7,
                       today: Optional[datetime.date] = None) -> list[str]:
    """返回近 ``lookback_days`` 天内（不含今天）有 raw 对话原文但尚未产出日记的日期列表（升序）。

    只扫最近有修改的 raw JSONL，避免拖慢醒时递送；任何单文件读取/解析异常静默跳过。
    """
    base = Path(home) if home else config.hermes_home()
    days = max(1, int(lookback_days))
    ref_today = today or datetime.date.today()
    window = {
        (ref_today - datetime.timedelta(days=offset)).isoformat()
        for offset in range(1, days + 1)
    }
    raw_dir = base / "dreaming" / "raw"
    if not raw_dir.is_dir():
        return []
    # 只扫描近期修改过的 raw 文件（当 today 显式传入时跳过 mtime 剪枝，便于单测构造历史日期）
    cutoff_epoch = (
        datetime.datetime.now().timestamp() - (days + 2) * 86400
        if today is None else None
    )
    active_dates: set[str] = set()
    try:
        candidates = sorted(raw_dir.glob("*.jsonl"))
    except OSError:
        return []
    for path in candidates:
        try:
            if cutoff_epoch is not None and path.stat().st_mtime < cutoff_epoch:
                continue
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    d = _local_date(str(obj.get("ts") or ""))
                    if d in window:
                        active_dates.add(d)
        except OSError:
            continue
    dreams_dir = base / "dreams"
    return sorted(d for d in active_dates if not (dreams_dir / f"{d}.md").is_file())


def section_state_path(home: Path | str) -> Path:
    return Path(home) / "dreaming" / SECTION_STATE_FILENAME


def load_section_state(home: Path | str) -> dict[str, Any]:
    """读 ``dreaming/section_state.json``；缺失/损坏 → 空结构（不抛异常）。"""
    path = section_state_path(home)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {"version": 1, "entries": {}, "nights": []}
    if not isinstance(raw, dict):
        return {"version": 1, "entries": {}, "nights": []}
    entries = raw.get("entries") if isinstance(raw.get("entries"), dict) else {}
    nights = raw.get("nights") if isinstance(raw.get("nights"), list) else []
    return {"version": 1, "entries": entries, "nights": nights}


def save_section_state(home: Path | str, state: dict[str, Any]) -> bool:
    """原子落盘 ``dreaming/section_state.json``；失败返回 False。"""
    path = section_state_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def _entry_content_hash(body: str) -> str:
    return hashlib.sha256(str(body or "").strip().encode("utf-8")).hexdigest()[:16]


def update_section_state(home: Path | str, syn_text: str, date: str, *,
                         incremental: bool,
                         order: Optional[dict[str, Any]] = None,
                         commit_meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """关卡过关落盘综合稿后更新 ``section_state.json``。

    - 增量夜：以 ``changes.json`` 的 add/modify/restore/demote 条目为实质变化。
    - 深梦整份提交：仅以 ``commit_meta.json`` 显式标注的 ``substantive_changes`` 为实质变化；
      未标注的纯润色/排版改动不计入变化条目；若已有基线且整稿哈希变化面大却无标注，
      返回 ``large_unannotated=True`` 供关卡在当晚日记留一行提示（不拦提交）。
    """
    state = load_section_state(home)
    prev_entries: dict[str, Any] = dict(state.get("entries") or {})
    items = _synth_entry_items(syn_text)
    live_names = {item["name"] for item in items}

    hash_changed_count = 0
    for item in items:
        old = prev_entries.get(item["name"])
        new_hash = _entry_content_hash(item["body"])
        if not isinstance(old, dict) or old.get("hash") != new_hash:
            hash_changed_count += 1

    substantive: list[str] = []
    large_unannotated = False
    if incremental and isinstance(order, dict):
        seen: set[str] = set()
        for op in order.get("ops") or []:
            if not isinstance(op, dict):
                continue
            if op.get("op") in ("add", "modify", "restore", "demote"):
                nm = _entry_base_name(str(op.get("name") or "").strip())
                if nm and nm in live_names and nm not in seen:
                    seen.add(nm)
                    substantive.append(nm)
    else:
        raw_list = (commit_meta.get("substantive_changes")
                    if isinstance(commit_meta, dict) else None)
        if isinstance(raw_list, list) and raw_list:
            seen_full: set[str] = set()
            for raw_name in raw_list:
                nm = _entry_base_name(str(raw_name or "").strip())
                if nm and nm in live_names and nm not in seen_full:
                    seen_full.add(nm)
                    substantive.append(nm)
        elif prev_entries and items:
            ratio = hash_changed_count / max(1, len(items))
            if hash_changed_count >= 3 or ratio >= 0.3:
                large_unannotated = True

    substantive_set = set(substantive)
    new_entries: dict[str, Any] = {}
    for item in items:
        nm = item["name"]
        sec = item["section"]
        old = prev_entries.get(nm) if isinstance(prev_entries.get(nm), dict) else {}
        last_changed = date if nm in substantive_set else str(old.get("last_changed") or "")
        new_entries[nm] = {
            "section": sec,
            "path": f"{sec} > {nm}" if sec else nm,
            "hash": _entry_content_hash(item["body"]),
            "last_changed": last_changed,
            "last_seen": date,
        }

    nights = [
        n for n in (state.get("nights") or [])
        if isinstance(n, dict) and str(n.get("date") or "") != date
    ]
    nights.append({"date": date, "changed": substantive})
    nights.sort(key=lambda n: str(n.get("date") or ""))
    # 保留最近 30 晚历史，够用且不无限增长
    nights = nights[-30:]

    new_state = {"version": 1, "entries": new_entries, "nights": nights}
    saved = save_section_state(home, new_state)
    return {
        "saved": saved,
        "substantive": substantive,
        "hash_changed_count": hash_changed_count,
        "large_unannotated": large_unannotated,
    }


def recent_substantive_changes(home: Path | str, *,
                               nights: int = RECENT_CHANGES_NIGHTS) -> list[dict[str, Any]]:
    """返回最近 ``nights`` 晚（按日期倒序：最新在前）的实质变化清单 ``[{date, changed}]``。"""
    state = load_section_state(home)
    rows = [
        {"date": str(n.get("date") or ""), "changed": [str(x) for x in (n.get("changed") or []) if str(x)]}
        for n in (state.get("nights") or [])
        if isinstance(n, dict) and str(n.get("date") or "")
    ]
    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows[: max(1, int(nights))]


def _check_dream_reflection(dream_path: Path) -> list[str]:
    """校验可选 DREAM.md（放了就必检）：大小 ≤ 6144 B，且含察觉 / 自省 / 进展 / 悬着的四节。"""
    errors: list[str] = []
    size = dream_path.stat().st_size
    if size > DREAM_MAX_BYTES:
        errors.append(f"{DREAM_FILENAME} 超硬顶: {size} B > {DREAM_MAX_BYTES} B")
    text = dream_path.read_text(encoding="utf-8", errors="replace")
    h2_titles = [_H2_RE.match(ln).group(1).strip() for ln in text.splitlines() if _H2_RE.match(ln)]  # type: ignore[union-attr]
    missing = [req for req in DREAM_REQUIRED_SECTIONS if not any(req in t for t in h2_titles)]
    if missing:
        errors.append(f"{DREAM_FILENAME} 缺少必选反思节: {missing}（须含 察觉 / 自省 / 进展 / 悬着的）")
    return errors


def _save_synthesis_baseline(home: Path, date: str) -> None:
    # Keep the baseline outside model-generated staging. Never trust a supplied digest.
    baseline = home / "dreaming" / DREAM_INPUT_DIRNAME / f"{date}.synthesis.sha256"
    current = home / "dreams" / SYNTHESIS_FILENAME
    if current.is_file():
        baseline.write_text(hashlib.sha256(current.read_bytes()).hexdigest(), encoding="ascii")
    else:
        baseline.unlink(missing_ok=True)

def _dream_prep(home: Path, date: str,
                dream_session_map: Optional[dict[str, str]] = None) -> dict[str, Any]:
    dreaming_dir = home / "dreaming"
    g = _gather_day(home, date, dream_session_map, with_refs=True)
    sessions = g["sessions"]
    rows = g["rows"]
    total_raw_turns = g["total_raw_turns"]
    total_raw_chars = g["total_raw_chars"]
    kept = g["kept"]
    kept_chars = g["kept_chars"]
    dup = g["dup"]
    excluded_hit = g["excluded_hit"]

    # -- 强度账与降权提名（dream_prep 批量计算）--------------------------------
    # ensure 当前综合稿条目入账（first_seen 基线）→ 算强度表 → 提名建议
    cfg, _ = config.load_config(home)
    now = datetime.datetime.now().astimezone()
    hl = half_life_days(cfg)
    th = demote_threshold(cfg)
    patterns = red_line_patterns(cfg)
    ledger = StrengthLedger(home)
    syn_path = home / "dreams" / SYNTHESIS_FILENAME
    syn_text = ""
    if syn_path.is_file():
        syn_text = syn_path.read_text(encoding="utf-8", errors="replace")
        for section, name in parse_synthesis(syn_text)["entries"]:
            ledger.ensure_synth(name, section, now)
    strength_rows = ledger.strength_table(now, hl)
    nominations = ledger.build_nominations(now, hl, th, patterns)

    # -- 晋升提名参考（记事 → 综合稿；只读计算）--------------------------------
    puc = promote_use_count_threshold(cfg)
    pcd = promote_cross_day_threshold(cfg)
    pcs = promote_cross_session_threshold(cfg)
    promos = promotion_candidates(home, puc, pcd, pcs)

    # -- 退休判定层（只读判定 + 旁路 retire_state.json；不搬移任何条目）---------
    retire_info = retire_analyze(home, date, _synth_entry_items(syn_text), kept)
    retired_hits = retire_info["retired_hits"]
    retire_candidates = retire_info["retire_candidates"]
    if not retire_info.get("state_saved", True):
        _log(home, f"retire_state.json 写入失败（prep 照常继续）date={date}")

    # -- 当夜素材量分级 + 记录当日级别到 dream_levels.json ---------------------
    level_info = _classify_level(len(kept), kept_chars, home, date)
    _record_day_level(home, date, _day_level(len(kept), kept_chars, home))

    # -- 综合稿双模式（understanding 精简 / full 本体）------------------------
    syn_mode = config.synthesis_mode(cfg)
    host_facts_texts: dict[str, str] = {}
    if syn_mode == config.SYNTHESIS_MODE_UNDERSTANDING:
        host_mem = reconcile.load_host_memory(home, cfg)
        host_facts_texts = dict(host_mem.get("texts") or {})
        reconcile_result = _reconcile_material(home, date, cfg, syn_text)
    else:
        # 本体模式无外部事实源可比，对账整体关闭
        reconcile_result = {
            "skipped": True,
            "reason": "本体模式（synthesis_mode=full）无外部宿主事实源，对账关闭",
            "candidates": [],
            "host_files_read": [],
        }

    # -- 漏梦检测（近 7 天有 raw 原文但无对应日记的日期，排除本次正在跑的 date）---
    missed_dates = [d for d in missed_dream_dates(home) if d != date]

    # -- 当日 daily 动态条目（梦当晚参考用，过期不沉淀）------------------------
    daily_entries = _daily_entries_for_date(home, date)

    # -- render the input package --------------------------------------------
    input_dir = dreaming_dir / DREAM_INPUT_DIRNAME
    input_dir.mkdir(parents=True, exist_ok=True)
    out_path = input_dir / f"{date}.md"
    out_path.write_text(_render_input(home, date, rows, total_raw_turns,
                                      total_raw_chars, dup, kept, kept_chars,
                                      len(excluded_hit), strength_rows,
                                      nominations, hl, th, promos, puc, pcd, pcs,
                                      level_info, reconcile_result,
                                      retired_hits, retire_candidates,
                                      missed_dates, daily_entries,
                                      syn_mode, host_facts_texts),
                       encoding="utf-8")

    _save_synthesis_baseline(home, date)

    # -- backfill session_end gaps (phase-4 leftover; idempotent) -------------
    backfilled = _backfill_session_end(home, sessions)

    result = {
        "ok": True,
        "date": date,
        "sessions": len(rows),
        "turns_raw": total_raw_turns,
        "turns_kept": len(kept),
        "duplicates_removed": dup,
        "chars_raw": total_raw_chars,
        "chars_kept": kept_chars,
        "excluded_dream_sessions": len(excluded_hit),
        "session_end_backfilled": backfilled,
        "strength_table": strength_rows,
        "strength_nominations": nominations,
        "strength_half_life_days": hl,
        "strength_demote_threshold": th,
        "promotion_candidates": promos,
        "promote_use_count_threshold": puc,
        "promote_cross_day_threshold": pcd,
        "promote_cross_session_threshold": pcs,
        "retired_hits": retired_hits,
        "retire_candidates": retire_candidates,
        "missed_dates": missed_dates,
        "daily_entries": daily_entries,
        "synthesis_mode": syn_mode,
        "level": level_info["level"],
        "level_reason": level_info["reason"],
        "lean_streak": level_info["lean_streak"],
        "reconcile": reconcile_result,
        "output": str(out_path),
    }
    _log(home, f"prep date={date} sessions={len(rows)} turns_raw={total_raw_turns} "
               f"kept={len(kept)} dup={dup} excluded={len(excluded_hit)} "
               f"level={level_info['level']} "
               f"session_end_backfilled={backfilled}")
    return result


def _backfill_session_end(home: Path, sessions: list[dict[str, Any]]) -> list[str]:
    """Append a mechanical journal end only for raw sessions with a same-day
    ``session_end`` line (idempotent: the journal itself is the dedup store).
    The raw turn count is used because the raw end marker's count is advisory.
    """
    journal = Journal(home)
    journal_path = home / "dreaming" / "journal.jsonl"
    existing = _journal_session_ends(journal_path)
    backfilled: list[str] = []
    for s in sessions:
        if not s["has_session_end"]:
            continue
        sid = s["session_id"]
        if sid in existing:
            continue
        turns = s["raw_turn_count"]
        ts = journal.append(sid, "session_end", f"{turns} turns, ended {_now()}")
        if ts is not None:
            backfilled.append(sid)
        else:
            _log(home, f"session_end backfill write failed for {sid!r}")
    return backfilled


def _journal_session_ends(journal_path: Path) -> set[str]:
    """Session ids that already have a ``session_end`` entry in the journal."""
    ends: set[str] = set()
    try:
        text = journal_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ends
    except OSError:
        return ends
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "session_end":
            ends.add(str(obj.get("session_id") or ""))
    return ends


def _reconcile_material(home: Path, date: str, cfg: dict[str, Any],
                        syn_text: str) -> dict[str, Any]:
    """只读对账素材。读宿主 MEMORY.md / USER.md（config 可配，
    默认 <home>/memories/），与综合稿 / 当日日记 / 台账比对，产出疑似重复/冲突候选。
    宿主文件不可读时静默降级。只读不裁——绝不写宿主文件、不改任何条目。"""
    host_mem = reconcile.load_host_memory(home, cfg)
    diary_text = ""
    diary_file = home / "dreams" / f"{date}.md"
    if diary_file.is_file():
        diary_text = diary_file.read_text(encoding="utf-8", errors="replace")
    repair_text = ""
    repair_file = home / "dreams" / "repair" / f"{date}.md"
    if repair_file.is_file():
        repair_text = repair_file.read_text(encoding="utf-8", errors="replace")
    candidates = reconcile.build_reconcile_candidates(
        host_mem["texts"], syn_text, diary_text, repair_text, conflicts_only=True)
    # 顺带读取当日简报超 max_prefetch_chars 告警（如有，只在对账里提一句，不截断递送）
    delivery_warnings: list[dict[str, Any]] = []
    wpath = home / "dreaming" / "delivery_warnings.json"
    if wpath.is_file():
        try:
            raw_w = json.loads(wpath.read_text(encoding="utf-8"))
            if isinstance(raw_w, list):
                delivery_warnings = [w for w in raw_w if isinstance(w, dict) and w.get("date") == date]
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            delivery_warnings = []
    return {
        "skipped": host_mem["skipped"],
        "reason": host_mem["reason"],
        "candidates": candidates,
        "host_files_read": list(host_mem["texts"].keys()),
        "delivery_warnings": delivery_warnings,
    }


def _daily_entries_for_date(home: Path, date: str) -> list[dict[str, Any]]:
    """读取本机与 peer journal 中落在 ``date`` 当天的 ``daily`` 条目（按 ts 升序）。"""
    j = Journal(home)
    items: list[dict[str, Any]] = []
    for filename in ("journal.jsonl", PEER_JOURNAL_FILENAME):
        for _i, entry in j.read_entries(filename):
            if entry.get("type") != "daily":
                continue
            if _local_date(str(entry.get("ts") or "")) != date:
                continue
            items.append(entry)
    items.sort(key=lambda e: str(e.get("ts") or ""))
    return items


def _render_daily_section(daily_entries: Optional[list[dict[str, Any]]]) -> list[str]:
    """当日 daily 动态参考节（无条目时返回空，不改变现有包结构）。"""
    if not daily_entries:
        return []
    lines: list[str] = [
        "",
        "## 当日动态（daily）",
        "",
        "> 当日生活与工作动态（仅作当晚做梦参考，过期不沉淀进长期综合稿）。",
        "",
    ]
    for e in daily_entries:
        lines.append(f"- [{display_ts(e.get('ts'))}] daily: {e.get('text', '')}")
    lines.append("")
    return lines


def _render_synthesis_mode_section(syn_mode: str,
                                   host_facts_texts: Optional[dict[str, str]] = None) -> list[str]:
    """双模式备料说明：understanding 附宿主事实并标「已有，不许抄」；full 指示写 ## 事实区 小表。"""
    if syn_mode == config.SYNTHESIS_MODE_FULL:
        return [
            "## 综合稿模式（synthesis_mode = full · 本体模式）",
            "",
            "> 宿主无原生记忆，综合稿兼任正本。请在稿件末尾维护 `## 事实区`，按主题拆成 `###` 小表条目"
            "（人物档案 / 偏好 / 环境与设备 / 常用路径 / 项目状态 / 红线全文），一行一条，只留现值 + 日期，"
            "不写故事；`## 事实区` 整节豁免零命中退休，深梦时定期清理已确认过时的行。不新建任何额外文件。",
            "",
        ]
    lines: list[str] = [
        "## 综合稿模式（synthesis_mode = understanding · 理解模式）",
        "",
        "> 宿主自带原生记忆文件，综合稿只写判断、规律与指针，**不抄宿主已有事实**。",
        "",
    ]
    if host_facts_texts:
        lines.append("### 宿主已有事实参考（已有，不许抄）")
        lines.append("")
        for fname, content in host_facts_texts.items():
            snippet = str(content or "").strip()
            if len(snippet) > 4000:
                snippet = snippet[:4000] + "\n…（余下内容略，完整见宿主原文件）"
            lines += [f"#### {fname}（已有，不许抄）", "", snippet, ""]
    return lines


def _render_input(home: Path, date: str, rows: list[tuple[str, int, int]],
                  total_turns: int, total_chars: int, dup: int,
                  kept: list[dict[str, Any]], kept_chars: int,
                  excluded: int, strength_rows: list[dict[str, Any]],
                  nominations: list[dict[str, Any]], half_life: int,
                  threshold: float, promos: list[dict[str, Any]],
                  puc: int, pcd: int, pcs: int,
                  level_info: dict[str, Any],
                  reconcile_result: Optional[dict[str, Any]] = None,
                  retired_hits: Optional[list[dict[str, Any]]] = None,
                  retire_candidates: Optional[list[dict[str, Any]]] = None,
                  missed_dates: Optional[list[str]] = None,
                  daily_entries: Optional[list[dict[str, Any]]] = None,
                  syn_mode: str = config.DEFAULT_SYNTHESIS_MODE,
                  host_facts_texts: Optional[dict[str, str]] = None) -> str:
    lines: list[str] = [
        f"# {date} 备料包（dream input）",
        "",
        f"> 生成：{_now()}｜来源：本 profile 当日 raw 会话汇总（合并、按时间排序、去重）。",
    ]
    if missed_dates:
        lines.append(
            f"> ⚠ 漏梦待补跑：{', '.join(missed_dates)}"
            "（近 7 天有对话原文但无对应日记，可按需用 dream_prep(date=...) 补跑）"
        )
    lines += [
        ">",
        "> **覆盖清单（与 raw 实物对账；字数 = user + assistant 正文字符合计）**",
        "",
        "| 来源 | 会话 | 轮次 | 字数 |",
        "|---|---|---|---|",
    ]
    for sid, turns, chars in rows:
        lines.append(f"| {_short_sid(sid)} | 1 | {turns} | {chars} |")
    lines.append(f"| **合计** | **{len(rows)}** | **{total_turns}** | **{total_chars}** |")
    lines += [
        "",
        f"> 排除梦会话（dream_sessions.json 登记）：{excluded} 个。",
        f"> 合并去重：重复 {dup} 轮只留一次，保留 **{len(kept)}** 轮 / **{kept_chars}** 字。",
        "",
    ]
    lines += _render_level_section(level_info)
    lines += _render_synthesis_mode_section(syn_mode, host_facts_texts)
    lines += [
        "## 路径表（梦会话按这里定位与写产出）",
        "",
        f"- 备料包：`{home / 'dreaming' / DREAM_INPUT_DIRNAME / (date + '.md')}`",
        f"- 暂存区（三样产出到这里）：`{home / 'dreaming' / STAGING_DIRNAME / date}/`",
        f"- dreams 正式目录：`{home / 'dreams'}/`（SYNTHESIS.md、repair/、archive/）",
        _mode_line(home, date, level_info["level"]),
        f"- journal：`{home / 'dreaming' / 'journal.jsonl'}`（通气候选事实用 dreaming_record 工具写）",
        "",
        "---",
        "",
    ]
    if not kept:
        lines += [
            "**本日无本地会话**（当日 raw 无会话，或全部为被排除的梦会话）。空包照常走流程，",
            "三样产出如实写「本日无素材」，不编造内容。",
            "",
        ]
        lines += _render_strength_section(strength_rows, nominations, half_life, threshold)
        lines += _render_promotion_section(promos, puc, pcd, pcs)
        lines += _render_retire_sections(retired_hits, retire_candidates)
        lines += _render_reconcile_section(reconcile_result)
        lines += _render_daily_section(daily_entries)
        return "\n".join(lines)
    for idx, t in enumerate(kept, start=1):
        short = _short_sid(t["sid"])
        hhmmss = t["ts"][11:19] if len(t["ts"]) >= 19 else t["ts"]
        lines += [
            f"## 第 {idx} 轮 · {hhmmss} · [来源: {short}]",
            "",
            "来源指针 " + t.get("refs", ""),
            "**用户**：",
            t["user"] or "（空）",
            "",
            "**助手**：",
            t["assistant"] or "（空）",
            "",
        ]
    lines += _render_strength_section(strength_rows, nominations, half_life, threshold)
    lines += _render_promotion_section(promos, puc, pcd, pcs)
    lines += _render_retire_sections(retired_hits, retire_candidates)
    lines += _render_reconcile_section(reconcile_result)
    lines += _render_daily_section(daily_entries)
    return "\n".join(lines)


def _render_level_section(level_info: dict[str, Any]) -> list[str]:
    """当夜素材量分级，写进备料包（分级标准落纸，不靠梦临场判断）。"""
    level = level_info.get("level", LEVEL_FULL)
    reason = level_info.get("reason", "")
    lines: list[str] = [
        "## 当夜素材量分级",
        "",
        f"> 今晚级别：**{_level_label(level)}** —— {reason}。",
    ]
    if level == LEVEL_FULL:
        lines += [
            "> 正常流程：写 `diary.md` + `repair.md` + 综合稿（整份或增量，见「综合稿通道」行）。",
            "",
        ]
    elif level == LEVEL_LIGHT:
        lines += [
            "> **只写 `diary.md` 留痕**，不写 `repair.md`、不写 `SYNTHESIS.md`、不写 `changes.json`。",
            "> 关卡按级别验收：轻梦产出 repair 或综合稿即整单拒收。",
            "",
        ]
    else:  # maintenance
        lines += [
            "> 写 `diary.md` + `repair.md` + `changes.json`（增量变更单，只含 `demote` 降权与 `add` 晋升提名），",
            "> **不写整份 `SYNTHESIS.md`**。关卡按级别验收：旧账维护产出整份 SYNTHESIS.md 即整单拒收。",
            "",
        ]
    return lines


def _level_label(level: str) -> str:
    return {"full": "完整梦", "light": "轻梦", "maintenance": "旧账维护"}.get(level, "完整梦")


def _render_promotion_section(promos: list[dict[str, Any]],
                              puc: int, pcd: int, pcs: int) -> list[str]:
    """晋升提名参考，写进备料包供梦据以写 add 变更单（只给量化指标 + 出处）。"""

    def cell(text: Any, width: int = 40) -> str:
        s = str(text or "").replace("|", "\\|").replace("\n", " ")
        return s if len(s) <= width else s[:width - 1] + "…"

    lines: list[str] = [
        "",
        "## 晋升提名参考",
        "",
        "> 晋升明规则（记事 → 综合稿，满足其一可提名，提名必须给出处）：",
        f"> ① 被引用次数 ≥ {puc} 次；② 跨天仍有效（≥ {pcd} 天且 ≥ {pcs} 会话）；",
        "> ③ 被用户本人确认（当日对话明确表达，代码不判，由梦据当日原文确认）。",
        "> 晋升 = 写 add 变更单（增量夜）或写进整份综合稿（深梦）；source 必须带会话 id / 日期 / 原文指针。",
        "",
        "| 记事（归一化正文） | 被引用 | 跨天 | 跨会话 | 日期范围 | 候选 |",
        "|---|---|---|---|---|---|",
    ]
    if not promos:
        lines.append("| （无） | | | | | |")
    else:
        for p in promos:
            flag = "是" if p["nominated"] else "—"
            span = f"{p['first_date']}~{p['last_date']}" if p["first_date"] else "—"
            lines.append(f"| {cell(p['text'])} | {p['use_count']} | "
                         f"{p['distinct_days']} | {p['distinct_sessions']} | {span} | {flag} |")
    lines.append("")
    return lines


def _render_retire_sections(retired_hits: Optional[list[dict[str, Any]]],
                            retire_candidates: Optional[list[dict[str, Any]]]) -> list[str]:
    """退休库命中 + 退休候选两节（备料只提名，搬移在 dream_commit 关卡层）。"""
    hits = retired_hits or []
    candidates = retire_candidates or []
    lines: list[str] = [
        "",
        "## 退休库命中",
        "",
        "> 退休条目（`dreams/RETIRED.md`）在当天素材里的命中情况。实义命中 = 具体词命中 ≥ 1",
        "> 且（总命中 ≥ 2 **或** 跨会话 ≥ 2）；仅有泛词命中不算。",
        "",
        "| 退休条目 | 命中词 | 具体词 | 命中会话数 | 实义命中 |",
        "|---|---|---|---|---|",
    ]
    if not hits:
        lines.append("| （无退休条目） | | | | |")
    else:
        for h in hits:
            words = "、".join(h.get("hits") or []) or "—"
            spec = "、".join(h.get("specific_hits") or []) or "—"
            lines.append(f"| {h.get('name') or ''} | {words} | {spec} | "
                         f"{h.get('sessions', 0)} | {'是' if h.get('hit') else '否'} |")
    lines += [
        "",
        "## 退休候选",
        "",
        "> 连续零命中满 "
        f"{RETIRE_STREAK_THRESHOLD} 晚且含具体关键词的条目进入候选（通过 `retire` 原样搬入 RETIRED.md，不改正文）。",
        "",
        "| 条目 | 原节 | 连续零命中(晚) | 关键词 |",
        "|---|---|---|---|",
    ]
    if not candidates:
        lines.append("| （无候选） | | | |")
    else:
        for c in candidates:
            words = "、".join(c.get("keywords") or []) or "—"
            lines.append(f"| {c.get('name') or ''} | {c.get('section') or ''} | "
                         f"{c.get('zero_streak', 0)} | {words} |")
    lines.append("")
    return lines


def _render_reconcile_section(reconcile_result: Optional[dict[str, Any]]) -> list[str]:
    """对账节（v0.3.0 降级口径）：小出入由梦自对齐（只改综合稿，绝不写宿主文件），
    只有真矛盾才出对账单交用户裁决；简报超告警线时在此附带一句提醒。"""
    if not reconcile_result:
        return []
    lines: list[str] = ["", "## 对账（宿主记忆 vs 综合稿/日记/台账）", ""]
    d_warns = reconcile_result.get("delivery_warnings") or []
    if d_warns:
        peak = max(int(w.get("chars") or 0) for w in d_warns)
        lim = int(d_warns[-1].get("limit") or 0)
        lines += [
            f"> ⚠ 简报体积告警：当日有 {len(d_warns)} 次递送超过 `max_prefetch_chars`（最高 {peak} > {lim} 字符，未截断）。",
            "",
        ]
    if reconcile_result.get("skipped"):
        lines += [f"> {reconcile_result.get('reason') or '宿主记忆文件不可读，跳过对账'}", ""]
        return lines
    candidates = reconcile_result.get("candidates") or []
    if not candidates:
        lines += [
            "> 未发现真矛盾（小出入请按「事实以宿主为准，只改综合稿、绝不写宿主文件」自对齐，本晚无需出对账单）。",
            "",
        ]
        return lines
    lines += [
        "> 小出入由梦按既定规则自对齐（事实以宿主为准，只改综合稿、绝不写宿主文件）；",
        "> 以下**真矛盾**须写进 `reconcile.md` 交用户裁决，绝不修改宿主文件。",
        "",
    ]
    for i, c in enumerate(candidates, 1):
        host = c["host"]
        dream = c["dream"]
        lines += [
            f"### {i}. 疑似冲突（真矛盾）",
            "",
            f"- 宿主侧（{host['source']}）：`{host['text']}`",
            f"- dream 侧（{dream['source']}）：`{dream['text']}`",
            "",
        ]
    return lines


def _render_strength_section(strength_rows: list[dict[str, Any]],
                             nominations: list[dict[str, Any]],
                             half_life: int, threshold: float) -> list[str]:
    """强度表 + 降权提名，写进备料包供梦据以提名（只提名，不删改）。"""
    lines: list[str] = [
        "",
        "## 强度表与降权提名",
        "",
        f"> 半衰期 {half_life} 天｜降权提名阈值 strength < {threshold}｜只作提名参考，",
        "> 降权须经 changes.json 的 demote 走关卡；疑似红线内容只提名留人工审。",
        "",
        "| 类型 | 条目 | 强度 | 距上次使用(天) | 被用次数 |",
        "|---|---|---|---|---|",
    ]
    for r in strength_rows:
        lines.append(f"| {r['kind']} | {r['name']} | {r['strength']:.3f} | "
                     f"{r['age_days']:.1f} | {r['use_count']} |")
    if not strength_rows:
        lines.append("| （无条目） | | | | |")
    lines += ["", "### 降权提名（供梦写 demote 变更单；人工审项不直接降）", ""]
    if not nominations:
        lines += ["- 无（没有条目强度低于阈值）。", ""]
    else:
        for n in nominations:
            flag = "人工审（疑似红线）" if n["red_line_hit"] else "提名降级"
            lines.append(f"- [{flag}] {n['kind']} `{n['name']}` → {n['source']}；{n['reason']}")
        lines.append("")
    return lines


# ---------------------------------------------------------------------------
# dream_commit
# ---------------------------------------------------------------------------

def dream_commit(date: Optional[str] = None, home: Optional[Path | str] = None,
                 protected_names: Optional[Iterable[str]] = None) -> dict[str, Any]:
    """Validate staged products and move them into the official dreams/ tree.

    两条通道：staging 放 ``SYNTHESIS.md`` = 整份（深梦专供）；放
    ``changes.json`` = 增量——以现行综合稿为底应用变更单，再对整份综合稿体检（上限 / 索引区与
    正文对应 / 受保护条目完整），一项不过整单拒收。``protected_names`` = 关卡体检时不可缺失、
    不可降权的条目名；``dreams/pinned.json`` 的 pinned 条目自动并入（空名单 = 无约束）。
    """
    home = Path(home) if home else config.hermes_home()
    date, err = _resolve_date(date)
    if err:
        return {"ok": False, "errors": [err]}
    try:
        return _dream_commit(home, date, protected_names)
    except Exception as exc:
        _log(home, f"dream_commit({date}) failed: {exc!r}")
        return {"ok": False, "errors": [f"dream_commit failed: {exc!r}"]}


def _dream_commit(home: Path, date: str, protected_names: Any = None, *,
                  defer_capacity: bool = False, trial: Optional[Path] = None) -> dict[str, Any]:
    dreams_dir = home / "dreams"
    staging = trial or home / "dreaming" / STAGING_DIRNAME / date
    errors: list[str] = []

    # -- pinned 名单自动载入（合并显式 protected_names）；空名单 = 无约束 ---------
    pinned_names = load_pinned(home)
    protected = {_entry_base_name(str(n)) for n in (protected_names or ())
                 if str(n).strip()} | set(pinned_names)

    if not staging.is_dir():
        return {"ok": False, "errors": [f"staging 目录不存在: {staging}"]}

    # -- 白名单：staging 内清单外文件一律拒收 ---------------------------------
    present = sorted(p.name for p in staging.iterdir())
    unexpected = [name for name in present if name not in STAGING_FILES]
    if unexpected:
        errors.append("清单外文件（白名单拒收）: " + ", ".join(unexpected))

    # -- 关卡按级别验收（常规夜；收口提交不受素材量分级约束）--------------------
    is_consolidate = manifest_path(home, date).is_file()
    level = None if is_consolidate else _gate_level(home, date)

    diary_path = staging / DIARY_FILENAME
    repair_path = staging / REPAIR_FILENAME
    synthesis_path = staging / SYNTHESIS_FILENAME
    changes_path = staging / CHANGES_FILENAME
    reconcile_path = staging / RECONCILE_FILENAME
    incremental = changes_path.is_file()

    # -- 轻梦：只写日记留痕，不写 repair / 综合稿 / 台账 ----------------------
    if level == LEVEL_LIGHT:
        forbidden = [n for n in present if n != DIARY_FILENAME]
        if forbidden:
            errors.append(f"轻梦（素材清淡）只写日记留痕，staging 出现越界产物 {forbidden} "
                          f"→ 拒收（不写 repair 与综合稿）")
        if DIARY_FILENAME not in present:
            errors.append("轻梦缺 diary.md")
        if errors:
            return _commit_fail(home, date, errors)
        # 只搬 diary.md（跳过 repair / SYNTHESIS / 增量校验）
        diary_bytes = diary_path.stat().st_size
        if diary_bytes > DIARY_MAX_BYTES:
            errors.append(f"diary.md 超硬顶: {diary_bytes} B > {DIARY_MAX_BYTES} B")
        diary_head = diary_path.read_text(encoding="utf-8", errors="replace").lstrip()
        if not diary_head.startswith(f"# {date}"):
            errors.append(f"diary.md 标题不合规格：首行应以「# {date}」开头")
        if errors:
            return _commit_fail(home, date, errors)
        dst = dreams_dir / f"{date}.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(diary_path), str(dst))
        _log(home, f"commit date={date} level=light moved=[{dst}]")
        return {"ok": True, "date": date, "moved": [str(dst)], "consolidated": [],
                "mode": "light", "applied_ops": 0, "deep_due": ""}

    # -- 校验 1：diary + repair 齐备；综合稿整份（SYNTHESIS.md，深梦）或增量
    #    （changes.json，常规夜）二选一；旧账维护允许无综合稿变更 ----------------
    if level == LEVEL_MAINTENANCE and synthesis_path.is_file():
        errors.append(f"旧账维护（连续清淡）不重写综合稿，staging 出现整份 {SYNTHESIS_FILENAME} "
                      f"→ 拒收（只跑降权与晋升提名）")
    missing = [name for name in (DIARY_FILENAME, REPAIR_FILENAME)
               if not (staging / name).is_file()]
    if synthesis_path.is_file() and incremental:
        errors.append(f"{SYNTHESIS_FILENAME} 与 {CHANGES_FILENAME} 只能二选一："
                      f"整份（深梦）走 {SYNTHESIS_FILENAME}，增量夜走 {CHANGES_FILENAME}")
    elif not synthesis_path.is_file() and not incremental and level != LEVEL_MAINTENANCE:
        missing.append(f"{SYNTHESIS_FILENAME} 或 {CHANGES_FILENAME}（整份 / 增量二选一）")
    if missing:
        errors.append("三样不齐，缺: " + ", ".join(missing))
    # -- 对账单 reconcile.md 只许新建，目标已存在 → 拒收不覆盖 -----------------
    if reconcile_path.is_file():
        reconcile_target = dreams_dir / RECONCILE_DIRNAME / f"{date}.md"
        if reconcile_target.is_file():
            errors.append(f"对账单 {RECONCILE_FILENAME} 目标已存在（只许新建）: {reconcile_target}")
    if errors:
        return _commit_fail(home, date, errors, incremental=incremental)

    # -- 硬顶 + 标题格式（diary）----------------------------------------------
    diary_bytes = diary_path.stat().st_size
    if diary_bytes > DIARY_MAX_BYTES:
        errors.append(f"diary.md 超硬顶: {diary_bytes} B > {DIARY_MAX_BYTES} B")
    diary_head = diary_path.read_text(encoding="utf-8", errors="replace").lstrip()
    if not diary_head.startswith(f"# {date}"):
        errors.append(f"diary.md 标题不合规格：首行应以「# {date}」开头")

    current_syn = dreams_dir / SYNTHESIS_FILENAME
    order: Optional[dict[str, Any]] = None
    new_text = ""
    if incremental:
        # -- 增量通道：现行综合稿 + 变更单 → 应用 → 整份体检 ------
        new_text, order, inc_errors = _apply_increment(
            home, date, changes_path, protected,
            allow_empty_ops=(level == LEVEL_MAINTENANCE),
        )
        errors.extend(inc_errors)
        synthesis_bytes = len(new_text.encode("utf-8")) if (not inc_errors and new_text) else 0
    elif level == LEVEL_MAINTENANCE:
        # -- 旧账维护且无 changes.json：仅提交 diary + repair，不动 SYNTHESIS.md ---
        synthesis_bytes = 0
    else:
        # -- 整份通道（深梦）：硬顶 + 旧版已归档 -----------------------------------
        synthesis_bytes = synthesis_path.stat().st_size
        if synthesis_bytes > SYNTHESIS_MAX_BYTES:
            errors.append(f"SYNTHESIS.md 超硬顶: {synthesis_bytes} B > {SYNTHESIS_MAX_BYTES} B")
        new_full_text = synthesis_path.read_text(encoding="utf-8", errors="replace")
        if current_syn.is_file():
            old_text = current_syn.read_text(encoding="utf-8", errors="replace")
            old_names = {name for _section, name in parse_synthesis(old_text)["entries"]}
            new_names = {name for _section, name in parse_synthesis(new_full_text)["entries"]}
            removed = sorted(old_names - new_names)
            if removed:
                # 合法退休：被删条目已原样搬进 RETIRED.md 且未标记恢复 → 放行；其它删除照旧拒收
                retired_names = {e["name"] for e in load_retired_entries(home)
                                 if not e.get("restored")}
                illegal = [n for n in removed if n not in retired_names]
                if illegal:
                    errors.append(f"整份 SYNTHESIS.md 删除了旧条目: {illegal} → 拒收"
                                  f"（只有已搬进 RETIRED.md 的合法退休才放行）")

        # 整份稿也必须能作为下一夜的增量基线。
        errors.extend(synthesis_health_errors(new_full_text, protected))

        # -- 校验 3：SYNTHESIS 旧版已归档 -----------------------------------------
        if current_syn.is_file():
            cur_digest = hashlib.sha256(current_syn.read_bytes()).hexdigest()
            archive_dir = dreams_dir / "archive"
            archived = False
            if archive_dir.is_dir():
                for arc in archive_dir.glob("*.md"):
                    try:
                        if hashlib.sha256(arc.read_bytes()).hexdigest() == cur_digest:
                            archived = True
                            break
                    except OSError:
                        continue
            if not archived:
                errors.append("SYNTHESIS 旧版未归档：dreams/archive/ 中找不到与当前 "
                              "SYNTHESIS.md 内容一致的版本")

    # -- 校验 4：repair 只含合法迁移 ------------------------------------------
    errors.extend(_check_repair(home, date, repair_path, dreams_dir))

    # -- 校验可选 DREAM.md（放了就必检、未放不拦旧流程）------------------------
    dream_reflection_path = staging / DREAM_FILENAME
    if dream_reflection_path.is_file():
        errors.extend(_check_dream_reflection(dream_reflection_path))

    # -- 校验可选 commit_meta.json（深梦实质变更标注）--------------------------
    commit_meta_path = staging / COMMIT_META_FILENAME
    commit_meta: Optional[dict[str, Any]] = None
    if commit_meta_path.is_file():
        try:
            loaded_meta = json.loads(commit_meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            errors.append(f"{COMMIT_META_FILENAME} 无法解析为合法 JSON: {exc}")
            loaded_meta = None
        if loaded_meta is not None:
            if not isinstance(loaded_meta, dict):
                errors.append(f"{COMMIT_META_FILENAME} 须是 JSON 对象")
            else:
                sc = loaded_meta.get("substantive_changes")
                if sc is not None and (not isinstance(sc, list) or not all(isinstance(x, str) for x in sc)):
                    errors.append(f"{COMMIT_META_FILENAME} 的 substantive_changes 须是字符串列表")
                else:
                    commit_meta = loaded_meta

    if errors:
        # Only a pure size rejection may enter the opt-in second pass. All other
        # checks (including repair, pinned entries and provenance) remain mandatory.
        if defer_capacity and all(re.fullmatch(
                r"(?:增量应用后综合稿|SYNTHESIS\.md )超硬顶: \d+ B > \d+ B", e) for e in errors):
            return {"ok": False, "date": date, "capacity_only": True, "errors": errors}
        return _commit_fail(home, date, errors, incremental=incremental)

    if incremental and order is not None and order.get("_archive_edits"):
        from . import capacity
        capacity.publish_edits(home, order["_archive_edits"])

    # -- 退休搬移落盘：整份体检过关后才写 RETIRED.md / 摘 retire_state 账 ---------
    # apply_change_order 只把搬移结果暂存在变更单上，没有在这里落盘，就是为了这一道。
    if incremental and order is not None and order.get("_retired_staged"):
        staged = order["_retired_staged"]
        if not write_retired_text(home, str(staged.get("text") or "")):
            errors.append("RETIRED.md 写入失败 → 拒收（综合稿与 staging 均未改）")
        else:
            for moved_name in staged.get("drop_state") or []:
                drop_retire_state_entry(home, str(moved_name))
        if errors:
            return _commit_fail(home, date, errors, incremental=True)

    # -- 搬入正式目录 ----------------------------------------------------------
    move_pairs: list[tuple[Path, Path]] = [
        (diary_path, dreams_dir / f"{date}.md"),
        (repair_path, dreams_dir / "repair" / f"{date}.md"),
    ]
    if incremental:
        assert order is not None
        if order.get("ops"):
            _archive_synthesis_copy(dreams_dir, current_syn, f"{date}-pre-increment")  # 版本只增不毁
            synthesis_path.write_text(new_text, encoding="utf-8")  # 应用后的新版走同一条搬家路
            move_pairs.append((synthesis_path, dreams_dir / SYNTHESIS_FILENAME))
        move_pairs.append((changes_path, dreams_dir / CHANGES_DIRNAME / f"{date}.json"))
    elif level != LEVEL_MAINTENANCE:
        move_pairs.append((synthesis_path, dreams_dir / SYNTHESIS_FILENAME))
    moved: list[str] = []
    for src, dst in move_pairs:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        moved.append(str(dst))
    if reconcile_path.is_file():  # 对账单（可选，只许新建；目标不存在已在上方校验）
        reconcile_target = dreams_dir / RECONCILE_DIRNAME / f"{date}.md"
        reconcile_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(reconcile_path), str(reconcile_target))
        moved.append(str(reconcile_target))

    # -- DREAM.md 落盘与归档（裁定③：覆盖最新 + 另存 dreams/dream/<date>.md + 日记留指针）
    if dream_reflection_path.is_file():
        dream_text = dream_reflection_path.read_text(encoding="utf-8", errors="replace")
        dream_arc = dreams_dir / DREAM_ARCHIVE_DIRNAME / f"{date}.md"
        dream_arc.parent.mkdir(parents=True, exist_ok=True)
        dream_arc.write_text(dream_text, encoding="utf-8")
        dream_latest = dreams_dir / DREAM_FILENAME
        shutil.move(str(dream_reflection_path), str(dream_latest))
        moved.extend([str(dream_latest), str(dream_arc)])
        diary_dst = dreams_dir / f"{date}.md"
        if diary_dst.is_file():
            pointer = f"dreams/{DREAM_ARCHIVE_DIRNAME}/{date}.md"
            cur_diary = diary_dst.read_text(encoding="utf-8", errors="replace")
            if pointer not in cur_diary:
                with diary_dst.open("a", encoding="utf-8") as fh:
                    fh.write(f"\n> 反思归档：`{pointer}`\n")

    # -- 更新 section_state.json（实质变化条目状态）----------------------------
    final_syn_path = dreams_dir / SYNTHESIS_FILENAME
    if (final_syn_path.is_file() and not (order or {}).get("no_change")
            and (incremental or level != LEVEL_MAINTENANCE)):
        final_syn_text = final_syn_path.read_text(encoding="utf-8", errors="replace")
        sec_info = update_section_state(
            home, final_syn_text, date,
            incremental=incremental, order=order, commit_meta=commit_meta,
        )
        if sec_info.get("large_unannotated"):
            diary_dst = dreams_dir / f"{date}.md"
            if diary_dst.is_file():
                notice = (
                    f"\n> [关卡提示] 本次整份提交哈希变化 {sec_info['hash_changed_count']} 条"
                    "但未附 commit_meta.json 实质变更标注，已仅更新基线、不计入变化条目递送。\n"
                )
                with diary_dst.open("a", encoding="utf-8") as fh:
                    fh.write(notice)
    if commit_meta_path.is_file():
        try:
            commit_meta_path.unlink()
        except OSError:
            pass

    _log(home, f"commit date={date} mode={'increment' if incremental else 'full'} moved={moved}")
    consolidated = _mark_consolidated(home, date)  # 收口标记只在搬家成功后落
    if incremental:
        assert order is not None
        state = _state_after_increment(home, date, order)
        applied = len(order.get("ops") or [])
    else:
        state = _state_after_full(home, date, synthesis_bytes)
        applied = 0
    return {"ok": True, "date": date, "moved": moved, "consolidated": consolidated,
            "mode": "increment" if incremental else "full",
            "applied_ops": applied, "deep_due": state["deep_due"]}


def _commit_fail(home: Path, date: str, errors: list[str],
                 incremental: bool = False) -> dict[str, Any]:
    _log(home, f"commit date={date} REJECTED: {errors}")
    result: dict[str, Any] = {"ok": False, "date": date, "errors": errors}
    if incremental:
        result["deep_due"] = _state_after_reject(home, date)["deep_due"]
    return result


def _check_repair(home: Path, date: str, repair_path: Path, dreams_dir: Path) -> list[str]:
    """校验 4：repair 变更只含合法迁移（新增 / 计数+1 / 提名）。
    出现关闭（状态列含关闭类标记）或删除（旧条目号消失）→ 整单拒收。"""
    errors: list[str] = []
    new_text = repair_path.read_text(encoding="utf-8", errors="replace")
    if REPAIR_GRADUATE_SECTION not in new_text:
        errors.append(f"repair.md 缺「{REPAIR_GRADUATE_SECTION}」区（格式要求）")

    prev_ledger = _latest_previous_repair(dreams_dir, date)
    new_rows = _parse_repair_ledger(new_text)
    if new_rows is None:
        errors.append("repair.md 无法解析出「开项」台账表")
        return errors
    new_ids = {rid for rid, _status in new_rows}
    for _rid, status in new_rows:
        low = status.lower()
        if any(marker in status or marker in low for marker in REPAIR_CLOSE_MARKERS):
            errors.append(f"repair.md 出现关闭/结案迁移（条目 #{_rid} 状态={status!r}）→ 拒收")
    if prev_ledger is not None:
        prev_rows = _parse_repair_ledger(prev_ledger.read_text(encoding="utf-8",
                                                              errors="replace"))
        if prev_rows is None:
            errors.append(f"上一份台账 {prev_ledger.name} 无法解析出「开项」表，无法核对")
        else:
            prev_by_id = dict(prev_rows)
            new_by_id = dict(new_rows)
            prev_ids = set(prev_by_id)
            new_ids = set(new_by_id)
            gone = sorted(prev_ids - new_ids)
            if gone:
                errors.append(f"repair.md 删除了旧条目: {gone} → 拒收")
            for rid in sorted(prev_ids & new_ids):
                old_status = prev_by_id[rid]
                new_status = new_by_id[rid]
                if not _repair_transition_allowed(old_status, new_status):
                    errors.append(
                        f"repair.md 条目 #{rid} 非法状态迁移："
                        f"{old_status!r} → {new_status!r}（只允许原样、计数+1、带订正注记的口径重算、"
                        f"提名或被提名条目复发+1）"
                    )
    return errors


def _repair_transition_allowed(old_status: str, new_status: str) -> bool:
    """Return whether one existing ledger status has a legal next state.

    口径：计数 = 发生次数累计，纯「开」即 1 次。状态统一解析为
    ``(kind, count)``，``kind ∈ {"open", "nominated"}``，不再有 open/counted 双轨。
    迁移规则 fail-closed::

        1. 同 kind 且 count_n == count_o             → 原样，放行
        2. 同 kind 且 count_n == count_o + 1         → 合法 +1，放行
        3. 同 kind 且 count 跳变 + 新状态带订正注记   → 口径重算，放行
        4. open → nominated（任意 count）            → 提名，放行
        5. nominated → open 且 count_n == count_o + 1 → 被提名条目复发，放行
        6. 其余一切                                  → 拒收

    订正注记 = 新状态列中文括号「（…）」内含「核正 / 订正 / 口径 / 重算」之一；
    「开 · 模式（五次）」「开（最重）」的括注是说明性的，不放行跳变。
    无法解析的状态词按字面比对（完全相同才放行）。
    """
    old = _repair_status_kind(old_status)
    new = _repair_status_kind(new_status)
    if old is None or new is None:
        return old_status.strip() == new_status.strip()
    if old == new:
        return True                                   # 规则 1：原样
    if old[0] == new[0]:
        # 规则 2 / 3：同 kind，合法 +1 或带订正注记的口径重算
        return new[1] == old[1] + 1 or _repair_has_correction(new_status)
    if new[0] == "nominated":
        return True                                   # 规则 4：提名
    # 走到这里只剩 nominated → open：规则 5，被提名条目复发 +1
    return new[1] == old[1] + 1


def _repair_has_correction(status: str) -> bool:
    """状态列的中文括号里是否带订正注记（核正 / 订正 / 口径 / 重算之一）。"""
    return any(word in paren for paren in _REPAIR_PAREN_RE.findall(status)
               for word in _REPAIR_CORRECTION_WORDS)


def _repair_status_kind(status: str) -> Optional[tuple[str, int]]:
    """Normalize the status language of the mirror ledgers into ``(kind, count)``.

    计数 = 发生次数累计（纯「开」即已发生 1 次）。镜像正本里实际出现过的状态词形：
    「开」「开 · 已复发」「开 · 二次 / 三次 / N 次」「开 · 累计三次」「开 · 当日两次」
    「开 · 模式（五次）」「开（最重）」「开（新）」「已提名毕业」。解析规则：
    - 以「开」开头：有「N 次」（中文或阿拉伯数字）→ ``("open", N)``；
      否则有「已复发」→ ``("open", 2)``；否则 → ``("open", 1)``。
      括注（「最重」「新」「模式」「11-24 升级」）不参与计数。
    - 「已提名毕业」→ ``("nominated", N)``：括注里写了「N 次」就取 N 保留计数，
      没写则按 1（保留计数靠台账写成「已提名毕业（五次）」）。
    - 其它词 → ``None``（迁移时只认字面相同）。
    """
    text = status.replace(" ", "").replace("　", "")
    if text.startswith("已提名毕业"):
        match = _REPAIR_COUNT_RE.search(text)
        return ("nominated", _repair_count(match)) if match else ("nominated", 1)
    if not text.startswith("开"):
        return None
    match = _REPAIR_COUNT_RE.search(text)
    if match:
        return ("open", _repair_count(match))
    if "已复发" in text:
        return ("open", 2)
    return ("open", 1)


def _repair_count(match: "re.Match[str]") -> int:
    token = match.group(1)
    return int(token) if token.isdigit() else _REPAIR_COUNT_WORDS[token]


def _latest_previous_repair(dreams_dir: Path, date: str) -> Optional[Path]:
    repair_dir = dreams_dir / "repair"
    if not repair_dir.is_dir():
        return None
    candidates = []
    for p in repair_dir.glob("*.md"):
        m = _DATE_RE.match(p.stem)
        if m and p.stem < date:
            candidates.append(p)
    return max(candidates, key=lambda p: p.stem) if candidates else None


def _parse_repair_ledger(text: str) -> Optional[list[tuple[int, str]]]:
    """Parse the open-items ledger table into [(entry_id, status)]. Returns
    None when no such table is present (fail-closed).

    台账表 = 表头首列为「#」且含「状态」列的 Markdown 表格。两种版式都认：
    - 11-28 起：表在「## 开项」节下（模板版式）；
    - 11-21…11-27 早期版式：表直接放在一级标题下，没有「## 开项」节
      （无「## 开项」小节时，支持直接放在一级标题下的早期版式表）。
    「## 已关」等其它表（表头没有「状态」列）不会被误认。
    """
    if text.strip() == EMPTY_REPAIR:
        return []
    for table in _markdown_tables(text):
        header = [c.strip() for c in table[0].strip("|").split("|")]
        if not header or header[0] != "#" or "状态" not in header:
            continue
        status_col = header.index("状态")
        rows: list[tuple[int, str]] = []
        for line in table[1:]:
            cells = [c.strip() for c in line.strip("|").split("|")]
            first = cells[0].replace("**", "").strip() if cells else ""
            if not re.fullmatch(r"\d+", first):
                continue  # header/separator rows
            if len(cells) > status_col:
                rows.append((int(first), cells[status_col].replace("**", "").strip()))
        if rows:
            return rows
    return None


def _markdown_tables(text: str) -> list[list[str]]:
    """Split markdown text into contiguous table blocks, each a list of row lines."""
    tables: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            current.append(s)
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def parse_synthesis(text: str) -> dict[str, Any]:
    """Parse the structural skeleton of a SYNTHESIS document.

    Returns ``{"index": [(name, pointer)], "entries": [(section, name)]}``:
    - entry = one ``### `` heading (条目名 = heading text, pinned 标记 ``📌pinned`` 剥除),
      ``section`` = the enclosing ``## `` heading text (``""`` when the entry precedes
      every ``## ``);
    - index = the ``- **<条目名>** — <指针>`` lines inside the ``## 索引`` section
      (heading matched exactly, pinned 标记剥除), in order. Old documents without the
      index → ``[]``.
    """
    index: list[tuple[str, str]] = []
    entries: list[tuple[str, str]] = []
    section = ""
    in_index = False
    for line in text.splitlines():
        m2 = _H2_RE.match(line)
        if m2:
            section = m2.group(1)
            in_index = section == SYNTHESIS_INDEX_TITLE
            continue
        m3 = _H3_RE.match(line)
        if m3:
            in_index = False
            entries.append((section, _entry_base_name(m3.group(1))))
            continue
        if in_index:
            m = _INDEX_ITEM_RE.match(line)
            if m:
                index.append((_entry_base_name(m.group(1)), m.group(2)))
    return {"index": index, "entries": entries}


# ---------------------------------------------------------------------------
# 综合稿增量编辑 + 深梦兜底
# ---------------------------------------------------------------------------

def _validate_change_order(order: Any, date: str, *, allow_empty_ops: bool = False) -> list[str]:
    """变更单 schema 校验：{date, ops:[...]}，每条 op ∈ {add, modify, demote, retire, restore}，
    带理由与出处。**没有删除操作**：demote 只标记不移除，retire 是原样搬进 RETIRED.md 的搬移。"""
    if not isinstance(order, dict):
        return [f"{CHANGES_FILENAME} 须是 JSON 对象 {{{{date, ops}}}}"]
    errors: list[str] = []
    if str(order.get("date") or "") != date:
        errors.append(f"变更单 date 与提交日不符：{order.get('date')!r} ≠ {date!r}")
    ops = order.get("ops")
    if not isinstance(ops, list) or (not ops and not allow_empty_ops):
        return errors + ["变更单 ops 须是非空数组"]
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            errors.append(f"ops[{i}] 须是对象")
            continue
        kind = str(op.get("op") or "")
        if kind not in CHANGES_OPS:
            errors.append(f"ops[{i}] 不认识的 op {kind!r}"
                          f"（只认 add / modify / demote / retire / restore；没有删除操作）")
            continue
        for field in CHANGES_OP_FIELDS[kind]:
            if not str(op.get(field) or "").strip():
                errors.append(f"ops[{i}] {kind} 缺 {field}（每条变更须带理由与出处）")
    return errors


def _op_bytes(op: dict[str, Any]) -> int:
    """一条变更引入的新文本字节数（深梦「字节占比」口径的累计单位）。"""
    return len(str(op.get("body") or op.get("new") or op.get("reason") or "").encode("utf-8"))


def _synthesis_spans(lines: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Line-level skeleton: ``sections`` [{title, start, end}] / ``entries`` [{section, name,
    start, end}] (end = next ``##``/``###`` heading or EOF; exclusive)."""
    sections: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    title, start = "", -1
    i, n = 0, len(lines)
    while i < n:
        m2 = _H2_RE.match(lines[i])
        if m2:
            if start >= 0:
                sections.append({"title": title, "start": start, "end": i})
            title, start = m2.group(1), i
            i += 1
            continue
        m3 = _H3_RE.match(lines[i])
        if m3:
            j = i + 1
            while j < n and not (_H2_RE.match(lines[j]) or _H3_RE.match(lines[j])):
                j += 1
            entries.append({"section": title, "name": _entry_base_name(m3.group(1)),
                            "start": i, "end": j})
            i = j
            continue
        i += 1
    if start >= 0:
        sections.append({"title": title, "start": start, "end": n})
    return {"sections": sections, "entries": entries}


def _index_items(lines: list[str]) -> list[tuple[int, str, str]]:
    """[(line_no, name, pointer)] for the items of the ``## 索引`` section."""
    out: list[tuple[int, str, str]] = []
    in_index = False
    for i, line in enumerate(lines):
        if _H2_RE.match(line):
            in_index = line.rstrip() == SYNTHESIS_INDEX_HEADING
            continue
        if _H3_RE.match(line):
            in_index = False
            continue
        if in_index:
            m = _INDEX_ITEM_RE.match(line)
            if m:
                out.append((i, _entry_base_name(m.group(1)), m.group(2)))
    return out


def _ensure_index(lines: list[str]) -> list[str]:
    """Old document without a ``## 索引`` section: derive the index mechanically from the
    body ``###`` headings (pointer = section) and insert it before the first ``##`` section.
    No content is rewritten — only the structural index block is added."""
    if any(line.rstrip() == SYNTHESIS_INDEX_HEADING for line in lines):
        return lines
    block = [SYNTHESIS_INDEX_HEADING]
    block += [f"- **{e['name']}** — {e['section']}" for e in _synthesis_spans(lines)["entries"]]
    block += ["", "---", ""]
    first_h2 = next((i for i, line in enumerate(lines) if _H2_RE.match(line)), len(lines))
    if first_h2 == len(lines) and lines and lines[-1] != "":
        block = [""] + block
    return lines[:first_h2] + block + lines[first_h2:]


def _entry_body_lines(lines: list[str], entry: dict[str, Any]) -> list[str]:
    """条目标题与下一标题之间的正文行（原样；尾部用于分隔的空行不算正文）。"""
    body = list(lines[entry["start"] + 1:entry["end"]])
    while body and not body[-1].strip():
        body.pop()
    return body


def _insert_entry(lines: list[str], name: str, section: str, body_lines: list[str]) -> list[str]:
    """把 ``### name`` + 正文插到 ``section`` 节末尾，并在索引区按现有规则补一行。"""
    sec = next((s for s in _synthesis_spans(lines)["sections"] if s["title"] == section), None)
    if sec is None:
        return lines
    pos = sec["end"]
    while pos > sec["start"] + 1 and lines[pos - 1].strip() == "":
        pos -= 1
    lines[pos:pos] = ["", f"### {name}", *body_lines]
    items = _index_items(lines)
    same_section = [item for item in items
                    if item[2].lstrip(DEMOTE_MARK).startswith(section)]
    at = (same_section[-1][0] + 1 if same_section else
          (items[-1][0] + 1 if items else next(
              i for i, line in enumerate(lines) if line.rstrip() == SYNTHESIS_INDEX_HEADING) + 1))
    lines.insert(at, f"- **{name}** — {section}")
    return lines


def _retire_move_ctx(home: Optional[Path | str]) -> dict[str, Any]:
    """搬移（retire / restore）在一张变更单里的暂存区：写完所有 op 才落盘。"""
    return {
        "home": Path(home) if home else None,
        "retired_text": load_retired_text(home) if home else "",
        "moved": False,
        "drop_state": set(),
    }


def _apply_op(lines: list[str], op: dict[str, Any], date: str, idx: int,
              ctx: Optional[dict[str, Any]] = None) -> tuple[list[str], list[str]]:
    kind = op["op"]
    section = str(op.get("section") or "").strip()
    name = str(op["name"]).strip()
    tag = f"ops[{idx}] {kind}"

    def find_entry() -> Optional[dict[str, Any]]:
        return next((e for e in _synthesis_spans(lines)["entries"]
                     if e["name"] == name and e["section"] == section), None)

    if kind == "add":
        if section == SYNTHESIS_INDEX_TITLE:
            return lines, [f"{tag}：不许往索引区本节加条目"]
        sec = next((s for s in _synthesis_spans(lines)["sections"] if s["title"] == section), None)
        if sec is None:
            return lines, [f"{tag}：找不到节 {section!r}"]
        if any(e["name"] == name for e in _synthesis_spans(lines)["entries"]):
            return lines, [f"{tag}：条目 {name!r} 已存在"]
        lines = _insert_entry(lines, name, section,
                              str(op["body"]).rstrip("\n").split("\n"))
        return lines, []

    if kind == "retire":
        if ctx is None or ctx.get("home") is None:
            return lines, [f"{tag}：退休搬移需要 HERMES_HOME（才能写 dreams/RETIRED.md）"]
        entry = find_entry()
        if entry is None:
            return lines, [f"{tag}：{section!r} 下找不到条目 {name!r}"]
        body_lines = _entry_body_lines(lines, entry)
        if not body_lines:
            return lines, [f"{tag}：条目 {name!r} 正文为空，拒绝搬移"]
        rec = (load_retire_state(ctx["home"]).get("entries") or {}).get(name) or {}
        keywords = [str(k) for k in (rec.get("keywords") or []) if str(k).strip()]
        if not keywords:
            keywords = extract_keywords(name, "\n".join(body_lines))
        streak = int(rec.get("zero_streak") or 0)
        retired_on = f"{date}（连续 {streak} 晚零命中）" if streak else date
        ctx["retired_text"] = upsert_retired(ctx["retired_text"], {
            "name": name,
            "section": section,
            "retired_on": retired_on,
            "keywords": keywords,
            "last_hit": str(rec.get("last_hit") or ""),
            "body_lines": body_lines,
        })
        ctx["moved"] = True
        ctx["drop_state"].add(name)
        # 从综合稿删除该 ### 段，再删对应索引行
        del lines[entry["start"]:entry["end"]]
        items = _index_items(lines)
        hit = next((item for item in items if item[1] == name), None)
        if hit is None:
            return lines, [f"{tag}：条目 {name!r} 在索引区没有对应行（索引与正文不 1:1）"]
        del lines[hit[0]]
        return lines, []

    if kind == "restore":
        if ctx is None or ctx.get("home") is None:
            return lines, [f"{tag}：恢复搬移需要 HERMES_HOME（才能读 dreams/RETIRED.md）"]
        doc = next((e for e in parse_retired(ctx["retired_text"]) if e["name"] == name), None)
        if doc is None:
            return lines, [f"{tag}：RETIRED.md 里没有条目 {name!r}"]
        if doc.get("restored"):
            return lines, [f"{tag}：条目 {name!r} 已标记恢复，不重复搬回"]
        target = str(doc.get("section") or "").strip()
        if section and target and section != target:
            return lines, [f"{tag}：{name!r} 的原节是 {target!r}，与 op 里的 {section!r} 不符"]
        target = target or section
        if not target:
            return lines, [f"{tag}：{name!r} 的 RETIRED.md 元信息里没有「原节」，无法搬回"]
        if any(e["name"] == name for e in _synthesis_spans(lines)["entries"]):
            return lines, [f"{tag}：条目 {name!r} 已在综合稿里，不重复搬回"]
        if not any(s["title"] == target for s in _synthesis_spans(lines)["sections"]):
            return lines, [f"{tag}：原节 {target!r} 在综合稿里不存在 → 拒收（不许自己造节）"]
        body_lines = [ln for ln in str(doc.get("body") or "").split("\n")]
        if not body_lines:
            return lines, [f"{tag}：{name!r} 在 RETIRED.md 里没有正文，无法搬回"]
        lines = _insert_entry(lines, name, target, body_lines)
        ctx["retired_text"] = remove_retired(ctx["retired_text"], name)
        ctx["moved"] = True
        ctx["drop_state"].add(name)
        return lines, []

    entry = find_entry()
    if entry is None:
        return lines, [f"{tag}：{section!r} 下找不到条目 {name!r}"]
    if kind == "modify":
        body = "\n".join(lines[entry["start"] + 1:entry["end"]])
        if str(op["old"]) not in body:
            return lines, [f"{tag}：条目 {name!r} 的 old 与现行正文对不上"]
        lines[entry["start"] + 1:entry["end"]] = body.replace(
            str(op["old"]), str(op["new"]), 1).split("\n")
        return lines, []

    # demote：只标记，不移除——正文追加一行降权注记，索引指针前加〔已降权〕
    items = _index_items(lines)
    hit = next((item for item in items if item[1] == name), None)
    if hit is None:
        return lines, [f"{tag}：索引区里没有条目 {name!r}"]
    if hit[2].startswith(DEMOTE_MARK):
        return lines, [f"{tag}：条目 {name!r} 已降权，不重复降"]
    pos = entry["end"]
    while pos > entry["start"] + 1 and lines[pos - 1].strip() == "":
        pos -= 1
    lines.insert(pos, f"> 已降权（{date}）：{op['reason']}")
    items = _index_items(lines)  # 行号因插入变了，重取
    at = next(i for i, n, _p in items if n == name)
    lines[at] = f"- **{name}** — {DEMOTE_MARK}{hit[2]}"
    return lines, []


def apply_change_order(text: str, order: dict[str, Any], date: str,
                       *, home: Optional[Path | str] = None) -> tuple[str, list[str]]:
    """Apply one validated change order to a SYNTHESIS document. Returns ``(new_text,
    errors)``; on any error the whole order is rejected (caller must keep the old text).

    带 ``home`` 时 retire / restore 的 RETIRED.md 改动先暂存到
    ``order["_retired_staged"]``，由 ``dream_commit`` 在整份体检过关后统一落盘——
    这样体检失败时 RETIRED.md 不会被半途改掉。
    """
    lines = _ensure_index(text.split("\n"))
    errors: list[str] = []
    ctx = _retire_move_ctx(home) if any(
        str(op.get("op") or "") in ("retire", "restore")
        for op in (order.get("ops") or []) if isinstance(op, dict)) else None
    for idx, op in enumerate(order.get("ops") or [], 1):
        lines, errs = _apply_op(lines, op, date, idx, ctx=ctx)
        errors.extend(errs)
    if not errors and ctx is not None and ctx["moved"]:
        order["_retired_staged"] = {"text": ctx["retired_text"],
                                    "drop_state": sorted(ctx["drop_state"])}
    return "\n".join(lines), errors


def _entry_base_name(name: str) -> str:
    """条目名去掉 pinned 标记（``### 名字 📌pinned`` → ``名字``），供名单比对。"""
    return str(name or "").replace(PINNED_MARK, "").strip()


def pinned_path(home: Path) -> Path:
    return Path(home) / "dreams" / PINNED_FILENAME


def load_pinned(home: Path) -> list[str]:
    """读 ``dreams/pinned.json`` 的 pinned 条目名列表；缺失/空/损坏 → ``[]``（无约束）。

    名单当前为空（本单不填充）：条目由做梦提名、用户确认后才入列。"""
    raw = _load_json(pinned_path(home), None, home)
    if not isinstance(raw, dict):
        return []
    entries = raw.get("entries")
    if not isinstance(entries, list):
        return []
    return [_entry_base_name(str(e.get("name")))
            for e in entries
            if isinstance(e, dict) and str(e.get("name") or "").strip()]


def _protected_missing_demoted_errors(text: str,
                                      protected_names: Iterable[str]) -> list[str]:
    """受保护（pinned）条目完整性：名单里每条在正文存在且未降权。返回空 = 通过。"""
    parsed = parse_synthesis(text)
    ent = {_entry_base_name(n) for _s, n in parsed["entries"]}
    demoted = {_entry_base_name(n) for n, pointer in parsed["index"]
               if pointer.startswith(DEMOTE_MARK)}
    errors: list[str] = []
    for name in {_entry_base_name(str(n)) for n in (protected_names or ())
                 if str(n).strip()}:
        if name not in ent:
            errors.append(f"受保护条目缺失: {name!r}")
        elif name in demoted:
            errors.append(f"受保护条目被降权: {name!r}")
    return errors


def synthesis_health_errors(text: str, protected_names: Iterable[str] = ()) -> list[str]:
    """整份综合稿体检（增量应用后）：上限 / 结构（索引区存在且与正文一一对应）/
    受保护条目完整（不缺失、未降权）。返回空列表 = 通过。"""
    errors: list[str] = []
    size = len(text.encode("utf-8"))
    if size > SYNTHESIS_MAX_BYTES:
        errors.append(f"增量应用后综合稿超硬顶: {size} B > {SYNTHESIS_MAX_BYTES} B")
    index_count = sum(line.rstrip() == SYNTHESIS_INDEX_HEADING for line in text.splitlines())
    if index_count > 1:
        errors.append("综合稿索引区重复")
    if not index_count:
        errors.append(f"增量应用后综合稿缺索引区（没有 {SYNTHESIS_INDEX_HEADING} 节）")
    parsed = parse_synthesis(text)
    idx = [name for name, _p in parsed["index"]]
    ent = [name for _s, name in parsed["entries"]]
    dup = sorted({n for n in idx if idx.count(n) > 1} | {n for n in ent if ent.count(n) > 1})
    if dup:
        errors.append(f"索引或正文条目重名: {dup}")
    missing = [n for n in ent if n not in idx]
    extra = [n for n in idx if n not in ent]
    if missing or extra:
        errors.append(f"索引区与正文不对应：索引缺 {missing}，索引多出 {extra}")
    errors.extend(_protected_missing_demoted_errors(text, protected_names))
    return errors


SOURCE_KINDS = ("statement", "quote", "inference", "unknown")


def _source_errors(home: Path, ops: list) -> list[str]:
    """Legacy free-text sources remain readable. Explicit pointers must resolve."""
    resolver = search.RawSearch(home)
    for i, op in enumerate(ops, 1):
        if "valid_until" in op:
            try:
                expiry = datetime.date.fromisoformat(op["valid_until"])
                if expiry.isoformat() != op["valid_until"]:
                    raise ValueError
            except (TypeError, ValueError):
                return [f"ops[{i}] 有效期须为 YYYY-MM-DD"]
        if "source_ref" not in op and "source_kind" not in op:
            continue
        ref = op.get("source_ref")
        kind = op.get("source_kind", "unknown")
        if not isinstance(ref, str) or kind not in SOURCE_KINDS:
            return [f"ops[{i}] 来源字段无效"]
        match = resolver.trace(ref)
        if not match["ok"] or (kind == "statement" and match["field"] != "user"):
            return [f"ops[{i}] 来源缺失或说话人不匹配"]
    return []


def _apply_increment(home: Path, date: str, changes_path: Path,
                     protected_names: Any,
                     *, allow_empty_ops: bool = False) -> tuple[str, Optional[dict[str, Any]], list[str]]:
    """增量通道的校验：通道合法 → 变更单合法 → 应用 → 体检。任何一步不过返回错误列表
    （``new_text`` 为空串，现行综合稿不动）。"""
    order = _load_json(changes_path, None, home)
    if isinstance(order, dict) and any(k.startswith("_") for k in order):
        return "", None, ["变更单不得包含内部暂存字段"]
    if isinstance(order, dict) and "no_change" in order:
        if order.get("no_change") is not True or order != {"date": date, "ops": [], "no_change": True}:
            return "", None, ["本日无变更须日期一致、ops 为空且无额外字段"]
        current = home / "dreams" / SYNTHESIS_FILENAME
        baseline = home / "dreaming" / DREAM_INPUT_DIRNAME / f"{date}.synthesis.sha256"
        if not baseline.is_file() or not current.is_file():
            return "", None, ["无变更缺少备料基线或现行综合稿"]
        if dream_mode(home, date)["mode"] == "full":
            return "", None, ["深梦不能用无变更跳过整份提交"]
        content = current.read_bytes()
        if hashlib.sha256(content).hexdigest() != baseline.read_text(encoding="ascii"):
            return "", None, ["备料后综合稿已变化，拒绝无变更提交"]
        return "", order, synthesis_health_errors(content.decode("utf-8"), protected_names or ())
    errors = _validate_change_order(order, date, allow_empty_ops=allow_empty_ops)
    if errors or not isinstance(order, dict):
        return "", None, errors
    errors = _source_errors(home, order["ops"])
    if errors:
        return "", None, errors
    if allow_empty_ops and not (order.get("ops") or []):
        return "", order, []
    current = home / "dreams" / SYNTHESIS_FILENAME
    if not current.is_file():
        return "", None, [f"无现行综合稿：首版须走整份提交（staging 放 {SYNTHESIS_FILENAME}）"]
    mode = dream_mode(home, date)
    if mode["mode"] == "full":
        return "", None, [f"今晚须走整份（深梦：{mode['reason']}），不收 {CHANGES_FILENAME}"]
    from . import capacity
    baseline = current.read_text(encoding="utf-8")
    try:
        transformed, planned = capacity.plan_edits(home, baseline, order)
    except (ValueError, OSError, AttributeError, TypeError, KeyError):
        return "", None, ["归档正文或变更无法核实，请复核"]
    new_text, errors = apply_change_order(baseline, transformed, date, home=home)
    if "_retired_staged" in transformed:
        order["_retired_staged"] = transformed["_retired_staged"]
    if planned:
        order["_archive_edits"] = planned
    if errors:
        return "", None, errors
    return new_text, order, synthesis_health_errors(new_text, protected_names or ())


def _archive_synthesis_copy(dreams_dir: Path, current: Path, stem: str) -> None:
    """Copy the current SYNTHESIS into ``archive/<stem>.md`` before an incremental commit
    replaces it (版本只增不毁). Same content already archived → no new copy; the target
    exists with different content → ``-2``, ``-3``… never overwrite."""
    data = current.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    archive_dir = dreams_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    for arc in archive_dir.glob("*.md"):
        try:
            if hashlib.sha256(arc.read_bytes()).hexdigest() == digest:
                return
        except OSError:
            continue
    target, n = archive_dir / f"SYNTHESIS-{stem}.md", 2
    while target.exists():
        target = archive_dir / f"SYNTHESIS-{stem}-{n}.md"
        n += 1
    target.write_bytes(data)


# -- 深梦触发状态机 -------------------------------------------------------------

def synthesis_state_path(home: Path) -> Path:
    return Path(home) / "dreams" / SYNTHESIS_STATE_FILENAME


def _empty_state() -> dict[str, Any]:
    return {"last_full_date": "", "last_full_bytes": 0, "ops_since_full": 0,
            "bytes_since_full": 0, "reject_streak": 0, "deep_due": ""}


def load_synthesis_state(home: Path) -> dict[str, Any]:
    """``dreams/synthesis_state.json``; missing/unreadable → defaults. When no full commit
    has been recorded yet but a SYNTHESIS already exists, its mtime date and size stand in
    for ``last_full_date`` / ``last_full_bytes`` (derived, not persisted)."""
    state = _empty_state()
    raw = _load_json(synthesis_state_path(home), {}, home)
    if isinstance(raw, dict):
        state.update({k: raw[k] for k in state if k in raw})
    if not state["last_full_date"]:
        syn = Path(home) / "dreams" / SYNTHESIS_FILENAME
        if syn.is_file():
            try:
                mtime = syn.stat().st_mtime
                state["last_full_date"] = datetime.date.fromtimestamp(mtime).isoformat()
                state["last_full_bytes"] = syn.stat().st_size
            except OSError:
                pass
    return state


def _write_synthesis_state(home: Path, state: dict[str, Any]) -> None:
    path = synthesis_state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)  # 原子落盘


def _deep_reason(state: dict[str, Any], date: str) -> str:
    """定量 + 定期两口径（异常口径 ``deep_due`` 已由拒收路径落状态）。空串 = 不触发。"""
    n = int(state.get("ops_since_full") or 0)
    if n >= DEEP_DREAM_OPS_THRESHOLD:
        return f"定量：自上次整份以来累计变更 {n} 条 ≥ {DEEP_DREAM_OPS_THRESHOLD} 条"
    base = int(state.get("last_full_bytes") or 0)
    b = int(state.get("bytes_since_full") or 0)
    if base and b / base >= DEEP_DREAM_BYTES_RATIO:
        return (f"定量：累计新增 {b} B，占上次整份 {base} B 的 "
                f"{b / base:.0%} ≥ {DEEP_DREAM_BYTES_RATIO:.0%}")
    last = str(state.get("last_full_date") or "")
    if last:
        try:
            days = (datetime.date.fromisoformat(date) - datetime.date.fromisoformat(last)).days
        except ValueError:
            days = 0
        if days >= DEEP_DREAM_MAX_DAYS:
            return f"定期：距上次整份 {days} 天 ≥ {DEEP_DREAM_MAX_DAYS} 天"
    return ""


def dream_mode(home: Optional[Path | str] = None, date: Optional[str] = None) -> dict[str, str]:
    """今晚综合稿走哪条通道（只读，不写状态）：``{"mode": "full"|"increment", "reason": str}``。
    full = 整份（深梦）：首版 / 已标记深梦 / 定量或定期口径到阈值；increment = 常规夜走变更单。"""
    home = Path(home) if home else config.hermes_home()
    date, err = _resolve_date(date)
    if err:
        return {"mode": "full", "reason": err}
    if not (home / "dreams" / SYNTHESIS_FILENAME).is_file():
        return {"mode": "full", "reason": "首版：无现行综合稿"}
    state = load_synthesis_state(home)
    if state["deep_due"]:
        return {"mode": "full", "reason": state["deep_due"]}
    reason = _deep_reason(state, date)
    return {"mode": "full" if reason else "increment", "reason": reason}


def _mode_line(home: Path, date: str, level: Optional[str] = None) -> str:
    if level == LEVEL_LIGHT:
        return ("- 综合稿通道：**轻梦不写综合稿**——只写 `diary.md`，"
                "不写 `repair.md` / `SYNTHESIS.md` / `changes.json`")
    if level == LEVEL_MAINTENANCE:
        return ("- 综合稿通道：**旧账维护（增量）**——写 `changes.json`（仅 `demote` 降权 + `add` 晋升提名），"
                "不写整份 `SYNTHESIS.md`")
    mode = dream_mode(home, date)
    if mode["mode"] == "full":
        return f"- 综合稿通道：**整份（深梦：{mode['reason']}）**——写 `{SYNTHESIS_FILENAME}` 到暂存区，不写 {CHANGES_FILENAME}"
    return (f"- 综合稿通道：**增量**——写 `{CHANGES_FILENAME}`（变更单）到暂存区，"
            f"不写 `{SYNTHESIS_FILENAME}`")


def _state_after_full(home: Path, date: str, new_bytes: int) -> dict[str, Any]:
    """整份提交成功：计数清零，深梦标记解除。"""
    state = _empty_state()
    state.update({"last_full_date": date, "last_full_bytes": new_bytes})
    _write_synthesis_state(home, state)
    return state


def _state_after_increment(home: Path, date: str, order: dict[str, Any]) -> dict[str, Any]:
    """增量提交成功：累计条数与字节，拒收连数清零；定量 / 定期口径到阈值 → 落深梦标记
    （下一晚转深梦）。"""
    state = load_synthesis_state(home)
    ops = order.get("ops") or []
    state["ops_since_full"] = int(state["ops_since_full"]) + len(ops)
    state["bytes_since_full"] = int(state["bytes_since_full"]) + sum(_op_bytes(op) for op in ops)
    state["reject_streak"] = 0
    state["deep_due"] = _deep_reason(state, date)
    _write_synthesis_state(home, state)
    return state


def _state_after_reject(home: Path, date: str) -> dict[str, Any]:
    """增量夜被关卡拒收：连数 +1；连续 ≥ DEEP_DREAM_REJECT_STREAK 次 → 落深梦标记。"""
    state = load_synthesis_state(home)
    state["reject_streak"] = int(state["reject_streak"]) + 1
    if state["reject_streak"] >= DEEP_DREAM_REJECT_STREAK:
        state["deep_due"] = f"异常：关卡连续拒收 {state['reject_streak']} 次"
    _write_synthesis_state(home, state)
    return state


# ---------------------------------------------------------------------------
# chapter mode：每台机器每晚只写自己的一章
# ---------------------------------------------------------------------------

def chapters_dir(home: Path) -> Path:
    return Path(home) / "dreams" / CHAPTERS_DIRNAME


def chapter_path(home: Path, date: str, machine: str) -> Path:
    return chapters_dir(home) / f"{date}-{machine}.md"


def consolidated_path(home: Path) -> Path:
    return chapters_dir(home) / CONSOLIDATED_FILENAME


def manifest_path(home: Path, date: str) -> Path:
    return chapters_dir(home) / f"{MANIFEST_PREFIX}{date}.json"


def consolidate_input_path(home: Path, date: str) -> Path:
    return Path(home) / "dreaming" / DREAM_INPUT_DIRNAME / f"{date}{CONSOLIDATE_SUFFIX}.md"


def commit_chapter(date: Optional[str] = None, machine: Optional[str] = None,
                   home: Optional[Path | str] = None) -> dict[str, Any]:
    """Validate the one staged chapter and move it into ``dreams/chapters/``.

    只校验章节：staging 内只许有 ``chapter.md``（清单外文件即拒收）、≤4KB、首行是
    Markdown 标题且含日期与机名（默认 ``beta`` / ``alpha``，配置键 ``machines`` 可改，
    大小写不敏感）。机名从首行
    取；传了 ``machine`` 则首行必须含它（钉死本机单写者）。**绝不碰 repair 与
    SYNTHESIS**。目标已存在且内容不同 → 拒收不覆盖（版本只增不毁）。"""
    home = Path(home) if home else config.hermes_home()
    date, err = _resolve_date(date)
    if err:
        return {"ok": False, "errors": [err]}
    try:
        return _commit_chapter(home, date, machine)
    except Exception as exc:
        _log(home, f"commit_chapter({date}) failed: {exc!r}")
        return {"ok": False, "errors": [f"commit_chapter failed: {exc!r}"]}


def _commit_chapter(home: Path, date: str, machine: Optional[str]) -> dict[str, Any]:
    staging = home / "dreaming" / STAGING_DIRNAME / date
    if not staging.is_dir():
        return {"ok": False, "date": date, "errors": [f"staging 目录不存在: {staging}"]}

    # -- 白名单：章节模式只收 chapter.md ----------------------------------------
    errors: list[str] = []
    unexpected = sorted(p.name for p in staging.iterdir() if p.name != CHAPTER_FILENAME)
    if unexpected:
        errors.append("清单外文件（章节模式只收 chapter.md）: " + ", ".join(unexpected))
    chapter = staging / CHAPTER_FILENAME
    if not chapter.is_file():
        errors.append(f"缺 {CHAPTER_FILENAME}")
    if errors:
        return _commit_fail(home, date, errors)

    # -- 硬顶 + 首行标题 --------------------------------------------------------
    mnames = machine_names(home)
    size = chapter.stat().st_size
    if size > CHAPTER_MAX_BYTES:
        errors.append(f"chapter.md 超硬顶: {size} B > {CHAPTER_MAX_BYTES} B")
    text = chapter.read_text(encoding="utf-8", errors="replace")
    head = text.splitlines()[0] if text.splitlines() else ""
    if not head.startswith("#"):
        errors.append(f"chapter.md 首行须是 Markdown 标题（# …），现为 {head!r}")
    if date not in head:
        errors.append(f"chapter.md 首行标题缺日期 {date}：{head!r}")
    found = [m for m in mnames if m in head.lower()]
    if machine is None:
        if len(found) != 1:
            errors.append(f"chapter.md 首行标题须含且只含一个机名 {mnames}，现为 {found}：{head!r}")
        else:
            machine = found[0]
    elif machine not in mnames:
        errors.append(f"未知机名 {machine!r}，只认 {mnames}")
    elif machine not in found:
        errors.append(f"chapter.md 首行标题未含本机名 {machine!r}：{head!r}")
    if errors:
        return _commit_fail(home, date, errors)

    # -- 搬入 chapters/（目标已存在：同内容幂等，不同内容拒收）-------------------
    assert machine is not None
    target = chapter_path(home, date, machine)
    if target.is_file() and target.read_bytes() != chapter.read_bytes():
        return _commit_fail(home, date, [f"目标已存在且内容不同（章节单写者，不覆盖）: {target}"])
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(chapter), str(target))
    _log(home, f"commit_chapter date={date} machine={machine} bytes={size} moved={target}")
    return {"ok": True, "date": date, "machine": machine, "moved": [str(target)]}


# ---------------------------------------------------------------------------
# consolidate：由主收口节点调用，两台章节 → 一份台账与综合
# ---------------------------------------------------------------------------

def _load_json(path: Path, default: Any, home: Optional[Path] = None) -> Any:
    """Tolerant JSON read: missing → default; unreadable → default + dev.log."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        if home is not None:
            _log(home, f"{path.name} unreadable, treating as default: {exc!r}")
        return default


def load_consolidated(home: Path) -> dict[str, dict[str, Any]]:
    """``{date: {"machines": [...], "missing": [...], "consolidated_at": ...}}``."""
    raw = _load_json(consolidated_path(home), {}, home)
    return raw if isinstance(raw, dict) else {}


def dream_consolidate(date: Optional[str] = None, home: Optional[Path | str] = None) -> dict[str, Any]:
    """Deterministic备料 for the consolidate (收口) session of ``date``.

    输入 = ``dreams/chapters/<date>-<机名>.md`` 两台章节；**缺一台用现有的**，manifest
    记缺口；已记入 ``consolidated.json`` 的章节不再折入（补收口时只折新到的那台）。
    产出：备料包 ``dreaming/dream_input/<date>-consolidate.md``（待折章节全文 + 两边
    journal 当日条目 + 路径表）与 ``dreams/chapters/manifest-<date>.json``。收口会话据
    此写三样到 staging，再走 ``dream_commit`` 校验搬入；搬家成功后 ``dream_commit`` 才把
    manifest 里的章节记入 ``consolidated.json``（失败不标记，章节不丢）。
    两台都没章节 / 现有章节均已收口 → ``ok: False``，不写备料包。"""
    home = Path(home) if home else config.hermes_home()
    date, err = _resolve_date(date)
    if err:
        return {"ok": False, "errors": [err]}
    try:
        return _dream_consolidate(home, date)
    except Exception as exc:
        _log(home, f"dream_consolidate({date}) failed: {exc!r}")
        return {"ok": False, "errors": [f"dream_consolidate failed: {exc!r}"]}


def _dream_consolidate(home: Path, date: str) -> dict[str, Any]:
    mnames = machine_names(home)
    found = {m: chapter_path(home, date, m) for m in mnames
             if chapter_path(home, date, m).is_file()}
    if not found:
        return {"ok": False, "date": date,
                "errors": [f"{date} 各机器均无章节（{chapters_dir(home)}）"]}
    done = load_consolidated(home).get(date, {}).get("machines", [])
    fold = [m for m in mnames if m in found and m not in done]
    missing = [m for m in mnames if m not in found]
    if not fold:
        return {"ok": False, "date": date,
                "errors": [f"{date} 现有章节均已收口（{sorted(found)}），无可折入"]}

    # -- 当日通气：两边 journal 里落在 date 的条目（机械 session_end 不列）---------
    journal = Journal(home)
    journal_sections: list[tuple[str, list[str]]] = []
    for label, filename in (("本机 journal.jsonl", "journal.jsonl"),
                           (f"对方 {PEER_JOURNAL_FILENAME}", PEER_JOURNAL_FILENAME)):
        lines = [f"- [{display_ts(e.get('ts'))}] {e.get('type')}: {e.get('text')}"
                 for _i, e in journal.read_entries(filename)
                 if e.get("type") != "session_end" and _local_date(str(e.get("ts") or "")) == date]
        journal_sections.append((label, lines))

    # -- 晋升提名参考（记事 → 综合稿；只读计算）--------------------------------
    cfg, _ = config.load_config(home)
    puc = promote_use_count_threshold(cfg)
    pcd = promote_cross_day_threshold(cfg)
    pcs = promote_cross_session_threshold(cfg)
    promos = promotion_candidates(home, puc, pcd, pcs)

    # -- 退休判定层（只读判定 + 旁路 retire_state.json；不搬移任何条目）---------
    syn_path = home / "dreams" / "SYNTHESIS.md"
    syn_text = syn_path.read_text(encoding="utf-8", errors="replace") if syn_path.is_file() else ""
    consolidate_turns: list[dict[str, Any]] = [
        {"sid": f"chapter:{m}", "user": found[m].read_text(encoding="utf-8", errors="replace"),
         "assistant": ""}
        for m in fold
    ]
    if journal_sections[1][1]:
        consolidate_turns.append({
            "sid": "peer_journal",
            "user": "\n".join(journal_sections[1][1]),
            "assistant": "",
        })
    retire_info = retire_analyze(home, date, _synth_entry_items(syn_text), consolidate_turns)
    retired_hits = retire_info["retired_hits"]
    retire_candidates = retire_info["retire_candidates"]
    if not retire_info.get("state_saved", True):
        _log(home, f"retire_state.json 写入失败（consolidate 照常继续）date={date}")

    out_path = consolidate_input_path(home, date)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _save_synthesis_baseline(home, date)
    out_path.write_text(
        _render_consolidate_input(home, date, found, fold, missing, journal_sections,
                                  promos, puc, pcd, pcs, retired_hits, retire_candidates),
        encoding="utf-8")

    manifest = {
        "date": date,
        "generated": _now(),
        "fold": [{"machine": m, "path": str(found[m]),
                  "bytes": found[m].stat().st_size,
                  "sha256": hashlib.sha256(found[m].read_bytes()).hexdigest()} for m in fold],
        "missing": missing,
        "already_consolidated": [m for m in mnames if m in found and m not in fold],
    }
    mpath = manifest_path(home, date)
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log(home, f"consolidate date={date} fold={fold} missing={missing} output={out_path}")
    return {"ok": True, "date": date, "fold": fold, "missing": missing,
            "output": str(out_path), "manifest": str(mpath),
            "promotion_candidates": promos,
            "promote_use_count_threshold": puc,
            "promote_cross_day_threshold": pcd,
            "promote_cross_session_threshold": pcs,
            "retired_hits": retired_hits,
            "retire_candidates": retire_candidates}


def _render_consolidate_input(home: Path, date: str, found: dict[str, Path], fold: list[str],
                              missing: list[str],
                              journal_sections: list[tuple[str, list[str]]],
                              promos: list[dict[str, Any]],
                              puc: int, pcd: int, pcs: int,
                              retired_hits: Optional[list[dict[str, Any]]] = None,
                              retire_candidates: Optional[list[dict[str, Any]]] = None) -> str:
    def names(items: list[str]) -> str:
        return "、".join(items) if items else "无"

    lines: list[str] = [
        f"# {date} 收口备料包（consolidate input）",
        "",
        f"> 生成：{_now()}｜来源：本机 dreams/chapters/ 下该日期两台章节 + 两边 journal 当日条目。",
        ">",
        "> **manifest**",
        "",
        f"- 本次折入：{names(fold)}",
        (f"- **缺章**：{names(missing)}（用现有的收口；缺的那台到了以后补收口只折它）" if missing
         else "- 缺章：无（两台齐）"),
        f"- 已收口、本次不再折入：{names([m for m in machine_names(home) if m in found and m not in fold])}",
        "",
        "## 路径表（收口会话按这里定位与写产出）",
        "",
        f"- 备料包：`{consolidate_input_path(home, date)}`",
        f"- 暂存区（三样产出到这里）：`{home / 'dreaming' / STAGING_DIRNAME / date}/`",
        f"- dreams 正式目录：`{home / 'dreams'}/`（SYNTHESIS.md、repair/、archive/）",
        f"- 章节目录：`{chapters_dir(home)}/`（consolidated.json 在这里）",
        _mode_line(home, date),
        f"- journal：`{home / 'dreaming' / 'journal.jsonl'}`（通气候选事实用 dreaming_record 工具写，只写本机）",
        "",
        "---",
        "",
    ]
    for m in fold:
        text = found[m].read_text(encoding="utf-8", errors="replace")
        lines += [f"## 章节 · {m}（{found[m].name}，{found[m].stat().st_size} B）", "",
                  text.rstrip("\n"), ""]
    for label, entries in journal_sections:
        lines += [f"## 当日通气 · {label}（{len(entries)} 条）", ""]
        lines += entries or ["（无）"]
        lines.append("")
    lines += _render_promotion_section(promos, puc, pcd, pcs)
    lines += _render_retire_sections(retired_hits, retire_candidates)
    return "\n".join(lines)


def _mark_consolidated(home: Path, date: str) -> list[str]:
    """After a successful ``dream_commit``: fold the chapters named in the day's
    manifest into ``consolidated.json`` (union, idempotent). No manifest → a
    plain (non-consolidate) commit, nothing to mark."""
    mpath = manifest_path(home, date)
    if not mpath.is_file():
        return []
    manifest = _load_json(mpath, {}, home)
    folds = manifest.get("fold") if isinstance(manifest, dict) else None
    machines = [str(x.get("machine")) for x in (folds or []) if isinstance(x, dict)]
    machines = [m for m in machines if m in machine_names(home)]
    if not machines:
        return []
    consolidated = load_consolidated(home)
    record = consolidated.get(date) if isinstance(consolidated.get(date), dict) else {}
    merged = sorted(set(record.get("machines", [])) | set(machines))
    consolidated[date] = {"machines": merged, "missing": manifest.get("missing", []),
                         "consolidated_at": _now()}
    cpath = consolidated_path(home)
    cpath.parent.mkdir(parents=True, exist_ok=True)
    tmp = cpath.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(consolidated, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, cpath)  # 幂等锚点，原子落盘
    _log(home, f"consolidated date={date} +{machines} -> {merged}")
    return machines


def _changes_since(library, state, checkpoint):
    """沿已封口的增量链回溯，先核对断点，再处理晚到消息和订正。"""
    from . import readgate, shadow
    previous = state["generation"]
    ids = set(checkpoint.get("pending", ()))
    for i in range(state["seq"], checkpoint.get("seq", 0), -1):
        data = readgate._regular(library._version(i))
        event = json.loads(data)
        if shadow._hash(data) != previous or event["seq"] != i:
            raise ValueError("unverified maintenance delta")
        previous = event["previous"]
        ids.update(event.get("added", {}))
        ids.update(c["id"] for c in event.get("changes", ()) if c["action"] in ("correct", "withdraw"))
    if previous != checkpoint.get("generation", ""):
        raise ValueError("unverified maintenance checkpoint")
    return ids


def review_increment(library, through):
    """统一库的本地增量复盘。处理日和事件日分离，未到期的原始编号留给下一次。"""
    from . import catalog, evolution, memory, organize, readgate, shadow
    path = library.gate / "night.json"
    checkpoint = json.loads(readgate._regular(path)) if os.path.lexists(path) else {}
    report = dict(processed=0, unknown_date=0, days=[], methods=0, skills_created=0,
                  corrections=0, withdrawn=0, superseded=0, open_items=0)
    with library.view(write=True) as (state, db):
        updates, pending, days = {}, [], {}
        for uid in sorted(_changes_since(library, state, checkpoint)):
            row = db.execute("SELECT * FROM memory WHERE id=?", (uid,)).fetchone()
            if not row:
                raise ValueError("missing maintenance source")
            if row["withdrawn"]:
                report["withdrawn"] += 1
                continue
            day = row["day"]
            if not day:
                report["unknown_date"] += 1
                continue
            if day > through:
                pending.append(uid)
                continue
            report["processed"] += 1
            n, size = days.get(day, (0, 0))
            record = library.fetch(row)
            text = record["text"]
            days[day] = (n + 1, size + len(text))
            if row["revision"]:
                report["corrections"] += 1
            if not row["current"]:
                report["superseded"] += 1
                continue
            if (not row["owner"] or row["context"] or row["private"] or
                    not catalog.allowed(db, uid, row["owner"], through, fetch=library.fetch)):
                continue
            value = ""
            if row["speaker"] == "user" and organize._preference(text.strip()):
                value = "preference"
            elif row["kind"] in ("fix", "practice"):
                value, created = evolution.practice_group(library.home, row["owner"], text,
                                                          create=not row["historical"])
                report["methods"] += int(created)
            if value and row["curated"] != value:
                updates[uid] = (row["digest"], value)
        report["days"] = sorted(days)
        report["pending"] = len(pending)
        report["open_items"] = db.execute("""SELECT COUNT(*) FROM memory
            WHERE state='open' AND current AND NOT withdrawn AND day<>'' AND day<=?""", (through,)).fetchone()[0]
        if updates:
            state = library._commit(db, state, dict(curate=updates))
        if state["seq"] != checkpoint.get("seq") or pending != checkpoint.get("pending"):
            levels = checkpoint.get("levels", {})
            for day, (count, size) in days.items():
                levels[day] = _day_level(count, size, library.home)
            memory.atomic(path, shadow._json(dict(seq=state["seq"], generation=state["generation"],
                          pending=pending, levels=levels, last=report)))
    return report
