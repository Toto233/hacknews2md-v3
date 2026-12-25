"""Product Hunt editorial plan export, strict Top-10 audit, preview, and receipt-driven publish."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from ph_publisher.config import AppPaths
from ph_publisher.db import ProductStore
from ph_publisher.models import Product
from ph_publisher.render import render_monthly_article
from publisher_core.lock import atomic_write_json
from publisher_core.wechat.publication import (
    WeChatClient,
    preview_markdown,
    publish_markdown_draft,
)


def export_plan_draft(paths: AppPaths, year: int, month: int, products: list[Product]) -> Path:
    """Export an editable Top-10 insight plan skeleton."""
    period = f"{year}{month:02d}"
    top10 = products[:10]
    out_path = paths.plans_dir / f"plan_{period}.json"
    atomic_write_json(
        out_path,
        {
            "year": year,
            "month": month,
            "headline": f"Product Hunt {year} 年 {month} 月 Top 10",
            "intro": "",
            "items": [
                {"rank": p.rank, "name": p.name, "tagline": p.tagline, "summary": "", "logo_path": ""}
                for p in top10
            ],
        },
    )
    return out_path


def audit_plan(plan: dict[str, Any], products: list[Product]) -> list[str]:
    """Strictly validate a Top-10 Product Hunt editorial plan against stored ranks."""
    errors: list[str] = []
    if not str(plan.get("headline") or "").strip():
        errors.append("headline is required")
    items = plan.get("items")
    if not isinstance(items, list) or len(items) != 10:
        errors.append("plan must contain exactly 10 ranked items")
        return errors
    available_ranks = {p.rank for p in products}
    seen_ranks: set[int] = set()
    for item in items:
        rank = item.get("rank")
        if not isinstance(rank, int) or rank not in available_ranks:
            errors.append(f"invalid or missing product rank: {rank}")
            continue
        if rank in seen_ranks:
            errors.append(f"duplicate rank in plan: {rank}")
        seen_ranks.add(rank)
        if len(str(item.get("summary") or "").strip()) < 40:
            errors.append(f"rank {rank} summary must be at least 40 chars")
    return errors


def render_month(paths: AppPaths, store: ProductStore, year: int, month: int, plan_path: Path) -> tuple[Path, Path]:
    """Audit plan and render monthly Markdown/HTML with backup protection."""
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    products = store.list_products(year, month)
    errors = audit_plan(plan, products)
    if errors:
        raise ValueError("Plan audit failed: " + "; ".join(errors))
    md_path, html_path = render_monthly_article(paths, year, month, plan, products)
    store.upsert_monthly_run(
        year,
        month,
        "RENDERED",
        headline=str(plan["headline"]),
        markdown_file=str(md_path),
        html_file=str(html_path),
    )
    return md_path, html_path


def preview_month(store: ProductStore, year: int, month: int, *, cover_path: Path | None = None) -> dict[str, Any]:
    """Run local HTML & image preview without calling WeChat."""
    run = store.get_monthly_run(year, month)
    if run is None or not run.markdown_file:
        raise ValueError(f"No rendered monthly article for {year}-{month:02d}")
    return preview_markdown(Path(run.markdown_file), cover_path=cover_path)


def publish_month(
    paths: AppPaths,
    store: ProductStore,
    year: int,
    month: int,
    *,
    cover_path: Path | None = None,
    client: WeChatClient | None = None,
) -> dict[str, Any]:
    """Publish a rendered Product Hunt digest with strict_images=True and duplicate guard."""
    period = f"{year}{month:02d}"
    receipt_path = paths.receipts_dir / f"publish_{period}.json"
    run = store.get_monthly_run(year, month)
    if run is None or not run.markdown_file:
        raise ValueError(f"No rendered monthly article for {year}-{month:02d}")
    if run.wechat_media_id:
        raise RuntimeError(
            f"Month {period} already published (media_id={run.wechat_media_id}); refusing duplicate upload"
        )
    if receipt_path.is_file():
        existing = json.loads(receipt_path.read_text(encoding="utf-8"))
        if existing.get("status") in {"confirmed", "published"} and existing.get("media_id"):
            raise RuntimeError(f"Publish receipt already exists for {period}; refusing duplicate upload")

    pub = publish_markdown_draft(
        Path(run.markdown_file),
        cover_path=cover_path,
        client=client,
        project_root=paths.root,
        cache_db=paths.wechat_cache_db,
        strict_images=True,
        verify_readback=True,
        author="Product Hunt 月报",
    )
    verified = bool(pub.readback and pub.readback.verified)
    receipt = {
        "year": year,
        "month": month,
        "status": "confirmed" if verified else "uncertain",
        "verified": verified,
        "media_id": pub.media_id,
        "readback": pub.readback.to_dict() if pub.readback else None,
        "published_at": datetime.now().isoformat(),
    }
    atomic_write_json(receipt_path, receipt)
    store.upsert_monthly_run(
        year,
        month,
        "PUBLISHED" if verified else "PUBLISH_UNCERTAIN",
        wechat_media_id=pub.media_id,
        receipt_file=str(receipt_path),
    )
    return receipt
