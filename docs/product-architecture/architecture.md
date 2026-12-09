# 系统架构与数据契约

2026-11-29 · 待验收的目标架构 · [产品设计指南](README.md) · [实现基线](baseline.md) · [实施与验收](acceptance.md)

**核心选择是让同一个私人工作区对一项研究委托负责到底。** 问题、证据、研究版本和阅读进度都能跨会话保存。个人电脑和未来服务器使用相同的应用和记录。执行器可以替换，选择范围、验收结果、决定是否发送以及故障恢复由工作台掌握。以下按 C4 的系统、容器、组件逐层展开，最后单列部署。图中的容器指应用或数据存储，同一 Python 进程里的领域职责在组件图展开。[C4 图的层次](https://c4model.com/diagrams) · [C4 抽象定义](https://c4model.com/abstractions)

## 第一层 · 系统与外部世界

本图描述产品范围。箭头说明材料、请求或提醒流向谁。虚线表示需要用户选择的外部能力。

![系统上下文，列出投资者、名单、工作台、资料来源和通知渠道](figures/system-context.png)

<details>
<summary>查看 Mermaid 图源</summary>

```mermaid
flowchart LR
    person["个人投资者"]
    desk["Stock Insight<br/>个人研究工作台"]
    lists["IBKR<br/>管理选定的名单"]
    publicsrc["公共原始来源<br/>发行人、SEC、央行<br/>交易所、USGS"]
    tools["授权的外部服务<br/>行情、账本或推理"]
    assistant["个人助手客户端"]
    channel["私有通知渠道<br/>投递至用户设备"]
    lists -->|用户导出名单| person
    person -->|提供快照、委托与反馈| desk
    assistant -.->|领取、阅读、提交| desk
    desk -->|请求原件| publicsrc
    desk -.->|按用途调用| tools
    desk -.->|发送提醒| channel
    style desk fill:#dcece7,stroke:#367063,stroke-width:2px,color:#182e29
    style person fill:#e7eff8,stroke:#53738b,color:#1f303e
```

</details>

名单来源负责成员关系，用户把证券字段交给工作台。研究台持有主题、目标和本地资料。券商在服务端能独立授予的权限决定是否启用自动读取。一次组合分析另选私有输入，不扩张名单连接的权限。外部助手的账户计划和到达用户设备的观测由对应系统提供。[名单契约](../stock-insight-v3/design/WATCHLIST_SYNC.md) · [组合契约](../stock-insight-v3/design/PORTFOLIO_ANALYSIS.md)

## 第二层 · 运行的应用和数据放在哪里

图中展开一个工作区。实线为本机已有路径，虚线为按配置运行的路径。浏览器和助手是客户端。桌面 MCP 与工作台共享受约束的领域操作，stdio 进程可以直接打开指定工作区。公共来源和通知出口见第一层。

![容器图，标明主应用、MCP 连接器、工作区存储和可选阅读器](figures/containers.png)

<details>
<summary>查看 Mermaid 图源</summary>

```mermaid
flowchart TB
    browser["个人浏览器"]
    client["授权助手客户端"]
    subgraph product["产品边界"]
        host["主应用<br/>Python、FastAPI、前台调度"]
        adapter["本机 MCP 连接器<br/>Python、stdio"]
        sql[("工作区 SQLite<br/>委托、证据、版本与回执")]
        files[("本地文件<br/>许可保留的原件、私有组合")]
        reader["可选私有阅读器<br/>FastAPI"]
        replica[("阅读器 SQLite<br/>已发布版本与阅读活动")]
    end
    browser -->|回环 HTTP| host
    client -.->|stdio 工具调用| adapter
    client -.->|获准的 HTTP MCP| host
    host -->|事务与查询| sql
    host -->|校验并读写| files
    adapter -->|调用领域操作| sql
    adapter -->|读写获准结果| files
    host -.->|同步版本与活动| reader
    browser -.->|读取已发布版| reader
    reader -->|保存阅读活动与版本| replica
    style product fill:#f5f8f7,stroke:#97ada5,color:#213b32
    style host fill:#dcece7,stroke:#367063,stroke-width:2px,color:#182e29
```

</details>

- **主应用。** Windows launcher 与托盘管理应用生命周期。FastAPI 的 lifespan 为当前数据库取得调度锁，前台线程轮询来源、目标、研究请求、记忆、议程与交付。CLI 作为短时入口，可以导入名单、查阅版本或运行组合分析，调用同一套 Python 领域函数。单调度所有者允许浏览器、CLI 和 MCP 在合法事务内写各自负责的记录。[入口](../../stockinsight/__main__.py) · [Web 与工作线程](../../stockinsight/web.py) · [工作区调度锁](../../stockinsight/ownership.py)
- **状态与文件。** SQLite 保存关系和提交序号。许可留存的完整原件按内容哈希定位，部分来源只保留允许的字段、摘录和指纹。组合快照、报告另存在工作区的 `portfolio/`。备份按数据库快照核对引用及文件。恢复时还要能打开旧版本及其组成部分。[存储与迁移](../../stockinsight/db.py) · [证据](../../stockinsight/evidence.py) · [备份](../../stockinsight/backup.py) · [SQLite 在线备份语义](https://www.sqlite.org/backup.html)
- **助手。** 普通案件可用本地算子或获准的模型执行器。连接助手通过有范围的工具读选定来源、计算、提交。授权、预算、租约和验收留在宿主。本机个人 stdio 连接和普通 HTTP 研究凭证的数据范围不同，HTTP 的组合访问另校验组合凭证。[个人 MCP](../../stockinsight/desktop_mcp.py) · [HTTP 工具面](../../stockinsight/assistant_mcp.py) · [案件执行器](../../stockinsight/executor.py)
- **阅读器。** 订阅已选择的版本、摘录和缩减的情景数据，拥有自己的数据库。主机离线时可读已发布版，读者可登记请求。两端恢复连接后交换活动。默认发布研究范围，私人桌面和组合需要单独配置。完整行情留在研究工作区。每个阅读库对应一个发布工作区。[发布同步](../../stockinsight/question_sync.py) · [阅读器](../../stockinsight/question_reader.py)

## 第三层 · 主应用内部由谁做决定

这是目标职责图。实线已有相应调用或数据依赖，虚线是本次最需要验证的改进，即让派工、阅读排序、交付资格对同一份当前委托作出一致解释。节点对应同一主应用中的组件。

![组件图，标明委托、采集、主动选择、研究、阅读与交付的归属](figures/components.png)

<details>
<summary>查看 Mermaid 图源</summary>

```mermaid
flowchart TB
    intent["关注范围与委托<br/>universe、goals、guidance"]
    collect["来源与覆盖<br/>monitor、evidence、supplier"]
    decide["主动选择与议程<br/>proactive、agenda"]
    research["调查与验收<br/>research、assistant、methods"]
    memory["证据依赖与复盘<br/>memory、gaps、journal"]
    portfolio["组合比较<br/>portfolio"]
    publish["问题版本与阅读<br/>question_sources、questions"]
    send["外发与回执<br/>delivery"]
    intent -->|名单与适用来源| collect
    intent -->|范围、目标版与预算| decide
    collect -->|事件版、来源与缺口| decide
    decide -->|调查或确定性检查| research
    research -->|主张与引用| memory
    memory -->|受影响主张与未解问题| decide
    research -->|接受的结果| publish
    portfolio -->|冻结的情景结果| publish
    publish -->|符合约定时排队| send
    decide -.->|本题优先级与静默理由| publish
    intent -.->|发送时复核当前委托| send
    style decide fill:#dcece7,stroke:#367063,stroke-width:2px,color:#182e29
    style publish fill:#dcece7,stroke:#367063,stroke-width:2px,color:#182e29
```

</details>

| 决定 | 当前责任与复用点 | 目标规则 |
| --- | --- | --- |
| 哪些东西值得监测 | `universe.import_snapshot` 管成员，`goals.reconcile_sources` 配置来源，`exposure` 管经审核的业务关系，`sources_calendar`、`supplier` 处理适用的来源。 | 工作为到期范围服务。可以在有限额度内发现相邻线索，扩大长期名单或采用关系要有明确依据和操作。共享宏观或供应商来源尽量只取一次。 |
| 此刻做什么 | `research.ask/continuation` 处理即时问题，`proactive._discover/_claim` 处理事件和到期工作，`agenda._rank` 提供下一调查建议。 | 先看目标版本、期限、用户上次复核和当前覆盖。可直接答、核实一项、调用一种方法、等待、提出问题、静默更新或结束。等待留下下一来源或复核时间。并存任务记录哪个被推迟。 |
| 如何研究，什么算完成 | `research.validate/submit` 校验普通案件，`assistant.accept` 校验助手作业，`methods` 与 `goal_threshold` 承担可复算工作，`portfolio.compare_for_desk` 比较冻结方案。 | 记录用途、时点、来源版本与成本。模型提出解释和反证，宿主核验读取过的段落、计算输入、版本、权限和租约。额度或数据用尽可提交有边界的部分结果。 |
| 哪些旧结论要重开 | `memory.dependencies/tick`、`gaps` 和 Journal 保留依赖、仍缺的能力及用户笔记。 | 修订只影响依赖旧材料的当前判断。当时的版本仍可回读。经用户采纳的偏好和方法带生效范围，普通点击不足以改变以后所有目标。 |
| 怎么读、何时提醒 | `question_sources` 投影不同生产者的结果，`questions` 保存版本、复核、反馈与等待条件。主动研究、供应链等生产者按各自规则向 `delivery` 排队。 | 优先处理已复核结论的实质更正和明确到期义务，其次是影响当前答案的新证据，再次是可延后的线索。可比较的同级项看期限及上次复核进度。出处重复放历史，持续缺口记录下次复查。外发前再核对范围、条件和既有回执。 |

**需要验证的接缝。** 助手阅读版本以 `case_id` 为题，目标报告以目标、事件及证券组合为题。单个 ticker 不足以判断两个案件是否属于同一委托。`questions.resolve` 会核对同题、较新版及新增段落或情景，具体观察条件的语义还依赖调用者。先用“等正式结果”和“见初报就提醒”跑当前策略，在原责任模块补足可复现的偏差。已能从旧记录重建的关联直接复用。[版本构造](../../stockinsight/question_sources.py) · [观察条件](../../stockinsight/questions.py) · [现有 Agent 设计](../stock-insight-guided-research-2026-11-26/stock-insight-guided-research-2026-11-26/design/STOCK_AGENT_LOOP.md)

**预算落在可执行的动作上。** 当前长期目标的事件调查额度默认为每个 UTC 日 3 次，可选 1–12 次。主动派工另有全局每日 24 次事件尝试上限。模型单次运行还有请求、输出和墙钟限制。评估阅读排序时，先固定这些现有边界，记录因额度延后的事项、原期限及恢复时间。采集轮询、事件调查、用户主动提问分别计量。[目标额度](../../stockinsight/goals.py) · [全局领取与用量](../../stockinsight/proactive.py) · [推理预算](../../stockinsight/executor.py)

## 数据归属与跨入口契约

| 权威记录 | 身份与关联 | 读写和变更原则 |
| --- | --- | --- |
| 名单、公司、上市证券、主题、关系 | 每份外部名单保持来源身份。同一公司可有多个上市证券。敞口关系带证据和适用日期。 | 用户或获准导入写名单快照。部分、空或异常删减走候选复核。退出成员关系保留既有研究，其他有效名单仍可继续覆盖。 |
| 委托、期限、事件 | 长期 `goal_id` 下有多份计划版本，一份计划可以产生多个截止和派工。同一事件可以先预告、后修订。一次性提问可直接建立案件。 | 改目标结束旧版并处理在途工作。区分报告须在何时完成、何时开始检查、交易所日历与报告时区。记录错过与实际完成时间。 |
| 来源与证据 | 区分事件发生、原件发布、实际收件、研究截止、用户复核时间。引用指向具体来源版本及段落或单元格。 | 来源适配器声明保留和用途。历史回放另记模拟揭示时间与真实取得时间。禁止把事后拿到的共识当作当时可用基准。转载保留出处和原始来源关系。 |
| 案件、工作、主张 | 普通链为 `cases → jobs → runs → briefs`，另有关联的工具回执、引用和计算。主动链有 `goal_dispatch`、`assistant_jobs`、`method_reports`。 | 保留各类原记录与旧链接。接受时核对工作身份、基础版本、冻结读集和幂等键。遇到并发修订，拒绝覆盖新结论或保留待协调草稿。[普通案件](../../stockinsight/research.py) · [助手案件](../../stockinsight/assistant.py) |
| 问题与阅读版本 | 一个问题有多份不可变 `edition`。一个版可来自简报、目标检查、组合或独立发布。追问固定到 `question + edition + section`。 | 阅读版保存当时可见的内容。显式复核推进该问题的进度。目标设计允许不同委托共享证据和计算，各有独立的提醒义务。 |
| 组合快照与情景 | 快照引用绑定持仓或等权模型、币种、时点与行情口径。保存资金来源、样本、覆盖、结果引用。 | 由用户选中的账本或快照提供私有输入。所有方案用同批日期，缺价只使受影响指标不完整。换快照生成可比较的新结果。普通研究无法借该能力取得账户明细。 |
| 注意力、交付、人的决定 | 研究版记录 `changed/lead/open/gap/quiet`。通知有自己的键与尝试。Journal 的判断、意图、自报行为和复盘归用户。 | 研究接受、本地可读、渠道接受、设备收到、显式复核、用户认为有用分别取证。投递不明保留原尝试，用户反馈只在其同意的范围用于更新策略。 |

**跨入口最小交接内容（提议）。** 对需要持续处理的事项，能从现有记录取得委托与版本（若有）、案件或问题、来源版本与可知时点、上次复核、这次决定及简短原因、下一触发和交付引用。普通计算可以只有原请求、输入、公式和结果。首先做只读关联。若某个必要字段无法从现有记录重建，再补到负责该决定的记录。旧数据缺失的引用标为未知。[数据契约](../stock-insight-v3/design/DATA_AND_TOOL_CONTRACTS.md)

**新增工具有既有入口。** 生产者可用 `publish_finding` 提交稳定的问题键和运行键、截至时点、材料引用、变化理由及下一检查。按公司和期间比较一个主题时，已有网格区分“原文提及”“查过且未提及”和“资料缺失”。选外部工具前先核对标的覆盖、单位与时点、保留和模型使用权益、请求上限及失败后的部分结果。只有输入获准才能发出。一个已有算子能按相同口径复算，就继续复用。[发布契约](../../stockinsight/question_findings.py) · [阅读与趋势格式](../question-trial.md) · [来源用途检查](../../stockinsight/evidence.py)

**崩溃可能发生在两次写入之间。** 普通案件在受理事务中写简报、引用、收件箱和阅读版。组合入口先保存带内容引用的文件，再用 SQL 事务发布阅读版。对后者的实施目标是用同一输入重试后得到一份可读结果和一个版本，保留文件存在而投影尚缺时的恢复路径。唤醒助手的 `research.requested` 与提醒用户的通知使用不同的回执。远端接收无法与本地事务一起提交，发出后失去应答时只记录“不确定”，不能据此再发一次或重新跑研究。[案件受理](../../stockinsight/research.py) · [组合发布](../../stockinsight/portfolio.py) · [助手唤醒](../../stockinsight/assistant_events.py) · [通知尝试](../../stockinsight/delivery.py)

## 动态行为 · 四种不同结局

| 情境 | 关键动作与用户看到的终态 |
| --- | --- |
| 只有用户问题，没有新事件 | 同一版快照上比较用现金加仓与卖股换仓。Portfolio 返回数值和缺价，结果发布到私人问题。用户在一项方案上追问，下一次会话读回相同选择。无需建立长期目标。 |
| 有新事件，没有必要立即打扰 | 来源检查保存供应商地震观察，适用的关系把线索连到公司。同一公告的转载复用原件，正式运营披露尚缺。工作台可把已核实事实留在 Today，给等待运营影响的委托留下下一次检查。 |
| 旧结论被更正，两个目标同时在等 | 一次采集得到初报或正式数。对已读初报的用户，核对实质差异。对只等正式数的委托，检查季度与来源身份。记录每题的选择。已接受且正在发送的事项恢复其原来的交付状态。 |
| 用户离线时义务到期，回来后改目标 | 在原始截止处留下错过和实际覆盖，恢复后只补仍有价值的研究。对新版目标重新判断待发事项。一个到期缺口可能需要出现在 Today，另一个过期提醒可以终止。Status 能解释两者。 |

## 部署视图 · 从 Windows 日用到单机常驻

下图的两个主机对应前后两个阶段。虚线表示停旧调度后的单次迁移，实线表示部署后的运行连接。日常工作区和试用工作区各自保有自己的数据。服务端投运条件单独验收。

![部署图，标明 Windows 与 Linux 的工作区交接、独立观察端及异机备份](figures/deployment.png)

<details>
<summary>查看 Mermaid 图源</summary>

```mermaid
flowchart TB
    subgraph windows["Windows 个人电脑 · 初期"]
        desktop["桌面宿主与前台调度"]
        current[("个人 SQLite 与工作区文件")]
        desktop -->|读写| current
    end
    subgraph linux["Linux 单节点 · 交接后"]
        service["systemd 管理主应用"]
        active[("恢复后的工作区<br/>SQLite 与文件")]
        service -->|读写| active
    end
    observer["独立健康观察端"]
    archive["异机备份与恢复位置"]
    subscriber["用户的接收设备"]
    current -.->|停旧调度、验证并恢复| active
    service -->|心跳| observer
    active -->|验证备份| archive
    service -->|经私有渠道提醒| subscriber
    style windows fill:#f5f8f7,stroke:#97ada5,color:#213b32
    style linux fill:#f5f8f7,stroke:#97ada5,color:#213b32
    style service fill:#dcece7,stroke:#367063,stroke-width:2px,color:#182e29
```

</details>

| 阶段 | 运行契约与降级 |
| --- | --- |
| Windows 个人桌面 | 正式桌面默认回环端口 8765，研究试用为 8770，同一托盘进程可承载两个独立工作区。关闭浏览器仍可采集，睡眠、断网或退出期间按实记录。未启用外部渠道时版本留在本机。模型不可用时保存证据、可交付的确定性结果和待办。 |
| 升级或更换执行器 | 由拥有工作区生命周期的宿主升级迁移，连接器读版本再操作。先以副本查旧报告、复核进度、来源哈希与待发记录，切换后复核一次。回退使用兼容软件和经验证快照，清点切换后的新写入，恢复时重新核对已发消息。 |
| Linux 全天运行 | 单节点复用同一应用。先确认旧调度已退出，再恢复数据库、文档及组合文件，另配凭证、名单输入、允许的渠道及健康观察。阅读器可运行在独立供电的私有主机。读者离线提交的活动待同步，无需取得研究调度权。 |
| 失效与隐私 | 来源限流遵守重试和额度，过期数据标记缺口。无凭证、用途或剩余额度时停止该分支。私有账本和日记限授权面，外部通知只需通用提示。备份覆盖仍可读取的私有资料，保留期限、备份访问及将来删除后的副本处理需在选定介质上确定。 |

当单机的实际队列等待时间、恢复时限或权限隔离无法满足可验收目标时，再用数据决定是否拆出进程或更换存储。当前最早能改变决策的证据，是同一时段多目标的处理记录、当前渠道的独立回执和一次完整恢复。[备份与投运手册](../server-commissioning.md) · [分阶段门槛](acceptance.md)
