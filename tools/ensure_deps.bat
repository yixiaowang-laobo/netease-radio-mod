@echo off
chcp 936 >nul
rem ============================================================
rem  ensure_deps.bat - 依赖自检：缺 requests/mutagen/cryptography/PIL 就自动 pip install
rem  用法：call "%~dp0tools\ensure_deps.bat"（需先 set "PY=%PYEXE%"）
rem  为什么要有它：find_python.bat 选到的是 PATH 上第一个 Python 3，玩家机器上
rem  可能是没装过依赖的 python.org 版（2026-12-17 本机踩过：双击 07 报 No module named 'requests'）。
rem ============================================================
if not defined PY exit /b 1
"%PY%" -c "import requests, mutagen, cryptography, PIL" >nul 2>&1
if not errorlevel 1 exit /b 0
echo [依赖] 缺少 Python 库（requests / mutagen / cryptography / pillow），正在自动安装...
"%PY%" -m pip install --disable-pip-version-check -q requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
if errorlevel 1 (
  echo    腾讯云镜像失败，换清华源重试...
  "%PY%" -m pip install --disable-pip-version-check -q requests mutagen cryptography pillow -i https://pypi.tuna.tsinghua.edu.cn/simple/
)
"%PY%" -c "import requests, mutagen, cryptography, PIL" >nul 2>&1
if errorlevel 1 (
  echo [错误] Python 依赖安装失败，请检查网络后重试，或先双击 04-安装Python依赖.bat。
  exit /b 1
)
echo    依赖就绪。
exit /b 0
