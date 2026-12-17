# -*- coding: utf-8 -*-
"""把 mod\\ 里的 VISE + GTA6 Custom Radio 装进 VODKA runner 目录。

路径无关：自动适配不同盘符/目录，不写死任何机器的路径。

用法（在包根目录）：
    python tools\\install_mod.py --yes                # 自动探测并装到所有 runner
    python tools\\install_mod.py --find               # 只看探测结果
    python tools\\install_mod.py --target "<目录>"     # 手动指定（可多次）
    python tools\\install_mod.py --search "<根目录>"   # 额外扫描某个根目录

探测顺序：安装记录 -> %APPDATA%\\app.skuza.vodka\\launcher-config.json 的 exe 路径
          -> 包附近/同级 -> 同级 runner -> 固定磁盘浅层扫描。
幂等：可重复运行；只覆盖 Mod 文件，不删已有歌曲。
"""
import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import discover  # noqa: E402

MOD_DIR = os.path.join(os.path.dirname(HERE), "mod")
VERSION = "1.5"

# 这些是「运行时由 tools\ 下的脚本预生成」的文件：仓库里只放占位（给校验器/打包用），
# 安装时不能拿占位覆盖 runner 里已经生成好的真数据。
#   netease_lyrics_library.luau  <- tools\lyrics_pregen.py（歌词库）
#   radio_pc_config.luau         <- tools\gen_radio_pc_config.py（音量条的音量/键位）
# ⚠ 新增生成文件必须同步加到这里，否则重装一次就把玩家已经配好的数据抹成占位了。
GENERATED_REL = {
    os.path.normcase(os.path.join("scripts", "lib", "netease_lyrics_library.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "radio_pc_config.luau")),
}


def _skip_generated(dirpath, names):
    rel = os.path.relpath(dirpath, MOD_DIR)
    skipped = set()
    for n in names:
        if os.path.normcase(os.path.join(rel, n)) in GENERATED_REL:
            skipped.add(n)
    return skipped


def install_to(d):
    for name in os.listdir(MOD_DIR):
        src = os.path.join(MOD_DIR, name)
        dst = os.path.join(d, name)
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_skip_generated)
        else:
            shutil.copy2(src, dst)
    os.makedirs(os.path.join(d, "plugins", "gta6-custom-radio", "music"), exist_ok=True)


def sync_config_paths(runners):
    """生成/更新 config.json：把探测到的 music 路径写进去（保留其它用户配置）。"""
    cfg_path = os.path.join(HERE, "config.json")
    example = os.path.join(HERE, "config.example.json")
    if not os.path.exists(cfg_path) and os.path.exists(example):
        shutil.copy2(example, cfg_path)
        print("[配置] 已从 config.example.json 生成 config.json（账号留空，运行时读取客户端登录态）")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        print("[配置] config.json 读取失败，跳过路径写入:", e)
        return

    gr = cfg.setdefault("game_radio", {})
    musics = [os.path.join(d, "plugins", "gta6-custom-radio", "music") for d in runners]

    primary = gr.get("music_dir") or ""
    if (not primary) or (not os.path.isdir(primary)):
        primary = musics[0] if musics else ""
    pk = discover.normkey(primary) if primary else ""

    extras = []
    for x in (gr.get("extra_music_dirs") or []):
        if x and os.path.isdir(x) and discover.normkey(x) != pk and x not in extras:
            extras.append(x)
    for m in musics:
        if discover.normkey(m) != pk and m not in extras:
            extras.append(m)

    gr["music_dir"] = primary
    gr["extra_music_dirs"] = extras
    gr["follow_launcher"] = True
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

    print("[配置] 已写入电台 music 路径：")
    print("   music_dir ->", gr.get("music_dir") or "(空)")
    for x in extras:
        print("   extra     ->", x)


def main():
    ap = argparse.ArgumentParser(description="安装网易云电台 Mod 到 VODKA runner")
    ap.add_argument("--yes", action="store_true", help="自动装到所有探测到的 runner，不询问")
    ap.add_argument("--target", action="append", default=[], help="手动指定 runner 目录（可多次）")
    ap.add_argument("--search", action="append", default=[], help="额外扫描根目录（可多次）")
    ap.add_argument("--find", action="store_true", help="只打印探测结果，不安装")
    args = ap.parse_args()

    print("=" * 62)
    print(" 网易云电台 Mod v%s - 安装器" % VERSION)
    print("=" * 62)
    if not os.path.isdir(MOD_DIR):
        print("[错误] 找不到 mod 目录:", MOD_DIR)
        return 1

    # 目标目录
    targets = []
    if args.target:
        for t in args.target:
            t = discover.norm(t)
            if not discover.is_runner(t):
                print("[错误] 不是 VODKA runner 目录（需含 vodka.exe）:", t)
                return 1
            if t not in targets:
                targets.append(t)
    else:
        targets = discover.find_runners(extra=args.search)

    if args.find:
        print("找到 %d 个 runner 目录：" % len(targets))
        for d in targets:
            print("   -", d)
        print("launcher:", discover.find_launcher(targets) or "(未找到)")
        print("launcher-config:", discover.launcher_cfg_path(),
              "存在" if os.path.exists(discover.launcher_cfg_path()) else "不存在")
        return 0

    if not targets:
        print("[错误] 没有自动找到 VODKA runner 目录。")
        print("  请确认游戏/启动器已安装，然后任选其一：")
        print('  1) 手动指定 runner 目录（含 vodka.exe / game_scarlett_master.exe 的那个目录）：')
        print('       python tools\\install_mod.py --target "E:\\你的VODKA目录"')
        print("  2) 或让脚本扫描某个根目录： python tools\\install_mod.py --search \"E:\\\"")
        return 1

    if len(targets) > 1 and not args.yes:
        print("找到 %d 个 runner 目录：" % len(targets))
        for d in targets:
            print("   -", d)
        try:
            s = input("全部安装？[Y/n] ").strip().lower()
        except EOFError:
            s = "y"
        if s == "n":
            return 1

    print("将安装到以下 %d 个 runner 目录：" % len(targets))
    for d in targets:
        print("   -", d)
    for d in targets:
        install_to(d)
        print("[完成]", d)

    sync_config_paths(targets)
    launcher = discover.find_launcher(targets)
    discover.save_record(targets, launcher)
    print("[记录] runner_paths.json 已写入（runners=%d，launcher=%s）" %
          (len(targets), launcher or "未找到"))

    print("\n" + "=" * 62)
    print("安装完成。下一步：把账号里的歌填进电台")
    print("  1. 确认本机网易云音乐 PC 客户端已登录")
    print("  2. 运行: python tools\\sync_radio.py")
    print("  3. 进游戏 → 上车 → 打开电台轮盘 → 选「网易云电台」")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
