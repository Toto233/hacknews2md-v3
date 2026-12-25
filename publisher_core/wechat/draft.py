"""WeChat draft manager with concurrent image uploads and single-pass BS4 rewrite."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup
from PIL import Image

from publisher_core.logging import get_logger
from publisher_core.security import redact_secrets
from publisher_core.wechat.media import MediaManager
from publisher_core.wechat.token import TokenManager, WeChatError

logger = get_logger(__name__)

_ADD_DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"
_GET_DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/get"


def _fmt_ratio(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _center_crop_coords(width: int, height: int, target_ratio: float) -> str:
    if width <= 0 or height <= 0:
        return "0_0_1_1"
    ratio = width / height
    if abs(ratio - target_ratio) < 0.01:
        return "0_0_1_1"
    if ratio > target_ratio:
        crop_w = height * target_ratio
        x1 = (width - crop_w) / 2 / width
        return f"{_fmt_ratio(x1)}_0_{_fmt_ratio(1.0 - x1)}_1"
    crop_h = width / target_ratio
    y1 = (height - crop_h) / 2 / height
    return f"0_{_fmt_ratio(y1)}_1_{_fmt_ratio(1.0 - y1)}"


def build_cover_crop_fields(cover_path: Path | None) -> dict[str, str]:
    """Return normalized WeChat crop coordinates for 21:9 header and 1:1 share preview."""
    if cover_path is None or not Path(cover_path).is_file():
        return {}
    try:
        with Image.open(cover_path) as img:
            width, height = img.size
    except OSError:
        return {}
    return {
        "pic_crop_235_1": _center_crop_coords(width, height, 2.35),
        "pic_crop_1_1": _center_crop_coords(width, height, 1.0),
    }


def _is_remote_src(src: str) -> bool:
    return src.startswith(("http://", "https://", "data:"))


class DraftManager:
    """Uploads article images concurrently and manages WeChat drafts."""

    def __init__(self, token_manager: TokenManager, media_manager: MediaManager) -> None:
        self.tokens = token_manager
        self.media = media_manager

    def _replace_local_images(
        self,
        html_content: str,
        *,
        strict_images: bool = False,
        base_dir: Path | None = None,
    ) -> tuple[str, list[str]]:
        soup = BeautifulSoup(html_content, "html.parser")
        img_tags = [tag for tag in soup.find_all("img") if tag.get("src")]
        local_targets: list[tuple[Any, Path]] = []
        missing: list[str] = []

        for tag in img_tags:
            raw_src = str(tag["src"]).strip()
            if _is_remote_src(raw_src):
                continue
            path = Path(raw_src)
            if not path.is_absolute() and base_dir is not None:
                path = base_dir / path
            if not path.is_file():
                missing.append(raw_src)
                if strict_images:
                    raise WeChatError(f"Missing local article image: {raw_src}")
                continue
            local_targets.append((tag, path))

        if local_targets:
            unique_paths = list(dict.fromkeys(p for _, p in local_targets))
            uploaded: dict[Path, str] = {}
            workers = min(4, len(unique_paths))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {p: pool.submit(self.media.upload_article_image, p) for p in unique_paths}
                for path, fut in futures.items():
                    try:
                        uploaded[path] = fut.result()
                    except Exception as exc:
                        safe_msg = redact_secrets(
                            str(exc),
                            extra_secrets=(self.tokens.appid, self.tokens.appsec),
                        )
                        if strict_images:
                            raise WeChatError(f"Failed uploading image {path}: {safe_msg}") from None
                        logger.warning("article_image_upload_failed", path=str(path), error=safe_msg)
                        missing.append(str(path))

            for tag, path in local_targets:
                remote_url = uploaded.get(path)
                if remote_url:
                    tag["src"] = remote_url

        return str(soup), missing

    def add_draft(self, articles: list[dict[str, Any]]) -> str:
        """Create a WeChat draft from prepared article dicts and return media_id."""
        token = self.tokens.get_access_token()
        payload = json.dumps({"articles": articles}, ensure_ascii=False).encode("utf-8")
        try:
            resp = requests.post(
                _ADD_DRAFT_URL,
                params={"access_token": token},
                data=payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
                timeout=30,
            )
            resp.raise_for_status()
            resp.encoding = "utf-8"
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            safe_msg = redact_secrets(str(exc), extra_secrets=(token, self.tokens.appid, self.tokens.appsec))
            raise WeChatError(f"WeChat draft/add failed: {safe_msg}") from None
        if "media_id" not in data:
            raise WeChatError(
                f"WeChat draft/add error {data.get('errcode')}: {data.get('errmsg')}",
                errcode=data.get("errcode"),
            )
        return str(data["media_id"])

    def add_draft_smart(
        self,
        articles: list[dict[str, Any]],
        *,
        strict_images: bool = False,
        cover_image_path: Path | None = None,
        base_dir: Path | None = None,
    ) -> str:
        """Upload local inline images concurrently and submit the WeChat draft."""
        prepared: list[dict[str, Any]] = []
        for article in articles:
            copy = dict(article)
            html_content = str(copy.get("content") or "")
            updated_html, _ = self._replace_local_images(
                html_content,
                strict_images=strict_images,
                base_dir=base_dir,
            )
            copy["content"] = updated_html
            if cover_image_path is not None and not copy.get("thumb_media_id"):
                thumb_id, _ = self.media.upload_cover_image(cover_image_path)
                copy["thumb_media_id"] = thumb_id
                copy.update(build_cover_crop_fields(cover_image_path))
            prepared.append(copy)
        return self.add_draft(prepared)

    def get_draft(self, media_id: str) -> dict[str, Any]:
        """Fetch a single WeChat draft with explicit UTF-8 decoding."""
        token = self.tokens.get_access_token()
        try:
            resp = requests.post(
                _GET_DRAFT_URL,
                params={"access_token": token},
                json={"media_id": media_id},
                timeout=20,
            )
            resp.raise_for_status()
            # WeChat omits charset=utf-8 on draft/get responses, causing mojibake under Latin-1 default.
            return json.loads(resp.content.decode("utf-8"))
        except (requests.RequestException, ValueError) as exc:
            safe_msg = redact_secrets(str(exc), extra_secrets=(token, self.tokens.appid, self.tokens.appsec))
            raise WeChatError(f"WeChat draft/get failed: {safe_msg}") from None
