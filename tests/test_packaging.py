"""阶段 F 打包与分发验收测试：pyproject 合法性 / 私有层排除 / 最小示例 ≤30 行且跑通 /
README 首屏三档对照表与降级点 / 五个核心调用文档 / 公共分发面 + wheel/sdist 敏感扫描 0 命中。

运行：`~/.hermes/hermes-agent/venv/bin/python -m pytest tests/test_packaging.py -v`。
wheel/sdist 扫描依赖 `dist/` 下已构建产物（先 `uv build`），未构建则 skip 该子项。
"""

from __future__ import annotations

import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

# 敏感模式：个人真实 home 路径用运行时 Path.home()（本机真实 home），不误伤 /Users/u 假路径
SENSITIVE_PATTERNS = {
    "personal_home": re.compile(re.escape(str(Path.home()))),
    "openai_key": re.compile(r"\bsk-[A-Za-z0-9]{16,}"),
    "github_pat": re.compile(r"\bghp_[A-Za-z0-9]{36}"),
    "google_key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "aws_key": re.compile(r"\bAKIA[0-9A-Z]{16}"),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "private_ip": re.compile(r"\b(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}"
                            r"|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"),
}

PUBLIC_SOURCE_PATHS = [
    "core", "adapters", "examples", "tests",
    "README.md", "docs/CORE_API.md", "pyproject.toml",
]


# 维护者主动公开的联系邮箱（README / SECURITY.md 的反馈入口），不算敏感命中
PUBLIC_CONTACT_ALLOWLIST = {"wjl3285857571@gmail.com"}


def _hits_in_text(text: str):
    hits = []
    for name, pat in SENSITIVE_PATTERNS.items():
        for m in pat.finditer(text):
            if name == "email" and m.group(0) in PUBLIC_CONTACT_ALLOWLIST:
                continue
            hits.append((name, m.group(0)))
    return hits


def _scan_paths(paths: list[Path]):
    """扫描一组文件，返回 [(文件, 命中类型, 命中片段)]。跳过 __pycache__/二进制。"""
    found = []
    for p in paths:
        if "__pycache__" in p.parts or p.suffix in {".pyc", ".db"}:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, frag in _hits_in_text(text):
            found.append((str(p), name, frag))
    return found


def _iter_tree(root: Path):
    for p in sorted(root.rglob("*")):
        if p.is_file():
            yield p


# ---------------------------------------------------------------------------
# 1. pyproject 合法性与私有层排除
# ---------------------------------------------------------------------------

def test_pyproject_valid_and_excludes_private_layers():
    pyproject = REPO_ROOT / "pyproject.toml"
    assert pyproject.exists(), "pyproject.toml 缺失"
    if tomllib is not None:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
        sdist = data["tool"]["hatch"]["build"]["targets"]["sdist"]
        assert wheel["packages"] == ["core", "adapters"]
        assert "adapters/native" not in wheel.get("exclude", [])
        only = sdist["only-include"]
        assert not any(p in {"scripts", "docs", "plugin", "tests"} for p in only), \
            "sdist only-include 不得含私有层 scripts/docs/plugin/tests"
    else:
        raw = pyproject.read_text(encoding="utf-8")
        assert 'packages = ["core", "adapters"]' in raw
        assert 'only-include' in raw and "core" in raw

    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for line in ("dist/", "build/", "*.egg-info/"):
        assert line in gitignore, f".gitignore 未忽略 {line}"


# ---------------------------------------------------------------------------
# 2. 最小示例 ≤30 行且真实跑通（仓库环境）
# ---------------------------------------------------------------------------

def test_minimal_demo_le30_lines_and_runs():
    demo = REPO_ROOT / "examples" / "minimal_demo.py"
    assert demo.exists(), "examples/minimal_demo.py 缺失"
    n_lines = len(demo.read_text(encoding="utf-8").splitlines())
    assert n_lines <= 30, f"最小示例 {n_lines} 行，超过 30 行上限"

    proc = subprocess.run(
        [sys.executable, "-m", "examples.minimal_demo"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, f"最小示例跑失败：\nSTDOUT={proc.stdout}\nSTDERR={proc.stderr}"
    assert "递送" in proc.stdout and "检索" in proc.stdout


# ---------------------------------------------------------------------------
# 3. README 三档对照表（折叠全文） + 降级点 + 五个核心调用文档
# ---------------------------------------------------------------------------

def test_readme_comparison_table_and_api_docs():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "完整能力对照表" in readme
    for tier in ("adapters/native/", "adapters/hooks/", "adapters/mcp/"):
        assert tier in readme
    for marker in ("逐轮递送", "开场递送", "自动原文捕获", "保证送达",
                   "dreaming_record", "dreaming_search", "夜间做梦", "降级点"):
        assert marker in readme, f"README 首屏缺能力项 {marker}"

    assert (REPO_ROOT / "docs" / "CORE_API.md").exists(), "docs/CORE_API.md 缺失"
    assert "CORE_API.md" in readme, "README 未链接 CORE_API.md"
    core_api = (REPO_ROOT / "docs" / "CORE_API.md").read_text(encoding="utf-8")
    for section in ("存原文", "记事", "取递送", "检索", "跑一场梦"):
        assert section in core_api, f"CORE_API.md 缺 {section} 节"


# ---------------------------------------------------------------------------
# 4. 公共分发面 + wheel/sdist 敏感扫描 0 命中
# ---------------------------------------------------------------------------

def test_public_source_surface_no_sensitive():
    files = []
    for rel in PUBLIC_SOURCE_PATHS:
        p = REPO_ROOT / rel
        if p.is_dir():
            files.extend(_iter_tree(p))
        elif p.is_file():
            files.append(p)
    found = _scan_paths(files)
    assert not found, f"公共分发面存在敏感命中：{found}"


def test_wheel_and_sdist_no_sensitive():
    dist = REPO_ROOT / "dist"
    wheels = sorted(dist.glob("*.whl")) if dist.is_dir() else []
    sdists = sorted(dist.glob("*.tar.gz")) if dist.is_dir() else []
    if not wheels or not sdists:
        pytest.skip("dist/ 无构建产物（先 uv build）")

    found = []
    for whl in wheels:
        with zipfile.ZipFile(whl) as zf:
            for name in zf.namelist():
                if name.endswith("/") or name.endswith(".pyc"):
                    continue
                text = zf.read(name).decode("utf-8", errors="replace")
                for pname, frag in _hits_in_text(text):
                    found.append((f"{whl.name}:{name}", pname, frag))
    for sdist in sdists:
        with tarfile.open(sdist) as tf:
            for member in tf.getmembers():
                if not member.isfile() or member.name.endswith(".pyc"):
                    continue
                f = tf.extractfile(member)
                if f is None:
                    continue
                text = f.read().decode("utf-8", errors="replace")
                for pname, frag in _hits_in_text(text):
                    found.append((f"{sdist.name}:{member.name}", pname, frag))
    assert not found, f"wheel/sdist 归档内存在敏感命中：{found}"


def test_wheel_includes_native_adapter():
    """wheel 内必须含 adapters/native（原生 API 档示例实现），仍不得含 scripts/sync_peer.py。"""
    dist = REPO_ROOT / "dist"
    wheels = sorted(dist.glob("*.whl")) if dist.is_dir() else []
    if not wheels:
        pytest.skip("dist/ 无 wheel（先 uv build）")
    with zipfile.ZipFile(wheels[0]) as zf:
        names = zf.namelist()
    for required in (
        "adapters/native/__init__.py",
        "adapters/native/plugin.yaml",
        "adapters/native/session_map.py",
    ):
        assert required in names, f"wheel 缺少 {required}"
    assert not any("sync_peer" in n for n in names), \
        "wheel 含 scripts/sync_peer.py（私有 6c 同步层不应进公共包）"


# ---------------------------------------------------------------------------
# 5. 退休区运行期数据不进 wheel / sdist
# ---------------------------------------------------------------------------

# 冷热分层（批次 3）：RETIRED.md 与 retire_state.json 都落在 <HERMES_HOME>/dreams/，
# 是运行期数据，不属于代码分发面——仓库、构建配置、已有构建产物里都不该出现。
RUNTIME_RETIRE_DATA = {"RETIRED.md", "retire_state.json"}


def test_retire_runtime_data_not_in_package():
    # ① 仓库不跟踪这两类运行期文件（它们只该出现在用户的 HERMES_HOME 下）
    proc = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"git ls-files 失败：{proc.stderr}"
    tracked = [p for p in proc.stdout.splitlines() if Path(p).name in RUNTIME_RETIRE_DATA]
    assert tracked == [], f"运行期数据被仓库跟踪：{tracked}"

    # ② 打包范围只含代码包，不含 dreams/ 数据目录
    pyproject = REPO_ROOT / "pyproject.toml"
    if tomllib is not None:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        targets = data["tool"]["hatch"]["build"]["targets"]
        wheel_packages = list(targets["wheel"]["packages"])
        sdist_only = list(targets["sdist"]["only-include"])
        wheel_exclude = list(targets["wheel"].get("exclude", []))
    else:
        raw = pyproject.read_text(encoding="utf-8")
        assert 'packages = ["core", "adapters"]' in raw
        wheel_packages, sdist_only, wheel_exclude = ["core", "adapters"], ["core"], []
    for entry in wheel_packages + sdist_only + wheel_exclude:
        assert "dreams" not in entry, f"打包配置包含运行期数据目录：{entry}"
    assert not any((REPO_ROOT / "core" / name).exists()
                   for name in RUNTIME_RETIRE_DATA), "core/ 里不该有运行期数据文件"

    # ③ 已构建产物（若有）里也不含这两类文件
    dist = REPO_ROOT / "dist"
    wheels = sorted(dist.glob("*.whl")) if dist.is_dir() else []
    sdists = sorted(dist.glob("*.tar.gz")) if dist.is_dir() else []
    offenders = []
    for whl in wheels:
        with zipfile.ZipFile(whl) as zf:
            offenders += [f"{whl.name}:{n}" for n in zf.namelist()
                          if Path(n).name in RUNTIME_RETIRE_DATA]
    for sdist in sdists:
        with tarfile.open(sdist) as tf:
            offenders += [f"{sdist.name}:{m.name}" for m in tf.getmembers()
                          if m.isfile() and Path(m.name).name in RUNTIME_RETIRE_DATA]
    assert not offenders, f"wheel/sdist 含运行期数据：{offenders}"

