"""Retrieval evaluation with fixed, non-personal notes and deterministic expected hits."""
from __future__ import annotations

import pytest

from core import shadow

NOTES = [
    ("星舟桌面客户端", "本机安装 2.1，公开版本 2.4。", "topics/work"),
    ("星舟发布流程", "发版前必须执行回归并核对升级说明。", "topics/work"),
    ("纸鸢项目", "本机安装 3.8，公开版本 4.0。", "topics/work"),
    ("归档流程", "镜像校验失败时保留旧稿，禁止切换。", "topics/work"),
    ("离线回滚", "通过只读快照还原，先核对时间戳。", "topics/work"),
    ("运动计划", "训练日为周三和周六，优先游泳。", "topics/life"),
    ("阅读记录", "最近读完《海边来信》。", "topics/life"),
    ("偏好", "汇报先给结论，再给证据。", "core"),
    ("命令行记录", "使用银杏工具导出报告。", "agents/codex"),
    ("命令行记录二", "使用松柏工具导出报告。", "agents/hermes"),
    ("草案", "推测明天可以签约。", "pending"),
    ("离线模式", "离线包由滨海小组维护。", "topics/work"),
    ("Orion Build", "Build release artifacts using hatchling.", "topics/work"),
    ("Lumen Build", "Build release artifacts using setuptools.", "topics/work"),
    ("分段记录", "甲" * 510 + "珊瑚海航线" + "乙" * 120 + "。", "topics/work"),
]
# Each answer must contain the fact itself. Matching a heading alone is a miss.
CASES = [
    ("星舟桌面客户端", "2.1"),
    ("星舟公开版本", "2.4"),
    ("纸鸢本机安装", "3.8"),
    ("星舟发布流程", "回归"),
    ("星舟发版前需要做什么", "回归"),
    ("归档流程", "镜像"),
    ("镜像校验失败", "保留旧稿"),
    ("离线回滚", "还原"),
    ("怎么还原快照", "时间戳"),
    ("运动计划", "游泳"),
    ("训练日", "周三"),
    ("阅读记录", "海边来信"),
    ("海边来信", "读完"),
    ("汇报偏好", "结论"),
    ("银杏工具", "导出"),
    ("离线模式", "滨海"),
    ("Orion build", "hatchling"),
    ("Lumen Build", "setuptools"),
    ("珊瑚海航线", "珊瑚海航线"),
    ("星舟", "2.1"),
    ("请问星舟呢？", "2.1"),
    ("怎么回滚？", "还原"),
]
ABSTAIN = ("明天签约吗", "松柏工具", "怎么烤面包", "退货日期", "海拔高度", "极地工具", "Lyra Build", "xxxyyyzz", "！？", " ")
TOPICS = ("life", "work")


def prepare(tmp_path):
    home = tmp_path / "source"
    path = home / "dreams/SYNTHESIS.md"
    path.parent.mkdir(parents=True)
    path.write_text("## notes\n" + "".join(f"### {k}\n{v}\n" for k, v, _ in NOTES), encoding="utf-8")
    out = tmp_path / "out"
    first = out / shadow.build({"s": home}, out)["generation"]
    entries = shadow.verify(first)["entries"]
    routes = {}
    for key, row in entries.items():
        _, _, scope = NOTES[(row["start"] - 1) // 2]
        if scope != "pending":
            routes[key] = (row["revision"], scope)
    return out / shadow.build({"s": home}, out, routes=routes)["generation"]


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    return prepare(tmp_path_factory.mktemp("retrieval"))


@pytest.mark.parametrize("query,answer", CASES)
def test_body_in_top_three(folder, query, answer):
    hits = shadow.probe(folder, "codex", query, topics=TOPICS)
    assert any(answer in h["text"] for h in hits[:3])


@pytest.mark.parametrize("query", ABSTAIN)
def test_unrelated_or_forbidden(folder, query):
    assert shadow.probe(folder, "codex", query, topics=TOPICS) == []


def test_scope_and_filter_before_ranking(folder):
    assert not shadow.probe(folder, "codex", "读完", topics=["work"])
    assert not shadow.probe(folder, "hermes", "银杏", topics=TOPICS)
    assert not shadow.probe(folder, "antigravity", "松柏", topics=TOPICS)
    assert not shadow.probe(folder, "hermes", "签约", topics=TOPICS)
