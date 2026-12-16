@echo off
chcp 65001 >nul
cd /d "%~dp0tools"
python --version >nul 2>&1
if errorlevel 1 (
  echo [错误] 没有找到 Python。请先安装 Python 3.8+ 并勾选 Add to PATH。
  echo.
  pause
  exit /b 1
)
python start_game.py
echo.
pause
