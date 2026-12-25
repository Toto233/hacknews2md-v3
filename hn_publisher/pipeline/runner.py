"""Locked stage orchestrator enforcing visual, editorial, and duplicate-draft gates."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from hn_publisher.editorial.audit import audit_exemption_matches, run_audit
from hn_publisher.editorial.cover import center_crop_21_9, create_share_preview, generate_deterministic_cover
from hn_publisher.editorial.render import render_daily_article
from hn_publisher.editorial.story_checks import read_editorial_json, story_status
from hn_publisher.models import Stage
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.policy.visual_policy import (
    has_saved_github_preview,
    is_github_page_url,
    screenshot_waiver_authorized,
)
from hn_publisher.storage.db import HNStore
from publisher_core.config import load_deployment_settings
from publisher_core.lock import file_lock
from publisher_core.wechat.publication import (
    WeChatClient,
    preview_markdown,
    publish_markdown_draft,
    verify_published_markdown_draft,
)


class GateError(RuntimeError):
    """Raised when a mandatory publishing gate blocks execution."""


def require_visual_gate(store: HNStore, sm: RunStateMachine) -> list[dict[str, Any]]:
    """Require GitHub official sharing card, screenshot, or authorized scoped waiver."""
    stories = store.list_stories(sm.period, include_skipped=False)
    waivers = store.list_screenshot_waivers(sm.period, run_id=sm.run_id)
    unresolved: list[str] = []
    used_waivers: list[dict[str, Any]] = []

    for s in stories:
        if not s.news_url:
            continue
        if is_github_page_url(s.news_url):
            if not has_saved_github_preview(s.github_preview_path, s.id):
                unresolved.append(f"{s.id}: missing GitHub sharing card ({s.news_url})")
            continue
        if s.screenshot_path and Path(s.screenshot_path).is_file():
            continue
        matched = next(
            (
                w
                for w in waivers
                if int(w.get("story_id", -1)) == s.id
                and w.get("news_url") == s.news_url
                and screenshot_waiver_authorized(w, sm.run_id)
            ),
            None,
        )
        if matched:
            used_waivers.append(matched)
        else:
            unresolved.append(f"{s.id}: missing screenshot ({s.news_url})")

    if unresolved:
        raise GateError("Visual gate failed: " + "; ".join(unresolved))
    return used_waivers


def _require_audit_ready(store: HNStore, sm: RunStateMachine, *, phase: str) -> dict[str, Any]:
    report = run_audit(store, sm.period, phase=phase)
    sm.record_audit_report(report)
    if report["blocking_count"] > 0 and not audit_exemption_matches(sm.run.audit_exemption, report):
        raise GateError(f"Audit ({phase}) blocked with {report['blocking_count']} unapproved issue(s)")
    return report


def _existing_wechat_media_id(store: HNStore, period: str) -> str | None:
    for r in reversed(store.list_receipts(period, stage=Stage.PUBLISHING.value)):
        mid = r.output_summary.get("wechat_media_id")
        if r.success and mid and not r.output_summary.get("dry_run"):
            return str(mid)
    return None


def apply_plan(store: HNStore, sm: RunStateMachine, plan_file: Path, *, codex_dir: Path) -> dict[str, Any]:
    """Apply a verified manual plan into SQLite stories under the run lock."""
    started = datetime.now().isoformat()
    plan = read_editorial_json(plan_file)
    status = story_status(store, codex_dir, sm.period)
    if not status["ready"]:
        raise GateError("Cannot apply plan; story checks are incomplete or stale")

    for item in plan["items"]:
        story = store.get_story(int(item["id"]))
        if story is None or story.period != sm.period:
            raise GateError(f"Planned story {item['id']} missing in period {sm.period}")
        story.title_chs = str(item["title_chs"])
        story.content_summary = str(item["content_summary"])
        story.discuss_summary = str(item["discuss_summary"])
        if item.get("discuss_summary_source_type"):
            story.discuss_summary_source_type = str(item["discuss_summary_source_type"])
        if item.get("discuss_summary_source_url"):
            story.discuss_summary_source_url = str(item["discuss_summary_source_url"])
        store.upsert_story(story)

    summary = {"plan_file": str(plan_file), "item_count": len(plan["items"])}
    sm.record_receipt(Stage.APPLYING, started_at=started, finished_at=datetime.now().isoformat(), success=True, output_summary=summary)
    return summary


def execute_render(
    store: HNStore,
    sm: RunStateMachine,
    output_dir: Path,
    plan_file: Path,
    *,
    targets: tuple[str, ...] = ("wechat",),
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Enforce strict audit and render daily Markdown/HTML (Astro opt-in only)."""
    started = datetime.now().isoformat()
    _require_audit_ready(store, sm, phase="strict")
    plan = read_editorial_json(plan_file)
    astro_enabled = "astro" in targets
    settings = load_deployment_settings(project_root)
    result = render_daily_article(
        store,
        output_dir,
        sm.period,
        plan,
        astro_enabled=astro_enabled,
        astro_repo=settings.astro_repo,
        astro_blog_subdir=settings.astro_blog_subdir,
    )
    sm.run.requested_targets = list(targets)
    sm.store.update_run(sm.run)
    sm.record_receipt(
        Stage.RENDERING,
        started_at=started,
        finished_at=datetime.now().isoformat(),
        success=bool(result["render_verification"]["ok"]),
        output_summary=result,
        artifacts=[result["markdown_file"], result["html_file"]],
    )
    return result


def execute_cover(
    sm: RunStateMachine,
    markdown_path: Path,
    *,
    mode: str = "deterministic",
    cover_image: Path | None = None,
    crop_21_9: bool = False,
    output_image: Path | None = None,
    display_title: str | None = None,
) -> dict[str, Any]:
    """Register an external cover (with optional pure 21:9 crop) or build a fallback cover."""
    started = datetime.now().isoformat()
    if mode == "external":
        if cover_image is None or not Path(cover_image).is_file():
            raise GateError("--mode external requires an existing --cover-image")
        final_cover = center_crop_21_9(cover_image, output_image) if crop_21_9 else Path(cover_image)
    else:
        final_cover = generate_deterministic_cover(markdown_path, output_path=output_image, title_override=display_title)

    share_preview = create_share_preview(final_cover)
    summary = {
        "mode": mode,
        "cover_image": str(final_cover),
        "share_preview_image": str(share_preview),
        "cropped_21_9": crop_21_9,
        "display_title": display_title,
    }
    sm.record_receipt(
        Stage.COVERING,
        started_at=started,
        finished_at=datetime.now().isoformat(),
        success=True,
        output_summary=summary,
        artifacts=[str(final_cover), str(share_preview)],
    )
    return summary


def execute_publish(
    store: HNStore,
    sm: RunStateMachine,
    markdown_path: Path,
    *,
    cover_image: Path | None = None,
    targets: tuple[str, ...] = ("wechat",),
    dry_run: bool = False,
    new_draft: bool = False,
    client: WeChatClient | None = None,
    project_root: Path | None = None,
    cache_db: Path | None = None,
) -> dict[str, Any]:
    """Enforce gates + duplicate guard, publish to WeChat draft, and verify UTF-8 readback."""
    lock_path = sm.job_dir / f".lock_{sm.period}"
    with file_lock(lock_path):
        started = datetime.now().isoformat()
        _require_audit_ready(store, sm, phase="strict")
        waivers = require_visual_gate(store, sm)

        if "wechat" in targets and not dry_run and not new_draft:
            existing = _existing_wechat_media_id(store, sm.period)
            if existing:
                raise GateError(
                    f"WeChat draft already published for {sm.period} (media_id={existing}). "
                    "Pass --new-draft to intentionally create another draft."
                )

        if dry_run:
            preview = preview_markdown(markdown_path, cover_path=cover_image)
            summary = {
                "dry_run": True,
                "targets": list(targets),
                "wechat_media_id": None,
                "preview": preview,
                "waived_screenshots": len(waivers),
            }
            sm.record_receipt(
                Stage.PUBLISHING,
                started_at=started,
                finished_at=datetime.now().isoformat(),
                success=bool(preview["ok"]),
                output_summary=summary,
            )
            return summary

        pub = publish_markdown_draft(
            markdown_path,
            cover_path=cover_image,
            client=client,
            project_root=project_root,
            cache_db=cache_db,
            verify_readback=True,
        )
        sm.run.requested_targets = list(targets)
        if "wechat" not in sm.run.completed_targets:
            sm.run.completed_targets.append("wechat")
        if pub.readback is not None:
            sm.run.remote_readback = pub.readback.to_dict()
        sm.run.status = Stage.DONE.value
        sm.store.update_run(sm.run)

        summary = {
            "dry_run": False,
            "targets": list(targets),
            "wechat_media_id": pub.media_id,
            "thumb_media_id": pub.thumb_media_id,
            "local_image_count": pub.local_image_count,
            "image_stats": dict(pub.image_stats),
            "remote_readback_status": pub.readback.status if pub.readback else None,
            "waived_screenshots": len(waivers),
        }
        sm.record_receipt(
            Stage.PUBLISHING,
            started_at=started,
            finished_at=datetime.now().isoformat(),
            success=True,
            output_summary=summary,
            artifacts=[str(markdown_path)],
        )
        return summary


def _latest_live_publish_summary(store: HNStore, period: str) -> dict[str, Any]:
    for r in reversed(store.list_receipts(period, stage=Stage.PUBLISHING.value)):
        if r.success and r.output_summary.get("wechat_media_id") and not r.output_summary.get("dry_run"):
            return r.output_summary
    return {}


def execute_verify_draft(
    store: HNStore,
    sm: RunStateMachine,
    markdown_path: Path,
    client: WeChatClient,
    *,
    media_id: str | None = None,
    expected_thumb_media_id: str | None = None,
) -> dict[str, Any]:
    """Re-verify an existing remote WeChat draft without creating a new draft."""
    live_summary = _latest_live_publish_summary(store, sm.period)
    mid = media_id or str(live_summary.get("wechat_media_id") or "")
    if not mid:
        raise GateError(f"No published WeChat media_id recorded for {sm.period}")
    thumb_id = expected_thumb_media_id or (
        str(live_summary["thumb_media_id"]) if live_summary.get("thumb_media_id") else None
    )
    readback = verify_published_markdown_draft(
        client,
        mid,
        markdown_path,
        expected_thumb_media_id=thumb_id,
    )
    sm.run.remote_readback = readback.to_dict()
    sm.store.update_run(sm.run)
    sm.export_snapshot()
    return readback.to_dict()
