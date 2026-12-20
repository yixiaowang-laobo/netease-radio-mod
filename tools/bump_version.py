#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动更新版本号（六处 + 文档 + 更新说明 + CHANGELOG + 校验和）。

背景（2026-12-20 用户要求「以后版本号要自动更新」）：
  之前每次发版都要手工把 6 个位置的版本号改一遍，改漏就会出现「bat 标题写 v2.0、实际已经加了一堆功能」。
  现在统一由本脚本改：`tools/make_clean_pkg.py` 打包前会**默认自动调用** `auto_bump()`，
  只要「上次升版之后又有改动」（git 提交或工作区未提交改动），就会自动升一个版本号再打包。

规则（docs/CONTRIBUTING.md §3）：
  · 三段 vX.Y.Z；新功能 / 大改动升次版本（v2.1 → v2.2，修订归 0）；
  · 补丁 / 修 bug / 小更新只升修订号（v2.1 → v2.1.1）；
  · 自动判定：上次升版后的提交里有 `feat...` 或「新功能」→ 升次版本；否则升修订号。

用法：
    python tools\\bump_version.py                 # 自动：有改动才升（无改动不动）
    python tools\\bump_version.py --bump minor    # 强制升次版本（v2.1 → v2.2）
    python tools\\bump_version.py --bump patch    # 强制升修订号（v2.1 → v2.1.1）
    python tools\\bump_version.py --to 2.2        # 强制指定版本号
    python tools\\bump_version.py --auto --dry-run  # 只看会改成什么，不写盘

改了哪些地方：
  1. tools/install_mod.py   VERSION = "x.y[.z]"      （版本号唯一真源）
  2. tools/make_release.py  VERSION = "x.y[.z]"
  3. tools/panel.py         VERSION = "x.y[.z]"
  4. 网易云电台.bat         标题行 `GTA6云电台 Mod vX`（GBK + CRLF，按字节改）
  5. README_必读.txt        首行 `GTA6云电台 Mod vX`
  6. AI安装指令.md           首行 + 示例目录名 `网易云电台Mod_vX/`
  7. docs/AI协作指南.md      「当前内部版本：**vX**」
  8. docs/工作流.md          「以本仓库为准（当前 vX）」
 9. release-notes/更新说明_vOLD.txt → 更新说明_vNEW.txt（版本行 / 打包日期）
10. docs/CHANGELOG.md       没有 `## vNEW · 日期` 就插一节（把上次升版后的提交标题列进去）
10.5 release-notes/更新日志.txt 没有 `vNEW · 日期` 就插一节占位（玩家向完整更新日志，
     从首个版本到当前版本；**每次发版都要补上当前版本要点**，make_clean_pkg 缺这节会报错）
11. 最后跑 tools/make_sums.py 重算 SHA256SUMS.txt（--no-sums 可跳过）
"""
import argparse
import os
import re
import subprocess
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 六个必须一致的版本位置（check_repo.py 校验）+ 两份文档里的「当前版本」
_PY_VERSION_FILES = (
    "tools/install_mod.py",
    "tools/make_release.py",
    "tools/panel.py",
)


def _path(rel):
    return os.path.join(ROOT, rel.replace("/", os.sep))


def _read(rel, enc="utf-8"):
    with open(_path(rel), "rb") as f:
        return f.read().decode(enc)


def _write(rel, text, enc="utf-8"):
    with open(_path(rel), "wb") as f:
        f.write(text.encode(enc))


def _git(*args):
    try:
        r = subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        # 注意不能 .strip() 左边：git status --porcelain 第一行是 " M AGENTS.md"，
        # 去掉前导空格会把路径切掉一个字符（变成 GENTS.md）。
        return r.returncode, (r.stdout or "").rstrip("\r\n")
    except Exception:
        return 1, ""


def read_version():
    """当前版本号（唯一来源：tools/install_mod.py 的 VERSION）。"""
    t = _read("tools/install_mod.py")
    m = re.search(r'^VERSION\s*=\s*"([\d.]+)"', t, re.M)
    if not m:
        raise SystemExit("[错误] 读不到 tools/install_mod.py 的 VERSION")
    return m.group(1)


def _ver_tuple(v):
    parts = [int(x) for x in str(v).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def bump_version_str(cur, kind):
    """按 kind（major/minor/patch）在 cur 基础上加一，返回字符串（去掉多余的 .0 尾巴）。"""
    major, minor, patch = _ver_tuple(cur)
    if kind == "major":
        major, minor, patch = major + 1, 0, 0
    elif kind == "minor":
        minor, patch = minor + 1, 0
    else:
        patch += 1
    if patch:
        return "%d.%d.%d" % (major, minor, patch)
    return "%d.%d" % (major, minor)


# ---------------------------------------------------------------------------
# 自动判定：上次升版之后有没有改动 / 该升 minor 还是 patch
# ---------------------------------------------------------------------------
def last_bump_commit():
    """最近一次改动 `VERSION = "..."` 那一行的提交 sha（没有 git 历史返回空串）。"""
    rc, out = _git("log", "-G", r'^VERSION = "', "--format=%H", "--", "tools/install_mod.py")
    if rc != 0 or not out:
        return ""
    return out.splitlines()[0].strip()


def changes_since_bump():
    """返回 (commits, dirty_files)：上次升版之后的提交标题列表 + 工作区未提交改动文件列表。"""
    last = last_bump_commit()
    commits = []
    if last:
        rc, out = _git("log", "--format=%s", "%s..HEAD" % last)
        if rc == 0 and out:
            commits = [l.strip() for l in out.splitlines() if l.strip()]
    else:
        rc, out = _git("log", "--format=%s", "-20")
        if rc == 0 and out:
            commits = [l.strip() for l in out.splitlines() if l.strip()]
    dirty = []
    # -c core.quotepath=false：中文路径不转义成 \345\256...（否则识别不出「更新说明_vX.txt」这类升版产物）
    rc, out = _git("-c", "core.quotepath=false", "status", "--porcelain")
    if rc == 0 and out:
        for line in out.splitlines():
            if len(line) < 4:
                continue
            rel = line[3:].strip()
            if rel.startswith('"') and rel.endswith('"') and len(rel) >= 2:
                rel = rel[1:-1]
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1]
            # SHA256SUMS 只是校验和，不算功能改动
            if os.path.basename(rel.replace("\\", "/")) == "SHA256SUMS.txt":
                continue
            dirty.append(rel)
    return commits, dirty


# 升版脚本自己会改的文件：如果工作区只有这些文件是脏的，说明已经升过版（还没 commit），
# 不要再升第二次（打包脚本重复跑不会连续升版）。
_BUMP_MANAGED = {
    "install_mod.py", "make_release.py", "panel.py", "网易云电台.bat",
    "README_必读.txt", "AI安装指令.md", "AI协作指南.md", "工作流.md", "CHANGELOG.md",
    "更新日志.txt",
}


def _is_bump_managed(rel):
    base = os.path.basename(str(rel).replace("\\", "/"))
    if base in _BUMP_MANAGED:
        return True
    return base.startswith("更新说明_v") and base.endswith(".txt")


def decide_bump(cur, commits, dirty, explicit=None):
    """决定升版类型（minor / patch）；没有改动且没强制时返回 None。"""
    if explicit in ("major", "minor", "patch"):
        return explicit
    real_dirty = [f for f in (dirty or []) if not _is_bump_managed(f)]
    managed_dirty = [f for f in (dirty or []) if _is_bump_managed(f)]
    if not real_dirty and managed_dirty:
        # 工作区里只有升版自己改的文件 → 已经升过版（还没 commit），别重复升
        return None
    if not commits and not real_dirty:
        return None
    for s in commits:
        low = s.lower()
        if low.startswith("feat") or "新功能" in s:
            return "minor"
    return "patch"


# ---------------------------------------------------------------------------
# 真正改文件
# ---------------------------------------------------------------------------
def apply_bump(old, new, kind="", commits=None, today=None, do_sums=True, dry_run=False):
    """把版本号从 old 改到 new。返回改动过的文件相对路径列表。"""
    commits = commits or []
    today = today or date.today().isoformat()
    changed = []

    def repl(rel, pattern, repl_fn, count=1, enc="utf-8", flags=re.M):
        t = _read(rel, enc)
        t2, n = re.subn(pattern, repl_fn, t, count=count, flags=flags)
        if n == 0:
            print("[警告] %s 里没找到要替换的版本号（%s）" % (rel, pattern))
            return
        if not dry_run and t2 != t:
            _write(rel, t2, enc)
        changed.append(rel)

    # 1-3) 三个 python 常量
    for rel in _PY_VERSION_FILES:
        repl(rel, r'(?m)^VERSION\s*=\s*"[\d.]+"', 'VERSION = "%s"' % new, count=1)

    # 4) 入口 bat（GBK + CRLF）
    repl("网易云电台.bat", r'(echo\s+GTA6云电台 Mod v)[\d.]+', r"\g<1>%s" % new, count=1, enc="gbk")

    # 5) README 首行
    repl("README_必读.txt", r'(?m)^(GTA6云电台 Mod v)[\d.]+', r"\g<1>%s" % new, count=1)

    # 6) AI安装指令 首行 + 示例目录名
    repl("AI安装指令.md", r'(?m)^(# GTA6云电台 Mod v)[\d.]+', r"\g<1>%s" % new, count=1)
    t = _read("AI安装指令.md")
    if ("网易云电台Mod_v%s/" % old) in t:
        t2 = t.replace("网易云电台Mod_v%s/" % old, "网易云电台Mod_v%s/" % new)
        if not dry_run:
            _write("AI安装指令.md", t2)
        if "AI安装指令.md" not in changed:
            changed.append("AI安装指令.md")

    # 7-8) 开发文档里的「当前版本」
    repl("docs/AI协作指南.md", r'(当前内部版本：\*\*v)[\d.]+(\*\*)', r"\g<1>%s\g<2>" % new, count=1)
    repl("docs/工作流.md", r'(以本仓库为准（当前 v)[\d.]+(）)', r"\g<1>%s\g<2>" % new, count=1)

    # 9) 更新说明：改版本行/日期，并改名
    old_notes = "release-notes/更新说明_v%s.txt" % old
    new_notes = "release-notes/更新说明_v%s.txt" % new
    if os.path.isfile(_path(old_notes)):
        t = _read(old_notes)
        t2 = re.sub(r'(?m)^版本：v[\d.]+', "版本：v%s" % new, t, count=1)
        t2 = re.sub(r'(?m)^打包日期：.*$', "打包日期：%s" % today, t2, count=1)
        if not dry_run:
            if old_notes != new_notes:
                os.replace(_path(old_notes), _path(new_notes))
                changed.append(old_notes + " -> " + new_notes)
            _write(new_notes, t2)
        else:
            changed.append(old_notes + " -> " + new_notes)
    elif not os.path.isfile(_path(new_notes)):
        print("[提示] 没找到 %s，更新说明不自动改名" % old_notes)

    # 10) CHANGELOG：没有 vNEW 区块就插一节（列出上次升版后的提交）
    p = "docs/CHANGELOG.md"
    t = _read(p)
    nl = "\r\n" if "\r\n" in t else "\n"
    if not re.search(r"(?m)^## v%s\b" % re.escape(new), t):
        bullets = [("- " + s) for s in commits] or ["- （本次改动说明待补充）"]
        block = (("## v%s · %s" % (new, today)) + nl + nl +
                 "### 变更" + nl + nl + nl.join(bullets) + nl + nl)
        m = re.search(r"(?m)^## v", t)
        if m:
            t2 = t[:m.start()] + block + t[m.start():]
        else:
            t2 = t + nl + block
        if not dry_run:
            _write(p, t2)
        changed.append(p)

    # 10.5) 玩家向完整更新日志（release-notes/更新日志.txt）：没有当前版本一节就插占位
    #       （2026-12-20 用户要求「每次都要是完整的更新日志」：打包时必须含当前版本）
    hist = "release-notes/更新日志.txt"
    if os.path.isfile(_path(hist)):
        t = _read(hist)
        nl = "\r\n" if "\r\n" in t else "\n"
        if not re.search(r"(?m)^v%s\s*·" % re.escape(new), t):
            block = ("v%s · %s（当前版本）" % (new, today)) + nl + "-" * 16 + nl + nl \
                + "  · （待补充：本版玩家向更新要点，详细说明见 更新说明.txt）" + nl + nl + nl
            m = re.search(r"(?m)^v[\d.]+\s*·", t)
            if m:
                t2 = t[:m.start()] + block + t[m.start():]
            else:
                t2 = t.rstrip(nl) + nl + nl + block
            if not dry_run:
                _write(hist, t2)
            changed.append(hist)

    # 11) 校验和
    if do_sums and not dry_run:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_sums.py")],
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            changed.append("SHA256SUMS.txt")
        else:
            print("[警告] make_sums.py 失败：%s" % (r.stderr or r.stdout or "")[-200:])

    return changed


def auto_bump(quiet=False, do_sums=True, force=False):
    """自动判定并升版（make_clean_pkg.py 打包前默认调用）。

    返回 dict：{bumped, old, new, kind, reason, files}
    """
    cur = read_version()
    commits, dirty = changes_since_bump()
    kind = decide_bump(cur, commits, dirty, explicit="patch" if force else None)
    if kind is None:
        if not quiet:
            print("[版本] 当前 v%s，上次升版后没有新改动，不升版" % cur)
        return {"bumped": False, "old": cur, "new": cur, "kind": "",
                "reason": "no changes", "files": []}
    new = bump_version_str(cur, kind)
    files = apply_bump(cur, new, kind=kind, commits=commits, do_sums=do_sums)
    real_dirty = [f for f in dirty if not _is_bump_managed(f)]
    reason = "commits=%d dirty=%d kind=%s" % (len(commits), len(real_dirty), kind)
    if not quiet:
        print("[版本] v%s -> v%s（%s）" % (cur, new, reason))
        for f in files:
            print("       %s" % f)
    return {"bumped": True, "old": cur, "new": new, "kind": kind, "reason": reason, "files": files}


def main():
    ap = argparse.ArgumentParser(description="自动更新版本号（六处 + 文档 + 更新说明 + CHANGELOG + 校验和）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--auto", action="store_true", help="自动：上次升版后有改动才升（默认）")
    g.add_argument("--bump", choices=["major", "minor", "patch"], help="强制按类型升版")
    g.add_argument("--to", default="", help="强制指定版本号（如 2.2 / 2.1.1）")
    ap.add_argument("--date", default="", help="更新说明/CHANGELOG 里的日期（默认今天）")
    ap.add_argument("--dry-run", action="store_true", help="只显示会改成什么，不写盘")
    ap.add_argument("--no-sums", action="store_true", help="不重算 SHA256SUMS.txt")
    ap.add_argument("--force", action="store_true", help="--auto 时即使没改动也升一个修订号")
    args = ap.parse_args()

    cur = read_version()
    commits, dirty = changes_since_bump()
    today = args.date or date.today().isoformat()

    if args.to:
        new = args.to.strip().lstrip("vV")
        if not re.fullmatch(r"\d+\.\d+(\.\d+)?", new):
            raise SystemExit("[错误] --to 格式应为 X.Y 或 X.Y.Z，例如 2.2 / 2.1.1")
        if new == cur:
            print("[版本] 已经是 v%s，不用改" % cur)
            return 0
        kind = "manual"
    elif args.bump:
        kind = args.bump
        new = bump_version_str(cur, kind)
    else:
        kind = decide_bump(cur, commits, dirty, explicit="patch" if args.force else None)
        if kind is None:
            print("[版本] 当前 v%s，上次升版后没有新改动，不升版（强制升版：--bump patch|minor 或 --to X.Y）" % cur)
            return 0
        new = bump_version_str(cur, kind)

    print("[版本] v%s -> v%s（%s%s）" % (cur, new, kind, "，dry-run" if args.dry_run else ""))
    if commits:
        print("       上次升版后的提交 %d 条：%s" % (len(commits), "；".join(commits[:3])[:120]))
    if dirty:
        print("       工作区未提交改动 %d 个：%s" % (len(dirty), ", ".join(dirty[:4])))
    files = apply_bump(cur, new, kind=kind, commits=commits, today=today,
                       do_sums=not args.no_sums, dry_run=args.dry_run)
    for f in files:
        print("       %s" % f)
    if not args.dry_run:
        print("[提示] 升版完成：把改动 commit/push 后再打包（或直接打包——打包脚本会自动带上）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
