"""记忆冷热分层——退休判定层（只读判定，不动综合稿）。

本模块只负责**判定**：

- ``extract_keywords(name, body)``     条目的检索关键词（3–6 个词，去重保序）
- ``load_retire_state`` / ``save_retire_state``   旁路状态 ``dreams/retire_state.json``
- ``score_hits(entry, day_material)``  用当天素材给一条**退休条目**打分（实义命中）
- ``analyze``                          每晚 prep 的入口：算出 ``retired_hits`` 与
                                       ``retire_candidates``，并推进 ``zero_streak``

**红线**：这里没有任何删改综合稿 / RETIRED.md 正文的路径；只有 ``retire_state.json``
一个旁路文件的写权。搬移（retire / restore）在批次 2 的关卡层实现。

状态文件结构（任务书 3.4）::

    {"version": 1,
     "entries": {"<条目名>": {"section": ..., "keywords": [...],
                              "first_seen": "YYYY-MM-DD", "zero_streak": 0,
                              "last_checked": "YYYY-MM-DD", "last_hit": ""}}}

命中口径（任务书 3.3）：

- 命中数 = 当天素材里出现的不同关键词个数
- 命中会话数 = 出现这些关键词的会话个数（journal 整体算 1 个来源）
- 实义命中 = 命中数 ≥ 2 **或** 命中会话数 ≥ 2

No threads; pure file work on the caller's thread. Public functions never raise
on unreadable / corrupt side files (side ledger, 宁丢不阻塞做梦)。
"""

from __future__ import annotations

import datetime
import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Optional

RETIRE_STATE_FILENAME = "retire_state.json"
RETIRED_FILENAME = "RETIRED.md"

# 退休阈值：连续零命中晚数 ≥ 25 晚 → 进入 retire_candidates（任务书 3.4）
RETIRE_STREAK_THRESHOLD = 25
# 实义命中：不同关键词数 ≥ 2 或 命中会话数 ≥ 2（任务书 3.3）
HIT_MIN_KEYWORDS = 2
HIT_MIN_SESSIONS = 2

KEYWORDS_MIN = 3
KEYWORDS_MAX = 6

# 停用词：单字代词/虚词 + 常见两字虚词/泛词（任务书 3.2 给的样例都在里面）
STOPWORDS: frozenset[str] = frozenset({
    # 人称 / 指示
    "他", "她", "它", "我", "你", "这", "那", "该", "其", "之", "此", "俺", "咱",
    "我们", "你们", "他们", "她们", "它们", "自己", "某人", "别人", "大家",
    # 虚词 / 连接
    "就是", "已经", "所以", "但是", "而且", "因为", "只是", "还是", "或者",
    "什么", "一个", "可以", "没有", "不是", "不会", "不能", "不要", "不能",
    "然后", "现在", "之前", "之后", "以后", "以前", "时候", "今天", "昨天",
    "明天", "昨晚", "今晚", "一样", "一点", "一些", "一直", "一次", "这个",
    "那个", "这些", "那些", "这里", "那里", "这样", "那样", "怎么", "为什么",
    "如果", "虽然", "不过", "并且", "以及", "还有", "其实", "确实", "真的",
    "非常", "比较", "可能", "应该", "需要", "想要", "觉得", "认为", "知道",
    "看到", "听到", "说到", "做到", "一下", "有点", "很多", "两个", "三个",
    # 单字虚词
    "的", "了", "在", "是", "和", "与", "就", "都", "也", "而", "及", "把",
    "被", "从", "对", "向", "给", "为", "以", "于", "上", "下", "里", "中",
    "又", "再", "才", "很", "更", "最", "不", "没", "会", "能", "要", "得",
    "有", "无", "这", "那", "着", "过", "吗", "呢", "吧", "啊", "呀", "么",
})

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{1,}")
_QUOTE_RE = re.compile(r"「([^」\n]{2,20})」")
_SPLIT_RE = re.compile(r"[\s、，,。；;：:·•\-—–/\\|（）()【】\[\]{}<>《》\"'“”‘’!！?？~～]+")
# 长句切分用的连接字（不参与关键词本身）
_CONNECTIVES = "的了在是和与就有都也而及其把被从对向给这那我你他她它们想要会能得过着"
# 正文片段额外按方位/数量词切开（只用于正文，避免把「上海」这类名字切坏）
_BODY_CONNECTIVES = _CONNECTIVES + "里中上下多少内外"
# 正文候选词首尾再剥一层虚/程度字（同样只用于正文）
_BODY_EDGE = "不很太都也多少里中上下内外"


def _today(now: Optional[datetime.date] = None) -> str:
    if now is not None:
        return now.isoformat()
    return datetime.date.today().isoformat()


def retire_state_path(home: Path | str) -> Path:
    return Path(home) / "dreams" / RETIRE_STATE_FILENAME


def retired_path(home: Path | str) -> Path:
    return Path(home) / "dreams" / RETIRED_FILENAME


# ---------------------------------------------------------------------------
# 关键词抽取（任务书 3.2）
# ---------------------------------------------------------------------------

def _strip_connectives(chunk: str, connectives: str = _CONNECTIVES) -> str:
    """去掉首尾的连接/虚词字符（只切边，不动中间）。"""
    return chunk.strip(connectives)


def _chunk_candidates(chunk: str, connectives: str = _CONNECTIVES,
                      extra_edge: str = "") -> list[str]:
    """一个连续 CJK 串 → 候选词：2–6 字直接成词；更长则按连接字切开再取。"""
    out: list[str] = []
    chunk = _strip_connectives(chunk, connectives)
    if not chunk:
        return out

    def take(part: str) -> None:
        if extra_edge:
            part = part.strip(extra_edge)
        if len(part) >= 2:
            out.append(part if len(part) <= 6 else part[:6])

    if len(chunk) <= 6:
        take(chunk)
        return out
    parts = re.split(f"[{connectives}]", chunk)
    for part in parts:
        take(part.strip())
    return out


def _usable(word: str) -> bool:
    word = word.strip()
    if len(word) < 2:
        return False
    return word not in STOPWORDS


def extract_keywords(name: str, body: str = "", *,
                     min_words: int = KEYWORDS_MIN,
                     max_words: int = KEYWORDS_MAX) -> list[str]:
    """抽取条目关键词：引号短语 > 条目名实义词 > 正文专有名词，去重保序，取 3–6 个。

    没有分词器依赖，走确定性启发式（CJK 串按 2–6 字 + 连接字切分，Latin 词按原样）。
    ``min_words`` 只影响「够不够」的语义；返回值可能少于 ``max_words``（素材太短时）。
    """
    name = str(name or "")
    body = str(body or "")
    ordered: list[str] = []
    seen: set[str] = set()

    def push(word: str) -> None:
        word = word.strip()
        if not word or len(word) > 20:
            return
        if not _usable(word):
            return
        key = word.lower()
        if key in seen:
            return
        seen.add(key)
        ordered.append(word)

    # ① 引号短语（条目名优先，其次正文）——「」里的东西通常就是专有说法
    for quoted in _QUOTE_RE.findall(name) + _QUOTE_RE.findall(body[:4000]):
        push(_strip_connectives(quoted))

    # ② 条目名的实义词
    for seg in _SPLIT_RE.split(name):
        if not seg.strip():
            continue
        for chunk in _CJK_RE.findall(seg):
            for cand in _chunk_candidates(chunk):
                push(cand)
        for latin in _LATIN_RE.findall(seg):
            push(latin)
        if len(ordered) >= max_words:
            break

    # ③ 正文的专有名词（CJK 串 + Latin 词），正文只扫前 4000 字
    if len(ordered) < max_words:
        for seg in _SPLIT_RE.split(body[:4000]):
            if not seg.strip():
                continue
            for chunk in _CJK_RE.findall(seg):
                for cand in _chunk_candidates(chunk, _BODY_CONNECTIVES, _BODY_EDGE):
                    push(cand)
                if len(ordered) >= max_words:
                    break
            for latin in _LATIN_RE.findall(seg):
                push(latin)
                if len(ordered) >= max_words:
                    break
            if len(ordered) >= max_words:
                break

    return ordered[:max_words]


# ---------------------------------------------------------------------------
# 状态文件 dreams/retire_state.json（任务书 3.4）
# ---------------------------------------------------------------------------

def _empty_state() -> dict[str, Any]:
    return {"version": 1, "entries": {}}


def load_retire_state(home: Path | str) -> dict[str, Any]:
    """读退休状态；缺失 / 损坏 → 空账（不抛异常，宁丢状态不阻塞做梦）。"""
    path = retire_state_path(home)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _empty_state()
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return _empty_state()
    if not isinstance(raw, dict):
        return _empty_state()
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return _empty_state()
    clean: dict[str, Any] = {}
    for name, rec in entries.items():
        if not isinstance(rec, dict):
            continue
        keywords = rec.get("keywords")
        clean[str(name)] = {
            "section": str(rec.get("section") or ""),
            "keywords": [str(k) for k in keywords if str(k).strip()]
                        if isinstance(keywords, list) else [],
            "first_seen": str(rec.get("first_seen") or ""),
            "zero_streak": _as_int(rec.get("zero_streak")),
            "last_checked": str(rec.get("last_checked") or ""),
            "last_hit": str(rec.get("last_hit") or ""),
        }
    return {"version": 1, "entries": clean}


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def save_retire_state(home: Path | str, state: dict[str, Any]) -> bool:
    """原子落盘 ``dreams/retire_state.json``；失败静默（旁路状态，不阻塞做梦）。"""
    path = retire_state_path(home)
    data = {"version": 1, "entries": state.get("entries") if isinstance(state, dict) else {}}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# RETIRED.md 只读解析（批次 1 只读：文件不存在 → 空表）
# ---------------------------------------------------------------------------

_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")
_META_RE = re.compile(r"^-\s*(原节|退休|关键词|最近命中|恢复)\s*[:：]\s*(.*?)\s*$")
_RETIRED_SECTION_TITLE = "退休条目"


def parse_retired(text: str) -> list[dict[str, Any]]:
    """解析 RETIRED.md 的「退休条目」节 → [{name, section, retired_on, keywords,
    last_hit, restored, body}]。正文原样保留（不做任何清理）。"""
    entries: list[dict[str, Any]] = []
    section = ""
    current: Optional[dict[str, Any]] = None
    body_lines: list[str] = []

    def flush() -> None:
        nonlocal current, body_lines
        if current is None:
            return
        current["body"] = "\n".join(body_lines).strip()
        entries.append(current)
        current, body_lines = None, []

    for line in text.splitlines():
        m2 = _H2_RE.match(line)
        if m2:
            flush()
            section = m2.group(1)
            continue
        m3 = _H3_RE.match(line)
        if m3:
            flush()
            if section == _RETIRED_SECTION_TITLE:
                current = {"name": m3.group(1).strip(), "section": "", "retired_on": "",
                           "keywords": [], "last_hit": "", "restored": False, "body": ""}
            continue
        if current is None:
            continue
        m = _META_RE.match(line)
        if m:
            key, value = m.group(1), m.group(2)
            if key == "原节":
                current["section"] = value
            elif key == "退休":
                current["retired_on"] = value
            elif key == "关键词":
                current["keywords"] = [w.strip() for w in re.split(r"[、,，/]", value)
                                       if w.strip()]
            elif key == "最近命中":
                current["last_hit"] = value
            elif key == "恢复":
                current["restored"] = True
            continue
        if line.lstrip().startswith("- "):
            continue  # 元信息区的其它行（以后扩展）不算正文
        body_lines.append(line)
    flush()
    return entries


def load_retired_entries(home: Path | str) -> list[dict[str, Any]]:
    """读 ``dreams/RETIRED.md`` 的退休条目；文件不存在 / 不可读 → 空表（只读，不创建）。"""
    try:
        text = retired_path(home).read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, OSError):
        return []
    return parse_retired(text)


# ---------------------------------------------------------------------------
# 当天素材 + 命中打分（任务书 3.3）
# ---------------------------------------------------------------------------

def _local_date(ts: Any) -> str:
    try:
        return datetime.datetime.fromisoformat(str(ts)).date().isoformat()
    except ValueError:
        return ""


def build_day_material(home: Path | str, date: str,
                       turns: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """当天素材：raw 当日轮次（按会话归并）+ journal 当日条目（整体算 1 个来源）。

    返回 ``{"date": date, "sources": [{"source": "session:<sid>", "text": ...},
    {"source": "journal", "text": ...}]}``。
    """
    by_sid: dict[str, list[str]] = {}
    for t in turns or ():
        sid = str(t.get("sid") or t.get("session_id") or "")
        text = "\n".join([str(t.get("user") or ""), str(t.get("assistant") or "")])
        by_sid.setdefault(sid, []).append(text)
    sources = [{"source": f"session:{sid}", "text": "\n".join(parts)}
               for sid, parts in sorted(by_sid.items())]

    journal_texts: list[str] = []
    try:
        from .journal import JOURNAL_FILENAME, Journal
        for _idx, obj in Journal(home).read_entries(JOURNAL_FILENAME):
            if obj.get("type") == "session_end":
                continue
            if _local_date(obj.get("ts")) != date:
                continue
            journal_texts.append(str(obj.get("text") or ""))
    except Exception:  # journal 只读旁路，读坏了也不能拖垮 prep
        journal_texts = []
    if journal_texts:
        sources.append({"source": "journal", "text": "\n".join(journal_texts)})
    return {"date": date, "sources": sources}


def score_hits(entry: dict[str, Any], day_material: dict[str, Any]) -> dict[str, Any]:
    """用当天素材给一条条目打分。

    ``entry`` 须含 ``name`` 与 ``keywords``；``day_material`` = :func:`build_day_material`
    的返回值。返回 ``{"name", "hits", "sessions", "hit"}``（任务书 3.3 的输出形状）。
    """
    name = str((entry or {}).get("name") or "")
    keywords = [str(k).strip() for k in (entry or {}).get("keywords") or [] if str(k).strip()]
    sources = (day_material or {}).get("sources") or []
    hits: list[str] = []
    hit_sessions: set[str] = set()
    for src in sources:
        source_id = str(src.get("source") or "")
        text = str(src.get("text") or "").lower()
        if not text:
            continue
        for kw in keywords:
            if kw.lower() in text:
                if kw not in hits:
                    hits.append(kw)
                hit_sessions.add(source_id)
    hit = len(hits) >= HIT_MIN_KEYWORDS or len(hit_sessions) >= HIT_MIN_SESSIONS
    return {"name": name, "hits": hits, "sessions": len(hit_sessions), "hit": bool(hit)}


# ---------------------------------------------------------------------------
# 每晚推进：zero_streak / retire_candidates / retired_hits
# ---------------------------------------------------------------------------

def update_entries(state: dict[str, Any], synth_entries: Iterable[dict[str, Any]],
                   day_material: dict[str, Any], today: str,
                   *, streak_threshold: int = RETIRE_STREAK_THRESHOLD,
                   ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """对综合稿正文每条 ``###`` 条目推进 ``zero_streak``，返回 (state, retire_candidates)。

    - 新条目：``first_seen`` = ``today``（冷启动不回溯猜测），``zero_streak`` = 0
    - 当天素材命中（实义命中）→ 清零并记 ``last_hit``；零命中 → +1
    - 同一晚重复跑 prep 幂等：``last_checked`` 已是今天 → 不再累加
    - ``zero_streak ≥ streak_threshold`` 且当天没命中 → 进入 retire_candidates
    """
    entries = state.setdefault("entries", {})
    candidates: list[dict[str, Any]] = []
    for item in synth_entries or ():
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        section = str(item.get("section") or "")
        body = str(item.get("body") or "")
        provided = [str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()]
        rec = entries.get(name)
        if not isinstance(rec, dict):
            keywords = provided or extract_keywords(name, body)
            rec = {
                "section": section,
                "keywords": keywords or [name],
                "first_seen": today,
                "zero_streak": 0,
                "last_checked": "",
                "last_hit": "",
            }
            entries[name] = rec
        else:
            if not rec.get("keywords"):
                rec["keywords"] = provided or extract_keywords(name, body) or [name]
            rec["section"] = section

        result = score_hits({"name": name, "keywords": rec.get("keywords") or []},
                            day_material)
        if result["hit"]:
            rec["zero_streak"] = 0
            rec["last_hit"] = today
        elif rec.get("last_checked") != today:
            rec["zero_streak"] = _as_int(rec.get("zero_streak")) + 1
        rec["last_checked"] = today
        if _as_int(rec.get("zero_streak")) >= streak_threshold and not result["hit"]:
            candidates.append({
                "name": name,
                "section": section,
                "keywords": list(rec.get("keywords") or []),
                "zero_streak": _as_int(rec.get("zero_streak")),
            })
    return state, candidates


def analyze(home: Path | str, date: str,
            synth_entries: Iterable[dict[str, Any]],
            turns: Iterable[dict[str, Any]],
            *, today: Optional[str] = None,
            streak_threshold: int = RETIRE_STREAK_THRESHOLD) -> dict[str, Any]:
    """prep 判定层入口（只读判定 + 写旁路状态）。

    返回 ``{"retired_hits": [...], "retire_candidates": [...], "state": {...}}``。
    写 ``retire_state.json`` 失败不抛异常（只记在返回值 ``state_saved`` 上）。
    """
    day = today or date or _today()
    material = build_day_material(home, date, turns)
    state = load_retire_state(home)
    state, candidates = update_entries(state, synth_entries, material, day,
                                       streak_threshold=streak_threshold)
    saved = save_retire_state(home, state)

    retired_hits: list[dict[str, Any]] = []
    for entry in load_retired_entries(home):
        keywords = entry.get("keywords") or extract_keywords(entry["name"], entry.get("body", ""))
        retired_hits.append(score_hits({"name": entry["name"], "keywords": keywords},
                                       material))
    return {"retired_hits": retired_hits, "retire_candidates": candidates,
            "state": state, "state_saved": saved}
