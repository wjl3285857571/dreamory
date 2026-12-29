"""只打开 Dreamory 自己的目录。宿主数据库接口仍隔离在 native/session_map。"""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing, contextmanager

from core import catalog, memory


class Library(memory.Archive):
    """给本机档案提供标准库 SQLite FTS5 驱动，读连接始终只读。"""

    @contextmanager
    def _connect(self, path, *, fresh=False, writing=True):
        if (path.is_symlink() or path.resolve() != path or self.root not in path.parents
                or (path != self.index and not fresh)):
            raise ValueError("unsafe index")
        mode = "rwc" if fresh else "rw" if writing else "ro&immutable=1"
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA temp_store=MEMORY")
                if fresh:
                    os.chmod(path, 0o600)
                    db.executescript(catalog.SCHEMA)
                yield db
        except sqlite3.Error as exc:
            raise ValueError("index unavailable: check FTS5 or rebuild") from exc
