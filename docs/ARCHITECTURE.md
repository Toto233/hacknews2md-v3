# hacknews2md_v3 Architecture

## Package DAG

```text
hn_publisher/   ──▶  publisher_core/
ph_publisher/   ──▶  publisher_core/
```

- **`publisher_core/`**: Shared bottom foundation (`db`, `security`, `lock`, `config`, `logging`, `wechat/{token,media,converter,draft,publication}`). Zero imports from source apps or `scripts/`. Zero HN-only optional dependencies.
- **`hn_publisher/`**: Daily Hacker News publishing (`models`, `storage`, `policy`, `acquisition`, `editorial`, `review`, `pipeline`, `cli`).
- **`ph_publisher/`**: Monthly Product Hunt publishing (`config`, `models`, `db`, `extractor`, `fetch`, `editorial`, `render`, `cli`). Completely isolated from `hn_publisher/`.

## Rebuilt SQLite Databases

| Database | Owner | Tables |
| --- | --- | --- |
| `data/wechat_cache.db` | `publisher_core.wechat` | `schema_migrations`, `access_tokens`, `image_uploads` |
| `data/hn_v3.db` | `hn_publisher.storage` | `schema_migrations`, `runs`, `stories`, `story_assets`, `stage_receipts`, `keyword_decisions`, `screenshot_waivers`, `filtered_domains`, `illegal_keywords`, `scraper_failures` |
| `data/ph_v3.db` | `ph_publisher.db` | `schema_migrations`, `monthly_runs`, `products` |

### Key improvements over v2
- Eliminated duplicate `access_tokens` / `image_uploads` across 3 DBs.
- Replaced flat `largest_image` / `image_2` / `image_3` / `screenshot` columns with normalized `story_assets` (`UNIQUE(story_id, sha256)`, FK cascade).
- Replaced dual `stages` / `receipts` JSON trees (which drifted in 59/92 v2 ledgers) with SQLite `stage_receipts` as the single source of truth plus atomic JSON snapshots exported for external inspection.
- Removed dead code (`src/llm/*`, `twitter_handler.py`, `crawl4ai_crawler.py`, `ai_session_reader.py`, `src/integrations/*` shims, `script_loader.py`, legacy `hn2md` CLI).
- Split monolithic `post_publish_audit.py` (1,589L) into 5 cohesive modules under `hn_publisher/review/` and `publisher/cli.py` (1,986L) into 4 workflow modules under `hn_publisher/cli/`.
