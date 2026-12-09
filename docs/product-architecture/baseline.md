# 当前产品进展与证据

2026-11-29，美东日期。核对对象为本地 `main` 工作树，HEAD `67a31b31afab9daed5c77745395cbf1ba1812d1b`，包含未提交的实现和设计文档。仅检出这个提交会缺少本页讨论的功能。下表把本次隔离测试、指定试用库的只读观察、以前的现场回执、源码检查和待验目标写在各自适用的位置。[产品设计指南](README.md)

## 从用户能做的事衡量进度

| 产品能力 | 今天能依赖的证据 | 到成熟日用还差哪一项证明 |
| --- | --- | --- |
| 建立关注范围 | 名单快照导入有完整、候选、拒绝三种处置。已接受的名单可在没有长期研究目标时驱动来源配置。此次复跑覆盖重启回填、共享成员、身份冲突、人工覆盖及来源缺口。[名单](../../stockinsight/universe.py) · [名单驱动监控测试](../../tests/test_insight_watchlist_monitoring.py) | 核对日常名单的有效源、滞后和未解析项。现成文件路线可用。IBKR 在服务端强制限制到指定名单只读的能力仍待证明。[名单验收](../acceptance/2026-11-23-portfolio/README.md) · [IBKR 官方权限说明](https://www.interactivebrokers.com/support/faq/content/connecting-ibkr-account-ai-platform-1437187133) |
| 提前准备与主动发现 | 目标可以表达开始时间或报告截止。日历支持修订、取消、待确认及错过。机构日历可关联多只标的，Stockwatch 的地震与交易所披露已接入桌面调度。此次复跑覆盖共享宏观通知、单个供应链案件的公共证据及更正日历。[日历与来源测试](../../tests/test_insight_sources_calendar.py) · [供应链适配](../../stockinsight/supplier.py) | 给定一周独立列出的机会，能否及早准备、查到相关披露、发现用户没点名的关联。当前 TSMC 专项有明确证券及关系范围，每家公司可用的财报来源需单独确认。 |
| 直接提问与深入研究 | 普通案件保存原话与修订，校验引用和计算。八个已登记的方法覆盖公司档案、财报前后、事件、同业、估值、价格窗口和历史样本。三次 NVIDIA 季报的旧回放保留来源、算术和追问。[案件实现](../../stockinsight/research.py) · [方法采用与实际覆盖](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/delivery/ADOPTION_AND_COVERAGE.md) · [历史结果](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/delivery/HISTORICAL_REPLAY.md) | 封存新公司或事件，独立审核问题是否被回答、最强反证是否保留、三篇转载会不会被算作三份证据。这些表现需要独立的语义评审。 |
| 跨天续研与阅读 | 助手案件、普通简报、目标报告、组合结果均能生成问题版本。阅读界面可以按版本与段落追问，复核有独立进度。此次复跑覆盖旧判断受新原文影响、固定截止及 reader 断开后的阅读与回传。[版本来源](../../stockinsight/question_sources.py) · [问题与活动](../../stockinsight/questions.py) · [记忆测试](../../tests/test_insight_memory.py) | 案件、目标事件、手工发布的问题使用不同标识。跨季度延续、两个目的共享同一披露、撤销目标后已排队的提醒，都需要从用户原意验收。 |
| 安排阅读与学习 | Today 按问题展示尚未复核的变化，另有例行历史。其查询取每题最新的符合条件版本并按完成时间排序。Agenda 有独立排序和方法提议、采用、退役流程。此次复跑验证历史议程可重现及方法的所有者决定。[Today 查询](../../stockinsight/questions.py) · [议程](../../stockinsight/agenda.py) | “最晚完成”和“今天最值得读”在多个问题并存时可能不同。需要把已有排序同真实阅读选择对照，并检查被压下去的机会。 |
| 组合研究 | D18 已落到 Portfolio 页、CLI 和个人 MCP。冻结快照支持资金来源比较、基准日期、覆盖缺口与复验。此次复跑包括可手算差额、缺价及私有快照范围。旧验收另有虚构组合的 ETF 穿透和独立复算。[组合实现](../../stockinsight/portfolio.py) · [D18 设计与例题](../stock-insight-v3/design/PORTFOLIO_ANALYSIS.md) · [穿透验收](../acceptance/2026-11-23-portfolio/README.md) | 真实账本及所选上游服务要按实际授权对账。验证普通研究看不到持仓金额，组合结论更新时仍沿用原基准、资金来源和范围。 |
| 个人判断与复盘 | Journal 将判断、意图、自报行为、复核分开存储。此次复跑覆盖归属、到期追问及名单移除后保留历史。证据依赖能触发旧判断复核。[日记](../../stockinsight/journal.py) · [日记测试](../../tests/test_insight_journal.py) | 同一用户跨两次真实披露，能否找回当初理由、指出哪项判断改变，并保留自己的异议。点击、读到和认同是三个不同观察。 |
| 履约与交付 | 桌面前台调度各工作单元，目标有租约和额度，通知按键去重并单独保存尝试。此次复跑覆盖掉回执、超期、恢复及重复领取。11 月 23 日现场有手动委派并成功引用美联储日历的记录。[宿主](../../stockinsight/monitor.py) · [投递测试](../../tests/test_insight_delivery.py) · [现场记录](../acceptance/2026-11-23-live.md) | 现版本、浏览器关闭、无人操作，从到期到独立终端收到的完整链路待验。Work 计划触发、助手领取、ntfy 服务接收、终端收到、本人复核要各找各的证据。 |
| 安装、更新与恢复 | 两个 Windows 工作区复用桌面进程，端口、数据库及登录独立。备份代码校验数据库、完整留存原件及组合文件，普通数据库与原件恢复已在此次临时库复跑。仓库有 Linux 服务、健康与备份定时器。[桌面更新](../desktop-updates.md) · [备份实现](../../stockinsight/backup.py) · [单机投运记录](../server-commissioning.md) | 正式库从当前版本升级、选定设备的渠道、异机恢复和 Linux 目标主机故障演练各需自己的回执。签名安装包、在线分发和用户已安装的版本也有不同的证据要求。 |

## 会影响架构决策的版本差异

- **组合范围已有明确修订。** v3 产品文档里的早期排除项适用于名单监测。D18 新增了用户选定快照的只读组合比较。导入名单继续只接证券字段，组合能力拥有单独入口。此前“未接券商账户”的验收和本地可用的组合功能可以同时成立。[原产品规格](../stock-insight-v3/design/PRODUCT.md) · [修订决定](../stock-insight-v3/delivery/DECISIONS_AND_OPEN_ITEMS.md)
- **主动通知的当前实现在源码中可判定。** 11 月 23 日的 Windows 版本留下过 `shown` 回执。当前 `delivery._channel` 只选择配好的 ntfy 或未配置，桌面托盘负责开关和访问工作台。后续财报回放里与事件案件对应的 9 份研究通知都停在本地 `pending`。现版本送达要用新的接收端回执签收。[历史现场](../acceptance/2026-11-23-live.md) · [当前出口](../../stockinsight/delivery.py) · [回放投递结果](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/delivery/HISTORICAL_REPLAY.md)
- **宿主已经能做选择。** `proactive` 会过滤、排序、限制额度和分派，`agenda` 会生成议程，`question_sources` 会判定版本变化。普通案件提交写入收件箱和阅读版本，主动研究还有渠道发送条件。下一步要追踪同一目标在这几个决策点的结果。持续目标的正式文件条件是一个待回放的语义例子，仅靠看代码还无法判定用户遭遇过误报。[主动派工](../../stockinsight/proactive.py) · [提交与收件箱](../../stockinsight/research.py) · [Agent 决策评审](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/design/STOCK_AGENT_LOOP.md)
- **发布物有不同的时点。** 上一份实施评审记载历史全套运行 346 项、343 项通过、3 项跳过，当时还出现过旧客户端与新迁移的兼容问题。当前 `db.migrations()` 列出 17 步，个人桌面 MCP 对版本有专门检查。本文的结论对应当前工作树和本次测试子集，运行中的个人安装、账户状态另行验收。[历史实施记录](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/delivery/IMPLEMENTATION_REVIEW.md) · [迁移](../../stockinsight/db.py) · [个人连接](../../stockinsight/desktop_mcp.py)

## 本轮实测范围

**55 项隔离测试全部通过，耗时 8.449 秒。** 首次在 Windows 沙箱虚拟临时卷运行时，证据快照写入和文件原子替换报错，55 项中有 23 项报错。在正常 Windows 临时目录使用同一解释器、同一测试选择重跑后通过。测试创建临时数据并使用受控输入，未启动个人工作台或开通外部服务。

<details>
<summary>复现本次测试选择（PowerShell，在仓库根目录运行）</summary>

```powershell
$cases = @(
    'tests.test_insight_watchlist_monitoring'
    'tests.test_insight_sources_calendar'
    'tests.test_insight_goals'
    'tests.test_insight_memory'
    'tests.test_insight_journal'
    'tests.test_insight_backup'
    'tests.test_insight_delivery'
    'tests.test_insight_server_profile'
    'tests.test_insight_agenda.AgendaTests.test_ranked_real_inputs_scope_changes_and_immutable_replay'
    'tests.test_insight_agenda.AgendaTests.test_favorable_registered_cohort_suggests_only_a_hypothesis_and_only_owner_decides'
    'tests.test_insight_supplier.SupplierWatchTest.test_one_assistant_case_per_listing_public_sources_and_shared_health'
    'tests.test_insight_portfolio.PortfolioCalculation.test_design_example_same_dates_sign_and_contributions'
    'tests.test_insight_portfolio.PortfolioCalculation.test_missing_candidate_missing_unchanged_position_and_benchmark'
    'tests.test_insight_portfolio.PortfolioCalculation.test_private_store_mcp_permissions_and_stable_receipt'
    'tests.test_insight_questions.ReadingDeskTests.test_saved_scenarios_units_drilldown_trial_and_retry'
    'tests.test_insight_questions.ReadingDeskTests.test_checked_missing_and_mentioned_are_distinct_and_cited'
    'tests.test_insight_questions.ReadingDeskTests.test_private_reader_disconnected_retrieval_and_two_way_activity'
    'tests.test_insight_questions.ReadingDeskTests.test_reading_history_sources_and_verified_watch'
)
& .\.venv\Scripts\python.exe -B -m unittest -q @cases
```

</details>

**设计试用处在什么位置。** 仅对仓库内 `.stockinsight/research-trial/personal/research.sqlite3` 做只读聚合，未经过会执行迁移或回填的应用入口。读取前后文件大小、修改时间相同，无待合并的 WAL 或回滚日志。结果为 2 个不同问题、6 个阅读版本、0 个带试用序号的版本、0 条反馈。统计对象仅为该库。用户可能在其他工作区阅读过。其实际阅读、节省时间和通知偏好仍待本人反馈。[十条结果的纳入规则](../../stockinsight/questions.py) · [试用说明](../question-trial.md)

## 既有文档的分工

| 资料 | 继续采用的内容 |
| --- | --- |
| [初版事件设计](../../design.md)、[监测研究](../../monitoring-research.md)、[个人研究台](../../research-desk-design.md) | 前者保留事件融合的历史动机，后两者给出告警后阅读、来源独立性、静默日和人工对照的产品依据。 |
| [v3 产品](../stock-insight-v3/design/PRODUCT.md)、[A01–A19](../stock-insight-v3/delivery/ACCEPTANCE.md)、[后续决定](../stock-insight-v3/delivery/DECISIONS_AND_OPEN_ITEMS.md) | 七项产品职责、身份与权限、单机演进及基础验收。D18 补充组合范围。 |
| [v0.3 设计指南](../stock-insight-design-guide-v0.3/01-architecture-review-zh.md)、[Harness 审阅](../architecture-review-v0.3/HARNESS_ARCHITECTURE_REVIEW.md) | 两个循环、方法复用、来源权益和故障语义。早期工作树的文件布局和拟新增组件属于当时方案。 |
| [Guided Research 包](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/START_HERE.md)、[Agent 跨事件评测](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/design/AGENT_LOOP_EVAL.md) | 研究方法、历史财务核验与目标决策的子系统规格。50 条规格有逐项、部分覆盖的记录，产品级日用表现另测。 |
| [Windows 工作台](../windows-trial.md)、[问题试用](../question-trial.md)、[Linux 投运](../server-commissioning.md) | 入口、迁移、运行和恢复手册。用户承诺以对应版本、对应环境的实际回执为准。 |
