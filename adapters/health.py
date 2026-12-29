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


def runtime(home, label=None):
    """Read host logs; optionally query an explicitly named macOS launch agent."""
    import datetime as dt
    import re
    import subprocess
    result = {"status": "unknown", "scheduler": "unknown"}
    path = home / "dreaming/nightly.log"
    if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(home.resolve()):
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 65536))
            lines = stream.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            match = re.match(r"^\[([0-9-]+ [0-9:]+)\] (.*)", line)
            if not match:
                continue
            stamp, msg = match.groups()
            state = None
            if "failed:" in msg or "ok=False" in msg or "invalid synthesis" in msg or "preserved:" in msg:
                state = "failed"
            elif "commit " in msg and "ok=True" in msg:
                state = "committed"
            elif "no missed dream dates" in msg:
                state = "idle"
            elif "Codex start" in msg:
                state = "started"
            if state is None:
                continue
            age = (dt.datetime.now() - dt.datetime.fromisoformat(stamp)).total_seconds()
            result.update(last_event=state, timestamp=stamp, stale=age > 36*3600)
            result["status"] = "error" if state == "failed" or age > 36*3600 else (
                "unknown" if state == "started" or age < 0 else "ok")
            date = re.search(r"\b\d{4}-\d\d-\d\d\b", msg)
            if date:
                result["diary_present"] = (home / "dreams" / (date[0] + ".md")).is_file()
            break
    if label:
        if not re.fullmatch(r"[a-zA-Z0-9][.a-zA-Z0-9_-]{0,199}", label):
            return {"status": "error", "scheduler": "invalid_label"}
        if not Path("/bin/launchctl").exists():
            if result["status"] != "error":
                result["status"] = "unknown"
            return result
        try:
            proc = subprocess.run(["/bin/launchctl", "list", label], capture_output=True,
                                  text=True, timeout=5, check=False)
            code = re.search(r'"LastExitStatus"\s*=\s*(-?\d+)', proc.stdout)
            running = bool(re.search(r'"PID"\s*=\s*\d+', proc.stdout))
            result.update(scheduler="unavailable" if proc.returncode else "loaded",
                          running=running, last_exit=int(code[1]) if code else None)
            if proc.returncode or (code and int(code[1])):
                result["status"] = "error"
        except (OSError, subprocess.TimeoutExpired):
            result["status"] = "error"
    return result


PORTS = ("mcp", "query", "opening", "prompt", "capture", "native")


def observe(reader, port):
    """端口首次实际被调用时只记标记，不收集参数、会话或对话。不能用作授权。"""
    from core import memory
    try:
        lib = reader.library
        profile = lib.profile(reader.host)
        if port not in PORTS or not profile.get("connection"):
            return
        path = lib.gate / "sessions" / (profile["connection"] + "." + port)
        if not path.exists():
            memory.atomic(path, b"1")
    except memory.FAILURES:
        return


def observations(lib, profile):
    from core import readgate
    key = profile.get("connection")
    return [port for port in PORTS if key and
            (lib.gate / "sessions" / (key + "." + port)).is_file()
            and readgate._regular(lib.gate / "sessions" / (key + "." + port)) == b"1"]


def capture_gaps(lib, profile):
    from core import readgate
    counts = {}
    if profile.get("connection"):
        for path in (lib.gate / "sessions").glob(profile["connection"] + "-*.gap"):
            for reason, total in json.loads(readgate._regular(path)).items():
                if reason in ("malformed", "unsupported", "invalid_time", "not_saved") and type(total) is int:
                    counts[reason] = counts.get(reason, 0) + total
    return counts
