"""Serialized branch-sampled HN discussion collector and structured JSON archiver."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from publisher_core.lock import atomic_write_json

MAX_DISCUSSION_BUDGET_CHARS = 3000
MAX_HN_PAGES = 5


def sample_comments_by_branch(
    comments: list[dict[str, Any]],
    *,
    submitter: str = "",
    budget_chars: int = MAX_DISCUSSION_BUDGET_CHARS,
) -> str:
    """Sample HN comments across distinct branches while prioritizing submitter replies."""
    if not comments:
        return ""

    submitter_lc = submitter.strip().lower()
    prioritized: list[dict[str, Any]] = []
    by_branch: dict[str, list[dict[str, Any]]] = {}

    for c in comments:
        text = str(c.get("text") or "").strip()
        if not text:
            continue
        author = str(c.get("author") or "").strip()
        branch = str(c.get("branch_id") or c.get("parent_id") or c.get("id") or "root")
        if submitter_lc and author.lower() == submitter_lc:
            prioritized.append(c)
        else:
            by_branch.setdefault(branch, []).append(c)

    ordered: list[dict[str, Any]] = list(prioritized)
    # Round-robin across branches so one long opening thread cannot consume the whole budget.
    depth = 0
    while True:
        added = False
        for branch_items in by_branch.values():
            if depth < len(branch_items):
                ordered.append(branch_items[depth])
                added = True
        if not added:
            break
        depth += 1

    lines: list[str] = []
    used = 0
    for c in ordered:
        author = str(c.get("author") or "anon")
        cid = str(c.get("id") or "")
        text = " ".join(str(c.get("text") or "").split())
        tag = " [OP]" if submitter_lc and author.lower() == submitter_lc else ""
        entry = f"[{cid}] {author}{tag}: {text}"
        if used + len(entry) + 1 > budget_chars:
            if not lines:
                lines.append(entry[:budget_chars])
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines)


def archive_and_sample_discussion(
    archive_dir: Path,
    period: str,
    story_id: int,
    comments: list[dict[str, Any]],
    *,
    submitter: str = "",
    pages_fetched: int = 1,
    complete: bool = True,
    incomplete_reasons: list[str] | None = None,
    budget_chars: int = MAX_DISCUSSION_BUDGET_CHARS,
) -> tuple[str, Path]:
    """Persist full HN comment archive JSON and return (sampled_text, archive_path)."""
    out_path = archive_dir / period / f"hn_discussion_{story_id}.json"
    atomic_write_json(
        out_path,
        {
            "story_id": story_id,
            "period": period,
            "submitter": submitter,
            "pages_fetched": min(pages_fetched, MAX_HN_PAGES),
            "complete": complete,
            "incomplete_reasons": list(incomplete_reasons or []),
            "comment_count": len(comments),
            "comments": comments,
        },
    )
    sampled = sample_comments_by_branch(comments, submitter=submitter, budget_chars=budget_chars)
    return sampled, out_path
