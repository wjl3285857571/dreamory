"""按 Codex 任务边界对账。仅用于显式指定的隔离副本，不改正在使用的采集器。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from core import history, shadow
from .hooks.hooks import _message_text

HOST_SOURCES = ("desktop", "cli", "vscode", "app_server", "appServer")


def completed(data, session):
    """只认同一任务的用户输入、明确的最终回答和相同的完成回执。"""
    if not data.endswith(b"\n"):
        raise ValueError("incomplete transcript")
    current, seen, turns = None, set(), []
    stats = dict(aborted=0, incomplete=0, ignored_controls=0)
    for number, line in enumerate(data.split(b"\n")[:-1], 1):
        obj = json.loads(line)
        kind, p = obj.get("type"), obj.get("payload")
        if number == 1 or kind == "session_meta":
            if (number != 1 or kind != "session_meta" or p.get("id") != session
                    or p.get("source") not in HOST_SOURCES):
                raise ValueError("unknown transcript identity")
            continue
        if not isinstance(p, dict):
            continue
        event = p.get("type")
        if kind == "event_msg":
            tid = p.get("turn_id")
            if event == "task_started":
                if current or not isinstance(tid, str) or not tid or tid in seen:
                    raise ValueError("overlapping task")
                seen.add(tid)
                current = dict(id=tid, questions=[], lines=[], answer=None)
            elif event in ("turn_aborted", "task_complete"):
                if not current or tid != current["id"]:
                    raise ValueError("unmatched task")
                if event == "turn_aborted":
                    stats["aborted"] += 1
                elif not current["questions"] or not current["answer"]:
                    stats["incomplete"] += 1
                elif current["answer"] != (p.get("last_agent_message") or "").strip():
                    raise ValueError("final message mismatch")
                else:
                    turns.append(dict(user="\n\n".join(current["questions"]), assistant=current["answer"],
                                      lines=current["lines"], ts=current["ts"]))
                current = None
            elif event == "thread_rolled_back":
                raise ValueError("rolled back timeline needs review")
        if kind != "response_item" or event != "message" or current is None:
            continue
        text = _message_text(p).strip()
        if not text:
            continue
        if p.get("role") == "user":
            if ((text.startswith("# AGENTS.md instructions") and "<INSTRUCTIONS>" in text)
                    or re.fullmatch(r"<(environment_context|turn_aborted)>.*</\1>", text, re.S)):
                stats["ignored_controls"] += 1
                continue
            if current["answer"] is not None:
                raise ValueError("message after answer")
            current["questions"].append(text)
            current["lines"].append(number)
        elif p.get("role") == "assistant" and p.get("phase") == "final_answer":
            if current["answer"] is not None:
                raise ValueError("multiple final answers")
            current.update(answer=text, ts=obj["timestamp"])
            current["lines"].append(number)
    if current:
        stats["incomplete"] += 1
    return turns, stats


def prepare(home, raw, transcript):
    """仅写独立历史文件，返回计数。输入须为人工圈定的主会话和归档。"""
    path = Path(transcript)
    if path.is_symlink() or not path.is_file() or path.resolve() != path.absolute():
        raise ValueError("unsafe transcript")
    data = path.read_bytes()
    turns, counts = completed(data, Path(raw).stem)
    if not turns or data != path.read_bytes():
        raise ValueError("source missing or changed")
    result = history.record(home, raw, shadow._hash(data), turns)
    return dict(result, **counts)


def verify(home, path):
    return history.verify(home, path)
