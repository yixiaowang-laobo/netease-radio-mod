@echo off
chcp 936 >nul
cd /d "%~dp0"
title 网易云电台 Mod
echo ============================================================
echo   网易云电台 Mod v1.6.0
echo ============================================================
echo.
echo   正在启动本地面板，浏览器会自动打开操作页面...
echo   （账号登录 / 歌单来源 / 歌曲池 / 歌词 / 工具 全在面板里）
echo.

call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
if not defined PY goto NOPY
set PYTHONIOENCODING=gbk:replace
set PYTHONUTF8=1

"%PY%" tools\panel.py
if errorlevel 1 goto PANELFAIL
exit /b 0

:NOPY
echo.
echo [错误] 没有找到 Python 3，自动下载安装也没成功。
echo   1) 检查网络后重新双击本文件，脚本会自动下载安装
echo   2) 或手动装：https://www.python.org/downloads/
echo      （安装时勾选 "Add python.exe to PATH"）
echo.
pause
exit /b 1

:PANELFAIL
echo.
echo [错误] 面板启动失败（详见上面的报错）。
echo   1) 关掉本窗口后重新双击本文件再试一次
echo   2) 还不行就把上面的报错截图反馈给作者
echo.
pause
exit /b 1
