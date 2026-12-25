"""Incremental source-bound story checks, slim draft-plan export, and recap assembly."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from hn_publisher.editorial.audit import NON_EXEMPTIBLE_CODES, audit_exemption_matches, run_audit
from hn_publisher.models import Story
from hn_publisher.policy.headline import RECAP_HEADLINE_LIMIT, validate_recap_headline
from hn_publisher.policy.keywords import keyword_locations
from hn_publisher.policy.visual_policy import has_saved_github_preview, is_github_page_url, screenshot_waiver_authorized
from hn_publisher.storage.db import HNStore
from publisher_core.lock import atomic_write_json

REVIEW_FIELDS: tuple[str, ...] = (
    "source_fidelity",
    "discussion_fidelity",
    "title_accuracy",
    "readability",
)

_GITHUB_CHROME_PATTERNS = (
    re.compile(r"Skip to content.*?Sign up", re.DOTALL | re.IGNORECASE),
    re.compile(r"Footer\s+©\s+\d{4}\s+GitHub.*$", re.DOTALL | re.IGNORECASE),
)


def read_editorial_json(path: Path) -> dict[str, Any]:
    """Read an editorial JSON object, tolerating Windows UTF-8 BOM."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read editorial JSON {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Editorial JSON must be an object: {path}")
    return data


def _fingerprint(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def story_visible_text(item: dict[str, Any]) -> str:
    """Build visible heading + summary text matching publication keyword review."""
    return "\n\n".join(
        (f"## {item['title_chs']}", item["content_summary"], item["discuss_summary"])
    )


def strip_github_chrome(text: str) -> str:
    """Remove repetitive GitHub navigation and footer boilerplate."""
    cleaned = text
    for pat in _GITHUB_CHROME_PATTERNS:
        cleaned = pat.sub("", cleaned)
    return cleaned.strip()


def _source_fingerprint(story: Story) -> str:
    return _fingerprint(
        {
            "id": story.id,
            "news_url": story.news_url,
            "article_content": story.article_content,
            "discussion_content": story.discussion_content,
            "content_source_type": story.content_source_type,
            "content_source_url": story.content_source_url,
        }
    )


def _draft_fingerprint(item: dict[str, Any]) -> str:
    return _fingerprint(
        {
            "id": item["id"],
            "title_chs": item["title_chs"],
            "content_summary": item["content_summary"],
            "discuss_summary": item["discuss_summary"],
        }
    )


def _check_receipt_path(codex_dir: Path, period: str, run_id: str, story_id: int) -> Path:
    return codex_dir / "story_checks" / period / run_id / f"story_{story_id}.json"


def _normalize_story_draft(raw: dict[str, Any]) -> dict[str, Any]:
    story_id = raw.get("id")
    if not isinstance(story_id, int):
        raise ValueError("Story draft requires integer 'id'")
    title_chs = str(raw.get("title_chs") or "").strip()
    content_summary = str(raw.get("content_summary") or "").strip()
    discuss_summary = str(raw.get("discuss_summary") or "").strip()
    if not title_chs:
        raise ValueError(f"Story {story_id} requires non-empty title_chs")
    return {
        "id": story_id,
        "title_chs": title_chs,
        "content_summary": content_summary,
        "discuss_summary": discuss_summary,
        "discuss_summary_source_type": str(raw.get("discuss_summary_source_type") or "").strip(),
        "discuss_summary_source_url": str(raw.get("discuss_summary_source_url") or "").strip(),
    }


def _pending_keywords_for_item(
    store: HNStore,
    period: str,
    item: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    warnings = keyword_locations(
        story_visible_text(item),
        store.get_illegal_keywords(),
        f"story:{item['id']}",
    )
    accepted = {
        (str(d["keyword"]).strip(), str(d["sentence"]).strip())
        for d in store.list_keyword_decisions(period)
        if d.get("classification") in {"positive", "neutral", "negative"} and d.get("decision")
    }
    pending = [
        w
        for w in warnings
        if (w["keyword"], w["sentence"]) not in accepted
        and not any((w["keyword"], alt) in accepted for alt in w.get("legacy_sentences", []))
    ]
    return warnings, pending


def check_story(
    store: HNStore,
    codex_dir: Path,
    period: str,
    item_file: Path,
) -> dict[str, Any]:
    """Validate one story draft against current DB evidence and save its receipt."""
    run = store.get_or_create_run(period)
    raw = read_editorial_json(item_file)
    item = _normalize_story_draft(raw)
    story = store.get_story(item["id"])
    if story is None or story.period != period or story.skipped:
        raise ValueError(f"Story {item['id']} is not active in period {period}")

    report = run_audit(
        store,
        period,
        phase="strict",
        story_ids=(story.id,),
        summary_overrides={story.id: item},
    )
    exemption = run.audit_exemption
    exempt_snapshot = (
        exemption.get("issue_snapshot", [])
        if audit_exemption_matches(exemption, run.audit_report or {})
        else []
    )
    unapproved = [
        i
        for i in report["issues"]
        if i.get("severity", "blocking") == "blocking"
        and (i.get("code") in NON_EXEMPTIBLE_CODES or i not in exempt_snapshot)
    ]

    review = raw.get("editorial_review") if isinstance(raw.get("editorial_review"), dict) else {}
    pending_editorial = [f for f in REVIEW_FIELDS if review.get(f) is not True]
    kw_warnings, pending_kw = _pending_keywords_for_item(store, period, item)

    passed = not unapproved and not pending_editorial and not pending_kw
    receipt_path = _check_receipt_path(codex_dir, period, run.run_id, story.id)
    receipt = {
        "period": period,
        "run_id": run.run_id,
        "story_id": story.id,
        "checked_at": datetime.now().isoformat(),
        "item_file": str(item_file),
        "source_fingerprint": _source_fingerprint(story),
        "draft_fingerprint": _draft_fingerprint(item),
        "item": item,
        "lengths": {
            "title_chs": len(item["title_chs"]),
            "content_summary": len(item["content_summary"]),
            "discuss_summary": len(item["discuss_summary"]),
        },
        "blocking_issues": unapproved,
        "pending_editorial": pending_editorial,
        "keyword_warnings": kw_warnings,
        "pending_keywords": pending_kw,
        "passed": passed,
    }
    atomic_write_json(receipt_path, receipt)
    return {
        "story_id": story.id,
        "passed": passed,
        "receipt_file": str(receipt_path),
        "lengths": receipt["lengths"],
        "blocking_issues": unapproved,
        "pending_editorial": pending_editorial,
        "pending_keywords": pending_kw,
    }


def check_stories_dir(
    store: HNStore,
    codex_dir: Path,
    period: str,
    stories_dir: Path,
) -> dict[str, Any]:
    """Batch-check every story_*.json inside *stories_dir* in one process."""
    files = sorted(stories_dir.glob("story_*.json"))
    results = [check_story(store, codex_dir, period, f) for f in files]
    return {
        "period": period,
        "total": len(results),
        "passed": sum(1 for r in results if r["passed"]),
        "failed": [r["story_id"] for r in results if not r["passed"]],
        "results": results,
    }


def _visual_ready(story: Story, waivers: list[dict[str, Any]], run_id: str) -> tuple[bool, str]:
    if not story.news_url:
        return True, "no_url"
    if is_github_page_url(story.news_url):
        card = story.github_preview_path
        if has_saved_github_preview(card, story.id):
            return True, "github_preview"
        return False, "missing_github_preview"
    shot = story.screenshot_path
    if shot and Path(shot).is_file():
        return True, "screenshot"
    for w in waivers:
        if (
            int(w.get("story_id", -1)) == story.id
            and w.get("news_url") == story.news_url
            and screenshot_waiver_authorized(w, run_id)
        ):
            return True, f"waived:{w.get('failure_kind') or 'user'}"
    return False, "missing_screenshot"


def story_status(store: HNStore, codex_dir: Path, period: str) -> dict[str, Any]:
    """Compute overall readiness of every active story in *period*."""
    run = store.get_or_create_run(period)
    stories = store.list_stories(period, include_skipped=False)
    waivers = store.list_screenshot_waivers(period, run_id=run.run_id)
    rows: list[dict[str, Any]] = []
    ready_all = bool(stories)

    for s in stories:
        rpath = _check_receipt_path(codex_dir, period, run.run_id, s.id)
        check_ok = False
        stale = False
        title_len = len(s.title_chs)
        if rpath.is_file():
            rec = read_editorial_json(rpath)
            if rec.get("source_fingerprint") != _source_fingerprint(s):
                stale = True
            else:
                check_ok = bool(rec.get("passed"))
                title_len = int(rec.get("lengths", {}).get("title_chs", title_len))
        vis_ok, vis_state = _visual_ready(s, waivers, run.run_id)
        story_ready = check_ok and not stale and vis_ok
        if not story_ready:
            ready_all = False
        rows.append(
            {
                "id": s.id,
                "rank": s.rank,
                "check_passed": check_ok,
                "stale": stale,
                "visual_status": vis_state,
                "visual_ready": vis_ok,
                "title_chs_length": title_len,
                "needs_recap_headline": title_len > RECAP_HEADLINE_LIMIT,
                "ready": story_ready,
            }
        )
    return {"period": period, "run_id": run.run_id, "ready": ready_all, "stories": rows}


def assemble_plan(
    store: HNStore,
    codex_dir: Path,
    period: str,
    selection_file: Path,
    output_file: Path,
) -> dict[str, Any]:
    """Assemble checked stories unchanged into a manual recap plan (zero LLM calls)."""
    run = store.get_or_create_run(period)
    status = story_status(store, codex_dir, period)
    if not status["ready"]:
        not_ready = [s["id"] for s in status["stories"] if not s["ready"]]
        raise ValueError(f"Cannot assemble plan; stories not ready: {not_ready}")

    sel = read_editorial_json(selection_file)
    tags = sel.get("tags")
    ordered_ids = sel.get("ordered_ids")
    if not isinstance(tags, list) or len(tags) != 4 or not all(str(t).strip() for t in tags):
        raise ValueError("selection_file must provide exactly 4 non-empty tags")
    active_ids = {int(s["id"]) for s in status["stories"]}
    if not isinstance(ordered_ids, list) or set(ordered_ids) != active_ids or len(ordered_ids) != len(active_ids):
        raise ValueError("ordered_ids must include every active story exactly once")

    items: list[dict[str, Any]] = []
    for sid in ordered_ids:
        rec = read_editorial_json(_check_receipt_path(codex_dir, period, run.run_id, int(sid)))
        items.append(rec["item"])

    recap_headline_raw = sel.get("recap_headline")
    recap_headline = validate_recap_headline(str(recap_headline_raw)) if recap_headline_raw else None
    plan = {
        "period": period,
        "run_id": run.run_id,
        "assembled_at": datetime.now().isoformat(),
        "tags": [str(t).strip() for t in tags],
        "ordered_ids": [int(i) for i in ordered_ids],
        "recap_headline": recap_headline,
        "items": items,
    }
    atomic_write_json(output_file, plan)
    return plan


def export_draft_plan(
    store: HNStore,
    period: str,
    *,
    article_chars: int = 6000,
    discussion_chars: int = 3000,
) -> dict[str, Any]:
    """Export a slim editorial pack with GitHub boilerplate stripped and bounded excerpts."""
    stories = store.list_stories(period, include_skipped=False)
    items: list[dict[str, Any]] = []
    for s in stories:
        raw_article = strip_github_chrome(s.article_content) if is_github_page_url(s.news_url) else s.article_content
        # Deduplicate HN self-post discussion excerpt when it repeats article text.
        disc = s.discussion_content
        if disc and raw_article and disc.strip() == raw_article.strip():
            disc = ""
        items.append(
            {
                "id": s.id,
                "rank": s.rank,
                "title": s.title,
                "news_url": s.news_url,
                "discuss_url": s.discuss_url,
                "content_source_type": s.content_source_type,
                "content_source_url": s.content_source_url,
                "article_excerpt": raw_article[:article_chars],
                "article_truncated": len(raw_article) > article_chars,
                "article_length": len(raw_article),
                "discussion_excerpt": disc[:discussion_chars],
                "discussion_truncated": len(disc) > discussion_chars,
                "discussion_archive_file": s.discussion_archive_file,
                "asset_count": len(s.assets),
            }
        )
    return {"period": period, "story_count": len(items), "stories": items}


def show_story(
    store: HNStore,
    story_id: int,
    *,
    offset: int = 0,
    limit: int = 4000,
    field: str = "article_content",
) -> dict[str, Any]:
    """Read a bounded slice of one story's stored text."""
    story = store.get_story(story_id)
    if story is None:
        raise ValueError(f"Story {story_id} not found")
    if field not in {"article_content", "discussion_content", "content_summary", "discuss_summary"}:
        raise ValueError(f"Unsupported story field: {field}")
    text = str(getattr(story, field))
    return {
        "id": story.id,
        "field": field,
        "total_length": len(text),
        "offset": offset,
        "chunk": text[offset : offset + limit],
        "has_more": offset + limit < len(text),
    }
