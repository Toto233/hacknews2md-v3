"""Offline tests for read-only, idempotent v2 -> v3 database and config migration."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from click.testing import CliRunner

from hn_publisher.cli import main as hn_main
from hn_publisher.storage import HNStore
from ph_publisher.cli import main as ph_main
from ph_publisher.db import ProductStore
from publisher_core.db import Database, get_db


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_mock_v2_workspace(root: Path) -> dict[str, Path]:
    (root / "data" / "producthunt").mkdir(parents=True)
    (root / "config").mkdir(parents=True)

    # Dummy config with sentinel secret that MUST NOT appear in stdout
    (root / "config" / "config.json").write_text(
        json.dumps({"wechat": {"appid": "FAKE_APPID_SECRET_1", "appsec": "FAKE_APPSEC_SECRET_2"}}),
        encoding="utf-8",
    )
    (root / "config" / "config.json.example").write_text('{"wechat": {}}', encoding="utf-8")

    hn_db = root / "data" / "hacknews.db"
    with sqlite3.connect(str(hn_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE illegal_keywords (id INTEGER PRIMARY KEY AUTOINCREMENT, keyword TEXT UNIQUE, created_at TEXT);
            CREATE TABLE filtered_domains (id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT UNIQUE, reason TEXT, created_at TEXT);
            CREATE TABLE scraper_failures (id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT NOT NULL, sample_url TEXT, reason TEXT, fail_count INTEGER, first_seen TEXT, last_seen TEXT, note TEXT);
            CREATE TABLE access_tokens (appid TEXT PRIMARY KEY, access_token TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, expires_in INTEGER NOT NULL);
            CREATE TABLE image_uploads (id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT NOT NULL, file_name TEXT NOT NULL, file_md5 TEXT NOT NULL, file_size INTEGER NOT NULL, upload_date TEXT NOT NULL, upload_type TEXT NOT NULL, media_id TEXT, media_url TEXT NOT NULL, appid TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE news_history (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, news_url TEXT, discuss_url TEXT, created_at TEXT);
            CREATE TABLE news (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, news_url TEXT, discuss_url TEXT, created_at TEXT);
            """
        )
        conn.executemany(
            "INSERT INTO news_history (title, news_url, discuss_url, created_at) VALUES (?, ?, ?, ?)",
            [
                ("Archived 1", "https://hist.example/one", "https://news.ycombinator.com/item?id=50001", "2026-10-01"),
                ("Archived 1 Dup", "https://hist.example/one", "https://news.ycombinator.com/item?id=50001", "2026-10-02"),
                ("Archived 2", "https://hist.example/two", "https://news.ycombinator.com/item?id=50002", "2026-10-03"),
            ],
        )
        conn.execute(
            "INSERT INTO news (title, news_url, discuss_url, created_at) VALUES (?, ?, ?, ?)",
            ("Active 1", "https://hist.example/active", "https://news.ycombinator.com/item?id=50003", "2026-12-25"),
        )
        conn.executemany(
            "INSERT INTO illegal_keywords (keyword, created_at) VALUES (?, ?)",
            [("中国", "2026-01-01"), ("间谍", "2026-01-02")],
        )
        conn.executemany(
            "INSERT INTO filtered_domains (domain, reason, created_at) VALUES (?, ?, ?)",
            [("Example.COM", "paywall", "2026-02-01"), ("spam.net", "ads", "2026-02-02")],
        )
        # Duplicate domain rows must aggregate cleanly into v3 UNIQUE(domain)
        conn.executemany(
            "INSERT INTO scraper_failures (domain, sample_url, reason, fail_count, first_seen, last_seen, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("Blocked.org", "https://blocked.org/old", "403", 2, "2026-03-01", "2026-03-02", ""),
                ("blocked.org", "https://blocked.org/new", "cloudflare", 3, "2026-03-03", "2026-03-10", ""),
            ],
        )
        conn.execute(
            "INSERT INTO access_tokens VALUES ('FAKE_APPID_SECRET_1', 'OLD_TOKEN_VAL', '2026-12-01T00:00:00', '2026-12-01T02:00:00', 7200)"
        )
        conn.executemany(
            "INSERT INTO image_uploads (file_path, file_name, file_md5, file_size, upload_date, upload_type, media_id, media_url, appid, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("a.png", "a.png", "md5-1", 100, "2026-12-01", "article_img", None, "https://mmbiz/1", "FAKE_APPID_SECRET_1", "2026-12-01"),
                ("b.png", "b.png", "md5-2", 200, "2026-12-01", "article_img", None, "https://mmbiz/2", "FAKE_APPID_SECRET_1", "2026-12-01"),
            ],
        )

    wc_db = root / "data" / "wechat.db"
    with sqlite3.connect(str(wc_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE access_tokens (appid TEXT PRIMARY KEY, access_token TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, expires_in INTEGER NOT NULL);
            CREATE TABLE image_uploads (id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT NOT NULL, file_name TEXT NOT NULL, file_md5 TEXT NOT NULL, file_size INTEGER NOT NULL, upload_date TEXT NOT NULL, upload_type TEXT NOT NULL, media_id TEXT, media_url TEXT NOT NULL, appid TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE news_history (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, news_url TEXT, discuss_url TEXT, created_at TEXT);
            CREATE TABLE news (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, news_url TEXT, discuss_url TEXT, created_at TEXT);
            """
        )
        conn.executemany(
            "INSERT INTO news_history (title, news_url, discuss_url, created_at) VALUES (?, ?, ?, ?)",
            [
                ("Archived 1", "https://hist.example/one", "https://news.ycombinator.com/item?id=50001", "2026-10-01"),
                ("Archived 1 Dup", "https://hist.example/one", "https://news.ycombinator.com/item?id=50001", "2026-10-02"),
                ("Archived 2", "https://hist.example/two", "https://news.ycombinator.com/item?id=50002", "2026-10-03"),
            ],
        )
        conn.execute(
            "INSERT INTO news (title, news_url, discuss_url, created_at) VALUES (?, ?, ?, ?)",
            ("Active 1", "https://hist.example/active", "https://news.ycombinator.com/item?id=50003", "2026-12-25"),
        )
        # Newer token expires later and must win!
        conn.execute(
            "INSERT INTO access_tokens VALUES ('FAKE_APPID_SECRET_1', 'NEWEST_TOKEN_VAL', '2026-12-23T10:00:00', '2026-12-23T12:00:00', 7200)"
        )
        # md5-1 overlaps with hacknews.db and must dedup; md5-3 is unique
        conn.executemany(
            "INSERT INTO image_uploads (file_path, file_name, file_md5, file_size, upload_date, upload_type, media_id, media_url, appid, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("a.png", "a.png", "md5-1", 100, "2026-12-01", "article_img", None, "https://mmbiz/1", "FAKE_APPID_SECRET_1", "2026-12-01"),
                ("c.png", "c.png", "md5-3", 300, "2026-12-02", "thumb", "mid-3", "https://mmbiz/3", "FAKE_APPID_SECRET_1", "2026-12-02"),
            ],
        )

    ph_db = root / "data" / "producthunt" / "producthunt.db"
    with sqlite3.connect(str(ph_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE access_tokens (appid TEXT PRIMARY KEY, access_token TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, expires_in INTEGER NOT NULL);
            CREATE TABLE image_uploads (id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT NOT NULL, file_name TEXT NOT NULL, file_md5 TEXT NOT NULL, file_size INTEGER NOT NULL, upload_date TEXT NOT NULL, upload_type TEXT NOT NULL, media_id TEXT, media_url TEXT NOT NULL, appid TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE monthly_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, year INTEGER NOT NULL, month INTEGER NOT NULL, status TEXT NOT NULL, headline TEXT, tags_json TEXT, markdown_file TEXT, html_file TEXT, astro_file TEXT, cover_image TEXT, wechat_media_id TEXT, receipt_file TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE products (id INTEGER PRIMARY KEY AUTOINCREMENT, year INTEGER NOT NULL, month INTEGER NOT NULL, rank INTEGER NOT NULL, name TEXT NOT NULL, slug TEXT, tagline TEXT, producthunt_url TEXT NOT NULL, official_url TEXT, thumbnail_url TEXT, local_image TEXT, votes INTEGER, comments INTEGER, categories_json TEXT, source TEXT, fetched_at TEXT);
            """
        )
        conn.execute(
            "INSERT INTO access_tokens VALUES ('FAKE_APPID_SECRET_1', 'MIDDLE_TOKEN_VAL', '2026-12-10T00:00:00', '2026-12-10T02:00:00', 7200)"
        )
        conn.execute(
            "INSERT INTO monthly_runs (year, month, status, headline, wechat_media_id, updated_at) VALUES (2026, 9, 'PUBLISHED', 'Sep Top 10', 'ph-media-999', '2026-10-01')"
        )
        conn.executemany(
            "INSERT INTO products (year, month, rank, name, tagline, producthunt_url, official_url, votes, thumbnail_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (2026, 9, 1, "ProdOne", "First", "https://producthunt.com/p/1", "https://one.dev", 500, "https://img/1.png"),
                (2026, 9, 2, "ProdTwo", "Second", "https://producthunt.com/p/2", "https://two.dev", 400, "https://img/2.png"),
            ],
        )

    return {"hn": hn_db, "wechat": wc_db, "ph": ph_db}


def test_v2_migration_is_readonly_secret_safe_and_idempotent(tmp_path: Path) -> None:
    src = tmp_path / "v2"
    dst = tmp_path / "v3"
    v2_dbs = _create_mock_v2_workspace(src)
    before_hashes = {k: _sha256(p) for k, p in v2_dbs.items()}

    runner = CliRunner()

    # Run HN + PH migration twice to confirm full idempotency
    for run_num in (1, 2):
        res_hn = runner.invoke(hn_main, ["--root", str(dst), "migrate-v2", "--from-root", str(src)])
        assert res_hn.exit_code == 0, res_hn.output
        assert "FAKE_APPID_SECRET_1" not in res_hn.output
        assert "FAKE_APPSEC_SECRET_2" not in res_hn.output
        assert "NEWEST_TOKEN_VAL" not in res_hn.output
        hn_payload = json.loads(res_hn.output)
        assert hn_payload["governance"] == {
            "illegal_keywords": 2,
            "filtered_domains": 2,
            "scraper_failures_source_rows": 2,
            "scraper_failures_domains": 1,
        }
        assert hn_payload["wechat_cache"]["access_tokens_total"] == 1
        assert hn_payload["wechat_cache"]["image_uploads_total"] == 3
        assert hn_payload["history"]["source_rows"] == 4
        assert hn_payload["history"]["total"] == 3
        if run_num == 1:
            assert hn_payload["configs"]["config.json"] == "copied"
            assert hn_payload["wechat_cache"]["image_uploads_inserted"] == 3
            assert hn_payload["history"]["inserted"] == 3
        else:
            assert hn_payload["configs"]["config.json"] == "skipped_exists"
            assert hn_payload["wechat_cache"]["image_uploads_inserted"] == 0
            assert hn_payload["history"]["inserted"] == 0

        res_ph = runner.invoke(ph_main, ["--root", str(dst), "migrate-v2", "--from-root", str(src)])
        assert res_ph.exit_code == 0, res_ph.output
        assert "FAKE_APPID_SECRET_1" not in res_ph.output
        ph_payload = json.loads(res_ph.output)
        assert ph_payload["producthunt"]["monthly_runs_total"] == 1
        assert ph_payload["producthunt"]["products_total"] == 2

    # Verify latest expires_at token won
    with get_db(dst / "data" / "wechat_cache.db", read_only=True) as conn:
        tok = conn.execute("SELECT access_token FROM access_tokens").fetchone()
        assert str(tok["access_token"]) == "NEWEST_TOKEN_VAL"

    # Verify scraper_failures aggregated duplicate domains cleanly
    with get_db(dst / "data" / "hn_v3.db", read_only=True) as conn:
        row = conn.execute("SELECT domain, fail_count, reason, sample_url, first_seen, last_seen FROM scraper_failures").fetchone()
        assert str(row["domain"]) == "blocked.org"
        assert int(row["fail_count"]) == 5
        assert str(row["reason"]) == "cloudflare"
        assert str(row["sample_url"]) == "https://blocked.org/new"
        assert str(row["first_seen"]) == "2026-03-01"
        assert str(row["last_seen"]) == "2026-03-10"

    # Verify PH media_id preserved
    ph_store = ProductStore(dst / "data" / "ph_v3.db")
    run_rec = ph_store.get_monthly_run(2026, 9)
    assert run_rec is not None and run_rec.wechat_media_id == "ph-media-999"
    assert len(ph_store.list_products(2026, 9)) == 2

    # Verify config file copied intact
    assert (dst / "config" / "config.json").is_file()

    # Verify migrated history feeds both ID and URL dedup
    hn_store = HNStore(dst / "data" / "hn_v3.db")
    assert {50001, 50002, 50003}.issubset(hn_store.seen_story_ids())
    assert {"https://hist.example/one", "https://hist.example/two", "https://hist.example/active"}.issubset(
        hn_store.seen_story_urls()
    )

    # Verify integrity & FK checks on all 3 v3 DBs
    assert hn_store.integrity_check() == (True, "ok")
    assert hn_store.foreign_key_check() == []
    assert Database(dst / "data" / "wechat_cache.db").integrity_check() == (True, "ok")
    assert ph_store.integrity_check() == (True, "ok")

    # Verify mock v2 DBs are byte-for-byte unchanged
    assert {k: _sha256(p) for k, p in v2_dbs.items()} == before_hashes
