"""仅回收本库同一任务成功重试后遗留的临时副本。身份不明或仍持锁时保留。"""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import locking


def _identity(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("private workspace required")
    return [info.st_dev, info.st_ino]


def _owner(path, job):
    from .shadow import _json
    return _json(["dreamory-work-v1", job, path.name, _identity(path.parent), _identity(path)])


def _supported():
    return (locking.fcntl is not None and hasattr(os, "O_NOFOLLOW")
            and shutil.rmtree.avoids_symlink_attacks)


@contextmanager
def workspace(root, *, job=None):
    """临时工作区对整个任务持有内核锁，不按目录年龄或进程号猜测任务状态。"""
    root = Path(root)
    if root.is_symlink() or (os.name == "posix" and
            (root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid())):
        raise ValueError("private output required")
    with tempfile.TemporaryDirectory(dir=root, prefix=".work-") as folder:
        if job is None or not _supported():
            yield folder
            return
        path = Path(folder)
        with (path / ".owner").open("xb") as marker:
            locking.fcntl.flock(marker, locking.fcntl.LOCK_EX)
            marker.write(_owner(path, job))
            marker.flush()
            os.fsync(marker.fileno())
            try:
                yield folder
            finally:
                # 正常退出时先撤标记再释放锁，避免与另一进程的回收竞争。
                (path / ".owner").unlink(missing_ok=True)


def _known_copy(path, item, published, inputs, doc, old):
    """任务标记只说明目录的来历。内部文件还须能和保留的输入或输出逐字节对上。"""
    from . import dream, shadow
    rel = item.relative_to(path)
    if rel.as_posix() in (".owner", "out/.build.lock"):
        return True
    if rel.parts[0] == "generation":
        target = published.joinpath(*rel.parts[1:])
        return target.is_file() and item.read_bytes() == target.read_bytes()
    if rel.parts[0] == "out":
        target = published.parent.joinpath(*rel.parts[1:])
        return published in target.parents and target.is_file() and item.read_bytes() == target.read_bytes()
    if rel.parts[0] != "work" or len(rel.parts) < 3 or rel.parts[1] not in doc["sources"]:
        return False
    origin = rel.parts[1]
    key = Path(*rel.parts[2:])
    if key.as_posix() in ("dreaming/dev.log", "dreaming/capacity.lock"):
        return True
    digest = shadow._hash(item.read_bytes())
    if key.parent == Path("dreaming") / dream.STAGING_DIRNAME / doc.get("night", {}).get("date", ""):
        if key.name not in dream.STAGING_FILES:
            return False
        if any((p / key.name).is_file() and shadow._hash((p / key.name).read_bytes()) == digest
               for p in inputs):
            return True
        # 增量整理还会在暂存区生成完整的综合稿。
        key = Path("dreams") / key.name
    return any(data["sources"].get(origin, {}).get(key.as_posix()) == digest for data in (doc, old))


def _replaceable(path, published, inputs):
    from . import shadow
    if any(p == path or path in p.parents or p in path.parents for p in inputs):
        return False
    if any(p.name not in {".owner", "work", "generation", "out", "source"} for p in path.iterdir()):
        return False
    device = path.stat().st_dev
    doc = shadow.verify(published)
    old = shadow.verify(published.parent / doc["parent"]) if doc.get("parent") else doc
    for item in path.rglob("*"):
        st = item.lstat()
        if st.st_uid != os.getuid() or st.st_dev != device:
            return False
        if stat.S_ISDIR(st.st_mode):
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return False
        if not _known_copy(path, item, published, inputs, doc, old):
            return False
        if item.name == "manifest.json":
            # 只移除与已发布目标逐字节相同的重复暂存，绝不删除仅存的一份完整快照。
            if item.parent not in (path / "generation", path / "out" / published.name):
                return False
            if shadow._tree(item.parent) != shadow._tree(published):
                return False
    return True


def reap(published, job, inputs, active):
    """发布成功后尽力清理。只读权限、无内核锁或无法安全递归删除的平台跳过。"""
    if not _supported():
        return 0
    count = 0
    try:
        root = published.parent.resolve(strict=True)
        _identity(root)
        sources = [Path(p).resolve(strict=True) for p in inputs]
        candidates = list(root.glob(".work-*"))
    except (OSError, ValueError, RuntimeError):
        return 0
    for path in candidates:
        if path == Path(active):
            continue
        try:
            expected = _owner(path, job)
            marker = path / ".owner"
            if not stat.S_ISREG(marker.lstat().st_mode):
                continue
            fd = os.open(marker, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "r+b") as lease:
                locking.fcntl.flock(lease, locking.fcntl.LOCK_EX | locking.fcntl.LOCK_NB)
                if (lease.read(len(expected) + 1) != expected or not _replaceable(path, published, sources)
                        or not os.path.samestat(marker.lstat(), os.fstat(fd)) or _owner(path, job) != expected):
                    continue
                shutil.rmtree(path)
                count += 1
        except (OSError, ValueError, RuntimeError):
            continue
    return count
