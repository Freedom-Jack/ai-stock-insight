# Plan 010 实施交付 · 固定财季的营业利润率预测

**2026-12-03 修订候选已通过独立验收，本轮结案。** 从冻结的公司比较可以为整组选定对象或单家公司登记观察。在私人 Journal 里可以回到首次判断、八季基准、首次可核实的原始报表、之后的修正，以及要继续查的证据。本轮在工作区原地交付。[原计划](../product-architecture/plan-010-forecast-review.md) · [独立验收](plan-010-test.md)

## 使用和计分

1. 打开公司比较，选择 **Register a fixed-quarter forecast for this group** 或单家公司，核对各自财季起止、阈值、带时区的截止时间及作者。工作区保留比较版本、成员和顺序。同一作者、研究类型、发行人、财季及阈值复用一次事件。
2. 在观察页写下 0 至 1 的概率、理由及会改变判断的证据，或者选择保留意见。系统在写入时取服务端时间，另记受控时钟。编辑判断、撤回和复盘都新增记录。只有首个早于截止且能证明在结果公开前写入的有效判断能计分。
3. 普通研究主机比较指定单季的合并 US GAAP 营业利润和正净销售额，以原数的有理数比值判断是否达到阈值。当季未达也结案。原比较的持续阈值提醒沿用其独立状态。Journal 提供旧判、最新原数、原始文件及同组两方的 Brier 损失。工作台的身份验证保护这些页面，个人记录保存在各自工作区。
4. 基准固定为形成时已结束、早于目标期的八个连续季度，每季保留来源或缺口。若 n 季可比、k 季达标，基准为 (k+1)/(n+2)，n 至少为四才能配对。配对双方使用相同事件分母。真实前瞻、受控回放、事后重建和验收作者分别显示。

## 已复现的原件和判定

| 现场条件 | 观察结果 |
| --- | --- |
| Home Depot 季度公告与前一季公告均已保留 | 前一季结束于 2024-07-28，目标季为 07-29 至 10-27。11-12 公告单季两项原数为 5,418 和 40,217 百万美元，营业利润率 13.4719%，低于 13.5%。页面同时给出原数、偏离阈值的百分点及可重开的原件。 |
| Apple 工作区先收到 10-Q，随后收到更早的 8-K 封面、业绩附件 | 从附件表头、合并列、金额单位及含脚注的总销售额行提取 29,589 和 95,359 百万美元。31.0290586% 低于 31.03%。可证公开时间从 2025-05-02 10:00:46 UTC 前移到 2025-05-01 20:30:21 UTC。同刻及 22:30 UTC 的判断均逾期。只有 18:30 EDT 判断的事件退出配对。 |
| 同一 Apple 原例，封面点名该季度并链接业绩附件，附件暂不可取 | 普通主机保留 10-Q 的原数和此前判定，当前显示公开顺序待核，无个人损失，无配对。附件恢复、主机重试后依据较早的原数结案。另一财季的附件不会阻塞本季。 |
| Home Depot 官网目录已列出第三季公告，公告正文暂不可取，11-19 的 10-Q 可读 | 已保存的正式标题、发布日期及发行人财历，将 11-12 公告对应到 10-27 结束的季度。11-15 录入的唯一判断暂缓计分，配对为零。原链接恢复后提取两项原数，工作台将判断列为逾期。其他财季公告和仅预告电话会的标题不影响本季。 |
| 已按旧程序把空附件标为完成的工作区 | 对旧工作区只读复制，升级副本后断网启动检查。主机从已有原件重新提取两项原数并纠正 18:30 的资格。旧判仍可读，原数据库哈希未变。 |
| 算术和入口 | 两个已解样本同组平均损失为 0.35125 和 0.16。原生 Edge 1280 像素通过公司比较登记真实未来观察，390 像素通过 Journal 重开 HD 落空案例、读取原数及原件链接，两页均无水平溢出。 |

Home Depot 采用发行人完整网页。Apple 的受控传输使用从发行人原件重建的同一申报封面与附件，资格判定使用 SEC 的接受时间。上述回放没有付费数据或模型调用。[HD 第二季原件](https://ir.homedepot.com/news-releases/2024/08-13-2024-110126639) · [HD 第三季原件](https://ir.homedepot.com/news-releases/2024/11-12-2024-110156861) · [Apple 8-K 接受时间](https://www.sec.gov/Archives/edgar/data/320193/000032019325000055/0000320193-25-000055-index.htm) · [业绩附件](https://www.sec.gov/Archives/edgar/data/320193/000032019325000055/a8-kex991q2202503292025.htm)

## 真实前瞻凭据

在独立的普通工作区，Implement 于 **2026-12-03 21:07:04.367651 UTC** 通过正式表单留下 Microsoft 2027-01-01 至 2027-03-31 的观察，署名 **Implementation / verification**，阈值 40%，概率 0.50。当时目标季度尚未开始。记录为待披露，配对数为零。工作区同时保留了此前已公开的微软合并报表。验证者的登记与用户个人的概率和成绩分别归属。[微软财年说明](https://www.microsoft.com/en-us/investor/FAQ) · [已公开的 FY27 第一季原件](https://www.microsoft.com/en-us/Investor/earnings/FY-2027-Q1/press-release-webcast)

- 工作区位于 `.stockinsight/implement-test-temp/010-forward-dec3/research.sqlite3`。观察 ID 为 `event_113cf50d24540ce85c2aea31`，首次判断 ID 为 `note_47669731b3c5eacf221ade45`。首次登记 JSON 位于同一临时根目录的 `010-forward-receipt.json`，SHA-256 为 `a2cc58e8a2aafe7e7b8dee0963308983e0488eca4e5cb273a482fdff3920fa7a`。
- Verify 另以真实时钟登记了 Home Depot 的未来季度。其独立凭据包含完整的首次登记时间和待披露状态。[Verify 首次登记凭据](plan-010-test-prospective.json)

## 候选文件和验证

当前候选内容指纹为 **`0275f9ee950879c8fae3242833b460a57e10bac36b9c8fc2d32e5e6281791d5e`**。这一版增加了对已知发行人公告正文中断的处理。取下列 13 个相对路径，按字典序依次拼入 UTF-8 路径、一个零字节、文件原始内容的 32 字节 SHA-256，再对整串取 SHA-256。指纹覆盖实际工作树版本，包括相同文件中已存在的改动，验收记录另存。

```text
stockinsight/db.py
stockinsight/evidence.py
stockinsight/forecast_review.py
stockinsight/forecast_sources.py
stockinsight/monitor.py
stockinsight/providers.py
stockinsight/selection.py
stockinsight/templates/desk.html
stockinsight/templates/forecasts.html
stockinsight/templates/journal.html
stockinsight/templates/selection.html
stockinsight/web.py
tests/test_forecast_review.py
```

专项回归 9 项已通过，覆盖相同公开时刻、日期精度、首次和更正、单位及脚注、范围排除、固定季度与基准、早期 SEC 附件及发行人公告暂缓与恢复、其他财季不受影响。Plan 提供的 Home Depot 正常主机中断脚本也已实跑，先为 uncertain，恢复后为 late，两步个人损失均为空。发行人财季归属使用其公开的年度终止规则及公告标题中的财年和季度。[Home Depot 财务报表附注](https://www.sec.gov/Archives/edgar/data/354950/000035495025000085/hd-20250202.htm) · [NVIDIA 财历及第 53 周](https://www.sec.gov/Archives/edgar/data/1045810/000104581026000052/R23.htm)

当前候选的完整 Windows 回归运行 419 项，416 项通过，3 项 Windows 登录托盘交互测试因可选开关未启用而跳过，无失败，耗时 130.301 秒。执行命令为 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q`。

来源覆盖包括已登记的发行人来源、SEC 目录及可验证的正式附件。实时 SEC 请求依赖本机已授权的联系配置。只有日期的公告按美东当地日保留时间范围，首次可证公开时间随新原件修订。八季基准的缺季和经济结构变化会限制比较，未来真实成绩要等公告陆续发布。
