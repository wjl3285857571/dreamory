"""受保护的宿主仅接受启动参数。管理命令与 MCP、hook 的参数严格分离。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from core import readgate


def flags(parser):
    parser.add_argument("--read-store", help="显式绑定已登记的私有快照库，失败停读")
    parser.add_argument("--read-host", help="启动器指定的宿主，须与登记一致")


def reader(args):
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
