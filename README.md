# hacknews2md v3

面向 Hacker News 中文日报与 Product Hunt 中文月报的 V3 全新重构仓库：严格三包单向 DAG、规范化 SQLite 存储、内置 Playwright 截图与 SPA 文本恢复、Top-3 最大有效配图排序、微信凭证脱敏与草稿箱自动远端回读校验。

默认“发布到微信”只创建公众号**草稿**（不群发），Astro 同步需显式传入 `--target astro`。

## 架构边界

| 目录 | 职责 |
| --- | --- |
| `publisher_core/` | 底层公共能力：SQLite 工厂/迁移、文件锁、SSRF 与凭证脱敏、配置加载、微信 Token/上传/草稿/Markdown 转换与回读。 |
| `hn_publisher/` | Hacker News 日报：`/front` 抓取（自动过滤 `Ask HN:` 并顺延补位）、ID/URL 双重去重、并发采集、Playwright 截图与限流退避、编辑审计、渲染、封面裁剪与发布后复核。 |
| `ph_publisher/` | Product Hunt 月报：独立 SQLite 数据库与月度编辑发布链路。 |
| `skills/` | 跨工具共享的发布与封面工作流说明（[publish-hacknews-codex](skills/publish-hacknews-codex/SKILL.md)、[publish-producthunt-monthly](skills/publish-producthunt-monthly/SKILL.md)）。 |
| `docs/` | [ARCHITECTURE.md](docs/ARCHITECTURE.md)、[DECISIONS.md](docs/DECISIONS.md)、[RUNBOOK.md](docs/RUNBOOK.md)。 |

包依赖严格保持 `hn_publisher -> publisher_core` 与 `ph_publisher -> publisher_core`，零循环依赖（由 `tests/test_architecture.py` 自动校验）。

## 安装与配置

需要 Python 3.11+：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[hackernews,producthunt]"
Copy-Item .\config\config.json.example .\config\config.json
Copy-Item .\config\deployment.example.json .\config\deployment.local.json
```

将微信公众号 `appid` / `appsec` 写入被忽略的 `config/config.json`（或通过环境变量 `WECHAT_APPID`、`WECHAT_APPSEC` 提供）。请勿提交 `config/config.json`、`config/deployment.local.json`、`data/`、`output/` 或 `.env`。

## 常用命令

### Hacker News 日报

```powershell
.\scripts\publisher.ps1 doctor
.\scripts\publisher.ps1 status
.\scripts\publisher.ps1 prepare
.\scripts\publisher.ps1 check-story --stories-dir ".\output\codex\stories_YYYYMMDD"
.\scripts\publisher.ps1 build --selection-file ".\output\codex\selection_YYYYMMDD.json"
.\scripts\publisher.ps1 cover "<markdown_file>" --mode external --cover-image "<raw_16x9>" --crop-21-9 --output-image "<cover_21x9.png>" --display-title "<headline>"
.\scripts\publisher.ps1 publish "<markdown_file>" --cover-image "<cover_21x9.png>" --target wechat
.\scripts\publisher.ps1 review-run --brief
```

### 从 V2 只读迁移治理规则、历史记录与微信缓存

```powershell
.\scripts\publisher.ps1 migrate-v2 --from-root "<v2_repo_path>"
```

### Product Hunt 月报

```powershell
.\scripts\ph2md.ps1 doctor
```

## 测试与验证

```powershell
pytest tests/ -v --tb=short
```

所有本地测试均使用临时目录与 mock，不发起实时 HTTP 或微信请求。
