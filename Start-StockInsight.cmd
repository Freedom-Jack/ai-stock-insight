@echo off
setlocal
pushd "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run uv sync --locked in this checkout first.
  popd
  exit /b 1
)
".venv\Scripts\python.exe" -m stockinsight serve %*
set "stockinsight_exit=%ERRORLEVEL%"
popd
exit /b %stockinsight_exit%
