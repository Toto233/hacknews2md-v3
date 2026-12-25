"""Post-publish review runner and compact --brief formatter."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from hn_publisher.models import Stage
from hn_publisher.review.checks import (
    check_astro_output,
    check_completeness,
    check_image_preflight,
    check_keyword_review,
    check_remote_readback,
    check_stage_receipts,
    check_summary_quality,
    check_wechat_media_id,
)
from hn_publisher.review.models import finding_key
from hn_publisher.review.snapshots import (
    append_jsonl,
    classify_recommendation_maturity,
    load_previous_issue_keys,
    write_latest_snapshot,
)
from hn_publisher.storage.db import HNStore


def run_post_publish_review(
    store: HNStore,
    output_dir: Path,
    period: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run all deterministic post-publish review checks from SQLite single source of truth."""
    reviews_dir = output_dir / "reviews"
    jsonl_path = reviews_dir / f"run_review_{period}.jsonl"
    snapshot_path = reviews_dir / f"run_review_latest_{period}.json"

    run = store.get_or_create_run(period)
    stories = store.list_stories(period, include_skipped=False)
    receipts = store.list_receipts(period)
    pub_receipt = store.latest_receipt(period, Stage.PUBLISHING.value)
    render_receipt = store.latest_receipt(period, Stage.RENDERING.value)
    pub_summary = pub_receipt.output_summary if pub_receipt else {}
    render_summary = render_receipt.output_summary if render_receipt else {}
    effective_dry_run = dry_run or bool(pub_summary.get("dry_run"))
    md_raw = render_summary.get("markdown_file")
    markdown_path = Path(str(md_raw)) if md_raw else None

    prev_keys = load_previous_issue_keys(snapshot_path)
    findings: list[dict[str, Any]] = []
    findings.extend(check_stage_receipts(receipts, period))
    findings.extend(check_wechat_media_id(pub_summary, period, effective_dry_run))
    rb_findings, rb_status = check_remote_readback(run.remote_readback, period, effective_dry_run)
    findings.extend(rb_findings)
    findings.extend(check_image_preflight(pub_summary, period))
    findings.extend(
        check_keyword_review(
            markdown_path,
            store.get_illegal_keywords(),
            store.list_keyword_decisions(period),
            period,
        )
    )
    findings.extend(check_completeness(stories, markdown_path, period))
    findings.extend(check_summary_quality(stories, period))
    astro_findings, astro_status = check_astro_output(
        run.requested_targets, render_summary, run.manual_astro, period
    )
    findings.extend(astro_findings)

    blocking_count = sum(1 for f in findings if f.get("severity") == "blocking")
    warning_count = sum(1 for f in findings if f.get("severity") == "warning")
    new_findings = [
        f
        for f in findings
        if f.get("severity") in {"warning", "blocking"} and finding_key(f) not in prev_keys
    ]

    recommendations = sorted(
        {
            f"Investigate recurring {f['check']}"
            for f in findings
            if f.get("severity") in {"warning", "blocking"}
        }
    )
    observations, candidates = classify_recommendation_maturity(reviews_dir, period, recommendations)
    compact_safe = blocking_count == 0

    daily_summary = {
        "date": period,
        "status": run.status,
        "story_count": len(stories),
        "wechat_media_id": pub_summary.get("wechat_media_id"),
        "remote_readback_status": rb_status,
        "astro_status": astro_status,
        "astro_commit": (run.manual_astro or {}).get("commit"),
        "blocking_count": blocking_count,
        "warning_count": warning_count,
        "observations": observations,
        "candidates": candidates,
        "compact_safe": compact_safe,
        "compact_message": "本轮已结束，适合执行 /compact" if compact_safe else "存在阻断问题，暂缓 /compact",
    }
    snapshot = {
        "date": period,
        "generated_at": datetime.now().isoformat(),
        "blocking_count": blocking_count,
        "warning_count": warning_count,
        "new_findings": new_findings,
        "findings": findings,
        "recommendations": recommendations,
        "daily_summary": daily_summary,
    }

    trail_records = [f for f in findings if f.get("severity") in {"warning", "blocking"}]
    if trail_records:
        append_jsonl(jsonl_path, trail_records)
    write_latest_snapshot(snapshot_path, snapshot)
    return {**snapshot, "jsonl_path": str(jsonl_path), "snapshot_path": str(snapshot_path)}


def format_brief_review(result: dict[str, Any]) -> dict[str, Any]:
    """Return compact completion JSON omitting verbose info-level findings."""
    summary = result["daily_summary"]
    active = [f for f in result["findings"] if f.get("severity") in {"warning", "blocking"}]
    return {
        "date": result["date"],
        "status": summary["status"],
        "story_count": summary["story_count"],
        "wechat_media_id": summary["wechat_media_id"],
        "remote_readback_status": summary["remote_readback_status"],
        "astro_status": summary["astro_status"],
        "blocking_count": result["blocking_count"],
        "warning_count": result["warning_count"],
        "new_finding_count": len(result.get("new_findings", [])),
        "compact_safe": summary["compact_safe"],
        "active_issues": active,
    }
