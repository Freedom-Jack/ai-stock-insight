# Plan 004 实现交付 · 英国正式公告的时间与委托恢复

2026-12-01（美东）。修复了 Broadcom／VMware 在 Plan 003 独立验收中出现的漏报。正式采集器沿已匹配的 CMA 案件页取得并保留原公告。2023-08-21 **10:00:11 UTC** 是公告首次发布时间，最终报告摘要和全文稍后分别上传。七月已经接纳的英国放行委托，以及当天 06:00 接纳的委托，在各自工作区各入队一次。10:15 接纳的委托只登记为历史依据。成交委托均继续等待。[Plan 004](../product-architecture/plan-004-announcement-time.md) · [Plan 003 失败回执](plan-003-test.md) · [CMA 原公告](https://www.gov.uk/government/news/cma-clears-broadcom-s-deal-to-buy-vmware)

## 修复前后

| 同一复现，所有采用时间均为 UTC | 首版英国放行入队 | 当前英国放行入队 | 当前成交入队 |
| --- | ---: | ---: | ---: |
| 2023-07-01 12:00 接纳 | 0 | 1 | 0 |
| 2023-08-21 06:00 接纳 | 0 | 1 | 0 |
| 2023-08-21 10:15 接纳 | 0 | 0，已有依据 | 0 |

独立组原脚本未修改。旧候选在紧凑官方字段投影上退出 1，新候选在相同字段和实取的两份完整官方 JSON 上均退出 0。另一组定向用例覆盖恰好等于公告时刻，结果为已有依据、入队 0。沿用第三轮开发回放，AMD 两项义务各一次，加上 Broadcom 的预登记放行义务，开发侧复核 **3/3**，重复入队 **0**。新一轮独立留出仍由 Verify 验收。[原最小复现](plan-003-repro.py) · [时间边界及恢复回归](../../tests/test_insight_cma_announcements.py)

## 原件和时钟

采集器只查看已匹配案件指向的 GOV.UK 新闻原件。它核对原始路径、CMA 发布身份、两方名称、正式处置及案件反向链接（若原文给出）。新闻标题、摘要或有明确机构归因的正文段落可支持该判断。正式结果、初步结论、报告摘要、全文与更正保留各自依据。取原件沿用现有发布方间隔、限流和工作区存储。发布时间与本地取得时间可分别打开核对。[案件引用](https://www.gov.uk/cma-cases/broadcom-slash-vmware-merger-inquiry) · [7 月初步公告](https://www.gov.uk/government/news/cma-provisionally-clears-69-billion-technology-deal) · [GOV.UK 字段说明](https://content-api.publishing.service.gov.uk/reference.html)

- 原公告 `first_published_at` 为 `2023-08-21T11:00:11+01:00`，最终报告摘要为 10:00:17 UTC，全文及附录为 11:59:52 UTC。原件字节 SHA-256 为 `d4b995376685f970c33bb6e20e006eaa4993d1c3abbe5cf769099608a8cbb796`。[官方公告 JSON](https://www.gov.uk/api/content/government/news/cma-clears-broadcom-s-deal-to-buy-vmware)
- 在未改动目录版本的真实 v20 研究库副本中，用正式生产 HTTPS 路径重新扫描全量 2,600 条目录记录，复用原案件快照，直接补得正式公告。本地取得时间为 2026-12-01 06:57:24 UTC。历史回填的网络时间不代表 2023 年的发现或渠道时延。
- 只有日期时，用英国当地日的左闭右开区间比较。测试日处于英国夏令时：前一自然日 22:59:59 UTC 接纳会入队，该英国日内接纳维持待核，到日末边界 23:00:00 UTC 接纳列为历史依据。没有可证的首次发布时间时保持待核。另测了其他机关、其他当事方、临时结论、与案件冲突的反向链接、同日实质改稿和次日拼写更正。

## 旧工作区恢复与正常页面

在修改代码前，用 Plan 003 版本及两份完整官方 JSON 建立两个 v20 数据库，保存首版的未知时点、旧问题版和已接纳委托。升级到 v21 后，正常调度发现案件快照还没有核对直接引用。一次受控失败留下待办，13:01:05 记录失败和 13:03:05 的重试期限。关闭数据库、重新打开并在 13:03:06 调度后，从官方网站取到公告。两次尝试都仅访问原公告。每个工作区原有案件目录和快照均得到复用，重启和缓存命中均未增加重复提醒。外部通知渠道尝试 **0**。开发运行把调度时间固定在历史窗口，公网取数为本次实际执行。

正常工作台从 Universe 的 AVGO 进入 `/companies/<listing_id>#acquisitions`，展开 VMware，看条件、监管原件、本地取得时间和未完成的核证，再点阅读版链接 `/questions/<question_id>/<edition_id>`。原公告在公司页和新版均能打开。用原 edition ID 可重开之前缺少公告的旧版。两份数据库均经普通认证 HTTP 路由核对，旧版记录字节与补取前相同。[来源实现](../../stockinsight/merger_sources.py) · [公告验证](../../stockinsight/cma_announcements.py) · [委托与版本](../../stockinsight/mergers.py)

## 复现与边界

在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe -B docs\acceptance\plan-003-repro.py
.\.venv\Scripts\python.exe -B -m unittest tests.test_insight_cma_announcements tests.test_insight_merger_research -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
```

原生 Windows 全量 370 项，367 项通过、3 项跳过，耗时 84.165 秒。公告、并购时间线及名单调度的 10 项定向测试全部通过。

目前处理已匹配且有可辨认最终结果的 CMA 案件，沿直接引用的 GOV.UK 新闻原件查证。没有可确认的结果、多个时钟发生冲突、原文实质修订后无法证明早版内容时，留下核证缺口。单案至多处理六条候选新闻。无原件但案件正文明确记载决定日期时，可以用案件的本地日范围。真正的实时发布到用户终端时延、外部渠道送达及投资效果均未测量。

## 构建

HEAD 为 `67a31b3`。本轮六个实现及测试文件按 Plan 003 算法的内容指纹为 `836216da86210da1c23f2b416c5a133471e42479927f96703fec978db7033a97`。前轮 20 文件清单加下列两个新文件后的 22 文件指纹为 `5164227825b80111aef8d60c887d970bc49b215bc0b97def377d01f578487cce`。新增文件是公告核验模块及其测试。

```text
stockinsight/cma_announcements.py
stockinsight/db.py
stockinsight/merger_sources.py
stockinsight/mergers.py
stockinsight/templates/merger_research.html
tests/test_insight_cma_announcements.py
```
