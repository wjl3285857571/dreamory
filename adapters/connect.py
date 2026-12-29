"""受保护的本机接入。复用发现和安装清单，只补各宿主确实读取的配置。"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from core import briefing, config, linker, memory
from . import health
from core.readgate import LibraryReader
from core.locking import file_lock
from .index import Library

EVENTS = {
    "codex": ("SessionStart", "UserPromptSubmit", "Stop"),
    "claude": ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"),
    "antigravity": ("SessionStart", "PreInvocation", "Stop"),
}
GUIDANCE = {
    "codex": "在 Codex 的 /hooks 中核对并信任 Dreamory 命令，未信任前可用 MCP 主动查询。",
    "claude": "在 Claude Code 的 /hooks 和 /mcp 检查用户配置，禁用钩子时不能自动采集。",
    "antigravity": "在 Customizations 的 Hooks 和 MCP Servers 核对开关。受限模式可能阻止注入。",
    "hermes": "保持内置记忆，重启后在 Hermes 的 MCP 列表检查 dreamory。仅 MCP 时需主动拉取。",
}


def _paths(host):
    roots = linker._agent_roots()
    root = roots.get(host)
    if not root:
        return None, None, None, None
    if host == "codex":
        return root, root / "config.toml", root / "hooks.json", root / "sessions"
    if host == "claude":
        return root, root.parent / ".claude.json", root / "settings.json", root / "projects"
    if host == "antigravity":
        return root, root / "config/mcp_config.json", root / "config/hooks.json", root / "antigravity/brain"
    if host == "hermes":
        return root, root / "config.yaml", None, None
    return root, None, None, None


def _capability(host, status, capture="", history=False):
    hook = capture == "hooks"
    live = capture in ("hooks", "native")
    query = "mcp" if hook or capture == "mcp" else "native" if live else "manual"
    return dict(status=status, mode="supplement" if host == "hermes" else "coexist",
                history="queued" if history else "not_selected", capture=capture or "unavailable",
                query=query, opening="configured" if live else "unavailable",
                permission="host_trust_required" if hook else "local" if capture else "not_granted",
                latency="next_query" if live else "on_sync" if capture == "logs" else "manual",
                verification="config_only" if capture else "unverified",
                guidance=GUIDANCE.get(host, "没有匹配的宿主接口。可指定经过授权的 JSONL 日志，或使用手动接口。"))


def discover(home):
    """发现只查安装、配置和是否已接入，不读对话。"""
    from .schedule import recommend
    result = linker.discover_agents(home)
    known = {i["agent"] for i in result["installed"]}
    entries = linker.load_manifest(home)["agents"]
    for item in result["installed"]:
        item["recommended_mode"] = "supplement" if item["agent"] == "hermes" else "coexist"
        if item["native_memory_detected"]:
            item["native_memory_note"] = "保留宿主原生记忆。"
    for notice in result["unlinked_reminders"]:
        notice["message"] = f"可选接入 dreamory setup {notice['agent']}"
    result["capabilities"] = {}
    for host in sorted(set(linker.SUPPORTED_AGENTS) | set(entries)):
        row = entries.get(host, {})
        status = "configured" if row else "not_selected" if host in known else "not_found"
        result["capabilities"][host] = _capability(host, status, row.get("capture", ""), row.get("history"))
    result["schedule"] = recommend(home)
    if config.managed(home):
        try:
            lib = Library(home)
            with lib.lock():
                lib._head(controls_only=True)
                result["active_plan"] = briefing.plan(lib)
        except memory.FAILURES:
            result.update(ok=False, error="check library or rebuild")
    return result


def _cmd(module, home, host):
    # 不依赖 GUI 的 PATH，不加载宿主工作目录下同名包。
    path = Path(__file__).resolve().parent / module / "__main__.py"
    return [sys.executable, "-I", "-B", str(path), "--memory-host", host, "--home", str(home)]


def _config(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError("linked config")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("invalid config")
    return path.read_bytes()


def _replace(path, before, after):
    if _config(path) != before:
        raise ValueError("concurrent config edit")
    if after is None:
        path.unlink(missing_ok=True)
    elif after != before:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        memory.atomic(path, after)


def _json_path(data, keys, value, remove, *, append=False, new=False, preserve=()):
    # 只操作清单中的完整值。卸载保留用户安装后追加的同级与同事件钩子。
    node, parents = data, []
    for key in keys[:-1]:
        if not isinstance(node, dict):
            raise ValueError("unexpected config structure")
        parents.append((node, key))
        node = node.setdefault(key, {})
    last = keys[-1]
    if not isinstance(node, dict):
        raise ValueError("unexpected config structure")
    if append:
        values = node.setdefault(last, [])
        if not isinstance(values, list):
            raise ValueError("unexpected hook structure")
        if remove:
            if value not in values:
                raise ValueError("managed hook changed")
            values.remove(value)
            if not values and last not in preserve:
                node.pop(last, None)
        elif new and value in values:
            raise ValueError("unmanaged hook")
        elif value not in values:
            if "dreamory" in json.dumps(values, ensure_ascii=False).lower():
                raise ValueError("existing capture requires review")
            values.append(value)
    elif remove:
        if last in node and node[last] != value:
            raise ValueError("managed config changed")
        node.pop(last, None)
    else:
        if last in node and (new or node[last] != value):
            raise ValueError("existing binding")
        node[last] = value
    if remove:
        for parent, key in reversed(parents):
            if not parent[key] and key not in preserve:
                del parent[key]


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate configuration key")
    return result


def _edit(path, raw, patch, remove, *, new=False):
    text = raw.decode() if raw else ""
    if "block" in patch:
        block = patch["block"]
        if remove:
            if block not in text:
                raise ValueError("managed config changed")
            before, _, tail = text.partition(block)
            lines = [s for s in tail.splitlines() if s.strip() and not s.lstrip().startswith("#")]
            if path.suffix == ".toml" and lines and not lines[0].lstrip().startswith("["):
                raise ValueError("user added options to managed server")
            keep = ""
            if path.suffix == ".yaml" and "mcp_servers:" in block and lines and lines[0].startswith(" "):
                keep = block.split("  dreamory:")[0]
            text = before + keep + tail
        elif new and block in text:
            raise ValueError("unmanaged binding")
        elif block not in text:
            if path.suffix == ".toml":
                if re.search(r"(?mi)^\s*\[\s*mcp_servers\s*\.\s*['\"]?dreamory", text):
                    raise ValueError("existing server")
                text += block
                if sys.version_info >= (3, 11):
                    import tomllib
                    tomllib.loads(text)
            elif "mcp_servers:" in block:
                text += block
            else:
                at = re.search(r"(?m)^mcp_servers:[ \t]*(?:#.*)?\n", text)
                if not at:
                    raise ValueError("unrecognized YAML")
                text = text[:at.end()] + block + text[at.end():]
        return text.encode() if text or patch["existed"] else None
    obj = json.loads(text, object_pairs_hook=_unique) if raw is not None else {}
    if not isinstance(obj, dict):
        raise ValueError("invalid host configuration")
    if new:
        for entry in patch["fields"]:
            node, original = obj, []
            for key in entry["keys"]:
                if not isinstance(node, dict) or key not in node:
                    break
                original.append(key)
                node = node[key]
            entry["preserve"] = original
    for entry in patch["fields"]:
        _json_path(obj, entry["keys"], entry["value"], remove, append=entry.get("append", False),
                   new=new, preserve=entry.get("preserve", ()))
    if remove and not obj and not patch["existed"]:
        return None
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def _plan(home, host, *, fresh=True):
    root, server, hooks, source = _paths(host)
    if not root or not server or (fresh and (not root.is_dir() or root.is_symlink())):
        raise FileNotFoundError("missing host")
    command, *args = _cmd("mcp", home, host)
    mcp = dict(command=command, args=args)
    raw = _config(server) if fresh else None
    entry = dict(path=str(server), existed=raw is not None)
    if host in ("codex", "hermes"):
        text = raw.decode() if raw else ""
        prefix = "\n" if text and not text.endswith("\n") else ""
        if host == "codex":
            if re.search(r"(?im)^\s*command\s*=.*dreamory.*(?:hooks|capture)", text):
                raise ValueError("second capture")
            entry["block"] = (prefix + "# >>> dreamory:managed >>>\n[mcp_servers.dreamory]\n"
                              f"command = {json.dumps(command, ensure_ascii=False)}\n"
                              f"args = {json.dumps(args, ensure_ascii=False)}\n# <<< dreamory:managed <<<\n")
        else:
            # 只支持普通块形式，遇到别名、内联映射等由宿主工具接管，拒绝猜测。
            if re.search(r"(?m)^\s*['\"]?dreamory['\"]?\s*:", text):
                raise ValueError("existing provider")
            top = re.findall(r"(?m)^mcp_servers:[ \t]*(?:#.*)?\n", text)
            if not top and re.search(r"(?m)^['\"]?mcp_servers['\"]?\s*:", text):
                raise ValueError("unsupported YAML")
            if top and len(re.findall(r"(?m)^['\"]?mcp_servers['\"]?\s*:", text)) != 1:
                raise ValueError("duplicate server table")
            if top:
                after = text.split(top[0], 1)[1]
                child = next((s for s in after.splitlines() if s.strip() and not s.lstrip().startswith("#")), "")
                if child[:1].isspace() and not re.match(r"^  [^\s-]", child):
                    raise ValueError("unrecognized server indentation")
            if (len(top) > 1 or re.search(r"(?m)^\.\.\.\s*$", text) or re.search(
                    r"(?mi)^\s*['\"]?provider['\"]?\s*:\s*['\"]?dreamory\b", text)):
                raise ValueError("ambiguous YAML")
            entry["block"] = (("" if top else prefix + "mcp_servers:\n") +
                              "  dreamory: " + json.dumps(mcp, ensure_ascii=False) + "\n")
    else:
        entry["fields"] = [dict(keys=["mcpServers", "dreamory"], value=mcp)]
    changes = [entry]
    if hooks:
        fields = []
        for event in EVENTS[host]:
            argv = _cmd("hooks", home, host) + ["--event", event]
            line = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
            handler = dict(type="command", command=line)
            if host == "antigravity":
                fields.append(dict(keys=["dreamory", event], value=[handler]))
            else:
                fields.append(dict(keys=["hooks", event], append=True, value={"hooks": [handler]}))
        changes.append(dict(path=str(hooks), existed=hooks.exists(), fields=fields))
    return changes


def _managed_files(home, host, entry):
    """清单仅证明原本有哪些键。写入或移除的命令必须与本库、本解释器生成的计划一致。"""
    files = entry["files"]
    expected = _plan(home, host, fresh=False) if entry["capture"] in ("hooks", "mcp") else []
    if len(files) != len(expected):
        raise ValueError("unexpected configuration")
    for patch, source in zip(files, expected):
        if patch["path"] != source["path"] or type(patch["existed"]) is not bool:
            raise ValueError("foreign configuration")
        if "block" in source:
            block = source["block"]
            allowed = [block, "\n" + block]
            if host == "hermes":
                allowed.append(block.split("\n", 1)[1])
            if patch.get("block") not in allowed:
                raise ValueError("foreign server")
        else:
            fields = [{k: v for k, v in f.items() if k != "preserve"} for f in patch["fields"]]
            if "block" in patch or fields != source["fields"]:
                raise ValueError("foreign hook")
    return files


def _apply(files, *, remove=False, new=False, publish=None):
    edits, completed = [], []
    for patch in files:
        path = Path(patch["path"])
        raw = _config(path)
        if remove and raw is None:
            continue
        after = _edit(path, raw, patch, remove, new=new)
        edits.append((path, raw, after))
    try:
        for path, before, after in edits:
            _replace(path, before, after)
            completed.append((path, after, before))
            if _config(path) != after:
                raise ValueError("readback mismatch")
        if publish:
            publish()
    except Exception:
        for edit in reversed(completed):
            _replace(*edit)
        raise


def _manifest(home):
    path = linker.manifest_path(home)
    if path.exists():
        data = json.loads(_config(path), object_pairs_hook=_unique)
        if not isinstance(data, dict) or not isinstance(data.get("agents", data.get("links")), dict):
            raise ValueError("invalid manifest")
    return linker.load_manifest(home)


def setup(home, selected, *, history=(), logs=None, sharing=None, native=(), actors=None, exports=None):
    """每端单独验证。先登记唯一采集方式，历史由后台增量任务补录。"""
    logs, sharing, actors = logs or {}, sharing or {}, actors or {}
    memory._hosts(list(actors.values()))
    exports = exports or {}
    selected = memory._hosts(selected)
    if (not selected or not (set(history) | set(logs) | set(sharing) | set(native) | set(actors) | set(exports)) <= set(selected)
            or not set(native) <= {"hermes"} or set(logs) & (set(native) | set(exports))
            or not set(exports) <= {"hermes"}):
        raise ValueError("choose the host first")
    if not config.managed(home) and _manifest(home)["agents"]:
        return dict(ok=False, error="use a separate --home to keep the existing installation")
    lib = Library(home) if config.managed(home) else Library.create(home, [])
    results = {}
    with file_lock(lib.gate / "connect.lock"):
        manifest = _manifest(lib.home)
        with lib.lock():
            active = set(lib._head()["hosts"])
        for name, targets in sharing.items():
            if not set(memory._hosts(targets)) <= (active | set(selected)) - {name}:
                raise ValueError("select recipients before granting access")
        for host in selected:
            prior = manifest["agents"].get(host)
            try:
                root, _, _, source = _paths(host)
                capture = "manual"
                if host in logs:
                    capture, source = "logs", Path(logs[host]).expanduser().absolute()
                elif host in native:
                    capture = "native"
                elif host in GUIDANCE:
                    capture = "hooks" if host in EVENTS else "mcp"
                if prior and (not prior.get("protected") or prior["capture"] != capture):
                    raise ValueError("unlink existing config before switching")
                if capture in ("hooks", "mcp") and (not root or not root.is_dir()):
                    results[host] = _capability(host, "not_found")
                    continue
                if host in exports:
                    source = Path(exports[host]).expanduser().absolute()
                elif prior and prior.get("export"):
                    source = Path(prior["export"])
                if source and (source.resolve() != source or source.is_symlink()):
                    raise ValueError("unsafe source")
                files = (_managed_files(lib.home, host, prior) if prior else _plan(lib.home, host)
                         if capture in ("hooks", "mcp") else [])
                backfill = host in history or host in exports or capture == "logs" or bool(prior and prior.get("history"))
                rec = dict(agent=host, capture=capture, mode="supplement" if host == "hermes" else "coexist",
                           protected=True, history=backfill, files=files, linked_at=linker._now_iso(),
                           export=str(source) if host == "hermes" and source else "")
                updated = dict(manifest, agents={**manifest["agents"], host: rec})
                _apply(files, new=not prior, publish=lambda: linker.save_manifest(lib.home, updated))
                manifest = updated
                active.add(host)
                status = "awaiting_permission" if capture == "hooks" else "configured"
                if capture in ("manual", "logs"):
                    status = "read_only" if capture == "logs" else "limited"
                results[host] = _capability(host, status, capture, backfill)
                if backfill and (not source or not source.exists()):
                    results[host]["history"] = "awaiting_source" if source else "unavailable"
            except (ValueError, OSError, KeyError, TypeError):
                results[host] = _capability(host, "blocked")
        lib.bind(sorted(active))
        for host, report in results.items():
            if report["status"] in ("blocked", "not_found"):
                continue
            source = logs.get(host) or manifest["agents"][host].get("export") or _paths(host)[3]
            profile = lib.profile(host)
            targets = sharing.get(host, profile["share_to"])
            if not set(targets) <= active - {host}:
                report["status"] = "blocked"
                targets = []
            lib.configure(host, capture=report["capture"], source=source, share_to=targets,
                          history=bool(source and manifest["agents"][host]["history"]),
                          actor=actors.get(host, profile.get("actor", "")))
    return dict(ok=all(i["status"] not in ("not_found", "blocked") for i in results.values()), hosts=results)


def unlink(lib, host=None, *, all_agents=False):
    """先撤销权限，按清单仅移除本工具注入的项，不触碰原生记忆。"""
    with file_lock(lib.gate / "connect.lock"):
        manifest = _manifest(lib.home)
        entries = manifest["agents"]
        targets = [h for h in entries if entries[h].get("protected")] if all_agents else [host]
        if any(not entries.get(h, {}).get("protected") for h in targets):
            return dict(ok=False, error="not managed")
        lib.bind(sorted(set(lib._head()["hosts"]) - set(targets)))
        removed = []
        for agent in targets:
            try:
                files = _managed_files(lib.home, agent, entries[agent])
                _apply(files, remove=True)
            except memory.FAILURES:
                continue
            entries.pop(agent)
            removed.append(agent)
        linker.save_manifest(lib.home, manifest)
        return dict(ok=removed == targets, unlinked=removed, remaining=sorted(entries))


def doctor(home, *, hosts=False, runtime=False):
    """核对清单和实际配置，不写入或模拟用户授信。"""
    from . import schedule
    lib = Library(home)
    result = dict(ok=False, status="error")
    try:
        state = lib._head()
        result.update(ok=True, status="ok", generation=state["seq"])
        if runtime:
            result["runtime"] = schedule.status(lib)
        if hosts:
            result["hosts"] = {}
            for host, rec in _manifest(home)["agents"].items():
                if not rec.get("protected"):
                    continue
                match = host in state["hosts"]
                for patch in _managed_files(lib.home, host, rec):
                    path = Path(patch["path"])
                    try:
                        raw = _config(path)
                        if raw is None:
                            match = False
                        else:
                            check = _edit(path, raw, patch, False)
                            match &= check == raw if "block" in patch else json.loads(raw) == json.loads(check)
                    except memory.FAILURES:
                        match = False
                if not match:
                    result.update(ok=False, status="error")
                report = _capability(host, "configured" if match else "drift", rec["capture"], rec["history"])
                profile = state.get("profiles", {}).get(host, {})
                observed = health.observations(lib, profile)
                report["observed"] = observed
                gaps = health.capture_gaps(lib, profile)
                if gaps:
                    report["capture_gaps"] = gaps
                    result.update(ok=False, status="error")
                if rec["history"]:
                    history = schedule.status(lib)["sync"].get("history", {})
                    report["history"] = history.get(host, "queued" if profile.get("history") else "unavailable")
                required = {"hooks": {"opening", "capture", "query", "mcp"},
                            "native": {"native", "capture", "opening", "query"},
                            "mcp": {"mcp", "query"}}.get(rec["capture"])
                if observed and match:
                    report["verification"] = ("ports_observed" if required and required <= set(observed)
                                              else "partial")
                result["hosts"][host] = report
    except memory.FAILURES:
        result.update(ok=False, status="error", error="check library or rebuild")
    return result


def _mapping(items, *, multiple=False):
    values = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not key or not sep or key in values or not value and not multiple:
            raise ValueError("invalid host option")
        values[key] = (memory._hosts(value.split(",") if value else []) if multiple else value)
    return values


def _run(args):
    from . import schedule
    home = config.resolve_home(args.home)
    if args.command == "setup":
        if (not args.home and not os.environ.get("DREAMORY_HOME") and not os.environ.get("DREAMING_HOME")
                and os.environ.get("HERMES_HOME")):
            return dict(ok=False, error="choose a Dreamory --home separately from HERMES_HOME")
        opts = _mapping(args.share_decisions, multiple=True)
        if any(item is not None for item in (args.dream_at, args.brief_at, args.receive)):
            lib = Library(home)
            hosts = lib._head()["hosts"] if config.managed(home) else []
            current = briefing.plan(lib) if hosts else dict(dream="", brief="", receiver="")
            schedule.plan_options(current, hosts + args.hosts, dream=args.dream_at,
                                  brief=args.brief_at, receiver=args.receive)
        result = setup(home, args.hosts, logs=_mapping(args.log), history=args.history, exports=_mapping(args.export),
                       sharing=opts, native=args.native, actors=_mapping(args.actor))
        lib = Library(home)
        if args.dream_at or args.brief_at or args.receive:
            result["schedule"] = schedule.configure(lib, dream=args.dream_at, brief=args.brief_at,
                                                    receiver=args.receive)
        if any(i["history"] == "queued" for i in result.get("hosts", {}).values()):
            result["worker"] = schedule.start(lib)
        return result
    lib = Library(home)
    if args.command == "sync":
        from . import recheck
        if args.review_with and (not args.review_host or args.token_limit <= 0):
            raise ValueError("review source and budget required")
        report = schedule.sync(lib, batch=args.batch)
        if args.review_host:
            engine = recheck.local_engine(args.review_with) if args.review_with else None
            report["review"] = recheck.run(lib, args.review_host, engine=engine,
                                           limit=args.token_limit, resume=args.resume_review)
            if report["review"]["paused"]:
                report["ok"] = False
        return report
    action = args.action
    if action == "status":
        return doctor(home, hosts=True, runtime=True)
    if action == "list":
        from . import recheck
        with lib.view() as (state, db):
            return dict(ok=True, entries=list(recheck.listing(lib, state, db)))
    if action == "rebuild":
        return dict(ok=True, **lib.rebuild())
    if action in ("upgrade", "snapshot", "restore") and not args.path:
        raise ValueError("missing path")
    if action == "upgrade":
        return dict(ok=True, **lib.upgrade(args.path))
    if action == "snapshot":
        return dict(ok=True, proof=lib.snapshot(args.path))
    if action == "restore":
        Library.restore(args.path, home, args.proof)
    else:
        text = sys.stdin.readline().strip() if action == "correct" else None
        lib.change(args.id, action, hosts=args.host, text=text, expected=args.revision)
    return dict(ok=True)


def command(args):
    try:
        result = _run(args)
    except memory.FAILURES:
        result = dict(ok=False, error="invalid input or unavailable library")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def register(sub):
    install = sub.add_parser("setup", help="选定宿主，保留原生记忆，采用统一库")
    install.add_argument("hosts", nargs="+")
    install.add_argument("--log", action="append", default=[], metavar="HOST=JSONL_PATH")
    install.add_argument("--export", action="append", default=[], metavar="hermes=JSONL_PATH",
                         help="授权本地 Hermes JSONL 导出文件，保持 supplement 查询路径")
    install.add_argument("--actor", action="append", default=[], metavar="RELAY=ASSISTANT",
                         help="指定转发宿主实际承载的助手，不改变可见范围")
    install.add_argument("--native", choices=["hermes"], action="append", default=[],
                         help="仅在已加载 Dreamory 原生提供方的实例中使用")
    install.add_argument("--history", action="append", default=[], metavar="HOST")
    install.add_argument("--share-decisions", action="append", default=[], metavar="FROM=TO,TO",
                         help="授权未来明确的非私人项目决定，FROM= 撤销流授权")
    install.add_argument("--dream-at", metavar="HH:MM|off")
    install.add_argument("--brief-at", metavar="HH:MM|off")
    install.add_argument("--receive", metavar="HOST")
    sync = sub.add_parser("sync", help="重试收件箱，按最近改动分批补录已授权历史")
    sync.add_argument("--batch", type=int, default=16)
    sync.add_argument("--review-host", help="仅估算该来源的疑点和少量抽样，默认不调用模型")
    sync.add_argument("--review-with", help="显式授权本次本地复核程序，需指定来源和 Token 预算")
    sync.add_argument("--token-limit", type=int, default=0)
    sync.add_argument("--resume-review", action="store_true", help="核对限额或未知开销后继续")
    manage = sub.add_parser("memory", help="本机维护。订正正文从标准输入读取")
    manage.add_argument("action", choices=("status", "list", "rebuild", "upgrade", "snapshot",
                                            "restore", "share", "revoke", "correct", "withdraw"))
    manage.add_argument("--id")
    manage.add_argument("--host", action="append", default=[])
    manage.add_argument("--revision")
    manage.add_argument("--path")
    manage.add_argument("--proof")
    for parser in (install, sync, manage):
        parser.add_argument("--home")
        parser.set_defaults(func=command)
