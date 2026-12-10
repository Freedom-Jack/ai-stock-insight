# Stock Insight

面向一个人的投资监控与研究服务。Monitor 查看事件首报、修订和来源缺口，Research 用原文证据提问和续问，Watchlists 管理外部名单的只读快照，Portfolio 在独立授权下比较冻结持仓和资金方案。Status 查看采集、投递与恢复状态。

## 启动

从仓库根目录运行。需要 Python 3.11 以上版本和 uv，Linux、macOS、Windows 共用同一入口。

```sh
uv sync --locked
uv run --locked python -m stockinsight key web
uv run --locked python -m stockinsight serve
```

在本机打开 [工作台](http://127.0.0.1:8765/)，用户名为 `research`，密码为上一步显式读取的值。Windows 安装完依赖后也可以双击 `Start-StockInsight.cmd`。已有桌面服务占用默认端口时，使用 `serve --port 8766` 并打开相应端口。

v1 从空库开始。默认目录为 Windows 的 `%LOCALAPPDATA%\StockInsight\v1`，或 POSIX 的 `$XDG_STATE_HOME/stockinsight/v1`（默认位于 `~/.local/state`）。可在子命令前加入 `--data-dir DIR` 或设置 `STOCKINSIGHT_DATA_DIR`。请使用当前用户专有的目录。旧库会被识别并拒绝打开。

## 使用

- 在 Watchlists 导入证券 CSV，勾选完整名单后激活。名单名称、成员顺序与身份解析结果均可查看。配置 SEC 联系地址后，可解析受支持标的的 CIK 并采集申报。
- 在 Monitor 打开事件版本和证据，或在 Research 选择标的提问。助手通过 MCP 认领任务、核对引用和提交计算结果。
- 使用 `python -m stockinsight key portfolio` 显式初始化独立凭据，再从 Portfolio 导入冻结快照。命名名单的等权模型会标明假设和行情缺口。可用 `python -m stockinsight portfolio --help` 查看行情缓存和可选的只读 Wealthfolio 导入命令。

## 开发

```sh
uv sync --locked --group test
uv run --locked --group test python -m unittest discover -s tests -q
```

核心位于 `stockinsight/`，v1 的 20 张表集中在 `db.py` 与 `sql/`。系统边界与服务器操作见[架构](docs/ARCHITECTURE.md)和[运维](docs/OPERATIONS.md)。
