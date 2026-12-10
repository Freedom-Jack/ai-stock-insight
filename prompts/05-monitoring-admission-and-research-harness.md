# Codex 任务指令 05：Monitoring 分流与延迟 SLO、Personal Agent 队列收口、Research Harness 护栏

> 协作原则：本 Prompt 只界定问题方向、核心约束与验收标准。**请先独立通读 `AGENTS.md`、`docs/PRODUCT.md`、`docs/ARCHITECTURE.md` 以及 `stockinsight/` 真实代码，重新梳理问题并做一轮你自己的架构分析与方案评估（不要盲目照抄本 Prompt 的措辞或假设）**；模块拆分、表结构、接口形态和底层实现细节全部由你基于现有代码自主决策，严格遵守 `AGENTS.md` 的轻验收、反臃肿与不写个案特化规则原则。

---

## 一、背景与本次要解决的核心问题

当前代码已经跑通了 Monitoring 采集/分级、Personal Agent 异步协作（Dot / Duet / Grokbot / Muse 等）和基础 Research 冻结证据链，但在真实单人常驻运行前，存在三处架构级的系统短板（已同步记录于 `docs/PRODUCT.md`）：

1. **Monitoring 的延迟目标与 Personal Agent 额度保护缺少清晰边界**
   - 服务端采集（HTTP 轮询）本身零 LLM token 消耗、流量极低，但当前入队策略把泛新闻（如 CNBC/BBC 全量条目）无差别塞进 `batch` 车道，容易刷爆 Personal Agent 后台额度。
   - 监控延迟缺少明确 SLO 与三段拆解（公开→采集、采集→研判、研判→交付），难以验证是否满足 **T1 高价值事件 ≤ 30 分钟**、**T2 常规事件 1–2 小时（或可配置周期/趋势汇总，不限于固定每日）** 的实用窗口。
   - 免费一级高信噪比源仍有明显盲区（例如全市场 SEC 实时披露与美国出口管制/贸易监管官方源），且存在少量硬编码个股 RSS 或脆弱 HTML 正则。

2. **Personal Agent 异步任务协议存在内部双轨**
   - 监控分诊和组合图谱走统一的 `agent_tasks` 租约体系，但 `research.py` 另起了一套独立的 `claim_research` + `worker_key` 租约，导致外部 Personal Agent Worker 需要适配两套不同的领活/提交协议。

3. **Research 缺少系统级防偏护栏（Research Harness）**
   - 模型与直觉都可能从一开始就走偏（例如用不含退市股、非 point-in-time 的免费数据去论证历史选股超额收益，或带着结论找证据、从经营事实直接跳到收益判断）。
   - 不能靠每次研究人工写特例规则来纠偏，需要一层轻量的通用 Harness 机制来兜底。

---

## 二、期望目标与关键约束

### 1. 先做独立架构审视（Implementation 前）
动手改代码前，先结合当前代码库评估：
- 现有 `routing.py`、`agent_tasks.py`、`monitor_stream.py`、`research.py`、`evidence.py` 的真实边界与耦合点；
- 哪些改动能用最小改动复用现有抽象、顺手清掉冗余/双轨代码；
- 哪些环节应该“先借力成熟开源库/免费官方 API”而不是继续手写维护。

### 2. Monitoring：采集与入队分流、延迟可观测、周期趋势汇总
- **明确的入队 Scope 分流（Admission / Routing Policy）**：
  - 服务端采集保持低成本常驻；入队前按清晰规则分流为 **Fast（高信噪比硬事件，目标 ≤ 30 分钟）**、**Batch（常规市场/行业新闻，轻量确定性范围过滤与合并，目标 1–2 小时）**、**Archive（明显无关或纯转载，留存原文但不建 Agent 任务、零 token 消耗）**。
  - 增加额度/队列保护：当 Agent 额度吃紧或积压时，优先保障 Fast 硬事件，避免被泛新闻挤占。
- **三段延迟可观测**：在健康/状态接口暴露公开→采集、采集→研判、研判→交付的真实延迟统计（支持区分数据源延迟与 Worker 等待延迟）。
- **周期/趋势简报灵活性**：T2 汇总不限于固定每日时刻，支持灵活配置周期或趋势汇总节奏。
- **高信噪比免费一级源补齐（按需评估落地）**：评估接入全市场 SEC 实时流（如 8-K / Form 4 / 13D）与 Federal Register 官方 API（如 BIS 出口管制 / USTR），同时评估收口脆弱的特化抓取。

### 3. Personal Agent 协作协议收口
- 评估将 `research` 的后台任务流与 `agent_tasks` 统一（或设计平滑迁移/薄兼容层），使 Dot / Duet / Grokbot / Muse 等 Personal Agent Worker 只需对接一套清晰的拉取、租约、幂等提交与失败释放契约，同时严格保持 `public` 与 `portfolio` 隐私隔离。

### 4. Research Harness 通用防偏机制（先建轻核心骨架，不造重型回测平台）
设计并落地一套轻量、可扩展的通用 Research Harness 护栏：
- **数据源能力声明（Capability Manifest）**：机器可读地声明已接入数据源/工具的覆盖范围、延迟、是否消除了幸存者偏差（退市股）与财务重述前视偏差等。
- **研究前方法论闸门（Preflight Gate）**：要求明确主张类型（事实核查 / 经营机制 / 事件研究 / 选股因子 / 择时等）、所需数据保障与当前可用源的匹配情况、最强竞争解释与证伪条件。
- **机械化结论上限（Mechanical Conclusion Ceiling）**：当可用数据缺乏主张所需保障时，由代码强制限制结论可达到的最高级别（例如锁定为 `exploratory` / `candidate` 或转入 `forward_tracking` 前瞻纸面追踪），不允许把有偏免费数据的历史回放晋级为“已验证信号”。
- **独立反方核查（Adversarial / Audit Check）**：在结论被接受前，通过结构化校验或独立审视步骤检查分母、信息截止点（cutoff）、竞争解释以及是否存在从“经营变化”未经检验直接跳跃到“超额收益”的逻辑断层。

### 5. 仓库卫生
- 严格遵循 `AGENTS.md`：不新增平行旧栈，不生成验收报告/复现脚本/账本；如 `prompts/` 中已完成的历史指令文件不再需要，可按需清理或交由后续维护。
- 同步更新 `docs/ARCHITECTURE.md`（若核心契约或状态流有变）与 `docs/OPERATIONS.md`（若有新配置项）。

---

## 三、验收标准（聚焦、轻验收）

1. **自动化测试**：现有测试全部通过，并为以下行为补充聚焦单元测试（`python -m unittest ...`）：
   - 入队分流（Fast / Batch / Archive）与积压/配额保护下不丢失硬事件、不为无关噪声建 Agent 任务；
   - 三段延迟统计口径正确，不混淆发布时间、收件时间与研判完成时间；
   - Research Harness 闸门生效：当数据源能力声明不满足主张所需保障时，代码强制阻断或降级结论上限，无法绕过；
   - 统一后的 Personal Agent 任务契约与 `public` / `portfolio` 隔离不被破坏。
2. **简洁汇报**：完成后只需用几行总结你的架构决策、改动范围、运行过的测试命令与结果，以及留给下一阶段的明确边界。
