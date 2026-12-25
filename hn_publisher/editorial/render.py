"""Markdown/HTML renderer reading normalized story_assets with deterministic render_verification."""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from hn_publisher.models import AssetKind, Story
from hn_publisher.policy.headline import build_recap_title
from hn_publisher.storage.db import HNStore
from publisher_core.lock import atomic_write_text
from publisher_core.security import quote_yaml_scalar
from publisher_core.wechat.converter import convert_markdown_to_html


def _unique_story_visuals(story: Story) -> list[str]:
    """Return deduplicated visual paths in priority order (GitHub card, images, screenshot)."""
    seen_sha: set[str] = set()
    paths: list[str] = []
    for kind in (AssetKind.GITHUB_PREVIEW, AssetKind.IMAGE, AssetKind.SCREENSHOT):
        for asset in story.asset_by_kind(kind):
            if asset.sha256 in seen_sha:
                continue
            if not Path(asset.path).is_file():
                continue
            seen_sha.add(asset.sha256)
            paths.append(asset.path)
    return paths


def verify_rendered_outputs(
    markdown_path: Path,
    html_path: Path,
    *,
    expected_title: str,
    expected_tags: list[str],
    expected_image_paths: list[str],
) -> dict[str, Any]:
    """Deterministically verify rendered Markdown and HTML before upload."""
    md_text = markdown_path.read_text(encoding="utf-8")
    html_text = html_path.read_text(encoding="utf-8")
    soup = BeautifulSoup(html_text, "html.parser")
    missing_images = [p for p in expected_image_paths if not Path(p).is_file()]
    html_imgs = [str(t.get("src") or "") for t in soup.find_all("img")]
    em_count = len(soup.find_all("em"))
    title_ok = expected_title in md_text
    tags_ok = all(tag in md_text for tag in expected_tags)
    ok = title_ok and tags_ok and not missing_images and len(html_imgs) == len(expected_image_paths)
    return {
        "ok": ok,
        "title": expected_title,
        "title_present": title_ok,
        "tags_present": tags_ok,
        "tag_count": len(expected_tags),
        "expected_image_count": len(expected_image_paths),
        "html_image_count": len(html_imgs),
        "missing_images": missing_images,
        "em_count": em_count,
    }


def _render_astro_if_requested(
    astro_repo: Path | None,
    blog_subdir: str,
    period: str,
    markdown_content: str,
) -> tuple[str | None, str | None]:
    if astro_repo is None or not astro_repo.is_dir():
        return None, "astro_repo_unavailable"
    try:
        proc = subprocess.run(
            ["git", "-C", str(astro_repo), "diff", "--cached", "--name-only"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return None, "astro_has_preexisting_staged_changes"
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"astro_git_check_failed:{exc}"

    out_path = astro_repo / blog_subdir / f"hacknews-{period}.md"
    atomic_write_text(out_path, markdown_content)
    return str(out_path), None


def render_daily_article(
    store: HNStore,
    output_dir: Path,
    period: str,
    plan: dict[str, Any],
    *,
    astro_enabled: bool = False,
    astro_repo: Path | None = None,
    astro_blog_subdir: str = "src/content/blog",
) -> dict[str, Any]:
    """Render Markdown + WeChat HTML from active DB stories and normalized story_assets."""
    ordered_ids = [int(i) for i in plan["ordered_ids"]]
    tags = [str(t) for t in plan["tags"]]
    recap_headline = plan.get("recap_headline")

    stories_by_id = {s.id: s for s in store.list_stories(period, include_skipped=False)}
    ordered_stories = [stories_by_id[sid] for sid in ordered_ids if sid in stories_by_id]
    if not ordered_stories:
        raise ValueError(f"No active stories found for period {period}")

    lead_title = ordered_stories[0].title_chs or ordered_stories[0].title
    full_title = build_recap_title(lead_title, period, recap_headline=recap_headline)
    pub_date = f"{period[:4]}-{period[4:6]}-{period[6:8]}" if len(period) == 8 else period
    digest = (ordered_stories[0].content_summary or "")[:110]

    frontmatter = [
        "---",
        f"title: {quote_yaml_scalar(full_title)}",
        f"author: {quote_yaml_scalar('hacknews')}",
        f"digest: {quote_yaml_scalar(digest)}",
        f"pubDatetime: {quote_yaml_scalar(pub_date)}",
        "tags:",
        *(f"  - {quote_yaml_scalar(t)}" for t in tags),
        "---",
        "",
    ]

    body_lines: list[str] = []
    embedded_images: list[str] = []
    for idx, story in enumerate(ordered_stories, 1):
        heading = f"## {idx}. {story.title_chs or story.title} ({story.title})"
        body_lines.append(heading)
        body_lines.append("")
        if story.content_summary.strip():
            body_lines.append(story.content_summary.strip())
            body_lines.append("")
        for img_path in _unique_story_visuals(story):
            body_lines.append(f"![{story.title_chs or story.title}]({img_path})")
            body_lines.append("")
            embedded_images.append(img_path)
        if story.discuss_summary.strip():
            body_lines.append(f"**HN 讨论**：{story.discuss_summary.strip()}")
            body_lines.append("")
        if story.news_url:
            body_lines.append(f"原文链接：{story.news_url}")
        if story.discuss_url:
            body_lines.append(f"HN 讨论：{story.discuss_url}")
        body_lines.append("")
        if idx < len(ordered_stories):
            body_lines.append("---")
            body_lines.append("")

    markdown_text = "\n".join(frontmatter + body_lines)
    stamp = datetime.now().strftime("%H%M")
    md_path = output_dir / "markdown" / f"hacknews_summary_{period}_{stamp}.md"
    html_path = md_path.with_suffix(".html")
    atomic_write_text(md_path, markdown_text)
    atomic_write_text(html_path, convert_markdown_to_html(markdown_text))

    verification = verify_rendered_outputs(
        md_path,
        html_path,
        expected_title=full_title,
        expected_tags=tags,
        expected_image_paths=embedded_images,
    )

    astro_file: str | None = None
    astro_skip_reason: str | None = None
    if astro_enabled:
        astro_file, astro_skip_reason = _render_astro_if_requested(
            astro_repo, astro_blog_subdir, period, markdown_text
        )

    return {
        "period": period,
        "title": full_title,
        "tags": tags,
        "story_count": len(ordered_stories),
        "markdown_file": str(md_path),
        "html_file": str(html_path),
        "embedded_images": embedded_images,
        "render_verification": verification,
        "astro_enabled": astro_enabled,
        "astro_file": astro_file,
        "astro_skip_reason": astro_skip_reason,
    }
