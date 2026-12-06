"""Contract tests for SYNTHESIS delivery (phase 3).

所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行。
（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。

状态机口径（同时写进 docs/装载格式-v1.md）：
- 记录键 = session_id；命中跳过的条件 = 记录的 ``date`` == SYNTHESIS mtime 的
  本地日期 **且** 记录的 ``hash`` == 当前内容 sha256[:16]，两者必须同时成立。
- ``date`` 或 ``hash`` 任一变化（含同日内改内容）→ 重递全文并更新记录。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin import config  # noqa: E402
from plugin.delivery import truncate_for_prefetch  # noqa: E402

SYNTHESIS_TEXT = "# 综合\n\n用户偏好简体中文、结论先行。（测试夹具文本）\n"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _make_provider(home: Path, session_id: str = "sess-1") -> DreamingMemoryProvider:
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize(session_id, hermes_home=home)
    return p


def _write_synthesis(home: Path, text: str = SYNTHESIS_TEXT) -> Path:
    ws = home / "dreams"
    ws.mkdir(parents=True, exist_ok=True)
    path = ws / "SYNTHESIS.md"
    path.write_text(text, encoding="utf-8")
    return path


def _state(home: Path) -> dict:
    path = home / "dreaming" / "prefetch_state.json"
    return json.loads(path.read_text(encoding="utf-8"))


# 1. 首次 prefetch 返回 SYNTHESIS 全文；同会话第二次（未变）返回 ""
def test_first_send_full_then_empty(home):
    _write_synthesis(home)
    p = _make_provider(home)
    first = p.prefetch("今天天气怎么样", session_id="sess-1")
    assert first == SYNTHESIS_TEXT
    second = p.prefetch("再随便问一句", session_id="sess-1")
    assert second == ""


# 2. mtime 日期变新 → 再次递送
def test_mtime_date_rolled_forward_resends(home):
    _write_synthesis(home)
    p = _make_provider(home)
    assert p.prefetch("q1", session_id="s") == SYNTHESIS_TEXT
    assert p.prefetch("q2", session_id="s") == ""
    future = time.time() + 2 * 86400  # mtime 挪到后天
    os.utime(home / "dreams" / "SYNTHESIS.md", (future, future))
    resent = p.prefetch("q3", session_id="s")
    assert resent == SYNTHESIS_TEXT


# 3. 同日内容变 hash 变 → 按状态机口径重递（date 或 hash 任一变即重递）
def test_same_day_hash_change_resends(home):
    _write_synthesis(home)
    p = _make_provider(home)
    assert p.prefetch("q1", session_id="s") == SYNTHESIS_TEXT
    assert p.prefetch("q2", session_id="s") == ""
    # 同日改内容（mtime 仍是今天，date 不变，hash 变）
    _write_synthesis(home, SYNTHESIS_TEXT + "\n同日追加一行。\n")
    resent = p.prefetch("q3", session_id="s")
    assert resent == SYNTHESIS_TEXT + "\n同日追加一行。\n"


# 4. 文件缺失 → "" 且 dev.log 有记录、不抛异常
def test_missing_file_returns_empty_and_logs(home):
    p = _make_provider(home)  # 不创建 SYNTHESIS.md
    assert p.prefetch("q", session_id="s") == ""
    dev_log = home / "dreaming" / "dev.log"
    assert dev_log.is_file()
    assert "SYNTHESIS missing" in dev_log.read_text(encoding="utf-8")


# 5. 超限 → 截断 + 标记行，总长 ≤ 上限 + 标记行
def test_oversize_truncated_with_marker(home):
    big = "字" * 50000
    limit = 40000
    cfg = config.default_config(home)
    cfg["prefetch_strategy"] = "every_turn"
    config.write_config(cfg, home)
    ws = home / "dreams"
    ws.mkdir(parents=True)
    (ws / "SYNTHESIS.md").write_text(big, encoding="utf-8")
    p = _make_provider(home)
    out = p.prefetch("q", session_id="s")
    assert out != big
    assert out.startswith(big[:limit])
    assert "截断标记" in out
    assert out.endswith("]\n")
    assert len(out) <= limit + 120  # 标记行实测 ~70-90 字符，留余量
    # 单元级：truncate_for_prefetch 本身有界
    t = truncate_for_prefetch(big, limit)
    assert len(t) <= limit + 120 and t == out


# 6. 策略 B 每轮都递（且不写状态）
def test_every_turn_strategy(home):
    _write_synthesis(home)
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"prefetch_strategy": "every_turn"}), encoding="utf-8")
    p = _make_provider(home)
    for i in range(3):
        assert p.prefetch(f"q{i}", session_id="s") == SYNTHESIS_TEXT
    assert not (home / "dreaming" / "prefetch_state.json").exists()


# 7. queue_prefetch 预热后 prefetch 结果一致
def test_queue_prefetch_warms_consistently(home):
    _write_synthesis(home)
    p = _make_provider(home)
    p.queue_prefetch("预热 query", session_id="s")
    warmed = p.prefetch("正式 query", session_id="s")
    assert warmed == SYNTHESIS_TEXT
    # 预热命中后第二次（未变）仍为 ""
    assert p.prefetch("again", session_id="s") == ""


# 8. 状态跨进程：新实例（模拟重启），同会话同日同 hash → 仍 ""
def test_state_survives_new_instance(home):
    _write_synthesis(home)
    p1 = _make_provider(home)
    assert p1.prefetch("q1", session_id="sess-9") == SYNTHESIS_TEXT
    # 模拟进程重启：全新实例，同 HERMES_HOME
    p2 = _make_provider(home)
    assert p2.prefetch("q2", session_id="sess-9") == ""
    # 状态文件格式符合任务书
    state = _state(home)
    rec = state["sess-9"]
    assert {"date", "hash", "sent_at"} <= set(rec)
    assert len(rec["hash"]) == 16
    assert rec["date"] == time.strftime("%Y-%m-%d")
    assert "T" in rec["sent_at"]


# 9. 无裸 threading.Thread（沿用阶段 1 的源码断言，覆盖 core/ 与 plugin/ 全部 .py）
def test_no_raw_threading_in_plugin_source():
    for py in list(REPO_ROOT.glob("core/*.py")) + list(REPO_ROOT.glob("plugin/*.py")):
        source = py.read_text(encoding="utf-8")
        assert "threading.Thread" not in source, py


# 附加：旧配置（缺新键）平滑读，默认值回填
def test_old_config_backfilled_with_defaults(home):
    cfg_path = home / "dreaming" / "config.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(json.dumps({"workspace": str(home / "dreams"), "language": "zh"}),
                        encoding="utf-8")
    cfg, err = config.load_config(home)
    assert err == ""
    assert cfg["prefetch_strategy"] == "index_plus_changes"
    assert cfg["max_prefetch_chars"] == 40000
    assert cfg["changes_max_chars"] == 3000


# 附加：不同会话互不影响（各自首递）
def test_sessions_independent(home):
    _write_synthesis(home)
    p = _make_provider(home)
    assert p.prefetch("q", session_id="a") == SYNTHESIS_TEXT
    assert p.prefetch("q", session_id="b") == SYNTHESIS_TEXT
    assert p.prefetch("q", session_id="a") == ""
    assert p.prefetch("q", session_id="b") == ""


# 回归：queue_prefetch 预热未消费时不持久化状态，换新进程仍可首递
def test_queue_prefetch_does_not_persist_before_delivery(home):
    _write_synthesis(home)
    p1 = _make_provider(home)
    p1.queue_prefetch("预热", session_id="s-warm")
    assert not (home / "dreaming" / "prefetch_state.json").exists()
    p2 = _make_provider(home)
    assert p2.prefetch("新进程首递", session_id="s-warm") == SYNTHESIS_TEXT
    assert (home / "dreaming" / "prefetch_state.json").is_file()
