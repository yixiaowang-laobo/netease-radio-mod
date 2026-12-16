@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo  网易云电台 Mod v1.4 - 安装
echo ============================================================
echo.
python --version >nul 2>&1
if errorlevel 1 (
  echo [错误] 没有找到 Python。请先安装 Python 3.8+ 并勾选 Add to PATH。
  echo 下载: https://www.python.org/downloads/
  echo.
  pause
  exit /b 1
)
python tools\install_mod.py --yes
echo.
pause
