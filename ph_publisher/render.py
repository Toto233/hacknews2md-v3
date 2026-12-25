"""Product Hunt monthly Markdown/HTML renderer with automatic backup before rerender."""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ph_publisher.config import AppPaths
from ph_publisher.models import Product
from publisher_core.lock import atomic_write_text
from publisher_core.security import quote_yaml_scalar
from publisher_core.wechat.converter import convert_markdown_to_html

TAIPEI = timezone(timedelta(hours=8))


def _backup_existing(paths: AppPaths, period: str, md_path: Path, html_path: Path) -> None:
    if not md_path.exists() and not html_path.exists():
        return
    stamp = datetime.now(TAIPEI).strftime("%Y%m%d_%H%M%S")
    dest = paths.backups_dir / f"{period}_{stamp}"
    dest.mkdir(parents=True, exist_ok=True)
    for src in (md_path, html_path):
        if src.is_file():
            shutil.copy2(src, dest / src.name)


def render_monthly_article(
    paths: AppPaths,
    year: int,
    month: int,
    plan: dict[str, Any],
    products: list[Product],
) -> tuple[Path, Path]:
    """Render Taipei-timestamped Product Hunt Top-10 Markdown and WeChat HTML."""
    period = f"{year}{month:02d}"
    md_path = paths.markdown_dir / f"producthunt_monthly_{period}_wechat.md"
    html_path = md_path.with_suffix(".html")
    _backup_existing(paths, period, md_path, html_path)

    now_taipei = datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M")
    headline = str(plan["headline"]).strip()
    by_rank = {p.rank: p for p in products}

    lines = [
        "---",
        f"title: {quote_yaml_scalar(headline)}",
        f"author: {quote_yaml_scalar('Product Hunt 月报')}",
        f"digest: {quote_yaml_scalar(str(plan.get('intro') or headline)[:110])}",
        f"pubDatetime: {quote_yaml_scalar(now_taipei)}",
        "---",
        "",
        str(plan.get("intro") or "").strip(),
        "",
    ]

    for item in plan["items"][:10]:
        rank = int(item["rank"])
        prod = by_rank[rank]
        lines.append(f"## {rank}. {prod.name}")
        lines.append("")
        lines.append(str(item["summary"]).strip())
        lines.append("")
        lines.append(f"产品链接：{prod.producthunt_url}")
        lines.append("")
        logo = item.get("logo_path")
        if logo and Path(str(logo)).is_file():
            lines.append(f"![{prod.name}]({logo})")
            lines.append("")
        lines.append("---")
        lines.append("")

    md_text = "\n".join(lines)
    atomic_write_text(md_path, md_text)
    atomic_write_text(html_path, convert_markdown_to_html(md_text))
    return md_path, html_path
