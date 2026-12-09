# Research questions on the local desk

Run `.\Start-Research-Trial.cmd` in the checkout and open Today. Sign in as `research` using the password printed by the launcher or shown in the shared Stock Insight tray menu under **Research trial → 查看登录信息**. With one desk open, **查看登录信息** is in the main menu. The local trial uses `.stockinsight/research-trial/personal` and listens on loopback port 8770. The personal desk keeps its own database, login and port. [Open the local morning view](http://127.0.0.1:8770/today)

## Reading a morning

The personal desk and Research Trial share the same **Today**, **Watchlists**, **Research**, and **Portfolio** navigation. Today shows the first question worth revisiting and up to two other headlines. **Evidence & reading options** opens the lead's supporting material and reminder controls. On a quiet day you can still ask a question, open a watchlist, or revisit a saved result. The top-right workspace menu contains monitoring, goals, Journal, status, backup, and trial feedback.

Routine checks remain available in **Run history**. **Mark reviewed through this edition** clears the matching finding and answers through that point. A later edition can surface the question again.

The seeded portfolio question contains four saved scenarios. Select a proposed trade and a bar, then compare dollars with **% of model**. Expand the sampled sessions, changed positions and baseline exclusions. The earnings question contains two public-information cutoffs. Select a citation to open the saved passage beside the timeline on desktop or in a single column on mobile. The resulting URL reopens that passage. **Edition history** opens the evidence available at the chosen cutoff.

**Queue follow-up** stores the question, edition and selected trade or passage together. **Continue in a new chat** supplies a portable reference for a connected assistant. **Notify me when evidence changes** records the condition. A worker can fulfil it when a later edition contains fresh evidence on the same question. A response appears in Today and links to its cited edition.

**Design trial** enrolls the first ten new outcomes, including routine completions. The seed analyses and historical backfill are outside that count. For each run, record whether you wanted an interruption, Today or history, and what you inspected next. Record a missed finding from its history entry using **Should have surfaced**. Use these observations to decide which investigation controls to build next.

## Seed a fresh trial from saved work

The trial reads private artifacts from the local workspace. The following PowerShell example uses the saved 25 November portfolio output and the historical company replay. On another machine supply its corresponding source paths. The seeder verifies the portfolio snapshots and report checksums, and supports retrying the same import.

```powershell
$analysis = Join-Path (Get-Location) '.stockinsight/watchlist-analysis-20261125'
$reports = 'nvda-stress.json','market-stress.json','nvda-63.json','optics-shock.json' |
    ForEach-Object { Join-Path $analysis $_ }
.\.venv\Scripts\python.exe -m stockinsight.question_pilot --desk `
    --database .stockinsight/research-trial/personal/research.sqlite3 `
    --snapshot (Join-Path $analysis 'portfolio-packet.json') --reports $reports `
    --note (Join-Path $analysis 'watchlist-report.md') `
    --replay .stockinsight/replays/chat-acceptance-20261122/research.sqlite3
.\Start-Research-Trial.cmd
```

## Publish another tool’s results

The portfolio analyzer, completed research cases, accepted assistant investigations and completed goal checks publish through their normal entry points. Search an existing workspace or publish another tool’s output using the same library.

```powershell
.\.venv\Scripts\python.exe -m stockinsight --data-dir .stockinsight/research-trial/personal questions search NVDA
.\.venv\Scripts\python.exe -m stockinsight --data-dir .stockinsight/research-trial/personal questions publish finding.json
```

A finding requires `question_key` (stable across runs), `run_key` (stable on retry), `title`, `summary`, `reason`, an `as_of` timestamp with offset, and an `attention` value of `changed`, `lead`, `open`, `gap` or `quiet`. Supply `subjects`, `passage_ids` from the workspace and an optional `next_check`. The desk validates citations at the cutoff. An open question or missing source can be recorded before evidence arrives.

For a comparable set of company observations add `trend.companies`, ordered `trend.periods` such as `["2025-Q4","2026-Q1"]`, and `trend.observations`. Each observation specifies `company`, `period`, `state`, and the corresponding `passage_id` when a source was checked. The producer should use the same quarter convention and matching criterion across the roster. A mention links to its passage. A checked negative requires a fully retained source. Omitted cells show missing coverage. The grid displays both mentions and checked-company counts.

## Assistant and reader access

A connected assistant uses `search_questions`, then `read_question` with the returned question ID, edition and optional section. `list_question_requests` exposes waiting inquiries and watches in its scope. After reading the pinned evidence, `answer_question_request` records the answer and cited edition. On active assistant cases the worker receives a normal investigation with the pinned selection in `reading_context`. Other inquiries stay in the assistant queue. Private portfolio and owner-published findings require a personal connection. The personal worker also exposes `publish_finding`.

In a fresh local project chat, **Continue in a new chat** also supplies a PowerShell command that reads this trial’s exact selection. The same local CLI exposes `questions pending` and `questions answer REQUEST_ID --edition EDITION --answer TEXT` for working through queued inquiries.

For an independent local reader, set distinct private values of at least 16 characters for `STOCKINSIGHT_READER_PASSWORD` and `STOCKINSIGHT_READER_PUBLISH_KEY`. Start it with the command below. The reader serves saved data from its own SQLite database while the worker is stopped. Reopening an edition or changing its chart uses the saved data directly.

```powershell
.\.venv\Scripts\python.exe -m stockinsight.question_reader --database .stockinsight/research-trial/published.sqlite3 --port 8771
```

On the **worker**, set `STOCKINSIGHT_READER_URL` to `http://127.0.0.1:8771` for a local test and set the matching publisher key. Publication defaults to scoped research. Set `STOCKINSIGHT_READER_PERSONAL=1` to include private desk and portfolio editions on that reader. Run `questions sync` with the same `--data-dir` as above for immediate publication. The running worker also synchronizes editions, review decisions and queued requests. Keep one workspace per reader database.

On the **reader**, optional `STOCKINSIGHT_READER_RESEARCH_KEY` and `STOCKINSIGHT_READER_PORTFOLIO_KEY` grant separate bearer credentials for its `/mcp` endpoint. The latter includes private desk and portfolio findings. The SQLite file contains the published editions, cited excerpts, reduced scenario data and follow-up activity. Full market input series remain in the originating workspace.

Serving a phone while the laptop sleeps requires an independently powered private host. The reader accepts a configured HTTPS origin through `--origin` behind a TLS proxy that preserves the Host header. This trial runs on the local computer.

## 从手机主 Dot 打开同一版研究报告（待办）

**最低优先级，暂缓实施。** 手机只需已有的 Dot 和浏览器。阅读器使用固定 HTTPS 域名和网页登录，安装和使用均无需 Tailscale、其他 VPN 或隧道客户端，也无需相关厂商账号。家庭网络直连是候选入口，远程访问范围限于独立阅读器。

**网络现状（2026-12-05，只读检查）。** 仅验证了 IPv6 出站：外部服务看到的 IPv6 地址与 Windows 电脑自己的公网 IPv6 地址一致。手机 5G 到电脑的 IPv6 入站、外部 IPv4 直连均未验证。检查时独立阅读器未运行，443 端口无监听，工作台仅监听 `127.0.0.1:8765`。本次未更改网关、防火墙或端口配置。

- **发布与链接。** 首次只发布用户选定的一份财报研究和一份组合报告，待用户确认后再启用日常同步。阅读器确认写入对应版本后，主 Dot 回复才显示「打开研究报告」。链接沿用问题 ID、不可变的报告版本 ID 和现有段落或情景参数，不含密码、令牌或正文。同步未完成时显示「网页版本尚未就绪」。
- **手机验收。** 后续用蜂窝网络在同一主 Dot 聊天分别点击两条真实回复。核对未登录时出现登录提示、登录后直接回到选中的财报原文或组合情景，并记录版本 ID、选中内容和手机布局。保持阅读器在线、单独停止研究进程后重开原链接；另记录电脑实际休眠和唤醒后的访问结果。手机实测尚未排期。
- **UI 与迁移。** 先用现有页面，待共享 UI 就绪后用同一批链接复测。路由变更先与 UI 会话对齐。以后迁移到常在线服务器时，一并迁移已发布数据库，保留域名及版本路由，用旧聊天链接复核。
