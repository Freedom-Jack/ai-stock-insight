# 投资流程与系统设计依据

本文件解释为什么采用本包的研究规则，供方法审订与架构评审参考。专业规范提供应遵守的研究原则，学术论文提供特定能力与验证方法的证据；软件结构、干预等级和阶段安排是针对 Stock Insight 的设计推论。

## 1 研究质量与收益依据分别分析

合理依据、可追溯记录和清晰沟通可以改善研究过程，但不单独证明某项投资有收益优势。CFA 的 V(A) 要求勤勉研究和合理依据，研究深度取决于任务与方法；V(B) 区分事实与观点并允许明确限定研究范围。[F01][F02]

因此，统一规则应约束结论如何获得支持；用户可以采用不同路径，方法也可以更换。查询一个财务变化和判断个人是否应加仓，具有不同的信息要求。适当性标准把目标和约束放在咨询关系与行动背景中，不意味着所有事实查询都应要求完整财务档案。[F04]

记录保存还包括复核后决定不调整的依据。[F03] 对系统的启示是保留不行动、部分结果、反证和撤回，不只保存成功故事。

## 2 四条路径的研究内容

| 路径 | 收益依据 | 研究与实践重点 | 适合怎样评价 |
|---|---|---|---|
| 分散长期投资 | 承担适当市场风险、参与企业长期价值创造 | 期限、配置、分散、成本、再平衡与资金需要 | 目标一致性、成本、暴露和长期表现；不以选股 alpha 为唯一目标 |
| 基本面主动投资 | 对企业未来或价值相对价格的判断 | 商业模式、经营预测、估值情景、反证与价格隐含假设 | 经营假设是否兑现、估值敏感性、决策与适当基准 |
| 事件驱动 | 信息到来后预期与价格的调整 | 事前预期、信息可用时间、情景、进入/评价时点、成本 | 时间资格、事件样本、可实现的结果及反例 |
| 系统化策略 | 事先定义、可重复检验的规则 | 数据、特征/信号、样本选择、验证、风险、成本与失效 | 样本外及前瞻表现、稳健性、风险与现实执行 |

CFA 的主动股票策略课程对基本面、量化与其他主动方法提供了专业区分；Investor.gov 的配置材料说明期限、风险承受能力和分散的关系。[F05][F06] 本表是用于任务组织的归纳，不是所有投资活动的穷尽分类，也不意味着四类互斥。

方法标签、任务模式和工具选择分开：技术指标或动量可被主观或系统化研究；监控可以服务任一路径；杠杆改变收益与损失的表达方式，却没有回答优势来自哪里。具体融资和订单规则按实际司法辖区、账户与工具核对，本包只用通用机制构造教育性反例。[F08][F09][F12]

## 3 用户的目标与暂时办法

用户会把“想改善什么”和“想到怎么做”混在一起。例如“跌了很多，找个估值工具证明便宜”，可能包含长期价值研究，也可能是短期反弹兴趣。系统应先核对价格事实与时间范围，保持两个候选解释，开展不依赖偏好即可完成的查证，然后在确有分支差异时澄清。

关键是区分错误事实、推论跨越、探索假说和个人偏好。对未证实假说提供检验方法；对事实错误予以纠正；对用户偏好保持尊重。逐项审查当前前提，比永久给用户贴经验等级标签更适合本产品。

“科学路径”在此具体化为：问题可表达、假设可检查、证据与时点可追溯、计算可复现、结论有范围、方法可比较、结果可回顾。它仍然允许定性研究和不确定性，不要求一切都转成量化策略。

## 4 从论文借鉴哪些验证方式

FinQA 与 TAT-QA 帮助把财务取数、表格/文本理解和数值推理拆成可评的能力。[E01][E02] τ-bench 帮助把领域规则、工具交互、结果状态与重复可靠性放入同一任务评测。[E03] 生成式搜索引用研究提醒我们分别检查引用覆盖和真实支持关系。[E04]

NIST 生成式 AI Profile 建议核验来源、持续监测，并避免从少量演示外推整体能力。[A01] W3C PROV-DM 提供来源与派生关系的表达基础。[A02] 它们可以支持系统设计，但不直接证明某种投资策略有效。

## 5 为什么历史回放和投资验证分开

历史回放可以检查数据处理、引用、时间规则、状态与恢复。用当代 LLM 回测旧行情时，还要面对训练资料可能包含后续结果的问题；Glasserman 与 Lin 的原始研究讨论了这类偏差。[E06] 对交易规则反复调参、只选最佳结果，则涉及回测选择与过拟合问题。[E07]

未来预测应事先保存事件、时间窗、信息集、方法版本、结果定义和基准。适当评分规则可以评价概率预测，知识问答置信度论文可以启发校准实验，但二者都不能直接提供金融事件概率或收益证明。[F10][F11]

CFA 的表现评价框架区分衡量、归因和能力判断。[F13] 对项目而言，事实计算正确、研究有用、预测准确和投资收益是不同问题，分别设证据。

## 6 金融 Agent 论文与当前软件

FinAgent（KDD 2024）与 FinCon（NeurIPS 2024）提供信息处理、记忆、风险检查与模块实验的参考。[E08][E09] 它们在特定历史任务上的结果不保证当前软件版本或个人系统的表现。当前热门 TradingAgents 的 1.x 已有新架构，不能用旧版论文、旧代码或累计星标为新实现直接背书。

本包采用的做法是：研究方法可借鉴，工具组件可复用，新增模块通过同条件对照检验，宿主保留自身的证据和接受责任。详见 [产品比较](PRODUCT_COMPARISON.md)。

## 7 阅读优先级

要理解研究规则，先看 F01/F02/F04；要实现 eval，先看 E01/E02/E03；要研究来源和持续更新，看 A01/A02；要评价预测与收益，读 E06/E07/F11/F13。原始链接与出版信息统一列于 [来源目录](SOURCES.md)。

[F01]: https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-a
[F02]: https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-b
[F03]: https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-c
[F04]: https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-iii-c
[F05]: https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/active-equity-investing-strategies
[F06]: https://www.investor.gov/introduction-investing/getting-started/asset-allocation
[F08]: https://www.finra.org/sites/default/files/InvestorDocument/p005897.pdf
[F09]: https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins/investor-bulletin-interested-margin-understand-interest
[F10]: https://aclanthology.org/2023.emnlp-main.330/
[F11]: https://sites.stat.washington.edu/raftery/Research/PDF/Gneiting2007jasa.pdf
[F12]: https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-15
[F13]: https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/portfolio-performance-evaluation
[E01]: https://aclanthology.org/2021.emnlp-main.300/
[E02]: https://aclanthology.org/2021.acl-long.254/
[E03]: https://proceedings.iclr.cc/paper_files/paper/2025/file/1b126cc38b8638e07bef37e7b2bb72bf-Paper-Conference.pdf
[E04]: https://aclanthology.org/2023.findings-emnlp.467/
[E06]: https://arxiv.org/abs/2309.17322
[E07]: https://scholarworks.wmich.edu/math_pubs/42/
[E08]: https://www3.ntu.edu.sg/home/boan/papers/KDD24_FinAgent.pdf
[E09]: https://proceedings.neurips.cc/paper_files/paper/2024/hash/f7ae4fe91d96f50abc2211f09b6a7e49-Abstract-Conference.html
[A01]: https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.600-1.pdf
[A02]: https://www.w3.org/TR/prov-dm/
