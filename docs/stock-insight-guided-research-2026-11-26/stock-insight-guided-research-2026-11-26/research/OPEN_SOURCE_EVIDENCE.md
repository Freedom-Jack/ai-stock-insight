# 热门开源项目核查与复用证据

查阅日期：2026-11-26，America/New_York。检索开始时钟为 2026-11-27 04:32:20 UTC，即纽约 2026-11-26 23:32:20。下列 GitHub 数量来自本轮直接读取 GitHub REST repository API；文件核查固定到所列提交。本文没有安装或执行这些项目，没有验证实际投资表现。

## 1. 结论与证据等级

最值得改变原计划的发现是 **TradingAgents 已于 2026-11-24 发布 1.0 架构，并于 11-25 发布 1.0.1**。当前版本是 TypeScript 金融研究 CLI，具有研究 skills、独立专家上下文、数值计算、结果证据存储、会话恢复和有界 headless 调用。不能沿用旧版 Python/LangGraph 多空辩论 demo 的描述，也不能再把“研究方法库、计算器、证据 ID、会话恢复”当成必须从零自建的差异点。[TA-01–TA-12]

推荐比较顺序（本研究判断，不是第三方证明）：先把 TradingAgents 当作研究执行器和方法库的可替换候选；OpenBB 当作数据适配层；需要明确交易规则回测时才引入 LEAN；需要预测因子/模型实验时才引入 Qlib。Stock Insight 继续承担用户目标、误概念纠正、跨入口结论门槛、事件案件、常驻调度与交付义务，并先检查现有实现是否已经具备这些职责。

证据等级：

- **源码可见**：已读固定提交的实现，能指出其机制；不代表已运行验收。
- **官方文档说明**：有官方使用文档，但本次未实测。
- **本次未找到**：在所列源码/文档/工作流范围中未找到支持；不是证明项目所有分支或私有产品都没有。
- **不直接相关**：项目主要解决另一个层面的任务，不宜按同类产品打低分。

星标和 fork 只用于确认公开关注度，不能替代活跃用户数、质量、成熟度或收益证据。TradingAgents 的累计星标横跨旧架构，尤其不能据此证明发布两天的 1.x 运行成熟。

## 2. 关注度、活动与许可快照

| 项目 | 本轮 API stars / forks | 最近 repository pushed_at（UTC） | 检查分支的提交日期（UTC） | 固定提交 | 实际 LICENSE |
|---|---:|---|---|---|---|
| OpenBB / Open Data Platform | 75,781 / 7,909 | 2026-11-25 23:26:06 | 2026-11-18 21:11:39 | `f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd` | Apache-2.0；当前 LICENSE 明说所有仓库文件适用。API license 字段仍是 NOASSERTION，不能据此写成许可不明。[OB-01–03] |
| QuantConnect LEAN | 22,742 / 5,465 | 2026-11-25 21:05:21 | 2026-11-25 19:52:44 | `65e09859fae6287e9e70ae7fcce3ff478ea2fdb0` | Apache-2.0。[LE-01–02] |
| TradingAgents | 123,861 / 23,721 | 2026-11-25 07:27:54 | 2026-11-25 06:36:19 | `121265d18d467ac717f7af99cb0d669c15d2e73c`；tag `v1.0.1` 指向同一提交 | Apache-2.0。[TA-01–02] |
| Microsoft Qlib | 50,619 / 7,978 | 2026-11-04 22:48:24 | 2026-10-08 10:15:27 | `54355232463878d2eebb91fe0ee5fa7fa1f5976c` | MIT。[QL-01–02] |

四仓库 API 均为 public、archived=false。`pushed_at` 与默认分支 HEAD 提交日期含义不同，因此同时列出，不用其中之一伪装另一项。

版本注意：OpenBB 现官方仓库转到 `openbq-org/OpenBB`；检查的 Python 元包 pyproject 为 5.0.0，旧版 AGPL 发布物不能自动当成新许可。仓库 latest release API 指向 ODP Desktop，不应拿它充当 Python 包版本。LEAN 的 latest GitHub release 对象仍指向旧发布，实际默认分支持续更新，不能仅凭 release 对象判断停止维护。Qlib `v0.9.8` 发布说明已包含相应安全更改，README 某些措辞仍称 unreleased；集成时应固定 tag/commit 并以该版本文件为准。[OB-03, OB-07, LE-01, QL-03]

## 3. 按 Stock Insight 需求比较

| 维度 | TradingAgents 1.0.1 | OpenBB ODP | LEAN | Qlib |
|---|---|---|---|---|
| 新手意图澄清、错误前提纠正 | 源码有歧义澄清提示、工具拒绝、局限说明；本次未找到系统化误概念分类与跨入口硬门槛。headless 提示允许合理假设。[TA-04,06] | 数据平台；不直接提供用户投资意图分类。[OB-04–06] | 算法引擎；不直接相关。[LE-03] | 量化研究平台；不直接相关。[QL-04] |
| 研究方法 | 16 个 Markdown skills，包括财报、估值、组合、反证和情景；方法须审阅后复用。[TA-03,09] | 丰富数据与分析接口、MCP 工具发现/流水线；不是完整个人投资政策。[OB-04,06] | universe/alpha/portfolio/risk/execution 分工清楚，服务可执行策略。[LE-03] | 数据→模型→评估 workflow；适合因子与预测研究。[QL-04] |
| 证据、时点、版本 | 结果 ID、输入依赖、source/as_of、会话提交与恢复源码可见；不是完整金融 point-in-time 保证。[TA-05,07,10] | OBBject 有 provider/warnings/extra，财务标准模型有期间；统一原文定位及历史可用时点仍需适配器补齐。[OB-04–05] | 回测时间轴和数据机制；不是原文研究证据账本。[LE-03–05] | recorder 保存实验参数/产物，PIT 数据设施可用；给定示例数据不能当作美国财报权威时点库。[QL-05–07] |
| 确定性数值计算 | calc/风险/估值/组合工具与结果引用，输入/输出 schema 检查可见。[TA-06–08] | 规范化数据和分析工具；schema 不等于经济语义正确。[OB-04–06] | 费用、滑点、成交及绩效模型；模型需正确配置。[LE-04–05] | 信号统计、回测和组合分析；需合法数据切分与成本设置。[QL-04–05] |
| Eval | 公开当前 CI 以构建、类型、lint、stub smoke 为主；有决策后固定窗口观察，但本次未发现完整研究正确性/误概念 eval。[TA-11–12] | 可见 fetcher 分阶段检查；不是端到端投资研究 eval。[OB-05] | 回归测试与现实交易模型，适合作为数值策略评估后端。[LE-04–05] | 明确 train/valid/test、信号分析和回测记录；不是 LLM 研究质量评测。[QL-04–05] |
| 告警、持久运行 | 本地 append-only session、恢复、运行限额可见；本次未找到常驻事件订阅、漏跑追偿和通知回执闭环。[TA-03,10,13] | API/MCP 服务不等于事件监控与交付承诺；本次未找到该闭环。[OB-06] | 定时事件、Object Store；官方通知服务限 QuantConnect Cloud，不能说本地引擎自带同等通知服务。[LE-06–07] | 在线模型滚动/更新模块；不是用户新闻提醒系统。[QL-08] |
| 下单边界 | 官方明确研究与回答，不下单。[TA-03] | 此次检查的数据层不需要券商下单接入。[OB-04,06] | 同时支持回测和实盘，可只采用回测；不必接券商。[LE-03–05] | 量化建模/策略执行研究；不能把研究示例说成完整可用券商交易产品。[QL-04,08] |

## 4. TradingAgents：值得复用的真实组件和缺口

### 4.1 已看到的实现

- `src/tools/evidence-store.ts`：每条结果有 `id/turn/run/step/call/tool/args/payload/inputs/provenance`；拒绝在取消或关闭的 turn 发布；恢复只带回已提交 turn 的记录。
- `src/tools/tool.ts` 与 `registry.ts`：输入和输出 schema；compute 引用先解析成此前结果，再验证参数；`execute(..., allowed, ...)` 确实检查工具 allowlist；不同数据错误（无数据、权限、配额、不可达等）保持区分。
- `src/tools/calc.ts`：命名输入和结果引用参与确定性表达式计算；这可减少模型手算或重抄数值。
- `src/tools/statements.ts`：季度/年度、起止日期、单位、filing accession、accepted_at 文本及第四季来源说明；足以借鉴金融数据契约，但应独立校验上游供应商语义。
- `src/engine/session.ts`：append-only session 和 turn commit；崩溃未结束的一轮可显示但不会自动作为已完成对话续写。它是会话恢复机制，不等于某个事件案件已经可靠送达用户。
- `src/headless/run.ts`：JSONL 事件流、取消处理、独立 exit code（completed 0、failed 1、capped 3、cancelled 130）；有界子进程适配有清晰入口。
- `specs/skills/`：16 个方法。财报 review 明确承认没有财报前的 consensus 历史，不能拿当前 consensus 装成当时预期；组合 review 明确自己的历史窗口与每日再平衡假设。

上述均为源码可见，没有在本次研究中执行验证。[TA-05–10,13]

### 4.2 不应误读的保护范围

1. **skill 的 `allowed-tools` 不是权限强制。** 官方 usage 明确该字段会被接受，但不会限制工具。运行时 `ToolRegistry.execute` 的 `allowed` 才是工具调用限制。[TA-03,06]
2. **引用存在不等于结论被引用支持。** `engine.ts` 在 `turn.completed` 上附 `missingCitations`；该分支并没有因此拒绝完成。最终渲染还会省略找不到来源的引用标记。Stock Insight 如需要“缺证据不得完成”，应在自己的结果接收边界实施，不能只信 exit code 0。[TA-07]
3. **主 prompt 的规则不是完整经济语义检查。** 现有提示会要求窄问题少做、工具失败说明缺失、把资料视为数据；对用户明确请求评级则允许回答。未看到统一新手误概念分类器或每类结论资格政策；这是已检查文件范围内的结论。[TA-04]
4. **固定窗口观察不是完整交易回测。** `settlement.ts` 采用决策之后首个最终收盘价，默认观察 5 个交易日，以 SPY 比较；`alpha` 字段只是标的回报减基准回报，没有费用、仓位路径或风险因子调整。源码本身也称它为初期观察，不是原决策期限的裁决。接入后应叫“窗口相对回报”，不能包装成策略 alpha 已证实。[TA-11]
5. **复制方法也需要专业评审。** `thesis-review` 中“与 consensus 一致就没有 edge”可用于追问差异化认识，但不应升格为普遍硬规则：获取市场风险溢价的目标本来就不需要宣称 alpha。`portfolio-review` 的每日再平衡历史模型也不等于用户实际组合。应保存 upstream 内容、改动说明和方法版本。[TA-09]

### 4.3 当前测试证据的实际范围

核查了完整固定提交文件树、package scripts、`.github/workflows/build.yml`、`release.yml` 和 `scripts/smoke.sh`。当前公开 build 流程为安装、typecheck、lint、compile、smoke；smoke 检查可执行文件版本/help、固定回答的 OpenAI-compatible stub、以及未自动加载当前目录的 `.env`/`bunfig.toml`。release 还包含 Linux/macOS 安装与校验和检查。

本次未找到针对财务数字、引用蕴含、时间泄漏、新手错误前提纠正或收益有效性的公开系统评测套件。不能由此推断团队没有私有测试，也不能用旧论文或旧 0.x backtest 自动为新 1.x 实现背书。[TA-12]

### 4.4 三条复用途径（建议，不是立即实施）

| 方案 | 可复用内容 | 集成/替换成本估计 | 保留和增加的工作 | 判断 |
|---|---|---|---|---|
| A. 采用并审订方法定义 | `specs/skills/*/SKILL.md`、专业 agent 说明；不需运行其模型或订阅 | 低；术语/工具名映射、去除不适用假设、补 acceptance criteria；每次上游变化人工 diff | Stock Insight 执行器、数值工具、案件/调度保持现有；增加出处/版本/许可证记录 | 最适合立即进入设计文档的复用候选；先选财报 review、thesis review、portfolio review |
| B. 作为有界外部研究执行器 | `tradingagents -p ... --json --limit ...`，现成工具/计算/证据/会话 | 中；Python host↔子进程、事件映射、超时取消、session/case 对应、证据导入与结果资格检验；替换可控，前提是 host 只依赖自有契约 | host 管意图纠正、入口政策、时点限制、定时监控、重试、通知回执；不要让外部 worker 直接改 authoritative case/portfolio | 值得用同一组固定案件做候选验证；不必先把所有内部工具再造一遍 |
| C. 整体采用或深度 fork runtime | TypeScript engine/store/CLI/agents/data 全栈 | 高；与已有 Python host、记忆、工具、UI 和调度发生职责重叠；内部 API 的稳定承诺未见 | 仍要补我们要求的统一结论门、事件/交付闭环；承担上游升级和供应商契约变化 | 当前不建议默认路线；若候选验证表明大部分需求已满足，再做取舍 |

成本是相对工程判断，不是工期报价。方案 B 目前原版 CLI 能选择模型供应商，不强制某家模型订阅；但**内置 statements/filings/news/macro 等数据路由仅 Tauric**，报价与日线有 Yahoo fallback，预测市场走 Polymarket。若换成已有 OpenBB/SEC 数据，源码 factory 的 `providers` 注入点可供改造，但并非文档承诺的 CLI 任意插件 API；额外适配成本不能省略。[TA-14]

当前发布二进制列 Linux/macOS；原生 Windows 未列在已读安装文档和 release build matrix。用户现有 Windows 试用版若通过 WSL/独立服务调用，需要单独验收进程生命周期、路径和通知桥接，不能说直接零成本兼容。[TA-15]

许可边界：这里记录源码许可 Apache-2.0。复用时保留适用版权/许可/NOTICE及修改说明；数据供应商访问和再分发权不由源码许可证授予。本次没有核查 Tauric 服务价格或数据订阅条款，因此不填写未经验证的月费。

## 5. 另三项的可借组件、成本与限制

### OpenBB：优先作为可替换数据适配层

源码入口：`openbb_platform/core/openbb_core/provider/abstract/fetcher.py`、`.../app/model/obbject.py`、`.../provider/standard_models/`；MCP 入口：`openbb_platform/extensions/mcp_server/README.md`。

可借：provider 抽象、标准化财务/行情输出、provider/warnings/metadata、Python/REST/MCP 暴露。当前 MCP 文档还有按需工具发现、工具类别限制、执行前验证 pipeline，直接关系到“不要把所有 tool 都塞进 prompt”。

建议：现有数据接口外加薄 adapter，先选少数目标 endpoint。成本低到中；供应商字段、原始证据定位、历史时点、重述与许可差异是主要成本。不要把 `as_of`、filing 原文、单位语义想当然认为每个 provider 都统一正确。当前标准 `IncomeStatementData` 共同字段只有 period_ending/fiscal_period/fiscal_year，其他字段由 provider 补充，可见“有标准模型”不等于所有 provider 具有同样口径。[OB-04–06]

### LEAN：当明确要验证可交易策略时使用

源码入口：`Launcher/Program.cs`、`Algorithm/QCAlgorithm.Framework.cs`、`Common/Orders/Fees/`、`Common/Orders/Slippage/`、`Engine/Results/BacktestingResultHandler.cs`、`Tests/RegressionTests.cs`（均在所列提交树可见）。

可借：用既有引擎做时间驱动回放、交易费用/成交/滑点建模、组合和风险模块；不自行构建回测撮合引擎。成本中到高，主要是策略规则化、数据导入、C#/Python runtime/Docker 和现实模型配置；不是简单给 LLM 一段自然语言就得到有效结果。

限制：官方默认 brokerage model 的滑点为零；默认 backtest 成交模型一般假定完全成交，部分成交需定制。因此“用了 LEAN”不能自动写成已解决所有交易现实性。Cloud notifications 与本地 LEAN 区分；本地无需接券商也能只做回测。[LE-03–07]

### Qlib：当研究目标成为因子/模型实验时再接入

源码入口：`qlib/workflow/recorder.py`、`qlib/workflow/record_temp.py`、`qlib/data/pit.py`、`scripts/dump_pit.py`、`examples/workflow_by_code.py`。

可借：experiment→run 记录、参数/产物/指标、signal analysis 和 portfolio backtest；按时间切分 train/validation/test、滚动训练的配置范例。成本中到高；数据格式、特征/label、模型训练与策略假设工作量显著。只需要记录 LLM case eval 时，借其实验记录设计即可，不必引入整个 MLflow/Qlib 栈。

限制：官方 PIT 示例来自中国市场 Baostock；文档说明缺 publication date 时采用季度45日/年度90日的日历偏移，因此不能把示例当作严格美国原始披露时点证据。在线 serving 还依赖用户持续更新数据；官方该文档说明支持日预测更新，但受公共数据限制不支持其中的次日订单生成。Qlib 的“order execution”研究模块不等价于已接好券商的自动交易系统。[QL-04–08]

## 6. 对 Codex 工作范围的实际影响（建议）

1. 在新增通用数据 connector、基础计算器、研究方法文本或完整研究 loop 前，先列明现有项目实现、可复用候选、实际缺口与替换边界。
2. 单独形成 TradingAgents v1.0.1 适配/采用决策记录；以同一证据、同一时点、同一用户问题比较当前执行器与候选，区分“只换方法定义”和“换整个执行器”。
3. 新手纠错与任务分类先从用户真实反例建设：利润增长→股价一定涨、当前 consensus→历史预期、会计收入→现金流、公司好→价格便宜、工具成功→结论成立。不要把所有正常提问都强制变成完整投资计划。
4. 外部执行器返回只能是待接收的研究产物。完成资格、引用支持、确定性复算、历史时点、账户只读和通知状态仍按 host 的契约验收。
5. 不因采用一个名为 TradingAgents 的项目而开启自动下单，不因引入 LEAN 而改动用户既有监控优先定位。

## 7. 声明—来源登记表

所有 URL 于以上查阅日期读取。固定提交路径可复查；`API` 表示直接读取 GitHub REST JSON；`code` 表示读取源码；`docs` 为官方文档。未执行软件验证。每项来源只用于表中所列窄结论。

| ID | 支持的声明与证据类型 | 一手 URL |
|---|---|---|
| OB-01 | 仓库身份、stars/forks、push、archive状态；API | https://api.github.com/repos/openbq-org/OpenBB |
| OB-02 | 固定HEAD；API | https://api.github.com/repos/openbq-org/OpenBB/commits/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd |
| OB-03 | 当前实际Apache许可；license | https://github.com/openbq-org/OpenBB/blob/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd/LICENSE |
| OB-04 | OBBject provider/warnings/extra与结果；code | https://github.com/openbq-org/OpenBB/blob/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd/openbb_platform/core/openbb_core/app/model/obbject.py |
| OB-05a | transform/extract/transform与测试入口；code | https://github.com/openbq-org/OpenBB/blob/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd/openbb_platform/core/openbb_core/provider/abstract/fetcher.py |
| OB-05b | 共同财报模型字段；code | https://github.com/openbq-org/OpenBB/blob/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd/openbb_platform/core/openbb_core/provider/standard_models/income_statement.py |
| OB-06 | MCP发现、pipeline、schema、类别控制；docs | https://github.com/openbq-org/OpenBB/blob/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd/openbb_platform/extensions/mcp_server/README.md |
| OB-07 | 检查源码中Python元包5.0.0和依赖；code | https://github.com/openbq-org/OpenBB/blob/f0f1852b96dd3fc4d5868f8863cbe053ff49c6cd/openbb_platform/pyproject.toml |
| LE-01 | 活动、stars/forks；API | https://api.github.com/repos/QuantConnect/Lean |
| LE-02 | Apache许可；license | https://github.com/QuantConnect/Lean/blob/65e09859fae6287e9e70ae7fcce3ff478ea2fdb0/LICENSE |
| LE-03 | 五模块职责与边界；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/algorithm-framework/overview |
| LE-04 | 滑点模型与默认零滑点；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/slippage/key-concepts |
| LE-05a | 成交模拟和默认完全成交；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/trade-fills/key-concepts |
| LE-05b | 费用模型；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/transaction-fees/key-concepts |
| LE-06 | Cloud通知能力与本地服务限制；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/live-trading/notifications |
| LE-07a | 定时事件与回测/实盘差异；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/scheduled-events |
| LE-07b | 状态持久化接口；docs | https://www.quantconnect.com/docs/v2/writing-algorithms/object-store |
| TA-01 | 活动、stars/forks；API | https://api.github.com/repos/TauricResearch/TradingAgents |
| TA-02a | v1.0.1标签精确指向；API | https://api.github.com/repos/TauricResearch/TradingAgents/git/ref/tags/v1.0.1 |
| TA-02b | 当前Apache许可；license | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/LICENSE |
| TA-02c | 1.0架构与1.0.1发布日期；docs | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/CHANGELOG.md |
| TA-03a | 项目定位、不下单、结构；docs | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/README.md |
| TA-03b | headless、限制、sources、skills、allowed-tools不强制；docs | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/docs/usage.md |
| TA-04 | main/asking/headless/lesson提示；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/agents/prompts.ts |
| TA-05 | 证据ID、依赖、提交恢复；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/tools/evidence-store.ts |
| TA-06a | 工具契约与provenance；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/tools/tool.ts |
| TA-06b | 真实allowlist、引用解析与schema验证；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/tools/registry.ts |
| TA-07a | completed附missingCitations的实际分支；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/engine/engine.ts |
| TA-07b | 引用标号、缺ID渲染行为；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/contracts/citations.ts |
| TA-08a | 确定性calc工具；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/tools/calc.ts |
| TA-08b | 财报期间、单位、filing/accepted_at与第四季说明；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/tools/statements.ts |
| TA-09a | 财报方法与缺历史consensus限制；method | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/specs/skills/earnings-review/SKILL.md |
| TA-09b | 反证方法及待审订假设；method | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/specs/skills/thesis-review/SKILL.md |
| TA-09c | 组合方法与每日再平衡假设；method | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/specs/skills/portfolio-review/SKILL.md |
| TA-10 | append-only与commit恢复机制；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/engine/session.ts |
| TA-11 | 默认5日、SPY、窗口差值、最终收盘处理；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/engine/settlement.ts |
| TA-12a | 当前build验证步骤；workflow | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/.github/workflows/build.yml |
| TA-12b | smoke实际检查范围；script | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/scripts/smoke.sh |
| TA-12c | 发布平台/构建检查；workflow | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/.github/workflows/release.yml |
| TA-13 | JSONL、退出状态、取消与输出失败；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/headless/run.ts |
| TA-14a | 内置数据供应商路由；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/data/routes.ts |
| TA-14b | 可注入providers/catalog/clock的内部入口；code | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/src/engine/factory.ts |
| TA-14c | 多模型服务选择；docs | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/docs/models.md |
| TA-15 | 发布二进制平台；docs | https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/docs/install.md |
| QL-01 | 活动、stars/forks；API | https://api.github.com/repos/microsoft/qlib |
| QL-02 | MIT许可；license | https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/LICENSE |
| QL-03 | v0.9.8实际发布与安全迁移；release | https://github.com/microsoft/qlib/releases/tag/v0.9.8 |
| QL-04 | workflow、时间切分、model/evaluation；docs | https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/docs/component/workflow.rst |
| QL-05 | experiment/run、参数/指标/产物、signal/portfolio analysis；docs | https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/docs/component/recorder.rst |
| QL-06 | PIT实现入口；code tree | https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/data/pit.py |
| QL-07 | 示例市场与发布日期缺失fallback；docs | https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/scripts/data_collector/pit/README.md |
| QL-08 | online serving、数据更新依赖和范围限制；docs | https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/docs/component/online.rst |
