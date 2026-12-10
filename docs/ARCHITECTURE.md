# 核心架构

一个 FastAPI 服务拥有一个 SQLite/WAL 工作区与调度锁。低延迟源、慢速参考数据、助手分诊和签名投递各有循环与连接。网络请求在业务写事务外进行。HTML、JSON、HTTP MCP 和 stdio 桥共用领域函数。Windows 权限适配留在工作区边界。

## 从来源到分析

`monitor_catalog.PACKS` 声明来源、市场/主题/风险匹配项、覆盖限制、检查周期和事件策略。Focus Profile 的显式地区与已接受名单的上市地取并集；地区不从计价币种推断。已核实 CIK 的个股申报独立匹配，同一来源 ID 只调度一次。健康接口的 `source_packs` 复用调度器的解析结果，`sources` 记录实际检查，`gaps` 保留未匹配意图、配置缺失、运行故障与断档。停用释放租约，重新启用从新基线开始，历史版本仍可查。

接入新的地区时，在目录中登记包、交易所和词汇映射，已有 RSS、官方 iCalendar、EDGAR 或发布 API 复用现有读取路径。新格式在 `monitor_feeds` 归一化身份、原文、发布时刻或发布日期。结构化来源声明入队车道和允许的超时 Tier，只有允许降级的事实才随版本冻结供 Worker 超时使用。有限滚动页按最早记录与上次水位比较，日期级记录须早于上次检查的当地日期才能证明页面跨过该日。

- `monitor_feeds`、`market_feeds` 和 `watch_sources` 提供公开数据。Following 的已接受快照驱动个股覆盖。采集事务一起提交原文 SHA-256、段落、报道版本、待分诊标记以及分页状态。URL 相同的跨源报道可增加旁证。事件发生、发布、收件、来源水位和研究 cutoff 分别记录。
- `agent_tasks` 只处理任务上下文、作用域、领取、租约、过期和幂等提交。每条租约发放新令牌，数据库保存摘要。模型调用在服务外完成。未来的直接执行器可向 `run_one` 传入 callable，沿用相同的额度和结果校验。默认服务只启用助手拉取。
- `monitor_stream.record` 在采集事务内用 `routing.admission` 记录车道及依据。Fast 包含已匹配披露、停复牌及官方宏观发布。综合新闻以来源标的、显式证券代码和配置主题筛选，同链接归并，24 小时内不同链接的相同标题及原文摘要可静默。Archive 保留出处与版本。Batch 合并等待 5 分钟，单批最多 12 项，最多 4 个在途批次；积压满两小时的未入队非结构化材料转归档。Fast 每小时 60 次领取，公开 Batch 默认 12 次。所有批成员必须分配并引用，语义判断与公司传导由 Worker 处理。
- Tier 1 直接进入 Main 的持久 inbox 和签名 outbox。Tier 2 默认整点合并，可配置周期或美东时刻。Tier 3 可检索。焦点画像随任务冻结，提交时执行静音与级别规则。超时硬事件可按原件交付并标注影响待研判。普通任务过期保留未研判状态。
- 健康统计按最近 24 小时**收到的事件版本**、来源、车道及最终 Tier 分组。公开使用原始发布时间，收件与首次领取分列，研判取报告提交或原件降级时间。每份报告关联其实际交付事件 ID，同一 digest 的成员沿该 ID 查回执。进入 Main inbox、回调接受、主聊天观察各有独立指标。每段返回样本数、均值和最大值，端到端目标采用首次回调接受或主聊天观察。无回执的逾时单列。
- 长时间停机后，各适配器依能力回查。近两分钟刚公布的事项仍按正常优先级研判，其余恢复材料进入同一轮补报，待回查和分诊结束后交付。简报单列未研判条数。无历史窗口的来源留下起止时间与原因。连续三个失败检查触发一次管道告警。
- Research job ID 同时是公共任务 ID。Fast 优先，用户委托的研究有独立领取预算。研究表保留冻结序号、cutoff、方法与结果，租约摘要、到期、失败释放和幂等提交由 `agent_tasks` 持有。换手清除上次阅读与计算回执；有界重试耗尽会留下可续问的缺口。升级会重新开放未完成的旧租约，既有结论按原版保留。旧客户端可通过兼容入口保存有限的探索性记录。
- `plan_research` 按冻结范围查实际来源，用 `research_harness` 的能力声明匹配主张所需保障，锁定竞争解释与证伪条件。提交时重查原文、截止、计算回执、分母，以及对竞争解释作出判断所引用的证据，以实际引用重新计算结论上限。当前没有公共收益验证数据链，Worker 无法提交“已验证信号”等级。同一事件深研复用原案，用户可沿原案更换截止时间继续检验。

## 外部能力与证据

`external_tools.CATALOG` 将已审定的能力绑定到作用域、提供方、传输、覆盖、延迟、费用、限制及适配器。公开 Worker 凭有效研究租约调用 `list_research_tools`，只发现本题有输入的能力；`plan_research` 冻结的仍是 cutoff 时实际已有证据的能力声明。助手的 MCP 工具列表保持固定。Dot、Duet、Grokbot、Muse 可沿用同一拉取契约，实际平台认证和唤醒各自验证。[MCP 客户端与服务端角色](https://modelcontextprotocol.io/docs/learn/architecture)

`capture_public` 在事务外调用选定的 HTTPS 适配器，只传已核实 CIK 或本题 DOI。SQLite 按提供方协调并发、最小间隔和退避。提交前重验租约，原始字节按 SHA-256 归档，案卷记录工具、文档版本与采集回执。SEC 正文以带版本的规范化字符区间定位，季度数值和 Crossref 字段以 JSON 指针定位。新收材料在新 cutoff 的续案中可读；书目保持无发行人归属，由案卷回执关联。`list_evidence` 的可选 `query` 只搜索本地冻结段落。

私有 CLI 使用 `downstream_mcp` 按需加载可选 MCP SDK、初始化会话并分页发现工具。可调用集合取本地只读清单与远端实际声明的交集。Wealthfolio 的响应按账本口径核对，成功读取的请求与结果摘要、收件时刻随可复算的私有快照保存。公共研究凭据和组合租约各自只在所属入口有效。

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
