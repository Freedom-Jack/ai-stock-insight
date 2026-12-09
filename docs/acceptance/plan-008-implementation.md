# Plan 008 实施记录 · 从发行人年报发现上市客户

只把 Church & Dwight（CHD）加入一份命名名单，再从 Today 选择持续检查这份名单的主要上市客户。主机从 CHD 的 2024 年报识别出 Walmart，生成带有依据的阅读版。2024 年和 2023 年，Walmart 及其关联方均贡献 CHD 合并净销售额的 23%，2022 年为 24%。用户随后能查 Walmart 自己披露的库存情况。这两个步骤都保留了首次出现的公司、原句、财年和出处。[CHD 10-K](https://www.sec.gov/Archives/edgar/data/313927/000095017025019801/chd-20241231.htm) · [Walmart 业绩公告](https://stock.walmart.com/sec-filings/all-sec-filings/content/0000104169-25-000010/earningsreleasefy25q4.htm)

## 产品入口

- 从 **Today → Discover major customers in annual filings** 或名单页进入。范围可选一只已有证券、一份外部命名名单或整个关注范围。用户也能在既有研究委托中写“留意主要上市客户”。默认检查自委托建立前 400 天起、在 SEC recent submissions 索引范围内的 10-K 和 10-K/A。默认单委托每天 3 次调查，可设为 1 至 12 次，与其他调查共享全局每天 24 次的预算。
- 阅读版列出发行人和客户、报告期、百分比的分母、原句及段落位置。客户身份使用有日期的 SEC 法人目录和 CIK。涉及未明确归属的子公司、同名公司或匿名客户时，发现页保留原词和歧义，持续研究操作需要唯一的法人身份。历史材料显示核实身份的时间，选择交易所或证券类别需要另有当时的证据。
- 用户可直接开原件、读本地保存的完整文件或跳到证据段落。一次性追查会查客户自己的 SEC 索引，寻找供应商年报之后首份合资格的业绩披露。可读有 10-K、10-Q，或带 2.02 项的 8-K 及修订和同一申报内的业绩附件。发布前显示尚待客户披露，用户可再次检查。选 **Keep and monitor this issuer locally** 后开始本地每日检查。略过相同证据后保持略过，同一报告期出现实质修订会重新显示候选。外部名单的成员和顺序由原名单维护。

## 开发例的来源和时间

| 步骤 | 材料或时刻（UTC） | 在本机实际验证的内容 |
| --- | --- | --- |
| 供应商公开 | 2025-02-13 20:36:46 | SEC 接收页与 10-K 原文支持三年集中度。开发回放采用发行人投资者网站提供的完整 127 页年报 PDF，保存全部页面文字并转成 HTML，未筛选客户段落。 |
| 主机读取和出候选 | 受控 2025-02-14 12:00:04 | 从 CHD 一家公司起步，经目录、索引和完整正文得到 1 份合资格文件、1 份读完、1 份有观察结果、0 份待恢复。只发现 Walmart。有 1 段过长或无法分配的内容在覆盖记录中提示人工复看。 |
| 客户公开 | 2025-02-20 11:57:00 | Walmart 自己的 8-K 链到同期业绩附件。其全球库存同比增 2.8%，美国业务增 3.0%。这段披露未给出对 CHD 的订单金额。 |
| 用户追查 | 受控 2025-02-21 15:00:00 | 经 Walmart 的 CIK 和提交索引找到完整公告并保存引文。独立的发布前截点显示等待。一次性追查、采纳并重启后，原命名名单仍只有 CHD。 |

现场从发行人网站取得 CHD PDF（772,416 字节，SHA-256 `49e62538bea85248fd893fb7f322e9f76dc4782971291380bafd773d0dafeb3e`）、Walmart 8-K（48,516 字节）及业绩附件（782,280 字节，SHA-256 `5a6163ab1ab85cce7946e20e23f57386f39335f5a54b56dd19719707481fc8f4`）。开发回放使用 7 家企业的冻结身份资料。完整 CHD 文本转存为 428,318 字节 HTML，SHA-256 为 `510cc77f6c3dfa271ab83bbeac03f2a792c52f6528baecf113ba9384c465bf15`。这是发行人 PDF 的整份转录。SEC 原生 XHTML 有独立来源，本次应用未经真实联系信息向 EDGAR 发请求。回放中的收件时刻来自受控时钟；导入日期另行保存。桌面从提交委托到首次看见 Walmart 的一次实测为 6.64 秒，衡量的是本机处理已下载材料的时间。[CHD PDF](https://s203.q4cdn.com/233583214/files/doc_financials/2024/ar/Final-AR-for-website.pdf) · [CHD 的 SEC 接收记录](https://www.sec.gov/Archives/edgar/data/313927/000095017025019801/0000950170-25-019801-index.htm) · [Walmart 的 SEC 接收记录](https://www.sec.gov/Archives/edgar/data/104169/000010416925000010/0000104169-25-000010-index.htm) · [Walmart 8-K](https://stock.walmart.com/sec-filings/all-sec-filings/content/0000104169-25-000010/wmt-20250220.htm)

## 复现与恢复

普通主机从已有 SEC 索引取本次申报的 URL，检查主机名、CIK、accession 和文件名，再核对文内法人及财年。官方年报正文和客户业绩原件的限额为每份 24 MB。系统保存原字节、摘要、段落、首次收件和候选可读时间。相同文件跨多个适用委托只取一次；不同 accession 对应完全相同的正文时记录两次读取、只计一份独立证据。原件失败显示原因及下次可重试时刻，额度不足顺延到下一个 UTC 日。检查离线备份时可以读相同证据，来源任务保持休眠。

从新工作区运行归档回放。mirror 按 SEC 请求路径存放 `files/company_tickers_exchange.json`、`submissions/CIK….json`、`Archives/edgar/data/…` 下的完整正文和附件。输入只选原关注公司和时间窗，客户名称或代码、段落、提取好的数字都无需提供。

```powershell
.\.venv\Scripts\python.exe -B examples/customer-discovery/replay.py <mirror> <new-workspace> --issuer CHD --exchange NYSE --since 2025-02-01 --at 2025-02-14T12:00:00Z --follow-at 2025-02-21T15:00:00Z
.\.venv\Scripts\python.exe -B -m unittest tests.test_customer_research -v
.\.venv\Scripts\python.exe -B docs/acceptance/plan-006-repro.py --reading
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --financial
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --financial-gap
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --financial-adjacent
```

6 项客户研究测试通过，覆盖发布前后、名单归属、一次性与持续研究、重启、429 和定时恢复、额度和重复原件、修订后保留旧阅读版、同一财年不同百分比限定词，以及超 2 MB 完整正文在备份中的逐字节复读。构造的其他行业样本检验了两个点名客户、匿名、相似法人、子公司及明确归属、潜在客户、已终止关系和供应商反向。保留的 4 个财报首卡复现均通过，包括预计 400 万、实际 600 万与替换零件成本上涨三句连读，以及只解释相邻费用时保留本项原因缺口。独立留出的真实行业、漏检和准确率以 Verify 的报告为准。

## 候选指纹

同一候选在原生 Windows 上运行全部 396 项回归，393 项通过、3 项因环境条件跳过，用时 109.863 秒。用本机 Edge 从新名单执行 Today → 新委托 → Walmart → 一次追查 → 本地采纳 → Today，同轮观测到候选可见用时 14.04 秒。1280 与 390 像素视口的页面实际宽度分别为 1280 与 390。该测试阻断了外网，使用先前下载的完整材料。

工作区基线 `67a31b3`。以下 18 个文件按路径排序，以 UTF-8 路径、零字节和文件原字节的 SHA-256 依次拼接后再取 SHA-256，结果为 `b59cf34d9acd91fb7c3ff51ca2e665239dc39dd98f07f00cb8fea6ce29d3e80d`。原财报路径和迁移测试也在同一候选中。

- `examples/customer-discovery/replay.py`
- `stockinsight/backup.py`
- `stockinsight/customer_filings.py`
- `stockinsight/customer_research.py`
- `stockinsight/db.py`
- `stockinsight/disclosures.py`
- `stockinsight/evidence.py`
- `stockinsight/goals.py`
- `stockinsight/monitor.py`
- `stockinsight/priorities.py`
- `stockinsight/proactive.py`
- `stockinsight/sec_directory.py`
- `stockinsight/templates/customer_discovery.html`
- `stockinsight/templates/desk.html`
- `stockinsight/templates/priorities.html`
- `stockinsight/web.py`
- `tests/test_customer_research.py`
- `tests/test_insight_recovery.py`

## 根据首次独立验收修订

当前修订版沿用上述 18 个文件，SHA-256 为 `14c7f1873f29a647e20bc4dd1edc73a74d36dcecf88379d97330bc39a7ade5e9`。首次候选和测试结果保留在上文。

| 首次候选遗漏 | 修订后观测 |
| --- | --- |
| 薪酬定义排除最大客户的销售，生成额外匿名线索 | 移除被排除的部分再检验关系和分母。复现中这段生成零条；另一段真正披露的匿名客户 12% 仍可读。 |
| 客户业绩附件已保存，未读到季度营收 | 识别收入或库存与数值直接相连的短语，并保留客户自己的引文。使用 Apple 于 2025 年 1 月 30 日发布的完整官方新闻页实测，读取季度营收 1,243 亿美元、同比增长 4%。页面 139,559 字节，SHA-256 为 `29c8cbe31ec4559c2a5015d3d8c4714a1550c503bf0b34112375e659e330e833`。 |
| 明确点名两位客户后，第二句省略同一分母 | 当同一段明确列出两家客户和同一财年的同一指标时，分别读到 19% 与 13%，第二条保留三句上下文。将第二位改成另一家公司，或把第二个数改成采购占比，均不会移用第一个客户的销售分母。 |
| 同一修订同时给出新旧值，已略过线索仍停在旧值 | 对“此前报告”的比较值保留原文，提取更正后的 24%。另外在正常调查、429 恢复与发布路径实测 23% 更正至 27%，同一候选重新出现，旧阅读版仍能打开。 |

独立发布的 [四项最小复现](plan-008-repro.py) 已在本机全部通过，8 项客户研究回归通过。Apple 的实际网页、两家公司回放与四项语言复现有不同的输入。独立正常主机复测以 Verify 的记录为准。[Skyworks 修订申报](https://www.sec.gov/Archives/edgar/data/4127/000000412725000006/swks-20240927.htm) · [Apple 当季业绩](https://www.apple.com/newsroom/2025/01/apple-reports-first-quarter-results/)

修订版 Windows 全套回归 398 项，395 项通过、3 项因环境条件跳过，用时 107.115 秒。第六、七轮的四项财报复现全部通过。同一版从 CHD 的完整年报再次只发现 Walmart，并正确取出了后续库存数据。

## 同一段落保存两位客户

以上修订通过了文本抽取，独立普通主机随后复现了保存故障。同一段落中两条不同长度引文使用了相同定位，违反每份原件内定位唯一的约束，导致整份申报回滚。新的 18 文件候选 SHA-256 为 `057ec572ae25fd73d86acda305144a0677a50105e7a16e8e888b55f95a79687a`。

当前定位包含申报、段落及段内字符范围。两位客户引用完全相同的句子时共享一条证据，各自有独立阅读版；引用同段中的不同范围时，各自保留精确原句与位置。9 项客户研究测试全部通过。新增正常存储与阅读入口回归模拟了旧写入中断，验证五分钟后自动接手、首次 19% 与 13% 同时发布、后续修订 21% 与 14% 同时发布、重新连接后四个新旧阅读版均可从各自链接打开。两次申报各保存一份原件，之后调度未重复发布。

在另一份空白工作区用 Windows Edge 从 Today 创建委托，前台普通主机通过本地回放的官方传输格式收到相同三句受控申报。10.78 秒后看到 Kestrel 的 19% 和 Northbridge 的 13%，随后分别点击两条阅读链接，选中的引文与各自保存内容逐字一致。名单中始终只有起始公司 CHD。四项第八轮复现及此前四项财报复现也已在该指纹重跑通过。

此候选的 Windows 全套回归共 399 项，396 项通过、3 项因环境条件跳过，用时 116.181 秒。
