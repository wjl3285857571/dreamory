"""收尾批次三 · 项二：state.db 抽成注入的契约测试。

覆盖：适配器 session_map 只读查库 → 写 dream_sessions.json（只增不删）；state.db 缺失
静默降级；**迁移前后备料排除行为等价**——同一隔离 HOME（造假 state.db + raw），旧实现
（state.db 直读，见口径注释）与新链路（适配器同步 → json → core prep）排除的 session id
集合完全一致；core/ 源码 grep sqlite3|state.db 零命中。

公开版口径：公开仓库不含工作仓库的 git 历史，取不到旧实现模块，等价断言改用「固定
fixture 的期望排除集合」——fixture 冻结旧行为对同一份种子数据的输出，见
``EXPECTED_EXCLUDED_SESSION_IDS``。
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
for p in (REPO_ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import core.dream as core_dream  # noqa: E402
from adapters.hermes import session_map  # noqa: E402
from core.dream import load_dream_sessions  # noqa: E402

DATE = "2026-12-02"

# 迁移等价断言的冻结期望（fixture）：旧实现（state.db 直读）对下方种子数据排除的
# session id 集合。种子 = 两个 dream-night 会话（title 命中 dream-night-*）+ 一个普通会话。
# 旧实现与新链路都必须排除这两个梦会话、保留普通会话——集合一致即等价。
EXPECTED_EXCLUDED_SESSION_IDS = ["local-dream1111", "local-dream2222"]


def _write_raw(home: Path, sid: str, ts: str) -> None:
    path = home / "dreaming" / "raw" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "type": "turn", "ts": ts, "session_id": sid,
                                "user": "问", "assistant": "答"}, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def _seed_state_db(home: Path) -> None:
    db = home / "state.db"
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text, title text, display_name text, last_activity_at text)")
    con.execute("insert into sessions values (?, ?, ?, ?)",
                ("local-dream1111", "dream-night-2026-12-01", None, "2026-12-01T04:00:00+08:00"))
    con.execute("insert into sessions values (?, ?, ?, ?)",
                ("local-dream2222", "dream-night-2026-12-02", None, "2026-12-02T04:00:00+08:00"))
    con.commit()
    con.close()


# ---------------------------------------------------------------- 单元 ------

def test_sync_writes_json_and_merges_existing(tmp_path):
    """适配器查库 → 写 json；已有映射只增不删。"""
    _seed_state_db(tmp_path)
    # 预置一条现有映射（不在库里）
    json_path = tmp_path / "dreaming" / "dream_sessions.json"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps({"dream-night-2026-11-30": "local-old9999"}),
                         encoding="utf-8")
    result = session_map.sync(tmp_path)
    assert result["ok"] is True
    assert sorted(result["found"]) == ["dream-night-2026-12-01", "dream-night-2026-12-02"]
    assert load_dream_sessions(tmp_path) == {
        "dream-night-2026-11-30": "local-old9999",
        "dream-night-2026-12-01": "local-dream1111",
        "dream-night-2026-12-02": "local-dream2222",
    }


def test_sync_degrades_when_state_db_missing(tmp_path):
    """state.db 缺失 → 静默：现有映射不变，found 空，不报错。"""
    json_path = tmp_path / "dreaming" / "dream_sessions.json"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps({"dream-night-2026-11-30": "local-old9999"}),
                         encoding="utf-8")
    result = session_map.sync(tmp_path)
    assert result["ok"] is True and result["found"] == [] and result["written"] is False
    assert load_dream_sessions(tmp_path) == {"dream-night-2026-11-30": "local-old9999"}


def test_sync_newest_wins_per_name(tmp_path):
    """同名字两条（title 与 display_name）取 last_activity_at 最新一条。"""
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.execute("create table sessions (id text, title text, display_name text, last_activity_at text)")
    con.execute("insert into sessions values (?, ?, ?, ?)",
                ("local-old", "dream-night-2026-12-01", None, "2026-12-01T03:00:00+08:00"))
    con.execute("insert into sessions values (?, ?, ?, ?)",
                ("local-new", None, "dream-night-2026-12-01", "2026-12-01T05:00:00+08:00"))
    con.commit()
    con.close()
    session_map.sync(tmp_path)
    assert load_dream_sessions(tmp_path) == {"dream-night-2026-12-01": "local-new"}


# ---------------------------------------------------------------- 等价 ------

def test_migration_exclusion_equivalence(tmp_path):
    """迁移前后备料排除行为等价：新链路排除的 session id 集合 == 冻结的旧行为期望集合。

    口径说明（公开版）：旧实现（迁移前，``core.dream`` 直读 state.db）对同一份种子数据
    排除的 session id 集合，已冻结为 ``EXPECTED_EXCLUDED_SESSION_IDS``。公开仓库不含工作
    仓库的 git 历史、取不到旧模块，故等价断言改为「固定 fixture 的期望排除集合」——新链路
    （``session_map.sync`` 查库写 json → ``core._gather_day`` 只读 json）排除的集合必须与
    该冻结期望完全一致。种子：两个 ``dream-night-*`` 会话 + 一个普通会话。
    """
    _seed_state_db(tmp_path)
    _write_raw(tmp_path, "local-dream1111", f"{DATE}T09:00:00+08:00")
    _write_raw(tmp_path, "local-dream2222", f"{DATE}T09:30:00+08:00")
    _write_raw(tmp_path, "local-normal3333", f"{DATE}T10:00:00+08:00")

    session_map.sync(tmp_path)
    new_excluded = sorted(core_dream._gather_day(tmp_path, DATE)["excluded_hit"])

    assert new_excluded == EXPECTED_EXCLUDED_SESSION_IDS


def test_core_has_no_sqlite_or_state_db_reference():
    """core/ 源码 grep sqlite3|state.db 零命中（项二验收）。"""
    import re
    hits = []
    for p in (REPO_ROOT / "core").rglob("*.py"):
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"sqlite3|state\.db", line):
                hits.append(f"{p}:{i}: {line.strip()}")
    assert hits == [], hits
