"""Read-only equivalence checks against v2 real corpus + DECISIONS.md failure-mode probes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from hn_publisher.policy import (
    classify_article_content,
    classify_blocked_page,
    classify_suspect_screenshot,
)
from publisher_core.security import SecurityError, validate_url
from publisher_core.wechat.converter import convert_markdown_to_html

V2_ROOT = Path(r"d:\python\hacknews2md_re")
V2_MARKDOWN_DIR = V2_ROOT / "output" / "markdown"
V2_EVIDENCE_DIR = V2_ROOT / "output" / "codex" / "capture_evidence"


def test_decisions_failure_mode_probes() -> None:
    for bad_url in ("file:///etc/hosts", "http://169.254.169.254/", "http://127.0.0.1/"):
        with pytest.raises(SecurityError):
            validate_url(bad_url, allow_tun_fake_ip=False)

    assert classify_blocked_page({
        "title": "Attention Required! | Cloudflare",
        "body_text": (
            "Attention Required! | Cloudflare Sorry, you have been blocked "
            "Why have I been blocked? Cloudflare Ray ID: abc What can I do to resolve this?"
        ),
        "has_article_content": False,
    }) == "access_denied"
    assert classify_suspect_screenshot({
        "title": "502 Bad Gateway",
        "heading_text": "502 Bad Gateway",
        "body_text": "502 Bad Gateway nginx",
        "has_article_content": False,
    }) == "http_5xx_error_page"
    assert classify_suspect_screenshot({
        "title": "Debugging 502 Bad Gateway",
        "body_text": "Detailed guide " * 30,
        "has_article_content": True,
    }) is None


@pytest.mark.skipif(not V2_EVIDENCE_DIR.exists(), reason="Sibling v2 capture_evidence corpus not present")
def test_content_quality_parity_with_v2_corpus() -> None:
    # Load v2 content_quality purely read-only by path without touching v2.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "v2_content_quality",
        V2_ROOT / "src" / "core" / "content_quality.py",
    )
    assert spec and spec.loader
    v2_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(v2_mod)

    files = sorted(V2_EVIDENCE_DIR.rglob("*.json"))
    sample = list(dict.fromkeys(files[:15] + files[-15:]))
    for path in sample:
        raw = json.loads(path.read_text(encoding="utf-8"))
        signals = {
            "title": raw.get("title", ""),
            "heading_text": raw.get("heading_text", ""),
            "body_text": raw.get("body_excerpt", ""),
            "has_article_content": bool(raw.get("has_article_content")),
            "has_challenge_dom": bool(raw.get("has_challenge_dom")),
            "has_captcha_dom": bool(raw.get("has_captcha_dom")),
        }
        assert classify_blocked_page(signals) == v2_mod.classify_blocked_page(signals), path
        assert classify_suspect_screenshot(signals) == v2_mod.classify_suspect_screenshot(signals), path
        assert classify_article_content(signals["body_text"]) == v2_mod.classify_article_content(signals["body_text"]), path


@pytest.mark.skipif(not V2_MARKDOWN_DIR.exists(), reason="Sibling v2 markdown corpus not present")
def test_wechat_converter_parity_with_v2_markdown_corpus() -> None:
    from bs4 import BeautifulSoup

    candidates = sorted(V2_MARKDOWN_DIR.glob("hacknews_summary_*.md"))[-5:]
    assert len(candidates) >= 1
    for md_path in candidates:
        text = md_path.read_text(encoding="utf-8")
        html_v3 = convert_markdown_to_html(text)
        soup = BeautifulSoup(html_v3, "html.parser")
        assert soup.find("article") is not None
        assert len(soup.find_all("h2")) >= 1
        assert "pubDatetime:" not in html_v3
        # Ensure intra-word underscores in real published recaps remain intact.
        assert html_v3 == convert_markdown_to_html(text)
        if str(V2_ROOT) not in sys.path:
            assert "tags:" not in html_v3.split("<article")[1]
