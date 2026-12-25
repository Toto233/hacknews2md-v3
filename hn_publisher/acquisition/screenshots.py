"""Playwright screenshot capture stage, reject-only cookie prep, DOM evidence, and contact sheet."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlsplit, urlunsplit

from PIL import Image, ImageDraw

from hn_publisher.acquisition.extractors import DESKTOP_HEADERS
from hn_publisher.models import SourceType, Stage
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.policy.content_quality import (
    classify_article_content,
    classify_blocked_page,
    classify_suspect_screenshot,
    is_hn_rate_limit_page,
)
from hn_publisher.policy.visual_policy import (
    BLOCKED_CAPTURE_POLICY,
    BLOCKED_CAPTURE_REASONS,
    is_github_page_url,
)
from hn_publisher.storage.db import HNStore
from publisher_core.lock import atomic_write_json
from publisher_core.security import SecurityError, sanitize_filename_stem, validate_url

SCREENSHOT_VIEWPORT: dict[str, int] = {"width": 1898, "height": 926}
HN_HOST = "news.ycombinator.com"
DEFAULT_HN_MIN_INTERVAL_SEC = 2.5
DEFAULT_HN_RATE_LIMIT_BACKOFF_SECS: tuple[float, ...] = (3.0, 6.0)

REJECT_ALL_LABELS: tuple[str, ...] = (
    "reject all",
    "reject optional",
    "decline optional",
    "accept only essential cookies",
    "only essential cookies",
    "necessary cookies only",
    "refuse all",
    "全部拒绝",
    "仅接受必要 cookie",
)

_DOM_SIGNALS_JS = """() => {
    const title = document.title || '';
    const h1 = document.querySelector('h1');
    const heading_text = h1 ? (h1.innerText || '').trim().slice(0, 300) : '';
    const body_text = (document.body ? (document.body.innerText || '') : '').trim();
    const article = document.querySelector('article, main, [role="main"]');
    const article_text = article ? (article.innerText || '').trim() : '';
    const has_challenge_dom = Boolean(
        document.querySelector('#challenge-running, #challenge-form, .cf-turnstile, iframe[src*="challenges.cloudflare.com"]')
    );
    const has_captcha_dom = Boolean(
        document.querySelector('.g-recaptcha, .h-captcha, iframe[src*="recaptcha"], iframe[src*="hcaptcha"]')
    );
    const has_article_content = (article_text.length >= 400) || (body_text.length >= 1200 && !has_challenge_dom && !has_captcha_dom);
    return {
        title,
        heading_text,
        body_text: body_text.slice(0, 8000),
        article_text: article_text.slice(0, 20000),
        has_article_content,
        has_challenge_dom,
        has_captcha_dom,
    };
}"""


@dataclass(frozen=True)
class CaptureResult:
    """Result for one story screenshot capture attempt."""

    story_id: int
    news_url: str
    captured: bool
    path: str | None = None
    reason: str | None = None
    suspect_reason: str | None = None
    evidence_path: str | None = None


def _strip_url_query(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def save_capture_evidence(
    evidence_dir: Path,
    period: str,
    title: str,
    news_url: str,
    signals: dict[str, Any],
    *,
    status: str = "unclassified",
) -> Path:
    """Save bounded redacted DOM classification evidence JSON."""
    digest = hashlib.sha256(news_url.encode("utf-8")).hexdigest()[:12]
    stem = sanitize_filename_stem(title, max_length=40, fallback="page")
    path = Path(evidence_dir) / period / f"{stem}_{digest}.json"
    atomic_write_json(
        path,
        {
            "captured_at": datetime.now().isoformat(),
            "url": _strip_url_query(news_url),
            "status": status,
            "title": str(signals.get("title") or "")[:200],
            "heading_text": str(signals.get("heading_text") or "")[:200],
            "body_excerpt": str(signals.get("body_text") or "")[:800],
            "has_article_content": bool(signals.get("has_article_content")),
            "has_challenge_dom": bool(signals.get("has_challenge_dom")),
            "has_captcha_dom": bool(signals.get("has_captcha_dom")),
        },
    )
    return path


def classify_capture_dom(signals: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (blocked_reason, suspect_reason) for rendered browser DOM signals."""
    blocked = classify_blocked_page(signals)
    suspect = classify_suspect_screenshot(signals)
    if blocked in BLOCKED_CAPTURE_REASONS:
        return blocked, None
    if suspect in BLOCKED_CAPTURE_REASONS:
        return suspect, None
    return None, suspect


def _click_reject_cookies(page: Any) -> bool:
    for label in REJECT_ALL_LABELS:
        try:
            locator = page.get_by_role("button", name=label, exact=False)
            if locator.count() > 0 and locator.first.is_visible(timeout=400):
                locator.first.click(timeout=1000)
                return True
        except Exception:
            continue
    return False


def _launch_browser(playwright: Any) -> Any:
    try:
        return playwright.chromium.launch(headless=True, channel="chrome")
    except Exception:
        return playwright.chromium.launch(headless=True)


def run_playwright_capture_stage(
    store: HNStore,
    sm: RunStateMachine,
    images_dir: Path,
    evidence_dir: Path,
    contact_sheet_path: Path,
    *,
    rerun: bool = False,
    playwright_factory: Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    hn_min_interval_sec: float = DEFAULT_HN_MIN_INTERVAL_SEC,
    hn_backoff_secs: tuple[float, ...] = DEFAULT_HN_RATE_LIMIT_BACKOFF_SECS,
) -> dict[str, Any]:
    """Capture screenshots via reusable Playwright Chromium browser with SPA text recovery."""
    started = datetime.now().isoformat()
    stories = store.list_stories(sm.period, include_skipped=False)
    period_images_dir = Path(images_dir) / sm.period
    period_images_dir.mkdir(parents=True, exist_ok=True)

    if playwright_factory is None:
        from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

        playwright_factory = sync_playwright

    items: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    suspect_screenshots: list[dict[str, Any]] = []
    contact_items: list[tuple[int, Path]] = []
    spa_recovered_ids: list[int] = []
    last_hn_request_at: float | None = None
    rate_limit_retries = 0

    with playwright_factory() as p:
        browser = _launch_browser(p)
        try:
            context = browser.new_context(
                viewport=dict(SCREENSHOT_VIEWPORT),
                user_agent=DESKTOP_HEADERS["User-Agent"],
                locale="en-US",
            )
            for story in stories:
                url = story.news_url
                if not url:
                    continue
                if is_github_page_url(url):
                    items.append({"id": story.id, "skipped_github": True, "captured": False})
                    if story.github_preview_path and Path(story.github_preview_path).is_file():
                        contact_items.append((story.id, Path(story.github_preview_path)))
                    continue
                if not rerun and story.screenshot_path and Path(story.screenshot_path).is_file():
                    items.append({"id": story.id, "captured": True, "reused": True, "path": story.screenshot_path})
                    contact_items.append((story.id, Path(story.screenshot_path)))
                    continue

                try:
                    safe_url = validate_url(url)
                except (SecurityError, ValueError) as exc:
                    items.append({"id": story.id, "captured": False, "reason": f"invalid_url:{exc}"})
                    continue

                is_hn = (urlparse(safe_url).hostname or "").lower() == HN_HOST
                if is_hn and last_hn_request_at is not None:
                    remaining = hn_min_interval_sec - (time.monotonic() - last_hn_request_at)
                    if remaining > 0:
                        sleep_fn(remaining)

                page = context.new_page()
                blocked_reason: str | None = None
                suspect_reason: str | None = None
                ev_path: Path | None = None
                shot_path = period_images_dir / f"Screenshot_{story.id}.png"
                nav_error: str | None = None
                signals: dict[str, Any] = {}
                max_attempts = (1 + len(hn_backoff_secs)) if is_hn else 2

                try:
                    for attempt in range(max_attempts):
                        nav_error = None
                        if is_hn:
                            last_hn_request_at = time.monotonic()
                        try:
                            page.goto(safe_url, wait_until="domcontentloaded", timeout=25000)
                            page.wait_for_timeout(1500)
                            _click_reject_cookies(page)
                            page.wait_for_timeout(300)
                        except Exception as exc:
                            nav_error = str(exc)[:200]
                            break
                        signals = page.evaluate(_DOM_SIGNALS_JS) or {}
                        blocked_reason, suspect_reason = classify_capture_dom(signals)
                        ev_path = save_capture_evidence(
                            evidence_dir,
                            sm.period,
                            story.title,
                            safe_url,
                            signals,
                            status=blocked_reason or suspect_reason or "ok",
                        )
                        if is_hn and is_hn_rate_limit_page(signals) and attempt < len(hn_backoff_secs):
                            rate_limit_retries += 1
                            sleep_fn(hn_backoff_secs[attempt])
                            continue
                        if blocked_reason == "http_5xx_error_page" and attempt == 0:
                            page.wait_for_timeout(1200)
                            continue
                        break

                    if nav_error is not None:
                        items.append({"id": story.id, "captured": False, "reason": f"nav_error:{nav_error}"})
                    elif blocked_reason in BLOCKED_CAPTURE_REASONS:
                        store.replace_screenshot(story.id, None)
                        store.record_screenshot_waiver(
                            sm.period,
                            sm.run_id,
                            story.id,
                            safe_url,
                            f"Policy-omitted blocked capture ({blocked_reason})",
                            "publishing_policy",
                            policy=BLOCKED_CAPTURE_POLICY,
                            failure_kind=blocked_reason,
                            evidence_path=str(ev_path) if ev_path else None,
                        )
                        omitted.append({"id": story.id, "reason": blocked_reason, "evidence_path": str(ev_path) if ev_path else None})
                        items.append({"id": story.id, "captured": False, "omitted": True, "reason": blocked_reason})
                    else:
                        page.screenshot(path=str(shot_path), full_page=False, timeout=15000)
                        store.replace_screenshot(story.id, shot_path, source_url=safe_url)
                        store.clear_screenshot_waiver(sm.period, sm.run_id, story.id)
                        contact_items.append((story.id, shot_path))
                        if suspect_reason:
                            suspect_screenshots.append({"id": story.id, "reason": suspect_reason, "path": str(shot_path)})

                        # Opportunistic SPA text recovery when HTTP extract failed/empty.
                        if blocked_reason is None and suspect_reason is None:
                            needs_recovery = (
                                story.content_source_type == SourceType.EMPTY.value
                                or classify_article_content(story.article_content) is not None
                            )
                            rendered = str(signals.get("article_text") or signals.get("body_text") or "").strip()
                            if needs_recovery and classify_article_content(rendered) is None:
                                story.article_content = rendered
                                story.content_source_type = SourceType.FULL_TEXT.value
                                story.content_source_url = safe_url
                                store.upsert_story(story)
                                spa_recovered_ids.append(story.id)

                        items.append(
                            {
                                "id": story.id,
                                "captured": True,
                                "path": str(shot_path),
                                "suspect_reason": suspect_reason,
                                "evidence_path": str(ev_path) if ev_path else None,
                            }
                        )
                finally:
                    page.close()
        finally:
            browser.close()

    sheet = build_screenshot_contact_sheet(contact_items, Path(contact_sheet_path))
    summary = {
        "period": sm.period,
        "captured_count": sum(1 for i in items if i.get("captured")),
        "omitted": omitted,
        "suspect_screenshots": suspect_screenshots,
        "spa_recovered_ids": spa_recovered_ids,
        "contact_sheet_file": str(sheet) if sheet else None,
        "viewport": dict(SCREENSHOT_VIEWPORT),
        "rate_limit_retries": rate_limit_retries,
        "items": items,
    }
    sm.force_status(Stage.CAPTURING)
    sm.record_receipt(
        Stage.CAPTURING,
        started_at=started,
        finished_at=datetime.now().isoformat(),
        success=True,
        output_summary=summary,
        artifacts=[str(sheet)] if sheet else [],
    )
    return summary


def capture_story_screenshots(
    stories: list[dict[str, Any]],
    save_dir: Path,
    evidence_dir: Path,
    period: str,
) -> list[CaptureResult]:
    """Evaluate stories for capture offline; skips GitHub pages and reuses existing files."""
    results: list[CaptureResult] = []
    for story in stories:
        sid = int(story["id"])
        url = str(story.get("news_url") or "")
        if not url or is_github_page_url(url):
            continue
        existing = story.get("screenshot_path")
        if existing and Path(existing).is_file():
            results.append(CaptureResult(story_id=sid, news_url=url, captured=True, path=existing))
            continue
        results.append(CaptureResult(story_id=sid, news_url=url, captured=False, reason="pending_playwright"))
    return results


def build_screenshot_contact_sheet(
    image_items: list[tuple[int, Path]],
    output_path: Path,
    *,
    columns: int = 3,
    tile_size: tuple[int, int] = (480, 300),
) -> Path | None:
    """Assemble saved screenshots into a labeled JPEG contact sheet for low-token screening."""
    valid = [(sid, Path(p)) for sid, p in image_items if Path(p).is_file()]
    if not valid:
        return None
    tw, th = tile_size
    cols = max(1, columns)
    rows = (len(valid) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * tw, rows * th), (240, 242, 245))
    draw = ImageDraw.Draw(canvas)

    for idx, (sid, path) in enumerate(valid):
        r, c = divmod(idx, cols)
        x0, y0 = c * tw, r * th
        try:
            with Image.open(path) as img:
                thumb = img.convert("RGB")
                thumb.thumbnail((tw - 16, th - 36))
                canvas.paste(thumb, (x0 + 8, y0 + 28))
        except OSError:
            draw.rectangle((x0 + 8, y0 + 28, x0 + tw - 8, y0 + th - 8), outline=(200, 60, 60))
        draw.rectangle((x0, y0, x0 + tw, y0 + 24), fill=(30, 41, 59))
        draw.text((x0 + 8, y0 + 6), f"#{sid}  {path.name[:44]}", fill=(255, 255, 255))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="JPEG", quality=80)
    return output_path
