"""记忆冷热分层——退休判定层 + RETIRED.md 读写。

判定（批次 1）：

- ``extract_keywords(name, body)``     条目的检索关键词（3–6 个词，去重保序）
- ``load_retire_state`` / ``save_retire_state``   旁路状态 ``dreams/retire_state.json``
- ``score_hits(entry, day_material)``  用当天素材给一条**退休条目**打分（实义命中）
- ``analyze``                          每晚 prep 的入口：算出 ``retired_hits`` 与
                                       ``retire_candidates``，并推进 ``zero_streak``

搬移（批次 2）：``parse_retired`` / ``upsert_retired`` / ``remove_retired`` /
``render_retired`` / ``write_retired_text`` —— 关卡层的 retire / restore 只借用这些
纯文本操作，落盘时机由 ``core.dream`` 决定（整份体检过关后才写）。

**红线**：``extract_keywords`` / ``upsert_retired`` / ``remove_retired`` 只搬运、不改条目
正文一个字；条目搬回综合稿后直接从 ``RETIRED.md`` 移除，不再留底稿。

状态文件结构（任务书 3.4）::

    {"version": 1,
     "entries": {"<条目名>": {"section": ..., "keywords": [...],
                              "keywords_version": 1,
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
# 本体模式「事实区」二级节标题（裁定④）：整节豁免 25 晚零命中自动退休
FACTS_SECTION_TITLE = "事实区"

# 退休阈值：连续零命中晚数 ≥ 25 晚 → 进入 retire_candidates（任务书 3.4）
RETIRE_STREAK_THRESHOLD = 25
# 实义命中：不同关键词数 ≥ 2 或 命中会话数 ≥ 2（任务书 3.3）
HIT_MIN_KEYWORDS = 2
HIT_MIN_SESSIONS = 2

KEYWORDS_MIN = 3
KEYWORDS_MAX = 6
# 关键词抽取算法版本：写进 retire_state.json 每条；读到版本不符 / 缺字段 → 重新抽取并覆盖
# v2：关键词分型（specific / generic），命中判定改用实义词门槛（批次 4）
KEYWORDS_VERSION = 2

# 关键词分型（批次 4）
SPECIFIC = "specific"
GENERIC = "generic"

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
    # 泛词/顺序词（任务书批次 2 附加要求点名：先、还 这类不进结果）
    "先", "还", "但", "一定", "这次", "那些",
})

# 首尾都不该出现的功能字：以它们开头的片段（如「想面」「但砍」）或结尾的（「第一天防到」）
# 一律整段丢弃，不做截断。
_EDGE_JUNK: frozenset[str] = frozenset(
    "到从把被让给向对和与及而就也都还很太更最要会能得着过了的地在是有着没不又再才想个但使跟于以为"
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
# 英文专有词：≥3 字符（fastapi / redis / postgres）
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+-]{2,}")
# 引号短语（「」与 “”）
_QUOTE_RE = re.compile(r"「([^」\n]{1,40})」|“([^”\n]{1,40})”")
# Markdown 标记：抽取前一律剥掉（**、`、#、引号本身也剥，只留里面的字）
_MARK_RE = re.compile(r"[*`#「」『』“”‘’]")

_SEG_MIN, _SEG_MAX = 2, 6      # 单个中文片段只收 2–6 字，超长整段丢弃（绝不截断）
_QUOTE_MAX = 12                # 引号短语去标记后 ≤12 字才收

_STOPWORDS_SORTED = sorted(STOPWORDS, key=len, reverse=True)
_STOP_SINGLE_CHARS = frozenset(w for w in STOPWORDS if len(w) == 1)
_STOP_BY_FIRST: dict[str, list[str]] = {}
for _word in _STOPWORDS_SORTED:
    _STOP_BY_FIRST.setdefault(_word[0], []).append(_word)

# 通用词表（批次 4）：命中它们**不能**单独构成「当天又提到这条」。
#
# - 中文侧：抽象动词/形容词/泛化名词（「成功」「实际」「包含」…）。这类词每晚都会出现，
#   命中了也不说明这条记忆还被需要。
# - 拉丁侧：本域无处不在的宿主与通用术语（hermes / dreamory / token / skill …）。
#   它们同样是「每天都会出现」的词，区分度为零；真正的专有词（ECONNRESET、SOUL.md、
#   fastapi、postgres）不在表里，仍按 specific 算。
#
# 表外一律当具体词（含「夸克」「闲鱼」「杜比视界」这类非通用中文名词）。判断标准是
# 「这个词能否说明具体在讲哪件事」，拿不准时偏 specific：宁可多 retire 一次人工复核，
# 也不让一句话里两个泛词把条目永久钉住。
GENERIC_TERMS: frozenset[str] = frozenset({
    # 抽象动词 / 形容词
    "成功", "失败", "包含", "实际", "回答", "回声", "验证", "检查", "操作", "切换",
    "切换类操作", "做完", "好用", "看见", "推断", "反复问", "果断", "做准备",
    "开始", "完成", "结束", "继续", "保持", "确认", "理解", "明白", "关注",
    "需要", "想要", "觉得", "认为", "看到", "听到", "说到", "做到",
    # 泛化名词 / 度量
    "半天", "问题", "方法", "方案", "步骤", "情况", "状态", "内容", "结果",
    "原因", "过程", "方式", "东西", "事情", "部分", "全部", "方面", "标准",
    "第一标准", "时候", "时间", "地方", "样子", "感觉",
    # 虚化修饰
    "一定", "每次", "每天", "长期", "短期", "具体", "明确", "重要", "简单", "复杂",
    "可能", "直接", "自动", "手动", "仍然成立", "旧版保留",
    # 本域通用拉丁名（宿主 / 通用术语，每晚都出现）
    "hermes", "dreamory", "token", "skill", "agent", "session", "memory",
})


def classify_keyword(word: str) -> str:
    """给一个关键词打类型：``specific``（能指向具体事物）或 ``generic``（泛词）。

    规则（批次 4）：

    - 在 :data:`GENERIC_TERMS` 里的 → generic（表优先，避免「成功」因出自引号就算专有词）
    - 含拉丁字母 ≥3 字符、或带 ``.`` / ``_`` / ``-`` 的标识符（``SOUL.md``、``my-service``、
      ``ECONNRESET``）→ specific；过短的（``ok``、``ai``）无区分度 → generic
    - 纯中文：表外的按非通用名词算 → specific
    """
    text = _strip_marks(str(word or "")).strip()
    if not text:
        return GENERIC
    if text.lower() in GENERIC_TERMS:
        return GENERIC
    if re.search(r"[A-Za-z]", text):
        if len(text) >= 3 or any(ch in text for ch in "._-"):
            return SPECIFIC
        return GENERIC
    if _CJK_RE.search(text):
        return SPECIFIC
    return GENERIC


def keyword_types(words: Iterable[str]) -> dict[str, str]:
    """关键词列表 → ``{词: specific/generic}``（去重保序不丢词）。"""
    return {str(w).strip(): classify_keyword(w) for w in words or () if str(w).strip()}


def has_specific_keyword(words: Iterable[str]) -> bool:
    """这条条目有没有一个能指向具体事物的关键词；没有就不参与自动退休。"""
    return any(t == SPECIFIC for t in keyword_types(words).values())


def _today(now: Optional[datetime.date] = None) -> str:
    if now is not None:
        return now.isoformat()
    return datetime.date.today().isoformat()


def retire_state_path(home: Path | str) -> Path:
    return Path(home) / "dreams" / RETIRE_STATE_FILENAME


def retired_path(home: Path | str) -> Path:
    return Path(home) / "dreams" / RETIRED_FILENAME


def _strip_marks(text: str) -> str:
    """剥掉 Markdown / 引号标记，只留文字（关键词必须能对上干净正文）。"""
    return _MARK_RE.sub("", str(text or ""))


def _cut_on_stopwords(chunk: str) -> list[str]:
    """一段连续中文按停用词边界切开（停用词本身不留在任何片段里）。"""
    segs: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(chunk):
        hit = ""
        for word in _STOP_BY_FIRST.get(chunk[i], ()):
            if chunk.startswith(word, i):
                hit = word
                break
        if hit:
            if buf:
                segs.append("".join(buf))
                buf = []
            i += len(hit)
            continue
        buf.append(chunk[i])
        i += 1
    if buf:
        segs.append("".join(buf))
    return segs


def _segments(text: str) -> list[str]:
    """中文片段：先剥标记，再按中文标点/空白切，再按停用词切。不做任何截断。"""
    out: list[str] = []
    for run in _CJK_RE.findall(_strip_marks(text)):
        out.extend(_cut_on_stopwords(run))
    return out


def _usable_segment(seg: str) -> bool:
    """整段可用：长度 2–6 且首尾都是实义字（不做截断，不合就整段丢）。"""
    if not (_SEG_MIN <= len(seg) <= _SEG_MAX):
        return False
    if seg in STOPWORDS:
        return False
    if seg[0] in _STOP_SINGLE_CHARS or seg[-1] in _STOP_SINGLE_CHARS:
        return False
    return seg[0] not in _EDGE_JUNK and seg[-1] not in _EDGE_JUNK


def _quoted_phrases(text: str) -> list[str]:
    """引号内短语（去标记后 ≤12 字；超长整条丢弃，不截断）。"""
    out: list[str] = []
    for m in _QUOTE_RE.finditer(str(text or "")):
        phrase = _strip_marks(m.group(1) or m.group(2) or "").strip()
        if 2 <= len(phrase) <= _QUOTE_MAX:
            out.append(phrase)
    return out


def extract_keywords(name: str, body: str = "", *,
                     min_words: int = KEYWORDS_MIN,
                     max_words: int = KEYWORDS_MAX) -> list[str]:
    """抽取条目关键词：条目名实义片段 > 正文英文专有词 > 引号短语 > 正文实义片段。

    去重保序，取 3–6 个；**只产原文里能找到的完整片段**，绝不产出截断词。
    没有分词器依赖，走确定性启发式。
    """
    name = str(name or "")
    body = str(body or "")
    ordered: list[str] = []
    seen: set[str] = set()

    def push(word: str) -> None:
        word = _strip_marks(word).strip()
        if not (_SEG_MIN <= len(word) <= _QUOTE_MAX):
            return
        if word in STOPWORDS:
            return
        key = word.lower()
        if key in seen:
            return
        seen.add(key)
        ordered.append(word)

    # ① 条目名里的实义片段（2–6 字，去停用词）+ 英文词
    for seg in _segments(name):
        if _usable_segment(seg):
            push(seg)
    for latin in _LATIN_RE.findall(_strip_marks(name)):
        push(latin)

    # ② 正文里的英文专有词（≥3 字符）
    if len(ordered) < max_words:
        for latin in _LATIN_RE.findall(_strip_marks(body[:4000])):
            push(latin)
            if len(ordered) >= max_words:
                break

    # ③ 引号内短语（条目名优先，其次正文）
    if len(ordered) < max_words:
        for phrase in _quoted_phrases(name) + _quoted_phrases(body[:4000]):
            push(phrase)
            if len(ordered) >= max_words:
                break

    # ④ 正文实义片段（补足 3–6 个；仍然只收完整 2–6 字片段）
    if len(ordered) < max_words:
        for seg in _segments(body[:4000]):
            if _usable_segment(seg):
                push(seg)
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
        words = [str(k) for k in keywords if str(k).strip()] if isinstance(keywords, list) else []
        raw_types = rec.get("keywords_type")
        types = ({str(k): str(v) for k, v in raw_types.items()
                  if str(v) in (SPECIFIC, GENERIC)} if isinstance(raw_types, dict) else {})
        # 旧账 / 缺分型 → 就地从关键词补算，别让老数据漏掉门槛
        if set(types) != set(words):
            types = keyword_types(words)
        eligible = rec.get("auto_retire_eligible")
        clean[str(name)] = {
            "section": str(rec.get("section") or ""),
            "keywords": words,
            "keywords_type": types,
            "auto_retire_eligible": (eligible if isinstance(eligible, bool)
                                     else any(t == SPECIFIC for t in types.values())),
            "keywords_version": _as_int(rec.get("keywords_version")),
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
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_RETIRED_SECTION_TITLE = "退休条目"

RETIRED_PREAMBLE = (
    "# RETIRED · 退休条目库\n\n"
    "> 不进每轮注入。条目原样搬入，正文一字不改。\n"
    "> 搬回综合稿时从本文件移除该条目，不再保留底稿。\n\n"
    "## 退休条目\n"
)


def parse_retired(text: str) -> list[dict[str, Any]]:
    """解析 RETIRED.md 的「退休条目」节 → [{name, section, retired_on, keywords,
    last_hit, restored, restored_on, body}]。正文原样保留（不做任何清理）。

    元信息只认小标题之后、第一个空行之前那段；正文里以 ``- `` 开头的行一律算正文
    （条目正文里的列表不能被当成元信息吞掉）。
    """
    entries: list[dict[str, Any]] = []
    section = ""
    current: Optional[dict[str, Any]] = None
    body_lines: list[str] = []
    in_meta = False

    def flush() -> None:
        nonlocal current, body_lines, in_meta
        if current is None:
            return
        current["body"] = "\n".join(body_lines).strip()
        entries.append(current)
        current, body_lines, in_meta = None, [], False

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
                           "keywords": [], "last_hit": "", "restored": False,
                           "restored_on": "", "body": ""}
                in_meta = True
            continue
        if current is None:
            continue
        if in_meta:
            if not line.strip():
                in_meta = False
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
                    found = _DATE_RE.search(value)
                    current["restored_on"] = found.group(1) if found else value
                continue
            if line.lstrip().startswith("- "):
                continue  # 元信息区里未来扩展的行，不算正文
            in_meta = False  # 没有空行的旧格式：这一行就是正文首行
            body_lines.append(line)
            continue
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


def load_retired_text(home: Path | str) -> str:
    """读 ``dreams/RETIRED.md`` 原文；不存在 → 空串（只读，不创建）。"""
    try:
        return retired_path(home).read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, OSError):
        return ""


# ---------------------------------------------------------------------------
# RETIRED.md 写入（批次 2 关卡层：搬入 / 恢复移除）
#
# 红线：正文一字不改；搬回综合稿后从 RETIRED.md 移除；同名再次退休更新元信息，不新增重复条目。
# ---------------------------------------------------------------------------

def _retired_prefix(text: str) -> str:
    """保留 ``## 退休条目`` 之前的抬头（含该行）；文件不存在/格式不认识 → 默认抬头。"""
    if not text or not text.strip():
        return RETIRED_PREAMBLE
    heading = f"## {_RETIRED_SECTION_TITLE}"
    idx = text.find(heading)
    if idx < 0:
        return RETIRED_PREAMBLE
    end = text.find("\n", idx)
    return text[: end + 1] if end >= 0 else text


def _render_entry(entry: dict[str, Any]) -> str:
    body_lines = list(entry.get("body_lines") or [])
    if not body_lines:
        body_lines = str(entry.get("body") or "").split("\n")
    lines = [
        f"### {entry['name']}",
        f"- 原节：{entry.get('section', '')}",
        f"- 退休：{entry.get('retired_on', '')}",
        f"- 关键词：{'、'.join(entry.get('keywords') or [])}",
        f"- 最近命中：{entry.get('last_hit') or '无'}",
    ]
    if entry.get("restored_on"):
        lines.append(f"- 恢复：{entry['restored_on']}")
    lines.append("")
    lines.extend(body_lines)
    return "\n".join(lines)


def render_retired(entries: Iterable[dict[str, Any]], preamble: Optional[str] = None) -> str:
    """把条目列表渲染成 RETIRED.md 全文（抬头 + 「退休条目」节）。"""
    head = RETIRED_PREAMBLE if preamble is None else preamble
    blocks = [_render_entry(e) for e in entries]
    text = head.rstrip("\n")
    if blocks:
        text += "\n\n" + "\n\n".join(blocks)
    return text.rstrip("\n") + "\n"


def upsert_retired(text: str, entry: dict[str, Any]) -> str:
    """把一条退休条目写进 RETIRED.md：同名 → 更新元信息与正文、清「恢复」标记，不新增重复条目。"""
    entries = parse_retired(text)
    preamble = _retired_prefix(text)
    for i, existing in enumerate(entries):
        if existing["name"] != entry["name"]:
            continue
        merged = dict(existing)
        for key in ("section", "retired_on", "keywords", "last_hit", "body_lines"):
            if key in entry:
                merged[key] = entry[key]
        merged["restored_on"] = ""  # 再次退休：条目重新生效，恢复标记必须清掉
        merged["restored"] = False
        entries[i] = merged
        return render_retired(entries, preamble)
    entries.append(dict(entry))
    return render_retired(entries, preamble)


def remove_retired(text: str, name: str) -> str:
    """把已恢复回综合稿的条目从 RETIRED.md 移除（不动其余条目）。"""
    entries = parse_retired(text)
    preamble = _retired_prefix(text)
    kept = [existing for existing in entries if existing["name"] != name]
    if len(kept) == len(entries):
        return text
    return render_retired(kept, preamble)


def write_retired_text(home: Path | str, text: str) -> bool:
    """原子落盘 ``dreams/RETIRED.md``；失败返回 False（由调用方决定是否拒收）。"""
    path = retired_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def drop_retire_state_entry(home: Path | str, name: str) -> None:
    """条目搬出综合稿（退休 / 恢复）后把它的 streak 账从 retire_state.json 摘掉；失败静默。

    账只跟综合稿正文里的条目走：留下旧 streak 会让同名条目以后被加回来时直接误判退休。
    """
    state = load_retire_state(home)
    entries = state.get("entries") or {}
    if name in entries:
        entries.pop(name, None)
        save_retire_state(home, state)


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
    """用当天素材给一条条目打分（批次 4 口径）。

    ``entry`` 须含 ``name`` 与 ``keywords``（可带 ``keywords_type``）；``day_material`` =
    :func:`build_day_material` 的返回值。

    实义命中 = **specific 命中 ≥ 1** 且（总命中 ≥ 2 **或** 跨 ≥ 2 会话）。
    只有泛词（「成功」「实际」「hermes」…）命中 → 不算命中：这类词每晚都有，命中它们
    不说明这条记忆还被需要。没有 specific 关键词的条目永远不会命中。
    返回 ``{"name", "hits", "specific_hits", "sessions", "hit"}``。
    """
    name = str((entry or {}).get("name") or "")
    keywords = [str(k).strip() for k in (entry or {}).get("keywords") or [] if str(k).strip()]
    types = (entry or {}).get("keywords_type")
    types = types if isinstance(types, dict) else keyword_types(keywords)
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
    specific_hits = [kw for kw in hits if types.get(kw, classify_keyword(kw)) == SPECIFIC]
    hit = bool(specific_hits) and (len(hits) >= HIT_MIN_KEYWORDS
                                   or len(hit_sessions) >= HIT_MIN_SESSIONS)
    return {"name": name, "hits": hits, "specific_hits": specific_hits,
            "sessions": len(hit_sessions), "hit": bool(hit)}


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
    - ``zero_streak ≥ streak_threshold`` 且当天没命中 **且 auto_retire_eligible** → 候选
      （没有 specific 关键词的条目永不进候选：宁可不退，也不误退）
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
                "keywords_type": {},
                "auto_retire_eligible": False,
                "keywords_version": KEYWORDS_VERSION,
                "first_seen": today,
                "zero_streak": 0,
                "last_checked": "",
                "last_hit": "",
            }
            entries[name] = rec
        else:
            # 版本不符 / 缺关键词 → 用现行算法重抽并覆盖（旧数据里的坏关键词不能留）
            if (_as_int(rec.get("keywords_version")) != KEYWORDS_VERSION
                    or not rec.get("keywords")):
                rec["keywords"] = provided or extract_keywords(name, body) or [name]
                rec["keywords_version"] = KEYWORDS_VERSION
            rec["section"] = section

        # 分型与门槛每次按现行词表重算：改词表后老条目也立刻生效，不靠人工迁移
        # 裁定④：「## 事实区」整节豁免 25 晚零命中自动退休
        words = [str(k).strip() for k in rec.get("keywords") or [] if str(k).strip()]
        rec["keywords_type"] = keyword_types(words)
        is_facts_section = (section.strip() == FACTS_SECTION_TITLE)
        rec["auto_retire_eligible"] = (
            False if is_facts_section
            else any(t == SPECIFIC for t in rec["keywords_type"].values())
        )

        result = score_hits({"name": name, "keywords": rec.get("keywords") or [],
                            "keywords_type": rec["keywords_type"]}, day_material)
        if result["hit"]:
            rec["zero_streak"] = 0
            rec["last_hit"] = today
        elif rec.get("last_checked") != today:
            rec["zero_streak"] = _as_int(rec.get("zero_streak")) + 1
        rec["last_checked"] = today
        if (rec["auto_retire_eligible"]
                and _as_int(rec.get("zero_streak")) >= streak_threshold
                and not result["hit"]):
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
        if entry.get("restored"):
            continue  # 已搬回综合稿的条目不再参与退休库命中（它按综合稿条目算）
        keywords = entry.get("keywords") or extract_keywords(entry["name"], entry.get("body", ""))
        retired_hits.append(score_hits({"name": entry["name"], "keywords": keywords,
                                        "keywords_type": keyword_types(keywords)},
                                       material))
    return {"retired_hits": retired_hits, "retire_candidates": candidates,
            "state": state, "state_saved": saved}


SYNTHESIS_FILENAME = "SYNTHESIS.md"
SYNTHESIS_MAX_BYTES = 49152  # 48KB 硬顶，与 core.dream 保持一致
_SYN_H2_RE = re.compile(r"^## (?!#)(.+?)\s*$")
_SYN_H3_RE = re.compile(r"^### (?!#)(.+?)\s*$")


def _extract_summary_line(body: str, limit: int = 56) -> str:
    """Extract a concise one-line summary from an entry body for ## 索引."""
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        cleaned = re.sub(r"[*`]", "", line).strip()
        if len(cleaned) > limit:
            cleaned = cleaned[:limit].rstrip() + "…"
        return cleaned
    return "从冷库复活条目"


def _insert_into_synthesis(
    syn_text: str, name: str, section: str, body: str
) -> tuple[str, list[str]]:
    """Insert a retired entry verbatim back into SYNTHESIS.md under ``section``
    and add its index line under ``## 索引``. Returns ``(new_text, errors)``."""
    lines = syn_text.splitlines()
    # 1. Check duplicate H3
    for ln in lines:
        m3 = _SYN_H3_RE.match(ln)
        if m3 and m3.group(1).strip() == name:
            return syn_text, [f"综合稿已存在同名条目 {name!r}，无法重复复活"]

    # 2. Locate target ## section
    sec_start = -1
    sec_end = len(lines)
    for idx, ln in enumerate(lines):
        m2 = _SYN_H2_RE.match(ln)
        if m2 and m2.group(1).strip() == section:
            sec_start = idx
            break
    if sec_start < 0:
        return syn_text, [f"目标分节 {section!r} 在 SYNTHESIS.md 中不存在，无法原样回迁"]
    for idx in range(sec_start + 1, len(lines)):
        if _SYN_H2_RE.match(lines[idx]):
            sec_end = idx
            break

    # 3. Insert verbatim entry at end of target section
    entry_block = ["", f"### {name}"] + body.splitlines()
    insert_at = sec_end
    while insert_at > sec_start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    new_lines = lines[:insert_at] + entry_block + [""] + lines[sec_end:]

    # 4. Add index line under ## 索引 if present and not already listed
    idx_start = -1
    idx_end = len(new_lines)
    for i, ln in enumerate(new_lines):
        m2 = _SYN_H2_RE.match(ln)
        if m2 and m2.group(1).strip() == "索引":
            idx_start = i
            break
    if idx_start >= 0:
        for i in range(idx_start + 1, len(new_lines)):
            if _SYN_H2_RE.match(new_lines[i]):
                idx_end = i
                break
        already = any(f"**{name}**" in new_lines[i] for i in range(idx_start + 1, idx_end))
        if not already:
            summary = _extract_summary_line(body)
            index_line = f"- **{name}** — {section}｜{summary}"
            pos = idx_end
            while pos > idx_start + 1 and not new_lines[pos - 1].strip():
                pos -= 1
            new_lines = new_lines[:pos] + [index_line] + new_lines[pos:]

    new_text = "\n".join(new_lines).rstrip() + "\n"
    size_bytes = len(new_text.encode("utf-8"))
    if size_bytes > SYNTHESIS_MAX_BYTES:
        return syn_text, [
            f"复活后 SYNTHESIS.md 体积 {size_bytes} B 超 48KB 硬顶（{SYNTHESIS_MAX_BYTES} B），已中止写入"
        ]
    return new_text, []


def revive_retired_entry(
    home: Path | str,
    name: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deterministically revive an entry from ``dreams/RETIRED.md`` back into
    ``dreams/SYNTHESIS.md`` verbatim (zero loss, 48KB checked, reversible).
    """
    home_path = Path(home)
    target_name = str(name or "").strip()
    if not target_name:
        return {"ok": False, "error": "条目名不能为空"}

    retired_entries = load_retired_entries(home_path)
    match = next((e for e in retired_entries if e.get("name") == target_name), None)
    if match is None:
        return {"ok": False, "error": f"RETIRED.md 中未找到条目 {target_name!r}"}

    section = str(match.get("section") or "").strip()
    body = str(match.get("body") or "").strip()
    if not section or not body:
        return {"ok": False, "error": f"冷库条目 {target_name!r} 缺少原分节或正文，无法回迁"}

    syn_path = home_path / "dreams" / SYNTHESIS_FILENAME
    if not syn_path.is_file():
        return {"ok": False, "error": f"综合稿不存在: {syn_path}"}
    syn_text = syn_path.read_text(encoding="utf-8")

    new_syn_text, errors = _insert_into_synthesis(syn_text, target_name, section, body)
    if errors:
        return {"ok": False, "error": "; ".join(errors), "errors": errors}

    old_retired_text = load_retired_text(home_path)
    new_retired_text = remove_retired(old_retired_text, target_name)

    if not dry_run:
        tmp_syn = syn_path.with_suffix(".md.tmp")
        tmp_syn.write_text(new_syn_text, encoding="utf-8")
        os.replace(tmp_syn, syn_path)
        write_retired_text(home_path, new_retired_text)
        drop_retire_state_entry(home_path, target_name)

    return {
        "ok": True,
        "revived": target_name,
        "section": section,
        "dry_run": dry_run,
        "synthesis_bytes": len(new_syn_text.encode("utf-8")),
    }
