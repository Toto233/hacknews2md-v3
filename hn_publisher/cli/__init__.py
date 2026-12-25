"""Thin Click CLI root for hacknews2md_v3 (`publisher`)."""

from __future__ import annotations

from pathlib import Path

import click

from hn_publisher.cli.context import CLIContext, normalize_period
from hn_publisher.cli.editorial_cmds import register as reg_editorial
from hn_publisher.cli.ops_cmds import register as reg_ops
from hn_publisher.cli.pipeline_cmds import register as reg_pipeline
from hn_publisher.cli.repair_cmds import register as reg_repair
from publisher_core.logging import ensure_utf8_console


@click.group()
@click.option(
    "--root",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path.cwd,
    envvar="PUBLISHER_ROOT",
    help="Workspace root for data/, output/, and config/.",
)
@click.pass_context
def main(ctx: click.Context, root: Path) -> None:
    """Hacker News daily publishing CLI (v3)."""
    ensure_utf8_console()
    ctx.obj = CLIContext(root=root.resolve())


reg_pipeline(main)
reg_editorial(main)
reg_repair(main)
reg_ops(main)

__all__ = ["CLIContext", "main", "normalize_period"]
