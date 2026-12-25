# Stock Insight

Stock Insight 是个人美股投资研究助手。服务持续监控自选公司和全球市场，把值得研究的变化交给后台助手。主助手负责简短提醒和对话，工作台保留每次判断的原文、计算、反证与复查条件。

## 当前进度与下一步

仓库已支持从采集、分流、研判到简报和更正的流程。可以指定一条新闻做一次复核，也可以为研究结论确认后续申报或到期复查。Dot 使用【快讯】和【投资早报】，默认每天美东 09:00 有内容才发早报。Windows 和 Linux 可[跟随正式版自动升级](docs/OPERATIONS.md#托管升级)。实际运行版本、主聊天和手机送达须分别核实。

**下一步先验证评测本身。** 上轮事实评分器在 24 组一对一错的答卷里仅正确区分并定位了 7 组，低于 20 组的门槛。用新的外部样本验证后，再比较研究方法。另以真实使用记录检查漏报、重复打扰和延迟。自主探索与投资信号的授权见[下一步与授权](docs/PRODUCT.md#下一步与授权)。

| 想了解什么 | 从这里开始 |
| --- | --- |
| 哪些能力已实现，还有哪些决定要做 | [产品与核心设计](docs/PRODUCT.md) · [评测依据](docs/PRODUCT.md#如何验证) |
| 有哪些投资想法，已用什么数据检验过 | [研究题库与结果](docs/RESEARCH_QUEUE.md) |
| 任务如何流转，证据和计算怎样复查 | [架构与接口](docs/ARCHITECTURE.md) |
| 怎样连接助手、查漏报、备份和恢复 | [运行与恢复](docs/OPERATIONS.md) |

## 启动

**已有服务时直接打开工作台。** Windows 托盘左键打开，右键可复制登录密码。每个工作区只允许一个调度器，换端口仍会冲突。现有托盘、MCP、监控、通知和语义初筛继续使用 3.14，开发时保留根目录 `.venv` 和登录快捷方式。

**全新部署**使用 Python ≥3.11 和 uv。在仓库根目录执行以下命令，Windows 用 `uv sync --locked --python 3.14` 代替第一行。

```sh
uv sync --locked
uv run --no-sync python -m stockinsight key web
uv run --no-sync python -m stockinsight serve
```

在本机打开[工作台](http://127.0.0.1:8765/)，用户名为 `research`，密码为第二行输出的值。Windows 也可以用 `Start-StockInsight.cmd` 执行最后一步。需要并行运行独立实例时，分别指定不同的 `--data-dir` 和 `serve --port`，凭据也按工作区读取。

工作区使用当前用户专有目录，优先级为子命令前的 `--data-dir DIR`、环境变量 `STOCKINSIGHT_DATA_DIR`、系统默认位置。Windows 默认用 `DEV_DATA_ROOT\projects\ai-stock-insight\v1`，未设置时用 `%LOCALAPPDATA%\StockInsight\v1`。POSIX 默认用 `$XDG_STATE_HOME/stockinsight/v1` 或 `~/.local/state/stockinsight/v1`。已有 v1 库启动时会事务升级。切换目录前先[备份并验证恢复](docs/OPERATIONS.md#备份和恢复)，早于 v1 的库不可直接复用。

## 使用

1. 在**自选**导入证券 CSV，确认是完整名单后激活。填写关注偏好，核对身份、近七日事件和覆盖。配置 SEC 联系地址后可解析支持的发行人并采集申报。
2. 按[助手连接](docs/OPERATIONS.md#助手连接)配置后台 Worker 和主助手 Main。在**系统状态**检查采集、任务领取与报告送达。回调可加快唤醒，定时拉取能补领遗漏。
3. 在**监控**查看简报、断档补报和近 24 小时的雷达信号。内圈为紧急提醒，外圈为简报。点开时间轴核对判断与来源，可从事件发起**研究**，也可直接提问、记下想法或复查旧结论。
4. **组合**按需单独启用。在服务环境执行 `python -m stockinsight key portfolio`，解锁后导入冻结快照或输入假设权重，查看相关性、产业链关系和数据缺口。名单等权模型仅作假设。行情缓存与只读 Wealthfolio 导入见 `python -m stockinsight portfolio --help`。

程序接入见 [JSON 工作台契约](docs/ARCHITECTURE.md#json-工作台契约)。例如向 `POST /api/v1/portfolio/xray` 提交 `{"positions":{"NVDA":5,"COHR":3,"LITE":2},"window":60}`，可按相对权重分析组合。

## 开发

开发前先读[产品与核心设计](docs/PRODUCT.md)。Windows x64 使用 [CPython 3.15 独立环境](ops/python315/README.md)。若尚无 uv 管理的 3.15，先执行 `uv python install 3.15`。从仓库根目录运行以下命令，首次使用或开发锁变更时执行第一行，第二行运行全套测试，第三行示范按模块验证。

```powershell
.\ops\python315\dev.cmd setup
.\ops\python315\dev.cmd -m tests
.\ops\python315\dev.cmd -m tests tests.test_mcp_v1 tests.test_windows_tray
```

工作台使用原生 ES 模块和 CSS，FastAPI 随服务提供已构建的 `stockinsight/static/`。修改 `frontend/` 后，在仓库根目录重新构建：

```sh
npm ci
npm run build
```

Linux 和 macOS 在独立开发检出目录运行测试。

```sh
uv sync --locked --group test
uv run --no-sync python -m tests
```
