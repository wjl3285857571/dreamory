"""阶段 D MCP 适配测试：MCP 服务拉起握手 + 工具/资源清单 + 五项核心调用端到端 +
降级三条与四份脱敏配置在位 + 零 Hermes 依赖 + pyproject 排除私有同步层。

覆盖任务书第 4 节的测试点：
1. MCP 服务进程实际拉起（stdio 握手 ``initialize``）；
2. ``tools/list`` 返回五个核心能力对应工具、``resources/list`` / ``resources/read``
   返回综合稿/记事资源；
3. 五个核心调用在临时目录（``tmp_path``）下经 MCP ``tools/call`` 端到端跑通
   （含检索未命中如实返回、跑梦服务端独立执行）；
4. 降级三条在 ``adapters/mcp/README.md`` 与顶层 ``README.md`` 在位；四份客户端配置
   片段在位且不含真实个人路径（``/Users/<用户名>`` 等）；
5. ``adapters/mcp/`` 零 Hermes 宿主依赖（不 ``import agent.*``）、``pyproject.toml``
   未打包 ``scripts/sync_peer.py``。
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

# MCP 适配层的宿主无关「硬边界」：不得引用这些宿主模块
FORBIDDEN_ROOT_IMPORTS = ("agent", "hermes", "hermes_agent", "plugins")

# 五个核心能力和四个扩展工具的名称（顺序无关）
EXPECTED_TOOLS = {
    "dreaming_save_turn",
    "dreaming_record",
    "dreaming_search",
    "dreaming_get_delivery",
    "dreaming_run_dream",
    # v0.4.2 方法账本 + 查卡点
    "dreaming_method_record",
    "dreaming_method_outcome",
    "dreaming_method_list",
    "dreaming_blindspot_record",
}

TWO_RESOURCE_URIS = {"dreaming://synthesis", "dreaming://journal"}

# 降级三条的关键词（两处 README 都必须含）
DEGRADATION_PHRASES = ("拉取式", "无自动原文捕获", "无保证送达")
CLIENT_SECTIONS = ("Claude Code", "Codex", "Gemini CLI", "Cursor")


def _mcp_py_files() -> list[Path]:
    return sorted((REPO_ROOT / "adapters" / "mcp").glob("*.py"))


# ---------------------------------------------------------------------------
# 客户端辅助：与 MCP 服务进程做 stdio JSON-RPC 2.0 往返
# ---------------------------------------------------------------------------
class McpClient:
    def __init__(self, proc: subprocess.Popen) -> None:
        self.proc = proc
        self._id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method,
               "params": params or {}}
        return self._roundtrip(msg)

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _roundtrip(self, msg: dict) -> dict:
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read()
            raise RuntimeError(f"MCP 服务进程提前退出；stderr={err!r}")
        return json.loads(line)

    def call_tool(self, name: str, args: dict) -> dict:
        resp = self.request("tools/call", {"name": name, "arguments": args})
        assert "error" not in resp, resp
        result = resp["result"]
        text = result["content"][0]["text"]
        return {"payload": json.loads(text), "isError": result.get("isError", False)}


@pytest.fixture(scope="session")
def mcp(tmp_path_factory) -> McpClient:
    """拉起一个真实 MCP stdio 服务进程（隔离 HOME），返回客户端。"""
    home = tmp_path_factory.mktemp("mcp-home")
    proc = subprocess.Popen(
        [sys.executable, "-m", "adapters.mcp", "--home", str(home)],
        cwd=str(REPO_ROOT),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1,
    )
    client = McpClient(proc)
    client.home = home  # type: ignore[attr-defined]
    client.request("initialize", {"protocolVersion": "2024-11-05",
                                  "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
    client.notify("notifications/initialized")
    yield client
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


# ---------------------------------------------------------------------------
# 5. 零 Hermes 宿主依赖（AST 静态 + 干净解释器运行时）
# ---------------------------------------------------------------------------
def test_mcp_package_has_no_forbidden_imports():
    """adapters/mcp/ 内任何 .py 不得 import agent.* / hermes* / plugins。"""
    offenders: list[str] = []
    for py in _mcp_py_files():
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in FORBIDDEN_ROOT_IMPORTS:
                        offenders.append(f"{py.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in FORBIDDEN_ROOT_IMPORTS:
                    offenders.append(f"{py.name}: from {node.module} import ...")
    assert offenders == [], f"adapters/mcp/ 混入宿主依赖: {offenders}"


def test_mcp_server_imports_without_hermes_pythonpath():
    """脱离 hermes-agent 宿主也能独立 import adapters.mcp 并跑通 tools/list 分发。"""
    probe = (
        "import sys, pathlib, tempfile\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from adapters.mcp.server import DreamingMCPServer\n"
        "home = pathlib.Path(tempfile.mkdtemp())\n"
        "srv = DreamingMCPServer(home)\n"
        "tools = srv.dispatch('tools/list', {})['tools']\n"
        "names = {t['name'] for t in tools}\n"
        f"assert names == {EXPECTED_TOOLS!r}, names\n"
        "print('MCP_BOUNDARY_OK')\n"
    )
    for interpreter in ("/usr/bin/python3", sys.executable):
        env = dict(__import__("os").environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [interpreter, "-c", probe], cwd=str(REPO_ROOT), env=env,
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode == 0 and "MCP_BOUNDARY_OK" in proc.stdout:
            return
    assert False, f"adapters/mcp 独立导入失败: stdout={proc.stdout!r} stderr={proc.stderr!r}"


# ---------------------------------------------------------------------------
# 1 + 2. 拉起握手 + 工具/资源清单
# ---------------------------------------------------------------------------
def test_initialize_handshake(mcp: McpClient):
    resp = mcp.request("initialize", {"protocolVersion": "2024-11-05",
                                      "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    result = resp["result"]
    assert result["serverInfo"]["name"] == "dreaming-mcp"
    assert result["protocolVersion"]
    assert "tools" in result["capabilities"]
    assert "resources" in result["capabilities"]


def test_tools_list_exposes_expected_tools(mcp: McpClient):
    result = mcp.request("tools/list")["result"]
    names = {t["name"] for t in result["tools"]}
    assert names == EXPECTED_TOOLS, names


def test_resources_list_and_read(mcp: McpClient):
    result = mcp.request("resources/list")["result"]
    assert {r["uri"] for r in result["resources"]} == TWO_RESOURCE_URIS

    # 综合稿资源：直接读文件全文（不经过 prefetch 水位）
    synthesis = mcp.home / "dreams" / "SYNTHESIS.md"  # type: ignore[attr-defined]
    synthesis.parent.mkdir(parents=True, exist_ok=True)
    synthesis.write_text("## 节\n### 条目A\n正文A\n", encoding="utf-8")
    read = mcp.request("resources/read", {"uri": "dreaming://synthesis"})["result"]
    assert "条目A" in read["contents"][0]["text"]

    # 记事资源：record 一条后能读到
    mcp.call_tool("dreaming_record", {"type": "fact", "text": "资源读取验证事实", "session_id": "sess-r"})
    read = mcp.request("resources/read", {"uri": "dreaming://journal"})["result"]
    assert "资源读取验证事实" in read["contents"][0]["text"]


# ---------------------------------------------------------------------------
# 3. 五个核心调用经 MCP tools/call 端到端（临时目录实跑）
# ---------------------------------------------------------------------------
def test_tool_save_turn_e2e(mcp: McpClient):
    out = mcp.call_tool("dreaming_save_turn", {
        "session_id": "sess-save", "user_content": "你好", "assistant_content": "你好呀"})
    assert out["payload"]["ok"] is True
    raw = mcp.home / "dreaming" / "raw" / "sess-save.jsonl"  # type: ignore[attr-defined]
    assert raw.is_file()
    assert "你好" in raw.read_text(encoding="utf-8")


def test_tool_record_and_search_e2e(mcp: McpClient):
    out = mcp.call_tool("dreaming_record", {
        "type": "fact", "text": "把登录问题解决了", "session_id": "sess-j"})
    assert out["payload"]["ok"] is True

    hit = mcp.call_tool("dreaming_search", {"query": "登录"})
    assert hit["payload"]["ok"] is True
    assert hit["payload"]["hits"] >= 1
    assert any("登录" in r.get("snippet", "") for r in hit["payload"]["results"])

    # 未命中：如实返回空结果 + note，不编造
    miss = mcp.call_tool("dreaming_search", {"query": "不存在的词xyz"})
    assert miss["payload"]["ok"] is True
    assert miss["payload"]["hits"] == 0
    assert miss["payload"]["results"] == []
    assert miss["payload"]["note"]


def test_tool_get_delivery_e2e(mcp: McpClient):
    synthesis = mcp.home / "dreams" / "SYNTHESIS.md"  # type: ignore[attr-defined]
    synthesis.parent.mkdir(parents=True, exist_ok=True)
    synthesis.write_text("## 节\n### 递送条目\n递送正文\n", encoding="utf-8")
    out = mcp.call_tool("dreaming_get_delivery", {"session_id": "sess-deliv"})
    assert out["payload"]["ok"] is True
    assert out["payload"]["delivered"] is True
    assert "递送正文" in out["payload"]["text"]


def test_tool_run_dream_e2e(mcp: McpClient):
    # 备料（服务端独立执行）：空素材日也照常走流程，返回结构化结果
    out = mcp.call_tool("dreaming_run_dream", {"date": "2026-12-01"})
    assert out["payload"]["ok"] is True
    assert out["payload"]["prep"]["ok"] is True
    assert out["payload"]["prep"]["date"] == "2026-12-01"

    # 提交：无暂存区 → 关卡拒收，结构化返回（不崩、不硬绕）
    out = mcp.call_tool("dreaming_run_dream", {"date": "2026-12-01", "commit": True})
    assert out["payload"]["ok"] is False
    assert out["payload"]["committed"] is False
    assert "errors" in out["payload"]["commit"]


# ---------------------------------------------------------------------------
# 4. 降级三条 + 四份脱敏配置在位；pyproject 排除私有同步层
# ---------------------------------------------------------------------------
def test_degradation_notes_and_configs_present():
    top_readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    mcp_readme = (REPO_ROOT / "adapters" / "mcp" / "README.md").read_text(encoding="utf-8")

    for phrase in DEGRADATION_PHRASES:
        assert phrase in top_readme, f"顶层 README 缺降级词 {phrase!r}"
        assert phrase in mcp_readme, f"adapters/mcp/README 缺降级词 {phrase!r}"

    for section in CLIENT_SECTIONS:
        assert section in mcp_readme, f"adapters/mcp/README 缺客户端 {section!r}"

    # 不含任何真实个人路径；含占位符
    assert "/Users/" not in mcp_readme, "adapters/mcp/README 出现真实路径"
    assert "<YOUR_DREAMING_HOME>" in mcp_readme


def test_pyproject_excludes_sync_peer():
    if tomllib is None:
        pytest.skip("tomllib 需 Python 3.11+")
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    # 只打包宿主无关的 core 与 adapters；plugin/tests/docs/scripts 一律不进公共包
    packages = data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert packages == ["core", "adapters"], packages

    # 私有同步层显式排除：wheel 只打 core+adapters（含 native），sdist 白名单不含 scripts/docs/plugin/tests
    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "adapters/native" not in wheel.get("exclude", []), wheel
    sdist_only = data["tool"]["hatch"]["build"]["targets"]["sdist"]["only-include"]
    assert not any(p in {"scripts", "docs", "plugin", "tests"} for p in sdist_only), sdist_only

    # 脚本不在公开仓库（私有 6c 同步层整体不进公开版；红线守护反向——不存在才是对的）
    assert not (REPO_ROOT / "scripts" / "sync_peer.py").exists()

    # CLI 入口存在
    assert data["project"]["scripts"]["dreaming-mcp"] == "adapters.mcp.server:main"


def test_method_and_blindspot_e2e(mcp: McpClient):
    mid = "M-demo-010"
    proof = mcp.home / "evolution/evidence/test.log"
    proof.parent.mkdir(parents=True, exist_ok=True)
    proof.write_text("fixture test result")
    assert mcp.call_tool("dreaming_method_record", {
        "id": mid, "agent": "demo", "title": "sample"})["payload"]["ok"]
    assert mcp.call_tool("dreaming_method_outcome", {
        "id": mid, "ok": True, "attempt_family": "a", "evidence": "test log", "proof": "test.log"})["payload"]["ok"]
    card, = mcp.call_tool("dreaming_method_list", {})["payload"]["methods"]
    assert card["id"] == mid and card["status"] == "trial"
    date = "2026-12-25"
    task, = mcp.call_tool("dreaming_blindspot_record", {
        "date": date, "questions": ["example"]})["payload"]["picked"]
    result = mcp.call_tool("dreaming_blindspot_record", {
        "date": date, "id": task["id"], "status": "unresolved"})["payload"]
    assert result["record"]["status"] == "unresolved"
