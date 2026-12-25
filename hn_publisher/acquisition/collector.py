"""Production Hacker News article, discussion, and top-N image collector."""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from hn_publisher.acquisition.discussion import archive_and_sample_discussion
from hn_publisher.acquisition.extractors import (
    DESKTOP_HEADERS,
    MAX_RECOVERY_BYTES,
    ArticleExtraction,
    extract_html_article,
    extract_pdf_text,
    fetch_x_oembed,
    is_pdf_bytes,
    is_x_status_url,
)
from hn_publisher.acquisition.images import select_and_save_top_images
from hn_publisher.models import AssetKind, SourceType, Stage
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.policy.content_quality import classify_article_content
from hn_publisher.policy.visual_policy import is_github_page_url, is_github_social_preview_url
from hn_publisher.storage.db import HNStore
from publisher_core.security import SecurityError, validate_url

HN_ALGOLIA_ITEM = "https://hn.algolia.com/api/v1/items/{item_id}"
HN_FIREBASE_ITEM = "https://hacker-news.firebaseio.com/v0/item/{item_id}.json"
HN_USER_AGENT = "hacknews2md/3.0"


def _strip_html(html_text: str) -> str:
    if not html_text:
        return ""
    return BeautifulSoup(html_text, "html.parser").get_text(" ", strip=True)


def _flatten_algolia_comments(item: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    submitter = str(item.get("author") or "")
    comments: list[dict[str, Any]] = []

    def walk(children: list[dict[str, Any]], branch_id: str | None) -> None:
        for child in children or []:
            if not isinstance(child, dict):
                continue
            cid = str(child.get("id") or "")
            text = _strip_html(str(child.get("text") or ""))
            cur_branch = branch_id or cid
            if text:
                comments.append(
                    {
                        "id": cid,
                        "author": str(child.get("author") or "anon"),
                        "parent_id": str(child.get("parent_id") or ""),
                        "branch_id": cur_branch,
                        "text": text,
                    }
                )
            walk(child.get("children") or [], cur_branch)

    walk(item.get("children") or [], None)
    return comments, submitter


def _fetch_firebase_comments(story_id: int, *, max_comments: int = 120) -> tuple[list[dict[str, Any]], str, str]:
    comments: list[dict[str, Any]] = []
    submitter = ""
    story_text = ""
    try:
        resp = requests.get(
            HN_FIREBASE_ITEM.format(item_id=story_id),
            headers={"User-Agent": HN_USER_AGENT},
            timeout=10,
        )
        root = resp.json() if resp.status_code == 200 else {}
        if not isinstance(root, dict):
            return comments, submitter, story_text
        submitter = str(root.get("by") or "")
        story_text = _strip_html(str(root.get("text") or ""))
        queue: list[tuple[int, str]] = [(int(k), str(k)) for k in (root.get("kids") or [])[:40]]
        seen = 0
        while queue and seen < max_comments:
            cid, branch_id = queue.pop(0)
            seen += 1
            try:
                cresp = requests.get(
                    HN_FIREBASE_ITEM.format(item_id=cid),
                    headers={"User-Agent": HN_USER_AGENT},
                    timeout=8,
                )
                cd = cresp.json() if cresp.status_code == 200 else None
            except requests.RequestException:
                continue
            if not isinstance(cd, dict) or cd.get("deleted") or cd.get("dead"):
                continue
            text = _strip_html(str(cd.get("text") or ""))
            if text:
                comments.append(
                    {
                        "id": str(cid),
                        "author": str(cd.get("by") or "anon"),
                        "parent_id": str(cd.get("parent") or ""),
                        "branch_id": branch_id,
                        "text": text,
                    }
                )
            for kid in (cd.get("kids") or [])[:5]:
                queue.append((int(kid), branch_id))
    except (requests.RequestException, ValueError):
        pass
    return comments, submitter, story_text


def fetch_hn_discussion_via_api(story_id: int) -> tuple[list[dict[str, Any]], str, str]:
    """Fetch HN discussion via Algolia item API with Firebase API fallback."""
    try:
        resp = requests.get(
            HN_ALGOLIA_ITEM.format(item_id=story_id),
            headers={"User-Agent": HN_USER_AGENT},
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict):
                comments, submitter = _flatten_algolia_comments(data)
                self_text = _strip_html(str(data.get("text") or ""))
                return comments, submitter, self_text
    except (requests.RequestException, ValueError):
        pass
    return _fetch_firebase_comments(story_id)


def _extract_youtube_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in {"youtu.be", "www.youtu.be"}:
        vid = parsed.path.strip("/").split("/")[0]
        return vid or None
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parsed.path == "/watch":
            vals = parse_qs(parsed.query).get("v")
            return vals[0] if vals else None
        for prefix in ("/shorts/", "/embed/", "/live/"):
            if parsed.path.startswith(prefix):
                return parsed.path[len(prefix) :].split("/")[0] or None
    return None


def try_youtube_transcript(url: str) -> ArticleExtraction | None:
    """Attempt YouTube transcript extraction when optional youtube-transcript-api is available."""
    vid = _extract_youtube_video_id(url)
    if not vid:
        return None
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore[import-not-found]

        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):
            fetched = api.fetch(vid, languages=["en", "zh", "zh-Hans", "zh-CN"])
            text = " ".join(getattr(s, "text", "") for s in fetched).strip()
        else:
            rows = YouTubeTranscriptApi.get_transcript(vid, languages=["en", "zh", "zh-Hans", "zh-CN"])
            text = " ".join(str(r.get("text", "")) for r in rows).strip()
        if text:
            return ArticleExtraction(
                text=text,
                source_type=SourceType.FULL_TEXT.value,
                source_url=url,
                route="youtube_transcript",
                failure_reason=classify_article_content(text),
            )
    except Exception:
        return None
    return None


def fetch_page_html_and_images(url: str) -> tuple[bytes, str, list[str], str | None, bool]:
    """Fetch page bytes safely (SSRF-validated, <= 2 MiB) and extract absolute image candidates."""
    safe_url = validate_url(url)
    resp = requests.get(safe_url, headers=DESKTOP_HEADERS, timeout=12, stream=True)
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=16384):
        total += len(chunk)
        if total > MAX_RECOVERY_BYTES:
            break
        chunks.append(chunk)
    raw = b"".join(chunks)
    if is_pdf_bytes(raw):
        return raw, "", [], None, True

    decoded = raw.decode(resp.encoding or "utf-8", errors="replace")
    soup = BeautifulSoup(decoded, "html.parser")
    og_image: str | None = None
    for attrs in (
        {"property": "og:image"},
        {"property": "og:image:secure_url"},
        {"name": "twitter:image"},
    ):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            cand = urljoin(safe_url, str(tag["content"]).strip())
            if cand.startswith(("http://", "https://")):
                og_image = cand
                break

    image_urls: list[str] = []
    if og_image:
        image_urls.append(og_image)
    container = soup.find("article") or soup.find("main") or soup.body or soup
    for img in container.find_all("img"):
        src = str(img.get("src") or "").strip()
        if not src or src.startswith("data:"):
            continue
        full = urljoin(safe_url, src)
        if full.startswith(("http://", "https://")) and full not in image_urls:
            image_urls.append(full)
    return raw, decoded, image_urls[:25], og_image, False


def _is_hn_self_post(url: str, story_id: int) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "news.ycombinator.com" and parsed.path == "/item":
        return str(story_id) in (parse_qs(parsed.query).get("id") or [])
    return False


def _story_needs_collection(story: Any) -> bool:
    has_text = bool(story.article_content.strip()) and (
        story.content_source_type == SourceType.HUMAN_SUPPLIED.value
        or classify_article_content(story.article_content) is None
    )
    has_disc = bool(story.discussion_content.strip())
    if is_github_page_url(story.news_url):
        has_visual = bool(story.github_preview_path and Path(story.github_preview_path).is_file())
    else:
        has_visual = True
    return not (has_text and has_disc and has_visual)


def _collect_single_story(
    story_orig: Any,
    *,
    period: str,
    period_images_dir: Path,
    discussions_dir: Path,
    only_missing: bool,
    max_images: int,
) -> dict[str, Any]:
    """Pure I/O worker collecting one story without touching SQLite."""
    story = copy.deepcopy(story_orig)
    content_warnings: list[dict[str, Any]] = []

    comments, submitter, self_text = fetch_hn_discussion_via_api(story.id)
    if comments:
        sampled, arch_path = archive_and_sample_discussion(
            discussions_dir,
            period,
            story.id,
            comments,
            submitter=submitter,
        )
        story.discussion_content = sampled
        story.discussion_archive_file = str(arch_path)

    # Preserve human_supplied or previously repaired text on --only-missing reruns.
    keep_existing_text = story.content_source_type == SourceType.HUMAN_SUPPLIED.value or (
        only_missing and bool(story.article_content.strip()) and classify_article_content(story.article_content) is None
    )
    candidate_urls: list[str] = []
    og_image: str | None = None

    if not keep_existing_text:
        if _is_hn_self_post(story.news_url, story.id) and self_text:
            story.article_content = self_text
            story.content_source_type = SourceType.HN_SUBMISSION.value
            story.content_source_url = story.discuss_url
        else:
            yt = try_youtube_transcript(story.news_url)
            if yt is not None and yt.failure_reason is None:
                story.article_content = yt.text
                story.content_source_type = yt.source_type
                story.content_source_url = yt.source_url
            else:
                try:
                    raw, decoded, candidate_urls, og_image, is_pdf = fetch_page_html_and_images(story.news_url)
                    if is_pdf:
                        pdf_text = extract_pdf_text(raw)
                        story.article_content = pdf_text
                        story.content_source_type = (
                            SourceType.FULL_TEXT.value if pdf_text else SourceType.EMPTY.value
                        )
                        story.content_source_url = story.news_url
                    else:
                        ext = extract_html_article(decoded, story.news_url)
                        story.article_content = ext.text
                        story.content_source_type = ext.source_type
                        story.content_source_url = story.news_url
                        if not candidate_urls:
                            candidate_urls = list(ext.image_urls)
                except (SecurityError, ValueError, requests.RequestException) as exc:
                    content_warnings.append({"id": story.id, "url": story.news_url, "reason": str(exc)[:160]})
                    story.content_source_type = SourceType.EMPTY.value

            if (
                story.content_source_type == SourceType.EMPTY.value
                and is_x_status_url(story.news_url)
            ):
                oembed = fetch_x_oembed(story.news_url)
                if oembed is not None:
                    story.article_content = oembed.text
                    story.content_source_type = oembed.source_type
                    story.content_source_url = oembed.source_url

            if (
                story.content_source_type == SourceType.EMPTY.value
                and story.title.lower().startswith("show hn:")
                and self_text
            ):
                story.article_content = self_text
                story.content_source_type = SourceType.HN_SUBMISSION.value
                story.content_source_url = story.discuss_url

    if story.content_source_type != SourceType.HUMAN_SUPPLIED.value:
        cq_reason = classify_article_content(story.article_content)
        if cq_reason is not None:
            content_warnings.append({"id": story.id, "url": story.news_url, "reason": cq_reason})

    existing_sha = {a.sha256 for a in story.assets}
    is_gh = is_github_page_url(story.news_url)
    official_preview_url = (
        og_image if (is_gh and og_image and is_github_social_preview_url(og_image)) else None
    )
    saved_imgs, w_list, s_list = select_and_save_top_images(
        candidate_urls,
        period_images_dir,
        story_id=story.id,
        title=story.title,
        max_images=max_images,
        existing_sha256=existing_sha,
        official_preview_url=official_preview_url,
    )
    return {
        "story": story,
        "saved_imgs": saved_imgs,
        "content_warnings": content_warnings,
        "image_warnings": w_list,
        "image_skips": s_list,
        "summary_row": {
            "id": story.id,
            "source_type": story.content_source_type,
            "article_length": len(story.article_content),
            "discussion_length": len(story.discussion_content),
            "images_saved": len(saved_imgs),
        },
    }


def collect_period_stories(
    store: HNStore,
    sm: RunStateMachine,
    images_dir: Path,
    discussions_dir: Path,
    *,
    only_missing: bool = False,
    max_images: int = 3,
    concurrency: int = 3,
) -> dict[str, Any]:
    """Collect article text, branch-sampled HN discussions, and top-N largest valid images."""
    started = datetime.now().isoformat()
    stories = store.list_stories(sm.period, include_skipped=False)
    period_images_dir = Path(images_dir) / sm.period
    period_images_dir.mkdir(parents=True, exist_ok=True)

    content_warnings: list[dict[str, Any]] = []
    image_warnings: list[dict[str, Any]] = []
    image_skips: list[dict[str, Any]] = []
    story_summaries: list[dict[str, Any]] = []

    pending = [s for s in stories if not (only_missing and not _story_needs_collection(s))]
    effective_workers = max(1, min(concurrency, len(pending))) if pending else 1

    collected_by_id: dict[int, dict[str, Any]] = {}
    if pending:
        if effective_workers > 1:
            with ThreadPoolExecutor(max_workers=effective_workers) as pool:
                futures = {
                    s.id: pool.submit(
                        _collect_single_story,
                        s,
                        period=sm.period,
                        period_images_dir=period_images_dir,
                        discussions_dir=discussions_dir,
                        only_missing=only_missing,
                        max_images=max_images,
                    )
                    for s in pending
                }
                for sid, fut in futures.items():
                    collected_by_id[sid] = fut.result()
        else:
            for s in pending:
                collected_by_id[s.id] = _collect_single_story(
                    s,
                    period=sm.period,
                    period_images_dir=period_images_dir,
                    discussions_dir=discussions_dir,
                    only_missing=only_missing,
                    max_images=max_images,
                )

    for story in stories:
        if story.id not in collected_by_id:
            story_summaries.append({"id": story.id, "skipped_complete": True})
            continue
        res = collected_by_id[story.id]
        updated = res["story"]
        content_warnings.extend(res["content_warnings"])
        image_warnings.extend(res["image_warnings"])
        image_skips.extend(res["image_skips"])
        for pos, img in enumerate(res["saved_imgs"]):
            if not img.path:
                continue
            kind = AssetKind.GITHUB_PREVIEW if img.official_preview else AssetKind.IMAGE
            store.add_asset(
                updated.id,
                kind,
                img.path,
                position=pos,
                sha256=img.sha256,
                source_url=img.source_url,
                width=img.width,
                height=img.height,
            )
        store.upsert_story(updated)
        story_summaries.append(res["summary_row"])

    summary = {
        "period": sm.period,
        "count": len(story_summaries),
        "only_missing": only_missing,
        "concurrency": effective_workers,
        "stories": story_summaries,
        "content_warnings": content_warnings,
        "image_warnings": image_warnings,
        "image_skips": image_skips,
    }
    sm.force_status(Stage.COLLECTING)
    sm.record_receipt(
        Stage.COLLECTING,
        started_at=started,
        finished_at=datetime.now().isoformat(),
        success=True,
        output_summary=summary,
    )
    return summary
