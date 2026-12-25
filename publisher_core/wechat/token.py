"""WeChat access token manager backed by data/wechat_cache.db."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from publisher_core.db import apply_migrations, get_db
from publisher_core.logging import get_logger
from publisher_core.security import redact_secrets

logger = get_logger(__name__)

WECHAT_CACHE_MIGRATIONS: tuple[tuple[int, str, str], ...] = (
    (
        1,
        "initial_wechat_cache",
        """
        CREATE TABLE IF NOT EXISTS access_tokens (
            appid TEXT PRIMARY KEY,
            access_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            expires_in INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS image_uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            file_md5 TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            upload_date TEXT NOT NULL,
            upload_type TEXT NOT NULL,
            media_id TEXT,
            media_url TEXT NOT NULL,
            appid TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(file_md5, upload_date, upload_type, appid)
        );
        """,
    ),
)

_WECHAT_TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"


class WeChatError(RuntimeError):
    """Generic WeChat API failure."""

    def __init__(self, message: str, *, errcode: int | None = None) -> None:
        super().__init__(message)
        self.errcode = errcode


class WeChatWhitelistError(WeChatError):
    """Non-retryable 40164 invalid IP not in WeChat whitelist."""


def is_whitelist_error(message: str) -> bool:
    """Return True when a WeChat error clearly reports errcode 40164."""
    return "40164" in message and "invalid ip" in message.lower()


def init_wechat_cache(cache_db: Path) -> None:
    """Initialize schema for the shared WeChat cache database."""
    with get_db(cache_db) as conn:
        apply_migrations(conn, WECHAT_CACHE_MIGRATIONS)


class TokenManager:
    """Caches and refreshes WeChat Official Account access tokens."""

    def __init__(self, appid: str, appsec: str, *, cache_db: Path | None = None) -> None:
        self.appid = appid
        self.appsec = appsec
        self.cache_db = Path(cache_db) if cache_db else Path("data/wechat_cache.db")
        init_wechat_cache(self.cache_db)

    def _read_cached(self) -> str | None:
        with get_db(self.cache_db) as conn:
            row = conn.execute(
                "SELECT access_token, expires_at FROM access_tokens WHERE appid = ?",
                (self.appid,),
            ).fetchone()
        if not row:
            return None
        try:
            expires_at = datetime.fromisoformat(str(row["expires_at"]))
        except ValueError:
            return None
        if expires_at <= datetime.now() + timedelta(seconds=120):
            return None
        return str(row["access_token"])

    def _save_cached(self, token: str, expires_in: int) -> None:
        now = datetime.now()
        expires_at = now + timedelta(seconds=max(60, expires_in))
        with get_db(self.cache_db) as conn:
            conn.execute(
                """
                INSERT INTO access_tokens (appid, access_token, created_at, expires_at, expires_in)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(appid) DO UPDATE SET
                    access_token = excluded.access_token,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at,
                    expires_in = excluded.expires_in
                """,
                (self.appid, token, now.isoformat(), expires_at.isoformat(), expires_in),
            )

    def get_access_token(self, *, force_refresh: bool = False, retry_count: int = 2) -> str:
        """Return a valid access token, raising WeChatWhitelistError immediately on 40164."""
        if not force_refresh:
            cached = self._read_cached()
            if cached:
                return cached

        last_error: Exception | None = None
        for attempt in range(max(1, retry_count)):
            try:
                resp = requests.get(
                    _WECHAT_TOKEN_URL,
                    params={
                        "grant_type": "client_credential",
                        "appid": self.appid,
                        "secret": self.appsec,
                    },
                    timeout=15,
                )
                resp.raise_for_status()
                data = resp.json()
            except (requests.RequestException, ValueError) as exc:
                safe_msg = redact_secrets(str(exc), extra_secrets=(self.appid, self.appsec))
                last_error = WeChatError(safe_msg)
                logger.warning("wechat_token_request_failed", attempt=attempt + 1, error=safe_msg)
                continue

            if "access_token" in data:
                token = str(data["access_token"])
                expires_in = int(data.get("expires_in", 7200))
                self._save_cached(token, expires_in)
                return token

            errcode = int(data.get("errcode", -1))
            errmsg = str(data.get("errmsg", "unknown error"))
            message = f"WeChat API error {errcode}: {errmsg}"
            if errcode == 40164 or is_whitelist_error(message):
                raise WeChatWhitelistError(message, errcode=errcode)
            last_error = WeChatError(message, errcode=errcode)
            logger.warning("wechat_token_error", errcode=errcode, errmsg=errmsg)

        raise WeChatError(
            redact_secrets(
                str(last_error or "Could not fetch WeChat access token"),
                extra_secrets=(self.appid, self.appsec),
            )
        ) from None
