@echo off
chcp 65001 >nul
cd /d "%~dp0tools"
echo ============================================================
echo  预生成网易云电台歌词（歌词图片 + 歌词库，一次性运行）
echo ============================================================
echo.
python --version >nul 2>&1
if errorlevel 1 (
  echo [错误] 没有找到 Python。请先安装 Python 3.8+ 并勾选 Add to PATH。
  echo.
  pause
  exit /b 1
)
if not exist lyrics_pregen.py (
  echo [错误] 找不到 tools\lyrics_pregen.py，请确认压缩包解压完整。
  echo.
  pause
  exit /b 1
)
python lyrics_pregen.py
echo.
echo 说明：同步歌单（02/03）时会自动跑一次；换过歌、或想重新拉歌词时再双击本文件即可。
echo 预生成完进游戏：电台为「网易云电台」时按手柄 Y 键 打开/关闭右下角歌词（粉字进度+下一句预览）。
timeout /t 3 >nul
