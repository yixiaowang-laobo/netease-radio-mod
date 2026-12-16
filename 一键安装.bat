@echo off
chcp 936 >nul
cd /d "%~dp0"
title 网易云电台 Mod - 一键安装
echo ============================================================
echo   网易云电台 Mod v1.4 - 一键安装（不需要 AI，双击即可）
echo ============================================================
echo.

rem ---------- 0. 找 Python ----------
set "PY="
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 set "PY=py"
)
if not defined PY goto NOPY
%PY% --version >nul 2>&1
if errorlevel 1 goto NOPY
echo [环境] 使用 Python：
%PY% --version

rem ---------- 1. 依赖 ----------
echo.
echo [1/3] 安装 Python 依赖（requests / mutagen / cryptography / pillow）...
%PY% -m pip install --disable-pip-version-check -q requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
if errorlevel 1 (
  echo    腾讯云镜像失败，换清华源重试...
  %PY% -m pip install --disable-pip-version-check -q requests mutagen cryptography pillow -i https://pypi.tuna.tsinghua.edu.cn/simple/
)
%PY% -c "import requests, mutagen, cryptography, PIL" >nul 2>&1
if errorlevel 1 goto DEPFAIL
echo    依赖就绪。

rem ---------- 2. 安装 Mod ----------
echo.
echo [2/3] 安装 Mod 到 VODKA runner（自动探测，路径不同也能装）...
%PY% tools\install_mod.py --yes
if errorlevel 1 goto MODFAIL

rem ---------- 3. 同步歌单 ----------
echo.
echo [3/3] 同步网易云歌单到游戏电台...
echo    说明：读取本机网易云音乐 PC 客户端的登录态（需已登录），把歌曲下载进游戏电台的 music 目录。
set "POOL="
set /p "POOL=    要多少首？直接回车=30 首，想装满就输入 100："
if not defined POOL set "POOL=30"
%PY% tools\sync_radio.py --pool %POOL%
if errorlevel 1 goto SYNCFAIL

echo.
echo ============================================================
echo  全部完成！
echo   - 进游戏：双击 03-启动游戏+同步.bat，或自己打开 VODKA 启动器
echo   - 游戏里：上车 - 电台轮盘 - 选「网易云电台」
echo   - 手柄：X/B=下一首   十字键上=音量加   十字键下=音量减   Y=歌词开关（仅网易云电台，控制面板有「显示歌词」提示）
echo   - 歌词：同步歌单时已自动预生成；游戏里按 Y 打开/关闭右下角歌词（粉字进度+下一句预览；首次打开/切回网易云电台都从头播；快进快退已禁用）；换歌后可双击 05-预生成歌词.bat 重新生成
echo   - 以后补歌/换歌：双击 02-同步歌单.bat
echo ============================================================
pause
exit /b 0

:NOPY
echo.
echo [错误] 没有找到 Python 3（需要 3.8 或更高版本）。
echo  1) 即将打开官网下载页 https://www.python.org/downloads/
echo  2) 安装时务必勾选最下方的 "Add python.exe to PATH"
echo  3) 装完重新双击本文件即可。
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:DEPFAIL
echo.
echo [错误] Python 依赖安装失败（requests / mutagen / cryptography / pillow）。
echo  检查网络后重试，或手动运行：
echo  python -m pip install requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
pause
exit /b 1

:MODFAIL
echo.
echo [错误] Mod 安装失败。常见原因：没找到 VODKA runner（目录里要有 vodka.exe）。
echo  手动指定的方法，例如：
echo  python tools\install_mod.py --target "D:\你的VODKA目录" --yes
echo  然后重新双击本文件。
pause
exit /b 1

:SYNCFAIL
echo.
echo [提醒] 歌单同步没有成功（Mod 本身已装好）。
echo  最常见：本机网易云音乐 PC 客户端还没登录 - 登录后双击 02-同步歌单.bat 再同步一次。
echo  详细提示见 tools\sync_radio.log 末尾。
pause
exit /b 1
