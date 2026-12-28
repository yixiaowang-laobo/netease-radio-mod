# -*- coding: utf-8 -*-
"""打「纯净版」外发包：只留玩家双击就能用的最小集。

⚠ 两种发布包别混了（2026-12-18 用户质问「纯净版规则没存进开发文档」后统一）：
  · tools/make_release.py        完整仓库快照（给开发者 / 备份）：
                                只排 8 个开发文档 + .github/，其余全进包
                                （含开发脚本、mod/sdk、mod/tools、mod/scripts/examples、
                                  mod/docs、仓库版 SHA256SUMS.txt）
  · tools/make_clean_pkg.py      纯净版（**外发给玩家**，就是本脚本）：
                                在 make_release 基础上再排掉一切开发侧内容

排除规则（路径相对仓库根）：
  前缀全排：.github/、docs/（仅放行 KEEP_FILES 里两张玩家文档引用的示意图）、
            release-notes/（更新说明的仓库副本，只以包内 更新说明.txt 进包）、
            mod/docs/、mod/sdk/、mod/tools/、mod/scripts/examples/、mod/mods/
  ⚠ 前缀规则与 install_mod.py 部署共用一份：tools/nr/layout.py 的
    MOD_DEV_DIRS / REPO_DEV_PREFIXES / KEEP_FILES（改规则只改 layout.py）
  文件名全排：见 EXCLUDE_NAME（开发文档、开发/维护脚本、隐私文件、生成物占位、打包脚本自己）
              含 v2.3 新增：SECURITY.md（安全策略，开发侧）/ test_update.py / make_update_manifest.py（开发/发布脚本）；
              LICENSE 与 THIRD_PARTY_NOTICES.md 会随包（AGPL-3.0 与第三方许可合规要求，务必保留）
  扩展名：.pyc/.pyo/.log/.part/.tmp；目录名：__pycache__/music/removed-music/cache

⚠ 绝对不能排的（排了玩家就用不了，改规则前先看这里）：
  · mod/profiles/        —— VISE 运行时配置（hook RVA + 字节签名 + natives 映射表 910KB），
                            不是文档！少了它 VISE 找不到 hook 点，进游戏直接不生效。
  · mod/scripts/lib/ 全部 —— VISE 自动加载 lib 下的模块，netease_lyrics.luau 依赖
                            netease_lyrics_library.luau / netease_lyrics_settings.luau，
                            少一个就白屏。**不要"优化"掉看着没用到的 lib 文件。**
  · lib/netease_lyrics_library.luau 占位 —— 玩家可能没跑过歌词预生成，占位必须在。
  · docs/preview.png、docs/install-steps.png —— README_必读.txt / AI安装指令.md 引用的效果图。
  · 根目录唯一入口 网易云电台.bat、tools/ 下的运行脚本（panel/install_mod/sync_radio/
    start_game/lyrics_pregen/gen_radio_pc_config/find_python.bat）与 tools/nr/*。
  · tools/panel.py —— v2.0 起唯一入口 bat 启动的本地面板，玩家所有操作都在里面。

不打包 / 包里额外补的（与仓库不同）：
  · mod/scripts/lib/radio_pc_config.luau（仓库只在放占位）→ 面板「工具 → 更新 PC 音量条配置」
    跑 gen_radio_pc_config.py 重新生成；install_mod 的 GENERATED_REL 也会跳过占位不覆盖。
  · 更新说明.txt   ← 玩家版更新说明：--notes 指定 > 仓库内 release-notes/更新说明_v<版本>.txt
                    > 仓库根 > 归档（2026-12-18 起优先取仓库内 release-notes/）
  · 更新日志.txt   ← 玩家向完整更新日志（仓库 release-notes/更新日志.txt：从首个版本到当前版本的
                    全部记录；2026-12-20 起**每次打包都必须带**，且必须含当前版本 v<版本> 一节，
                    缺了直接报错 —— 发版时在顶部补上当前版本要点，bump_version 升版会自动插占位节）
  · SHA256SUMS.txt ← 按纯净版**实际文件**重新生成（仓库那份含被排掉的开发文件条目，不能直接用）

版本号取自 tools/install_mod.py 的 VERSION（单一来源，不单独维护）。
打包前默认自动调用 tools/bump_version.py：上次升版之后有新改动（git 提交或工作区改动）就自动升版
（feat 提交升次版本，否则升修订号），六处版本号 + 更新说明 + CHANGELOG 一起改；`--no-bump` 可关闭。

用法：
    python tools\\make_clean_pkg.py                       # 默认写到 K:\\全部产物归档\\<今天>\\其他_未分类\\
    python tools\\make_clean_pkg.py --out "D:\\xx.zip" --top 网易云电台Mod_vX.Y.Z
    python tools\\make_clean_pkg.py --notes "K:\\...\\更新说明_v2.1.txt"
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys
import time
import zipfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import layout  # noqa: E402

ARCHIVE_ROOT = r"K:\全部产物归档"
RELEASE_NOTES_DIR = os.path.join(ROOT, "release-notes")


def read_version():
    """版本号唯一来源：tools/install_mod.py 的 VERSION（check_repo 也在校验它）。"""
    p = os.path.join(ROOT, "tools", "install_mod.py")
    with open(p, "rb") as f:
        text = f.read().decode("utf-8", "replace")
    m = re.search(r'VERSION\s*=\s*"([\d.]+)"', text)
    if not m:
        raise SystemExit("[错误] 读不到 tools/install_mod.py 的 VERSION")
    return m.group(1)


# ---- 完全排除的路径前缀（相对仓库根）----
# 2026-12-18：开发侧目录清单收拢到 nr/layout.py（部署 install_mod 与打包共用一份），
# 这里只在它之上加「仓库里开发侧的东西」：.github/、release-notes/（更新说明的仓库副本，
# 只以包内 更新说明.txt 的形式进包）、docs/（放行 KEEP_FILES 两张图）。
EXCLUDE_PREFIX = (
    ".github/",
    "docs/",
    "release-notes/",
) + tuple(layout.REPO_DEV_PREFIXES[1:])   # REPO_DEV_PREFIXES 已含 docs/，跳过首项避免重复

# 前缀全排里放行的例外：玩家文档里引用的两张示意图（README_必读.txt 第 4 行、AI安装指令.md 第 11/171 行）
KEEP_FILES = set(layout.KEEP_FILES)

# ⚠ mod/profiles/ 绝对不能排除（2026-12-17 自查时差点排错）：
#   它不是文档，是 VISE 定位 hook 点用的运行时配置 —— 里面是
#   script_tick / ped_spawn / hud_hint 等 hook 的 RVA 与字节签名，
#   还有 natives.1.0.2.1.json（原生函数映射表，910KB）。
#   依据：mod\sdk\vscode\vise.ini.schema.json 里 profiles_dir 的说明是
#   "game build profiles and native maps"，默认值 "profiles"。
#   少了它 VISE 找不到 hook 点，进游戏直接不生效。

# ---- 完全排除的文件名 ----
EXCLUDE_NAME = {
    "AGENTS.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    ".gitattributes",
    ".gitignore",
    "SHA256SUMS.txt",      # 仓库版不拷；包内那份按纯净版实际文件重写
    # 开发 / 维护脚本
    "check_repo.py",
    "make_sums.py",
    "make_release.py",
    "make_clean_pkg.py",
    "bump_version.py",
    "localize_custom_radio.py",
    "diagnose_npc_voice.py",
    "test_split_song_name.py",
    "test_sources.py",
    "test_update.py",      # v2.3 自动更新器离线单测（开发侧）
    "test_radio_random.py", # 随机切歌/插件机器码/提示档位离线回归测试（开发侧）
    "make_update_manifest.py",  # v2.3 发布脚本：生成 update.json（只给 release workflow 用）
    "SECURITY.md",         # 安全策略（开发 / 提 Issue 用，不给玩家）
    "launcher.py",         # 启动器源码；玩家用打包好的根目录 GTA6云电台.exe
    "build_exe.py",        # 打包 exe 的开发脚本（要 PyInstaller，只在开发机用）
    # 生成物占位。这里只排 radio_pc_config.luau：
    #   面板「工具」页会跑 gen_radio_pc_config.py 重新生成它；
    #   但 **不会** 跑 lyrics_pregen.py（那要等面板「歌词」页或 player 自己触发），
    #   所以 netease_lyrics_library.luau 的占位必须留在包里，否则引擎加载时报缺文件。
    "radio_pc_config.luau",
    # 隐私（匹配用 _is_private()：basename.lstrip('.') —— .radio_state.json 带点也拦得住）
    "config.json",
    "accounts.json",
    "runner_paths.json",
    "sync_state.json",
    "lyrics_cache.json",
    "sync_radio.log",
    "launcher_path.txt",
    "radio_state.json",
    "radio_prefs.json",
    "panel_ui.json",
}

# 扩展名排除
EXCLUDE_EXT = {".pyc", ".pyo", ".log", ".part", ".tmp"}
EXCLUDE_DIRNAME = {"__pycache__", "music", "removed-music", "cache", "lyrics_manual"}

# 隐私文件名（不带前导点；比较时用 basename.lstrip('.') —— 实际状态文件叫 .radio_state.json）
PRIVATE_NAMES = {"config.json", "accounts.json", "runner_paths.json", "sync_state.json",
                 "lyrics_cache.json", "sync_radio.log", "launcher_path.txt",
                 "radio_state.json", "radio_prefs.json", "panel_ui.json"}

# 开发侧脚本（自检：包内不能出现这些 .py）
DEV_PY_NAMES = {"check_repo.py", "make_sums.py", "make_release.py", "make_clean_pkg.py",
                "bump_version.py",
                "localize_custom_radio.py", "diagnose_npc_voice.py",
                "test_split_song_name.py", "test_sources.py", "test_update.py",
                "test_radio_random.py",
                "make_update_manifest.py",
                "launcher.py", "build_exe.py"}


def is_private(name):
    """文件名是否隐私文件：忽略前导点（.radio_state.json -> radio_state.json）。

    踩过的坑：以前直接 `os.path.basename(n) in PRIVATE_NAMES`，
    而实际状态文件名是带点的 `.radio_state.json`（写在 runner 根），
    于是 4 处隐私名单（check_repo / make_clean_pkg / make_release / .gitignore）全都漏匹配。
    """
    return os.path.basename(str(name or "")).lstrip(".").lower() in {x.lower() for x in PRIVATE_NAMES}

SUMS_NAME = "SHA256SUMS.txt"
NOTES_NAME = "更新说明.txt"
CHANGELOG_NAME = "更新日志.txt"
EXE_NAME = "GTA6云电台.exe"


def want(rel):
    """rel 用 / 分隔，相对仓库根。返回 True = 打进纯净版。"""
    if rel.endswith("/"):
        return False
    rel = rel.replace("\\", "/")
    if rel in KEEP_FILES:
        return True
    for p in EXCLUDE_PREFIX:
        if rel.startswith(p):
            return False
    parts = rel.split("/")
    if any(d in EXCLUDE_DIRNAME for d in parts):
        return False
    if parts[-1] in EXCLUDE_NAME:
        return False
    if is_private(parts[-1]):
        return False
    if os.path.splitext(parts[-1])[1].lower() in EXCLUDE_EXT:
        return False
    return True


def git_files():
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    )
    return [p for p in r.stdout.decode("utf-8").split("\0") if p.strip()]


def find_notes(version, given):
    """找玩家版更新说明。

    优先级（2026-12-18 起「更新说明入库」）：--notes > 仓库 release-notes/更新说明_v<版本>.txt
    > 仓库根 更新说明_v<版本>.txt（老位置）> 归档 今天/其他_未分类/更新说明_v<版本>.txt（更老）。
    仓库 release-notes/ 是开发侧目录（打包排除），进包时只以 更新说明.txt 形式出现。
    """
    if given:
        return os.path.abspath(given) if os.path.isfile(given) else None
    name = "更新说明_v%s.txt" % version
    cands = [
        os.path.join(RELEASE_NOTES_DIR, name),
        os.path.join(ROOT, name),
        os.path.join(ARCHIVE_ROOT, date.today().isoformat(), "其他_未分类", name),
    ]
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def _zipinfo(arc, full):
    zi = zipfile.ZipInfo.from_file(full, arc)
    if not arc.isascii():
        zi.flag_bits |= 0x800      # 中文名必须标 UTF-8，否则 Windows 解压乱码
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    return zi


def _zip_write_bytes(zf, arc, data):
    zi = zipfile.ZipInfo(arc)
    zi.date_time = time.localtime()[:6]
    if not arc.isascii():
        zi.flag_bits |= 0x800
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def main():
    ap = argparse.ArgumentParser(description="打纯净版外发包（只留玩家运行必需 + 更新说明 + 包内 SHA256SUMS）")
    ap.add_argument("--out", default="", help="输出 zip 路径（默认 K:\\全部产物归档\\<今天>\\其他_未分类\\网易云电台Mod_v<版本>_纯净版.zip）")
    ap.add_argument("--top", default="", help="zip 内顶层目录名（默认 网易云电台Mod_v<版本>）")
    ap.add_argument("--notes", default="", help="玩家版更新说明 txt（默认自动找 更新说明_v<版本>.txt）")
    ap.add_argument("--no-bump", action="store_true",
                    help="不自动升版本号（默认：上次升版后又有改动时，自动调用 tools/bump_version.py 升版）")
    args = ap.parse_args()

    # 2026-12-20 用户要求「以后版本号要自动更新」：打包前默认自动升版。
    # 规则见 tools/bump_version.py：上次升版后的提交有 feat → 升次版本，否则升修订号；
    # 没有新改动就跳过（所以升版 commit 之后再打包不会重复升）。
    if not args.no_bump:
        try:
            import bump_version
            res = bump_version.auto_bump(quiet=True)
            if res.get("bumped"):
                print("[版本] 自动升版 v%s -> v%s（%s）—— 记得把升版改动 commit 进仓库"
                      % (res["old"], res["new"], res["kind"]))
        except Exception as e:
            print("[提示] 自动升版跳过：%s" % e)

    ver = read_version()

    if args.out:
        zpath = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(zpath), exist_ok=True)
    else:
        target_dir = os.path.join(ARCHIVE_ROOT, date.today().isoformat(), "其他_未分类")
        os.makedirs(target_dir, exist_ok=True)
        zpath = os.path.join(target_dir, "网易云电台Mod_v%s_纯净版.zip" % ver)

    notes = find_notes(ver, args.notes)
    if not notes:
        print("[错误] 找不到玩家版更新说明 更新说明_v%s.txt —— 用 --notes 指定路径" % ver)
        return 1
    if args.notes and args.notes != notes and not os.path.isfile(args.notes):
        print("[错误] --notes 指定的文件不存在：%s" % args.notes)
        return 1

    # 完整更新日志（2026-12-20 用户要求「每次都要是完整的更新日志」）：从首个版本到当前版本，
    # 源文件 release-notes/更新日志.txt；每次发版都要在顶部补上当前版本一节。
    hist = os.path.join(RELEASE_NOTES_DIR, CHANGELOG_NAME)
    if not os.path.isfile(hist):
        print("[错误] 找不到 %s —— 打包必须带完整更新日志" % hist)
        return 1
    with open(hist, "rb") as src:
        hdata = src.read()
    if not re.search(r"(?m)^v%s\s*·" % re.escape(ver), hdata.decode("utf-8", "replace")):
        print("[错误] 更新日志.txt 里没有当前版本 v%s 的条目 —— 每次发版都要在顶部补上" % ver)
        return 1
    if "待补充" in hdata.decode("utf-8", "replace"):
        print("[警告] 更新日志.txt 里还有「待补充」占位 —— 发版前请补上本版玩家向要点")

    all_files = git_files()
    keep = [f for f in all_files if want(f)]
    drop = [f for f in all_files if not want(f)]

    top = args.top or ("网易云电台Mod_v%s" % ver)
    added = 0
    skipped = []
    sums = []
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in keep:
            full = os.path.join(ROOT, rel.replace("/", os.sep))
            if not os.path.isfile(full):
                skipped.append(rel)
                continue
            with open(full, "rb") as src:
                data = src.read()
            arc = top + "/" + rel
            zf.writestr(_zipinfo(arc, full), data)
            sums.append((hashlib.sha256(data).hexdigest(), rel))
            added += 1

        # 玩家版更新说明（优先取仓库 release-notes/，其次仓库根 / 归档）
        with open(notes, "rb") as src:
            ndata = src.read()
        arc = top + "/" + NOTES_NAME
        zf.writestr(zipfile.ZipInfo(arc, time.localtime()[:6]), ndata)
        sums.append((hashlib.sha256(ndata).hexdigest(), NOTES_NAME))
        added += 1

        # 完整更新日志（从首个版本到当前版本；每次发版都在顶部补上当前版本一节）
        arc = top + "/" + CHANGELOG_NAME
        zf.writestr(zipfile.ZipInfo(arc, time.localtime()[:6]), hdata)
        sums.append((hashlib.sha256(hdata).hexdigest(), CHANGELOG_NAME))
        added += 1

        # 包内 SHA256SUMS.txt：按纯净版实际文件重新生成（不拷仓库那份）
        sums.sort(key=lambda x: x[1])
        body = "".join("%s  %s\n" % (h, r) for h, r in sums)
        _zip_write_bytes(zf, top + "/" + SUMS_NAME, body.encode("utf-8"))
        added += 1

    size = os.path.getsize(zpath)
    print("=" * 66)
    print("[打包] %s" % zpath)
    print("       仓库 %d 个文件 -> 包内 %d 个，%.2f MB" % (len(all_files), added, size / 1048576.0))
    print("       排除 %d 个" % len(drop))
    print("       更新说明 <- %s" % notes)
    print("       更新日志 <- %s" % hist)
    if skipped:
        print("[提示] %d 个在 git 索引但磁盘无：%s" % (len(skipped), skipped[:5]))

    # ---- 自检 ----
    fails = []
    with zipfile.ZipFile(zpath) as zf:
        bad = zf.testzip()
        names = zf.namelist()
        cjk = [n for n in names if not n.isascii()]
        no_flag = [n for n in cjk if not (zf.getinfo(n).flag_bits & 0x800)]
        leaked = [n for n in names if is_private(n)]
        music = [n for n in names if "/music/" in n]
        # 开发目录：docs 只允许 KEEP_FILES 两张图；sdk/examples/tools/docs/mods 一律不许有
        dev_prefixes = tuple(layout.REPO_DEV_PREFIXES)
        dev_left = []
        for n in names:
            rel = n[len(top) + 1:] if n.startswith(top + "/") else n
            if rel in KEEP_FILES:
                continue
            if rel.startswith("docs/") or any(rel.startswith(p) for p in dev_prefixes):
                dev_left.append(n)
        pyc = [n for n in names if n.endswith((".pyc", ".pyo"))]
        ag = [n for n in names if os.path.basename(n) in
              ("AGENTS.md", "CONTRIBUTING.md", "CHANGELOG.md", ".gitattributes", ".gitignore",
               "SECURITY.md")]
        dev_py = [n for n in names if os.path.basename(n) in DEV_PY_NAMES]
        # 正向断言（少了玩家就用不了）
        profiles = [n for n in names if "/mod/profiles/" in "/" + n]
        lib_placeholder = [n for n in names
                           if n.endswith("/lib/netease_lyrics_library.luau")]
        for need in ("/tools/find_python.bat", "/tools/panel.py",
                     "/tools/install_mod.py", "/tools/sync_radio.py",
                     "/tools/start_game.py", "/tools/lyrics_pregen.py",
                     "/tools/gen_radio_pc_config.py", "/tools/nr/updater.py",
                     "/tools/nr/humanerr.py",
                     "/" + EXE_NAME, "/" + NOTES_NAME, "/" + CHANGELOG_NAME,
                     "/" + SUMS_NAME, "/LICENSE", "/THIRD_PARTY_NOTICES.md"):
            if not any(n.endswith(need) for n in names):
                fails.append("缺少必需文件: %s" % need)
        root_exes = [n for n in names if n.count("/") == 1 and n.lower().endswith(".exe")]
        if len(root_exes) != 1:
            fails.append("根目录 exe 应为 1 个（%s），实际 %d 个: %s"
                         % (EXE_NAME, len(root_exes), [os.path.basename(x) for x in root_exes]))
        elif not root_exes[0].endswith("/" + EXE_NAME):
            fails.append("根目录唯一 exe 应为 %s，实际 %s" % (EXE_NAME, os.path.basename(root_exes[0])))
        elif zf.getinfo(root_exes[0]).file_size < 3 * 1024 * 1024:
            fails.append("根目录 %s 太小（可能没打包成功）: %d 字节"
                         % (EXE_NAME, zf.getinfo(root_exes[0]).file_size))
        for p in KEEP_FILES:
            if (top + "/" + p) not in names:
                fails.append("缺少玩家文档引用的示意图: %s" % p)
        root_bats = [n for n in names if n.count("/") == 1 and n.lower().endswith(".bat")]
        if len(root_bats) != 1:
            fails.append("根目录 bat 应为 1 个（网易云电台.bat），实际 %d 个: %s"
                         % (len(root_bats), [os.path.basename(x) for x in root_bats]))
        elif not root_bats[0].endswith("/网易云电台.bat"):
            fails.append("根目录唯一 bat 应为 网易云电台.bat，实际 %s" % os.path.basename(root_bats[0]))
        if len(profiles) < 2:
            fails.append("mod/profiles 缺失（VISE 运行时必需）: 只有 %d 个" % len(profiles))
        for ph in ("netease_lyrics_library.luau", "netease_lyrics_index.luau",
                   "netease_cjk_font.luau", "netease_next_png.luau", "netease_now_png.luau"):
            if not any(n.endswith("/lib/" + ph) for n in names):
                fails.append("%s 占位缺失" % ph)
        # 完整更新日志：必须含当前版本一节（每次发版都要补）
        if (top + "/" + CHANGELOG_NAME) in names:
            hist_txt = zf.read(top + "/" + CHANGELOG_NAME).decode("utf-8", "replace")
            if not re.search(r"(?m)^v%s\s*·" % re.escape(ver), hist_txt):
                fails.append("更新日志.txt 缺少当前版本 v%s 的条目" % ver)

        # 包内 SHA256SUMS 与包内文件：缺 0 / 多 0 / 不符 0
        pref = top + "/"
        actual = {n[len(pref):] for n in names if n.startswith(pref)}
        listed = {}
        for ln in zf.read(pref + SUMS_NAME).decode("utf-8").splitlines():
            if "  " in ln:
                h, p = ln.split("  ", 1)
                listed[p.strip()] = h.strip()
        missing = sorted(set(listed) - actual)
        extra = sorted(actual - set(listed) - {SUMS_NAME})
        mismatch = [p for p in sorted(set(listed) & actual) if p != SUMS_NAME
                    and hashlib.sha256(zf.read(pref + p)).hexdigest() != listed[p]]

    if bad:
        fails.append("CRC 校验失败: %s" % bad)
    if no_flag:
        fails.append("中文名缺 0x800: %s" % no_flag[:3])
    if leaked:
        fails.append("隐私文件泄漏: %s" % leaked)
    if music:
        fails.append("music 进了包: %s" % music[:3])
    if dev_left:
        fails.append("开发目录残留: %s" % dev_left[:3])
    if pyc:
        fails.append("pyc 残留: %s" % pyc[:3])
    if ag:
        fails.append("开发文档残留: %s" % ag[:3])
    if dev_py:
        fails.append("开发脚本残留: %s" % dev_py[:3])
    if missing or extra or mismatch:
        fails.append("包内 SHA256SUMS 不一致：缺 %d / 多 %d / 不符 %d" %
                     (len(missing), len(extra), len(mismatch)))

    tops = sorted({n.split("/")[0] for n in names})
    if len(tops) != 1:
        fails.append("顶层目录不唯一: %s" % tops)

    print("[自检] 条目 %d | 中文名 %d 个（带 0x800 的 %d） | 包内 SHA256SUMS %d 条（缺 %d/多 %d/不符 %d）"
          % (len(names), len(cjk), len(cjk) - len(no_flag), len(listed),
             len(missing), len(extra), len(mismatch)))
    if fails:
        for f in fails:
            print("[错误] " + f)
        return 1
    print("[自检] ✓ 无隐私/无歌曲/无开发文档无开发脚本/无 pyc/profiles 与歌词库占位齐/根 exe 1 个（%s）/根 bat 1 个（网易云电台.bat）" % EXE_NAME)
    print("[顶层] " + ", ".join(tops))
    return 0


if __name__ == "__main__":
    sys.exit(main())
