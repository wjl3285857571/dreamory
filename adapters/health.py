"""Explicit, passive checks for managed desktop integrations. Never execute config."""
from __future__ import annotations

import json
import os
from pathlib import Path

from core import linker

try:
    import tomllib
except ImportError:
    tomllib = None


def _read(root, name):
    path = root / name
    if root.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError
    text = path.read_text(encoding="utf-8")
    return tomllib.loads(text) if name.endswith(".toml") else json.loads(text)


def _hooks(data, event, script):
    return sum(script in command.get("command", "")
               for group in data.get("hooks", {}).get(event, [])
               for command in group.get("hooks", [group]))


def _check(home, agent, root):
    if agent == "codex" and tomllib is None:
        return {"status": "unknown", "issues": ["toml_unavailable"]}
    codex = agent == "codex"
    data = _read(root, "config.toml" if codex else "settings.json")
    server = data.get("mcp_servers" if codex else "mcpServers", {}).get("dreamory", {})
    issues = []
    cmd = Path(server.get("command", ""))
    if not cmd.is_absolute() or not cmd.is_file() or not os.access(cmd, os.X_OK):
        issues.append("command_unavailable")
    env = server.get("env", {})
    args = server.get("args", [])
    if (env.get("DREAMORY_HOME") != str(home) or env.get("DREAMORY_AGENT") != agent
            or not isinstance(args, list) or args.count("--home") != 1
            or args[-2:] != ["--home", str(home)]):
        issues.append("home_mismatch")
    if not codex:
        script = home / "hooks/claude_hook.py"
        if not script.is_file() or not _hooks(data, "SessionStart", str(script)):
            issues.append("missing_hook")
        if _hooks(data, "SessionStart", str(script)) > 1 or _hooks(data, "PreInvocation", str(script)):
            issues.append("duplicate_hook")
    elif (root / "hooks.json").exists():
        hooks = _read(root, "hooks.json")
        counts = [_hooks(hooks, event, "codex_hook.py") for event in
                  ("SessionStart", "UserPromptSubmit", "Stop")]
        if max(counts) > 1:
            issues.append("duplicate_hook")
        if any(counts) and not counts[-1]:
            issues.append("missing_stop")
    return {"status": "error" if issues else "ok", "issues": issues}


def check_hosts(home: Path) -> dict:
    try:
        managed = _read(home, "manifest.json")["agents"]
        if not isinstance(managed, dict):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return {"manifest": {"status": "unknown", "issues": ["manifest_unavailable"]}}
    roots = linker._agent_roots()
    result = {}
    for agent in ("claude", "codex"):
        if agent not in managed:
            continue
        try:
            result[agent] = _check(home, agent, roots[agent])
        except (OSError, ValueError, TypeError, AttributeError):
            result[agent] = {"status": "error", "issues": ["config_unavailable"]}
    return result or {"manifest": {"status": "unknown", "issues": ["no_supported_hosts"]}}
