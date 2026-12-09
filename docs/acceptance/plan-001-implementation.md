# Plan 001 实现交付 · 名单变更、公告覆盖与同业初筛

2026-12-01 美东，已交付独立验收。代码基于本地 `main` 的工作树（HEAD `67a31b3`）。本轮涉及的 19 个代码、模板、测试及演示文件的内容指纹为 `969934f181d6a71a2637ea3aa0643df4d9b602a40a433c368033985340cfba2c`。下列数据来自 Implement 的开发样本。[计划和独立验收标准](../product-architecture/plan-001-watchlist-selection.md)

## 从新成员打开结果

1. 启动私人工作台。在 **Companies & themes → Watch a local instrument file** 填入名单 ID 和本机完整的证券 CSV 或 TXT 路径，选择 **Bind file and read baseline**。同一工作区也可通过 CLI 执行 `python -m stockinsight --data-dir <目录> watch-file <文件> --source chips`。第一份接受的文件建立基线，文件路径仅在本机的绑定配置中保存。旧库、单次文件导入和粘贴名单仍可使用。
2. 例如先放入 AMD，再以同目录的完整新文件替换原文件，增加 NVDA、MSFT。CSV 的四列依次为 `ticker,listing_exchange,security_type,currency`，样例行是 `AMD,NASDAQ,STK,USD`。重新打开或刷新 **Companies & themes**，本轮测试有 2/2 个新增成员在替换后 **9.82 秒**出现在页面。测量使用了真实文件、工作台生命周期、调度线程和 HTTP 路由，外部采集在这个时延实验中使用隔离输入。
3. 打开公司，展开 **Source coverage**、**Original disclosures** 和检查历史。可以打开原始公告、查看每份申报的 accession、来源时间和本地可读时间，并录入独立观测的时间与凭据。历史记录区分重试、失败、错过检查及缓存复用。进入 **Compare this listing with a peer watchlist**，选择命名名单、财季结束日和可选的名单内同行，点击 **Freeze comparison**。结果有可永久重开的本地版本地址。

## 重放

在仓库根目录运行以下 PowerShell 命令。演示目录必须是新目录，示例会创建独立研究库、命名名单和已知出处的历史财报摘录。

```powershell
$demoDesk = Join-Path $PWD ('.stockinsight/plan001-demo-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -B examples/watchlist-selection/replay.py $demoDesk
& .\.venv\Scripts\python.exe -B -m stockinsight --data-dir $demoDesk serve --port 8879 --open
```

打开 **Companies & themes → Compare reported revenue growth** 下已保存的版本。财季锚为 2024-06-29。表中单位为百万美元，分母包括三家半导体公司。样本采用两份 10-Q 的合并损益表；来源列标明是事后重建，版本保存系统实际取得的时间。Intel 的证券身份取自同份 10-Q 封面。这个样本计量的是今天可复核的历史数据。

| 同行 | 2023 同期 → 2024 本季 | 同比 | 顺位 |
| --- | ---: | ---: | ---: |
| AMD | 5,359 → 5,835 | 8.8823% | 1 |
| Intel | 12,949 → 12,833 | −0.8958% | 2 |
| NVIDIA | 演示库缺少能与该锚对齐的两期数据 | 缺数 | — |

两家可比，三家入组。可从各自的季度报表独立复算当期值与上年同期值。[AMD 10-Q](https://www.sec.gov/Archives/edgar/data/2488/000000248824000123/amd-20240629.htm) · [Intel 10-Q](https://www.sec.gov/Archives/edgar/data/50863/000005086324000124/intc-20240629.htm) · [演示脚本](../../examples/watchlist-selection/replay.py)

## 数据与判定规则

- **名单。** 前台持有工作区调度锁时，单独的本地文件检查线程每 10 秒检查一次，读变更文件时验证两秒稳定窗。快照接纳、身份消歧、重大删除审核、共享成员及手动频率沿用原路径。保留每个接受版本的成员顺序、首次观察、接受及再入记录，历史可分页浏览。休眠后读取恢复时可见的最新完整文件。两次文件观察之间若上游改动后又撤回，该中间版本不可观测。文件修改和券商编辑分别显示，券商编辑时间未知。[文件观察](../../stockinsight/watch_files.py) · [快照接纳](../../stockinsight/universe.py)
- **公告。** 对 CIK 已核实且 SEC 联系方式已配置的公司，`sec_index` 默认每 60 分钟检查 EDGAR 的 `filings.recent` 完整数组，保留所有 8-K、10-Q、10-K 及其 /A 的索引版本与 SEC 原件链接。完整索引字节可核验。超出 recent 的老分卷需另行复核。8-K 正文摘取仍限既有适配器选取的合格文件和段落。NVIDIA 官方发布源默认每 240 分钟检查。成功缓存沿用原检查时刻，发布方退避与手动频率继续生效。公司页分别列出监管、IR、独立新闻、供应链和政策／日历的实际接入与缺口。[SEC 数据接口](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [披露索引与关联](../../stockinsight/disclosures.py)
- **同源。** 两条出处均可保留。NVIDIA 的标准业绩新闻稿可根据已保存的 8-K 原件内指向对应财季业绩附件的链接，与 IR 的精确标题及原件网址关联。其他可核对的组合可以手工附证关联。测试先验证同一日期的两条索引仍然独立显示，取得相应的附件引用后显示一个发行人来源。单独的同日或同一 CIK 不构成同一事件的依据。[公开申报及附件清单](https://www.sec.gov/Archives/edgar/data/1045810/000104581024000262/0001045810-24-000262-index.htm) · [NVIDIA 新闻稿](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-second-quarter-fiscal-2025)
- **比较。** 固定方法 `reported-quarterly-revenue-yoy.v1`、已接纳的名单版本、同行范围、截止、证据及原始数值。采用 US GAAP、美元合并营收、80 至 100 天的独立季度，两期天数差至多七天，各期末距指定锚或其上年周年至多七天。同比用 `100 × (本期 / 上期 − 1)`，排序使用未舍入的比值，同值并列（1、1、3）。同日冲突、非正基期、身份或期间不明、迟到和不可比数据分别留有缺口。已保存的版本可精确重开。选股表描述的是已报告增长。[冻结和计算](../../stockinsight/selection.py)

## 开发验证与现场边界

| 观测 | 实际结果 |
| --- | --- |
| 全量回归 | 在同一原生 Windows 环境运行 `.venv\Scripts\python.exe -B -m unittest discover -s tests -q`。改动前 352 项、3 项跳过；交付版 358 项、355 项通过、3 项跳过，耗时 101.482 秒，包含 Edge 界面和工作区隔离测试。 |
| 既有路径对照 | 原单次导入需要显式刷新；相同受控申报包走既有 8-K 选择器仅返回 1 份，本轮索引按 3 个合格 accession 返回 3 份，包括 10-Q 及修订。重复检查新增 0 份，错误 CIK 留下失败回执。 |
| 时效重放 | 在指定小样本、正常前台、无积压、健康传输和独立受控发布时钟下，发布于首轮检查后一秒的申报和 IR 消息分别在 3,599 秒和 14,399 秒后可读。工程预算分别为 3,900 秒和 14,700 秒。 |
| 真实上游 | 2026-12-01 05:37:59.455175 UTC，正常适配器通过 HTTPS 实取 NVIDIA Newsroom 的 20 条带时间公告。响应 SHA-256 为 `b7bc7c3505be6400a3de70594ef8116c67b99f4ff57a88ab45052a93a0ac3a5c`。现场没有独立旁路观察首次可下载的时刻。[实际请求来源](https://nvidianews.nvidia.com/cats/press_release.xml) |
| SEC 现场 | 本机未配置 `STOCKINSIGHT_SEC_CONTACT`。EDGAR 官方存档、原始季报，以及进入生产解析、落库与页面路径的受控响应已验证。当前 SEC 的联网轮询及真实发布延迟仍待现场证据。 |
| 反例 | 开发用例覆盖 100→120、200→210、缺数、并列、零基期、错误单位和财季、未来名单、后来更正、陈旧候选、共享成员、重启，以及冻结旧版本重开。[回归用例](../../tests/test_insight_watchlist_selection.py) |

独立验收结论由 Verify 写入 `plan-001-test.md`。真实券商变更传输、发行人实际可取到送达的端到端时延和投资收益需分别取证。
