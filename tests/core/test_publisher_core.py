"""Tests for publisher_core foundation (strictly offline)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from publisher_core.config import (
    load_allow_tun_fake_ip,
    load_deployment_settings,
    load_proxy_config,
    load_wechat_config,
)
from publisher_core.db import Database, apply_migrations, get_db
from publisher_core.lock import LockError, atomic_write_json, file_lock, release_stale_lock
from publisher_core.security import (
    SecurityError,
    redact_secrets,
    sanitize_filename_stem,
    sanitize_for_html,
    sanitize_for_yaml,
    validate_url,
)
from publisher_core.wechat.converter import convert_markdown_to_html
from publisher_core.wechat.draft import DraftManager, build_cover_crop_fields
from publisher_core.wechat.media import MediaManager
from publisher_core.wechat.publication import inspect_wechat_draft, publish_markdown_draft
from publisher_core.wechat.token import TokenManager, WeChatError


def test_db_wal_fk_migrations_backup_and_readonly(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    migrations = (
        (
            1,
            "init",
            "CREATE TABLE parent (id INTEGER PRIMARY KEY);"
            "CREATE TABLE child (id INTEGER PRIMARY KEY, pid INTEGER NOT NULL REFERENCES parent(id) ON DELETE CASCADE);",
        ),
    )
    with get_db(db_path) as conn:
        assert apply_migrations(conn, migrations) == [1]
        assert apply_migrations(conn, migrations) == []
        conn.execute("INSERT INTO parent (id) VALUES (1)")
        conn.execute("INSERT INTO child (id, pid) VALUES (10, 1)")
        # FK enforcement must reject orphan inserts.
        with pytest.raises(Exception):
            conn.execute("INSERT INTO child (id, pid) VALUES (11, 999)")

    db = Database(db_path)
    assert db.integrity_check() == (True, "ok")
    assert db.foreign_key_check() == []

    backup_path = db.backup(max_backups=2)
    assert backup_path.is_file()
    assert Database(backup_path).integrity_check() == (True, "ok")

    with get_db(db_path, read_only=True) as ro_conn:
        row = ro_conn.execute("SELECT COUNT(*) AS c FROM child").fetchone()
        assert int(row["c"]) == 1


def test_security_ssrf_and_sanitization() -> None:
    assert validate_url("https://example.com/article", allow_private=False, allow_tun_fake_ip=True)
    for bad in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:8080/",
        "http://127.0.0.1/",
        "http://user:pass@example.com/",
    ):
        with pytest.raises(SecurityError):
            validate_url(bad, allow_private=False, allow_tun_fake_ip=False)

    assert "---" not in sanitize_for_yaml("hello---\nworld")
    assert "&lt;script&gt;" in sanitize_for_html("<script>")
    assert "[REDACTED]" in redact_secrets("Bearer abcdefghijklmnopqrstuvwxyz123456")
    assert sanitize_filename_stem("Your (fly) is open: 2025?") == "Your_fly_is_open_2025"
    assert sanitize_filename_stem("CON").startswith("_CON")


def test_atomic_lock_and_write_json(tmp_path: Path) -> None:
    lock_path = tmp_path / ".lock_20261223"
    with file_lock(lock_path):
        with pytest.raises(LockError):
            with file_lock(lock_path):
                pass
    assert not lock_path.exists()

    # Stale dead PID lock must be reclaimed automatically.
    lock_path.write_text('{"pid": 999999}', encoding="utf-8")
    assert release_stale_lock(lock_path) is True

    target = tmp_path / "state.json"
    atomic_write_json(target, {"ok": True, "zh": "中文"})
    assert "中文" in target.read_text(encoding="utf-8")


def test_converter_preserves_intraword_underscores() -> None:
    md = (
        "---\ntitle: Test_Title\n---\n\n"
        "## 1. 测试标题 (Test)\n\n"
        "这里有 academia_hack、nvidia_rs、`code_var` 和 _italic_ 以及 **bold**。\n"
    )
    out = convert_markdown_to_html(md)
    assert "academia_hack" in out
    assert "nvidia_rs" in out
    assert "<EM>italic</EM>" in out
    assert "<STRONG>bold</STRONG>" in out
    assert "<EM>hack</EM>" not in out


def test_draft_concurrent_uploads_strict_mode_and_readback(tmp_path: Path) -> None:
    cache_db = tmp_path / "wechat_cache.db"
    tm = TokenManager("app", "sec", cache_db=cache_db)
    tm.get_access_token = Mock(return_value="tok")  # type: ignore[method-assign]
    mm = MediaManager(tm, cache_db=cache_db)

    active = 0
    peak = 0
    guard = threading.Lock()

    def fake_upload(p: Path) -> str:
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with guard:
            active -= 1
        return f"https://mmbiz.qpic.cn/{p.name}"

    mm.upload_article_image = Mock(side_effect=fake_upload)  # type: ignore[method-assign]
    mm.upload_cover_image = Mock(return_value=("thumb-1", "https://mmbiz.qpic.cn/cover.jpg"))  # type: ignore[method-assign]

    imgs = []
    for i in range(4):
        p = tmp_path / f"img_{i}.png"
        Image.new("RGB", (200, 120), (i * 40, 100, 200)).save(p)
        imgs.append(p)
    cover = tmp_path / "cover.png"
    Image.new("RGB", (900, 383), (10, 20, 30)).save(cover)

    crop = build_cover_crop_fields(cover)
    assert crop["pic_crop_235_1"] == "0_0_1_1"
    assert "pic_crop_1_1" in crop

    dm = DraftManager(tm, mm)
    dm.add_draft = Mock(return_value="media-123")  # type: ignore[method-assign]
    html = "".join(f'<img src="{p}">' for p in imgs)
    mid = dm.add_draft_smart([{"title": "T", "content": html}], strict_images=True, cover_image_path=cover)
    assert mid == "media-123"
    assert peak >= 2
    sent = dm.add_draft.call_args.args[0][0]
    assert sent["thumb_media_id"] == "thumb-1"
    assert all(f"https://mmbiz.qpic.cn/{p.name}" in sent["content"] for p in imgs)

    # Strict mode rejects missing local image before draft/add.
    with pytest.raises(WeChatError, match="Missing local article image"):
        dm.add_draft_smart([{"title": "T", "content": '<img src="nope.png">'}], strict_images=True)

    # Readback mismatch detection
    bad_readback = inspect_wechat_draft(
        {"news_item": [{"title": "Wrong", "thumb_media_id": "thumb-x", "content": "<p><em>oops</em> C:\\x</p>"}]},
        media_id="media-123",
        expected_title="Right",
        expected_image_count=2,
        expected_thumb_media_id="thumb-1",
    )
    assert bad_readback.verified is False
    assert len(bad_readback.mismatches) == 5

    # WeChat draft/get rewrites <img src="..."> to <img data-src="...">; readback must count both.
    data_src_readback = inspect_wechat_draft(
        {
            "news_item": [{
                "title": "Right",
                "thumb_media_id": "thumb-1",
                "content": (
                    '<img data-src="https://mmbiz.qpic.cn/a/640">'
                    '<img src="https://mmbiz.qpic.cn/b/640">'
                ),
            }]
        },
        media_id="media-123",
        expected_title="Right",
        expected_image_count=2,
        expected_thumb_media_id="thumb-1",
    )
    assert data_src_readback.verified is True
    assert data_src_readback.remote_image_count == 2

    # publish_markdown_draft integration with mocked client
    md_file = tmp_path / "post.md"
    md_file.write_text(
        f"---\ntitle: Demo\nauthor: hn\ndigest: d\n---\n\n## 1. Title\n\n![img]({imgs[0]})\n",
        encoding="utf-8",
    )
    fake_client = Mock()
    fake_client.media = mm
    fake_client.drafts = dm
    fake_client.get_draft.return_value = {
        "news_item": [{
            "title": "Demo",
            "thumb_media_id": "thumb-1",
            "content": f'<img src="https://mmbiz.qpic.cn/{imgs[0].name}">',
        }]
    }
    result = publish_markdown_draft(md_file, cover_path=cover, client=fake_client, strict_images=True)
    assert result.media_id == "media-123"
    assert result.readback is not None and result.readback.verified is True
    default_article = dm.add_draft.call_args.args[0][0]
    assert default_article["need_open_comment"] == 1
    assert default_article["only_fans_can_comment"] == 0

    publish_markdown_draft(
        md_file,
        cover_path=cover,
        client=fake_client,
        strict_images=True,
        need_open_comment=1,
        only_fans_can_comment=1,
    )
    override_article = dm.add_draft.call_args.args[0][0]
    assert override_article["need_open_comment"] == 1
    assert override_article["only_fans_can_comment"] == 1


def test_config_loaders_support_v2_nested_and_env_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.json").write_text(
        '{"wechat":{"appid":"a1","appsec":"s1"},"security":{"allow_tun_fake_ip":false},'
        '"proxy":{"enabled":true,"type":"socks5","host":"127.0.0.1","port":1080}}',
        encoding="utf-8",
    )
    (cfg_dir / "deployment.local.json").write_text(
        '{"astro":{"enabled":true,"repo_path":"../hacknews_recap","blog_subdir":"src/data/blog"}}',
        encoding="utf-8",
    )

    monkeypatch.delenv("WECHAT_APPID", raising=False)
    monkeypatch.delenv("WECHAT_APPSEC", raising=False)
    monkeypatch.delenv("HACKNEWS_ALLOW_TUN_FAKE_IP", raising=False)
    monkeypatch.delenv("ASTRO_REPO", raising=False)

    wc = load_wechat_config(tmp_path)
    assert wc is not None and wc.appid == "a1" and wc.appsec == "s1"

    monkeypatch.setenv("WECHAT_APPID", "env-a")
    monkeypatch.setenv("WECHAT_APPSEC", "env-s")
    wc_env = load_wechat_config(tmp_path)
    assert wc_env is not None and wc_env.appid == "env-a" and wc_env.appsec == "env-s"

    proxy = load_proxy_config(tmp_path)
    assert proxy.enabled is True and proxy.type == "socks5" and proxy.port == 1080

    assert load_allow_tun_fake_ip(tmp_path) is False
    monkeypatch.setenv("HACKNEWS_ALLOW_TUN_FAKE_IP", "true")
    assert load_allow_tun_fake_ip(tmp_path) is True

    dep = load_deployment_settings(tmp_path)
    assert dep.astro_repo == (tmp_path / "../hacknews_recap").resolve()
    assert dep.astro_blog_subdir == "src/data/blog"
    assert dep.astro_enabled_in_config is True
    assert dep.wechat_cache_db == tmp_path.resolve() / "data" / "wechat_cache.db"


def test_wechat_secret_redaction_on_request_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import requests

    cache_db = tmp_path / "wechat_cache.db"
    tm = TokenManager("wxTESTAPPID123", "SUPERSECRET999", cache_db=cache_db)

    def fail_token_get(*args: object, **kwargs: object) -> None:
        raise requests.ConnectionError(
            "Max retries exceeded with url: /cgi-bin/token?grant_type=client_credential"
            "&appid=wxTESTAPPID123&secret=SUPERSECRET999"
        )

    monkeypatch.setattr("publisher_core.wechat.token.requests.get", fail_token_get)
    with pytest.raises(WeChatError) as exc_info:
        tm.get_access_token(force_refresh=True, retry_count=2)
    err_msg = str(exc_info.value)
    captured = capsys.readouterr()
    combined = f"{err_msg}\n{captured.out}\n{captured.err}"
    assert "[REDACTED]" in err_msg
    assert "wxTESTAPPID123" not in combined
    assert "SUPERSECRET999" not in combined

    # MediaManager and DraftManager must also redact access_token from request errors.
    tm.get_access_token = Mock(return_value="TOK_SECRET_XYZ")  # type: ignore[method-assign]
    mm = MediaManager(tm, cache_db=cache_db)
    dm = DraftManager(tm, mm)
    img = tmp_path / "sample.png"
    Image.new("RGB", (120, 120), (10, 20, 30)).save(img)

    def fail_post(*args: object, **kwargs: object) -> None:
        raise requests.ConnectionError(
            "Max retries exceeded with url: /cgi-bin/media/uploadimg?access_token=TOK_SECRET_XYZ"
        )

    monkeypatch.setattr("publisher_core.wechat.media.requests.post", fail_post)
    monkeypatch.setattr("publisher_core.wechat.draft.requests.post", fail_post)

    with pytest.raises(WeChatError) as media_exc:
        mm.upload_article_image(img)
    assert "TOK_SECRET_XYZ" not in str(media_exc.value)
    assert "[REDACTED]" in str(media_exc.value)

    with pytest.raises(WeChatError) as add_exc:
        dm.add_draft([{"title": "T", "content": "c"}])
    assert "TOK_SECRET_XYZ" not in str(add_exc.value)
    assert "[REDACTED]" in str(add_exc.value)

    with pytest.raises(WeChatError) as get_exc:
        dm.get_draft("mid-1")
    assert "TOK_SECRET_XYZ" not in str(get_exc.value)
    assert "[REDACTED]" in str(get_exc.value)
