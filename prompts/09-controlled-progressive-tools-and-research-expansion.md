# Codex 任务指令 09：升级公开研究侧外部借力与受控多参数工具发现

> 协作原则：本 Prompt 只定义当前观察到的瓶颈、问题方向、硬约束与轻验收标准。**请先独立通读 `AGENTS.md`、`docs/PRODUCT.md`、`docs/ARCHITECTURE.md`、`docs/RESEARCH_QUEUE.md` 以及你刚落地的 `external_tools.py`、`public_sources.py`、`downstream_mcp.py`、`research.py`，重新审视下面提出的问题是否真实存在、投入产出比如何。** 如果你评估后认为某项改动不值得做，或有更简洁、更安全的架构方案，完全以你的独立判断为准；所有模块设计、协议形态与实现细节均由你自主决定。

---

## 一、背景与观察到的三处天花板

`06`–`08` 已经把安全底座、能力声明（Capability Manifest）、跨 Worker 限流、`evidence.capture()` 留证与 `cutoff` 冻结、以及 `downstream_mcp.py` 做得非常扎实。但在对照 `docs/PRODUCT.md`（“先借力不自建”）和 `docs/RESEARCH_QUEUE.md`（R01–R16）审视当前代码时，公开研究（`public`）侧存在三处明显的扩展天花板：

1. **接口被锁死在 `(provider, 单个预计算字符串 reference)`，难以承载多参数查询与通用外部 MCP**
   - 现状 `list_research_tools` + `capture_public` 的零信任防注入思路非常好，但把所有公开工具都压扁成单个预计算字符串后，无法支持真实研究常见的多参数检索（如按主题+年份搜论文、按日期窗口查披露、按标的查 ETF 持仓），也导致抽出来的 `downstream_mcp.py` 在 `public` 侧暂时无法平滑接入第三方研究 MCP。

2. **学术文献检索目前难以用于真实探索**
   - `crossref_work` 仅允许查询用户原始问题文本中已经显式写出的 DOI。如果用户没有提前自己找好 DOI 贴进去，Worker 无法按机制/主题/关键词主动检索相关原始论文与独立复现。

3. **公开财务/披露采集仍偏重手写且覆盖面窄**
   - `portfolio` 侧已经很好地借力了开源项目 Wealthfolio 的原生 MCP，但 `public` 侧依然零新增成熟外部库或下游 MCP，继续在 `public_sources.py` 维护手写解析（`sec_quarterly` 仅覆盖营收与营业利润两个字段，缺少 Form 4、8-K 分项、ETF 持仓穿透等能力），限制了对 `docs/RESEARCH_QUEUE.md` 中更多高价值题（如 R03、R05、R06/R07）的解锁。

---

## 二、期望探索与解决的方向

1. **在保留 06 零信任与留证底座的前提下，评估演进到“受控渐进式工具加载（Controlled Progressive Loading）”**
   - 保留 `public` / `portfolio` 严格隔离、人工审核的工具目录与 Capability Manifest、跨 Worker 冷却、原始证据落盘与 `cutoff` 纪律。
   - 评估在目录发现（Layer 1）与执行（Layer 3）之间，引入受控的按需 Schema 发现与类型化多参数校验（Layer 2），既避免把大量下游工具 Schema 平铺灌爆上下文，又允许经过审核的公共工具（无论是 Python 库、官方 REST API 还是配置化的下游 MCP Server）接收有严格边界与校验的多参数查询，同时防止提示词注入导致的数据外泄或 SSRF。

2. **真正落实 `public` 侧的“先借力不自建”**
   - **学术文献检索**：独立调研并评估接入免费、活跃维护、可持续的学术检索源（如 OpenAlex API 或你评估出的更优免费方案/MCP），支持按主题/关键词/年份检索论文与复现线索，同时保留出处与元数据声明。
   - **公开披露与研究数据**：结合 `docs/RESEARCH_QUEUE.md` 的剩余真实题目（如 R03 Form 4 / 公开申报、R06/R07 ETF 持仓穿透、完整财报三表与 8-K 分项等），独立评估是否引入成熟维护的轻量开源库或外部 MCP（例如 `edgartools` 或你调研出的更佳方案）来替代或收口受限的手写解析；如果不引入重型依赖有更好解法，也可以给出你的取舍。

3. **顺手推进 `RESEARCH_QUEUE.md` 的下一个真实切口（按 ROI 自选）**
   - 若上述外部能力打通后能低成本解锁 `docs/RESEARCH_QUEUE.md` 中的 1–2 道新题（例如 R03 企业高管部分、R05 条件相关性、或 R06/R07 ETF 穿透），可做端到端验证；严守 Research Harness 边界，数据不足时如实标明缺口与结论上限。

---

## 三、验收标准（聚焦、轻验收）

1. **安全与严谨性不退化**：`public` 与 `portfolio` 隔离不被破坏；新增多参数查询有严格的 Schema 边界、域约束与参数校验；所有外部抓取结果仍走统一留证、限流与 `cutoff` 纪律。
2. **聚焦自动化测试**：覆盖受控多参数工具发现与调用、非法参数/越界拒绝、新接入的文献检索与公开披露能力（含缺口/限流降级），确保全量测试通过。
3. **文档与简洁汇报**：同步更新 `docs/ARCHITECTURE.md` / `docs/OPERATIONS.md`；完成后用几行说明你的调研与架构取舍（包括你决定不做或简化了什么）、改动范围及测试结果。
