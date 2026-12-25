"""Read-only, idempotent migration of v2 Product Hunt monthly data into data/ph_v3.db."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from ph_publisher.db import ProductStore
from publisher_core.db import get_db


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


def migrate_v2_producthunt(v2_ph_db: Path, store: ProductStore) -> dict[str, int]:
    """Copy monthly_runs (preserving known wechat_media_id) and products from v2 read-only."""
    src_path = Path(v2_ph_db)
    if not src_path.is_file():
        raise FileNotFoundError(f"v2 Product Hunt database not found: {src_path}")

    store.init_schema()
    now = datetime.now().isoformat()

    run_rows: list[tuple[object, ...]] = []
    prod_rows: list[tuple[object, ...]] = []

    conn = _open_readonly(src_path)
    try:
        if _has_table(conn, "monthly_runs"):
            for row in conn.execute(
                """
                SELECT year, month, status, headline, markdown_file, html_file,
                       cover_image, wechat_media_id, receipt_file, updated_at
                FROM monthly_runs
                """
            ).fetchall():
                run_rows.append(
                    (
                        int(row["year"]),
                        int(row["month"]),
                        str(row["status"] or "FETCHED"),
                        str(row["headline"] or ""),
                        str(row["markdown_file"] or ""),
                        str(row["html_file"] or ""),
                        str(row["cover_image"] or ""),
                        str(row["wechat_media_id"]) if row["wechat_media_id"] is not None else None,
                        str(row["receipt_file"] or ""),
                        str(row["updated_at"] or now),
                    )
                )

        if _has_table(conn, "products"):
            for row in conn.execute(
                """
                SELECT year, month, rank, name, tagline, producthunt_url,
                       official_url, votes, thumbnail_url
                FROM products
                """
            ).fetchall():
                prod_rows.append(
                    (
                        int(row["year"]),
                        int(row["month"]),
                        int(row["rank"]),
                        str(row["name"] or ""),
                        str(row["tagline"] or ""),
                        str(row["producthunt_url"] or ""),
                        str(row["official_url"] or ""),
                        int(row["votes"] or 0),
                        str(row["thumbnail_url"] or ""),
                    )
                )
    finally:
        conn.close()

    with get_db(store.db_path) as dst:
        if run_rows:
            dst.executemany(
                """
                INSERT INTO monthly_runs
                    (year, month, status, headline, markdown_file, html_file,
                     cover_file, wechat_media_id, receipt_file, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(year, month) DO NOTHING
                """,
                run_rows,
            )
        if prod_rows:
            dst.executemany(
                """
                INSERT OR IGNORE INTO products
                    (year, month, rank, name, tagline, producthunt_url, official_url, votes, logo_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                prod_rows,
            )
        runs_total = int(dst.execute("SELECT COUNT(*) FROM monthly_runs").fetchone()[0])
        prods_total = int(dst.execute("SELECT COUNT(*) FROM products").fetchone()[0])

    return {
        "monthly_runs_source_rows": len(run_rows),
        "monthly_runs_total": runs_total,
        "products_source_rows": len(prod_rows),
        "products_total": prods_total,
    }
