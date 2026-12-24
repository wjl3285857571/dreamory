"""v0.4.1 第二批验收单测：
1. dreamory link / unlink / discover（manifest.json 版本化与旧版回滚、Orca Hook 共存防覆盖、
   DREAMORY_HOME 显式优先禁止静默覆盖、原生简陋记忆关闭引导与还原、新 Agent 只读发现、unlink 零残骸）
2. 静默门控每日简报 6 条定版通用原语与跨平台补梦 10 分钟超时降级
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from core import briefing, linker


# ---------------------------------------------------------------------------
# 1. dreamory link / unlink / discover
# ---------------------------------------------------------------------------

def test_link_preserves_orca_hooks_and_unlink_zero_residue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DREAMORY_HOME", raising=False)
    monkeypatch.delenv("DREAMING_HOME", raising=False)
    fake_user = tmp_path / "user"
    claude_dir = fake_user / ".claude"
    claude_dir.mkdir(parents=True)

    # 预置 Orca 已有 Hook 与其他 MCP Server，验证追加合并绝不覆盖
    existing_settings = {
        "mcpServers": {
            "other-tool": {"command": "other-mcp", "args": []}
        },
        "hooks": {
            "PreInvocation": [
                {"id": "orca-hook", "command": "/Users/example/.orca/agent-hooks/claude-hook.sh"}
            ]
        },
    }
    settings_path = claude_dir / "settings.json"
    settings_path.write_text(json.dumps(existing_settings, indent=2), encoding="utf-8")

    global_home = tmp_path / "dreamory_global"
    (global_home / "dreams").mkdir(parents=True)
    (global_home / "dreams" / "SYNTHESIS.md").write_text("# SYNTHESIS\nkeep me\n", encoding="utf-8")

    res = linker.link_agent(
        global_home,
        "claude",
        user_home=fake_user,
        disable_native_memory=True,
    )
    assert res["ok"] is True
    assert Path(res["hook_script"]).is_file()
    assert Path(res["hook_script"]).parent == global_home / "hooks"

    # 验证 Orca Hook 与其他 MCP 完好保留，且 dreamory 已追加、原生记忆已关
    updated = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "other-tool" in updated["mcpServers"]
    assert "dreamory" in updated["mcpServers"]
    pre_hooks = updated["hooks"]["PreInvocation"]
    assert any(h.get("id") == "orca-hook" for h in pre_hooks)
    # v0.4.2: Claude 自己的事件名 SessionStart（嵌套 matcher/hooks 形状），
    # 不再误写 Antigravity 的 PreInvocation
    session_hooks = updated["hooks"]["SessionStart"]
    assert any(
        "claude_hook.py" in str(h.get("command"))
        for entry in session_hooks for h in entry.get("hooks") or []
    )
    assert updated["autoMemoryEnabled"] is False

    # 验证 manifest.json 带 schema_version
    mdata = json.loads((global_home / "manifest.json").read_text(encoding="utf-8"))
    assert mdata["schema_version"] == linker.MANIFEST_SCHEMA_VERSION
    assert "claude" in mdata["agents"]

    # 无痕卸载：还原 settings.json（Orca 仍在、dreamory 与 autoMemoryEnabled 均移除）、删 hook 脚本、保留记忆数据
    un = linker.unlink_agent(global_home, "claude")
    assert un["ok"] is True
    assert un["memory_preserved"] is True
    assert not Path(res["hook_script"]).exists()
    reverted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "other-tool" in reverted["mcpServers"]
    assert "dreamory" not in reverted["mcpServers"]
    assert len(reverted["hooks"]["PreInvocation"]) == 1
    assert reverted["hooks"]["PreInvocation"][0]["id"] == "orca-hook"
    assert "SessionStart" not in reverted["hooks"]
    assert "autoMemoryEnabled" not in reverted
    assert (global_home / "dreams" / "SYNTHESIS.md").is_file()


def test_link_blocked_by_explicit_dreamory_home_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = tmp_path / "custom_env_home"
    target = tmp_path / "other_target"
    monkeypatch.setenv("DREAMORY_HOME", str(explicit))
    res = linker.link_agent(target, "codex", user_home=tmp_path)
    assert res["ok"] is False
    assert res["blocked_by_env"] is True


def test_unlink_reads_legacy_v0_manifest(tmp_path: Path) -> None:
    fake_user = tmp_path / "user"
    codex_dir = fake_user / ".codex"
    codex_dir.mkdir(parents=True)
    toml_path = codex_dir / "config.toml"
    toml_path.write_text(
        'model = "gpt"\n\n'
        '# >>> dreamory:link:codex:start >>>\n'
        '[mcp_servers.dreamory]\ncommand = "dreamory-mcp"\n'
        '# <<< dreamory:link:codex:end <<<\n',
        encoding="utf-8",
    )
    home = tmp_path / "global"
    home.mkdir()
    # 写入老版本 v0 manifest（无 schema_version，使用旧键 links）
    legacy_manifest = {
        "links": {
            "codex": {
                "mode": "full",
                "files": [{
                    "path": str(toml_path),
                    "format": "toml_block",
                    "existed_before": True,
                    "start_marker": "# >>> dreamory:link:codex:start >>>",
                    "end_marker": "# <<< dreamory:link:codex:end <<<",
                }],
            }
        }
    }
    (home / "manifest.json").write_text(json.dumps(legacy_manifest), encoding="utf-8")

    un = linker.unlink_agent(home, "codex")
    assert un["ok"] is True
    cleaned = toml_path.read_text(encoding="utf-8")
    assert 'model = "gpt"' in cleaned
    assert "dreamory-mcp" not in cleaned


def test_discover_is_read_only_and_detects_native_memory(tmp_path: Path) -> None:
    fake_user = tmp_path / "user"
    (fake_user / ".claude").mkdir(parents=True)
    (fake_user / ".hermes").mkdir(parents=True)
    home = tmp_path / "global"
    res = linker.discover_agents(home, user_home=fake_user)
    assert res["ok"] is True
    assert not (home / "manifest.json").exists()
    agents = {item["agent"]: item for item in res["installed"]}
    assert agents["claude"]["recommended_mode"] == "full"
    assert agents["hermes"]["recommended_mode"] == "supplement"
    assert len(res["unlinked_reminders"]) == 2


# ---------------------------------------------------------------------------
# 2. 静默门控每日简报 6 条定版通用原语与跨平台补梦降级
# ---------------------------------------------------------------------------

def test_briefing_gate_4_5h_away_and_1h_hardware_idle_stop(tmp_path: Path) -> None:
    t0 = datetime.datetime(2026, 12, 24, 1, 0, 0).astimezone()
    # 首次前台打开 -> 触发首次简报
    r1 = briefing.check_greeting_gate(tmp_path, is_foreground=True, now=t0, idle_seconds=10.0)
    assert r1["should_trigger"] is True
    assert r1["reason"] == "first_briefing"

    # 2 小时后仍在活跃窗口内 -> 静默不触发，但刷新 last_active_at
    t1 = t0 + datetime.timedelta(hours=2)
    r2 = briefing.check_greeting_gate(tmp_path, is_foreground=True, now=t1, idle_seconds=5.0)
    assert r2["should_trigger"] is False
    assert r2["reason"] == "within_active_window"

    # 3 小时后熄屏挂机（硬件键鼠空闲 4000s > 3600s）-> 不刷新 last_active_at，静默跳过
    t2 = t1 + datetime.timedelta(hours=3)
    r3 = briefing.check_greeting_gate(tmp_path, is_foreground=True, now=t2, idle_seconds=4000.0)
    assert r3["should_trigger"] is False
    assert r3["reason"] == "hardware_idle"
    assert r3["state_updated"] is False

    # 又过 2 小时（距真正活跃 t1 已满 5 小时 >= 4.5h），人回到电脑前（idle=2s）-> 准确触发！
    t3 = t1 + datetime.timedelta(hours=5)
    r4 = briefing.check_greeting_gate(tmp_path, is_foreground=True, now=t3, idle_seconds=2.0)
    assert r4["should_trigger"] is True
    assert r4["reason"] == "away_threshold_met"
    assert r4["away_hours"] >= 4.5
    assert r4["trigger_prompt"] == briefing.MINIMAL_TRIGGER_PROMPT


def test_briefing_single_file_numbered_open_items_and_catchup_timeout(tmp_path: Path) -> None:
    # 造一个昨日 raw 会话（无对应日记）以触发漏梦检测
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    raw_dir = tmp_path / "dreaming" / "raw"
    raw_dir.mkdir(parents=True)
    turn = {
        "v": 1, "type": "turn", "ts": f"{yesterday}T12:00:00+08:00",
        "session_id": "s-missed", "turn": 1, "user": "测试漏梦", "assistant": "收到",
    }
    (raw_dir / "s-missed.jsonl").write_text(json.dumps(turn, ensure_ascii=False) + "\n", encoding="utf-8")

    # 模拟补梦超时降级（返回 False）
    res = briefing.prepare_briefing_with_catchup(
        tmp_path,
        highlights=["v0.4.0 已发布"],
        open_items=["- 审核 v0.4.1 交付报告", "确认本机 link 范围", "3. 排查旧节点"],
        dream_reflection="保持极简与可逆。",
        catchup_runner=lambda dates, timeout: False,
        catchup_timeout_seconds=600.0,
    )
    assert res["ok"] is True
    assert res["catchup_status"] == "timeout_degraded"
    assert yesterday in res["missed_dates"]

    brief_text = Path(res["brief_file"]).read_text(encoding="utf-8")
    assert "1. 审核 v0.4.1 交付报告" in brief_text
    assert "2. 确认本机 link 范围" in brief_text
    assert "3. 排查旧节点" in brief_text
    assert "已降级先出简报" in brief_text


def test_hardware_idle_unknown_platform_degrades_safely() -> None:
    assert briefing.get_hardware_idle_seconds(system_name="plan9") is None
