"""Pure resolvers for historical content, discussion, and image warnings."""

from __future__ import annotations

from typing import Any

from hn_publisher.models import Story
from hn_publisher.policy.visual_policy import has_saved_github_preview, is_github_page_url


def authorized_omission_story_ids(waivers: list[dict[str, Any]], run_id: str) -> set[int]:
    """Return story IDs covered by authorized waivers for this run."""
    return {
        int(w["story_id"])
        for w in waivers
        if w.get("run_id") == run_id and w.get("reason")
    }


def resolve_image_warning(
    warning: dict[str, Any],
    story: Story | None,
    omitted_ids: set[int],
) -> str | None:
    """Return resolution reason when a historical image warning is resolved, else None."""
    story_id = warning.get("id")
    if story_id is None:
        return None
    if int(story_id) in omitted_ids:
        return "screenshot_omission_authorized"
    if story is not None and is_github_page_url(story.news_url):
        if has_saved_github_preview(story.github_preview_path, story.id):
            return "github_preview_captured"
    return None


def split_resolved_warnings(
    warnings: list[dict[str, Any]],
    stories_by_id: dict[int, Story],
    omitted_ids: set[int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition image warnings into (unresolved, resolved)."""
    unresolved: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    for w in warnings:
        sid = w.get("id")
        reason = resolve_image_warning(w, stories_by_id.get(int(sid)) if sid is not None else None, omitted_ids)
        if reason:
            resolved.append({**w, "resolution": reason})
        else:
            unresolved.append(w)
    return unresolved, resolved
