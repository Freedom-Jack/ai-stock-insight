# 运行与恢复

## 本机与 Linux 服务

从检出目录用 `python -m stockinsight --data-dir DIR serve --port 8765` 启动。默认监听 IPv4 loopback，每个工作区只允许运行一个调度器；终止前台进程即可释放锁。Windows 的 `Start-StockInsight.cmd` 调用仓库虚拟环境中的同一入口。

Linux 部署使用专用的非 root `stockinsight` 账号。在 `/opt/stockinsight` 检出仓库并运行 `uv sync --locked`；将 [systemd 单元](../ops/server_single_node/) 安装到 `/etc/systemd/system/`。按需把 `desk.env.example` 复制到 `/etc/stockinsight/desk.env`，仅允许管理员读取。执行 `systemctl daemon-reload` 和 `systemctl enable --now stockinsight.service`。运行数据位于 `/var/lib/stockinsight/v1`。状态可用 `systemctl status stockinsight`、`journalctl -u stockinsight` 及工作台 Status 查看。

服务默认在用户专有目录生成浏览器凭据。用相同的服务账号、环境及 `--data-dir` 执行 `key web`、`key mcp` 或 `key portfolio`，在私有终端查看相应凭据。也可用 `STOCKINSIGHT_WEB_PASSWORD`、`STOCKINSIGHT_MCP_KEY`、`STOCKINSIGHT_PORTFOLIO_KEY` 独立提供。Linux 凭据目录和文件仅限当前服务用户，Windows 使用 NTFS 访问控制。

## 监控来源

Fed、BLS、BEA、Nasdaq 和公共新闻源随服务轮询。SEC 需要由使用者提供可用于公开数据请求的联系邮箱 `STOCKINSIGHT_SEC_CONTACT`；该值用于 SEC 请求头。具有受支持 CIK 的自选公司会自动启用对应申报或已登记的发行人来源。Status 区分初始、最近成功、错误和重试。订阅限流、地区访问和空 feed 都会影响实际覆盖。

`STOCKINSIGHT_WATCHLIST_FILE` 可指定一份证券名单 CSV，`STOCKINSIGHT_WATCHLIST_NAME` 指定名单标识。配置 `STOCKINSIGHT_IBKR_WATCHLIST_IDS` 后，服务从本地已登录 Client Portal 只读导入所选名单，受信 CA 可由 `STOCKINSIGHT_IBKR_CA_FILE` 指定。Portfolio 的 Wealthfolio 导入需要 `uv sync --locked --extra fiscal` 和显式配置的上游地址。

## MCP 与 Dot

将外部隧道或有鉴权的 HTTPS 反向代理指向 `http://127.0.0.1:8765/mcp`，向后端发送该 loopback Host。将研究凭据作为 `X-StockInsight-Key` 或 Bearer token 注入发现与后续 MCP 请求；在授权的组合连接中另加 `X-StockInsight-Portfolio-Key`。浏览器工作台可通过 SSH 本地端口转发使用。若单独为它配置反向代理，设置 `STOCKINSIGHT_WEB_ORIGIN` 为完整 HTTPS origin，并保持请求 Host 与此配置一致。

使用 OpenAI Secure MCP Tunnel 时，在隧道客户端配置本地 MCP URL，并在 `MCP_EXTRA_HEADERS` 和 `MCP_DISCOVERY_EXTRA_HEADERS` 中指定 `X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH`；该环境变量只提供给隧道进程。现有 stdio 客户端可执行 `python -m stockinsight.desktop_mcp serve --personal`，通过 `STOCKINSIGHT_DATA_DIR`、`STOCKINSIGHT_DESK_PORT` 指向已启动的 v1 服务。

让 Dot 重新发现工具并订阅 `alert.qualified` 和 `research.requested`。服务验证 HTTPS 回调并签名发送。Status 展示各事件向各订阅投递的最新状态与尝试次数，真实主聊天与锁屏回执可分别记录。首次迁入 v1 或恢复到新目录都需重新配置凭据和订阅。

## 备份和恢复

```sh
python -m stockinsight --data-dir /var/lib/stockinsight/v1 backup /mnt/stockinsight-backup/manual-01
python -m stockinsight restore /mnt/stockinsight-backup/manual-01 /var/lib/stockinsight/restored-01
```

目标使用新目录。备份从 SQLite 一致性快照枚举文档和私有组合文件，逐一校验哈希并生成清单。恢复时再次校验；本机服务密钥与回调密钥须重新配置。原工作区可继续运行。切换使用恢复库时，先停止原实例，再修改服务数据目录。

Status 支持创建本机备份和恢复副本。服务器定时备份另需挂载服务账号可写的 `/mnt/stockinsight-backup`，再启用 `stockinsight-backup.timer`。定时器每天 UTC 03:30 运行，漏过的执行在重新启动后补一次。
