"""Scoped recovery and editorial repair operations for daily Hacker News runs."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from hn_publisher.editorial.audit import run_audit
from hn_publisher.editorial.story_checks import read_editorial_json
from hn_publisher.models import SourceType
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.policy.visual_policy import BLOCKED_CAPTURE_POLICY, BLOCKED_CAPTURE_REASONS
from hn_publisher.storage.db import HNStore
from publisher_core.security import validate_url


def set_story_content(
    store: HNStore,
    sm: RunStateMachine,
    story_id: int,
    *,
    content_text: str,
    source_type: str,
    source_url: str,
    approve_fallback: bool = False,
) -> dict[str, Any]:
    """Update one story's attributed content locally, invalidate audit, and optionally approve fallback."""
    safe_url = validate_url(source_url)
    valid_types = {t.value for t in SourceType}
    if source_type not in valid_types:
        raise ValueError(f"Unsupported source_type: {source_type}")
    story = store.get_story(story_id)
    if story is None or story.period != sm.period:
        raise ValueError(f"Story {story_id} not found in period {sm.period}")

    story.article_content = content_text
    story.content_source_type = source_type
    story.content_source_url = safe_url
    store.upsert_story(story)
    sm.invalidate_audit()

    approved = False
    report = run_audit(store, sm.period, phase="pre-plan")
    sm.record_audit_report(report)
    if approve_fallback:
        if source_type not in {
            SourceType.PUBLIC_PAGE_SUMMARY.value,
            SourceType.PUBLIC_METADATA_SUMMARY.value,
        }:
            raise ValueError("--approve-fallback requires public_page_summary or public_metadata_summary")
        codes = {
            str(i.get("code"))
            for i in report.get("issues", [])
            if isinstance(i, dict) and i.get("severity", "blocking") == "blocking"
        }
        if codes == {"fallback_source_requires_review"}:
            sm.approve_audit()
            approved = True
    return {
        "story_id": story_id,
        "source_type": source_type,
        "source_url": safe_url,
        "audit_blocking_count": report["blocking_count"],
        "exemption_approved": approved,
    }


def correct_url_escape(store: HNStore, sm: RunStateMachine, story_id: int, old_url: str) -> dict[str, Any]:
    """Remove only a trailing backslash escape from an exact story URL."""
    story = store.get_story(story_id)
    if story is None or story.period != sm.period:
        raise ValueError(f"Story {story_id} not found in period {sm.period}")
    if story.news_url != old_url or not old_url.endswith("\\"):
        raise ValueError("URL escape repair requires exact match ending in a trailing backslash")
    fixed = validate_url(old_url[:-1])
    story.news_url = fixed
    if story.content_source_url == old_url:
        story.content_source_url = fixed
    store.upsert_story(story)
    sm.invalidate_audit()
    return {"story_id": story_id, "old_url": old_url, "new_url": fixed}


def skip_story(store: HNStore, sm: RunStateMachine, story_id: int, reason: str) -> dict[str, Any]:
    """Exclude one story explicitly with an auditable reason."""
    story = store.get_story(story_id)
    if story is None or story.period != sm.period:
        raise ValueError(f"Story {story_id} not found in period {sm.period}")
    story.skipped = True
    story.skip_reason = reason.strip()
    store.upsert_story(story)
    sm.invalidate_audit()
    return {"story_id": story_id, "skipped": True, "reason": story.skip_reason}


def repair_screenshot(
    store: HNStore,
    sm: RunStateMachine,
    story_id: int,
    *,
    omit: bool = False,
    failure_kind: str = "",
    replacement_image: Path | None = None,
    reason: str = "",
    user_confirmed: bool = False,
) -> dict[str, Any]:
    """Repair or policy-omit an inspected invalid screenshot without deleting evidence."""
    story = store.get_story(story_id)
    if story is None or story.period != sm.period:
        raise ValueError(f"Story {story_id} not found in period {sm.period}")
    if omit:
        if failure_kind in BLOCKED_CAPTURE_REASONS:
            approved_by = "publishing_policy"
            policy = BLOCKED_CAPTURE_POLICY
        elif user_confirmed:
            approved_by = "user"
            policy = ""
        else:
            raise ValueError("Omitting an unclassified screenshot failure requires --user-confirmed")
        store.replace_screenshot(story_id, None)
        store.record_screenshot_waiver(
            sm.period,
            sm.run_id,
            story_id,
            story.news_url,
            reason or f"Screenshot omitted: {failure_kind}",
            approved_by,
            policy=policy,
            failure_kind=failure_kind,
        )
        sm.export_snapshot()
        return {"story_id": story_id, "action": "omitted", "approved_by": approved_by, "failure_kind": failure_kind}

    if replacement_image is None or not Path(replacement_image).is_file():
        raise ValueError("replacement_image must point to an existing file")
    store.replace_screenshot(story_id, replacement_image, source_url=story.news_url)
    store.clear_screenshot_waiver(sm.period, sm.run_id, story_id)
    sm.export_snapshot()
    return {"story_id": story_id, "action": "replaced", "path": str(replacement_image)}


def record_keyword_decisions_from_receipt(
    store: HNStore,
    sm: RunStateMachine,
    receipt_path: Path,
    *,
    classification: str,
    decision: str,
    all_pending: bool = False,
    index: int | None = None,
) -> list[dict[str, Any]]:
    """Record exact keyword sentences directly from a check-story JSON receipt (PowerShell-safe)."""
    receipt = read_editorial_json(receipt_path)
    pending = receipt.get("pending_keywords")
    if not isinstance(pending, list) or not pending:
        return []
    targets = pending if all_pending else ([pending[index]] if index is not None else [pending[0]])
    recorded: list[dict[str, Any]] = []
    for entry in targets:
        kw = str(entry["keyword"])
        sentence = str(entry["sentence"])
        store.record_keyword_decision(sm.period, sm.run_id, kw, sentence, classification, decision)
        recorded.append({"keyword": kw, "sentence": sentence, "classification": classification})
    sm.export_snapshot()
    return recorded


def record_manual_astro_evidence(
    sm: RunStateMachine,
    commit_sha: str,
    astro_file: str,
) -> dict[str, Any]:
    """Record verified remote Astro push evidence."""
    evidence = {"commit": commit_sha, "file": astro_file, "verified_at": datetime.now().isoformat()}
    sm.run.manual_astro = evidence
    if "astro" not in sm.run.requested_targets:
        sm.run.requested_targets.append("astro")
    if "astro" not in sm.run.completed_targets:
        sm.run.completed_targets.append("astro")
    sm.store.update_run(sm.run)
    sm.export_snapshot()
    return evidence
