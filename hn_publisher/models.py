"""Core domain models, state machine transitions, and typed contracts for hn_publisher."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Stage(str, Enum):
    """Lifecycle stages for a daily Hacker News run."""

    IDLE = "IDLE"
    FETCHING = "FETCHING"
    COLLECTING = "COLLECTING"
    CAPTURING = "CAPTURING"
    PLANNING = "PLANNING"
    APPLYING = "APPLYING"
    RENDERING = "RENDERING"
    COVERING = "COVERING"
    PUBLISHING = "PUBLISHING"
    DONE = "DONE"
    FAILED = "FAILED"


VALID_TRANSITIONS: frozenset[tuple[Stage, Stage]] = frozenset(
    {
        (Stage.IDLE, Stage.FETCHING),
        (Stage.FETCHING, Stage.COLLECTING),
        (Stage.FETCHING, Stage.FAILED),
        (Stage.COLLECTING, Stage.CAPTURING),
        (Stage.COLLECTING, Stage.FAILED),
        (Stage.CAPTURING, Stage.COLLECTING),
        (Stage.CAPTURING, Stage.PLANNING),
        (Stage.CAPTURING, Stage.FAILED),
        (Stage.PLANNING, Stage.APPLYING),
        (Stage.PLANNING, Stage.FAILED),
        (Stage.APPLYING, Stage.RENDERING),
        (Stage.APPLYING, Stage.FAILED),
        (Stage.RENDERING, Stage.COVERING),
        (Stage.RENDERING, Stage.PUBLISHING),
        (Stage.RENDERING, Stage.FAILED),
        (Stage.COVERING, Stage.PUBLISHING),
        (Stage.COVERING, Stage.FAILED),
        (Stage.PUBLISHING, Stage.RENDERING),
        (Stage.PUBLISHING, Stage.DONE),
        (Stage.PUBLISHING, Stage.FAILED),
        (Stage.DONE, Stage.PUBLISHING),
        (Stage.DONE, Stage.RENDERING),
        (Stage.DONE, Stage.COVERING),
        (Stage.FAILED, Stage.IDLE),
        # Resume from IDLE to any stage
        (Stage.IDLE, Stage.COLLECTING),
        (Stage.IDLE, Stage.CAPTURING),
        (Stage.IDLE, Stage.PLANNING),
        (Stage.IDLE, Stage.APPLYING),
        (Stage.IDLE, Stage.RENDERING),
        (Stage.IDLE, Stage.COVERING),
        (Stage.IDLE, Stage.PUBLISHING),
    }
)


class AssetKind(str, Enum):
    """Normalized story asset types stored in story_assets."""

    GITHUB_PREVIEW = "github_preview"
    IMAGE = "image"
    SCREENSHOT = "screenshot"


class SourceType(str, Enum):
    """Explicit provenance labels for story article content."""

    FULL_TEXT = "full_text"
    PUBLIC_PAGE_SUMMARY = "public_page_summary"
    PUBLIC_METADATA_SUMMARY = "public_metadata_summary"
    HUMAN_SUPPLIED = "human_supplied"
    HN_SUBMISSION = "hn_submission"
    EMPTY = "empty"


@dataclass(frozen=True)
class StoryAsset:
    """One deduplicated visual asset attached to a story."""

    story_id: int
    kind: AssetKind
    position: int
    path: str
    sha256: str
    source_url: str = ""
    width: int | None = None
    height: int | None = None
    created_at: str = ""
    id: int | None = None


@dataclass
class Story:
    """Normalized Hacker News story row for a single daily period."""

    id: int
    period: str
    rank: int
    title: str
    news_url: str
    discuss_url: str
    title_chs: str = ""
    article_content: str = ""
    discussion_content: str = ""
    content_summary: str = ""
    discuss_summary: str = ""
    content_source_type: str = SourceType.EMPTY.value
    content_source_url: str = ""
    content_source_doi: str = ""
    discuss_summary_source_type: str = ""
    discuss_summary_source_url: str = ""
    discussion_archive_file: str = ""
    skipped: bool = False
    skip_reason: str = ""
    created_at: str = ""
    updated_at: str = ""
    assets: list[StoryAsset] = field(default_factory=list)

    def asset_by_kind(self, kind: AssetKind) -> list[StoryAsset]:
        """Return story assets filtered by kind, ordered by position."""
        return sorted((a for a in self.assets if a.kind == kind), key=lambda a: a.position)

    @property
    def screenshot_path(self) -> str | None:
        """Return the active screenshot path if present."""
        shots = self.asset_by_kind(AssetKind.SCREENSHOT)
        return shots[0].path if shots else None

    @property
    def github_preview_path(self) -> str | None:
        """Return the saved GitHub Open Graph sharing card path if present."""
        cards = self.asset_by_kind(AssetKind.GITHUB_PREVIEW)
        return cards[0].path if cards else None


@dataclass(frozen=True)
class StageReceipt:
    """Immutable receipt row stored in SQLite stage_receipts."""

    period: str
    run_id: str
    stage: str
    attempt: int
    started_at: str
    finished_at: str
    success: bool
    input_summary: dict[str, Any] = field(default_factory=dict)
    output_summary: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    artifacts: list[str] = field(default_factory=list)


@dataclass
class RunRecord:
    """Run metadata row stored in SQLite runs table."""

    period: str
    run_id: str
    status: str = Stage.IDLE.value
    requested_targets: list[str] = field(default_factory=lambda: ["wechat"])
    completed_targets: list[str] = field(default_factory=list)
    audit_report: dict[str, Any] | None = None
    audit_exemption: dict[str, Any] | None = None
    remote_readback: dict[str, Any] | None = None
    manual_astro: dict[str, Any] | None = None
    error: str | None = None
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class AuditIssue:
    """One deterministic audit finding."""

    news_id: int | None
    code: str
    severity: str
    message: str
    news_url: str = ""
    action_required: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        return {
            "news_id": self.news_id,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "news_url": self.news_url,
            "action_required": self.action_required,
        }


@dataclass(frozen=True)
class Finding:
    """One post-publish review finding."""

    date: str
    check: str
    severity: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict."""
        out: dict[str, Any] = {
            "date": self.date,
            "check": self.check,
            "severity": self.severity,
            "message": self.message,
        }
        if self.details:
            out["details"] = self.details
        return out
