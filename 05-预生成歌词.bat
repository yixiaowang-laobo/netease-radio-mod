@echo off
chcp 936 >nul
cd /d "%~dp0tools"
echo ============================================================
echo  重抓歌词（按 music 文件夹里现有的歌，不需要登录）
echo ============================================================
echo.
echo 用法：玩家自己往 music 文件夹里拖了新歌，双击本文件即可。
echo       脚本会先识别这些新文件（补登记），再抓它们的歌词。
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
if not exist sync_radio.py (
  echo [错误] 找不到 tools\sync_radio.py，请确认压缩包解压完整。
  echo.
  pause
  exit /b 1
)
set PYTHONIOENCODING=gbk:replace
"%PY%" sync_radio.py --lyrics-only
if errorlevel 1 (
  echo.
  echo [提示] 没抓到全部歌词。常见原因：
  echo   1) 文件名/标签里没有歌手名，搜索不到 —— 改成「歌名 - 歌手.mp3」
  echo   2) 网络不通或网易云接口暂时不可用 —— 稍后再试
  echo   3) 歌曲太冷门，网易云没有歌词
)
echo.
echo 说明：双击 03-启动游戏+同步.bat 启动游戏时，本来就会自动跑一遍；
echo       只有「不想启动游戏、只想立刻更新歌词」时才需要双击本文件。
echo 进游戏：电台为「网易云电台」时按手柄 Y 键 打开/关闭右下角歌词。
echo.
pause
exit /b 0

:NOPY
echo.
echo [错误] 没有找到 Python 3，自动下载安装也没成功。
echo   1) 检查网络后重新双击本文件，脚本会自动下载安装
echo   2) 或手动装：https://www.python.org/downloads/windows
echo      安装时务必勾选 "Add python.exe to PATH"
pause
exit /b 1
