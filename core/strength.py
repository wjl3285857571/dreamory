"""记忆强度账与降权提名（项二）。

旁路文件 ``dreams/strength.json`` 记录综合稿条目与 journal 条目的
``last_used`` / ``use_count`` / ``first_seen``，**绝不写进综合稿 / 台账正文**。

「被用」来源：① prefetch 递送（journal 逐条、SYNTHESIS 整份全部条目）
            ② 原文检索命中（journal 条目，见 plugin/search.py）。

衰减公式（实现方提案，小默定）：
    strength = (use_count + 1) * 0.5 ** (age_days / half_life_days)
    age_days = max(0, (now - ref_ts).total_seconds() / 86400)
    ref_ts   = last_used（有过使用）否则 first_seen（入账基线）

半衰期默认 30 天，可配（config 键 ``strength_half_life_days``）。

红线：本模块只有**计算权与旁路记账权**，没有任何删改综合稿 / 台账正文的路径。
降权提名只是「提名记录」；疑似红线内容（config 键 ``red_line_patterns``，
默认空，待小默定词表）→ 只提名留人工审（action=manual_review），不直接降。

No threads; pure file work on the caller's thread. Public methods never raise.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

STRENGTH_FILENAME = "strength.json"
SYNTHESIS_FILENAME = "SYNTHESIS.md"
JOURNAL_FILENAME = "journal.jsonl"
PEER_JOURNAL_FILENAME = "journal-peer.jsonl"

DEFAULT_HALF_LIFE_DAYS = 30
DEFAULT_DEMOTE_THRESHOLD = 0.5

# 项三：晋升明规则阈值（记事 → 综合稿）——被引用次数 / 跨天天数 / 跨会话数（初值提案，小默定）
DEFAULT_PROMOTE_USE_COUNT_THRESHOLD = 2
DEFAULT_PROMOTE_CROSS_DAY_THRESHOLD = 2
DEFAULT_PROMOTE_CROSS_SESSION_THRESHOLD = 2

# 综合稿条目解析（与 dream.parse_synthesis 同口径的最小版，避免循环 import）：
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")
_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def strength_path(home: Path | str) -> Path:
    return Path(home) / "dreams" / STRENGTH_FILENAME


def journal_key(entry: dict[str, Any]) -> str:
    """journal 条目稳定标识：内容哈希（append-only 下唯一且可跨进程重算）。"""
    sid = str(entry.get("session_id") or "")
    ts = str(entry.get("ts") or "")
    etype = str(entry.get("type") or "")
    text = str(entry.get("text") or "")
    return hashlib.sha256(f"{sid}\0{ts}\0{etype}\0{text}".encode("utf-8")).hexdigest()[:16]


def _int_config(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def half_life_days(config: Optional[dict]) -> int:
    return _int_config((config or {}).get("strength_half_life_days"), DEFAULT_HALF_LIFE_DAYS)


def demote_threshold(config: Optional[dict]) -> float:
    value = (config or {}).get("strength_demote_threshold", DEFAULT_DEMOTE_THRESHOLD)
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return DEFAULT_DEMOTE_THRESHOLD
    return parsed if parsed > 0 else DEFAULT_DEMOTE_THRESHOLD


def red_line_patterns(config: Optional[dict]) -> list[str]:
    value = (config or {}).get("red_line_patterns")
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if str(x).strip()]


def promote_use_count_threshold(config: Optional[dict]) -> int:
    return _int_config((config or {}).get("promote_use_count_threshold"),
                       DEFAULT_PROMOTE_USE_COUNT_THRESHOLD)


def promote_cross_day_threshold(config: Optional[dict]) -> int:
    return _int_config((config or {}).get("promote_cross_day_threshold"),
                       DEFAULT_PROMOTE_CROSS_DAY_THRESHOLD)


def promote_cross_session_threshold(config: Optional[dict]) -> int:
    return _int_config((config or {}).get("promote_cross_session_threshold"),
                       DEFAULT_PROMOTE_CROSS_SESSION_THRESHOLD)


def looks_like_red_line(text: str, patterns: list[str]) -> bool:
    """疑似红线内容（子串匹配，大小写不敏感）；patterns 空 → 恒 False。"""
    low = (text or "").lower()
    return any(p.lower() in low for p in patterns)


def _parse_ts(ts: Any) -> Optional[datetime.datetime]:
    if not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(str(ts))
    except ValueError:
        return None


def entry_strength(use_count: int, ref_ts: Optional[datetime.datetime],
                   now: datetime.datetime, half_life: int) -> float:
    """强度 = (被用次数 + 1) * 半衰期衰减；ref_ts 缺省 → 视为刚入账（无衰减）。"""
    count = max(0, int(use_count or 0))
    if ref_ts is None:
        return float(count + 1)
    age_days = max(0.0, (now - ref_ts).total_seconds() / 86400.0)
    decay = 0.5 ** (age_days / max(1, int(half_life)))
    return (count + 1) * decay


def _synth_entries(text: str) -> list[tuple[str, str]]:
    """[(section, name)]——与 dream.parse_synthesis 的 entries 同口径（### 条目 + 所属 ## 节）。"""
    entries: list[tuple[str, str]] = []
    section = ""
    for line in text.splitlines():
        m2 = _H2_RE.match(line)
        if m2:
            section = m2.group(1)
            continue
        m3 = _H3_RE.match(line)
        if m3:
            entries.append((section, m3.group(1)))
    return entries


def _synth_body(text: str, name: str) -> str:
    """取某条目的正文（### 标题到下一个 ##/### 标题之间）。"""
    lines = text.splitlines()
    n = len(lines)
    for i, line in enumerate(lines):
        m3 = _H3_RE.match(line)
        if not m3 or m3.group(1) != name:
            continue
        j = i + 1
        while j < n and not (_H2_RE.match(lines[j]) or _H3_RE.match(lines[j])):
            j += 1
        return "\n".join(lines[i + 1:j]).strip()
    return ""


class StrengthLedger:
    """旁路强度账。只写 ``dreams/strength.json``；绝不写综合稿 / 台账正文。"""

    def __init__(self, home: Path | str) -> None:
        self._home = Path(home)
        self._path = strength_path(home)

    # -- ledger 读写 -----------------------------------------------------------

    def load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "synth": {}, "journal": {}}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            return {"version": 1, "synth": {}, "journal": {}}
        if not isinstance(raw, dict):
            return {"version": 1, "synth": {}, "journal": {}}
        raw.setdefault("synth", {})
        raw.setdefault("journal", {})
        if not isinstance(raw.get("synth"), dict):
            raw["synth"] = {}
        if not isinstance(raw.get("journal"), dict):
            raw["journal"] = {}
        return raw

    def _save(self, data: dict[str, Any]) -> None:
        """原子落盘；失败静默（强度账是旁路，宁丢不阻塞做梦）。"""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            pass

    # -- ensure（只建账，不 bump 次数）------------------------------------------

    def ensure_synth(self, name: str, section: str, now: Optional[datetime.datetime] = None) -> None:
        now = now or _now()
        data = self.load()
        rec = data["synth"].get(name)
        if not isinstance(rec, dict):
            data["synth"][name] = {
                "section": section, "last_used": None, "use_count": 0,
                "first_seen": now.isoformat(timespec="seconds"),
            }
            self._save(data)

    def ensure_journal(self, entry: dict[str, Any], now: Optional[datetime.datetime] = None) -> None:
        now = now or _now()
        key = journal_key(entry)
        data = self.load()
        rec = data["journal"].get(key)
        if not isinstance(rec, dict):
            data["journal"][key] = {
                "session_id": str(entry.get("session_id") or ""),
                "ts": str(entry.get("ts") or ""),
                "type": str(entry.get("type") or ""),
                "last_used": None, "use_count": 0,
                "first_seen": now.isoformat(timespec="seconds"),
            }
            self._save(data)

    # -- record use（来源 ① prefetch 递送 / ② 原文检索命中）---------------------

    def record_synth_delivery(self, now: Optional[datetime.datetime] = None) -> None:
        """SYNTHESIS 整份递送：当前综合稿所有条目记一次「被用」+ 建账。"""
        now = now or _now()
        syn = self._home / "dreams" / SYNTHESIS_FILENAME
        try:
            text = syn.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        data = self.load()
        changed = False
        for section, name in _synth_entries(text):
            rec = data["synth"].get(name)
            if not isinstance(rec, dict):
                rec = {"section": section, "last_used": None, "use_count": 0,
                       "first_seen": now.isoformat(timespec="seconds")}
            rec["last_used"] = now.isoformat(timespec="seconds")
            rec["use_count"] = int(rec.get("use_count") or 0) + 1
            rec["section"] = section
            data["synth"][name] = rec
            changed = True
        if changed:
            self._save(data)

    def record_journal_delivery(self, entries: list[dict[str, Any]],
                                now: Optional[datetime.datetime] = None) -> None:
        """journal 逐条递送：每条记一次「被用」+ 建账。"""
        if not entries:
            return
        now = now or _now()
        data = self.load()
        changed = False
        for entry in entries:
            key = journal_key(entry)
            rec = data["journal"].get(key)
            if not isinstance(rec, dict):
                rec = {"session_id": str(entry.get("session_id") or ""),
                       "ts": str(entry.get("ts") or ""),
                       "type": str(entry.get("type") or ""),
                       "last_used": None, "use_count": 0,
                       "first_seen": now.isoformat(timespec="seconds")}
            rec["last_used"] = now.isoformat(timespec="seconds")
            rec["use_count"] = int(rec.get("use_count") or 0) + 1
            data["journal"][key] = rec
            changed = True
        if changed:
            self._save(data)

    def record_search_hits(self, hits: list[dict[str, Any]],
                           now: Optional[datetime.datetime] = None) -> None:
        """原文检索命中（来源 ②）：命中的 journal 条目记一次「被用」。
        ``hits`` 元素须含 ``key``（由 search 计算）或足够字段重算。"""
        if not hits:
            return
        now = now or _now()
        data = self.load()
        changed = False
        for hit in hits:
            key = hit.get("key") or journal_key(hit)
            rec = data["journal"].get(key)
            if not isinstance(rec, dict):
                rec = {"session_id": str(hit.get("session_id") or ""),
                       "ts": str(hit.get("ts") or ""),
                       "type": str(hit.get("type") or ""),
                       "last_used": None, "use_count": 0,
                       "first_seen": now.isoformat(timespec="seconds")}
            rec["last_used"] = now.isoformat(timespec="seconds")
            rec["use_count"] = int(rec.get("use_count") or 0) + 1
            data["journal"][key] = rec
            changed = True
        if changed:
            self._save(data)

    # -- compute（只读计算）-----------------------------------------------------

    def strength_table(self, now: Optional[datetime.datetime] = None,
                       half_life: Optional[int] = None) -> list[dict[str, Any]]:
        """全部条目的强度表，按强度升序（最弱在前）。"""
        now = now or _now()
        hl = half_life or DEFAULT_HALF_LIFE_DAYS
        data = self.load()
        rows: list[dict[str, Any]] = []
        for name, rec in data["synth"].items():
            if not isinstance(rec, dict):
                continue
            rows.append(self._row("synth", name, rec, now, hl))
        for key, rec in data["journal"].items():
            if not isinstance(rec, dict):
                continue
            rows.append(self._row("journal", key, rec, now, hl))
        rows.sort(key=lambda r: r["strength"])
        return rows

    def build_nominations(self, now: Optional[datetime.datetime] = None,
                          half_life: Optional[int] = None,
                          threshold: Optional[float] = None,
                          patterns: Optional[list[str]] = None) -> list[dict[str, Any]]:
        """降权提名：强度低于阈值的条目 → 提名降级；疑似红线内容 → 只提名留人工审。
        只产出提名记录，不删改任何条目。"""
        now = now or _now()
        hl = half_life or DEFAULT_HALF_LIFE_DAYS
        th = DEFAULT_DEMOTE_THRESHOLD if threshold is None else threshold
        pats = [] if patterns is None else patterns
        nominations: list[dict[str, Any]] = []
        for row in self.strength_table(now, hl):
            if row["strength"] >= th:
                continue
            content = self._entry_content(row)
            red = looks_like_red_line(content, pats)
            nominations.append({
                "kind": row["kind"],
                "key": row["key"],
                "name": row["name"],
                "strength": row["strength"],
                "age_days": row["age_days"],
                "use_count": row["use_count"],
                "last_used": row["last_used"],
                "action": "manual_review" if red else "nominate_demotion",
                "red_line_hit": red,
                "reason": (f"强度 {row['strength']:.3f} 低于阈值 {th}（{row['age_days']:.1f} 天未用，"
                           f"累计被用 {row['use_count']} 次）"),
                "source": row["source"],
            })
        return nominations

    def _row(self, kind: str, key: str, rec: dict[str, Any],
             now: datetime.datetime, hl: int) -> dict[str, Any]:
        last_used = _parse_ts(rec.get("last_used"))
        first_seen = _parse_ts(rec.get("first_seen"))
        ref_ts = last_used or first_seen
        strength = entry_strength(int(rec.get("use_count") or 0), ref_ts, now, hl)
        age_days = 0.0
        if ref_ts is not None:
            age_days = max(0.0, (now - ref_ts).total_seconds() / 86400.0)
        if kind == "synth":
            name = key
            source = f"dreams/{SYNTHESIS_FILENAME}#{name}"
        else:
            name = f"{rec.get('session_id') or '?'}@{rec.get('ts') or '?'}"
            source = f"dreaming/journal.jsonl#{rec.get('session_id') or ''}@{rec.get('ts') or ''}"
        return {
            "kind": kind, "key": key, "name": name,
            "strength": round(strength, 6),
            "age_days": round(age_days, 3),
            "use_count": int(rec.get("use_count") or 0),
            "last_used": rec.get("last_used"),
            "first_seen": rec.get("first_seen"),
            "source": source,
        }

    def _entry_content(self, row: dict[str, Any]) -> str:
        """取条目正文用于红线筛查（从原文件读，不落账）。"""
        if row["kind"] == "synth":
            syn = self._home / "dreams" / SYNTHESIS_FILENAME
            try:
                return _synth_body(syn.read_text(encoding="utf-8", errors="replace"),
                                   row["key"])
            except OSError:
                return ""
        # journal：扫两个文件，按 key（内容哈希）找回原文
        for filename in (JOURNAL_FILENAME, PEER_JOURNAL_FILENAME):
            path = self._home / "dreaming" / filename
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and journal_key(obj) == row["key"]:
                    return str(obj.get("text") or "")
        return ""


# ---------------------------------------------------------------------------
# 项三：晋升明规则（记事 → 综合稿）——只读计算晋升候选，绝不写任何文件
# ---------------------------------------------------------------------------

def _journal_objects(home: Path | str) -> list[dict[str, Any]]:
    """Tolerant read of the local + peer journal entries (parseable dicts)."""
    objs: list[dict[str, Any]] = []
    for filename in (JOURNAL_FILENAME, PEER_JOURNAL_FILENAME):
        path = Path(home) / "dreaming" / filename
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                objs.append(obj)
    return objs


def _fact_text(text: Any) -> str:
    """归一化正文（折叠空白），用于把同一事实跨会话/跨天分组。"""
    return " ".join(str(text or "").split())


def _ts_date(ts: Any) -> str:
    """ISO 时间戳 → 日期（YYYY-MM-DD）；解析失败返回空串。"""
    try:
        return datetime.datetime.fromisoformat(str(ts)).date().isoformat()
    except ValueError:
        return ""


def promotion_candidates(home: Path | str,
                         use_count_threshold: int = DEFAULT_PROMOTE_USE_COUNT_THRESHOLD,
                         cross_day_threshold: int = DEFAULT_PROMOTE_CROSS_DAY_THRESHOLD,
                         cross_session_threshold: int = DEFAULT_PROMOTE_CROSS_SESSION_THRESHOLD,
                         ) -> list[dict[str, Any]]:
    """晋升提名参考（项三）：扫 journal + journal-peer 的 fact/decision/fix 条目，按归一化
    正文分组，算被引用次数（strength 账 use_count 求和）、跨天天数、跨会话数、日期范围，并给出处
    （session_id / ts）。**只读计算，不写任何文件。** 满足其一可提名：
        ① 被引用次数 ≥ use_count_threshold；
        ② 跨天仍有效（≥ cross_day_threshold 天且 ≥ cross_session_threshold 会话）；
        ③ 被用户本人确认（非代码可判，留给梦据当日对话判断，不在此处落）。
    返回按（被引用、跨天）降序的候选表；`nominated` 标记①/②任一命中。"""
    ledger = StrengthLedger(home)
    data = ledger.load()
    groups: dict[str, dict[str, Any]] = {}
    for obj in _journal_objects(home):
        if obj.get("type") == "session_end":
            continue
        text = _fact_text(obj.get("text"))
        if not text:
            continue
        g = groups.setdefault(text, {"text": text, "entries": [], "use_count": 0})
        g["entries"].append({
            "session_id": str(obj.get("session_id") or ""),
            "ts": str(obj.get("ts") or ""),
            "type": str(obj.get("type") or ""),
        })
        rec = data["journal"].get(journal_key(obj))
        if isinstance(rec, dict):
            g["use_count"] += int(rec.get("use_count") or 0)
    out: list[dict[str, Any]] = []
    for text, g in groups.items():
        days = sorted({_ts_date(e["ts"]) for e in g["entries"] if _ts_date(e["ts"])})
        sessions = sorted({e["session_id"] for e in g["entries"] if e["session_id"]})
        use_count = int(g["use_count"])
        meets_use = use_count >= use_count_threshold
        meets_cross = len(days) >= cross_day_threshold and len(sessions) >= cross_session_threshold
        out.append({
            "text": text,
            "use_count": use_count,
            "distinct_days": len(days),
            "distinct_sessions": len(sessions),
            "first_date": days[0] if days else "",
            "last_date": days[-1] if days else "",
            "sources": g["entries"],
            "meets_use_count": meets_use,
            "meets_cross_day": meets_cross,
            "nominated": meets_use or meets_cross,
        })
    out.sort(key=lambda c: (-c["use_count"], -c["distinct_days"], c["text"]))
    return out
