"""Isolated Click CLI for Product Hunt monthly digests (`ph2md`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from ph_publisher.config import AppPaths
from ph_publisher.db import ProductStore
from ph_publisher.editorial import audit_plan, export_plan_draft, preview_month, publish_month, render_month
from ph_publisher.fetch import fetch_leaderboard, fetch_leaderboard_from_html_file
from ph_publisher.migrate import migrate_v2_producthunt
from publisher_core.lock import LockError, file_lock
from publisher_core.wechat.migrate import migrate_wechat_cache_from_sqlite


@click.group()
@click.option(
    "--root",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path.cwd,
    envvar="PH2MD_ROOT",
    help="Workspace root for data/ph_v3.db and output/producthunt/.",
)
@click.pass_context
def main(ctx: click.Context, root: Path) -> None:
    """Product Hunt monthly digest CLI (v3)."""
    ctx.obj = AppPaths(root=root.resolve())


@main.command()
@click.pass_obj
def doctor(paths: AppPaths) -> None:
    """Initialize and verify Product Hunt SQLite schema."""
    paths.ensure()
    store = ProductStore(paths.db_path)
    store.init_schema()
    ok, msg = store.integrity_check()
    click.echo(json.dumps({"ok": ok, "db_path": str(paths.db_path), "integrity": msg}, ensure_ascii=False))
    if not ok:
        sys.exit(1)


@main.command()
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.pass_obj
def status(paths: AppPaths, year: int, month: int) -> None:
    """Show current monthly run status."""
    store = ProductStore(paths.db_path)
    store.init_schema()
    run = store.get_monthly_run(year, month)
    products = store.list_products(year, month)
    click.echo(
        json.dumps(
            {
                "year": year,
                "month": month,
                "status": run.status if run else "EMPTY",
                "product_count": len(products),
                "wechat_media_id": run.wechat_media_id if run else None,
            },
            ensure_ascii=False,
        )
    )


@main.command()
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.option("--limit", type=int, default=25, show_default=True)
@click.option("--html-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.pass_obj
def fetch(paths: AppPaths, year: int, month: int, limit: int, html_file: Path | None) -> None:
    """Fetch leaderboard and replace month products atomically."""
    paths.ensure()
    store = ProductStore(paths.db_path)
    store.init_schema()
    try:
        with file_lock(paths.output_dir / f".lock_{year}{month:02d}"):
            products = (
                fetch_leaderboard_from_html_file(html_file, year, month, limit=limit)
                if html_file
                else fetch_leaderboard(year, month, limit=limit)
            )
            store.replace_month_products(year, month, products)
            store.upsert_monthly_run(year, month, "FETCHED")
    except (LockError, ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({"year": year, "month": month, "count": len(products)}, ensure_ascii=False))


@main.command("export-plan")
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.pass_obj
def export_plan_cmd(paths: AppPaths, year: int, month: int) -> None:
    """Export an editable Top-10 plan skeleton."""
    paths.ensure()
    store = ProductStore(paths.db_path)
    store.init_schema()
    out = export_plan_draft(paths, year, month, store.list_products(year, month))
    click.echo(json.dumps({"plan_file": str(out)}, ensure_ascii=False))


@main.command()
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.option("--plan-file", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_obj
def audit(paths: AppPaths, year: int, month: int, plan_file: Path) -> None:
    """Strictly validate a Top-10 Product Hunt plan."""
    store = ProductStore(paths.db_path)
    store.init_schema()
    plan = json.loads(plan_file.read_text(encoding="utf-8-sig"))
    errors = audit_plan(plan, store.list_products(year, month))
    click.echo(json.dumps({"ok": not errors, "errors": errors}, ensure_ascii=False))
    if errors:
        sys.exit(1)


@main.command()
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.option("--plan-file", required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.pass_obj
def render(paths: AppPaths, year: int, month: int, plan_file: Path) -> None:
    """Audit and render monthly Markdown + WeChat HTML."""
    paths.ensure()
    store = ProductStore(paths.db_path)
    store.init_schema()
    try:
        md_path, html_path = render_month(paths, store, year, month, plan_file)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({"markdown_file": str(md_path), "html_file": str(html_path)}, ensure_ascii=False))


@main.command()
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.option("--cover-image", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.pass_obj
def preview(paths: AppPaths, year: int, month: int, cover_image: Path | None) -> None:
    """Run local conversion and asset preview without calling WeChat."""
    store = ProductStore(paths.db_path)
    store.init_schema()
    try:
        res = preview_month(store, year, month, cover_path=cover_image)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, ensure_ascii=False))


@main.command()
@click.option("--year", type=click.IntRange(2000, 9999), required=True)
@click.option("--month", type=click.IntRange(1, 12), required=True)
@click.option("--cover-image", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.pass_obj
def publish(paths: AppPaths, year: int, month: int, cover_image: Path | None) -> None:
    """Publish monthly digest with strict image verification and duplicate guard."""
    paths.ensure()
    store = ProductStore(paths.db_path)
    store.init_schema()
    try:
        res = publish_month(paths, store, year, month, cover_path=cover_image)
    except (ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(res, ensure_ascii=False))


@main.command("migrate-v2")
@click.option(
    "--from-root",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Read-only v2 repository root (e.g. d:\\python\\hacknews2md_re).",
)
@click.pass_obj
def migrate_v2_cmd(paths: AppPaths, from_root: Path) -> None:
    """Migrate v2 Product Hunt monthly metadata and shared WeChat cache read-only."""
    paths.ensure()
    store = ProductStore(paths.db_path)
    store.init_schema()
    try:
        ph_stats = migrate_v2_producthunt(from_root / "data" / "producthunt" / "producthunt.db", store)
        wechat_sources = [
            from_root / "data" / "hacknews.db",
            from_root / "data" / "wechat.db",
            from_root / "data" / "producthunt" / "producthunt.db",
        ]
        wechat_stats = migrate_wechat_cache_from_sqlite(wechat_sources, paths.wechat_cache_db)
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({"producthunt": ph_stats, "wechat_cache": wechat_stats}, ensure_ascii=False))


if __name__ == "__main__":
    main()
