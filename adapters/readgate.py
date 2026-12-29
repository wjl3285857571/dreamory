"""受保护的宿主仅接受启动参数。管理命令与 MCP、hook 的参数严格分离。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from core import config, readgate
from .index import Library


def flags(parser):
    parser.add_argument("--memory-host", help="从已接入的统一库读取，宿主由本机启动器绑定")
    parser.add_argument("--read-store", help="显式绑定已登记的私有快照库，失败停读")
    parser.add_argument("--read-host", help="启动器指定的宿主，须与登记一致")


def reader(args):
    host = getattr(args, "memory_host", None)
    home = config.resolve_home(getattr(args, "home", None))
    if host is not None or config.managed(home):
        return Library(home).reader(host if args.read_host is None and args.read_store is None else None)
    if args.read_store is None and args.read_host is None:
        return None
    # 即使缺失一半参数也进入拒绝模式，不回到原读路径。
    return readgate.Reader(args.read_store, args.read_host)


def register(sub):
    parser = sub.add_parser("read-gate", help="管理独立副本的单宿主只读开关")
    parser.add_argument("store", type=Path)
    parser.add_argument("action", choices=("enroll", "status", "stage", *readgate.MODES))
    parser.add_argument("--host", choices=readgate.HOSTS, required=True)
    parser.add_argument("--generation", help="登记、跨夜对账和开启候选必须提供完整代号")
    parser.add_argument("--topic", action="append", help="仅在初次登记时指定可读专题")
    parser.add_argument("--source-home", type=Path, help="登记时核对旧库撤回等依据，变化即停读")
    parser.add_argument("--refresh-source", action="store_true",
                        help="仅在明确指定候选最新代时重新比对同一旧库，不能用来回退")
    parser.set_defaults(func=command)


def command(args):
    try:
        store, host = args.store, args.host
        if args.refresh_source and args.action != "candidate":
            raise ValueError("refresh requires candidate")
        if args.action == "enroll":
            if not re.fullmatch("[0-9a-f]{64}", args.generation or "") or store.is_symlink():
                raise ValueError("generation required")
            readgate.enroll(store / args.generation, host, topics=args.topic or (),
                            source=args.source_home)
        elif args.topic is not None or args.source_home is not None:
            raise ValueError("enrollment only")
        elif args.action == "stage":
            print(json.dumps(dict(ok=True, **readgate.stage_source(store, host, args.generation))))
            return 0
        elif args.action != "status":
            readgate.switch(store, host, args.action, expected=args.generation,
                            refresh_source=args.refresh_source)
        print(json.dumps(dict(ok=True, **readgate.status(store, host))))
        return 0
    except readgate.FAILURES:
        print(json.dumps({"ok": False, "error": "read_authority_unavailable"}))
        return 1


def tool_schemas(*, session):
    """统一库对 MCP、原生提供方公开相同的查询与订正边界。后者由宿主绑定会话。"""
    from core import journal, search
    record, lookup = json.loads(json.dumps([journal.TOOL_SCHEMA, search.TOOL_SCHEMA]))
    fields = record["parameters"]["properties"]
    fields["type"] = {"type": "string", "enum": ["daily", "fact", "decision", "fix"]}
    fields["event_id"] = {"type": "string", "description": "原消息标识，重试时沿用"}
    lookup["description"] = "按本端权限查记忆。原话带说话人，历史需显式查询。短引用仅在本次结果内有效。"
    props = lookup["parameters"]["properties"]
    props["source"] = {"type": "string", "enum": ["all", "raw", "turns", "recent", "daily",
                                                   "longterm", "practices", "journal", "synthesis"]}
    props["project"] = {"type": "string"}
    props["history"] = {"type": "boolean"}
    for key in ("include_retired", "path"):
        props.pop(key, None)
    review = dict(name="dreaming_review", description="凭本次短引用回看，或按用户明确指示订正、撤回本端内容。",
                  parameters=dict(type="object", required=["ref", "action"], properties={
                      "ref": {"type": "string"}, "text": {"type": "string"},
                      "action": {"type": "string", "enum": ["read", "correct", "withdraw"]}}))
    if session:
        for tool in (record, lookup, review):
            tool["parameters"]["properties"]["session_id"] = {
                "type": "string", "description": "传本次会话标识以使用短引用"}
        review["parameters"]["required"].append("session_id")
    return [record, lookup, review]
