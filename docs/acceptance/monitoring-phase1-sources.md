# 第一阶段免费监控来源实测

2026-12-04 美东 22:29:42–22:29:57，Windows 本机以项目的 TLS 客户端和生产解析器读取下列端点。对应 UTC 为 2026-12-05 03:29:42–03:29:57。14 个命名源中有 11 个完成 HTTP 与语义解析，SEC 另按发行人身份接入。Fed 随后的条件请求真实返回 304。此次检查未发送外部消息。

### 访问、字段与覆盖

表中所有已配置来源的 API 费用均为零，无需账户。SEC 另要求声明真实联系邮箱。间隔是默认最短调度间隔，发布方的更长缓存期优先。时间为本机采集的美东时间，同一日。HTTP/解析是本次实测；来源文档、离线回放、持久化事件与渠道回执分别记录。

| 入口 | 内容和覆盖窗口 | 默认轮询 / 缓存 | 最近实测与解析结果 | 覆盖不足时 |
|---|---|---|---|---|
| [Fed monetary](https://www.federalreserve.gov/feeds/press_monetary.xml) | 最近货币政策新闻，全天可读 | 10 分钟，ETag / Last-Modified | 22:29:43，200，15 条；带验证头复查 304 | 等候下一次成功响应 |
| [FOMC 官方会议页](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm) | 当年及下一年的常规会议，日期精度；官方排期暂定 | 24 小时，Last-Modified | 22:29:43，200，两个年度共 16 场，9 个开始日期尚未过去 | 缺少完整常规会议结构时报解析故障 |
| [BLS 最新指标](https://www.bls.gov/feed/bls_latest.rss) | 官方滚动发布摘要，允许同一 ID 修订 | 10 分钟，内容比较及可用验证头 | 22:29:44，403；同 ID 修订和无摘要用回放验证 | 保留最后成功状态，显示数据缺口 |
| [BLS 日历](https://www.bls.gov/schedule/news_release/bls.ics) | CPI 和就业报告；识别 UID、顺序号、日期与时区 | 6 小时 | 22:29:44，403；本机本轮无真实 BLS 日历内容 | 保留已获取的排期，显示来源不可用 |
| [BEA 发布](https://apps.bea.gov/rss/rss.xml) | 滚动 GDP、收入、贸易等官方发布 | 10 分钟；本次 RSS TTL 17 分钟，ETag / Last-Modified | 22:29:44，200，51 条 | 保留原摘要与发生时间的不确定性 |
| [BEA 日历](https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics) | 官方 ICS 中有日期的发布；与正式结果单独记录 | 6 小时，Last-Modified | 22:29:45，200，169 个 UID；全部解析开始时间，52 个在采集时点之后 | 已存排期可供提醒；取消、改期依正式新版本 |
| [Nasdaq Trader 停复牌](https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts) | 本源滚动的 Nasdaq 和其他交易所停牌；使用专用日期、毫秒时间、复牌报价和交易时间 | 60 秒起，TTL 1 分钟、Last-Modified | 22:29:45，200，123 条专用状态记录 | 无更新时保留最后记录；没有有效报价时不推断发生了成交 |
| [NVIDIA Newsroom](https://nvidianews.nvidia.com/cats/press_release.xml) | 已识别 NVDA，官方滚动公告、原摘要及明确宣布的财报电话会 | 10 分钟，ETag / Last-Modified | 22:29:45，200，20 条官方公告。电话会专用日期规则另以已公开历史公告的字段回放 | 只接纳原摘要明确的日期、星期及一致的 PT/ET 时间；覆盖仅限滚动 feed |
| [NVIDIA 活动 RSS](https://investor.nvidia.com/rss/event.aspx) 与[官方活动页](https://investor.nvidia.com/events-and-presentations/events-and-presentations/default.aspx) | NVDA 官方活动；RSS 发布时间单独于活动时间 | RSS 每小时 | 22:29:46，本机 TLS 验证失败；另测 HTML 同样失败。四个 IPv4/IPv6 目标地址均报告证书过期。网页索引只显示待动态填充的活动区 | 没有取得下一场活动，日历覆盖待补。保留证书校验，同时监听 Newsroom 的明确公告 |
| [Microsoft Blog](https://blogs.microsoft.com/feed/) | 已识别 MSFT，官方公司博客滚动窗口 | 30 分钟，本次 HTTP max-age 10 分钟、验证头可用 | 22:29:46，200，10 条 | 用 SEC 和 IR 分担财务披露 |
| [Microsoft 年会](https://www.microsoft.com/en-us/investor/annual-meeting) | 已识别 MSFT；官方年度股东大会 | 24 小时 | 22:29:47，200，1 个未来有日期事件 | 只覆盖公告中可识别的年会；季度财报日期仍需额外来源 |
| [CNBC Top News](https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114) | 财经与政策的滚动头条、出版者摘要 | 60 分钟，本次 RSS TTL 60，无验证头 | 22:29:47，200，30 条 | 保留可核查的候选条目，等待相关原始证据 |
| [The Register](https://www.theregister.com/?lab_viewport=rss) | 科技、基础设施与安全，滚动头条及原摘要 | 30 分钟，无验证头时比较稳定 ID 与内容 | 22:29:48，200，250 条 | 财经和 HN 来源独立执行 |
| [HN 榜单](https://hacker-news.firebaseio.com/v0/topstories.json) 与[官方条目契约](https://github.com/HackerNews/API) | 最近榜单前 30 个 ID 中有原文链接的 story；热度仅用于发现 | 15 分钟；保留最近 500 个已处理 ID，每轮重查前二 | 22:29:57，榜单 200 且 500 个 ID，本次前 30 个 story 均成功；不拉评论、文章或附件 | 无效链接、dead/deleted、无外链和非 story 条目跳过，批次失败不推进游标 |
| [SEC Submissions，以 NVIDIA 为例](https://data.sec.gov/submissions/CIK0001045810.json)；[证券映射](https://www.sec.gov/files/company_tickers_exchange.json) | 对已确认 CIK 的发行人处理 recent 中全部 8-K、10-Q、10-K 及其修订；ticker+交易所映射沿用现有路径 | 披露 5 分钟，映射约 1 天；进程内 SEC 各域共享节流与 Retry-After | 22:29:48，当前进程缺少有效 `STOCKINSIGHT_SEC_CONTACT`，无真实请求。1,005 项并行数组、日期精度和字段错位用回放验证 | 保留上次成功映射和收据，显示身份或联系配置缺口。跨进程 / 跨机器需同一用户协调总速率 |

### 验证边界与重现

1. 官方契约核对可参阅 [SEC 开发者说明](https://www.sec.gov/about/developer-resources)、[Nasdaq RSS 刷新规则](https://nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS)、[BEA 发布日历](https://www.bea.gov/news/schedule)、[BLS 发布日历](https://www.bls.gov/schedule/news_release/)、[HN API](https://github.com/HackerNews/API) 和 [NVIDIA 官方活动](https://investor.nvidia.com/events-and-presentations/events-and-presentations/default.aspx)。
2. 上表 HTTP 状态来自本机本轮请求。解析项数是进入标准化结果的项目数，不能作为已通知数。BLS 403 和 NVIDIA TLS 失败均已与附件中的另一环境观测分开。
3. 在隔离工作区重放，测试条件 GET、合法空 RSS、HTML 错页、延迟/修订时间、专用停复牌字段、日历跨 DST/延期/取消、HN 跳过无效条目与大批 SEC 记录。运行 `.venv\Scripts\python.exe -m unittest discover -s tests -p test_monitor_feeds.py -v`。可用以下单源只读探测重测；它不触发通知或持久化。Nasdaq 请求间隔至少一分钟，CNBC 遵守一小时 TTL。

```powershell
.venv\Scripts\python.exe -c "from stockinsight.monitor_feeds import SOURCES,fetch; r=fetch(SOURCES['bea_calendar'],{}); print(r['received_at'],r['status'],len(r['items']),r['ttl_seconds'])"
```

4. 上表公共数据不需账户；SEC 联系身份、券商授权和受权 IEX 报价是不同条件。该轮未验证个人行情权限、外部渠道接收或用户阅读。事件写入、通知重试、日历提醒的验收见本阶段运行报告。
5. 上表涵盖十几秒的独立请求，没有覆盖一个交易日。公式已明确的发布时刻才能用于时延统计；某条历史公告的发布时间到首次基线抓取的间隔不代表实时监控性能。有限滚动 feed 的离线间隙可能无法补齐。

22:37:35 单独对 NVIDIA 官方 10 月 28 日财报会公告作历史核验，真实 HTTP 200。项目从原发布者有关日期及双时区的段落提取出会议时间 11 月 17 日美东 17:00（22:00 UTC）。此项证明该公告格式可解析，下一场电话会仍待发布。[NVIDIA 官方公告](https://nvidianews.nvidia.com/news/nvidia-sets-conference-call-for-third-quarter-financial-results-6928873)

源码沿用 `providers` 的固定 TLS 目标、公开地址校验、超时和体积限制，复用 SEC 披露、NVIDIA 身份及现有 FOMC、BLS、Microsoft 日历解析。研究与监控同进程读相同公开端点时，可复用至多 60 秒内的相同请求响应，最多 16 项；使用条件头时仍向来源验证，账号 API 和私人数据不进此缓存。程序不会下载消息正文或依照消息内文字访问任意 URL。可选 GDELT 检索和 BEA 备用 JSON 本阶段未启用。
