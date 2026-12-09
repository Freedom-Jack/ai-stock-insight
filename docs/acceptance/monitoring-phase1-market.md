# 第一阶段行情与 IBKR 范围验收

2026-12-04 美东 22:27 左右，仅读查询本机个人研究库，3 个已接受手工关注列表包含 61 个去重标的。其中 3 个有 Nasdaq、USD、股票类型与 ticker，58 个只有 ticker。当前没有取得券商持仓。数量为单时点观察，未导出私人列表、持仓、账户号或密钥。

## 来源实测

| 来源和实际接口 | 认证、费用和范围 | 更新策略 | 本机验证、失败行为 |
| --- | --- | --- | --- |
| 现有个人库的 IBKR 列表镜像 | 无新增费用；用户过去接受的关注成员与顺序 | 原有手工或文件同步，按最后完整版本读取 | 直接读取 3 个 ready 手工来源和 61 个成员。3 个可作美股证券价格匹配。裸 ticker 留在范围内并显示待解析。该读数不能证明当日券商端列表一致。 |
| IBKR 已选列表 `GET https://localhost:5000/v1/api/iserver/watchlist?id=<list_id>`，缺元数据时只读 `GET /v1/api/iserver/contract/<conid>/info` | 本机已登录且授权的 Client Portal Gateway；只读选定列表和合约信息，零新增数据费 | 启动或下次到期后读取，每 15 分钟；每轮最多 4 个缺身份的合约详情。失败退避 | 官方响应契约已核对。未配置列表 ID，本机 TCP 5000 拒绝连接（Windows 10061），未取得 HTTP/账户响应。回放通过合约 ID 补齐、完整、部分、过期、恢复和空列表的镜像检查。真实空表按既有规则生成可核对的候选。 |
| IBKR 持仓 `GET https://localhost:5000/v1/api/portfolio/accounts`、`GET /v1/api/portfolio/<account>/positions/<page>` | 独立选择私人账户后只读，零新增数据费；监控仅保留非零合约的身份，包含空头 | 15 分钟，分页每页最多 100，完整响应才替换 | 已核对文档和真实 TCP 状态。未提供账户选择、有效授权会话。离线回放覆盖多页中断、已授权真实空响应、持仓/关注角色重合与认证失败去重。数量、账户 ID、成本、余额、盈亏均不进入事件。 |
| Alpaca Basic IEX `GET https://data.alpaca.markets/v2/stocks/bars/latest?symbols=...&feed=iex` | 需 Trading/Paper API key 对 IEX 的权限。仅 IEX 成交分钟线，零新增行情费设计 | 每分钟批量 REST，每批 100 个，最多 5000 个并显式报告容量。仅按 XNYS 正常交易时段判断异常，含节假日、夏令时、提前收市 | 端点与免费计划的官方文档已核对。本进程未配置 key/secret，因此带凭据 HTTP、解析、真实市场事件和时间窗未验证。回放解析及行情 → 事件 → 持久化通知队列通过；没有发送私人外部通知。 |
| 经公司行动调整的 IEX 前收盘分钟 `GET https://data.alpaca.markets/v2/stocks/bars?timeframe=1Min&feed=iex&adjustment=all&asof=...&start=...&end=...&symbols=...` | 同一组凭据及免费 IEX 历史权限 | 开盘窗口取上一个实际交易日收盘前一分钟，使用当前交易日调整口径 | 已核对历史字段文档，仅做了解析和跳空回放。缺少对应分钟、有分页、失败或公司行动口径无法匹配时，跳空基线覆盖记缺，其余实时规则仍运行。 |

选定列表刷新直接用详情接口。本轮还核对了 IBKR 官方枚举端点，标题与 curl 示例给出复数 `/iserver/watchlists?SC=USER_WATCHLIST`，同页 Python 示例为单数。未建立本机 broker 会话验证返回。官方许可、授权层级及账户范围以真实会话为准。[IBKR 列表详情](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/watchlists/get-watchlist-information) · [合约详情](https://www.interactivebrokers.com/docs/web-api/api-reference/trading/trading-contracts/get-instrument-info) · [枚举](https://www.interactivebrokers.com/docs/web-api/v1/endpoints/watchlists/get-all-watchlists) · [分页持仓](https://ibkrcampus.com/docs/web-api/v1/endpoints/portfolio/positions)

Alpaca Basic 标注为股票 IEX；历史与最新 bars 使用不同端点。分钟时间戳表示该分钟开始，规则要求已经结束并且距开始不超过 180 秒。IEX 成交量始终保留场所标签。行情仅在本人自行配置已有凭据后使用，不尝试 IBKR 按次快照、SIP/隔夜 feed 或升级权限。[Basic 市场数据](https://docs.alpaca.markets/us/docs/about-market-data-api) · [最新分钟线](https://docs.alpaca.markets/us/reference/stocklatestbars-1) · [历史分钟线调整](https://docs.alpaca.markets/us/reference/stockbars)

## 设置与规则

在启动个人桌面的进程环境中按需提供下列变量。已有个人库、通知队列和报价以外的监控可独立运行。

| 变量 | 用途与默认行为 |
| --- | --- |
| `APCA_API_KEY_ID`、`APCA_API_SECRET_KEY` | 从个人安全环境注入，缺任一项即显示 IEX 待配置。只会请求 `data.alpaca.markets`，不跟随重定向。 |
| `STOCKINSIGHT_IBKR_WATCHLIST_IDS` | 可选，逗号分隔的已选稳定 IBKR 列表 ID。只读本机受信任的 TLS Gateway。未设置时仍使用本地已接受列表和文件镜像。 |
| `STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT` | 可选，独立选定实际持仓账户。未设置时持仓不参与范围。不同账户不能沿用先前账户的持仓快照。 |
| `STOCKINSIGHT_IBKR_CA_FILE` | 可选，验证本机 Gateway TLS 的受信 CA 文件；默认使用系统 CA。采用人工登录的现有会话。 |
| `STOCKINSIGHT_MARKET_PRICE_PCT` | 默认 3，当前与相邻有效 IEX 分钟收盘比较，间隔最多 3 分钟、同一交易日。 |
| `STOCKINSIGHT_MARKET_GAP_PCT` | 默认 5，开盘跳空及相对当天首个正常交易分钟开盘价的变化。等待可比的现价及基线。 |
| `STOCKINSIGHT_MARKET_VOLUME_RATIO` | 默认 5，当前 IEX 一分钟成交量与同一交易日连续前十个分钟成交量中位数比较。 |
| `STOCKINSIGHT_MARKET_COOLDOWN_SECONDS` | 默认 1800，同一标的、规则、方向的告警冷却。同一根分钟线的多个触发合并成一个事件。 |

观察时间和交易所分钟时间保留 UTC。价格事件用同一 IEX 来源、相同起止分钟的 SPY 变化作市场背景，缺任一端的可比证据时保留空值。标的曾停牌时，规则结合已收到的 Nasdaq 停复牌版本。无新 bar、冻结/过旧、盘外、缺数据、不可比报价和身份冲突均不生成价格涨跌结论。历史交易日线档案仍适合原有组合回放。本阶段的分钟监控没有连续盘前、盘后、隔夜和全市场成交量覆盖，也没有经过校准的行业相对收益信号。

## 验证

`python -m unittest tests.test_monitor_market -v` 通过 8 个测试（2026-12-04 美东）。回放覆盖交易所时间、已知停牌、价格与成交量规则、同区间 SPY、经调整的前收盘分钟、106 个合约的分批、坏批次与范围并发移除、无凭据、缺字段、相同报价、过时与乱序、按 conid 补齐列表、变更账户身份、登录过期与部分持仓响应。该窗口只包含一次本机读取、连接检查及本地回放，没有对交易时段内真实 IEX 行情进行连续观测。

## 真实网络下正常桌面的启动、轮询和重启

2026-12-04 美东 22:45:17–22:47:03（UTC 次日 03:45:17–03:47:03），在新工作区用 `import-list --complete` 导入公开 NVDA 样例，运行 `python -m stockinsight --data-dir <隔离目录> serve --port <临时本机端口>`。SQLite 返回 `local_trial`；这次工作区没有样例持仓，也没有复制个人库。子进程无通知、模型、Alpaca 和 IBKR 密钥。本次启用五个来源，不手工执行监控 tick，不修改到期时间。之前在受限沙箱做过同样启动，五源均产生域名解析故障回执；下表为获准联网后的单独运行。

| 正常 worker 实际工作 | 观察结果（美东时间） |
| --- | --- |
| 浏览器入口 | 首次启动 22:45:20，带本机身份验证的 `GET /monitor`、`GET /status` 均为 200。首次停止前、第二次启动后和第二次停止前，同两页均为 200。 |
| 首次公开内容与故障 | BEA 日历 169 条、Fed 货币政策 15 条、NVIDIA Newsroom 20 条、Nasdaq 停复牌 123 条，均 HTTP 200；共 327 份静默基线版本。BLS 最新指标返回 HTTP 403，额外产生 1 份来源健康版本和 1 条待发送通知。 |
| Nasdaq 第二次到期 | 请求开始于 22:45:26.131 和 22:46:27.965，间隔 61.834 秒；第二次返回 HTTP 200、123 条、0 个变化。该次 worker 未观察到新停复牌或 304。 |
| 行情、研究与通知 | 1 个合格美股标的，IEX 状态为缺凭据，0 个研究 job。未启用外部渠道，`delivery_attempts` 为 0，渠道接受、展示均为 0。 |
| 重启持久性 | 22:46:53 经本机停止操作正常退出（0）；用相同数据库和新的回环端口再次启动。22:46:56 的状态为 6 条采集收据、328 份事件版本、1 条 pending 健康通知。22:47:03 正常退出（0），数据库 `quick_check` 为 ok。重启未重发基线。 |

此次直接观测了正常桌面约 106 秒的启动、基线、失败与复查。四个成功首次请求的获取加解析耗时分别为 BEA 1.004 秒、Fed 0.464 秒、NVIDIA 0.681 秒、Nasdaq 0.631 秒。未观察到属于这一窗口的全新发行人公告或真实盘中行情，无法用它估计发布到通知的时延、全天覆盖或用户阅读。
