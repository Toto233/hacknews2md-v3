"""Typed configuration loading (env vars first, config/config.json fallback)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class WeChatConfig:
    """WeChat Official Account credentials."""

    appid: str
    appsec: str


@dataclass(frozen=True)
class ProxyConfig:
    """Optional HTTP/SOCKS proxy configuration."""

    enabled: bool = False
    type: str = "http"
    host: str = ""
    port: int = 0
    username: str = ""
    password: str = ""


@dataclass(frozen=True)
class DeploymentSettings:
    """Optional external deployment paths (for example Astro mirror)."""

    astro_repo: Path | None = None
    astro_blog_subdir: str = "src/content/blog"
    astro_enabled_in_config: bool = False
    wechat_cache_db: Path | None = None


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_wechat_config(project_root: Path | None = None) -> WeChatConfig | None:
    """Load WeChat credentials from env vars or config/config.json."""
    env_appid = os.getenv("WECHAT_APPID", "").strip()
    env_appsec = os.getenv("WECHAT_APPSEC", "").strip()
    if env_appid and env_appsec:
        return WeChatConfig(appid=env_appid, appsec=env_appsec)

    root = (project_root or Path.cwd()).resolve()
    raw = _read_json_file(root / "config" / "config.json")
    wechat = raw.get("wechat") if isinstance(raw.get("wechat"), dict) else raw
    appid = str(wechat.get("appid") or wechat.get("app_id") or "").strip()
    appsec = str(wechat.get("appsec") or wechat.get("app_secret") or "").strip()
    if appid and appsec:
        return WeChatConfig(appid=appid, appsec=appsec)
    return None


def load_proxy_config(project_root: Path | None = None) -> ProxyConfig:
    """Load optional proxy settings from config/config.json."""
    root = (project_root or Path.cwd()).resolve()
    raw = _read_json_file(root / "config" / "config.json")
    proxy = raw.get("proxy") if isinstance(raw.get("proxy"), dict) else {}
    try:
        port = int(proxy.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    return ProxyConfig(
        enabled=bool(proxy.get("enabled", False)),
        type=str(proxy.get("type") or "http").strip().lower(),
        host=str(proxy.get("host") or "").strip(),
        port=port,
        username=str(proxy.get("username") or "").strip(),
        password=str(proxy.get("password") or ""),
    )


def load_allow_tun_fake_ip(project_root: Path | None = None) -> bool:
    """Resolve TUN Fake-IP allowance from env first, then config/config.json security.allow_tun_fake_ip."""
    env_value = os.getenv("HACKNEWS_ALLOW_TUN_FAKE_IP")
    if env_value is not None:
        return env_value.strip().lower() in {"1", "true", "yes", "on"}
    root = (project_root or Path.cwd()).resolve()
    raw = _read_json_file(root / "config" / "config.json")
    security = raw.get("security") if isinstance(raw.get("security"), dict) else {}
    if "allow_tun_fake_ip" in security:
        return bool(security["allow_tun_fake_ip"])
    return True


def _resolve_repo_path(raw_path: str, root: Path) -> Path | None:
    cleaned = raw_path.strip()
    if not cleaned:
        return None
    p = Path(cleaned)
    return p if p.is_absolute() else (root / p).resolve()


def load_deployment_settings(project_root: Path | None = None) -> DeploymentSettings:
    """Load optional deployment settings from env or config/deployment.local.json.

    Supports both v2 nested ``{"astro": {"enabled", "repo_path", "blog_subdir"}}``
    and flat ``{"astro_repo", "astro_blog_subdir"}`` schemas.
    """
    root = (project_root or Path.cwd()).resolve()
    raw = _read_json_file(root / "config" / "deployment.local.json")
    astro = raw.get("astro") if isinstance(raw.get("astro"), dict) else {}

    astro_raw = (
        os.getenv("ASTRO_REPO", "").strip()
        or str(astro.get("repo_path") or "").strip()
        or str(raw.get("astro_repo") or "").strip()
    )
    subdir = (
        str(astro.get("blog_subdir") or "").strip()
        or str(raw.get("astro_blog_subdir") or "").strip()
        or "src/content/blog"
    )
    astro_enabled = bool(astro.get("enabled", False)) if astro else False
    cache_raw = os.getenv("WECHAT_CACHE_DB", "").strip() or str(raw.get("wechat_cache_db") or "").strip()

    return DeploymentSettings(
        astro_repo=_resolve_repo_path(astro_raw, root),
        astro_blog_subdir=subdir,
        astro_enabled_in_config=astro_enabled,
        wechat_cache_db=_resolve_repo_path(cache_raw, root) if cache_raw else root / "data" / "wechat_cache.db",
    )
