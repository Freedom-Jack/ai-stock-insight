# Plan 005 实现交付 · 从同业比较到下一份财报

2026-12-01（美东）。私人工作台可以冻结同一组公司的两个经营排名，打开原数，采用研究问题，写私人理由，并在首个达到自设营业利润率的后续可比财季回到这个判断。监管侧，Viasat／Inmarsat 的正式放行已能接回已有委托。两部分都已完成开发回归，独立验收另由 Verify 记录。[第五轮计划](../product-architecture/plan-005-investment-research.md)

## 从 Today 开始

1. 从 Today 打开 **Compare watchlist revenue and operating margins**，或从 **Companies & themes** 进入名单比较。选已接纳的命名名单，填写财季末锚点、可选的同业代码及资料截止，点击 **Freeze comparison**。
2. 选公司，再切换 **Revenue growth** 与 **Operating margin improvement**，同一公司的选择会保留。表内数字链接到期间、金额、单位、原表位置和原件。展开 **Scope, denominator and method** 可复核名单版本、原顺序和分母。经营比较给出下一份可核对的证据，如费用桥或收购说明；估值和仓位仍需额外输入。
3. 在 **Adopt a question and review condition** 填营业利润率阈值，例如 `12` 表示 12%。问题和私人理由都可省略。达到条件后，Today 的 **Quarterly margin reviews** 可打开新版依据、原冻结比较及本人 Journal 理由。原比较可取消条件，旧阅读版有自己的稳定链接。
4. 已有工作区照常启动。启用研究主机并保持名单来源可用后，正常调度读取新材料。已解析 CIK 且配置授权 SEC 联系邮箱时，现有公开来源调度按日检查营收和营业利润两个 Company Concept 接口，沿用工作区来源开关、限流、缓存与重试。财报接收的精确时间可由同一 accession 的 submissions 索引补全。原报表只有日期时，当日采用的复看条件等待更精确的证据。此次使用该接口的受控响应通过正式采集链，本机未配置 `STOCKINSIGHT_SEC_CONTACT`，没有执行有身份标识的 SEC 在线轮询。[采集及日期核对](../../stockinsight/evidence.py) · [SEC 接口说明](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)

在新目录重放两家零售公司的真实财报节选，可直接用正常工作台操作。历史回放从重建入库时刻起可见。此命令使用独立的数据目录。

```powershell
$peerDesk = Join-Path $env:TEMP ("stockinsight-peers-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -B examples\peer-research\replay.py $peerDesk
.\.venv\Scripts\python.exe -B -m stockinsight --data-dir $peerDesk serve --port 8879 --open
```

## 两个排名及来源

同一名单的营收和利润率各报覆盖。营收同比为本季相对上年同期的百分比；营业利润率为当季合并营业利润除以正营收，两期利润率之差以百分点表示。排名按未舍入值，同分并列。每季 80 至 100 天，实际季末距锚点最多 7 天，跨年对应期间长度差最多 7 天。两种规模单位先统一；负营业利润保留。非 GAAP、分部、累计期间、零分母和同日冲突会给出具体缺口。单独报告的率须有明确合并口径。直接率与同日的两项原数冲突超出所报精度时暂停该排名。已知金融企业在利润率视图给出范围提示，未取得行业资料的公司明确提示用户复核同业范围。[计算与冻结](../../stockinsight/selection.py)

开发对照采用美国两家家装零售商，SIC 5211、锚点 2024-04-30，两个视图各覆盖 **2/2**。下列收入、营业利润均为百万美元，括号中是上年同期。

| 公司及实际季末 | 收入（上年） | 营业利润（上年） | 收入同比 | 本季／上年利润率 | 变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Home Depot，04-28（04-30） | 36,418（37,257） | 5,079（5,551） | −2.2519% | 13.9464%／14.8992% | −0.9528 个百分点 |
| Lowe’s，05-03（05-05） | 21,364（22,347） | 2,653（3,288） | −4.3988% | 12.4181%／14.7134% | −2.2953 个百分点 |

两家这期收入和利润率都下降，Home Depot 在这两个维度的降幅均较小。用户能从冻结单元格重算。来源投影和哈希对应选取的表项，原件链接对应 10-Q 全文。Verify 的工作样本也提到 Lowe’s；开发侧这组样本不计作独立留出。[Home Depot 10-Q（5 月 21 日提交）](https://www.sec.gov/Archives/edgar/data/354950/000035495024000152/hd-20240428.htm) · [Lowe’s 10-Q（5 月 30 日提交）](https://www.sec.gov/Archives/edgar/data/60667/000006066724000085/low-20240503.htm) · [源表节选](../../examples/peer-research/retail-filings.json)

另以明确为合成数值的三家公司构造相反排名。增长最快者收入 +30%、利润率从 20% 降至 10%；增长较慢者收入 +5%、利润率从 −5% 升至 10%；第三家收入 +10%、利润证据不可比。两视图覆盖分别为 3/3、2/3。重算、并列、千与百万单位、未来材料隔离和旧冻结原数均有测试。[经营回归](../../tests/test_insight_peer_research.py)

## 连续研究与使用边界

- 在候选上复测过三种会混淆判断的情况。利润率下降的第一名显示实际跌幅；16:30 UTC 采用阈值、17:00 才正式发布的财报，在取得可证时刻后进入 Today 一次；已发布后采用的对照维持零条。原件精确时刻和 SEC 两种数值先到、接收索引后到的顺序分别经过测试。
- 从普通表单采用两个公司条件，取消其中一个。经过仅有营收、低于阈值、关闭并重启、首次恰好达到 12%、同值异单位重复、从 12% 更正为 11% 的次序，活动条件在首次达标出现 1 项，重复保持原版，更正说明原因，保留同一待复看事项和旧阅读版。取消者 0 项。对较老冻结版采用阈值后才收到的历史材料，以及之前已达标的重复刊载均为 0 项。私人理由保存在既有 Journal，新问答阅读版只列系统依据。本轮外部通知尝试为 0。[复看调度](../../stockinsight/selection_reviews.py)
- 用 Microsoft Edge 在 1200 和 390 像素宽度完成 Today、名单、冻结表、键盘选择 Lowe’s、两视图切换、四个可打开的原件链接、采用、阅读版返回及取消。两种宽度横向溢出和脚本错误均为 0。旧流程要分别开营收表、Journal 和研究问题，手算利润率并在三处找回上下文；新流程的比较、原数和采用都能在同一冻结页完成。补查企业费用解释仍需打开原件。此次验证覆盖桌面浏览器和模拟窄屏，个人是否愿意持续使用、真实节省时间及投资表现均待实际观察。
- 数据库 v22 新增复看与按季度判定记录，旧收入视图按保存的正文渲染。回归通过旧方法 v1 的固定 URL 读取既有排名和收入同比，原正文逐字节一致。新版采用 v2，相同截止、名单和方法复用冻结版。

## 监管履约

同一份 CMA 公告先回顾三月的暂定意见，再在独立的当下陈述中明确放行。工作台保存支持最终结论的具体句子及首次发布时刻。三月暂定、当事人引述和还在征询意见的控制材料均未取得放行依据。另保留原有其他案件、未确认发布时钟、重试及成交条件的检查。[五月正式公告](https://www.gov.uk/government/news/satellite-merger-approved-after-in-depth-cma-probe) · [三月暂定原件](https://www.gov.uk/government/news/cma-provisionally-clears-satellite-comms-deal-following-in-depth-review) · [第四轮独立复现](plan-004-repro.py)

| Viasat 工作区采用时刻（UTC） | 放行新增提醒 | 成交新增提醒 | 正式放行证据 |
| --- | ---: | ---: | --- |
| 2023-05-01 12:00 | 1 | 0 | 2023-05-09 10:13:15 UTC |
| 2023-05-09 08:00 | 1 | 0 | 同上 |
| 2023-05-09 11:00 | 0 | 0 | 已公开，可回看 |

官方完整 JSON 经生产 HTTPS 取得后重放。正式公告原始字节 SHA-256 为 `4ae5cb36bfdea5fdeed9ad84b5a96c77581159ef18add2112dc0d9eda260f103`。原独立脚本在字段投影和官方原件上取得同一时刻。三间 v21 测试库重新构造旧候选已观测的“引文待核”状态，重启后由普通来源监控补判，旧阅读版字节保留。Broadcom 的原始复现再次得到放行 1、1、0 和成交 0、0、0。监管结果覆盖这些已核验的具体公告，线上端到端延迟和外部渠道送达尚无观测。[来源验证](../../stockinsight/cma_announcements.py) · [反向对照与恢复](../../tests/test_insight_cma_announcements.py)

## 复现及指纹

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_insight_peer_research tests.test_insight_cma_announcements tests.test_insight_merger_research -q
.\.venv\Scripts\python.exe -B docs\acceptance\plan-003-repro.py
.\.venv\Scripts\python.exe -B docs\acceptance\plan-004-repro.py
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
```

20 项定向回归通过。原生 Windows 全量共 380 项，377 项通过、3 项跳过，耗时 87.196 秒。工作区 HEAD 为 `67a31b3`。下列 24 个本轮实现、模板、样本及测试文件的 SHA-256 合成指纹为 `f4e9d870b145d8177fa8813d366a6fbf09011b2910f30b6eb1900af3f2e5dbee`。按路径排序，逐个累加 UTF-8 相对路径、零字节及文件原始字节的 32 字节 SHA-256，再对串联结果算 SHA-256。

```text
examples/peer-research/replay.py
examples/peer-research/retail-filings.json
stockinsight/cma_announcements.py
stockinsight/db.py
stockinsight/disclosures.py
stockinsight/evidence.py
stockinsight/journal.py
stockinsight/merger_sources.py
stockinsight/monitor.py
stockinsight/proactive.py
stockinsight/providers.py
stockinsight/question_views.py
stockinsight/selection.py
stockinsight/selection_reviews.py
stockinsight/sources_calendar.py
stockinsight/templates/desk.html
stockinsight/templates/peer_research.html
stockinsight/templates/questions.html
stockinsight/templates/selection.html
stockinsight/templates/watch_lists.html
stockinsight/web.py
tests/test_insight_cma_announcements.py
tests/test_insight_peer_research.py
tests/test_insight_watchlist_monitoring.py
```
