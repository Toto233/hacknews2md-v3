"""Facade combining TokenManager, MediaManager, and DraftManager (linear DAG leaf)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from publisher_core.wechat.draft import DraftManager
from publisher_core.wechat.media import MediaManager
from publisher_core.wechat.token import TokenManager


class WeChatClient:
    """Facade combining TokenManager, MediaManager, and DraftManager."""

    def __init__(self, appid: str, appsec: str, *, cache_db: Path | None = None) -> None:
        self.cache_db = Path(cache_db) if cache_db else Path("data/wechat_cache.db")
        self.tokens = TokenManager(appid, appsec, cache_db=self.cache_db)
        self.media = MediaManager(self.tokens, cache_db=self.cache_db)
        self.drafts = DraftManager(self.tokens, self.media)

    def get_access_token(self, *, force_refresh: bool = False, retry_count: int = 2) -> str:
        """Delegate token fetch."""
        return self.tokens.get_access_token(force_refresh=force_refresh, retry_count=retry_count)

    def get_draft(self, media_id: str) -> dict[str, Any]:
        """Delegate UTF-8 single-draft readback."""
        return self.drafts.get_draft(media_id)

    def add_draft_smart(
        self,
        articles: list[dict[str, Any]],
        *,
        strict_images: bool = False,
        cover_image_path: Path | None = None,
    ) -> str:
        """Delegate concurrent-upload draft creation."""
        return self.drafts.add_draft_smart(
            articles,
            strict_images=strict_images,
            cover_image_path=cover_image_path,
        )
