"""Product Hunt HTML leaderboard parser excluding unnumbered promotions when ranked cards exist."""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ph_publisher.models import Product

_RANK_PREFIX_RE = re.compile(r"^\s*(\d+)\.\s*(.+?)\s*$")


def parse_leaderboard_html(html: str, year: int, month: int, *, limit: int = 25) -> list[Product]:
    """Parse Product Hunt leaderboard cards; ignore unnumbered promo cards if numbered entries exist."""
    soup = BeautifulSoup(html, "html.parser")
    sections = soup.select("section[data-test^='post-item'], article, div.ph-card")
    raw_entries: list[tuple[bool, str, str, str, int, str]] = []

    for sec in sections:
        link = sec.select_one("a[href*='/posts/'], a[href*='/products/']")
        if link is None:
            continue
        href = str(link.get("href") or "").strip()
        if href.startswith("/"):
            href = f"https://www.producthunt.com{href}"
        heading = sec.select_one("h3, h2, [data-test='post-name'], strong")
        raw_title = (heading or link).get_text(" ", strip=True)
        match = _RANK_PREFIX_RE.match(raw_title)
        is_numbered = match is not None
        name = match.group(2).strip() if match else raw_title
        tagline_el = sec.select_one("p, [data-test='post-tagline']")
        tagline = tagline_el.get_text(" ", strip=True) if tagline_el else ""
        votes_el = sec.select_one("[data-test='vote-button'], span.votes")
        votes_digits = re.sub(r"\D+", "", votes_el.get_text() if votes_el else "")
        votes = int(votes_digits) if votes_digits else 0
        img = sec.select_one("img")
        logo_url = str(img.get("src") or "").strip() if img else ""
        raw_entries.append((is_numbered, name, tagline, href, votes, logo_url))

    has_numbered = any(e[0] for e in raw_entries)
    filtered = [e for e in raw_entries if (e[0] if has_numbered else True)][:limit]
    return [
        Product(
            year=year,
            month=month,
            rank=idx,
            name=name,
            tagline=tagline,
            producthunt_url=url,
            votes=votes,
            logo_url=logo_url,
        )
        for idx, (_, name, tagline, url, votes, logo_url) in enumerate(filtered, 1)
    ]
