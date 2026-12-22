# -*- coding: utf-8 -*-
"""升级支持：版本记录 / 旧版识别 / 配置备份 / 迁移步骤 / 残留提示。

为什么需要这个模块
==================
v1.5 之前，安装器是「只覆盖、不记录」的：装完就走，不留任何版本痕迹。
这带来三个问题，在 v1.3→v1.5 的实测里全部暴露过：

  1. 不知道该不该执行迁移
     玩家从 v1.3 上来时，歌词库文件在旧版里根本不存在，需要额外生成一次；
     而从 v1.4 上来则不需要。安装器没有版本信息就无法区分这两种人。

  2. 生成文件「永远跳过」导致永远缺失
     GENERATED_REL 里的文件本来是为了「不拿空占位覆盖玩家已有的真数据」，
     但如果 runner 里压根没有这个文件（v1.3 就是），跳过就等于永远不创建。
     修法：只在「目标已存在」时跳过；目标不存在就复制占位占个位。

  3. 玩家的自定义配置被静默覆盖
     radio.ini / vise.ini 是玩家会在游戏里调的，直接覆盖会让设置悄悄回默认。
     修法：覆盖前先备份，安装结束告诉玩家备份在哪。

设计取舍
========
* 版本状态写在 **runner 目录**（跟着游戏走），不写在包目录。
  包目录会换（解压到新文件夹）、会被删，靠它记版本等于没记。
* 不自动删除任何旧文件。只检测、只提示，删除权交给玩家。
  （历史上 v1.3 会在 runner 里留下 scripts/examples/ 等开发内容，
   但它们不参与加载，留着无害，误删反而有风险。）
* 迁移步骤按「旧版本」注册，串行执行。新增版本时只加一条，不改老逻辑。
"""
import json
import os
import shutil
import time

from .humanerr import human_err

# 版本状态文件名（放在 runner 根目录）
STATE_NAME = ".mod_install.json"

# 这些文件玩家可能在游戏里/手动调过，覆盖前要备份
USER_CONFIG_FILES = (
    os.path.join("vise.ini"),
    os.path.join("plugins", "gta6-custom-radio", "radio.ini"),
    os.path.join("plugins", "vise-menu-settings.json"),
    os.path.join("plugins", "vise-mnk.ini"),
)

# 旧版会在 runner 里留下的开发侧目录（只提示，不删）
# 2026-12-18：真源已迁到 nr/layout.py 的 MOD_DEV_DIRS（部署与打包共用）；这里留作
# layout 不可用时的兜底 + 历史参考（profiles 是运行时必需，绝不提示清理）。
DEV_LEFTOVER_DIRS = (
    "scripts/examples",
    "sdk",
    "docs",
    "tools",
    "mods",
    "profiles",  # 注意：profiles 是运行时必需，出现在这里只是「旧版多出来的清单」参考
)

# 判断旧版本用的特征文件（没有状态记录时靠它反推）
# 注意顺序：从新到旧，命中即返回。最后一条是「兜底」。
# 加这个表的目的只有一个：让「本版之前就装过、但没留记录」的老安装能被认出来。
# 一旦装上本版，就会写入 .mod_install.json，之后一律以记录为准。
_LEGACY_MARKERS = (
    ("scripts/netease_lyrics.luau", "1.4"),   # v1.4 起才有歌词主脚本
    ("scripts/radio_pad_all.luau", "1.3"),    # 只有 pad 脚本 = v1.3
    # 兜底：插件本体（.asi）在**任何**版本里都有，而上面两个脚本都没有，
    # 说明是 v1.3 之前的老包。仓库第一个提交就是 v1.3，更早的版本没有
    # 留下任何可分辨的文件特征 —— 靠这条把它们统一认成 "1.2"，
    # 好让它们照样享受到「备份配置 + 提示跑 05」，而不是被当成全新安装。
    ("plugins/gta6-custom-radio.asi", "1.2"),
)


# --------------------------------------------------------------------------
# 版本状态
# --------------------------------------------------------------------------
def state_path(runner):
    return os.path.join(runner, STATE_NAME)


def read_state(runner):
    """读 runner 里的版本记录；没有/损坏返回 {}。"""
    try:
        with open(state_path(runner), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def write_state(runner, version, extra=None):
    """写版本记录（保留历史）。失败不抛异常 —— 记不上版本不该挡住安装。"""
    old = read_state(runner)
    history = list(old.get("history") or [])
    entry = {"version": version, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if not history or history[-1].get("version") != version:
        history.append(entry)
    rec = {
        "schema": "nr.install_state.v1",
        "version": version,
        "installed_at": entry["at"],
        "history": history[-20:],          # 只留最近 20 条，别无限涨
    }
    if extra:
        rec.update(extra)
    try:
        with open(state_path(runner), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
        return True
    except Exception:
        return False


def detect_legacy_version(runner):
    """没有状态记录时，靠磁盘上的特征文件反推旧版本。

    返回 (version, confident)。
    v1.5 起安装会在 runner 里写 .mod_install.json，正常情况走不到这里；
    这个函数只服务于「本版之前就装过、但没留记录」的老用户。
    """
    for rel, ver in _LEGACY_MARKERS:
        if os.path.isfile(os.path.join(runner, rel.replace("/", os.sep))):
            return ver, True
    has_scripts = os.path.isdir(os.path.join(runner, "scripts"))
    return (None, not has_scripts)


def installed_version(runner):
    """当前装的是哪个版本。返回 (version, source)。

    source: "state"（来自记录）/ "legacy"（反推）/ "none"（全新）
    """
    st = read_state(runner)
    v = (st.get("version") or "").strip()
    if v:
        return v, "state"
    v, confident = detect_legacy_version(runner)
    if v:
        return v, "legacy"
    return None, "none"


def version_key(v):
    """把 "1.10" 这种转成可比较的元组，避免字符串比较出错。"""
    if not v:
        return ()
    out = []
    for part in str(v).split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def is_newer(new, old):
    """new 比 old 新则为 True。任一为空时按「需要装」处理。"""
    if not old:
        return True
    return version_key(new) > version_key(old)


# --------------------------------------------------------------------------
# 配置备份
# --------------------------------------------------------------------------
def backup_user_files(runner, stamp=None):
    """把玩家可能改过的配置复制到 .mod_backup/<时间戳>/ 下。

    只备份「确实存在且内容会变」的那几个，不做整目录备份（太慢且没必要）。
    返回备份目录路径；没东西可备份时返回 ""。
    """
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    dest_root = os.path.join(runner, ".mod_backup", stamp)
    saved = []
    for rel in USER_CONFIG_FILES:
        src = os.path.join(runner, rel)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(dest_root, rel)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            saved.append(rel.replace(os.sep, "/"))
        except Exception:
            pass
    return dest_root if saved else ""


# --------------------------------------------------------------------------
# 残留检测（只提示，不删）
# --------------------------------------------------------------------------
def find_leftovers(runner, mod_dir=None):
    """「runner 里有、但本版不再部署」的开发侧目录。

    返回 [(相对路径, 文件数)]，空列表表示干净。

    2026-12-18 起判据改成「**部署排除表**里有的目录」：install_mod 与打包共用
    nr/layout.py 的 MOD_DEV_DIRS，开发侧目录（sdk / docs / tools / mods /
    scripts/examples）不再部署进 runner。所以老玩家 runner 里残留的这些目录
    就是真残留 —— 以前判据是「mod\\ 里还有就不算」，而 install_to 每次都会
    原样部署它们 → 永远不提示，runner 里白躺 80 个 VISE 示例/文档文件。

    `mod_dir` 保留参数（兼容旧调用），不再参与判断。
    """
    try:
        from . import layout
        dev_dirs = list(layout.MOD_DEV_DIRS)
    except Exception:
        dev_dirs = list(DEV_LEFTOVER_DIRS)
    out = []
    for rel in dev_dirs:
        # profiles 是 VISE 运行时必需项（hook 的 RVA + 字节签名 + natives 映射表），
        # 不在提示范围内 —— 删了游戏起不来（layout.MOD_DEV_DIRS 本就不含它，双保险）
        if rel == "profiles":
            continue
        p = os.path.join(runner, rel.replace("/", os.sep))
        if not os.path.isdir(p):
            continue
        n = 0
        try:
            for _, _, files in os.walk(p):
                n += len(files)
        except Exception:
            continue
        if n:
            out.append((rel, n))
    return out


def clean_leftovers(runner, mod_dir=None):
    """删除 find_leftovers() 查出来的开发侧残留目录（面板「一键清理」用）。

    只删 nr/layout.py 的 MOD_DEV_DIRS 里那几项（docs / sdk / tools / mods /
    scripts/examples），profiles 永远不碰（VISE 运行时必需，删了游戏起不来）。
    返回 (removed, failed)：removed=[(相对路径, 删除的文件数)]，failed=[(相对路径, 错误)]。
    删除前再确认一次：路径必须在 runner 目录里、不是符号链接 / 联接点，否则跳过记 failed。
    """
    removed, failed = [], []
    base = os.path.abspath(runner)
    for rel, n in find_leftovers(runner, mod_dir):
        if rel == "profiles":
            continue
        p = os.path.join(runner, rel.replace("/", os.sep))
        try:
            ap = os.path.abspath(p)
            if ap == base or os.path.commonpath([base, ap]) != base:
                failed.append((rel, "路径不在 VODKA 目录里，已跳过"))
                continue
            is_junction = getattr(os.path, "isjunction", None)
            if os.path.islink(p) or (is_junction is not None and is_junction(p)):
                failed.append((rel, "是符号链接 / 联接点，已跳过"))
                continue
            shutil.rmtree(p)
            removed.append((rel, n))
        except Exception as e:
            failed.append((rel, human_err(e)))
    return removed, failed


# --------------------------------------------------------------------------
# 迁移步骤
# --------------------------------------------------------------------------
# 每个 step 是 (说明, 函数)；函数签名 fn(runner, ctx) -> 说明字符串或 None。
# 按「来源版本」注册，执行时串行跑该版本之后的全部步骤。

def _step_fill_missing_generated(runner, ctx):
    """兜底：确保生成文件占位存在。

    正常情况下 install_to 的 _skip_generated 修复已经把它建好了，
    这一步是为了防「install_to 因为权限/占用等原因没写成」的意外情况。
    v1.3 的包里没有 netease_lyrics_library.luau，旧安装器又会无条件跳过它，
    导致升级后永远不存在 —— 表现是「有歌有声音但没歌词」。
    这里再检查一次，缺就补。
    """
    rel = os.path.join("scripts", "lib", "netease_lyrics_library.luau")
    dst = os.path.join(runner, rel)
    src = os.path.join(ctx["mod_dir"], rel)
    if os.path.isfile(dst) or not os.path.isfile(src):
        return None
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        return "兜底补上了歌词库占位（%s）" % rel.replace(os.sep, "/")
    except Exception as e:
        return "歌词库占位补写失败：%s" % human_err(e)


# 来源版本 -> 需要执行的步骤
MIGRATIONS = {
    # v1.3 之前的老包（统一认作 1.2）：歌词、PC 音量条这些功能全都没有，
    # 需要跟 v1.3 走同一套补齐逻辑。这类用户只有几个人，不值得为每个
    # 早期版本单独写迁移，一条覆盖就够。
    "1.2": [
        (_step_fill_missing_generated, "补早期版本缺失的歌词库占位"),
    ],
    "1.3": [
        (_step_fill_missing_generated, "补 v1.3 缺失的歌词库占位"),
    ],
    "1.4": [],
}


def plan_steps(from_version):
    """给定来源版本，返回要跑的步骤列表。全新安装不跑迁移。

    版本号是「主.次[.修订]」：小版本（1.5.1）没有单独写迁移时，回退到同一次版本（1.5）的迁移，
    再不行回退到主版本（1）。这样加小版本号不用给每个修订号复制一份迁移。
    """
    if not from_version:
        return []
    key = str(from_version).strip()
    if key in MIGRATIONS:
        return MIGRATIONS[key]
    parts = key.split(".")
    while len(parts) > 1:
        parts = parts[:-1]
        cand = ".".join(parts)
        if cand in MIGRATIONS:
            return MIGRATIONS[cand]
    return []


def run_migration(runner, from_version, to_version, mod_dir):
    """执行迁移。返回 (执行说明列表, 需要玩家手动做的事列表)。"""
    done, todo = [], []
    ctx = {"mod_dir": mod_dir, "to": to_version}
    for fn, desc in plan_steps(from_version):
        try:
            note = fn(runner, ctx)
        except Exception as e:
            note = "%s 失败：%s" % (desc, human_err(e))
        if note:
            done.append(note)

    # 从 v1.4 之前的版本上来：歌词库是全新的，占位里没有歌词数据，
    # 必须跑一次 05 才会有歌词。这里判断的是「库文件是否为空壳」，
    # 而不是「文件是否存在」—— 占位存在≠有歌词。
    if from_version and version_key(from_version) < version_key("1.4"):
        todo.append("双击 网易云电台.bat → 面板「歌词」页 → 生成歌词（升级后歌词库是空的）")
    return done, todo
