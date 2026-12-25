---
name: publish-hacknews-codex
description: Prepare, audit, render, cover, and publish the daily Chinese Hacker News recap to WeChat drafts using hacknews2md_v3.
---

# Publish HackNews (v3)

Follow [AGENTS.md](../../AGENTS.md). Run commands from `D:/python/hacknews2md_v3` using `.\scripts\publisher.ps1`. **Do not pass a positional `hackernews` argument** (v3 splits HN and PH into separate CLIs). **Do not write ad-hoc scratch scripts** for collection or capture — use the built-in CLI commands below.

## Standing editorial defaults

- **Target**: Default to WeChat draft only. Include Astro only on explicit request (`--target astro`).
- **Title format**: `<headline> | Hacker News 摘要 (YYYY-MM-DD)`. If the lead `title_chs` exceeds 34 chars, provide a concise `recap_headline` (≤ 34 chars) in `selection_YYYYMMDD.json`.
- **Image curation (user picks 1 per story)**: `collect` / `prepare` automatically filters low-signal/tracker/SVG assets, deduplicates by SHA-256, and saves **up to the 3 largest valid candidate images** per ordinary story (or GitHub official sharing card + top 2 largest for GitHub pages). `capture-screenshots` saves a screenshot fallback (skipped for GitHub pages). **Do not manually prune valid candidate images** — keep them in the draft so the user picks the best single image inside WeChat.
- **Unusable screenshots**: Policy-omitted reasons are `access_denied`, `verification_required`, persistent `http_5xx_error_page` (after 1 retry), and `x_empty_skeleton`. Evidence JSON stays under `output/codex/capture_evidence/YYYYMMDD/`.
- **Summary lengths (non-exemptible)**: Content ≥ 280 chars (target 320–450), Discussion ≥ 180 chars (target 220–320).
- **Editorial keywords**: For factually source-attributed technical/news reporting (e.g. `中国`, `间谍`), record the exact sentence and rationale via `record-keyword-review --from-receipt` and disclose retained hits in the handoff.

## Daily workflow

### 1. Check state and prepare

```powershell
.\scripts\publisher.ps1 status
.\scripts\publisher.ps1 prepare
```

`prepare` runs `fetch` → `collect` (Algolia/Firebase discussion archive + branch sampling + top-3 largest valid images) → `capture-screenshots` (Playwright Chromium with reject-only cookie prep, DOM evidence, SPA text recovery, contact sheet) → `audit --phase pre-plan` → exports `output/codex/draft_plan_YYYYMMDD.json`.

- Inspect `contact_sheet_file` with low resolution first; zoom high only on suspect tiles or dense visuals.
- For truncated article tails, read bounded chunks with:

```powershell
.\scripts\publisher.ps1 show-story <story_id> --field article_content --offset 6000 --limit 6000
```

- When a source body is empty or blocked after automated recovery, locate a verifiable public alternate source and apply `set-content --approve-fallback` (see [recovery.md](references/recovery.md)). Never invent unreadable article content.

### 2. Draft and check each story

Save each story as `output/codex/stories_YYYYMMDD/story_<id>.json`:

```json
{
  "id": 51012156,
  "title_chs": "中文标题",
  "content_summary": "320–450 字正文摘要（硬底线 280）",
  "discuss_summary": "220–320 字讨论摘要（硬底线 180）",
  "editorial_review": {
    "source_fidelity": true,
    "discussion_fidelity": true,
    "title_accuracy": true,
    "readability": true
  }
}
```

Batch-check all stories in one call:

```powershell
.\scripts\publisher.ps1 check-story --stories-dir ".\output\codex\stories_YYYYMMDD"
```

If any story reports pending keyword hits (PowerShell-safe exact sentence loading from receipt):

```powershell
.\scripts\publisher.ps1 record-keyword-review --from-receipt "<story_check_receipt.json>" --all-pending --classification positive --decision "source_attributed_technical_context"
.\scripts\publisher.ps1 check-story --stories-dir ".\output\codex\stories_YYYYMMDD"
```

Verify readiness before assembly:

```powershell
.\scripts\publisher.ps1 story-status
```

### 3. Build, render, cover, publish, review

Create `output/codex/selection_YYYYMMDD.json` with 4 `tags`, `ordered_ids` covering every active story once, and optional `recap_headline` (≤ 34 chars if the lead exceeds 34 chars). Run `build` in parallel with cover generation ([wechat-cover-imagegen](../../.codex/skills/wechat-cover-imagegen/SKILL.md)):

```powershell
.\scripts\publisher.ps1 build --selection-file ".\output\codex\selection_YYYYMMDD.json"
```

Register the external cover (pure 16:9 → 21:9 center-crop preserving original; also exports `share_preview_image` as `*_share_1x1.png` so both aspect ratios can be inspected before publishing):

```powershell
.\scripts\publisher.ps1 cover "<markdown_file>" --mode external --cover-image "<raw_16x9>" --crop-21-9 --output-image "<cover_21x9.png>" --display-title "<exact_title>"
```

Publish to WeChat draft box (includes automatic UTF-8 remote draft readback checking title, `thumb_media_id`, `src`/`data-src` image count, local-path leaks, and unexpected `<em>` tags):

```powershell
.\scripts\publisher.ps1 publish "<markdown_file>" --cover-image "<cover_21x9.png>" --target wechat
```

For dry-run preview without creating a draft, add `--dry-run`.

Run the brief completion check once after publishing:

```powershell
.\scripts\publisher.ps1 review-run --brief
```

Open the daily images folder in Explorer after a successful draft so the user can review candidate images directly:

```powershell
Start-Process explorer.exe ".\output\images\YYYYMMDD"
```
