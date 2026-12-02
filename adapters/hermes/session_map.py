"""宿主导入层：只读查 state.db 的梦会话名→id 映射，写进 core 认识的 dream_sessions.json。

core/ 不再碰宿主的 state.db（项二：state.db 抽成注入）。本适配器是唯一持有这份
宿主知识的模块：把 ``--continue dream-night-<date>`` 的显示名（title / display_name）
→ session_id 映射从宿主 state.db **只读**查出来，合并写进 ``dreaming/dream_sessions.json``
（core 自己的映射文件，只增不删）。

用法：

- 进程内：``DreamingMemoryProvider.initialize()`` 里调 ``session_map.sync(home)``（静默）。
- cron 刷新：``python -m adapters.hermes.session_map --home <path>``。

只读查库（``file:...?mode=ro``）；state.db 缺失/不可读时静默保持现有映射不变，不报错。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from core import config
from core.dream import (DREAM_SESSION_PREFIX, dream_sessions_path,
                        load_dream_sessions, write_dream_sessions)

# `hermes sessions rename` 写的是 title 列（实测 display_name 保持 NULL），两列都查取并集。
_SELECT_DREAM_SESSIONS = (
    "select coalesce(title, display_name) as name, id from sessions "
    "where coalesce(title, '') like ? or coalesce(display_name, '') like ? "
    "order by last_activity_at desc"
)


def query_dream_sessions(home: Path) -> tuple[dict[str, str], list[str]]:
    """只读查 state.db 里 ``dream-night-*`` 会话，返回 (合并后映射, 本次新找到的名字)。

    先读现有映射（只增不删），再叠上库里查到的名字；同一名字按 last_activity_at 最新一条
    优先。state.db 缺失/不可读/表结构不对 → 静默返回现有映射与空 found。
    """
    mapping = load_dream_sessions(home)
    db_path = Path(home) / "state.db"
    found: list[str] = []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                _SELECT_DREAM_SESSIONS,
                (DREAM_SESSION_PREFIX + "%", DREAM_SESSION_PREFIX + "%"),
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return mapping, found
    seen: set[str] = set()
    for display_name, sid in rows:
        name = str(display_name or "")
        if not name.startswith(DREAM_SESSION_PREFIX) or name in seen:
            continue  # newest activity wins per name
        seen.add(name)
        found.append(name)
        mapping[name] = str(sid or "")
    return mapping, found


def sync(home: Path) -> dict[str, Any]:
    """查库 → 合并写 dream_sessions.json（有新发现才写）→ 返回结构化结果。"""
    mapping, found = query_dream_sessions(home)
    if found:
        write_dream_sessions(home, mapping)
    return {
        "ok": True,
        "found": sorted(found),
        "written": bool(found),
        "mapping": mapping,
        "path": str(dream_sessions_path(home)),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="把宿主导入层 state.db 里的 dream-night-* 会话同步进 dream_sessions.json")
    parser.add_argument("--home", default=None,
                        help="Hermes home 目录（默认 HERMES_HOME 或 ~/.hermes）")
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser() if args.home else config.hermes_home()
    print(json.dumps(sync(home), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
