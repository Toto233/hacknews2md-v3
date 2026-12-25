"""Unified SQLite connection factory with WAL, FK enforcement, migrations, and backup."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


DEFAULT_PRAGMAS: tuple[str, ...] = (
    "PRAGMA busy_timeout=5000",
    "PRAGMA foreign_keys=ON",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA cache_size=-64000",
    "PRAGMA temp_store=MEMORY",
)


class Database:
    """SQLite database handle configured with safe defaults."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def get_connection(self, *, read_only: bool = False) -> sqlite3.Connection:
        """Open a configured SQLite connection."""
        if read_only:
            if not self.db_path.is_file():
                raise FileNotFoundError(str(self.db_path))
            uri = self.db_path.resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path))
        try:
            if not read_only:
                conn.execute("PRAGMA journal_mode=WAL")
            for pragma in DEFAULT_PRAGMAS:
                conn.execute(pragma)
            conn.row_factory = sqlite3.Row
        except Exception:
            conn.close()
            raise
        return conn

    def backup(self, dest_path: str | Path | None = None, *, max_backups: int = 7) -> Path:
        """Create an online backup using SQLite's backup API."""
        if dest_path is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_dir = self.db_path.parent / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            target = backup_dir / f"{self.db_path.stem}_{stamp}.db"
        else:
            target = Path(dest_path)
            target.parent.mkdir(parents=True, exist_ok=True)

        src = sqlite3.connect(str(self.db_path))
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst, pages=256, sleep=0.01)
        finally:
            dst.close()
            src.close()

        if max_backups > 0:
            self._prune_backups(target.parent, self.db_path.stem, max_backups)
        return target

    @staticmethod
    def _prune_backups(backup_dir: Path, stem: str, max_backups: int) -> None:
        files = sorted(
            backup_dir.glob(f"{stem}_*.db"),
            key=lambda p: p.stat().st_mtime,
        )
        while len(files) > max_backups:
            oldest = files.pop(0)
            try:
                os.remove(oldest)
            except OSError:
                pass

    def integrity_check(self) -> tuple[bool, str]:
        """Run PRAGMA integrity_check and return (ok, message)."""
        if not self.db_path.is_file():
            return False, f"database file does not exist: {self.db_path}"
        try:
            with self.get_connection(read_only=True) as conn:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                msg = str(row[0]) if row else "unknown"
                return msg == "ok", msg
        except sqlite3.Error as exc:
            return False, f"integrity check failed: {exc}"

    def foreign_key_check(self) -> list[dict[str, object]]:
        """Run PRAGMA foreign_key_check and return any violations."""
        if not self.db_path.is_file():
            return []
        with self.get_connection(read_only=True) as conn:
            rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            return [dict(r) for r in rows]


@contextmanager
def get_db(db_path: str | Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Context manager yielding a configured SQLite connection."""
    db = Database(db_path)
    conn = db.get_connection(read_only=read_only)
    try:
        yield conn
        if not read_only:
            conn.commit()
    except Exception:
        if not read_only:
            conn.rollback()
        raise
    finally:
        conn.close()


def apply_migrations(
    conn: sqlite3.Connection,
    migrations: Sequence[tuple[int, str, str]],
) -> list[int]:
    """Apply ordered (version, name, sql_script) migrations idempotently."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied = {
        int(row[0])
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    newly_applied: list[int] = []
    now = datetime.now().isoformat()
    for version, name, sql_script in sorted(migrations, key=lambda m: m[0]):
        if version in applied:
            continue
        conn.executescript(sql_script)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, now),
        )
        newly_applied.append(version)
    conn.commit()
    return newly_applied


def backup_db(db_path: str | Path, dest_path: str | Path | None = None, *, max_backups: int = 7) -> Path:
    """Create an online backup of the given SQLite database."""
    return Database(db_path).backup(dest_path, max_backups=max_backups)


def check_integrity(db_path: str | Path) -> tuple[bool, str]:
    """Verify integrity of the given SQLite database."""
    return Database(db_path).integrity_check()
