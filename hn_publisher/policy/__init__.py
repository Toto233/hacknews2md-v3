"""Pure domain policy modules (zero I/O, zero network)."""

from hn_publisher.policy.content_quality import (
    MIN_ARTICLE_CONTENT_CHARS,
    classify_article_content,
    classify_blocked_page,
    classify_suspect_screenshot,
    is_http_5xx_error_page,
    is_javascript_shell_content,
    is_paywall_or_shell_content,
    is_x_empty_skeleton,
)
from hn_publisher.policy.headline import RECAP_HEADLINE_LIMIT, build_recap_title, validate_recap_headline
from hn_publisher.policy.keywords import keyword_locations, rendered_heading_candidates, sentences_for_keyword
from hn_publisher.policy.visual_policy import (
    BLOCKED_CAPTURE_POLICY,
    BLOCKED_CAPTURE_REASONS,
    NO_RETRY_CAPTURE_REASONS,
    github_preview_filename,
    has_saved_github_preview,
    is_github_page_url,
    is_github_social_preview_url,
    screenshot_waiver_authorized,
)

__all__ = [
    "BLOCKED_CAPTURE_POLICY",
    "BLOCKED_CAPTURE_REASONS",
    "MIN_ARTICLE_CONTENT_CHARS",
    "NO_RETRY_CAPTURE_REASONS",
    "RECAP_HEADLINE_LIMIT",
    "build_recap_title",
    "classify_article_content",
    "classify_blocked_page",
    "classify_suspect_screenshot",
    "github_preview_filename",
    "has_saved_github_preview",
    "is_github_page_url",
    "is_github_social_preview_url",
    "is_http_5xx_error_page",
    "is_javascript_shell_content",
    "is_paywall_or_shell_content",
    "is_x_empty_skeleton",
    "keyword_locations",
    "rendered_heading_candidates",
    "screenshot_waiver_authorized",
    "sentences_for_keyword",
    "validate_recap_headline",
]
