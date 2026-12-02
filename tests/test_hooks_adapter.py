"""阶段 E hooks 适配测试（Claude Code ``SessionStart`` / ``Stop``）。

覆盖任务书第 3 节的测试点：
1. 安装脚本把 ``SessionStart`` / ``Stop`` 钩子真实写入临时 ``settings.json``（保留已有
   配置、重复安装幂等、``--uninstall`` 精准卸载、``--dry-run`` 不落盘）；
2. 按写入配置中的命令真实拉起 ``SessionStart`` 钩子，验证开场递送综合稿 + 记事增量
   （并更新 prefetch 水位与强度账）；
3. 构造模拟 Claude Code transcript JSONL，按写入配置中的命令真实拉起 ``Stop`` 钩子，
   验证原文落盘 ``dreaming/raw/<session>.jsonl`` + 机械 ``session_end``（重复触发不重复写轮次）；
4. 降级说明（逐轮递送没有 / 记事靠 agent 主动写等）在两处 README 在位，配置片段不含
   真实个人路径；
5. ``adapters/hooks/`` 零 Hermes 宿主依赖（AST 无 ``import agent.*``，干净解释器独立
   导入通过）。
"""

from __future__ import annotations

import ast
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

HOOKS_DIR = REPO_ROOT / "adapters" / "hooks"
INSTALL_PY = HOOKS_DIR / "install.py"
COMMAND_MARKER = "adapters/hooks/__main__.py"

# 宿主无关「硬边界」：不得引用这些宿主模块
FORBIDDEN_ROOT_IMPORTS = ("agent", "hermes", "hermes_agent", "plugins")

# 降级要点（两处 README 都必须含）
DEGRADATION_PHRASES = ("逐轮递送没有", "记事靠 agent 主动写")


def _hooks_py_files() -> list[Path]:
    return sorted(HOOKS_DIR.glob("*.py"))


def _run_install(*args: str) -> subprocess.CompletedProcess:
    """真实拉起安装/卸载脚本（复制粘贴级入口）。"""
    return subprocess.run(
        [sys.executable, str(INSTALL_PY), *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60,
    )


def _run_hook_command(command: str, stdin_json: str) -> subprocess.CompletedProcess:
    """按写入配置中的命令字符串真实拉起钩子进程，stdin 喂钩子 JSON。"""
    argv = shlex.split(command)
    return subprocess.run(
        argv, cwd=str(REPO_ROOT), input=stdin_json, capture_output=True,
        text=True, timeout=60,
    )


def _hook_command(settings: Path, event: str) -> str:
    data = json.loads(settings.read_text(encoding="utf-8"))
    return data["hooks"][event][0]["hooks"][0]["command"]


def _our_entries(settings: Path) -> list[str]:
    """settings.json 里所有 dreaming 写入的钩子命令（跨所有事件）。"""
    data = json.loads(settings.read_text(encoding="utf-8"))
    out: list[str] = []
    for groups in data.get("hooks", {}).values():
        for group in groups:
            for entry in group.get("hooks", []):
                cmd = entry.get("command")
                if isinstance(cmd, str) and COMMAND_MARKER in cmd:
                    out.append(cmd)
    return out


def _raw_lines(home: Path, session_id: str) -> list[dict]:
    from core.storage import safe_stem, FILENAME_SUFFIX
    path = home / "dreaming" / "raw" / (safe_stem(session_id) + FILENAME_SUFFIX)
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# ---------------------------------------------------------------------------
# 5. 零 Hermes 宿主依赖（AST 静态 + 干净解释器运行时）
# ---------------------------------------------------------------------------
def test_hooks_package_has_no_forbidden_imports():
    offenders: list[str] = []
    for py in _hooks_py_files():
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in FORBIDDEN_ROOT_IMPORTS:
                        offenders.append(f"{py.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in FORBIDDEN_ROOT_IMPORTS:
                    offenders.append(f"{py.name}: from {node.module} import ...")
    assert offenders == [], f"adapters/hooks/ 混入宿主依赖: {offenders}"


def test_hooks_import_without_hermes_pythonpath():
    probe = (
        "import sys, pathlib, tempfile\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from adapters.hooks import session_start, stop, extract_turns, resolve_home\n"
        "home = pathlib.Path(tempfile.mkdtemp())\n"
        "lines = ['{\"type\":\"user\",\"message\":{\"role\":\"user\",\"content\":\"hi\"}}',\n"
        "         '{\"type\":\"assistant\",\"message\":{\"role\":\"assistant\",\"content\":\"yo\"}}']\n"
        "assert extract_turns(lines) == [('hi', 'yo')], extract_turns(lines)\n"
        "r = session_start({'session_id': 's1'}, home)\n"
        "assert isinstance(r, str), r\n"
        "stop({'session_id': 's2'}, home)\n"
        "assert resolve_home(None) is not None\n"
        "print('HOOKS_BOUNDARY_OK')\n"
    )
    for interpreter in ("/usr/bin/python3", sys.executable):
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [interpreter, "-c", probe], cwd=str(REPO_ROOT), env=env,
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode == 0 and "HOOKS_BOUNDARY_OK" in proc.stdout:
            return
    assert False, f"adapters/hooks 独立导入失败: stdout={proc.stdout!r} stderr={proc.stderr!r}"


# ---------------------------------------------------------------------------
# 1. 安装脚本：写入 / 保留 / 幂等 / 卸载 / dry-run
# ---------------------------------------------------------------------------
def test_install_writes_both_hooks_and_preserves_existing(tmp_path: Path):
    settings = tmp_path / "settings.json"
    home = tmp_path / "home"
    settings.write_text(json.dumps({
        "model": "claude-3-5-sonnet",
        "hooks": {
            "PreToolUse": [
                {"matcher": "Bash",
                 "hooks": [{"type": "command", "command": "echo other-hook"}]},
            ],
        },
    }, ensure_ascii=False), encoding="utf-8")

    r = _run_install("--settings", str(settings), "--home", str(home))
    assert r.returncode == 0, r.stderr

    data = json.loads(settings.read_text(encoding="utf-8"))
    # 已有配置与其他钩子保留
    assert data["model"] == "claude-3-5-sonnet"
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo other-hook"
    # 两条 dreaming 钩子就位
    assert "SessionStart" in data["hooks"]
    assert "Stop" in data["hooks"]
    for event in ("SessionStart", "Stop"):
        cmd = data["hooks"][event][0]["hooks"][0]["command"]
        assert COMMAND_MARKER in cmd
        assert f"--home {home}" in cmd  # --home 已写死


def test_install_idempotent(tmp_path: Path):
    settings = tmp_path / "settings.json"
    home = tmp_path / "home"
    _run_install("--settings", str(settings), "--home", str(home))
    r2 = _run_install("--settings", str(settings), "--home", str(home))
    assert r2.returncode == 0
    assert "no change" in r2.stdout
    assert len(_our_entries(settings)) == 2  # SessionStart + Stop 各一条，不重复


def test_uninstall_precise(tmp_path: Path):
    settings = tmp_path / "settings.json"
    home = tmp_path / "home"
    settings.write_text(json.dumps({
        "model": "claude-3-5-sonnet",
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": "echo other-start"}]},
            ],
        },
    }, ensure_ascii=False), encoding="utf-8")

    _run_install("--settings", str(settings), "--home", str(home))
    assert len(_our_entries(settings)) == 2

    r = _run_install("--uninstall", "--settings", str(settings))
    assert r.returncode == 0, r.stderr

    data = json.loads(settings.read_text(encoding="utf-8"))
    assert _our_entries(settings) == []  # 我们写的已精准移除
    # 他人配置与其他钩子原样保留
    assert data["model"] == "claude-3-5-sonnet"
    assert data["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "echo other-start"
    # Stop 只被我们写过 → 已整体移除
    assert "Stop" not in data["hooks"]


def test_dry_run_writes_nothing(tmp_path: Path):
    settings = tmp_path / "settings.json"
    home = tmp_path / "home"
    r = _run_install("--settings", str(settings), "--home", str(home), "--dry-run")
    assert r.returncode == 0
    assert "[dry-run]" in r.stdout
    assert not settings.exists()  # 未落盘


# ---------------------------------------------------------------------------
# 2. SessionStart：开场递送端到端
# ---------------------------------------------------------------------------
def test_session_start_e2e(tmp_path: Path):
    settings = tmp_path / "settings.json"
    home = tmp_path / "home"

    # 种入综合稿 + 一条来自别会话的通气条目
    (home / "dreams").mkdir(parents=True, exist_ok=True)
    (home / "dreams" / "SYNTHESIS.md").write_text(
        "## 节\n### 条目A\n正文A\n", encoding="utf-8")
    (home / "dreaming").mkdir(parents=True, exist_ok=True)
    (home / "dreaming" / "journal.jsonl").write_text(
        json.dumps({"v": 1, "ts": "2026-12-02T10:00:00+08:00",
                    "session_id": "sess-other", "type": "fact",
                    "text": "把登录问题解决了"}, ensure_ascii=False) + "\n",
        encoding="utf-8")

    _run_install("--settings", str(settings), "--home", str(home))
    cmd = _hook_command(settings, "SessionStart")

    r = _run_hook_command(
        cmd, json.dumps({"session_id": "sess-start",
                         "hook_event_name": "SessionStart", "source": "startup"}))
    assert r.returncode == 0, r.stderr
    assert "正文A" in r.stdout          # 综合稿递送
    assert "把登录问题解决了" in r.stdout  # 跨会话记事增量

    # prefetch 水位 + 强度账已更新
    pstate = json.loads((home / "dreaming" / "prefetch_state.json").read_text(encoding="utf-8"))
    assert "sess-start" in pstate
    strength = json.loads((home / "dreams" / "strength.json").read_text(encoding="utf-8"))
    assert strength["synth"]["条目A"]["use_count"] == 1


# ---------------------------------------------------------------------------
# 3. Stop：结束捕获端到端 + 重复触发不重复写轮次
# ---------------------------------------------------------------------------
def test_stop_e2e_and_idempotent(tmp_path: Path):
    settings = tmp_path / "settings.json"
    home = tmp_path / "home"

    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "message": {"role": "user",
                                                "content": [{"type": "text", "text": "第一问"}]}},
                   ensure_ascii=False) + "\n"
        + json.dumps({"type": "assistant", "message": {"role": "assistant",
                                                       "content": [{"type": "text", "text": "第一答"}]}},
                     ensure_ascii=False) + "\n"
        + json.dumps({"type": "user", "message": {"role": "user",
                                                  "content": [{"type": "text", "text": "第二问"}]}},
                     ensure_ascii=False) + "\n"
        + json.dumps({"type": "assistant", "message": {"role": "assistant",
                                                       "content": [{"type": "text", "text": "第二答"}]}},
                     ensure_ascii=False) + "\n",
        encoding="utf-8")

    _run_install("--settings", str(settings), "--home", str(home))
    cmd = _hook_command(settings, "Stop")

    hook_json = json.dumps({"session_id": "sess-stop",
                            "transcript_path": str(transcript.resolve()),
                            "hook_event_name": "Stop", "stop_hook_active": False})

    r1 = _run_hook_command(cmd, hook_json)
    assert r1.returncode == 0, r1.stderr

    lines = _raw_lines(home, "sess-stop")
    turns = [l for l in lines if l["type"] == "turn"]
    ends = [l for l in lines if l["type"] == "session_end"]
    assert len(turns) == 2
    assert len(ends) == 1
    assert turns[0]["user"] == "第一问" and turns[0]["assistant"] == "第一答"
    assert turns[1]["user"] == "第二问" and turns[1]["assistant"] == "第二答"

    # journal 机械 session_end 就位（只 1 条）
    journal_lines = (home / "dreaming" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    jends = [json.loads(l) for l in journal_lines if l.strip()
             if json.loads(l).get("type") == "session_end"]
    assert len(jends) == 1
    assert jends[0]["session_id"] == "sess-stop"

    # 重复触发：不重复写同一轮、不重复写 session_end
    r2 = _run_hook_command(cmd, hook_json)
    assert r2.returncode == 0, r2.stderr
    lines2 = _raw_lines(home, "sess-stop")
    assert len([l for l in lines2 if l["type"] == "turn"]) == 2  # 轮次不重复
    assert len([l for l in lines2 if l["type"] == "session_end"]) == 1  # 收尾不重复
    journal_lines2 = (home / "dreaming" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    assert len([l for l in journal_lines2 if l.strip()
                and json.loads(l).get("type") == "session_end"]) == 1


# ---------------------------------------------------------------------------
# 4. 降级说明在位 + 配置片段脱敏
# ---------------------------------------------------------------------------
def test_degradation_notes_and_no_real_path():
    top_readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    hooks_readme = (HOOKS_DIR / "README.md").read_text(encoding="utf-8")

    for phrase in DEGRADATION_PHRASES:
        assert phrase in top_readme, f"顶层 README 缺降级词 {phrase!r}"
        assert phrase in hooks_readme, f"adapters/hooks/README 缺降级词 {phrase!r}"

    # 卸载步骤与故障排查在位
    assert "卸载" in hooks_readme
    assert "故障排查" in hooks_readme

    # 配置示例脱敏：不含真实个人路径，含占位符
    assert "/Users/" not in hooks_readme, "adapters/hooks/README 出现真实路径"
    assert "<YOUR_DREAMING_HOME>" in hooks_readme

    # 脚本源码也不含真实个人路径
    for py in _hooks_py_files():
        assert "/Users/" not in py.read_text(encoding="utf-8"), py.name
