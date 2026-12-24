"""Unified CLI entrypoint for dreamory v0.4.1 operations.

Subcommands:
- ``dreamory search <query>``   — BM25 + multi-filter read-only search (incl. RETIRED)
- ``dreamory revive <name>``    — deterministically revive an entry from RETIRED.md
- ``dreamory import <agent>``   — cold-start import of historical Codex / Claude sessions
- ``dreamory migrate``          — safe migration to ~/.dreamory with backup verification
- ``dreamory link <agent>``     — zero-residue additive linking with versioned manifest
- ``dreamory unlink [agent]``   — clean rollback using manifest.json (keeps memory data)
- ``dreamory discover``         — read-only scan for unlinked local agents
- ``dreamory briefing-check``   — silent-gated daily briefing check
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

from core import briefing, config, importer, linker, migrate, retire, search


def _cmd_search(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = search.RawSearch(home).search(
        args.query,
        since=args.since,
        until=args.until,
        max_results=args.limit,
        source=args.source,
        agent=args.agent,
        path=args.path,
        sort=args.sort,
        include_retired=not args.no_retired,
        fuzzy=args.fuzzy,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_revive(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = retire.revive_retired_entry(home, args.name, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_import(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    if args.agent == "codex" and not args.source:
        res = importer.import_codex_sessions(None, home, dry_run=args.dry_run)
    elif args.agent == "claude" and not args.source:
        res = importer.import_claude_sessions(None, home, dry_run=args.dry_run)
    else:
        if not args.source:
            print(json.dumps({"ok": False, "error": "--source is required for custom agent"},
                             ensure_ascii=False))
            return 2
        res = importer.import_agent_sessions(args.agent, args.source, home, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_migrate(args: argparse.Namespace) -> int:
    target = config.resolve_home(args.target) if args.target else config.default_global_home()
    extras = []
    for item in args.extra or []:
        if "=" not in item:
            print(json.dumps({"ok": False, "error": f"--extra must be agent=path, got: {item}"},
                             ensure_ascii=False))
            return 2
        agent_name, path_str = item.split("=", 1)
        extras.append((agent_name, path_str))
    res = migrate.migrate_home(
        args.primary,
        target,
        extra_sources=extras,
        backup_root=args.backup_root,
        conflict_report_dir=args.conflict_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_link(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = linker.link_agent(
        home,
        args.agent,
        mode=args.mode,
        disable_native_memory=args.disable_native_memory,
        override_env=args.override_env,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_unlink(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = linker.unlink_agent(home, args.agent, all_agents=args.all)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_discover(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = linker.discover_agents(home)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_briefing_check(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = briefing.check_greeting_gate(
        home,
        is_foreground=args.foreground,
        min_away_hours=args.min_away_hours,
        idle_stop_seconds=args.idle_stop_seconds,
        probe_hardware_idle=not args.no_hw_idle,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dreamory",
        description="dreamory CLI (v0.4.1: search / revive / import / migrate / link / unlink / discover / briefing-check)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="BM25 + 多维筛选只读检索（含冷库）")
    p_search.add_argument("query", help="检索关键词或自然语言")
    p_search.add_argument("--home", help="数据目录（缺省按 DREAMORY_HOME > ~/.dreamory）")
    p_search.add_argument("--source", choices=["all", "synthesis", "raw", "retired"], default="all")
    p_search.add_argument("--agent", help="按来源 Agent 筛选")
    p_search.add_argument("--path", help="按项目路径子串筛选")
    p_search.add_argument("--since", help="起始时间")
    p_search.add_argument("--until", help="结束时间")
    p_search.add_argument("--sort", choices=["relevance", "newest"], default="relevance")
    p_search.add_argument("--limit", type=int, default=search.DEFAULT_MAX_RESULTS)
    p_search.add_argument("--no-retired", action="store_true", help="排除 RETIRED.md 冷库")
    p_search.add_argument("--fuzzy", action="store_true", help="开启 BM25 自然语言宽召回")
    p_search.set_defaults(func=_cmd_search)

    p_revive = sub.add_parser("revive", help="将 RETIRED.md 冷库条目原样复活回 SYNTHESIS.md")
    p_revive.add_argument("name", help="冷库条目名称")
    p_revive.add_argument("--home", help="数据目录")
    p_revive.add_argument("--dry-run", action="store_true", help="仅预演体检，不落盘")
    p_revive.set_defaults(func=_cmd_revive)

    p_import = sub.add_parser("import", help="冷启动导入 Codex / Claude Code 历史会话至 raw/")
    p_import.add_argument("agent", help="来源 Agent 名（codex / claude / 自定义）")
    p_import.add_argument("--source", help="源会话目录或 JSONL 文件（codex/claude 可省略用默认路径）")
    p_import.add_argument("--home", help="目标数据目录")
    p_import.add_argument("--dry-run", action="store_true", help="仅扫描统计，不写盘")
    p_import.set_defaults(func=_cmd_import)

    p_mig = sub.add_parser("migrate", help="安全迁移存量目录至 ~/.dreamory/（带备份对账与冲突报告）")
    p_mig.add_argument("--primary", required=True, help="主源目录（如 ~/.gemini/dreamory）")
    p_mig.add_argument("--target", help="目标目录（默认 ~/.dreamory）")
    p_mig.add_argument("--extra", action="append", help="合并源目录，格式 agent=path（可多次指定）")
    p_mig.add_argument("--backup-root", help="备份存放父目录")
    p_mig.add_argument("--conflict-dir", help="冲突报告输出目录")
    p_mig.add_argument("--dry-run", action="store_true", help="仅预览统计，不执行复制")
    p_mig.set_defaults(func=_cmd_migrate)

    p_link = sub.add_parser("link", help="无痕接入本机 Agent 到全局目录（记入版本化 manifest.json）")
    p_link.add_argument("agent", choices=list(linker.SUPPORTED_AGENTS), help="目标 Agent 名")
    p_link.add_argument("--home", help="目标数据目录（缺省遵循 DREAMORY_HOME > ~/.dreamory）")
    p_link.add_argument("--mode", choices=["full", "supplement"], help="接入模式（hermes 默认 supplement）")
    p_link.add_argument("--disable-native-memory", action="store_true", help="关闭 Claude/Codex 简陋原生记忆")
    p_link.add_argument("--override-env", action="store_true", help="显式允许覆盖 DREAMORY_HOME 环境变量")
    p_link.add_argument("--dry-run", action="store_true", help="仅检查与提示，不写入外部配置")
    p_link.set_defaults(func=_cmd_link)

    p_unlink = sub.add_parser("unlink", help="按 manifest.json 无痕卸载接入（不删记忆数据）")
    p_unlink.add_argument("agent", nargs="?", help="要卸载的 Agent 名（或配合 --all）")
    p_unlink.add_argument("--all", action="store_true", help="卸载 manifest 中全部已接入 Agent")
    p_unlink.add_argument("--home", help="数据目录")
    p_unlink.set_defaults(func=_cmd_unlink)

    p_disc = sub.add_parser("discover", help="只读扫描本机已安装但未接入的新 Agent（仅提醒不修改）")
    p_disc.add_argument("--home", help="数据目录")
    p_disc.set_defaults(func=_cmd_discover)

    p_brief = sub.add_parser("briefing-check", help="执行每日简报后台静默门控判定")
    p_brief.add_argument("--home", help="数据目录")
    p_brief.add_argument("--foreground", action="store_true", help="宿主当前是否处于前台")
    p_brief.add_argument("--min-away-hours", type=float, default=briefing.DEFAULT_MIN_AWAY_HOURS)
    p_brief.add_argument("--idle-stop-seconds", type=float, default=briefing.DEFAULT_IDLE_STOP_SECONDS)
    p_brief.add_argument("--no-hw-idle", action="store_true", help="跳过硬件键鼠空闲探测")
    p_brief.set_defaults(func=_cmd_briefing_check)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
