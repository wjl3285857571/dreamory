"""对账素材（只读）：宿主 MEMORY.md / USER.md 与 dream 记录比对，列出疑似重复/冲突。

本模块**只读**宿主两个记忆文件（路径来自 config 的 ``host_memory_file`` /
``host_user_file``，默认 ``<hermes_home>/memories/{MEMORY,USER}.md``），**绝不对它们写**
——不存在任何 ``open(..., "w")`` / ``write_text`` / ``os.replace`` / 其它写调用指向这两个
路径。比对产出「疑似重复 / 疑似冲突」候选（每条附两边原文摘录 + 出处），交给梦写对账单
``reconcile.md``；**只列不裁**，裁决权在用户，本模块与梦都不自行处理。

宿主文件读不到（不存在/不可读）时静默降级：返回 ``skipped=True`` 与原因字符串，
不报错、不中断 prep。

比对口径（确定性、可解释，无模型依赖）：

- 语句抽取：非空、非 Markdown 标题的行，逐行作为一条语句；宿主两文件与
  SYNTHESIS / 当日日记 / 台账各成一个语句集，``source`` 记录出处路径。
- 疑似重复：两条语句归一化后的字符二元组 Jaccard 相似度 ≥ ``DUP_BIGRAM_SIM``。
- 疑似冲突：两条语句共享至少一个键（≥2 连写汉字的串，或 ≥3 字符的拉丁词），
  且两边的数值集合（整数/小数）都非空且不相等（同一件事，数值/日期对不上）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# 出处标识（dream 侧统一用相对 home 的路径，宿主侧用 config 配的绝对路径）
SYNTH_SRC = "dreams/SYNTHESIS.md"
DIARY_SRC = "dreams/<date>.md"
REPAIR_SRC = "dreams/repair/<date>.md"

# 疑似重复：归一化字符二元组 Jaccard 阈值
DUP_BIGRAM_SIM = 0.7
# 疑似冲突：共享键的最小长度（汉字连续串 ≥2、拉丁词 ≥3）
CONFLICT_CJK_MIN_LEN = 2
CONFLICT_LATIN_MIN_LEN = 3

_CJK_KEY_RE = re.compile(r"[\u4e00-\u9fff]{" + str(CONFLICT_CJK_MIN_LEN) + r",}")
_LATIN_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{" + str(CONFLICT_LATIN_MIN_LEN - 1) + r",}")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _norm(text: str) -> str:
    """归一化：去空白后转小写（去 Markdown 噪声，只留可比字符序列）。"""
    return re.sub(r"\s+", "", str(text)).lower()


def _bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _sim(a: str, b: str) -> float:
    """归一化后的字符二元组 Jaccard 相似度；空串语义见实现。"""
    na, nb = _norm(a), _norm(b)
    if not na and not nb:
        return 1.0
    if not na or not nb:
        return 0.0
    ba, bb = _bigrams(na), _bigrams(nb)
    if not ba or not bb:
        return 1.0 if na == nb else 0.0
    return len(ba & bb) / len(ba | bb)


def _keys(text: str) -> set[str]:
    out = set(_CJK_KEY_RE.findall(str(text)))
    out.update(t.lower() for t in _LATIN_KEY_RE.findall(str(text)))
    return out


def _numbers(text: str) -> set[str]:
    return set(_NUM_RE.findall(str(text)))


def _statements(text: str, source: str) -> list[dict[str, str]]:
    """逐行抽取语句（非空、非标题），source 记出处。"""
    out: list[dict[str, str]] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        out.append({"text": line, "source": source})
    return out


def load_host_memory(home: Path, config: dict[str, Any]) -> dict[str, Any]:
    """只读加载宿主 MEMORY.md / USER.md。

    Returns ``{"texts": {source: text}, "skipped": bool, "reason": str}``。任一文件
    读不到都静默跳过；两文件都读不到时 ``skipped=True`` 并给出原因。绝不写这两个文件。
    """
    texts: dict[str, str] = {}
    readable = 0
    for key in ("host_memory_file", "host_user_file"):
        path_str = config.get(key) if isinstance(config, dict) else None
        if not path_str:
            continue
        path = Path(str(path_str)).expanduser()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue  # 不可读 → 静默跳过
        texts[str(path)] = text
        readable += 1
    if readable == 0:
        return {"texts": texts, "skipped": True,
                "reason": "宿主记忆文件不可读，跳过对账"}
    return {"texts": texts, "skipped": False, "reason": ""}


_NEG_TOKENS = ("不许", "不要", "禁止", "禁用", "关闭", "停用", "取消", "废弃", "绝不", "不再", "拒绝", "不用", "不能")
_POS_TOKENS = ("启用", "开启", "必须", "固定", "保留", "允许", "采用", "使用", "坚持")


def _has_neg(text: str) -> bool:
    return any(tok in text for tok in _NEG_TOKENS)


def _has_pos(text: str) -> bool:
    return any(tok in text for tok in _POS_TOKENS)


def _is_true_contradiction(h_text: str, d_text: str, hk: set[str], dk: set[str]) -> bool:
    """同一件事两个相反说法：共享关键主题词（或中文 bigram 重叠 ≥ 0.25），且数值冲突或肯否定相反。"""
    same_topic = bool(hk & dk) or _sim(h_text, d_text) >= 0.25
    if not same_topic:
        return False
    hn = _numbers(h_text)
    dn = _numbers(d_text)
    if hn and dn and hn != dn:
        return True
    h_neg, d_neg = _has_neg(h_text), _has_neg(d_text)
    h_pos, d_pos = _has_pos(h_text), _has_pos(d_text)
    if (h_neg and d_pos and not d_neg) or (d_neg and h_pos and not h_neg):
        return True
    return False


def build_reconcile_candidates(host_texts: dict[str, str],
                               synth_text: str = "",
                               diary_text: str = "",
                               repair_text: str = "",
                               *,
                               conflicts_only: bool = True) -> list[dict[str, Any]]:
    """宿主两文件 × dream 记录（SYNTHESIS / 当日日记 / 台账）比对。

    v0.3.0 降级口径（默认 ``conflicts_only=True``）：
    - 小出入 / 重复由梦按既定规则自对齐（事实以宿主文件为准，只改综合稿一侧，绝不写宿主文件），
      不再产出对账单打扰用户；
    - 只有**真矛盾**（同一件事数值不同或肯否定相反）才产出 ``type="conflict"`` 候选进入对账单。
    """
    host_statements: list[dict[str, str]] = []
    for source, text in (host_texts or {}).items():
        host_statements.extend(_statements(text, source))
    dream_statements: list[dict[str, str]] = []
    if synth_text:
        dream_statements.extend(_statements(synth_text, SYNTH_SRC))
    if diary_text:
        dream_statements.extend(_statements(diary_text, DIARY_SRC))
    if repair_text:
        dream_statements.extend(_statements(repair_text, REPAIR_SRC))

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for h in host_statements:
        hk = _keys(h["text"])
        for d in dream_statements:
            pair = (h["source"], h["text"], d["source"], d["text"])
            if pair in seen:
                continue
            dk = _keys(d["text"])
            if _is_true_contradiction(h["text"], d["text"], hk, dk):
                seen.add(pair)
                candidates.append({"type": "conflict", "host": h, "dream": d})
                continue
            if not conflicts_only and _sim(h["text"], d["text"]) >= DUP_BIGRAM_SIM:
                seen.add(pair)
                candidates.append({"type": "duplicate", "host": h, "dream": d})
    return candidates
