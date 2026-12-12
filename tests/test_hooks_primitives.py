"""宿主无关 Hook 原语（dreamory-hooks deliver / capture）与自适配指南契约测试。"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adapters.hooks import hooks as hk  # noqa: E402
from core import storage  # noqa: E402


def _run_cli(argv: list[str], stdin_text: str = "") -> tuple[int, str]:
    old_stdin, old_stdout = sys.stdin, sys.stdout
    buf = io.StringIO()
    sys.stdin = io.StringIO(stdin_text)
    sys.stdout = buf
    try:
        rc = hk.main(argv)
    finally:
        sys.stdin, sys.stdout = old_stdin, old_stdout
    return rc, buf.getvalue()


def test_deliver_empty_and_with_synthesis_json_and_plain(tmp_path):
    home = tmp_path / "home"
    # 空态安全：不报错、空文本
    rc, out = _run_cli(["deliver", "--home", str(home), "--session-id", "s1", "--json"])
    assert rc == 0
    assert json.loads(out) == {"text": ""}

    # 写入 SYNTHESIS.md → 首次递送有内容，同会话第二次 on_change 返回空
    dreams = home / "dreams"
    dreams.mkdir(parents=True, exist_ok=True)
    syn = "# SYNTHESIS\n\n## 索引\n- **条一** — 一、节\n\n## 一、节\n\n### 条一\n正文。\n"
    (dreams / "SYNTHESIS.md").write_text(syn, encoding="utf-8")

    rc1, out1 = _run_cli(["deliver", "--home", str(home), "--session-id", "s1"])
    assert rc1 == 0
    assert "## 索引" in out1 and "条一" in out1

    rc2, out2 = _run_cli(["deliver", "--home", str(home), "--session-id", "s1", "--json"])
    assert rc2 == 0
    assert json.loads(out2) == {"text": ""}


def test_deliver_with_rules_flag_and_api(tmp_path):
    home = tmp_path / "home"
    # 默认关闭：空态仍为空串，不含提醒
    assert hk.deliver("s-rules-default", home) == ""
    rc0, out0 = _run_cli(["deliver", "--home", str(home), "--session-id", "s-rules-default", "--json"])
    assert rc0 == 0
    assert json.loads(out0) == {"text": ""}

    # 空态 + --with-rules：直接返回精简版即时记事提醒（不走去重）
    rc_empty, out_empty = _run_cli(
        ["deliver", "--home", str(home), "--session-id", "s-rules-empty", "--with-rules", "--json"]
    )
    assert rc_empty == 0
    empty_text = json.loads(out_empty)["text"]
    assert empty_text == hk.RECORDING_REMINDER
    assert "dreaming_record" in empty_text

    # 有 SYNTHESIS.md + --with-rules：首次同时含记忆与末尾提醒；二次同会话去重记忆但仍带提醒
    dreams = home / "dreams"
    dreams.mkdir(parents=True, exist_ok=True)
    syn = "# SYNTHESIS\n\n## 索引\n- **条一** — 一、节\n\n## 一、节\n\n### 条一\n正文。\n"
    (dreams / "SYNTHESIS.md").write_text(syn, encoding="utf-8")

    rc1, out1 = _run_cli(["deliver", "--home", str(home), "--session-id", "s-rules", "--with-rules"])
    assert rc1 == 0
    assert "## 索引" in out1 and "条一" in out1
    assert out1.rstrip().endswith(hk.RECORDING_REMINDER)

    rc2, out2 = _run_cli(["deliver", "--home", str(home), "--session-id", "s-rules", "--with-rules", "--json"])
    assert rc2 == 0
    text2 = json.loads(out2)["text"]
    assert "## 索引" not in text2
    assert text2 == hk.RECORDING_REMINDER

    # Python API 直调验证
    assert hk.deliver("s-rules", home, with_rules=False) == ""
    assert hk.deliver("s-rules", home, with_rules=True) == hk.RECORDING_REMINDER


def test_capture_deduplicates_and_accepts_three_shapes(tmp_path):
    home = tmp_path / "home"
    payload = {
        "session_id": "s-cap",
        "turns": [
            {"user": "第一问", "assistant": "第一答"},
            {"user": "第二问", "assistant": "第二答"},
        ],
    }
    rc1, out1 = _run_cli(
        ["capture", "--home", str(home), "--json"],
        json.dumps(payload, ensure_ascii=False),
    )
    assert rc1 == 0
    assert json.loads(out1) == {"captured": 2}

    # 重复提交相同轮次 → 去重，新增 0 轮
    rc2, out2 = _run_cli(
        ["capture", "--home", str(home), "--json"],
        json.dumps(payload, ensure_ascii=False),
    )
    assert rc2 == 0
    assert json.loads(out2) == {"captured": 0}

    # 追加第 3 轮 + --session-end → 只写第 3 轮
    payload["turns"].append({"user": "第三问", "assistant": "第三答"})
    rc3, out3 = _run_cli(
        ["capture", "--home", str(home), "--session-end", "--json"],
        json.dumps(payload, ensure_ascii=False),
    )
    assert rc3 == 0
    assert json.loads(out3) == {"captured": 1}

    raw_file = home / "dreaming" / "raw" / (storage.safe_stem("s-cap") + storage.FILENAME_SUFFIX)
    rows = [json.loads(ln) for ln in raw_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    turns = [r for r in rows if r.get("type") == "turn"]
    ends = [r for r in rows if r.get("type") == "session_end"]
    assert len(turns) == 3
    assert len(ends) == 1

    # 单轮对象 & 损坏 JSON 容错
    rc4, out4 = _run_cli(
        ["capture", "--home", str(home), "--session-id", "s-single", "--json"],
        json.dumps({"user": "u1", "assistant": "a1"}),
    )
    assert rc4 == 0 and json.loads(out4) == {"captured": 1}

    rc5, out5 = _run_cli(
        ["capture", "--home", str(home), "--session-id", "s-bad", "--json"],
        "{broken-json",
    )
    assert rc5 == 0 and json.loads(out5) == {"captured": 0}


def test_capture_accepts_bare_array(tmp_path):
    home = tmp_path / "home"
    bare_turns = [
        {"user": "裸数组第一问", "assistant": "裸数组第一答"},
        {"user": "裸数组第二问", "assistant": "裸数组第二答"},
    ]
    rc1, out1 = _run_cli(
        ["capture", "--home", str(home), "--session-id", "s-bare", "--json"],
        json.dumps(bare_turns, ensure_ascii=False),
    )
    assert rc1 == 0
    assert json.loads(out1) == {"captured": 2}

    # 重复提交相同裸数组 → 去重，新增 0 轮
    rc2, out2 = _run_cli(
        ["capture", "--home", str(home), "--session-id", "s-bare", "--json"],
        json.dumps(bare_turns, ensure_ascii=False),
    )
    assert rc2 == 0
    assert json.loads(out2) == {"captured": 0}

    raw_file = home / "dreaming" / "raw" / (storage.safe_stem("s-bare") + storage.FILENAME_SUFFIX)
    rows = [json.loads(ln) for ln in raw_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len([r for r in rows if r.get("type") == "turn"]) == 2


def test_default_schedule_and_professional_headings(tmp_path):
    from core import config

    cfg = config.default_config(tmp_path / "home")
    assert cfg["dream_schedule_time"] == "03:30"
    assert cfg["catchup_mode"] == "background"

    expected_headings = (
        "## 〇、核心概览",
        "## 一、用户画像",
        "## 二、协作准则",
        "## 三、反思与改进",
        "## 四、待决与规划",
        "## 附、参考索引",
    )
    for rel in (
        "core/dream_prompt.md",
        "core/dream_prompt_consolidate.md",
        "plugin/dream_prompt.md",
        "plugin/dream_prompt_consolidate.md",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for heading in expected_headings:
            assert heading in text, f"{rel} missing {heading}"
        for legacy in ("## 一、他是谁", "## 二、怎么对他", "## 三、我的毛病", "## 四、悬着的事"):
            assert legacy not in text, f"{rel} still contains legacy {legacy}"


def test_self_adapt_guide_exists_and_sanitized():
    guide = REPO_ROOT / "docs" / "HOOK_SELF_ADAPT.md"
    assert guide.is_file(), "docs/HOOK_SELF_ADAPT.md 缺失"
    text = guide.read_text(encoding="utf-8")
    assert "dreamory-hooks deliver" in text
    assert "dreamory-hooks capture" in text
    assert "--with-rules" in text
    assert "dream_settings.json" in text
    assert "03:30" in text
    assert "/Users/" not in text and "/home/" not in text
