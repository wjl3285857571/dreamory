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

from adapters import health, readgate
from core import config, delivery, importer, inbox, journal, locking, storage, strength
from core.readgate import FAILURES, LibraryReader

EVENT_SESSION_START = "SessionStart"
EVENT_STOP = "Stop"

# 精简版即时记事提醒（与 core.journal.RECORDING_RULES 同源，专供 --with-rules 每轮附加）
RECORDING_REMINDER = (
    "## 即时记事提醒（dreamory）\n"
    "本轮若出现以下情况，回复前顺手调一次 dreaming_record（一句话；绝不记录凭证、密钥、token、cookie 或敏感隐私）："
    "daily=生活与工作近况/项目阶段进展；fact=跨会话新事实（端口、路径、环境、配置）；"
    "decision=刚拍板的决定；fix=刚修完的问题。"
    "纯寒暄、纯知识问答、未定稿过程不记；单轮最多一两条。"
)


def resolve_home(cli_home: Optional[str]) -> Path:
    """数据根目录：``--home`` > ``DREAMORY_HOME`` > ``DREAMING_HOME`` > ``HERMES_HOME`` > ``~/.dreamory``。"""
    return config.resolve_home(cli_home)


# ---------------------------------------------------------------------------
# SessionStart：开场递送
# ---------------------------------------------------------------------------
def session_start(hook_input: dict[str, Any], home: Path | str, *, reader=None) -> str:
    """开场递送：统一五段简报（索引 / 近期变化 / DREAM / daily / 记事增量）。"""
    home = Path(home)
    sid = str(hook_input.get("session_id") or "")
    if reader is not None:
        return delivery.assemble_delivery(home, sid, {}, reader=reader)
    if config.managed(home):
        return ""
    cfg, err = config.load_config(home)
    if err:
        cfg = {}
    return delivery.assemble_delivery(home, sid, cfg)


# ---------------------------------------------------------------------------
# Stop（结束捕获）
# ---------------------------------------------------------------------------
def _captured_prefix(path: Path, sid: str, turns: list[tuple[str, str]]) -> int:
    """Only advance past verified turns, never skip a shifted or truncated prefix."""
    count = 0
    try:
        stream = path.open(encoding="utf-8")
    except FileNotFoundError:
        return 0
    with stream:
        for line in stream:
            if not line.strip():
                continue
            if not line.endswith("\n"):
                raise ValueError("incomplete raw record")
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("invalid raw record")
            if row.get("type") != "turn":
                continue
            if (row.get("session_id") != sid or count >= len(turns)
                    or (row.get("user"), row.get("assistant")) != turns[count]):
                raise ValueError("capture prefix mismatch")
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
            elif isinstance(block, dict) and block.get("type") in ("text", "input_text", "output_text") \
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
    """把 Claude Code 或 Codex transcript JSONL 解析成完整 ``(user, assistant)`` 轮次对。

    容错：跳过无法解析的行与非 user/assistant 消息；只取文本块、跳过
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
        if obj.get("type") == "response_item":
            payload = obj.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != "message":
                continue
            text = _message_text(payload).strip()
            if not text:
                continue
            if payload.get("role") == "user":
                if text.startswith("# AGENTS.md instructions") and "<INSTRUCTIONS>" in text:
                    continue
                pending_user = pending_user + "\n\n" + text if pending_user else text
            elif (payload.get("role") == "assistant" and pending_user
                  and payload.get("phase", obj.get("phase")) in (None, "final_answer")):
                turns.append((pending_user, text))
                pending_user = None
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
    if config.managed(home):
        return
    turns: list[tuple[str, str]] = []
    tpath = _resolve_transcript_path(hook_input)
    if tpath is not None:
        try:
            turns = extract_turns(
                tpath.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            turns = []
    capture(sid, turns, home, record_end=True)


# ---------------------------------------------------------------------------
# 宿主无关原语（供任意支持 Hook 的 Agent 自行桥接调用）
# ---------------------------------------------------------------------------
def deliver(session_id: str, home: Path | str, *, with_rules: bool = False, reader=None) -> str:
    """宿主无关递送原语：返回当前会话应注入的记忆文本（无更新则返回空串）。

    ``with_rules=True`` 时在末尾附加精简版「即时记事提醒」（不走去重，即使本轮记忆无更新也会返回）。
    """
    text = session_start({"session_id": str(session_id or "")}, home, reader=reader)
    if not with_rules:
        return text
    base = text.rstrip()
    return f"{base}\n\n{RECORDING_REMINDER}" if base else RECORDING_REMINDER


def _parse_standard_turns(payload: Any) -> list[tuple[str, str]]:
    """解析宿主无关的标准轮次 JSON：支持 {turns:[...]}、{user,assistant} 或 [...] 列表。"""
    items: list[Any]
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("turns"), list):
            items = payload["turns"]
        elif "user" in payload or "assistant" in payload:
            items = [payload]
        else:
            items = []
    else:
        return []
    out: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        user = str(item.get("user") or "").strip()
        assistant = str(item.get("assistant") or "").strip()
        if user and assistant:
            out.append((user, assistant))
    return out


def capture(session_id: str, turns: list[tuple[str, str]], home: Path | str,
            *, record_end: bool = False) -> int:
    """宿主无关捕获原语：按已落盘轮数偏移增量写入 raw（去重），返回新写入轮数。"""
    home = Path(home)
    sid = str(session_id or "")
    if config.managed(home):
        return 0
    st = storage.RawStorage(home)
    stem = storage.safe_stem(sid)
    path = home / "dreaming" / "raw" / (stem + storage.FILENAME_SUFFIX)
    try:
        with locking.file_lock(home / "dreaming" / "locks" / (stem + ".capture.lock")):
            already = _captured_prefix(path, sid, turns)
            for user, assistant in turns[already:]:
                st.record_turn(sid, user, assistant)
            written = _captured_prefix(path, sid, turns) if len(turns) > already else already
            if record_end and written == len(turns):
                end_turns = st.record_session_end(sid)
                journal.Journal(home).record_session_end(sid, end_turns)
            return written - already
    except (OSError, ValueError) as exc:
        st._log_error(f"capture stopped: {type(exc).__name__}; verify transcript prefix and lock")
        return 0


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


def _with_reminder(value):
    reminder = "重要变化用 dreaming_record 记一句，不含凭证或隐私。"
    return value + "\n\n" + reminder if value else reminder


def _main_deliver(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="dreamory-hooks deliver",
        description="宿主无关递送原语：输出当前会话应注入的记忆文本",
    )
    parser.add_argument("--home", help="dreamory 数据根目录")
    parser.add_argument("--session-id", default="", help="会话标识（用于 on_change 与日志水位）")
    parser.add_argument("--with-rules", action="store_true",
                        help="在末尾附加精简版「即时记事提醒」（不走去重，便于每轮 Hook 提醒调用 dreaming_record）")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help='以 JSON 输出 {"text": "..."}')
    readgate.flags(parser)
    args = parser.parse_args(argv)
    home = resolve_home(args.home)
    reader = readgate.reader(args)
    if reader is not None:
        def render(value):
            if args.with_rules:
                value = _with_reminder(value)
            return (json.dumps({"text": value}, ensure_ascii=False) if args.as_json else value) + "\n"
        options = dict(defer=True) if isinstance(reader, LibraryReader) else {}
        text = reader.deliver(args.session_id, wrap=render, **options)
        if text or args.with_rules:
            reader.emit(lambda: print(render(text), end="", flush=True), sid=args.session_id)
        return 0
    text = deliver(args.session_id, home, with_rules=args.with_rules)
    if args.as_json:
        sys.stdout.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")
    elif text:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def _main_capture(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="dreamory-hooks capture",
        description="宿主无关捕获原语：从 stdin 读标准 JSON 轮次并去重落盘",
    )
    parser.add_argument("--home", help="dreamory 数据根目录")
    parser.add_argument("--session-id", default="", help="会话标识（缺省从 stdin JSON 的 session_id 取）")
    parser.add_argument("--session-end", action="store_true",
                        help="同时记录一条幂等 session_end 标记")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help='以 JSON 输出 {"captured": N}')
    args = parser.parse_args(argv)
    home = resolve_home(args.home)

    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    sid = args.session_id or (
        str(payload.get("session_id") or "") if isinstance(payload, dict) else ""
    )
    if config.managed(home):
        if args.as_json:
            print(json.dumps({"ok": False, "error": "bound capture required", "captured": 0}))
        return 1
    turns = _parse_standard_turns(payload)
    written = capture(sid, turns, home, record_end=args.session_end)
    if args.as_json:
        sys.stdout.write(json.dumps({"captured": written}, ensure_ascii=False) + "\n")
    return 0


def _archive_stop(reader, sid, payload):
    """只读取已选宿主的转录根，不能用钩子参数把其他文件引入当前权限。"""
    from core import memory
    try:
        profile = reader.library.profile(reader.host)
        raw = payload.get("transcript_path") or payload.get("transcriptPath")
        if profile["capture"] != "hooks" or not isinstance(raw, str) or not raw:
            return
        path = Path(raw).expanduser()
        root = Path(profile["source"])
        if reader.host == "antigravity" and path.name == "transcript.jsonl":
            full = path.with_name("transcript_full.jsonl")
            if full.is_file():
                path = full
        if (not path.is_absolute() or root not in path.parents or path.resolve(strict=True) != path
                or path.suffix != ".jsonl" or not path.is_file() or path.stat().st_nlink != 1):
            return
        from core import shadow
        checkpoint = reader._session_file(sid, ".cursor")
        with locking.file_lock(checkpoint.with_suffix(".cursor.lock")):
            cursor = json.loads(checkpoint.read_bytes()) if checkpoint.is_file() else {}
            stat = path.stat()
            source = [stat.st_dev, stat.st_ino, shadow._hash(str(path).encode()), profile["connection"]]
            if cursor and (source != cursor.get("source") or stat.st_size < cursor["offset"]):
                cursor = {}
            initial = not cursor
            gaps = {}
            turns = importer._parse_jsonl_turns(path, reader.host, diagnostics=gaps, cursor=cursor)
            if any(t["session_id"] != sid for t in turns) or cursor["sid"] != sid:
                return
            # 未选择历史时，第一次 Stop 也只保存当前轮。之后从已确认的偏移续写。
            if initial and turns:
                first = max((i for i, t in enumerate(turns) if t["user"]), default=len(turns)-1)
                turns = turns[first:]
            rows = list(importer.messages(turns, source=path.name, history=False))
            receipt = inbox.submit(reader.library, reader.host, "hooks", rows, origin=profile)
            if rows and receipt["ok"] and not receipt.get("queued"):
                health.observe(reader, "capture")
            gap_file = checkpoint.with_name(profile["connection"] + "-" + checkpoint.stem + ".gap")
            if not receipt["ok"]:
                gaps["not_saved"] = 1
            if gaps:
                memory.atomic(gap_file, shadow._json(gaps))
            elif rows:
                gap_file.unlink(missing_ok=True)
            if receipt["ok"] and not gaps.get("malformed"):
                memory.atomic(checkpoint, shadow._json(dict(cursor, source=source)))
    except FAILURES:
        return


def _protected_hook(reader, event, payload, *, with_rules=False):
    """宿主类型、专题、预算由本地启动器锁定，事件只提供会话与问题。"""
    from adapters.shadow import _identity, hook_response
    if os.environ.get("DREAMORY_IN_DREAM") == "1":
        return
    if reader.host in ("codex", "claude"):
        prompt_event = "UserPromptSubmit"
        sid = _identity(payload, "session_id", "thread_id")
    elif reader.host == "antigravity":
        prompt_event = "PreInvocation"
        sid = _identity(payload, "sessionId", "conversationId")
    else:
        return
    if (isinstance(reader, LibraryReader) and sid and event in ("Stop", "SessionEnd")
            and not payload.get("agent_id") and not payload.get("subagent_id")):
        _archive_stop(reader, sid, payload)
        return
    if event not in (EVENT_SESSION_START, prompt_event) or not sid:
        return
    query = payload.get("prompt") if event == prompt_event else ""
    if event == "PreInvocation" and isinstance(reader, LibraryReader) and not query:
        query = ""
        if payload.get("invocationNum", 1) > 1:
            return
    elif not isinstance(query, str) or (event == prompt_event and not query.strip()):
        return

    def render(value):
        if with_rules:
            value = _with_reminder(value)
        return json.dumps(hook_response(reader.host, event, value), ensure_ascii=False) + "\n"

    options = dict(defer=True) if isinstance(reader, LibraryReader) else {}
    if isinstance(reader, LibraryReader):
        health.observe(reader, "opening" if event == EVENT_SESSION_START else "prompt")
    text = reader.deliver(sid, query, wrap=render, **options)
    if text or with_rules:
        reader.emit(lambda: print(render(text), end="", flush=True), sid=sid)


def main(argv: Optional[list[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "deliver":
        return _main_deliver(args_list[1:])
    if args_list and args_list[0] == "capture":
        return _main_capture(args_list[1:])

    parser = argparse.ArgumentParser(
        prog="dreamory-hooks",
        description="dreamory 钩子（默认兼容 Claude Code SessionStart/Stop；另提供 deliver / capture 宿主无关原语）",
    )
    parser.add_argument(
        "--home",
        help="dreamory 数据根目录（缺省 DREAMING_HOME / HERMES_HOME / ~/.hermes）",
    )
    parser.add_argument(
        "--event",
        help="覆盖事件名（缺省从 stdin 的 hook_event_name 读）",
    )
    parser.add_argument("--with-rules", action="store_true", help="受保护模式附上精简记事提醒")
    readgate.flags(parser)
    args = parser.parse_args(args_list)
    home = resolve_home(args.home)

    raw = sys.stdin.read()
    try:
        hook_input = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        hook_input = {}
    if not isinstance(hook_input, dict):
        hook_input = {}
    reader = readgate.reader(args)
    if reader is not None:
        event = hook_input.get("hook_event_name") or hook_input.get("hookEventName") or args.event
        if not args.event or args.event == event:
            _protected_hook(reader, event, hook_input, with_rules=args.with_rules)
        return 0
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
