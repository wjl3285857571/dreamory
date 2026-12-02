"""Contract tests for the dreaming provider skeleton (phase 1).

口径参照宿主 ``tests/agent/test_memory_provider.py``。所有用例在隔离的
HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import json
import re
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin import DreamingMemoryProvider, PROMPT_BLOCK  # noqa: E402
from plugin import config  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME per test."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture()
def provider(home):
    p = DreamingMemoryProvider()
    assert p.is_available()
    return p


# 1. 无配置文件时 is_available() 返回 True 并自动建文件
def test_is_available_creates_config_when_missing(home):
    p = DreamingMemoryProvider()
    assert p.is_available() is True
    cfg_file = home / "dreaming" / "config.json"
    assert cfg_file.is_file()
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert data["language"] == "zh"
    assert data["workspace"] == str(home / "dreams")


# 2. 配置文件非法 JSON 时返回 False 且 unavailable_reason() 非空
def test_is_available_false_on_invalid_json(home):
    cfg_dir = home / "dreaming"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.json").write_text("{not json!!", encoding="utf-8")
    p = DreamingMemoryProvider()
    assert p.is_available() is False
    assert p.unavailable_reason() != ""


# 3. 四个必答方法可调用、类型正确
def test_four_required_methods(home):
    p = DreamingMemoryProvider()
    assert isinstance(p.name, str) and p.name == "dreaming"
    assert isinstance(p.is_available(), bool)
    assert p.initialize("sess-1", agent_identity="default") is None
    schemas = p.get_tool_schemas()
    assert isinstance(schemas, list)


# 4. system_prompt_block() 连调两次返回完全相同字符串
def test_prompt_block_byte_stable(provider):
    a = provider.system_prompt_block()
    b = provider.system_prompt_block()
    assert isinstance(a, str) and a != ""
    assert a == b


# 5. system_prompt_block() 不含动态变量（无年份/时间戳/随机）
def test_prompt_block_has_no_dynamic_content(provider):
    block = provider.system_prompt_block()
    assert re.search(r"\d{4}", block) is None  # 无年份
    assert re.search(r"\d", block) is None  # 无任何数字（时间戳/随机值都会带数字）
    assert PROMPT_BLOCK == block  # 模块级常量，非每次拼接


# 6. prefetch() 在空 home（无 SYNTHESIS、无 journal）下返回 ""
def test_prefetch_empty(provider):
    assert provider.prefetch("帮我查一下") == ""
    assert provider.prefetch("q", session_id="sess-1") == ""


# 7. sync_turn() 落盘 raw jsonl（阶段 2 契约更替：不再写 dev.log，dev.log 只记错误）
def test_sync_turn_writes_raw_not_log(home, provider):
    provider.initialize("sess-1", agent_identity="default")
    provider.sync_turn("你好", "你好呀", session_id="sess-1")
    provider.sync_turn("第二轮", "好的", session_id="sess-1")
    raw = home / "dreaming" / "raw" / "sess-1.jsonl"
    assert raw.is_file()
    lines = [json.loads(x) for x in raw.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert [ln["turn"] for ln in lines] == [1, 2]
    dev_log = home / "dreaming" / "dev.log"
    assert not dev_log.exists() or "[storage]" not in dev_log.read_text(encoding="utf-8")
    md_files = list(home.rglob("*.md"))
    assert md_files == []


# 8. get_tool_schemas() 返回 dreaming_record + dreaming_search（项六新增检索工具）
def test_tool_schemas_dreaming_record(provider):
    schemas = provider.get_tool_schemas()
    assert {s["name"] for s in schemas} == {"dreaming_record", "dreaming_search"}
    schema = next(s for s in schemas if s["name"] == "dreaming_record")
    assert "绝不记录任何凭证、密钥、密码、token、cookie 或个人信息" in schema["description"]
    props = schema["parameters"]["properties"]
    assert set(props) == {"type", "text"}
    assert set(schema["parameters"]["required"]) == {"type", "text"}
    assert set(props["type"]["enum"]) == {"fact", "decision", "fix", "session_end"}


# 9. pre_compress_checkpoint_api_version == 2
def test_pre_compress_checkpoint_api_version():
    assert DreamingMemoryProvider.pre_compress_checkpoint_api_version == 2


# 10. initialize() 后 shutdown() 不抛异常
def test_initialize_then_shutdown(provider):
    provider.initialize("sess-1", agent_identity="default")
    provider.sync_turn("hi", "hello", session_id="sess-1")
    provider.shutdown()  # 不抛异常即通过


# 附加：initialize() 不启动任何后台线程
def test_initialize_starts_no_threads(home):
    before = set(threading.enumerate())
    p = DreamingMemoryProvider()
    p.is_available()
    p.initialize("sess-1", agent_identity="default")
    p.sync_turn("a", "b", session_id="sess-1")
    after = set(threading.enumerate())
    assert before == after


# 附加：合法配置文件时 is_available() 直接通过，不重写文件
def test_is_available_with_existing_valid_config(home):
    cfg_dir = home / "dreaming"
    cfg_dir.mkdir(parents=True)
    cfg_file = cfg_dir / "config.json"
    cfg_file.write_text(json.dumps({"workspace": str(home / "dreams"), "language": "zh"}),
                        encoding="utf-8")
    mtime_before = cfg_file.stat().st_mtime_ns
    p = DreamingMemoryProvider()
    assert p.is_available() is True
    assert p.unavailable_reason() == ""
    assert cfg_file.stat().st_mtime_ns == mtime_before  # 未被重写


# 附加：基类契约——只用宿主 spawn_context_thread，禁止裸 threading.Thread
def test_no_raw_threading_in_plugin_source():
    for py in list(REPO_ROOT.glob("core/*.py")) + list(REPO_ROOT.glob("plugin/*.py")):
        source = py.read_text(encoding="utf-8")
        assert "threading.Thread" not in source, py
