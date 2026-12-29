"""醒时原文检索工具：只读检索 dreaming 记忆（含 BM25 相关性排序、工具噪音过滤、冷库可查与多维筛选）。

Contract:
- 按关键词 / 自然语言 + 多维筛选（``agent`` / ``path`` / ``since`` / ``until`` / ``sort`` / ``include_retired``）只读检索：
  - ``dreams/SYNTHESIS.md``（活跃综合稿）
  - ``dreams/RETIRED.md``（冷库条目，显式标注 ``冷库(RETIRED)``）
  - ``dreaming/raw/*.jsonl``、``dreaming/raw-peer/*.jsonl``、``raw/**/*.jsonl``（全员历史档案馆）
  - ``dreaming/journal.jsonl``、``dreaming/journal-peer.jsonl``、``inbox/*.jsonl``（通气日志与跨 Agent 投递箱）
- 零外部依赖：纯 Python 标准库轻量 BM25 排序（中英文混合分词）。
- 借鉴 Orca：索引与匹配时默认剥离冗长工具输出噪音，只面向自然语言对话与摘要。
- **只读**：不写任何文件、不改任何状态（本模块没有任何写路径）。
- 搜不到如实返回空结果 + note，**不编造**。

No threads; pure file read on the caller's thread. Every public method never raises.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from . import corrections
from .inbox import read_inbox, safe_agent_name
from .retire import load_retired_entries
from .strength import journal_key  # journal 命中带稳定 key，供强度账记「被用」

TOOL_NAME = "dreaming_search"

RAW_DIRNAME = "raw"
RAW_PEER_DIRNAME = "raw-peer"
JOURNAL_FILENAME = "journal.jsonl"
PEER_JOURNAL_FILENAME = "journal-peer.jsonl"

# 双限默认值：
DEFAULT_MAX_RESULTS = 20   # 单次返回条数上限
DEFAULT_MAX_CHARS = 8000   # 单次返回片段总字符上限
SNIPPET_CONTEXT = 120

SOURCE_MARK = "原文检索"

TOOL_DESCRIPTION = (
    "在本地 dreaming 记忆里按关键词或自然语言检索（只读，不写任何文件、不改任何状态）。"
    "内置纯 Python 轻量 BM25 相关性排序与工具输出噪音过滤，同时搜 SYNTHESIS.md 综合稿、"
    "RETIRED.md 冷库（显式标注冷库）、raw 历史档案馆（含多 Agent 导入与 peer 副本）"
    "以及 journal / inbox 跨 Agent 投递箱。支持按 source / agent / path / since / until / sort / include_retired 筛选。"
    "搜不到会如实返回空结果——不要编造答案。"
)

TOOL_SCHEMA: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": TOOL_DESCRIPTION,
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "关键词或自然语言查询（空格分隔，支持 BM25 相关性排序，大小写不敏感）",
            },
            "source": {
                "type": "string",
                "enum": ["all", "synthesis", "raw", "turns", "retired"],
                "description": "可选：检索来源层，all=综合稿+冷库+原文+日志（默认）/ synthesis=仅综合稿 / raw=仅原文与日志 / retired=仅冷库",
            },
            "agent": {
                "type": "string",
                "description": "可选：按来源 Agent 过滤（如 antigravity / codex / claude / hermes）",
            },
            "path": {
                "type": "string",
                "description": "可选：按项目或工作目录路径子串过滤",
            },
            "since": {
                "type": "string",
                "description": "起始时间（含）：YYYY-MM-DD 或带时区 ISO，可省略",
            },
            "until": {
                "type": "string",
                "description": "结束时间（含）：YYYY-MM-DD 或带时区 ISO，可省略",
            },
            "sort": {
                "type": "string",
                "enum": ["relevance", "newest"],
                "description": "可选：排序方式，relevance=按 BM25 相关度（默认）/ newest=按时间最新优先",
            },
            "include_retired": {
                "type": "boolean",
                "description": "可选：是否包含 RETIRED.md 冷库条目（默认 true，命中时显式标注冷库）",
            },
            "fuzzy": {
                "type": "boolean",
                "description": "可选：是否开启 BM25 宽松自然语言召回（默认 false，精准全词命中 + BM25 相关性排序）",
            },
        },
        "required": ["query"],
    },
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")
_ENTRY_NUM_RE = re.compile(r"^(\d+)[\.、\s]")

# 工具输出噪音剥离正则
_TOOL_BLOCK_RE = re.compile(
    r"<(?:tool_output|function_result|tool_result|system_reminder)\b[^>]*>.*?</(?:tool_output|function_result|tool_result|system_reminder)>",
    re.IGNORECASE | re.DOTALL,
)
_LARGE_CODE_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_LATIN_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_./:-]*")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

# 极高频虚词停用表（避免单字虚词误召回）
_BM25_STOPWORDS = frozenset({
    "的", "了", "在", "是", "和", "与", "就", "都", "也", "而", "及", "把", "被",
    "从", "对", "向", "给", "为", "以", "于", "上", "下", "里", "中", "不", "没",
    "有", "无", "这", "那", "吗", "呢", "吧", "啊", "呀", "么", "我", "你", "他",
    "她", "它", "a", "an", "the", "is", "are", "to", "of", "in", "on", "for", "and", "or",
})

RAW_SOURCES = (
    (RAW_DIRNAME, "raw"),
    (RAW_PEER_DIRNAME, "raw_peer"),
)
JOURNAL_SOURCES = (
    (JOURNAL_FILENAME, "journal"),
    (PEER_JOURNAL_FILENAME, "journal_peer"),
)


def strip_tool_noise(text: str) -> str:
    """Remove bulky tool outputs / terminal dumps so indexing focuses on human-agent dialogue."""
    if not text:
        return ""
    cleaned = _TOOL_BLOCK_RE.sub(" ", text)

    def _trim_fence(m: re.Match[str]) -> str:
        body = m.group(1)
        if body.count("\n") >= 8 or len(body) > 600:
            return " "
        return m.group(0)

    cleaned = _LARGE_CODE_FENCE_RE.sub(_trim_fence, cleaned)
    return cleaned


def tokenize_text(text: str) -> list[str]:
    """Mixed Chinese/English tokenizer (zero external deps):
    - Lowercased Latin/digit tokens
    - Chinese character bigrams (plus single char when run length == 1)
    """
    low = text.lower()
    tokens: list[str] = []
    for tok in _LATIN_TOKEN_RE.findall(low):
        if len(tok) >= 2 and tok not in _BM25_STOPWORDS:
            tokens.append(tok)
    for run in _CJK_RUN_RE.findall(low):
        if len(run) == 1:
            if run not in _BM25_STOPWORDS:
                tokens.append(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i:i + 2]
                if bg not in _BM25_STOPWORDS:
                    tokens.append(bg)
            # 补充非停用单字以便短词查询
            if len(run) <= 3:
                for ch in run:
                    if ch not in _BM25_STOPWORDS:
                        tokens.append(ch)
    return tokens


def bm25_scores(
    query_tokens: list[str],
    docs_tokens: list[list[str]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    """Pure-Python Okapi BM25 scoring across candidate documents."""
    n_docs = len(docs_tokens)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs
    q_unique = list(dict.fromkeys(query_tokens))
    df: Counter[str] = Counter()
    doc_lens: list[int] = []
    doc_tfs: list[Counter[str]] = []
    for toks in docs_tokens:
        c = Counter(toks)
        doc_tfs.append(c)
        doc_lens.append(len(toks))
        for term in q_unique:
            if c.get(term, 0) > 0:
                df[term] += 1
    avgdl = sum(doc_lens) / max(1, n_docs)
    scores: list[float] = []
    for i, c in enumerate(doc_tfs):
        dl = doc_lens[i]
        score = 0.0
        for term in q_unique:
            tf = c.get(term, 0)
            if tf == 0:
                continue
            n_q = df[term]
            idf = math.log(1.0 + (n_docs - n_q + 0.5) / (n_q + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
            score += idf * (tf * (k1 + 1.0)) / max(1e-9, denom)
        scores.append(score)
    return scores


def _to_aware(dt: datetime.datetime) -> datetime.datetime:
    return dt if dt.tzinfo is not None else dt.astimezone()


def _boundary(value: Any, is_until: bool) -> Optional[datetime.datetime]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if _DATE_RE.fullmatch(s):
        try:
            d = datetime.date.fromisoformat(s)
        except ValueError:
            return None
        if is_until:
            return datetime.datetime.combine(d, datetime.time.max).astimezone()
        return datetime.datetime.combine(d, datetime.time.min).astimezone()
    try:
        return _to_aware(datetime.datetime.fromisoformat(s))
    except ValueError:
        return None


def _parse_ts(ts: Any) -> Optional[datetime.datetime]:
    try:
        return _to_aware(datetime.datetime.fromisoformat(str(ts or "")))
    except ValueError:
        return None


def _terms(query: str) -> list[str]:
    return [t for t in re.split(r"\s+", query.strip()) if t]


def _matches_all(text: str, terms: list[str]) -> bool:
    low = text.lower()
    return all(term.lower() in low for term in terms)


def _best_term_for_snippet(text: str, terms: list[str]) -> str:
    low = text.lower()
    for t in terms:
        if t.lower() in low:
            return t
    return terms[0] if terms else ""


def _snippet(text: str, term: str, context: int = SNIPPET_CONTEXT) -> str:
    pos = text.lower().find(term.lower()) if term else 0
    if pos < 0:
        pos = 0
    start = max(0, pos - context)
    end = min(len(text), pos + len(term) + context)
    out = text[start:end]
    if start > 0:
        out = "…" + out
    if end < len(text):
        out = out + "…"
    return out


class RawSearch:
    """只读检索器。没有任何写路径（无 open('w')、无 os.replace、无 mkdir）。"""

    def __init__(self, home: Path | str, *, reader=None) -> None:
        from .config import managed
        if reader is None and managed(home):
            from .readgate import Reader
            reader = Reader(None, None)
        self._reader = reader
        self._home = Path(home)
        self._dreaming_dir = self._home / "dreaming"
        self._dreams_dir = self._home / "dreams"
        self._global_raw_dir = self._home / RAW_DIRNAME

    # -- public (never raises) ------------------------------------------------

    def search(
        self,
        query: str,
        since: Optional[str] = None,
        until: Optional[str] = None,
        max_results: int = DEFAULT_MAX_RESULTS,
        max_chars: int = DEFAULT_MAX_CHARS,
        source: Optional[str] = None,
        *,
        agent: Optional[str] = None,
        path: Optional[str] = None,
        sort: str = "relevance",
        include_retired: bool = True,
        fuzzy: bool = False,
        session_id: Optional[str] = None,
        project: Optional[str] = None,
        history: bool = False,
    ) -> dict[str, Any]:
        """检索综合稿、冷库、raw 档案馆与 journal/inbox，返回带来源层与出处的结果；永远不写文件。"""
        try:
            if self._reader is not None:
                # 无独立授权的时间窗、原文、记事、冷库及未识别来源，一律不能回退为 all。
                rows = []
                from .readgate import LibraryReader
                if isinstance(self._reader, LibraryReader):
                    if not path and isinstance(query, str) and query.strip() and max_chars > 0 and max_results > 0:
                        rows = self._reader.read(query, budget=min(65536, max_chars), source=source, agent=agent,
                                                 since=since, until=until, sort=sort, fuzzy=fuzzy,
                                                 sid=session_id, project=project, history=history)
                elif (source in (None, "synthesis", "all") and not any((agent, path, since, until))
                        and isinstance(query, str) and query.strip() and max_results > 0 and max_chars > 0):
                    rows = self._reader.read(query, budget=min(65536, max_chars))
                hits = [dict(item, kind=item.get("kind", "synthesis"), snippet=item["text"], entry=item.get("title", ""))
                        for item in rows[:max_results]]
                return dict(ok=True, source=SOURCE_MARK, hits=len(rows), returned=len(hits),
                            truncated=len(hits) < len(rows), results=hits)
            return self._search(
                query,
                since,
                until,
                max_results,
                max_chars,
                source=source,
                agent=agent,
                path=path,
                sort=sort,
                include_retired=include_retired,
                fuzzy=fuzzy,
            )
        except Exception as exc:
            return {
                "ok": False,
                "source": SOURCE_MARK,
                "error": f"检索失败: {exc!r}",
                "results": [],
            }

    def run(self, args: Any) -> dict[str, Any]:
        """校验参数并返回结构化结果（不渲染 JSON）；供 provider 层记账复用。"""
        if not isinstance(args, dict):
            return {"ok": False, "error": "args must be an object"}
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return {"ok": False, "error": "missing required arg: query"}
        if self._reader is not None and any(k in args and not isinstance(args[k], str)
                                            for k in ("source", "agent", "path", "since", "until")):
            return {"ok": False, "error": "invalid filter", "results": []}
        include_retired = args.get("include_retired")
        return self.search(
            query.strip(),
            since=args.get("since") if isinstance(args.get("since"), str) else None,
            until=args.get("until") if isinstance(args.get("until"), str) else None,
            source=args.get("source") if isinstance(args.get("source"), str) else None,
            agent=args.get("agent") if isinstance(args.get("agent"), str) else None,
            path=args.get("path") if isinstance(args.get("path"), str) else None,
            sort=args.get("sort") if isinstance(args.get("sort"), str) else "relevance",
            include_retired=True if include_retired is None else bool(include_retired),
            fuzzy=bool(args.get("fuzzy", False)),
            session_id=args.get("session_id"),
            project=args.get("project"), history=args.get("history") is True,
        )

    def handle_tool_call(self, tool_name: str, args: Any) -> str:
        if tool_name != TOOL_NAME:
            return json.dumps({"ok": False, "error": f"unknown tool: {tool_name}"},
                              ensure_ascii=False)
        return json.dumps(self.run(args), ensure_ascii=False)

    # -- internals -------------------------------------------------------------

    def _search(
        self,
        query: str,
        since: Optional[str],
        until: Optional[str],
        max_results: int,
        max_chars: int,
        source: Optional[str] = None,
        *,
        agent: Optional[str] = None,
        path: Optional[str] = None,
        sort: str = "relevance",
        include_retired: bool = True,
        fuzzy: bool = False,
    ) -> dict[str, Any]:
        terms = _terms(query)
        if not terms:
            return {
                "ok": True, "source": SOURCE_MARK, "query": query,
                "since": since, "until": until,
                "hits": 0, "returned": 0, "truncated": False, "results": [],
                "note": "关键词为空，未检索。",
            }
        since_dt = _boundary(since, is_until=False)
        until_dt = _boundary(until, is_until=True)
        scope = source if source in ("all", "synthesis", "raw", "turns", "retired") else "all"
        agent_filter = safe_agent_name(agent) if agent and agent.strip() else None
        path_filter = path.strip().lower() if path and path.strip() else None
        sort_mode = sort if sort in ("relevance", "newest") else "relevance"
        query_tokens = tokenize_text(query)

        candidates: list[tuple[dict[str, Any], str, float]] = []
        # 1) 综合稿（仅在未限定时间窗、未限定特定 agent/path 或显式指定 synthesis 时查）
        if (scope == "synthesis" or (scope == "all" and since_dt is None and until_dt is None)) \
                and agent_filter is None:
            for item, text in self._collect_synthesis(path_filter):
                candidates.append((item, text, 1.15))

        # 2) RETIRED.md 冷库（可查，显式标注冷库）
        if (scope == "retired" or (include_retired and scope in ("all", "synthesis")
                                   and since_dt is None and until_dt is None)) \
                and agent_filter is None:
            for item, text in self._collect_retired(path_filter):
                candidates.append((item, text, 0.85))

        # 3) raw（含 dreaming/raw、dreaming/raw-peer、以及新全局 <home>/raw/**/*.jsonl）
        if scope in ("all", "raw", "turns"):
            seen_files: set[Path] = set()
            for dirname, kind in RAW_SOURCES:
                raw_dir = self._dreaming_dir / dirname
                if raw_dir.is_dir():
                    for fpath in sorted(raw_dir.rglob("*.jsonl")):
                        seen_files.add(fpath.resolve())
                        for item, text in self._collect_raw(
                            fpath, kind, since_dt, until_dt, agent_filter, path_filter
                        ):
                            candidates.append((item, text, 1.0))
            if self._global_raw_dir.is_dir():
                for fpath in sorted(self._global_raw_dir.rglob("*.jsonl")):
                    if fpath.resolve() in seen_files:
                        continue
                    for item, text in self._collect_raw(
                        fpath, "raw", since_dt, until_dt, agent_filter, path_filter
                    ):
                        candidates.append((item, text, 1.0))

        if scope in ("all", "raw"):
            # 4) journal + journal-peer
            for filename, kind in JOURNAL_SOURCES:
                for item, text in self._collect_journal(
                    self._dreaming_dir / filename, kind, since_dt, until_dt,
                    agent_filter, path_filter
                ):
                    candidates.append((item, text, 1.05))

            # 5) 跨 Agent 投递箱 inbox/*.jsonl
            for item, text in self._collect_inbox(since, until, agent_filter, path_filter):
                candidates.append((item, text, 1.05))

        # BM25 + 精准词组联合打分
        docs_tokens = [tokenize_text(text) for _item, text, _boost in candidates]
        raw_bm25 = bm25_scores(query_tokens, docs_tokens)

        scored: list[tuple[float, str, int, dict[str, Any]]] = []
        for idx, ((item, text, boost), bm25) in enumerate(zip(candidates, raw_bm25)):
            exact = _matches_all(text, terms)
            # 默认严守多词 AND 契约 + BM25 相关性排序；fuzzy=True 时允许 BM25 自然语言宽召回
            if not exact:
                if not fuzzy or bm25 <= 0.0:
                    continue
            score = (bm25 + (3.0 if exact else 0.0)) * boost
            if item.get("kind") == "synthesis" and len(item.get("text", "")) > max_chars > 0:
                term = _best_term_for_snippet(text, terms)
                item["text"] = item["snippet"] = _snippet(text, term)[:max_chars]
                item["excerpt"] = True
            if "snippet" not in item:
                term = _best_term_for_snippet(text, terms)
                item["snippet"] = _snippet(text, term)
            item["score"] = round(score, 4)
            ts_str = str(item.get("ts") or "")
            scored.append((score, ts_str, idx, item))

        if sort_mode == "newest":
            scored.sort(key=lambda row: (row[1], row[0]), reverse=True)
        else:
            # 默认相关度降序（同分保持扫描优先级：综合稿 > 原文 > 日志）
            scored.sort(key=lambda row: (-row[0], row[2]))

        matches = [row[3] for row in scored]
        total = len(matches)
        returned, truncated = self._apply_limits(matches, max_results, max_chars)
        note = ""
        if total == 0:
            note = (f"没有找到与关键词「{query}」相关的记忆（SYNTHESIS / RETIRED / raw / "
                    f"journal / inbox 均无命中）。如实回答不知道，不要编造。")
        elif truncated:
            note = f"命中 {total} 条，超双限只返回 {len(returned)} 条（截断）。"
        return {
            "ok": True, "source": SOURCE_MARK, "query": query,
            "since": since, "until": until,
            "hits": total, "returned": len(returned), "truncated": truncated,
            "results": returned, "note": note,
        }

    def _collect_synthesis(self, path_filter: Optional[str]) -> list[tuple[dict[str, Any], str]]:
        syn_path = self._dreams_dir / "SYNTHESIS.md"
        if not syn_path.is_file():
            return []
        try:
            from . import review
            text = review.visible(self._home, syn_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return []
        lines = text.splitlines()
        n = len(lines)
        out: list[tuple[dict[str, Any], str]] = []
        i = 0
        while i < n:
            m2 = _H2_RE.match(lines[i])
            if not m2:
                i += 1
                continue
            section = m2.group(1).strip()
            sec_end = i + 1
            while sec_end < n and not _H2_RE.match(lines[sec_end]):
                sec_end += 1
            if section == "索引":
                i = sec_end
                continue
            h3_positions = [k for k in range(i + 1, sec_end) if _H3_RE.match(lines[k])]
            if h3_positions:
                for idx_pos, start in enumerate(h3_positions):
                    end = h3_positions[idx_pos + 1] if idx_pos + 1 < len(h3_positions) else sec_end
                    title = _H3_RE.match(lines[start]).group(1).strip()  # type: ignore[union-attr]
                    body_lines = list(lines[start + 1:end])
                    while body_lines and not body_lines[-1].strip():
                        body_lines.pop()
                    body = "\n".join(body_lines)
                    if body.startswith("〔详见归档 "):
                        from .capacity import expand
                        try:
                            body = expand(self._home, title, body)
                        except (ValueError, OSError, KeyError, TypeError):
                            continue
                    full_text = f"### {title}\n" + body if body else f"### {title}"
                    haystack = f"{section}\n{full_text}"
                    if path_filter and path_filter not in haystack.lower():
                        continue
                    num_m = _ENTRY_NUM_RE.match(title)
                    entry_id = num_m.group(1) if num_m else ""
                    out.append(({
                        "kind": "synthesis",
                        "layer": "综合稿",
                        "section": section,
                        "entry": title,
                        "entry_id": entry_id,
                        "citation": f"SYNTHESIS.md · {section} > {title}",
                        "text": full_text,
                        "snippet": full_text,
                    }, haystack))
            else:
                body_lines = list(lines[i + 1:sec_end])
                while body_lines and not body_lines[-1].strip():
                    body_lines.pop()
                full_text = f"## {section}\n" + "\n".join(body_lines) if body_lines else f"## {section}"
                if path_filter and path_filter not in full_text.lower():
                    i = sec_end
                    continue
                out.append(({
                    "kind": "synthesis",
                    "layer": "综合稿",
                    "section": section,
                    "entry": "",
                    "entry_id": "",
                    "citation": f"SYNTHESIS.md · {section}",
                    "text": full_text,
                    "snippet": full_text,
                }, full_text))
            i = sec_end
        return out

    def _collect_retired(self, path_filter: Optional[str]) -> list[tuple[dict[str, Any], str]]:
        out: list[tuple[dict[str, Any], str]] = []
        for entry in load_retired_entries(self._home):
            if entry.get("restored"):
                continue
            name = str(entry.get("name") or "").strip()
            section = str(entry.get("section") or "").strip()
            body = str(entry.get("body") or "").strip()
            retired_at = str(entry.get("retired_at") or "")
            reason = str(entry.get("reason") or "")
            full_text = f"### {name}\n{body}" if body else f"### {name}"
            haystack = f"{section}\n{full_text}"
            if path_filter and path_filter not in haystack.lower():
                continue
            out.append(({
                "kind": "retired",
                "layer": "冷库(RETIRED)",
                "section": section,
                "entry": name,
                "retired_at": retired_at,
                "reason": reason,
                "citation": f"RETIRED.md · {section} > {name}",
                "text": full_text,
                "snippet": full_text,
            }, haystack))
        return out

    def _source_ref(self, path: Path, line: str, field: str) -> str:
        relative = path.relative_to(self._home).as_posix()
        key = json.dumps([relative, line, field], ensure_ascii=False)
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def trace(self, ref: str, show_text: bool = False) -> dict:
        """Resolve only current records under the same root. Never interpret a ref as a path."""
        if self._reader is not None:
            return {"ok": False, "error": "unavailable"}
        if not re.fullmatch(r"[0-9a-f]{64}", ref):
            return {"ok": False, "error": "invalid_ref"}
        roots = [self._dreaming_dir / directory for directory, _ in RAW_SOURCES]
        for root in roots + [self._global_raw_dir]:
            if root.is_symlink() or not root.resolve().is_relative_to(self._home.resolve()):
                continue
            for path in root.rglob("*.jsonl"):
                try:
                    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(self._home.resolve()):
                        continue
                    text = corrections.view(path, path.read_text(encoding="utf-8"))
                    for position, line in enumerate(text.splitlines(), 1):
                        line = line.strip()
                        if not line:
                            continue
                        for field in ("user", "assistant"):
                            if self._source_ref(path, line, field) != ref:
                                continue
                            row = json.loads(line)
                            if not isinstance(row, dict) or row.get("type") != "turn":
                                continue
                            result = {k: row[k] for k in ("turn", "ts", "agent", "source_line",
                                                         "corrected_through") if k in row}
                            result.update(ok=True, field=field, source_ref=ref, view_line=position)
                            result.setdefault("turn", None)
                            if show_text:
                                result["text"] = row.get(field, "")
                            return result
                except (OSError, ValueError, RuntimeError):
                    continue
        return {"ok": False, "error": "missing_or_changed"}

    def _collect_raw(
        self,
        fpath: Path,
        kind: str,
        since_dt: Optional[datetime.datetime],
        until_dt: Optional[datetime.datetime],
        agent_filter: Optional[str],
        path_filter: Optional[str],
    ) -> list[tuple[dict[str, Any], str]]:
        out: list[tuple[dict[str, Any], str]] = []
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return out
        text = corrections.view(fpath, text)
        # 若文件位于 <home>/raw/<agent>/<file>.jsonl，推断默认 agent 名
        inferred_agent = ""
        try:
            rel = fpath.relative_to(self._global_raw_dir)
            if len(rel.parts) >= 2:
                inferred_agent = safe_agent_name(rel.parts[0])
        except ValueError:
            pass

        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "turn":
                continue
            ts = _parse_ts(obj.get("ts"))
            if ts is None or not _in_range(ts, since_dt, until_dt):
                continue
            rec_agent = safe_agent_name(str(obj.get("agent") or inferred_agent)) if (
                obj.get("agent") or inferred_agent
            ) else ""
            if agent_filter and rec_agent != agent_filter:
                continue
            rec_path = str(obj.get("path") or obj.get("cwd") or "")
            if path_filter and path_filter not in rec_path.lower():
                continue
            sid = str(obj.get("session_id") or "")
            turn = obj.get("turn")
            rel_file = (
                f"{kind.replace('_', '-')}/{fpath.name}"
                if kind in ("raw", "raw_peer") else fpath.name
            )
            for field in ("user", "assistant"):
                raw_content = str(obj.get(field) or "")
                cleaned = strip_tool_noise(raw_content).strip()
                if not cleaned:
                    continue
                item: dict[str, Any] = {
                    "kind": kind,
                    "file": rel_file,
                    "session_id": sid,
                    "ts": str(obj.get("ts") or ""),
                    "turn": turn,
                    "field": field,
                }
                item["source_ref"] = self._source_ref(fpath, line, field)
                if "corrected_through" in obj:
                    item["corrected_through"] = obj["corrected_through"]
                    item["source_line"] = obj.get("source_line")
                if rec_agent:
                    item["agent"] = rec_agent
                if rec_path:
                    item["path"] = rec_path
                out.append((item, cleaned))
        return out

    def _collect_journal(
        self,
        fpath: Path,
        kind: str,
        since_dt: Optional[datetime.datetime],
        until_dt: Optional[datetime.datetime],
        agent_filter: Optional[str],
        path_filter: Optional[str],
    ) -> list[tuple[dict[str, Any], str]]:
        out: list[tuple[dict[str, Any], str]] = []
        if not fpath.is_file():
            return out
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return out
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            ts = _parse_ts(obj.get("ts"))
            if ts is None or not _in_range(ts, since_dt, until_dt):
                continue
            rec_agent = safe_agent_name(str(obj.get("agent") or "")) if obj.get("agent") else ""
            if agent_filter and rec_agent != agent_filter:
                continue
            content = str(obj.get("text") or "").strip()
            if not content:
                continue
            rec_path = str(obj.get("path") or "")
            if path_filter and path_filter not in rec_path.lower() and path_filter not in content.lower():
                continue
            item: dict[str, Any] = {
                "kind": kind,
                "file": fpath.name,
                "session_id": str(obj.get("session_id") or ""),
                "ts": str(obj.get("ts") or ""),
                "type": str(obj.get("type") or ""),
                "key": journal_key(obj),
                "turn": None,
                "field": "text",
            }
            if rec_agent:
                item["agent"] = rec_agent
            out.append((item, content))
        return out

    def _collect_inbox(
        self,
        since: Optional[str],
        until: Optional[str],
        agent_filter: Optional[str],
        path_filter: Optional[str],
    ) -> list[tuple[dict[str, Any], str]]:
        out: list[tuple[dict[str, Any], str]] = []
        for obj in read_inbox(self._home, agent=agent_filter, since=since, until=until):
            content = str(obj.get("text") or "").strip()
            if not content:
                continue
            rec_path = str(obj.get("path") or "")
            if path_filter and path_filter not in rec_path.lower() and path_filter not in content.lower():
                continue
            rec_agent = str(obj.get("agent") or "")
            item: dict[str, Any] = {
                "kind": "inbox",
                "layer": f"投递箱({rec_agent})" if rec_agent else "投递箱",
                "file": f"inbox/{rec_agent}.jsonl" if rec_agent else "inbox",
                "agent": rec_agent,
                "session_id": str(obj.get("session_id") or ""),
                "ts": str(obj.get("ts") or ""),
                "type": str(obj.get("type") or ""),
                "turn": None,
                "field": "text",
            }
            if rec_path:
                item["path"] = rec_path
            out.append((item, content))
        return out

    def _apply_limits(self, matches: list[dict[str, Any]], max_results: int,
                      max_chars: int) -> tuple[list[dict[str, Any]], bool]:
        kept: list[dict[str, Any]] = []
        used = 0
        for m in matches:
            if len(kept) >= max_results:
                break
            size = len(m["snippet"])
            if kept and used + size > max_chars:
                break
            kept.append(m)
            used += size
        return kept, len(kept) < len(matches)


def _in_range(ts: datetime.datetime, since_dt: Optional[datetime.datetime],
              until_dt: Optional[datetime.datetime]) -> bool:
    if since_dt is not None and ts < since_dt:
        return False
    if until_dt is not None and ts > until_dt:
        return False
    return True
