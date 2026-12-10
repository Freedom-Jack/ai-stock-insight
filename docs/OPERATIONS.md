# 运行与恢复

## 本机与 Linux 服务

从检出目录用 `python -m stockinsight --data-dir DIR serve --port 8765` 启动。默认监听 IPv4 loopback，每个工作区只允许运行一个调度器；终止前台进程即可释放锁。Windows 的 `Start-StockInsight.cmd` 调用仓库虚拟环境中的同一入口。

Linux 部署使用专用的非 root `stockinsight` 账号。在 `/opt/stockinsight` 检出仓库并运行 `uv sync --locked`；将 [systemd 单元](../ops/server_single_node/) 安装到 `/etc/systemd/system/`。按需把 `desk.env.example` 复制到 `/etc/stockinsight/desk.env`，仅允许管理员读取。执行 `systemctl daemon-reload` 和 `systemctl enable --now stockinsight.service`。运行数据位于 `/var/lib/stockinsight/v1`。状态可用 `systemctl status stockinsight`、`journalctl -u stockinsight` 及工作台 Status 查看。

服务默认在用户专有目录生成浏览器凭据。用相同的服务账号、环境及 `--data-dir` 执行 `key web`、`key mcp` 或 `key portfolio`，在私有终端查看相应凭据。也可用 `STOCKINSIGHT_WEB_PASSWORD`、`STOCKINSIGHT_MCP_KEY`、`STOCKINSIGHT_PORTFOLIO_KEY` 独立提供。Linux 凭据目录和文件仅限当前服务用户，Windows 使用 NTFS 访问控制。

## 采集与断档

无密钥可使用 Nasdaq 停复牌、Fed/BLS/BEA、CNBC 与 BBC World/Technology。新闻源并行保留，任一来源故障时其余来源继续采集。个股每 60 秒检查已解析 CIK 的 SEC submissions，最近申报覆盖停机数小时的窗口。SEC 联系邮箱用于公开数据 User-Agent，无需注册。Nasdaq 每分钟至多一次请求，跨日恢复时交替取当前及历史日期。间隔都是调度目标，发布延迟、上游配额、名单规模和网络会影响实际时效。[SEC 数据接口](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [Nasdaq 停牌源](https://www.nasdaqtrader.com/Trader.aspx?cid=ps21&id=TradeHaltRSS)

| 配置 | 用途与默认 |
| --- | --- |
| `APCA_API_KEY_ID`、`APCA_API_SECRET_KEY` | 用户自己的免费 Alpaca 账号凭据。30 秒轮询全市场新闻，分页回查；60 秒批量获取已识别 USD 自选标的的 IEX 最近成交。IEX 的成交只覆盖该交易所。 |
| `STOCKINSIGHT_NEWS_DELAY_SECONDS` | 可选 Alpaca 新闻授权延迟。留空时先请求当前窗口，403 后尝试延迟 901 秒，成功则保存该延迟。账户权限升级后可设 0 重新探测。 |
| `FINNHUB_API_KEY` | 可选免费账号 key。60 秒查询全市场 general news，120 秒检查并购新闻和已识别的 USD 个股，使用日期窗口回补。general 和 merger 的历史完整性无法确认时记缺口。Finnhub 请求全局至少间隔 1.1 秒。 |
| `STOCKINSIGHT_SEC_CONTACT` | 用于 SEC 数据请求的联系邮箱。 |
| `STOCKINSIGHT_DIGEST_INTERVAL_MINUTES` | T2 简报周期，1–10080 分钟，按 UTC 固定边界合并，优先于每日时刻。两项均留空时每 60 分钟，有内容才交付。 |
| `STOCKINSIGHT_DIGEST_TIMES` | 可选美东每日时刻，例如 `08:30,16:15`，随夏令时切换。已定时的报告保留其到期时刻。 |
| `STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR` | 公共普通批次每小时领取额度，0–12，默认 12。设 0 暂停普通分诊，继续采集，Fast 与研究有独立额度。 |
| `STOCKINSIGHT_WATCHLIST_FILE`、`STOCKINSIGHT_WATCHLIST_NAME` | 可选本地证券 CSV 与名单标识。 |
| `STOCKINSIGHT_IBKR_WATCHLIST_IDS`、`STOCKINSIGHT_IBKR_CA_FILE` | 可选本地 Client Portal 只读名单选择及 CA。 |

Alpaca 的时间窗和页 token 与当页证据同事务提交，重复页面去重。可通过 Monitor 健康接口检查 watermark、provider_delay、replaying 与历史缺口，再比对事件 published_at 与 received_at。可回查来源补抓停机窗口，来源失败采用退避。三次连续失败后，Main inbox 会收到健康告警。[Alpaca 新闻参数与权限](https://docs.alpaca.markets/us/reference/news-3) · [IEX 成交](https://docs.alpaca.markets/us/reference/stocklatesttrades-1) · [Finnhub Market News / Company News](https://finnhub.io/docs/api)

全市场 EDGAR Latest Filings 用同一 SEC 联系配置，每分钟按 8-K、Form 4、Schedule 13D 读取最新一页。8-K 与个股 submissions 按 accession 归并；未确定发行人敞口的全市场 Form 4 归档。最新页未覆盖上次轮询会记录缺口。Federal Register 每 10 分钟查 BIS 与 USTR 的最新已刊文件，出版日不推算为分钟级时间。现有按 CIK 启用的发行人 RSS 保留原始公告覆盖，统一使用 RSS 适配器。FOMC 会议日历保留官方 HTML 及完整性检查，格式失配会显示覆盖故障。[SEC Latest Filings 与 RSS](https://www.sec.gov/about/secrss.shtml) · [Federal Register API](https://www.federalregister.gov/developers/documentation/api/v1)

Status、`/api/v1/monitor/health` 和 MCP `monitor_health` 提供分段延迟。先看各段样本数，再查看公开到收件、收件到首次领取及完成研判、研判到回调接受或观察的耗时。原件降级数、缺回执和已确认超时分别计数。纯拉取交付需要主助手观察回执才能计入已证实交付。

组合透视默认优先复用覆盖所选交易日的本地行情归档，缺少归档时按日期下载公开美股日线。设 `refresh:false` 只读缓存，设 `true` 主动刷新。行情获取失败时可继续查看缺口及完成产业链研究。只有组合连接能够领取 `portfolio_claim_task`。Wealthfolio 只读导入另需 `uv sync --locked --extra fiscal` 和显式配置的上游地址。

## 助手连接

标准入口为 `POST /mcp`。使用 Bearer 或 `X-StockInsight-Key`。初始化 Main 研究凭据用 `python -m stockinsight key mcp`，组合另初始化 `key portfolio`。设置不同的 `STOCKINSIGHT_WORKER_KEY` 后，后台连接使用 Worker key，Main 使用原 MCP key。未设置时同一连接可按任务分工。组合连接在基础凭据外另传 `X-StockInsight-Portfolio-Key`，单独配置 Worker 不会授予组合访问。

- **Main** 订阅 `alert.qualified`，以 `get_alert(alert_id)` 读取并交付。纯拉取客户端保存 `list_reports(after="0")` 返回的 next_cursor，在实际处理后推进。digest 和 catch_up 均含成员分析及报告引用。每页最多 25 项，有 next_offset 时用 read_report_page 继续读取。
- **Worker** 在平台侧开启独立的静默任务。被唤醒或定时启动后依次调用 `claim_task`、`task_context`、`submit_task`，失败调用 `fail_task`。空领取即停止。任务上下文自带结果 JSON Schema。重复提交同一结果幂等；过期令牌不能写入。可接收事件的平台订阅 `agent.requested`，需要深研时再订阅 `research.requested`。快任务期限 90 秒，普通租约最长 180 秒，至多尝试三次。长时间无 Worker 时，硬事件按来源事实降级交付。
- 两种唤醒共用上述领取循环。领取 research 后用 `plan_research(task_id, lease, plan)` 固定方法，再凭同一令牌读取段落、复算并提交。空证据可直接提交 reason 与 next_check。研究租约最长 15 分钟，每小时最多领取 12 次，新委托最长等待 7 天。升级前已完成的结论显示为历史未分级，进行中的旧客户端需重新领取。
- **可选回调** 用 `STOCKINSIGHT_CALLBACK_HOSTS` 指定逗号分隔的精确域名或显式 `*.example.org` 后缀。默认兼容已有 ChatGPT/OpenAI 订阅；自定义名单会替换默认值。接收器需支持 challenge 和签名消息。没有兼容回调的助手可持续使用 MCP pull。无人值守定时、静默会话及手机提醒取决于各平台账号的实际能力。
- 本地 stdio 可运行 `python -m stockinsight.desktop_mcp serve --personal`，用 `STOCKINSIGHT_DATA_DIR`、`STOCKINSIGHT_DESK_PORT` 指向同一服务。OpenAI Secure MCP Tunnel 可在 `MCP_EXTRA_HEADERS` 与 `MCP_DISCOVERY_EXTRA_HEADERS` 注入 `X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH`，该值仅配置在隧道客户端。

## Cloudflare Tunnel 与 Access

使用独立 MCP 子域名。先创建命名隧道和 Access self-hosted application，应用覆盖整个子域名，Service Auth 策略只包含为该助手签发的服务令牌。浏览器工作台可通过 SSH 转发访问。需要额外的工作台子域名时，为其启用用户身份 Access 策略，并设置 `STOCKINSIGHT_WEB_ORIGIN=https://desk.example.org`。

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

目标使用新目录。备份从 SQLite 一致性快照枚举文档和私有组合文件，逐一校验哈希并生成清单。恢复时再次校验；本机服务密钥与回调密钥须重新配置。原工作区可继续运行。切换使用恢复库时，先停止原实例，再修改服务数据目录。

Status 支持创建本机备份和恢复副本。服务器定时备份另需挂载服务账号可写的 `/mnt/stockinsight-backup`，再启用 `stockinsight-backup.timer`。定时器每天 UTC 03:30 运行，漏过的执行在重新启动后补一次。
