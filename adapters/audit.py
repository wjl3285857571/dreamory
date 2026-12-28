"""Offline operator inspections. Only aggregate counts go to shareable output."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from core import lineage, review, shadow

from .audit_view import html
from .receipts import HOSTS, load_records, matches, overview, save_records

__all__ = ["overview", "save_records", "matches", "preview", "apply_preview", "html"]


def preview(directory, key, action, target=None):
    directory = Path(directory)
    doc = shadow.verify(directory)
    shadow.require_current(directory)
    if action not in ("correct", "withdraw", "restore", "route", "expire"):
        raise ValueError("unknown action")
    row = doc["entries"][key]
    if action == "route":
        if not target or not (target in ("core", "pending") or
                              (target.startswith(("topics/", "agents/")) and shadow.NAME.fullmatch(target.split("/", 1)[1]))):
            raise ValueError("invalid route")
    elif target is not None:
        raise ValueError("unexpected route")
    affected = lineage.impact(doc, key)
    scopes = {item["scope"] for item in affected} | {target}
    hosts = {s.split("/", 1)[1] for s in scopes if s and s.startswith("agents/")}
    if "core" in scopes or any(s and s.startswith("topics/") for s in scopes):
        hosts.update(HOSTS)
    return dict(generation=directory.name, id=key, revision=row["revision"], action=action,
                target=target, affected=affected, possible_hosts=sorted(hosts))


def confirmation(plan, *, text="", until=None):
    """Binds an operator confirmation to its exact input. It is not an identity check."""
    return shadow._hash(shadow._json([plan, text, until]))


def apply_preview(directory, plan, *, confirm, text="", until=None, max_bytes=None):
    """Local operator API only. Recheck the whole plan before publishing a new private copy."""
    from .shadow_review import revise
    directory = Path(directory)
    key, action = plan["id"], plan["action"]
    if confirm != confirmation(plan, text=text, until=until) or plan != preview(
            directory, key, action, plan["target"]):
        raise ValueError("stale or unconfirmed plan")
    if (action != "correct" and text) or (action != "expire" and until is not None):
        raise ValueError("unexpected input for action")
    if action == "route":
        return revise(directory, {key: (plan["revision"], plan["target"])}, max_bytes=max_bytes)
    doc = shadow.verify(directory)
    rows = doc["entries"]
    origin = rows[key]["origin"]
    roots = {s: directory / "archive" / s for s in doc["sources"]}
    with shadow.workspace(directory.resolve().parent) as temp:
        home = Path(temp) / "source"
        shutil.copytree(roots[origin], home, symlinks=True)
        if shadow._inventory(home) != doc["sources"][origin]:
            raise ValueError("source changed")
        raw = (home / "dreams/SYNTHESIS.md").read_text(encoding="utf-8")
        name = next(r["name"] for r in review._entries(home, raw, review._load(home))
                    if shadow._hash(shadow._json([origin, r["key"]])) == key)
        if not review.decide(home, name, action, plan["revision"], text=text, until=until)["ok"]:
            raise ValueError("review refused")
        roots[origin] = home
        routes = {k: (r["revision"], r["scope"]) for k, r in rows.items() if lineage.active(r)}
        output = Path(temp) / "out"
        built = shadow.build(roots, output, routes=routes, previous=directory)
        stage = output / built["generation"]
        changed = lineage.plan(doc, shadow.verify(stage), directory.name)["changes"]
        if {r["id"] for r in changed} - {r["id"] for r in plan["affected"]}:
            raise ValueError("additional impact requires review")
        return shadow.publish_generation(directory, doc, stage, max_bytes=max_bytes, approval=confirm)


def _show_source(directory, row):
    from core.search import RawSearch

    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("private terminal required")
    proof = lineage.evidence(directory, row)
    if "ref" not in proof:
        raise ValueError("no readable source")
    result = RawSearch(directory / "archive" / row["origin"]).trace(proof["ref"], show_text=True)
    if not result["ok"] or not isinstance(result.get("text"), str):
        raise ValueError("source unavailable")
    # Private operator terminal only. Never put source text into JSON or HTML.
    safe = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in result["text"])
    shadow.require_current(directory)
    print("本机核对原话", json.dumps(safe, ensure_ascii=False), file=sys.stderr)


def _confirm(directory, plan, max_bytes):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("private terminal required")
    print("仅修改隔离副本。请核对受影响的版本、范围和宿主。", file=sys.stderr)
    print(json.dumps(plan, indent=2), file=sys.stderr)
    text, until = "", None
    if plan["action"] == "correct":
        print("请输入单行订正内容。", file=sys.stderr)
        text = sys.stdin.readline().strip()
        if not text or not text.isprintable():
            raise ValueError("invalid correction")
    elif plan["action"] == "expire":
        print("请输入最后有效日 YYYY-MM-DD。", file=sys.stderr)
        until = sys.stdin.readline().strip()
    digest = confirmation(plan, text=text, until=until)
    answer = plan["action"] + " " + digest[:12]
    print("确认请完整输入", answer, file=sys.stderr)
    if sys.stdin.readline().strip() != answer:
        raise ValueError("not confirmed")
    new = apply_preview(directory, plan, confirm=digest, text=text, until=until, max_bytes=max_bytes)
    return {"ok": True, "generation": new.name, "parent": directory.name}


def _report(args):
    d = Path(args.generation)
    filters = dict(agent=args.agent, topic=args.topic, since=args.since, until=args.until)
    filtered = any(filters.values()) or args.project
    if args.project and (args.entry or any(filters.values())):
        raise ValueError("independent project inventory required")
    if (args.action and not args.entry or args.target is not None and args.action != "route"
            or args.apply and not args.action or args.max_bytes is not None and not args.apply
            or args.show_source and (not args.entry or args.action)
            or filtered and (args.html or args.queue or args.action)):
        raise ValueError("invalid options")
    if args.action:
        plan = preview(d, args.entry, args.action, args.target)
        return _confirm(d, plan, args.max_bytes) if args.apply else plan
    trials = load_records(args.records) if args.records else []
    if args.html or not (args.entry or args.queue or filtered):
        return overview(d, trials)
    doc = shadow.verify(d)
    shadow.require_current(d)
    if args.queue:
        before = shadow.verify(d.parent / doc["parent"]) if doc.get("parent") else doc
        return lineage.plan(before, doc, doc.get("parent"))
    hits = matches(d, trials, entry=args.entry, **filters)
    if args.entry:
        result = lineage.timeline(d, args.entry)
        row = doc["entries"].get(args.entry)
        result["source"] = lineage.evidence(d, row) if row else {"status": "removed"}
        result["matches"] = hits
        if args.show_source:
            if not row:
                raise ValueError("missing source")
            _show_source(d, row)
        return result
    # Don't assume an agent can read a topic simply because a file exists.
    items = []
    members = set(doc.get("catalog", {}).get(lineage.alias_id(args.project), ())) if args.project else None
    observed = {m["id"] for m in hits}
    for key, r in doc["entries"].items():
        if members is not None and key not in members:
            continue
        if args.topic and r["scope"] != "topics/" + args.topic:
            continue
        if args.agent and r["scope"] not in ("core", "agents/" + args.agent) and key not in observed:
            continue
        if args.since or args.until:
            stamp = lineage._stamp(r["effective_at"]) if r.get("effective_at") else None
            if not stamp or (args.since and stamp < lineage._stamp(args.since)) or (
                    args.until and stamp > lineage._stamp(args.until)):
                continue
        items.append(dict(id=key, revision=r["revision"], scope=r["scope"], kind=r["kind"],
                          effective_at=r.get("effective_at"), until=r["until"]))
    return dict(items=items, matches=hits)


def command(args):
    try:
        result = _report(args)
        print(html(result) if args.html else json.dumps(result))
        return 0
    except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError, OverflowError,
            StopIteration, EOFError, RuntimeError):
        print('{"ok":false,"error":"audit_unavailable"}', file=sys.stderr)
        return 1


def register(sub):
    parser = sub.add_parser("shadow-audit", help="隔离副本的只读概览、定位与复核预览")
    parser.add_argument("generation")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--html", action="store_true", help="独立静态页，仅汇总统计")
    mode.add_argument("--queue", action="store_true", help="本代变更、冲突与待核清单")
    mode.add_argument("--entry", help="按完整条目 ID 查历史，默认隐藏正文")
    parser.add_argument("--records", help="本地候选响应记录 JSON")
    parser.add_argument("--agent", choices=HOSTS)
    parser.add_argument("--project", help="本地专题元数据，独立于授权范围")
    parser.add_argument("--topic", help="专题名，不含 topics/ 前缀")
    parser.add_argument("--since", help="生效或返回时间起点，ISO 8601 带时区")
    parser.add_argument("--until", help="生效或返回时间终点，ISO 8601 带时区")
    parser.add_argument("--show-source", action="store_true", help="仅在私人终端另行核对原始证据")
    parser.add_argument("--action", choices=["withdraw", "restore", "correct", "expire", "route"])
    parser.add_argument("--target", help="范围变更预览目标")
    parser.add_argument("--apply", action="store_true", help="交互确认后生成独立副本，绝不覆盖原库")
    parser.add_argument("--max-bytes", type=int, help="新副本的保留限额")
    parser.set_defaults(func=command)
