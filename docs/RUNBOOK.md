# hacknews2md_v3 运行手册

日常发布请先阅读 [publish-hacknews-codex 技能](../skills/publish-hacknews-codex/SKILL.md) 或 [publish-producthunt-monthly 技能](../skills/publish-producthunt-monthly/SKILL.md)。本手册汇总 v3 的标准运行入口、数据位置与常见恢复操作。

## 标准入口（无来源位置参数）

- Hacker News 日报：`.\scripts\publisher.ps1 <command>`（数据库 `data/hn_v3.db`）
- Product Hunt 月报：`.\scripts\ph2md.ps1 <command>`（数据库 `data/ph_v3.db`）
- 共享微信缓存：`data/wechat_cache.db`（`access_tokens`、`image_uploads`）

## 每日 Hacker News 标准流程

```powershell
.\scripts\publisher.ps1 doctor
.\scripts\publisher.ps1 status
.\scripts\publisher.ps1 prepare
# 审核 contact sheet、补读截断正文、逐条写入 output/codex/stories_YYYYMMDD/story_<id>.json
.\scripts\publisher.ps1 check-story --stories-dir ".\output\codex\stories_YYYYMMDD"
.\scripts\publisher.ps1 story-status
.\scripts\publisher.ps1 build --selection-file ".\output\codex\selection_YYYYMMDD.json"
.\scripts\publisher.ps1 cover "<markdown_file>" --mode external --cover-image "<raw_16x9>" --crop-21-9 --output-image "<cover_21x9.png>" --display-title "<exact_title>"
.\scripts\publisher.ps1 publish "<markdown_file>" --cover-image "<cover_21x9.png>" --target wechat
.\scripts\publisher.ps1 review-run --brief
```

### 候选配图策略

`collect` / `prepare` 会过滤低信号图标、追踪像素与 hex 编码 SVG，按 SHA-256 去重，并按**文件体积从大到小**保留每条新闻最多 **3 张**候选配图（GitHub 页面固定先存官方分享卡片，再留 2 张正文大图），再配合 Playwright 页面截图兜底。这样你在微信草稿箱里直接挑 1 张最合适的图留用即可。

## 常见故障恢复

| 场景 | 处理命令 |
| --- | --- |
| HN `/front` 返回 HTTP 419 | `.\scripts\publisher.ps1 fetch --front-ids "id1,id2,..."` 后再跑 `.\scripts\publisher.ps1 prepare` |
| 当日重新抓取（保留历史） | `.\scripts\publisher.ps1 fetch --restart` 与 `.\scripts\publisher.ps1 prepare --rerun` |
| 某条正文缺失或被拦截 | `.\scripts\publisher.ps1 set-content <id> --file "<body.txt>" --source-type public_page_summary --source-url "<url>" --approve-fallback` |
| 仅补采缺失条目或重截 | `.\scripts\publisher.ps1 collect --only-missing` / `.\scripts\publisher.ps1 capture-screenshots --rerun` |
| 截图是错误页/验证页 | `.\scripts\publisher.ps1 repair-screenshot <id> --omit --failure-kind access_denied --reason "..."` |
| URL 末尾多余反斜杠 | `.\scripts\publisher.ps1 correct-url-escape <id> --old-url "<url\>"` |
| 关键词需记录审阅结论 | `.\scripts\publisher.ps1 record-keyword-review --from-receipt "<receipt.json>" --all-pending --classification positive --decision "..."` |
| 锁文件遗留 | `.\scripts\publisher.ps1 unlock` |
| 复核已建微信草稿 | `.\scripts\publisher.ps1 verify-draft "<markdown_file>"` |
| 微信 40164 IP 白名单拦截 | 切换网络后运行 `python .\scripts\publish_today_wechat.py` |
| 从 v2 只读迁移配置/黑名单/缓存 | `.\scripts\publisher.ps1 migrate-v2 --from-root d:\python\hacknews2md_re` |

## Product Hunt 月报

```powershell
.\scripts\ph2md.ps1 doctor
.\scripts\ph2md.ps1 fetch --year YYYY --month M
.\scripts\ph2md.ps1 export-plan --year YYYY --month M
.\scripts\ph2md.ps1 audit --year YYYY --month M --plan-file "<plan.json>"
.\scripts\ph2md.ps1 render --year YYYY --month M --plan-file "<plan.json>"
.\scripts\ph2md.ps1 preview --year YYYY --month M --cover-image "<cover.png>"
.\scripts\ph2md.ps1 publish --year YYYY --month M --cover-image "<cover.png>"
```

## 与 Re 版（v2）并行运行注意

- v2 与 v3 拥有独立目录、独立 SQLite 数据库与独立锁文件，互不干扰。
- 请在各自目录下运行各自的 `.\scripts\publisher.ps1`；不要把 v2 的 `hackernews` 位置参数传给 v3。
- 若同一天两边都执行真实发布，微信草稿箱会出现两份独立草稿（各自维护 Media ID 防重保护）。
