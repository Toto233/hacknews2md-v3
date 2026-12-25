"""Acquisition layer for Hacker News stories, discussions, images, extractors, and Playwright screenshots."""

from hn_publisher.acquisition.collector import collect_period_stories, fetch_hn_discussion_via_api, fetch_page_html_and_images
from hn_publisher.acquisition.discussion import archive_and_sample_discussion
from hn_publisher.acquisition.extractors import ArticleExtraction, fetch_x_oembed, is_pdf_bytes, recover_article_content
from hn_publisher.acquisition.hn_front import FrontFetchError, fetch_front_stories, fetch_stories_by_ids
from hn_publisher.acquisition.images import (
    INLINE_ARTICLE_IMAGE_TIMEOUT,
    ArticleImageResult,
    download_article_image,
    is_low_signal_image_url,
    select_and_save_top_images,
    sniff_image_extension,
)
from hn_publisher.acquisition.screenshots import (
    REJECT_ALL_LABELS,
    build_screenshot_contact_sheet,
    capture_story_screenshots,
    classify_capture_dom,
    run_playwright_capture_stage,
    save_capture_evidence,
)

__all__ = [
    "ArticleExtraction",
    "ArticleImageResult",
    "FrontFetchError",
    "INLINE_ARTICLE_IMAGE_TIMEOUT",
    "REJECT_ALL_LABELS",
    "archive_and_sample_discussion",
    "build_screenshot_contact_sheet",
    "capture_story_screenshots",
    "classify_capture_dom",
    "collect_period_stories",
    "download_article_image",
    "fetch_front_stories",
    "fetch_hn_discussion_via_api",
    "fetch_page_html_and_images",
    "fetch_stories_by_ids",
    "fetch_x_oembed",
    "is_low_signal_image_url",
    "is_pdf_bytes",
    "recover_article_content",
    "run_playwright_capture_stage",
    "save_capture_evidence",
    "select_and_save_top_images",
    "sniff_image_extension",
]
