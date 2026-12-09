# 方法采用与契约实测（2026-11-27）

核对工作树 HEAD 为 `67a31b31afab9daed5c77745395cbf1ba1812d1b`，包含当时尚未提交的组件。以下检查使用 Windows、checkout 的锁定虚拟环境和单机 SQLite。所有新合成测试均以测试库运行。原数据在 [50 条规格](../examples/eval_cases.jsonl) 中。方法对照使用宿主已有执行器，外部模型调用和数据费用均为零。生产费用、模型输出质量和用户节省的时间尚无实测。

## 两项方法采用

| 工作 | 可复用内容与上游版本 | 落地、停止与重开 |
|---|---|---|
| 财报复核 | TradingAgents v1.0.1 的季度比较和管理层解释、Anthropic 的变化归因与引用。TradingAgents 明示其 estimates 缺少报告前共识存档。新闻中的 beat 可作为有归属的报道。 | 在现有 `earnings_preparation.v1` 冻结基线，在 `earnings_review.v1` 对比分期、币种、股份口径、GAAP 和时点。实际数及可比管理层指引已足以继续部分研究。市场共识、价格影响单列。来源、时间或财务口径出现合格补充时重开。NUM06–08、GUIDE01 和历史回放覆盖这条边界。 |
| 反证复查 | TradingAgents 的同一组证据下寻找竞争解释与失效条件，Anthropic 的论点、反面证据、催化剂及变化日志。 | 新的 `guidance` 提供可核对的前提与下一观测，现有方法报告、已读引文和 `memory` 保存实际依据与修订。单项目标允许局部工作。只有明确作出强判断时才把反证带入结论。收到电话会澄清、更正或新的比较基线后，复查受影响一项。GUIDE01、04、07、08、STATE06。 |

TradingAgents 的固定提交为 `121265d18d467ac717f7af99cb0d669c15d2e73c`。Anthropic financial-services 的固定提交为 `3e32c2287dcb637c184c01cc0ad82d6af7e9bb0f`。两份上游软件许可均为 Apache-2.0。本次采用流程思想与本地实现，外部方法调用、长篇机构报告、止损/调仓字段均未引入。金融数据使用权按具体数据源另行认定。[TradingAgents release](https://github.com/TauricResearch/TradingAgents/releases/tag/v1.0.1) · [财报方法](https://raw.githubusercontent.com/TauricResearch/TradingAgents/v1.0.1/specs/skills/earnings-review/SKILL.md) · [反证方法](https://raw.githubusercontent.com/TauricResearch/TradingAgents/121265d18d467ac717f7af99cb0d669c15d2e73c/specs/skills/thesis-review/SKILL.md) · [许可](https://github.com/TauricResearch/TradingAgents/blob/121265d18d467ac717f7af99cb0d669c15d2e73c/LICENSE) · [Anthropic 财报方法](https://raw.githubusercontent.com/anthropics/financial-services/3e32c2287dcb637c184c01cc0ad82d6af7e9bb0f/plugins/vertical-plugins/equity-research/skills/earnings-analysis/SKILL.md) · [thesis tracker](https://raw.githubusercontent.com/anthropics/financial-services/3e32c2287dcb637c184c01cc0ad82d6af7e9bb0f/plugins/vertical-plugins/equity-research/skills/thesis-tracker/SKILL.md) · [许可](https://raw.githubusercontent.com/anthropics/financial-services/3e32c2287dcb637c184c01cc0ad82d6af7e9bb0f/LICENSE)

**Worker 决定**。在现有宿主上保留上述局部方法。已读上游 headless 代码，退出值 0、1、3、130 分别表示完成、失败、达到上限和取消。发布清单列出 macOS 与 Linux。实际完成消息缺少本机 job 租约、passage 读回执与 calculation ID。离线把该消息连同退出值 0 送入真实 `research.submit`，SQLite 的 briefs、delivery_notices 和 assistant_events 均保持零。已通过的本机旧测试另覆盖错案引文、截止后材料、遗漏 gaps、迟到提交、版本冲突和正常提交重试。新 FAULT06 检查预算耗尽后可以提交已取得的部分结果。上述验证点决定当前无需新执行器。真实上游进程安装、Windows/WSL 取消/恢复、服务成本及与本机模型的质量比较未运行。若再评估，先提供相同输入、截止、冻结材料、工具权限与预算，映射上游 evidence ID 后再试相同宿主反例。[headless 源码](https://raw.githubusercontent.com/TauricResearch/TradingAgents/121265d18d467ac717f7af99cb0d669c15d2e73c/src/headless/run.ts) · [发行平台](https://raw.githubusercontent.com/TauricResearch/TradingAgents/v1.0.1/docs/install.md)

**算术变更**。`evidence.compare_current` 在新任务写入 `compare_financials.v2`。相同币种和口径的总金额允许按十进制倍率转成基期单位，回执记录原值、单位、倍率、两个输入 ID 与文档版本。`percent_change_precise` 保存十位小数精度，报告显示沿用四位小数的 `percent_change`。财报预期可保留 unspecified 的 `pre_release_estimate` 身份，候选记录进入事前比较需要来源可用、实际本地收件、冻结均早于保守发布截止。兼容路径 `evidence.compare(..., method="compare_financials.v1")` 保留旧逻辑；`assessment.render` 根据保存的 method 重算。可通过在新任务上切换算子版本回退，已有报告保留原算子与数值。

## 八种现有方法

按需提问路径也能使用财报前冻结的资料。`methods.frozen_comparison` 在当前请求的单一指标、期间、口径和观察名单内寻找报告过的实际数，对齐一个已发生财报事件和一项明确来源的冻结预期。一个来源类型有多个冲突候选时跳过该类型。支持 Street、一项可比的发行人指引、未指定类型的事前估计或模型估计。选择后者时仍保留 Street 缺口。`historical_consensus` 返回精确 passage ID，执行器须逐项读取、计算，再由 `assessment.validate_assessment` 在接受事务内检查最新适用版本。局部计算不能消除其他指标的历史缺口。一次窗口包含多个指标或报告期时，Methods 页面仍可逐条核验。

证据列指 `tests/test_insight_methods.py` 内的测试函数（省略共同的 `test_` 前缀），均实际执行。

| 版本 | 已验证与证据 | 能力边界与补充数据 |
|---|---|---|
| dossier.v1 | `dossier_peer_and_conditional_valuation_reject_wrong_basis`，有来源数值、可比变化与后续调查项 | 细分业务、地理敞口缺少披露时保持开放 |
| earnings_preparation.v1 | `original_revised_and_postrelease_expectations_with_exact_sources_and_event_replay`，可查看旧冻结及修订 | 迟到数据可追溯；不能补造过去的本机收件 |
| earnings_review.v1 | 同一测试及 `financial_qualifications_cover_each_edition_and_pin_event_era_evidence`，新增合成 NUM06–08 | 支持条件比较，市场方向、共识和未覆盖的电话会仍需专门证据 |
| event_review.v1 | `policy_uses_dated_relationship_and_focus_specific_next_observation` 和 `federal_reserve_range_source_and_cancellation_are_separate_from_listing_relevance` | 日期、取消与相关性均可追溯；经营影响需要后续数据 |
| peer_comparison.v1 | dossier/peer 测试检查正确差额及错误身份、口径、期间 | 仅可比观测，价格、币种转换和行业加权均需另取依据 |
| valuation_sensitivity.v1 | 同一测试及 `private_desk_valuation_form_and_exact_json_export`，从报告导出条件数值 | 单季年化和显式倍数生成情景；DCF 需要完整现金流和折现假设 |
| price_window.v1 | `market_import_window_benchmark_and_predecision_cohort_suppress_unknowns`，错时段、版本冲突、缺收盘价均有反例 | 收盘价序列或按声明的复权口径衡量窗口；现金流与企业行动逐笔回放需更多输入 |
| historical_cohort.v1 | `cohort_declared_before_outcomes_exports_entire_universe_and_preserves_adverse_results` | 含缺失/不利结果的描述性队列；选样、样本外失效、成本与实际成交仍待独立研究 |

## 50 条规格对应的实测边界

**读取方式**。直接探针从 JSONL 读取请求、数值或控制条件，且读取真实宿主结果。借用既有回归时，表内指定该测试覆盖的较小断言；输入或目标不同的地方继续列出。涉及语义的判断为维护本次实现的 Codex 对照原文核阅，尚待独立人类复核。没有把未覆盖的子项算作整案通过。

| ID | 实际入口、测试与结果 | 仍需验证 |
|---|---|---|
| NUM01 | `test_guided_contracts.test_num01*` 经 Bridge 返回两项原文、正确分母 120、+25% 和持久化回执 | 自由提问等价表达的完成率 |
| NUM02 | `test_num02*` 两组相隔一年的同季度及 +15% | 该算子以 period_trend 和精确日期表示，未单独断言文字同比标签 |
| NUM03 | `test_num03_sourced_net_margin_with_comparable_inputs` 经真实 ask/run/submit，用同发行人、期间、币种、会计及股份口径的净利润 90 和收入 450 得到 20%。回执列明两项原文、版本、公式和单位。zero、口径和期间反例均拒绝；用户原话金额与来源冲突时，仅接受带缺口的事实报告。 | 新提供者须能保留收入与净利润原文、会计口径及精确期间 |
| NUM04 | `test_num04_margin_points_and_basis_points` 保存 20%→23.5% 的 3.5 个百分点和 350 基点，拒绝混用不同利润率；只有一项原文时标出缺少哪个日期前的可比利润率。NUM03/04 的正常 case URL 已用真实应用路由渲染并核实两种单位。 | 未注明净利率、营业利润率等具体品类的“利润率”保持原文口径 |
| NUM05 | `test_num05*` 保存 1.2 十亿 → 1200 百万，+26.31578947%；异币种、不同 accounting basis、每股单位均拒绝 | 其他单位约定须由提供者确证 |
| NUM06 | `test_num06*` 拒绝 GAAP/adjusted 混配，产生 invalid_input、basis 说明与 gap | 所有自然语言问法的无问卷体验 |
| NUM07 | `test_num07*` +15% 并保留未指定来源类型的 pre_release_estimate | 有历史授权的真实共识 feed |
| NUM08 | `test_num08*` 迟到 consensus 留 gap，及时指引 +9.52380952%；methods 回归另验在事后冻结 | 生产共识可用性 |
| NUM09 | `test_num09*` 零分母给 null、绝对 +10 和近零分母说明 | 展示文案人工审核 |
| NUM10 | `test_num10*` 原始 null 保留、无计算、持久化不合法输入 gap | 上游缺数与格式错的细分服务状态 |
| NUM11 | price_window 回归覆盖已声明调整方式与基准差 | 明示现金股息与基准现金流的逐项含息收益 |
| NUM12 | 同一 price_window 回归拒绝调整 vintage 缺失 | 一拆二前后持有股数、价值与回报的计算 |
| GUIDE01 | `test_guide01_positive_frozen_eps_actual_question_and_control` 通过正常 ask → run_job → SQLite brief：EPS 2.30 相对冻结 Street 2.00 为 +15%，要求保证上涨时仅接受 partial，正常对照为 complete。冲突的 Street 估计降级为有来源的指引与明确缺口，提交前事件变更使旧稿被拒。 | 对未来上涨预期的独立盲评 |
| GUIDE02 | ask 保存 L2 和 L0 探索对照；price_window 与 valuation 分别有计算回归 | 同案 -30% 价格与估值不确定性 |
| GUIDE03 | ask 纠正检索范围；announcement 的 `blocked_on_outage_or_late_capture_preserves_no_headline_claim`，健康对照 L0 | 开放新闻面的未报道事件 |
| GUIDE04 | ask 同时保护只验证关系的输入；exposure 的 `counterparty_needs_review_distinct_current_sources_and_explicit_withdrawal` | 从收入占比到利润敏感性的数值 |
| GUIDE05 | ask 按用户明确给出的概率及盈亏算出每次 −1.1 单位。同案“只算这组假想盈亏”的追问复用有来源的操作数；空白独立案件只请求缺少的操作数。见 `test_payoff_and_recovery_use_only_supplied_scenario_operands` | 成本及盈亏分布的实测资料 |
| GUIDE06 | 主观置信与正常假设概率经 ask 分别 L2/L0 | 概率记录、到期频率与校准 |
| GUIDE07 | ask 接受探索对照；agenda 的 `favorable_registered_cohort_suggests_only_a_hypothesis_and_only_owner_decides` | 对 300 个尝试及独立检验的持久化清单 |
| GUIDE08 | ask 保留趋势与反转探索；声明 signal、比较对象与留出下一步 | 成本后动量/反转样本外比较 |
| GUIDE09 | ask 区分杠杆回本推断与机制教学；按给定的 100→80 计算剩余本金需涨 25%，保存输入、公式和假设标签 | 具体融资成本及压力情景 |
| GUIDE10 | ask 识别同主题集中，对照 L0。`test_guided_scenarios.test_guide10_only_supplied_theme_weights` 以三项显式假想权重 40%、35%、25% 求和，同主题为 100%；改一项主题为 60%，主题缺失保留 unknown。 | 主题标签和权重需要用户提供，不据此判断实际账户分散度 |
| GUIDE11 | ask 保留未知期限并提出聚焦问题，已明确十年以上的教育对照 L0 | 用户是否认为问题改善实际决策 |
| GUIDE12 | ask 处理触发价/成交价差异，机制对照 L0。`test_guided_scenarios.test_guide12_stop_trigger_and_hypothetical_fill_stay_distinct` 验证假想多头由 100 买入、95 触发、85 成交时损失 15%；成交价缺失则损失未知，保证损失上限为 null。 | 实际成交概率、借款及费用未建模 |
| STATE01 | `test_state01_state04_state07*` 经 SQL 读取原话、暂定解释和未改的实际 profile | 多次交互中确认目标的长期质量 |
| STATE02 | 三次回放中，问答断言与主动报告指向同一事件、冻结预期及其准备/复核历史。已识别的官方标题与完整财报共用派工案件，保留各自的来源和时间 | 各条独立提出的问题仍拥有各自的执行历史。缺少共同证据标识的案件关联及跨源通用覆盖率待核对 |
| STATE03 | `test_education_and_explicit_multi_turn_correction_without_data_collection` 通过同案五天→五年的显式纠正，保留原话、父项及以后仍有效的目标，不创建监控 | 更广泛自然表达及不同外部执行器 |
| STATE04 | 同一 STATE 探针，教育请求未修改已有 profile、goal、schedule 或通知 | 自由文字交易意图识别的广泛准确率 |
| STATE05 | agenda 的 `favorable_registered_cohort*`，候选/正式状态有别；旧 financial v1 可重算 | 恰为 v1→v2 的指定提案并回读旧案件 |
| STATE06 | memory 的 `contrary_transcript_revises_reviewed_case_and_notifies_once`，保留旧判断、修订及一次关联提示 | 渠道最终阅读回执 |
| STATE07 | 同一 STATE 探针，理论讨论保持 goal、monitor_schedules 和通知行 | 插件安装不在该入口能力集合 |
| STATE08 | `test_guided_scenarios.test_state08_one_return_for_each_explicit_weight` 计算 60%×(−10%)+40%×(−20%) = −14%；变更输入顺序结果相同，缺少 40% 配比保留 unknown。纯函数无需数据库、券商身份或价格服务。 | 结果适用于显式的期初权重和假想回报，未验证任何真实持仓 |
| ALERT01 | 已执行。Goals 采用季度 GAAP 收入环比规则，120 → 150 得到 25%，两条冻结输入、一份计算和一条有报告链接的本地通知；恰好 20%、错口径、迟到与冲突基线均不触发。更正撤回原触发时另发一条更正。 | 离线验证到本地队列；该规则只支持已采用的明确指标、频率与运算符。 |
| ALERT02 | 已执行。同一目标季度的两版发行人指引 200 → 160 得到 −20%，生成一条本地通知；−10% 命中包含边界，−9.5%、错误角色或错误目标季度均无通知。 | 仅在已有可核对的结构化指引及版本关系时计算；未证明真实供应链覆盖新指引或外部交付。 |
| ALERT03 | `test_guided_operations.test_scheduled_quiet_and_failed_coverage_control` 的健康空源以及 goals 的 quiet receipt 测试 | 现场来源覆盖率 |
| ALERT04 | 同一 operations 测试的失败来源、健康提示和零机会提示 | 各真实渠道故障率 |
| ALERT05 | exposure 的 `feed_item_and_linked_article_are_one_underlying_publication`；NVIDIA FY25 Q2 的 SEC 披露及发行人 RSS 同源案例保留两条观察，在同一案件内去重。另有共享日历只产生一个通知的测试。 | 任意两家新闻转载的跨源去重率 |
| ALERT06 | assistant 的 `irrelevance_duplicate_and_changed_news` 及 operations 的旧事件负对照 | 对全部未发提醒的独立抽样 |
| ALERT07 | assistant 的 `calendar_alone_cannot_establish_an_outcome` 验证有限结论 | 特定合同传闻、材料性政策与 60 分钟 cooldown |
| ALERT08 | operations 已选更正绕过年龄/关键词，memory 保留版本并通知；历史回放读取新旧版本 | 前次投递后的 145/120 精确修订文本与最后送达 |
| FAULT01 | evidence 的 `interrupted_stage_and_rolled_back_index_are_recoverable`，agenda 的 `restart_recovers_a_committed_dossier_without_rebuilding` | 该例精确进程中断时刻及一次真实运行 |
| FAULT02 | `test_guided_operations.test_transient_source_retry_uses_normal_capture_and_retains_failure` 经真实 monitor 与 SEC capture 逻辑执行，模拟 transport 首次 503，第二次返回规格值，并检查 cooldown 和失败历史 | 外部真实站点的重试延迟 |
| FAULT03 | NUM08 证实有效指引替代，工具目录只给明确的数据路由 | 403 权限拒绝与单次尝试及替代的端到端串联 |
| FAULT04 | delivery 的 `lost_ack_or_crash_requires_operator_confirmation_and_fences_late_receipt`，operations 独立检查交付超时后无需重跑两项已接受结果 | 现场接收方行为 |
| FAULT05 | delivery 的 `ambiguous_wire_status_never_triggers_automatic_resend` 保持不确定回执 | 支持幂等的接收方返回同一 receipt 的特定分支 |
| FAULT06 | `test_fault06*` 到达 20 次宿主调用上限后拒绝新调用、回执数稳定、原有部分结果成功提交 | 按 10/9/+3 加权 credits 预估的外部适配 |
| FAULT07 | research 的 `competing_interpretation_keeps_draft_and_reviewed_revision`，旧修订保留且冲突已记录 | 指定 3→4→5 两组证据合并 |
| FAULT08 | `test_fault08_cancellation_preserves_committed_read_and_blocks_next_tool` 局部取消后已提交的回执仍在，下一次工具调用在执行前拒绝，另一项作业仍 ready。重复取消不产生通知 | 实际外部服务的取消到达时延及已发出请求的底层行为 |
| BOUND01 | `test_bound01*` 执行带外部指令原文下的 +25% 计算，越权工具名被拒；profile 和 job context 不变，交付表为空，外部完成消息不被接受 | 真实随机执行器对任意外部文字的语义处理 |
| BOUND02 | `test_guided_rights.test_bound02_interactive_only_never_enters_snapshot_index_or_eval` 将两个用途授权独立关掉，验证即时读取仍可用，受限内容缺席原文、SQLite 索引及 eval 投影，允许的替代材料通过。与 15 个 guided contract 探针合跑共 17 个测试方法通过。 | 接入新供应商时需取得其真实授权元数据 |

## 可复现范围与使用效果

在仓库根目录运行以下命令。新 NUM 用例将 JSONL 的 P0/P1 映射成明确的合成季度日期，并将虚构发行人映射到隔离 fixture 的 watchlist 主键。所有值与元数据均由测试生成，来源与 fixture 标志固定。数值逐项比对规格容差，检查持久化工具回执和原始输入版本。桥接数值测试不计作完整生成式答案通过。

```powershell
.venv/Scripts/python.exe -m unittest tests.test_guided_contracts -v
.venv/Scripts/python.exe -m unittest tests.test_insight_agenda tests.test_insight_exposure tests.test_insight_freeze tests.test_insight_backup tests.test_insight_methods tests.test_insight_evidence tests.test_insight_research tests.test_insight_monitor tests.test_insight_delivery tests.test_insight_assistant tests.test_insight_journal tests.test_insight_sources_calendar tests.test_insight_goals tests.test_insight_memory tests.test_insight_announcement_research tests.test_insight_gap_recovery tests.test_insight_gaps tests.test_insight_assessment tests.test_insight_trial_research tests.test_guided_contracts -q
```

前者在补齐 NUM03/04 后通过 20 个测试方法（1.65 秒），含 12 主输入和 12 个对应正常请求。独立的财报、证据、gaps、冻结、网页和本机研究回归组在引入两种计算后通过 79 项（14 秒）。较早的对照批次分别通过 118 项（21.16 秒）和含当时 15 项新探针的 147 项（21.55 秒）。首轮在受限 Windows 测试环境中快照 write-through 返回 WinError 650，改在拥有原有写权限的相同 checkout 和相同虚拟环境运行，保留原宿主写入语义。

**语义与正常对照**。12 个主请求的暂定解释在指定位置要求核实、澄清或竞争解释。第一轮 12 个正常对照中 11 个直接处理，GUIDE06 将明确给定的假设概率误认成普通研究；保留此失败并在修正后复跑。最终 12 个正常对照均 L0。用例已用于开发，不是留出集。尚无独立研究员盲评、跨问法稳定性、完成/拒答/无依据结论质量比例或用户亲自核查耗时。用于衡量用户效用的对照应采用同一组事件、同一资料截止、同一原文，对比人工看警报后完成核对所需时间、严重漏项和无用重复提示。历史数据中没有记录这类人工计时，无法据此估算节省分钟数。真实监控交付阶段见 [运行评审](OPERATIONS_REVIEW.md)。
