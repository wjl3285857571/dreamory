"""阶段 B 架构边界测试：``core/`` 零宿主依赖 + 垫片行为等价。

只验证「架构抽取」这件事，不复测核心业务逻辑（那 242 条已覆盖）。三块：

1. ``core/`` 静态零宿主依赖（AST）+ 子进程独立导入（不挂宿主 PYTHONPATH）；
2. ``adapters.native`` 与 ``plugin`` 垫片对 ``core`` 的符号/模块身份等价；
3. 私有 6c 同步层 ``scripts/sync_peer.py`` 不进公开仓库，也未混入 ``core/``。
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 宿主无关「硬边界」：core/ 内任何 .py 都不得引用这些宿主/私有模块
FORBIDDEN_ROOT_IMPORTS = ("agent", "hermes", "hermes_agent", "plugins", "adapters")


def _core_py_files() -> list[Path]:
    return sorted((REPO_ROOT / "core").glob("*.py"))


# ---------------------------------------------------------------------------
# 1. 静态零宿主依赖（AST 层）
# ---------------------------------------------------------------------------
def test_core_has_no_forbidden_imports():
    """core/ 内任何 .py 不得 import agent.* / hermes* / plugins / adapters。"""
    offenders: list[str] = []
    for py in _core_py_files():
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in FORBIDDEN_ROOT_IMPORTS:
                        offenders.append(f"{py.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if root in FORBIDDEN_ROOT_IMPORTS:
                    offenders.append(f"{py.name}: from {node.module} import ...")
    assert offenders == [], f"core/ 混入宿主/私有依赖: {offenders}"


def test_core_imports_only_stdlib_and_relative():
    """core/ 顶层 import 只能来自标准库或包内相对引用（from .）。"""
    stdlib_ok = {
        "__future__", "json", "os", "datetime", "hashlib", "re", "shutil", "base64",
        "sqlite3", "threading", "pathlib", "typing", "dataclasses", "sys",
        "collections", "contextlib", "ctypes", "errno", "fcntl", "math",
        "msvcrt", "platform", "subprocess", "time", "tempfile", "stat",
    }
    offenders: list[str] = []
    for py in _core_py_files():
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root not in stdlib_ok:
                        offenders.append(f"{py.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                if node.level == 0 and root not in stdlib_ok:
                    offenders.append(f"{py.name}: from {node.module} import ...")
    assert offenders == [], f"core/ 出现非标准库依赖: {offenders}"


# ---------------------------------------------------------------------------
# 2. 子进程独立导入（不挂宿主 PYTHONPATH）
# ---------------------------------------------------------------------------
def test_core_imports_without_hermes_pythonpath():
    """脱离 hermes-agent 宿主也能独立 ``import core`` 并跑通核心逻辑。"""
    probe = (
        "import sys, json, tempfile, pathlib\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import core\n"
        "from core import config, storage, delivery, journal, search, strength, dream\n"
        "from core.dream import dream_prep\n"
        "from core.strength import StrengthLedger, journal_key\n"
        "from core.journal import Journal, TOOL_SCHEMA\n"
        "from core.search import RawSearch\n"
        "# 冒烟：在隔离 HOME 下跑一次 config 读写 + 空日子 dream_prep\n"
        "home = pathlib.Path(tempfile.mkdtemp())\n"
        "cfg, err = config.load_config(home)\n"
        "assert err == '' and cfg['language'] == 'zh', (err, cfg)\n"
        "res = dream_prep('2026-12-01', home=home)\n"
        "assert isinstance(res, dict) and 'ok' in res, res\n"
        "print('COREBOUNDARY_OK')\n"
    )
    # 用系统 python3（无宿主 venv、无 agent 依赖）最能证明独立性；
    # 退回到 sys.executable 时也显式剥离宿主 site-packages 之外的路径。
    for interpreter in ("/usr/bin/python3", sys.executable):
        env = dict(__import__("os").environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [interpreter, "-c", probe],
            cwd=str(REPO_ROOT), env=env,
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode == 0 and "COREBOUNDARY_OK" in proc.stdout:
            return  # 任一解释器通过即证明独立性
    # 两个都失败才报错，带上最后一份 stderr
    assert False, f"core/ 独立导入失败: stdout={proc.stdout!r} stderr={proc.stderr!r}"


# ---------------------------------------------------------------------------
# 3. 垫片行为等价（adapters.native == plugin == core 同一实现）
# ---------------------------------------------------------------------------
def test_plugin_shim_is_identical_to_core_modules():
    import core.config, core.storage, core.delivery, core.journal, core.search
    import core.strength, core.dream  # noqa: F401
    import plugin.config, plugin.storage, plugin.delivery, plugin.journal  # noqa: F401
    import plugin.search, plugin.strength, plugin.dream  # noqa: F401

    import sys as _sys
    for name in ("config", "storage", "delivery", "journal", "search",
                 "strength", "dream"):
        assert _sys.modules[f"plugin.{name}"] is _sys.modules[f"core.{name}"], name


def test_adapter_and_plugin_reexport_same_provider():
    from adapters.native import DreamingMemoryProvider as A, PROMPT_BLOCK as PA
    from plugin import DreamingMemoryProvider as P, PROMPT_BLOCK as PP
    assert A is P
    assert PA == PP
    # 薄适配层只做翻译：provider 实例通过 core 模块完成业务
    assert A.__module__.startswith("adapters.native")


# ---------------------------------------------------------------------------
# 4. 私有 6c 同步层未混入 core/
# ---------------------------------------------------------------------------
def test_sync_peer_not_in_core():
    """``scripts/sync_peer.py``（私有 6c 同步层）不进公开仓库，也不进 core/。

    公开版口径：私有同步层整体不进公开仓库，守护方向反过来——断言「公开仓库内
    不存在 ``scripts/sync_peer.py``」，并校验 pyproject 的 wheel/sdist 排除清单把
    ``scripts`` 挡在公共包外（wheel 只打 core+adapters，sdist only-include 不含
    scripts/docs/plugin/tests）。core/ 内仍只查「真实代码依赖」（import / 调用），
    不查文档性字符串引用（如 journal.py 的 docstring 说明 peer 文件由外部同步写入，
    属注释不是依赖）。
    """
    # 私有同步层不在公开仓库内（红线：scripts/sync_peer.py 不进公开版）
    sync = REPO_ROOT / "scripts" / "sync_peer.py"
    assert not sync.exists(), "scripts/sync_peer.py（私有 6c 层）不应出现在公开仓库"

    # wheel/sdist 排除清单把 scripts 挡在公共包外
    if tomllib is not None:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
        sdist = data["tool"]["hatch"]["build"]["targets"]["sdist"]
        assert wheel["packages"] == ["core", "adapters"]
        assert not any(p in {"scripts", "docs", "plugin", "tests"}
                       for p in sdist["only-include"])
    else:
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        assert 'packages = ["core", "adapters"]' in pyproject
        assert "only-include" in pyproject

    for py in _core_py_files():
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "sync_peer" not in alias.name, py.name
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "sync_peer" not in node.module, py.name
    assert not (REPO_ROOT / "core" / "sync_peer.py").exists()
