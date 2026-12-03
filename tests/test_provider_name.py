"""dreamory 提供方元数据与插件名契约测试（不依赖 Hermes 宿主）。"""

from __future__ import annotations

import re
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.9/3.10 fallback
    tomllib = None

REPO_ROOT = Path(__file__).resolve().parents[1]


def _pyproject_version() -> str:
    raw = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if tomllib is not None:
        return str(tomllib.loads(raw)["project"]["version"])
    m = re.search(r'^version\s*=\s*"([^"]+)"', raw, re.MULTILINE)
    assert m, "pyproject.toml 缺少 version"
    return m.group(1)


def test_pyproject_provider_entry_point_and_version():
    raw = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = _pyproject_version()
    assert re.match(r"^\d+\.\d+\.\d+$", version), f"版本号格式异常: {version!r}"
    if tomllib is not None:
        data = tomllib.loads(raw)
        project = data["project"]
        assert project["name"] == "dreamory"
        eps = project["entry-points"]["hermes_agent.memory_providers"]
        assert eps["dreamory"] == "adapters.native"
        scripts = project["scripts"]
        assert scripts["dreamory-mcp"] == "adapters.mcp.server:main"
        assert scripts["dreaming-mcp"] == "adapters.mcp.server:main"
        assert scripts["dreamory-hooks"] == "adapters.hooks.hooks:main"
        assert scripts["dreaming-hooks"] == "adapters.hooks.hooks:main"
    else:
        assert 'name = "dreamory"' in raw
        assert '[project.entry-points."hermes_agent.memory_providers"]' in raw
        assert 'dreamory = "adapters.native"' in raw
        assert 'dreamory-mcp = "adapters.mcp.server:main"' in raw
        assert 'dreaming-mcp = "adapters.mcp.server:main"' in raw


def test_plugin_manifests_renamed_to_dreamory():
    version = _pyproject_version()
    for rel in ("plugin/plugin.yaml", "adapters/native/plugin.yaml"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert re.search(r"^name:\s*dreamory\s*$", text, re.MULTILINE), rel
        assert re.search(rf"^version:\s*{re.escape(version)}\s*$", text, re.MULTILINE), (
            f"{rel} version 与 pyproject.toml ({version}) 不一致"
        )


def test_provider_class_reports_dreamory_name():
    from adapters.native import DreamingMemoryProvider
    assert DreamingMemoryProvider().name == "dreamory"
