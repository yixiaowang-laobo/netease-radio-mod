@echo off
chcp 936 >nul
cd /d "%~dp0"
title 网易云电台 Mod - 一键安装
echo ============================================================
echo   网易云电台 Mod v1.4 - 一键安装
echo ============================================================
echo.
echo   本脚本会自动完成下面 3 步（对应 04 / 01 / 02 三个文件）：
echo     [1/3] 装 Python 依赖     （= 04-安装Python依赖.bat）
echo     [2/3] 部署 Mod 到 VODKA  （= 01-安装Mod.bat）
echo     [3/3] 同步歌单 + 预生成歌词（= 02-同步歌单.bat，内含 05 的歌词功能）
echo.
echo   不会自动做的两件事：
echo     - 03-启动游戏+同步.bat  ：装完后请自行双击，用来启动游戏
echo     - 06-重抓指定歌词.bat   ：只有某首歌歌词不对/缺失时才需要双击
echo.
echo   路径不用你填：会自动从 VODKA 启动器配置里找 runner；
echo   找不到会扫描磁盘，再不行会提示你用 --target 手动指定。
echo ------------------------------------------------------------
echo.

rem ---------- 0. 找 Python（找不到就自动下载安装）----------
call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
if not defined PY goto NOPY
echo [环境] 使用 Python：
"%PY%" --version
echo.

rem ---------- 1. 依赖 ----------
echo [1/3] 安装 Python 依赖（requests / mutagen / cryptography / pillow）...
"%PY%" -m pip install --disable-pip-version-check -q requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
if errorlevel 1 (
  echo    腾讯云镜像失败，换清华源重试...
  "%PY%" -m pip install --disable-pip-version-check -q requests mutagen cryptography pillow -i https://pypi.tuna.tsinghua.edu.cn/simple/
)
"%PY%" -c "import requests, mutagen, cryptography, PIL" >nul 2>&1
if errorlevel 1 goto DEPFAIL
echo    依赖就绪。

rem ---------- 2. 安装 Mod ----------
echo.
echo [2/3] 部署 Mod 到 VODKA runner（自动探测路径）...
set PYTHONIOENCODING=gbk:replace
"%PY%" tools\install_mod.py --yes
if errorlevel 1 goto MODFAIL

rem ---------- 3. 同步歌单 ----------
echo.
echo [3/3] 同步网易云歌单到游戏电台（并自动预生成歌词）...
echo    说明：读取本机网易云音乐 PC 客户端的登录态（需已登录），
echo          把歌曲下载进游戏电台的 music 目录。
set "POOL="
set /p "POOL=    要多少首？直接回车=30 首，想装满就输入 100："
if not defined POOL set "POOL=30"
set PYTHONIOENCODING=gbk:replace
"%PY%" tools\sync_radio.py --pool %POOL%
if errorlevel 1 goto SYNCFAIL

echo.
echo ============================================================
echo  全部完成！可以进游戏了。
echo ============================================================
echo.
echo  下一步（重要）：双击 03-启动游戏+同步.bat 启动游戏
echo   （它会在后台补同步歌单 + 自动预生成歌词，再拉起 VODKA 启动器）
echo.
echo  进游戏后：
echo   - 上车 - 打开电台轮盘 - 选「网易云电台」
echo   - 手柄：十字键上/下 = 音量加减（所有电台生效）
echo   - 手柄 Y = 开关右下角歌词（仅网易云电台有效）
echo   - 首次打开电台会自动拨到「网易云电台」；切走再切回来从头播
echo.
echo  歌词说明：
echo   - 刚才同步歌单时已自动预生成，不用另外操作
echo   - 某首歌歌词不对或没有：双击 06-重抓指定歌词.bat，输入歌名重抓
echo   - 换歌之后：双击 02-同步歌单.bat（会自动重跑歌词）
echo.
echo  以后日常使用：只需双击 03-启动游戏+同步.bat
echo ============================================================
pause
exit /b 0

echo.
echo [错误] 没有找到 Python 3，自动下载安装也没成功。
echo.
echo  可能的原因：
echo   1) 网络不通，下不到官方安装包
echo   2) 电脑安全软件拦截了静默安装
echo.
echo  手动装法（两步）：
echo   1) 打开 https://www.python.org/downloads/windows/
echo   2) 下载 Windows installer (64-bit)，安装时务必勾选
echo      最下方的 "Add python.exe to PATH"
echo  装完重新双击本文件即可，脚本会自动找到它。
echo.
if not "%NOPY_OPEN%"=="0" start "" "https://www.python.org/downloads/windows/"
pause
exit /b 1

:DEPFAIL
echo.
echo [错误] Python 依赖安装失败（requests / mutagen / cryptography / pillow）。
echo  检查网络后重试，或手动运行：
echo  "%PY%" -m pip install requests mutagen cryptography pillow -i https://mirrors.cloud.tencent.com/pypi/simple/
pause
exit /b 1

:MODFAIL
echo.
echo [错误] Mod 部署失败：没找到 VODKA runner 目录（目录里要有 vodka.exe）。
echo.
echo  脚本已自动尝试过这些地方：
echo   1) 上次安装记录 tools\runner_paths.json
echo   2) VODKA 启动器配置 %%APPDATA%%\app.skuza.vodka\launcher-config.json
echo   3) 本压缩包所在目录及其父目录
echo   4) 所有本地磁盘浅层扫描（跳过系统目录）
echo.
echo  手动指定方法（把路径换成你自己的 VODKA 目录）：
echo    "%PY%" tools\install_mod.py --target "D:\你的VODKA目录" --yes
echo  然后重新双击本文件。
echo.
echo  提示：VODKA 目录就是里面有 vodka.exe 的那个文件夹，
echo        不是游戏本体目录（游戏本体里是 game_scarlett_master.exe）。
pause
exit /b 1

:SYNCFAIL
echo.
echo [提醒] 歌单同步没有成功（Mod 本身已经装好了）。
echo  最常见原因：本机网易云音乐 PC 客户端还没登录。
echo  处理：登录客户端后，双击 02-同步歌单.bat 再同步一次。
echo  详细提示见 tools\sync_radio.log 末尾。
pause
exit /b 1
