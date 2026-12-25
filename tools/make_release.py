# -*- coding: utf-8 -*-
"""打发布包：默认 K:\\全部产物归档\\YYYY-MM-DD\\其他_未分类\\NetEaseRadio_vX.Y.zip
（本机没有 K 盘时用 --out 指定输出路径，例如：
    python tools\\make_release.py --out "D:\\gta6\\电台mod\\网易云电台Mod_v1.5.3_一键安装.zip" --top 网易云电台Mod_v1.5.3）

打包规则（都是踩过坑总结出来的，别改）：
  · 文件清单唯一来源 = `git -c core.quotepath=false ls-files`
    不要用 os.walk —— 会把 .gitignore 里的隐私文件（config.json 里的 cookie、
    runner_paths.json 里的本机路径）一起打进去，之前差点出事。
  · 中文文件名必须带 UTF-8 标志位 0x800，否则别人解压是乱码。
  · 压缩包内顶层目录名默认 NetEaseRadio_vX.Y/（--top 可覆盖），解压出来是干净的一个文件夹。
  · 包内 SHA256SUMS.txt **按发布包里的实际文件重新生成**（不能直接拷仓库那份）：
    仓库那份包含被排除的开发文档 / .github 条目，玩家照它校验会以为缺了 14 个文件。
  · 打完自检：条目数、CRC 回读、中文名条目是否全带 0x800、包内 SHA256SUMS 与实际文件 0 缺失/0 不符。
"""
import argparse
import hashlib
import os
import subprocess
import sys
import time
import zipfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = "2.5.4"
ARCHIVE_ROOT = r"K:\全部产物归档"
RELEASE_NOTES_DIR = os.path.join(ROOT, "release-notes")

# 发布包（给玩家的安装包）**不带开发文档**：
#   · 根 AGENTS.md / docs 下的 AGENTS、AI协作指南、工作流、踩坑记录、CONTRIBUTING、README、CHANGELOG
#   · .github/（CI、issue/PR 模板、dependabot）
# 保留：README_必读.txt（玩家）、AI安装指令.md（给 AI 的部署指令）、docs/*.png（玩家文档引用的示意图）、
#       mod/docs/*（上游 VISE 自带文档）、mod/licenses/*、SHA256SUMS.txt（包内校验用，重新生成）
EXCLUDE_FILES = {
    "AGENTS.md",
    "docs/AGENTS.md",
    "docs/AI协作指南.md",
    "docs/工作流.md",
    "docs/踩坑记录.md",
    "docs/CONTRIBUTING.md",
    "docs/README.md",
    "docs/CHANGELOG.md",
}
# release-notes/：更新说明的仓库副本（开发侧），只以纯净版包内 更新说明.txt 的形式对外；
# 完整快照也不带它（两份更新说明会让人不知道看哪份）。
EXCLUDE_PREFIXES = (".github/", "release-notes/")

SUMS_NAME = "SHA256SUMS.txt"


def is_release_file(rel):
    """这个仓库文件要不要进玩家安装包。"""
    r = rel.replace("\\", "/")
    if r in EXCLUDE_FILES:
        return False
    return not any(r.startswith(pre) for pre in EXCLUDE_PREFIXES)


def git_files():
    """返回 (含中文的原样路径列表)。用 -z 避免引号转义问题。"""
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    )
    raw = r.stdout.decode("utf-8")
    return [p for p in raw.split("\0") if p.strip()]


def _zip_write(zf, arc, data):
    """按统一规则写一条进 zip：中文名补 0x800，权限 0644，DEFLATE。"""
    zi = zipfile.ZipInfo(arc)
    zi.date_time = time.localtime()[:6]
    if not arc.isascii():
        zi.flag_bits |= 0x800
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def main():
    ap = argparse.ArgumentParser(description="打玩家发布包（排除开发文档、重写包内 SHA256SUMS）")
    ap.add_argument("--out", default="", help="输出 zip 路径（默认写到 K:\\全部产物归档\\<今天>\\其他_未分类\\NetEaseRadio_vX.Y.zip）")
    ap.add_argument("--top", default="", help="zip 内顶层目录名（默认 NetEaseRadio_vX.Y）")
    args = ap.parse_args()

    today = date.today().isoformat()
    if args.out:
        zpath = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(zpath), exist_ok=True)
    else:
        # 归档中心规范：K:\全部产物归档\YYYY-MM-DD\<分类>\ —— 必须落在分类子目录里，
        # 不要直接扔在日期根（根目录只放当日索引/临时物）。
        # 发布包属于「其他_未分类」（固定 7 类之一），与 README 里写的路径保持一致。
        target_dir = os.path.join(ARCHIVE_ROOT, today, "其他_未分类")
        os.makedirs(target_dir, exist_ok=True)
        zpath = os.path.join(target_dir, "NetEaseRadio_v%s.zip" % VERSION)

    files = git_files()
    if not files:
        print("[错误] git ls-files 没返回任何文件")
        return 1
    skipped_dev = [f for f in files if not is_release_file(f)]
    files = [f for f in files if is_release_file(f)]

    top = args.top or ("NetEaseRadio_v%s" % VERSION)
    added = 0
    skipped = []
    sums = []          # (sha256, rel) —— 按发布包实际文件重新生成，不拷仓库那份
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in files:
            if rel.replace("\\", "/") == SUMS_NAME:
                continue  # 仓库那份包含被排除的开发文档条目，下面按实际文件重写
            full = os.path.join(ROOT, rel.replace("/", os.sep))
            if not os.path.isfile(full):
                skipped.append(rel)
                continue
            with open(full, "rb") as src:
                data = src.read()
            arc = top + "/" + rel.replace("\\", "/")
            _zip_write(zf, arc, data)
            sums.append((hashlib.sha256(data).hexdigest(), rel.replace("\\", "/")))
            added += 1
        sums.sort(key=lambda x: x[1])
        body = "".join("%s  %s\n" % (h, r) for h, r in sums)
        _zip_write(zf, top + "/" + SUMS_NAME, body.encode("utf-8"))
        added += 1

    size = os.path.getsize(zpath)
    print("[打包] %s" % zpath)
    print("       %d 条目, %.2f MB" % (added, size / 1048576.0))
    if skipped:
        print("[提示] 跳过 %d 个（git 索引有但磁盘无）：%s" % (len(skipped), skipped[:5]))
    if skipped_dev:
        print("[发布包] 按规则排除 %d 个开发文档：%s" % (len(skipped_dev), skipped_dev[:8]))

    # ---- 自检 ----
    bad_crc = 0
    cjk_total = 0
    cjk_flagged = 0
    with zipfile.ZipFile(zpath) as zf:
        bad_crc = zf.testzip()
        for zi in zf.infolist():
            if not zi.filename.isascii():
                cjk_total += 1
                if zi.flag_bits & 0x800:
                    cjk_flagged += 1
        n = len(zf.infolist())
    print("[自检] 条目 %d | CRC 失败 %s | 中文名 %d 个，带 0x800 的 %d 个"
          % (n, bad_crc or "0", cjk_total, cjk_flagged))
    if bad_crc:
        print("[错误] CRC 校验失败:", bad_crc)
        return 1
    if cjk_total != cjk_flagged:
        print("[错误] 有中文名条目缺 0x800 标志位，解压会乱码")
        return 1

    # ---- 包内 SHA256SUMS 校验：列出的 = 实际文件（缺 0 / 多 0 / 不符 0）----
    with zipfile.ZipFile(zpath) as zf:
        pref = top + "/"
        actual = {n[len(pref):]: n for n in zf.namelist() if n.startswith(pref) and not n.endswith("/")}
        listed = {}
        for ln in zf.read(pref + SUMS_NAME).decode("utf-8").splitlines():
            if "  " in ln:
                h, p = ln.split("  ", 1)
                listed[p.strip()] = h.strip()
        missing = sorted(set(listed) - set(actual))
        extra = sorted(set(actual) - set(listed) - {SUMS_NAME})
        mismatch = [p for p in sorted(set(listed) & set(actual)) if p != SUMS_NAME
                    and hashlib.sha256(zf.read(actual[p])).hexdigest() != listed[p]]
    print("[校验] 包内 SHA256SUMS：%d 条 | 缺 %d | 多 %d | 不符 %d"
          % (len(listed), len(missing), len(extra), len(mismatch)))
    if missing or extra or mismatch:
        print("[错误] 包内 SHA256SUMS 与包内文件不一致:", (missing + extra + mismatch)[:8])
        return 1

    # ---- 隐私检查：确认没有不该进包的文件 ----
    # 忽略前导点：实际状态文件叫 .radio_state.json（带点），以前写 "radio_state.json" 漏匹配
    forbidden = {"config.json", "accounts.json", "runner_paths.json", "sync_state.json",
                 "lyrics_cache.json", "sync_radio.log", "launcher_path.txt",
                 "radio_state.json", "radio_prefs.json", "panel_ui.json"}
    with zipfile.ZipFile(zpath) as zf:
        leaked = [n for n in zf.namelist()
                  if os.path.basename(n).lstrip(".").lower() in forbidden]
        music = [n for n in zf.namelist() if "/music/" in n]
    if leaked:
        print("[错误] 隐私文件泄漏进包:", leaked)
        return 1
    if music:
        print("[错误] music 目录进了包（歌曲不该分发）:", music[:3])
        return 1
    print("[隐私] 无隐私文件、无歌曲 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
