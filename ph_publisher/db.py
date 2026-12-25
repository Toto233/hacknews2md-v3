"""Clean-slate Product Hunt SQLite store (data/ph_v3.db — ZERO WeChat tables)."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from ph_publisher.models import MonthlyRun, Product
from publisher_core.db import Database, apply_migrations, get_db

PH_MIGRATIONS: tuple[tuple[int, str, str], ...] = (
    (
        1,
        "initial_ph_v3_schema",
        """
        CREATE TABLE IF NOT EXISTS monthly_runs (
            year INTEGER NOT NULL,
            month INTEGER NOT NULL,
            status TEXT NOT NULL,
            headline TEXT NOT NULL DEFAULT '',
            markdown_file TEXT NOT NULL DEFAULT '',
            html_file TEXT NOT NULL DEFAULT '',
            cover_file TEXT NOT NULL DEFAULT '',
            wechat_media_id TEXT,
            receipt_file TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (year, month)
        );

        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year INTEGER NOT NULL,
            month INTEGER NOT NULL,
            rank INTEGER NOT NULL,
            name TEXT NOT NULL,
            tagline TEXT NOT NULL DEFAULT '',
            producthunt_url TEXT NOT NULL,
            official_url TEXT NOT NULL DEFAULT '',
            votes INTEGER NOT NULL DEFAULT 0,
            logo_url TEXT NOT NULL DEFAULT '',
            UNIQUE(year, month, rank)
        );
        CREATE INDEX IF NOT EXISTS idx_products_period ON products(year, month, rank);
        """,
    ),
)


class ProductStore:
    """Repository facade over data/ph_v3.db with atomic rank-keyed month replacement."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def init_schema(self) -> list[int]:
        """Initialize or migrate Product Hunt schema."""
        with get_db(self.db_path) as conn:
            return apply_migrations(conn, PH_MIGRATIONS)

    def integrity_check(self) -> tuple[bool, str]:
        """Check SQLite database integrity."""
        return Database(self.db_path).integrity_check()

    def replace_month_products(self, year: int, month: int, products: list[Product]) -> None:
        """Atomically replace a month's ranked products after verifying contiguous unique ranks."""
        ranks = [p.rank for p in products]
        if not products or sorted(ranks) != list(range(1, len(products) + 1)):
            raise ValueError("Products must have contiguous unique ranks starting at 1")
        with get_db(self.db_path) as conn:
            conn.execute("DELETE FROM products WHERE year = ? AND month = ?", (year, month))
            conn.executemany(
                """
                INSERT INTO products
                    (year, month, rank, name, tagline, producthunt_url, official_url, votes, logo_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        year,
                        month,
                        p.rank,
                        p.name,
                        p.tagline,
                        p.producthunt_url,
                        p.official_url,
                        p.votes,
                        p.logo_url,
                    )
                    for p in products
                ],
            )

    def list_products(self, year: int, month: int) -> list[Product]:
        """Return ranked products for (*year*, *month*)."""
        with get_db(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM products WHERE year = ? AND month = ? ORDER BY rank",
                (year, month),
            ).fetchall()
            return [
                Product(
                    year=int(r["year"]),
                    month=int(r["month"]),
                    rank=int(r["rank"]),
                    name=str(r["name"]),
                    tagline=str(r["tagline"]),
                    producthunt_url=str(r["producthunt_url"]),
                    official_url=str(r["official_url"]),
                    votes=int(r["votes"]),
                    logo_url=str(r["logo_url"]),
                )
                for r in rows
            ]

    def upsert_monthly_run(
        self,
        year: int,
        month: int,
        status: str,
        *,
        headline: str | None = None,
        markdown_file: str | None = None,
        html_file: str | None = None,
        cover_file: str | None = None,
        wechat_media_id: str | None = None,
        receipt_file: str | None = None,
    ) -> MonthlyRun:
        """Upsert monthly run state while preserving existing fields when omitted."""
        now = datetime.now().isoformat()
        existing = self.get_monthly_run(year, month)
        rec = MonthlyRun(
            year=year,
            month=month,
            status=status,
            headline=headline if headline is not None else (existing.headline if existing else ""),
            markdown_file=markdown_file if markdown_file is not None else (existing.markdown_file if existing else ""),
            html_file=html_file if html_file is not None else (existing.html_file if existing else ""),
            cover_file=cover_file if cover_file is not None else (existing.cover_file if existing else ""),
            wechat_media_id=wechat_media_id if wechat_media_id is not None else (existing.wechat_media_id if existing else None),
            receipt_file=receipt_file if receipt_file is not None else (existing.receipt_file if existing else ""),
            updated_at=now,
        )
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO monthly_runs
                    (year, month, status, headline, markdown_file, html_file, cover_file, wechat_media_id, receipt_file, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(year, month) DO UPDATE SET
                    status = excluded.status,
                    headline = excluded.headline,
                    markdown_file = excluded.markdown_file,
                    html_file = excluded.html_file,
                    cover_file = excluded.cover_file,
                    wechat_media_id = excluded.wechat_media_id,
                    receipt_file = excluded.receipt_file,
                    updated_at = excluded.updated_at
                """,
                (
                    rec.year,
                    rec.month,
                    rec.status,
                    rec.headline,
                    rec.markdown_file,
                    rec.html_file,
                    rec.cover_file,
                    rec.wechat_media_id,
                    rec.receipt_file,
                    rec.updated_at,
                ),
            )
        return rec

    def get_monthly_run(self, year: int, month: int) -> MonthlyRun | None:
        """Load one monthly run row if present."""
        with get_db(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM monthly_runs WHERE year = ? AND month = ?",
                (year, month),
            ).fetchone()
            return self._row_to_run(row) if row is not None else None

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> MonthlyRun:
        return MonthlyRun(
            year=int(row["year"]),
            month=int(row["month"]),
            status=str(row["status"]),
            headline=str(row["headline"]),
            markdown_file=str(row["markdown_file"]),
            html_file=str(row["html_file"]),
            cover_file=str(row["cover_file"]),
            wechat_media_id=row["wechat_media_id"],
            receipt_file=str(row["receipt_file"]),
            updated_at=str(row["updated_at"]),
        )
