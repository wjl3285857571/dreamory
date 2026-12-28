"""仅在成功重试时回收确已退出、归属和输入都匹配的工作目录。"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from adapters import nightly
from core import shadow
from test_shadow_batch import DAY, seed

pytestmark = pytest.mark.skipif(
    os.name != "posix" or not shutil.rmtree.avoids_symlink_attacks, reason="no safe recovery backend")


def crash(store, step="move"):
    child = """
import os, shutil, sys
from pathlib import Path
from adapters import nightly
store, step = Path(sys.argv[1]), sys.argv[2]
previous = next(store.glob('*/manifest.json')).parent
folders = {n: store.parent/n/'night' for n in ('both','supplement')}
move, rename = shutil.move, Path.rename
def fail_move(*a, **kw):
    result = move(*a, **kw)
    if step == 'move':
        os._exit(75)
    return result
def fail_rename(src, dst):
    if dst.parent == store:
        if step == 'after':
            rename(src, dst)
        os._exit(75)
    return rename(src, dst)
shutil.move = fail_move
Path.rename = fail_rename
nightly.replay_batch(previous, '2026-11-02', folders)
"""
    result = subprocess.run([sys.executable, "-B", "-c", child, str(store), step], timeout=12)
    assert result.returncode == 75
    folders = list(store.glob(".work-*"))
    assert len(folders) == 1
    return folders[0]


@pytest.mark.parametrize("step", ["move", "before", "after"])
def test_successful_retry_reclaims_only_the_dead_job(tmp_path, step):
    parent, products = seed(tmp_path)
    root = parent.parent
    before = {k: shadow._tree(v) for k, v in products.items()}
    lost = crash(root, step)
    old = shadow.verify(parent)
    unknown = root / ".work-abcd1234"
    unknown.mkdir(mode=0o700)
    (unknown / "original").write_bytes(b"preserve")
    with shadow.workspace(root) as live:
        active = Path(live) / "in-progress"
        active.write_bytes(b"active")
        for _ in range(2):
            result = nightly.replay_batch(parent, DAY, products)
            assert result["ok"]
            assert shadow.verify(root / result["generation"])["parent"] == parent.name
            assert active.read_bytes() == b"active"
            assert (unknown / "original").read_bytes() == b"preserve"
            assert not lost.exists()
    assert old == shadow.verify(parent)
    assert before == {k: shadow._tree(v) for k, v in products.items()}


@pytest.mark.parametrize("case", ["linked", "substituted", "input", "snapshot", "tampered", "foreign"])
def test_ambiguous_residue_not_touched(tmp_path, case):
    parent, products = seed(tmp_path)
    root = parent.parent
    lost = crash(root)
    backup = tmp_path / "backup"
    if case == "linked":
        (lost / "work" / "link").symlink_to(products["both"], target_is_directory=True)
    elif case == "substituted":
        lost.rename(backup)
        shutil.copytree(backup, lost)
    elif case == "input":
        products["both"] = Path(shutil.copytree(products["both"], lost / "work" / "input"))
    elif case == "snapshot":
        elsewhere, _ = seed(tmp_path / "other")
        (lost / "out").mkdir(exist_ok=True)
        shutil.copytree(elsewhere, lost / "out" / ("1" * 64))
    elif case == "foreign":
        (lost / "original-data").write_bytes(b"other")
    else:
        (lost / ".owner").write_text("{}")
    assert nightly.replay_batch(parent, DAY, products)["ok"]
    assert lost.is_dir()
    for p in products.values():
        assert json.loads((p / "changes.json").read_bytes())["date"] == DAY


def test_active_owner_with_same_job_is_skipped_then_stale_is_reclaimed(tmp_path):
    from core import capacity
    from core import scratch

    parent, products = seed(tmp_path)
    receipts = {name: capacity._receipt(capacity._read_files(p)) for name, p in products.items()}
    job = shadow._hash(shadow._json(["night", parent.name, DAY, receipts]))
    lost = crash(parent.parent)
    with (lost / ".owner").open("r+b") as live:
        scratch.locking.fcntl.flock(live, scratch.locking.fcntl.LOCK_EX)
        res = nightly.replay_batch(parent, DAY, products)
        assert res["ok"] and lost.exists()
        assert scratch.reap(parent.parent / res["generation"], job, products.values(), "") == 0
    assert nightly.replay_batch(parent, DAY, products)["ok"] and not lost.exists()


def test_failed_or_different_retry_cannot_clean_residue(tmp_path):
    parent, products = seed(tmp_path)
    lost = crash(parent.parent)
    with pytest.raises(shadow.SnapshotLimit):
        nightly.replay_batch(parent, DAY, products, max_bytes=1)
    assert lost.exists()
    alternate = products["both"] / "diary.md"
    alternate.write_text("# " + DAY + " new input")
    assert nightly.replay_batch(parent, DAY, products)["ok"]
    assert lost.exists()


@pytest.mark.parametrize("relative", [
    "work/both/local.note", "work/both/dreams/only-copy.md", "work/unknown/notes.json",
    "work/both/dreams/SYNTHESIS.md", "generation/sole-input", "out/foreign-data.json"])
def test_unexplained_files_inside_a_dead_copy_block_cleanup(tmp_path, relative):
    parent, products = seed(tmp_path)
    lost = crash(parent.parent)
    extra = lost / relative
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("unique file", encoding="utf-8")
    assert nightly.replay_batch(parent, DAY, products)["ok"]
    assert extra.exists() and extra.read_text(encoding="utf-8") == "unique file"


@pytest.mark.parametrize("place", ["before", "after"])
def test_interrupted_restage_resumes_only_same_input_in_stopped_state(tmp_path, place):
    from core import readgate
    from test_read_gate import library

    home, d, key = library(tmp_path)
    store = d.parent
    readgate.enroll(d, "codex", source=home)
    readgate.switch(store, "codex", "candidate", expected=d.name)
    with (home / "dreams/SYNTHESIS.md").open("a") as s:
        s.write("### 新加入项\\n暂不允许直接递送。\\n")
    child = """
import os, sys
from pathlib import Path
from core import readgate
d = Path(sys.argv[1])
rename = Path.rename
def interrupted(src, dst):
    if dst.parent == d.parent:
        if sys.argv[2] == "after":
            rename(src, dst)
        os._exit(86)
    return rename(src, dst)
Path.rename = interrupted
readgate.stage_source(d.parent, "codex", d.name)
"""
    r = subprocess.run([sys.executable, "-B", "-c", child, str(d), place], timeout=12)
    assert r.returncode == 86
    assert not readgate.Reader(store, "codex").read("巡检")
    assert shadow.storage_usage(store)["scratch_dirs"] == 1
    with pytest.raises(ValueError):
        readgate.stage_source(store, "codex", "0" * 64)
    retry = readgate.stage_source(store, "codex", d.name)
    current = store / retry["generation"]
    assert shadow.verify(current)["parent"] == d.name
    assert shadow.storage_usage(store)["scratch_dirs"] == 0
    assert not readgate.Reader(store, "codex").read("巡检")
    readgate.switch(store, "codex", "candidate", expected=current.name, refresh_source=True)
    assert readgate.Reader(store, "codex").read("巡检")
    assert not readgate.Reader(store, "codex").read("新加入项")
