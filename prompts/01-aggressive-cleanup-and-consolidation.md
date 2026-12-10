# Codex 任务指令：Stock Insight 激进清理、架构收口与跨平台整理

> 使用说明：本文件用于直接驱动 Codex 完成仓库的彻底瘦身与架构收口。目标、红线和裁撤范围已明确，**具体模块拆分、schema 设计、重构步骤和实现细节由 Codex 自主调研并决定**。

---

## 一、背景与终态目标

当前仓库同时叠加了四代历史实现（旧 `stockwatch/`、`monitor.py` 15 个串行 tick、Plan 001–010 专项分支、Windows 本机试用/离线同步 Reader/本地 Qwen 沙箱、最新流式监控与 MCP 引擎，以及 38 步 SQLite 迁移和 160+ 份历史验收文档），维护成本和上下文噪音过高。

本次任务的目标是做一次**激进、干净的清理与架构收口**，让项目回到清晰、精干、可持续演进的单体内核：

1. **终态形态（24/7 服务器优先 + 干净的跨平台兼容）**：
   - 未来运行在 **24/7 常驻 Linux 服务器** 上，同时在过渡期保留**最薄、完全隔离的 Windows 本机测试兼容层**。
   - 一个统一的 Python 单体核心（FastAPI + SQLite）对外提供两个清晰界面：
     - **MCP 引擎**：负责持续监控、事件去重/定级、主动事件推送（`alert.qualified`、`research.requested`），以及供外部 Personal Agent（ChatGPT Dot 及未来其他助手）调用的受限研究/证据工具。
     - **Web 分析工作台（Workbench）**：面向本人的深度分析可视化入口，聚焦四大主干：**Monitor / Research / Watchlist (Following) / Portfolio**，外加精简的 **Status** 页。
2. **严格遵守仓库根目录更新后的 `AGENTS.md`**：
   - 轻量化验收，禁止继续生产 `docs/acceptance/*`、repro 脚本和长篇验收台账；
   - 禁止保留新旧并存的冗余代码和文档（Git 历史即归档）；
   - 禁止“打地鼠式”个案正则补丁。

---

## 二、明确授权的激进清理范围（不要保守）

请在通读全仓引用关系后，果断删除以下过时内容及对应的路由、模板、表、示例脚本和测试：

### 1. 历史文档与高仪式感验收残留（彻底清理）
- 删除历史多代设计稿与验收档案：`docs/acceptance/`、`docs/stock-insight-v3/`、`docs/stock-insight-guided-research-2026-11-26/`、`docs/stock-insight-design-guide-v0.3/`、`docs/architecture-review-v0.3/`、`docs/chats/`、`docs/product-architecture/`、旧 `docs/implementation-*.md`、过时的试用/操作文档，以及根目录遗留文档（`design.md`、`decision-memo.md`、`monitoring-research.md`、`research-desk-design.md`、`note.md`）和 `scripts/verify_*.py`。
- 只保留极简的活文档：
  - 重写精简版 `README.md`（定位、核心结构、Linux/macOS/Windows 启动方式、测试命令）；
  - 最多 1–2 份精简当前文档（如 `docs/ARCHITECTURE.md`、`docs/OPERATIONS.md` — 覆盖 24/7 Linux 部署、Windows 过渡启动、MCP/Dot 接入与数据源说明）；
  - 精简 `CLAUDE.md`（与 `AGENTS.md` 对齐或直接指向 `AGENTS.md`，避免两套规则冲突）。

### 2. 过渡期子系统、旧包与零引用残留（直接清除）
- **离线同步 Reader 与双工作区试用**：`Start-Research-Trial.cmd`、`question_reader.py`、`question_sync.py`、`question_pilot.py`、`Design trial` 反馈流及相关双端口试用逻辑（未来 24/7 服务器常在线，不再需要第二套离线同步库）。
- **Windows 本地小模型 AppContainer 沙箱**：`local_model.py`、`model_sandbox.py`、`model_access.py`。
- **旧独立包 `stockwatch/`**：整体移除（含其专属 CLI、测试与 `examples/` 中仅服务于它的文件）；若 `supplier.py` 仅作为 `stockwatch` 包装存在，一并移除。
- **零引用/历史实验代码**：`codex_worker.py`、`replay_client.py`、`server_rehearsal.py`、`impact_legacy.py` 等无主干价值的遗留文件。
- **Plan 001–010 中偏特化、游离于四大主干之外的分支**：如 `cma_announcements.py`、`mergers.py` / `merger_sources.py`、`customer_research.py` / `customer_filings.py`、`forecast_review.py` / `forecast_sources.py`、`selection.py` / `selection_reviews.py`、`exposure.py`、`agenda.py` 的复杂方法提案/议程体系，以及 `methods.py` 中与核心研究/财务比较无关的臃肿分支。

### 3. SQLite Schema 彻底重置（允许全新干净 Schema）
- **明确允许不兼容旧 Windows 个人库**（旧库已由用户自行离线备份）。
- 甩掉 `stockinsight/db.py` 里 38 步历史增量迁移包袱，针对收口后的核心领域模型重新整理为**一套干净、可读、最小化的基线 Schema**（保留迁移机制本身，从干净的 v1 起步）。

### 4. 两套监控引擎二合一 & 清理特化正则
- 彻底消除当前 `web.py` 中 `monitor.run_foreground`（旧 15 个串行 tick + `monitor_schedules`/`proactive`）与 `monitor_stream.run_foreground`（新流式监控 + `feed_state`/`qualified_alerts`）两套并存的局面。
- 收口为**唯一一套清晰的监控管线**：数据源采集 → 统一事件/证据存储与去重 → 资格判定与告警队列 → MCP 推送 + Workbench 展示。
- 清理 `monitor_alerts.py`、`market_statements.py`、`monitor_feeds.py`、`proactive.py` 中的个案特化正则和零散硬编码（例如单次密码学政策词表、针对某笔数据中心散热并购的特定正则、单案司法部链接正则等）：
  - 确定性规则只保留通用的高信噪比结构化能力（去重、来源健康/缺口、自选标的匹配、SEC 申报/8-K、停牌、宏观日历/官方发布等）；
  - 为开放世界/名单外重大事件的语义筛选预留清晰的抽象接口（供后续轻量 LLM 分类器或 MCP Agent 接入），默认不强制触发付费 API。

---

## 三、必须保留的核心资产与架构要求

清理可以非常激进，但以下核心资产与原则必须稳妥保留并整理干净：

1. **四大 Workbench 主干 + Status**：
   - **Monitor**：事件流、来源健康与覆盖缺口、重大首报与投递状态；
   - **Research**：提问与续问、带原文引用和来源 hash 的研究案件/结论历史、确定性财务/数据对比；
   - **Watchlist (Following)**：自选名单快照导入（只读镜像、防误删保护）、ticker/交易所/CIK 身份解析、按自选驱动监控来源；
   - **Portfolio**：独立的冻结快照组合分析与资金方案对比（严格隔离权限，普通研究工具不可访问真实持仓）；
   - **Status**：运行状态、来源健康、MCP 连接/投递回执、基础备份/恢复。
2. **MCP 引擎核心能力**：
   - 保留清晰、稳定的 Streamable HTTP MCP 端点（及精简的本地 stdio 适配如仍有必要）；
   - 保留 `alert.qualified` 和 `research.requested` 等持久化事件队列、签名回调、重试与幂等语义；
   - 保留面向个人助手（Dot 等）的核心只读/研究工具面（健康检查、自选名单、首报读取、案件与证据读取、研究提交、受独立权限保护的组合分析）。
3. **干净的跨平台兼容（Linux 24/7 优先 + 最薄 Windows 层）**：
   - **核心引擎 100% 跨平台**：配置与密钥存储抽象化（支持环境变量 / 权限受限本地密钥文件，不再要求核心路径依赖 Windows DPAPI），支持在 Linux 下通过标准 CLI / `systemd`（整理精简 `ops/server_single_node/`）或容器 24/7 运行；
   - **最薄的 Windows 过渡外壳**：保留一个极薄、与核心完全解耦的 Windows 本机启动入口（例如极简 `Start-StockInsight.cmd` 及可选的轻量化本机运行封装，具体形态由 Codex 权衡最简方案），确保在 Windows 上本地测试方便，但移除任何反向侵入核心代码的 Windows 专属耦合；
   - MCP 接入层同时兼容本地隧道测试（如 OpenAI Secure MCP Tunnel）与未来服务器直连 HTTPS + 鉴权扩展。
4. **核心工程纪律不变**：
   - 保持时间字段分离（发布/发生时间 vs 本机收件时间 vs cutoff）和证据可溯源；
   - 保持单机模块化单体 + SQLite（WAL/事务安全、单调度器锁、幂等外发）；
   - 保持现有隐私与无交易边界。

---

## 四、给 Codex 的工作方式建议与完成标准

- **自主决策**：请先快速盘点现有依赖图，拟定你认为最合理的模块结构、精简后的表结构、路由清单与清理顺序，然后直接分步推进落地（可按“清理文档与死代码 → 合并监控与重置 Schema → 跨平台解耦与精简 UI/MCP → 整理测试”或你认为更顺畅的节奏组织提交）。
- **完成标准（遵循轻验收原则，不要过度堆仪式）**：
  1. 仓库中不再存在多代并行的监控引擎、38 步旧迁移、旧 `stockwatch/`、离线 Reader、本地小模型沙箱、特化个案正则和海量 `docs/acceptance/` 历史文档；
  2. 核心服务能在 Linux/POSIX 环境下干净启动运行，且保留最薄、清晰隔离的 Windows 本机启动兼容；
  3. 同步精简并更新 `tests/`，使保留的核心模块（监控、证据/研究、自选、组合、MCP、跨平台配置/启动）的自动化测试全部通过；
  4. 结束后只需给出一份**简洁明了的总结**：删掉了什么、保留/合并后的核心架构概览、新的表结构与入口命令、测试运行结果，以及后续接入 LLM 语义筛选或正式上 Linux 服务器前最值得注意的 2–3 个遗留点。
