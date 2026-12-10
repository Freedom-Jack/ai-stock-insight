# 核心架构

一个 FastAPI 进程服务五个工作台页面和 `POST /mcp`。启动时取得工作区独占调度锁。一个采集循环负责名单、身份目录和来源检查，独立的投递线程消费同一个 SQLite 待发队列。两者各自持有连接，网络等待发生在业务写事务之外。本地 stdio 客户端通过 HTTP 调用这同一个服务。

## 从来源到研究

1. Following 保存命名名单和有序快照。完整输入通过校验后切换生效指针；部分输入、空名单和大幅移除进入复核。来源集合由已接受的证券身份与公共宏观来源派生。
2. 采集器读取结构化申报、发行人公告、停复牌、官方发布和日历。一次检查事务写入证据、事件版本、告警或研究任务，同时推进来源状态。首次历史回填静默。开放新闻作为候选保留，语义筛选的扩展入口位于 `monitor_stream.tick`。
3. 合格版本形成可按 ID 读取的首报，并排入 `alert.qualified`。需要调查的标的事件和用户提问产生 `research.requested`。任务按 cutoff 和摄取时的证据水位读取段落，记录领取人、租约和实际阅读。研究提交把引用、计算与结论冻结在本次任务上。没有可用证据时，助手用 `close_research_gap` 记录缺口和下次核查条件，后来取得的材料可通过同案续问使用。
4. 签名回调按订阅与事件 ID 去重，重试沿用原 ID。HTTP 接受、Dot 主聊天可见、手机锁屏可见各有独立记录；后两者需要观察或回执。

## 数据所有权

| 领域 | v1 表 |
| --- | --- |
| 版本与名单 | migrations、instruments、listing_directory、watchlists、watchlist_snapshots、watchlist_members |
| 采集与证据 | feed_state、feed_checks、documents、passages、event_versions、event_evidence |
| 研究 | research_cases、research_jobs、job_passages、financial_calculations |
| MCP | subscriptions、outbox、deliveries、delivery_receipts |

SQLite 使用外键、WAL 和事务迁移。不可变文档按原始字节 SHA-256 存在 `documents/`。只保留摘录的来源记录原文哈希和段落。发布时间、事件发生、本地收件、任务 cutoff 各自保存。

组合快照与报告按哈希存入 `portfolio/snapshots/` 和 `portfolio/reports/`。Portfolio 可以显式读取一份已接受的名单来构建假设模型。持仓、权重与资金方案只经独立授权的入口访问。普通 MCP 凭据用于监控和研究。文件权限与备份由单机服务账号管理。

## 后续开发方向

新增来源时实现只读适配器，提交可复查的稳定标识、时间与原文。语义筛选器应在冻结候选集上评估漏报、误报和证据充分性，再决定启用范围。财务与组合比较继续由代码计算，保存输入和算法版本。
