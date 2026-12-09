# Plan 003 实现交付 · 监管决定、成交与原研究问题

2026-12-01，美东。AMD 进入普通工作区的名单后，正式采集器从英国政府 2,600 条 CMA 案件目录记录中找到 AMD／Xilinx，再从 AMD 官方档案找到拟收购和成交公告。公司页及同一个问题的阅读版均可打开四个开发里程碑的原件。两份今天接纳的历史委托产生 **0 条提醒**。在按当时顺序揭示材料的开发回放中，英国放行和发行人宣布成交各履行一项对应委托，共入队 **2 条**。[实施计划](../product-architecture/plan-003-independent-disclosure.md)

## 工作台操作

1. 在普通本地工作区的 Universe 绑定或导入含 `AMD,NASDAQ,STK,USD` 的名单。前台运行时，核实发行人后会登记 CMA 和 AMD Investor Relations 两项默认每 240 分钟的采集。两份名单包含同一上市标的时共享调度。
2. 打开 AMD 公司页。在来源覆盖区查看监测范围、最近成功检查、下次到期时间和重试记录。在 Acquisition research 展开 Xilinx，查看主体、原文、英国辖区、角色、发布与本地取得时间。未配置 IR 的新发行人有对应覆盖缺口。
3. 在公司页选择 Xilinx，采用研究问题并选择英国批准、英国批准或禁止决定，或发行人确认成交。再次选择同一交易可增加另一项条件。公司页及案件页均链接到原问题的最新版。打开旧版可以核对当时已保存的判断、依据和下一检查。已采用的条件显示等待、已有历史依据或已入队。
4. 在名单比较页重新打开原来的冻结版本。并购材料更新研究问题。要回答收入变化由收购贡献了多少，仍需取得并表日期及可核查的财务披露。

## 真实来源核验

同一临时普通工作区中，既有 `cma_news`、`issuer_news` 对 AMD 均返回 `unsupported`，开发案例四个约定里程碑检得 **0/4**。新入口在同一窗口检得 **4/4**。以下是原件的公开时间，均为 UTC。研究工作区在 2026-12-01 实际取得材料；今日案件页的旧阶段均标为事后重建。[冻结的官方元数据、原文链接及 SHA-256](../../examples/merger-research/public-records.json)

| 阶段 | 公开时间 | 判断依据 |
| --- | --- | --- |
| 拟收购 | 2020-10-27 10:31 | AMD 声明拟收购，保留成交条件。[AMD 公告](https://ir.amd.com/news-events/press-releases/detail/977/amd-to-acquire-xilinx-creating-the-industrys-high-performance-computing-leader) |
| 英国放行 | 2021-06-29 11:00:49 | 英国监管者的案件更新明确宣布放行，工作区同时核对其结构化案件结果。[CMA 案件](https://www.gov.uk/cma-cases/advanced-micro-devices-inc-slash-xilinx-inc-merger-inquiry) |
| 决定全文 | 2021-07-16 10:00:18 | 同一机关另行公开全文，阅读版保存一条新依据。[决定全文](https://assets.publishing.service.gov.uk/media/60f14ee5e90e0764d0ab7d45/AMD.Xilinx_Decision_160721_.pdf) |
| 成交 | 2022-02-14 13:35 | AMD 的原始公告明确表示收购已完成。[AMD 公告](https://ir.amd.com/news-events/press-releases/detail/1047/amd-completes-acquisition-of-xilinx) |

实测 CMA 分 6 页读完 2,600 条记录，AMD 有 1 个当事方匹配，核实后在 Xilinx 交易中保存 4 个监管阶段。AMD 滚动源有 10 条有效发布，按已识别的交易从站点地图发现并检查 4 个档案原件，其中 2 个属于 Xilinx。工作台保留公共 CMA 案件快照，AMD 保留标题、官方链接、发布日期和内容哈希。开发核验在普通认证的本地 HTTP 路由逐一检查公司页与问题页的 4 个原件链接。实际公网首发时延未知，历史公告的发布时间不能替代当时独立观察者的首次可读时间。[政府搜索 API](https://docs.publishing.service.gov.uk/repos/search-api/using-the-search-api.html) · [政府 Content API](https://content-api.publishing.service.gov.uk/) · [AMD 官方 RSS](https://ir.amd.com/news-events/press-releases/rss)

## 受控回放及边界

| 验证窗口 | 开发侧观测 |
| --- | --- |
| 两种委托 | 拟议后队列累计 0，英国放行后 1，全文发布后 1，第三方转载后 1，发行人确认成交后 2，更正后 2。两条队列记录指向同一问题的不同版本；初始版和冻结排名仍可重读。未测试实际渠道送达。 |
| 时延 | 在临时普通数据库跑默认调度。独立控制的发布端在一次检查后 1 秒开放资料，事实在下一次检查写入工作台，受控时差 **3 小时 59 分 59 秒**。 |
| 分页、共享与恢复 | 第 2 页模拟限流后，回执显示已收 1/2。重启数据库连接并过冷却期后从第 2 页恢复；同窗口的另一家发行人复用目录。相似公司名、短股票代码未被错误关联。 |
| 反证和未知 | 独立回放覆盖未决案件、监管者转述当事方、缺少公开时间的附条件结果、撤回、更正及同日只有日期的决定。日期无法判断是否晚于接纳时，维持提醒待核。既有条件重复提交不会新建义务。 |
| 范围 | CMA 适配器核对双方名称及主管机构，只在明确收购关系时标买方或目标方。同名多宗交易保留案件标识。发行人来源限已登记的公司，AMD 档案按已识别交易和可验证的收购原文标题发现。当前支持的结果和正文格式仍有覆盖边界，独立留出由 Verify 报告。 |

在仓库根目录运行以下指令。第一条只用本地冻结元数据和控制响应，第二条在临时工作区从两个官方发布方取数、走普通表单、检查原件链接，第三条运行全量回归。

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_insight_merger_research -v
.\.venv\Scripts\python.exe -B examples\merger-research\live.py
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
```

Windows 全量 366 项，363 项通过、3 项跳过，耗时 84.478 秒。最终候选的公网复跑在 2026-12-01 06:38:47–06:38:53 UTC 取得开发案例的 CMA 和 AMD 依据。回归及公网脚本均成功退出。

## 候选标识

工作树基于 `67a31b3`。以下 20 个文件按相对路径排序，将路径的 UTF-8 字节、一个零字节和该文件 SHA-256 的原始字节依次散列，候选内容指纹是 `9aecf4195a47f4c96b99dc3bc37c80b76c82ff7e9786ac3b346a9bae14836907`。

```text
examples/merger-research/live.py
examples/merger-research/public-records.json
stockinsight/db.py
stockinsight/disclosures.py
stockinsight/evidence.py
stockinsight/issuer_news.py
stockinsight/merger_sources.py
stockinsight/mergers.py
stockinsight/monitor.py
stockinsight/providers.py
stockinsight/question_views.py
stockinsight/research.py
stockinsight/sources_calendar.py
stockinsight/templates/desk.html
stockinsight/templates/merger_research.html
stockinsight/templates/questions.html
stockinsight/web.py
tests/test_insight_exposure.py
tests/test_insight_merger_research.py
tests/test_insight_watchlist_monitoring.py
```
