#!/usr/bin/env python3
"""Receipt-driven one-click WeChat fallback for 40164 IP-whitelist recovery (stdlib only)."""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

_WHITELIST_IP_RE = re.compile(r"40164.*?invalid ip\s+([0-9.]+)", re.IGNORECASE)


def parse_rejected_ip(error_text: str) -> str | None:
    """Extract the rejected IPv4 address from a certain 40164 preflight error."""
    match = _WHITELIST_IP_RE.search(error_text or "")
    return match.group(1) if match else None


def current_public_ip() -> str | None:
    """Query public egress IP (monkeypatched in offline tests)."""
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=5) as resp:
            return resp.read().decode("utf-8").strip() or None
    except Exception:
        return None


def check_snapshot_ready(snapshot_path: Path, *, whitelist_updated: bool = False) -> dict[str, object]:
    """Validate snapshot before invoking canonical publisher (refuses duplicate or unchanged IP)."""
    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    pub_list = data.get("receipts", {}).get("PUBLISHING", [])
    latest = pub_list[-1] if pub_list else None
    if isinstance(latest, dict):
        summary = latest.get("output_summary", {})
        if latest.get("success") and summary.get("wechat_media_id") and not summary.get("dry_run"):
            raise RuntimeError(f"Already published (media_id={summary['wechat_media_id']}); refusing duplicate upload")
        rejected_ip = parse_rejected_ip(str(latest.get("error") or ""))
        if rejected_ip and not whitelist_updated:
            cur_ip = current_public_ip()
            if cur_ip == rejected_ip:
                raise RuntimeError(f"Public IP {cur_ip} still matches rejected 40164 IP; skipping WeChat call")
    return {"ready": True, "date": data.get("date")}
