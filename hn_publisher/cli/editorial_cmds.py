"""Editorial CLI commands: audit, check-story, story-status, assemble-plan, draft-plan, show-story, record-keyword-review."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from hn_publisher.cli.context import CLIContext, normalize_period
from hn_publisher.editorial.audit import audit_exemption_matches, run_audit
from hn_publisher.editorial.story_checks import (
    assemble_plan,
    check_stories_dir,
    check_story,
    export_draft_plan,
    show_story,
    story_status,
)
from hn_publisher.pipeline.repairs import record_keyword_decisions_from_receipt
from hn_publisher.pipeline.state import RunStateMachine


def register(group: click.Group) -> None:
    """Register editorial Click commands on *group*."""

    @group.command("audit")
    @click.option("--date", "date_value", default=None)
    @click.option("--phase", type=click.Choice(["auto", "pre-plan", "strict"]), default="auto")
    @click.option("--approve", is_flag=True)
    @click.option("--json", "json_output", is_flag=True)
    @click.pass_obj
    def audit_cmd(ctx: CLIContext, date_value: str | None, phase: str, approve: bool, json_output: bool) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        if approve:
            try:
                ex = sm.approve_audit()
            except ValueError as exc:
                raise click.ClickException(str(exc)) from exc
            click.echo(json.dumps({"approved": True, "issue_fingerprint": ex["issue_fingerprint"]}))
            return
        report = run_audit(store, period, phase=phase)
        sm.record_audit_report(report)
        approved = audit_exemption_matches(sm.run.audit_exemption, report)
        payload = {**report, "exemption_approved": approved}
        click.echo(json.dumps(payload, ensure_ascii=False, indent=2 if not json_output else None))
        if report["blocking_count"] > 0 and not approved:
            sys.exit(1)

    @group.command("check-story")
    @click.option("--date", "date_value", default=None)
    @click.option("--item-file", multiple=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--stories-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None)
    @click.pass_obj
    def check_story_cmd(
        ctx: CLIContext,
        date_value: str | None,
        item_file: tuple[Path, ...],
        stories_dir: Path | None,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        try:
            if stories_dir is not None:
                res = check_stories_dir(store, ctx.codex_dir, period, stories_dir)
                click.echo(json.dumps(res, ensure_ascii=False))
                if res["failed"]:
                    sys.exit(1)
                return
            if len(item_file) == 1:
                res = check_story(store, ctx.codex_dir, period, item_file[0])
                click.echo(json.dumps(res, ensure_ascii=False))
                if not res["passed"]:
                    sys.exit(1)
                return
            results = [check_story(store, ctx.codex_dir, period, f) for f in item_file]
            failed = [r["story_id"] for r in results if not r["passed"]]
            click.echo(json.dumps({"total": len(results), "failed": failed, "results": results}, ensure_ascii=False))
            if failed:
                sys.exit(1)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    @group.command("story-status")
    @click.option("--date", "date_value", default=None)
    @click.pass_obj
    def story_status_cmd(ctx: CLIContext, date_value: str | None) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        click.echo(json.dumps(story_status(store, ctx.codex_dir, period), ensure_ascii=False))

    @group.command("assemble-plan")
    @click.option("--date", "date_value", default=None)
    @click.option("--selection-file", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--output", required=True, type=click.Path(dir_okay=False, path_type=Path))
    @click.pass_obj
    def assemble_plan_cmd(ctx: CLIContext, date_value: str | None, selection_file: Path, output: Path) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        try:
            plan = assemble_plan(store, ctx.codex_dir, period, selection_file, output)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps({"output": str(output), "item_count": len(plan["items"]), "ordered_ids": plan["ordered_ids"]}, ensure_ascii=False))

    @group.command("draft-plan")
    @click.option("--date", "date_value", default=None)
    @click.option("--article-chars", type=int, default=6000, show_default=True)
    @click.option("--discussion-chars", type=int, default=3000, show_default=True)
    @click.pass_obj
    def draft_plan_cmd(ctx: CLIContext, date_value: str | None, article_chars: int, discussion_chars: int) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        click.echo(json.dumps(export_draft_plan(store, period, article_chars=article_chars, discussion_chars=discussion_chars), ensure_ascii=False))

    @group.command("show-story")
    @click.argument("story_id", type=int)
    @click.option("--field", default="article_content")
    @click.option("--offset", type=int, default=0)
    @click.option("--limit", type=int, default=4000)
    @click.pass_obj
    def show_story_cmd(ctx: CLIContext, story_id: int, field: str, offset: int, limit: int) -> None:
        store = ctx.store()
        try:
            click.echo(json.dumps(show_story(store, story_id, offset=offset, limit=limit, field=field), ensure_ascii=False))
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    @group.command("record-keyword-review")
    @click.option("--date", "date_value", default=None)
    @click.option("--from-receipt", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
    @click.option("--all-pending", is_flag=True)
    @click.option("--index", type=int, default=None)
    @click.option("--keyword", default=None)
    @click.option("--sentence", default=None)
    @click.option("--classification", required=True, type=click.Choice(["positive", "neutral", "negative"]))
    @click.option("--decision", required=True)
    @click.pass_obj
    def record_kw_cmd(
        ctx: CLIContext,
        date_value: str | None,
        from_receipt: Path | None,
        all_pending: bool,
        index: int | None,
        keyword: str | None,
        sentence: str | None,
        classification: str,
        decision: str,
    ) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        if from_receipt is not None:
            recorded = record_keyword_decisions_from_receipt(
                store, sm, from_receipt, classification=classification, decision=decision, all_pending=all_pending, index=index
            )
            click.echo(json.dumps({"recorded": recorded}, ensure_ascii=False))
            return
        if not keyword or not sentence:
            raise click.ClickException("Provide --from-receipt or both --keyword and --sentence")
        store.record_keyword_decision(period, sm.run_id, keyword, sentence, classification, decision)
        sm.export_snapshot()
        click.echo(json.dumps({"recorded": [{"keyword": keyword, "sentence": sentence, "classification": classification}]}, ensure_ascii=False))
