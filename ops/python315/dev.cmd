@echo off
setlocal
pushd "%~dp0..\.." || exit /b 1
set "DEV_DATA_ROOT=%CD%\.stockinsight\python315"
set "STOCKINSIGHT_DATA_DIR=%DEV_DATA_ROOT%\workspace"
set "UV_CACHE_DIR=%DEV_DATA_ROOT%\uv-cache"
set "UV_PYTHON_DOWNLOADS=never"
set "PY=%DEV_DATA_ROOT%\.venv\Scripts\python.exe"
set "rc=1"
if /i "%~1"=="setup" goto setup
if not exist "%PY%" (
  echo Run ops\python315\dev.cmd setup first.
  goto done
)
"%PY%" -B %*
set "rc=%ERRORLEVEL%"
goto done

:setup
set /p "version="<"ops\python315\.python-version"
if not exist "%PY%" (
  uv venv --python "cpython@%version%" --managed-python "%DEV_DATA_ROOT%\.venv" || goto done
)
"%PY%" -IB -c "import sys,sysconfig; assert sys.version_info[:2]==(3,15) and sys.version_info.releaselevel=='final' and not sysconfig.get_config_var('Py_GIL_DISABLED') and sysconfig.get_platform()=='win-amd64'" || goto done
uv pip sync --python "%PY%" --only-binary :all: --require-hashes ops\python315\requirements.txt || goto done
uv pip check --python "%PY%"
set "rc=%ERRORLEVEL%"
:done
popd
exit /b %rc%
