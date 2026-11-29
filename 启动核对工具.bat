@echo off
chcp 65001 >nul
title 费用核对工具
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo 没有找到 Python。请先安装 Python 3.10+，再运行“安装依赖.bat”。
  echo.
  pause
  exit /b
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:8765/health' -UseBasicParsing -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if %errorlevel%==0 (
  start "" "http://127.0.0.1:8765"
  exit /b
)

start "" /min python "%~dp0server.py"
timeout /t 2 >nul
start "" "http://127.0.0.1:8765"
exit /b
