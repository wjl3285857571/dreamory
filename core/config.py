"""Private config for the dreaming provider.

Lives at ``<hermes_home>/dreaming/config.json`` (independent of config.yaml).
Missing file -> defaults are written out automatically; invalid content -> an
error string the provider surfaces via ``unavailable_reason()``.

Phase 1 keys only: ``workspace`` (dreams workspace dir), ``language``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_DIRNAME = "dreaming"
CONFIG_FILENAME = "config.json"
DEFAULT_LANGUAGE = "zh"
# 多机协同：收口认的机器名（章节文件名 `<date>-<机名>.md` 与首行标题都用它）。
# 默认 beta / alpha 是产品默认；用户自己的多机名称（如 laptop / server）写进配置键 `machines`。
DEFAULT_MACHINES = ["beta", "alpha"]
DEFAULT_PREFETCH_STRATEGY = "index_plus_changes"
DEFAULT_MAX_PREFETCH_CHARS = 40000
DEFAULT_CHANGES_MAX_CHARS = 6800
DEFAULT_JOURNAL_MAX_CHARS = 4000
DEFAULT_DAILY_MAX_CHARS = 2000
# 强度账（旁路 strength.json）衰减半衰期 / 降权提名阈值 / 红线词表（默认空）
DEFAULT_STRENGTH_HALF_LIFE_DAYS = 30
DEFAULT_STRENGTH_DEMOTE_THRESHOLD = 0.5
DEFAULT_RED_LINE_PATTERNS = []
# 晋升明规则阈值（记事 → 综合稿）——被引用次数 / 跨天天数 / 跨会话数
DEFAULT_PROMOTE_USE_COUNT_THRESHOLD = 2
DEFAULT_PROMOTE_CROSS_DAY_THRESHOLD = 2
DEFAULT_PROMOTE_CROSS_SESSION_THRESHOLD = 2
# 做梦深浅分级阈值——丰盛=保留轮数 ≥ 此值 或 保留字数 ≥ chars 阈值；清淡连续 ≥ 此天数 → 旧账维护
DEFAULT_DREAM_FULL_TURNS_THRESHOLD = 5
DEFAULT_DREAM_FULL_CHARS_THRESHOLD = 2000
DEFAULT_DREAM_LEAN_STREAK_THRESHOLD = 3
# 对账只读宿主记忆文件，默认 <hermes_home>/memories/{MEMORY,USER}.md（可在 config 中覆盖）
HOST_MEMORY_RELPATH = "memories/MEMORY.md"
HOST_USER_RELPATH = "memories/USER.md"
# 综合稿双模式：understanding（精简，默认：宿主自带记忆） / full（本体：宿主无原生记忆，综合稿兼任正本）
SYNTHESIS_MODE_UNDERSTANDING = "understanding"
SYNTHESIS_MODE_FULL = "full"
DEFAULT_SYNTHESIS_MODE = SYNTHESIS_MODE_UNDERSTANDING
# 夜间默认做梦时间与漏梦补跑策略（单机推荐方案：03:30 定时 + 唤醒/下次启动后台静默补跑）
DEFAULT_DREAM_SCHEDULE_TIME = "03:30"
DEFAULT_CATCHUP_MODE = "background"
# 方法账本晋升（v0.4.2）：low 风险自动固化默认关（公开默认），high 永远人工批准
DEFAULT_AUTO_APPROVE_LOW_RISK = False
DEFAULT_METHOD_MIN_INDEPENDENT_SUCCESSES = 2
DEFAULT_METHOD_MAX_SUCCESS_AGE_DAYS = 30
# 夜间查卡点补盲每晚上限
DEFAULT_BLINDSPOT_MAX_QUESTIONS = 2


# 全局默认数据目录名（~/.dreamory）
DEFAULT_GLOBAL_DIRNAME = ".dreamory"


def default_global_home() -> Path:
    """Default global dreamory directory (``~/.dreamory``)."""
    return (Path.home() / DEFAULT_GLOBAL_DIRNAME).expanduser()


def has_explicit_dreamory_home() -> bool:
    """True when the user explicitly set ``DREAMORY_HOME`` or ``DREAMING_HOME``."""
    return bool(
        (os.environ.get("DREAMORY_HOME") or "").strip()
        or (os.environ.get("DREAMING_HOME") or "").strip()
    )


def resolve_home(cli_home: str | Path | None = None) -> Path:
    """Resolve dreamory data root with explicit env precedence:

    ``cli_home`` > ``DREAMORY_HOME`` > ``DREAMING_HOME`` > ``HERMES_HOME`` > ``~/.dreamory``.

    Explicit ``DREAMORY_HOME`` always wins over ``~/.dreamory`` even when both
    exist on disk.
    """
    if cli_home is not None and str(cli_home).strip():
        return Path(cli_home).expanduser()
    for env_key in ("DREAMORY_HOME", "DREAMING_HOME", "HERMES_HOME"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return Path(val).expanduser()
    return default_global_home()


def hermes_home() -> Path:
    """Legacy home resolver (respects DREAMORY_HOME / DREAMING_HOME / HERMES_HOME,
    else ~/.dreamory if present, else ~/.hermes for backwards compatibility)."""
    for env_key in ("DREAMORY_HOME", "DREAMING_HOME", "HERMES_HOME"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return Path(val).expanduser()
    global_dir = default_global_home()
    if global_dir.exists():
        return global_dir
    return (Path.home() / ".hermes").expanduser()


def config_path(home: Path | None = None) -> Path:
    return (home or hermes_home()) / CONFIG_DIRNAME / CONFIG_FILENAME


def default_config(home: Path | None = None) -> dict:
    return {
        "workspace": str((home or hermes_home()) / "dreams"),
        "language": DEFAULT_LANGUAGE,
        "machines": list(DEFAULT_MACHINES),
        "prefetch_strategy": DEFAULT_PREFETCH_STRATEGY,
        "max_prefetch_chars": DEFAULT_MAX_PREFETCH_CHARS,
        "changes_max_chars": DEFAULT_CHANGES_MAX_CHARS,
        "journal_max_chars": DEFAULT_JOURNAL_MAX_CHARS,
        "daily_max_chars": DEFAULT_DAILY_MAX_CHARS,
        "strength_half_life_days": DEFAULT_STRENGTH_HALF_LIFE_DAYS,
        "strength_demote_threshold": DEFAULT_STRENGTH_DEMOTE_THRESHOLD,
        "red_line_patterns": list(DEFAULT_RED_LINE_PATTERNS),
        "promote_use_count_threshold": DEFAULT_PROMOTE_USE_COUNT_THRESHOLD,
        "promote_cross_day_threshold": DEFAULT_PROMOTE_CROSS_DAY_THRESHOLD,
        "promote_cross_session_threshold": DEFAULT_PROMOTE_CROSS_SESSION_THRESHOLD,
        "dream_full_turns_threshold": DEFAULT_DREAM_FULL_TURNS_THRESHOLD,
        "dream_full_chars_threshold": DEFAULT_DREAM_FULL_CHARS_THRESHOLD,
        "dream_lean_streak_threshold": DEFAULT_DREAM_LEAN_STREAK_THRESHOLD,
        "host_memory_file": str((home or hermes_home()) / HOST_MEMORY_RELPATH),
        "host_user_file": str((home or hermes_home()) / HOST_USER_RELPATH),
        "synthesis_mode": DEFAULT_SYNTHESIS_MODE,
        "dream_schedule_time": DEFAULT_DREAM_SCHEDULE_TIME,
        "catchup_mode": DEFAULT_CATCHUP_MODE,
        "auto_approve_low_risk": DEFAULT_AUTO_APPROVE_LOW_RISK,
        "method_min_independent_successes": DEFAULT_METHOD_MIN_INDEPENDENT_SUCCESSES,
        "method_max_success_age_days": DEFAULT_METHOD_MAX_SUCCESS_AGE_DAYS,
        "blindspot_max_questions": DEFAULT_BLINDSPOT_MAX_QUESTIONS,
    }


def write_config(values: dict, home: Path | None = None) -> str:
    """Write the config file (creating parent dirs); "" on success, reason on failure."""
    path = config_path(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return ""
    except OSError as exc:
        return f"cannot write {path}: {exc}"


def load_config(home: Path | None = None) -> tuple[dict, str]:
    """Read the config file. Returns ``(config, "")`` on success — creating the file
    with defaults when missing — or ``({}, reason)`` when the file is unreadable
    or not valid JSON. Defaults fill in for keys the file omits."""
    path = config_path(home)
    if not path.exists():
        cfg = default_config(home)
        err = write_config(cfg, home)
        return ({}, err) if err else (cfg, "")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        return {}, f"invalid config {path}: {exc}"
    if not isinstance(raw, dict):
        return {}, f"invalid config {path}: expected a JSON object, got {type(raw).__name__}"
    return {**default_config(home), **raw}, ""


def configured_limit(home: Path, key: str, default: int) -> int:
    """Read a positive integer limit without creating config during evaluation."""
    if not config_path(home).is_file():
        return default
    cfg, _ = load_config(home)
    value = cfg.get(key)
    return value if type(value) is int and value > 0 else default


def machine_names(home: Path | None = None) -> tuple[tuple[str, ...], str]:
    """收口认的机器名：``(机名元组, 提示)``。

    读配置键 ``machines``（非空字符串列表，逐个 strip 后小写归一、保序去重）。
    键缺失 / 值非法 / 配置不可读 → 回退 ``DEFAULT_MACHINES``，并在提示里说明；
    提示非空时由调用方记一次日志。这里只读不写（不像 ``load_config`` 会补写默认配置），
    因为 ``chapter_path`` 这类纯路径函数也会调它。
    """
    fallback = tuple(DEFAULT_MACHINES)
    path = config_path(home)
    if not path.exists():
        return fallback, f"machines 未配置（{path} 不存在），用默认 {fallback}"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        return fallback, f"machines 配置不可读（{path}: {exc}），回退默认 {fallback}"
    if not isinstance(raw, dict):
        return fallback, f"machines 配置不是 JSON 对象（{path}），回退默认 {fallback}"
    value = raw.get("machines")
    if value is None:
        return fallback, f"machines 未配置，用默认 {fallback}"
    if not isinstance(value, list) or not value:
        return fallback, f"machines 须是非空字符串列表，现为 {value!r}，回退默认 {fallback}"
    names: list[str] = []
    for item in value:
        if not isinstance(item, str):
            return fallback, f"machines 含非字符串机名 {item!r}，回退默认 {fallback}"
        name = item.strip().lower()
        if not name or any(ch.isspace() or ch in "/\\" for ch in name):
            return fallback, f"machines 含非法机名 {item!r}，回退默认 {fallback}"
        if name not in names:
            names.append(name)
    return tuple(names), ""


def synthesis_mode(cfg: dict) -> str:
    """读取综合稿模式（understanding / full）；非法或缺失回退 understanding。"""
    val = str((cfg or {}).get("synthesis_mode") or "").strip().lower()
    if val in (SYNTHESIS_MODE_UNDERSTANDING, SYNTHESIS_MODE_FULL):
        return val
    return DEFAULT_SYNTHESIS_MODE


def detect_host_synthesis_mode(home: Path | None = None) -> str:
    """按宿主是否存在原生记忆文件判定推荐模式（供安装时定死，不在运行期自动切换）。"""
    base = home or hermes_home()
    if (base / HOST_MEMORY_RELPATH).is_file() or (base / HOST_USER_RELPATH).is_file():
        return SYNTHESIS_MODE_UNDERSTANDING
    return SYNTHESIS_MODE_FULL


def managed(home):
    """任一受保护标记尚在就禁止静默退回旧全文路径。"""
    return any(os.path.lexists(Path(home) / name) for name in ("library", "library.gate"))
