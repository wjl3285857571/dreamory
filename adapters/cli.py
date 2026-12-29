"""Unified CLI entrypoint for dreamory v0.4.8 operations.

Subcommands:
- ``dreamory doctor [--hosts]`` — passive file and host checks
- ``dreamory trace --entry <title>`` — verify the latest change citation
- ``dreamory search <query>``   — BM25 + multi-filter read-only search (incl. RETIRED)
- ``dreamory revive <name>``    — deterministically revive an entry from RETIRED.md
- ``dreamory import <agent>``   — cold-start import of historical Codex / Claude sessions
- ``dreamory migrate``          — safe migration to ~/.dreamory with backup verification
- ``dreamory link <agent>``     — zero-residue additive linking with versioned manifest
- ``dreamory unlink [agent]``   — clean rollback using manifest.json (keeps memory data)
- ``dreamory discover``         — read-only scan for unlinked local agents
- ``dreamory briefing-check``   — silent-gated daily briefing check
- ``dreamory method ...``       — method ledger (record/outcome/list/promote/revoke)
- ``dreamory blindspot ...``    — nightly blind-spot research records
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

from adapters import health, readgate, connect
from core import provenance, review
from core import blindspot, briefing, config, diagnostics, evolution, importer, linker, migrate, retire, search


def _cmd_doctor(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    if config.managed(home):
        return _emit(connect.doctor(home, hosts=args.hosts, runtime=args.runtime))
    report = diagnostics.doctor(home)
    if args.runtime or args.launch_label:
        try:
            info = health.runtime(home, args.launch_label)
        except (OSError, ValueError, OverflowError):
            info = {"status": "error"}
        report["checks"]["runtime"] = info
        if report["status"] == "ok" or info["status"] == "error":
            report["status"] = info["status"]
    if args.hosts:
        report["hosts"] = health.check_hosts(home)
        statuses = {item["status"] for item in report["hosts"].values()} | {report["status"]}
        report["status"] = "error" if "error" in statuses else "unknown" if "unknown" in statuses else "ok"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return {"ok": 0, "error": 1, "unknown": 2}[report["status"]]


def _cmd_review(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    try:
        if args.action == "list":
            return _emit({"ok": True, "entries": review.scan(home, args.entry)})
        if not args.entry or not args.revision or not sys.stdin.isatty() or not sys.stderr.isatty():
            return _emit({"ok": False, "error": "interactive_review_required"})
        text = input("订正后的单行内容：") if args.action == "correct" else ""
        print(f"操作 {args.action}，输入条目全名 {args.entry!r} 确认：", file=sys.stderr)
        if sys.stdin.readline().strip() != args.entry:
            return _emit({"ok": False, "error": "not_confirmed"})
        return _emit(review.decide(home, args.entry, args.action, args.revision,
                                   text=text, ref=args.ref, until=args.until))
    except (OSError, ValueError, TypeError, KeyError, EOFError):
        return _emit({"ok": False, "error": "invalid_input_or_unavailable"})


def _cmd_trace(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    if readgate.reader(args) is not None:
        return _emit({"ok": False, "error": "unavailable"})
    if args.entry is not None:
        report = provenance.trace_entry(home, args.entry)
    else:
        report = search.RawSearch(home).trace(args.ref, args.show_text)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def _cmd_search(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    reader = readgate.reader(args)
    res = search.RawSearch(home, reader=reader).search(
        args.query,
        since=args.since,
        until=args.until,
        max_results=args.limit,
        source=args.source,
        agent=args.agent,
        path=args.path,
        sort=args.sort,
        include_retired=not args.no_retired,
        fuzzy=args.fuzzy, session_id=args.session_id, project=args.project, history=args.history,
    )
    if reader is not None:
        if reader.emit(lambda: print(json.dumps(res, ensure_ascii=False), flush=True)):
            return 0
        if isinstance(reader, connect.LibraryReader):
            return _emit(dict(ok=False, error="unavailable", hits=0, results=[]))
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_revive(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = retire.revive_retired_entry(home, args.name, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_import(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    if config.managed(home):
        home = readgate.Library(home)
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


def _cmd_shadow(args: argparse.Namespace) -> int:
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from core import shadow

    sources = {"global": Path(args.home)}
    if args.supplement:
        sources["supplement"] = Path(args.supplement)
    try:
        with TemporaryDirectory() as temp:
            output = Path(args.output) if args.output else Path(temp) / "versions"
            result = shadow.build(sources, output, previous=args.previous, max_bytes=args.max_bytes,
                                  projects=args.project)
            result["storage"] = shadow.storage_usage(output)
            if args.compact_preview:
                result["compact"] = {
                    name: shadow.compact_copy(output / result["generation"], name, Path(temp) / name)
                    for name in sources
                }
            return _emit(result)
    except shadow.SnapshotLimit:
        return _emit({"ok": False, "error": "snapshot_limit_exceeded"})
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        return _emit({"ok": False, "error": "shadow_failed_check_inputs_and_integrity"})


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
    if config.managed(home):
        if args.disable_native_memory or args.override_env or args.mode == "full":
            return _emit(dict(ok=False, error="unsupported change in protected mode"))
        return _emit(connect.discover(home) if args.dry_run else connect.setup(home, [args.agent]))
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
    if config.managed(home):
        try:
            return _emit(connect.unlink(readgate.Library(home), args.agent, all_agents=args.all))
        except connect.memory.FAILURES:
            return _emit(dict(ok=False, error="unlink unavailable"))
    res = linker.unlink_agent(home, args.agent, all_agents=args.all)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_discover(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    res = connect.discover(home)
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


def _emit(res: dict) -> int:
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_method(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    if args.method_command == "record":
        return _emit(evolution.record_method(
            home, args.id, args.title, agent=args.agent or "",
            risk=args.risk, body=args.body or ""))
    if args.method_command == "outcome":
        return _emit(evolution.record_outcome(
            home, args.id, ok=args.ok, evidence=args.evidence or "", proof=args.proof or "",
            attempt_family=args.attempt_family or "", agent=args.agent or "",
            note=args.note or ""))
    if args.method_command == "list":
        cards = evolution.list_methods(home)
        return _emit({"ok": True, "methods": [
            {k: c[k] for k in ("id", "title", "status", "risk", "agent")}
            for c in cards]})
    if args.method_command == "evaluate":
        return _emit(evolution.evaluate_promotion(home, args.id))
    if args.method_command == "promote":
        return _emit(evolution.promote_method(home, args.id, approver=args.approver or ""))
    if args.method_command == "revoke":
        return _emit(evolution.revoke_method(home, args.id, reason=args.reason or ""))
    return 2


def _cmd_blindspot(args: argparse.Namespace) -> int:
    home = config.resolve_home(args.home)
    if not blindspot.valid_date(args.date):
        return _emit({"ok": False, "error": "日期须为 YYYY-MM-DD"})
    if args.blindspot_command == "pick":
        return _emit(blindspot.pick_blindspots(home, args.date, args.questions))
    if args.blindspot_command == "result":
        return _emit(blindspot.record_blindspot_result(
            home, args.date, args.id, status=args.status,
            conclusion=args.conclusion or "", sources=args.source or [],
            retrieved_text=args.retrieved or ""))
    if args.blindspot_command == "list":
        return _emit({"ok": True, "date": args.date,
                      "records": blindspot.read_blindspots(home, args.date)})
    return 2


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dreamory",
        description="dreamory CLI (v0.4.8)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    shadow = sub.add_parser("shadow", help="隔离预演，默认只输出统计并清理副本")
    shadow.add_argument("--home", required=True)
    shadow.add_argument("--supplement", help="第二个只读记忆源，不导入宿主原生记忆")
    shadow.add_argument("--output", help="保留含原文的私有影子代，必须与源完全分离")
    shadow.add_argument("--previous", help="校验并比较上一影子代的记录前缀")
    shadow.add_argument("--project", action="append", help="已知项目英文标识，可重复，仅限本地分类")
    shadow.add_argument("--max-bytes", type=int, help="限制保留快照及遗留临时目录的总文件字节数")
    shadow.add_argument("--compact-preview", action="store_true", help="仅在临时副本试算容量并回读")
    shadow.set_defaults(func=_cmd_shadow)

    from adapters import shadow_review, audit
    audit.register(sub)
    readgate.register(sub)
    connect.register(sub)
    queue = sub.add_parser("shadow-review", help="只列影子代元数据；交互式复核另生成副本")
    queue.add_argument("generation")
    queue.add_argument("--max-bytes", type=int, help="限制生成复核副本后的总文件字节数")
    queue.add_argument("--interactive", action="store_true")
    queue.set_defaults(func=shadow_review.command)

    doctor = sub.add_parser("doctor", help="只读检查本机记忆文件")
    doctor.add_argument("--home")
    doctor.add_argument("--hosts", action="store_true", help="只读核对已接入的 Codex 和 Claude 配置")
    doctor.add_argument("--runtime", action="store_true", help="检查夜间日志和最近运行结果")
    doctor.add_argument("--launch-label", help="只读检查指定的 macOS launchd 任务")
    doctor.set_defaults(func=_cmd_doctor)
    pr = sub.add_parser("review", help="综合稿来源复核与人工订正")
    pr.add_argument("action", choices=("list", *review.ACTIONS))
    pr.add_argument("--entry")
    pr.add_argument("--revision")
    pr.add_argument("--ref", default="")
    pr.add_argument("--until")
    pr.add_argument("--home")
    pr.set_defaults(func=_cmd_review)
    trace = sub.add_parser("trace", help="核对原文检索结果的来源")
    target = trace.add_mutually_exclusive_group(required=True)
    target.add_argument("ref", nargs="?", help="原文检索结果中的 source_ref")
    target.add_argument("--entry", help="按综合稿条目名核对变更来源")
    trace.add_argument("--home")
    trace.add_argument("--show-text", action="store_true", help="显示匹配字段的原文")
    readgate.flags(trace)
    trace.set_defaults(func=_cmd_trace)

    p_search = sub.add_parser("search", help="BM25 + 多维筛选只读检索（含冷库）")
    p_search.add_argument("query", help="检索关键词或自然语言")
    p_search.add_argument("--home", help="数据目录（缺省按 DREAMORY_HOME > ~/.dreamory）")
    p_search.add_argument("--source", choices=["all", "synthesis", "raw", "turns", "retired",
                                              "recent", "daily", "longterm", "practices", "journal"], default="all")
    p_search.add_argument("--history", action="store_true")
    p_search.add_argument("--project")
    p_search.add_argument("--session-id")
    p_search.add_argument("--agent", help="按来源 Agent 筛选")
    p_search.add_argument("--path", help="按项目路径子串筛选")
    p_search.add_argument("--since", help="起始时间")
    p_search.add_argument("--until", help="结束时间")
    p_search.add_argument("--sort", choices=["relevance", "newest"], default="relevance")
    p_search.add_argument("--limit", type=int, default=search.DEFAULT_MAX_RESULTS)
    p_search.add_argument("--no-retired", action="store_true", help="排除 RETIRED.md 冷库")
    p_search.add_argument("--fuzzy", action="store_true", help="开启 BM25 自然语言宽召回")
    readgate.flags(p_search)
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


    p_method = sub.add_parser("method", help="方法账本：记卡 / 记结果 / 晋升门禁 / 固化与撤销")
    msub = p_method.add_subparsers(dest="method_command", required=True)
    pm_rec = msub.add_parser("record", help="新建试用方法卡")
    pm_rec.add_argument("id", help="方法 id，形如 M-<agent>-001")
    pm_rec.add_argument("title", help="方法标题")
    pm_rec.add_argument("--agent", required=True, help="记录者 agent 名")
    pm_rec.add_argument("--risk", choices=["low", "high"], default="high")
    pm_rec.add_argument("--body", help="方法正文（步骤/适用条件）")
    pm_rec.add_argument("--home", help="数据目录")
    pm_out = msub.add_parser("outcome", help="记一次使用结果（成功必须带证据）")
    pm_out.add_argument("id")
    pm_out.add_argument("--ok", action="store_true", help="本次用成功（缺省记失败）")
    pm_out.add_argument("--proof", help="evolution/evidence 下的证据文件名（成功必填）")
    pm_out.add_argument("--evidence", help="客观证据（成功必填）")
    pm_out.add_argument("--attempt-family", help="尝试族（晋升去重用）")
    pm_out.add_argument("--agent")
    pm_out.add_argument("--note")
    pm_out.add_argument("--home")
    pm_list = msub.add_parser("list", help="列全部方法卡")
    pm_list.add_argument("--home")
    pm_eval = msub.add_parser("evaluate", help="只查晋升门禁不改动")
    pm_eval.add_argument("id")
    pm_eval.add_argument("--home")
    pm_prom = msub.add_parser("promote", help="过门禁后固化（high 必须人工批准）")
    pm_prom.add_argument("id")
    pm_prom.add_argument("--approver", help="人工批准人（high 必填，须独立人员在终端确认方法 ID）")
    pm_prom.add_argument("--home")
    pm_rev = msub.add_parser("revoke", help="撤销固化（回试用态）")
    pm_rev.add_argument("id")
    pm_rev.add_argument("--reason")
    pm_rev.add_argument("--home")
    p_method.set_defaults(func=_cmd_method)

    p_blind = sub.add_parser("blindspot", help="夜间查卡点补盲记录（每晚至多 2 个）")
    bsub = p_blind.add_subparsers(dest="blindspot_command", required=True)
    pb_pick = bsub.add_parser("pick", help="登记今晚卡住的问题")
    pb_pick.add_argument("date", help="做梦日期 YYYY-MM-DD")
    pb_pick.add_argument("questions", nargs="+", help="卡住的问题（至多生效 2 个）")
    pb_pick.add_argument("--home")
    pb_res = bsub.add_parser("result", help="记录检索结果（resolved 必须带结论与来源）")
    pb_res.add_argument("date")
    pb_res.add_argument("id", help="pick 返回的问题 id")
    pb_res.add_argument("--status", choices=["resolved", "unresolved"], required=True)
    pb_res.add_argument("--conclusion")
    pb_res.add_argument("--source", action="append", help="来源（可多次指定）")
    pb_res.add_argument("--retrieved", help="检索原文摘录（只当数据存档）")
    pb_res.add_argument("--home")
    pb_list = bsub.add_parser("list", help="列某晚卡点记录")
    pb_list.add_argument("date")
    pb_list.add_argument("--home")
    p_blind.set_defaults(func=_cmd_blindspot)

    args = parser.parse_args(argv)
    if args.command == "trace" and args.entry is not None and args.show_text:
        parser.error("--show-text requires a raw source_ref")
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
