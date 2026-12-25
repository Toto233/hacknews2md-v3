# Decisions (hacknews2md_v3)

This log records durable architectural and publishing policy decisions for `hacknews2md_v3`. Every entry documents `Failure mode of alternative:` so trade-offs are not accidentally reversed.

### 2026-12-23 — Enforce strict 3-package unidirectional DAG and rebuilt normalized SQLite DBs

- Status: Accepted
- Context: Re/v2 evolved into 6 cross-importing packages with 2 module-level cycles, 4 bidirectional package pairs, 8 `sys.path.insert` sites, duplicated WeChat tables across 3 DBs, flat image columns, and 59/92 drifted `stages`/`receipts` JSON ledgers.
- Decision: Keep `publisher_core/` strictly at the bottom, with `hn_publisher/` and `ph_publisher/` isolated from each other. Store shared `access_tokens` and `image_uploads` once in `data/wechat_cache.db`, normalize HN visuals into `story_assets` (`UNIQUE(story_id, sha256)` + FK cascade), and make SQLite `stage_receipts` the single source of truth exporting derived JSON snapshots. Enforce via `tests/test_architecture.py`.
- Failure mode of alternative: Reintroducing upward imports, legacy shims, or dual JSON trees recreates circular coupling, shotgun edits across files, and silent ledger divergence.

### 2026-12-23 — Use Playwright Chromium as primary screenshot capture engine with SPA text recovery

- Status: Accepted
- Context: The 2026-12-23 side-by-side live runs showed Playwright Chromium captured 10/10 story pages cleanly (0 omissions), whereas Re/v2's legacy Selenium path omitted 2 Anthropic pages.
- Decision: Implement `capture-screenshots` directly with lazy-imported Playwright Chromium (`channel="chrome"` with bundled Chromium fallback), reject-only cookie consent prep, redacted DOM evidence JSON, 1 bounded retry for `http_5xx_error_page`, scoped policy omissions for `access_denied`/`verification_required`/`http_5xx_error_page`/`x_empty_skeleton`, JPEG contact sheets, and opportunistic SPA text recovery when HTTP extraction failed.
- Failure mode of alternative: Relying on ad-hoc scratch scripts wastes tokens/time on every run and bypasses durable receipts and DOM evidence; omitting blocked-page classification saves useless error PNGs.

### 2026-12-23 — Download top 3 largest valid candidate images per story for user selection

- Status: Accepted
- Context: The user manually selects at most 1 final image per story inside WeChat and explicitly wants the largest valid candidate images fetched for inspection rather than arbitrary first-found thumbnails.
- Decision: Filter low-signal/tracker/emoji/hex-SVG URLs early, validate and decode candidates via magic-byte sniffing and SHA-256 dedup, rank valid distinct inline images by byte size descending, and save the top 3 largest (or GitHub official sharing card + top 2 largest for GitHub pages). Agents must not manually strip valid candidate images before upload.
- Failure mode of alternative: Keeping the first 3 DOM images captures tiny spacers or decorative headers while dropping high-resolution charts/photos; having agents delete valid candidates takes away the user's editorial choice in WeChat.

### 2026-12-23 — Keep Re/v2 brand title suffix and inspect both `src` and `data-src` on draft readback

- Status: Accepted
- Context: WeChat `draft/get` rewrites `<img src="...">` into lazy-load `<img data-src="...">`, causing a false 0-image mismatch on the first live V3 run. Meanwhile, V3 used `| Hacker News 日报 YYYY-MM-DD` instead of the established `| Hacker News 摘要 (YYYY-MM-DD)`.
- Decision: Inspect `tag.get("src") or tag.get("data-src")` in `inspect_wechat_draft()`, auto-resolve `expected_thumb_media_id` from the latest live `PUBLISHING` receipt during `verify-draft`, report image compression/conversion/completeness/keyword/summary-range findings in `review-run`, and standardize the dated title suffix to ` | Hacker News 摘要 (YYYY-MM-DD)`.
- Failure mode of alternative: Checking only `src` triggers false blocking readback failures on valid drafts; omitting `thumb_media_id` verification or review metrics weakens post-publish visibility; changing title format fragments brand consistency.

### 2026-12-23 — Preserve inherited safety, provenance, and editorial gates from v2

- Status: Accepted
- Context: V3 removes dead code and legacy shims but must preserve every hard-won publishing guardrail from v2.
- Decision: Keep SSRF `validate_url`, anti-bot non-bypass, honest source provenance (`full_text`/`public_page_summary`/`human_supplied`/`hn_submission`), non-exemptible summary minima (280 content / 180 discussion), decimal-safe multi-sentence keyword review, GitHub official sharing card gate, WeChat-only default (Astro opt-in via `--target astro`), duplicate Media ID guard (`--new-draft`), pure 16:9→21:9 cover crop, and atomic single-writer locks with Windows-safe PID checks.
- Failure mode of alternative: Relaxing any gate during cleanup risks SSRF exposure, fabricated article text, truncated summaries, duplicate WeChat drafts, or broken snake_case formatting.

### 2026-12-24 — Harden WeChat secret redaction, filter avatars/tiny PNGs, retry HN rate limits, and parallelize collection

- Status: Accepted
- Context: The 2026-12-24 live V3 run (`779a1e35`) beat Re/v2 on token cost (2.31M vs 3.06M) and command count (17 vs 21), but exposed 4 concrete defects: (1) `TokenManager` logged raw `urllib3` URLs containing `appid`/`secret` on DNS failure; (2) 3 KB `420x420` GitHub avatar identicons passed the pixel-side gate and displaced real visuals; (3) immediate navigation to HN self-posts hit transient rate limiting on lead story #1 (`access_denied`); and (4) sequential `COLLECTING` took 79.1s (vs 32.5s in Re/v2) while `cover` lacked a `*_share_1x1.png` preview and `review-run` omitted an `image_preflight` info line when counts were zero.
- Decision: Redact `appid`/`secret`/`appsec`/`access_token` query parameters and explicit secret values in `publisher_core/security.py` and wrap all WeChat HTTP calls and HN front-page fetches to raise clean redacted errors; block avatar/badge hosts and reject inline images under 5 KB (`too_small_bytes`); throttle `news.ycombinator.com` Playwright requests (2.5s min interval) with `(3.0, 6.0)` backoff retries on `is_hn_rate_limit_page` and match Re/v2's `1898×926` viewport; run pure I/O story collection via bounded `ThreadPoolExecutor` (`--concurrency`, default 3) while committing all SQLite writes serially on the main thread; export `share_preview_image` (`*_share_1x1.png`) from `execute_cover` and always emit an `image_preflight` info finding when `image_stats` is present.
- Failure mode of alternative: Leaving raw `requests` exception strings leaks live credentials into transcripts; relying solely on pixel dimensions lets identicons displace screenshots; treating transient HN rate-limit pages as immediate permanent waivers drops lead-story visuals; sharing SQLite connections across worker threads risks lock contention or corruption.

### 2026-12-25 — Exclude `Ask HN:` with backfill and migrate v2 `news_history` into `story_history` for dual ID/URL dedup

- Status: Accepted
- Context: Side-by-side comparison across 2026-12-23..25 showed V2 and V3 diverged on 12-23 (8 vs 10) and 12-24 (9 vs 10) exclusively because V2 drops `Ask HN:` items post-fetch without backfilling, while V3 retained them. Additionally, V3 only deduplicated against its own `stories.id` (30 rows) rather than V2's 4,927 archived `news_history` URLs.
- Decision: Add Migration #2 creating `story_history` (`news_url UNIQUE`, indexed `hn_item_id`) without polluting active `stories`; extend `migrate-v2` to copy v2 `news_history` and `news` read-only (`?mode=ro`) and idempotently; filter out `Ask HN:` (case-insensitive) inside `_select_and_build_stories()` so later ranked stories backfill up to `limit`; deduplicate candidates by both `hn_item_id` and `news_url` while subtracting the current period's own stories so same-period retries remain safe.
- Failure mode of alternative: Dropping `Ask HN:` post-fetch yields short recaps (8–9 items); deduplicating only by `item_id` allows resubmitted URLs from V2's 4,927-row history to repeat; inserting legacy rows directly into `stories` breaks active-period semantics and primary-key uniqueness.
