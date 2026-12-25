"""Article image filtering (incl. hex-encoded SVGs), magic-byte sniffing, largest-N ranking, and SHA-256 dedup."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import requests
from PIL import Image

from hn_publisher.policy.visual_policy import github_preview_filename, is_github_social_preview_url
from publisher_core.security import SecurityError, sanitize_filename_stem, validate_url

MIN_ARTICLE_IMAGE_SIDE = 100
MIN_ARTICLE_IMAGE_BYTES = 5 * 1024
ARTICLE_IMAGE_TIMEOUT: tuple[int, int] = (5, 15)
INLINE_ARTICLE_IMAGE_TIMEOUT: tuple[int, int] = (5, 8)

LOW_SIGNAL_IMAGE_TOKENS = (
    "logo", "lockup", "wordmark", "brandmark", "branding", "badge", "shield",
    "icon", "favicon", "touch-icon", "apple-touch-icon", "sprite", "avatar",
    "headshot", "portrait", "author-photo", "profile-pic", "social", "share",
    "og-image", "cropped", "certified", "cc-by", "creative-commons", "app-store",
    "googleplay", "mf-name", "lcorner",
)
TRACKING_IMAGE_HOSTS = (
    "ads.linkedin.com", "analytics.brave.com", "facebook.com", "scorecardresearch.com",
    "google-analytics.com", "goatcounter.com", "doubleclick.net", "googlesyndication.com",
    "vgwort.de",
)
LOW_SIGNAL_IMAGE_HOSTS = (
    "api.star-history.com",
    "badgen.net",
    "komarev.com",
    "avatars.githubusercontent.com",
    "gravatar.com",
    "img.shields.io",
    "badges.gitter.im",
    "codecov.io",
)
DECORATIVE_IMAGE_FILENAMES = frozenset(
    {
        "leftarrow.gif", "rightarrow.gif", "tree-opened.gif", "tree-closed.gif",
        "tree-node.gif", "playstore.en.png",
    }
)
GENERIC_BINARY_CONTENT_TYPES = frozenset(
    {
        "",
        "application/octet-stream",
        "binary/octet-stream",
        "application/binary",
    }
)
_CAMO_HEX_RE = re.compile(r"/[0-9a-f]{20,}$", re.IGNORECASE)


@dataclass(frozen=True)
class ArticleImageResult:
    """Outcome of downloading one article image."""

    path: str | None = None
    sha256: str | None = None
    reason: str | None = None
    status_code: int | None = None
    width: int | None = None
    height: int | None = None
    byte_size: int = 0
    source_url: str = ""
    official_preview: bool = False


def sniff_image_extension(header: bytes) -> str | None:
    """Detect supported image format strictly from leading magic bytes."""
    if not header:
        return None
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ".webp"
    if (
        len(header) >= 12
        and header[4:8] == b"ftyp"
        and any(brand in header[8:16] for brand in (b"avif", b"avis", b"mif1"))
    ):
        return ".avif"
    trimmed = header.lstrip()[:256].lower()
    if trimmed.startswith(b"<svg") or (trimmed.startswith(b"<?xml") and b"<svg" in trimmed):
        return ".svg"
    return None


def _decode_camo_target(url: str) -> str | None:
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() != "camo.githubusercontent.com":
        return None
    match = _CAMO_HEX_RE.search(parsed.path)
    if not match:
        return None
    hex_part = match.group(0).lstrip("/")
    if len(hex_part) % 2 != 0:
        return None
    try:
        decoded = bytes.fromhex(hex_part).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    return decoded if decoded.startswith(("http://", "https://")) else None


def is_low_signal_image_url(url: str, *, _depth: int = 0) -> bool:
    """Filter decorative, tracking, emoji, counter, and SVG URLs (including hex-encoded camo)."""
    if not url or _depth > 2:
        return True
    if is_github_social_preview_url(url):
        return False

    camo_target = _decode_camo_target(url)
    if camo_target:
        return is_low_signal_image_url(camo_target, _depth=_depth + 1)

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = unquote(parsed.path or "").lower()
    filename = path.rsplit("/", 1)[-1]

    if any(host == h or host.endswith(f".{h}") for h in TRACKING_IMAGE_HOSTS):
        return True
    if any(host == h or host.endswith(f".{h}") for h in LOW_SIGNAL_IMAGE_HOSTS):
        return True
    if filename in DECORATIVE_IMAGE_FILENAMES:
        return True
    if path.endswith(".svg") or "/svg" in path or "count.cgi" in path:
        return True
    if "emoji" in path:
        return True
    return any(tok in filename for tok in LOW_SIGNAL_IMAGE_TOKENS)


def _fetch_and_decode_image(
    url: str,
    *,
    official_preview: bool = False,
    min_bytes: int = MIN_ARTICLE_IMAGE_BYTES,
) -> tuple[bytes | None, str | None, str | None, int | None, int | None, int | None, str]:
    """Return (payload, ext, reason, status_code, width, height, safe_url)."""
    try:
        safe_url = validate_url(url)
    except (SecurityError, ValueError):
        return None, None, "invalid_url", None, None, None, url

    if not official_preview and is_low_signal_image_url(safe_url):
        return None, None, "low_signal_filtered", None, None, None, safe_url

    timeout = ARTICLE_IMAGE_TIMEOUT if official_preview else INLINE_ARTICLE_IMAGE_TIMEOUT
    try:
        resp = requests.get(safe_url, timeout=timeout, stream=False)
    except requests.RequestException:
        return None, None, "request_failed", None, None, None, safe_url

    if resp.status_code >= 400:
        return None, None, f"http_{resp.status_code}", resp.status_code, None, None, safe_url

    content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    payload = resp.content or b""
    sniffed = sniff_image_extension(payload[:256])

    if content_type in {"text/html", "application/json", "text/plain"}:
        return None, None, "non_image_response", resp.status_code, None, None, safe_url
    if content_type == "image/svg+xml" or sniffed == ".svg":
        return None, None, "svg_unsupported", resp.status_code, None, None, safe_url
    if content_type in GENERIC_BINARY_CONTENT_TYPES:
        if sniffed is None:
            return None, None, "non_image_response", resp.status_code, None, None, safe_url
        ext = sniffed
    elif content_type.startswith("image/"):
        ext = sniffed or ("." + content_type.split("/", 1)[1].replace("jpeg", "jpg"))
    else:
        return None, None, "non_image_response", resp.status_code, None, None, safe_url

    try:
        with Image.open(io.BytesIO(payload)) as img:
            width, height = img.size
            if min(width, height) < MIN_ARTICLE_IMAGE_SIDE:
                return None, None, "too_small", resp.status_code, width, height, safe_url
            if not official_preview and min_bytes > 0 and len(payload) < min_bytes:
                return None, None, "too_small_bytes", resp.status_code, width, height, safe_url
            if ext in {".webp", ".avif"}:
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                payload = buf.getvalue()
                ext = ".png"
    except Exception:
        return None, None, "decode_failed", resp.status_code, None, None, safe_url

    return payload, ext, None, resp.status_code, width, height, safe_url


def download_article_image(
    url: str,
    save_dir: Path,
    *,
    story_id: int,
    title: str,
    index: int = 1,
    existing_sha256: set[str] | None = None,
    official_preview: bool = False,
    min_bytes: int = MIN_ARTICLE_IMAGE_BYTES,
) -> ArticleImageResult:
    """Validate, download, sniff magic bytes, convert WebP/AVIF to PNG, and deduplicate by SHA-256."""
    payload, ext, reason, status_code, width, height, safe_url = _fetch_and_decode_image(
        url, official_preview=official_preview, min_bytes=min_bytes
    )
    if reason is not None or payload is None or ext is None:
        return ArticleImageResult(
            reason=reason or "decode_failed",
            status_code=status_code,
            width=width,
            height=height,
            source_url=safe_url,
            official_preview=official_preview,
        )

    digest = hashlib.sha256(payload).hexdigest()
    if existing_sha256 is not None and digest in existing_sha256:
        return ArticleImageResult(
            reason="duplicate_content",
            sha256=digest,
            status_code=status_code,
            source_url=safe_url,
            official_preview=official_preview,
        )

    save_dir.mkdir(parents=True, exist_ok=True)
    stem = github_preview_filename(story_id) if official_preview else f"{sanitize_filename_stem(title)}_{index}"
    out_path = save_dir / f"{stem}{ext}"
    out_path.write_bytes(payload)
    if existing_sha256 is not None:
        existing_sha256.add(digest)
    return ArticleImageResult(
        path=str(out_path),
        sha256=digest,
        status_code=status_code,
        width=width,
        height=height,
        byte_size=len(payload),
        source_url=safe_url,
        official_preview=official_preview,
    )


def select_and_save_top_images(
    candidate_urls: list[str],
    save_dir: Path,
    *,
    story_id: int,
    title: str,
    max_images: int = 3,
    max_candidates_to_probe: int = 10,
    existing_sha256: set[str] | None = None,
    official_preview_url: str | None = None,
    min_bytes: int = MIN_ARTICLE_IMAGE_BYTES,
) -> tuple[list[ArticleImageResult], list[dict[str, Any]], list[dict[str, Any]]]:
    """Download candidate images, rank valid distinct ones by byte size descending, and keep top N.

    When *official_preview_url* is provided (GitHub pages), the official sharing card is always
    saved first as ``GitHubPreview_<story_id>`` and inline candidates fill the remaining slots.
    """
    seen_sha = set(existing_sha256) if existing_sha256 is not None else set()
    saved: list[ArticleImageResult] = []
    warnings: list[dict[str, Any]] = []
    skips: list[dict[str, Any]] = []

    if official_preview_url:
        card = download_article_image(
            official_preview_url,
            save_dir,
            story_id=story_id,
            title=title,
            index=0,
            existing_sha256=seen_sha,
            official_preview=True,
        )
        if card.path:
            saved.append(card)
        else:
            warnings.append({"id": story_id, "url": official_preview_url, "reason": card.reason, "official_preview": True})

    max_inline = max(0, max_images - len(saved))
    if max_inline == 0:
        if existing_sha256 is not None:
            existing_sha256.update(seen_sha)
        return saved, warnings, skips

    # Filter early before probing so decorative/tracker URLs never consume probe slots.
    deduped_urls: list[str] = []
    seen_urls: set[str] = set()
    for raw_url in candidate_urls:
        if not raw_url or raw_url == official_preview_url or raw_url in seen_urls:
            continue
        seen_urls.add(raw_url)
        if is_low_signal_image_url(raw_url):
            skips.append({"id": story_id, "url": raw_url, "reason": "low_signal_filtered"})
            continue
        deduped_urls.append(raw_url)

    probed: list[tuple[int, bytes, str, str, int | None, int | None, int | None, str]] = []
    for url in deduped_urls[:max_candidates_to_probe]:
        payload, ext, reason, status_code, width, height, safe_url = _fetch_and_decode_image(
            url, official_preview=False, min_bytes=min_bytes
        )
        if reason is not None or payload is None or ext is None:
            entry = {"id": story_id, "url": safe_url, "reason": reason, "status_code": status_code}
            if reason in {"too_small", "too_small_bytes", "svg_unsupported", "low_signal_filtered"}:
                skips.append(entry)
            else:
                warnings.append(entry)
            continue
        digest = hashlib.sha256(payload).hexdigest()
        if digest in seen_sha:
            skips.append({"id": story_id, "url": safe_url, "reason": "duplicate_content"})
            continue
        seen_sha.add(digest)
        probed.append((len(payload), payload, ext, digest, status_code, width, height, safe_url))

    # Rank strictly by byte size descending so the user picks from the largest candidate images.
    probed.sort(key=lambda item: item[0], reverse=True)
    winners = probed[:max_inline]
    for dropped in probed[max_inline:]:
        skips.append({"id": story_id, "url": dropped[7], "reason": "smaller_than_top_n", "byte_size": dropped[0]})

    if winners:
        save_dir.mkdir(parents=True, exist_ok=True)
    base_stem = sanitize_filename_stem(title)
    for idx, (size, payload, ext, digest, status_code, width, height, safe_url) in enumerate(winners, 1):
        out_path = save_dir / f"{base_stem}_{idx}{ext}"
        out_path.write_bytes(payload)
        saved.append(
            ArticleImageResult(
                path=str(out_path),
                sha256=digest,
                status_code=status_code,
                width=width,
                height=height,
                byte_size=size,
                source_url=safe_url,
                official_preview=False,
            )
        )

    if existing_sha256 is not None:
        existing_sha256.update(seen_sha)
    return saved, warnings, skips
