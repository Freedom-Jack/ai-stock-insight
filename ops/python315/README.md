# Windows x64 开发环境 · CPython 3.15

使用 uv 管理的常规 CPython 3.15 稳定版。开发脚本关闭了解释器自动下载。新机器若尚未安装，请先执行 `uv python install 3.15`。随后在仓库根目录运行以下命令，首次使用或开发锁变化时执行第一行，日常测试可直接执行第二行。

```powershell
.\ops\python315\dev.cmd setup
.\ops\python315\dev.cmd -m tests
.\ops\python315\dev.cmd -m tests tests.test_mcp_v1 tests.test_windows_tray
.\ops\python315\dev.cmd -m stockinsight --help
```

入口只在子进程中设置环境。IDE 选择 `.stockinsight\python315\.venv\Scripts\python.exe`，工作目录为仓库根目录。直接从 IDE 运行时须另设 `DEV_DATA_ROOT` 为仓库下 `.stockinsight\python315` 的绝对路径，`STOCKINSIGHT_DATA_DIR` 为其下的 `workspace`。测试使用临时库。避免传入真实目录或启动第二套监控。

开发锁包含 test、fiscal、filings、history。WinRT 4 和 PyArrow 26 提供 cp315 安装包。可选 semantic 依赖的 onnxruntime 1.32.0 缺少 Windows cp315 包，实际模型推理仍需 3.14。保留根目录 `.venv`、原锁和启动快捷方式。托盘使用基础 pythonw 加载根环境，通知子进程也使用该环境。不要在托盘运行时同步或替换它。返回原环境只需退出开发命令。

更新依赖时在 Windows x64 从根项目重新生成带哈希的开发锁，再运行 setup 和全套测试。

```powershell
uv pip compile pyproject.toml --extra history --extra filings --extra fiscal --group test --overrides ops/python315/overrides.txt --python .stockinsight/python315/.venv/Scripts/python.exe --only-binary :all: --generate-hashes --no-header -o ops/python315/requirements.txt
```
