"""Article extraction adapters: PDF magic-byte sniffing, X oEmbed, and bounded HTTP recovery."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from hn_publisher.policy.content_quality import classify_article_content
from publisher_core.security import SecurityError, validate_url

X_HOSTS = frozenset({"x.com", "www.x.com", "twitter.com", "www.twitter.com"})
X_OEMBED_URL = "https://publish.x.com/oembed"
MAX_RECOVERY_BYTES = 2 * 1024 * 1024
DESKTOP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass(frozen=True)
class ArticleExtraction:
    """Normalized result returned by any article extractor."""

    text: str
    source_type: str = "full_text"
    source_url: str = ""
    image_urls: list[str] = field(default_factory=list)
    route: str = "http"
    failure_reason: str | None = None


def is_pdf_bytes(data: bytes) -> bool:
    """Return True when leading bytes carry a valid PDF signature."""
    return data.lstrip()[:5] == b"%PDF-"


def extract_pdf_text(data: bytes) -> str:
    """Extract text from PDF bytes using pypdf or PyPDF2 if installed."""
    if not is_pdf_bytes(data):
        return ""
    reader_cls = None
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader_cls = PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore[import-not-found]

            reader_cls = PdfReader
        except ImportError:
            return ""

    reader = reader_cls(io.BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages[:20]]
    return "\n\n".join(p.strip() for p in pages if p.strip())


def is_x_status_url(url: str) -> bool:
    """Return True for X/Twitter post status URLs."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return host in X_HOSTS and "/status/" in parsed.path


def fetch_x_oembed(url: str) -> ArticleExtraction | None:
    """Fetch public unauthenticated X oEmbed metadata (strict host allowlist + SSRF validation)."""
    if not is_x_status_url(url):
        return None
    try:
        safe_url = validate_url(url)
    except (SecurityError, ValueError):
        return None
    try:
        resp = requests.get(
            X_OEMBED_URL,
            params={"url": safe_url, "omit_script": "true"},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return None

    html_snip = str(payload.get("html") or "")
    author = str(payload.get("author_name") or "")
    text = BeautifulSoup(html_snip, "html.parser").get_text(" ", strip=True)
    if not text:
        return None
    full = f"{author}: {text}" if author else text
    return ArticleExtraction(
        text=full,
        source_type="public_page_summary",
        source_url=safe_url,
        route="x_oembed",
    )


def extract_html_article(html: str, source_url: str) -> ArticleExtraction:
    """Extract ordered readable text (excluding script/style) and candidate image URLs."""
    soup = BeautifulSoup(html, "html.parser")
    og_image = soup.find("meta", attrs={"property": "og:image"})
    image_urls: list[str] = []
    if og_image and og_image.get("content"):
        image_urls.append(str(og_image["content"]).strip())
    for img in soup.find_all("img"):
        src = str(img.get("src") or "").strip()
        if src.startswith(("http://", "https://")) and src not in image_urls:
            image_urls.append(src)

    for tag in soup.find_all(["script", "style", "noscript", "svg"]):
        tag.decompose()
    container = soup.find("article") or soup.find("main") or soup.body or soup
    text = container.get_text(" ", strip=True)
    reason = classify_article_content(text)
    return ArticleExtraction(
        text=text,
        source_type="full_text" if reason is None else "empty",
        source_url=source_url,
        image_urls=image_urls[:20],
        route="html",
        failure_reason=reason,
    )


def recover_article_content(url: str) -> ArticleExtraction:
    """Bounded exact-original-URL recovery (SSRF-validated, PDF sniff, desktop headers, X oEmbed)."""
    safe_url = validate_url(url)
    try:
        resp = requests.get(safe_url, headers=DESKTOP_HEADERS, timeout=8, stream=True)
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            total += len(chunk)
            if total > MAX_RECOVERY_BYTES:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
    except requests.RequestException as exc:
        if is_x_status_url(safe_url):
            oembed = fetch_x_oembed(safe_url)
            if oembed is not None:
                return oembed
        return ArticleExtraction(text="", source_type="empty", source_url=safe_url, failure_reason=str(exc))

    if is_pdf_bytes(raw):
        text = extract_pdf_text(raw)
        return ArticleExtraction(
            text=text,
            source_type="full_text" if text else "empty",
            source_url=safe_url,
            route="pdf_magic",
            failure_reason=None if text else "pdf_empty",
        )

    decoded = raw.decode(resp.encoding or "utf-8", errors="replace")
    result = extract_html_article(decoded, safe_url)
    if result.failure_reason is not None and is_x_status_url(safe_url):
        oembed = fetch_x_oembed(safe_url)
        if oembed is not None:
            return oembed
    return result
