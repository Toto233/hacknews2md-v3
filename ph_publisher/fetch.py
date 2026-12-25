"""Product Hunt monthly leaderboard fetch (local HTML or SSRF-validated HTTP)."""

from __future__ import annotations

from pathlib import Path

import requests

from ph_publisher.extractor import parse_leaderboard_html
from ph_publisher.models import Product
from publisher_core.security import validate_url


def fetch_leaderboard_from_html_file(path: Path, year: int, month: int, *, limit: int = 25) -> list[Product]:
    """Parse a saved local Product Hunt leaderboard HTML file."""
    html = Path(path).read_text(encoding="utf-8")
    return parse_leaderboard_html(html, year, month, limit=limit)


def fetch_leaderboard(year: int, month: int, *, limit: int = 25) -> list[Product]:
    """Fetch a Product Hunt monthly leaderboard page with SSRF validation."""
    url = validate_url(f"https://www.producthunt.com/leaderboard/monthly/{year}/{month}")
    resp = requests.get(url, headers={"User-Agent": "hacknews2md-ph/3.0"}, timeout=20)
    resp.raise_for_status()
    return parse_leaderboard_html(resp.text, year, month, limit=limit)
