"""醒时原文检索工具：只读检索 dreaming 原文。

Contract:
- 按关键词 + 时间范围搜本机：
  - ``dreaming/raw/*.jsonl``（本机会话原文）
  - ``dreaming/raw-peer/*.jsonl``（peer 同步来的副本）
  - ``dreaming/journal.jsonl`` + ``dreaming/journal-peer.jsonl``
- 返回带会话 id 与时间出处的片段。
- **只读**：不写任何文件、不改任何状态（本模块没有任何写路径）。
- 单次返回条数与总字符双限（初值实现方提案：``max_results=20``、``max_chars=8000``）。
- 结果来源标注「原文检索」。
- 搜不到如实返回空结果 + note，**不编造**。

No threads; pure file read on the caller's thread. Every public method never raises.
"""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from typing import Any, Optional

from .strength import journal_key  # journal 命中带稳定 key，供强度账记「被用」

TOOL_NAME = "dreaming_search"

RAW_DIRNAME = "raw"
RAW_PEER_DIRNAME = "raw-peer"
JOURNAL_FILENAME = "journal.jsonl"
PEER_JOURNAL_FILENAME = "journal-peer.jsonl"

# 双限默认值：
DEFAULT_MAX_RESULTS = 20   # 单次返回条数上限
DEFAULT_MAX_CHARS = 8000   # 单次返回片段总字符上限
# 每条命中的片段在首个命中词前后各保留的上下文字符数
SNIPPET_CONTEXT = 120

SOURCE_MARK = "原文检索"

# 工具 schema（裸 name/description/parameters，宿主 normalize 口径）
TOOL_DESCRIPTION = (
    "在本地 dreaming 记忆里按关键词检索（只读，不写任何文件、不改任何状态）。"
    "同时搜 SYNTHESIS.md 综合稿（按节/按条目返回全文与出处）、raw 会话原文（含 peer 同步副本）"
    "与 journal 通气日志，结果标明来源层。可选 source 限定来源（all/synthesis/raw），"
    "可选 since/until 限定原文与日志的时间范围（YYYY-MM-DD 或带时区 ISO）。"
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
                "description": "关键词，可多个（空格分隔，全部命中才算，大小写不敏感）",
            },
            "source": {
                "type": "string",
                "enum": ["all", "synthesis", "raw"],
                "description": "可选：检索来源层，all=综合稿+原文+日志（默认）/ synthesis=仅综合稿 / raw=仅原文与日志",
            },
            "since": {
                "type": "string",
                "description": "起始时间（含）：YYYY-MM-DD 或带时区 ISO，可省略",
            },
            "until": {
                "type": "string",
                "description": "结束时间（含）：YYYY-MM-DD 或带时区 ISO，可省略",
            },
        },
        "required": ["query"],
    },
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")
_ENTRY_NUM_RE = re.compile(r"^(\d+)[\.、\s]")

# (目录/文件名, 结果 kind, 行类型) —— 遍历顺序：本机 raw → peer raw → 本机 journal → peer journal
RAW_SOURCES = (
    (RAW_DIRNAME, "raw"),
    (RAW_PEER_DIRNAME, "raw_peer"),
)
JOURNAL_SOURCES = (
    (JOURNAL_FILENAME, "journal"),
    (PEER_JOURNAL_FILENAME, "journal_peer"),
)


def _to_aware(dt: datetime.datetime) -> datetime.datetime:
    """Naive datetime 视为本地时区（raw/journal 的 ts 都是带本地偏移的 aware 值）。"""
    return dt if dt.tzinfo is not None else dt.astimezone()


def _boundary(value: Any, is_until: bool) -> Optional[datetime.datetime]:
    """把 since/until 归一成 aware datetime（含）；YYYY-MM-DD 按本地日界；非法 → None。"""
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


def _snippet(text: str, term: str, context: int = SNIPPET_CONTEXT) -> str:
    pos = text.lower().find(term.lower())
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

    def __init__(self, home: Path | str) -> None:
        self._home = Path(home)
        self._dreaming_dir = self._home / "dreaming"
        self._dreams_dir = self._home / "dreams"

    # -- public (never raises) ------------------------------------------------

    def search(
        self,
        query: str,
        since: Optional[str] = None,
        until: Optional[str] = None,
        max_results: int = DEFAULT_MAX_RESULTS,
        max_chars: int = DEFAULT_MAX_CHARS,
        source: Optional[str] = None,
    ) -> dict[str, Any]:
        """检索综合稿、raw 原文与 journal 记事，返回带来源层与出处的结果；永远不写文件。"""
        try:
            return self._search(query, since, until, max_results, max_chars, source=source)
        except Exception as exc:  # 只读工具也要兜底：绝不抛进对话轮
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
        return self.search(
            query.strip(),
            since=args.get("since") if isinstance(args.get("since"), str) else None,
            until=args.get("until") if isinstance(args.get("until"), str) else None,
            source=args.get("source") if isinstance(args.get("source"), str) else None,
        )

    def handle_tool_call(self, tool_name: str, args: Any) -> str:
        """路由 provider 工具调用；返回 JSON 字符串（宿主硬要求）；绝不抛。"""
        if tool_name != TOOL_NAME:
            return json.dumps({"ok": False, "error": f"unknown tool: {tool_name}"},
                              ensure_ascii=False)
        return json.dumps(self.run(args), ensure_ascii=False)

    # -- internals -------------------------------------------------------------

    def _search(self, query: str, since: Optional[str], until: Optional[str],
                max_results: int, max_chars: int,
                source: Optional[str] = None) -> dict[str, Any]:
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
        scope = source if source in ("all", "synthesis", "raw") else "all"

        matches: list[dict[str, Any]] = []
        # 1) 综合稿（按节 / 按条目返回全文；仅在未限定时间窗或显式指定 synthesis 时查）
        if scope == "synthesis" or (scope == "all" and since_dt is None and until_dt is None):
            matches.extend(self._scan_synthesis(terms))
        # 2) raw 与 journal（原文检索与记事检索）
        if scope in ("all", "raw"):
            for dirname, kind in RAW_SOURCES:
                raw_dir = self._dreaming_dir / dirname
                if not raw_dir.is_dir():
                    continue
                for path in sorted(raw_dir.glob("*.jsonl")):
                    matches.extend(self._scan_raw(path, kind, terms, since_dt, until_dt))
            for filename, kind in JOURNAL_SOURCES:
                matches.extend(self._scan_journal(
                    self._dreaming_dir / filename, kind, terms, since_dt, until_dt))

        total = len(matches)
        returned, truncated = self._apply_limits(matches, max_results, max_chars)
        note = ""
        if total == 0:
            note = (f"没有找到与关键词「{query}」相关的记忆（SYNTHESIS / raw / raw-peer / "
                    f"journal / journal-peer 均无命中）。如实回答不知道，不要编造。")
        elif truncated:
            note = f"命中 {total} 条，超双限只返回 {len(returned)} 条（截断）。"
        return {
            "ok": True, "source": SOURCE_MARK, "query": query,
            "since": since, "until": until,
            "hits": total, "returned": len(returned), "truncated": truncated,
            "results": returned, "note": note,
        }

    def _scan_synthesis(self, terms: list[str]) -> list[dict[str, Any]]:
        """检索 dreams/SYNTHESIS.md：按条目（###）或无子条目的整节（##）返回全文与出处。"""
        syn_path = self._dreams_dir / "SYNTHESIS.md"
        if not syn_path.is_file():
            return []
        try:
            text = syn_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        lines = text.splitlines()
        n = len(lines)
        out: list[dict[str, Any]] = []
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
            # 找本节下的所有 ### 条目
            h3_positions = [k for k in range(i + 1, sec_end) if _H3_RE.match(lines[k])]
            if h3_positions:
                for idx_pos, start in enumerate(h3_positions):
                    end = h3_positions[idx_pos + 1] if idx_pos + 1 < len(h3_positions) else sec_end
                    title = _H3_RE.match(lines[start]).group(1).strip()  # type: ignore[union-attr]
                    body_lines = list(lines[start + 1:end])
                    while body_lines and not body_lines[-1].strip():
                        body_lines.pop()
                    full_text = f"### {title}\n" + "\n".join(body_lines) if body_lines else f"### {title}"
                    haystack = f"{section}\n{full_text}"
                    if _matches_all(haystack, terms):
                        num_m = _ENTRY_NUM_RE.match(title)
                        entry_id = num_m.group(1) if num_m else ""
                        out.append({
                            "kind": "synthesis",
                            "layer": "综合稿",
                            "section": section,
                            "entry": title,
                            "entry_id": entry_id,
                            "citation": f"SYNTHESIS.md · {section} > {title}",
                            "text": full_text,
                            "snippet": full_text,
                        })
            else:
                body_lines = list(lines[i + 1:sec_end])
                while body_lines and not body_lines[-1].strip():
                    body_lines.pop()
                full_text = f"## {section}\n" + "\n".join(body_lines) if body_lines else f"## {section}"
                if _matches_all(full_text, terms):
                    out.append({
                        "kind": "synthesis",
                        "layer": "综合稿",
                        "section": section,
                        "entry": "",
                        "entry_id": "",
                        "citation": f"SYNTHESIS.md · {section}",
                        "text": full_text,
                        "snippet": full_text,
                    })
            i = sec_end
        return out

    def _scan_raw(self, path: Path, kind: str, terms: list[str],
                  since_dt: Optional[datetime.datetime],
                  until_dt: Optional[datetime.datetime]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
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
            if not isinstance(obj, dict) or obj.get("type") != "turn":
                continue
            ts = _parse_ts(obj.get("ts"))
            if ts is None or not _in_range(ts, since_dt, until_dt):
                continue
            sid = str(obj.get("session_id") or "")
            turn = obj.get("turn")
            for field in ("user", "assistant"):
                content = str(obj.get(field) or "")
                if not content or not _matches_all(content, terms):
                    continue
                out.append({
                    "kind": kind,
                    "file": f"{kind.replace('_', '-')}/{path.name}"
                             if kind in ("raw", "raw_peer") else path.name,
                    "session_id": sid,
                    "ts": str(obj.get("ts") or ""),
                    "turn": turn,
                    "field": field,
                    "snippet": _snippet(content, terms[0]),
                })
        return out

    def _scan_journal(self, path: Path, kind: str, terms: list[str],
                      since_dt: Optional[datetime.datetime],
                      until_dt: Optional[datetime.datetime]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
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
            content = str(obj.get("text") or "")
            if not content or not _matches_all(content, terms):
                continue
            out.append({
                "kind": kind,
                "file": path.name,
                "session_id": str(obj.get("session_id") or ""),
                "ts": str(obj.get("ts") or ""),
                "type": str(obj.get("type") or ""),
                "key": journal_key(obj),  # 稳定标识，供强度账记「被用」
                "turn": None,
                "field": "text",
                "snippet": _snippet(content, terms[0]),
            })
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
