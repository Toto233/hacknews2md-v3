"""Conservative, shared quality checks for collected text and rendered pages."""

from __future__ import annotations

import re
from typing import Any

MIN_ARTICLE_CONTENT_CHARS = 100
PAYWALL_OR_SHELL_MARKERS = (
    "subscribe to read",
    "subscribe now",
    "barrier-page",
    "this article is for subscribers",
    "purchase a subscription",
    "to continue reading",
)
_ACCESS_HEADING = re.compile(
    r"^(?:(?:(?:error|http)\s*)?403(?:\s*[:\-–]?\s*(?:forbidden|access denied|禁止访问))?"
    r"|forbidden|access denied|permission denied|request blocked"
    r"|(?:sorry,?\s*)?you (?:have been|are) blocked|拒绝访问|访问被拒绝)"
    r"(?:\s*[|\-–]\s*(?:nginx|apache|cloudflare))?[.!]?$",
    re.IGNORECASE,
)
_ACCESS_MESSAGE = re.compile(
    r"^(?:you (?:do not|don't) have permission to access\b"
    r"|access to (?:this (?:page|site|resource)|the requested (?:url|resource)) is denied\b"
    r"|您没有权限访问|你没有权限访问)",
    re.IGNORECASE,
)
_VERIFICATION_HEADING = re.compile(
    r"^(?:just a moment|(?:please\s+)?verify (?:that )?you are (?:a )?human"
    r"|(?:let['’]s\s+)?confirm (?:that )?you are (?:a )?human"
    r"|human verification|security (?:check|verification)|captcha|robot check"
    r"|attention required|人机验证|安全验证|请完成验证|请验证您是真人)"
    r"[.!…]*(?:\s*[|\-–]\s*cloudflare)?[.!…]*$",
    re.IGNORECASE,
)
_VERIFICATION_MESSAGE = re.compile(
    r"(?:verify(?:ing)? (?:that )?you are (?:a )?human"
    r"|checking your browser|performing security verification"
    r"|enable javascript and cookies to continue|complete (?:the |a )?captcha"
    r"|confirm (?:that )?you are not a robot|checking if (?:the )?site connection is secure"
    r"|review (?:the )?security of your connection|完成(?:人机验证|验证码)|验证您是真人"
    r"|we need to check you['’]re not a robot before you can enter this site"
    r"|you need to verify that you(?:['’]re| are) not a robot by solving a captcha puzzle"
    r"|complete the security check before continuing)",
    re.IGNORECASE,
)
_CONFIRM_PREFIX = re.compile(
    r"^(?:(?:let['’]s\s+)?confirm (?:that )?you are (?:a )?human"
    r"|(?:please\s+)?verify (?:that )?you are (?:a )?human|human verification)[.!…]*\s+",
    re.IGNORECASE,
)
_HN_RATE_LIMIT = re.compile(
    r"^(?:Hacker News\s+)?Sorry,? we['’]re not able to serve your requests this quickly[.!]?"
    r"(?:\s+reload)?$",
    re.IGNORECASE,
)
_EDGE_ACCESS_SHELL = re.compile(
    r"^(?:access denied\s+){1,2}you (?:do not|don't) have permission to access\b",
    re.IGNORECASE,
)
_JAVASCRIPT_SHELL = re.compile(
    r"^(?:[^.!?]{1,160}\s+)?(?:we(?:'re| are) sorry,? (?:but )?[^.!?]{1,100} "
    r"does(?:n't| not) work properly without javascript enabled|"
    r"you need to enable javascript to run this app|"
    r"javascript is not available\b.*?(?:enable javascript|disabled in this browser))[.!]?"
    r"(?:\s+please enable (?:it|javascript) to continue[.!]?)?",
    re.IGNORECASE,
)
_HTTP_5XX_HEADING = re.compile(
    r"^(?:(?:error|http)\s*)?(?:502|503|504)\b"
    r"(?:\s*[:\-–]?\s*(?:bad gateway|service (?:temporarily )?unavailable|gateway time-?out))?"
    r"|^(?:502\s+)?bad gateway|^(?:503\s+)?service (?:temporarily )?unavailable|^(?:504\s+)?gateway time-?out",
    re.IGNORECASE,
)
_X_SKELETON_MARKERS = (
    "what's happening",
    "what’s happening",
    "relevant people",
    "scan to get the app",
)


def _normalized_text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _has_distinct_prose(content: str) -> bool:
    sentences = {
        part.strip().casefold()
        for part in re.split(r"[.!?。！？]", content)
        if len(part.strip()) >= 25
    }
    return len(content.strip()) >= 500 and len(sentences) >= 3


def is_hn_rate_limit_page(signals: dict[str, Any]) -> bool:
    """Return True when rendered DOM signals match HN's transient rate-limit page."""
    if not isinstance(signals, dict) or signals.get("has_article_content") is True:
        return False
    return bool(_HN_RATE_LIMIT.fullmatch(_normalized_text(signals.get("body_text"))))


def classify_blocked_page(signals: dict[str, Any]) -> str | None:
    """Identify short block/verification interstitials while letting real articles veto."""
    title = _normalized_text(signals.get("title"))
    body = _normalized_text(signals.get("body_text"))
    heading = _normalized_text(signals.get("heading_text"))
    raw_body = signals.get("body_text")
    first_line = (
        next((_normalized_text(line) for line in raw_body.splitlines() if line.strip()), "")
        if isinstance(raw_body, str)
        else ""
    )
    if signals.get("has_article_content") is True or len(body) > 1800:
        return None
    if _HN_RATE_LIMIT.fullmatch(body):
        return "access_denied"
    if _EDGE_ACCESS_SHELL.match(body) and "on this server" in body.casefold() and "reference #" in body.casefold():
        return "access_denied"

    lowered_body = body.lower()
    cloudflare_shell = (
        re.match(
            r"^(?:Attention Required!?(?:\s*\|\s*Cloudflare)?\s+)?"
            r"(?:Please enable cookies\.?\s+)?Sorry,? you have been blocked\b",
            body,
            re.I,
        )
        and "why have i been blocked?" in lowered_body
        and "cloudflare ray id" in lowered_body
        and "what can i do to resolve this?" in lowered_body
    )
    if cloudflare_shell:
        return "access_denied"

    reddit_block_shell = (
        len(body) <= 900
        and re.match(
            r"^(?:Reddit\s*[-–|:]\s*)?You(?:['’]ve| have) been blocked by network security\b",
            body,
            re.I,
        )
        and "log in to your reddit account" in lowered_body
        and ("file a ticket" in lowered_body or "developer token" in lowered_body)
    )
    if reddit_block_shell:
        return "access_denied"

    text_only = not any(
        key in signals
        for key in ("title", "heading_text", "has_article_content", "has_challenge_dom", "has_captcha_dom")
    )
    if text_only and _has_distinct_prose(body):
        return None
    if any(_ACCESS_HEADING.fullmatch(v) for v in (title, heading, first_line)) or _ACCESS_MESSAGE.match(first_line):
        return "access_denied"

    challenge_dom = signals.get("has_challenge_dom") is True
    captcha_dom = signals.get("has_captcha_dom") is True
    verification_heading = any(_VERIFICATION_HEADING.fullmatch(v) for v in (title, heading, first_line))
    verification_message = _VERIFICATION_MESSAGE.search(body[:600]) is not None
    flattened_heading = _CONFIRM_PREFIX.match(body)
    flattened_message = (
        _VERIFICATION_MESSAGE.search(body[flattened_heading.end() : 600])
        if flattened_heading
        else None
    )
    if (
        (verification_heading and (verification_message or challenge_dom or captcha_dom))
        or (challenge_dom and verification_message)
        or (flattened_heading and flattened_message)
    ):
        return "verification_required"
    return None


def is_http_5xx_error_page(signals: dict[str, Any]) -> bool:
    """Recognize concise rendered HTTP 502/503/504 gateway error pages."""
    if not isinstance(signals, dict) or not signals or signals.get("has_article_content") is True:
        return False
    body = _normalized_text(signals.get("body_text"))
    if len(body) > 500 or _has_distinct_prose(body):
        return False
    title = _normalized_text(signals.get("title"))
    heading = _normalized_text(signals.get("heading_text"))
    raw_body = signals.get("body_text")
    first_line = (
        next((_normalized_text(line) for line in raw_body.splitlines() if line.strip()), "")
        if isinstance(raw_body, str)
        else ""
    )
    candidates = [v for v in (title, heading, first_line) if v]
    return bool(candidates) and any(_HTTP_5XX_HEADING.search(v) is not None for v in candidates)


def is_x_empty_skeleton(signals: dict[str, Any]) -> bool:
    """Recognize an unloaded X/Twitter post shell containing only chrome/footer text."""
    if not isinstance(signals, dict) or not signals or signals.get("has_article_content") is True:
        return False
    body = _normalized_text(signals.get("body_text"))
    if not body or len(body) > 450 or _has_distinct_prose(body):
        return False
    heading = _normalized_text(signals.get("heading_text")).casefold()
    if heading not in {"", "post"}:
        return False
    lowered = body.casefold()
    return "x corp" in lowered and any(marker in lowered for marker in _X_SKELETON_MARKERS)


def classify_suspect_screenshot(signals: dict[str, Any]) -> str | None:
    """Flag rendered DOMs that look like error pages, skeletons, or ad interstitials."""
    if not isinstance(signals, dict) or not signals or signals.get("has_article_content") is True:
        return None
    body = _normalized_text(signals.get("body_text"))
    heading = _normalized_text(signals.get("heading_text"))
    lowered = body.casefold()
    if is_http_5xx_error_page(signals):
        return "http_5xx_error_page"
    if is_x_empty_skeleton(signals):
        return "x_empty_skeleton"
    if (
        len(body) <= 800
        and "skip ad" in lowered
        and (
            "redirected back to" in lowered
            or "continue to " in lowered
            or re.search(r"\bin \d+\s*seconds?\b", lowered) is not None
        )
    ):
        return "ad_interstitial"
    if len(body) < 30 and not heading:
        return "empty_or_skeleton_page"
    return None


def is_javascript_shell_content(content: object) -> bool:
    """Recognize a short JavaScript prerequisite page with no article body."""
    return isinstance(content, str) and len(content) <= 500 and bool(
        _JAVASCRIPT_SHELL.search(_normalized_text(content))
    )


def is_paywall_or_shell_content(content: str) -> bool:
    """Recognize site shells while allowing a substantial article footer."""
    if is_javascript_shell_content(content):
        return True
    lowered = content.lower()
    offsets = [lowered.find(marker) for marker in PAYWALL_OR_SHELL_MARKERS if marker in lowered]
    if not offsets:
        return False
    offset = min(offsets)
    prefix = content[:offset].strip()
    optional_footer_only = not any(
        marker in lowered for marker in PAYWALL_OR_SHELL_MARKERS if marker != "subscribe now"
    )
    if optional_footer_only and offset >= len(content) * 0.7 and _has_distinct_prose(prefix):
        return False
    return True


def classify_article_content(content: str) -> str | None:
    """Return a known failure reason, or None when text passes deterministic checks."""
    if not content or not content.strip():
        return "empty"
    blocked = classify_blocked_page({"body_text": content})
    if blocked:
        return blocked
    if is_paywall_or_shell_content(content):
        return "paywall_or_shell"
    if len(content.strip()) < MIN_ARTICLE_CONTENT_CHARS:
        return "too_short"
    return None
