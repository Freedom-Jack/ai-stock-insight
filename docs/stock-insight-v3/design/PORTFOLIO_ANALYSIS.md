# 组合分析的边界与工具选择

2026-11-25 · 设计决定 D18 · 同一份冻结数据驱动本地研究台、CLI 和个人助手 MCP。首个用例是比较同一笔加仓的不同资金来源。

## 一次加仓分析需要几个工具

**首版保留一个 Stock Insight 组合分析入口、一段进程内计算，以及按需读取的一份持仓和行情。** 用户已经提供两份数据时，可以离线完成。若 Wealthfolio 覆盖持仓、候选证券和所需历史，Stock Insight 作为客户端只接它一个 MCP。一个服务可能需要按证券分几次读取，连接数和请求数分别计量。

| 用户问什么 | 谁负责回答 | 遇到重叠怎样选 |
|---|---|---|
| 我的真实账户上季度赚了多少？ | 从持仓账本读取它已算好的实绩，保留现金流、费用、币种与收益口径。 | Wealthfolio 能完整回答就直接返回。用今天的权重回测会回答另一个问题。 |
| 哪些持仓走势接近，谁贡献了最多波动？ | 已配置的分析器提供整份匹配的标准报告。已有来源满足要求时就用它，需要专门的相关性分组和波动贡献时可选 PortfoliosLab。 | 固定数据日期、收益定义、相关系数类型和再平衡规则，一次报告采用一个计算来源。 |
| 同样加 5,000 美元 LITE，用现金买和卖出 COHR 再买，各会怎样？ | Stock Insight 固定同一份仓位、行情和坏日样本，在本机一次比较原组合和两个方案。 | 只向上游索取缺少的输入。两个方案共享样本，省去为每个方案建立远端组合或各跑一套分析器。 |
| 如果云厂商缩减 AI 资本开支，哪些持仓会受影响？ | 研究流程提供有日期的客户、供应商或共同需求证据。组合计算接收有依据的逐证券冲击值或区间，计算账户影响。 | 股价联动可提示调查，业务关系需有披露支持。如果只有关系、缺少可信的冲击幅度，就交付受影响的持仓、依据和待验证的假设。 |

两款产品都能保存组合、查看收益。只指定一个地方维护真实仓位。若用户已在 PortfoliosLab 管理组合，做标准分析可直接使用其中的组合。若账本在 Wealthfolio，选用 PortfoliosLab 做标准分析时可传入一次性的标的和权重，省去在两家同步交易记录。[PortfoliosLab 的组合读取与临时组合分析](https://portfolioslab.com/docs/mcp/portfolioslab-mcp-overview)

Wealthfolio 的只读权限可读取持仓、已存价格历史和汇率。它也区分含真实现金流的账户收益与基于证券报价的收益。PortfoliosLab 的 `get-correlations` 使用 Spearman 秩相关，期限为 1、3、5、10 年或全历史。请求 63 个交易日的 Pearson 相关，或按 NVDA 最差 25 天选样，都需要另一种计算口径。两家文档描述的功能均须在所用版本和账户上验证。[Wealthfolio MCP](https://wealthfolio.app/docs/guide/mcp-server/) · [Wealthfolio 收益定义](https://wealthfolio.app/docs/concepts/performance-metrics/) · [PortfoliosLab MCP](https://portfolioslab.com/docs/mcp/portfolioslab-mcp-overview)

## 工具边界放在哪里

外部助手只需认识一个面向任务的操作。由 Stock Insight 做 MCP 服务端向助手提供它，并在需要读第三方时充当客户端。接入或上游版本变化时核对工具目录，只映射选中的操作。模型解释用户的情景和披露证据。收益序列校验、选取日期和计算损益都在同一个 Python 应用里完成。将来需要额外的尾部风险度量时，Riskfolio-Lib 可作为普通库调用。以后要独立部署、隔离权限或供其他应用直接使用时，再考虑给相应模块增加服务接口。[Riskfolio-Lib](https://github.com/dcajasn/Riskfolio-Lib)

```mermaid
flowchart LR
    chat["聊天客户端或本地界面"] --> desk["Stock Insight"]
    desk -->|拟议仓位| calc["本机组合计算"]
    snapshot["选定的本地快照或 Wealthfolio 只读数据"] --> desk
    evidence["已有披露及研究记录"] -. 按问题需要 .-> calc
    desk -. 单独请求标准统计时 .-> lab["可选分析器，如 PortfoliosLab"]
```

**实际仓位以选定的账本或用户快照为准**，包含估值时点、上市证券身份、报告币种、持仓市值和现金。新增仓位和资金来源是本次比较的输入，允许用户同时比较几种出资方式。账户总损失需要完整的金额基础，只有权重时可返回组合百分比。若变动金额和相关证券收益已知，仍可单独计算变动带来的美元差额。自选名单的成员和排序不表示持仓或权重。

**每项比较锁定一份行情版本。** 优先用已缓存且满足本次要求的数据，其次用已选来源。候选股票也须覆盖，并核对币种、交易日、拆股和股息口径。外币持仓要用同日汇率把收益换成报告币种。覆盖不足时报告具体缺口，可选另一条已配置且口径兼容的数据路线重新完成整项比较。计算库留在进程内，IBKR Risk Navigator 或 MSCI 可用于人工对照或未来替换整项能力。

## 首版操作及结果

`analyze_portfolio_change(snapshot_ref, alternatives, scenario, as_of)` 是只读研究操作。研究台的 Portfolio 页可导入本地快照、选择资金来源、运行比较并下载报告。每个方案列出按报告币种计价的有符号市值变动，包括现金。每个方案的变动合计为零，卖出与动用现金的金额须在可用范围内。ETF 按自身可交易价格参与回放，需要底层成分时再运行穿透分析。

例如，历史情景指定基准 NVDA、窗口 252 个交易日、选取跌幅最大的 25 天。

1. 按基准的交易日历，固定截止时点前已收盘的最近 252 个交易日。从价格计算这 252 个日收益时，还需窗口开始前的一个收盘价。若截止时点可得的基准行情有缺口，标记无法确定完整窗口的最差日期。数据齐全时，仅按基准收益从小到大选出 25 个日期，同收益时取较早日。原组合和每个方案使用相同的日期，当前市值独立应用到每一天。
2. 当日组合损益等于各证券市值乘该日收益之和。定义损失为带符号的损益取负，`新增损失 = 变动后平均损失 − 原组合平均损失`。正值代表风险增加，同时给出逐持仓的美元贡献。历史回放和前瞻情景分别标明方法、假设及对应期限。
3. 返回原组合和每个方案的损失、差额、贡献，以及样本日期、计价币种、行情和仓位时点、收益口径与覆盖缺口。有缺价的日期继续列在样本里。受影响的完整样本指标标为不可算，另有足够覆盖的方案或可独立计算的差额照常交付。

**私有数据的读取只属于组合分析入口。** 日志与普通研究回执使用引用、版本和覆盖状态，金额和持仓明细保存在该用户的本地结果中。获得组合分析权限的调用者可读取所请求的结果。若选用远端标准分析，按该路线的授权发送所需的标的与权重。原有 IBKR 名单读取仍只接收名单字段。已有研究 Bridge 会保存参数和返回对象，接入时需将通用回执与私有结果分开。[研究 Bridge](../../../stockinsight/bridge.py) · [名单契约](WATCHLIST_SYNC.md)

## 一笔交易的验收

以下是可手算的虚构行情。账户初始为 NVDA 20,000 美元、COHR 10,000 美元、现金 70,000 美元，选择 NVDA 最差的两天。日收益为收盘价格收益，现金收益、费用与滑点在这个练习里均取零。

| 交易日 | NVDA | COHR | LITE |
|---|---:|---:|---:|
| D1 | −10% | −9% | −7% |
| D2 | −6% | −8% | −4% |
| D3 | +4% | −18% | −30% |

| 方案 | D1 损失（美元） | D2 损失（美元） | 平均损失（美元） | 较原组合新增损失（美元） |
|---|---:|---:|---:|---:|
| 原组合 | 2,900 | 2,000 | 2,450 | 0 |
| 现金买入 5,000 美元 LITE | 3,250 | 2,200 | 2,725 | +275 |
| 卖出 5,000 美元 COHR 换 LITE | 2,800 | 1,800 | 2,300 | −150 |

D3 是 LITE 最差的一天，按 NVDA 选样应得到 D1、D2。删掉 D1 的 LITE 价格，应保留原组合的 2,450 美元并标出两个方案的缺口。完整离线输入的验收要求外部调用为零，两个方案共用一次日期选择。切换工具前，先在这套输入上验证定义、符号和归因，再用相同日期的真实行情对比直接连接分析器的结果。

## 实施顺序与后续扩展

### 已实现的入口

个人桌面助手通过 stdio 调用组合工具。HTTP 客户端使用现有研究凭证，并另以 `x-stockinsight-portfolio-key` 匹配服务端环境变量 `STOCKINSIGHT_PORTFOLIO_KEY`。这两个入口只接受当前研究台的冻结快照引用。快照和结果保存在研究台数据库旁边的 `portfolio/` 目录。历史回放、普通研究回执及名单接口保持各自的数据范围。

以下 PowerShell 命令使用当前用户的个人研究台。首次下载按交易日读取公开的全美市场数据和 Nasdaq 上市目录，仓位匹配在本机完成。行情落后于所需截止日期时，报告列出基准缺口。可以选定有收盘行情的截止日期并记录名单采集时间。重新分析已有快照可离线完成。

```powershell
$desk = Join-Path $env:LOCALAPPDATA 'StockInsight/personal'
$end = '2026-11-24T22:00:00Z'
$market = python -m stockinsight --data-dir $desk portfolio fetch-market --as-of $end | ConvertFrom-Json
$frozen = python -m stockinsight --data-dir $desk portfolio watchlist --archive $market.archive --as-of $end | ConvertFrom-Json
python -m stockinsight --data-dir $desk portfolio analyze $frozen.snapshot_ref --benchmark NVDA --count 25 --focus NVDA LITE COHR
```

已有仓位和行情时，用 `portfolio import FILE` 导入 JSON。版本 1 的输入需要 `version`、`kind`、`as_of`、`currency`、`position_source`、`return_basis`、`positions`、`calendar` 和 `series`。证券代码映射到报告币种市值，`CASH` 为报告币种现金。日历包括第一个收益日的前收盘，行情中的每个正数都是换成报告币种后的同口径收盘价或总收益指数。纯权重输入指定 `unit="weight"`，权重合计为 1，方案变动也用权重。发现代码复用时，`portfolio watchlist --aliases FILE` 支持为上市证券指定源代码、经过核实的首个交易日和出处。

历史回放用 `{"kind":"historical_worst","benchmark":"NVDA","window":252,"count":25,"focus":["NVDA","LITE","COHR"]}`。前瞻情景用 `{"kind":"shock","horizon":"one day","assumption":"illustrative","shocks":{"NVDA":[-0.15,-0.05]}}`。缺少冲击值的持仓会产生覆盖缺口。可用 `--alternatives FILE` 添加多组变动，例如 `[{"name":"swap","changes":{"COHR":-5000,"LITE":5000}}]`。报告记录完整或部分覆盖的损失、独立增量、近 63 日及选择窗口的日收益相关性、年化波动率和方差贡献。

选择 Wealthfolio 时配置 `WEALTHFOLIO_MCP_URL`、`WEALTHFOLIO_TOKEN` 并安装锁定的 `fiscal` extra。`portfolio wealthfolio --quote-source PROVIDER --basis split-adjusted-price` 读取当前账本，使用者需核对已存报价的复权口径。可用 `--account-id` 限定账户，`--include` 增加基准和候选股票。独立的 `portfolio standard` 可向已配置的 Wealthfolio 请求 `get_performance`，或向 PortfoliosLab 请求 `get-correlations`、`portfolio-analysis`。后者从 `PORTFOLIOSLAB_MCP_URL` 和可选 `PORTFOLIOSLAB_TOKEN` 读取连接信息，原样传递操作员选择的参数文件。测试以已发布工具契约和模拟账本验证读取、现金核对和汇率换算。真实第三方账户的连接状态取决于本机配置。[Wealthfolio](https://wealthfolio.app/docs/guide/mcp-server/) · [PortfoliosLab](https://portfolioslab.com/docs/mcp/portfolioslab-mcp-overview)

用 `portfolio recheck PREVIOUS_REPORT NEW_SNAPSHOT` 在更新后的快照上复验同一笔交易。系统沿用原资金来源、基准、窗口和冲击假设，列出仓位、覆盖状态和已经审核的关系证据的变化，并保留两个独立回执。

### 后续扩展

接入真实账本时，将冻结结果与已知现金、未持有的候选证券、复权数据和外币估值逐项对账。新增供应商时，用相同日期和证券比较覆盖、质量、耗时和价格，并写明由它替代的现有操作。

已有研究流程可以审核新财报带来的客户或供应商关系变化。组合复验读取已审核的证据并保留新旧快照。把某个具体情景设成自动提醒，还需要选择触发事件、通知范围及频率。[现有业务关系](../../../stockinsight/exposure.py) · [研究架构](ARCHITECTURE.md)
