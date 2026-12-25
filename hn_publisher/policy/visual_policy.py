"""Visual provenance rules for GitHub sharing cards and blocked screenshot omissions."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

BLOCKED_CAPTURE_REASONS = frozenset(
    {
        "access_denied",
        "verification_required",
        "http_5xx_error_page",
        "x_empty_skeleton",
    }
)
NO_RETRY_CAPTURE_REASONS = frozenset(
    {
        "access_denied",
        "verification_required",
        "x_empty_skeleton",
    }
)
BLOCKED_CAPTURE_POLICY = "blocked_source_screenshot_v1"

GITHUB_PAGE_HOSTS = frozenset({"github.com", "www.github.com"})
GITHUB_SOCIAL_PREVIEW_HOSTS = frozenset(
    {
        "opengraph.githubassets.com",
        "repository-images.githubusercontent.com",
    }
)


def is_github_page_url(url: str) -> bool:
    """Match official GitHub repository/page hosts only."""
    return (urlparse(url).hostname or "").lower() in GITHUB_PAGE_HOSTS


def is_github_social_preview_url(url: str) -> bool:
    """Match GitHub's generated and repository-uploaded sharing image hosts."""
    return (urlparse(url).hostname or "").lower() in GITHUB_SOCIAL_PREVIEW_HOSTS


def github_preview_filename(story_id: int) -> str:
    """Return the auditable story-specific filename stem for a GitHub sharing card."""
    return f"GitHubPreview_{story_id}"


def has_saved_github_preview(path: str | None, story_id: int) -> bool:
    """Verify the saved image is this story's actual sharing card."""
    if not path:
        return False
    candidate = Path(path)
    stem = github_preview_filename(story_id)
    return candidate.is_file() and (candidate.stem == stem or candidate.stem.startswith(f"{stem}_"))


def screenshot_waiver_authorized(entry: dict[str, Any], run_id: str | None) -> bool:
    """Accept explicit user waivers or policy-authorized blocked-page omissions for this run."""
    if not run_id or entry.get("run_id") != run_id or not entry.get("reason"):
        return False
    return entry.get("approved_by") == "user" or (
        entry.get("approved_by") == "publishing_policy"
        and entry.get("policy") == BLOCKED_CAPTURE_POLICY
        and entry.get("failure_kind") in BLOCKED_CAPTURE_REASONS
    )
