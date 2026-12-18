@echo off
chcp 936 >nul
cd /d "%~dp0"
echo ============================================================
echo  网易云电台 Mod v1.5.2 - 安装
echo ============================================================
echo.
call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
if not defined PY goto NOPY
set PYTHONIOENCODING=gbk:replace
"%PY%" tools\install_mod.py --yes
echo.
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
