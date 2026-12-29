"""Silent-gated daily briefing & cross-platform catch-up primitives (v0.4.1).

Implements all 6 production-validated daily briefing requirements as host-agnostic
primitives (zero third-party dependencies):
1. Background 1-minute silent gate (independent lock + independent state file;
   never wakes the model to emit "(skipped)").
2. Minimum 4.5-hour away interval (no midnight hard cutoff; tracks ``last_active_at``).
3. Hardware HID idle > 1 hour stops refreshing ``last_active_at`` (prevents
   screen-off / unlocked-idle drift), with cross-platform fallback:
   macOS ``ioreg HIDIdleTime`` -> Windows ``GetLastInputInfo`` -> Linux ``xprintidle``
   -> safe fallback to pure time-interval check when unavailable.
4. Overwrites a single fixed brief file ``dreaming/greeting_brief.md`` + returns
   a minimal one-line trigger prompt (for single-file least-privilege ``read_file``).
5. Open items ("悬着的事") strictly formatted as numbered lines ``1. / 2. / 3.``.
6. Cross-platform missed-dream catch-up with 10-minute (600s) timeout degradation:
   waits up to ``catchup_timeout_seconds`` for missed dreams; on timeout, proceeds
   with briefing and annotates that catch-up continues in background.
"""

from __future__ import annotations

import ctypes
import datetime
import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from . import dream
from .locking import file_lock

BRIEF_FILENAME = "greeting_brief.md"
STATE_FILENAME = "greeting_sidecar_state.json"
LOCK_FILENAME = "greeting_gate.lock"

DEFAULT_POLL_INTERVAL_SECONDS = 60          # 1) 后台 1 分钟纯静默检查
DEFAULT_MIN_AWAY_HOURS = 4.5                # 2) 离开至少 4.5 小时才触发
DEFAULT_IDLE_STOP_SECONDS = 3600.0          # 3) 硬件键鼠空闲超 1 小时停止刷新活跃时间
DEFAULT_CATCHUP_TIMEOUT_SECONDS = 600.0     # 6) 补梦最多等 10 分钟，超时降级先发简报

MINIMAL_TRIGGER_PROMPT = (
    "请只读取今日简报备料文件并按模板输出简短问候，悬着的事请用 1/2/3 分条换行。"
)

_HID_IDLE_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def _now_dt(now: Optional[datetime.datetime] = None) -> datetime.datetime:
    if now is not None:
        return now if now.tzinfo is not None else now.astimezone()
    return datetime.datetime.now().astimezone()


def get_hardware_idle_seconds(*, system_name: Optional[str] = None) -> Optional[float]:
    """Return seconds since last keyboard/mouse input, or None if unavailable.

    Platform matrix:
    - macOS: ``ioreg -c IOHIDSystem`` (``HIDIdleTime`` in nanoseconds)
    - Windows: ``user32.GetLastInputInfo`` via ``ctypes``
    - Linux: ``xprintidle`` (milliseconds)
    - Fallback: returns ``None`` so callers degrade cleanly to pure time interval.
    """
    sys_name = (system_name or platform.system()).lower()
    try:
        if sys_name == "darwin":
            out = subprocess.check_output(
                ["ioreg", "-c", "IOHIDSystem"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            m = _HID_IDLE_RE.search(out)
            if m:
                return int(m.group(1)) / 1_000_000_000.0
            return None

        if sys_name == "windows":  # pragma: no cover - Windows
            class _LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

            lii = _LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):  # type: ignore[attr-defined]
                tick = ctypes.windll.kernel32.GetTickCount()  # type: ignore[attr-defined]
                return max(0.0, (tick - lii.dwTime) / 1000.0)
            return None

        if sys_name == "linux":  # pragma: no cover - Linux
            out = subprocess.check_output(
                ["xprintidle"],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            ).strip()
            return int(out) / 1000.0
    except Exception:
        return None
    return None


def _state_path(home: Path) -> Path:
    return home / "dreaming" / STATE_FILENAME


def _brief_path(home: Path) -> Path:
    return home / "dreaming" / BRIEF_FILENAME


def _lock_path(home: Path) -> Path:
    return home / "dreaming" / LOCK_FILENAME


def load_greeting_state(home: Path | str) -> dict[str, Any]:
    path = _state_path(Path(home))
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def save_greeting_state(home: Path | str, state: dict[str, Any]) -> None:
    path = _state_path(Path(home))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def format_open_items(items: Iterable[str]) -> str:
    """Strictly format open items as numbered ``1. / 2. / 3.`` lines."""
    cleaned: list[str] = []
    for raw in items:
        s = re.sub(r"^\s*(?:[-*•]|\d+[\.、\)])\s*", "", str(raw or "").strip())
        if s:
            cleaned.append(s)
    if not cleaned:
        return "1. 暂无悬而未决事项"
    return "\n".join(f"{idx}. {line}" for idx, line in enumerate(cleaned, start=1))


def time_period_greeting(now: Optional[datetime.datetime] = None) -> str:
    hour = _now_dt(now).hour
    if 5 <= hour < 11:
        return "早上好"
    if 11 <= hour < 14:
        return "中午好"
    if 14 <= hour < 18:
        return "下午好"
    return "晚上好"


def check_greeting_gate(
    home: Path | str,
    *,
    is_foreground: bool,
    now: Optional[datetime.datetime] = None,
    idle_seconds: Optional[float] = None,
    min_away_hours: float = DEFAULT_MIN_AWAY_HOURS,
    idle_stop_seconds: float = DEFAULT_IDLE_STOP_SECONDS,
    probe_hardware_idle: bool = False,
) -> dict[str, Any]:
    """Evaluate silent gate under exclusive lock.

    Rules:
    - If not foreground -> silent skip (do not wake model).
    - If hardware idle > ``idle_stop_seconds`` (default 1h) -> do NOT refresh
      ``last_active_at``, silent skip.
    - Trigger only when away >= ``min_away_hours`` (default 4.5h) AND not already
      sent for the current awake cycle / date.
    """
    home_p = Path(home)
    current = _now_dt(now)
    hw_idle = idle_seconds
    if hw_idle is None and probe_hardware_idle:
        hw_idle = get_hardware_idle_seconds()

    with file_lock(_lock_path(home_p)):
        state = load_greeting_state(home_p)
        last_active_raw = state.get("last_active_at")
        last_sent_raw = state.get("last_sent_at")

        # 键鼠空闲超 1 小时：不刷新活跃时间、直接静默跳过
        if hw_idle is not None and hw_idle > idle_stop_seconds:
            return {
                "should_trigger": False,
                "reason": "hardware_idle",
                "idle_seconds": hw_idle,
                "state_updated": False,
            }

        if not is_foreground:
            return {
                "should_trigger": False,
                "reason": "not_foreground",
                "state_updated": False,
            }

        away_hours: Optional[float] = None
        if isinstance(last_active_raw, str) and last_active_raw:
            try:
                last_dt = _now_dt(datetime.datetime.fromisoformat(last_active_raw))
                away_hours = max(0.0, (current - last_dt).total_seconds() / 3600.0)
            except ValueError:
                away_hours = None

        # 判断是否满足离开 >= 4.5 小时（或首次运行从未发过）
        should_trigger = False
        reason = "within_active_window"
        if not last_sent_raw:
            should_trigger = True
            reason = "first_briefing"
        elif away_hours is not None and away_hours >= min_away_hours:
            should_trigger = True
            reason = "away_threshold_met"

        # 刷新活跃时间（因为人在电脑前且宿主在前台）
        state["last_active_at"] = current.isoformat(timespec="seconds")
        if should_trigger:
            state["last_sent_at"] = current.isoformat(timespec="seconds")
            state["last_sent_date"] = current.date().isoformat()
        save_greeting_state(home_p, state)

        return {
            "should_trigger": should_trigger,
            "reason": reason,
            "away_hours": round(away_hours, 2) if away_hours is not None else None,
            "greeting": time_period_greeting(current),
            "trigger_prompt": MINIMAL_TRIGGER_PROMPT if should_trigger else "",
            "brief_file": str(_brief_path(home_p)),
        }


def write_briefing_file(
    home: Path | str,
    *,
    greeting: str,
    highlights: Iterable[str],
    open_items: Iterable[str],
    dream_reflection: str = "",
    catchup_note: str = "",
    now: Optional[datetime.datetime] = None,
) -> Path:
    """Overwrite the single fixed ``dreaming/greeting_brief.md`` file atomically."""
    home_p = Path(home)
    current = _now_dt(now)
    lines = [
        f"# 每日简报备料（{current.strftime('%Y-%m-%d %H:%M')}）",
        "",
        f"- 问候语：{greeting}",
    ]
    if catchup_note:
        lines.append(f"- 补梦状态：{catchup_note}")
    lines.extend(["", "## 近期进展"])
    hl = [str(x).strip() for x in highlights if str(x).strip()]
    if hl:
        for item in hl:
            lines.append(f"- {item}")
    else:
        lines.append("- 暂无新增项目动态")
    if dream_reflection.strip():
        lines.extend(["", "## 昨晚反思摘录", dream_reflection.strip()])
    lines.extend(["", "## 悬着的事", format_open_items(open_items), ""])

    target = _brief_path(home_p)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, target)
    return target


def prepare_briefing_with_catchup(
    home: Path | str,
    *,
    highlights: Iterable[str],
    open_items: Iterable[str],
    dream_reflection: str = "",
    catchup_runner: Optional[Callable[[list[str], float], bool]] = None,
    catchup_timeout_seconds: float = DEFAULT_CATCHUP_TIMEOUT_SECONDS,
    now: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """Run missed-dream catch-up before writing the single brief file, degrading
    gracefully when ``catchup_timeout_seconds`` (default 600s / 10 min) is exceeded.

    ``catchup_runner(missed_dates, timeout_seconds)`` should return True if catch-up
    finished within timeout, or False on timeout.
    """
    home_p = Path(home)
    missed = sorted(dream.missed_dream_dates(home_p))
    catchup_status = "none"
    catchup_note = ""

    if missed and catchup_runner is not None:
        t0 = time.monotonic()
        completed = False
        try:
            completed = bool(catchup_runner(missed, catchup_timeout_seconds))
        except TimeoutError:
            completed = False
        elapsed = time.monotonic() - t0
        if completed and elapsed <= catchup_timeout_seconds:
            catchup_status = "completed"
            catchup_note = f"已完成漏梦补跑（{', '.join(missed)}）"
        else:
            catchup_status = "timeout_degraded"
            catchup_note = (
                f"检测到漏梦（{', '.join(missed)}），等待超 {int(catchup_timeout_seconds)}s "
                "已降级先出简报，补梦仍在后台继续。"
            )
    elif missed:
        catchup_status = "pending"
        catchup_note = f"检测到漏梦日期（{', '.join(missed)}），可后台补跑。"

    brief_path = write_briefing_file(
        home_p,
        greeting=time_period_greeting(now),
        highlights=highlights,
        open_items=open_items,
        dream_reflection=dream_reflection,
        catchup_note=catchup_note,
        now=now,
    )
    return {
        "ok": True,
        "brief_file": str(brief_path),
        "trigger_prompt": MINIMAL_TRIGGER_PROMPT,
        "missed_dates": missed,
        "catchup_status": catchup_status,
        "catchup_note": catchup_note,
    }


def plan(library):
    """统一库的时间是本机墙钟时间。备份还原不擅自启动原机器的递送计划。"""
    from .readgate import _regular
    path = library.gate / "plan.json"
    if not os.path.lexists(path):
        return dict(dream="", brief="", receiver="")
    return json.loads(_regular(path))


def last_brief(library):
    from .readgate import _regular
    path = library.gate / "morning.json"
    return json.loads(_regular(path)) if os.path.lexists(path) else {}


def due(library, host, now):
    options = plan(library)
    if (options["brief"] and options["receiver"] == host and now.strftime("%H:%M") >= options["brief"]
            and last_brief(library).get("day", "") < now.date().isoformat()):
        return now.date().isoformat()
    return ""


def morning_rows(library, db, host, now):
    """即时从当前授权集合取昨天进展、今天接续、遗留事项。无素材不生成空问候。"""
    from . import catalog, shadow
    today = now.date().isoformat()
    yesterday = dream._prev_date(today)
    selected = {}
    since = (now.date() - datetime.timedelta(days=6)).isoformat()
    for row in catalog._candidates(db, host, (), "all", None, since, today, None, False, True, today):
        if row["private"] or row["context"] or not row["day"] or row["state"] in ("done", "cancelled"):
            continue
        if row["state"] == "open":
            # 过期提醒仍可搜索，晨报不持续催促。
            if (now.date() - datetime.date.fromisoformat(row["day"])).days >= 7:
                continue
            label = "今天接续" if row["day"] >= yesterday else "未结"
        elif row["day"] == yesterday and (row["kind"] in ("daily", "decision", "fix", "fact")
                                           or row["choice"]):
            label = "昨日进展"
        else:
            continue
        if label in selected or not catalog.allowed(db, row["id"], host, today, fetch=library.fetch):
            continue
        part = next(shadow._passages(library.fetch(row)["text"]), "")
        if part:
            # 晨报仅摘一句，给其他两节和宿主协议保留空间。原话仍由有权的查询取回。
            if len(part) > 48:
                part = part[:48] + "…"
            selected[label] = (row["id"], dict(section=label, text=part, agent=row["agent"],
                                                speaker=row["speaker"]))
        if len(selected) == 3:
            break
    return [selected[key] for key in ("昨日进展", "今天接续", "未结") if key in selected]
