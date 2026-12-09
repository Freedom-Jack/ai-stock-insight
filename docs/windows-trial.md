# Stock Insight on Windows

## Start, stop and restart

Open PowerShell in the main checkout and run the launcher. Double-clicking the same file also works.

```powershell
Set-Location 'E:\Project\ai-stock-insight'
.\Start-StockInsight.cmd
```

The launcher opens **http://127.0.0.1:8765/today**. For collection after each sign-in, run `.\ops\windows\Enable-StockInsightAtSignIn.ps1` once. It starts the desk and registers a windowless Startup shortcut for the current user.

The green chart icon appears in the taskbar notification area, often under the **^** arrow. Click it to open the desk. Right-click and select **查看登录信息** for the username and current password, or **退出 Stock Insight** to stop collection. Double-click the launcher to resume. The tray process is independent of the setup terminal, the manual launcher and the browser. The explicit foreground CLI continues to use its terminal. **Status → Stop this desk** also stops the desk. Use `--port 8770` to select another port, or `--no-browser` to print connection details.

## First use

To copy the current browser password, right-click the Stock Insight tray icon and select **复制登录密码** for your workspace. To choose a password that survives restarts, run `.\Start-StockInsight.cmd --set-password` and enter it at the prompt. Restart the desk to apply it. Windows encrypts the saved password for the current user.

Opening the research trial adds it to the existing desktop process. The shared tray menu lists each workspace and port. **Status → Stop this desk** closes the current workspace. **退出 Stock Insight** exits every desk in that tray. To migrate running desks from an earlier one-icon-per-workspace build, run `.\Start-StockInsight.cmd --update`. [Application updates](desktop-updates.md)

1. In **Companies & themes**, paste the instrument-only CSV below. Select **This is the complete selected list** and import. The form also accepts individual tickers. The qualified rows below establish the issuer identities used by the connected source routes. Symbol-only entries can be kept on a watchlist with provisional identity. For a later replacement, inspect the membership changes before accepting it.

   ```csv
   ticker,listing_exchange,security_type,currency
   NVDA,NASDAQ,STK,USD
   MSFT,NASDAQ,STK,USD
   ```

2. The running desk schedules eligible sources as soon as it sees your accepted list. In **Goals**, adopt **Keep me prepared for important developments affecting my watchlist** to prepare for upcoming events and investigate relevant changes. Defaults are a weekday summary by 08:30 Toronto time and three event investigations per goal per UTC day. Goal edits preserve earlier versions. Set a specific listing or an accepted theme for narrower research coverage. **Ranked research agenda** shows active questions, approaching events, and dossier work.
3. Keep the desk running in your signed-in Windows session. Open **Today → report** for dated sources, rationale, alternatives and future observations. Work manages dot notifications. Marking a report reviewed is a separate action. The desk runs while the computer is awake. On restart it records missed deadlines and groups catch-up work.
4. For an immediate investigation, open **Research**. Ask **Compare Microsoft GAAP revenue for Q1 FY27 and Q1 FY26.** The issuer published 92,279 and 77,673 USD million respectively. Click a citation to inspect the original source and retained qualification. For a historical comparison ask **Compare NVIDIA revenue for Q2 FY25 and Q1 FY25.** For a dated newsroom lookup ask **Which NVIDIA press releases are in the saved feed?**
5. On a case, **Add a note** saves a judgment, intention, reported action or review. **Investigate again** creates a revision. **Plan a follow-up question** saves a linked question. A new eligible edition of cited financial evidence can reopen the case. For a primary transcript choose **Attach a qualifying or contrary primary passage**, select the claim and document, and supply the exact passage and reason. **Upcoming research** and **Journal** retain personal review conditions and authorship.
6. **Events & monitoring** shows company-source gaps, expected checks, execution history and receipts. A manual disable or interval takes precedence over automatic schedules. **Research → Financial and event research methods** provides conditional valuations, dated expectations, peer comparisons, historical cohorts, closing-price windows and JSON reports. **Companies & themes → Review evidence** lets you approve or revoke a source-backed exposure. [Versioned methods and data-entry examples](local-research-methods-v1.md)

## 主 DOT 即时提醒

日常保留事件任务「Stock Insight 即时监测」，在 **Status → DOT 主动提醒** 查看隧道连接和活动订阅。工作台会用当前 Windows 用户保存的运行密钥启动官方 `tunnel-client` 并在断线后重试。首次连接、手工投递测试，以及隧道、API key 和网页 MCP 的名称与用途见[主动提醒简明指南](dot-alerts.md)。

## Methods and access

The installed Qwen2.5-0.5B-Instruct model runs locally with a pinned Windows x64 llama.cpp binary. It chooses among application methods. Source tools perform retrieval and calculations, and the host verifies the saved assertions. The local financial-tool option uses the same evidence checks without model inference. A missing source, unverified price move or unsupported question can produce a partial or blocked case. No hosted model or brokerage connection is needed. [Executor verification](trial-executor.md)

Public routes include NVIDIA newsroom metadata, the dated NVIDIA and Microsoft financial releases, Microsoft's annual shareholder meeting, the Federal Reserve policy calendar and UK Competition and Markets Authority headlines naming a supported issuer. The Microsoft meeting and FAQ belong to the same publisher. Calendar dates and headlines establish only what their sources report. The free SEC quarterly-revenue and filed 8-K routes require an identifying contact email authorized for SEC fair access. Set it in the launcher's PowerShell session if you use those routes.

```powershell
$env:STOCKINSIGHT_SEC_CONTACT = 'your-authorized-contact@example.org'  # replace before use
.\Start-StockInsight.cmd
```

For example, importing `AAPL,NASDAQ,STK,USD` with an SEC contact lets the desk match Apple's CIK and schedule its qualifying 8-K and quarterly revenue checks. Other Nasdaq and NYSE USD common stocks use the same directory. NVIDIA and Microsoft also have dedicated publisher adapters. Ticker-only rows need listing details, and unsupported issuers appear under **Company source coverage gaps**. A market-only file can support exact same-basis closing-price windows. Automatic price feeds, verified pre-release Street consensus, Fiscal entitlements and brokerage integration are unavailable in the default configuration. BLS calendar acquisition returned HTTP 403 on this computer. [Watchlist monitoring design](stock-insight-v3/design/WATCHLIST_SYNC.md#how-an-accepted-watchlist-selects-monitoring-sources) · [SEC issuer directory](https://www.sec.gov/files/company_tickers_exchange.json)

## Data, backup and restore

The launcher prints the active directory. The sign-in launcher, Personal MCP plugin and Dot tunnel use the same data root. Set the Windows user environment variable `DEV_DATA_ROOT` to an absolute local directory, such as `F:\DevData`. Stock Insight uses `%DEV_DATA_ROOT%\projects\ai-stock-insight`, with the live database in `personal`. Other projects can adopt the same convention with their own project name. Without the setting, the root is `%LOCALAPPDATA%\StockInsight`. When changing an existing installation, stop the desk, copy the entire root (including protected connection settings and archives), update any local marketplace source, and verify the desk and Dot before removing the old copy. Journals, questions, completions, receipts and source metadata are in `research.sqlite3`. Retained full documents are in its adjacent `documents` folder. The demo uses the sibling `demo` directory and synthetic evidence. Use `--root D:\StockInsight` to put both profiles under another parent directory. Previous low-level CLI workspaces such as `.stockinsight` can still be opened with the CLI's original `--data-dir` option.

For a verified backup, supply a **new** directory name under an existing parent. The launcher takes a consistent SQLite snapshot, verifies database integrity and copies the referenced full-document bytes. Backups contain personal research in readable form. Choose a destination under your control. The launcher also saves a pre-upgrade backup before migrating an existing launcher workspace.

```powershell
$archive = Join-Path $env:USERPROFILE ('StockInsight-backup-' + (Get-Date -Format yyyyMMdd-HHmmss))
.\Start-StockInsight.cmd --backup "$archive"
.\Start-StockInsight.cmd --root "$env:USERPROFILE\StockInsight-restored" --restore "$archive"
.\Start-StockInsight.cmd --root "$env:USERPROFILE\StockInsight-restored"
```

Use a fresh restore root. Stop the original desk before running scheduled checks in a restored copy. The backup command excludes model weights and terminals' session passwords. To restore a fixture workspace, use `--demo` on both commands.

To transfer selected research, open a case and select **Export this case and its citations**. Open its exact listing in the destination desk and use **Import a case or selected conversation**. An import is read-only research history. A native workspace backup preserves the live scheduler, delivery and revision records. For a selected conversation, supply a JSON list of objects with `role` (`user` or `assistant`), `content` and optional `timestamp` with UTC offset. Imported statements retain attribution. Fixed public-information cutoffs exclude private hindsight.

## Update or reinstall

Stop the desk, make the verified backup above, and select the intended local code revision. For a connected personal desk, run `uv sync --locked --extra fiscal` to install the locked MCP dependency. Add `--group browser-test` for browser tests. Restart the background desk with the sign-in script above. If the model assets need reinstalling, run the commands below. The install fetches the free, hash-pinned model and runtime on demand. It can reuse verified downloads. With `DEV_DATA_ROOT` configured they live under `%DEV_DATA_ROOT%\projects\ai-stock-insight\models\qwen2.5-0.5b`. An unconfigured source checkout uses `.stockinsight\models\qwen2.5-0.5b`.

```powershell
.\.venv\Scripts\python.exe -m stockinsight.local_model install
.\.venv\Scripts\python.exe -m stockinsight.local_model verify
```

Run `.\Start-StockInsight.cmd --demo` for an offline synthetic loop. The opt-in live verification starts a personal workspace, reopens it after a graceful stop, then opens the separate demo. It uses the installed Edge browser and local weights, and writes its disposable workspaces, receipts and screenshots under an existing parent.

```powershell
.\.venv\Scripts\python.exe scripts\verify_windows_trial.py --output-parent "$env:TEMP"
.\.venv\Scripts\python.exe scripts\verify_proactive_release.py --output-parent "$env:TEMP"
```

The proactive check waits for a completed research report after closing its dedicated Edge process, then verifies review persistence after restart. To check local configuration from the code directory use `.\.venv\Scripts\python.exe -m stockinsight --data-dir "<active personal directory>" doctor`. The separate single-server profile and off-host commissioning steps are documented in the [commissioning guide](server-commissioning.md).
