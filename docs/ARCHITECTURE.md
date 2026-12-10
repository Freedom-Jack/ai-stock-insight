# 核心架构

一个 FastAPI 服务拥有一个 SQLite/WAL 工作区与调度锁。低延迟源、慢速参考数据、助手分诊和签名投递各有循环与连接。网络请求在业务写事务外进行。HTML、JSON、HTTP MCP 和 stdio 桥共用领域函数。Windows 权限适配留在工作区边界。

## 从来源到分析

- `monitor_feeds`、`market_feeds` 和 `watch_sources` 提供公开数据。Following 的已接受快照驱动个股覆盖。采集事务一起提交原文 SHA-256、段落、报道版本、待分诊标记以及分页状态。URL 相同的跨源报道可增加旁证。事件发生、发布、收件、来源水位和研究 cutoff 分别记录。
- `agent_tasks` 只处理任务上下文、作用域、领取、租约、过期和幂等提交。每条租约发放新令牌，数据库保存摘要。模型调用在服务外完成。未来的直接执行器可向 `run_one` 传入 callable，沿用相同的额度和结果校验。默认服务只启用助手拉取。
- `routing` 为受关注的申报、发行人公告及停复牌建立快车道，限额每小时 60 次领取。其他材料等待 5 分钟，单批至多 12 条，每小时至多 12 次领取。批内每条材料必须且只能归入一个发现，每组引用覆盖其全部成员。Worker 可关联最近报告并延续 story_id，归档转载，并解释名单内外标的的传导路径、正反情景、不确定性与观察指标。来源原文和助手推断分字段保存。
- Tier 1 写入 Main 的持久 inbox 和签名 outbox。Tier 2 到美东配置时间合为一份带来源、分析与报告 ID 的简报。Tier 3 可检索。焦点画像在组任务时冻结，用户设置的类别覆盖与静音规则在提交时由代码执行。超时的实时硬事件会按来源事实交付，标明影响待研判。过期普通批次保留证据与未研判状态。
- 长时间停机后，各适配器依能力回查。近两分钟刚公布的事项仍按正常优先级研判，其余恢复材料进入同一轮补报，待回查和分诊结束后交付。简报单列未研判条数。无历史窗口的来源留下起止时间与原因。连续三个失败检查触发一次管道告警。
- Research 保留按 cutoff 读证据、代码财务比较、引用和后续版本。同一事件进入深研时复用原案。Main 只需订阅交付，Worker 可以单独订阅任务。HTTP 接受、主聊天展示与手机呈现各有独立证据。

## 私有组合与笔记

`portfolio_xray` 复用冻结组合快照、已收盘交易日、免费按日期下载的拆股调整日线及相邻价格收益。成对 Pearson 使用实际重合日期，少于三个共同收益或零方差返回 null。集中度只使用整个窗口内数据完整的标的，正相关 ≥ 0.7 的连通分量构成一个簇。簇权重以全部输入资金为分母。cluster_hhi 为各簇权重平方和，cluster_hhi_covered 先将已覆盖资金归一化。有效独立押注数取加权相关矩阵的参与率 `(Σw)² / Σᵢⱼ wᵢwⱼρᵢⱼ²`。完全同向或反向的持仓对应同一个独立变化方向。覆盖不足时分别提供覆盖子集估计和完整组合的 null。

用户显式提交相对权重或列表。私有 Worker 单独领取产业链任务，关系边带方向、类型、解释、证据及不确定性。估值 cutoff 与关系研究 cutoff 分开。引用来自冻结材料或助手附回的原文摘录，后者标明提交方与本地收件时间。普通研究、订阅和健康接口都无法读取组合任务。个人笔记通过 `preferences.Memory` 的 record、search、recent 接口访问，当前后端为 SQLite。

## JSON 工作台契约

前缀为 `/api/v1`。GET 和 POST 均需要工作台 Basic 凭据，POST 需要允许的 Origin 和 JSON 类型。Portfolio 另需独立凭据。API 客户端通过 `X-StockInsight-Portfolio-Key` 提交，浏览器解锁后通过限定到组合页面与组合 API 的 HttpOnly Cookie 访问。

| 资源 | 读取 | 写入 |
| --- | --- | --- |
| Monitor | `/monitor/overview` 汇总最近 24 小时，`/monitor/feed` 按 kind、tier、symbol、before 查看聚合事件或简报。`/monitor/events` 保留原始版本，`/monitor/health` 提供来源和公共 Worker 状态，`/monitor/reports` 提供交付游标和详情 | 分级决策经 Worker 租约提交 |
| Watchlist | `/watchlists` 含命名列表、顺序及带交易和收件时间的 IEX 成交 | `/watchlists` 接收 source_id、csv、complete，可选 name；`/watchlists/{snapshot_id}/accept` 确认候选 |
| Research | `/research`、`/research/timeline`、`/research/cases/{id}`、`/research/evidence/{id}` | `/research` 接收 question、request_key 和可选证据；`/research/events/{id}/{version}` 从冻结版本立案或续案 |
| Portfolio X-Ray | `/portfolio/xray/{ref}` 返回快照、矩阵、每对样本数、覆盖、关系图及状态 | `/portfolio/xray` 接收 positions、window、可选 refresh 与 source_notes；`/portfolio/xray/{ref}` 为已有快照安排关系分析 |
| Focus | `/focus` | `/focus` 局部更新画像，同名字段整体替换。`/focus/tier` 原子更新单一类别的级别 |
| Memory | `/memory?symbol=ABC&q=关键词`，省略条件可看最近 100 条 | `/memory` 接收 text 和可选 symbol |
