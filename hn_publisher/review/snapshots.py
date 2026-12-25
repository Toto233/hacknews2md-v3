"""Append-only JSONL review trail, latest snapshot writer, and 3-of-7 maturity tracker."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from hn_publisher.review.models import finding_key
from publisher_core.lock import atomic_write_json

RECOMMENDATION_PROMOTION_OCCURRENCES = 3
RECOMMENDATION_LOOKBACK_RUNS = 7


def append_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    """Append JSONL records with UTC/local ISO timestamps."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().isoformat()
    with path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps({"ts": ts, **rec}, ensure_ascii=False) + "\n")


def load_previous_issue_keys(snapshot_path: Path) -> set[tuple[str, str, str]]:
    """Load warning/blocking finding keys from the prior latest snapshot."""
    if not snapshot_path.is_file():
        return set()
    try:
        data = json.loads(snapshot_path.read_text(encoding="utf-8"))
        findings = data.get("findings", [])
        return {
            finding_key(f)
            for f in findings
            if isinstance(f, dict) and f.get("severity") in {"warning", "blocking"}
        }
    except (OSError, json.JSONDecodeError):
        return set()


def classify_recommendation_maturity(
    reviews_dir: Path,
    current_date: str,
    current_recommendations: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Promote recommendations seen >= 3 times within the last 7 distinct runs."""
    snapshots = sorted(
        p for p in reviews_dir.glob("run_review_latest_*.json")
        if p.stem.removeprefix("run_review_latest_") < current_date
    )[-(RECOMMENDATION_LOOKBACK_RUNS - 1) :]

    counts: Counter[str] = Counter(current_recommendations)
    for snap in snapshots:
        try:
            data = json.loads(snap.read_text(encoding="utf-8"))
            for rec in set(data.get("recommendations", [])):
                if isinstance(rec, str):
                    counts[rec] += 1
        except (OSError, json.JSONDecodeError):
            continue

    observations: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for rec in sorted(set(current_recommendations)):
        entry = {"recommendation": rec, "occurrences": counts[rec]}
        if counts[rec] >= RECOMMENDATION_PROMOTION_OCCURRENCES:
            candidates.append(entry)
        else:
            observations.append(entry)
    return observations, candidates


def write_latest_snapshot(snapshot_path: Path, payload: dict[str, Any]) -> None:
    """Atomically write run_review_latest_YYYYMMDD.json."""
    atomic_write_json(snapshot_path, payload)
