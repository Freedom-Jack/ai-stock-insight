# Stock Insight

Stock Insight 是面向个人投资者、服务于美股选股和择时的持续研究工作台，帮助用户发现重要变化、研究具体问题，并在新证据出现时复查上次的判断。

重要变化先由个人 AI 助手提醒，需要比较数据、核查证据或查看组合风险时再打开 Web 工作台。[产品与核心设计](docs/PRODUCT.md)

[投资想法待验证队列](docs/RESEARCH_QUEUE.md) 收录从历史讨论中留下的具体问题、出处和验证思路。

## 启动

从仓库根目录运行。需要 Python 3.11 以上版本和 uv，Linux、macOS、Windows 共用同一入口。

```sh
uv sync --locked
uv run --locked python -m stockinsight key web
uv run --locked python -m stockinsight serve
```

在本机打开 [工作台](http://127.0.0.1:8765/)，用户名为 `research`，密码为上一步显式读取的值。Windows 安装完依赖后也可以双击 `Start-StockInsight.cmd`。已有桌面服务占用默认端口时，使用 `serve --port 8766` 并打开相应端口。

现有 v1 工作区会在启动时事务升级。默认目录为 Windows 的 `%LOCALAPPDATA%\StockInsight\v1`，或 POSIX 的 `$XDG_STATE_HOME/stockinsight/v1`（默认位于 `~/.local/state`）。可在子命令前加入 `--data-dir DIR` 或设置 `STOCKINSIGHT_DATA_DIR`。请使用当前用户专有的目录。早于 v1 的旧库需要独立数据目录。

## 使用

- 在 Watchlists 导入证券 CSV，勾选完整名单后激活。名单名称、成员顺序与身份解析结果均可查看。配置 SEC 联系地址后，可解析受支持标的的 CIK 并采集申报。
- Monitor 保存原文与事件版本。Worker 静默合并报道、写传导路径及正反影响，Main 获取紧急分析、定时简报和断档补报。可按事件开启 Research 深研。支持签名回调的平台可以加速唤醒，其他助手可定时通过标准 MCP 领活。
- 使用 `python -m stockinsight key portfolio` 显式初始化独立凭据，再从 Portfolio 导入冻结快照。命名名单的等权模型会标明假设和行情缺口。可用 `python -m stockinsight portfolio --help` 查看行情缓存和可选的只读 Wealthfolio 导入命令。

- 在 `/api/v1/focus` 编辑关注赛道、优先标的、屏蔽类别和 Tier 规则。在 `/api/v1/memory` 保存或搜索个人观察。
- 向 `POST /api/v1/portfolio/xray` 提交列表或相对权重，如 `{"positions":{"NVDA":5,"COHR":3,"LITE":2},"window":60}`。接口返回日期、缺口、相关矩阵、聚类权重、有效独立押注数，以及私有产业链分析任务的状态。列表默认假设等权。

## 开发

工作台使用原生 ES 模块和 CSS，FastAPI 随服务提供已构建的 `stockinsight/static/`。修改 `frontend/` 后，在仓库根目录重新构建：

```sh
npm ci
npm run build
```

Monitor 雷达以最近 24 小时更新的重要事件为点，内圈表示 Tier 1，外圈表示 Tier 2。点击信号或时间轴可核对传导、证据和分类偏好。Watchlist 保留名单顺序，显示近七日事件与专属来源覆盖。Research & Notes 支持按公司或主题回看判断并记录想法。Portfolio X-Ray 在单独解锁后支持输入相对权重或载入冻结快照，点击矩阵单元格或产业链节点可核查样本与引用。

```sh
uv sync --locked --group test
uv run --locked --group test python -m unittest discover -s tests -q
```

核心和迁移位于 `stockinsight/`。JSON 契约、计算口径和服务器配置见[架构](docs/ARCHITECTURE.md)和[运维](docs/OPERATIONS.md)。
