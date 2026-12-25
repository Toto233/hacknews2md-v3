"""Tests for normalized v3 SQLite storage and pure domain policies."""

from __future__ import annotations

from pathlib import Path

import pytest

from hn_publisher.models import AssetKind, Stage, Story
from hn_publisher.policy import (
    RECAP_HEADLINE_LIMIT,
    build_recap_title,
    classify_article_content,
    classify_blocked_page,
    classify_suspect_screenshot,
    has_saved_github_preview,
    is_github_page_url,
    is_github_social_preview_url,
    is_http_5xx_error_page,
    is_javascript_shell_content,
    is_x_empty_skeleton,
    keyword_locations,
    rendered_heading_candidates,
    screenshot_waiver_authorized,
)
from hn_publisher.storage import HNStore
from publisher_core.db import get_db


def test_hn_v3_schema_fk_dedup_and_no_wechat_tables(tmp_path: Path) -> None:
    store = HNStore(tmp_path / "hn_v3.db")
    assert store.init_schema() == [1, 2]
    assert store.init_schema() == []

    # Verify zero duplicated WeChat tables inside hn_v3.db
    with get_db(store.db_path, read_only=True) as conn:
        tables = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert "access_tokens" not in tables
    assert "image_uploads" not in tables
    assert {"runs", "stories", "story_assets", "stage_receipts", "keyword_decisions", "screenshot_waivers"} <= tables

    run = store.get_or_create_run("20261223")
    assert run.status == Stage.IDLE.value

    story = Story(id=101, period="20261223", rank=1, title="Test Story", news_url="https://example.com/1", discuss_url="https://news.ycombinator.com/item?id=101")
    store.upsert_story(story)

    # SHA-256 asset dedup enforced at SQLite constraint level
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    img_a.write_bytes(b"identical-bytes")
    img_b.write_bytes(b"identical-bytes")
    assert store.add_asset(101, AssetKind.IMAGE, img_a, position=0) is True
    assert store.add_asset(101, AssetKind.IMAGE, img_b, position=1) is False
    assert len(store.list_assets(101)) == 1

    # Stage receipts are strictly append-only single source of truth
    r1 = store.record_receipt("20261223", run.run_id, Stage.COLLECTING.value, started_at="t1", finished_at="t2", success=True, output_summary={"v": 1})
    r2 = store.record_receipt("20261223", run.run_id, Stage.COLLECTING.value, started_at="t3", finished_at="t4", success=True, output_summary={"v": 2})
    assert r1.attempt == 1 and r2.attempt == 2
    assert store.latest_receipt("20261223", Stage.COLLECTING.value).output_summary == {"v": 2}  # type: ignore[union-attr]

    assert store.integrity_check() == (True, "ok")
    assert store.foreign_key_check() == []


def test_content_quality_and_keyword_policies(tmp_path: Path) -> None:
    assert is_javascript_shell_content("X JavaScript is not available. JavaScript is disabled in this browser.")
    assert classify_article_content("X JavaScript is not available. JavaScript is disabled in this browser.") == "paywall_or_shell"
    assert is_http_5xx_error_page({"title": "502 Bad Gateway", "heading_text": "502 Bad Gateway", "body_text": "502 Bad Gateway nginx"})
    assert is_x_empty_skeleton({"heading_text": "Post", "body_text": "Relevant people What’s happening © 2026 X Corp."})
    assert classify_blocked_page({
        "title": "Reddit",
        "body_text": "You've been blocked by network security. To continue, log in to your Reddit account or file a ticket.",
    }) == "access_denied"
    assert classify_suspect_screenshot({"title": "OK", "body_text": "Normal text " * 20, "has_article_content": True}) is None

    # Decimal-safe multi-sentence keyword detection + rendered heading reuse
    hits = keyword_locations("版本升级到 186.64，提到中国团队。另一句也提到中国开源模型。", ["中国"], "story:1")
    assert len(hits) == 2
    assert "186.64" in hits[0]["sentence"]
    assert "另一句" in hits[1]["sentence"]
    assert "开源标题" in rendered_heading_candidates("## 1. 开源标题 (English Title)")

    # GitHub sharing card hosts & waiver policy
    assert is_github_page_url("https://github.com/org/repo")
    assert not is_github_page_url("https://evil-github.com/org/repo")
    assert is_github_social_preview_url("https://repository-images.githubusercontent.com/1/abc")
    card = tmp_path / "GitHubPreview_42.png"
    card.write_bytes(b"png")
    assert has_saved_github_preview(str(card), 42)
    assert screenshot_waiver_authorized(
        {"run_id": "r1", "approved_by": "publishing_policy", "policy": "blocked_source_screenshot_v1", "failure_kind": "http_5xx_error_page", "reason": "502"},
        "r1",
    )

    # Headline budget
    assert len("A" * RECAP_HEADLINE_LIMIT) == 34
    assert "短标题" in build_recap_title("短标题", "20261223")
    with pytest.raises(ValueError):
        build_recap_title("长" * 40, "20261223", recap_headline="长" * 35)
