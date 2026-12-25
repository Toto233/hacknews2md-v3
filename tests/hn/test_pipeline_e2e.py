"""End-to-end offline Hacker News v3 pipeline, repairs, review, and fault-injection tests."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from click.testing import CliRunner
from PIL import Image

from hn_publisher.cli import main
from hn_publisher.models import AssetKind, Stage, Story
from hn_publisher.pipeline.runner import GateError, execute_publish
from hn_publisher.pipeline.state import RunStateMachine
from hn_publisher.storage import HNStore
from scripts.publish_today_wechat import check_snapshot_ready


def _good_content() -> str:
    return (
        "This technical article explains a new distributed storage engine architecture with concrete "
        "benchmarks, latency measurements, and replication safety trade-offs across failure domains. " * 4
    )


def _good_summary() -> str:
    return (
        "这是一篇关于分布式存储引擎架构的技术文章摘要，详细说明了新版本在写入吞吐、尾延迟控制和跨可用区复制方面的具体设计。"
        "作者通过多组公开基准测试对比了旧版与新版在不同故障场景下的表现，指出日志合并和批量刷盘显著降低了写放大。"
        "同时文章也客观说明了该方案在内存占用和冷启动恢复时间上的限制，并给出中国团队在开源生态中的实际适配建议与后续路线图。"
        "此外，作者进一步拆解了后台压缩线程的调度策略、读放大与空间放大之间的权衡，以及在对象存储分层部署时的网络带宽预算。"
        "整体结论基于可复现实验数据，避免了缺乏证据的夸大表述，方便读者在评估同类数据库或存储组件时快速理解关键取舍与适用边界。"
    )


def _good_discuss() -> str:
    return (
        "Hacker News 讨论主要围绕复制一致性模型与基准测试公平性展开。支持者认为该设计在中高并发读写场景下切实降低了运维复杂度，"
        "并分享了小规模生产环境中的部署经验；质疑者则指出测试未覆盖网络分区和磁盘抖动等极端故障，建议补充长期稳定性数据。"
        "发帖者随后回应称下一版本会公开完整故障注入脚本，并明确区分了已验证指标与仍在实验阶段的功能特性，帮助读者理性判断。"
        "多位评论者还补充了不同云厂商上的对比指标与升级注意事项，整体讨论理性且具备实践参考价值。"
    )


def test_full_hn_v3_offline_lifecycle_and_repairs(tmp_path: Path) -> None:
    runner = CliRunner()
    root_args = ["--root", str(tmp_path)]

    # 1. Doctor initializes fresh normalized SQLite DBs cleanly
    res = runner.invoke(main, [*root_args, "doctor"])
    assert res.exit_code == 0, res.output
    doc = json.loads(res.output)
    assert doc["ok"] is True

    # 2. Fetch from local HTML file
    html_file = tmp_path / "front.html"
    html_file.write_text(
        '<table><tr class="athing" id="9001"><td class="title"><span class="titleline">'
        '<a href="https://example.com/storage">Storage Engine v3</a></span></td></tr>'
        '<tr class="athing" id="9002"><td class="title"><span class="titleline">'
        '<a href="https://github.com/org/repo">Repo Tool</a></span></td></tr></table>',
        encoding="utf-8",
    )
    with patch("hn_publisher.acquisition.hn_front.validate_url", side_effect=lambda u: u):
        res = runner.invoke(main, [*root_args, "fetch", "--date", "20261223", "--html-file", str(html_file)])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["count"] == 2

    # 3. Populate collected content + assets + keyword rule
    store = HNStore(tmp_path / "data" / "hn_v3.db")
    store.add_illegal_keyword("中国")
    s1 = store.get_story(9001)
    assert s1 is not None
    s1.article_content = _good_content()
    s1.discussion_content = "HN discussion about benchmarks and replication."
    s1.content_source_type = "full_text"
    s1.content_source_url = s1.news_url
    store.upsert_story(s1)

    shot = tmp_path / "shot_9001.png"
    Image.new("RGB", (640, 360), (40, 80, 120)).save(shot)
    store.add_asset(9001, AssetKind.SCREENSHOT, shot, source_url=s1.news_url)

    # Set story 9002 via CLI set-content --approve-fallback
    alt_file = tmp_path / "alt.txt"
    alt_file.write_text(_good_content(), encoding="utf-8")
    with patch("hn_publisher.pipeline.repairs.validate_url", side_effect=lambda u: u):
        res = runner.invoke(
            main,
            [
                *root_args,
                "set-content",
                "9002",
                "--date",
                "20261223",
                "--file",
                str(alt_file),
                "--source-type",
                "public_page_summary",
                "--source-url",
                "https://github.com/org/repo",
                "--approve-fallback",
            ],
        )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["exemption_approved"] is True

    # GitHub official sharing card required
    card = tmp_path / "GitHubPreview_9002.png"
    Image.new("RGB", (600, 315), (15, 23, 42)).save(card)
    store.add_asset(9002, AssetKind.GITHUB_PREVIEW, card, source_url="https://opengraph.githubassets.com/1/org/repo")

    # 4. Audit pre-plan passes because exact fallback fingerprint is approved
    res = runner.invoke(main, [*root_args, "audit", "--date", "20261223", "--phase", "pre-plan", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["exemption_approved"] is True

    # 5. Fault injection: short summary is non-exemptible and MUST fail check-story
    stories_dir = tmp_path / "stories"
    stories_dir.mkdir()
    bad_story = stories_dir / "story_9001.json"
    bad_story.write_text(
        json.dumps(
            {
                "id": 9001,
                "title_chs": "太短",
                "content_summary": "过短摘要",
                "discuss_summary": "过短讨论",
                "editorial_review": {"source_fidelity": True, "discussion_fidelity": True, "title_accuracy": True, "readability": True},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    res = runner.invoke(main, [*root_args, "check-story", "--date", "20261223", "--item-file", str(bad_story)])
    assert res.exit_code == 1

    # Write valid drafts; story 9001 has keyword hit "中国"
    bad_story.write_text(
        json.dumps(
            {
                "id": 9001,
                "title_chs": "分布式存储引擎 v3 实测",
                "content_summary": _good_summary(),
                "discuss_summary": _good_discuss(),
                "editorial_review": {"source_fidelity": True, "discussion_fidelity": True, "title_accuracy": True, "readability": True},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (stories_dir / "story_9002.json").write_text(
        json.dumps(
            {
                "id": 9002,
                "title_chs": "开源仓库工具更新",
                "content_summary": _good_summary().replace("中国团队", "开源团队"),
                "discuss_summary": _good_discuss(),
                "editorial_review": {"source_fidelity": True, "discussion_fidelity": True, "title_accuracy": True, "readability": True},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # First check fails on pending keyword review for 9001
    res = runner.invoke(main, [*root_args, "check-story", "--date", "20261223", "--stories-dir", str(stories_dir)])
    assert res.exit_code == 1
    batch = json.loads(res.output)
    r9001 = next(r for r in batch["results"] if r["story_id"] == 9001)
    assert len(r9001["pending_keywords"]) == 1

    # Record keyword decision directly from receipt
    res = runner.invoke(
        main,
        [
            *root_args,
            "record-keyword-review",
            "--date",
            "20261223",
            "--from-receipt",
            r9001["receipt_file"],
            "--all-pending",
            "--classification",
            "positive",
            "--decision",
            "source_attributed_technical_context",
        ],
    )
    assert res.exit_code == 0, res.output

    # Re-check passes all stories
    res = runner.invoke(main, [*root_args, "check-story", "--date", "20261223", "--stories-dir", str(stories_dir)])
    assert res.exit_code == 0, res.output

    # 6. Story status -> assemble-plan -> apply -> render (WeChat only by default)
    res = runner.invoke(main, [*root_args, "story-status", "--date", "20261223"])
    assert res.exit_code == 0 and json.loads(res.output)["ready"] is True

    sel = tmp_path / "selection.json"
    sel.write_text(json.dumps({"tags": ["存储", "数据库", "开源", "系统"], "ordered_ids": [9001, 9002]}, ensure_ascii=False), encoding="utf-8")
    plan_file = tmp_path / "plan.json"
    res = runner.invoke(main, [*root_args, "assemble-plan", "--date", "20261223", "--selection-file", str(sel), "--output", str(plan_file)])
    assert res.exit_code == 0, res.output

    res = runner.invoke(main, [*root_args, "apply", str(plan_file), "--date", "20261223"])
    assert res.exit_code == 0, res.output

    res = runner.invoke(main, [*root_args, "render", str(plan_file), "--date", "20261223"])
    assert res.exit_code == 0, res.output
    rendered = json.loads(res.output)
    assert rendered["render_verification"]["ok"] is True
    assert rendered["astro_enabled"] is False
    md_path = Path(rendered["markdown_file"])

    # 7. Pure 16:9->21:9 cover crop preserves original image
    raw_cover = tmp_path / "raw_16x9.png"
    cropped = tmp_path / "cover_21x9.png"
    Image.new("RGB", (1280, 720), (30, 58, 95)).save(raw_cover)
    res = runner.invoke(
        main,
        [
            *root_args,
            "cover",
            str(md_path),
            "--date",
            "20261223",
            "--mode",
            "external",
            "--cover-image",
            str(raw_cover),
            "--crop-21-9",
            "--output-image",
            str(cropped),
        ],
    )
    assert res.exit_code == 0, res.output
    assert raw_cover.is_file() and cropped.is_file()
    with Image.open(cropped) as cimg:
        assert abs(cimg.width / cimg.height - 21 / 9) < 0.05

    # 8. Dry-run publish via CLI
    res = runner.invoke(main, [*root_args, "publish", str(md_path), "--date", "20261223", "--cover-image", str(cropped), "--dry-run"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["preview"]["ok"] is True

    # 9. Mocked live publish + UTF-8 readback + duplicate Media ID guard
    sm = RunStateMachine(store, "20261223", tmp_path / "output" / "jobs")
    fake_client = Mock()
    fake_client.media.upload_cover_image.return_value = ("thumb-live", "https://mmbiz.qpic.cn/c.png")
    fake_client.drafts.add_draft_smart.return_value = "media-live-001"
    fake_client.get_draft.return_value = {
        "news_item": [{
            "title": rendered["title"],
            "thumb_media_id": "thumb-live",
            "content": '<img src="https://mmbiz.qpic.cn/1.png"><img src="https://mmbiz.qpic.cn/2.png">',
        }]
    }
    pub = execute_publish(store, sm, md_path, cover_image=cropped, client=fake_client)
    assert pub["wechat_media_id"] == "media-live-001"
    assert pub["remote_readback_status"] == "verified"

    with pytest.raises(GateError, match="already published"):
        execute_publish(store, sm, md_path, cover_image=cropped, client=fake_client)

    # 10. Brief completion review succeeds with zero blockers and astro_status=not_requested
    res = runner.invoke(main, [*root_args, "review-run", "--date", "20261223", "--brief"])
    assert res.exit_code == 0, res.output
    brief = json.loads(res.output)
    assert brief["blocking_count"] == 0
    assert brief["remote_readback_status"] == "verified"
    assert brief["astro_status"] == "not_requested"

    # 11. Verify derived snapshot matches SQLite receipts identically (ZERO drift!)
    snap = json.loads((tmp_path / "output" / "jobs" / "run_20261223.json").read_text(encoding="utf-8"))
    for stage_key, latest_stage in snap["stages"].items():
        assert snap["receipts"][stage_key][-1] == latest_stage

    # 12. Verify standalone 40164 fallback refuses duplicate upload
    with pytest.raises(RuntimeError, match="Already published"):
        check_snapshot_ready(tmp_path / "output" / "jobs" / "run_20261223.json")


def test_repair_url_escape_skip_and_whitelist_guard(tmp_path: Path) -> None:
    runner = CliRunner()
    root_args = ["--root", str(tmp_path)]
    store = HNStore(tmp_path / "data" / "hn_v3.db")
    store.init_schema()
    store.upsert_story(
        Story(
            id=42,
            period="20261223",
            rank=1,
            title="Escaped URL",
            news_url="https://example.com/post\\",
            discuss_url="https://news.ycombinator.com/item?id=42",
        )
    )
    with patch("hn_publisher.pipeline.repairs.validate_url", side_effect=lambda u: u):
        res = runner.invoke(
            main,
            [*root_args, "correct-url-escape", "42", "--date", "20261223", "--old-url", "https://example.com/post\\"],
        )
    assert res.exit_code == 0, res.output
    assert store.get_story(42).news_url == "https://example.com/post"  # type: ignore[union-attr]

    res = runner.invoke(main, [*root_args, "skip-story", "42", "--date", "20261223", "--reason", "duplicate"])
    assert res.exit_code == 0, res.output
    assert store.list_stories("20261223", include_skipped=False) == []

    # 40164 unchanged IP check refuses redundant call
    snap = tmp_path / "snap.json"
    snap.write_text(
        json.dumps({"date": "20261223", "receipts": {"PUBLISHING": [{"success": False, "error": "40164 invalid ip 203.0.113.9 not in whitelist"}]}}),
        encoding="utf-8",
    )
    with patch("scripts.publish_today_wechat.current_public_ip", return_value="203.0.113.9"):
        with pytest.raises(RuntimeError, match="still matches"):
            check_snapshot_ready(snap)
