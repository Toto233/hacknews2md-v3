"""Shared CLI context and date normalization (breaks cli/__init__ <-> *_cmds cycles)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import click

from hn_publisher.storage.db import HNStore


@dataclass(frozen=True)
class CLIContext:
    """Shared filesystem context passed through Click commands."""

    root: Path

    @property
    def db_path(self) -> Path:
        return self.root / "data" / "hn_v3.db"

    @property
    def cache_db_path(self) -> Path:
        return self.root / "data" / "wechat_cache.db"

    @property
    def output_dir(self) -> Path:
        return self.root / "output"

    @property
    def job_dir(self) -> Path:
        return self.output_dir / "jobs"

    @property
    def codex_dir(self) -> Path:
        return self.output_dir / "codex"

    @property
    def images_dir(self) -> Path:
        return self.output_dir / "images"

    def store(self) -> HNStore:
        store = HNStore(self.db_path)
        store.init_schema()
        return store


def normalize_period(date_value: str | None) -> str:
    """Normalize YYYY-MM-DD or YYYYMMDD into YYYYMMDD (defaults to today)."""
    if not date_value:
        return datetime.now().strftime("%Y%m%d")
    digits = date_value.strip().replace("-", "")
    if len(digits) != 8 or not digits.isdigit():
        raise click.BadParameter("Expected YYYY-MM-DD or YYYYMMDD")
    return digits
