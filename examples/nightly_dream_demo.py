"""通用夜间做梦流水线示例：dream_prep → LLM 动笔（写入暂存区）→ dream_commit。

本示例在空临时目录中离线运行，展示接入任意定时任务（cron / systemd / GitHub Actions）
时如何串联三段式做梦流水线。实际生产中，只需把 ``synthesize_dream()`` 替换为你自己的
LLM API 调用（将 ``core/dream_prompt.md`` 与备料包内容一起传给模型）。
"""

from __future__ import annotations

import datetime
import tempfile
from pathlib import Path

from core.dream import dream_commit, dream_prep
from core.storage import RawStorage


def synthesize_dream(date: str, prep_result: dict, staging_dir: Path) -> None:
    """示例动笔步骤：生产环境请替换为 LLM API 调用（提示词见 core/dream_prompt.md）。"""
    staging_dir.mkdir(parents=True, exist_ok=True)
    level = prep_result["level"]
    turns = prep_result["turns_kept"]
    chars = prep_result["chars_kept"]

    (staging_dir / "diary.md").write_text(
        f"# {date} · 夜间做梦示例\n"
        f"> 轮次 {turns} · 字符 {chars} · 级别 {level}\n\n"
        "今日完成了示例对话的夜间整理与存档。\n",
        encoding="utf-8",
    )

    if level == "light":
        # 轻梦只写 diary.md，不写 repair.md / SYNTHESIS.md / changes.json
        return

    (staging_dir / "repair.md").write_text(
        f"# 修复线 · 截至 {date}\n\n"
        "## 开项\n"
        "| # | 标签 | 起始 | 状态 | 复发 | 说明 |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        f"| 1 | 示例：接口超时需重试 | {date} | 开 | — | 仅示例条目 |\n\n"
        "## 毕业提名\n"
        "达标 0 条。\n",
        encoding="utf-8",
    )
    (staging_dir / "SYNTHESIS.md").write_text(
        "# SYNTHESIS · 长期理解综合稿\n\n"
        "## 索引\n"
        "- **开发偏好** — 一、协作偏好\n\n"
        "---\n\n"
        "## 一、协作偏好\n"
        "### 开发偏好\n"
        f"偏好先看结论再看细节（据 {date} 梦）。\n",
        encoding="utf-8",
    )


def main() -> None:
    home = Path(tempfile.mkdtemp(prefix="dreaming-nightly-"))
    date = datetime.date.today().isoformat()

    # 1) 模拟白天记录 5 轮对话（触发完整梦；若少于 5 轮且少于 2000 字则为轻梦）
    st = RawStorage(home)
    for i in range(1, 6):
        st.record_turn("demo-day", f"第 {i} 轮问题", f"第 {i} 轮回答：已记录并给出结论。")

    # 2) 备料：合并去重、算强度与对账、判定分级，产出 dream_input/<date>.md
    prep = dream_prep(date, home=home)
    print("== 1. 备料结果 ==")
    print({"ok": prep["ok"], "level": prep["level"], "turns_kept": prep["turns_kept"], "output": prep["output"]})

    # 3) 动笔：写产物到暂存区 dream_staging/<date>/
    staging_dir = home / "dreaming" / "dream_staging" / date
    synthesize_dream(date, prep, staging_dir)

    # 4) 关卡验收并提交到 dreams/
    commit = dream_commit(date, home=home)
    print("== 2. 提交结果 ==")
    print({"ok": commit["ok"], "mode": commit.get("mode"), "moved": commit.get("moved"), "errors": commit.get("errors")})
    assert commit["ok"] is True, commit


if __name__ == "__main__":
    main()
