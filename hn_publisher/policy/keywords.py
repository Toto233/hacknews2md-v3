"""Decimal-safe multi-sentence keyword extraction and rendered-heading matching."""

from __future__ import annotations

import re
from typing import Any


def _is_sentence_boundary(text: str, pos: int) -> bool:
    ch = text[pos]
    if ch not in ".!?。！？":
        return False
    if (
        ch == "."
        and pos > 0
        and pos + 1 < len(text)
        and text[pos - 1].isdigit()
        and text[pos + 1].isdigit()
    ):
        return False
    return True


def _split_sentences(line: str) -> list[str]:
    cleaned = line.strip()
    if not cleaned:
        return []
    parts: list[str] = []
    start = 0
    for idx in range(len(cleaned)):
        if _is_sentence_boundary(cleaned, idx):
            segment = cleaned[start : idx + 1].strip()
            if segment:
                parts.append(segment)
            start = idx + 1
    tail = cleaned[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def sentences_for_keyword(line: str, keyword: str) -> list[str]:
    """Return every distinct sentence in *line* containing *keyword*."""
    if not keyword:
        return []
    seen: set[str] = set()
    hits: list[str] = []
    for sentence in _split_sentences(line):
        if keyword in sentence and sentence not in seen:
            seen.add(sentence)
            hits.append(sentence)
    return hits


def rendered_heading_candidates(line: str) -> list[str]:
    """Map rendered `## N. <title_chs> (<english_title>)` headings back to `<title_chs>`."""
    stripped = line.strip()
    candidates = [stripped]
    match = re.match(r"^##\s+\d+\.\s+(.+?)(?:\s+\([^()]+\))?\s*$", stripped)
    if match:
        title_chs = match.group(1).strip()
        candidates.append(f"## {title_chs}")
        candidates.append(title_chs)
    return candidates


def keyword_locations(
    text: str,
    keywords: list[str],
    source: str,
) -> list[dict[str, Any]]:
    """Return deduplicated keyword warning hits with full sentence context."""
    if not text or not keywords:
        return []
    results: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        # Strip local image paths from alt-text keyword review.
        img_match = re.match(r"^!\[([^\]]*)\]\([^)]+\)$", line)
        review_line = img_match.group(1).strip() if img_match else line
        if not review_line:
            continue
        for keyword in keywords:
            if keyword not in review_line:
                continue
            for sentence in sentences_for_keyword(review_line, keyword):
                key = (keyword, sentence, source)
                if key in seen:
                    continue
                seen.add(key)
                results.append(
                    {
                        "keyword": keyword,
                        "sentence": sentence,
                        "source": source,
                        "line": line_no,
                        "legacy_sentences": rendered_heading_candidates(review_line),
                    }
                )
    return results
