# Stock Insight

[产品定位与功能分区基准 v0.1](docs/product-architecture/README.md#产品边界和信息架构) · [C4 架构图](docs/product-architecture/architecture.md) · [实施目标与验收](docs/product-architecture/acceptance.md)

## Open your Windows personal desk

Double-click **Start-StockInsight.cmd** or run the following from this checkout.

```powershell
.\Start-StockInsight.cmd
```

Sign in as `research`. To see the current password, right-click the green Stock Insight taskbar icon and choose **查看登录信息**. [Monitor](http://127.0.0.1:8765/today) opens your personal event inbox. Select an event to inspect its source, follow the next revision or start impact research. **Research** holds saved questions and company comparisons. **Following** opens your named lists. **Goals** is under **Workspace tools**.

To collect after each Windows sign-in, run the following once from this checkout. It starts the desk immediately and installs a current-user Startup shortcut. At sign-in the desk opens directly in the tray. You can close the setup terminal. Opening the usual launcher again connects to the running desk.

```powershell
.\ops\windows\Enable-StockInsightAtSignIn.ps1
```

The green Stock Insight chart icon in the taskbar (often under **^**) belongs to the running desk. Click it to open the desk, or right-click for login details or **退出 Stock Insight** to stop the process and its collector. Closing the browser leaves collection running.

The computer checks eligible public sources and keeps the evidence and research queue in `%DEV_DATA_ROOT%\projects\ai-stock-insight\personal` when the shared development data root is configured (otherwise `%LOCALAPPDATA%\StockInsight\personal`). When a case is ready, the online desk can wake a subscribed Dot to investigate and write back a cited report. Keep **Stock Insight 即时监测** enabled for that chat. The hourly check is optional. [主动提醒、连接设置与测试](docs/dot-alerts.md)

Use **Status → Stop this desk** to stop collection for the session. Removing **Stock Insight.lnk** from the current user's Startup folder disables automatic launch. [Live verification and account-specific delivery status](docs/acceptance/2026-11-23-live.md) · [Access, backup and restore](docs/windows-trial.md)

The running desk automatically schedules eligible sources for your accepted watchlists, including saved lists when you restart. **Events & monitoring → Source checks** shows each schedule, manual overrides and any company-source coverage gaps. An identified SEC contact enables issuer lookup for USD common stocks on Nasdaq and NYSE. [Watchlist-to-source design](docs/stock-insight-v3/design/WATCHLIST_SYNC.md#how-an-accepted-watchlist-selects-monitoring-sources)

**Events & monitoring** also shows public release calendars, trading halts, publisher updates, discovery leads and source health. Core monitoring runs with the model off. The desk uses free public sources and can read regular-session IEX minute bars with an existing Alpaca key. Open a notice to read the exact source version, or use **Status** to inspect delivery attempts. [Setup, source measurements and phase-one acceptance](docs/acceptance/monitoring-phase1.md)

Open a public event version and choose **Research this edition** to investigate its impact. The report links the evidence behind each issuer lead, records unsuccessful searches and keeps earlier research editions. Choose **Use only material already on this desk** for an offline run. [Personal desktop deployment and coverage](docs/acceptance/monitoring-personal-desktop.md) · [Event research evaluation](docs/acceptance/event-impact-architecture-verification.md)

Choose **Follow research evidence** on a saved report to check new desk sources automatically. Open **Monitor → Tracking** to find the latest followed report. A material update links the previous report, the changed evidence and its original source. Following an event in the inbox also queues a notice when its publisher revises it. **Status** shows queued notices, channel settings and delivery attempts. [Monitoring and notification verification](docs/acceptance/impact-monitor-notification.md)

When a followed report identifies eligible issuers outside your lists, **Collect these issuer disclosures** enables free filing checks for the companies shown. EDGAR collection uses your configured SEC contact. Stopping the research watch also stops those additional checks.

The same desk includes the TSMC supplier monitor under **Events & monitoring → TSMC supplier watch**. For a qualified instrument with a documented relationship, it checks USGS every five minutes and TWSE hourly. The case links the original evidence and any reviewed disclosure. [Supplier monitor and historical CLI reference](docs/stockwatch-operations.md)

## Analyze the watchlist or a portfolio

Open **Portfolio** in the personal desk to replay a funded trade against a frozen snapshot, inspect coverage, and download the result. To prepare an equal-weight model of the active watchlist, use `python -m stockinsight portfolio --help`. A portfolio snapshot can also come from a local file or a configured Wealthfolio ledger. Personal MCP clients can run the same comparison with `analyze_portfolio_change`. [Commands, data contract and worked example](docs/stock-insight-v3/design/PORTFOLIO_ANALYSIS.md)

## Try the question-led morning view

Open **Start-Research-Trial.cmd** on the trial computer and sign in as `research`. The launcher opens **Monitor** on port 8770. Open **Research**, then select the portfolio question to change benchmarks and units, or the historical NVIDIA question to trace the earnings release through the later filing. Each view can queue a follow-up on the evidence you selected. **Run history** includes routine checks. **Design trial** records feedback on the next ten new outcomes. [Trial setup, publication and assistant access](docs/question-trial.md)

The personal desk and trial share one Windows process and tray icon. Right-click the icon to open either workspace or see its login. Edits to the application surface **Restart to update** in an open desk. One restart restores both workspaces. **Status → Check for app updates** checks immediately. [Desktop updates and Windows releases](docs/desktop-updates.md)

## Open the historical company investigation

On the personal desk, **Research** accepts a direct calculation or an investment question. Its case keeps the exact request, the working interpretation and any source-backed answer. **Revised question** continues the same case. For an illustration using only numbers you supply, open **Hypothetical calculation** on the question form.

The guided earnings evaluation runs three NVIDIA releases against retained issuer materials and SEC filing references. It exercises preparation, review, a same-case follow-up, source revision, direct financial questions and the desk's notification queue in temporary databases. Run `.\.venv\Scripts\python.exe -m tests.test_guided_earnings_replay --report` from this checkout. [Results and original sources](docs/stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/delivery/HISTORICAL_REPLAY.md) · [Implementation, use and remaining acceptance work](docs/stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/delivery/IMPLEMENTATION_REVIEW.md)

The isolated historical earnings replay compares two reported revenue cells and follows a subsequent filing in the same case. On the original workstation the saved replay is under `.stockinsight/replays/chat-acceptance-20261122`. [Historical interactive acceptance](docs/acceptance/2026-11-22-chat-work.md)

Run any one line to advance the corresponding replay by one step. Run it again after the pending assistant job is accepted. Each scenario creates its own workspace under `.stockinsight/replays`. The live check requires a fresh directory and access to the public Federal Reserve calendar.

```powershell
.\.venv\Scripts\python.exe -m stockinsight.replay policy
.\.venv\Scripts\python.exe -m stockinsight.replay company
.\.venv\Scripts\python.exe -m stockinsight.replay noise
.\.venv\Scripts\python.exe -m stockinsight.replay live
```

## Run the standalone fixture exercise

From this checkout, install the locked dependencies and run the offline investigation. These commands use the Python 3.14 runtime tested on Windows.

```powershell
uv sync --locked --python 3.14
uv run --locked -m stockinsight demo
uv run --locked -m stockinsight --fixture serve
```

Open **http://127.0.0.1:8765** and use the browser’s sign-in dialog. Enter username `research` and the password printed by the foreground process. Open the NVIDIA case under **Research**. Expand a citation to read the saved passage and source hash, then inspect the calculation, gaps and receipts. **Mark this revision reviewed** records an explicit review. To try another investigation, select the resolved NVDA listing and ask “Did the reported revenue growth establish stronger full-year demand?” The offline driver covers this dated example. **Ctrl+C** stops the desk. Running `demo` again reopens the same result. With the environment already installed, Windows can run `.\.venv\Scripts\python.exe -m stockinsight` in place of `uv run --locked -m stockinsight`.

### Reproduce the public-data check

Run these commands in a second terminal. They use the ordinary local workspace. The CSV is a sample instrument list. NVIDIA’s public issuer route needs internet access. Each successful check is cached for one hour.

```powershell
uv run --locked -m stockinsight --data-dir .stockinsight/public-example import-list examples/stockinsight/watchlist.csv --source example --complete
uv run --locked -m stockinsight --data-dir .stockinsight/public-example capture NVDA --provider issuer
uv run --locked -m stockinsight --data-dir .stockinsight/public-example compare NVDA "Q2 FY25" "Q1 FY25"
uv run --locked -m stockinsight --data-dir .stockinsight/public-example passages NVDA
uv run --locked -m stockinsight --data-dir .stockinsight/public-example serve --port 8766
```

Open **http://127.0.0.1:8766** with username `research` and the password from that terminal. Choose **Companies & themes → NVDA** for the two retained GAAP revenue cells. The source is NVIDIA’s August 2024 release. The CLI comparison gives **30,040 versus 26,044 USD million (+15.3433%)**. The separate synthetic fixture gives **120 versus 100 (+20%)**. Neither route provides a current price or historical Street consensus. [Issuer release](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-second-quarter-fiscal-2025)

### Browser authentication

Each foreground process binds to IPv4 loopback and uses a fresh password by default. On Windows, you can choose a persistent password for one workspace with `Start-StockInsight.cmd --set-password`. HTTP authentication uses the origin (scheme, host and port) and realm to define its protection space. The desk issues no session cookies. Enter the password in the browser dialog at the printed address. Keep it out of URLs. POSTs also require the exact browser Origin and a CSRF token. This boundary assumes a trusted local operating system and browser. [HTTP protection spaces](https://www.rfc-editor.org/rfc/rfc9110#section-11.5)

### Use a private list

Start `uv run --locked -m stockinsight serve`. Under **Companies & themes**, paste one ticker per line or the instrument-only CSV form shown there. Check the full-list box only for a complete replacement. Symbol-only entries stay provisional. The application also accepts a selected file with `import-list PATH --complete`. Source membership stays external. Inspect destructive replacement candidates before accepting them. Keep the private workspace on a user-owned local disk. Use the global `--data-dir DIRECTORY` option before a command to change its location.

`doctor` reports runtime configuration and source access. The Windows trial uses local inference and public-source tools. An ordinary workspace saves the question and execution details even when evidence or model access is unavailable. The separate hosted Responses adapter requires explicit CLI selection and its own billing authorization. [Implementation record](docs/implementation-status.md)

To verify this checkout, run `uv run --locked -m unittest discover -s tests -v`. For the optional Fiscal SDK contract test, use `uv run --locked --extra fiscal -m unittest discover -s tests -v`. To include the browser isolation regression on Windows, run `uv run --locked --extra fiscal --group browser-test -m unittest discover -s tests -v` with Edge installed. On Linux, install a Playwright-compatible Chromium before running that group. The tests use fixtures for external accounts. Update the worktree through your usual Git workflow, stop the desk first, then run `uv sync --locked --extra fiscal` before restarting the connected personal desk. Before updating a private workspace, stop its writers and copy the entire data directory, including retained source files.
