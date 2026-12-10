# Prompt 04：沉淀全仓唯一产品与核心设计总文档 `docs/PRODUCT.md`

> 用途：在存有历史调研/讨论记录的机器上运行，把分散在历史聊天、Git 历史早期思想与最新共识里的核心产品原则，一次性收敛为全仓唯一、长期维护的 `docs/PRODUCT.md`，并挂接到 `AGENTS.md` 与 `README.md`。

---

请帮我为 `ai-stock-insight` 沉淀一份全仓唯一、长期维护的产品与核心设计总文档 `docs/PRODUCT.md`，并挂接到 `AGENTS.md` 和 `README.md`。

### 一、你的信息来源（请先通读再提炼，切勿照搬旧垃圾）
1. **本机历史上下文**：回顾我在这台机器上与你讨论过的关于 Stock Insight 的产品设想、科学炒股/量化方法、现成工具复用（开源库/第三方 MCP）、监控与分析闭环等所有重要思路与笔记。
2. **Git 历史中的早期核心思想（只读提取，绝对不要恢复任何已删除的历史文件）**：
   - 可通过 `git show` 查阅清理前提交（如 `a5dd18a`）里最核心的几份思想文档：`note.md`、`research-desk-design.md`、`decision-memo.md`、`docs/chats/`，以及历史文档中的 `INVESTMENT_FOUNDATIONS.md`、`DECISIONS_AND_OPEN_ITEMS.md`、`personal-agent-product.md`。
   - **只抽取真正代表我长期产品理念的原则与取舍**，彻底过滤掉过时的实现细节、旧文件名、旧测试数量和一次性验收记录。
3. **当前最新 `main` 与最新已拍板的共识**：
   - **双支柱与闭环**：
     1) **Monitoring**：低延迟、免费数据源优先、覆盖 Watchlist 个股 + 全市场/政策/外交/AI 重大突发、支持断档回补（防告警风暴）、按重要度与时效做 Tier 分级（T1 即推 / T2 定时简报 / T3 静默）、**先分析再决定推不推**，彻底摆脱“新闻推送器”感；
     2) **Scientific Insight & Analysis**：任何投资直觉或想法必须经过**科学金融/量化实证方法**验证与证伪，拒绝拍脑袋主观作文；
     3) **反哺闭环**：经科学验证成立的分析方法、因子与信号，要能沉淀复用并反哺给 Monitoring 持续盯盘。
   - **借力现成工具原则（核心红线）**：我不想自己开发并长期维护一堆分析工具；Stock Insight 自己只管轻核心（监控调度、编排、数据与证据契约、结果沉淀），具体分析算力优先拉现成的成熟开源库、专业金融工具或第三方 MCP 组合复用。
   - **全面押注 Personal AI Assistant 生态**：主交互与通知只走个人 AI 助手（ChatGPT Dot、Meta Muse、未来的 Claude Duet、Grokbot 等），不接 Telegram 等传统推送；优先复用个人助手自带的订阅额度（quota）作为通用异步推理层（Pull-First + 可选 Push），且这套机制尽量低耦合、未来可复用到其他个人 App。
   - **UI、Portfolio 与 Memory 边界**：
     - Web UI 追求现代、酷炫、极简、**图形优先于文字**，默认只看图形与极短结论，点开才看克制详情；
     - Portfolio 当前唯一明确的需求是**持仓隐性相关性与产业链重叠透视**（如识别 NVDA + COHR + LITE 的同源风险），不做重型券商记账或交易执行；
     - 未来会接入我独立开发的 **North Star Memory** 记随手 stock idea，本项目只保留极薄可插拔接口，不在此重造完整记忆系统。
   - **部署与工程纪律**：终态为 24/7 Linux 单机（复用个人 Cloudflare 域名开免费子域名 Tunnel + Access），保留最薄 Windows 本地开发兼容；遵循 `AGENTS.md` 的轻验收、反臃肿原则。

### 二、输出要求
1. **生成 `docs/PRODUCT.md`**（中文为主，关键术语保留英文）：
   - 严格控制在 **150–300 行以内**，高信息密度、拒绝车轱辘废话、不写具体代码实现细节和文件清单（代码实现留在 `docs/ARCHITECTURE.md`）。
   - 结构包含：
     1. **项目定位与为什么做（Why）**
     2. **核心双支柱与反哺闭环（Monitoring + Scientific Analysis）**
     3. **不可妥协的设计原则（借力现成工具、科学实证、AI 助手优先、证据/时点/隐私纪律、现代极简视觉）**
     4. **能力地图与明确不做的事（In Scope vs Non-Goals）**
     5. **关键决策表（Decision Log）与尚未决定的问题（Open Questions）**
2. **同步小改两处入口引用**：
   - 在 `AGENTS.md` 开头补充明确规则：规划、讨论或实现前必须先读 `docs/PRODUCT.md`；今后任何新的产品取舍必须原地更新 `docs/PRODUCT.md`，不得另起散落的新设计文档；
   - 在 `README.md` 顶部补充 `docs/PRODUCT.md` 的清晰链接，并对齐一句话定位。
3. **先不要直接 push，先给我看结果并单列一份“新旧冲突清单”**：
   - 如果你在本机旧聊天/Git 历史里发现与上述最新共识有冲突、或者我以前提过但上面漏掉的重要想法，**单独列出来向我确认**；等我拍板微调完 `docs/PRODUCT.md` 后再提交并 push 到 `main`。
