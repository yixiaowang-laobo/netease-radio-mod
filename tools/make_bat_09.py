# -*- coding: utf-8 -*-
"""生成 09-更新PC音量条配置.bat（GBK + CRLF + chcp 936）。

为什么要单独一个 bat：radio_pc.luau 里的音量条要显示真实音量，但 VISE 的 Luau
沙盒没有文件读取 API，读不到 radio.ini。所以靠 tools/gen_radio_pc_config.py
把 ini 里的事实读出来、写成 scripts/lib/radio_pc_config.luau 给它 require。
玩家改过 radio.ini 里的音量 / 键位之后跑一次这个 bat 就同步了。
⚠ 插件**不会**把游戏里调过的音量写回 radio.ini（2026-12-17 实测），
  所以游戏内调的音量不需要重跑本 bat。
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "09-更新PC音量条配置.bat")

CONTENT = r"""@echo off
chcp 936 >nul
cd /d "%~dp0"
set "PYTHONIOENCODING=gbk:replace"
title 更新PC音量条配置 - 网易云电台 Mod

echo ============================================================
echo  更新 PC 音量条配置
echo ============================================================
echo.
echo  这个工具把 radio.ini 里的真实音量 / 键位读出来，
echo  生成 scripts\lib\radio_pc_config.luau 给音量条脚本用。
echo.
echo  什么时候需要跑：
echo    - 第一次安装之后（一定要跑一次，否则音量条从 45%% 起算）
echo    - 改过 radio.ini 的 volume（每次启动的默认音量）之后
echo      （在游戏里按 = / - 调的只是本次运行；插件不会写回 radio.ini，不用为它重跑）
echo    - 改过 radio.ini 里的 key_vol_up / key_vol_down 等键位之后
echo    - 换成新的电脑 / 新的 runner 目录之后
echo.
echo  不跑也能用：音量条会从内置默认值起算，按几下就和真实值对齐，
echo  只是第一次显示的数字可能不准（本条只影响显示，不影响实际音量）。
echo.

call "%~dp0tools\find_python.bat" /auto
if errorlevel 1 goto NOPY
set "PY=%PYEXE%"
if not defined PY goto NOPY

if not exist "tools\gen_radio_pc_config.py" (
  echo [错误] 找不到 tools\gen_radio_pc_config.py，请确认压缩包完整。
  echo.
  pause
  exit /b 1
)

echo ------------------------------------------------------------
echo [探测] 正在寻找 VODKA runner 目录...
echo.
"%PY%" tools\gen_radio_pc_config.py
if errorlevel 1 goto FAIL

echo.
echo ============================================================
echo  完成
echo ============================================================
echo  重启游戏（或重新载入脚本）后，进车里按 = / - 就能看到音量条了。
echo.
echo  键位对照（都来自 radio.ini，改 ini 后重跑本工具即可同步）：
echo    =        音量加
echo    -        音量减
echo    HOME     上一首
echo    END      下一首
echo    PGUP     上一音源
echo    PGDN     下一音源
echo    PAUSE    暂停 / 继续
echo.
echo  注意：这些键的动作是插件自己执行的，本工具和音量条脚本都不重复执行，
echo        所以不会出现「按一下走两档」。
echo.
pause
exit /b 0

:FAIL
echo.
echo [失败] 生成没有成功，请把上面的报错发出来。
echo.
pause
exit /b 1

:NOPY
echo.
echo [错误] 没找到 Python 3（自动下载安装也没成功）。
echo   1) 先双击根目录的「04-安装Python依赖.bat」自动下载安装
echo   2) 或手动装：https://www.python.org/downloads/windows/
echo      安装时务必勾选 "Add python.exe to PATH"
echo.
pause
exit /b 1
"""

data = CONTENT.replace("\r\n", "\n").replace("\n", "\r\n")
raw = data.encode("gbk")   # 有无法编码的字符会直接抛错，逼我们改文案而不是变成问号
with open(OUT, "wb") as fh:
    fh.write(raw)
print("[bat] 已写入 %s (%d 字节, GBK+CRLF)" % (OUT, len(raw)))
