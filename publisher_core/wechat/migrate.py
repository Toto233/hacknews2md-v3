"""Read-only, idempotent migration helpers for shared WeChat cache DB and local configs."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from publisher_core.db import get_db
from publisher_core.wechat.token import init_wechat_cache

CONFIG_FILENAMES: tuple[str, ...] = (
    "config.json",
    "config.json.example",
    "deployment.local.json",
    "deployment.example.json",
)


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def migrate_wechat_cache_from_sqlite(
    source_dbs: Sequence[Path],
    target_cache_db: Path,
) -> dict[str, int]:
    """Merge access_tokens (latest expires_at per appid) and image_uploads from read-only v2 DBs.

    Never logs or returns secret values (appid/access_token); returns counts only.
    """
    init_wechat_cache(target_cache_db)

    best_tokens: dict[str, tuple[str, str, str, int]] = {}
    with get_db(target_cache_db, read_only=True) as existing_conn:
        for row in existing_conn.execute(
            "SELECT appid, access_token, created_at, expires_at, expires_in FROM access_tokens"
        ).fetchall():
            appid = str(row["appid"])
            best_tokens[appid] = (
                str(row["access_token"]),
                str(row["created_at"]),
                str(row["expires_at"]),
                int(row["expires_in"]),
            )

    sources_read = 0
    upload_rows: list[tuple[str, str, str, int, str, str, str | None, str, str, str]] = []
    now = datetime.now().isoformat()

    for src_path in source_dbs:
        p = Path(src_path)
        if not p.is_file():
            continue
        sources_read += 1
        conn = _open_readonly(p)
        try:
            if _has_table(conn, "access_tokens"):
                for row in conn.execute(
                    "SELECT appid, access_token, created_at, expires_at, expires_in FROM access_tokens"
                ).fetchall():
                    appid = str(row["appid"] or "").strip()
                    token = str(row["access_token"] or "")
                    if not appid or not token:
                        continue
                    expires_at = str(row["expires_at"] or "")
                    prev = best_tokens.get(appid)
                    if prev is None or expires_at > prev[2]:
                        best_tokens[appid] = (
                            token,
                            str(row["created_at"] or now),
                            expires_at,
                            int(row["expires_in"] or 7200),
                        )

            if _has_table(conn, "image_uploads"):
                for row in conn.execute(
                    """
                    SELECT file_path, file_name, file_md5, file_size, upload_date,
                           upload_type, media_id, media_url, appid, created_at
                    FROM image_uploads
                    """
                ).fetchall():
                    file_md5 = str(row["file_md5"] or "").strip()
                    media_url = str(row["media_url"] or "")
                    appid = str(row["appid"] or "").strip()
                    if not file_md5 or not appid:
                        continue
                    upload_rows.append(
                        (
                            str(row["file_path"] or ""),
                            str(row["file_name"] or ""),
                            file_md5,
                            int(row["file_size"] or 0),
                            str(row["upload_date"] or ""),
                            str(row["upload_type"] or ""),
                            str(row["media_id"]) if row["media_id"] is not None else None,
                            media_url,
                            appid,
                            str(row["created_at"] or now),
                        )
                    )
        finally:
            conn.close()

    with get_db(target_cache_db) as dst:
        for appid, (token, created_at, expires_at, expires_in) in best_tokens.items():
            dst.execute(
                """
                INSERT INTO access_tokens (appid, access_token, created_at, expires_at, expires_in)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(appid) DO UPDATE SET
                    access_token = excluded.access_token,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at,
                    expires_in = excluded.expires_in
                """,
                (appid, token, created_at, expires_at, expires_in),
            )

        before_uploads = int(dst.execute("SELECT COUNT(*) FROM image_uploads").fetchone()[0])
        if upload_rows:
            dst.executemany(
                """
                INSERT OR IGNORE INTO image_uploads
                    (file_path, file_name, file_md5, file_size, upload_date,
                     upload_type, media_id, media_url, appid, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                upload_rows,
            )
        after_uploads = int(dst.execute("SELECT COUNT(*) FROM image_uploads").fetchone()[0])
        total_tokens = int(dst.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0])

    return {
        "source_dbs_read": sources_read,
        "access_tokens_total": total_tokens,
        "image_uploads_source_rows": len(upload_rows),
        "image_uploads_inserted": after_uploads - before_uploads,
        "image_uploads_total": after_uploads,
    }


def copy_local_configs(
    source_root: Path,
    target_root: Path,
    *,
    overwrite: bool = False,
) -> dict[str, str]:
    """Copy ignored local config files without reading or logging their contents."""
    src_cfg = Path(source_root) / "config"
    dst_cfg = Path(target_root) / "config"
    results: dict[str, str] = {}

    for filename in CONFIG_FILENAMES:
        src = src_cfg / filename
        dst = dst_cfg / filename
        if not src.is_file():
            results[filename] = "missing"
            continue
        if dst.exists() and not overwrite:
            results[filename] = "skipped_exists"
            continue
        dst_cfg.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        results[filename] = "copied"
    return results
