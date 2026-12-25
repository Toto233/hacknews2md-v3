"""Read-only, idempotent migration of v2 operational governance tables into data/hn_v3.db."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path

from hn_publisher.storage.db import HNStore
from publisher_core.db import get_db

_HN_ITEM_ID_RE = re.compile(r"[?&]id=(\d+)")


def _extract_hn_item_id(discuss_url: str, news_url: str) -> int | None:
    for candidate in (discuss_url, news_url):
        if "news.ycombinator.com/item" in candidate:
            match = _HN_ITEM_ID_RE.search(candidate)
            if match:
                return int(match.group(1))
    return None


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


def migrate_v2_governance(v2_hn_db: Path, store: HNStore) -> dict[str, int]:
    """Migrate illegal_keywords, filtered_domains, and aggregated scraper_failures from v2 read-only."""
    src_path = Path(v2_hn_db)
    if not src_path.is_file():
        raise FileNotFoundError(f"v2 HackerNews database not found: {src_path}")

    store.init_schema()
    now = datetime.now().isoformat()

    keywords: list[tuple[str, str]] = []
    domains: list[tuple[str, str, str]] = []
    failure_source_rows = 0
    aggregated_failures: dict[str, dict[str, object]] = {}

    conn = _open_readonly(src_path)
    try:
        if _has_table(conn, "illegal_keywords"):
            for row in conn.execute("SELECT keyword, created_at FROM illegal_keywords").fetchall():
                kw = str(row["keyword"] or "").strip()
                if kw:
                    keywords.append((kw, str(row["created_at"] or now)))

        if _has_table(conn, "filtered_domains"):
            for row in conn.execute("SELECT domain, reason, created_at FROM filtered_domains").fetchall():
                dom = str(row["domain"] or "").strip().lower()
                if dom:
                    domains.append((dom, str(row["reason"] or "").strip(), str(row["created_at"] or now)))

        if _has_table(conn, "scraper_failures"):
            rows = conn.execute(
                """
                SELECT domain, sample_url, reason, fail_count, first_seen, last_seen
                FROM scraper_failures
                ORDER BY COALESCE(last_seen, first_seen, ''), id
                """
            ).fetchall()
            failure_source_rows = len(rows)
            for row in rows:
                dom = str(row["domain"] or "").strip().lower()
                if not dom:
                    continue
                cnt = int(row["fail_count"] if row["fail_count"] is not None else 1)
                first_seen = str(row["first_seen"] or now)
                last_seen = str(row["last_seen"] or first_seen)
                sample_url = str(row["sample_url"] or "")
                reason = str(row["reason"] or "anti_scraping")
                entry = aggregated_failures.get(dom)
                if entry is None:
                    aggregated_failures[dom] = {
                        "sample_url": sample_url,
                        "reason": reason,
                        "fail_count": max(1, cnt),
                        "first_seen": first_seen,
                        "last_seen": last_seen,
                    }
                else:
                    entry["fail_count"] = int(entry["fail_count"]) + max(1, cnt)
                    if first_seen < str(entry["first_seen"]):
                        entry["first_seen"] = first_seen
                    if last_seen >= str(entry["last_seen"]):
                        entry["last_seen"] = last_seen
                        if sample_url:
                            entry["sample_url"] = sample_url
                        if reason:
                            entry["reason"] = reason
    finally:
        conn.close()

    with get_db(store.db_path) as dst:
        if keywords:
            dst.executemany(
                "INSERT OR IGNORE INTO illegal_keywords (keyword, created_at) VALUES (?, ?)",
                keywords,
            )
        if domains:
            dst.executemany(
                """
                INSERT INTO filtered_domains (domain, reason, created_at) VALUES (?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    reason = excluded.reason,
                    created_at = COALESCE(NULLIF(excluded.created_at, ''), filtered_domains.created_at)
                """,
                domains,
            )
        if aggregated_failures:
            dst.executemany(
                """
                INSERT INTO scraper_failures (domain, sample_url, reason, fail_count, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    sample_url = COALESCE(NULLIF(excluded.sample_url, ''), scraper_failures.sample_url),
                    reason = COALESCE(NULLIF(excluded.reason, ''), scraper_failures.reason),
                    fail_count = CASE
                        WHEN excluded.fail_count > scraper_failures.fail_count THEN excluded.fail_count
                        ELSE scraper_failures.fail_count
                    END,
                    first_seen = MIN(scraper_failures.first_seen, excluded.first_seen),
                    last_seen = MAX(scraper_failures.last_seen, excluded.last_seen)
                """,
                [
                    (
                        dom,
                        str(e["sample_url"]),
                        str(e["reason"]),
                        int(e["fail_count"]),
                        str(e["first_seen"]),
                        str(e["last_seen"]),
                    )
                    for dom, e in sorted(aggregated_failures.items())
                ],
            )
        kw_total = int(dst.execute("SELECT COUNT(*) FROM illegal_keywords").fetchone()[0])
        dom_total = int(dst.execute("SELECT COUNT(*) FROM filtered_domains").fetchone()[0])
        fail_total = int(dst.execute("SELECT COUNT(*) FROM scraper_failures").fetchone()[0])

    return {
        "illegal_keywords": kw_total,
        "filtered_domains": dom_total,
        "scraper_failures_source_rows": failure_source_rows,
        "scraper_failures_domains": fail_total,
    }


def migrate_v2_history(v2_hn_db: Path, store: HNStore) -> dict[str, int]:
    """Migrate v2 news_history and active news rows into story_history read-only and idempotently."""
    src_path = Path(v2_hn_db)
    if not src_path.is_file():
        raise FileNotFoundError(f"v2 HackerNews database not found: {src_path}")

    store.init_schema()
    now = datetime.now().isoformat()
    source_rows = 0
    deduped: dict[str, tuple[int | None, str, str, str, str]] = {}

    conn = _open_readonly(src_path)
    try:
        for table in ("news_history", "news"):
            if not _has_table(conn, table):
                continue
            rows = conn.execute(
                f"SELECT title, news_url, discuss_url, created_at FROM {table}"
            ).fetchall()
            source_rows += len(rows)
            for row in rows:
                news_url = str(row["news_url"] or "").strip()
                if not news_url:
                    continue
                discuss_url = str(row["discuss_url"] or "").strip()
                title = str(row["title"] or "").strip()
                created_at = str(row["created_at"] or now)
                item_id = _extract_hn_item_id(discuss_url, news_url)
                existing = deduped.get(news_url)
                if existing is None:
                    deduped[news_url] = (item_id, news_url, discuss_url, title, created_at)
                else:
                    ex_id, _, ex_disc, ex_title, ex_created = existing
                    deduped[news_url] = (
                        ex_id if ex_id is not None else item_id,
                        news_url,
                        ex_disc or discuss_url,
                        ex_title or title,
                        ex_created or created_at,
                    )
    finally:
        conn.close()

    with get_db(store.db_path) as dst:
        before = int(dst.execute("SELECT COUNT(*) FROM story_history").fetchone()[0])
        if deduped:
            dst.executemany(
                """
                INSERT INTO story_history (hn_item_id, news_url, discuss_url, title, source, created_at)
                VALUES (?, ?, ?, ?, 'v2_migration', ?)
                ON CONFLICT(news_url) DO UPDATE SET
                    hn_item_id = COALESCE(story_history.hn_item_id, excluded.hn_item_id),
                    discuss_url = COALESCE(NULLIF(story_history.discuss_url, ''), excluded.discuss_url),
                    title = COALESCE(NULLIF(story_history.title, ''), excluded.title)
                """,
                list(deduped.values()),
            )
        after = int(dst.execute("SELECT COUNT(*) FROM story_history").fetchone()[0])

    return {
        "source_rows": source_rows,
        "inserted": max(0, after - before),
        "total": after,
    }
