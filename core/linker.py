"""Zero-residue multi-agent linker: ``dreamory link`` / ``unlink`` / ``discover``.

Design & safety guarantees (v0.4.1):
1. Versioned manifest (``<home>/manifest.json``, ``schema_version: 1``):
   records every touched external config file, backup path, injected MCP key,
   hook script path, and native-memory toggle. Newer ``unlink`` MUST always be
   able to parse and cleanly roll back older manifest schema versions.
2. Explicit ``DREAMORY_HOME`` precedence redline:
   never silently overwrites an explicit ``DREAMORY_HOME`` env var or existing
   host config pointing elsewhere unless ``override_env=True`` is explicitly set.
3. Orca-style clean footprint & additive merge:
   all generated hook scripts live under ``<home>/hooks/``; external agent
   configs receive only additive entries (never clobbering existing Orca hooks
   or other MCP servers), with timestamped backups created beforehand.
4. Native memory conflict guidance:
   detects simple native auto-memory on Claude Code / Codex and returns clear
   guidance (plus optional ``disable_native_memory=True`` toggle tracked in
   manifest so ``unlink`` restores it cleanly). Hermes defaults to ``supplement``.
5. Passive discovery only:
   ``discover_agents()`` is strictly read-only and never modifies external files.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Optional

from .config import has_explicit_dreamory_home
from .inbox import safe_agent_name

MANIFEST_FILENAME = "manifest.json"
MANIFEST_SCHEMA_VERSION = 1
HOOKS_DIRNAME = "hooks"
MCP_SERVER_KEY = "dreamory"
HOOK_MARKER = "dreamory-managed-hook"

SUPPORTED_AGENTS = ("antigravity", "claude", "codex", "hermes", "cursor")


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def manifest_path(home: Path | str) -> Path:
    return Path(home) / MANIFEST_FILENAME


def _empty_manifest() -> dict[str, Any]:
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "updated_at": _now_iso(),
        "agents": {},
    }


def migrate_manifest(raw: Any) -> dict[str, Any]:
    """Normalize any legacy or current manifest schema into the current in-memory format.

    Guarantees backwards compatibility so newer ``dreamory unlink`` can always
    read and roll back manifests written by older versions (including v0/v1).
    """
    if not isinstance(raw, dict):
        return _empty_manifest()
    ver = raw.get("schema_version")
    # v0 legacy format: {"links": {...}} or missing schema_version
    if ver is None and isinstance(raw.get("links"), dict):
        agents: dict[str, Any] = {}
        for name, rec in raw["links"].items():
            if not isinstance(rec, dict):
                continue
            agents[safe_agent_name(name)] = {
                "agent": safe_agent_name(name),
                "mode": rec.get("mode", "full"),
                "linked_at": rec.get("linked_at", ""),
                "hook_script": rec.get("hook_script", ""),
                "files": list(rec.get("files") or []),
                "native_memory_disabled": bool(rec.get("native_memory_disabled", False)),
                "original_schema_version": 0,
            }
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "updated_at": str(raw.get("updated_at") or _now_iso()),
            "agents": agents,
        }
    agents_map = raw.get("agents")
    if not isinstance(agents_map, dict):
        agents_map = {}
    return {
        "schema_version": int(ver) if isinstance(ver, int) else MANIFEST_SCHEMA_VERSION,
        "updated_at": str(raw.get("updated_at") or _now_iso()),
        "agents": dict(agents_map),
    }


def load_manifest(home: Path | str) -> dict[str, Any]:
    path = manifest_path(home)
    if not path.is_file():
        return _empty_manifest()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return _empty_manifest()
    return migrate_manifest(raw)


def save_manifest(home: Path | str, data: dict[str, Any]) -> Path:
    path = manifest_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = dict(data)
    out["schema_version"] = MANIFEST_SCHEMA_VERSION
    out["updated_at"] = _now_iso()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _agent_roots(user_home: Optional[Path] = None) -> dict[str, Path]:
    base = (user_home or Path.home()).expanduser()
    return {
        "antigravity": base / ".gemini",
        "claude": base / ".claude",
        "codex": base / ".codex",
        "hermes": base / ".hermes",
        "cursor": base / ".cursor",
    }


def _detect_native_memory(agent: str, root: Path) -> tuple[bool, str]:
    """Return ``(enabled_or_present, guidance_note)`` for host native memory."""
    if agent == "claude":
        settings_file = root / "settings.json"
        enabled = True
        if settings_file.is_file():
            try:
                cfg = json.loads(settings_file.read_text(encoding="utf-8"))
                if isinstance(cfg, dict) and cfg.get("autoMemoryEnabled") is False:
                    enabled = False
            except (json.JSONDecodeError, OSError):
                pass
        if enabled:
            return True, "检测到 Claude Code 原生 autoMemory 未关闭，建议开启 --disable-native-memory 避免双记忆漂移与上下文叠加。"
        return False, ""
    if agent == "codex":
        cfg_file = root / "config.toml"
        if cfg_file.is_file():
            text = cfg_file.read_text(encoding="utf-8", errors="replace")
            if _codex_native_memory_disabled(text):
                return False, ""
        return True, "检测到 Codex 原生记忆较简陋，建议切 full 模式并关闭原生记忆以避免双写冲突。"
    if agent == "hermes":
        return True, "Hermes 原生 USER.md/MEMORY.md 较完善，默认走 supplement（补充模式），不关闭其原生记忆。"
    return False, ""



def _codex_native_memory_disabled(toml_text: str) -> bool:
    """Only a master switch or both disabled memory operations mean fully off."""
    section = ""
    disabled = set()
    for line in toml_text.splitlines():
        line = line.partition("#")[0].strip()
        if line.startswith("["):
            section = line
        elif "=" in line:
            name, value = line.split("=", 1)
            if value.strip() == "false":
                disabled.add((section, name.strip()))
    return (("", "memory_enabled") in disabled or ("[features]", "memories") in disabled
            or {("[memories]", "generate_memories"), ("[memories]", "use_memories")} <= disabled)


def _mcp_command() -> tuple[str, list[str]]:
    """Absolute MCP launch command (v0.4.2): GUI-minimal PATH must not matter.

    Prefer the installed ``dreamory-mcp`` console script resolved to an
    absolute path; fall back to the current interpreter running the module.
    """
    found = shutil.which("dreamory-mcp")
    if found:
        return str(Path(found).absolute()), []
    return sys.executable, ["-m", "adapters.mcp"]


# Per-agent hook event names (v0.4.2): Claude Code uses SessionStart with the
# nested {matcher, hooks:[{type, command}]} shape; Antigravity-style hosts
# use the flat PreInvocation list. Writing Antigravity's name into Claude's
# settings.json meant the briefing hook never fired.
HOOK_EVENTS = {
    "claude": "SessionStart",
    "antigravity": "PreInvocation",
    "cursor": "PreInvocation",
    "hermes": "PreInvocation",
}

def discover_agents(
    home: Path | str,
    *,
    user_home: Optional[Path] = None,
) -> dict[str, Any]:
    """Read-only scan for installed local agents and unlinked newcomers (never modifies files)."""
    manifest = load_manifest(home)
    linked_set = set(manifest.get("agents", {}).keys())
    roots = _agent_roots(user_home)

    installed: list[dict[str, Any]] = []
    unlinked_reminders: list[dict[str, str]] = []

    for agent, root in roots.items():
        if not root.is_dir():
            continue
        has_native, native_note = _detect_native_memory(agent, root)
        recommended_mode = "supplement" if agent == "hermes" else "full"
        is_linked = agent in linked_set
        info = {
            "agent": agent,
            "root": str(root),
            "linked": is_linked,
            "recommended_mode": recommended_mode,
            "native_memory_detected": has_native,
            "native_memory_note": native_note,
        }
        installed.append(info)
        if not is_linked:
            unlinked_reminders.append({
                "agent": agent,
                "message": f"检测到本机已安装 {agent}（{root}），尚未接入 dreamory，可按需运行: dreamory link {agent}",
            })

    return {
        "ok": True,
        "home": str(Path(home).expanduser()),
        "installed": installed,
        "unlinked_reminders": unlinked_reminders,
    }


def _backup_file(path: Path, stamp: str) -> str:
    if not path.is_file():
        return ""
    bak = path.with_name(f"{path.name}.bak-dreamory-{stamp}")
    if not bak.exists():
        shutil.copy2(path, bak)
    return str(bak)


def _write_hook_script(home_path: Path, agent: str) -> Path:
    hooks_dir = home_path / HOOKS_DIRNAME
    hooks_dir.mkdir(parents=True, exist_ok=True)
    script_path = hooks_dir / f"{agent}_hook.py"
    script_body = (
        "#!/usr/bin/env python3\n"
        f'"""{HOOK_MARKER} for {agent} (managed under ~/.dreamory/hooks/)."""\n'
        "import os, subprocess, sys\n"
        f'HOME_DIR = os.environ.get("DREAMORY_HOME") or {str(home_path)!r}\n'
        f'AGENT = {agent!r}\n'
        "def main() -> int:\n"
        "    event = sys.argv[1] if len(sys.argv) > 1 else 'deliver'\n"
        "    env = dict(os.environ, DREAMORY_HOME=HOME_DIR, DREAMORY_AGENT=AGENT)\n"
        "    cmd = ['dreamory-hooks', event, '--home', HOME_DIR]\n"
        "    return subprocess.call(cmd, env=env)\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n"
    )
    script_path.write_text(script_body, encoding="utf-8")
    try:
        script_path.chmod(0o755)
    except OSError:
        pass
    return script_path


def _merge_json_mcp_and_hooks(
    cfg_path: Path,
    *,
    home_str: str,
    agent: str,
    hook_script: Path,
    stamp: str,
    disable_native: bool,
) -> dict[str, Any]:
    """Additive JSON merge: never overwrites existing hooks (e.g., Orca) or other MCP servers."""
    bak = _backup_file(cfg_path, stamp)
    existed = cfg_path.is_file()
    data: dict[str, Any] = {}
    if existed:
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (json.JSONDecodeError, OSError):
            data = {}

    # 1. Additive MCP entry
    mcp_servers = data.setdefault("mcpServers", {})
    if not isinstance(mcp_servers, dict):
        mcp_servers = {}
        data["mcpServers"] = mcp_servers
    mcp_cmd, mcp_prefix = _mcp_command()
    mcp_servers[MCP_SERVER_KEY] = {
        "command": mcp_cmd,
        "args": [*mcp_prefix, "--home", home_str],
        "env": {
            "DREAMORY_HOME": home_str,
            "DREAMORY_AGENT": agent,
        },
    }

    # 2. Additive Hook entry (append only if not already present; preserves Orca hooks)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks
    hook_cmd = f"python3 {hook_script} deliver"
    hook_event = HOOK_EVENTS.get(agent, "PreInvocation")
    if agent == "claude" and isinstance(hooks.get("PreInvocation"), list):
        legacy = [item for item in hooks["PreInvocation"]
                  if not (isinstance(item, dict) and item.get("id") == f"{HOOK_MARKER}:claude")]
        if legacy:
            hooks["PreInvocation"] = legacy
        else:
            del hooks["PreInvocation"]
    event_list = hooks.setdefault(hook_event, [])
    if isinstance(event_list, list):
        if agent == "claude":
            already = any(
                isinstance(item, dict)
                and any(isinstance(h, dict) and h.get("command") == hook_cmd
                        for h in item.get("hooks") or [])
                for item in event_list
            )
            if not already:
                event_list.append({
                    "matcher": "",
                    "hooks": [{"type": "command", "command": hook_cmd}],
                })
        else:
            already = any(
                isinstance(item, dict) and item.get("command") == hook_cmd
                for item in event_list
            )
            if not already:
                event_list.append({
                    "id": f"{HOOK_MARKER}:{agent}",
                    "command": hook_cmd,
                })

    # 3. Optional native memory disable (Claude Code settings)
    prev_native = None
    if disable_native and agent == "claude":
        prev_native = data.get("autoMemoryEnabled", "__unset__")
        data["autoMemoryEnabled"] = False

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "path": str(cfg_path),
        "format": "json",
        "backup": bak,
        "existed_before": existed,
        "mcp_key": MCP_SERVER_KEY,
        "hook_id": f"{HOOK_MARKER}:{agent}",
        "hook_cmd": hook_cmd,
        "hook_event": hook_event,
        "prev_native_memory": prev_native,
    }


def _merge_codex_toml(
    cfg_path: Path,
    *,
    home_str: str,
    agent: str,
    stamp: str,
    disable_native: bool,
) -> dict[str, Any]:
    """Additive TOML block merge with explicit start/end markers for clean unlink."""
    bak = _backup_file(cfg_path, stamp)
    existed = cfg_path.is_file()
    text = cfg_path.read_text(encoding="utf-8", errors="replace") if existed else ""
    start_mark = f"# >>> dreamory:link:{agent}:start >>>"
    end_mark = f"# <<< dreamory:link:{agent}:end <<<"

    mcp_cmd, mcp_prefix = _mcp_command()
    args_toml = ", ".join(json.dumps(a) for a in [*mcp_prefix, "--home", home_str])
    block_lines = [
        start_mark,
        f"[mcp_servers.{MCP_SERVER_KEY}]",
        f"command = {json.dumps(mcp_cmd)}",
        f"args = [{args_toml}]",
        f"[mcp_servers.{MCP_SERVER_KEY}.env]",
        f"DREAMORY_HOME = {json.dumps(home_str)}",
        f'DREAMORY_AGENT = "{agent}"',
    ]
    if disable_native:
        block_lines.append("# native memory disabled by dreamory link")
    block_lines.append(end_mark)
    block = "\n".join(block_lines) + "\n"

    pattern = re.compile(
        re.escape(start_mark) + r".*?" + re.escape(end_mark) + r"\n?",
        re.DOTALL,
    )
    if pattern.search(text):
        new_text = pattern.sub(lambda _: block, text)
    else:
        sep = "\n" if text and not text.endswith("\n") else ""
        new_text = text + sep + ("\n" if text else "") + block

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(new_text, encoding="utf-8")
    return {
        "path": str(cfg_path),
        "format": "toml_block",
        "backup": bak,
        "existed_before": existed,
        "start_marker": start_mark,
        "end_marker": end_mark,
    }


def link_agent(
    home: Path | str,
    agent: str,
    *,
    user_home: Optional[Path] = None,
    mode: Optional[str] = None,
    disable_native_memory: bool = False,
    override_env: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Link an installed local agent into ``home`` (default ``~/.dreamory/``)."""
    agent_id = safe_agent_name(agent)
    if agent_id not in SUPPORTED_AGENTS:
        return {
            "ok": False,
            "error": f"不支持的 Agent: {agent_id}（支持: {', '.join(SUPPORTED_AGENTS)}）",
        }

    target_home = Path(home).expanduser()
    # Muse 红线 4a：显式 DREAMORY_HOME 优先，link 不得静默覆盖
    explicit_env = (os.environ.get("DREAMORY_HOME") or "").strip()
    if has_explicit_dreamory_home() and explicit_env:
        env_path = Path(explicit_env).expanduser()
        if env_path != target_home and not override_env:
            return {
                "ok": False,
                "blocked_by_env": True,
                "error": (
                    f"检测到显式环境变量 DREAMORY_HOME={env_path} 与目标 {target_home} 不一致；"
                    "按兼容红线禁止静默覆盖，请保持 DREAMORY_HOME 或显式传入 override_env=True。"
                ),
            }

    roots = _agent_roots(user_home)
    agent_root = roots[agent_id]
    resolved_mode = mode or ("supplement" if agent_id == "hermes" else "full")
    has_native, native_note = _detect_native_memory(agent_id, agent_root)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "agent": agent_id,
            "home": str(target_home),
            "mode": resolved_mode,
            "agent_root": str(agent_root),
            "native_memory_detected": has_native,
            "native_memory_warning": native_note,
        }

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    hook_script = _write_hook_script(target_home, agent_id)
    touched: list[dict[str, Any]] = []

    if agent_id == "codex":
        touched.append(
            _merge_codex_toml(
                agent_root / "config.toml",
                home_str=str(target_home),
                agent=agent_id,
                stamp=stamp,
                disable_native=disable_native_memory,
            )
        )
    elif agent_id == "claude":
        touched.append(
            _merge_json_mcp_and_hooks(
                agent_root / "settings.json",
                home_str=str(target_home),
                agent=agent_id,
                hook_script=hook_script,
                stamp=stamp,
                disable_native=disable_native_memory,
            )
        )
    elif agent_id == "antigravity":
        touched.append(
            _merge_json_mcp_and_hooks(
                agent_root / "config" / "dreamory_link.json",
                home_str=str(target_home),
                agent=agent_id,
                hook_script=hook_script,
                stamp=stamp,
                disable_native=False,
            )
        )
    else:
        # hermes / cursor
        touched.append(
            _merge_json_mcp_and_hooks(
                agent_root / "dreamory_link.json",
                home_str=str(target_home),
                agent=agent_id,
                hook_script=hook_script,
                stamp=stamp,
                disable_native=False,
            )
        )

    manifest = load_manifest(target_home)
    manifest["agents"][agent_id] = {
        "agent": agent_id,
        "mode": resolved_mode,
        "linked_at": _now_iso(),
        "hook_script": str(hook_script),
        "native_memory_disabled": bool(disable_native_memory and agent_id in ("claude", "codex")),
        "files": touched,
    }
    mpath = save_manifest(target_home, manifest)

    return {
        "ok": True,
        "agent": agent_id,
        "home": str(target_home),
        "mode": resolved_mode,
        "manifest": str(mpath),
        "hook_script": str(hook_script),
        "files_touched": [f["path"] for f in touched],
        "native_memory_warning": native_note if (has_native and not disable_native_memory) else "",
    }


def _revert_file_entry(entry: dict[str, Any]) -> bool:
    """Cleanly remove dreamory-injected items without disturbing third-party hooks (e.g., Orca)."""
    path = Path(str(entry.get("path") or ""))
    if not path.is_file():
        return True
    fmt = entry.get("format")
    if fmt == "json":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return False
        if not isinstance(data, dict):
            return False
        mcp_key = entry.get("mcp_key")
        if mcp_key and isinstance(data.get("mcpServers"), dict):
            data["mcpServers"].pop(mcp_key, None)
            if not data["mcpServers"]:
                data.pop("mcpServers", None)
        hook_id = entry.get("hook_id")
        hook_cmd = entry.get("hook_cmd")
        if isinstance(data.get("hooks"), dict):
            # 记录的事件名优先；旧版 manifest 无 hook_event 时两处都清
            # （含 v0.4.1 误写进 Claude settings 的 PreInvocation）。
            events = {entry.get("hook_event") or "PreInvocation", "PreInvocation",
                      "SessionStart"}
            for event in events:
                entries = data["hooks"].get(event)
                if not isinstance(entries, list):
                    continue
                kept = []
                for item in entries:
                    if not isinstance(item, dict):
                        kept.append(item)
                        continue
                    if (hook_id and item.get("id") == hook_id) or \
                            (hook_cmd and item.get("command") == hook_cmd):
                        continue
                    nested = item.get("hooks")
                    if isinstance(nested, list) and hook_cmd:
                        nested = [h for h in nested
                                  if not (isinstance(h, dict)
                                          and h.get("command") == hook_cmd)]
                        if not nested:
                            continue
                        item = {**item, "hooks": nested}
                    kept.append(item)
                if kept:
                    data["hooks"][event] = kept
                else:
                    data["hooks"].pop(event, None)
            if not data["hooks"]:
                data.pop("hooks", None)
        prev_native = entry.get("prev_native_memory")
        if prev_native == "__unset__":
            data.pop("autoMemoryEnabled", None)
        elif prev_native is not None:
            data["autoMemoryEnabled"] = prev_native

        if not data and not entry.get("existed_before", True):
            path.unlink()
        else:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True

    if fmt == "toml_block":
        start_mark = str(entry.get("start_marker") or "")
        end_mark = str(entry.get("end_marker") or "")
        if not start_mark or not end_mark:
            return False
        text = path.read_text(encoding="utf-8", errors="replace")
        pattern = re.compile(
            r"\n?" + re.escape(start_mark) + r".*?" + re.escape(end_mark) + r"\n?",
            re.DOTALL,
        )
        new_text = pattern.sub("\n", text).strip()
        if not new_text and not entry.get("existed_before", True):
            path.unlink()
        else:
            path.write_text((new_text + "\n") if new_text else "", encoding="utf-8")
        return True

    return True


def unlink_agent(
    home: Path | str,
    agent: Optional[str] = None,
    *,
    all_agents: bool = False,
) -> dict[str, Any]:
    """Zero-residue unlink using versioned ``manifest.json``; preserves all memory data."""
    target_home = Path(home).expanduser()
    manifest = load_manifest(target_home)
    agents_map: dict[str, Any] = manifest.get("agents", {})

    if all_agents:
        targets = list(agents_map.keys())
    elif agent:
        aid = safe_agent_name(agent)
        if aid not in agents_map:
            return {"ok": False, "error": f"manifest 中未找到已接入的 Agent: {aid}"}
        targets = [aid]
    else:
        return {"ok": False, "error": "请指定 agent 名称或传入 all_agents=True"}

    unlinked: list[str] = []
    for aid in targets:
        rec = agents_map.get(aid) or {}
        for fentry in rec.get("files") or []:
            if isinstance(fentry, dict):
                _revert_file_entry(fentry)
        hscript = str(rec.get("hook_script") or "")
        if hscript and Path(hscript).is_file():
            try:
                Path(hscript).unlink()
            except OSError:
                pass
        agents_map.pop(aid, None)
        unlinked.append(aid)

    save_manifest(target_home, manifest)
    return {
        "ok": True,
        "unlinked": unlinked,
        "remaining": list(agents_map.keys()),
        "memory_preserved": True,
    }
