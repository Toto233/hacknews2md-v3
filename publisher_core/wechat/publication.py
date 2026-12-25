"""High-level prepared-article WeChat preview, publish, and UTF-8 remote readback."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from publisher_core.config import load_wechat_config
from publisher_core.wechat.client import WeChatClient
from publisher_core.wechat.converter import convert_markdown_to_html
from publisher_core.wechat.draft import build_cover_crop_fields
from publisher_core.wechat.token import WeChatError

_LOCAL_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|/Users/|/home/|output/images/)")


@dataclass(frozen=True)
class DraftReadback:
    """Deterministic comparison between a remote WeChat draft and local Markdown."""

    media_id: str
    checked_at: str
    status: str
    verified: bool
    title: str
    expected_title: str
    thumb_media_id: str
    expected_thumb_media_id: str | None
    remote_image_count: int
    expected_image_count: int
    local_path_leaks: int
    unexpected_em_count: int
    mismatches: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable representation."""
        return asdict(self)


@dataclass(frozen=True)
class PublishResult:
    """Structured result of publishing a prepared Markdown draft."""

    media_id: str
    title: str
    thumb_media_id: str | None
    local_image_count: int
    readback: DraftReadback | None = None
    image_stats: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable representation."""
        return {
            "media_id": self.media_id,
            "title": self.title,
            "thumb_media_id": self.thumb_media_id,
            "local_image_count": self.local_image_count,
            "readback": self.readback.to_dict() if self.readback else None,
            "image_stats": dict(self.image_stats),
        }


def _parse_frontmatter(markdown_text: str) -> dict[str, Any]:
    meta: dict[str, Any] = {"title": "Hacker News 摘要", "author": "hacknews", "digest": ""}
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", markdown_text, re.DOTALL)
    if not match:
        return meta
    for line in match.group(1).splitlines():
        if ":" not in line or line.startswith(" "):
            continue
        key, val = line.split(":", 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        if key in {"title", "author", "digest", "description"}:
            meta[key] = val
    if not meta.get("digest") and meta.get("description"):
        meta["digest"] = meta["description"]
    return meta


def extract_html_content(full_html: str) -> str:
    """Extract inner article HTML suitable for WeChat draft submission."""
    soup = BeautifulSoup(full_html, "html.parser")
    article = soup.find("article")
    if article is not None:
        return str(article)
    body = soup.find("body")
    if body is not None:
        return "".join(str(child) for child in body.children)
    return full_html


def preview_markdown(markdown_path: Path, *, cover_path: Path | None = None) -> dict[str, Any]:
    """Validate Markdown conversion and local image/cover paths without calling WeChat."""
    md_path = Path(markdown_path)
    text = md_path.read_text(encoding="utf-8")
    meta = _parse_frontmatter(text)
    full_html = convert_markdown_to_html(text)
    article_html = extract_html_content(full_html)
    soup = BeautifulSoup(article_html, "html.parser")

    images: list[str] = []
    missing_images: list[str] = []
    for tag in soup.find_all("img"):
        src = str(tag.get("src") or "").strip()
        if not src:
            continue
        images.append(src)
        if not src.startswith(("http://", "https://", "data:")):
            img_p = Path(src)
            if not img_p.is_absolute():
                img_p = md_path.parent / img_p
            if not img_p.is_file():
                missing_images.append(src)

    cover_ok = cover_path is None or Path(cover_path).is_file()
    em_count = len(soup.find_all("em"))
    return {
        "title": meta["title"],
        "author": meta["author"],
        "digest": meta["digest"],
        "image_count": len(images),
        "missing_images": missing_images,
        "cover_path": str(cover_path) if cover_path else None,
        "cover_exists": cover_ok,
        "em_count": em_count,
        "html_length": len(article_html),
        "ok": not missing_images and cover_ok,
    }


def inspect_wechat_draft(
    draft_payload: dict[str, Any],
    *,
    media_id: str,
    expected_title: str,
    expected_image_count: int,
    expected_thumb_media_id: str | None = None,
    expected_em_count: int = 0,
) -> DraftReadback:
    """Compare a decoded WeChat draft/get payload against local expectations."""
    items = draft_payload.get("news_item") if isinstance(draft_payload, dict) else None
    item = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
    remote_title = str(item.get("title") or "")
    remote_thumb = str(item.get("thumb_media_id") or "")
    remote_content = str(item.get("content") or "")

    soup = BeautifulSoup(remote_content, "html.parser")
    remote_images = [
        url
        for tag in soup.find_all("img")
        for url in (str(tag.get("src") or tag.get("data-src") or "").strip(),)
        if url.startswith("http")
    ]
    local_leaks = len(_LOCAL_PATH_RE.findall(remote_content))
    remote_em = len(soup.find_all("em"))

    mismatches: list[str] = []
    if remote_title != expected_title:
        mismatches.append(f"title mismatch: remote={remote_title!r} expected={expected_title!r}")
    if expected_thumb_media_id and remote_thumb != expected_thumb_media_id:
        mismatches.append(
            f"thumb_media_id mismatch: remote={remote_thumb!r} expected={expected_thumb_media_id!r}"
        )
    if len(remote_images) != expected_image_count:
        mismatches.append(
            f"image count mismatch: remote={len(remote_images)} expected={expected_image_count}"
        )
    if local_leaks:
        mismatches.append(f"local path leaks detected: {local_leaks}")
    if remote_em > expected_em_count:
        mismatches.append(
            f"unexpected <em> count: remote={remote_em} expected<={expected_em_count}"
        )

    verified = not mismatches
    return DraftReadback(
        media_id=media_id,
        checked_at=datetime.now().isoformat(),
        status="verified" if verified else "mismatch",
        verified=verified,
        title=remote_title,
        expected_title=expected_title,
        thumb_media_id=remote_thumb,
        expected_thumb_media_id=expected_thumb_media_id,
        remote_image_count=len(remote_images),
        expected_image_count=expected_image_count,
        local_path_leaks=local_leaks,
        unexpected_em_count=max(0, remote_em - expected_em_count),
        mismatches=mismatches,
    )


def verify_published_markdown_draft(
    client: WeChatClient,
    media_id: str,
    markdown_path: Path,
    *,
    expected_thumb_media_id: str | None = None,
) -> DraftReadback:
    """Read back a live WeChat draft and compare it against local Markdown."""
    preview = preview_markdown(markdown_path)
    payload = client.get_draft(media_id)
    return inspect_wechat_draft(
        payload,
        media_id=media_id,
        expected_title=str(preview["title"]),
        expected_image_count=int(preview["image_count"]),
        expected_thumb_media_id=expected_thumb_media_id,
        expected_em_count=int(preview["em_count"]),
    )


def publish_markdown_draft(
    markdown_path: Path,
    *,
    cover_path: Path | None = None,
    cover_factory: Callable[[Path], Path] | None = None,
    client: WeChatClient | None = None,
    project_root: Path | None = None,
    cache_db: Path | None = None,
    strict_images: bool = False,
    verify_readback: bool = True,
    author: str | None = None,
    need_open_comment: int = 1,
    only_fans_can_comment: int = 0,
) -> PublishResult:
    """Convert Markdown, upload assets concurrently, create draft, and verify readback."""
    md_path = Path(markdown_path)
    text = md_path.read_text(encoding="utf-8")
    meta = _parse_frontmatter(text)
    full_html = convert_markdown_to_html(text)
    article_html = extract_html_content(full_html)
    preview = preview_markdown(md_path, cover_path=cover_path)

    active_cover = Path(cover_path) if cover_path else None
    if active_cover is None and cover_factory is not None:
        active_cover = Path(cover_factory(md_path))

    if client is None:
        root = (project_root or Path.cwd()).resolve()
        cfg = load_wechat_config(root)
        if cfg is None:
            raise WeChatError("WeChat credentials missing; set WECHAT_APPID/WECHAT_APPSEC or config/config.json")
        client = WeChatClient(
            cfg.appid,
            cfg.appsec,
            cache_db=cache_db or (root / "data" / "wechat_cache.db"),
        )

    article: dict[str, Any] = {
        "title": str(meta["title"]),
        "author": author or str(meta["author"]),
        "digest": str(meta["digest"])[:120],
        "content": article_html,
        "need_open_comment": int(need_open_comment),
        "only_fans_can_comment": int(only_fans_can_comment),
    }
    thumb_id: str | None = None
    if active_cover is not None:
        thumb_id, _ = client.media.upload_cover_image(active_cover)
        article["thumb_media_id"] = thumb_id
        article.update(build_cover_crop_fields(active_cover))

    media_id = client.drafts.add_draft_smart(
        [article],
        strict_images=strict_images,
        base_dir=md_path.parent,
    )

    readback: DraftReadback | None = None
    if verify_readback:
        try:
            readback = verify_published_markdown_draft(
                client,
                media_id,
                md_path,
                expected_thumb_media_id=thumb_id,
            )
        except Exception as exc:
            # Never fail a succeeded draft upload on transient readback errors to avoid duplicate drafts.
            readback = DraftReadback(
                media_id=media_id,
                checked_at=datetime.now().isoformat(),
                status="error",
                verified=False,
                title="",
                expected_title=str(meta["title"]),
                thumb_media_id="",
                expected_thumb_media_id=thumb_id,
                remote_image_count=0,
                expected_image_count=int(preview["image_count"]),
                local_path_leaks=0,
                unexpected_em_count=0,
                mismatches=[f"readback error: {exc}"],
            )

    raw_stats = getattr(getattr(client, "media", None), "stats", None)
    image_stats = (
        {str(k): int(v) for k, v in raw_stats.items() if isinstance(v, int)}
        if isinstance(raw_stats, dict)
        else {}
    )
    return PublishResult(
        media_id=media_id,
        title=str(meta["title"]),
        thumb_media_id=thumb_id,
        local_image_count=int(preview["image_count"]),
        readback=readback,
        image_stats=image_stats,
    )
