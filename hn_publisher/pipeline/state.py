"""SQLite-backed RunStateMachine (single source of truth; exports read-only JSON snapshots)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hn_publisher.models import RunRecord, Stage, StageReceipt, VALID_TRANSITIONS
from hn_publisher.storage.db import HNStore
from publisher_core.lock import atomic_write_json


class RunStateMachine:
    """Manages lifecycle transitions and receipts using SQLite as the single source of truth."""

    def __init__(self, store: HNStore, period: str, job_dir: Path) -> None:
        self.store = store
        self.period = period
        self.job_dir = Path(job_dir)
        self.run: RunRecord = store.get_or_create_run(period)

    @property
    def run_id(self) -> str:
        """Return persistent run identifier."""
        return self.run.run_id

    @property
    def status(self) -> Stage:
        """Return current run lifecycle stage."""
        return Stage(self.run.status)

    def can_transition(self, target: Stage) -> bool:
        """Return True if transitioning from current status to *target* is valid."""
        return (self.status, target) in VALID_TRANSITIONS

    def transition(self, target: Stage) -> None:
        """Persist a validated stage transition and refresh JSON snapshot."""
        if not self.can_transition(target):
            raise ValueError(f"Invalid transition: {self.run.status} -> {target.value}")
        self.run.status = target.value
        self.store.update_run(self.run)
        self.export_snapshot()

    def force_status(self, target: Stage) -> None:
        """Align status explicitly during scoped rerun recovery."""
        self.run.status = target.value
        self.store.update_run(self.run)
        self.export_snapshot()

    def record_receipt(
        self,
        stage: Stage,
        *,
        started_at: str,
        finished_at: str,
        success: bool,
        input_summary: dict[str, Any] | None = None,
        output_summary: dict[str, Any] | None = None,
        error: str | None = None,
        artifacts: list[str] | None = None,
    ) -> StageReceipt:
        """Append an immutable receipt row and update the atomic JSON snapshot."""
        receipt = self.store.record_receipt(
            self.period,
            self.run.run_id,
            stage.value,
            started_at=started_at,
            finished_at=finished_at,
            success=success,
            input_summary=input_summary,
            output_summary=output_summary,
            error=error,
            artifacts=artifacts,
        )
        self.export_snapshot()
        return receipt

    def latest_receipt(self, stage: Stage) -> StageReceipt | None:
        """Return latest receipt for *stage* from SQLite."""
        return self.store.latest_receipt(self.period, stage.value)

    def stage_succeeded(self, stage: Stage) -> bool:
        """Return True when the latest receipt for *stage* succeeded."""
        rec = self.latest_receipt(stage)
        return rec is not None and rec.success

    def record_audit_report(self, report: dict[str, Any]) -> None:
        """Persist audit report while preserving exemption only for identical blocking fingerprints."""
        from hn_publisher.editorial.audit import audit_exemption_matches

        prev_exemption = self.run.audit_exemption
        self.run.audit_report = report
        if not audit_exemption_matches(prev_exemption, report):
            self.run.audit_exemption = None
        self.store.update_run(self.run)
        self.export_snapshot()

    def invalidate_audit(self) -> None:
        """Clear audit report and exemption after content changes."""
        self.run.audit_report = None
        self.run.audit_exemption = None
        self.store.update_run(self.run)
        self.export_snapshot()

    def approve_audit(self) -> dict[str, Any]:
        """Approve exemptible blocking issues bound to their exact SHA-256 fingerprint."""
        from datetime import datetime

        from hn_publisher.editorial.audit import NON_EXEMPTIBLE_CODES, audit_issue_fingerprint

        report = self.run.audit_report
        if not report or not report.get("blocking_count"):
            raise ValueError("No blocking audit report to approve")
        non_exemptible = sorted(
            {
                str(i.get("code"))
                for i in report.get("issues", [])
                if isinstance(i, dict) and i.get("code") in NON_EXEMPTIBLE_CODES
            }
        )
        if non_exemptible:
            raise ValueError("Non-exemptible audit issues must be repaired: " + ", ".join(non_exemptible))
        exemption = {
            "approved_at": datetime.now().isoformat(),
            "issue_snapshot": report.get("issues", []),
            "issue_fingerprint": audit_issue_fingerprint(report),
        }
        self.run.audit_exemption = exemption
        self.store.update_run(self.run)
        self.export_snapshot()
        return exemption

    def export_snapshot(self) -> Path:
        """Export a strictly derived read-only JSON snapshot (zero drift with SQLite)."""
        receipts_by_stage: dict[str, list[dict[str, Any]]] = {}
        latest_by_stage: dict[str, dict[str, Any]] = {}
        for r in self.store.list_receipts(self.period):
            item = {
                "stage": r.stage,
                "attempt": r.attempt,
                "started_at": r.started_at,
                "finished_at": r.finished_at,
                "success": r.success,
                "input_summary": r.input_summary,
                "output_summary": r.output_summary,
                "error": r.error,
                "artifacts": r.artifacts,
                "run_id": r.run_id,
            }
            receipts_by_stage.setdefault(r.stage, []).append(item)
            latest_by_stage[r.stage] = item

        snapshot_path = self.job_dir / f"run_{self.period}.json"
        atomic_write_json(
            snapshot_path,
            {
                "date": self.period,
                "run_id": self.run.run_id,
                "status": self.run.status,
                "created_at": self.run.created_at,
                "updated_at": self.run.updated_at,
                "publish_intent": {
                    "requested_targets": self.run.requested_targets,
                    "completed_targets": self.run.completed_targets,
                },
                "stages": latest_by_stage,
                "receipts": receipts_by_stage,
                "audit_report": self.run.audit_report,
                "audit_exemption": self.run.audit_exemption,
                "remote_readback": self.run.remote_readback,
                "manual_astro": self.run.manual_astro,
                "keyword_decisions": self.store.list_keyword_decisions(self.period),
                "screenshot_waivers": self.store.list_screenshot_waivers(self.period, run_id=self.run.run_id),
                "error": self.run.error,
            },
        )
        return snapshot_path
