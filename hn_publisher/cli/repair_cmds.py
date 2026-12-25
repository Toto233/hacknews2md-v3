"""Repair CLI commands: set-content, repair-screenshot, correct-url-escape, skip-story, filter-domain, record-astro."""

from __future__ import annotations

import json
from pathlib import Path

import click

from hn_publisher.cli.context import CLIContext, normalize_period
from hn_publisher.pipeline.repairs import (
    correct_url_escape,
    record_manual_astro_evidence,
    repair_screenshot,
    set_story_content,
    skip_story,
)
from hn_publisher.pipeline.state import RunStateMachine


def register(group: click.Group) -> None:
    """Register repair Click commands on *group*."""

    @group.command("set-content")
    @click.argument("story_id", type=int)
    @click.option("--date", "date_value", default=None)
    @click.option("--file", "content_file", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--source-type", required=True)
    @click.option("--source-url", required=True)
    @click.option("--approve-fallback", is_flag=True)
    @click.pass_obj
    def set_content_cmd(
        ctx: CLIContext,
        story_id: int,
        date_value: str | None,
        content_file: Path,
        source_type: str,
        source_url: str,
        approve_fallback: bool,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = set_story_content(
                store,
                sm,
                story_id,
                content_text=content_file.read_text(encoding="utf-8-sig"),
                source_type=source_type,
                source_url=source_url,
                approve_fallback=approve_fallback,
            )
        except Exception as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("repair-screenshot")
    @click.argument("story_id", type=int)
    @click.option("--date", "date_value", default=None)
    @click.option("--omit", is_flag=True)
    @click.option("--failure-kind", default="")
    @click.option("--replacement-image", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
    @click.option("--reason", default="")
    @click.option("--user-confirmed", is_flag=True)
    @click.pass_obj
    def repair_screenshot_cmd(
        ctx: CLIContext,
        story_id: int,
        date_value: str | None,
        omit: bool,
        failure_kind: str,
        replacement_image: Path | None,
        reason: str,
        user_confirmed: bool,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = repair_screenshot(
                store,
                sm,
                story_id,
                omit=omit,
                failure_kind=failure_kind,
                replacement_image=replacement_image,
                reason=reason,
                user_confirmed=user_confirmed,
            )
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("correct-url-escape")
    @click.argument("story_id", type=int)
    @click.option("--date", "date_value", default=None)
    @click.option("--old-url", required=True)
    @click.pass_obj
    def correct_url_cmd(ctx: CLIContext, story_id: int, date_value: str | None, old_url: str) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = correct_url_escape(store, sm, story_id, old_url)
        except Exception as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("skip-story")
    @click.argument("story_id", type=int)
    @click.option("--date", "date_value", default=None)
    @click.option("--reason", required=True)
    @click.pass_obj
    def skip_story_cmd(ctx: CLIContext, story_id: int, date_value: str | None, reason: str) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        try:
            res = skip_story(store, sm, story_id, reason)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(res, ensure_ascii=False))

    @group.command("filter-domain")
    @click.argument("domain")
    @click.option("--reason", default="")
    @click.pass_obj
    def filter_domain_cmd(ctx: CLIContext, domain: str, reason: str) -> None:
        store = ctx.store()
        store.add_filtered_domain(domain, reason)
        click.echo(json.dumps({"domain": domain.lower(), "reason": reason}, ensure_ascii=False))

    @group.command("record-astro")
    @click.option("--date", "date_value", default=None)
    @click.option("--commit", required=True)
    @click.option("--file", "astro_file", required=True)
    @click.pass_obj
    def record_astro_cmd(ctx: CLIContext, date_value: str | None, commit: str, astro_file: str) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        click.echo(json.dumps(record_manual_astro_evidence(sm, commit, astro_file), ensure_ascii=False))
