"""Typed models for Product Hunt monthly digests."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Product:
    """One ranked Product Hunt leaderboard launch."""

    year: int
    month: int
    rank: int
    name: str
    tagline: str
    producthunt_url: str
    official_url: str = ""
    votes: int = 0
    logo_url: str = ""


@dataclass(frozen=True)
class MonthlyRun:
    """Metadata row for one Product Hunt monthly run."""

    year: int
    month: int
    status: str
    headline: str = ""
    markdown_file: str = ""
    html_file: str = ""
    cover_file: str = ""
    wechat_media_id: str | None = None
    receipt_file: str = ""
    updated_at: str = ""
