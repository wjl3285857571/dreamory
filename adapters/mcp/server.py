"""dreaming MCP stdio 服务器（薄适配层，零外部依赖，零 Hermes 宿主依赖）。

本模块把 ``core/`` 的五个核心能力暴露为标准 MCP 工具与资源，只做 MCP 协议
（stdio JSON-RPC 2.0：``initialize`` / ``tools/list`` / ``tools/call`` /
``resources/list`` / ``resources/read`` / ``ping``）到 ``core.*`` 的薄壳翻译，
**不复制任何核心逻辑**：

- 存原文   → 工具 ``dreaming_save_turn``       → ``core.storage.RawStorage``
- 记事     → 工具 ``dreaming_record``          → ``core.journal.Journal``
- 取递送   → 资源 ``dreaming://synthesis`` /
             ``dreaming://journal`` + 工具 ``dreaming_get_delivery``
             → ``core.delivery`` + ``core.journal`` + ``core.strength``
- 检索     → 工具 ``dreaming_search``          → ``core.search.RawSearch``（只读）
- 跑一场梦 → 工具 ``dreaming_run_dream``       → ``core.dream``（服务端独立跑）
- 方法账本 → 工具 ``dreaming_method_record`` / ``dreaming_method_outcome`` /
  ``dreaming_method_list`` → ``core.evolution``（晋升固化只走 CLI 人工批准）
- 查卡点   → 工具 ``dreaming_blindspot_record`` → ``core.blindspot``（只记结构）

零外部依赖：只用标准库（json / sys / os / argparse / pathlib）。零宿主依赖：
不 ``import agent.*``、不依赖 ``hermes-agent`` 宿主的任何模块。数据目录由
``--home`` 命令行参数或 ``DREAMING_HOME`` / ``HERMES_HOME`` 环境变量指定，
**不写死任何真实个人路径**。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from core import review, blindspot, config, delivery, dream, evolution, inbox, journal, search, storage, strength

SERVER_NAME = "dreaming-mcp"
SERVER_VERSION = "0.4.4"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
# 已知协议版本：客户端请求的版本在这些里就回显，否则回退默认值。
_SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")

SYNTHESIS_URI = "dreaming://synthesis"
JOURNAL_URI = "dreaming://journal"
SYNTHESIS_MIME = "text/markdown"
JOURNAL_MIME = "text/plain"


class JsonRpcError(Exception):
    """带 JSON-RPC 错误码的协议错误（-32601 方法不存在 / -32602 参数错）。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def resolve_home(cli_home: Optional[str]) -> Path:
    """数据根目录：``--home`` > ``DREAMORY_HOME`` > ``DREAMING_HOME`` > ``HERMES_HOME`` > ``~/.dreamory``。"""
    return config.resolve_home(cli_home)


def _with_optional_session(base_parameters: dict[str, Any]) -> dict[str, Any]:
    """在 core 工具 schema 的 parameters 上追加可选 ``session_id``（深拷贝，不改原常量）。"""
    schema = json.loads(json.dumps(base_parameters))
    props = schema.setdefault("properties", {})
    props.setdefault("session_id", {
        "type": "string",
        "description": "可选：来源会话 id（缺省记为空会话）",
    })
    return schema


class DreamingMCPServer:
    """MCP stdio 服务：JSON-RPC 2.0 请求分发 + ``core.*`` 薄翻译。"""

    def __init__(self, home: Path | str) -> None:
        self._home = Path(home)
        self._config, self._config_err = config.load_config(self._home)
        self._storage = storage.RawStorage(self._home)
        self._delivery = delivery.SynthesisDelivery(self._home)
        self._journal = journal.Journal(self._home)
        self._search = search.RawSearch(self._home)
        self._strength = strength.StrengthLedger(self._home)
        self._tools = self._build_tools()

    # -- 工具注册表（五个核心工具 + 方法账本与补盲）------------------------------------

    def _build_tools(self) -> dict[str, dict[str, Any]]:
        return {
            "dreaming_save_turn": {
                "name": "dreaming_save_turn",
                "description": (
                    "存原文：把一轮对话原文写入 dreaming raw 会话文件。"
                    "宿主不会自动捕获原文，需要主动调用本工具存档。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string",
                                       "description": "当前会话 id（用于按会话分文件）"},
                        "user_content": {"type": "string",
                                         "description": "本轮用户说的原文"},
                        "assistant_content": {"type": "string",
                                              "description": "本轮助手回复的原文"},
                    },
                    "required": ["session_id", "user_content", "assistant_content"],
                },
                "handler": self._tool_save_turn,
            },
            "dreaming_record": {
                "name": "dreaming_record",
                "description": journal.TOOL_DESCRIPTION + "（可选 session_id 标注来源会话）",
                "inputSchema": _with_optional_session(journal.TOOL_SCHEMA["parameters"]),
                "handler": self._tool_record,
            },
            "dreaming_search": {
                "name": "dreaming_search",
                "description": search.TOOL_DESCRIPTION,
                "inputSchema": json.loads(json.dumps(search.TOOL_SCHEMA["parameters"])),
                "handler": self._tool_search,
            },
            "dreaming_get_delivery": {
                "name": "dreaming_get_delivery",
                "description": (
                    "主动拉取当前递送：SYNTHESIS 综合稿（按 prefetch 策略）+ 跨会话通气日志增量。"
                    "无逐轮 prefetch 钩子，需要 agent 主动调用本工具。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string",
                                       "description": "当前会话 id（水位与去重用）"},
                        "query": {"type": "string",
                                  "description": "可选：本轮查询（on_change 策略下不影响判定）"},
                    },
                    "required": ["session_id"],
                },
                "handler": self._tool_get_delivery,
            },
            "dreaming_run_dream": {
                "name": "dreaming_run_dream",
                "description": (
                    "跑一场梦：服务端独立执行备料（dream_prep），并可继续执行关卡提交"
                    "（dream_commit，需暂存区已就位）。不依赖宿主钩子。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "date": {"type": "string",
                                 "description": "做梦日期 YYYY-MM-DD，缺省为昨天"},
                        "commit": {"type": "boolean",
                                   "description": "是否在备料后继续 dream_commit"},
                    },
                },
                "handler": self._tool_run_dream,
            },
            "dreaming_method_record": {
                "name": "dreaming_method_record",
                "description": "方法账本：新建试用方法卡（id 形如 M-<agent>-001）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "agent": {"type": "string"},
                        "risk": {"type": "string", "enum": ["low", "high"]},
                        "body": {"type": "string"},
                    },
                    "required": ["id", "title", "agent"],
                },
                "handler": self._tool_method_record,
            },
            "dreaming_method_outcome": {
                "name": "dreaming_method_outcome",
                "description": "方法账本：记一次使用结果，成功必须带客观 evidence、proof 文件名与 attempt_family。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "ok": {"type": "boolean"},
                        "evidence": {"type": "string"},
                        "proof": {"type": "string", "description": "evolution/evidence 下的证据文件名"},
                        "attempt_family": {"type": "string"},
                        "agent": {"type": "string"},
                        "note": {"type": "string"},
                    },
                    "required": ["id", "ok"],
                },
                "handler": self._tool_method_outcome,
            },
            "dreaming_method_list": {
                "name": "dreaming_method_list",
                "description": "方法账本：列全部方法卡与状态（只读）。",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": self._tool_method_list,
            },
            "dreaming_blindspot_record": {
                "name": "dreaming_blindspot_record",
                "description": "夜间查卡点：登记卡住的问题或记录检索结果（resolved 必须带结论与来源）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "做梦日期 YYYY-MM-DD"},
                        "questions": {"type": "array", "items": {"type": "string"}},
                        "id": {"type": "string"},
                        "status": {"type": "string", "enum": ["resolved", "unresolved"]},
                        "conclusion": {"type": "string"},
                        "sources": {"type": "array", "items": {"type": "string"}},
                        "retrieved_text": {"type": "string"},
                    },
                    "required": ["date"],
                },
                "handler": self._tool_blindspot_record,
            },
        }

    # -- 五个核心调用的薄翻译（只做参数校验与返回整形，不复制核心逻辑）------------

    def _tool_save_turn(self, args: dict[str, Any]) -> dict[str, Any]:
        session_id = args.get("session_id")
        user_content = args.get("user_content")
        assistant_content = args.get("assistant_content")
        if not isinstance(session_id, str) or not session_id:
            return {"ok": False, "error": "missing required arg: session_id"}
        if not isinstance(user_content, str) or not isinstance(assistant_content, str):
            return {"ok": False, "error": "user_content / assistant_content 须是字符串"}
        self._storage.record_turn(session_id, user_content, assistant_content,
                                  turn_author=args.get("turn_author"),
                                  messages=args.get("messages"))
        return {"ok": True, "saved": True, "session_id": session_id}

    def _tool_record(self, args: dict[str, Any]) -> dict[str, Any]:
        entry_type = args.get("type")
        text = args.get("text")
        if not isinstance(entry_type, str) or entry_type not in journal.ENTRY_TYPES:
            return {"ok": False,
                    "error": f"type 必须是 {list(journal.ENTRY_TYPES)} 之一"}
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error": "missing required arg: text"}
        session_id = str(args.get("session_id") or "")
        ts = self._journal.append(session_id, entry_type, text)
        if ts is None:
            return {"ok": False, "error": "journal write failed"}
        agent = inbox.current_agent_name(
            args.get("agent") if isinstance(args.get("agent"), str) else None
        )
        if agent:
            inbox.append_inbox(
                self._home,
                agent,
                entry_type,
                text,
                session_id=session_id,
                path=str(args.get("path") or ""),
                ts=ts,
            )
        resp: dict[str, Any] = {"ok": True, "type": entry_type, "recorded": ts}
        if agent:
            resp["agent"] = agent
        return resp

    def _tool_search(self, args: dict[str, Any]) -> dict[str, Any]:
        result = self._search.run(args)
        if result.get("ok"):
            hits = [h for h in result.get("results", [])
                    if h.get("kind") in ("journal", "journal_peer")]
            self._strength.record_search_hits(hits)  # 检索命中 = 被用
        return result

    def _tool_get_delivery(self, args: dict[str, Any]) -> dict[str, Any]:
        session_id = str(args.get("session_id") or "")
        query = str(args.get("query") or "")
        text = delivery.assemble_delivery(
            self._home,
            session_id,
            self._config,
            query=query,
            delivery_obj=self._delivery,
            journal_obj=self._journal,
            strength_obj=self._strength,
        )
        if not text:
            return {"ok": True, "delivered": False, "text": "",
                    "note": "当前无新增递送（简报与通气均无变化）。"}
        return {"ok": True, "delivered": True, "text": text}

    def _tool_run_dream(self, args: dict[str, Any]) -> dict[str, Any]:
        date = args.get("date")
        do_commit = bool(args.get("commit"))
        prep = dream.dream_prep(date, home=self._home)
        if not prep.get("ok"):
            return {"ok": False, "error": "dream_prep failed", "prep": prep}
        result: dict[str, Any] = {"ok": True, "prep": prep, "committed": False}
        if do_commit:
            commit = dream.dream_commit(date, home=self._home)
            result["commit"] = commit
            result["committed"] = bool(commit.get("ok"))
            if not commit.get("ok"):
                result["ok"] = False
                result["error"] = "dream_commit failed: " + "; ".join(
                    commit.get("errors") or [])
        return result


    def _tool_method_record(self, args: dict[str, Any]) -> dict[str, Any]:
        return evolution.record_method(
            self._home, str(args.get("id") or ""), str(args.get("title") or ""),
            agent=inbox.current_agent_name() or str(args.get("agent") or ""), risk=str(args.get("risk") or "high"),
            body=str(args.get("body") or ""))

    def _tool_method_outcome(self, args: dict[str, Any]) -> dict[str, Any]:
        return evolution.record_outcome(
            self._home, str(args.get("id") or ""), ok=args.get("ok"),
            evidence=args.get("evidence", ""), proof=args.get("proof", ""),
            attempt_family=args.get("attempt_family", ""),
            agent=inbox.current_agent_name() or str(args.get("agent") or ""), note=str(args.get("note") or ""))

    def _tool_method_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "methods": [
            {k: c[k] for k in ("id", "title", "status", "risk", "agent")}
            for c in evolution.list_methods(self._home)]}

    def _tool_blindspot_record(self, args: dict[str, Any]) -> dict[str, Any]:
        date = str(args.get("date") or "")
        if args.get("questions"):
            return blindspot.pick_blindspots(self._home, date, args["questions"])
        return blindspot.record_blindspot_result(
            self._home, date, str(args.get("id") or ""),
            status=str(args.get("status") or ""),
            conclusion=args.get("conclusion", ""),
            sources=args.get("sources"),
            retrieved_text=str(args.get("retrieved_text") or ""))

    # -- 资源（取递送的资源暴露面）-----------------------------------------------

    def _list_resources(self) -> list[dict[str, Any]]:
        return [
            {"uri": SYNTHESIS_URI, "name": "SYNTHESIS 综合稿",
             "mimeType": SYNTHESIS_MIME,
             "description": "当前综合稿（对用户理解的整合）全文，只读资源。"},
            {"uri": JOURNAL_URI, "name": "跨会话通气日志",
             "mimeType": JOURNAL_MIME,
             "description": "跨会话通气日志（journal）条目全文，只读资源。"},
        ]

    def _read_resource(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = str(params.get("uri") or "")
        if uri == SYNTHESIS_URI:
            return {"contents": [{"uri": SYNTHESIS_URI, "mimeType": SYNTHESIS_MIME,
                                  "text": self._read_synthesis()}]}
        if uri == JOURNAL_URI:
            return {"contents": [{"uri": JOURNAL_URI, "mimeType": JOURNAL_MIME,
                                  "text": self._read_journal()}]}
        raise JsonRpcError(-32602, f"Unknown resource: {uri}")

    def _read_synthesis(self) -> str:
        workspace = str(self._config.get("workspace") or "")
        path = (Path(workspace) / delivery.SYNTHESIS_FILENAME if workspace
                else self._home / "dreams" / delivery.SYNTHESIS_FILENAME)
        try:
            return review.visible(self._home, path.read_text(encoding="utf-8"))
        except OSError:
            return ""

    def _read_journal(self) -> str:
        lines = [f"[{journal.display_ts(e.get('ts'))}] {e.get('type')}: {e.get('text')}"
                 for _i, e in self._journal.read_entries(journal.JOURNAL_FILENAME)]
        return "\n".join(lines)

    # -- JSON-RPC 2.0 分发（stdio）----------------------------------------------

    def _list_tools(self) -> list[dict[str, Any]]:
        """工具清单（剥掉内部 handler 引用，只留协议可见字段）。"""
        return [{k: v for k, v in tool.items() if k != "handler"}
                for tool in self._tools.values()]

    def dispatch(self, method: str, params: Any) -> Any:
        if method == "initialize":
            return self._initialize(params)
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self._list_tools()}
        if method == "tools/call":
            return self._call_tool(params)
        if method == "resources/list":
            return {"resources": self._list_resources()}
        if method == "resources/read":
            return self._read_resource(params)
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "prompts/list":
            return {"prompts": []}
        raise JsonRpcError(-32601, f"Method not found: {method}")

    def _initialize(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            params = {}
        requested = str(params.get("protocolVersion") or "")
        version = (requested if requested in _SUPPORTED_PROTOCOL_VERSIONS
                   else DEFAULT_PROTOCOL_VERSION)
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "dreaming 记忆提供方 MCP 适配层。能力降级：① 拉取式（无逐轮 prefetch 钩子，"
                "递送靠资源暴露 + 主动拉取）；② 无自动原文捕获（需主动调 dreaming_save_turn）；"
                "③ 无保证送达（记事与检索靠主动调用工具）。"
            ),
        }

    def _call_tool(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise JsonRpcError(-32602, "params must be an object")
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        tool = self._tools.get(name)
        if tool is None:
            raise JsonRpcError(-32602, f"Unknown tool: {name}")
        if not isinstance(arguments, dict):
            raise JsonRpcError(-32602, "arguments must be an object")
        try:
            payload = tool["handler"](arguments)
        except Exception as exc:  # 工具绝不把异常抛进协议
            payload = {"ok": False, "error": f"tool {name} failed: {exc!r}"}
        is_error = payload.get("ok") is False
        return {"content": [{"type": "text",
                             "text": json.dumps(payload, ensure_ascii=False)}],
                "isError": is_error}

    # -- stdio 主循环 -----------------------------------------------------------

    def serve(self) -> None:
        _reconfigure_stdio()
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self._write({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "Parse error"}})
                continue
            resp = self._handle_message(msg)
            if resp is not None:
                self._write(resp)

    def _handle_message(self, msg: Any) -> Optional[dict[str, Any]]:
        if not isinstance(msg, dict) or "method" not in msg:
            return self._error(msg.get("id") if isinstance(msg, dict) else None,
                               -32600, "Invalid Request")
        method = msg["method"]
        params = msg.get("params") or {}
        msg_id = msg.get("id")
        if "id" not in msg:
            return None  # notification（notifications/initialized 等）不回包
        try:
            result = self.dispatch(method, params)
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except JsonRpcError as exc:
            return self._error(msg_id, exc.code, exc.message)
        except Exception as exc:  # 服务器绝不崩溃
            return self._error(msg_id, -32603, f"Internal error: {exc!r}")

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id,
                "error": {"code": code, "message": message}}

    def _write(self, obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def _reconfigure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dreaming-mcp",
        description="dreaming MCP stdio 服务器（存原文 / 记事 / 取递送 / 检索 / 跑梦）",
    )
    parser.add_argument(
        "--home",
        help="dreaming 数据根目录（缺省 DREAMING_HOME / HERMES_HOME / ~/.hermes）",
    )
    args = parser.parse_args(argv)
    home = resolve_home(args.home)
    DreamingMCPServer(home).serve()
    return 0
