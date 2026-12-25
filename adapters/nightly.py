"""File contract for a structured nightly generator. Scheduling stays with the host."""
import json
from pathlib import Path
from typing import Optional

from core import dream

INSTRUCTIONS = (
    "有历史台账且完全不变时，repair.md 可返回 @UNCHANGED@。没有台账且无真实开项时"
    "返回 @EMPTY@。新增开项必须返回完整台账，不编造。"
    '普通增量夜没有综合稿变动时，changes.json 返回字符串化的'
    '{"date":"{{DATE}}","ops":[],"no_change":true}。'
    "变更单有实质变化时必须列出操作。维护夜无操作时只返回日期和空 ops。"
    "整份通道须完整输出综合稿，不准以无变更跳过。"
)


def outputs(home: Path, date: str, level: str) -> list[str]:
    files = ["diary.md"]
    if level == dream.LEVEL_LIGHT:
        return files
    if level not in (dream.LEVEL_FULL, dream.LEVEL_MAINTENANCE):
        raise ValueError("unknown dream level")
    full = level == dream.LEVEL_FULL
    rewrite = full and dream.dream_mode(home, date)["mode"] == "full"
    files.extend(["repair.md", "SYNTHESIS.md" if rewrite else "changes.json"])
    if full:
        files.extend(["DREAM.md", "reconcile.md"])
    return files


def normalize(data: dict, files: list[str], date: str, previous: Optional[str]) -> dict:
    """Expand only explicit markers. The commit gate still verifies the complete output."""
    if not isinstance(data, dict) or set(data) != set(files):
        raise ValueError("unexpected files")
    if any(not isinstance(value, str) for value in data.values()):
        raise ValueError("non-text output")
    result = data.copy()
    ledger = result.get("repair.md", "").strip()
    if ledger == "@UNCHANGED@":
        if not previous:
            raise ValueError("missing previous ledger")
        result["repair.md"] = previous
    elif ledger == "@EMPTY@":
        if previous is not None:
            raise ValueError("cannot reset ledger")
        result["repair.md"] = dream.EMPTY_REPAIR
    if "changes.json" in result:
        order = json.loads(result["changes.json"])
        if not isinstance(order, dict) or order.get("date") != date:
            raise ValueError("wrong change date")
        ops = order.get("ops")
        maintenance = "DREAM.md" not in files
        if not isinstance(ops, list):
            raise ValueError("missing ops")
        if maintenance and any(not isinstance(op, dict) or op.get("op") not in ("add", "demote")
                               for op in ops):
            raise ValueError("invalid maintenance operation")
        if not ops and not maintenance and order.get("no_change") is not True:
            raise ValueError("explicit no_change required")
    if any(not result[k].strip() for k in files if k not in ("DREAM.md", "reconcile.md")):
        raise ValueError("empty required file")
    return {key: value for key, value in result.items() if value.strip()}
