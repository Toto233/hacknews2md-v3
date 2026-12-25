"""Operational CLI commands: doctor, status, unlock, backup, review-run."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from hn_publisher.cli.context import CLIContext, normalize_period
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.review.runner import format_brief_review, run_post_publish_review
from hn_publisher.storage.migrate import migrate_v2_governance, migrate_v2_history
from publisher_core.db import Database
from publisher_core.lock import LockError, release_stale_lock
from publisher_core.wechat.migrate import copy_local_configs, migrate_wechat_cache_from_sqlite
from publisher_core.wechat.token import init_wechat_cache


def register(group: click.Group) -> None:
    """Register operational Click commands on *group*."""

    @group.command("doctor")
    @click.pass_obj
    def doctor_cmd(ctx: CLIContext) -> None:
        store = ctx.store()
        init_wechat_cache(ctx.cache_db_path)
        hn_ok, hn_msg = store.integrity_check()
        hn_fk = store.foreign_key_check()
        wc_ok, wc_msg = Database(ctx.cache_db_path).integrity_check()
        payload = {
            "ok": hn_ok and wc_ok and not hn_fk,
            "hn_db": str(ctx.db_path),
            "hn_integrity": hn_msg,
            "hn_fk_violations": len(hn_fk),
            "wechat_cache_db": str(ctx.cache_db_path),
            "wechat_cache_integrity": wc_msg,
        }
        click.echo(json.dumps(payload, ensure_ascii=False))
        if not payload["ok"]:
            sys.exit(1)

    @group.command("status")
    @click.option("--date", "date_value", default=None)
    @click.pass_obj
    def status_cmd(ctx: CLIContext, date_value: str | None) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        sm = RunStateMachine(store, period, ctx.job_dir)
        stories = store.list_stories(period, include_skipped=False)
        click.echo(
            json.dumps(
                {
                    "period": period,
                    "run_id": sm.run_id,
                    "status": sm.status.value,
                    "story_count": len(stories),
                    "requested_targets": sm.run.requested_targets,
                    "completed_targets": sm.run.completed_targets,
                },
                ensure_ascii=False,
            )
        )

    @group.command("unlock")
    @click.option("--date", "date_value", default=None)
    @click.option("--force", is_flag=True)
    @click.pass_obj
    def unlock_cmd(ctx: CLIContext, date_value: str | None, force: bool) -> None:
        period = normalize_period(date_value)
        lock_path = ctx.job_dir / f".lock_{period}"
        try:
            removed = release_stale_lock(lock_path, force=force)
        except LockError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps({"removed": removed, "lock_path": str(lock_path)}))

    @group.command("backup")
    @click.option("--max-backups", type=int, default=7, show_default=True)
    @click.pass_obj
    def backup_cmd(ctx: CLIContext, max_backups: int) -> None:
        store = ctx.store()
        path = store.backup(max_backups=max_backups)
        click.echo(json.dumps({"backup_path": str(path)}))

    @group.command("review-run")
    @click.option("--date", "date_value", default=None)
    @click.option("--brief", is_flag=True)
    @click.pass_obj
    def review_run_cmd(ctx: CLIContext, date_value: str | None, brief: bool) -> None:
        period = normalize_period(date_value)
        store = ctx.store()
        result = run_post_publish_review(store, ctx.output_dir, period)
        out = format_brief_review(result) if brief else result
        click.echo(json.dumps(out, ensure_ascii=False))
        if result["blocking_count"] > 0:
            sys.exit(1)

    @group.command("migrate-v2")
    @click.option(
        "--from-root",
        required=True,
        type=click.Path(exists=True, file_okay=False, path_type=Path),
        help="Read-only v2 repository root (e.g. d:\\python\\hacknews2md_re).",
    )
    @click.option("--copy-config/--no-copy-config", default=True, show_default=True)
    @click.pass_obj
    def migrate_v2_cmd(ctx: CLIContext, from_root: Path, copy_config: bool) -> None:
        store = ctx.store()
        try:
            governance = migrate_v2_governance(from_root / "data" / "hacknews.db", store)
            history = migrate_v2_history(from_root / "data" / "hacknews.db", store)
            wechat_sources = [
                from_root / "data" / "hacknews.db",
                from_root / "data" / "wechat.db",
                from_root / "data" / "producthunt" / "producthunt.db",
            ]
            wechat_cache = migrate_wechat_cache_from_sqlite(wechat_sources, ctx.cache_db_path)
            configs = copy_local_configs(from_root, ctx.root) if copy_config else {}
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(
            json.dumps(
                {
                    "governance": governance,
                    "history": history,
                    "wechat_cache": wechat_cache,
                    "configs": configs,
                },
                ensure_ascii=False,
            )
        )
