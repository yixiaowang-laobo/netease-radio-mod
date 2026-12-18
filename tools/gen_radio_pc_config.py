# -*- coding: utf-8 -*-
"""从 radio.ini 读出真实音量/键位，生成 scripts/lib/radio_pc_config.luau。

为什么需要这一步（不是多此一举）：

  1. VISE 的 Luau 沙盒**没有文件读取 API** —— `vise` 顶层只有 storage / native /
     memory / input / ui / gameui 这些，没有 io / fs / read_file。所以
     mod/scripts/radio_pc.luau 自己**读不到** radio.ini。

  2. 音量条必须显示真实值。radio.ini 是权威来源 —— 它是**游戏启动时**插件读的那个值。
     ⚠ 但注意：插件**不会**把游戏内调过的音量写回 ini（2026-12-17 实测纠正：
       一次 35 分钟会话里音量 85→45，vise.log 有完整记录，而 radio.ini 的 mtime
       始终没变、volume 仍是 90）。也就是 ini 里的值 = 「每次启动的默认音量」，
       游戏内调整只存在内存、退出即丢。
     所以模块里给的是启动基准值；条会从这个值开始跟着按键走，两边 step 一致就不会错位。
     （以前这里写「插件实时写回 ini，实测 50→45」是错的，已改正。）

  3. 为什么不用 vise.storage 存：storage 是「用户上次在游戏里调到的位置」，
     和 radio.ini 会出现分歧（ini 已改、storage 还是旧值）。拿 ini 当基准更可预测：
     重开游戏后实际音量就回到 ini 的值，条和听感天然对齐。

做法：Python 侧读 ini → 写成一个 Luau 模块 → 脚本 require 它。
和 tools/lyrics_pregen.py 生成 netease_lyrics_library.luau 是同一套模式，
install_mod.py 的 GENERATED_REL 白名单会保护生成文件不被仓库里的占位覆盖。

用法：
    python tools\\gen_radio_pc_config.py            # 自动探测所有 runner
    python tools\\gen_radio_pc_config.py --find     # 只看会写到哪
    python tools\\gen_radio_pc_config.py --target "<runner 目录>"
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import discover  # noqa: E402

# 生成物相对 runner 的路径
OUT_REL = os.path.join("scripts", "lib", "radio_pc_config.luau")

# radio.ini 里我们要读的键（全部小写，ini 键名本身是小写）
WANT_INT = ("volume", "game_radio_volume", "volume_step",
            "vol_bar_seconds", "vol_bar_height")
WANT_STR = ("key_vol_up", "key_vol_down", "key_next_track", "key_prev_track",
            "key_next_source", "key_prev_source", "key_pause", "bar_color")

# radio.ini 不在时的兜底默认值（和插件出厂默认一致）
FALLBACK = {
    "volume": 45,
    "game_radio_volume": 100,
    "volume_step": 5,
    "vol_bar_seconds": 2,
    "vol_bar_height": 0.085,
    "key_vol_up": "=",
    "key_vol_down": "-",
    "key_next_track": "END",
    "key_prev_track": "HOME",
    "key_next_source": "PGDN",
    "key_prev_source": "PGUP",
    "key_pause": "PAUSE",
    "bar_color": "FD8AB4",
}


def parse_ini(path):
    """读出 `key=value`，跳过注释和空行。返回 {小写键: 值字符串}。"""
    out = {}
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line[0] in ";#":
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip().lower()] = v.strip()
    return out


def as_int(d, key, default):
    try:
        return int(str(d.get(key, default)).strip())
    except (TypeError, ValueError):
        return int(default)


def as_float(d, key, default):
    try:
        return float(str(d.get(key, default)).strip())
    except (TypeError, ValueError):
        return float(default)


def lua_str(s):
    """转成安全的 Luau 字符串字面量（键名里可能出现 = - [ ] 这些，但不会有引号）。"""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def hex_rgb(s):
    """'FD8AB4' -> (0.988, 0.541, 0.706)；带 8 位 AA 的也接受（丢掉 alpha）。"""
    s = (s or "FD8AB4").strip().lstrip("#")
    if len(s) < 6:
        s = "FD8AB4"
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
    except ValueError:
        r, g, b = 0.988, 0.541, 0.706
    return r, g, b


def build_luau(ini):
    custom = as_int(ini, "volume", FALLBACK["volume"])
    game = as_int(ini, "game_radio_volume", FALLBACK["game_radio_volume"])
    step = as_int(ini, "volume_step", FALLBACK["volume_step"])
    secs = as_float(ini, "vol_bar_seconds", FALLBACK["vol_bar_seconds"])
    bh = as_float(ini, "vol_bar_height", FALLBACK["vol_bar_height"])
    r, g, b = hex_rgb(ini.get("bar_color", FALLBACK["bar_color"]))

    # 夹到插件文档给的范围，别让 ini 里写错的数字把条画到屏幕外
    step = max(1, min(10, step))
    secs = max(0.0, min(10.0, secs))
    bh = max(0.01, min(0.5, bh))
    custom = max(0, min(100, custom))
    game = max(0, min(100, game))

    lines = []
    lines.append("-- 本文件由 tools/gen_radio_pc_config.py 从 radio.ini 生成，不要手改。")
    lines.append("-- 这里的数字是「游戏启动时的默认音量」（radio.ini 的值）；")
    lines.append("-- 插件不会把游戏内调过的音量写回 ini，所以它不代表你上次玩到多少。")
    lines.append("-- 改了 radio.ini 的音量/键位后，在面板「工具 → 更新 PC 音量条配置」点一下即可刷新。")
    lines.append("return {")
    lines.append("    -- 网易云电台自己的音量（0-100），取自 radio.ini 的 volume")
    lines.append("    custom_volume = %d," % custom)
    lines.append("    -- 游戏原生电台的音量（0-100）：当前电台不是网易云时，轮盘调的是它")
    lines.append("    game_volume = %d," % game)
    lines.append("    -- 每按一下走几个百分点（radio.ini 的 volume_step）")
    lines.append("    step = %d," % step)
    lines.append("    -- 音量条停留时长（秒）和高度（屏幕高度占比），跟手柄版一致")
    lines.append("    bar_seconds = %.4f," % secs)
    lines.append("    bar_height = %.4f," % bh)
    lines.append("    -- 条的颜色，取自 radio.ini 的 bar_color（和轮盘歌曲进度条同色）")
    lines.append("    color = { %.4f, %.4f, %.4f }," % (r, g, b))
    lines.append("    -- 键盘键位：和插件 radio.ini 的 key_* 完全一致，改 ini 后重跑本工具即可同步")
    lines.append("    keys = {")
    for k in ("key_vol_up", "key_vol_down", "key_next_track", "key_prev_track",
              "key_next_source", "key_prev_source", "key_pause"):
        v = ini.get(k, FALLBACK.get(k, ""))
        lines.append("        %s = %s," % (k.replace("key_", ""), lua_str(v)))
    lines.append("    },")
    lines.append("}")
    return "\n".join(lines) + "\n"


# 仓库里的占位版（跟 netease_lyrics_library.luau 一样，只给校验器/打包用）
PLACEHOLDER = """-- 占位模块：真实的配置由 tools/gen_radio_pc_config.py 从 radio.ini 生成到
-- <runner>\\scripts\\lib\\radio_pc_config.luau（安装时不会用本占位文件覆盖已生成的配置）。
-- 如果这里是空的，radio_pc.luau 会退回它自带的默认值，功能不受影响，只是音量百分比可能不准。
return nil
"""


def main():
    ap = argparse.ArgumentParser(description="从 radio.ini 生成 PC 音量条配置模块")
    ap.add_argument("--yes", action="store_true", help="装到所有探测到的 runner，不询问")
    ap.add_argument("--target", action="append", default=[], help="手动指定 runner 目录（可多次）")
    ap.add_argument("--search", action="append", default=[], help="额外扫描根目录（可多次）")
    ap.add_argument("--find", action="store_true", help="只打印探测结果")
    ap.add_argument("--placeholder", action="store_true",
                    help="只把占位文件写进仓库 mod/scripts/lib/（发版/首次录入时用）")
    args = ap.parse_args()

    repo_mod_lib = os.path.join(os.path.dirname(HERE), "mod", "scripts", "lib")

    if args.placeholder:
        os.makedirs(repo_mod_lib, exist_ok=True)
        dst = os.path.join(repo_mod_lib, "radio_pc_config.luau")
        with open(dst, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(PLACEHOLDER)
        print("[占位] 已写入", dst)
        return 0

    if args.target:
        targets = [discover.norm(t) for t in args.target]
    else:
        targets = discover.find_runners(extra=args.search)

    if not targets:
        print("[错误] 没找到 VODKA runner 目录，用 --target 手工指定。")
        return 1

    if args.find:
        for d in targets:
            ini = os.path.join(d, "plugins", "gta6-custom-radio", "radio.ini")
            print("runner:", d)
            print("   radio.ini:", ini, "(存在)" if os.path.exists(ini) else "(不存在，将用默认值)")
            print("   输出:", os.path.join(d, OUT_REL))
        return 0

    written = 0
    skipped = 0
    for d in targets:
        ini_path = os.path.join(d, "plugins", "gta6-custom-radio", "radio.ini")
        if os.path.exists(ini_path):
            ini = parse_ini(ini_path)
            src = "radio.ini"
        else:
            ini = dict(FALLBACK)
            src = "内置默认值（没找到 radio.ini）"

        text = build_luau(ini)
        out_path = os.path.join(d, OUT_REL)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        old_text = None
        if os.path.isfile(out_path):
            try:
                with open(out_path, "r", encoding="utf-8", errors="replace") as fh:
                    old_text = fh.read()
            except Exception:
                old_text = None
        if old_text == text:
            print("[跳过] %s 已是最新（radio.ini 没改过）" % out_path)
            skipped += 1
            continue
        with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        written += 1
        print("[生成] %s  <-  %s" % (out_path, src))
        print("       音量: 网易云 %d%% / 游戏电台 %d%% / 步进 %d"
              % (as_int(ini, "volume", 45), as_int(ini, "game_radio_volume", 100),
                 as_int(ini, "volume_step", 5)))
        print("       键位: %s %s | %s %s | %s %s | %s"
              % (ini.get("key_vol_up", "="), ini.get("key_vol_down", "-"),
                 ini.get("key_prev_track", "HOME"), ini.get("key_next_track", "END"),
                 ini.get("key_prev_source", "PGUP"), ini.get("key_next_source", "PGDN"),
                 ini.get("key_pause", "PAUSE")))

    # 顺手把占位写进仓库（保持和 runner 里的生成物同结构，打包时不会缺文件）
    os.makedirs(repo_mod_lib, exist_ok=True)
    with open(os.path.join(repo_mod_lib, "radio_pc_config.luau"), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write(PLACEHOLDER)

    if skipped and not written:
        print("\n完成：%d 个 runner 都已是最新，无需重新生成" % skipped)
    elif skipped:
        print("\n完成：生成 %d 个 runner，跳过 %d 个（已是最新）" % (written, skipped))
    else:
        print("\n完成：%d 个 runner" % written)
    return 0


if __name__ == "__main__":
    sys.exit(main())
