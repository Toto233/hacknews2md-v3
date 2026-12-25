"""Workspace path definitions for Product Hunt monthly runs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    """Isolated runtime paths rooted at a workspace directory."""

    root: Path

    @property
    def db_path(self) -> Path:
        return self.root / "data" / "ph_v3.db"

    @property
    def wechat_cache_db(self) -> Path:
        return self.root / "data" / "wechat_cache.db"

    @property
    def output_dir(self) -> Path:
        return self.root / "output" / "producthunt"

    @property
    def plans_dir(self) -> Path:
        return self.output_dir / "plans"

    @property
    def markdown_dir(self) -> Path:
        return self.output_dir / "markdown"

    @property
    def images_dir(self) -> Path:
        return self.output_dir / "images"

    @property
    def receipts_dir(self) -> Path:
        return self.output_dir / "receipts"

    @property
    def backups_dir(self) -> Path:
        return self.output_dir / "backups"

    def ensure(self) -> None:
        """Create required output and data directories."""
        for p in (
            self.db_path.parent,
            self.plans_dir,
            self.markdown_dir,
            self.images_dir,
            self.receipts_dir,
            self.backups_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)
