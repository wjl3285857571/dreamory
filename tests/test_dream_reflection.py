"""v0.3.0 项 5：DREAM.md 四节校验、6144B 上限、归档与日记指针、递送去重测试。"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import config as cfg_mod  # noqa: E402
from core.delivery import DREAM_HEADER, assemble_delivery  # noqa: E402
from core.dream import (  # noqa: E402
    DREAM_FILENAME,
    DREAM_MAX_BYTES,
    SYNTHESIS_FILENAME,
    dream_commit,
)
from repair_fixture import ledger_text  # noqa: E402

GOOD_DREAM = (
    "# 2026-12-06 反思\n\n"
    "## 察觉\n用户对长输出不耐烦，偏好直接先给结论。\n\n"
    "## 自省\n今天仍有一处未先复现就猜测原因。\n\n"
    "## 进展\n示例服务完成了核心接口重构。\n\n"
    "## 悬着的\n性能压测脚本待补齐。\n"
)

MIN_SYNTH = (
    "# SYNTHESIS · 长期理解综合稿\n\n"
    "## 索引\n- **条一** — 一、他是谁｜结论一\n\n---\n\n"
    "## 一、他是谁\n\n### 条一\n**结论一。** 理由一。\n"
)


def _stage_base(home: Path, date: str, dream_text: str | None = None) -> None:
    st = home / "dreaming" / "dream_staging" / date
    st.mkdir(parents=True, exist_ok=True)
    (st / "diary.md").write_text(f"# {date} 日记\n\n正文。\n", encoding="utf-8")
    (st / "repair.md").write_text(ledger_text("2026-11-29"), encoding="utf-8")
    (st / SYNTHESIS_FILENAME).write_text(MIN_SYNTH, encoding="utf-8")
    if dream_text is not None:
        (st / DREAM_FILENAME).write_text(dream_text, encoding="utf-8")


def test_dream_md_commit_archives_adds_diary_pointer_and_delivers_once(tmp_path):
    home = tmp_path / "home"
    _stage_base(home, "2026-12-06", GOOD_DREAM)
    res = dream_commit("2026-12-06", home=home)
    assert res["ok"] is True, res

    latest = home / "dreams" / "DREAM.md"
    archived = home / "dreams" / "dream" / "2026-12-06.md"
    diary = home / "dreams" / "2026-12-06.md"
    assert latest.read_text(encoding="utf-8") == GOOD_DREAM
    assert archived.read_text(encoding="utf-8") == GOOD_DREAM
    assert "dreams/dream/2026-12-06.md" in diary.read_text(encoding="utf-8")

    cfg, _ = cfg_mod.load_config(home)
    out1 = assemble_delivery(home, "sess-dream", cfg)
    assert DREAM_HEADER in out1 and "性能压测脚本待补齐" in out1
    # 同会话不重发
    assert assemble_delivery(home, "sess-dream", cfg) == ""


def test_dream_md_rejects_missing_section_and_oversize(tmp_path):
    # 缺节拒收
    home1 = tmp_path / "h1"
    _stage_base(home1, "2026-12-06", "# 反思\n\n## 察觉\n只有一节。\n")
    r1 = dream_commit("2026-12-06", home=home1)
    assert r1["ok"] is False
    assert any("缺少必选反思节" in e for e in r1["errors"]), r1

    # 超 6144 字节拒收
    home2 = tmp_path / "h2"
    oversize = GOOD_DREAM + "\n" + ("超" * (DREAM_MAX_BYTES // 3 + 50))
    _stage_base(home2, "2026-12-06", oversize)
    r2 = dream_commit("2026-12-06", home=home2)
    assert r2["ok"] is False
    assert any("DREAM.md 超硬顶" in e for e in r2["errors"]), r2


def test_diary_max_bytes_6kb_and_prompts_include_dream_reflection(tmp_path):
    """v0.3.3: diary.md 硬顶放宽至 6144 B，且两套 dream_prompt 均含 DREAM.md 规范。"""
    home_ok = tmp_path / "h_ok"
    _stage_base(home_ok, "2026-12-06")
    # 5000 B（此前 4096 B 会拒收，现应放行）
    (home_ok / "dreaming" / "dream_staging" / "2026-12-06" / "diary.md").write_text(
        "# 2026-12-06 日记\n\n" + ("记" * 1650) + "\n", encoding="utf-8"
    )
    res_ok = dream_commit("2026-12-06", home=home_ok)
    assert res_ok["ok"] is True, res_ok

    home_big = tmp_path / "h_big"
    _stage_base(home_big, "2026-12-06")
    (home_big / "dreaming" / "dream_staging" / "2026-12-06" / "diary.md").write_text(
        "# 2026-12-06 日记\n\n" + ("超" * 2100) + "\n", encoding="utf-8"
    )
    res_big = dream_commit("2026-12-06", home=home_big)
    assert res_big["ok"] is False
    assert any("diary.md 超硬顶" in e and "6144" in e for e in res_big["errors"]), res_big

    for rel in ("core/dream_prompt.md", "plugin/dream_prompt.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "DREAM.md" in text and "## 察觉" in text and "## 悬着的" in text
        assert "6KB 硬顶" in text
