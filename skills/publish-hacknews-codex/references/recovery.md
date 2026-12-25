# Hacker News v3 Recovery Commands

All commands run from `D:/python/hacknews2md_v3` via `.\scripts\publisher.ps1` (no positional source name).

## HTTP 419 on HN `/front`

Inspect `https://news.ycombinator.com/front` in a browser and pass the observed ordered item IDs:

```powershell
.\scripts\publisher.ps1 fetch --front-ids "51012156,50999227,..."
.\scripts\publisher.ps1 prepare
```

## Fresh restart for today (preserves history and receipts)

```powershell
.\scripts\publisher.ps1 fetch --restart
.\scripts\publisher.ps1 prepare --rerun
```

## Missing or blocked article body (`set-content`)

Never guess unreadable text. Inject verified public alternate text or user-supplied text locally:

```powershell
.\scripts\publisher.ps1 set-content <story_id> --file "<body.txt>" --source-type public_page_summary --source-url "<exact_url>" --approve-fallback
.\scripts\publisher.ps1 audit --phase pre-plan --json
```

Use `--source-type human_supplied` only when the user actually supplied the text.

## Re-collect incomplete stories or recapture screenshots

```powershell
.\scripts\publisher.ps1 collect --only-missing
.\scripts\publisher.ps1 capture-screenshots --rerun
```

## Invalid saved screenshot (`repair-screenshot`)

For a policy-blocked capture (`access_denied`, `verification_required`, `http_5xx_error_page`, `x_empty_skeleton`):

```powershell
.\scripts\publisher.ps1 repair-screenshot <story_id> --omit --failure-kind access_denied --reason "Confirmed blocked page"
```

For an unclassified failure (requires explicit user confirmation):

```powershell
.\scripts\publisher.ps1 repair-screenshot <story_id> --omit --failure-kind timeout --reason "User waived after retry" --user-confirmed
```

To replace with a verified screenshot of the same source URL:

```powershell
.\scripts\publisher.ps1 repair-screenshot <story_id> --replacement-image "<path.png>"
```

## Trailing URL backslash escape, domain filter, or skip

```powershell
.\scripts\publisher.ps1 correct-url-escape <story_id> --old-url "<url_ending_with_backslash>"
.\scripts\publisher.ps1 filter-domain "<domain>" --reason "low_signal"
.\scripts\publisher.ps1 skip-story <story_id> --reason "duplicate_or_off_topic"
```

## Stale lock, WeChat readback re-check, and 40164 IP whitelist

```powershell
.\scripts\publisher.ps1 unlock
.\scripts\publisher.ps1 verify-draft "<markdown_file>"
.\scripts\publisher.ps1 backup
```

If WeChat returned `40164 invalid ip`, switch networks (or update the whitelist) and run the one-click fallback:

```powershell
python .\scripts\publish_today_wechat.py
```

## Optional Astro sync (only when explicitly requested)

```powershell
.\scripts\publisher.ps1 build --selection-file ".\output\codex\selection_YYYYMMDD.json" --target wechat --target astro
.\scripts\publisher.ps1 record-astro --commit "<sha>" --file "<relative_astro_file>"
```

## Intentionally creating a replacement WeChat draft

Ordinary `publish` refuses to create a second draft once a Media ID exists. Pass `--new-draft` only when explicitly asked:

```powershell
.\scripts\publisher.ps1 publish "<markdown_file>" --cover-image "<cover_21x9.png>" --target wechat --new-draft
```
