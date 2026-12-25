# 运行与恢复

[本机与 Linux 服务](#本机与-linux-服务) · [开发与测试](#开发与测试) · [采集与断档](#采集与断档) · [检查运行与送达](#检查运行与送达) · [助手连接](#助手连接) · [备份和恢复](#备份和恢复)

## 本机与 Linux 服务

以下管理命令使用服务账号和目标工作区的运行环境。从检出目录用 `python -m stockinsight --data-dir DIR serve --port 8765` 启动，监听 `127.0.0.1`。每个工作区只有一个调度锁，换端口也不能同时运行第二个实例。退出前台进程后锁自动释放。Windows 的 `Start-StockInsight.cmd` 用仓库虚拟环境启动前台服务。

Windows 工作区优先级依次为命令行 `--data-dir`、`STOCKINSIGHT_DATA_DIR`、`DEV_DATA_ROOT\projects\ai-stock-insight\v1`、`%LOCALAPPDATA%\StockInsight\v1`。使用 `DEV_DATA_ROOT` 时，该根目录须为可用的绝对路径。检测到旧位置已有工作库时会要求先迁移或明确指定数据目录。同机迁移须先停服务，原样迁移私有工作区并校验文件、权限和 SQLite 完整性，再启动并核对订阅。普通备份会重置订阅。

源码模式的 Windows 登录自启沿用 `shell:startup` 中的 `Stock Insight.lnk`。快捷方式指向项目虚拟环境所用基础 Python 目录中的 `pythonw.exe`，参数为 `-I -B "<仓库绝对路径>\ops\windows\start-tray.pyw"`，起始位置为仓库根目录。重建虚拟环境后可用 `.\.venv\Scripts\python.exe -I -c "import sys; print(sys.base_prefix)"` 核对基础目录。托盘使用同一 v1 工作区和 `STOCKINSIGHT_DESK_PORT`（默认 8765）。双击已有快捷方式可立即启动，重复启动不会再开同端口的实例。

左键图标打开工作台，右键可看运行状态、复制用户 `research` 的登录密码或退出并停止本机监控。登录启动时不自动打开浏览器。若图标不见，先检查通知区折叠菜单和快捷方式目标，确认没有实例后再用前台命令排查。恢复采集后还需单独核实助手订阅与交付。

Linux 部署使用专用的非 root `stockinsight` 账号。在 `/opt/stockinsight` 检出仓库并运行 `uv sync --locked`。将 [systemd 单元](../ops/server_single_node/) 安装到 `/etc/systemd/system/`。按需把 `desk.env.example` 复制到 `/etc/stockinsight/desk.env`，仅允许管理员读取。执行 `systemctl daemon-reload` 和 `systemctl enable --now stockinsight.service`。运行数据位于 `/var/lib/stockinsight/v1`。状态可用 `systemctl status stockinsight`、`journalctl -u stockinsight` 及工作台 Status 查看。

服务默认在用户专有目录生成浏览器凭据。用相同的服务账号、环境及 `--data-dir` 执行 `key web`、`key mcp` 或 `key portfolio`，在私有终端查看相应凭据。也可用 `STOCKINSIGHT_WEB_PASSWORD`、`STOCKINSIGHT_MCP_KEY`、`STOCKINSIGHT_PORTFOLIO_KEY` 独立提供。Linux 凭据目录和文件仅限当前服务用户，Windows 使用 NTFS 访问控制。

## 托管升级

1. 在 GitHub 仓库 Settings → General → Releases 启用不可变发布，再把 Actions 仓库变量 `STOCKINSIGHT_RELEASES` 设为 `true`。推到 `main` 后，Windows 和 Linux 测试、前端重建和包预检需全部通过。仅发布仍位于主线顶端的提交。发布标签、包和清单可按提交追溯。将变量改为 `false` 可暂停后续发布。
2. 安装 CPython 3.14 和 uv，把可信提交中的 [release_host.py](../ops/release_host.py) 和 [release_source.py](../ops/release_source.py) 放在开发目录外同一专用私有目录。固定这两个引导文件，协议变更时人工更新。以下 `ROOT` 是当前账号专有的安装目录，`DATA` 是已初始化的独立 v1 工作区，均用绝对路径。私有仓库才需给管理器设置只读 `STOCKINSIGHT_RELEASE_TOKEN`。
3. 先用 `python -IB ROOT/release_host.py --root ROOT --role standby --once` 下载并预检。按部署需要追加 `--extra semantic --extra filings --extra fiscal --extra history`，两步保持一致。去掉 `--once` 即持续更新备用机。备用机不带工作区，不监听端口，不接管调度。
4. 从源码模式转为托管时，旧服务保持在线，执行 `python -IB ROOT/release_host.py --root ROOT --role active --workspace DATA --once` 做兼容性检查和在线检查点。等 `state.json` 显示 `prepared`，一小时内正常退出旧服务，去掉 `--once` 用同一工作区接管。超时则重新准备。Windows 登录快捷方式用基础解释器 `pythonw.exe` 加同样参数及 `--tray`，原账号已启用隧道时将已核验的客户端放在 `ROOT/tunnel-client.exe` 或设 `STOCKINSIGHT_TUNNEL_CLIENT`。Linux 在原 systemd 单元替换 ExecStart，安装目录放在 StateDirectory 内。准备阶段须能访问发布源。跨机迁移时先停旧端，另行交接数据、凭据、私有入口及订阅，确认成功后旧端改为备用，不共享 SQLite 文件。
5. 在 [Status → 版本与连接](http://127.0.0.1:8765/status#release) 看实际构建、本次启动后 Main 读取和最近核验的正式版。每 15 分钟检查，超过 35 分钟未确认一致时不再显示同步。备用机看 `ROOT/state.json`。已安装版本可离线重启。管理命令及定时备份使用其中 `current` 指向的版本下 `app` 目录及其独立虚拟环境。

只切换兼容的正式版。先校验清单、归档、数据库版本与迁移校验和，预检工作台和 MCP，利用 SQLite 在线备份创建并核验检查点，再停旧服务。已配置 Main 时还需通过鉴权后的 MCP 工具列表检查。分流和投递循环成功运行后才能确认切换。首次接管失败时检查日志并沿用备用启动入口。后续自动升级失败时回到上一版程序并暂停该故障提交，等待修复版。回退不重放数据或回执。数据库或协议不兼容时保留旧版，人工评估迁移。隧道、实际报告读取、主聊天及手机送达另行核实。

## 开发与测试

Windows x64 按 [CPython 3.15 开发环境](../ops/python315/README.md)安装 uv 管理的解释器，再运行 `.\ops\python315\dev.cmd setup`。开发锁变更后重新运行 setup。日常从仓库根目录运行 `.\ops\python315\dev.cmd -m tests`，可追加 unittest 参数。

入口仅在子进程内将 `DEV_DATA_ROOT` 设为仓库下的 `.stockinsight\python315`，开发工作区位于其中的 `workspace`。测试退出时清理其 `cache\ai-stock-insight\tests` 下的临时工作区。根目录 3.14 环境供托盘、MCP、监控、通知和语义初筛使用。开发期间保持根 `.venv`、登录快捷方式和运行中服务不变。

## 可选的本地组件

在新建或已停用的运行环境按需执行 `uv sync --locked --inexact --extra semantic --extra filings --extra history`。语义初筛取 [all-MiniLM-L6-v2 固定版本](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41) 的 `tokenizer.json` 和 `onnx/model_quint8_avx2.onnx`。将两文件放到同一目录，运行 `python -m stockinsight install-screen <目录>`，程序校验长度和 SHA-256。启动后在健康页核对初筛状态。未启用时继续按基础规则分流。

本地管理命令只接受已核对的公开材料。`import-filing-copy` 把允许提取文字的发行人 PDF 与已收 SEC 申报号关联。`import-earnings` 使用 [公开行情快照](https://github.com/Johnbrick123/sp500-data/releases/tag/data) 的 prices.parquet 和核过日期的 Zacks 引文数组，每项有 ticker、date、estimate 与 actual，后两项各含 day、url、quote、value（原始精度的字符串）。日期用 YYYY-MM-DD，缺数据可省略相应引文。命令参数见 `python -m stockinsight <命令> --help`。两种导入均保留真实收件时点。人工处理实际任务后用 `mark-assisted <任务 ID>` 标记协助，单列相关简报。

用 `python -m stockinsight observe-study <job_id> --until <含时区的到期时刻>` 为已完成计算启动至多一年的静默验证。研究页显示进度、未决材料与失效条件，在原案可停用。择时验证需要 history 依赖，若触发则按需下载校验过的完整公开行情档案，丢弃无关行。

## 采集与断档

在 Monitor 或 Watchlist 的「关注偏好」填写地区、主题、重点风险与简报间隔，也可由主助手调用 `update_focus` 局部更新。例如 `{"changes":{"regions":["美国","中国"],"topics":["半导体"],"risks":["出口管制"],"digest_interval_minutes":120}}`。留空的间隔沿用服务配置。已接受的 Watchlist 成员独立参与选源。到 Status 查看匹配依据，再看最近成功时间、未配置的来源和断档窗口。主助手可用 `monitor_health` 读取同一结果。

按范围启用的免费源包括 Nasdaq 停复牌、Fed/BLS/BEA、CNBC 与 BBC World/Technology。已解析 CIK 的 SEC submissions 与全市场 Latest Filings 在美东工作日 06:00 至 22:15 每分钟检查一次，其余时段每 10 分钟检查。请求 gzip，个股原件无变化时跳过重复解析。SEC 联系邮箱只用于发给 SEC 的 User-Agent，缺失时列入缺口。Nasdaq 每分钟至多一次停牌请求，跨日恢复时交替取当前及历史日期。[SEC 受理窗口](https://www.sec.gov/submit-filings) · [SEC 数据接口](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [Nasdaq 停牌源](https://www.nasdaqtrader.com/Trader.aspx?cid=ps21&id=TradeHaltRSS)

美股范围内每 5 分钟检查白宫[签署和声明](https://www.whitehouse.gov/briefings-statements/feed/)与[总统行动](https://www.whitehouse.gov/presidential-actions/feed/)，每 10 分钟检查[政策说明](https://www.whitehouse.gov/fact-sheets/feed/)。按 RSS 发布时间存档，条件请求沿用 ETag 与 Last-Modified。白宫连接使用 certifi 的公共 CA 库，正常校验证书链与主机名。

有 SEC 联系配置时，对自选的最近定期申报补取 [Company Facts](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)，每次只取一个发行人，相邻两次完成后至少间隔 12 秒，只在申报变化或失败重试时查询。上限 25 MB，发送 CIK 和原有 SEC 联系信息。原始内容按收到的编码保存。设置 `STOCKINSIGHT_ISSUER_FACTS=0` 可停用。外企封面有歧义时先核对已存原件。只有明确写明 ADS、交易所和代码的段落，才可用 `python -m stockinsight confirm-depositary --accession <申报号> --ticker <代码> --quote <原文>` 在本机补证。

个股经营问题从已留存的同一份材料复算，不再访问 SEC。`STOCKINSIGHT_OPERATING_REVIEW=0` 可单独关闭新财报的空闲复核。手动复核保留，重复打开同一份报表会复用原任务。

启用 history 依赖且有可识别的美国上市标的时，美东交易日次日 05:15 起按日期读取 [MarketParquet](https://marketparquet.com/documentation) 免登录日线样本。每次取相邻两个交易日的股票和 ETF 数据，只允许官方接口及其指定的存储路径。失败会延迟重查，不会开通订阅或逐个发送标的。用 `STOCKINSIGHT_DAILY_PRICES=0` 关闭。Status 中 `us_session_prices` 记录本机取得时间及收盘水位。空缺和稀疏样本在成功取回文件后依次间隔 90 分钟、4 小时、9 小时补查，遇到下一次正常更新即取新交易日。计数保存在检查记录中，重启不会重置。

已设置 SEC 联系信息时，ETF 每天核对一次[基金类别目录](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)。系列申报按公开编号约每 12 小时检查，非 N-PORT 单一代码信托按 CIK 约每 20 分钟检查。仅在需要时下载申报原件。设 `STOCKINSIGHT_FUND_REPORTS=0` 可关闭。

从已收录的 SEC 8-K 确认未来拆股时，先核实交易生效日和拆分比例，使用 `python -m stockinsight confirm-split --help` 查看登记参数。按相同申报的原句填入比例与生效说明，不能使用登记日代替。加 `--reviewed-text` 可完全离线核对，从标准输入按 UTF-8 读取，首行为索引指向的原件网址，随后提供已审阅的页面文本（含表格类型、十位 CIK 和交易代码）。更正时先用 `withdraw-split` 注明原申报号与撤回理由。Status 的拆并股核对保留实际结果和资料缺口。

美国宏观另用 [纽约联储日程](https://www.newyorkfed.org/research/calendars) 和 [BLS 公共数据接口](https://www.bls.gov/developers/api_FAQs.htm) 交叉观察三组指标。无需申请密钥，滚动 24 小时最多发出 18 次组合查询。日程、公告与可修订的序列分开看。Status 的「自然事件验证」会列出统计期、数据首次出现、回执和中断。

| 配置 | 用途与默认 |
| --- | --- |
| `APCA_API_KEY_ID`、`APCA_API_SECRET_KEY` | 用户自己的免费 Alpaca 账号凭据。30 秒轮询全市场新闻，分页回查。60 秒批量获取已识别 USD 自选标的的 IEX 最近成交。IEX 的成交只覆盖该交易所。 |
| `STOCKINSIGHT_NEWS_DELAY_SECONDS` | 可选 Alpaca 新闻授权延迟。留空时先请求当前窗口，403 后尝试延迟 901 秒，成功则保存该延迟。账户权限升级后可设 0 重新探测。 |
| `FINNHUB_API_KEY` | 可选免费账号 key。60 秒查询全市场 general news，120 秒检查并购新闻和已识别的 USD 个股，使用日期窗口回补。general 和 merger 的历史完整性无法确认时记缺口。Finnhub 请求全局至少间隔 1.1 秒。 |
| `STOCKINSIGHT_SEC_CONTACT` | 用于 SEC 数据请求的联系邮箱。 |
| `STOCKINSIGHT_DIGEST_INTERVAL_MINUTES` | T2 简报周期，1–10080 分钟，按 UTC 固定边界合并，优先于每日时刻。偏好及两项配置均留空时每天美东 09:00，有内容才交付。 |
| `STOCKINSIGHT_DIGEST_TIMES` | 可选美东每日时刻，例如 `08:30,16:15`，随夏令时切换。已定时的报告保留其到期时刻。 |
| `STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR` | 公共普通批次每小时领取额度，0–12，默认 12。设 0 暂停普通分诊，继续采集，Fast 与研究有独立额度。 |
| `STOCKINSIGHT_WATCHLIST_FILE`、`STOCKINSIGHT_WATCHLIST_NAME` | 可选本地证券 CSV 与名单标识。 |
| `STOCKINSIGHT_IBKR_WATCHLIST_IDS`、`STOCKINSIGHT_IBKR_CA_FILE` | 可选本地 Client Portal 只读名单选择及 CA。 |

Alpaca 的时间窗和页 token 与当页证据同事务提交，重复页面去重。可通过 Monitor 健康接口检查 watermark、provider_delay、replaying 与历史缺口，再比对事件 published_at 与 received_at。可回查来源补抓停机窗口，来源失败采用退避。三次连续失败后，Main inbox 会收到健康告警。[Alpaca 新闻参数与权限](https://docs.alpaca.markets/us/reference/news-3) · [IEX 成交](https://docs.alpaca.markets/us/reference/stocklatesttrades-1) · [Finnhub Market News / Company News](https://finnhub.io/docs/api)

全市场 EDGAR Latest Filings 按上述 SEC 时段和联系配置，分别取 8-K、Form 4、Schedule 13D 的最新一页。8-K 与个股 submissions 按 accession 归并。Form 4 按申报号合并角色，唯一 Issuer 的 CIK、索引路径和已解析名单三者相符才进 Batch，其余归档。Federal Register 每 10 分钟查 BIS 与 USTR 的已刊文件，保留出版日。BLS 与 BEA 继续接收官方 iCalendar。每六小时对照 [美联储会议日程](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm) 与货币政策新闻，按声明原链接核查。自选 8-K 的两路差异可在 Status 的「自然事件验证」查看。公司 IR 独家新闻仍有缺口。[SEC Latest Filings](https://www.sec.gov/about/rss-feeds) · [Federal Register API](https://www.federalregister.gov/developers/documentation/api/v1)

| 跨市场订阅 | 采集与覆盖 |
| --- | --- |
| 国家统计局「最新发布」 | 每 15 分钟使用条件请求，未变更时使用 304。中文 RSS 含正文，单次上限 8 MB。按北京时间解释发布时刻。覆盖内地经济数据，产业政策与 A 股发行人另列缺口。[国家统计局订阅](https://www.stats.gov.cn/wzgl/rss/) |
| 欧洲央行新闻 RSS | 每 10 分钟采集新闻稿、讲话和访谈，保留源提供的时区。用于欧元区和全球宏观研判。[欧洲央行订阅目录](https://www.ecb.europa.eu/home/html/rss.en.html) |
| 香港金管局发布 API | 关注香港、中国或名单包含港股时，每 15 分钟取最近一页。日期保留到日，链接定位原公告。三项跨市场来源进入 Batch，超时保留未研判状态。[金管局接口](https://apidocs.hkma.gov.hk/documentation/press-releases/) |

## 检查运行与送达

在同一账号和工作区运行 `python -m stockinsight health` 可独立检查数据库、采集调度、来源和助手活动。退出码 0 表示当前未见异常，2 表示有缺口，1 表示未能检查。Status 的「后台运行检查」区分快速采集、分流和回调推送（150 秒）、常规采集（5 分钟）及前瞻行情核对（15 分钟）。按最近成功检查计时，空队列也可通过。循环异常会独立重连，未完成的检查不会刷新成功时间。

Status、`/api/v1/monitor/health` 和 MCP `monitor_health` 提供相同的分流与交付汇总。先看最近 24 小时收件中初始化、归档和进入 Fast / Batch 的各有多少。首次采集时最近两分钟的新事件照常分流。若一开始就失败，恢复后还会补查首次失败以来有明确时间的发布。Batch 默认聚合五分钟。检查时间逾期超过采集租约时长（150 秒）时，检查调度与积压。

跨工作区切换时，等新工作区完成首次采集，再运行 `python -m stockinsight recover-gap --since <旧工作区最后核实的检查时间>`。时间须带时区，且在新工作区首次检查之前的 14 天内。仅从初始化时保留的原件中补查可归属的硬事件。重复执行不会重复入队。

1. **无领取记录**时看 Worker 最近轮询、待领、额度和过期数。只有初始化与归档时不产生任务，空轮询仍记时。若连轮询都没有，检查凭据、助手端定时任务和实际工具列表。
2. **未见报告**时先看[推送核对](http://127.0.0.1:8765/status#delivery)，再看待汇入简报的时间和[主聊天待确认](http://127.0.0.1:8765/status?pending_only=1#inbox)。回调接受只证明平台响应成功。取全表示已为助手返回每条摘要，不代表助手已理解或展示。
3. **核实送达**时打开对应报告的「登记回执」，对照报告 ID 或标题，分别确认主聊天、手机锁屏。未收到或需补充依据时填写表格。未核实就保留待确认。登记时间可能晚于实际显示。[时效统计](ARCHITECTURE.md#送达和时效)只计主聊天观察。调整简报周期不会改变 T1 30 分钟、T2 2 小时的统计门槛。

**抽查时先划定可核实的收件窗口。** 旧版抽查的 8 个事件只有 4 个落在窗口内，无法估计整月召回率。历史补收和发布预告不能算及时获知。窗口内曾出现两家公司先披露的一方反而后收到、延后转载又遇额度用尽、平台接受但缺主聊天观察等情况。还要检查首报内容是否够用，例如美联储决议在缺少 Worker 的回放中仅有标题，缺关键利率数字。

### Windows 托盘

托盘每分钟独立检查。优先提示创建已满 90 秒且不超过 30 分钟、Main 未取正文且没有主聊天观察的有效 T1 分析报告。一般故障需连续观测 15 分钟，采集故障按来源计时。调度或循环超时立即提示，连接或状态读取失败连续两次提示。同类故障未恢复不重复，恢复后再报至少间隔 6 小时。已知局部缺口仍保留 `health` 的 `feeds` 标记和退出码，托盘只显示覆盖受限，其他故障单独提示。

工作区的 `tray-notifications.json` 只保存类别、提醒时刻及重要报告序号。通知由仓库虚拟环境中的 PyWinRT 独立进程发送。Windows「系统 → 通知」中查看 Stock Insight 的横幅和通知中心开关。按 Win + N 查看留存，点击通知打开当前端口的 `/status`。勿扰模式、系统设置、休眠与关机会影响提示。发送异常时托盘悬停显示提示，不回退到 Python 气泡。

### 手动测量 BLS 发布延迟

仅在需要对照新闻稿与时间序列时，从命令行采样。每次并发请求一次官方公告和一次 V2 批量序列，另占 API 配额。与常驻 V1 采集分开，不写工作区数据库。把下例月份换成目标统计月，`empsit` 可替换 `cpi`。

```sh
python -m stockinsight.bls_observe cpi 2026-12 --output .stockinsight/bls-observation
python -m stockinsight.bls_observe cpi 2026-12 --summarize .stockinsight/bls-observation
```

在预计发布前一分钟和发布后约 1、5、15、30 分钟分别采样。第二条离线汇总，窗口从最后一次只见上期的请求开始，到本期首次收件结束。403、限流及解析失败不算见到旧值。保留成功取得的原始响应以核对修订。

`api_minus_page_seconds` 给出序列相对公告的首见时间差范围。下界为序列最后一次见旧值的请求时刻减公告首见收件时刻，上界为序列首见收件时刻减公告最后一次见旧值的请求时刻。缺端点时只保留可计算的界，其余为 `null`。上界小于零说明序列先出现，下界大于零说明公告先出现，其余情况无法定序。

## 助手连接

已配置官方私有隧道的 Windows 工作区可在原用户下运行 `python -m ops.windows.dot <原 dot-tunnel.dpapi 路径>` 一次，重启托盘。在 Status 核对私有连接，随后在助手里刷新工具并核对事件订阅。迁移不覆盖不同的连接，不复制旧回调。当前 Windows 客户端须与 `ops/windows/dot.py` 固定的官方版本及校验值一致。隧道仅供普通 MCP 使用，私有组合权限保持隔离。连接记录按本机探测时间分段，检查连续超过 150 秒未更新会标为过期。每类订阅分别显示最晚有效期和上次实际续订。

标准入口为 `POST /mcp`。使用 Bearer 或 `X-StockInsight-Key`。初始化 Main 研究凭据用 `python -m stockinsight key mcp`，组合另初始化 `key portfolio`。设置不同的 `STOCKINSIGHT_WORKER_KEY` 后，后台连接使用 Worker key，Main 使用原 MCP key。未设置时同一连接可按任务分工。组合连接在基础凭据外另传 `X-StockInsight-Portfolio-Key`，单独配置 Worker 不会授予组合访问。

### Main 收件与复核

1. 定时调用 `list_reports`，首次从 `after="0"` 开始，可选订阅 `alert.qualified`。两路按 `alert_id` 去重，跳过已处理或 `main_observed` 的报告。按序调用 `get_alert(alert_id, view="brief")`，每成功处理一份才保存该项 `cursor`。列表每页最多 50 份，整页处理完再用 `next_cursor` 继续。简报与补报每页最多 25 项，有 `next_offset` 时用原报告 ID 调用 `read_report_page(ident, offset, view="brief")`，读完再汇总。若已保存全部前页，可按 `resume_offset` 接续。
2. 按当次返回的 `delivery_rule` 合并各页，短讯只展示【快讯】或【投资早报】的 `notification` 和可选的「详情」链接。编号留给查询、去重和回执。旧工具省略 `view` 也会带上同版规则和短讯。遇到 `requires_full` 先读同版全文，短讯为空时按同版事实提炼，保留未落实和不确定性。完整依据用单条或成员的报告 ID 调用 `get_alert(alert_id, view="full")`（默认）。仅在工具参数等变更或仍使用旧说明时刷新助手工具，已有主聊天可在 Status → 助手连接 → 主聊天短讯复制说明，沿用当前订阅和周期。
3. 按原网址用 `find_news_reports(url)` 查最近 25 个已研判版本，含静默项。仅在用户指定时，用 `request_news_review(report_id, request_key)` 复核一份全由新闻组成的原始分析。简报须选其中的原始报告，混合结论及复核结果不能再提交。重试用同一键，完成后用返回的 `report_id` 调用 `get_alert`。持续观察须另行确认。

### Worker 领取与唤醒

在助手平台开启独立静默任务。可从每五分钟拉取一次开始，按平台额度调整。定时或被唤醒时依次调用 `claim_task`、`task_context`、`submit_task`，空领取即停。按任务上下文的 JSON Schema 提交，校验失败可在有效租约内修正。无法继续时用 `fail_task` 释放，15 秒后可重领。相同结果幂等，过期令牌不能写入。

公共队列按下表顺序领取。每个任务至多领取三次，重试占用同一队列的滚动小时额度。租约不会超过任务截止时间。

| 队列 | 每小时领取上限 | 单次最长租约 | 入队后有效期 |
| --- | --- | --- | --- |
| Fast | 60 | 180 秒 | 15 分钟。90 秒仍未完成时可按来源规则先报原件 |
| Research | 12 | 15 分钟 | 研究委托 7 天，单次新闻复核 1 小时 |
| Batch | 默认 12，可设 0–12 | 180 秒 | 普通研判 2 小时，断档批次 10 分钟，过期补查 30 分钟，前瞻取证按观察窗口 |

Worker 可订阅 `agent.requested` 和 `research.requested`。Fast / Batch 分队列合并唤醒。首次唤醒已获平台接受但仍未领取，分别等待 60 / 300 秒后至多补一次。研究委托先发 `research.requested`，5 分钟未领取时可追加合并唤醒。单次新闻复核种类为 `triage`，直接进入 `agent.requested` 唤醒检查。失败释放、租约超时和额度恢复沿用原任务。

### 连接选项

- Main 和 Worker 都应保留定时拉取，订阅须在 `refreshBefore` 前续约。重连时已被平台接受或已有主聊天观察的报告不会重新推送，漏项用收件箱补查。
- **可选回调** 用 `STOCKINSIGHT_CALLBACK_HOSTS` 指定逗号分隔的精确域名或显式 `*.example.org` 后缀。默认兼容已有 ChatGPT/OpenAI 订阅。自定义名单会替换默认值。接收器需支持 challenge 和签名消息。没有兼容回调的助手可持续使用 MCP pull。无人值守定时、静默会话及手机提醒取决于各平台账号的实际能力。
- 本地 stdio 可运行 `python -m stockinsight.desktop_mcp serve`，用 `STOCKINSIGHT_DATA_DIR`、`STOCKINSIGHT_DESK_PORT` 指向同一服务。独立 Worker 加 `--worker`，服务和桥均须配置同一个 `STOCKINSIGHT_WORKER_KEY`，缺失时拒绝连接。OpenAI Secure MCP Tunnel 可在 `MCP_EXTRA_HEADERS` 与 `MCP_DISCOVERY_EXTRA_HEADERS` 注入 `X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH`，该值仅配置在隧道客户端。

## 按研究任务取外部材料

1. 领取 `kind=research` 后用 `plan_research(task_id, lease, plan)` 固定方法，再读 `task_context` 取得当前结果格式。按 `required_plan` 和 `required_inputs` 复用指定方法。限定材料的任务只读指定段落。用 `list_evidence` 和 `read_evidence` 核对原件，需要复算时用 `compare_financials` 或 `run_study`，保留回执。空证据可按任务格式提交 `reason` 与 `next_check`。
2. 允许外取时，凭 `task_id` 和 `lease` 调用 `list_research_tools`，可按 `query` 本地筛选，每页至多 6 项。`next_after` 用作下一页的 `after`。选定 `provider` 后调用 `describe_research_tool` 查看本期参数。向 `capture_public` 传同一租约、`provider` 和符合该 Schema 的 `arguments` 对象。单引用工具也接受原有的 `reference`，旧版 SEC 别名继续可用。
3. 新收材料晚于截止时，Main 可用 `request_followup` 续案。若任务含 `allow_advance=true`，Worker 也可等材料到齐后用 `submit_task` 提交一次 `{"advance":"captured_evidence"}`。原任务结束，按返回的 `evidence_job` 核对下一轮领取。操作重试不会多开任务。已返回定期申报专属续期时沿用该续期。

| 能力 | 配置与覆盖 |
| --- | --- |
| `sec_filing`、`sec_quarterly` | 沿用仅发送给 SEC 的 `STOCKINSIGHT_SEC_CONTACT`，用于公平访问联系，无需注册。原件限近期 submissions 中有接受时刻、能确认 CIK 与表单的 10-Q/10-K，单件上限 25 MB。季度指标仅覆盖合并 USD 的收入与营业利润。 [SEC 接口与使用条件](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) |
| `crossref_work` | 匿名查询问题中明确出现的 DOI。多个 DOI 时选其中一个。只发送标识，论文出版日期保留原精度，当前元数据版本以本地收到时刻开始可用。 [Crossref 免费池与限额](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/) |
| `crossref_search` | 例 `{"topic":"insider trading","focus":"replication","from_year":2000,"to_year":2025}`。匿名返回最多 5 条书目线索。出版窗口止于 cutoff 当日，日期精度不足以确定在窗口内的结果略过。Main 可在 `ask_research` 或 `request_followup` 显式传 `public_keywords`，为本期添加最多 8 个可发给 Crossref 的短语。可用主题见单工具 Schema。[Crossref 查询与筛选](https://www.crossref.org/documentation/retrieve-metadata/rest-api/tips-for-using-the-crossref-rest-api/) |
| `sec_disclosures` | 沿用 SEC 联系配置。按 `form`、`start_date`、`end_date` 查询最多 31 个 UTC 受理日，含修订。返回最近 20 件及命中总数。Form 4 可传 `ownership_position: 1` 取第一件 XML。8-K 可传窗口中列出的 `accession` 查看附件目录，再用同一 accession 和 `exhibit`（如 `EX-99.2`）取 8 MB 以内的 HTML 正文。较早的索引分片、缺受理时间的申报、纸本及图像内容仍有缺口。[SEC submissions API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) |

公共采集每个提供方同时保留一个请求序列，两次启动至少间隔 2 秒。进程中断后占用最长保留 120 秒。上游 429 或 503 按 `Retry-After` 退避，缺失时等 60 秒。`status=gap` 返回覆盖、配置、网络或配额原因，有 `retry_at` 时在该时刻后重试。所选原件读取失败时，`selection_index` 保留已核实的申报索引，`filing_directory` 保留已核实的附件目录。其他提供方和既有证据可继续使用。

## 私有组合

组合透视优先复用覆盖所选交易日的本地行情归档，缺少归档时按日期下载公开美股日线。设 `refresh:false` 只读缓存，设 `true` 主动刷新。行情获取失败时可继续查看缺口及完成产业链研究。只有组合连接能够领取 `portfolio_claim_task`。

明确授权后才能导入真实持仓。Wealthfolio 只读导入需在新建或已停用的运行环境执行 `uv sync --locked --inexact --extra fiscal`，保留其他已装组件。设置 `WEALTHFOLIO_MCP_URL` 和服务所需的 `WEALTHFOLIO_TOKEN`。用 `python -m stockinsight portfolio wealthfolio --help` 查看参数。指定已核实的报价源和调整口径，连接指向 HTTPS 或本机回环服务。

## Cloudflare Tunnel 与 Access

使用独立 MCP 子域名。先创建命名隧道和 Access self-hosted application，应用覆盖整个子域名，Service Auth 策略只包含为该助手签发的服务令牌。浏览器工作台可通过 SSH 转发访问。需要额外的工作台子域名时，为其启用用户身份 Access 策略，并设置 `STOCKINSIGHT_WEB_ORIGIN=https://desk.example.org`。

手机详情需要上述独立工作台入口指向同一工作区，保留工作台 Host、浏览器身份验证和源站登录。先用手机验证未登录无法读取报告，再以 `research` 登录，核对 `/monitor?report=…` 打开指定版本及其证据。MCP 专用隧道不能承载页面。缺少跨设备地址时 `detail_url` 为空，在本机 Monitor 查阅。地址中不填路径、查询参数或凭据。

本机管理的隧道可使用以下 ingress，然后运行 `cloudflared tunnel ingress validate`、`cloudflared tunnel route dns <UUID> mcp.example.org`，将 cloudflared 作为系统服务运行。[Tunnel 路由](https://developers.cloudflare.com/tunnel/concepts/routing/) · [Access 服务令牌](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)

```yaml
tunnel: <UUID>
credentials-file: /etc/cloudflared/<UUID>.json
ingress:
  - hostname: mcp.example.org
    path: ^/mcp$
    service: http://127.0.0.1:8765
    originRequest:
      httpHostHeader: 127.0.0.1:8765
  - service: http_status:404
```

在助手连接或可信代理上配置 `CF-Access-Client-Id`、`CF-Access-Client-Secret` 与 Stock Insight 的角色凭据，工具发现和调用都要携带。只提供 OAuth 的客户端需要能处理该客户端 OAuth 并向源站注入相应凭据的可信 MCP 网关。用实际客户端分别检查缺少 Access 令牌时被边缘拦截、仅有 Access 令牌时源站拒绝、两层凭据齐备时 `tools/list` 返回对应角色。远端订阅、主聊天显示和手机锁屏回执分别核对。

## 备份和恢复

```sh
python -m stockinsight --data-dir /var/lib/stockinsight/v1 backup /mnt/stockinsight-backup/manual-01
python -m stockinsight restore /mnt/stockinsight-backup/manual-01 /var/lib/stockinsight/restored-01
```

目标使用新目录。备份从 SQLite 一致性快照枚举文档和私有组合文件，逐一校验哈希并生成清单。恢复时再次校验。备份副本重置订阅和租约，停用旧提醒，保留原研究与报告。原工作区可继续运行。切换使用恢复库时，先停止原实例，再修改服务数据目录。重新配置服务凭据、订阅和回调，检查采集断档及未完成任务。

Status 支持创建本机备份和恢复副本。服务器定时备份另需挂载服务账号可写的 `/mnt/stockinsight-backup`，再启用 `stockinsight-backup.timer`。定时器每天 UTC 03:30 运行，漏过的执行在重新启动后补一次。

### 开发检查点

用目标工作区的解释器执行 `python -B -m stockinsight checkpoint`，写入同级的 `<工作区名>-checkpoints`，例如 `v1-checkpoints`。验证后仅轮换自动生成的快照，保留最近三份。手动备份与指定恢复点不参与轮换。Windows [开发入口](#开发与测试)默认指向隔离工作区。
