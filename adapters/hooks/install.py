"""安装 / 卸载 dreaming hooks 到 Claude Code ``settings.json``（幂等合并，不覆盖他人配置）。

一键跑（复制粘贴级）：

    python3 adapters/hooks/install.py                       # 写入 ~/.claude/settings.json
    python3 adapters/hooks/install.py --home <数据目录>       # 钩子命令里带上 --home
    python3 adapters/hooks/install.py --settings <path> --home <数据目录> --dry-run
    python3 adapters/hooks/install.py --uninstall --settings <path>

只增改 ``hooks.SessionStart`` 与 ``hooks.Stop`` 两条 dreaming 钩子，绝不覆盖用户已有的
其他配置项与其他钩子；卸载只精准移除 dreaming 写入的钩子条目。脚本与示例不含真实个人
路径。
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any, Optional

DEFAULT_SETTINGS = "~/.claude/settings.json"
EVENT_SESSION_START = "SessionStart"
EVENT_STOP = "Stop"
HOOK_TIMEOUT = 60
# 标记：我们写入的钩子命令都指向本模块的 __main__.py，用它识别「dreaming 写的钩子」，
# 从而在卸载时精准移除、不误删他人钩子。
COMMAND_MARKER = "adapters/hooks/__main__.py"

_MAIN_PATH = Path(__file__).resolve().parent / "__main__.py"


def build_command(home: Optional[Path]) -> str:
    """构造钩子命令：``<python> <仓库>/adapters/hooks/__main__.py [--home <数据目录>]``。"""
    parts = [sys.executable, str(_MAIN_PATH)]
    if home is not None:
        parts += ["--home", str(home)]
    return " ".join(shlex.quote(p) for p in parts)


def _load_settings(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_settings(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _is_ours(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("command"), str) \
        and COMMAND_MARKER in entry["command"]


def _our_group(command: str) -> dict[str, Any]:
    return {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}


def _merge_hooks(hooks: dict[str, Any], event: str, command: str) -> bool:
    """把 ``command`` 作为 ``event`` 的新钩子组并入；已存在（含我们的标记）则不动。"""
    groups = hooks.get(event)
    if not isinstance(groups, list):
        hooks[event] = [_our_group(command)]
        return True
    for group in groups:
        if isinstance(group, dict):
            entries = group.get("hooks")
            if isinstance(entries, list) and any(_is_ours(e) for e in entries):
                return False  # 已安装，幂等
    groups.append(_our_group(command))
    return True


def _purge_hooks(hooks: dict[str, Any]) -> bool:
    """精准移除 dreaming 写入的钩子条目（保留其他钩子与其他事件）。返回是否改变。"""
    changed = False
    for event in list(hooks.keys()):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept_groups: list[Any] = []
        for group in groups:
            if not isinstance(group, dict):
                kept_groups.append(group)
                continue
            entries = group.get("hooks")
            if not isinstance(entries, list):
                kept_groups.append(group)
                continue
            kept = [e for e in entries if not _is_ours(e)]
            if len(kept) != len(entries):
                changed = True
            if kept:
                group["hooks"] = kept
                kept_groups.append(group)
            # 全被移除的空组直接丢弃
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
            changed = True
    return changed


def install(settings: Path, home: Optional[Path]) -> dict[str, Any]:
    """安装到 ``settings.json``，返回 ``{"data", "changed", "command"}`` 摘要。"""
    data = _load_settings(settings)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks
    command = build_command(home)
    changed_start = _merge_hooks(hooks, EVENT_SESSION_START, command)
    changed_stop = _merge_hooks(hooks, EVENT_STOP, command)
    return {"data": data, "changed": changed_start or changed_stop, "command": command}


def uninstall(settings: Path) -> dict[str, Any]:
    """卸载：精准移除 dreaming 钩子，返回 ``{"data", "changed"}`` 摘要。"""
    data = _load_settings(settings)
    hooks = data.get("hooks")
    changed = False
    if isinstance(hooks, dict):
        changed = _purge_hooks(hooks)
        if not hooks:
            data.pop("hooks", None)
    return {"data": data, "changed": changed}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dreaming-hooks-install",
        description="安装/卸载 dreaming Claude Code 钩子（SessionStart / Stop）到 settings.json",
    )
    parser.add_argument("--settings", default=DEFAULT_SETTINGS,
                        help=f"Claude Code settings.json 路径（缺省 {DEFAULT_SETTINGS}）")
    parser.add_argument("--home", default=None,
                        help="dreaming 数据根目录，写入钩子命令（缺省走 DREAMING_HOME 环境变量）")
    parser.add_argument("--uninstall", action="store_true",
                        help="精准移除 dreaming 写入的钩子（保留其他钩子与配置）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印将写入的内容，不落盘")
    args = parser.parse_args(argv)
    settings = Path(args.settings).expanduser()
    home = Path(args.home).expanduser() if args.home else None

    if args.uninstall:
        result = uninstall(settings)
        verb = "uninstall"
    else:
        result = install(settings, home)
        verb = "install"

    if args.dry_run:
        print(f"[dry-run] {verb}: {settings}")
        print(json.dumps(result["data"], ensure_ascii=False, indent=2))
        return 0

    _write_settings(settings, result["data"])
    if result.get("changed"):
        print(f"{verb} {settings}: updated")
    else:
        print(f"{verb} {settings}: no change (already installed / nothing to remove)")
    if not args.uninstall:
        print(f"hook command: {result['command']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
