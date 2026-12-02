"""dreaming Claude Code hooks 适配层（薄壳：只做钩子协议翻译，业务逻辑全部委托 ``core.*``）。

首发两个 Claude Code 钩子事件：

- ``SessionStart`` — 开场递送综合稿（SYNTHESIS）+ 跨会话通气日志增量，输出到 stdout
  （Claude Code 会把命令 stdout 的纯文本加入上下文）。委托 ``core.delivery`` /
  ``core.journal`` / ``core.strength``（SYNTHESIS 递送记「被用」）。
- ``Stop``（SessionStop）— 结束捕获：解析宿主 transcript 的本会话新增轮次，委托
  ``core.storage.RawStorage``（``record_turn`` / ``record_session_end``）与
  ``core.journal.Journal``（``record_session_end``）把原文落盘并写机械收尾；同一会话
  多次触发不重复写同一轮（按 raw 文件已有 turn 行数做去重偏移）。

零外部依赖（纯标准库）、零 Hermes 宿主依赖（不 ``import agent.*``）。数据目录由
``--home`` 命令行参数或 ``DREAMING_HOME`` / ``HERMES_HOME`` 环境变量指定，不写死任何
真实个人路径。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

from core import config, delivery, journal, storage, strength

EVENT_SESSION_START = "SessionStart"
EVENT_STOP = "Stop"


def resolve_home(cli_home: Optional[str]) -> Path:
    """数据根目录：``--home`` > ``DREAMING_HOME`` > ``HERMES_HOME`` > ``~/.hermes``。"""
    raw = (cli_home
           or os.environ.get("DREAMING_HOME")
           or os.environ.get("HERMES_HOME")
           or str(Path.home() / ".hermes"))
    return Path(raw).expanduser()


# ---------------------------------------------------------------------------
# SessionStart：开场递送
# ---------------------------------------------------------------------------
def session_start(hook_input: dict[str, Any], home: Path | str) -> str:
    """开场递送：SYNTHESIS 综合稿（按 on_change 策略）+ 跨会话通气日志增量。"""
    home = Path(home)
    sid = str(hook_input.get("session_id") or "")
    cfg, err = config.load_config(home)
    if err:
        cfg = {}
    parts: list[str] = []
    d = delivery.SynthesisDelivery(home)
    synth = d.prefetch("", session_id=sid, config=cfg)
    if synth:
        parts.append(synth)
        strength.StrengthLedger(home).record_synth_delivery()  # SYNTHESIS 递送记「被用」
    jdeliv = journal.Journal(home).deliver(sid, cfg)
    if jdeliv:
        parts.append(jdeliv)
    return "\n\n".join(p for p in parts if p)


# ---------------------------------------------------------------------------
# Stop（结束捕获）
# ---------------------------------------------------------------------------
def _captured_turns(home: Path, session_id: str) -> int:
    """该会话 raw 文件里已落盘的 turn 行数（用于去重：Stop 多次触发不重写同一轮）。"""
    stem = storage.safe_stem(session_id)
    path = home / "dreaming" / "raw" / (stem + storage.FILENAME_SUFFIX)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    count = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "turn":
            count += 1
    return count


def _message_text(message: Any) -> str:
    """从一条 transcript 行对象里取文本（``content`` 为 str 或 ``[{"type":"text",...}]``）。"""
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if content is None:
        nested = message.get("message")
        if isinstance(nested, dict):
            content = nested.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text" \
                    and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(p for p in parts if p)
    return ""


def _role_of(obj: dict[str, Any]) -> str:
    """transcript 行对象的角色：``message.role`` → ``role`` → ``type``。"""
    nested = obj.get("message")
    if isinstance(nested, dict) and nested.get("role"):
        return str(nested["role"])
    if obj.get("role"):
        return str(obj["role"])
    t = obj.get("type")
    return str(t) if t in ("user", "assistant") else ""


def extract_turns(lines: list[str]) -> list[tuple[str, str]]:
    """把 Claude Code transcript JSONL 解析成完整 ``(user, assistant)`` 轮次对。

    容错：跳过无法解析的行与非 user/assistant 消息；文本只取 ``text`` 块、跳过
    tool_use / tool_result / thinking；用户消息与紧随其后的助手消息配对。末尾不完整
    （只有 user 无 assistant）的轮次不产出，留给下次 Stop。
    """
    turns: list[tuple[str, str]] = []
    pending_user: Optional[str] = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        role = _role_of(obj)
        if role == "user":
            pending_user = _message_text(obj)
        elif role == "assistant" and pending_user is not None:
            turns.append((pending_user, _message_text(obj)))
            pending_user = None
    return turns


def _resolve_transcript_path(hook_input: dict[str, Any]) -> Optional[Path]:
    raw = hook_input.get("transcript_path")
    if isinstance(raw, str) and raw.strip():
        return Path(raw).expanduser()
    return None


def stop(hook_input: dict[str, Any], home: Path | str) -> None:
    """结束捕获：把本会话新增轮次落盘 + 写机械 ``session_end``（幂等）。"""
    home = Path(home)
    sid = str(hook_input.get("session_id") or "")
    turns: list[tuple[str, str]] = []
    tpath = _resolve_transcript_path(hook_input)
    if tpath is not None:
        try:
            turns = extract_turns(
                tpath.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            turns = []
    st = storage.RawStorage(home)
    already = _captured_turns(home, sid)
    for user, assistant in turns[already:]:
        st.record_turn(sid, user, assistant)
    end_turns = st.record_session_end(sid)  # 幂等：已写则返回 None
    journal.Journal(home).record_session_end(sid, end_turns)


# ---------------------------------------------------------------------------
# 分发与 CLI
# ---------------------------------------------------------------------------
def run_hook(hook_input: dict[str, Any], home: Path | str) -> Optional[str]:
    """按 ``hook_event_name`` 分发到对应处理器，返回要写到 stdout 的文本（或 None）。

    未知事件返回 None（静默无操作，安全降级）。
    """
    event = str(hook_input.get("hook_event_name") or "")
    if event == EVENT_SESSION_START:
        return session_start(hook_input, home)
    if event == EVENT_STOP:
        stop(hook_input, home)
        return None
    return None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dreaming-hook",
        description="dreaming Claude Code 钩子（SessionStart 开场递送 / Stop 结束捕获）",
    )
    parser.add_argument(
        "--home",
        help="dreaming 数据根目录（缺省 DREAMING_HOME / HERMES_HOME / ~/.hermes）",
    )
    parser.add_argument(
        "--event",
        help="覆盖事件名（缺省从 stdin 的 hook_event_name 读）",
    )
    args = parser.parse_args(argv)
    home = resolve_home(args.home)

    raw = sys.stdin.read()
    try:
        hook_input = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        hook_input = {}
    if not isinstance(hook_input, dict):
        hook_input = {}
    if args.event:
        hook_input["hook_event_name"] = args.event

    text = run_hook(hook_input, home)
    if text:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
