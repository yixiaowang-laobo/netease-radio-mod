@echo off
chcp 936 >nul
cd /d "%~dp0"
echo ============================================================
echo  安装 Python 依赖（requests / mutagen / cryptography / pillow）
echo ============================================================
echo.
call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
if not defined PY goto NOPY
"%PY%" -m pip install requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
if errorlevel 1 (
  echo    腾讯云镜像失败，换清华源重试...
  "%PY%" -m pip install requests mutagen cryptography pillow -i https://pypi.tuna.tsinghua.edu.cn/simple/
)
"%PY%" -c "import requests, mutagen, cryptography, PIL" >nul 2>&1
if errorlevel 1 (
  echo [错误] 依赖还是没装上，请检查网络后重试。
  pause
  exit /b 1
)
echo.
echo 依赖安装完成。
pause
exit /b 0

:NOPY
echo.
echo [错误] 没有找到 Python 3，自动下载安装也没成功。
echo   1) 检查网络后重新双击本文件，脚本会自动下载安装
echo   2) 或手动装：https://www.python.org/downloads/windows/
echo      安装时务必勾选 "Add python.exe to PATH"
pause
exit /b 1
