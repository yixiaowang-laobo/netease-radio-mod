@echo off
chcp 65001 >nul
cd /d "%~dp0tools"
echo ============================================================
echo  启动网易云电台歌词服务（后台运行，无窗口）
echo ============================================================
echo.
python --version >nul 2>&1
if errorlevel 1 (
  echo [错误] 没有找到 Python。请先安装 Python 3.8+ 并勾选 Add to PATH。
  echo.
  pause
  exit /b 1
)
if not exist lyrics_daemon.py (
  echo [错误] 找不到 tools\lyrics_daemon.py，请确认压缩包解压完整。
  echo.
  pause
  exit /b 1
)
start "" pythonw lyrics_daemon.py
echo 歌词服务已在后台启动（重复运行不会多开）。
echo 游戏里电台为「网易云电台」时：按手柄 Y 键 打开/关闭 右下角歌词（已唱部分粉色高亮 + 下一句预览）。
echo 日志：tools\lyrics_daemon.log
timeout /t 3 >nul
