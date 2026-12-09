# Stock Insight 主动提醒怎么用

让 Personal 工作台在线，在接收消息的主 Dot 保留一条「Stock Insight 即时监测」。Stock Agent 采集和核实新闻，普通相关新闻留在工作台。事件达到重大标准时，Stock Agent 同时保存新闻版本和待发首报。主 Dot 收到 `alert.qualified` 就用 `get_alert(alert_id)` 取回该版本的事实、原文、时间、影响和待确认之处，以中文逐条发到主聊天。研究额度和结案时间只影响后续研究。[实机验收记录](acceptance/2026-12-08-dot-first-reports.md)

## 第一次连接，或换工作区时

| 在哪里做 | 做什么 |
| --- | --- |
| OpenAI Platform | 选择已有的 **Stock Insight Tunnel**，关联主 Dot 所在的 ChatGPT 工作区。首次从零配置才需要建隧道。配置者需要 Tunnels Read + Manage，运行端需要 Tunnels Read + Use。[隧道设置](https://platform.openai.com/settings/organization/tunnels) |
| Windows Personal 工作台 | 在 **Status → DOT 主动提醒 → 连接我的工作区** 填入隧道 ID 和运行密钥，保存并连接。工作台重启会重连。电脑休眠期间采集暂停。[Windows 启动设置](windows-trial.md#start-stop-and-restart) |
| ChatGPT Work，同一工作区 | 打开已安装的 **Stock Insight Personal**。服务升级后在插件设置的 **Manage app → Refresh tools** 刷新，核对工具 `get_alert` 与事件 `alert.qualified`、`research.requested`。新建连接时使用 **Add custom MCP server → Tunnel → Stock Insight Tunnel**。已配置的私有隧道会向本机服务提供凭据。[连接及刷新说明](https://developers.openai.com/plugins/deploy/connect-chatgpt) |
| 收提醒的主 Dot | 请它在同一条「Stock Insight 即时监测」订阅两个事件。合格首报直接发到主聊天并带完整提醒 ID，平台合并触发时逐条取回和输出。研究事件继续已有流程，有实质更新时再通知。旧的每小时补查保持暂停。[事件订阅](https://developers.openai.com/plugins/build/mcp-events) · [Dot 任务](https://learn.chatgpt.com/docs/dots/tasks-and-memory) |

## 自选和全市场

接受自选快照后，本机用公开目录核对 ticker、交易所和发行人；已有目录可直接复用。核实后的标的启用适用的 SEC 和已接入的发行人公告，公开新闻按公司名和别名在本机匹配。来源覆盖和未匹配项可在工作台查看。发行人公告源按已接入的公司开放，SEC 采集使用已授权的联系配置。[自选监控](stock-insight-v3/design/WATCHLIST_SYNC.md#how-an-accepted-watchlist-selects-monitoring-sources)

Fed、BLS、BEA、欧盟委员会和公共新闻流按各自频率采集。即使自选为空，达到重大标准的市场事件也可入队。宏观研究案件直接关联市场事件；自选用于解释受影响的公司。媒体报道会标注证据状态和待确认的影响。原文发布时间、GDELT 收录时间和工作台首次观测时间分别记录。GDELT 断档会尝试按分钟取回公开归档，工作台记录可回放文件和仍缺失的分钟。[GDELT 归档说明](https://blog.gdeltproject.org/announcing-the-gdelt-article-list-rss-feed/)

## 沿提醒 ID 查验收

1. 核对来源成功时间、最新数据时间、覆盖缺口和保存的新闻版本，然后查该版本的资格判定和待发首报。
2. 核对 `alert.qualified` 的订阅、各次投递及平台回调时间。连接中断后，Stock Agent 按同一个提醒 ID 重试。另行记录研究任务的领取和写回。
3. 在收件主 Dot 查同一 ID 的正文，并记录可取得的 Scheduled 运行凭据。测试消息保留「【投递测试】」标识。
4. 分别在 ChatGPT 的 **Settings → Notifications** 核对 dots 和 Tasks 的 Push，以及在手机上核实系统权限和锁屏实际到达。每条收件凭据单独记录。[手机推送设置](https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt)

## 隧道、API key 和网页 MCP 怎么标

| 资源 | 名称 | 用途或可粘贴的 Description |
| --- | --- | --- |
| OpenAI Platform 的 [Tunnel](https://platform.openai.com/settings/organization/tunnels) | 保留 `Stock Insight Tunnel` | 让 ChatGPT 工作区通过私有连接访问 Freedom 电脑上的 Stock Insight MCP 服务。 |
| OpenAI Platform 的 [API key](https://platform.openai.com/api-keys) | 建议 `Stock Insight - Freedom - Tunnel Runtime` | 供 Freedom 电脑上的隧道客户端向 OpenAI 验证身份。 |
| ChatGPT 网页创建的 [MCP 插件](https://chatgpt.com/plugins) | 保留 `Stock Insight Personal` | 研究自选股及相关市场事件，提供可追溯的来源和案件进展，有新研究任务时唤醒已订阅的 Dot。 |

隧道可以单独编辑 **Description**。API key 选当初填在工作台「连接我的工作区」的那把，编辑页有 **Name** 时填写建议名称。项目密钥公开接口未列出独立的说明字段。网页 MCP 的管理页如果开放 **Description**，直接粘贴上表文字即可。[密钥字段](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/projects/subresources/api_keys/methods/retrieve) · [插件可编辑的资料](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

如果还单独配过一把给 Stock Insight 调用模型的 API key（`STOCKINSIGHT_OPENAI_API_KEY`），可以给那把取名 `Stock Insight - Research API`。只有实际配置过这项研究功能才需要登记。[研究模型配置](../stockinsight/executor.py)

研究服务本身也会在新版 MCP 握手中提供用途说明。网页创建插件时填写的 Description 由 ChatGPT 单独保存。[MCP 服务元数据](https://modelcontextprotocol.io/specification/2025-11-25/schema#implementation)

## 换服务器或接另一个 bot

只用 Dot 时，复用现有隧道和插件。确定要接 Muse 或 Duet 后，可以给同一个研究服务配置固定 HTTPS 地址和 OAuth，复用同一份案件与证据。Stock Agent 统一负责持续监控，个人助手的后台任务只由事件触发。各平台的事件订阅经验证后再启用，接通工具后也可按需查案。Linux 密钥存储和另外两个平台的即时唤醒仍待实测。[按部署方式选择与验收](product-architecture/personal-agent-integration.md#换服务器或增加一个助手)
