"""Individual deterministic post-publish review checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hn_publisher.editorial.audit import MIN_DISCUSSION_SUMMARY_LENGTH, MIN_SUMMARY_LENGTH
from hn_publisher.models import Stage, StageReceipt, Story
from hn_publisher.policy.keywords import keyword_locations
from hn_publisher.review.models import make_finding


def check_wechat_media_id(
    publish_summary: dict[str, Any],
    date_str: str,
    dry_run: bool,
) -> list[dict[str, Any]]:
    """Verify live publish returned a non-empty WeChat media_id."""
    if dry_run:
        return [make_finding(date_str, "wechat_media_id", "info", "Dry-run mode; media_id expected to be null")]
    media_id = publish_summary.get("wechat_media_id")
    if not media_id:
        return [make_finding(date_str, "wechat_media_id", "blocking", "WeChat media_id missing after live publish")]
    return [make_finding(date_str, "wechat_media_id", "info", f"WeChat media_id: {media_id}")]


def check_remote_readback(
    readback: dict[str, Any] | None,
    date_str: str,
    dry_run: bool,
) -> tuple[list[dict[str, Any]], str]:
    """Inspect automated remote draft readback verification."""
    if dry_run:
        return [make_finding(date_str, "remote_readback", "info", "Dry-run mode; remote readback skipped")], "dry_run"
    if not readback:
        return [make_finding(date_str, "remote_readback", "warning", "No remote readback recorded")], "missing"
    status = str(readback.get("status") or "unknown")
    if readback.get("verified") is True:
        img_cnt = readback.get("remote_image_count", 0)
        em_cnt = readback.get("unexpected_em_count", 0)
        leaks = readback.get("local_path_leaks", 0)
        return [
            make_finding(
                date_str,
                "remote_readback",
                "info",
                f"Remote WeChat draft verified ({img_cnt} images, {em_cnt} unexpected em, {leaks} local leaks)",
            )
        ], "verified"
    severity = "blocking" if status == "mismatch" else "warning"
    mismatches = "; ".join(str(m) for m in readback.get("mismatches", [])) or status
    return [make_finding(date_str, "remote_readback", severity, f"Remote draft readback {status}: {mismatches}")], status


def check_image_preflight(publish_summary: dict[str, Any], date_str: str) -> list[dict[str, Any]]:
    """Report WeChat image auto-compression and format-conversion counts."""
    stats = publish_summary.get("image_stats")
    if not isinstance(stats, dict):
        return []
    findings: list[dict[str, Any]] = []
    uploaded = int(stats.get("uploaded") or 0)
    compressed = int(stats.get("compressed") or 0)
    converted = int(stats.get("converted") or 0)
    cache_hits = int(stats.get("cache_hits") or 0)
    if compressed:
        findings.append(make_finding(date_str, "image_preflight", "info", f"{compressed} image(s) auto-compressed to <=1MB"))
    if converted:
        findings.append(make_finding(date_str, "image_preflight", "info", f"{converted} image(s) converted for WeChat"))
    if cache_hits:
        findings.append(make_finding(date_str, "image_preflight", "info", f"{cache_hits} image(s) reused from upload cache"))
    if not findings:
        findings.append(
            make_finding(
                date_str,
                "image_preflight",
                "info",
                f"All images OK (uploaded={uploaded}, compressed=0, converted=0, cache_hits=0)",
            )
        )
    return findings


def check_completeness(
    stories: list[Story],
    markdown_path: Path | None,
    date_str: str,
) -> list[dict[str, Any]]:
    """Verify every active story appears in the rendered Markdown."""
    if not stories:
        return [make_finding(date_str, "completeness", "blocking", "No active stories recorded for period")]
    if markdown_path is None or not markdown_path.is_file():
        return [make_finding(date_str, "completeness", "warning", "Rendered Markdown file unavailable for completeness check")]
    text = markdown_path.read_text(encoding="utf-8")
    missing = [s.id for s in stories if (s.title not in text and (not s.title_chs or s.title_chs not in text))]
    if missing:
        return [
            make_finding(
                date_str,
                "completeness",
                "blocking",
                f"Stories missing from rendered Markdown: {missing}",
                details={"missing_ids": missing},
            )
        ]
    return [make_finding(date_str, "completeness", "info", f"All {len(stories)} stories present in markdown")]


def check_keyword_review(
    markdown_path: Path | None,
    keywords: list[str],
    decisions: list[dict[str, Any]],
    date_str: str,
) -> list[dict[str, Any]]:
    """Verify every keyword-bearing sentence in rendered Markdown has a recorded decision."""
    if markdown_path is None or not markdown_path.is_file() or not keywords:
        return []
    text = markdown_path.read_text(encoding="utf-8")
    hits = keyword_locations(text, keywords, "rendered_markdown")
    if not hits:
        return [make_finding(date_str, "keyword_review", "info", "No keyword hits in rendered markdown")]
    accepted = {
        (str(d.get("keyword") or "").strip(), str(d.get("sentence") or "").strip())
        for d in decisions
        if d.get("classification") in {"positive", "neutral", "negative"} and d.get("decision")
    }
    unreviewed = [
        h
        for h in hits
        if (h["keyword"], h["sentence"]) not in accepted
        and not any((h["keyword"], alt) in accepted for alt in h.get("legacy_sentences", []))
    ]
    if unreviewed:
        return [
            make_finding(
                date_str,
                "keyword_review",
                "warning",
                f"{len(unreviewed)} keyword context(s) lack recorded decisions",
                details={"unreviewed": unreviewed[:10]},
            )
        ]
    return [make_finding(date_str, "keyword_review", "info", f"All {len(hits)} keyword context(s) have recorded decisions")]


def check_astro_output(
    requested_targets: list[str],
    render_summary: dict[str, Any],
    manual_astro: dict[str, Any] | None,
    date_str: str,
) -> tuple[list[dict[str, Any]], str]:
    """Report Astro status; omit warnings when Astro was not requested."""
    if "astro" not in requested_targets and not manual_astro and not render_summary.get("astro_file"):
        return [make_finding(date_str, "astro_output", "info", "Astro not requested for this run")], "not_requested"
    if manual_astro and manual_astro.get("commit"):
        return [make_finding(date_str, "astro_output", "info", f"Astro pushed: {manual_astro['commit']}")], "pushed"
    if render_summary.get("astro_file"):
        return [make_finding(date_str, "astro_output", "info", f"Astro rendered: {render_summary['astro_file']}")], "rendered"
    reason = render_summary.get("astro_skip_reason") or "missing"
    return [make_finding(date_str, "astro_output", "warning", f"Astro incomplete: {reason}")], "skipped"


def check_summary_quality(stories: list[Story], date_str: str) -> list[dict[str, Any]]:
    """Verify non-exemptible article and discussion summary length minima and report ranges."""
    findings: list[dict[str, Any]] = []
    content_lens: list[int] = []
    discuss_lens: list[int] = []
    for s in stories:
        clen = len(s.content_summary.strip())
        dlen = len(s.discuss_summary.strip())
        content_lens.append(clen)
        discuss_lens.append(dlen)
        if clen < MIN_SUMMARY_LENGTH:
            findings.append(
                make_finding(date_str, "summary_quality", "blocking", f"Story {s.id} content_summary too short ({clen} < {MIN_SUMMARY_LENGTH})")
            )
        if dlen < MIN_DISCUSSION_SUMMARY_LENGTH:
            findings.append(
                make_finding(date_str, "summary_quality", "blocking", f"Story {s.id} discuss_summary too short ({dlen} < {MIN_DISCUSSION_SUMMARY_LENGTH})")
            )
    if not findings and content_lens and discuss_lens:
        findings.append(
            make_finding(
                date_str,
                "summary_quality",
                "info",
                f"Summary lengths OK: content {min(content_lens)}-{max(content_lens)}, discussion {min(discuss_lens)}-{max(discuss_lens)}",
            )
        )
    return findings


def check_stage_receipts(receipts: list[StageReceipt], date_str: str) -> list[dict[str, Any]]:
    """Distinguish dry-run preflights from genuine content revisions or failures."""
    findings: list[dict[str, Any]] = []
    by_stage: dict[str, list[StageReceipt]] = {}
    for r in receipts:
        by_stage.setdefault(r.stage, []).append(r)

    pub_attempts = by_stage.get(Stage.PUBLISHING.value, [])
    if len(pub_attempts) > 1:
        dry_runs = [r for r in pub_attempts if r.output_summary.get("dry_run")]
        lives = [r for r in pub_attempts if not r.output_summary.get("dry_run")]
        if len(lives) == 1 and dry_runs:
            findings.append(
                make_finding(date_str, "stage_retry", "info", "Publishing had dry_run_preflight before live upload")
            )
        elif len(lives) > 1:
            findings.append(
                make_finding(date_str, "stage_retry", "warning", f"Publishing ran live {len(lives)} times")
            )

    for stage_name, attempts in sorted(by_stage.items()):
        failed = [r for r in attempts if not r.success]
        if failed and attempts[-1].success:
            findings.append(
                make_finding(date_str, "stage_recovered", "info", f"{stage_name} recovered after {len(failed)} failure(s)")
            )
        elif failed:
            findings.append(
                make_finding(date_str, "stage_failure", "blocking", f"{stage_name} ended in failure: {attempts[-1].error}")
            )
    return findings
