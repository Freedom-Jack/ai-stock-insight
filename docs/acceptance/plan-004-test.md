# Plan 004 独立验收

**后续状态（Plan 005）。** Viasat 的两项漏报已在第四轮留下的两个旧工作区各补回一条。公告后才采用的委托显示历史依据，当事人引述和当前暂定两种反向样本均为零条新提醒。第四轮的原始观测保留如下。[第五轮独立验收](plan-005-test.md)

**2026-12-01（美东），Broadcom 原反例通过，第四轮整体未通过。** 上一轮 AMD 和 Broadcom 合计应履行的 3 项义务全部入队，提前、重复和成交条件误触均为 0。新留出 Viasat／Inmarsat 的案例中，产品实际下载了英国放行公告，却没有把已宣布的正式结果及其时间接回问题。两个公告前已采用的测试工作区均漏报。[实施计划](../product-architecture/plan-004-announcement-time.md) · [交付构建](plan-004-implementation.md) · [独立预登记](plan-004-test-inputs.json) · [旧版与修复版逐例结果](plan-004-test-results.json)

## 已关闭的 Broadcom 漏报

从首版实际保存的研究工作区出发，完整复制数据库和原件目录，逐文件核对哈希。案件页的版本保持原样。分别采用英国放行和发行人宣布成交两种条件，让正常调度读取来源。正式公告的原始发布时间为 **2023-08-21 10:00:11 UTC**。[官方公告](https://www.gov.uk/government/news/cma-clears-broadcom-s-deal-to-buy-vmware)

| 接纳时间（UTC），每行独立工作区 | 英国放行 | 成交 |
| --- | --- | --- |
| 7 月 1 日 | 正式公告首次读取遇到限流；关闭并重开后，正常调度在模拟时钟 12:02:15 成功补取，恰好 1 条提醒 | 待证，0 条 |
| 8 月 21 日 06:00 | 1 条提醒 | 待证，0 条 |
| 8 月 21 日 10:00:11 | 登记为已有依据，0 条新提醒 | 待证，0 条 |
| 8 月 21 日 10:15 | 登记为已有依据，0 条新提醒 | 待证，0 条 |

重试取得的公告进入新版，保留精确公开时间和独立的本地取得时间。原版仍可打开，重读原有内容和哈希一致。后续正常检查没有再次入队。两个先前已经排入队列的 AMD 提醒在升级后保留原 ID、版本链接、时间和状态。七组旧库迁移均没有实际渠道投递尝试。[旧库和恢复观测](plan-004-test-results.json)

## 阻断 B · 已下载的 Viasat 正式公告未获识别

CMA 在 2023-03-01 暂定放行，征求意见。5 月 9 日 **10:13:15 UTC**，它在正式公告中先回顾三月的暂定结论，再明确允许 Viasat 与 Inmarsat 合并。标题使用被动语态，摘要写明双方名称，正文反向链接到同一案件。该案的结构化元数据没有 `closed_date`。案件更新记录中的最终报告摘要晚至 10:18:27，全文于次日发布。发行人后来披露实际成交日为 5 月 30 日。[初步公告](https://www.gov.uk/government/news/cma-provisionally-clears-satellite-comms-deal-following-in-depth-review) · [正式公告](https://www.gov.uk/government/news/satellite-merger-approved-after-in-depth-cma-probe) · [案件记录](https://www.gov.uk/cma-cases/viasat-slash-inmarsat-merger-inquiry) · [发行人成交原件](https://www.sec.gov/Archives/edgar/data/797721/000119312523159891/d505957dex991.htm)

独立实取时，候选从 GOV.UK 翻完 2,600 条记录，找到两宗案件，并通过正常 HTTPS 读取两份正式公告。Viasat 公告返回字节的 SHA-256 与测试预封存值一致，`4ae5cb36bfdea5fdeed9ad84b5a96c77581159ef18add2112dc0d9eda260f103`。核验函数判为未确认，研究版只保留了案件页及缺失的发布时间。5 月 1 日和 5 月 9 日 08:00 两个工作区各应有 1 条放行提醒，实际各为 0。当天 11:00 才接纳的委托没有历史补推，但仍显示待核。三组的成交提醒均为 0。[官方原始时间字段](https://www.gov.uk/api/content/government/news/satellite-merger-approved-after-in-depth-cma-probe)

运行 `.\.venv\Scripts\python.exe -B docs\acceptance\plan-004-repro.py` 可独立重现这一处拒绝。脚本使用官方字段投影，同时支持传入完整响应目录。两种方式均能找到正确引用，均未提取该正式公告的时间。判定修复时须同时验证三月真正的临时公告保持静默。[最小复现](plan-004-repro.py)

## 时区、反证与回归

- 只有日期的样本选用 2023-10-29，伦敦夏令时在当天结束，当地日持续 25 小时。前一日 22:30 UTC 接纳的委托入队 1 条，当日 23:30 UTC 接纳的保持待核，次日 00:10 UTC 接纳的记为已有依据。真正无日期、只链接临时结论、错链另一交易的真实公告，以及原公告发生实质改稿而无法确定早版结论四组，各 0 条提醒。
- 六文件内容指纹为 `836216da86210da1c23f2b416c5a133471e42479927f96703fec978db7033a97`，跨两轮 22 文件指纹为 `5164227825b80111aef8d60c887d970bc49b215bc0b97def377d01f578487cce`。独立复算与交付相符。原生 Windows 全量 370 项，367 项通过、3 项跳过，耗时 84.133 秒。结束时复查冻结候选的 205 个文件，内容无变化。
- 同期另验 Plan 的设计样例。原生 Edge 在 390 和 1200 像素宽度均实测了切换比较指标、保留缺数公司、核对原数、采用和取消复看条件、揭示下一期及返回旧期；两种宽度均无横向溢出或脚本错误。设计文档的 18 个本地引用均可解析。交互使用虚构财报和示意状态，实际个人研究价值仍待用户试用。[整套产品设计](../product-architecture/personal-agent-product.md) · [选股交互样例](../product-architecture/prototypes/research-comparison.html)
