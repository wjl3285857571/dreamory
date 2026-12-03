"""机器名可配置（配置键 ``machines``）契约测试。

- 默认（无配置 / 默认配置）行为与硬编码 ``("beta", "alpha")`` 时代完全一致；
- ``machines: ["laptop", "server"]`` 后章节校验、收口、manifest、consolidated 全按新机名；
- 配置缺失 / 非法回退默认，并在 dev.log 里提示一次（同进程不重复刷）。

所有用例在隔离 HERMES_HOME（pytest tmp_path）下运行，绝不触碰生产 ``~/.hermes``。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.dream import (  # noqa: E402
    _MACHINE_HINT_SHOWN,
    commit_chapter,
    dream_consolidate,
    machine_names,
    manifest_path,
)

DATE = "2026-12-01"
MID = "2026-12-02"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _MACHINE_HINT_SHOWN.clear()
    return tmp_path


def _write_config(home: Path, payload) -> None:
    path = home / "dreaming" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _stage_chapter(home: Path, head: str, date: str = DATE,
                   body: str = "今天的事。") -> Path:
    staging = home / "dreaming" / "dream_staging" / date
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "chapter.md").write_text(f"{head}\n\n{body}\n", encoding="utf-8")
    return staging


def _write_chapter(home: Path, machine: str, date: str = DATE) -> Path:
    """直接落一份已提交的章节（chapters/<date>-<机名>.md）。"""
    path = home / "dreams" / "chapters" / f"{date}-{machine}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {date} · {machine}\n\n{machine} 今天的事。\n", encoding="utf-8")
    return path


def _dev_log(home: Path) -> str:
    path = home / "dreaming" / "dev.log"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


# ===========================================================================
# 1. 默认行为不变
# ===========================================================================

def test_default_without_config_keeps_beta_alpha(home):
    assert machine_names(home) == ("beta", "alpha")
    _stage_chapter(home, f"# {DATE} · alpha")
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is True, result
    assert result["machine"] == "alpha"
    assert (home / "dreams" / "chapters" / f"{DATE}-alpha.md").is_file()


def test_default_rejects_laptop(home):
    _stage_chapter(home, f"# {DATE} · laptop")
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is False
    assert any("只含一个机名" in e for e in result["errors"]), result
    # 钉死本机名也一样被拒
    _stage_chapter(home, f"# {DATE} · alpha")
    result = commit_chapter(DATE, machine="laptop", home=home)
    assert result["ok"] is False
    assert any("未知机名 'laptop'" in e for e in result["errors"]), result


def test_default_config_written_by_load_config_keeps_beta_alpha(home):
    """默认配置落盘后（含 machines 键）行为仍与旧常量一致。"""
    from core import config

    cfg, err = config.load_config(home)
    assert err == ""
    assert cfg["machines"] == ["beta", "alpha"]
    assert machine_names(home) == ("beta", "alpha")
    assert machine_names(home) == ("beta", "alpha")
    assert _dev_log(home) == ""        # 默认配置合法，不刷回退提示


# ===========================================================================
# 2. 自定义机名
# ===========================================================================

def test_custom_machines_commit(home):
    _write_config(home, {"machines": ["laptop", "server"]})
    assert machine_names(home) == ("laptop", "server")

    _stage_chapter(home, f"# {DATE} · laptop")
    result = commit_chapter(DATE, machine="laptop", home=home)
    assert result["ok"] is True, result
    assert result["machine"] == "laptop"
    assert (home / "dreams" / "chapters" / f"{DATE}-laptop.md").is_file()

    # 旧默认机名此时不再被认
    _stage_chapter(home, f"# {MID} · beta", date=MID)
    result = commit_chapter(MID, machine="beta", home=home)
    assert result["ok"] is False
    assert any("未知机名 'beta'" in e for e in result["errors"]), result

    _stage_chapter(home, f"# {MID} · beta", date=MID)
    result = commit_chapter(MID, home=home)          # 不带 machine，从首行取
    assert result["ok"] is False
    assert any("只含一个机名 ('laptop', 'server')" in e for e in result["errors"]), result


def test_custom_machines_case_insensitive_and_normalized(home):
    _write_config(home, {"machines": ["Laptop", " server "]})
    assert machine_names(home) == ("laptop", "server")
    _stage_chapter(home, f"# {DATE} · Laptop")
    result = commit_chapter(DATE, home=home)
    assert result["ok"] is True and result["machine"] == "laptop", result


# ===========================================================================
# 3. consolidate / manifest / consolidated.json
# ===========================================================================

def test_consolidate_custom_machines_full_pair(home):
    _write_config(home, {"machines": ["laptop", "server"]})
    _write_chapter(home, "laptop")
    _write_chapter(home, "server")

    result = dream_consolidate(DATE, home=home)
    assert result["ok"] is True, result
    assert result["fold"] == ["laptop", "server"]
    assert result["missing"] == []

    manifest = json.loads(manifest_path(home, DATE).read_text(encoding="utf-8"))
    assert [f["machine"] for f in manifest["fold"]] == ["laptop", "server"]
    assert manifest["missing"] == []
    assert manifest["already_consolidated"] == []

    text = Path(result["output"]).read_text(encoding="utf-8")
    assert "本次折入：laptop、server" in text
    assert "缺章：无" in text


def test_consolidate_custom_machines_missing_one(home):
    _write_config(home, {"machines": ["laptop", "server"]})
    _write_chapter(home, "laptop")

    result = dream_consolidate(DATE, home=home)
    assert result["ok"] is True, result
    assert result["fold"] == ["laptop"]
    assert result["missing"] == ["server"]
    manifest = json.loads(manifest_path(home, DATE).read_text(encoding="utf-8"))
    assert manifest["missing"] == ["server"]

    # 补收口：server 到了以后只折它，laptop 记入 already_consolidated
    _write_chapter(home, "server")
    from plugin.dream import _mark_consolidated
    assert _mark_consolidated(home, DATE) == ["laptop"]
    again = dream_consolidate(DATE, home=home)
    assert again["ok"] is True, again
    assert again["fold"] == ["server"]
    assert again["missing"] == []
    manifest = json.loads(manifest_path(home, DATE).read_text(encoding="utf-8"))
    assert manifest["already_consolidated"] == ["laptop"]
    text = Path(again["output"]).read_text(encoding="utf-8")
    assert "已收口、本次不再折入：laptop" in text


def test_consolidate_default_ignores_foreign_chapter_files(home):
    """默认配置下，非认机名的章节文件不参与折入。"""
    _write_chapter(home, "laptop")
    result = dream_consolidate(DATE, home=home)
    assert result["ok"] is False
    assert any("均无章节" in e for e in result["errors"]), result


# ===========================================================================
# 4. 配置缺失 / 非法 → 回退默认 + dev.log 提示一次
# ===========================================================================

@pytest.mark.parametrize("payload", [
    {"machines": "laptop"},                     # 字符串而非列表
    {"machines": []},                            # 空列表
    {"machines": ["laptop", 7]},                # 非字符串元素
    {"machines": ["mac book"]},                  # 含空白
    {"machines": ["a/b"]},                       # 路径分隔符
    {"language": "zh"},                          # 键缺失
    ["not", "a", "dict"],                        # 配置根不是对象
])
def test_invalid_machines_falls_back_to_default(home, payload):
    _write_config(home, payload)
    assert machine_names(home) == ("beta", "alpha")
    _stage_chapter(home, f"# {DATE} · beta")
    assert commit_chapter(DATE, home=home)["ok"] is True


def test_fallback_hint_logged_once(home):
    _write_config(home, {"machines": "laptop"})
    assert machine_names(home) == ("beta", "alpha")
    first = _dev_log(home)
    assert "machines" in first and "回退默认" in first
    assert machine_names(home) == ("beta", "alpha")
    assert _dev_log(home) == first           # 同进程同提示不重复刷


def test_unreadable_config_falls_back(home):
    path = home / "dreaming" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    assert machine_names(home) == ("beta", "alpha")
    assert "machines 配置不可读" in _dev_log(home)
    _stage_chapter(home, f"# {DATE} · alpha")
    assert commit_chapter(DATE, home=home)["ok"] is True
