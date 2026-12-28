"""Conservative hints for local review. Never infer an approval or speaker identity."""
from __future__ import annotations

import re

# Evaluate attribution and negation before an embedded first-person statement.
_QUOTED = re.compile(
    r"摘录|摘自|书摘|台词|转载|引文|书中写道|转发的(?:故事|文章|信件)|收藏了(?:一篇|一封|一个)(?:文章|故事|信件)"
    r"|引用(?:自|[^。！？\n]{0,32}[「“‘『])|收藏的(?:文章|故事|信件)|(?:原文|转述|转发|小说里说)[：:]"
    r"|(?:他|她|作者|文中|角色)(?:说|写道)[：:“「]|(?:^|\n)\s*(?:>|[「“])|\bquote[d]?:", re.I)
_PROPOSAL = re.compile(
    r"[?？]|要不要|能不能|可否|了吗(?:$|[。！])|可以考虑|建议|提议|尚未决定|未拍板|候选|拟定|假如|假设"
    r"|待定|备选方案|如果.{0,35}(?:的话|呢|就)|\b(?:proposal|proposed|we could|what if|should we)\b", re.I)
_UNCERTAIN = re.compile(
    r"待核|未确认|没有确认|据说|转述|推测|未决定|不确定|并未|没有决定|未知|不清楚|需要核实"
    r"|可能|未获批准|未能确认|无法确认|没有证据|不能断定|不能说|不要把|并非|不是|未定|未.{0,4}决定"
    r"|(?:尚未|还没|没有|并未|不曾).{0,8}(?:确认|批准|拍板|决定)|系统提示[：:]"
    r"|\b(?:not|no|never|unconfirmed|unclear|undecided|might|maybe)\b", re.I)
_SIGNALS = (
    ("history", r"曾经|已(?:经)?(?:作废|被替代|撤回|停用|失效)|不再适用|历史版本|\b(?:previously|superseded|obsolete)\b"),
    ("experience", r"我参与|我亲历|我陪|我(?:们)?当时|我负责|我的亲身经历|我亲自|我亲手|我和[^\n。！？]{1,20}一起|\bI (?:worked on|participated in)\b"),
    ("decision", r"已(?:经)?决定|明确决定|最后决定|已拍板|已经确定|用户确认采用|用户明确同意|\bdecision\s*[:：]"),
    ("preference", r"用户偏好|更喜欢|习惯于|希望我|偏好|(?:用户|我|本人)(?:更|不再|不|一直)?(?:喜欢|习惯|倾向于)|\bI prefer\b"),
    ("status", r"当前版本|已(?:经)?(?:发布|安装|部署)|现行版本|现用的是|目前使用|本机仍为|\bcurrent version\b"),
)
_RULES = [(kind, re.compile(pattern, re.I)) for kind, pattern in _SIGNALS]


def personal(text):
    """Mixed statements retain the first-person restriction, even with other signals."""
    return any(rx.search(text) for kind, rx in _RULES if kind == "experience")


def classify(title, body):
    """Label for sorting, not proof. Mixed or uncertain declarations stay unverified."""
    # A document type in the title alone says nothing about a proposal in the body.
    text = title.removesuffix("建议书") + "\n" + body
    if _QUOTED.search(text):
        return "quote"
    if _PROPOSAL.search(text):
        return "proposal"
    if _UNCERTAIN.search(text):
        return "unknown"
    if "是否" in text:
        return "proposal"
    hits = [kind for kind, rule in _RULES if rule.search(text)]
    if len(hits) == 1:
        return hits[0]
    if "history" in hits and set(hits) <= {"status", "history"}:
        return "history"
    return "unknown"


# An operator can approve the location of a quotation without endorsing its content.
_CONTEXT_REQUESTS = {
    "quote": re.compile(r"摘录|引文|引用|台词|原文|书摘|\bquote[ds]?\b", re.I),
    "proposal": re.compile(r"提议|建议|草案|候选|备选|\bproposal[s]?\b", re.I),
    "history": re.compile(r"历史|原定|以前|曾经|旧版|当时|\b(history|previously)\b", re.I),
    "uncertain": re.compile(r"待核|未确认|不确定|\bunconfirmed\b", re.I),
}


def context_only(title, body):
    """A kind that needs an explicit contextual request, or None. Never grants access."""
    kind = classify(title, body)
    if kind in _CONTEXT_REQUESTS:
        return kind
    if kind == "unknown" and _UNCERTAIN.search(title + "\n" + body):
        return "uncertain"
    return None


def requested_context(kind, query):
    return bool(_CONTEXT_REQUESTS[kind].search(query))
