# 闭源产品公开能力与接口证据

核查日期：2026-11-26，America/New_York。范围：TradingView、Koyfin、AlphaSense 的官方产品页、帮助文档、开发者文档及公司公告；未登录账户、未购买订阅、未做实机性能测试。以下是公开能力和接口的桌面研究，不是产品准确率排名。

## 1. 为什么选择这三家

| 产品 | 可核查的采用规模 | 来源与时间 | 解释边界 |
|---|---|---|---|
| TradingView | 官方 About 页自报超过 1 亿 traders/investors | [About](https://www.tradingview.com/about/)；页面无发布日期，本次核查仍展示该数值；TV1 | 用户口径未披露；不是月活、付费用户或准确率。不同营销页面数字可能不同，不把它当精确实时统计。 |
| Koyfin | 官方里程碑记载 2023 年达到 50 万用户 | [About](https://www.koyfin.com/about/)；事件年份 2023；K1 | 这是历史规模里程碑，不代表当前付费用户或月活。 |
| AlphaSense | 官方 2026-10-06 公告自报 8,000 企业客户 | [公司公告](https://www.alpha-sense.com/press/alphasense-adds-over-10000-investment-banking-users-in-most-recent-quarter/)；AS1 | 企业客户数与前两者个人用户数不能横向排序；没有由此证明研究质量或投资收益。 |

三个数字均为**厂商自报**。它们支持“有规模采用、值得比较”，不支持“答案更准确”“策略有超额收益”或“其内部架构值得照搬”。

## 2. 公开能力对照

“未公开证实”只指本次查阅材料不足以支持该说法；不等于产品没有该能力。文档描述的功能与独立测得的质量也必须分开。

| 比较轴 | TradingView | Koyfin | AlphaSense |
|---|---|---|---|
| 条件与事件监控 | 服务器持续运行的价格、技术和 watchlist 警报；另有基本面及财报条件。Pine 警报保存脚本与输入快照。[TV2–TV4] | 价格、估值、技术指标，以及新闻、公告、filing、transcript；可对整张 watchlist 的新文档设警报。[K2] | 保存带公司、日期、来源等过滤条件的搜索，按设定频率发送新资料及摘要；另有定期运行的 Workflow Agents。[AS2–AS3] |
| 执行与送达可见性 | 有 webhook 状态；官方明确可能送达失败，并公布超时和有限重试语义。服务器运行不等于最终通知到达。[TV5–TV6] | Alerts Center 可查看、编辑、停止；平台内通知、邮件、移动推送。本次材料未给端到端投递 SLA、重试算法或独立成功率。[K2] | 搜索警报可管理、暂停；定时 agent 是另一机制。公开帮助页未提供可据此计算的送达可靠率。[AS2–AS3] |
| 财报、转录稿与原文依据 | 官方 Documents 已含转录稿、财报及演示；AI 摘要支持跳转原文核查，不能把它描述成“只有图表”。[TV7–TV8] | 有转录稿和结构化摘要，按 earnings/M&A 等事件组织；摘要限定于通话内容，可导出 PDF。该说明本身没有证明每个数值都有细粒度原文引用。[K3] | Generative Search 明确支持 inline citation、打开源文档并高亮段落；覆盖财报、转录稿等资料，并提供研究计划和追问。[AS4] |
| Watchlist 与持续研究 | Watchlist 可以参与警报和公司文档浏览。[TV2, TV7] | Watchlist 与新文档警报、研究表格联动。[K2, K4] | Watchlist 可以限定搜索；Workspaces 归档相关对话、文档、报告、grids 与已保存搜索。[AS4–AS5] |
| 模板与新手引导 | Pine/条件编辑提供可复用规则；技术能力和社区内容不能直接视为已验证的新手投资方法教学。[TV2] | 预置 screener、Financial Analysis 与图表模板减少空白起步。[K4–K5] | 预建/自定义工作流、变量化输入、研究计划和后续问题可引导研究。[AS3–AS5] |
| 先审查用户前提，再开展研究 | 本次材料不足以证明会系统识别错误前提并重构投资问题 | 同左；预置模板不等于前提审查 | 文档展示计划与提示词优化，但未证明每条入口都强制进行投资适用性、反证及目标澄清 |
| 来源与更新 | 原文可达；基本面警报官方披露财报后短时数据修正可能影响触发。[TV4, TV7–TV8] | 官方公布 S&P Capital IQ 等数据供应商；这与每个数值的 filing 级来源或 point-in-time 历史保证是不同层次。[K6] | 来源可定位，知识可组织；这不自动意味着每次修订都保留不可变历史或具备 point-in-time 回放。[AS4–AS5] |
| 质量与评测公开程度 | 本次材料未建立 AI 摘要独立基准、用户收益或概率校准结论 | 本次材料未建立摘要准确率的独立公开基准 | 官方称有人类专家评估，并自报 98% citation accuracy；页面未给足样本、切分及复现协议。这个指标不是 98% 回答正确，更不是 98% 交易成功。[AS6] |

**定位结论：**“会主动通知”“带引用”“有工作区”“可复用 agent”“有 MCP”都不能作为 Stock Insight 的独有卖点。可验证的差异化候选是：围绕个人研究约束组织任务，帮助新手选对研究问题，针对用户观察对象和研究问题持续跟进，透明暴露信息缺口与投递失败，并把新增功能与实际效用评测绑定。这里的“差异化”是待验证的产品假设，不是已经胜过这些产品的结论。

## 3. 可以接入什么，什么仅用于设计借鉴

| 产品 / 接口 | 已公开接口或出口 | Stock Insight 应如何处理 |
|---|---|---|
| TradingView webhook | 用户设置 URL 后发送 HTTP POST；3 秒超时，投递状态可查；特定 5xx 响应有限重试。[TV5–TV6] | 可选的用户已授权警报入口。接收端先持久化、快速应答，再处理；去重、错误回执由自己的系统负责。不要把收到 webhook 写成已送达用户，更不要混同实际成交。 |
| TradingView 官方 MCP（beta） | [官方文档](https://www.tradingview.com/mcp/docs)，服务 https://mcp.tradingview.com/mcp ，OAuth 2.1，付费账户与调用额度。含 watchlists、文档、警报读取。创建警报限简单价格条件；不能经 MCP 创建 webhook；返回 starting 后需再查状态。[TV9] | **不能默认用作后台数据源。** 同页条款限定个人交互用途，禁止批量收集/建库、产品分发、AI 训练/测试/改进及自动交易决策。可研究个人问答型 adapter；任何持续采集或产品化用法需另有明确授权。 |
| Koyfin API / 下载 | 当前公开 FAQ 仍写不向用户提供数据 API。允许部分价格、技术、经济、基金等数据导出；全球股票 Financials、Estimates、Valuation 受限制。[K7–K8] | 可借鉴 UX；若用户提供有权限使用的导出文件，可建立受限导入。不能在设计里虚构 Koyfin fundamentals API，也不能以抓取绕过限制。 |
| AlphaSense 官方 MCP | [MCP overview](https://developer.alpha-sense.com/agent-api/mcp/overview) 与 [管理配置](https://help.alpha-sense.com/hc/en-us/articles/57072886446483-MCP-Connector-Admin-Setup)；https://mcp.alpha-sense.com/mcp 。按 Enterprise Suite 和用户权限开放；两个检索工具返回引用。当前仅 Auto，broker research 正文存在限制。[AS7–AS8] | 已有企业权限时可选用；不能当低成本默认依赖，也不能假设平台 UI、MCP、Agent API 功能完全相同。 |
| AlphaSense Agent / GraphQL API | [开发者入口](https://developer.alpha-sense.com/) 与 [Getting Started](https://developer.alpha-sense.com/api/getting-started)；https://api.alpha-sense.com/gql 。账户团队启用后按授权使用。[AS9] | 可选高级研究连接器。先验证 entitlements、成本、可存储范围、引用返回格式，避免用“存在 API”替代可行性评估。 |

TradingView MCP 的边界另有两个有用的工程启示：创建结果可能只是异步启动中；名为 get_active_watchlist 的工具会在某些情况下激活或创建列表，官方因此把它标成写操作。工具的副作用必须按接口契约识别，不能只看名称。

**需要修正的旧印象：**TradingView 旧的“无数据 API”或 widget FAQ 不能概括当前产品——已有官方 MCP；反过来，MCP 的存在也不构成后台数据许可。Koyfin 的 CSV 导出存在，但不能泛化为所有财务数据皆可导出。AlphaSense 的工作流和工作区已经是公开能力，不能描述成只有被动搜索。

## 4. 适合低成本、monitor-first Stock Insight 的具体决定

下列为本项目的设计推论，不是厂商功能或实测性能陈述。

1. **把研究问题放在连接器之前。** 每个 research case 写清目标、持有/观察期限、标的范围、需要回答的决策问题、关键假设、能推翻假设的证据，以及允许的来源和预算。缺少这些时，先形成最小问题定义；不要仅凭一句“某股会涨”增加工具或推送。
2. **分别建“事件触发”和“定期研究”。** 新 filing/价格条件触发是事件；每周回顾 thesis 是计划任务。AlphaSense 官方也明确 scheduled agents 不是新信息的实时触发器。两类任务共享 case，但有各自的调度、覆盖范围和状态。[AS3]
3. **把“承诺、安装、运行、送达”做成不同状态。** 展示 monitor_id、规则版本、数据源、启动确认、最近检查时间、触发时间、投递结果和失效原因。调度器创建成功不应直接显示“监控正常”。借鉴 TradingView 明确的状态与有限投递语义。[TV5–TV6, TV9]
4. **先追变化，再扩写文章。** 每次通知回答：发生了什么；相对哪个旧事实发生变化；影响哪个假设；原文在哪里；数据是否迟到/修订；下一步需要人工判断什么。没有足够依据时允许“未能确认”，并保留失败原因。
5. **让模板服务于方法选择。** 首批只做 3–4 个高频任务，例如新财报前后比较、指引变化、关注公司相关重大公告、原研究假设反证检查。模板包含“为什么查这项”和“这个观察不能证明什么”，而非给一串高级指标制造确定感。
6. **低成本核心保持供应商独立。** 观察名单从既有已授权传输或用户提供的证券快照取得，默认不读取账户或持仓；事实源采用许可明确的接口。TradingView、Koyfin、AlphaSense 是可选接入和强基准，不是免费后台数据库。
7. **用成熟的普通流程做 baseline。** 同一批真实任务，把 agent 与“现有价格/文档警报 + 人工原文阅读”比较：重要事件漏报、噪声、证据准确、完成时间、通知兑现率、用户是否改变了合理的下一步。若只是生成更长文字，不算产品增益。
8. **分开能力、可靠性、经济价值。** 有 citation 的答案要检验支持关系；有通知要测实际送达；新手是否学会提问需要任务级评价；预测或收益另设长期前瞻验证。厂商采用规模和 citation accuracy 都不能代替投资收益验证。

## 5. 可供主文引用的证据清单

表中“更新时间”来自正文；“未注明”不以抓取日期冒充发布日期。所有页面于本次核查可公开读取。来源保留各项声明的范围；更新日期与访问日期分开。

| ID | 官方页面 | 页面 / 事件时间 | 本文引用边界 |
|---|---|---|---|
| TV1 | [About TradingView](https://www.tradingview.com/about/) | 未注明 | 厂商自报规模，不是独立审计 |
| TV2 | [Pine concepts: Alerts](https://tradingview.com/pine-script-docs/concepts/alerts/)；[Introduction to alerts](https://www.tradingview.com/support/solutions/43000520149-introduction-to-tradingview-alerts/) | 未注明 | 服务器运行、快照与警报类别；不是 broker 成交承诺 |
| TV3 | [Alerts on earnings & revenue](https://www.tradingview.com/support/solutions/43000796730-alerts-on-earnings-revenue/) | 未注明 | 特定财报条件；不推广到所有警报组合 |
| TV4 | [Alerts on fundamentals](https://www.tradingview.com/support/solutions/43000786831-alerts-on-fundamentals/) | 未注明 | 文档披露财报后短时数值修正及误触发可能 |
| TV5 | [How to configure webhook alerts](https://www.tradingview.com/support/solutions/43000529348-how-to-configure-webhook-alerts/) | 未注明 | 实际传输约束；公开承认可能失败 |
| TV6 | [Webhook resubmission](https://www.tradingview.com/support/solutions/43000735201-webhook-resubmission/) | 未注明 | 500–599 排除 504；5 秒后最多重发 3 次，合计最多 4 次 |
| TV7 | [All the official documents, right where you need them](https://www.tradingview.com/blog/en/companies-official-documents-on-tradingview-54167/) | 2025-10-07 | 厂商正式产品更新，非第三方测评；Documents、watchlist 联动 |
| TV8 | [Smarter, faster, and AI-powered documents](https://www.tradingview.com/blog/en/ai-powered-documents-57510/) | 页面显示 Mar 26；检索标 8 个月前，与本次年份相符；不单靠该标记主张确切发布年份 | 官方产品更新；摘要与原文跳转，不是独立准确率证明 |
| TV9 | [TradingView MCP Server docs](https://www.tradingview.com/mcp/docs) | 未注明；当前标 beta | 功能、异步状态、副作用与许可同时阅读，不能只引用接口能力 |
| K1 | [Koyfin About](https://www.koyfin.com/about/) | 里程碑 2023 | 50 万用户为历史自报 |
| K2 | [v3.66: Desktop alerts](https://www.koyfin.com/help/release-notes/v3-66-desktop-alerts/) | 发布 2025-06-19；更新 2025-07-08 | 平台内 desktop 提醒，不应写成原生桌面系统推送 |
| K3 | [v3.69: Transcript Summaries](https://www.koyfin.com/help/release-notes/v3-69-transcript-summaries/) | 发布 / 更新 2025-09-18 | 转录稿内容摘要与 PDF 导出；不推断逐数字引用质量 |
| K4 | [Global equities: Fundamentals & valuation](https://www.koyfin.com/help/global-equities-fundamentals-valuatiion/) | 本次未确认正文时间 | FA/图表模板、研究数据与 watchlist 工作流 |
| K5 | [Stock screener](https://www.koyfin.com/features/stock-screener/) | 未注明 | 预建筛选模板不是有效投资方法的实证 |
| K6 | [Where do you get your data?](https://www.koyfin.com/help/faq/where-do-you-get-your-data/) | 发布 2020-11-26；更新 2024-12-10 | 供应商 provenance，不等于逐项 filing 引用 |
| K7 | [Can I get the data via API?](https://www.koyfin.com/help/faq/can-i-get-the-data-via-api/) | 发布 2020-11-26；更新 2021-10-29 | 旧日期 FAQ 仍公开；实施前应再次核实授权政策 |
| K8 | [Can I download data?](https://www.koyfin.com/help/faq/can-i-download-data/) | 发布 2024-11-29；更新 2025-07-01 | 明确区分可下载类别和受限财务/预期/估值 |
| AS1 | [Enterprise adoption press release](https://www.alpha-sense.com/press/alphasense-adds-over-10000-investment-banking-users-in-most-recent-quarter/) | 2026-10-06 | 企业客户数，自报；不作为研究质量或收益证据 |
| AS2 | [Save Searches and Create Email Alerts](https://help.alpha-sense.com/hc/en-us/articles/41815267178899-Save-Searches-and-Create-Email-Alerts-in-AlphaSense) | 更新 2026-06-08 | 保存搜索、邮件频率与摘要模式 |
| AS3 | [Custom and Scheduled Workflow Agents](https://help.alpha-sense.com/hc/en-us/articles/48564685232275-Custom-and-Scheduled-Workflow-Agents) | 更新 2026-06-10 | 可复用变量模板；定时运行不等于新信息实时触发 |
| AS4 | [Interacting with Generative Search](https://help.alpha-sense.com/hc/en-us/articles/41666587181203-Interacting-with-Generative-Search) | 更新 2026-10-23 | 研究计划、原文高亮、来源过滤与追问；非新手方法教育实证 |
| AS5 | [Getting Started with Workspaces](https://help.alpha-sense.com/hc/en-us/articles/51087728136979-Getting-Started-with-Workspaces) | 更新 2026-11-16 | 持续研究容器；不推断不可变审计和 PIT 数据能力 |
| AS6 | [Generative AI Security](https://www.alpha-sense.com/security/generative-ai-security/) | 未注明 | 人类评估及 98% citation accuracy 为厂商主张；无完整复现协议 |
| AS7 | [AlphaSense MCP Connector](https://developer.alpha-sense.com/agent-api/mcp/overview) | 未注明 | Enterprise 权限、Auto 模式、broker research 限制 |
| AS8 | [MCP Connector Admin Setup](https://help.alpha-sense.com/hc/en-us/articles/57072886446483-MCP-Connector-Admin-Setup) | 更新 2026-11-03 | 官方服务 URL；不要照抄部分示例中缺少连字符的域名拼写 |
| AS9 | [Developer portal](https://developer.alpha-sense.com/)；[GraphQL Getting Started](https://developer.alpha-sense.com/api/getting-started) | 未注明 | Agent 与 GraphQL API 存在；按账户授权，不默认开放免费使用 |

## 6. 写入最终设计文档时应保留的谨慎表述

- 能明确说：这些产品公开支持某项功能；某帮助页明确给出了某限制；某规模数字由厂商自报。
- 可以提出：Stock Insight 应实现更明确的研究约束、可解释的 monitor 状态、可重复的任务评测，并用对照实验验证它是否更适合用户。
- 不应写：竞品“不懂新手”“不会反驳用户”“没有记忆”“只能被动搜索”“无 API”“98% 正确”“被机构使用所以能赚钱”。前四项缺少依据，其中部分还与已公开能力冲突；“无 API”已被 TradingView/AlphaSense 当前官方接口直接否定；最后两项混淆了不同证据层次。
- 本片段没有把 Sentieo 作为第四个独立现行平台，也没有声称其全部历史功能已完成与 AlphaSense 的整合。若最终文本必须展开收购或具体迁移，应另查对应官方公告和当前迁移帮助页。
