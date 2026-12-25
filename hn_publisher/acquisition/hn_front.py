"""Hacker News /front fetcher with honest User-Agent and non-retryable HTTP 419 recovery."""

from __future__ import annotations

from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from hn_publisher.models import Story
from hn_publisher.storage.db import HNStore
from publisher_core.security import SecurityError, validate_url

HN_USER_AGENT = "hacknews2md/3.0"
HN_FRONT_URL = "https://news.ycombinator.com/front"
HN_ITEM_API = "https://hacker-news.firebaseio.com/v0/item/{item_id}.json"


class FrontFetchError(RuntimeError):
    """Raised when Hacker News front page cannot be fetched (including HTTP 419)."""

    def __init__(self, message: str, *, status_code: int | None = None, retryable: bool = True) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def _domain_is_filtered(url: str, filtered: set[str]) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    return any(host == d or host.endswith(f".{d}") for d in filtered)


def _fetch_item_api(item_id: int) -> dict[str, object] | None:
    try:
        resp = requests.get(
            HN_ITEM_API.format(item_id=item_id),
            headers={"User-Agent": HN_USER_AGENT},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        raise FrontFetchError(f"HN network request failed: {exc}", retryable=True) from None
    return data if isinstance(data, dict) else None


def parse_front_html(html: str) -> list[dict[str, object]]:
    """Parse ordered HN front-page story entries from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    entries: list[dict[str, object]] = []
    for row in soup.select("tr.athing"):
        raw_id = row.get("id")
        if not raw_id or not str(raw_id).isdigit():
            continue
        title_link = row.select_one(".titleline > a")
        if title_link is None:
            continue
        title = title_link.get_text(" ", strip=True)
        href = str(title_link.get("href") or "").strip()
        if href.startswith("item?id="):
            href = f"https://news.ycombinator.com/{href}"
        item_id = int(str(raw_id))
        entries.append(
            {
                "id": item_id,
                "title": title,
                "news_url": href,
                "discuss_url": f"https://news.ycombinator.com/item?id={item_id}",
            }
        )
    return entries


def _is_ask_hn_title(title: str) -> bool:
    return title.strip().lower().startswith("ask hn:")


def _select_and_build_stories(
    candidates: list[dict[str, object]],
    store: HNStore,
    period: str,
    *,
    limit: int = 10,
    ignore_history: bool = False,
) -> list[Story]:
    filtered = store.list_filtered_domains()
    seen_ids = set() if ignore_history else store.seen_story_ids(exclude_period=period)
    seen_urls = set() if ignore_history else store.seen_story_urls(exclude_period=period)
    selected: list[Story] = []
    for entry in candidates:
        item_id = int(entry["id"])  # type: ignore[arg-type]
        title = str(entry.get("title") or "").strip()
        if item_id in seen_ids or _is_ask_hn_title(title):
            continue
        url = str(entry.get("news_url") or "").strip()
        if not url:
            continue
        try:
            url = validate_url(url)
        except (SecurityError, ValueError):
            continue
        if _domain_is_filtered(url, filtered) or url in seen_urls:
            continue
        selected.append(
            Story(
                id=item_id,
                period=period,
                rank=len(selected) + 1,
                title=title,
                news_url=url,
                discuss_url=f"https://news.ycombinator.com/item?id={item_id}",
            )
        )
        seen_ids.add(item_id)
        seen_urls.add(url)
        if len(selected) >= limit:
            break
    return selected


def fetch_front_stories(
    store: HNStore,
    period: str,
    *,
    limit: int = 10,
    html_text: str | None = None,
    ignore_history: bool = False,
) -> list[Story]:
    """Fetch HN /front with honest UA, stopping immediately on HTTP 419."""
    if html_text is None:
        try:
            resp = requests.get(HN_FRONT_URL, headers={"User-Agent": HN_USER_AGENT}, timeout=15)
        except requests.RequestException as exc:
            raise FrontFetchError(f"HN network request failed: {exc}", retryable=True) from None
        if resp.status_code == 419:
            raise FrontFetchError(
                "HN /front returned HTTP 419 (non-retryable). Inspect /front in a browser and pass --front-ids.",
                status_code=419,
                retryable=False,
            )
        try:
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise FrontFetchError(f"HN network request failed: {exc}", retryable=True) from None
        html_text = resp.text
    entries = parse_front_html(html_text)
    return _select_and_build_stories(entries, store, period, limit=limit, ignore_history=ignore_history)


def fetch_stories_by_ids(
    item_ids: list[int],
    store: HNStore,
    period: str,
    *,
    limit: int = 10,
    ignore_history: bool = False,
) -> list[Story]:
    """Resolve browser-observed /front item IDs via the official HN item API."""
    candidates: list[dict[str, object]] = []
    for item_id in item_ids:
        data = _fetch_item_api(item_id)
        if not data or data.get("type") != "story" or data.get("dead") or data.get("deleted"):
            continue
        url = str(data.get("url") or f"https://news.ycombinator.com/item?id={item_id}")
        candidates.append(
            {
                "id": item_id,
                "title": str(data.get("title") or "").strip(),
                "news_url": url,
                "discuss_url": f"https://news.ycombinator.com/item?id={item_id}",
            }
        )
    return _select_and_build_stories(candidates, store, period, limit=limit, ignore_history=ignore_history)
