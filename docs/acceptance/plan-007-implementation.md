# 第七轮实施回执 · 恢复私人研究与调度

2026-12-01，美东。实施已交付，可独立验收。原生 Windows 上的普通私人工作台可创建备份、另行恢复、离线核对，并在旧主机离线后接手。第一张财报卡可直接读到保留原文中的项目、估计和确认金额。[本轮计划](../product-architecture/plan-007-personal-workspace-recovery.md)

## 从本人工作台恢复

打开 **Today → Backup & recovery**，在现有本机目录下填写新的子目录名，点击 **Create verified backup**。页面留下备份目录、UTC 截止时点、最后研究提交、校验的字节数、研究对象数量及原件保留级别。用 **Restore for inspection** 还原到另一个新目录，再点 **Open inspection copy in a separate desk**。Windows 托盘提供该工作台的本机登录信息，页面也给出可复制的 PowerShell 启动命令。原有 `--backup`、`--restore` 命令继续可用。

核对期间可以从 Today、Journal、组合、名单、来源和投递记录翻阅副本。旧主机停止或丢失后，在副本的恢复页展开 **Continue research from this workspace**，确认该主机今后负责运行，再点 **Take over scheduling here**。接手前会重新验证数据库、完整原件和假设组合资料；本机连接清单列出了名单文件、来源身份信息及外发配置。旧电脑日后找回时，应让它保持停止。两台电脑各自持有本地文件。

## 研究与原件

| 用户经历 | 实施复核结果 |
| --- | --- |
| 原工作区离线 | 将一次性原目录移走，按原 ID 从恢复目录读回 HD、LOW 冻结比较、被采用的跟踪条件、私人 Journal 理由和已延期问题。再次打开同一问题的旧版与更正版，分别读到预计 200 万美元和确认 1,200 万美元。 |
| 原数与保留政策 | 历史 HD、LOW 财报案例均保留选定的财报单元格、哈希及出处。Edge 在恢复后的原比较读到 HD 上年同期净销售额 37,257 百万美元。另一个许可完整保留的受控原件逐字读取，SHA-256 为 `758cf81e77194e89861cbc677dda736241b1d60ab365afdb80e2ca783e93c281`。 |
| 假设组合与私有范围 | 分开保存的组合报告、冻结输入与原情景逐项相等。私人理由可在认证后的原研究页面读到。备份清单展示对象数量与保留级别，原设备的登录凭据和名单绑定没有写入副本。 |
| 旧副本、截止与损坏 | 实测 v2 与 v23 源库保留原版本，只有打开恢复副本时才迁移。未记录原快照时刻的旧副本显示未知及可核对的最后提交。已存在的目的目录返回 409。在线备份之后的新增提交仍留在原库。受控损坏副本缺一份完整原件时，Windows 启动器返回 1、指出原件摘要、清理临时库，完好备份仍可独立校验。 |

## 两个独立进程的接手演练

使用普通工作区和生产宿主、认证浏览器入口及后台循环。两个独立进程位于同一台 Windows 电脑的两个目录。历史财报来自已有 HD、LOW 重演材料，后续财报、到期与投递中断使用受控输入。子进程隔离外网，来源适配器返回受控的离线状态，外部通知通道关闭。

- 快照截止 `2026-12-01T08:55:48.455747Z`，提交序号 11，最后提交 `08:55:48.425404Z`，1,384,479 字节。该演练有 1 份名单、1 个已接纳版本、1 次冻结比较、1 份问题版本、1 条私人理由、1 个目标、1 个财报条件、1 个暂缓、1 条待确认通知及其既有的 1 次尝试。另含 1 份完整原件、2 份保留原数的来源和 15 条待结算截止。
- 备份用时 0.078 秒。从备份完成算起，11.444 秒后已把旧主机停止并移走原目录，在副本读取到原件和私人理由；12.430 秒后新主机已经受理原条件并生成本地复看。这段墙钟时间包含启动两个进程、等待旧主机执行一次应做检查、停机和主动确认。
- 旧主机仍工作时，旧机实际受理了来源检查与财报条件。核对副本新增来源检查、调查派工、投递尝试和复看均为 0。随后从副本接手，采用的 15% 条件遇到受控的 16% 财报读数，Today 出现 1 项。恢复主机再重启两次，仍是同一个已采用的条件和 1 项复看。
- 原定 `2026-11-29T23:59:00Z` 的期限在接手后记为错过，原期限保留。已发送但未获确认的尝试由 `sending` 变为 `uncertain`，尝试 ID 不变，外发尝试总数仍是 1。延期到 `2026-12-08T08:55Z` 的原阅读偏好与原版 ID 完整保留。原备份的独立核验清单在全过程前后相等。

## 名单与首卡

- 恢复后首次查看就会显示本机文件需要重接，同时显示旧名单及最后成功观测。两份来源在断开期间分别更改。一份从 HD、LOW 增加 WMT，原二者的业务 ID、顺序和首次观测不变。另一份从 AMD、NVDA、MSFT 变为 MSFT、AAPL、INTC、AMD，显示 AAPL 回归、INTC 新增、NVDA 移除。两次有效观测给出变动窗口。重复检查相同文件产生 0 个新版本；全新名单仍建立初始基线。上游正在写入和替换待核对的旧回归也通过。
- 第六轮原 `--reading` 复现现已通过。首卡引用 “The obsolete inventory provision is $12 million. Earlier guidance expected $2 million.” 卡上同时显示操作期限为洛杉矶时间 09:17，仍需发行人解释存货准备变动，点击可直接定位报表附注 8（HTTP 200）。该重演使用合成披露，页面的主体名称沿用既有案例。
- 独立于旧反例的开发对照包括保修准备 800 万与预计 300 万、同一段落出现的无关销售额、预计在实际值之前的原文、定性延期、只有发布事实的材料。若原文另有明确的维修成本原因，会连同该句展示。首卡仅使用已冻结内容，新增调查额度消耗为 0。

## 核验与复现

Windows 全套 390 项，387 通过，3 跳过。跳过的三项需要已登录的 Windows 托盘会话及显式启用托盘现场测试。桌面 Edge 从 Today 实际点击创建、恢复，再用单独宿主打开核对页和冻结比较。恢复页在 1280 与 390 CSS 像素宽度均无横向溢出。未进行两台物理电脑、外置介质或外部终端送达的现场验收。

独立验收启动后，复核发现原清单把待确认和已拒收的名单观测也算入「已接纳版本」。现已按数据库中实际接纳状态分别计数。开发对照在同一来源先接纳 1 版，再拒收 1 份错误文件，验证恢复前后均准确显示 1 版已接纳、1 份已拒收；含备份故障对照共 5 项通过。首批封存的十九文件指纹为 `a4d8a2520300ddb3af68a3a4a9d1880a3a5ecd2992338217bbc9ee1c4cb108a9`。

独立复现又发现两处首卡错误。职工补偿准备原先只显示实际数，现显示原预测 340 万美元、实记 260 万，排除了收入 8,300 万和设备保修 1,300 万。退货准备从 820 万降至 510 万的原文交代了索赔结清，卡片现保留这句话。仅当引文确实止于数字才提示金额变化缺少解释。已重跑同一份 `--financial`，两张卡均能打开原段落，两个验收断言均通过。`--inventory` 的独立输入含 3 版已接纳、另 1 次未接纳，收据显示 3。

第三个封存案例检查金额后面的会计期间。坏账准备本季 630 万美元、上季 410 万美元，原文没有解释变动。修正后首卡显示这两期金额和缺失的发行人解释，同段的运费原因仍归属于运费。在同一候选上分别重跑 `--financial-gap`、`--financial`、第六轮 `--reading` 及开发留出，四项均通过。

第四个封存案例把预测、实记和原因分成三句。新候选在一张卡上显示保修准备原预计 400 万、实际 600 万美元，以及管理层引用的「替换零件成本上涨」。对照把保修放在另一个科目的原因里时，系统依据管理层实际解释的科目来选择引文。这个版本同时通过独立的 `--financial-adjacent`、`--financial-gap`、`--financial` 和第六轮 `--reading` 四条复现命令，并通过开发留出。

```powershell
.\.venv\Scripts\python.exe -B -m unittest tests.test_insight_recovery tests.test_insight_recovery_host tests.test_insight_backup -v
.\.venv\Scripts\python.exe -B docs/acceptance/plan-006-repro.py --reading
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --inventory
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --financial
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --financial-gap
.\.venv\Scripts\python.exe -B docs/acceptance/plan-007-repro.py --financial-adjacent
```

工作区基线 `67a31b3`，未提交的候选基于下列 19 个文件。对按路径字典序排列的每个文件，依次拼接 UTF-8 相对路径、零字节、该文件的 SHA-256 原始字节，再求总 SHA-256。名单计数修订为 `24eb7684802d083b75032db15bb89d8721b6263d699c4da55ccc111a5d6a21c4`。首批两项财报修订为 `6be7f85ef87cbc12dedbe1077f0eb471eee1b450b6ca453db29f36fcaae8d28e`。期间表达修订为 `a27739314862d4db86462c180d6a36c38c341c121828c21c1035239275b374c2`。覆盖跨句预测、实际和管理层解释的当前指纹为 `319b883d2805bc42a2edfd4e32dcd107ba1242988deae2b96c9b2204405c8941`。

```text
stockinsight/__main__.py
stockinsight/backup.py
stockinsight/db.py
stockinsight/delivery.py
stockinsight/desktop_mcp.py
stockinsight/launcher.py
stockinsight/monitor.py
stockinsight/priorities.py
stockinsight/proactive.py
stockinsight/templates/app_update.html
stockinsight/templates/desk.html
stockinsight/templates/membership_history.html
stockinsight/templates/priorities.html
stockinsight/templates/recovery.html
stockinsight/templates/watch_lists.html
stockinsight/watch_files.py
stockinsight/web.py
tests/test_insight_recovery.py
tests/test_insight_recovery_host.py
```
