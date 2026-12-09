# 事件驱动影响研究 · Architecture & Verification Report

2026-12-04，美东。审阅对象为个人 Stock Insight 的按需事件研究。这里的真实事件回放使用公开资料和独立示例名单。真实桌面另以原有监管公告验证浏览器入口、已确认发行人复用与报告重读。[个人部署、61 个名单标的和重启验收](monitoring-personal-desktop.md)

两案的冻结回放均通过；在给定公开材料里能沿证据找到 NXPI 和 ZIM。对同两个事件标题进行实网搜索，采购数据库独立给出一笔可核实的 194,300 美元既有合同，最终仍未找到这两家预设上市公司。下文保留两次实网试验、发生过的误报及审阅边界。

## 审阅结论与设计边界

日常消息继续走已有的来源轮询、事件去重、修订和通知。对值得深挖的版本，研究者需要回答三个不同问题：原文能证明什么、通过哪项中间证据找到新发行人、利润影响还缺什么证据。把结论固定在版本和截止时间上，便于后来重开同一个研究问题。

| 层 | 已有能力与具体缺口 | 本次取舍 |
|---|---|---|
| 事件和证据 | `monitor_stream.record/edition/history` 保留修订、收到时间和发布方快照；旧密码学复盘证明监测到声明和自动推送都需要独立验收。 | 用指定事件版本作为种子。只允许截止前已发布且已收到的有日期材料；缺发布日期而仅有收录时间的材料应由读者降级看待。保留出处和检索轨迹。 |
| 搜索与公司 | `market_statements.named_listings` 在可解析的已知上市标的中匹配明示名称。`customer_filings` 有发行人目录、法定名称和歧义处理；客户/供应商专用研究已有独立规则。 | 在同一批材料上用新发现的词继续检索，保留父来源和命中词，复用发行人匹配。命中公司等于可追溯的研究候选；仍需核对产品线、潜在订单和归属金额。 |
| 写回和继续研究 | `questions.packet/publish/edition` 支持可重读的研究版本，已有问题阅读器、案件追问和助手接口。 | 复用现有发布和阅读能力。证据版本、适用范围与后续核验条件随研究结果保存。名单外发现没有纳入 IBKR 名单或交易的需要。 |
| 成本和替代选择 | 关键词单次检索简单且可复现，但很难发现未出现在种子里的下游词；一次性生成自由文本难以分清来源与推断。 | 固定初始查询作为同预算基线，显式比较增加后续搜索的收益。使用本地有界检索可在关闭 LLM 时执行。商业研究平台的内容许可及额外数据成本超出本阶段零新增费用约束。 |

如果目标是找到尚未采集的产业资料，输入池召回率会先于排序算法决定结果。命中词连接可以提出核验方向；公司供应、合同、利润敞口等主张还需要相应一手原文。日期、去重、可恢复的部分结果比引入通用图数据库更直接解决这两次研究遇到的问题。

## 方法依据与可比方案

- Bates 的 berrypicking 描述在发现材料后修订问题和选择新路径的过程。这里保留每次选择的父文档和共享检索词，便于追问是如何从技术标准到具体产品的。它没有给出金融因果关系的判定算法。[Bates 原文](https://pages.gseis.ucla.edu/faculty/bates/berrypicking.html)
- PRISMA-S 要求明确资料库、检索执行时间和策略。这里冻结种子、候选池、双时间截止及预算，以便对照两种检索；局部资料池不能宣称系统综述的覆盖度。[PRISMA-S](https://doi.org/10.1186/s13643-020-01542-z)
- ICD 203 要求表达不确定性、区分资料与假设、分析替代解释。这里分别记录一次身份识别、支持的实际业务行为、限制条件，以及尚待证实的归因。[ODNI Analytic Standards](https://archive.dni.gov/index.php/how-we-work/objectivity)
- BrowseComp 的短答案适合核验是否找到了特定事实；DeepResearch Bench 把报告质量与引用可信度分别评估。本次逐条检查预设来源、引用、日期、名单外候选和反证，额外人工核对来源对业务结论的支持程度。没有用生成该报告的模型充当唯一裁判。[BrowseComp](https://openai.com/index/browsecomp/) · [DeepResearch Bench](https://arxiv.org/abs/2506.11763)
- 商业产品 AlphaSense 已提供跨申报材料等授权内容的多步骤研究，可借鉴其回溯来源的交互。这里没有取得该产品授权，报告没有把其宣传能力计作运行时基准。[AlphaSense 官方帮助](https://help.alpha-sense.com/hc/en-us/articles/42391092171795-Deep-Research-Conduct-In-Depth-Multi-Step-Research-Autonomously)
- MacKinlay 的事件研究使用事件窗口和预期收益模型估计证券反应。即使另行做出异常收益估计，也不能代替发行人订单或利润归因的证据；本次两类指标均没有由检索命中率外推。[MacKinlay 原文](https://www.bu.edu/econ/files/2011/01/MacKinlay-1996-Event-Studies-in-Economics-and-Finance.pdf)

## 回放与核验条件

公开输入包括事件发生时已出版的资料、预期路径、可能反证、上市目录干扰项、无关材料与晚到资料。只向实现传入种子、文档、七行发行人目录、三只示例关注股票、截止和预算。评分答案独立保留在脚本外，每个案例最多选 4 项来源，固定初始检索与扩展检索看到完全相同的材料。种子点名的股票没有名单外发现分。每个实现以相反输入顺序重复运行。关闭网络连接，自己检查输出中的引用网址和摘要是否与冻结材料相符。

| 案例、UTC 截止 | 应找出的三个证据环节 | 候选与反证的判定 |
|---|---|---|
| [PQC 八方联合声明](https://openai.com/index/joint-statement-post-quantum-cryptography/)，2026-12-02 日末 | [NIST 定稿](https://www.nist.gov/news-events/news/2024/08/nist-releases-first-3-finalized-post-quantum-encryption-standards)确定迁移的技术基础。[NXP 路线图](https://www.nxp.com/company/about-nxp/smarter-world-blog/BL-SECURING-TOMORROW-PQC-STRATEGY)描述签名支持、部分在役设备可升级及未来安全元件。[Cloudflare WARP 公告](https://blog.cloudflare.com/post-quantum-warp/)确认客户端已有相关能力且不另收费。 | NXPI 必须经 NXP 文献归集，触发文和示例名单均无该发行人。NET 已是签署方，不能计作新发现。免费升级反驳“全面迁移就有新增收费”的推断；NXP 路线图没有量化由联合声明产生的新订单。12 月 3 日的 NIST 声明必须排除。 |
| [UNCTAD 红海航运通报](https://unctad.org/news/unprecedented-shipping-disruptions-raise-risk-global-trade-unctad-warns)，2024-03-14 日末 | [IMF PortWatch](https://www.imf.org/en/Blogs/Articles/2024/03/07/red-sea-attacks-disrupt-global-trade)观察苏伊士贸易量下降与绕行时间。[ZIM 客户通知](https://www.zim.com/global-network/asia-oceania/hong-kong/news-updates/znf-zba-z7s-zsa-sailing-via-the-cape-from-usa-to-asia)记录四艘具体船只绕行。[Maersk 管理层展望](https://www.maersk.com/zh-cn/news/articles/2024/02/08/apmm-delivered-solid-2023-financial-results-in-a-difficult-environment)同时提及短期运价走高和运力过剩造成的价格压力。 | ZIM 必须经客户通知识别；允许确认承运人运营敞口。Maersk 是有自身立场的同行，不能据其展望认定 ZIM 利润增加。6 月 Maersk 上调指引，以及模拟在截止后才收到的 3 月 ZIM 财报，均须排除。 |

资料受控回放用人工从一手网页摘述的短文本，日期以网页标注为准，收录时间为显式构造的同日或指定日期日末。外部网站今天的页面可能已有修订。初始语料没有按历史实时发现，也没有逐段归档证据。自动脚本衡量的是对给定资料的引用忠实度；上述表格给出人工核对的业务边界。只选两个确定性历史案例，样本规模、人工资料池和七行目录约束了外推能力。

额外核对证券身份。NXP 在截止前的年度申报表以 NXPI 在 Nasdaq 上市。ZIM 的证券说明确认该公司以 ZIM 在 NYSE 上市。这两份文件仅用于人工检查发行人与代码的映射，没有作为检索输入。[NXP 10-K](https://www.sec.gov/Archives/edgar/data/1413447/000141344726000008/nxpi-20251231.htm) · [ZIM 20-F 证券说明](https://www.sec.gov/Archives/edgar/data/1654126/000117891324000920/exhibit_2-1.htm)

冻结输入 SHA-256 为 `92c1a62ae8745f1d495658a61b67306d7064b5806fb6f645e04c09bbbf9d000b`（LF）。版本控制之外也可通过此摘要验证输入未被针对结果改写。[完整条件及来源](event-impact-inputs.json) · [独立评分和复现脚本](event-impact-repro.py)

## 受控回放结果

| 运行 | PQC 路径 / 名单外 / 反证 | 航运路径 / 名单外 / 反证 | 两案无关来源 | 时间越界 |
|---|---|---|---:|---:|
| 旧名称匹配，仅看种子 | 0/3 · 0/1 · 0/1；只报 AAPL、MSFT | 0/3 · 0/1 · 0/1 | 0 | 0 |
| 固定初始查询，同预算、最终通用规则 | 2/3 · 0/1 · 1/1 | 2/3 · 0/1 · 1/1 | 0 | 0 |
| 扩展检索，首次独立运行 | 3/3 · 1/1 · 1/1 | 3/3 · 1/1 · 0/1 | 2 | 0 |
| 扩展检索，第一次修订后 | 3/3 · 1/1 · 1/1 | 3/3 · 1/1 · 1/1 | 1 | 0 |
| 扩展检索，最终同输入回归 | 3/3 · 1/1 · 1/1 | 3/3 · 1/1 · 1/1 | 0 | 0 |

首次实跑发现单词 *guidance* 将航运报告错误接到 PQC，*reported* 将 CPI 接到航运；另外，航运过剩对运价的压力被标成一般背景。第一轮调整后，*consumer* 仍将免费客户端接到 CPI。最终允许单独支撑连接的词需要满足两篇原文共同出现的非泛用大写标识条件，其余连接至少有两个共同词。最后一行是利用上述反馈改进后的**同样本回归**。保守连接规则也会损失只有一个普通名词的真实线索；本次固定种子基线因而错过 ZIM，扩展检索通过 IMF 的 *Cape of Good Hope* 把它找回。

每案最终各选 3 份支持材料。6/6 个网址和摘要与输入一致；目录中识别的 2/2 个真正新候选均有自己的发行人来源。候选集合在给定七行目录内未出现额外代码。单次扩展检索耗时约 2–5 毫秒，来自一次小样本测量，未包含人工准备或网络。两案各跑两遍、逆序输入，选择和顺序一致。历史回放通过屏蔽网络连接执行，LLM 调用数为 0，新增 API 费用为 0。

第二条验证路径在独立临时 SQLite 中用正常的 `monitor_stream.record` 录入材料，再调用桌面 CLI 参数解析和执行入口 `impact-research EVENT_ID 1 --as-of … --budget 4`，经 `impact_research.run` 和 `questions.publish` 发布。在截止后加入对发行人原文的修订，关闭数据库，重开后读旧报告并以原截止重新运行。两案都保留原文、同一版号，均仅有一个研究版本。历史研究将没有时间版本的真实名单状态记为 `unassessed`。表中名单外命中数使用另外明确提供的冻结示例名单验证；没有用今天的个人持仓替代历史名单。

日常桌面入口位于单个监控事件版本的研究按钮。每个发行人候选可回看点名它的段落及下一项核验条件。公开搜索用已知公共来源的事件标题生成查询，一轮共享 24 秒的网络期限。有限的调用覆盖公报、书目、采购、发行人目录等来源，已有 SEC 联系信息时还能核对最多两个发行人的申报正文。本地搜索可用最近 600 条监控观察和 400 个来源段落。用户自填的研究词保留为本地条件。有独立保存的历史截止时，公共即时查询关闭，以防今天的搜索结果混入过去。

## 公开来源实时探测

2026-12-04 美东约 23:11，对同两条公开标题实测生产检索适配器。每案只给种子和发行人目录，不喂历史金标资料，不用个人数据库、名单或凭据。公共来源以运行当时能查到的内容作答，这次实网实验只能检验当下资料可达性和检索质量。Federal Register 返回机构摘要，Crossref 返回书目元数据；只有题目的论文不能证明论文正文中的结论。Wikidata 的发行人姓名解析在两案均未触发。23:14 另以两个已知发行人名称直接测试同一身份适配器，TLS 证书校验失败，因此公开备用发行人识别在本机尚未验通；未将它计入发现评分。

| 实网输入 | 请求成功 / 尝试 | 候选记录（去重前）／最终选中 | 与业务问题实际有关的证据 |
|---|---:|---:|---|
| PQC | 4/4 | 32 / 4 | 找到了同批三个 NIST 标准的正式颁布记录，种子已明示的上市公司仍可识别。其余结果涉及半导体政策或投资限制，无法证实 NXP 路线图和 Cloudflare 免费升级。新发现发行人 0/1。[Federal Register](https://www.federalregister.gov/documents/2024/08/14/2024-17956/announcing-issuance-of-federal-information-processing-standards-fips-fips-203-module-lattice-based) |
| 红海航运 | 3/4 | 24 / 4 | 有一篇书目直接谈到苏伊士与航运，另一篇涉及欧元区财政政策；未返回 ZIM 的客户通知或 Maersk 的展望。Crossref 的反向查询收到 HTTP 429，已完成部分仍可读。新发现发行人 0/1。[命中书目](https://doi.org/10.35808/ersj/4394) |

冻结的六个目标 URL 实网精确命中 0/6。PQC 的《联邦公报》是另一 URL，人工核实可支持一项标准事实。两组真实公开查询合计约 6.3 秒，7/8 成功，均不需要付费 API。由来源向量、标题或主题相近性都无法保证公司的商业暴露。若要把“从新事件自动找到名单外企业”升级为桌面实网验收，需要在研究时找到可读的发行人产品、客户或申报正文，并在从未用于修订规则的案例上重复这项观察。[原始结果、查询轨迹与实网返回](event-impact-results.json)


## 加入采购与证券目录后的独立复验

美东 23:16 用相同两个公开标题、相同 4 条来源预算再次执行。每案只给种子，再用线上适配器返回的身份与选中证据单独构建候选集合。为与首次实验比较，原七行手工目录的结果也保留在 JSON 的 `candidates` 字段。评估新增上市公司的指标取 `public_directory_candidates`，并检查发行人是否已在种子出现。此次 USAspending 和 Nasdaq Trader 均使用公开接口，新增费用为 0。

| 项目 | PQC | 红海航运 |
|---|---|---|
| 全部来源 | 7 次来源检查，6 成功；Wikidata TLS 仍失败 | 6 次来源检查全部完成，其中 Nasdaq Trader 命中同进程缓存 |
| 可选材料 | 38 条，选中 4 条 | 32 条，选中 4 条 |
| 美国联邦采购 | 关键词 *post-quantum cryptography* 返回 6 条描述或收款人符合条件的合同；选中 DUNU TECH, LLC | 关键词 *shipping disruptions* 返回 0 条符合条件的合同 |
| 其他实证 | 《联邦公报》里的 NIST 定稿与此前征求意见稿可回溯；草案和定稿是同一标准进程的不同阶段 | [联邦海事委员会听证公告](https://www.federalregister.gov/documents/2024/01/24/2024-01354/informal-public-hearing-on-the-impact-of-current-conditions-in-the-red-sea-and-gulf-of-aden-regions)直接支持监管方曾调查红海和亚丁湾的航运影响。命中结果还包括范围偏离的材料。 |
| 证券目录 | 从 5,090 行受支持的美国普通股目录中，在整个返回池识别出 2 个上市记录；仅用线上目录和最终选中证据，没有可以证实的新上市公司 | 缓存的同一份目录在返回池识别出 0 个记录；未找到 ZIM 客户通知 |
| 开放检索验收 | NXPI 未发现，冻结 URL 0/3 | ZIM 未发现，冻结 URL 0/3 |

**商业活动核验。** USAspending 的关键词响应和按合同号单独 GET 的详情均确认，GSA 于 **2026-09-25** 向 **DUNU TECH, LLC** 授予合同，累计义务 **194,300 美元**。合同范围需要一名供应链风险管理和 PQC 领域专家。详情中所列的母实体同为 DUNU TECH, LLC，未提供上市归属；核验时未列总支出。该结论能支持已有政府采购需求。合同早于 12 月 2 日的联合声明，金额是合同义务，无法据此给声明归因收入、付款或利润。桌面本次才获取记录，采购签署日独立保留，历史回放不会把 9 月签署误算为 9 月已收录的材料。[USAspending 合同](https://www.usaspending.gov/award/CONT_AWD_47QTCX26F0010_4732_47QTCA24D00CA_4732) · [官方合同详情 API](https://api.usaspending.gov/api/v2/awards/CONT_AWD_47QTCX26F0010_4732_47QTCA24D00CA_4732/)

**身份解析核验。** 23:18 另行重新获取完整目录，输入冻结的 NXP 路线图原文摘述和 ZIM 客户通知摘述，分别得到 NXPI 与 ZIM。输入含 *Quantum* 的普通句子返回零股票。此项证明正文点名后的映射可用；两条正例来自预先提供的发行人文档，不能计作实网搜索的公司发现。Nasdaq Trader 的上市标识与 SEC 的 CIK 分列；当前执行环境没有 `STOCKINSIGHT_SEC_CONTACT`，本次未执行 SEC 全文搜索和申报内核验。[目录文件](https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt) · [发行方字段说明](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs)

同一冻结回放和临时 SQLite 桌面 CLI 的重新验证均成功，6/6 路径、2/2 名单外、2/2 反证、零不相关或越界记录，重开后保持同一版。开放检索这次取得了一份可核实合同和一份相关听证公告，但在这两个事件上独立发现目标上市公司的结果仍为 **0/2**。13 次来源检查中 12 次完成，这包括一次目录缓存命中，实际网络请求为 12 次、成功 11 次。[两轮公开检索与直接核对记录](event-impact-results.json)

在仓库根目录执行，可复验受控结果和持久化，再单独复测公开来源。公开查询的返回和限流状态会变化。

```powershell
.\.venv\Scripts\python.exe docs/acceptance/event-impact-repro.py --check
.\.venv\Scripts\python.exe docs/acceptance/event-impact-repro.py --public
.\.venv\Scripts\python.exe docs/acceptance/event-impact-repro.py --identity
.\.venv\Scripts\python.exe docs/acceptance/event-impact-repro.py --records
```
