# -*- coding: utf-8 -*-
"""给一键安装.bat 插入「09 生成 PC 音量条配置」这一步。

改动点：
  1. 版本号 1.4 -> 1.5
  2. 3 步 -> 4 步（新增 [4/4] 生成 PC 音量条配置）
  3. 结尾提示补上 PC 键位说明

为什么必须在安装流程里跑 09：音量条脚本读的是「生成好的配置模块」，
如果玩家装完不跑 09，模块还是仓库里的占位（return nil），
音量条就会从脚本内置的 45% 起算 —— 数字不准，看起来像坏了。
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BAT = os.path.join(ROOT, "一键安装.bat")

with open(BAT, "rb") as fh:
    raw = fh.read().decode("gbk")

# ⚠ 关键：bat 是 CRLF 换行，而下面的锚点字符串是多行字面量（LF）。
#   不先统一成 LF，所有多行 replace 都会静默匹配失败 —— 这是踩过的坑。
text = raw.replace("\r\n", "\n")

# ---- 1. 版本号 ----
text = text.replace("网易云电台 Mod v1.4 - 一键安装", "网易云电台 Mod v1.5 - 一键安装")

# ---- 2. 头部说明：3 步 -> 4 步 ----
text = text.replace(
    """echo   本脚本会自动完成下面 3 步（对应 04 / 01 / 02 三个文件）：
echo     [1/3] 装 Python 依赖     （= 04-安装Python依赖.bat）
echo     [2/3] 部署 Mod 到 VODKA  （= 01-安装Mod.bat）
echo     [3/3] 同步歌单 + 预生成歌词（= 02-同步歌单.bat，内含 05 的歌词功能）
echo.
echo   不会自动做的两件事：
echo     - 03-启动游戏+同步.bat  ：装完后请自行双击，用来启动游戏
echo     - 06-重抓指定歌词.bat   ：只有某首歌歌词不对/缺失时才需要双击""",
    """echo   本脚本会自动完成下面 4 步（对应 04 / 01 / 02 / 09 四个文件）：
echo     [1/4] 装 Python 依赖     （= 04-安装Python依赖.bat）
echo     [2/4] 部署 Mod 到 VODKA  （= 01-安装Mod.bat）
echo     [3/4] 同步歌单 + 预生成歌词（= 02-同步歌单.bat，内含 05 的歌词功能）
echo     [4/4] 生成 PC 音量条配置  （= 09-更新PC音量条配置.bat，读出 radio.ini 的音量/键位）
echo.
echo   不会自动做的两件事：
echo     - 03-启动游戏+同步.bat  ：装完后请自行双击，用来启动游戏
echo     - 06/07/08 系列        ：修歌词、换歌、找回旧歌，都在需要时才双击""")

# ---- 3. 各步骤编号 ----
text = text.replace(
    'echo [1/3] 安装 Python 依赖（requests / mutagen / cryptography / pillow）...',
    'echo [1/4] 安装 Python 依赖（requests / mutagen / cryptography / pillow）...')
text = text.replace(
    'echo [2/3] 部署 Mod 到 VODKA runner（自动探测路径）...',
    'echo [2/4] 部署 Mod 到 VODKA runner（自动探测路径）...')
text = text.replace(
    """echo [3/3] 同步网易云歌单到游戏电台（并自动预生成歌词）...""",
    """echo [3/4] 同步网易云歌单到游戏电台（并自动预生成歌词）...""")

# ---- 4. 在 sync_radio 成功之后插入第 4 步 ----
OLD_TAIL = '''"%PY%" tools\\sync_radio.py --pool %POOL%
if errorlevel 1 goto SYNCFAIL

echo.
echo ============================================================
echo  全部完成！可以进游戏了。'''

NEW_TAIL = '''"%PY%" tools\\sync_radio.py --pool %POOL%
if errorlevel 1 goto SYNCFAIL

rem ---------- 4. 生成 PC 音量条配置 ----------
rem 把 radio.ini 里的真实音量 / 键位读出来，生成 scripts\\lib\\radio_pc_config.luau。
rem 不跑这一步也能用，但音量条会从脚本内置的默认值起算，第一次显示的数字不准。
echo.
echo [4/4] 生成 PC 音量条配置（读 radio.ini 的真实音量/键位）...
set "PYTHONIOENCODING=gbk:replace"
"%PY%" tools\\gen_radio_pc_config.py
if errorlevel 1 (
  echo    [提醒] 这一步没成功，音量条仍可用但初始百分比可能不准。
  echo           稍后可以双击 09-更新PC音量条配置.bat 重试。
)

echo.
echo ============================================================
echo  全部完成！可以进游戏了。'''

if OLD_TAIL not in text:
    raise SystemExit("[错误] 没找到 sync_radio 结尾锚点，一键安装.bat 结构变了，请手工确认")

text = text.replace(OLD_TAIL, NEW_TAIL)

# ---- 5. 结尾提示补 PC 键位 ----
OLD_HINT = """echo   - 手柄：十字键上/下 = 音量加减（所有电台生效）
echo   - 手柄 Y = 开关右下角歌词（仅网易云电台有效）"""

NEW_HINT = """echo   - 手柄：十字键上/下 = 音量加减（所有电台生效）
echo   - 手柄 Y = 开关右下角歌词（仅网易云电台有效）
echo.
echo   键鼠（PC）玩家看这里 —— 键盘键位全都可用，不用手柄：
echo     =     音量加（屏幕上会出现音量条 + 百分比）
echo     -     音量减
echo     HOME  上一首      END   下一首
echo     PGUP  上一音源    PGDN  下一音源
echo     PAUSE 暂停/继续   INSERT 开关歌词
echo   这些键任何时候都能按，不需要先打开电台轮盘。
echo   （轮盘左下角那个控制面板显示的是手柄按键名，键鼠照着按是按不出来的）"""

if OLD_HINT not in text:
    raise SystemExit("[错误] 没找到结尾提示锚点，请手工确认")

text = text.replace(OLD_HINT, NEW_HINT)

data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("gbk")
with open(BAT, "wb") as fh:
    fh.write(data)
print("[bat] 一键安装.bat 已更新 (v1.5, 4 步, %d 字节 GBK+CRLF)" % len(data))
