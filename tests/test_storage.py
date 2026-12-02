"""Contract tests for raw capture storage (phase 2).

6 条基础契约 + 附加回归测试（跨进程重启续号、
空 session_id 兜底）。所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行，
绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider  # noqa: E402
from plugin import storage as storage_mod  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _make_provider(home) -> DreamingMemoryProvider:
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize("init-session", agent_identity="default")
    return p


def _raw_dir(home) -> Path:
    return home / "dreaming" / "raw"


def _read_lines(home, stem) -> list[dict]:
    path = _raw_dir(home) / f"{stem}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# 契约 1：连续三轮 sync_turn → 3 行，逐行 json.loads 成功、
# user/assistant 与输入逐字一致、turn = 1/2/3
def test_three_turns_verbatim_and_turn_numbers(home):
    p = _make_provider(home)
    turns_in = [
        ('带 "引号" 和\\反斜杠', '回答一\n第二行'),
        ('emoji 😀 与中文', '回答二'),
        ("第三轮\t含制表符", "回答三"),
    ]
    for i, (u, a) in enumerate(turns_in, 1):
        p.sync_turn(u, a, session_id="sess-a", messages=[{"role": "user", "content": u}],
                    turn_author={"id": "u1", "name": "用户", "is_bot": False})
    lines = _read_lines(home, "sess-a")
    assert len(lines) == 3
    for i, (line, (u, a)) in enumerate(zip(lines, turns_in), 1):
        assert line["turn"] == i
        assert line["user"] == u  # 逐字一致（含引号/反斜杠/换行/emoji）
        assert line["assistant"] == a
        assert line["v"] == 1 and line["type"] == "turn"
        assert line["user_chars"] == len(u) and line["assistant_chars"] == len(a)
        assert line["author"] == {"id": "u1", "name": "用户", "is_bot": False}
        assert line["n_messages"] == 1
    # 没传 author / messages 时的默认值
    p.sync_turn("u4", "a4", session_id="sess-a")
    last = _read_lines(home, "sess-a")[-1]
    assert last["author"] == {"id": "", "name": "", "is_bot": False}
    assert last["n_messages"] is None


# 契约 2：两个 session 交错写 → 两个文件各 3 行，互不串
def test_two_sessions_interleaved_do_not_mix(home):
    p = _make_provider(home)
    for i in range(1, 4):
        p.sync_turn(f"a{i}", f"A{i}", session_id="sess-alpha")
        p.sync_turn(f"b{i}", f"B{i}", session_id="sess-beta")
    alpha = _read_lines(home, "sess-alpha")
    beta = _read_lines(home, "sess-beta")
    assert len(alpha) == 3 and len(beta) == 3
    assert [ln["session_id"] for ln in alpha] == ["sess-alpha"] * 3
    assert [ln["session_id"] for ln in beta] == ["sess-beta"] * 3
    assert [ln["turn"] for ln in alpha] == [1, 2, 3]
    assert [ln["turn"] for ln in beta] == [1, 2, 3]
    assert all(ln["user"].startswith("a") for ln in alpha)
    assert all(ln["user"].startswith("b") for ln in beta)


# 契约 3：on_session_end 写收尾行；再调一次行数不变
def test_session_end_idempotent(home):
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize("sess-end", agent_identity="default")  # 绑定该会话
    p.sync_turn("u1", "a1")
    p.sync_turn("u2", "a2")
    p.on_session_end([])
    lines = _read_lines(home, "sess-end")
    assert len(lines) == 3
    assert lines[-1]["type"] == "session_end"
    assert lines[-1]["v"] == 1
    assert lines[-1]["turns"] == 2
    assert lines[-1]["session_id"] == "sess-end"
    p.on_session_end([])  # 幂等
    p.on_session_end([])
    assert len(_read_lines(home, "sess-end")) == 3


# 契约 4：on_session_switch 后新轮进新文件，旧文件行数不变
def test_session_switch_routes_to_new_file(home):
    p = _make_provider(home)
    p.sync_turn("u1", "a1", session_id="old-sess")
    p.sync_turn("u2", "a2", session_id="old-sess")
    old_before = _read_lines(home, "old-sess")
    # 宿主真会带 reason=... 调（memory_manager.py:687）
    p.on_session_switch("new-sess", parent_session_id="old-sess",
                        reset=True, reason="compression")
    p.sync_turn("u3", "a3")  # 不传 session_id，应落在新绑定的会话
    new_lines = _read_lines(home, "new-sess")
    assert len(new_lines) == 1
    assert new_lines[0]["session_id"] == "new-sess"
    assert new_lines[0]["turn"] == 1  # reset=True：条目从 1 重计
    assert _read_lines(home, "old-sess") == old_before  # 旧文件行数与内容不变


# 契约 5：中途调一次 on_pre_compress → 原文件行数不变、轮次无缺失
def test_pre_compress_is_invisible(home):
    p = _make_provider(home)
    p.sync_turn("u1", "a1", session_id="sess-c")
    p.sync_turn("u2", "a2", session_id="sess-c")
    assert p.on_pre_compress([{"role": "user", "content": "x"}]) == ""
    p.sync_turn("u3", "a3", session_id="sess-c")
    lines = _read_lines(home, "sess-c")
    assert [ln["turn"] for ln in lines] == [1, 2, 3]  # 行数不变、无缺失
    assert all(ln["type"] == "turn" for ln in lines)


# 契约 6：写入目标不可写（raw/ 建成同名普通文件 / 目录 chmod 555）
# → sync_turn 不抛异常，且 dev.log 有记录
def test_unwritable_target_never_raises_and_logs(home):
    # 变体 A：raw/ 位置被一个普通文件占用
    p = _make_provider(home)
    (_raw_dir(home).parent / "raw").write_text("not a dir", encoding="utf-8")
    p.sync_turn("u1", "a1", session_id="sess-x")  # 不抛异常即通过
    dev_log = home / "dreaming" / "dev.log"
    assert dev_log.is_file()
    assert "[storage]" in dev_log.read_text(encoding="utf-8")

    # 变体 B：raw/ 目录 chmod 555（dev.log 所在的 dreaming/ 仍可写）
    p2 = _make_provider(home)
    raw = _raw_dir(home)
    raw.unlink()  # 移走变体 A 留下的同名普通文件
    raw.mkdir(parents=True)
    raw.chmod(0o555)
    try:
        p2.sync_turn("u2", "a2", session_id="sess-y")  # 不抛异常即通过
    finally:
        raw.chmod(0o755)  # 让 pytest 能清理 tmp_path
    log_text = dev_log.read_text(encoding="utf-8")
    assert log_text.count("[storage]") >= 2


# 附加：turn 跨进程重启要续上（新 provider 实例 = 模拟重启）
def test_turn_continues_after_process_restart(home):
    p1 = _make_provider(home)
    for i in (1, 2):
        p1.sync_turn(f"u{i}", f"a{i}", session_id="sess-r")
    p2 = _make_provider(home)  # 新实例：计数缓存为空，须从文件尾读
    p2.sync_turn("u3", "a3", session_id="sess-r")
    lines = _read_lines(home, "sess-r")
    assert [ln["turn"] for ln in lines] == [1, 2, 3]


# 附加：空 session_id 走 sha256[:16] 兜底，且同一运行内映射稳定
def test_empty_session_id_falls_back_to_sha256(home):
    p = DreamingMemoryProvider()
    assert p.is_available()
    p.initialize("", agent_identity="default")  # 绑定空 session id
    expected = storage_mod.safe_stem("")
    assert expected != "" and len(expected) == 16
    assert expected == "e3b0c44298fc1c14"  # sha256("")[:16]
    assert storage_mod.safe_stem("!!!???") == "------"  # 非 id 字符替换为 -（非空不触发兜底）
    p.sync_turn("u1", "a1")  # session_id 为空（initialize 的 id 也没传进来）
    lines = _read_lines(home, expected)
    assert len(lines) == 1 and lines[0]["turn"] == 1
    p.sync_turn("u2", "a2")
    assert [ln["turn"] for ln in _read_lines(home, expected)] == [1, 2]


# 回归：单轮输出超过 64KB 时，新进程重启仍能接续正确的 turn 编号
def test_restart_continues_turn_after_oversized_turn(home):
    p1 = DreamingMemoryProvider()
    assert p1.is_available()
    p1.initialize("sess-big", agent_identity="default")
    p1.sync_turn("u1", "a" * 80000, session_id="sess-big")
    p2 = DreamingMemoryProvider()
    assert p2.is_available()
    p2.initialize("sess-big", agent_identity="default")
    p2.sync_turn("u2", "ok", session_id="sess-big")
    assert [ln["turn"] for ln in _read_lines(home, "sess-big")] == [1, 2]
