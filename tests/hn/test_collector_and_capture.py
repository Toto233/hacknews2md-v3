"""Offline tests for top-N largest image ranking, collector, Playwright capture, prepare/build, verify-draft, and review."""

from __future__ import annotations

import io
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from click.testing import CliRunner
from PIL import Image

from hn_publisher.acquisition.collector import collect_period_stories
from hn_publisher.acquisition.images import select_and_save_top_images
from hn_publisher.acquisition.screenshots import run_playwright_capture_stage
from hn_publisher.cli import main
from hn_publisher.models import AssetKind, Stage, Story
from hn_publisher.pipeline.runner import execute_cover, execute_verify_draft
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.policy.headline import build_recap_title
from hn_publisher.review.checks import check_image_preflight
from hn_publisher.review.runner import format_brief_review, run_post_publish_review
from hn_publisher.storage import HNStore


def _png_bytes(width: int, height: int, *, noisy: bool = False) -> bytes:
    img = Image.new("RGB", (width, height), (40, 80, 120))
    if noisy:
        # High-entropy pixel pattern so PNG file size is reliably larger than solid fills.
        pixels = img.load()
        assert pixels is not None
        for y in range(height):
            for x in range(width):
                pixels[x, y] = ((x * 37 + y * 17) % 256, (x * 13 ^ y * 29) % 256, (x * 7 + y * 43) % 256)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_select_and_save_top_images_ranks_by_largest_bytes_and_github_card(tmp_path: Path) -> None:
    payloads = {
        "https://img.example/tiny_1.png": _png_bytes(110, 110, noisy=True),
        "https://img.example/flat_420.png": _png_bytes(420, 420, noisy=False),
        "https://img.example/med_2.png": _png_bytes(180, 180, noisy=True),
        "https://img.example/big_3.png": _png_bytes(260, 260, noisy=True),
        "https://img.example/huge_4.png": _png_bytes(320, 320, noisy=True),
        "https://img.example/dup_huge.png": _png_bytes(320, 320, noisy=True),
        "https://opengraph.githubassets.com/1/org/repo": _png_bytes(240, 140, noisy=True),
    }

    def fake_get(url: str, **kwargs: object) -> Mock:
        return Mock(status_code=200, headers={"Content-Type": "image/png"}, content=payloads[url])

    with patch("hn_publisher.acquisition.images.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.images.requests.get", side_effect=fake_get
    ):
        saved, warnings, skips = select_and_save_top_images(
            [
                "https://avatars.githubusercontent.com/u/2276355?s=64&v=4",
                "https://img.example/flat_420.png",
                "https://img.example/tiny_1.png",
                "https://img.example/med_2.png",
                "https://img.example/big_3.png",
                "https://img.example/huge_4.png",
                "https://img.example/dup_huge.png",
            ],
            tmp_path / "ordinary",
            story_id=10,
            title="Rank Test",
            max_images=3,
        )
    assert warnings == []
    assert len(saved) == 3
    sizes = [item.byte_size for item in saved]
    assert sizes == sorted(sizes, reverse=True)
    assert [item.source_url for item in saved] == [
        "https://img.example/huge_4.png",
        "https://img.example/big_3.png",
        "https://img.example/med_2.png",
    ]
    skip_reasons = {s["reason"] for s in skips}
    assert "duplicate_content" in skip_reasons
    assert "smaller_than_top_n" in skip_reasons
    assert "too_small_bytes" in skip_reasons
    assert "low_signal_filtered" in skip_reasons

    # GitHub page saves official card first + top 2 largest inline candidates.
    with patch("hn_publisher.acquisition.images.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.images.requests.get", side_effect=fake_get
    ):
        gh_saved, _, _ = select_and_save_top_images(
            [
                "https://img.example/tiny_1.png",
                "https://img.example/big_3.png",
                "https://img.example/huge_4.png",
            ],
            tmp_path / "github",
            story_id=20,
            title="GH Repo",
            max_images=3,
            official_preview_url="https://opengraph.githubassets.com/1/org/repo",
        )
    assert len(gh_saved) == 3
    assert gh_saved[0].official_preview is True
    assert "GitHubPreview_20" in str(gh_saved[0].path)
    assert gh_saved[1].source_url == "https://img.example/huge_4.png"
    assert gh_saved[2].source_url == "https://img.example/big_3.png"


def test_collect_period_stories_self_post_html_and_only_missing(tmp_path: Path) -> None:
    store = HNStore(tmp_path / "hn.db")
    store.init_schema()
    sm = RunStateMachine(store, "20261223", tmp_path / "jobs")
    store.upsert_story(
        Story(
            id=1,
            period="20261223",
            rank=1,
            title="Ask HN: Test",
            news_url="https://news.ycombinator.com/item?id=1",
            discuss_url="https://news.ycombinator.com/item?id=1",
        )
    )
    store.upsert_story(
        Story(
            id=2,
            period="20261223",
            rank=2,
            title="Article Story",
            news_url="https://example.com/post",
            discuss_url="https://news.ycombinator.com/item?id=2",
        )
    )

    body_text = "This is a real detailed engineering article about distributed systems and storage. " * 6
    html_doc = f"<html><body><article><p>{body_text}</p><img src='https://cdn.example/photo.png'></article></body></html>"
    photo_bytes = _png_bytes(200, 150, noisy=True)

    def fake_disc(sid: int) -> tuple[list[dict[str, object]], str, str]:
        if sid == 1:
            return ([{"id": "11", "author": "alice", "text": "Great question"}], "op", "Author self post body " * 8)
        return ([{"id": "22", "author": "bob", "text": "Interesting benchmark"}], "author", "")

    with patch("hn_publisher.acquisition.collector.fetch_hn_discussion_via_api", side_effect=fake_disc), patch(
        "hn_publisher.acquisition.collector.fetch_page_html_and_images",
        return_value=(html_doc.encode("utf-8"), html_doc, ["https://cdn.example/photo.png"], None, False),
    ), patch("hn_publisher.acquisition.images.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.acquisition.images.requests.get",
        return_value=Mock(status_code=200, headers={"Content-Type": "image/png"}, content=photo_bytes),
    ):
        summary = collect_period_stories(store, sm, tmp_path / "images", tmp_path / "disc", concurrency=3)
        assert summary["count"] == 2
        assert summary["concurrency"] == 2
        s1 = store.get_story(1)
        s2 = store.get_story(2)
        assert s1 is not None and s1.content_source_type == "hn_submission"
        assert s2 is not None and s2.content_source_type == "full_text"
        assert len(s2.asset_by_kind(AssetKind.IMAGE)) == 1

        # Second run with only_missing skips already-complete stories cleanly.
        summary2 = collect_period_stories(store, sm, tmp_path / "images", tmp_path / "disc", only_missing=True)
        assert all(row.get("skipped_complete") for row in summary2["stories"])


class _FakePage:
    def __init__(self, signals_seq: list[dict[str, object]]) -> None:
        self._seq = list(signals_seq)
        self._idx = 0

    def goto(self, url: str, **kwargs: object) -> None:
        pass

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def get_by_role(self, *args: object, **kwargs: object) -> Mock:
        loc = Mock()
        loc.count.return_value = 0
        return loc

    def evaluate(self, js: str) -> dict[str, object]:
        val = self._seq[min(self._idx, len(self._seq) - 1)]
        self._idx += 1
        return val

    def screenshot(self, path: str, **kwargs: object) -> None:
        Image.new("RGB", (640, 360), (25, 65, 115)).save(path)

    def close(self) -> None:
        pass


def test_playwright_capture_stage_recovery_github_skip_and_policy_omission(tmp_path: Path) -> None:
    store = HNStore(tmp_path / "hn.db")
    store.init_schema()
    sm = RunStateMachine(store, "20261223", tmp_path / "jobs")
    # 1: normal SPA page that recovers empty HTTP body
    store.upsert_story(Story(id=1, period="20261223", rank=1, title="SPA Story", news_url="https://spa.example/1", discuss_url="https://news.ycombinator.com/item?id=1"))
    # 2: GitHub page skipped
    store.upsert_story(Story(id=2, period="20261223", rank=2, title="GH Story", news_url="https://github.com/org/repo", discuss_url="https://news.ycombinator.com/item?id=2"))
    # 3: persistent 502 error page -> retried once then policy-omitted
    store.upsert_story(Story(id=3, period="20261223", rank=3, title="Down Story", news_url="https://down.example/3", discuss_url="https://news.ycombinator.com/item?id=3"))

    spa_text = "Playwright rendered full engineering article content with technical metrics and design notes. " * 6
    pages = [
        _FakePage([{"title": "SPA", "heading_text": "SPA Story", "body_text": spa_text, "article_text": spa_text, "has_article_content": True, "has_challenge_dom": False, "has_captcha_dom": False}]),
        _FakePage([
            {"title": "502 Bad Gateway", "heading_text": "502 Bad Gateway", "body_text": "502 Bad Gateway nginx", "has_article_content": False, "has_challenge_dom": False, "has_captcha_dom": False},
            {"title": "502 Bad Gateway", "heading_text": "502 Bad Gateway", "body_text": "502 Bad Gateway nginx", "has_article_content": False, "has_challenge_dom": False, "has_captcha_dom": False},
        ]),
    ]
    fake_context = Mock()
    fake_context.new_page.side_effect = pages
    fake_browser = Mock()
    fake_browser.new_context.return_value = fake_context
    fake_pw = Mock()
    fake_pw.chromium.launch.return_value = fake_browser

    @contextmanager
    def fake_pw_factory():  # type: ignore[no-untyped-def]
        yield fake_pw

    with patch("hn_publisher.acquisition.screenshots.validate_url", side_effect=lambda u: u):
        summary = run_playwright_capture_stage(
            store,
            sm,
            tmp_path / "images",
            tmp_path / "evidence",
            tmp_path / "contact.jpg",
            playwright_factory=fake_pw_factory,
        )

    assert summary["captured_count"] == 1
    assert summary["spa_recovered_ids"] == [1]
    assert store.get_story(1).content_source_type == "full_text"  # type: ignore[union-attr]
    assert len(summary["omitted"]) == 1
    assert summary["omitted"][0]["id"] == 3
    assert summary["omitted"][0]["reason"] == "http_5xx_error_page"
    assert Path(summary["contact_sheet_file"]).is_file()
    assert not (tmp_path / "images" / "20261223" / "Screenshot_3.png").exists()


def test_playwright_capture_hn_rate_limit_retry_and_fallback(tmp_path: Path) -> None:
    store = HNStore(tmp_path / "hn.db")
    store.init_schema()
    sm = RunStateMachine(store, "20261224", tmp_path / "jobs")
    store.upsert_story(
        Story(
            id=51019938,
            period="20261224",
            rank=1,
            title="Tell HN: Recovered",
            news_url="https://news.ycombinator.com/item?id=51019938",
            discuss_url="https://news.ycombinator.com/item?id=51019938",
        )
    )
    store.upsert_story(
        Story(
            id=51019939,
            period="20261224",
            rank=2,
            title="Tell HN: Persistent Limit",
            news_url="https://news.ycombinator.com/item?id=51019939",
            discuss_url="https://news.ycombinator.com/item?id=51019939",
        )
    )

    rate_limit_sig = {
        "title": "Hacker News",
        "heading_text": "",
        "body_text": "Hacker News\nSorry, we're not able to serve your requests this quickly.\nreload",
        "has_article_content": False,
        "has_challenge_dom": False,
        "has_captcha_dom": False,
    }
    ok_sig = {
        "title": "Tell HN: Recovered | Hacker News",
        "heading_text": "Tell HN: Recovered",
        "body_text": "Full Hacker News discussion thread with detailed technical replies. " * 20,
        "article_text": "Full Hacker News discussion thread with detailed technical replies. " * 20,
        "has_article_content": True,
        "has_challenge_dom": False,
        "has_captcha_dom": False,
    }
    pages = [
        _FakePage([rate_limit_sig, ok_sig]),
        _FakePage([rate_limit_sig, rate_limit_sig, rate_limit_sig]),
    ]
    fake_context = Mock()
    fake_context.new_page.side_effect = pages
    fake_browser = Mock()
    fake_browser.new_context.return_value = fake_context
    fake_pw = Mock()
    fake_pw.chromium.launch.return_value = fake_browser

    @contextmanager
    def fake_pw_factory():  # type: ignore[no-untyped-def]
        yield fake_pw

    sleeps: list[float] = []
    with patch("hn_publisher.acquisition.screenshots.validate_url", side_effect=lambda u: u):
        summary = run_playwright_capture_stage(
            store,
            sm,
            tmp_path / "images",
            tmp_path / "evidence",
            tmp_path / "contact.jpg",
            playwright_factory=fake_pw_factory,
            sleep_fn=sleeps.append,
            hn_min_interval_sec=0.0,
            hn_backoff_secs=(3.0, 6.0),
        )

    assert summary["viewport"] == {"width": 1898, "height": 926}
    assert fake_browser.new_context.call_args.kwargs["viewport"] == {"width": 1898, "height": 926}
    assert summary["captured_count"] == 1
    assert summary["rate_limit_retries"] == 3
    assert sleeps == [3.0, 3.0, 6.0]
    assert len(summary["omitted"]) == 1
    assert summary["omitted"][0]["id"] == 51019939
    assert summary["omitted"][0]["reason"] == "access_denied"


def test_execute_cover_share_preview_and_image_preflight_all_ok(tmp_path: Path) -> None:
    store = HNStore(tmp_path / "hn.db")
    store.init_schema()
    sm = RunStateMachine(store, "20261224", tmp_path / "jobs")
    md_file = tmp_path / "post.md"
    md_file.write_text("# Demo\n", encoding="utf-8")
    raw = tmp_path / "raw_16x9.png"
    Image.new("RGB", (1344, 756), (12, 34, 56)).save(raw)
    out = tmp_path / "cover_21x9.png"

    res = execute_cover(
        sm,
        md_file,
        mode="external",
        cover_image=raw,
        crop_21_9=True,
        output_image=out,
        display_title="Demo",
    )
    share_path = Path(res["share_preview_image"])
    assert share_path.is_file()
    assert share_path.name == "cover_21x9_share_1x1.png"
    with Image.open(share_path) as img:
        assert img.width == img.height

    findings = check_image_preflight(
        {"image_stats": {"uploaded": 20, "compressed": 0, "converted": 0, "cache_hits": 0}},
        "20261224",
    )
    assert len(findings) == 1
    assert findings[0]["check"] == "image_preflight"
    assert "All images OK" in findings[0]["message"]
    assert "uploaded=20" in findings[0]["message"]


def test_prepare_build_verify_draft_thumb_and_enriched_review(tmp_path: Path) -> None:
    assert build_recap_title("短标题", "20261223") == "短标题 | Hacker News 摘要 (2026-12-23)"

    runner = CliRunner()
    root_args = ["--root", str(tmp_path)]
    html_file = tmp_path / "front.html"
    html_file.write_text(
        '<table><tr class="athing" id="7001"><td class="title"><span class="titleline">'
        '<a href="https://example.com/a">Demo Story</a></span></td></tr></table>',
        encoding="utf-8",
    )
    good_art = "Engineering article body explaining system design, benchmarks, and failure modes. " * 6

    def fake_collect(store: HNStore, sm: RunStateMachine, *args: object, **kwargs: object) -> dict[str, object]:
        s = store.get_story(7001)
        assert s is not None
        s.article_content = good_art
        s.discussion_content = "HN comment thread."
        s.content_source_type = "full_text"
        s.content_source_url = s.news_url
        store.upsert_story(s)
        sm.record_receipt(Stage.COLLECTING, started_at="t1", finished_at="t2", success=True, output_summary={"count": 1})
        return {"count": 1, "content_warnings": [], "image_warnings": []}

    def fake_capture(store: HNStore, sm: RunStateMachine, *args: object, **kwargs: object) -> dict[str, object]:
        shot = tmp_path / "shot_7001.png"
        Image.new("RGB", (640, 360), (20, 40, 80)).save(shot)
        store.replace_screenshot(7001, shot, source_url="https://example.com/a")
        sm.record_receipt(Stage.CAPTURING, started_at="t1", finished_at="t2", success=True, output_summary={"captured_count": 1})
        return {"captured_count": 1, "omitted": [], "suspect_screenshots": [], "spa_recovered_ids": [], "contact_sheet_file": str(shot)}

    with patch("hn_publisher.acquisition.hn_front.validate_url", side_effect=lambda u: u), patch(
        "hn_publisher.cli.pipeline_cmds.collect_period_stories", side_effect=fake_collect
    ), patch(
        "hn_publisher.cli.pipeline_cmds.run_playwright_capture_stage", side_effect=fake_capture
    ):
        res = runner.invoke(main, [*root_args, "prepare", "--date", "20261223", "--html-file", str(html_file)])
    assert res.exit_code == 0, res.output
    prep = json.loads(res.output)
    assert prep["story_count"] == 1
    assert Path(prep["draft_plan_file"]).is_file()

    # Check story + build composite command
    store = HNStore(tmp_path / "data" / "hn_v3.db")
    store.add_illegal_keyword("中国")
    stories_dir = tmp_path / "stories"
    stories_dir.mkdir()
    c_sum = "这是一篇关于分布式系统的详细中文摘要，说明了写入吞吐、尾延迟、故障恢复与开源生态对比。" * 8
    d_sum = "社区围绕一致性模型和基准测试公平性展开深入讨论，多位读者补充了生产环境数据与中国团队的实践经验。" * 4
    s_file = stories_dir / "story_7001.json"
    s_file.write_text(
        json.dumps(
            {
                "id": 7001,
                "title_chs": "演示系统发布",
                "content_summary": c_sum,
                "discuss_summary": d_sum,
                "editorial_review": {"source_fidelity": True, "discussion_fidelity": True, "title_accuracy": True, "readability": True},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res_chk = runner.invoke(main, [*root_args, "check-story", "--date", "20261223", "--stories-dir", str(stories_dir)])
    assert res_chk.exit_code == 1
    rec_file = json.loads(res_chk.output)["results"][0]["receipt_file"]
    assert runner.invoke(
        main,
        [*root_args, "record-keyword-review", "--date", "20261223", "--from-receipt", rec_file, "--all-pending", "--classification", "positive", "--decision", "ok"],
    ).exit_code == 0
    assert runner.invoke(main, [*root_args, "check-story", "--date", "20261223", "--stories-dir", str(stories_dir)]).exit_code == 0

    sel = tmp_path / "sel.json"
    sel.write_text(json.dumps({"tags": ["系统", "存储", "开源", "架构"], "ordered_ids": [7001]}, ensure_ascii=False), encoding="utf-8")
    res_build = runner.invoke(main, [*root_args, "build", "--date", "20261223", "--selection-file", str(sel)])
    assert res_build.exit_code == 0, res_build.output
    built = json.loads(res_build.output)
    assert built["title"] == "演示系统发布 | Hacker News 摘要 (2026-12-23)"
    assert built["render_verification"]["ok"] is True

    # Simulate live publishing receipt with thumb_media_id and image_stats, then run verify-draft.
    sm = RunStateMachine(store, "20261223", tmp_path / "output" / "jobs")
    sm.record_receipt(
        Stage.PUBLISHING,
        started_at="t1",
        finished_at="t2",
        success=True,
        output_summary={
            "dry_run": False,
            "wechat_media_id": "mid-7001",
            "thumb_media_id": "thumb-expected-7001",
            "image_stats": {"compressed": 2, "converted": 1, "cache_hits": 0},
        },
    )
    fake_client = Mock()
    fake_client.get_draft.return_value = {
        "news_item": [{
            "title": built["title"],
            "thumb_media_id": "thumb-expected-7001",
            "content": '<img data-src="https://mmbiz.qpic.cn/1.png">',
        }]
    }
    rb = execute_verify_draft(store, sm, Path(built["markdown_file"]), fake_client)
    assert rb["expected_thumb_media_id"] == "thumb-expected-7001"
    assert rb["verified"] is True

    review = run_post_publish_review(store, tmp_path / "output", "20261223")
    checks = {f["check"]: f["message"] for f in review["findings"]}
    assert "completeness" in checks
    assert "summary_quality" in checks and "Summary lengths OK:" in checks["summary_quality"]
    assert "keyword_review" in checks and "recorded decisions" in checks["keyword_review"]
    assert "image_preflight" in checks
    assert review["daily_summary"]["compact_safe"] is True
    assert format_brief_review(review)["compact_safe"] is True
