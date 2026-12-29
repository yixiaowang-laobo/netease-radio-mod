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
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import discover  # noqa: E402
from nr import layout  # noqa: E402
from nr import prefs  # noqa: E402
from nr import upgrade  # noqa: E402
from nr.humanerr import human_err  # noqa: E402

MOD_DIR = os.path.join(os.path.dirname(HERE), "mod")
VERSION = "2.5.5"

# 这些是「运行时由 tools\ 下的脚本预生成」的文件：仓库里只放占位（给校验器/打包用），
# 安装时不能拿占位覆盖 runner 里已经生成好的真数据。
#   netease_lyrics_library.luau  <- tools\lyrics_pregen.py（歌词库）
#   radio_pc_config.luau         <- tools\gen_radio_pc_config.py（音量条的音量/键位）
#   netease_playlist.luau        <- tools\sync_radio.py（游戏内歌单页的歌曲池数据）
# ⚠ 新增生成文件必须同步加到这里，否则重装一次就把玩家已经配好的数据抹成占位了。
GENERATED_REL = {
    os.path.normcase(os.path.join("scripts", "lib", "netease_lyrics_library.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "netease_lyrics_index.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "radio_pc_config.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "netease_playlist.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "netease_cjk_font.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "netease_cjk_atlas.png")),
    os.path.normcase(os.path.join("scripts", "lib", "netease_next_png.luau")),
    os.path.normcase(os.path.join("scripts", "lib", "netease_now_png.luau")),
}

# 歌词库分片：scripts/lib/netease_lyrics_sNN.luau（lyrics_pregen.py 按需生成，仓库里没有占位）
_GEN_SHARD_RE = re.compile(r"^netease_lyrics_s\d+\.luau$")


def _is_generated_rel(rel):
    rel = os.path.normcase(rel)
    if rel in GENERATED_REL:
        return True
    d, base = os.path.split(rel)
    return d == os.path.normcase(os.path.join("scripts", "lib")) and bool(_GEN_SHARD_RE.match(base))

# 玩家自己装过别的 VISE / 整合包时，runner\plugins\ 里可能留着这些「启用态」的插件。
# 本包按 VISE 0.5.2 调校，且把 menu / mnk / console 都放成 .off（原因见 docs/踩坑记录.md）：
# 旧版插件配 0.5.2 core 轻则菜单重复 / 暂停菜单「设置」串页，重则加载报错。
# 安装前统一改名为 <名字>.<时间戳>.off —— 只改名不删除，原文件留着可回滚；
# 用带时间戳的名字是为了不和包里的 vise-menu.asi.off 撞名被覆盖。
CONFLICT_PLUGINS = (
    "vise-menu.asi",
    "vise-mnk.asi",
    "vise-console.asi",
    "hello.asi",
)

# 本包自己会部署的 .asi（装完后 plugins\ 里除此之外的 .asi 都是玩家/别家的插件，只提示不动）
KNOWN_PLUGINS = {
    "gta6-custom-radio.asi",
    "vise-luau.asi",
    "vise-vfs.asi",
}


def has_existing_vise(runner):
    """runner 里是否已经有一套 VISE（不管是不是本 Mod 的旧安装）。"""
    return any(os.path.exists(os.path.join(runner, x))
               for x in ("vise.ini", "vise_core.dll", "vise-bundle.json"))


def read_bundle_version(runner):
    """读 runner\vise-bundle.json 里的 VISE 版本号（读不到返回空串）。"""
    try:
        with open(os.path.join(runner, "vise-bundle.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
        return str(d.get("version") or "").strip()
    except Exception:
        return ""


def disable_conflict_plugins(runner):
    """把旧 VISE 里启用态的冲突插件改名 .off（保留原文件）。返回 [(原名, 新名)]。"""
    notes = []
    pdir = os.path.join(runner, "plugins")
    if not os.path.isdir(pdir):
        return notes
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for name in CONFLICT_PLUGINS:
        src = os.path.join(pdir, name)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(pdir, "%s.%s.off" % (name, stamp))
        try:
            os.replace(src, dst)
            notes.append((name, os.path.basename(dst)))
        except Exception as e:
            notes.append((name, "改名失败：%s" % human_err(e)))
    return notes


def other_plugins(runner):
    """装完后 plugins 目录里不是本包自带的 .asi（玩家自己的/别的整合包的）。"""
    pdir = os.path.join(runner, "plugins")
    out = []
    try:
        for n in sorted(os.listdir(pdir)):
            low = n.lower()
            if low.endswith(".asi") and low not in KNOWN_PLUGINS and os.path.isfile(os.path.join(pdir, n)):
                out.append(n)
    except Exception:
        pass
    return out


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
        if not _is_generated_rel(os.path.join(rel, n)):
            continue
        # 只有目标侧确实存在时才保护它
        if dst_root and os.path.exists(os.path.join(dst_root, rel, n)):
            skipped.add(n)
    return skipped


def _ignore_for_install(dirpath, names):
    """copytree 的 ignore 回调：开发侧目录（layout.MOD_DEV_DIRS）+ 已存在的生成文件。"""
    skip = set(layout.mod_ignore(dirpath, MOD_DIR, names))
    skip |= set(_skip_generated(dirpath, names))
    return skip


def _same_file(src, dst):
    """内容完全一致返回 True（大小 + 逐字节；避免每次安装都重写一遍没变的文件）。"""
    try:
        if not os.path.isfile(dst):
            return False
        if os.path.getsize(src) != os.path.getsize(dst):
            return False
        with open(src, "rb") as fa, open(dst, "rb") as fb:
            while True:
                a = fa.read(1 << 20)
                b = fb.read(1 << 20)
                if a != b:
                    return False
                if not a:
                    return True
    except Exception:
        return False


def install_to(d):
    """把 mod\\ 部署到 runner 目录 d。幂等，只增不删。

    2026-12-18 起与打包共用同一份排除表（nr/layout.py）：
    开发侧目录（mod\\docs、sdk、tools、mods、scripts\\examples）不再部署进 runner ——
    以前玩家装完 runner 里会多出 80 个 VISE 示例/文档文件，升级也从不提示清理。

    2026-12-19 起「缺啥补啥」：目标里已存在且内容完全相同的文件直接跳过（不重写），
    只复制新增 / 有变化的文件，并打印「更新 N 个，跳过 M 个」。
    """
    _CURRENT_DST[0] = d
    stats = {"copy": 0, "skip": 0}

    def _copy(src_path, dst_path):
        if _same_file(src_path, dst_path):
            stats["skip"] += 1
            return
        os.makedirs(os.path.dirname(dst_path), exist_ok=True)
        shutil.copy2(src_path, dst_path)
        stats["copy"] += 1

    try:
        for name in os.listdir(MOD_DIR):
            src = os.path.join(MOD_DIR, name)
            if os.path.isdir(src):
                if layout.is_dev_mod_path(name):
                    continue
                for root, dirs, files in os.walk(src):
                    ignored = _ignore_for_install(root, dirs + files)
                    dirs[:] = [x for x in dirs if x not in ignored]
                    files = [x for x in files if x not in ignored]
                    rel = os.path.relpath(root, MOD_DIR)
                    tdir = os.path.join(d, rel)
                    os.makedirs(tdir, exist_ok=True)
                    for fn in files:
                        _copy(os.path.join(root, fn), os.path.join(tdir, fn))
            else:
                _copy(src, os.path.join(d, name))
    finally:
        _CURRENT_DST[0] = None
    os.makedirs(os.path.join(d, "plugins", "gta6-custom-radio", "music"), exist_ok=True)
    if stats["copy"]:
        print("[部署] 更新 %d 个文件，跳过 %d 个（已是最新）" % (stats["copy"], stats["skip"]))
    else:
        print("[部署] Mod 已是最新（%d 个文件都一致，全部跳过）" % stats["skip"])
    return stats


def sync_config_paths(runners):
    """生成/更新 config.json：把探测到的 music 路径写进去（保留其它用户配置）。"""
    cfg_path = os.path.join(HERE, "config.json")
    example = os.path.join(HERE, "config.example.json")
    if not os.path.exists(cfg_path) and os.path.exists(example):
        shutil.copy2(example, cfg_path)
        print("[配置] 已生成配置文件（账号留空，运行时自动读取登录状态）")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        print("[配置] config.json 读取失败，跳过路径写入：%s" % human_err(e))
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

    # 玩家设置跟 runner 走（2026-12-18）：pool_tracks 的真源是 <runner>\.radio_prefs.json。
    #   · 升级上来（prefs 还没有）：把当前 config.json 的 game_radio.pool_tracks 迁进 prefs，
    #     这样以后再换包/重装/换目录也不会回到 30；
    #   · 换新目录/新 runner（prefs 已有）：用 prefs 的值回填 config.json，config 只是缓存。
    for d in runners:
        try:
            pr = prefs.load_prefs(d)
            if pr.get("pool_tracks"):
                gr["pool_tracks"] = int(pr["pool_tracks"])
            elif gr.get("pool_tracks"):
                pr = dict(pr)
                pr["pool_tracks"] = int(gr["pool_tracks"])
                prefs.save_prefs(d, pr)
            # 音源（v2.0）：同理，prefs.provider 是真源；老版本 config.json 里没有 provider 就默认 netease
            try:
                from nr.sources import normalize_provider
                _np = normalize_provider
            except Exception:
                _np = lambda x: "netease"  # noqa: E731
            if str(pr.get("provider") or "").strip():
                prov = _np(pr.get("provider"))
                if pr.get("provider") != prov:
                    pr = dict(pr)
                    pr["provider"] = prov
                    prefs.save_prefs(d, pr)
                cfg["provider"] = prov
            elif str(cfg.get("provider") or "").strip():
                prov = _np(cfg.get("provider"))
                pr = dict(pr)
                pr["provider"] = prov
                prefs.save_prefs(d, pr)
                cfg["provider"] = prov
            else:
                cfg["provider"] = "netease"
        except Exception as e:
            print("[配置] 迁移 runner 设置失败（不影响安装）：%s" % human_err(e))

    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

    print("[配置] 已写入电台 music 路径：")
    print("   music_dir ->", gr.get("music_dir") or "(空)")
    for x in extras:
        print("   extra     ->", x)


def main():
    ap = argparse.ArgumentParser(description="安装 GTA6云电台 Mod 到 VODKA runner")
    ap.add_argument("--yes", action="store_true", help="自动装到所有探测到的 runner，不询问")
    ap.add_argument("--target", action="append", default=[], help="手动指定 runner 目录（可多次）")
    ap.add_argument("--search", action="append", default=[], help="额外扫描根目录（可多次）")
    ap.add_argument("--find", action="store_true", help="只打印探测结果，不安装")
    args = ap.parse_args()

    print("=" * 62)
    print(" GTA6云电台 Mod v%s - 安装器" % VERSION)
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
                print("[错误] 不是 VODKA 启动器目录（需含 vodka.exe）:", t)
                return 1
            if t not in targets:
                targets.append(t)
    else:
        targets = discover.find_runners(extra=args.search)

    if args.find:
        print("找到 %d 个 VODKA 启动器目录：" % len(targets))
        for d in targets:
            print("   -", d)
        print("launcher:", discover.find_launcher(targets) or "(未找到)")
        print("launcher-config:", discover.launcher_cfg_path(),
              "存在" if os.path.exists(discover.launcher_cfg_path()) else "不存在")
        return 0

    if not targets:
        print("[错误] 没有自动找到 VODKA 启动器目录。")
        print("  请确认游戏 / VODKA 启动器已装好，然后重试；")
        print("  或手动指定启动器目录（含 vodka.exe 的那个目录）：")
        print('       python tools\\install_mod.py --target "E:\\你的VODKA目录"')
        return 1

    if len(targets) > 1 and not args.yes:
        print("找到 %d 个 VODKA 启动器目录：" % len(targets))
        for d in targets:
            print("   -", d)
        try:
            s = input("全部安装？[Y/n] ").strip().lower()
        except EOFError:
            s = "y"
        if s == "n":
            return 1

    print("将安装到以下 %d 个 VODKA 启动器目录：" % len(targets))
    for d in targets:
        print("   -", d)

    backups = {}       # runner -> 备份目录
    migrations = []    # (runner, 来源版本, 执行说明)
    todos = []         # 需要玩家手动做的事
    others = {}        # runner -> [非本包 .asi]
    disabled_all = []  # (runner, 原名, 新名)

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
            # 玩家自己装过别的 VISE / 整合包（不是本 Mod 的旧安装）：
            # 我们也会覆盖 vise.ini / vise_core.dll 等，所以照样先备份、并说清楚。
            if has_existing_vise(d):
                old_v = read_bundle_version(d)
                print("   [兼容] 检测到已有 VISE%s（不是本 Mod 的旧安装），将整套覆盖为 VISE 0.5.2"
                      % ((" v" + old_v) if old_v else ""))
                bdir = upgrade.backup_user_files(d)
                if bdir:
                    backups[d] = bdir
                    print("   原配置已备份到：%s" % os.path.relpath(bdir, d))

        # 旧 VISE 里启用态的 menu / mnk / console 等插件与 0.5.2 core 不兼容：改名 .off（保留原文件）
        for name, newname in disable_conflict_plugins(d):
            disabled_all.append((d, name, newname))
            print("[兼容] 已禁用旧插件 plugins\\%s -> %s（避免与 VISE 0.5.2 冲突）" % (name, newname))

        install_to(d)
        print("[完成] 已部署 Mod 文件")
        # 升级 / 安装后按现有歌池重建中文字形图集：新版界面文案若新增了汉字，旧图集缺字会显示成 ?
        try:
            import sync_radio as _sync_mod
            _ncjk = _sync_mod.refresh_cjk_atlas_for_runner(d)
            if _ncjk:
                print("[部署] 中文字形图集已刷新（%d 字）" % _ncjk)
        except Exception:
            pass

        others[d] = other_plugins(d)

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
        print("   （也可以在面板里点「一键清理」自动删掉这几个目录）")

    if todos:
        print("\n" + "-" * 62)
        print("[要做] 还需要你手动做一步：")
        for d, t in todos:
            print("   %s" % t)

    if any(others.values()):
        print("\n" + "-" * 62)
        print("[提示] plugins 目录里还有不是本包自带的插件（安装器没有动它们）：")
        for d, names in others.items():
            if names:
                print("   %s : %s" % (d, ", ".join(names)))
        print("   若进游戏报错 / 菜单异常 / 崩溃，先把可疑的那个改名加 .off 再试。")

    if disabled_all:
        print("\n" + "-" * 62)
        print("[兼容] 下面这些旧插件已改名禁用（原文件都还在，想还原把名字改回去即可）：")
        for d, name, newname in disabled_all:
            print("   %s\\plugins\\%s -> %s" % (d, name, newname))

    print("\n" + "=" * 62)
    print("安装完成。下一步：把账号里的歌填进电台")
    print("  1. 面板「账号与音源」登录自己的账号（网易云 / QQ 音乐 / 酷狗音乐任选）")
    print("  2. 面板「歌曲池」→ 点「歌单来源」，勾选要同步的歌单 → 保存（歌曲会自动加入歌曲池）")
    print("  3. 面板「工具 → 启动游戏」→ 上车 → 长按十字键左打开电台轮盘 → 选「GTA6云电台」")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
