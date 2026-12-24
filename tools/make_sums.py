# -*- coding: utf-8 -*-
"""重算 SHA256SUMS.txt。

规则（和之前发版一致）：
  · 文件清单唯一来源 = `git -c core.quotepath=false ls-files`（只含 git 已跟踪文件）
    不要用 os.walk —— 那会把 .gitignore 里的隐私文件（config.json 等）也算进来。
  · 不并入未跟踪文件（`--others`）：否则本地未 add 的新文件会被算进清单，
    而 `git commit -am` 只提交已跟踪文件 → clean checkout / CI 重算必然不一致。
    新建文件请先 `git add` 再重算。
  · 排除 SHA256SUMS.txt 自身。
  · 按名字排序，`<sha256>  <相对路径>`（两个空格）。
"""
import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "SHA256SUMS.txt")

# 不进清单的：自身，以及运行时才生成的（生成物校验占位版即可）
SKIP = {"SHA256SUMS.txt"}


def tracked():
    try:
        r = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return [l for l in r.stdout.splitlines() if l.strip()]
    except Exception as e:
        print("[警告] git ls-files 失败（%s），退回 os.walk" % e)
        out = []
        for dp, dns, fns in os.walk(ROOT):
            dns[:] = [d for d in dns if d not in (".git", "music", "__pycache__", "cache")]
            for fn in fns:
                out.append(os.path.relpath(os.path.join(dp, fn), ROOT).replace("\\", "/"))
        return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    names = set(tracked())
    rows = []
    missing = []
    for rel in sorted(names):
        if rel in SKIP:
            continue
        if rel.endswith(".genie"):
            continue
        full = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            missing.append(rel)   # 已删除但还没 git rm 的
            continue
        rows.append("%s  %s" % (sha256(full), rel))

    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(rows) + "\n")

    print("[SHA256SUMS] %d 条 -> %s" % (len(rows), OUT))
    if missing:
        print("[提示] %d 个在 git 索引里但磁盘上不存在（可能已删未 git rm）：" % len(missing))
        for m in missing[:10]:
            print("   ", m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
