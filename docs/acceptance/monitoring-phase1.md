# 第一阶段 monitoring 运行与验收

2026 年 12 月 4 日，在 Windows 个人工作台的实际代码上完成。新增行情、新闻和搜索 API 预算默认均为 0。核心流程不调用 LLM。采集时间、来源发布时间、计划发生时间、交易所分钟时间和通知渠道回执分别保留。

同日稍晚，已在使用中的个人工作台完成备份、升级、重启和三份实际关注名单的逐项验收。[个人桌面部署记录](monitoring-personal-desktop.md)

## 启动与配置

运行仓库根目录的 `Start-StockInsight.cmd`，进入 **Events & monitoring**。已在运行的桌面按项目原有的 **Status → Restart to update** 更新。默认读取已接受的关注列表；发行人源需要可确认的 CIK，行情需要可核验的上市身份。公共宏观及新闻源可独立运行。通知链接打开具体版本；外发尝试和重试状态在 **Status** 查看。[Windows 运行说明](../windows-trial.md)

以下命令使用一个独立的试用目录。最后一条按当时已经取得的证据读取最多 100 条事件的可见版本。

```powershell
.\.venv\Scripts\python.exe -m stockinsight --data-dir .stockinsight/monitor-trial monitor-check --source bea_calendar
.\.venv\Scripts\python.exe -m stockinsight --data-dir .stockinsight/monitor-trial monitor-status
.\.venv\Scripts\python.exe -m stockinsight --data-dir .stockinsight/monitor-trial monitor-history --as-of 2026-12-05T03:40:00Z
```

`monitor-check` 尊重到期时间、缓存、退避和租约。该命令只执行一个到期的公共源，持续运行使用正常桌面或 `serve`。外发沿用已配置的私有 ntfy；缺少渠道时通知先保存在工作台。默认对已确认失败作有界重试，对崩溃后无法确认是否送达的尝试保留回执状态，可在 Status 重试。明确接受重复风险时可启用 `STOCKINSIGHT_MONITOR_RETRY_UNCERTAIN=1`。[私有配置示例](../../ops/server_single_node/desk.env.example)

| 配置 | 工作台行为 |
| --- | --- |
| 默认启动 | 全局免费来源与已核验发行人来源按各自周期轮询；首批保存基线。日历在预定时间前 24 小时进入提醒窗口。仅有日期时保留日期精度。 |
| `STOCKINSIGHT_SEC_CONTACT` | 已获准使用的联系邮箱用于 SEC 请求身份。缺失时显示配置缺口。 |
| `APCA_API_KEY_ID`、`APCA_API_SECRET_KEY` | 仅使用既有 IEX 权限，按交易日历检查常规时段。默认相邻分钟变化 3%、开盘相关变化 5%、量比 5 倍、同方向冷却 30 分钟，参数可调。 |
| `STOCKINSIGHT_IBKR_WATCHLIST_IDS`、`STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT` | 分别选定只读列表与持仓账户；完整结果方可更新范围，登录失效保留最后成功快照。 |
| `STOCKINSIGHT_MONITOR_DISABLED_SOURCES` | 以逗号分隔本阶段公共监控源 ID。原有按上市标的设置的研究排程可在 Source checks 管理。 |

## 实测结果

| 检查 | 观察结果 | 验证边界 |
| --- | --- | --- |
| 公共来源 | 在 14 个命名端点中，本机实际解析 11 个。Fed 第二次条件 GET 返回 304。BLS 两个端点返回 403，NVIDIA IR 活动端点 TLS 证书校验失败。 | [逐源 URL、时间、解析数、缓存与降级](monitoring-phase1-sources.md) |
| 行情、名单与持仓 | 私人库只读查询得到 3 份已接受手工镜像、61 个去重标的，3 个身份完整。58 个仅有 ticker。未取得当日券商在线列表或真实持仓。 | [行情、券商账户条件、覆盖时段与样本](monitoring-phase1-market.md) |
| 真实载荷的版本与通知 | 同一 BEA 真实日历分步回放，168 条基线后新增第 169 条形成 1 条本地通知，重复载荷新增 0 条。实际 NVIDIA 旧公告静默保存，The Register 样本进入候选。 | [隔离输入、时间、哈希、网页与重启记录](monitoring-phase1-integration.md) |
| 正常桌面的联网运行 | 美东 22:45:17–22:47:03，普通 `serve` 自动取得 327 份静默基线和 1 份 BLS 403 健康事件。Nasdaq 相隔 61.834 秒返回同样 123 条，零新增。正常关闭并重启后，328 份版本和 1 条待发送通知都在，网页返回 200。 | [106 秒观察记录](monitoring-phase1-market.md#真实网络下正常桌面的启动轮询和重启)；该窗口未出现新的真实盘中异动。 |
| 故障与恢复 | 模拟 1,002 条既有披露、榜单/转载、BLS 同 ID 修订、Nasdaq 停牌到复牌、取消和改期、重复轮询、429、解析和入队中断、重启及渠道结果未知。 | [事件与事务测试](../../tests/test_monitor_stream.py) · [适配器测试](../../tests/test_monitor_feeds.py) · [投递测试](../../tests/test_insight_delivery.py) |
| 行情规则 | 回放完整交易分钟、按相同时段计算的市场背景、停牌、延迟/冻结、收市、开盘缺基线、批量失败及身份移除。 | [行情测试](../../tests/test_monitor_market.py)；真实 IEX 权限与交易时段时延待验证。 |

来源未提供摘要时显示标题。没有冻结的预发布共识，事件不生成“超预期”判断。普通广谱报道可进入每日有界的候选范围，原始链接和已有依据可供后续研究。不同 URL 的报道若无可靠的共同原件，可能分别出现；真实用户关注度、误报率、漏报率仍需按事前标注的样本和完整交易日评估。

最终版 CLI 于美东 22:52:21 再次通过 `monitor-check --source fed_monetary` 从新库进行真实采集。HTTP 200，15 条基线，0 条通知。15 条记录从同批接收到建立本地版本的耗时为 8.534–15.970 毫秒，中位数 12.510 毫秒。按采集前后两秒的时间界线查询 `monitor-history` 分别返回 0、15 条。该样本可测量本地处理耗时，外部渠道接受耗时仍待实测。

## 回归与完整性

- 从仓库根目录运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`。共发现 463 项，460 项通过，0 项失败，3 项 Windows 托盘用例按项目开关跳过，耗时 179.717 秒。托盘用例需要主动启用 `STOCKINSIGHT_TEST_TRAY=1` 及登录的 Windows 桌面。首次受限沙箱无法正常启动 Edge 和 MCP 子进程；上述结果来自允许本机 Edge 和子进程的隔离工作区。
- 最后调整 CLI 失败退出码和采集完成时间后，重跑事件、关联专项 15 项均通过。用 CLI 验证缺少 SEC 联系身份时返回错误收据及退出码 1，Fed 未到期时返回空收据及退出码 0。真实 Fed 基线数据库的 `integrity_check` 为 `ok`，外键检查为空。
- 同一批 BEA、NVIDIA、The Register 输入在最终迁移后重新回放，监控页、状态页及三个冻结事件版本均返回 HTTP 200。回放的 BEA 待发送通知仍为一条。数据库可回放证据；外部投递、手机展示、用户阅读和完整交易日稳定性仍待分别验证。

## 轻量架构复核

| 职责 | 复用与改动 |
| --- | --- |
| 宿主和调度 | 沿用 `ownership.scheduler` 与同一个桌面 lifespan。公共源和行情使用独立工作线程及 SQLite 连接，慢新闻和研究模型不会阻塞行情规则。行情、日历和外发有独立的到期条件。授权请求在写事务外完成。 |
| 范围和身份 | 复用 `universe` 的来源、已接受成员、人工复核和 SEC 目录。行情与停复牌按上市身份；公司披露按 CIK。可独立读取已选择的 IBKR 持仓，候选无券商写回路径。 |
| 来源和证据 | 复用公共 HTTPS、已存在的 SEC、发行人及日历解析。既有证券研究证据仍按 instrument 保存；新增的跨市场观察允许没有 ticker，保存允许的标题/摘要、事实字段、原链接、摘要指纹与取得时间。共用端点有短时内存缓存和 SEC 限速；跨进程或不同时刻的研究与监控仍可能各自取数。 |
| 一致性与通知 | 源租约隔离并发轮询。有效响应的观察、事件版本、通知和游标同一事务提交；错误、空 feed、304 和离线间隙分别可见。沿用 `delivery_notices` 和 `delivery_attempts`，按事件、版本和渠道幂等。 |
| 运行边界 | Windows 复用原有登录启动和重开能力。用户关闭桌面、断网或机器休眠会中断采集；恢复后只补取发布者仍提供的窗口。项目已有 Linux 单机 `Restart=on-failure`、日志轮换指引和可选独立心跳。本轮无常驻服务器部署或主机停机告警实测。 |

本次查找未发现仓库级 `AGENTS.md` 或 `Docs/AI` 树，依据用户给出的全局指引、根目录 `CLAUDE.md`、v3 交接及架构索引实施。验收使用隔离工作目录。Git 交付文件不含私人数据库、持仓明细或密钥。[仓库指引](../../CLAUDE.md) · [实现日志](../implementation-status.md) · [运行架构](../architecture-review-v0.3/HARNESS_ARCHITECTURE_REVIEW.md)
