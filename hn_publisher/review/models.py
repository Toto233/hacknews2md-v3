"""Helpers for review findings and deduplication keys."""

from __future__ import annotations

from typing import Any

from hn_publisher.models import Finding


def make_finding(
    date_str: str,
    check: str,
    severity: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a serialized review finding dict."""
    return Finding(
        date=date_str,
        check=check,
        severity=severity,
        message=message,
        details=details or {},
    ).to_dict()


def finding_key(finding: dict[str, Any]) -> tuple[str, str, str]:
    """Stable deduplication key for comparing snapshots."""
    return (
        str(finding.get("check") or ""),
        str(finding.get("severity") or ""),
        str(finding.get("message") or ""),
    )
