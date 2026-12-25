"""Tests for isolated Product Hunt monthly v3 pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner
from PIL import Image

from ph_publisher.cli import main
from ph_publisher.config import AppPaths
from ph_publisher.db import ProductStore
from ph_publisher.editorial import publish_month
from ph_publisher.extractor import parse_leaderboard_html
from publisher_core.db import get_db


def _sample_leaderboard_html() -> str:
    cards = [
        '<section data-test="post-item-promo"><a href="/posts/promoted-ad"><h3>Promoted Ad</h3></a><p>Skip me</p></section>'
    ]
    for rank in range(1, 12):
        # Ranks 9 and 10 intentionally share the same parent product URL to verify rank-keyed storage.
        href = "/products/kilo" if rank in {9, 10} else f"/posts/prod-{rank}"
        cards.append(
            f'<section data-test="post-item-{rank}">'
            f'<a href="{href}"><h3>{rank}. Product {rank}</h3></a>'
            f'<p>Tagline for product {rank}</p>'
            f'<span class="votes">{1000 - rank * 10}</span>'
            "</section>"
        )
    return "\n".join(cards)


def test_extractor_excludes_unnumbered_promotions_and_preserves_duplicate_urls() -> None:
    products = parse_leaderboard_html(_sample_leaderboard_html(), 2026, 9, limit=25)
    assert len(products) == 11
    assert all("Promoted Ad" not in p.name for p in products)
    assert products[8].producthunt_url == products[9].producthunt_url
    assert [p.rank for p in products] == list(range(1, 12))


def test_full_ph_monthly_offline_flow_and_schema_isolation(tmp_path: Path) -> None:
    runner = CliRunner()
    root_args = ["--root", str(tmp_path)]

    res = runner.invoke(main, [*root_args, "doctor"])
    assert res.exit_code == 0, res.output

    # Verify ZERO WeChat tables in ph_v3.db
    paths = AppPaths(tmp_path)
    with get_db(paths.db_path, read_only=True) as conn:
        tables = {str(r["name"]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "access_tokens" not in tables
    assert "image_uploads" not in tables
    assert {"monthly_runs", "products"} <= tables

    html_file = tmp_path / "ph_202609.html"
    html_file.write_text(_sample_leaderboard_html(), encoding="utf-8")
    res = runner.invoke(main, [*root_args, "fetch", "--year", "2026", "--month", "9", "--html-file", str(html_file)])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["count"] == 11

    res = runner.invoke(main, [*root_args, "export-plan", "--year", "2026", "--month", "9"])
    assert res.exit_code == 0, res.output
    plan_file = Path(json.loads(res.output)["plan_file"])
    plan = json.loads(plan_file.read_text(encoding="utf-8"))

    # Audit fails on empty summaries
    res = runner.invoke(main, [*root_args, "audit", "--year", "2026", "--month", "9", "--plan-file", str(plan_file)])
    assert res.exit_code == 1

    # Fill valid Top-10 summaries and local logo
    logo = tmp_path / "logo.png"
    Image.new("RGB", (120, 120), (30, 120, 200)).save(logo)
    plan["intro"] = "2026 年 9 月 Product Hunt 月榜精选产品概览与核心趋势观察。"
    for item in plan["items"]:
        item["summary"] = f"这是 {item['name']} 的详细中文介绍与核心使用场景说明，帮助读者快速了解产品定位与实际价值。"
        item["logo_path"] = str(logo) if item["rank"] == 1 else ""
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    res = runner.invoke(main, [*root_args, "render", "--year", "2026", "--month", "9", "--plan-file", str(plan_file)])
    assert res.exit_code == 0, res.output
    # Rerender creates backup automatically
    res = runner.invoke(main, [*root_args, "render", "--year", "2026", "--month", "9", "--plan-file", str(plan_file)])
    assert res.exit_code == 0, res.output
    assert list(paths.backups_dir.iterdir())

    res = runner.invoke(main, [*root_args, "preview", "--year", "2026", "--month", "9"])
    assert res.exit_code == 0 and json.loads(res.output)["ok"] is True

    # Mocked strict_images publish + remote readback + duplicate guard
    store = ProductStore(paths.db_path)
    fake_client = Mock()
    fake_client.drafts.add_draft_smart.return_value = "ph-media-001"
    fake_client.get_draft.return_value = {
        "news_item": [{
            "title": plan["headline"],
            "thumb_media_id": "",
            "content": '<img src="https://mmbiz.qpic.cn/logo.png">',
        }]
    }
    receipt = publish_month(paths, store, 2026, 9, client=fake_client)
    assert receipt["status"] == "confirmed" and receipt["verified"] is True
    assert fake_client.drafts.add_draft_smart.call_args.kwargs["strict_images"] is True

    with pytest.raises(RuntimeError, match="already published"):
        publish_month(paths, store, 2026, 9, client=fake_client)
