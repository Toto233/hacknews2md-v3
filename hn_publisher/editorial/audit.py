"""Deterministic pre-plan and strict editorial/provenance audit with fingerprint exemptions."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from hn_publisher.models import AuditIssue, SourceType, Story
from hn_publisher.policy.content_quality import classify_article_content
from hn_publisher.storage.db import HNStore

MIN_SUMMARY_LENGTH = 280
MIN_DISCUSSION_SUMMARY_LENGTH = 180
NON_EXEMPTIBLE_CODES = frozenset({"summary_too_short", "discussion_summary_too_short"})
FALLBACK_SOURCE_TYPES = frozenset(
    {SourceType.PUBLIC_PAGE_SUMMARY.value, SourceType.PUBLIC_METADATA_SUMMARY.value}
)


def audit_issue_fingerprint(report: dict[str, Any]) -> str:
    """Return stable SHA-256 fingerprint for blocking issues in an audit report."""
    issues = report.get("issues") if isinstance(report.get("issues"), list) else []
    material = [
        {
            "news_id": i.get("news_id"),
            "code": i.get("code"),
            "message": i.get("message"),
            "news_url": i.get("news_url"),
            "action_required": i.get("action_required"),
        }
        for i in issues
        if isinstance(i, dict) and i.get("severity", "blocking") == "blocking"
    ]
    raw = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def audit_exemption_matches(exemption: dict[str, Any] | None, report: dict[str, Any]) -> bool:
    """Return True only when an exemption covers the exact current blocking issue set."""
    return bool(
        exemption
        and exemption.get("issue_fingerprint")
        and exemption["issue_fingerprint"] == audit_issue_fingerprint(report)
    )


def _audit_single_story(
    story: Story,
    *,
    phase: str,
    override: dict[str, Any] | None = None,
) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    source_type = story.content_source_type or SourceType.EMPTY.value
    article_text = story.article_content or ""

    if not article_text.strip():
        issues.append(
            AuditIssue(
                news_id=story.id,
                code="missing_article_content",
                severity="blocking",
                message=f"Story {story.id} has no readable article content",
                news_url=story.news_url,
                action_required="human_input_or_handler",
            )
        )
    elif source_type != SourceType.HUMAN_SUPPLIED.value:
        reason = classify_article_content(article_text)
        if reason is not None:
            issues.append(
                AuditIssue(
                    news_id=story.id,
                    code=f"content_{reason}",
                    severity="blocking",
                    message=f"Story {story.id} article content failed quality check: {reason}",
                    news_url=story.news_url,
                    action_required="human_input_or_handler",
                )
            )

    if source_type in FALLBACK_SOURCE_TYPES:
        issues.append(
            AuditIssue(
                news_id=story.id,
                code="fallback_source_requires_review",
                severity="blocking",
                message=f"Story {story.id} uses attributed alternate source ({source_type})",
                news_url=story.content_source_url or story.news_url,
                action_required="review_fallback_source",
            )
        )

    if phase == "strict":
        content_sum = str((override or {}).get("content_summary", story.content_summary) or "").strip()
        discuss_sum = str((override or {}).get("discuss_summary", story.discuss_summary) or "").strip()
        if len(content_sum) < MIN_SUMMARY_LENGTH:
            issues.append(
                AuditIssue(
                    news_id=story.id,
                    code="summary_too_short",
                    severity="blocking",
                    message=(
                        f"Story {story.id} content_summary too short "
                        f"({len(content_sum)} < {MIN_SUMMARY_LENGTH})"
                    ),
                    news_url=story.news_url,
                )
            )
        if len(discuss_sum) < MIN_DISCUSSION_SUMMARY_LENGTH:
            issues.append(
                AuditIssue(
                    news_id=story.id,
                    code="discussion_summary_too_short",
                    severity="blocking",
                    message=(
                        f"Story {story.id} discuss_summary too short "
                        f"({len(discuss_sum)} < {MIN_DISCUSSION_SUMMARY_LENGTH})"
                    ),
                    news_url=story.discuss_url,
                )
            )
    return issues


def run_audit(
    store: HNStore,
    period: str,
    *,
    phase: str = "auto",
    story_ids: tuple[int, ...] | None = None,
    summary_overrides: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run deterministic audit against *period*'s active stories."""
    stories = store.list_stories(period, include_skipped=False)
    if story_ids is not None:
        id_set = set(story_ids)
        stories = [s for s in stories if s.id in id_set]

    resolved_phase = phase
    if phase == "auto":
        has_summaries = any(
            bool(s.content_summary.strip() or s.discuss_summary.strip())
            for s in stories
        ) or bool(summary_overrides)
        resolved_phase = "strict" if has_summaries else "pre-plan"

    all_issues: list[dict[str, Any]] = []
    for story in stories:
        override = (summary_overrides or {}).get(story.id)
        for issue in _audit_single_story(story, phase=resolved_phase, override=override):
            all_issues.append(issue.to_dict())

    blocking = [i for i in all_issues if i.get("severity", "blocking") == "blocking"]
    return {
        "period": period,
        "phase": resolved_phase,
        "items": [
            {
                "id": s.id,
                "title": s.title,
                "news_url": s.news_url,
                "content_source_type": s.content_source_type,
                "content_length": len(s.article_content),
                "discussion_length": len(s.discussion_content),
            }
            for s in stories
        ],
        "issues": all_issues,
        "blocking_count": len(blocking),
    }
