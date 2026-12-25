"""Pipeline stage CLI commands: fetch, collect, capture-screenshots, prepare, build, apply, render, cover, publish, verify-draft."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import click

from hn_publisher.acquisition.collector import collect_period_stories
from hn_publisher.acquisition.hn_front import FrontFetchError, fetch_front_stories, fetch_stories_by_ids
from hn_publisher.acquisition.screenshots import run_playwright_capture_stage
from hn_publisher.cli.context import CLIContext, normalize_period
from hn_publisher.editorial.audit import audit_exemption_matches, run_audit
from hn_publisher.editorial.story_checks import assemble_plan, export_draft_plan
from hn_publisher.models import Stage
from hn_publisher.pipeline.runner import (
    GateError,
    apply_plan,
    execute_cover,
    execute_publish,
    execute_render,
    execute_verify_draft,
)
from hn_publisher.pipeline.state import RunStateMachine
from publisher_core.config import load_wechat_config
from publisher_core.lock import LockError, atomic_write_json, file_lock
from publisher_core.wechat.client import WeChatClient


def register(group: click.Group) -> None:
    """Register pipeline Click commands on *group*."""

    @group.command("fetch")
    @click.option("--date", "date_value", default=None)
    @click.option("--limit", type=int, default=10, show_default=True)
    @click.option("--html-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
    @click.option("--front-ids", default=None, help="Comma-separated ordered HN /front IDs.")
    @click.option("--restart", is_flag=True, help="Back up DB and replace today's stories ignoring history.")
    @click.pass_obj
    def fetch_cmd(
        ctx: CLIContext,
        date_value: str | None,
        limit: int,
        html_file: Path | None,
        front_ids: str | None,
        restart: bool,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        started = datetime.now().isoformat()
        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                if front_ids:
                    ids = [int(x.strip()) for x in front_ids.split(",") if x.strip().isdigit()]
                    stories = fetch_stories_by_ids(ids, store, period, limit=limit, ignore_history=restart)
                else:
                    html_text = html_file.read_text(encoding="utf-8") if html_file else None
                    stories = fetch_front_stories(store, period, limit=limit, html_text=html_text, ignore_history=restart)
                if restart:
                    store.restart_period(period, stories)
                else:
                    for s in stories:
                        store.upsert_story(s)
                sm.force_status(Stage.FETCHING)
                sm.record_receipt(
                    Stage.FETCHING,
                    started_at=started,
                    finished_at=datetime.now().isoformat(),
                    success=True,
                    output_summary={"count": len(stories), "restart": restart, "ids": [s.id for s in stories]},
                )
        except (FrontFetchError, LockError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps({"period": period, "count": len(stories), "ids": [s.id for s in stories]}, ensure_ascii=False))

    @group.command("collect")
    @click.option("--date", "date_value", default=None)
    @click.option("--only-missing", is_flag=True, help="Re-collect only incomplete stories.")
    @click.option("--max-images", type=click.IntRange(1, 5), default=3, show_default=True)
    @click.option("--concurrency", type=click.IntRange(1, 6), default=3, show_default=True)
    @click.pass_obj
    def collect_cmd(
        ctx: CLIContext,
        date_value: str | None,
        only_missing: bool,
        max_images: int,
        concurrency: int,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                summary = collect_period_stories(
                    store,
                    sm,
                    ctx.images_dir,
                    ctx.codex_dir / "discussions",
                    only_missing=only_missing,
                    max_images=max_images,
                    concurrency=concurrency,
                )
        except (LockError, ValueError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(summary, ensure_ascii=False))

    @group.command("capture-screenshots")
    @click.option("--date", "date_value", default=None)
    @click.option("--rerun", is_flag=True, help="Recapture screenshots even if files already exist.")
    @click.pass_obj
    def capture_cmd(ctx: CLIContext, date_value: str | None, rerun: bool) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        sheet_path = ctx.codex_dir / "contact_sheets" / f"contact_sheet_{period}.jpg"
        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                summary = run_playwright_capture_stage(
                    store,
                    sm,
                    ctx.images_dir,
                    ctx.codex_dir / "capture_evidence",
                    sheet_path,
                    rerun=rerun,
                )
        except (LockError, ValueError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(summary, ensure_ascii=False))

    @group.command("prepare")
    @click.option("--date", "date_value", default=None)
    @click.option("--limit", type=int, default=10, show_default=True)
    @click.option("--max-images", type=click.IntRange(1, 5), default=3, show_default=True)
    @click.option("--concurrency", type=click.IntRange(1, 6), default=3, show_default=True)
    @click.option("--html-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
    @click.option("--front-ids", default=None, help="Comma-separated ordered HN /front IDs.")
    @click.option("--rerun", is_flag=True, help="Force refetch/recollect/recapture even if present.")
    @click.pass_obj
    def prepare_cmd(
        ctx: CLIContext,
        date_value: str | None,
        limit: int,
        max_images: int,
        concurrency: int,
        html_file: Path | None,
        front_ids: str | None,
        rerun: bool,
    ) -> None:
        """One-shot daily prep: fetch -> collect -> capture-screenshots -> audit(pre-plan) -> draft_plan."""
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        sheet_path = ctx.codex_dir / "contact_sheets" / f"contact_sheet_{period}.jpg"
        draft_path = ctx.codex_dir / f"draft_plan_{period}.json"

        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                existing = store.list_stories(period, include_skipped=False)
                if rerun or not existing:
                    started = datetime.now().isoformat()
                    if front_ids:
                        ids = [int(x.strip()) for x in front_ids.split(",") if x.strip().isdigit()]
                        stories = fetch_stories_by_ids(ids, store, period, limit=limit, ignore_history=rerun)
                    else:
                        html_text = html_file.read_text(encoding="utf-8") if html_file else None
                        stories = fetch_front_stories(store, period, limit=limit, html_text=html_text, ignore_history=rerun)
                    if rerun and existing:
                        store.restart_period(period, stories)
                    else:
                        for s in stories:
                            store.upsert_story(s)
                    sm.force_status(Stage.FETCHING)
                    sm.record_receipt(
                        Stage.FETCHING,
                        started_at=started,
                        finished_at=datetime.now().isoformat(),
                        success=True,
                        output_summary={"count": len(stories), "restart": rerun, "ids": [s.id for s in stories]},
                    )

                collect_summary = collect_period_stories(
                    store,
                    sm,
                    ctx.images_dir,
                    ctx.codex_dir / "discussions",
                    only_missing=not rerun,
                    max_images=max_images,
                    concurrency=concurrency,
                )
                capture_summary = run_playwright_capture_stage(
                    store,
                    sm,
                    ctx.images_dir,
                    ctx.codex_dir / "capture_evidence",
                    sheet_path,
                    rerun=rerun,
                )
                audit_report = run_audit(store, period, phase="pre-plan")
                sm.record_audit_report(audit_report)
                approved = audit_exemption_matches(sm.run.audit_exemption, audit_report)
                draft_payload = export_draft_plan(store, period)
                atomic_write_json(draft_path, draft_payload)
        except (FrontFetchError, LockError, ValueError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc

        click.echo(
            json.dumps(
                {
                    "period": period,
                    "story_count": draft_payload["story_count"],
                    "draft_plan_file": str(draft_path),
                    "contact_sheet_file": capture_summary.get("contact_sheet_file"),
                    "captured_count": capture_summary.get("captured_count", 0),
                    "waived_screenshots": capture_summary.get("omitted", []),
                    "suspect_screenshots": capture_summary.get("suspect_screenshots", []),
                    "spa_recovered_ids": capture_summary.get("spa_recovered_ids", []),
                    "content_warnings": collect_summary.get("content_warnings", []),
                    "image_warnings_count": len(collect_summary.get("image_warnings", [])),
                    "audit_blocking_count": audit_report["blocking_count"],
                    "audit_exemption_approved": approved,
                },
                ensure_ascii=False,
            )
        )

    @group.command("build")
    @click.option("--selection-file", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--date", "date_value", default=None)
    @click.option("--target", "targets", multiple=True, type=click.Choice(["wechat", "astro"]), default=("wechat",))
    @click.pass_obj
    def build_cmd(ctx: CLIContext, selection_file: Path, date_value: str | None, targets: tuple[str, ...]) -> None:
        """One-shot assembly: assemble-plan -> apply -> audit(strict) -> render."""
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        plan_file = ctx.codex_dir / f"hacknews_plan_{period}.json"
        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                assemble_plan(store, ctx.codex_dir, period, selection_file, plan_file)
                apply_plan(store, sm, plan_file, codex_dir=ctx.codex_dir)
                sm.force_status(Stage.APPLYING)
                rendered = execute_render(store, sm, ctx.output_dir, plan_file, targets=targets, project_root=ctx.root)
                sm.force_status(Stage.RENDERING)
        except (GateError, LockError, ValueError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(
            json.dumps(
                {
                    "plan_file": str(plan_file),
                    "markdown_file": rendered["markdown_file"],
                    "html_file": rendered["html_file"],
                    "title": rendered["title"],
                    "render_verification": rendered["render_verification"],
                    "astro_file": rendered.get("astro_file"),
                    "astro_skip_reason": rendered.get("astro_skip_reason"),
                },
                ensure_ascii=False,
            )
        )

    @group.command("apply")
    @click.argument("plan_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--date", "date_value", default=None)
    @click.pass_obj
    def apply_cmd(ctx: CLIContext, plan_file: Path, date_value: str | None) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                res = apply_plan(store, sm, plan_file, codex_dir=ctx.codex_dir)
                sm.force_status(Stage.APPLYING)
        except (GateError, LockError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("render")
    @click.argument("plan_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--date", "date_value", default=None)
    @click.option("--target", "targets", multiple=True, type=click.Choice(["wechat", "astro"]), default=("wechat",))
    @click.pass_obj
    def render_cmd(ctx: CLIContext, plan_file: Path, date_value: str | None, targets: tuple[str, ...]) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            with file_lock(ctx.job_dir / f".lock_{period}"):
                res = execute_render(store, sm, ctx.output_dir, plan_file, targets=targets, project_root=ctx.root)
                sm.force_status(Stage.RENDERING)
        except (GateError, LockError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("cover")
    @click.argument("markdown_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--date", "date_value", default=None)
    @click.option("--mode", type=click.Choice(["deterministic", "external"]), default="deterministic")
    @click.option("--cover-image", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
    @click.option("--crop-21-9", is_flag=True)
    @click.option("--output-image", type=click.Path(dir_okay=False, path_type=Path), default=None)
    @click.option("--display-title", default=None)
    @click.pass_obj
    def cover_cmd(
        ctx: CLIContext,
        markdown_file: Path,
        date_value: str | None,
        mode: str,
        cover_image: Path | None,
        crop_21_9: bool,
        output_image: Path | None,
        display_title: str | None,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = execute_cover(
                sm,
                markdown_file,
                mode=mode,
                cover_image=cover_image,
                crop_21_9=crop_21_9,
                output_image=output_image,
                display_title=display_title,
            )
            sm.force_status(Stage.COVERING)
        except (GateError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("publish")
    @click.argument("markdown_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--date", "date_value", default=None)
    @click.option("--cover-image", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
    @click.option("--target", "targets", multiple=True, type=click.Choice(["wechat", "astro"]), default=("wechat",))
    @click.option("--dry-run", is_flag=True)
    @click.option("--new-draft", is_flag=True)
    @click.pass_obj
    def publish_cmd(
        ctx: CLIContext,
        markdown_file: Path,
        date_value: str | None,
        cover_image: Path | None,
        targets: tuple[str, ...],
        dry_run: bool,
        new_draft: bool,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = execute_publish(
                store,
                sm,
                markdown_file,
                cover_image=cover_image,
                targets=targets,
                dry_run=dry_run,
                new_draft=new_draft,
                project_root=ctx.root,
                cache_db=ctx.cache_db_path,
            )
        except (GateError, LockError, ValueError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("verify-draft")
    @click.argument("markdown_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--date", "date_value", default=None)
    @click.option("--media-id", default=None)
    @click.option("--thumb-media-id", default=None)
    @click.pass_obj
    def verify_draft_cmd(
        ctx: CLIContext,
        markdown_file: Path,
        date_value: str | None,
        media_id: str | None,
        thumb_media_id: str | None,
    ) -> None:
        period = normalize_period(date_value)
        cfg = load_wechat_config(ctx.root)
        if cfg is None:
            raise click.ClickException("WeChat credentials missing")
        client = WeChatClient(cfg.appid, cfg.appsec, cache_db=ctx.cache_db_path)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = execute_verify_draft(
                store,
                sm,
                markdown_file,
                client,
                media_id=media_id,
                expected_thumb_media_id=thumb_media_id,
            )
        except (GateError, RuntimeError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))
