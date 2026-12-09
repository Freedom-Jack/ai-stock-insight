# Stock Insight 首报生产验收 · 2026-12-08

**自然新闻首报已验收 1/2。名单外市场事件已在主 Dot 核实，ANT 加入后的重大新事件仍在等待。** 本记录采用美国东部时间。每条证据按同一个 `alert_id` 核对，保存位置为 Windows Personal 工作台和订阅任务所在的主 Dot。[主 Dot](https://chatgpt.com/dots/aeb3db48-09af-4007-8a2e-0eef4b6a31eb~6b03c0781b2481a2a197551826030b96)

## 收件端

Work 插件刷新后列出 16 个工具和两个事件。「Stock Insight 即时监测」已在原主 Dot 订阅 `alert.qualified` 和 `research.requested`。Scheduled 显示即时任务处于 Monitoring，旧的每小时补查已暂停。工作台读到一条活动的首报订阅。下表的运行时间取自该任务的 Activity → Progress → Completed，正文取自主 Dot 对话。平台界面用任务描述和时间标识运行，两条 Megaspeed 回调共用一条运行记录。

| 项目与完整提醒 ID | 原文或生成时间 | 资格入队 | 平台接受 | 运行完成 | 主 Dot 正文回读 |
| --- | --- | --- | --- | --- | --- |
| 明示测试 `alert_431e9e8f6911457a9f2c5e0d2d4327a2.1` | 13:34:09 | 13:34:09 | 13:39:58 | 13:41 | 含「【投递测试】Stock Insight DOT-20261208-01」及完整 ID。用户在手机打开 Dot 后也看到正文。 |
| 旧 SpaceX 8-K `alert_c4bed224bc7c3030275bdcf62bf03fab.2` | 12 月 7 日 07:28:24 | 12 月 8 日 13:32:25 | 13:39:57 | 13:40 | 回读到 ID 和原文。补读旧 8-K 曾重复触发，已加入回归用例。[SEC 原文](https://www.sec.gov/Archives/edgar/data/1181412/000162828026077534/spcx-20261207.htm) |
| BBC 报道 Megaspeed 案 `alert_cc7994a0e0d94546bed6ad7796880262.1` | 原文 11:51:10，GDELT 14:17 收录 | 14:23:25 | 14:23:28 | 14:25 | 回读到完整 ID、指控尚未裁定的说明及司法部原文。[BBC](https://www.bbc.com/news/articles/cm3wg2131z7yo) |
| CNBC 报道同一起诉书 `alert_d1cacf79644756bec1a8f62e29e65299.3` | 网页 11:28:32，RSS 13:44:42 | 14:24:31 | 14:24:35 | 14:25 | 回读到完整 ID。两次生产首报均涉及原有自选 NVDA。修正后以两篇真实报道隔离重放，两份证据只生成一个首报。[CNBC](https://www.cnbc.com/2026/12/08/nvidia-china-chips-ceo-doj.html) · [司法部公告](https://www.justice.gov/opa/pr/three-defendants-charged-superseding-indictment-conspiring-divert-us-technology-china) |
| MoonLake 8-K `alert_27d65aa994c858b69b2aad06a74173e4.1` | 16:01:28 | 16:05:39 | 16:05:44 | 16:06 | 回读到 ID、条目 5.02 和 SEC 链接。首报仅确认申报。事后核实正文为任命 Owen Hughes 担任董事，12 月 4 日生效。[SEC 原文](https://www.sec.gov/Archives/edgar/data/1821586/000121390026127645/ea0314878-8k_moonlake.htm) |
| AMD 8-K `alert_c5cbc20b017ba34111c498468ba344bc.1` | 16:09:08 | 16:09:43 | 16:09:46 | 16:10 | 回读到 ID、条目 5.02 和 SEC 链接。首报仅确认申报。事后从正文核实 Mark Papermaster 获任总裁兼首席技术官。[SEC 原文](https://www.sec.gov/Archives/edgar/data/2488/000000248826000223/amd-20261202.htm) |
| NVDA 开盘行情 `alert_bbcd68a5b617dc1b2a98dc05ef2e8487.1` | 09:30:00 | 16:16:34 | 16:16:39 | 16:17 | 回读到 ID 和开盘较前收盘下跌 5.42%。该观测延迟约 6 小时 47 分钟，只能说明当天开盘的行情。[Nasdaq](https://www.nasdaq.com/market-activity/stocks/nvda) |
| Meta 8-K `alert_2534584c4575ca21719dda57887b7fd9.1` | 16:38:52 | 16:40:46 | 16:40:50 | 16:41 | 回读到 ID、条目 5.02 和 SEC 链接，首报标明具体安排待核实。[SEC 原文](https://www.sec.gov/Archives/edgar/data/1326801/000162828026077948/meta-20261203.htm) |
| Coherent 旧 8-K `alert_95ebc6a759c8d973ab232a3baa3c07d9.2` | 12 月 7 日 16:00:06 | 12 月 8 日 16:50:27 | 16:50:31 | 16:50 | 回读到完整 ID、两位会计负责人的姓名、交接日期和条款。公告在启用监控时已录入基线，旧版补取正文后把它当成新闻发出。本次不计入自然样本，已补上基线回归用例。[SEC 原文](https://www.sec.gov/Archives/edgar/data/820318/000119312526489658/d196243d8k.htm) |

上述 9 个提醒 ID 的正文和运行凭据均已写入生产库 `alert_observed_receipts`。首轮手机锁屏实测未收到通知，已在测试 ID 下单独保存 `not_received`。Work 账户的 **dots** 和 **Tasks** 通知类别均已设为 **Push**，Windows 的 **Enable dot notifications** 已开启。手机系统通知权限及锁屏复测结果仍待核实。[官方推送说明](https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt)

针对三条只带申报编号和条目的 8-K 首报，现已接入 EDGAR 正文。用真实的 MoonLake、AMD 和 Meta 原件在隔离库逐份走完首报，三个报告均保留了对应申报的条目段落。已发出的版本保留原文，后续补读同一份申报可以存为证据。正文暂时取不到时，新报告会注明目前仅核实了申报索引。

## 标的和来源

原有 61 项经目录核对，40 项绑定 SEC 发行人，16 项核实为交易所挂牌 ETF，5 项尚缺可唯一匹配的身份：BLLI、NTTOY、BXBAGE、VTH、BRKB。需要原交易所或券商合约标识才能进一步核对。没有自动替换相似 ticker。

用户指定的 Anthropic 以单列 `ticker` 的 `ANT` 加入独立的 `company-tracking` 名单。12 月 8 日 13:37:02.895 保存，交易所为 Nasdaq，发行人为 Anthropic, PBC，CIK 为 `0002130357`。13:37:05.425 首次 SEC 检查成功，间隔 2.530 秒。当前共 62 项。13:55:09 首次读取 Anthropic 投资者关系 RSS 成功，返回 0 条。AMD 公告、欧盟委员会和 GDELT 均已有生产成功检查。GDELT 的时间指收录时间，覆盖只及可读取的公开流。[Anthropic 上市公告](https://www.anthropic.com/news/ipo-close)

16:54:42，生产工作台从 Anthropic 独立的官方新闻室采集了 22 条带原文链接和日期的公告，最新一条为 12 月 5 日。该页只给发布日期，工作台保留日期精度。投资者关系 RSS 与新闻室分别记录成功时间和可用数据。[Anthropic 新闻室](https://www.anthropic.com/news)

## 两条自然新闻

| 所需样本 | 原文及发布时间 | 资格判定和 ID | 回调 | Scheduled 运行记录 | 主 Dot 正文 |
| --- | --- | --- | --- | --- | --- |
| 加入 ANT 后新发生、与 Anthropic 有关的重大事件 | 等待 | 待取得 | 待取得 | 待取得 | 待回读 |
| 名单外行业事件：三星电子签约收购 Modexus | 12 月 8 日 17:56，Modexus 公布正式协议 | 20:24:52.632，`alert_64741143a0de11bcb91eb6c807792e1f.2`，`scope=market`，自选命中为空 | 20:24:54.007，接受 1 次 | 原即时任务 20:25 显示 Completed | 已回读同一完整 ID、每股 267.35 美元、约 145 亿美元对价、待股东与监管批准，以及两家公司的原文链接 |

按用户要求，已删除当前 Codex 对话的每小时验收任务。验收进度为 1/2。Stock Agent 判定新闻达到重大标准后发出 `alert.qualified`，由已订阅的主 Dot 即时发首报。ANT 样本须按原文、提醒 ID 和实际对话核验。

当日美联社报道的 Anthropic 密码学使用政策更新也属于加入名单之前的事件。报道在 11:05 已发布，ANT 在 13:37 加入。之后的转载保留为工作台证据。[美联社报道](https://apnews.com/article/d5b36b40e9086d99e62387ff016e37dc)

三星电子和 Modexus 的董事会已批准每股 267.35 美元的现金收购协议，股权价值约 145 亿美元。若完成，Modexus 的数据中心散热及商用暖通业务将归三星所有。交易仍需股东和监管机构批准。对照 17:56 之前四个来源各自最后生效的自选快照，共 62 个不同标的，双方均未入选。两份公司公告均未提及自选中的同行 Vertiv。该事件的行业资格可在空名单下独立判断。[Modexus 17:56 公告](https://www.prnewswire.com/news-releases/modexus-solutions-and-samsung-announce-definitive-agreement-for-samsung-to-acquire-modexus-for-267-35-per-share-in-cash-302961163.html) · [三星电子公告](https://news.samsung.com/global/samsung-electronics-to-acquire-modexus-solutions-expanding-ai-data-center-cooling-solutions-for-future-growth)

CNBC 原文发布时间为 18:24:15，其新闻流版本标记为 19:10:51，Stock Agent 在 19:24:50 首次采集。原规则遗漏了涉及行业基础设施供应商、交易双方都在名单外的正式收购。修正后会检查媒体原文中签约方、收购对象、交易对价及涉及的基础设施市场。该修正已用实时原文、空名单和跨日转载验证。[CNBC 原文](https://www.cnbc.com/2026/12/09/samsung-modexus-data-center-ai-cooling-.html)

修正上线后，Stock Agent 按 CNBC 原有的一小时检查间隔，在下一次自动采集时从实时新闻流核实并入队。资格入队至平台接受用时 1.375 秒。主 Dot 于 20:25 发出带完整 ID 的中文正文，距最初公司公告约 2 小时 29 分。已分别写入任务完成和主对话回读凭据。这条通过名单外样本的送达验收，首次采集漏判导致的延迟保留在案。最终回归 526 项，523 项通过，3 项跳过。[两家公司联合公告](https://investors.modexussolutions.com/news/news-details/2026/Modexus-Solutions-and-Samsung-Announce-Definitive-Agreement-for-Samsung-to-Acquire-Modexus-for-267-35-Per-Share-in-Cash/default.aspx)

## 恢复与可用性

Personal 工作台升级前已验证 SQLite 备份。重启后库版本为 38，原订阅和已接受回调保留。工作台按来源列出最后成功时间、数据延迟和覆盖缺口。ASML 的历史纸质申报一度阻断该发行人整批数据，修复后已在生产重试成功。BLS 日历和最新公告接口仍返回 HTTP 403，BLS 就业统计单独采集。NVIDIA 公司日历及 Anthropic 新闻室此前在本机选到过期的证书链。公共源采集器补充加载项目锁定的 Mozilla CA 包，保留主机名和证书校验，实测两站均返回 HTTP 200，NVIDIA 日历当前为空。Windows 已配置登录启动。个人电脑休眠期间的连续采集和常在线服务器仍待实机验收。

在隔离库将研究额度设为零，空名单下同一条欧盟事件仍然生成首报并投递。额度恢复后，研究作业在独立市场对象上完成领取、读原文和写回，名单仍为空。独立市场对象没有 ticker 或名单成员关系。

在这台 Windows 设备上另用临时库实测连接中断。第一个工作进程向未监听的本机 TCP 收件端投递，失败后保存 `pending`。收件端恢复并到达原重试时间后，第二个进程送达同一 `alert_0de87f3c88ac19e67d04e9e93b9015b6.1`，第三个进程启动时累计尝试仍为 2 次。收件端只收到一次 `alert.qualified`。这次断开的是隔离收件端，生产网络维持在线。

用两个历史分钟实取 GDELT 归档，12 月 8 日 14:17 的文件恢复成功，本地筛选保存 2 条观测。16:15 的文件返回 HTTP 404，隔离库按分钟记下无法核查的范围。这两个时间用于复现恢复流程。生产是否停采以各来源实际检查历史为准。[GDELT 分钟归档和 RSS 窗口](https://blog.gdeltproject.org/announcing-the-gdelt-article-list-rss-feed/)

16:57 完成上线版本全量回归，共 525 项，522 项通过、3 项跳过。重启后通过本机已认证的工作台入口回读「来源覆盖」和「状态」两页，均返回 HTTP 200，分别显示新闻室原文日期、主 Dot 最近一个已核实的 ID 和手机测试 ID。
