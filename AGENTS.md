# AGENTS.md — hacknews2md_v3

Clean-slate v3 repository with a strict 3-package unidirectional DAG:

```text
hn_publisher/   ──▶  publisher_core/
ph_publisher/   ──▶  publisher_core/
publisher_core/ ──▶  stdlib + base dependencies only
```

## Entry points & routing

- Hacker News daily pipeline: `.\scripts\publisher.ps1 <command>` (**no** positional `hackernews` argument). See [skills/publish-hacknews-codex/SKILL.md](skills/publish-hacknews-codex/SKILL.md) and [recovery.md](skills/publish-hacknews-codex/references/recovery.md).
- Product Hunt monthly pipeline: `.\scripts\ph2md.ps1 <command>`. See [skills/publish-producthunt-monthly/SKILL.md](skills/publish-producthunt-monthly/SKILL.md).
- Cover generation & crop rules: [.codex/skills/wechat-cover-imagegen/SKILL.md](.codex/skills/wechat-cover-imagegen/SKILL.md).
- WeChat 40164 IP-whitelist fallback: `python .\scripts\publish_today_wechat.py`.
- Architecture, operations, and decisions: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/RUNBOOK.md](docs/RUNBOOK.md), [docs/DECISIONS.md](docs/DECISIONS.md).

## Non-negotiable invariants

1. **Zero legacy shims or cycles**: No `hn2md` CLI, no `sys.path.insert`, no `src/integrations/*` aliases, no `scripts/` imports inside packages. Enforced by `tests/test_architecture.py`.
2. **Database isolation**:
   - `data/wechat_cache.db` owns `access_tokens` and `image_uploads` (shared cache).
   - `data/hn_v3.db` owns `runs`, `stories`, `story_assets`, `stage_receipts`, `keyword_decisions`, `screenshot_waivers`, `filtered_domains`, `illegal_keywords`, `scraper_failures`.
   - `data/ph_v3.db` owns `monthly_runs` and `products`.
   - Every DB uses WAL, `busy_timeout=5000`, `foreign_keys=ON`, and versioned `schema_migrations`.
3. **Security & provenance**:
   - Validate external URLs via `publisher_core.security.validate_url` before any network/browser fetch.
   - Never bypass CAPTCHA or anti-bot gates.
   - Never fabricate unreadable article bodies; record exact `content_source_type` and `content_source_url`.
4. **Editorial, image & publish gates**:
   - Non-exemptible summary minima: 280 chars (article), 180 chars (discussion).
   - Dated title suffix: ` | Hacker News 摘要 (YYYY-MM-DD)`.
   - `collect`/`prepare` saves up to the 3 largest valid candidate images per story (or GitHub card + top 2 largest) so the user selects 1 in WeChat; do not manually strip valid candidates.
   - Decimal-safe multi-sentence keyword review; rendered heading approvals reuse checked story titles.
   - Default publish target is WeChat draft only (Astro is opt-in via `--target astro`).
   - Duplicate WeChat Media ID guard requires explicit `--new-draft`.
   - Automated UTF-8 remote draft readback verifies title, cover ID, `src`/`data-src` image count, local-path leaks, and unexpected `<em>` tags.
5. **Code conventions**:
   - Public functions carry return type annotations.
   - Paths use `pathlib.Path`. Parameterized SQL only.
   - Operational logs use `structlog` via `publisher_core.logging.get_logger()`.
   - Run verification with `pytest tests/ -v --tb=short`.
