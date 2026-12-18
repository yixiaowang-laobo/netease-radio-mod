@echo off
chcp 936 >nul
cd /d "%~dp0"
setlocal enabledelayedexpansion
set "PYTHONIOENCODING=gbk:replace"
title 更新歌单 - 网易云电台 Mod

echo ============================================================
echo   更新歌单：换一批新歌（默认从我喜欢的音乐里找）
echo ============================================================
echo.
echo  做法：先把歌曲池里最旧的 N 首移走，再从「我喜欢的音乐」里
echo        挑 N 首你池子里还没有的歌补进来。N = 当前歌曲池数量。
echo  移走的歌不会真删，都在 removed-music 目录里，可以再找回来。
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

rem ---------- 让使用者确认数量 ----------
echo ------------------------------------------------------------
echo  要换多少首？
echo   直接回车        = 取消（什么都不做）
echo   输入 a          = 换掉当前全部歌曲（= 池子里的数量）
echo   输入数字        = 只换最旧的这么多首（例如 30）
echo ------------------------------------------------------------
set "N="
set /p "N=请输入（回车=取消）: "
echo.

if "!N!"=="" (
  echo 已取消，什么都没改。
  echo.
  pause
  exit /b 0
)

if /i "!N!"=="a" (
  echo [执行] 换掉当前全部歌曲，从「我喜欢的音乐」补同样多的新歌...
  echo.
  "%PY%" tools\sync_radio.py --rotate --source fav --yes
  goto AFTER
)

echo !N!| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 (
  echo [错误] 只能输入 a 或数字，回车是取消。已取消，什么都没改。
  echo.
  pause
  exit /b 1
)
if !N! LEQ 0 (
  echo [错误] 数量必须大于 0。已取消，什么都没改。
  echo.
  pause
  exit /b 1
)
echo [执行] 换掉最旧的 !N! 首，从「我喜欢的音乐」补 !N! 首新歌...
echo.
"%PY%" tools\sync_radio.py --rotate !N! --source fav --yes

:AFTER

if errorlevel 1 (
  echo.
  echo [失败] 更新没成功，看上面最后几行报错。
  echo        常见原因：网易云客户端没登录 / 网络被挡 / 歌单里没有可选的新歌。
  echo.
  pause
  exit /b 1
)

echo.
echo ============================================================
echo  更新完成
echo ============================================================
echo  进游戏 -^> 上车 -^> 电台轮盘选「网易云电台」就能听到新的一批歌。
echo  歌词已自动重新生成，不用另外操作。
echo.
echo  想找回被换掉的旧歌：双击「08-找回换掉的歌.bat」
echo  想把歌变多（不是换歌）：双击「10-扩充歌单.bat」，例如 30 首变 100 首
echo  想改从哪里找歌：编辑 tools\config.json 的 game_radio.playlists
echo.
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
