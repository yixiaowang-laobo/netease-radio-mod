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
from nr import upgrade  # noqa: E402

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


# copytree 的 ignore 回调只拿得到源侧信息，看不到目标目录。
# 用一个模块级变量把「本次安装的目标根」传进去，_skip_generated 才能判断
# 目标里到底有没有这个文件。（单线程同步执行，不会有并发问题。）
_CURRENT_DST = [None]


def _skip_generated(dirpath, names):
    """决定 copytree 时跳过哪些文件 —— 只跳过「目标已存在」的生成文件。

    语义修正（2026-12-17）：
      旧逻辑是「凡是 GENERATED_REL 里的文件名，一律跳过」。
      本意是对的（别拿空占位盖掉玩家已生成的真数据），但漏了一种情况：
      **目标里根本没有这个文件时也跳过** —— 那就永远不会被创建。

      实测后果：v1.3 的包里没有 scripts\\lib\\netease_lyrics_library.luau，
      从 v1.3 升级上来时该文件被跳过且原本不存在，玩家升级后
      「有歌、有声音、但没歌词」，而且重装多少次都不会自己好。

      正确语义：**目标已存在才跳过**（保护真数据）；
      目标不存在就照常复制占位（让引擎有东西可加载，之后跑 05 填真内容）。
    """
    rel = os.path.relpath(dirpath, MOD_DIR)
    dst_root = _CURRENT_DST[0]
    skipped = set()
    for n in names:
        if os.path.normcase(os.path.join(rel, n)) not in GENERATED_REL:
            continue
        # 只有目标侧确实存在时才保护它
        if dst_root and os.path.exists(os.path.join(dst_root, rel, n)):
            skipped.add(n)
    return skipped


def install_to(d):
    """把 mod\\ 部署到 runner 目录 d。幂等，只增不删。"""
    _CURRENT_DST[0] = d
    try:
        for name in os.listdir(MOD_DIR):
            src = os.path.join(MOD_DIR, name)
            dst = os.path.join(d, name)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_skip_generated)
            else:
                shutil.copy2(src, dst)
    finally:
        _CURRENT_DST[0] = None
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

    backups = {}       # runner -> 备份目录
    migrations = []    # (runner, 来源版本, 执行说明)
    todos = []         # 需要玩家手动做的事

    for d in targets:
        from_ver, src_kind = upgrade.installed_version(d)

        # --- 升级前：报告版本变化 + 备份玩家配置 ---
        if from_ver:
            kind_txt = "（版本记录）" if src_kind == "state" else "（按文件特征反推）"
            print("\n[升级] %s" % d)
            print("   已装版本：v%s %s -> 将装 v%s" % (from_ver, kind_txt, VERSION))
            bdir = upgrade.backup_user_files(d)
            if bdir:
                backups[d] = bdir
                print("   已备份你的配置到：%s" % os.path.relpath(bdir, d))
        else:
            print("\n[全新] %s" % d)

        install_to(d)
        print("[完成] 已部署 Mod 文件")

        # --- 升级后：执行迁移 ---
        if from_ver:
            done, todo = upgrade.run_migration(d, from_ver, VERSION, MOD_DIR)
            for note in done:
                print("[迁移] " + note)
            if done or todo:
                migrations.append((d, from_ver, done))
            for t in todo:
                todos.append((d, t))

        # --- 记录版本（写进 runner 目录，跟着游戏走）---
        ok = upgrade.write_state(d, VERSION)
        if not ok:
            print("[提示] 版本记录写入失败（不影响使用）")

    sync_config_paths(targets)
    launcher = discover.find_launcher(targets)
    discover.save_record(targets, launcher)
    print("[记录] runner_paths.json 已写入（runners=%d，launcher=%s）" %
          (len(targets), launcher or "未找到"))

    # ---- 备份 / 残留 / 待办 汇总（有才显示，没有就安静）----
    if backups:
        print("\n" + "-" * 62)
        print("[备份] 覆盖前的旧配置已存好，需要可以自己拷回去：")
        for d, bdir in backups.items():
            print("   %s" % os.path.relpath(bdir, d))
        print("   （radio.ini / vise.ini 这类你在游戏里调过的设置会被新包默认值覆盖，")
        print("     想保留就把备份覆盖回原位）")

    leftovers = []
    for d in targets:
        leftovers.extend((d, rel, n) for rel, n in upgrade.find_leftovers(d, MOD_DIR))
    if leftovers:
        print("\n" + "-" * 62)
        print("[提示] 旧版留下了一些开发用目录，不影响使用，想清理可以删：")
        for d, rel, n in leftovers:
            print("   %s  (%d 个文件)" % (rel, n))
        print("   这些是 VISE 的示例/文档/开发工具，游戏不会加载它们。")

    if todos:
        print("\n" + "-" * 62)
        print("[要做] 还需要你手动做一步：")
        for d, t in todos:
            print("   %s" % t)

    print("\n" + "=" * 62)
    print("安装完成。下一步：把账号里的歌填进电台")
    print("  1. 确认本机网易云音乐 PC 客户端已登录")
    print("  2. 运行: python tools\\sync_radio.py")
    print("  3. 进游戏 → 上车 → 打开电台轮盘 → 选「网易云电台」")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
