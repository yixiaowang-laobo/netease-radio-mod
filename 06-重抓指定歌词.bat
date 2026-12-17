@echo off
chcp 936 >nul
cd /d "%~dp0"
title 网易云电台 Mod - 重抓指定歌词
call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
call "%~dp0tools\ensure_deps.bat"
if errorlevel 1 (
  pause
  exit /b 1
)
if not defined PY goto NOPY
echo ============================================================
echo   强制重新抓取某首歌的歌词
echo ============================================================
echo.
echo   用途：某首歌歌词不对、歌词缺失、或换成了新版本时，
echo         用它把这首歌的旧缓存清掉，再重新去网易云搜一次。
echo.
echo   输入方式（任填其一即可，支持中文）：
echo     - 歌名，例如：Apologize
echo     - 歌手，例如：孙燕姿      （会重抓该歌手全部歌）
echo     - 歌名 + 歌手，例如：Apologize OneRepublic
echo     - 输入 *                  （重抓全部歌曲的歌词）
echo.
echo   直接回车 = 退出，不做任何改动。
echo ------------------------------------------------------------
set "KW="
set /p "KW=   请输入要重抓的歌名/歌手："
if not defined KW goto CANCEL
if /i "%KW%"=="*" goto ALL

echo.
echo [处理中] 正在清除匹配「%KW%」的歌词缓存并重新抓取...
echo.
set PYTHONIOENCODING=gbk:replace
"%PY%" tools\lyrics_pregen.py --refetch "%KW%"
chcp 936 >nul
if errorlevel 1 goto FAIL
goto DONE

:ALL
echo.
echo [警告] 你将重抓全部歌曲的歌词，100 首大约需要 25-60 秒。
echo.
set "OK="
set /p "OK=   确认请输入 Y 回车，其它键返回："
if /i not "%OK%"=="Y" goto CANCEL
echo.
echo [处理中] 正在清空全部歌词缓存并重新抓取...
echo.
set PYTHONIOENCODING=gbk:replace
"%PY%" tools\lyrics_pregen.py --refetch "*"
chcp 936 >nul
if errorlevel 1 goto FAIL
goto DONE

:DONE
echo.
echo ============================================================
echo  完成。进游戏后：电台切到「网易云电台」，按手柄 Y 开关歌词。
echo  若这首歌还是没歌词，说明网易云上搜不到（冷门歌/纯音乐/翻唱）。
echo ============================================================
echo.
pause
exit /b 0

:FAIL
echo.
echo [错误] 执行失败。常见原因：
echo   1) 没装 Python 3.8+（先双击 04-安装Python依赖.bat）
echo   2) 没装依赖 pillow / requests / mutagen / cryptography
echo   3) 网络连不上网易云
echo.
pause
exit /b 1

:NOPY
echo.
echo [错误] 没有找到 Python 3，自动下载安装也没成功。
echo   1) 检查网络后重新双击本文件，脚本会自动下载安装
echo   2) 或先双击 04-安装Python依赖.bat
echo   3) 或手动装：https://www.python.org/downloads/windows
echo      安装时务必勾选 "Add python.exe to PATH"
pause
exit /b 1

:CANCEL
echo.
echo 已取消，没有做任何改动。
timeout /t 2 >nul
exit /b 0
