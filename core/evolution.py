"""Method ledger as a first-class evolution domain (v0.4.2).

Method cards (markdown, one file per method) plus an append-only ledger
(jsonl events) live under the dreamory home:

- canonical: ``<home>/evolution/methods/*.md`` + ``<home>/evolution/ledger.jsonl``
- legacy trial layout (read-compatible, never rewritten in place):
  ``<home>/dreams/evolution/methods/*.md`` and
  ``<home>/dreaming/evolution/ledger-<agent>.jsonl``

Promotion gates (hard rules, all must hold):
1. at least ``min_independent_successes`` (default 2) ``used_ok`` events with
   distinct ``attempt_family`` values (same family counts once);
2. the most recent success is within ``max_success_age_days`` (default 30);
3. every counted success has a description and a distinct, unchanged evidence file.

Risk policy: ``low`` methods may auto-solidify only when the config key
``auto_approve_low_risk`` is explicitly true (public default: false) and the
solidification is revocable; ``high`` methods always require a human approver
named by the caller and can never be self-approved by the recording agent.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import stat
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

from . import config
from .inbox import safe_agent_name
from .locking import file_lock

EVOLUTION_DIRNAME = "evolution"
METHODS_DIRNAME = "methods"
LEDGER_FILENAME = "ledger.jsonl"
LEGACY_CARDS_RELPATH = ("dreams", "evolution", "methods")
LEGACY_LEDGER_DIR_RELPATH = ("dreaming", "evolution")

STATUS_TRIAL = "trial"
STATUS_SOLIDIFIED = "solidified"
STATUS_REVOKED = "revoked"
# 试跑期中文状态词兼容
_STATUS_ALIASES = {"试用": STATUS_TRIAL, "已固化": STATUS_SOLIDIFIED,
                   "固化": STATUS_SOLIDIFIED, "已撤销": STATUS_REVOKED}
RISK_LOW = "low"
RISK_HIGH = "high"

DEFAULT_MIN_INDEPENDENT_SUCCESSES = config.DEFAULT_METHOD_MIN_INDEPENDENT_SUCCESSES
DEFAULT_MAX_SUCCESS_AGE_DAYS = config.DEFAULT_METHOD_MAX_SUCCESS_AGE_DAYS
DEFAULT_AUTO_APPROVE_LOW_RISK = config.DEFAULT_AUTO_APPROVE_LOW_RISK

_CARD_ID_RE = re.compile(r"^M-[A-Za-z0-9][A-Za-z0-9._-]*$")
_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def _now_iso() -> str:
    return _now().isoformat(timespec="seconds")


def _parse_ts(value: Any) -> Optional[datetime.datetime]:
    try:
        text = str(value or "")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(text)
        return dt if dt.tzinfo is not None else dt.astimezone()
    except (ValueError, OSError, OverflowError):
        return None


def evolution_dir(home: Path | str) -> Path:
    return Path(home) / EVOLUTION_DIRNAME


def methods_dir(home: Path | str) -> Path:
    return evolution_dir(home) / METHODS_DIRNAME


def ledger_path(home: Path | str) -> Path:
    return evolution_dir(home) / LEDGER_FILENAME


def _card_dirs(home: Path) -> list[Path]:
    dirs = [methods_dir(home), home.joinpath(*LEGACY_CARDS_RELPATH)]
    return [d for d in dirs if d.is_dir()]


def _ledger_files(home: Path) -> list[Path]:
    files: list[Path] = []
    canonical = ledger_path(home)
    if canonical.is_file():
        files.append(canonical)
    legacy_dir = home.joinpath(*LEGACY_LEDGER_DIR_RELPATH)
    if legacy_dir.is_dir():
        files.extend(sorted(legacy_dir.glob("ledger*.jsonl")))
    return files


def _parse_card_text(text: str, fallback_id: str) -> dict[str, Any]:
    meta: dict[str, str] = {}
    body = text
    m = _FRONTMATTER_RE.match(text)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                key, _, val = line.partition(":")
                meta[key.strip().lower()] = val.strip().strip("'\"")
        body = m.group(2)
    title = meta.get("title", "")
    if not title:
        for line in body.splitlines():
            if line.strip().startswith("#"):
                title = line.strip().lstrip("#").strip().strip("《》")
                break
    # 试跑卡常见写法：标题行或正文里带《标题》/ 状态：试用 / risk: high
    if not title:
        tm = re.search(r"《([^》]+)》", text)
        title = tm.group(1) if tm else fallback_id
    status_raw = meta.get("status", "")
    if not status_raw:
        sm = re.search(r"(?:状态|status)\s*[:：]\s*([^\s，,）)]+)", text)
        status_raw = sm.group(1) if sm else STATUS_TRIAL
    status = _STATUS_ALIASES.get(status_raw, status_raw.lower())
    if status not in (STATUS_TRIAL, STATUS_SOLIDIFIED, STATUS_REVOKED):
        status = STATUS_TRIAL
    risk_raw = meta.get("risk", "")
    if not risk_raw:
        rm = re.search(r"risk\s*[:：]\s*(low|high)", text, re.IGNORECASE)
        risk_raw = rm.group(1) if rm else RISK_HIGH
    risk = risk_raw.lower() if risk_raw.lower() in (RISK_LOW, RISK_HIGH) else RISK_HIGH
    return {
        "id": meta.get("id") or fallback_id,
        "title": title,
        "status": status,
        "risk": risk,
        "agent": meta.get("agent", ""),
        "created_at": meta.get("created_at", ""),
        "body": body.strip(),
    }


def list_methods(home: Path | str) -> list[dict[str, Any]]:
    """All method cards (canonical + legacy dirs; canonical wins on id clash)."""
    base = Path(home).expanduser()
    cards: dict[str, dict[str, Any]] = {}
    for directory in reversed(_card_dirs(base)):
        for fpath in sorted(directory.glob("*.md")):
            try:
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            card = _parse_card_text(text, fpath.stem)
            if not _CARD_ID_RE.fullmatch(card["id"]) or not _CARD_ID_RE.fullmatch(fpath.stem):
                continue
            card["path"] = str(fpath)
            cards[card["id"]] = card
    events = read_ledger(base)
    for card in cards.values():
        card["events"] = [e for e in events if e.get("method_id") == card["id"]]
        # 账本里的固化/撤销事件是状态正本，覆盖卡面旧状态
        for e in card["events"]:
            if e.get("type") == "created":
                if not card["agent"]:
                    card["agent"] = str(e.get("agent") or "")
                if e.get("risk") and e["risk"] != RISK_LOW:
                    card["risk"] = RISK_HIGH
            if e.get("type") == "solidified":
                card["status"] = STATUS_SOLIDIFIED
            elif e.get("type") == "revoked":
                card["status"] = STATUS_REVOKED
    return sorted(cards.values(), key=lambda c: c["id"])


def get_method(home: Path | str, method_id: str) -> Optional[dict[str, Any]]:
    for card in list_methods(home):
        if card["id"] == method_id:
            return card
    return None


def read_ledger(home: Path | str) -> list[dict[str, Any]]:
    """All ledger events from canonical + legacy files, oldest first. Never raises."""
    base = Path(home).expanduser()
    events: list[dict[str, Any]] = []
    for fpath in _ledger_files(base):
        try:
            lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw in lines:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            # 试跑流水字段兼容：method/card_id、event/kind、time
            obj.setdefault("method_id", obj.get("method") or obj.get("card_id") or obj.get("id") or "")
            obj.setdefault("type", obj.get("event") or obj.get("kind") or "")
            obj.setdefault("ts", obj.get("time") or obj.get("timestamp") or "")
            events.append(obj)
    events.sort(key=lambda e: str(e.get("ts") or ""))
    return events


def _append_event(home: Path, event: dict[str, Any]) -> dict[str, Any]:
    target = ledger_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {"v": 1, "ts": _now_iso(), **event}
    with file_lock(evolution_dir(home) / ".ledger.lock"):
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def record_method(
    home: Path | str,
    method_id: str,
    title: str,
    *,
    agent: str = "",
    risk: str = RISK_HIGH,
    body: str = "",
) -> dict[str, Any]:
    """Create a trial method card + ``created`` ledger event."""
    base = Path(home).expanduser()
    mid = str(method_id or "").strip()
    if not _CARD_ID_RE.match(mid):
        return {"ok": False, "error": f"方法 id 须形如 M-<agent>-001，现为 {mid!r}"}
    if not title.strip() or any(ch in title for ch in "\r\n") or len(title.splitlines()) != 1:
        return {"ok": False, "error": "方法标题必须是非空单行文本"}
    if get_method(base, mid) is not None:
        return {"ok": False, "error": f"方法卡已存在: {mid}（不覆盖）"}
    risk_norm = risk.lower() if str(risk).lower() in (RISK_LOW, RISK_HIGH) else RISK_HIGH
    if not agent.strip():
        return {"ok": False, "error": "新建方法须指定记录者 agent，以便核对独立审批"}
    agent_id = safe_agent_name(agent)
    card_path = methods_dir(base) / f"{mid}.md"
    card_path.parent.mkdir(parents=True, exist_ok=True)
    created = _now_iso()
    text = (
        "---\n"
        f"id: {mid}\n"
        f"title: {title.strip()}\n"
        f"status: {STATUS_TRIAL}\n"
        f"risk: {risk_norm}\n"
        f"agent: {agent_id}\n"
        f"created_at: {created}\n"
        "---\n\n"
        f"# {title.strip()}\n\n{body.strip()}\n"
    )
    try:
        with card_path.open("x", encoding="utf-8") as fh:
            fh.write(text)
    except FileExistsError:
        return {"ok": False, "error": f"方法卡已存在: {mid}（不覆盖）"}
    _append_event(base, {"type": "created", "method_id": mid, "agent": agent_id,
                         "risk": risk_norm, "title": title.strip()})
    return {"ok": True, "method_id": mid, "path": str(card_path), "status": STATUS_TRIAL}


def _proof_digest(home: Path, proof: str) -> str:
    """Only read bounded regular files in the designated evidence directory."""
    if not isinstance(proof, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", proof):
        return ""
    directory = evolution_dir(home) / "evidence"
    path = directory / proof
    try:
        if (directory.is_symlink() or path.is_symlink() or not path.is_file()
                or not path.resolve().is_relative_to(home.resolve())):
            return ""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return ""
            data = stream.read(10 * 1024 * 1024 + 1)
        if not data.strip() or len(data) > 10 * 1024 * 1024:
            return ""
        return hashlib.sha256(data).hexdigest()
    except (OSError, RuntimeError):
        return ""


def record_outcome(
    home: Path | str,
    method_id: str,
    *,
    ok: bool,
    evidence: str = "",
    proof: str = "",
    attempt_family: str = "",
    agent: str = "",
    note: str = "",
    ts: Optional[str] = None,
) -> dict[str, Any]:
    """Append a ``used_ok`` / ``used_fail`` event. Success requires evidence."""
    base = Path(home).expanduser()
    if get_method(base, method_id) is None:
        return {"ok": False, "error": f"方法卡不存在: {method_id}"}
    if not isinstance(ok, bool):
        return {"ok": False, "error": "ok 必须是布尔值"}
    if ok and not (isinstance(evidence, str) and evidence.strip()):
        return {"ok": False, "error": "used_ok 必须带客观 evidence（晋升门禁硬要求）"}
    if ok and not (isinstance(attempt_family, str) and attempt_family.strip()):
        return {"ok": False, "error": "used_ok 必须指定非空 attempt_family"}
    event = {
        "type": "used_ok" if ok else "used_fail",
        "method_id": method_id,
        "agent": safe_agent_name(agent) if agent else "",
        "attempt_family": str(attempt_family or "").strip(),
        "evidence": str(evidence or "").strip(),
        "note": str(note or "").strip(),
    }
    if ok:
        digest = _proof_digest(base, proof)
        if not digest:
            return {"ok": False, "error": "成功须提供 evolution/evidence 下的非空证据文件名 proof"}
        event.update(proof=proof, proof_sha256=digest)
    if ts is not None:
        when = _parse_ts(ts)
        if when is None or when > _now():
            return {"ok": False, "error": "无效或未来的事件时间"}
        event["ts"] = ts
    record = _append_event(base, event)
    return {"ok": True, "event": record}


def evaluate_promotion(
    home: Path | str,
    method_id: str,
    *,
    now: Optional[datetime.datetime] = None,
    min_independent_successes: int = DEFAULT_MIN_INDEPENDENT_SUCCESSES,
    max_success_age_days: int = DEFAULT_MAX_SUCCESS_AGE_DAYS,
) -> dict[str, Any]:
    """Check the three promotion gates without changing anything."""
    base = Path(home).expanduser()
    card = get_method(base, method_id)
    if card is None:
        return {"ok": False, "error": f"方法卡不存在: {method_id}"}
    successes = [e for e in card["events"] if e.get("type") == "used_ok"]
    reference = now or _now()
    if reference.tzinfo is None:
        reference = reference.astimezone()
    minimum = config.configured_limit(base, "method_min_independent_successes", 2)
    maximum = config.configured_limit(base, "method_max_success_age_days", 30)
    min_independent_successes = max(2, minimum, min_independent_successes)
    max_success_age_days = min(30, maximum, max_success_age_days)
    with_evidence = [e for e in successes if isinstance(e.get("evidence"), str)
                     and e["evidence"].strip()]
    families = set()
    verified = {}
    unverified = 0
    latest = None
    for event in with_evidence:
        family = event.get("attempt_family")
        timestamp = _parse_ts(event.get("ts"))
        if not isinstance(family, str) or not family.strip() or not timestamp or timestamp > reference:
            continue
        digest = _proof_digest(base, event.get("proof", ""))
        if not digest or digest != event.get("proof_sha256"):
            unverified += 1
            continue
        if digest in verified:
            continue
        verified[digest] = event["proof"]
        families.add(family.strip())
        if latest is None or timestamp > latest:
            latest = timestamp
    independent = len(families)
    age_days = (reference - latest).total_seconds() / 86400 if latest else None
    gates = {
        "independent_successes": independent,
        "unverified_proofs": unverified,
        "verified_proofs": list(verified.values()),
        "min_independent_successes": min_independent_successes,
        "successes_with_evidence": len(with_evidence),
        "successes_without_evidence": len(successes) - len(with_evidence),
        "latest_success_at": latest.isoformat(timespec="seconds") if latest else "",
        "latest_success_age_days": round(age_days, 2) if age_days is not None else None,
        "max_success_age_days": max_success_age_days,
    }
    reasons: list[str] = []
    if independent < min_independent_successes:
        reasons.append(f"独立成功 {independent} < {min_independent_successes}（attempt_family 去重后）")
    if age_days is None:
        reasons.append("无带证据的成功记录")
    elif age_days > max_success_age_days:
        reasons.append(f"最近成功已 {age_days:.1f} 天 > {max_success_age_days} 天")
    return {
        "ok": True,
        "method_id": method_id,
        "risk": card["risk"],
        "status": card["status"],
        "eligible": not reasons,
        "reasons": reasons,
        "gates": gates,
    }


def _auto_approve_low_risk(home: Path) -> bool:
    if not config.config_path(home).is_file():
        return False
    cfg, err = config.load_config(home)
    if err:
        return DEFAULT_AUTO_APPROVE_LOW_RISK
    return cfg.get("auto_approve_low_risk") is True


def promote_method(
    home: Path | str,
    method_id: str,
    *,
    approver: str = "",
    now: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """Solidify a method when gates pass and the risk policy allows it.

    - high risk: ``approver`` (a human, named by the caller) is mandatory and
      must differ from the card's recording agent — self-approval is refused.
    - low risk: auto-solidifies only if config ``auto_approve_low_risk`` is
      true; otherwise a named approver is required as well.
    """
    base = Path(home).expanduser()
    card = get_method(base, method_id)
    if card is None:
        return {"ok": False, "error": f"方法卡不存在: {method_id}"}
    if card["status"] == STATUS_SOLIDIFIED:
        return {"ok": False, "error": f"{method_id} 已固化，无需重复晋升"}
    verdict = evaluate_promotion(base, method_id, now=now)
    if not verdict.get("eligible"):
        return {"ok": False, "error": "晋升门禁未过", "reasons": verdict.get("reasons", []),
                "gates": verdict.get("gates", {})}
    approver_id = str(approver or "").strip()
    auto = not approver_id
    if card["risk"] == RISK_HIGH and auto:
        return {"ok": False, "error": "high 风险方法必须人工批准，严禁自批"}
    if auto:
        if not _auto_approve_low_risk(base):
            return {"ok": False, "error": "low 风险自动固化未开启，需人工批准"}
    else:
        actors = {card["agent"]} | {str(e.get("agent") or "") for e in card["events"]}
        if (not card["agent"] or approver_id.casefold() in {"auto", "self", "auto:low-risk"}
                or safe_agent_name(approver_id) in {safe_agent_name(a) for a in actors if a}):
            return {"ok": False, "error": "无法确认独立批准人，严禁自批"}
        if not sys.stdin or not sys.stdin.isatty() or not sys.stderr.isatty():
            return {"ok": False, "error": "人工批准须在交互终端确认，不接受管道或仅传姓名"}
        print("请核对 evolution/evidence 中的文件：", verdict["gates"]["verified_proofs"], file=sys.stderr)
        print(f"批准人 {approver_id!r}，风险 {card['risk']}，方法 {method_id!r}。"
              "核对证据后输入完整方法 ID 确认：", file=sys.stderr)
        if sys.stdin.readline().strip() != method_id:
            return {"ok": False, "error": "未确认，未固化"}
    with file_lock(evolution_dir(base) / ".promotion.lock"):
        fresh = evaluate_promotion(base, method_id, now=now)
        if (get_method(base, method_id) != card or not fresh.get("eligible")
                or fresh["gates"]["verified_proofs"] != verdict["gates"]["verified_proofs"]):
            return {"ok": False, "error": "审核期间方法或流水已变化，请重新核对"}
        record = _append_event(base, {
            "type": "solidified", "method_id": method_id,
            "approver": approver_id or "auto:low-risk",
            "auto": auto, "gates": verdict["gates"],
        })
    return {"ok": True, "method_id": method_id, "status": STATUS_SOLIDIFIED,
            "auto": auto, "event": record}


def revoke_method(home: Path | str, method_id: str, *, reason: str = "") -> dict[str, Any]:
    """Revoke a solidified method back to trial (solidification is reversible)."""
    base = Path(home).expanduser()
    card = get_method(base, method_id)
    if card is None:
        return {"ok": False, "error": f"方法卡不存在: {method_id}"}
    if card["status"] != STATUS_SOLIDIFIED:
        return {"ok": False, "error": f"{method_id} 当前状态 {card['status']}，非固化态不可撤销"}
    record = _append_event(base, {"type": "revoked", "method_id": method_id,
                                  "reason": str(reason or "").strip()})
    return {"ok": True, "method_id": method_id, "status": STATUS_REVOKED, "event": record}


def practice_group(home, owner, text, *, create=False):
    """同一规则配多份证据。卡面只作索引，具体做法始终按当前权限从依据读取。"""
    rule = re.split(r"(?:[。；\n]\s*)?(?:验证|依据|复现|证据)[:：]", text, maxsplit=1)[0]
    rule = " ".join(rule.split()).strip("。 .").casefold()
    if not rule:
        return "", False
    digest = hashlib.sha256((owner + "\n" + rule).encode()).hexdigest()[:24]
    mid = "M-practice-" + digest
    if not create:
        return mid, False
    # 与已存在的方法逐字核对，不因项目或标签相同而合并。
    for card in list_methods(home):
        if card["id"] == mid or card["title"].strip("。 .").casefold() == rule:
            return card["id"], False
    base = Path(home)
    if any(p.is_symlink() for p in (evolution_dir(base), methods_dir(base), ledger_path(base))):
        raise ValueError("linked method storage")
    result = record_method(base, mid, "受保护的方法依据 " + digest[:8], agent=owner, risk=RISK_HIGH,
                           body="通过受保护的 Practices 检索回看仍有效的依据。试用不计作独立成功。")
    if not result["ok"]:
        raise ValueError("method not recorded")
    return mid, True
