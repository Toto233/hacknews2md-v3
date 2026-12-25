"""Clean-slate normalized v3 SQLite store (data/hn_v3.db).

Eliminates v2's flat largest_image/image_2/image_3/screenshot columns,
eliminates duplicated WeChat cache tables, and makes stage_receipts the
single source of truth (no stages vs receipts drift).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from hn_publisher.models import AssetKind, RunRecord, Stage, StageReceipt, Story, StoryAsset
from publisher_core.db import Database, apply_migrations, get_db

HN_MIGRATIONS: tuple[tuple[int, str, str], ...] = (
    (
        1,
        "initial_hn_v3_schema",
        """
        CREATE TABLE IF NOT EXISTS runs (
            period TEXT PRIMARY KEY,
            run_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'IDLE',
            requested_targets_json TEXT NOT NULL DEFAULT '["wechat"]',
            completed_targets_json TEXT NOT NULL DEFAULT '[]',
            audit_report_json TEXT,
            audit_exemption_json TEXT,
            remote_readback_json TEXT,
            manual_astro_json TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS stories (
            id INTEGER PRIMARY KEY,
            period TEXT NOT NULL,
            rank INTEGER NOT NULL,
            title TEXT NOT NULL,
            news_url TEXT NOT NULL DEFAULT '',
            discuss_url TEXT NOT NULL DEFAULT '',
            title_chs TEXT NOT NULL DEFAULT '',
            article_content TEXT NOT NULL DEFAULT '',
            discussion_content TEXT NOT NULL DEFAULT '',
            content_summary TEXT NOT NULL DEFAULT '',
            discuss_summary TEXT NOT NULL DEFAULT '',
            content_source_type TEXT NOT NULL DEFAULT 'empty',
            content_source_url TEXT NOT NULL DEFAULT '',
            content_source_doi TEXT NOT NULL DEFAULT '',
            discuss_summary_source_type TEXT NOT NULL DEFAULT '',
            discuss_summary_source_url TEXT NOT NULL DEFAULT '',
            discussion_archive_file TEXT NOT NULL DEFAULT '',
            skipped INTEGER NOT NULL DEFAULT 0,
            skip_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_stories_period ON stories(period, rank);

        CREATE TABLE IF NOT EXISTS story_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            story_id INTEGER NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('github_preview', 'image', 'screenshot')),
            position INTEGER NOT NULL DEFAULT 0,
            path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            source_url TEXT NOT NULL DEFAULT '',
            width INTEGER,
            height INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE(story_id, sha256)
        );
        CREATE INDEX IF NOT EXISTS idx_story_assets_story ON story_assets(story_id, kind, position);

        CREATE TABLE IF NOT EXISTS stage_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL REFERENCES runs(period) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            attempt INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            success INTEGER NOT NULL,
            input_summary_json TEXT NOT NULL DEFAULT '{}',
            output_summary_json TEXT NOT NULL DEFAULT '{}',
            error TEXT,
            artifacts_json TEXT NOT NULL DEFAULT '[]',
            UNIQUE(period, run_id, stage, attempt)
        );
        CREATE INDEX IF NOT EXISTS idx_stage_receipts_lookup ON stage_receipts(period, stage, attempt);

        CREATE TABLE IF NOT EXISTS keyword_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL REFERENCES runs(period) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            keyword TEXT NOT NULL,
            sentence TEXT NOT NULL,
            classification TEXT NOT NULL CHECK(classification IN ('positive', 'neutral', 'negative')),
            decision TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            UNIQUE(period, keyword, sentence)
        );

        CREATE TABLE IF NOT EXISTS screenshot_waivers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL REFERENCES runs(period) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            story_id INTEGER NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
            news_url TEXT NOT NULL,
            reason TEXT NOT NULL,
            approved_by TEXT NOT NULL,
            policy TEXT NOT NULL DEFAULT '',
            failure_kind TEXT NOT NULL DEFAULT '',
            evidence_path TEXT,
            recorded_at TEXT NOT NULL,
            UNIQUE(period, run_id, story_id)
        );

        CREATE TABLE IF NOT EXISTS filtered_domains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL UNIQUE,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS illegal_keywords (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS scraper_failures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            domain TEXT NOT NULL UNIQUE,
            sample_url TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT 'anti_scraping',
            fail_count INTEGER NOT NULL DEFAULT 1,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        "add_story_history_table",
        """
        CREATE TABLE IF NOT EXISTS story_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hn_item_id INTEGER,
            news_url TEXT NOT NULL UNIQUE,
            discuss_url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'v2_migration',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_story_history_item_id ON story_history(hn_item_id);
        """,
    ),
)


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def compute_file_sha256(path: Path) -> str:
    """Return SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class HNStore:
    """Repository facade over data/hn_v3.db."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def init_schema(self) -> list[int]:
        """Create or migrate the v3 Hacker News database schema."""
        with get_db(self.db_path) as conn:
            return apply_migrations(conn, HN_MIGRATIONS)

    def integrity_check(self) -> tuple[bool, str]:
        """Run SQLite integrity check."""
        return Database(self.db_path).integrity_check()

    def foreign_key_check(self) -> list[dict[str, object]]:
        """Run SQLite foreign key check."""
        return Database(self.db_path).foreign_key_check()

    def backup(self, dest_path: str | Path | None = None, *, max_backups: int = 7) -> Path:
        """Create an online backup of data/hn_v3.db."""
        return Database(self.db_path).backup(dest_path, max_backups=max_backups)

    # ── Runs ────────────────────────────────────────────────────────

    def get_or_create_run(self, period: str, *, run_id: str | None = None) -> RunRecord:
        """Load an existing run for *period* or create a fresh IDLE record."""
        import uuid

        now = datetime.now().isoformat()
        with get_db(self.db_path) as conn:
            row = conn.execute("SELECT * FROM runs WHERE period = ?", (period,)).fetchone()
            if row is not None:
                return self._row_to_run(row)
            new_id = run_id or uuid.uuid4().hex
            conn.execute(
                """
                INSERT INTO runs (period, run_id, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (period, new_id, Stage.IDLE.value, now, now),
            )
            created = conn.execute("SELECT * FROM runs WHERE period = ?", (period,)).fetchone()
            return self._row_to_run(created)

    def update_run(self, run: RunRecord) -> None:
        """Persist updated fields on an existing run record."""
        now = datetime.now().isoformat()
        run.updated_at = now
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                UPDATE runs SET
                    status = ?,
                    requested_targets_json = ?,
                    completed_targets_json = ?,
                    audit_report_json = ?,
                    audit_exemption_json = ?,
                    remote_readback_json = ?,
                    manual_astro_json = ?,
                    error = ?,
                    updated_at = ?
                WHERE period = ?
                """,
                (
                    run.status,
                    _json_dumps(run.requested_targets),
                    _json_dumps(run.completed_targets),
                    _json_dumps(run.audit_report) if run.audit_report is not None else None,
                    _json_dumps(run.audit_exemption) if run.audit_exemption is not None else None,
                    _json_dumps(run.remote_readback) if run.remote_readback is not None else None,
                    _json_dumps(run.manual_astro) if run.manual_astro is not None else None,
                    run.error,
                    now,
                    run.period,
                ),
            )

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            period=str(row["period"]),
            run_id=str(row["run_id"]),
            status=str(row["status"]),
            requested_targets=list(_json_loads(row["requested_targets_json"], ["wechat"])),
            completed_targets=list(_json_loads(row["completed_targets_json"], [])),
            audit_report=_json_loads(row["audit_report_json"], None),
            audit_exemption=_json_loads(row["audit_exemption_json"], None),
            remote_readback=_json_loads(row["remote_readback_json"], None),
            manual_astro=_json_loads(row["manual_astro_json"], None),
            error=row["error"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    # ── Stories & Assets ────────────────────────────────────────────

    def upsert_story(self, story: Story) -> None:
        """Insert or update a story row keyed by primary id."""
        now = datetime.now().isoformat()
        created = story.created_at or now
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO stories (
                    id, period, rank, title, news_url, discuss_url, title_chs,
                    article_content, discussion_content, content_summary, discuss_summary,
                    content_source_type, content_source_url, content_source_doi,
                    discuss_summary_source_type, discuss_summary_source_url,
                    discussion_archive_file, skipped, skip_reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    period = excluded.period,
                    rank = excluded.rank,
                    title = excluded.title,
                    news_url = excluded.news_url,
                    discuss_url = excluded.discuss_url,
                    title_chs = excluded.title_chs,
                    article_content = excluded.article_content,
                    discussion_content = excluded.discussion_content,
                    content_summary = excluded.content_summary,
                    discuss_summary = excluded.discuss_summary,
                    content_source_type = excluded.content_source_type,
                    content_source_url = excluded.content_source_url,
                    content_source_doi = excluded.content_source_doi,
                    discuss_summary_source_type = excluded.discuss_summary_source_type,
                    discuss_summary_source_url = excluded.discuss_summary_source_url,
                    discussion_archive_file = excluded.discussion_archive_file,
                    skipped = excluded.skipped,
                    skip_reason = excluded.skip_reason,
                    updated_at = excluded.updated_at
                """,
                (
                    story.id,
                    story.period,
                    story.rank,
                    story.title,
                    story.news_url,
                    story.discuss_url,
                    story.title_chs,
                    story.article_content,
                    story.discussion_content,
                    story.content_summary,
                    story.discuss_summary,
                    story.content_source_type,
                    story.content_source_url,
                    story.content_source_doi,
                    story.discuss_summary_source_type,
                    story.discuss_summary_source_url,
                    story.discussion_archive_file,
                    1 if story.skipped else 0,
                    story.skip_reason,
                    created,
                    now,
                ),
            )

    def get_story(self, story_id: int) -> Story | None:
        """Load one story and its normalized assets."""
        with get_db(self.db_path) as conn:
            row = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
            if row is None:
                return None
            assets = self._load_assets(conn, story_id)
            return self._row_to_story(row, assets)

    def list_stories(self, period: str, *, include_skipped: bool = False) -> list[Story]:
        """List stories for *period* ordered by rank, including normalized assets."""
        query = "SELECT * FROM stories WHERE period = ?"
        if not include_skipped:
            query += " AND skipped = 0"
        query += " ORDER BY rank, id"
        with get_db(self.db_path) as conn:
            rows = conn.execute(query, (period,)).fetchall()
            return [self._row_to_story(r, self._load_assets(conn, int(r["id"]))) for r in rows]

    def seen_story_ids(self, *, exclude_period: str | None = None) -> set[int]:
        """Return previously fetched story IDs from stories and story_history."""
        with get_db(self.db_path) as conn:
            excluded: set[int] = set()
            if exclude_period:
                story_rows = conn.execute(
                    "SELECT id FROM stories WHERE period != ?", (exclude_period,)
                ).fetchall()
                excluded = {
                    int(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM stories WHERE period = ?", (exclude_period,)
                    ).fetchall()
                }
            else:
                story_rows = conn.execute("SELECT id FROM stories").fetchall()
            hist_rows = conn.execute(
                "SELECT hn_item_id FROM story_history WHERE hn_item_id IS NOT NULL"
            ).fetchall()
            seen = {int(r["id"]) for r in story_rows} | {int(r["hn_item_id"]) for r in hist_rows}
            return seen - excluded

    def seen_story_urls(self, *, exclude_period: str | None = None) -> set[str]:
        """Return previously fetched story URLs from stories and story_history."""
        with get_db(self.db_path) as conn:
            excluded: set[str] = set()
            if exclude_period:
                story_rows = conn.execute(
                    "SELECT news_url FROM stories WHERE period != ? AND news_url != ''",
                    (exclude_period,),
                ).fetchall()
                excluded = {
                    str(r["news_url"]).strip()
                    for r in conn.execute(
                        "SELECT news_url FROM stories WHERE period = ? AND news_url != ''",
                        (exclude_period,),
                    ).fetchall()
                    if str(r["news_url"]).strip()
                }
            else:
                story_rows = conn.execute(
                    "SELECT news_url FROM stories WHERE news_url != ''"
                ).fetchall()
            hist_rows = conn.execute(
                "SELECT news_url FROM story_history WHERE news_url != ''"
            ).fetchall()
            seen = {
                str(r["news_url"]).strip() for r in story_rows if str(r["news_url"]).strip()
            } | {
                str(r["news_url"]).strip() for r in hist_rows if str(r["news_url"]).strip()
            }
            return seen - excluded

    def add_asset(
        self,
        story_id: int,
        kind: AssetKind,
        path: str | Path,
        *,
        position: int = 0,
        sha256: str | None = None,
        source_url: str = "",
        width: int | None = None,
        height: int | None = None,
    ) -> bool:
        """Insert a deduplicated asset row; returns False when sha256 already exists for this story."""
        asset_path = Path(path)
        digest = sha256 or (
            compute_file_sha256(asset_path)
            if asset_path.is_file()
            else hashlib.sha256(str(asset_path).encode("utf-8")).hexdigest()
        )
        now = datetime.now().isoformat()
        with get_db(self.db_path) as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO story_assets
                        (story_id, kind, position, path, sha256, source_url, width, height, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (story_id, kind.value, position, str(asset_path), digest, source_url, width, height, now),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def replace_screenshot(self, story_id: int, path: str | Path | None, *, source_url: str = "") -> None:
        """Replace or clear a story's screenshot asset atomically."""
        with get_db(self.db_path) as conn:
            conn.execute(
                "DELETE FROM story_assets WHERE story_id = ? AND kind = ?",
                (story_id, AssetKind.SCREENSHOT.value),
            )
            if path is not None:
                asset_path = Path(path)
                digest = (
                    compute_file_sha256(asset_path)
                    if asset_path.is_file()
                    else hashlib.sha256(str(asset_path).encode("utf-8")).hexdigest()
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO story_assets
                        (story_id, kind, position, path, sha256, source_url, created_at)
                    VALUES (?, ?, 0, ?, ?, ?, ?)
                    """,
                    (
                        story_id,
                        AssetKind.SCREENSHOT.value,
                        str(asset_path),
                        digest,
                        source_url,
                        datetime.now().isoformat(),
                    ),
                )

    def list_assets(self, story_id: int) -> list[StoryAsset]:
        """Return all assets for a story ordered by kind and position."""
        with get_db(self.db_path) as conn:
            return self._load_assets(conn, story_id)

    @staticmethod
    def _load_assets(conn: sqlite3.Connection, story_id: int) -> list[StoryAsset]:
        rows = conn.execute(
            "SELECT * FROM story_assets WHERE story_id = ? ORDER BY kind, position, id",
            (story_id,),
        ).fetchall()
        return [
            StoryAsset(
                id=int(r["id"]),
                story_id=int(r["story_id"]),
                kind=AssetKind(str(r["kind"])),
                position=int(r["position"]),
                path=str(r["path"]),
                sha256=str(r["sha256"]),
                source_url=str(r["source_url"]),
                width=r["width"],
                height=r["height"],
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_story(row: sqlite3.Row, assets: list[StoryAsset]) -> Story:
        return Story(
            id=int(row["id"]),
            period=str(row["period"]),
            rank=int(row["rank"]),
            title=str(row["title"]),
            news_url=str(row["news_url"]),
            discuss_url=str(row["discuss_url"]),
            title_chs=str(row["title_chs"]),
            article_content=str(row["article_content"]),
            discussion_content=str(row["discussion_content"]),
            content_summary=str(row["content_summary"]),
            discuss_summary=str(row["discuss_summary"]),
            content_source_type=str(row["content_source_type"]),
            content_source_url=str(row["content_source_url"]),
            content_source_doi=str(row["content_source_doi"]),
            discuss_summary_source_type=str(row["discuss_summary_source_type"]),
            discuss_summary_source_url=str(row["discuss_summary_source_url"]),
            discussion_archive_file=str(row["discussion_archive_file"]),
            skipped=bool(row["skipped"]),
            skip_reason=str(row["skip_reason"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            assets=assets,
        )

    def restart_period(self, period: str, new_stories: list[Story]) -> Path:
        """Back up DB and transactionally replace only *period*'s stories while keeping history & receipts."""
        backup_path = self.backup()
        now = datetime.now().isoformat()
        with get_db(self.db_path) as conn:
            conn.execute("DELETE FROM stories WHERE period = ?", (period,))
            for s in new_stories:
                conn.execute(
                    """
                    INSERT INTO stories (
                        id, period, rank, title, news_url, discuss_url,
                        content_source_type, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        s.id,
                        period,
                        s.rank,
                        s.title,
                        s.news_url,
                        s.discuss_url,
                        s.content_source_type,
                        s.created_at or now,
                        now,
                    ),
                )
        return backup_path

    # ── Stage Receipts (Single Source of Truth) ─────────────────────

    def record_receipt(
        self,
        period: str,
        run_id: str,
        stage: str,
        *,
        started_at: str,
        finished_at: str,
        success: bool,
        input_summary: dict[str, Any] | None = None,
        output_summary: dict[str, Any] | None = None,
        error: str | None = None,
        artifacts: list[str] | None = None,
    ) -> StageReceipt:
        """Append an immutable stage receipt row with sequential attempt number."""
        with get_db(self.db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS m FROM stage_receipts WHERE period = ? AND run_id = ? AND stage = ?",
                (period, run_id, stage),
            ).fetchone()
            attempt = int(row["m"]) + 1 if row else 1
            conn.execute(
                """
                INSERT INTO stage_receipts (
                    period, run_id, stage, attempt, started_at, finished_at,
                    success, input_summary_json, output_summary_json, error, artifacts_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    period,
                    run_id,
                    stage,
                    attempt,
                    started_at,
                    finished_at,
                    1 if success else 0,
                    _json_dumps(input_summary or {}),
                    _json_dumps(output_summary or {}),
                    error,
                    _json_dumps(artifacts or []),
                ),
            )
        return StageReceipt(
            period=period,
            run_id=run_id,
            stage=stage,
            attempt=attempt,
            started_at=started_at,
            finished_at=finished_at,
            success=success,
            input_summary=dict(input_summary or {}),
            output_summary=dict(output_summary or {}),
            error=error,
            artifacts=list(artifacts or []),
        )

    def list_receipts(self, period: str, *, stage: str | None = None) -> list[StageReceipt]:
        """Return ordered receipts for *period* (optionally filtered by *stage*)."""
        with get_db(self.db_path) as conn:
            if stage:
                rows = conn.execute(
                    "SELECT * FROM stage_receipts WHERE period = ? AND stage = ? ORDER BY attempt, id",
                    (period, stage),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM stage_receipts WHERE period = ? ORDER BY id",
                    (period,),
                ).fetchall()
            return [self._row_to_receipt(r) for r in rows]

    def latest_receipt(self, period: str, stage: str) -> StageReceipt | None:
        """Return the most recent receipt for (*period*, *stage*)."""
        receipts = self.list_receipts(period, stage=stage)
        return receipts[-1] if receipts else None

    @staticmethod
    def _row_to_receipt(row: sqlite3.Row) -> StageReceipt:
        return StageReceipt(
            period=str(row["period"]),
            run_id=str(row["run_id"]),
            stage=str(row["stage"]),
            attempt=int(row["attempt"]),
            started_at=str(row["started_at"]),
            finished_at=str(row["finished_at"]),
            success=bool(row["success"]),
            input_summary=dict(_json_loads(row["input_summary_json"], {})),
            output_summary=dict(_json_loads(row["output_summary_json"], {})),
            error=row["error"],
            artifacts=list(_json_loads(row["artifacts_json"], [])),
        )

    # ── Editorial Governance Tables ─────────────────────────────────

    def record_keyword_decision(
        self,
        period: str,
        run_id: str,
        keyword: str,
        sentence: str,
        classification: str,
        decision: str,
    ) -> None:
        """Upsert a contextual keyword review decision."""
        if classification not in {"positive", "neutral", "negative"}:
            raise ValueError(f"Invalid classification: {classification}")
        now = datetime.now().isoformat()
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO keyword_decisions (period, run_id, keyword, sentence, classification, decision, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(period, keyword, sentence) DO UPDATE SET
                    run_id = excluded.run_id,
                    classification = excluded.classification,
                    decision = excluded.decision,
                    recorded_at = excluded.recorded_at
                """,
                (period, run_id, keyword.strip(), sentence.strip(), classification, decision.strip(), now),
            )

    def list_keyword_decisions(self, period: str) -> list[dict[str, Any]]:
        """Return all keyword review decisions for *period*."""
        with get_db(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM keyword_decisions WHERE period = ? ORDER BY id", (period,)
            ).fetchall()
            return [dict(r) for r in rows]

    def record_screenshot_waiver(
        self,
        period: str,
        run_id: str,
        story_id: int,
        news_url: str,
        reason: str,
        approved_by: str,
        *,
        policy: str = "",
        failure_kind: str = "",
        evidence_path: str | None = None,
    ) -> None:
        """Persist a scoped screenshot waiver/omission."""
        now = datetime.now().isoformat()
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO screenshot_waivers
                    (period, run_id, story_id, news_url, reason, approved_by, policy, failure_kind, evidence_path, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(period, run_id, story_id) DO UPDATE SET
                    news_url = excluded.news_url,
                    reason = excluded.reason,
                    approved_by = excluded.approved_by,
                    policy = excluded.policy,
                    failure_kind = excluded.failure_kind,
                    evidence_path = excluded.evidence_path,
                    recorded_at = excluded.recorded_at
                """,
                (period, run_id, story_id, news_url, reason.strip(), approved_by, policy, failure_kind, evidence_path, now),
            )

    def clear_screenshot_waiver(self, period: str, run_id: str, story_id: int) -> None:
        """Remove a waiver once a verified screenshot of the same URL is restored."""
        with get_db(self.db_path) as conn:
            conn.execute(
                "DELETE FROM screenshot_waivers WHERE period = ? AND run_id = ? AND story_id = ?",
                (period, run_id, story_id),
            )

    def list_screenshot_waivers(self, period: str, *, run_id: str | None = None) -> list[dict[str, Any]]:
        """List screenshot waivers for *period*."""
        with get_db(self.db_path) as conn:
            if run_id:
                rows = conn.execute(
                    "SELECT * FROM screenshot_waivers WHERE period = ? AND run_id = ? ORDER BY story_id",
                    (period, run_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM screenshot_waivers WHERE period = ? ORDER BY story_id",
                    (period,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_illegal_keywords(self) -> list[str]:
        """Return configured review keywords."""
        with get_db(self.db_path) as conn:
            rows = conn.execute("SELECT keyword FROM illegal_keywords ORDER BY keyword").fetchall()
            return [str(r["keyword"]) for r in rows]

    def add_illegal_keyword(self, keyword: str) -> None:
        """Insert a review keyword idempotently."""
        with get_db(self.db_path) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO illegal_keywords (keyword, created_at) VALUES (?, ?)",
                (keyword.strip(), datetime.now().isoformat()),
            )

    def add_filtered_domain(self, domain: str, reason: str = "") -> None:
        """Add or update a filtered domain."""
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO filtered_domains (domain, reason, created_at) VALUES (?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET reason = excluded.reason
                """,
                (domain.strip().lower(), reason.strip(), datetime.now().isoformat()),
            )

    def list_filtered_domains(self) -> set[str]:
        """Return lowercased filtered domain names."""
        with get_db(self.db_path) as conn:
            rows = conn.execute("SELECT domain FROM filtered_domains").fetchall()
            return {str(r["domain"]).lower() for r in rows}

    def record_scraper_failure(self, domain: str, sample_url: str, reason: str = "anti_scraping") -> None:
        """Increment failure count for a domain."""
        now = datetime.now().isoformat()
        with get_db(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO scraper_failures (domain, sample_url, reason, fail_count, first_seen, last_seen)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    sample_url = excluded.sample_url,
                    reason = excluded.reason,
                    fail_count = fail_count + 1,
                    last_seen = excluded.last_seen
                """,
                (domain.lower(), sample_url, reason, now, now),
            )
