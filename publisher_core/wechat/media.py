"""Thread-safe WeChat media uploader with MD5 cache dedup and <=1 MiB compression."""

from __future__ import annotations

import hashlib
import io
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from publisher_core.db import get_db
from publisher_core.logging import get_logger
from publisher_core.security import redact_secrets
from publisher_core.wechat.token import TokenManager, WeChatError, init_wechat_cache

logger = get_logger(__name__)

MAX_WECHAT_IMAGE_BYTES = 1024 * 1024
_UPLOAD_IMG_URL = "https://api.weixin.qq.com/cgi-bin/media/uploadimg"
_ADD_MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"


def prepare_image_for_wechat(
    image_path: Path,
    *,
    max_bytes: int = MAX_WECHAT_IMAGE_BYTES,
) -> tuple[bytes, str, str, bool, bool]:
    """Return (payload_bytes, filename, content_type, was_compressed, was_converted)."""
    raw = image_path.read_bytes()
    suffix = image_path.suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png"} and len(raw) <= max_bytes:
        mime = "image/png" if suffix == ".png" else "image/jpeg"
        return raw, image_path.name, mime, False, False

    was_converted = suffix not in {".jpg", ".jpeg", ".png"}
    was_compressed = len(raw) > max_bytes

    with Image.open(io.BytesIO(raw)) as img:
        has_alpha = img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info)
        if has_alpha:
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            rgb = bg
        else:
            rgb = img.convert("RGB")

        work = rgb
        for scale in (1.0, 0.85, 0.7, 0.55):
            if scale < 1.0:
                new_size = (max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale)))
                work = rgb.resize(new_size, Image.Resampling.LANCZOS)
            for quality in (90, 82, 74, 65, 55):
                buf = io.BytesIO()
                work.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
                if len(data) <= max_bytes:
                    return data, f"{image_path.stem}.jpg", "image/jpeg", was_compressed or (len(data) < len(raw) and not was_converted), was_converted

    raise WeChatError(f"Image exceeds {max_bytes} bytes even after compression: {image_path}")


def compress_image_for_wechat(
    image_path: Path,
    *,
    max_bytes: int = MAX_WECHAT_IMAGE_BYTES,
) -> tuple[bytes, str, str]:
    """Return (payload_bytes, filename, content_type) suitable for WeChat (<= max_bytes)."""
    payload, filename, mime, _, _ = prepare_image_for_wechat(image_path, max_bytes=max_bytes)
    return payload, filename, mime


class MediaManager:
    """Thread-safe uploader caching MD5-deduped media IDs and URLs in wechat_cache.db."""

    def __init__(self, token_manager: TokenManager, *, cache_db: Path | None = None) -> None:
        self.tokens = token_manager
        self.cache_db = Path(cache_db) if cache_db else token_manager.cache_db
        self._db_lock = threading.Lock()
        self.stats: dict[str, int] = {"compressed": 0, "converted": 0, "uploaded": 0, "cache_hits": 0}
        init_wechat_cache(self.cache_db)

    def reset_stats(self) -> None:
        """Reset per-run image upload counters."""
        with self._db_lock:
            self.stats = {"compressed": 0, "converted": 0, "uploaded": 0, "cache_hits": 0}

    def _bump(self, key: str) -> None:
        with self._db_lock:
            self.stats[key] = self.stats.get(key, 0) + 1

    def _lookup_cache(self, file_md5: str, upload_type: str) -> dict[str, Any] | None:
        today = datetime.now().strftime("%Y-%m-%d")
        with self._db_lock, get_db(self.cache_db) as conn:
            row = conn.execute(
                """
                SELECT media_id, media_url
                FROM image_uploads
                WHERE file_md5 = ? AND upload_date = ? AND upload_type = ? AND appid = ?
                """,
                (file_md5, today, upload_type, self.tokens.appid),
            ).fetchone()
            return dict(row) if row else None

    def _save_cache(
        self,
        *,
        image_path: Path,
        file_md5: str,
        file_size: int,
        upload_type: str,
        media_id: str | None,
        media_url: str,
    ) -> None:
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        with self._db_lock, get_db(self.cache_db) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO image_uploads
                    (file_path, file_name, file_md5, file_size, upload_date, upload_type, media_id, media_url, appid, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(image_path),
                    image_path.name,
                    file_md5,
                    file_size,
                    today,
                    upload_type,
                    media_id,
                    media_url,
                    self.tokens.appid,
                    now.isoformat(),
                ),
            )

    def upload_article_image(self, image_path: Path) -> str:
        """Upload an inline article image and return its mmbiz URL."""
        path = Path(image_path)
        if not path.is_file():
            raise WeChatError(f"Local image does not exist: {path}")
        payload, filename, mime, was_compressed, was_converted = prepare_image_for_wechat(path)
        if was_compressed:
            self._bump("compressed")
        if was_converted:
            self._bump("converted")
        file_md5 = hashlib.md5(payload).hexdigest()
        cached = self._lookup_cache(file_md5, "article_img")
        if cached and cached.get("media_url"):
            self._bump("cache_hits")
            return str(cached["media_url"])

        token = self.tokens.get_access_token()
        try:
            resp = requests.post(
                _UPLOAD_IMG_URL,
                params={"access_token": token},
                files={"media": (filename, payload, mime)},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            safe_msg = redact_secrets(str(exc), extra_secrets=(token, self.tokens.appid, self.tokens.appsec))
            raise WeChatError(f"WeChat media upload failed: {safe_msg}") from None
        if "url" not in data:
            raise WeChatError(
                f"WeChat uploadimg error {data.get('errcode')}: {data.get('errmsg')}",
                errcode=data.get("errcode"),
            )
        url = str(data["url"])
        self._save_cache(
            image_path=path,
            file_md5=file_md5,
            file_size=len(payload),
            upload_type="article_img",
            media_id=None,
            media_url=url,
        )
        self._bump("uploaded")
        return url

    def upload_cover_image(self, image_path: Path) -> tuple[str, str]:
        """Upload a permanent cover image material and return (media_id, media_url)."""
        path = Path(image_path)
        if not path.is_file():
            raise WeChatError(f"Cover image does not exist: {path}")
        payload, filename, mime, was_compressed, was_converted = prepare_image_for_wechat(path)
        if was_compressed:
            self._bump("compressed")
        if was_converted:
            self._bump("converted")
        file_md5 = hashlib.md5(payload).hexdigest()
        cached = self._lookup_cache(file_md5, "thumb")
        if cached and cached.get("media_id"):
            self._bump("cache_hits")
            return str(cached["media_id"]), str(cached.get("media_url") or "")

        token = self.tokens.get_access_token()
        try:
            resp = requests.post(
                _ADD_MATERIAL_URL,
                params={"access_token": token, "type": "image"},
                files={"media": (filename, payload, mime)},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            safe_msg = redact_secrets(str(exc), extra_secrets=(token, self.tokens.appid, self.tokens.appsec))
            raise WeChatError(f"WeChat media upload failed: {safe_msg}") from None
        if "media_id" not in data:
            raise WeChatError(
                f"WeChat add_material error {data.get('errcode')}: {data.get('errmsg')}",
                errcode=data.get("errcode"),
            )
        media_id = str(data["media_id"])
        media_url = str(data.get("url") or "")
        self._save_cache(
            image_path=path,
            file_md5=file_md5,
            file_size=len(payload),
            upload_type="thumb",
            media_id=media_id,
            media_url=media_url,
        )
        self._bump("uploaded")
        return media_id, media_url
