"""Recap headline character budget (34 chars + dated suffix <= 64)."""

from __future__ import annotations

RECAP_HEADLINE_LIMIT = 34


def validate_recap_headline(headline: str) -> str:
    """Validate an editor-supplied short recap headline."""
    cleaned = headline.strip()
    if not cleaned:
        raise ValueError("recap_headline must not be empty")
    if len(cleaned) > RECAP_HEADLINE_LIMIT:
        raise ValueError(
            f"recap_headline exceeds {RECAP_HEADLINE_LIMIT} chars ({len(cleaned)}): {cleaned}"
        )
    return cleaned


def build_recap_title(
    lead_title_chs: str,
    period: str,
    *,
    recap_headline: str | None = None,
) -> str:
    """Build the final dated Hacker News recap title without mid-clause slicing."""
    date_label = f"{period[:4]}-{period[4:6]}-{period[6:8]}" if len(period) == 8 else period
    suffix = f" | Hacker News 摘要 ({date_label})"
    if recap_headline and recap_headline.strip():
        return validate_recap_headline(recap_headline) + suffix
    lead = lead_title_chs.strip()
    if lead and len(lead) <= RECAP_HEADLINE_LIMIT:
        return lead + suffix
    return f"Hacker News 中文摘要 {date_label}"
