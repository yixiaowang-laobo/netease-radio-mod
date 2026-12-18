@echo off
chcp 936 >nul
cd /d "%~dp0"
set "PYTHONIOENCODING=gbk:replace"
title 找回换掉的歌 - 网易云电台 Mod

echo ============================================================
echo   找回换掉的歌
echo ============================================================
echo.
echo  「更新歌单」和「缩池」时移走的歌都没被真删，
echo  它们都在 runner 目录下的 removed-music 里，这里可以把它们搬回来。
echo.
echo  两种找回方式：
echo    1) 只找回最近一次换掉的那一批（推荐，不会把池子撑爆）
echo    2) 把所有历史换掉的歌全部找回（池子会变得很大）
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

rem ---------- 先看当前池子与 removed-music 占用 ----------
echo [当前状态]
"%PY%" tools\sync_radio.py --summary
echo.

echo ------------------------------------------------------------
set "CH="
set /p "CH=请选择 [1=最近一批 / 2=全部 / 直接回车取消]: "

if "%CH%"=="1" goto LATEST
if "%CH%"=="2" goto ALL
echo 已取消，什么都没做。
echo.
pause
exit /b 0

:LATEST
echo.
echo [执行] 正在找回最近一次换掉的那一批...
echo.
"%PY%" tools\sync_radio.py --restore-latest
goto DONE

:ALL
echo.
echo [警告] 这会把历史上所有换掉的歌都搬回来，歌曲池会明显变大。
echo        如果只想保持原来的数量，请改用更新歌单里的较小数字，不要用这个。
echo.
set "GO="
set /p "GO=确定要继续吗？(y/N): "
if /i not "%GO%"=="y" (
  echo 已取消。
  echo.
  pause
  exit /b 0
)
echo.
"%PY%" tools\sync_radio.py --restore
goto DONE

:DONE
if errorlevel 1 (
  echo.
  echo [失败] 找回没成功，看上面最后几行报错。
  echo.
  pause
  exit /b 1
)
echo.
echo ============================================================
echo  找回完成
echo ============================================================
echo  进游戏就能在「网易云电台」里听到找回的歌了，歌词已自动重新生成。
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
