@echo off
chcp 936 >nul
cd /d "%~dp0"
setlocal enabledelayedexpansion
set "PYTHONIOENCODING=gbk:replace"
title 扩充歌单 - 网易云电台 Mod

echo ============================================================
echo   扩充歌单：把歌曲池加大（例如 30 首 -^> 100 首）
echo ============================================================
echo.
echo  说明：扩充 = 在现在的基础上「加」歌，不是换。
echo        已经有的歌一首都不动，只是再下更多首补进来。
echo.
echo  和「07-更新歌单」的区别：
echo    07 是换血：退掉 N 首旧歌、补 N 首新歌，总数不变
echo    10 是扩容：总数变大，旧歌保留
echo.

call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
call "%~dp0tools\ensure_deps.bat"
if errorlevel 1 (
  pause
  exit /b 1
)
if not defined PY goto NOPY

if not exist "tools\sync_radio.py" (
  echo [错误] 找不到 tools\sync_radio.py，请确认压缩包已完整解压。
  echo.
  pause
  exit /b 1
)

rem ---------- 显示当前池子状态 ----------
echo [当前状态]
"%PY%" tools\sync_radio.py --summary
echo.

rem ---------- 问要扩到多少 ----------
echo ------------------------------------------------------------
echo  要扩充到多少首？（填「总数」，不是「再加几首」）
echo    直接回车   = 取消（什么都不做）
echo    输入数字   = 目标总数，例如 100（当前 30 就改成 100）
echo    输入 a     = 扩到 100 首（常用）
echo ------------------------------------------------------------
set "N="
set /p "N=请输入目标总数（回车=取消）: "
echo.

if "!N!"=="" (
  echo 已取消，什么都没改。
  echo.
  pause
  exit /b 0
)

if /i "!N!"=="a" set "N=100"

echo !N!| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 (
  echo [错误] 只能输入数字（或 a、或直接回车取消）。
  echo        比如：100   表示扩到 100 首
  echo.
  pause
  exit /b 1
)

if !N! LEQ 0 (
  echo [错误] 数量必须大于 0。
  echo.
  pause
  exit /b 1
)

echo [执行] 扩充到 !N! 首，保留现有歌曲，把差的补进来...
echo.
"%PY%" tools\sync_radio.py --pool !N!
if errorlevel 1 (
  echo.
  echo [失败] 扩充没成功，看上面最后几行报错。
  echo        常见原因：网易云客户端没登录 / 网络被挡 / 歌单里新歌不够。
  echo.
  pause
  exit /b 1
)

echo.
echo ============================================================
echo  扩充完成
echo ============================================================
echo  进游戏 -^> 上车 -^> 电台轮盘选「网易云电台」就能听到更多的歌了。
echo  歌词已自动重新生成，不用另外操作。
echo.
echo  想换一批新歌：双击「07-更新歌单.bat」
echo  想找回换掉的旧歌：双击「08-找回换掉的歌.bat」
pause
exit /b 0

:NOPY
echo.
echo [错误] 没有找到 Python 3，自动下载安装也没成功。
echo   1) 检查网络后，重新双击本文件，脚本会自动下载安装
echo   2) 或手动装：https://www.python.org/downloads/windows/
echo      安装时务必勾选 "Add python.exe to PATH"
pause
exit /b 1
