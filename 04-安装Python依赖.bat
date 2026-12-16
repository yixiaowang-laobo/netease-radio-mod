@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo  安装 Python 依赖（requests / mutagen / cryptography / pillow）
echo ============================================================
echo.
python --version >nul 2>&1
if errorlevel 1 (
  echo [错误] 没有找到 Python。请先安装 Python 3.8+ 并勾选 Add to PATH。
  echo.
  pause
  exit /b 1
)
python -m pip install requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
echo.
echo 依赖安装完成。
pause
