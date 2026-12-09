# Stock Agent 接入商业 Personal Agent 的架构差距与最小实施计划

2026-12-03（美东）评审稿。首个交付目标是从电脑上的主 ChatGPT Dot 研究一份 NVIDIA 财报，在手机上对同一案件追问，并在下一次披露时收到原生通知。Stock Agent 已能完成研究和保存案件。新增部分集中在远程身份验证、工具授权，以及从本机任务到手机收件的验证。平台顺序为 ChatGPT Dot、Meta Muse、Claude Duet。

## 换服务器或增加一个助手

| 你的目标 | 最少要做什么 | 如何知道可以投入使用 |
| --- | --- | --- |
| 目前只用主 Dot | 沿用现有 **Stock Insight Tunnel**、网页插件和事件订阅。新案件会自动触发，添加研究主题只需调整工作台的目标和来源。 | 12 月 3 日 22:00（美东）已在主聊天收到事件触发的测试回复，随后原案写回了研究结果。[操作指南](../dot-alerts.md) · [正式收件](../acceptance/2026-12-03-cryptography-dot.md#主-dot-事件测试实收) |
| 换常在线的私有服务器，继续用 Dot | 官方 `tunnel-client` 可运行在 VM 或 systemd 服务上。优先保留原隧道 ID、ChatGPT 工作区和网页插件。Windows 的本机密钥与订阅签名绑定当前用户，Linux 需先实现服务身份可用的密钥存储，再配置隧道并由主 Dot 重新验证或建立订阅。 | 先用副本验证。在切换正式库时停旧调度器，做最终备份和恢复，再启用新调度器。在目标机读回同一案号，生成一项测试并在原主聊天收到相同编号。目前只在 Windows 本地演练过备份和恢复，Linux 实机待验。[官方隧道部署](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [服务器交接](../server-commissioning.md) |
| 同时用 Dot、Meta Muse、Claude Duet | 部署一个固定 HTTPS `/mcp`，只对外开放研究工具与必要的 OAuth 端点。ChatGPT 可直接填该 URL，Muse 尝试个人 Custom Connector，Claude 在账号中添加 Remote MCP，再从 Duet 调用。每个平台各授权一次，复用采集器、案件库和工具。 | 先让各助手按同一 `case_id` 读出相同来源。主动提醒逐平台验证。Meta 仅举例部分连接器可主动更新，Anthropic 文档列出 Duet 可使用已有连接器。两者均未核实可由这个自建服务直接唤醒主聊天。现阶段可由 Dot 主动提醒，另外两个按需查同一案。[ChatGPT 连接选项](https://developers.openai.com/api/docs/guides/custom-mcp-server) · [Muse 个人连接器](https://www.meta.com/en-gb/help/superintelligence/1687253048996149/) · [Claude Remote MCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) · [Duet 的连接器](https://support.claude.com/en/articles/17631495-get-started-with-claude-duet) |

同一研究任务只允许一个助手在有效租约内写入。多个助手需要同一结论时，可由 Dot 完成研究，其余读取已有案件。将已核实的结论自动分送到各平台，需要另行实现各收件端支持的通知方式。如果只想让手机收到「报告已就绪」，仓库也已有私有 ntfy 通道，正文在工作台查看。[任务领取](../../stockinsight/assistant.py) · [报告通知设置](../server-commissioning.md#private-delivery-and-independent-health)

## 早期评审的验证记录

| 验证入口 | 结果 | 证据边界 |
| --- | --- | --- |
| 本次正式个人插件，只读 `monitor_health` | 研究已启用。3 项 `accepted`、1 项 `pending`、0 个活动订阅，事件表计数为空，最近回调接收时间为空。 | 健康接口将定时运行和主聊天投递固定报告为 `unknown`，须到平台取证。6 条待发记录属于本地通知通道。[健康查询实现](../../stockinsight/assistant_mcp.py) |
| 本次隔离库，官方 Python MCP SDK 1.30.0 经真实环回 HTTP | 协商 `2025-11-25`，发现 15 项工具和 `research.requested`。领取、读证据、计算、提交后，按回放时钟放出 10-Q，再在原案完成追问。两期收入为 30,040 和 26,044 百万美元，环比 **+15.3433%**。两次提交分别有 2、3 条引用。 | 原样重试提交和追问均返回原结果。重建 HTTP 监听和客户端会话后，两项仍为 `accepted`。运行主体是验收程序，数据只在临时回放库。[回放入口](../../stockinsight/replay.py) · [工具实现](../../stockinsight/assistant_mcp.py) |
| 本次定向回归 | 助手、桌面 MCP、历史财报三组共 **16/16 通过**，覆盖冻结截点、租约中断、重复提交、订阅轮换和三期真实财报材料。 | 订阅测试替换了网络发送函数。真实平台的回调验证和收件需要另外取证。[助手测试](../../tests/test_insight_assistant.py) · [桌面 MCP 测试](../../tests/test_insight_desktop_mcp.py) · [财报回放测试](../../tests/test_guided_earnings_replay.py) |
| 历史真实 Dot 委派任务 | 11 月 22 日由用户发起，委派任务连接 Windows，通过 Python SDK 启动已安装的 stdio 插件。财报和较晚 10-Q 的同案追问均已写入，数据库与委派任务记录相符。 | 当时需批准本机写入。12 月 3 日账号排查仍缺可识别的主 Dot 收件记录，原计划指向委派聊天。云端原生调用、无人值守写入和手机锁屏通知均待验收。[真实财报验收 §6](../acceptance/2026-11-22-chat-work.md) · [最近一次账户排查](../acceptance/2026-12-03-cryptography-dot.md) |

在仓库根目录可复跑上述 16 项定向测试。

```powershell
$env:TMPDIR = (Resolve-Path -LiteralPath '.stockinsight').Path
.\.venv\Scripts\python.exe -B -m unittest -v tests.test_insight_assistant tests.test_insight_desktop_mcp tests.test_guided_earnings_replay
```

## 三个平台的官方支持和限制

| 平台 | 官方支持 | Stock Agent 的待验项及限制 |
| --- | --- | --- |
| **ChatGPT Dot** | 同一 Dot 可在电脑和手机 App 使用。Web 可添加公网 HTTPS 自定义 MCP。Dots 及支持的 Work 云端会话可订阅 MCP Events，由签名 webhook 唤起任务。Dot 有手机通知。[设备与插件](https://learn.chatgpt.com/docs/dots/computers-and-apps) · [MCP Events](https://developers.openai.com/plugins/build/mcp-events) · [Dot 手机通知](https://learn.chatgpt.com/docs/whats-new/dots-october-9-2026) | 网页负责添加自定义服务器。官方将完整自定义 MCP 列于 Business、Enterprise/Edu，Pro 在该入口的权限为读取。先核对目标工作区的创建、写入、后台执行权限及实际审批行为。Events 集成仅支持 webhook 投递，官方未支持其草案中的轮询、流式事件、`gap` 和 `terminated`。另设的定时任务可以调用工具查队列。[账户与权限](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) · [Dot 计划与事件](https://learn.chatgpt.com/docs/dots/tasks-and-memory) |
| **Meta Muse** | 同一 Meta 账号可使用 App 和 Web。可请 Muse 为目录外的服务创建个人 Custom Connector。Muse Connector Platform 接受 API 或 MCP 工具说明，审核通过后可上架。Muse 也支持定时任务，部分已接服务能主动更新它。[Muse 设置](https://www.meta.com/help/superintelligence/1331373868832401/) · [个人连接器](https://www.meta.com/help/superintelligence/1687253048996149/) · [平台接入规范](https://platform.muse.ai/docs) · [定时任务](https://www.meta.com/help/superintelligence/1484325780075655/) | 先验证个人连接器能否直接使用这条 Streamable HTTP 地址、完成 OAuth 和写回原案。目录上架有单独的审核要求。平台连接器的敏感写入每次都需确认。尚未找到对任意个人连接器开放 `events/subscribe` 或入站 webhook 的官方契约。本案的后台调用、手机推送均待实测。 |
| **Claude Duet** | 研究预览需受邀及符合账户资格。Duet 可在手机和电脑网页使用，可继承 Claude 账号已连接的工具，关闭 App 后继续云端任务，也支持周期工作和手机通知。Claude 有自定义 Remote MCP 配置入口。[Duet 帮助](https://support.claude.com/en/articles/17631495-get-started-with-claude-duet) · [设备与后台任务](https://academy.claude.com/tutorials/use-claude-duet) · [Remote MCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) | 部分连接器在 Duet 中受限，官方说明它按间隔检查账户。保留同一工具和 OAuth 契约，等有资格的 Duet 账号直接调用后再登记通过。第三方 MCP Events 和本案通知尚无实证。Duet 明确禁止证券交易，本次用例只涉及公开财报研究。 |

## 多平台共用 HTTPS 的拟议实现

下图给出服务仍在 Windows 时的一种部署。服务器若已具备受保护的 HTTPS 入口，可直接路由到 MCP。已跑通的 Dot 私有连接只需 OpenAI 的隧道。

```mermaid
flowchart LR
    Devices["手机和电脑的同一账号"] <--> Agent["平台云端 Personal Agent"]
    Agent -->|Streamable HTTP| Edge["固定 HTTPS 域名"]
    Edge -->|Cloudflare Named Tunnel| Gateway["Windows 环回接入进程"]
    Gateway --> Desk["现有 /mcp 和 assistant_mcp.rpc"]
    Desk <--> Store[("同一 SQLite 工作区")]
    Store --> Sender["现有 assistant_events.tick"]
    Sender -->|签名 webhook 唤起订阅它的 Dot| Agent
    Agent -.->|平台发出原生通知| Phone["手机锁屏"]
```

1. **只发布 MCP。** 现有 `/mcp` 与浏览器工作台共用监听，校验精确本机 Host，使用当前 Windows 用户的 DPAPI 密钥和 `X-StockInsight-Key`。现有 `assistant tunnel` 启动 OpenAI 专用 `tunnel-client`。新增一个仅绑定环回地址的接入进程。命名隧道只路由 `/mcp` 和必要的 OAuth 发现路径，其他路径返回 404。接入进程校验外部 Host 和 Origin，再向固定本机地址构造请求，只注入宿主保管的研究密钥。公网请求不能指定库、目标地址、内部凭据或组合访问头。桌面插件继续使用现有 stdio。[工作台入口](../../stockinsight/web.py) · [桌面插件](../../stockinsight/desktop_mcp.py) · [现有隧道实现](../../stockinsight/assistant_mcp.py) · [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/) · [路由规则](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/configuration-file/)
2. **把用户授权落实到工具。** 首版限定一个用户、固定回放库。优先试用同一 Cloudflare 账号的 Access Managed OAuth，验通授权码、PKCE S256 和 `/.well-known/oauth-protected-resource` 发现流程。接入进程逐请求验证 `Cf-Access-Jwt-Assertion` 的签名、签发方、资源受众、有效期，并检查对应的本地授权。缺凭据返回带发现地址的 `401`，权限不足返回 `403`。按授权过滤发现结果，在调用时再次检查。查询权限只开放 `monitor_health`、`read_case`。研究权限增加领取、列证据、读证据、计算、提交、追问。`read_evidence` 和 `compare_financials` 会写回执，应归入研究执行权限。事件权限另授给 Dot。公网工具清单排除组合、账户、额外抓取和工作台管理。后台任务要实测跨令牌有效期的续期和撤权。审计只记录必要标识、结果和时间。[Cloudflare Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/) · [工具副作用](../../stockinsight/assistant.py) · [MCP 授权](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) · [ChatGPT 认证](https://developers.openai.com/plugins/build/auth)
3. **沿用现有回放和事件发送器。** 继续用已跑通的 `initialize` 版本。对后续请求校验 `MCP-Protocol-Version`，不支持的值按规范返回 `400`。现有 `GET /mcp` 返回 `405` 是该版本允许的行为。发送器已有 challenge、HMAC 签名、持久化订阅、续订、密钥轮换及有界退避。同一轮派工重试沿用原 `eventId`，租约中断后可产生新的事件代次。当前订阅 ID 只取事件名和 URL，回调仅放行 OpenAI/ChatGPT 域名。把订阅的创建、续订、撤销和每次发送绑定到已授权用户及工作区。现有发送器收到 `410` 时停止向该订阅地址投递，收到 `413` 时将该次事件标为失败。现有 `cursor: null` 不提供协议级历史重放，恢复时用持久化待办和案件账本核对遗漏。[现有发送器](../../stockinsight/assistant_events.py) · [租约与重复提交](../../stockinsight/assistant.py) · [HTTP 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) · [OpenAI 收件与重试](https://developers.openai.com/plugins/build/mcp-events#handle-delivery-responses)

## 实施顺序与通过条件

| 步骤 | 最小动作 | 达标证据 |
| --- | --- | --- |
| **1. 远程只读** | 在目标工作区的 Web 入口核对自定义 MCP、研究写入、事件权限。确认可管理的 Cloudflare 域名和 OAuth 签发方，配置固定回放地址及隧道。由主 Dot 选云端连接，执行 `monitor_health`。 | 远端工具调用与本机审计对应同一回放待办。验证错误资源受众、到期或已撤销令牌被拒，只读授权不能领取，其他工作台路径不可达。若账号只支持读，记录可达性和权限边界，继续其他可测项。 |
| **2. Dot 跨设备财报闭环** | 在电脑主 Dot 发起研究。用隔离库的 NVIDIA FY25 Q2 回放，经工具领取、逐条读证据、比较、提交。随后才放出 10-Q。在手机用蜂窝网络打开同一 Dot，询问需求放缓时新增披露改变了什么。在电脑回读原案。 | 两端实际发起的工具调用、`case_id`、原案与追问的父子关系可对照。原案环比 +15.3433%，追问引用此前不可见的 10-Q，含采购及产能承诺 278 亿美元。两项均 `accepted`。重复提交或追问返回原回执。 |
| **3. Dot 后台和原生通知** | 定时执行和事件触发各用独立的测试时段及新任务。直接在目标主 Dot 建订阅，记录 challenge、有效期。确认手机系统允许 ChatGPT 通知，退出电脑上的 ChatGPT，手机锁屏，保持 Windows 工作台和隧道在线。在没有轮询的时段只释放一条新披露。 | 用 `eventId`、`job_id`、`case_id` 对照回调 2xx、平台后台运行、本机领取及 `accepted`、主 Dot 消息、手机原生通知的时间。点通知进入主聊天，再读回原案。定时试验单独留运行记录。出现人工确认即记录所涉工具。无新披露应静默。重送同一事件只产生一次有效提交和一条用户更新。 |
| **4. Windows 中断恢复** | 在测试库断开隧道后恢复，重启接入进程，模拟提交成功但应答中断、订阅续期、撤权和退订。同一有效租约的重试复用 `worker_key`，重派用新密钥，同一次追问复用 `request_key`。验证登录后工作台、网关和隧道能自动恢复。休眠、断网及关机期间按离线处理。 | 恢复连接后仍是同一案件、同一回执，过期租约不能再写，撤权或退订后停止发送。积压可在队列中核对，超过重试上限的事件留下可见的失败记录。 |
| **5. Muse 验证和 Duet 兼容** | Muse 从个人 Custom Connector 尝试同一地址，先读回 Dot 已完成的 `case_id`，再用单独的同案追问验证写入。记录手机和 Web 两个入口及审批。Duet 先在 Claude 配置同一远程连接，再从 Duet 自身回读同一案号。 | Stock Agent 负责持续监控。各平台先验收按需调用，支持事件订阅时再用同一案件核对事件回执和真机收件。后台运行由 Stock Agent 的事件触发。 |

**迁移已使用公网 HTTPS 的服务时**，保持域名、OAuth 签发方与资源标识、工具和案件 ID 稳定。用原客户端核对同一案件、引用、未结任务及下一条实际事件。正式库交接仍按上面的单调度器步骤执行。[单机交接方案](../server-commissioning.md) · [密钥保护](../../stockinsight/assistant_events.py)
