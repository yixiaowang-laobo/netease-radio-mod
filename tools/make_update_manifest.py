# -*- coding: utf-8 -*-
"""发布辅助（只给 .github/workflows/release.yml 用，不进纯净版）：生成 update.json。

update.json 是面板「检查更新 / 一键更新」读的清单（tools/nr/updater.py 的 MANIFEST_URL）：
  https://github.com/<repo>/releases/latest/download/update.json

清单字段（与 nr/updater.py 的 parse_manifest 严格对应）：
  version       版本号，如 "2.3"（不带 v）
  zip_url       纯净版 zip 的下载地址（release 资产，必须是 https://github.com/...）
  sha256        整个 zip 的 SHA256（下载后校验，也用于 zip 内 SHA256SUMS.txt 的自检）
  size          zip 字节数
  notes         更新说明纯文本（面板弹窗展示，截断到 4000 字）
  published_at  发布时间（YYYY-MM-DD）
  page_url      发布页（https://github.com/<repo>/releases/latest）

用法（在仓库根）：
    python tools\\make_update_manifest.py --zip dist/NetEaseRadio_v2.3_clean.zip \\
        --asset NetEaseRadio_v2.3_clean.zip --out dist/update.json
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from nr import updater as U  # noqa: E402

ROOT = os.path.dirname(HERE)
RELEASE_NOTES_DIR = os.path.join(ROOT, "release-notes")
DEFAULT_REPO = "yixiaowang-laobo/netease-radio-mod"
ASSET_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def read_version():
    p = os.path.join(ROOT, "tools", "install_mod.py")
    with open(p, "rb") as f:
        text = f.read().decode("utf-8", "replace")
    m = re.search(r'^VERSION\s*=\s*"([\d.]+)"', text, re.M)
    if not m:
        raise SystemExit("[错误] 读不到 tools/install_mod.py 的 VERSION")
    return m.group(1)


def find_notes(version):
    p = os.path.join(RELEASE_NOTES_DIR, "更新说明_v%s.txt" % version)
    return p if os.path.isfile(p) else ""


def build_manifest(zip_path, version, asset, repo=DEFAULT_REPO, notes_path="", notes_max=4000, today=""):
    """校验 zip 并返回清单 dict（不写盘）。任何不合法都抛 SystemExit。"""
    if not re.fullmatch(r"\d+\.\d+(\.\d+)?", str(version or "")):
        raise SystemExit("[错误] 版本号不合法：%r" % (version,))
    if not ASSET_RE.match(str(asset or "")):
        raise SystemExit("[错误] 资产文件名只能是 ASCII 字母数字 . _ -（避免 URL 编码问题）：%r" % (asset,))
    if not os.path.isfile(zip_path):
        raise SystemExit("[错误] 找不到安装包：%s" % zip_path)
    size = os.path.getsize(zip_path)
    if size <= 0 or size > U.MAX_ZIP_BYTES:
        raise SystemExit("[错误] 安装包大小不合法：%d 字节" % size)
    h = hashlib.sha256()
    with open(zip_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    sha = h.hexdigest()
    # 用更新器自己的校验逻辑把 zip 再过一遍（包内 SHA256SUMS.txt 必须逐条一致、路径安全）
    try:
        U.verify_zip(zip_path, sha)
    except U.UpdateError as e:
        raise SystemExit("[错误] 安装包自检没过：%s" % e)
    if not notes_path:
        notes_path = find_notes(version)
    notes = ""
    if notes_path:
        if not os.path.isfile(notes_path):
            raise SystemExit("[错误] 找不到更新说明：%s" % notes_path)
        with open(notes_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read().replace("\r\n", "\n").replace("\r", "\n").strip()
        m = re.search(r"(?m)^版本：v([\d.]+)", txt)
        if m and str(m.group(1)) != str(version):
            raise SystemExit("[错误] 更新说明里的版本（v%s）和要发布的版本（v%s）对不上：%s"
                             % (m.group(1), version, notes_path))
        notes = txt[:int(notes_max)]
    tag = "v%s" % version
    manifest = {
        "version": str(version),
        "zip_url": "https://github.com/%s/releases/download/%s/%s" % (repo, tag, asset),
        "sha256": sha,
        "size": size,
        "notes": notes,
        "published_at": today or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "page_url": "https://github.com/%s/releases/latest" % repo,
    }
    # 自检：生成的清单必须能被更新器解析成「比旧版本新」
    try:
        parsed = U.parse_manifest(manifest, "0.0")
    except U.UpdateError as e:
        raise SystemExit("[错误] 生成的清单过不了更新器校验：%s" % e)
    if not parsed.get("newer"):
        raise SystemExit("[错误] 生成的清单版本不比 0.0 新？")
    return manifest


def main():
    ap = argparse.ArgumentParser(description="生成自动更新清单 update.json（只给 release workflow 用）")
    ap.add_argument("--zip", required=True, help="纯净版安装包路径")
    ap.add_argument("--asset", default="", help="发布到 Release 的资产文件名（默认取 zip 的 basename）")
    ap.add_argument("--out", default="", help="输出 update.json 路径（默认与 zip 同目录）")
    ap.add_argument("--version", default="", help="版本号（默认读 tools/install_mod.py 的 VERSION）")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="GitHub 仓库 owner/name")
    ap.add_argument("--notes", default="", help="更新说明 txt（默认 release-notes/更新说明_v<版本>.txt）")
    ap.add_argument("--notes-max", type=int, default=4000, help="notes 最多保留多少字（默认 4000）")
    ap.add_argument("--date", default="", help="published_at（默认今天，UTC）")
    args = ap.parse_args()

    zip_path = os.path.abspath(args.zip)
    asset = args.asset or os.path.basename(zip_path)
    ver = args.version or read_version()
    m = build_manifest(zip_path, ver, asset, repo=args.repo, notes_path=args.notes,
                       notes_max=args.notes_max, today=args.date)
    out = os.path.abspath(args.out) if args.out else os.path.join(os.path.dirname(zip_path), "update.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("=" * 60)
    print("[update.json] -> %s" % out)
    print("       版本 v%s | zip %s | %.2f MB" % (m["version"], asset, m["size"] / 1048576.0))
    print("       sha256 %s" % m["sha256"])
    print("       zip_url %s" % m["zip_url"])
    print("       notes %d 字" % len(m["notes"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
