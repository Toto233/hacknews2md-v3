"""Tests for hn_publisher.acquisition (strictly mocked, zero live HTTP)."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PIL import Image

from hn_publisher.acquisition import (
    FrontFetchError,
    archive_and_sample_discussion,
    build_screenshot_contact_sheet,
    download_article_image,
    fetch_front_stories,
    fetch_stories_by_ids,
    fetch_x_oembed,
    is_low_signal_image_url,
    is_pdf_bytes,
    sniff_image_extension,
)
from hn_publisher.storage import HNStore


def test_hn_front_419_non_retryable_and_front_ids_recovery(tmp_path: Path) -> None:
    store = HNStore(tmp_path / "hn.db")
    store.init_schema()
    store.add_filtered_domain("spam.example", "blocked")

    resp_419 = Mock(status_code=419, text="Sorry")
    with patch("hn_publisher.acquisition.hn_front.requests.get", return_value=resp_419):
        with pytest.raises(FrontFetchError) as exc_info:
            fetch_front_stories(store, "20261223")
    assert exc_info.value.status_code == 419
    assert exc_info.value.retryable is False

    import requests

    with patch("hn_publisher.acquisition.hn_front.requests.get", side_effect=requests.ConnectionError("dns down")):
        with pytest.raises(FrontFetchError) as net_exc:
            fetch_front_stories(store, "20261223")
    assert net_exc.value.retryable is True

    # Recover via browser-observed IDs while keeping domain filter
    api_items = {
        1: {"type": "story", "title": "Good", "url": "https://example.org/post"},
        2: {"type": "story", "title": "Spam", "url": "https://spam.example/ad"},
    }
    with patch("hn_publisher.acquisition.hn_front._fetch_item_api", side_effect=lambda i: api_items.get(i)), patch(
        "hn_publisher.acquisition.hn_front.validate_url", side_effect=lambda u: u
    ):
        stories = fetch_stories_by_ids([1, 2], store, "20261223")
    assert [s.id for s in stories] == [1]


def test_fetch_filters_ask_hn_backfills_and_dedups_story_history(tmp_path: Path) -> None:
    from publisher_core.db import get_db

    store = HNStore(tmp_path / "hn.db")
    store.init_schema()
    with get_db(store.db_path) as conn:
        conn.execute(
            """
            INSERT INTO story_history (hn_item_id, news_url, discuss_url, title, source, created_at)
            VALUES (?, ?, ?, ?, 'v2_migration', '2026-10-01')
            """,
            (9001, "https://old.example/resubmitted", "https://news.ycombinator.com/item?id=9001", "Old Post"),
        )

    html = """
    <table>
      <tr class="athing" id="101"><td class="title"><span class="titleline">
        <a href="item?id=101">Ask HN: Which editor do you use?</a></span></td></tr>
      <tr class="athing" id="102"><td class="title"><span class="titleline">
        <a href="https://old.example/resubmitted">Old Post Resubmitted</a></span></td></tr>
      <tr class="athing" id="9001"><td class="title"><span class="titleline">
        <a href="https://fresh.example/same-id">Same ID Different URL</a></span></td></tr>
      <tr class="athing" id="103"><td class="title"><span class="titleline">
        <a href="item?id=103">Tell HN: Happy Holidays</a></span></td></tr>
      <tr class="athing" id="104"><td class="title"><span class="titleline">
        <a href="https://fresh.example/show">Show HN: Built a compiler</a></span></td></tr>
      <tr class="athing" id="105"><td class="title"><span class="titleline">
        <a href="https://fresh.example/extra">Extra Story</a></span></td></tr>
    </table>
    """
    with patch("hn_publisher.acquisition.hn_front.validate_url", side_effect=lambda u: u):
        picked = fetch_front_stories(store, "20261225", limit=2, html_text=html)
        assert [s.id for s in picked] == [103, 104]
        assert [s.rank for s in picked] == [1, 2]

        # ignore_history=True bypasses story_history dedup, while still excluding Ask HN:.
        ignored = fetch_front_stories(store, "20261225", limit=2, html_text=html, ignore_history=True)
        assert [s.id for s in ignored] == [102, 9001]


def test_discussion_branch_sampling_and_archive(tmp_path: Path) -> None:
    comments = [
        {"id": 1, "author": "alice", "branch_id": "a", "text": "Branch A " * 12},
        {"id": 2, "author": "alice", "branch_id": "a", "text": "Branch A follow " * 12},
        {"id": 3, "author": "bob", "branch_id": "b", "text": "Branch B critique"},
        {"id": 4, "author": "op_user", "branch_id": "c", "text": "Author clarification"},
    ]
    sampled, path = archive_and_sample_discussion(tmp_path, "20261223", 101, comments, submitter="op_user", budget_chars=400)
    assert path.is_file()
    assert "[OP]" in sampled
    assert "Branch B critique" in sampled


def test_image_sniffing_hex_svg_filter_and_sha256_dedup(tmp_path: Path) -> None:
    noisy = Image.new("RGB", (220, 180), (50, 120, 200))
    pixels = noisy.load()
    assert pixels is not None
    for y in range(180):
        for x in range(220):
            pixels[x, y] = ((x * 37 + y * 17) % 256, (x * 13 ^ y * 29) % 256, (x * 7 + y * 43) % 256)
    buf = io.BytesIO()
    noisy.save(buf, format="WEBP", quality=95)
    webp_bytes = buf.getvalue()
    assert len(webp_bytes) >= 5 * 1024
    assert sniff_image_extension(webp_bytes) == ".webp"
    assert sniff_image_extension(b"<svg xmlns='http://www.w3.org/2000/svg'>") == ".svg"
    assert is_pdf_bytes(b"%PDF-1.7\n")

    hex_svg = "https://api.star-history.com/svg?repos=foo/bar".encode().hex()
    assert is_low_signal_image_url(f"https://camo.githubusercontent.com/abc/{hex_svg}")
    assert is_low_signal_image_url("https://avatars.githubusercontent.com/u/2276355?s=64&v=4")
    assert is_low_signal_image_url("https://www.gravatar.com/avatar/abc")
    assert not is_low_signal_image_url("https://opengraph.githubassets.com/1/org/repo")

    seen: set[str] = set()
    ok_resp = Mock(status_code=200, headers={"Content-Type": "application/octet-stream"}, content=webp_bytes)
    html_resp = Mock(status_code=200, headers={"Content-Type": "text/html"}, content=b"<html>nope</html>")
    tiny_buf = io.BytesIO()
    Image.new("RGB", (420, 420), (180, 190, 200)).save(tiny_buf, format="PNG")
    tiny_png = tiny_buf.getvalue()
    assert len(tiny_png) < 5 * 1024
    tiny_resp = Mock(status_code=200, headers={"Content-Type": "image/png"}, content=tiny_png)
    with patch("hn_publisher.acquisition.images.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.images.requests.get", return_value=ok_resp
    ):
        r1 = download_article_image("https://cdn.example/pic", tmp_path, story_id=7, title="Demo", existing_sha256=seen)
        r2 = download_article_image("https://cdn.example/pic2", tmp_path, story_id=7, title="Demo", index=2, existing_sha256=seen)
    assert r1.path is not None and r1.path.endswith(".png")
    assert r2.reason == "duplicate_content"

    with patch("hn_publisher.acquisition.images.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.images.requests.get", return_value=tiny_resp
    ):
        r_tiny = download_article_image("https://cdn.example/flat_square.png", tmp_path, story_id=7, title="Demo")
    assert r_tiny.reason == "too_small_bytes"

    with patch("hn_publisher.acquisition.images.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.images.requests.get", return_value=html_resp
    ):
        r3 = download_article_image("https://cdn.example/bad", tmp_path, story_id=7, title="Demo")
    assert r3.reason == "non_image_response"


def test_x_oembed_and_contact_sheet(tmp_path: Path) -> None:
    oembed_resp = Mock(status_code=200, json=lambda: {"author_name": "Dev", "html": "<blockquote>Hello X</blockquote>"})
    with patch("hn_publisher.acquisition.extractors.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.extractors.requests.get", return_value=oembed_resp
    ):
        ext = fetch_x_oembed("https://x.com/dev/status/12345")
    assert ext is not None and "Hello X" in ext.text and ext.route == "x_oembed"

    shot = tmp_path / "shot.png"
    Image.new("RGB", (640, 360), (20, 60, 120)).save(shot)
    sheet = build_screenshot_contact_sheet([(7, shot)], tmp_path / "sheet.jpg")
    assert sheet is not None and sheet.is_file()
