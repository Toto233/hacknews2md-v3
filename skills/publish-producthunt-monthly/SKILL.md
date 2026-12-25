---
name: publish-producthunt-monthly
description: Fetch, audit, render, preview, and publish Product Hunt monthly Top-10 digests to WeChat drafts using hacknews2md_v3.
---

# Publish Product Hunt Monthly (v3)

Follow [AGENTS.md](../../AGENTS.md). Run commands from `D:/python/hacknews2md_v3` using `.\scripts\ph2md.ps1`. Product Hunt is completely isolated from `hn_publisher` and uses `data/ph_v3.db` plus the shared `data/wechat_cache.db`.

## Monthly workflow

```powershell
.\scripts\ph2md.ps1 doctor
.\scripts\ph2md.ps1 status --year YYYY --month M
.\scripts\ph2md.ps1 fetch --year YYYY --month M
.\scripts\ph2md.ps1 export-plan --year YYYY --month M
```

Complete the Top-10 editorial plan JSON (exact 10 ranked products, each summary ≥ 40 chars, headline required), then audit, render, preview, and publish:

```powershell
.\scripts\ph2md.ps1 audit --year YYYY --month M --plan-file "<plan.json>"
.\scripts\ph2md.ps1 render --year YYYY --month M --plan-file "<plan.json>"
.\scripts\ph2md.ps1 preview --year YYYY --month M --cover-image "<cover.png>"
.\scripts\ph2md.ps1 publish --year YYYY --month M --cover-image "<cover.png>"
```

## Notes

- Use `--html-file "<saved.html>"` with `fetch` for offline leaderboard parsing. Unnumbered promotional cards are automatically skipped when numbered ranks exist.
- `render` backs up prior Markdown/HTML outputs into `output/producthunt/backups/` before overwriting.
- `publish` enforces `strict_images=True`, UTF-8 remote readback verification, and duplicate Media ID protection.
- To migrate legacy monthly runs and products read-only from v2:

```powershell
.\scripts\ph2md.ps1 migrate-v2 --from-root d:\python\hacknews2md_re
```
