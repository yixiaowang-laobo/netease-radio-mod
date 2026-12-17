# -*- coding: utf-8 -*-
"""打发布包：K:\\全部产物归档\\YYYY-MM-DD\\NetEaseRadio_vX.Y.zip

打包规则（都是踩过坑总结出来的，别改）：
  · 文件清单唯一来源 = `git -c core.quotepath=false ls-files`
    不要用 os.walk —— 会把 .gitignore 里的隐私文件（config.json 里的 cookie、
    runner_paths.json 里的本机路径）一起打进去，之前差点出事。
  · 中文文件名必须带 UTF-8 标志位 0x800，否则别人解压是乱码。
  · 压缩包内顶层目录名 NetEaseRadio_vX.Y/，解压出来是干净的一个文件夹。
  · 打完自检：条目数、CRC 回读、中文名条目是否全带 0x800。
"""
import os
import subprocess
import sys
import zipfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION = "1.5"
ARCHIVE_ROOT = r"K:\全部产物归档"


def git_files():
    """返回 (含中文的原样路径列表)。用 -z 避免引号转义问题。"""
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z"],
        cwd=ROOT, capture_output=True, check=True,
    )
    raw = r.stdout.decode("utf-8")
    return [p for p in raw.split("\0") if p.strip()]


def main():
    today = date.today().isoformat()
    outdir = os.path.join(ARCHIVE_ROOT, today, "其他_未分类")
    # 统一归档中心规范：按日期 + 分类；没有就建
    fallback = os.path.join(ARCHIVE_ROOT, today)
    target_dir = fallback if os.path.isdir(fallback) else outdir
    os.makedirs(target_dir, exist_ok=True)
    zpath = os.path.join(target_dir, "NetEaseRadio_v%s.zip" % VERSION)

    files = git_files()
    if not files:
        print("[错误] git ls-files 没返回任何文件")
        return 1

    top = "NetEaseRadio_v%s" % VERSION
    added = 0
    skipped = []
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in files:
            full = os.path.join(ROOT, rel.replace("/", os.sep))
            if not os.path.isfile(full):
                skipped.append(rel)
                continue
            arc = top + "/" + rel.replace("\\", "/")
            zi = zipfile.ZipInfo.from_file(full, arc)
            # 中文名（非 ASCII）必须标 UTF-8，否则 Windows 解压按 GBK 猜 -> 乱码
            if not arc.isascii():
                zi.flag_bits |= 0x800
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            with open(full, "rb") as src:
                zf.writestr(zi, src.read())
            added += 1

    size = os.path.getsize(zpath)
    print("[打包] %s" % zpath)
    print("       %d 条目, %.2f MB" % (added, size / 1048576.0))
    if skipped:
        print("[提示] 跳过 %d 个（git 索引有但磁盘无）：%s" % (len(skipped), skipped[:5]))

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

    # ---- 隐私检查：确认没有不该进包的文件 ----
    forbidden = ("config.json", "runner_paths.json", "sync_state.json",
                 "lyrics_cache.json", "sync_radio.log", "launcher_path.txt",
                 "radio_state.json")
    with zipfile.ZipFile(zpath) as zf:
        leaked = [n for n in zf.namelist()
                  if os.path.basename(n) in forbidden]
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
