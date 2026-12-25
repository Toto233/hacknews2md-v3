"""SSRF URL validation, YAML/HTML sanitization, secret redaction, and safe filenames."""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import urllib.parse

from publisher_core.logging import get_logger

logger = get_logger(__name__)


class SecurityError(Exception):
    """Raised when a URL fails SSRF security validation."""


ALLOWED_SCHEMES = frozenset({"http", "https"})
BLOCKED_HOSTS = frozenset(
    {
        "169.254.169.254",
        "metadata.google.internal",
        "metadata.google.com",
        "instance-data",
        "localhost",
        "localhost.localdomain",
    }
)
MAX_URL_LENGTH = 2048
TUN_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")

_QUERY_SECRET_PATTERN = re.compile(
    r"(?i)\b(appid|secret|appsec|access_token)=([^&\s'\"\\)\]}]+)"
)
_SECRET_PATTERNS = (
    re.compile(r"(sk-[a-zA-Z0-9]{20,})"),
    re.compile(r"(AIza[a-zA-Z0-9_-]{20,})"),
    re.compile(r"(ya29\.[a-zA-Z0-9_-]+)"),
    re.compile(r"(ghp_[a-zA-Z0-9]{20,})"),
    re.compile(r"(gho_[a-zA-Z0-9]{20,})"),
    re.compile(r"(Bearer\s+[a-zA-Z0-9._-]{20,})"),
    re.compile(r"(xoxb-[a-zA-Z0-9-]+)"),
    re.compile(r"(xoxp-[a-zA-Z0-9-]+)"),
    re.compile(r'(?i)(password|secret|token|key)["\s]*[:=]["\s]*([^\s,;}{]{8,})'),
)
_YAML_UNSAFE_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_UNSAFE_FILENAME_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*()\[\]{}【】]+')
_SEPARATOR_RUN = re.compile(r"[\s_]+")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{n}" for n in range(1, 10)),
        *(f"LPT{n}" for n in range(1, 10)),
    }
)


def _tun_fake_ip_enabled() -> bool:
    env_value = os.getenv("HACKNEWS_ALLOW_TUN_FAKE_IP")
    if env_value is not None:
        return env_value.strip().lower() in {"1", "true", "yes", "on"}
    return True


def _is_tun_fake_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return isinstance(ip, ipaddress.IPv4Address) and ip in TUN_FAKE_IP_NETWORK


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_tun_fake_ip: bool) -> bool:
    if allow_tun_fake_ip and _is_tun_fake_ip(ip):
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        return ip.is_loopback or ip.is_link_local or ip.is_reserved
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def _resolve_and_check(hostname: str, allow_tun_fake_ip: bool) -> None:
    try:
        raw_ip = ipaddress.ip_address(hostname)
    except ValueError:
        raw_ip = None

    if raw_ip is not None:
        if _is_blocked_ip(raw_ip, allow_tun_fake_ip):
            raise SecurityError(f"Private/internal IP address blocked: {hostname}")
        return

    try:
        addrinfos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        logger.debug("dns_resolution_failed", hostname=hostname)
        return

    for _, _, _, _, sockaddr in addrinfos:
        ip_str = str(sockaddr[0])
        ip = ipaddress.ip_address(ip_str)
        if _is_blocked_ip(ip, allow_tun_fake_ip):
            raise SecurityError(f"Hostname '{hostname}' resolves to private IP: {ip_str}")


def validate_url(
    url: str,
    allow_private: bool = False,
    allow_tun_fake_ip: bool | None = None,
) -> str:
    """Validate an external URL against SSRF attacks."""
    if not url or not url.strip():
        raise ValueError("URL must not be empty")
    cleaned = url.strip()
    if len(cleaned) > MAX_URL_LENGTH:
        raise SecurityError(f"URL exceeds maximum length ({MAX_URL_LENGTH} chars)")

    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ALLOWED_SCHEMES:
        raise SecurityError(
            f"Blocked URL scheme: '{parsed.scheme}' (allowed: {', '.join(sorted(ALLOWED_SCHEMES))})"
        )

    hostname = parsed.hostname
    if not hostname:
        raise SecurityError(f"URL has no hostname: {cleaned}")

    hostname = hostname.lower().rstrip(".")
    if hostname in BLOCKED_HOSTS:
        raise SecurityError(f"Blocked hostname: {hostname}")
    if parsed.username or parsed.password:
        raise SecurityError("URL must not contain embedded credentials")

    if not allow_private:
        use_fake_ip = _tun_fake_ip_enabled() if allow_tun_fake_ip is None else allow_tun_fake_ip
        _resolve_and_check(hostname, use_fake_ip)
    return cleaned


def validate_url_lenient(url: str) -> str | None:
    """Validate a URL, returning None instead of raising on failure."""
    try:
        return validate_url(url)
    except (SecurityError, ValueError) as exc:
        logger.warning("url_validation_failed", error=str(exc), url=url[:80])
        return None


def redact_secrets(text: str | None, *, extra_secrets: tuple[str, ...] = ()) -> str:
    """Redact query-string credentials, explicit secret values, and known token patterns."""
    if not text:
        return ""
    result = str(text)
    result = _QUERY_SECRET_PATTERN.sub(r"\1=[REDACTED]", result)
    for secret in extra_secrets:
        if not secret or len(secret) < 4:
            continue
        result = result.replace(secret, "[REDACTED]")
        quoted = urllib.parse.quote_plus(secret)
        if quoted != secret:
            result = result.replace(quoted, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(lambda m: m.group(0)[:4] + "***[REDACTED]", result)
    return result


def sanitize_for_yaml(value: str | None) -> str:
    """Neutralize control characters, frontmatter boundaries, and YAML directives."""
    if value is None:
        return ""
    result = _YAML_UNSAFE_PATTERN.sub("", str(value))
    result = result.replace("---", "— —")
    result = re.sub(r"^%YAML\s", "YAML ", result, flags=re.MULTILINE)
    result = re.sub(r"^%TAG\s", "TAG ", result, flags=re.MULTILINE)
    return result


def quote_yaml_scalar(value: object) -> str:
    """Return a sanitized double-quoted YAML scalar."""
    sanitized = sanitize_for_yaml(None if value is None else str(value))
    escaped = sanitized.replace("\\", "\\\\").replace('"', '\\"')
    escaped = (
        escaped.replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def sanitize_for_html(value: str | None) -> str:
    """Escape HTML special characters."""
    if value is None:
        return ""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )


def sanitize_filename_stem(
    value: str,
    *,
    max_length: int = 50,
    fallback: str = "image",
) -> str:
    """Return a Windows-safe and Markdown-path-safe filename stem."""
    if max_length < 1:
        raise ValueError("max_length must be positive")
    safe_name = _UNSAFE_FILENAME_CHARS.sub("_", value)
    safe_name = _SEPARATOR_RUN.sub("_", safe_name).strip(" ._-")
    safe_name = safe_name[:max_length].rstrip(" ._-")
    if not safe_name:
        safe_name = _UNSAFE_FILENAME_CHARS.sub("_", fallback)
        safe_name = _SEPARATOR_RUN.sub("_", safe_name).strip(" ._-")
        safe_name = safe_name[:max_length].rstrip(" ._-") or "image"
    if safe_name.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        safe_name = f"_{safe_name}"[:max_length].rstrip(" ._-") or "image"
    return safe_name
