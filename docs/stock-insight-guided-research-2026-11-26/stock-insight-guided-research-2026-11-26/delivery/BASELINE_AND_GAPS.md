# 现状核对与实施差距

核对日期：2026-11-26，America/New_York。公开 main：`e429a9d9615db187aae471ac3052c165e8e1c55e`，提交时间 2026-11-24T04:36:10Z。本轮进行了文档和有限源码静态核对，没有运行用户 Windows 工作台或重做既有验收。

## 证据等级

- **源码已见**：在固定提交中直接查看到定义和检查逻辑；不等于本轮已运行验证。
- **文档已规定**：已有设计要求，实施程度需核对。
- **历史验收已记录**：仅描述该次运行结果，不能直接代表今天的状态。
- **本包新增或细化**：供后续实现与评测的要求。

## 已有资产与应做的增量

| 对象 | 已核实事实 | 下一步 |
|---|---|---|
| 专业自主研究 | `AGENT_WORKFLOWS.md` 已允许挑战用户前提、提出更好的问题，并有“下跌后是否买入”的分析示例 | 把原始请求、解释、前提、路径、纠偏与继续推进变成可保存、可验收的结果 |
| 八种本地方法 | `dossier.v1`、`earnings_preparation.v1`、`earnings_review.v1`、`event_review.v1`、`peer_comparison.v1`、`valuation_sensitivity.v1`、`price_window.v1`、`historical_cohort.v1` 已有方法说明 | 核对所有入口的实际采用、局限和测试覆盖；不重复添加同名概念 |
| 通用研究提交 | `research.validate` 已校验结构、完成状态、所需检查回执、缺口、已读引用、版本及计算依赖；事实类要求原文精确片段 | 保留这些检查，扩展任务解释与结论资格；不要用更宽松的新 schema 绕开旧验证 |
| 连接助手提交 | `assistant.accept` 已要求读取来源、引用计算输入、事件来源和有界解释，并处理相同提交的幂等返回 | 与通用研究路径对齐共同规则；保留事件路径需要的专属条件 |
| 主动研究 | `proactive.py` 包含发现、队列、领取、运行、通知与 tick | 逐一核对规则经过哪些入口；保留已有调度与恢复行为 |
| 估值敏感性 | `methods.valuation` 使用已验证收入或 EPS、显式增长与倍数；单季基数按四倍年化，输出条件价值 | 保留条件性表述；不得称为完整 DCF、精确内在价值或获利验证 |
| 记录与连续研究 | 既有设计包含案件、证据版本、方法版本、记忆、缺口和复查 | 新增内容尽量进入既有记录或兼容扩展，不建立平行知识库 |
| 平台与通知 | 11 月 23 日验收记录中，人工触发研究有来源与提交实证；无人值守定时研究及主会话交付当次未通过 | 重新观察真实状态；若问题仍在，优先修复并保留端到端回执 |

## 代码落点候选

以下为已存在文件，Codex 应以当前代码确定最小修改位置。

| 责任 | 现有位置 | 设计注意 |
|---|---|---|
| 研究请求、上下文、领取、验证和提交 | `stockinsight/research.py`，`ask`、`claim`、`validate`、`submit` | 共同要求不能只加入一个聊天 prompt |
| 主动与连接助手案件 | `stockinsight/assistant.py`，`enqueue`、`follow_up`、`claim`、`accept` | `accepted` 表示提交被接受，与研究内容完整程度分开 |
| 工具对接与渲染 | `stockinsight/bridge.py`、`assistant_mcp.py`、`assessment.py` | 在各入口适配共同契约；报告核心数字来自已接受结果 |
| 方法与计算 | `stockinsight/methods.py`、`local_research.py` | 保留方法版本和已验证数值处理 |
| 证据与更新 | `stockinsight/evidence.py`、`memory.py` | 保存原文与派生关系；修订只影响相关依赖 |
| 主动任务与交付 | `stockinsight/proactive.py`、`goal_schedule.py`、`delivery.py`、`assistant_events.py` | 研究重试与消息重试分离；不产生第二调度权威 |
| 方法提案、学习与缺口 | `stockinsight/agenda.py`、`gaps.py`、`journal.py` | 单次成功只形成候选改进，不自动升级正式规则 |
| 数据迁移 | `stockinsight/db.py` | 优先兼容扩展；备份和旧案件读取验证 |

`research.validate` 当前会要求 `alternative_explanations` 与 `next_steps` 非空。新要求主张按任务范围激活，因此 Codex 需要核对简单数值查询是否被迫产生无意义替代解释。若调整，只改变任务相关条件，不降低事实、版本和计算检查。

`assistant.accept` 当前有独立的参数与结果形状。不能仅凭两套函数不同便判定其错误；先以同一任务、证据时点、权限及可用资料对比语义，再决定共享验证层或适配器。不同任务合法存在不同输入和通知行为。

## 本包主要差距假设

1. 用户原话、目标解释、可疑前提与方法分类未必以同一可追溯结构进入各路径。
2. 证据合法性已有较多硬检查，结论语义与新手误概念纠偏尚需专门评测。
3. 需要证明共同要求在聊天、后台和同案追问中一致采用，而不只存在于方法文档。
4. 公开验收记录留下的定时与交付问题需要真实环境重新确认。
5. 工具复用目录需要更新到当前产品版本，特别是 TradingAgents、新版 Anthropic 方法库及带使用限制的官方 MCP。

这些是待核对事项，不预先等同于所有代码都缺失。已有实现通过检查时，记录并复用，转向剩余差距。

## 有界核对的输出

Codex 输出一张矩阵：要求 ID、现有实现位置、验证依据、状态、最小改动、对应 eval。状态仅使用“已验证”“存在待验证”“需补齐”“不适用”“外部条件受阻”等明确值。检查完与本阶段有关的路径即继续实施，避免重读整个仓库替代推进。

## 固定来源

- [仓库基线](https://github.com/Freedom-Jack/ai-stock-insight/tree/e429a9d9615db187aae471ac3052c165e8e1c55e)
- [项目指引](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/CLAUDE.md)
- [既有工作流](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/docs/stock-insight-v3/design/AGENT_WORKFLOWS.md)
- [本地方法](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/docs/local-research-methods-v1.md)
- [研究验证源码](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/stockinsight/research.py)
- [连接助手源码](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/stockinsight/assistant.py)
- [方法源码](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/stockinsight/methods.py)
- [11 月 23 日历史验收](https://github.com/Freedom-Jack/ai-stock-insight/blob/e429a9d9615db187aae471ac3052c165e8e1c55e/docs/acceptance/2026-11-23-live.md)
