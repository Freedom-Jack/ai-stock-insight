@echo off
setlocal
call "%~dp0Start-StockInsight.cmd" --root "%~dp0.stockinsight\research-trial" --port 8770 %*
exit /b %ERRORLEVEL%
