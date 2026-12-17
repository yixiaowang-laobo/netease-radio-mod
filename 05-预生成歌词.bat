@echo off
chcp 936 >nul
cd /d "%~dp0tools"
echo ============================================================
echo  预生成网易云电台歌词（歌词图片 + 歌词库，一次性运行）
echo ============================================================
echo.
call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
if not defined PY goto NOPY
if not exist lyrics_pregen.py (
  echo [错误] 找不到 tools\lyrics_pregen.py，请确认压缩包解压完整。
  echo.
  pause
  exit /b 1
)
set PYTHONIOENCODING=gbk:replace
"%PY%" lyrics_pregen.py
echo.
echo 说明：同步歌单（02/03）时会自动跑一次；换过歌、或想重新拉歌词时再双击本文件即可。
echo 预生成完进游戏：电台为「网易云电台」时按手柄 Y 键 打开/关闭右下角歌词（粉字进度+下一句预览）。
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
