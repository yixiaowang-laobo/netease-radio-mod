# -*- coding: utf-8 -*-
"""开发侧目录的唯一清单：部署（install_mod）与打包（make_clean_pkg）共用一份。

为什么要有这一份（2026-12-18 第一性原理复盘）：
  install_mod.install_to 以前把 mod\\ 下**所有**目录原样拷进 runner，
  而 make_clean_pkg 又把 mod/docs、mod/sdk、mod/tools、mod/scripts/examples、mod/mods
  全排除 —— 同一条「什么是开发侧内容」的规则有两份且互相矛盾：
  玩家装完 runner 里躺着 80 个文件（sdk/docs/tools/examples/mods），
  upgrade.find_leftovers 的判据又写「mod\\ 里还有就不算残留」→ 永远不提示清理。
  现在规则只在这里定义一次：部署跳过、打包排除、残留提示都读它。

⚠ 这里只放「开发侧」目录，别把 mod\\profiles（VISE 运行时必需）、
  mod\\scripts\\lib（游戏脚本）、mod\\plugins、mod\\licenses 写进来。
"""
import os

# mod\\ 下属于开发侧（VISE 的文档 / SDK / 开发工具 / 示例 / 空 mods 占位）的目录，
# 相对 mod\\，用 / 分隔。
MOD_DEV_DIRS = ("docs", "sdk", "tools", "mods", "scripts/examples")

# 仓库相对前缀（纯净版打包排除）。docs/ 里有玩家文档引用的两张图，由 KEEP_FILES 放行。
REPO_DEV_PREFIXES = (
    "docs/",
    "mod/docs/",
    "mod/sdk/",
    "mod/tools/",
    "mod/scripts/examples/",
    "mod/mods/",
)

# 玩家文档（README_必读.txt / AI安装指令.md）引用的两张示意图：docs/ 全排里的例外
KEEP_FILES = {
    "docs/install-steps.png",
    "docs/preview.png",
}


def is_dev_mod_path(rel):
    """rel 相对 mod\\（/ 或 \\ 分隔）。True = 开发侧路径，部署时跳过。"""
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel:
        return False
    for d in MOD_DEV_DIRS:
        if rel == d or rel.startswith(d + "/"):
            return True
    return False


def mod_ignore(dirpath, mod_dir, names):
    """给 shutil.copytree 的 ignore 回调用：返回 dirpath 下应跳过的名字集合。

    dirpath 是 copytree 当前遍历到的源目录（绝对路径），mod_dir 是 mod\\ 根。
    """
    rel = os.path.relpath(dirpath, mod_dir).replace("\\", "/")
    if rel == ".":
        rel = ""
    out = set()
    for n in names:
        child = (rel + "/" + n) if rel else n
        if is_dev_mod_path(child):
            out.add(n)
    return out
